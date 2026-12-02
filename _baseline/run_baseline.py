"""Run v1 as-is on the two baseline questions and save transcripts.

Run from anywhere:  C:\\ba-agent\\.venv\\Scripts\\python.exe -B C:\\ba-agent\\_baseline\\run_baseline.py [q1 q2]

v1 is not modified: bytecode writing is off and the spend ledger is redirected into this folder.
A successful cached raw\\<id>.json is re-rendered without calling the API (use --force to re-run).
"""
import contextlib
import datetime as dt
import io
import json
import sys
from dataclasses import asdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
V1 = HERE.parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(V1))
import agent  # noqa: E402
import config  # noqa: E402

LEDGER = HERE / "spend_log.jsonl"  # starts at $0, so v1's $5 cap means "at most $5 more"
RAW = HERE / "raw"

QUESTIONS = {
    "q1": ("direct", "What were the top 3 Electronics sub-categories by review volume in Q4 2022?"),
    "q2": ("ambiguous / VP-level",
           "If I present one slide on Electronics in Q4 2022 to my CEO on Friday morning, what should it say?"),
}


def run(qid: str, force: bool) -> None:
    kind, question = QUESTIONS[qid]
    raw_path = RAW / f"{qid}.json"
    saved = json.loads(raw_path.read_text(encoding="utf-8")) if raw_path.exists() else None
    if saved and not saved["result"]["error"] and not force:  # only successful runs are reused
        result = agent.AgentResult(**saved["result"])
        ran_at = saved["ran_at"]
        print(f"[{qid}] cached result from {ran_at}; no API call")
    else:
        ran_at = dt.datetime.now().isoformat(timespec="seconds")
        result = agent.ask(question, mode=None, ledger=LEDGER)  # configured mode, default caps
        RAW.mkdir(exist_ok=True)
        raw_path.write_text(json.dumps({"ran_at": ran_at, "question": question, "result": asdict(result)},
                                       indent=1, default=str), encoding="utf-8")

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        agent._print_result(result, True)  # same output as `python agent.py ... --trace`
    stdout = buf.getvalue()

    tools = [e for e in result.trace if e["type"] == "tool"]
    lines = [
        f"# {qid.upper()} ({kind})", "",
        f"**Question:** {question}", "",
        f"- Run at: {ran_at}",
        f"- Model: `{result.model}`",
        f"- Latency: {result.elapsed_s}s",
        f"- Cost (v1's own estimate): ${result.cost_usd:.4f}",
        f"- Model calls: {result.model_calls} (cap {config.MAX_TOOL_ITERATIONS}); tool calls: {result.tool_calls}",
        f"- Stop reason: `{result.stop_reason}`",
        f"- Error: {result.error or 'none'}",
        f"- Tool errors: {sum(e['status'] != 'ok' for e in tools)}", "",
        "## stdout", "", "```text", stdout.strip(), "```", "",
        "## Tool call trace (arguments and full output)", "",
    ]
    for i, e in enumerate(tools, 1):
        lines += [f"### {i}. `{e['tool']}` (model step {e['step']}, {e['status']}, {e['ms']}ms)", "",
                  "Arguments:", "", "```json", json.dumps(e["args"]), "```", "",
                  "Output:", "", "```json", e["output"], "```", ""]
    if not tools:
        lines.append("No tool calls.")
    (HERE / f"{qid}.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(stdout)
    print(f"[{qid}] saved {HERE / (qid + '.md')}")


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    args = sys.argv[1:]
    for q in [a for a in args if a in QUESTIONS] or list(QUESTIONS):
        run(q, "--force" in args)
    print(f"baseline spend: ${agent.total_spend(LEDGER):.4f}")
