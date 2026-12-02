"""Orchestrator entry point.

    cd C:\\ba-agent\\v2
    uv run python -m orchestrator.main "What were the top 3 Electronics complaint themes in Q4 2022?"
    uv run python -m orchestrator.main --template ceo_slide "..."

Without --template the lead classifies the question itself. --system fanout runs the fixed
(non-agentic) path instead, which needs --template.

MODEL_TIER=cheap (default) runs every agent on Haiku. MODEL_TIER=demo runs Opus for the lead and
writer and Sonnet for two analysts, and also needs --confirm-demo: it is for the final recording.

Every run is saved under runs\\<id>\\. A successful run with the same question, tier, system,
template and prompts is reused instead of being paid for again (--fresh overrides). Spend is capped
per run by the SDK and across the project by a ledger.
"""
import argparse
import asyncio
import contextlib
import datetime as dt
import hashlib
import json
import os
import sys
import time
import uuid
from pathlib import Path

import anthropic
from claude_agent_sdk import AssistantMessage, ClaudeAgentOptions, ClaudeSDKClient, ResultMessage, TextBlock
from dotenv import dotenv_values

from mcp_servers.common.db import V2_DIR, db_path, derived_path
from orchestrator.agents import ANALYSTS, PROMPTS_DIR, SUBAGENTS, WRITER, build_agents, load_prompt
from orchestrator.templates import TEMPLATES, Template, get as get_template
from orchestrator.tracing import CLASS_LINE, Tracer, findings_files, lead_mcp_calls, load_trace, spawned

HAIKU, SONNET, OPUS = "claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-5-5"
MODEL_TIERS = {
    "cheap": {"lead": HAIKU, "sql-analyst": HAIKU, "voc-analyst": HAIKU, "trend-analyst": HAIKU, WRITER: HAIKU},
    "demo": {"lead": OPUS, "sql-analyst": SONNET, "voc-analyst": SONNET, "trend-analyst": HAIKU, WRITER: OPUS},
}
SYSTEMS = ("orchestrator", "fanout")
RUN_BUDGET_USD = {"cheap": 0.20, "demo": 1.50}  # hard cap per run, enforced by the SDK
PROJECT_BUDGET_USD = 15.00  # all spend from the v2 rebuild
LEAD_MAX_TURNS = 20

ALLOWED_TOOLS = ["Agent", "Task", "Read", "Write", "Glob",
                 "mcp__duckdb__*", "mcp__reviews__*", "mcp__trends__*"]
BUILTIN_TOOLS = ["Agent", "Task", "Read", "Write", "Glob"]  # nothing else is even offered

RUNS_DIR = V2_DIR / "runs"
BASELINE_LEDGER = V2_DIR.parent / "_baseline" / "spend_log.jsonl"


def mcp_servers() -> dict:
    env = {"DUCKDB_PATH": str(db_path()), "DERIVED_DB_PATH": str(derived_path())}
    return {name: {"type": "stdio", "command": sys.executable, "env": env,
                   "args": [str(V2_DIR / "mcp_servers" / f"{name}_server" / "server.py")]}
            for name in ("duckdb", "reviews", "trends")}


def model_tier(value: str | None = None) -> str:
    tier = (value or os.getenv("MODEL_TIER") or "cheap").strip().lower()
    if tier not in MODEL_TIERS:
        raise ValueError(f"MODEL_TIER must be one of {', '.join(MODEL_TIERS)}, got {tier!r}")
    return tier


def load_api_key() -> tuple[str, str]:
    """(key, where it came from): the environment, then v2\\.env, then v1's .env."""
    if os.getenv("ANTHROPIC_API_KEY"):
        return os.environ["ANTHROPIC_API_KEY"], "environment"
    for path in (V2_DIR / ".env", V2_DIR.parent / ".env"):
        key = (dotenv_values(path).get("ANTHROPIC_API_KEY") or "").strip() if path.is_file() else ""
        if key:
            return key, str(path)
    return "", "not found"


def api_base(extra_env: dict | None = None) -> str:
    """'default' for Anthropic's API; otherwise the endpoint, so such runs can be told apart."""
    url = (extra_env or {}).get("ANTHROPIC_BASE_URL") or os.getenv("ANTHROPIC_BASE_URL") or ""
    return "default" if url.rstrip("/") in ("", "https://api.anthropic.com") else url


def check_key(api_key: str, source: str) -> None:
    """Free call that fails fast on a bad key, before anything is reserved or spent."""
    try:
        anthropic.Anthropic(api_key=api_key).models.list(limit=1)
    except anthropic.AuthenticationError:
        raise SystemExit(f"The API rejected the key from {source} (401). Nothing was run.") from None
    except anthropic.APIError as exc:
        raise SystemExit(f"Could not verify the API key: {type(exc).__name__}. Nothing was run.") from None


# ------------------------------------------------------------------- budget
def total_spend(ledgers: list[Path]) -> float:
    """Latest entry per run counts, so a crashed run stays booked at its cap."""
    total = 0.0
    for ledger in ledgers:
        if not ledger.is_file():
            continue
        runs = {}
        for i, line in enumerate(ledger.read_text(encoding="utf-8").splitlines()):
            if line.strip():
                row = json.loads(line)
                runs[row.get("run_id", f"row{i}")] = row.get("cost_usd") or 0.0
        total += sum(runs.values())
    return total


def book(ledger: Path, run_id: str, cost: float, note: str) -> None:
    ledger.parent.mkdir(parents=True, exist_ok=True)
    with open(ledger, "a", encoding="utf-8") as f:
        f.write(json.dumps({"ts": dt.datetime.now().isoformat(timespec="seconds"), "run_id": run_id,
                            "cost_usd": round(cost, 6), "note": note}) + "\n")


# -------------------------------------------------------------------- cache
def cache_key(question: str, tier: str, system: str = "orchestrator", template: str | None = None) -> str:
    h = hashlib.sha256()
    parts = [question.strip(), tier, system, template or "auto", json.dumps(MODEL_TIERS[tier], sort_keys=True),
             repr(TEMPLATES)]
    parts += [p.read_text(encoding="utf-8") for p in sorted(PROMPTS_DIR.glob("*.md"))]
    for part in parts:
        h.update(part.encode("utf-8") + b"\0")
    return h.hexdigest()[:16]


def saved_runs(key: str, runs_dir: Path):
    """Saved results for a cache key, newest first."""
    for path in sorted(runs_dir.glob("*/result.json"), reverse=True):
        result = json.loads(path.read_text(encoding="utf-8"))
        if result.get("cache_key") == key:
            yield result


def cached_run(key: str, runs_dir: Path) -> dict | None:
    return next((r for r in saved_runs(key, runs_dir) if r.get("status") == "ok"), None)


# --------------------------------------------------------------- validation
def validate_findings(path: Path, role: str) -> list[str]:
    """Problems with one findings file; empty when it matches the schema."""
    if not path.is_file():
        return [f"{path.name}: missing"]
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        return [f"{path.name}: not valid JSON ({str(exc)[:80]})"]
    if not isinstance(data, dict):
        return [f"{path.name}: top level must be an object"]
    problems = []
    if data.get("role") != role:
        problems.append(f"role must be {role!r}")
    if not isinstance(data.get("question"), str):
        problems.append("question must be a string")
    for key in ("claims", "caveats", "open_questions"):
        if not isinstance(data.get(key), list):
            problems.append(f"{key} must be a list")
    for i, claim in enumerate(data.get("claims") if isinstance(data.get("claims"), list) else []):
        if not (isinstance(claim, dict) and isinstance(claim.get("claim"), str)
                and isinstance(claim.get("evidence"), str) and claim.get("type") in ("finding", "hypothesis")):
            problems.append(f"claims[{i}] needs claim, evidence and type (finding|hypothesis)")
    return [f"{path.name}: {p}" for p in problems]


def routed_template(run_dir: Path) -> str | None:
    """The class named on the first line of plan.md."""
    plan = run_dir / "plan.md"
    lines = plan.read_text(encoding="utf-8").strip().splitlines() if plan.is_file() else []
    match = CLASS_LINE.match(lines[0].strip()) if lines else None
    return match.group(1) if match and match.group(1) in TEMPLATES else None


def assess(run_dir: Path) -> list[str]:
    """Wiring checks on a finished run, from its trace and files."""
    trace = run_dir / "trace.jsonl"
    events = load_trace(trace) if trace.is_file() else []
    kinds = spawned(events)
    problems = []
    if lead_mcp_calls(events):
        problems.append("the lead called an MCP tool")
    if routed_template(run_dir) is None:
        problems.append("plan.md does not name a question class")
    if not any(k in ANALYSTS for k in kinds):
        problems.append("no analyst was started")
    for role in dict.fromkeys(k for k in kinds if k in ANALYSTS):
        first, second = findings_files(role)
        problems += validate_findings(run_dir / first, role)
        if (run_dir / second).is_file():
            problems += validate_findings(run_dir / second, role)
    if not (run_dir / "one_pager.md").is_file():
        problems.append("one_pager.md: missing")
    return problems


# --------------------------------------------------------------------- run
@contextlib.contextmanager
def clean_environment():
    """Keep an outer Claude Code session's variables out of the agent process."""
    removed = {k: os.environ.pop(k) for k in list(os.environ) if k.startswith("CLAUDE")}
    try:
        yield
    finally:
        os.environ.update(removed)


def agent_env(tier: str, api_key: str, config_dir: Path, extra_env: dict | None = None) -> dict:
    cheap_alias = MODEL_TIERS[tier]["lead"] if tier == "cheap" else None
    return {
        "ANTHROPIC_API_KEY": api_key,
        # An empty config folder: the agent cannot fall back to a stored Claude login
        "CLAUDE_CONFIG_DIR": str(config_dir),
        "CLAUDE_CODE_DISABLE_BACKGROUND_TASKS": "1",
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        "ENABLE_TOOL_SEARCH": "false",
        # In the cheap tier even a model alias resolves to Haiku
        "ANTHROPIC_DEFAULT_HAIKU_MODEL": HAIKU,
        "ANTHROPIC_DEFAULT_SONNET_MODEL": cheap_alias or SONNET,
        "ANTHROPIC_DEFAULT_OPUS_MODEL": cheap_alias or OPUS,
        **(extra_env or {}),
    }


def build_options(run_dir: Path, tier: str, tracer: Tracer, api_key: str, config_dir: Path,
                  extra_env: dict | None = None, stderr=None) -> ClaudeAgentOptions:
    models = MODEL_TIERS[tier]
    template = tracer.template if tracer.assigned else None
    return ClaudeAgentOptions(
        system_prompt=load_prompt("lead.md", run_dir, template),
        model=models["lead"],
        agents=build_agents({k: models[k] for k in SUBAGENTS}, run_dir),
        mcp_servers=mcp_servers(),
        strict_mcp_config=True,
        tools=list(BUILTIN_TOOLS),
        allowed_tools=list(ALLOWED_TOOLS),
        permission_mode="dontAsk",
        setting_sources=[],
        hooks=tracer.hooks(),
        max_turns=LEAD_MAX_TURNS,
        max_budget_usd=RUN_BUDGET_USD[tier],
        cwd=str(run_dir),
        env=agent_env(tier, api_key, config_dir, extra_env),
        stderr=stderr,
    )


async def drive(options: ClaudeAgentOptions, prompt: str) -> dict:
    """Run one SDK session to completion. Never raises: failures come back in `error`."""
    out = {"total_cost_usd": None, "subtype": None, "error": None, "answer": "", "num_turns": 0, "model_usage": None}
    texts = []
    try:
        async with ClaudeSDKClient(options=options) as client:
            await client.query(prompt)
            async for message in client.receive_response():
                if isinstance(message, AssistantMessage) and not message.parent_tool_use_id:
                    texts += [b.text for b in message.content if isinstance(b, TextBlock)]
                elif isinstance(message, ResultMessage):
                    out.update(total_cost_usd=message.total_cost_usd, subtype=message.subtype,
                               num_turns=message.num_turns, model_usage=message.model_usage,
                               answer=message.result or "")
                    if message.is_error or message.subtype != "success":
                        out["error"] = "; ".join(message.errors or []) or message.result or message.subtype
    except Exception as exc:  # noqa: BLE001 - every failure must still be recorded and booked
        out["error"] = out["error"] or f"{type(exc).__name__}: {str(exc)[:400]}"
    out["answer"] = out["answer"] or "\n".join(texts)
    return out


async def run_question(question: str, tier: str, api_key: str, runs_dir: Path = RUNS_DIR,
                       ledger: Path | None = None, extra_ledgers: tuple[Path, ...] = (BASELINE_LEDGER,),
                       extra_env: dict | None = None, fresh: bool = False, template: str | None = None,
                       system: str = "orchestrator", on_start=None) -> dict:
    """`on_start(run_dir)` is called once a new run's folder exists, so a caller can follow its trace."""
    if system not in SYSTEMS:
        raise ValueError(f"system must be one of {', '.join(SYSTEMS)}")
    chosen: Template | None = get_template(template) if template else None
    if system == "fanout" and not chosen:
        raise ValueError("The fan-out path does not route: give a template.")
    ledger = ledger or runs_dir / "spend.jsonl"
    key = cache_key(question, tier, system, template)
    if not fresh and (hit := cached_run(key, runs_dir)):
        return {**hit, "cached": True}
    spent = total_spend([ledger, *extra_ledgers])
    cap = RUN_BUDGET_USD[tier]
    if spent + cap > PROJECT_BUDGET_USD:
        raise RuntimeError(f"Budget: ${spent:.2f} spent; a {tier} run (cap ${cap:.2f}) would pass "
                           f"${PROJECT_BUDGET_USD:.2f}. Not started.")

    run_id = f"{dt.datetime.now():%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:6]}"
    run_dir = runs_dir / run_id
    run_dir.mkdir(parents=True)
    (run_dir / "question.txt").write_text(question + "\n", encoding="utf-8")
    config_dir = runs_dir / ".claude-config"
    config_dir.mkdir(exist_ok=True)
    tracer = Tracer(run_dir, chosen)
    tracer.log("run_start", run_id=run_id, tier=tier, system=system, template=template,
               models=MODEL_TIERS[tier], question=question)
    book(ledger, run_id, cap, "reserved")
    if on_start:
        on_start(run_dir)

    result = {"run_id": run_id, "run_dir": str(run_dir), "question": question, "tier": tier,
              "api_base": api_base(extra_env),
              "system": system, "assigned_template": template, "models": MODEL_TIERS[tier], "cache_key": key,
              "status": "error", "error": None, "answer": "", "total_cost_usd": None}
    started = time.monotonic()
    with open(run_dir / "cli_stderr.log", "a", encoding="utf-8") as err, clean_environment():
        def log_stderr(line):
            err.write(line + "\n")

        try:
            if system == "fanout":
                from orchestrator.fanout import run_fanout

                result.update(await run_fanout(question, chosen, run_dir, tier, api_key, config_dir,
                                               extra_env, log_stderr))
            else:
                options = build_options(run_dir, tier, tracer, api_key, config_dir, extra_env, log_stderr)
                result.update(await drive(options, question))
        except Exception as exc:  # noqa: BLE001
            result["error"] = f"{type(exc).__name__}: {str(exc)[:400]}"

    result["duration_s"] = round(time.monotonic() - started, 1)
    result["template"] = routed_template(run_dir)
    result["problems"] = assess(run_dir)
    if not result["error"]:
        result["status"] = "incomplete" if result["problems"] else "ok"
    cost = result["total_cost_usd"]
    # With no cost report, keep the reservation: assume the worst
    book(ledger, run_id, cap if cost is None else cost, "final" if cost is not None else "cost unknown")
    tracer.log("run_end", status=result["status"], total_cost_usd=cost, duration_s=result["duration_s"],
               error=result["error"], problems=result["problems"])
    (run_dir / "result.json").write_text(json.dumps(result, indent=1, default=str), encoding="utf-8")
    return {**result, "cached": False}


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="Ask the BA agent a question")
    ap.add_argument("question", nargs="+")
    ap.add_argument("--template", choices=list(TEMPLATES), help="fix the question class instead of routing")
    ap.add_argument("--system", choices=SYSTEMS, default="orchestrator")
    ap.add_argument("--fresh", action="store_true", help="ignore a cached successful run")
    ap.add_argument("--confirm-demo", action="store_true", help="required with MODEL_TIER=demo (Opus)")
    args = ap.parse_args()
    question = " ".join(args.question)

    values = dotenv_values(V2_DIR / ".env") if (V2_DIR / ".env").is_file() else {}
    tier = model_tier(os.getenv("MODEL_TIER") or values.get("MODEL_TIER"))
    if args.system == "fanout" and not args.template:
        raise SystemExit("--system fanout needs --template.")
    r = None
    if not args.fresh:
        hit = cached_run(cache_key(question, tier, args.system, args.template), RUNS_DIR)
        r = {**hit, "cached": True} if hit else None
    if r is None:  # a paid run
        if tier == "demo" and not args.confirm_demo:
            raise SystemExit("MODEL_TIER=demo uses Opus. Add --confirm-demo for the final recording only.")
        api_key, source = load_api_key()
        if not api_key:
            raise SystemExit("ANTHROPIC_API_KEY not found in the environment, v2\\.env or ..\\.env.")
        check_key(api_key, source)
        print(f"tier={tier} | system={args.system} | key from {source} | run cap ${RUN_BUDGET_USD[tier]:.2f}")
        r = asyncio.run(run_question(question, tier, api_key, fresh=True, template=args.template,
                                     system=args.system))
    cost = r["total_cost_usd"]
    print(f"\n{r['answer'] or '[no answer]'}\n")
    print(f"--- {r['status']}{' (cached, no API call)' if r['cached'] else ''} | class {r['template']} | "
          f"run {r['run_id']} | cost {'unknown' if cost is None else f'${cost:.4f}'} | {r['run_dir']}")
    for problem in ([r["error"]] if r["error"] else []) + r["problems"]:
        print(f"  ! {problem}")
    raise SystemExit(0 if r["status"] == "ok" else 1)


if __name__ == "__main__":
    main()
