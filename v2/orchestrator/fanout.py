"""The fixed fan-out path: code instead of a lead agent. A comparison baseline.

Every analyst of the template runs in parallel with the same code-written brief, then the writer.
No routing, no gap check, no extra wave. It uses the same prompts, servers, guards and files as the
orchestrator, so the two are comparable. Its evals are not run (budget).
"""
import asyncio
from pathlib import Path

from claude_agent_sdk import ClaudeAgentOptions

from orchestrator.agents import ANALYSTS, DATA_WINDOW, WRITER, build_agents
from orchestrator.main import MODEL_TIERS, RUN_BUDGET_USD, SUBAGENTS, agent_env, drive, mcp_servers
from orchestrator.templates import Template
from orchestrator.tracing import Tracer


def write_plan(run_dir: Path, template: Template) -> None:
    lines = [f"class: {template.name}", f"Data window: {DATA_WINDOW}"]
    lines += [f"- {name}: standard brief (fixed fan-out)" for name in template.analysts]
    (run_dir / "plan.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def brief(question: str, template: Template, role: str, run_dir: Path) -> str:
    return "\n".join([
        f"OBJECTIVE: {question}",
        f"SCOPE: question class {template.name} ({template.intent}) Data window: {DATA_WINDOW}",
        "NOT YOUR JOB: analyses that need tools you do not have",
        f"TOOLS: your own tools, at most {template.max_tool_calls} calls",
        f"OUTPUT: write {run_dir / f'{role}_findings.json'}, then reply in at most 150 words with the path",
    ])


async def run_fanout(question: str, template: Template, run_dir: Path, tier: str, api_key: str,
                     config_dir: Path, extra_env: dict | None = None, stderr=None) -> dict:
    models = MODEL_TIERS[tier]
    agents = build_agents({k: models[k] for k in SUBAGENTS}, run_dir)
    share = RUN_BUDGET_USD[tier] / (len(template.analysts) + 1)  # split the run's cap
    env = agent_env(tier, api_key, config_dir, extra_env)
    write_plan(run_dir, template)

    async def solo(role: str, prompt: str) -> dict:
        agent, tracer = agents[role], Tracer(run_dir, template, solo_role=role)
        server = ANALYSTS[role][0] if role in ANALYSTS else None
        options = ClaudeAgentOptions(
            system_prompt=agent.prompt, model=agent.model,
            mcp_servers={server: mcp_servers()[server]} if server else {},
            strict_mcp_config=True, tools=[t for t in agent.tools if not t.startswith("mcp__")],
            allowed_tools=list(agent.tools), permission_mode="dontAsk", setting_sources=[],
            hooks=tracer.hooks(), max_turns=agent.maxTurns, max_budget_usd=share, cwd=str(run_dir),
            env=env, stderr=stderr)
        tracer.log("fanout_start", agent_type=role)
        out = await drive(options, prompt)
        tracer.log("fanout_stop", agent_type=role, total_cost_usd=out["total_cost_usd"], error=out["error"])
        return out

    results = list(await asyncio.gather(
        *(solo(role, brief(question, template, role, run_dir)) for role in template.analysts)))
    results.append(await solo(WRITER, f"Question: {question}\nClass: {template.name}\nRun directory: {run_dir}"))

    costs = [r["total_cost_usd"] for r in results]
    errors = [r["error"] for r in results if r["error"]]
    return {"total_cost_usd": None if any(c is None for c in costs) else sum(costs),
            "subtype": next((r["subtype"] for r in results if r["subtype"] != "success"), "success"),
            "error": "; ".join(errors) or None, "answer": results[-1]["answer"],
            "num_turns": sum(r["num_turns"] for r in results), "model_usage": None}
