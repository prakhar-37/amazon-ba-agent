"""Trace viewer for labelling runs PASS or FAIL with a critique, saved to evals\\labels.csv.

    cd C:\\ba-agent\\v2
    uv run streamlit run evals\\review_app.py

Reads saved runs only; it makes no API calls. Saving again for the same run replaces its label.
BA_RUNS_DIR and BA_LABELS_CSV override the locations.
"""
import csv
import datetime as dt
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import streamlit as st  # noqa: E402

from evals.assertions import evaluate, load_findings  # noqa: E402
from orchestrator.templates import TEMPLATES  # noqa: E402
from orchestrator.tracing import load_trace  # noqa: E402

V2_DIR = Path(__file__).resolve().parents[1]
FIELDS = ["run_id", "question_id", "template", "label", "critique", "labeled_at"]


def runs_dir() -> Path:
    return Path(os.getenv("BA_RUNS_DIR") or V2_DIR / "runs")


def labels_path() -> Path:
    return Path(os.getenv("BA_LABELS_CSV") or V2_DIR / "evals" / "labels.csv")


def list_runs(folder: Path) -> list[dict]:
    """Saved results, newest first, with the eval question id when there is one."""
    found = []
    for path in sorted(folder.glob("*/result.json"), reverse=True):
        result = json.loads(path.read_text(encoding="utf-8"))
        tag = path.parent / "eval.json"
        result["question_id"] = json.loads(tag.read_text(encoding="utf-8"))["id"] if tag.is_file() else ""
        result["run_dir"] = str(path.parent)
        found.append(result)
    return found


def load_labels(path: Path) -> dict[str, dict]:
    if not path.is_file():
        return {}
    with open(path, encoding="utf-8", newline="") as f:
        return {row["run_id"]: row for row in csv.DictReader(f)}


def save_label(path: Path, run_id: str, question_id: str, template: str, label: str, critique: str) -> None:
    if label not in ("PASS", "FAIL"):
        raise ValueError("label must be PASS or FAIL")
    if label == "FAIL" and not critique.strip():
        raise ValueError("A FAIL needs a critique: say what went wrong.")
    labels = load_labels(path)
    labels[run_id] = {"run_id": run_id, "question_id": question_id, "template": template, "label": label,
                      "critique": critique.strip(), "labeled_at": dt.datetime.now().isoformat(timespec="seconds")}
    temporary = path.with_suffix(".tmp")
    with open(temporary, "w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(labels.values())
    temporary.replace(path)  # never leave a half-written labels file


def _literal(text: str) -> str:
    return text.replace("$", "\\$")  # Streamlit markdown reads $...$ as maths


def app() -> None:
    st.set_page_config(page_title="BA Agent: trace review", layout="wide")
    st.title("Trace review")
    runs = list_runs(runs_dir())
    if not runs:
        st.info(f"No saved runs in {runs_dir()}. Run the orchestrator or the evals first.")
        return
    labels = load_labels(labels_path())
    done = sum(r["run_id"] in labels for r in runs)
    st.caption(f"{done} of {len(runs)} runs labelled")
    if st.checkbox("Show unlabelled only"):
        runs = [r for r in runs if r["run_id"] not in labels]
        if not runs:
            st.success("Every run is labelled.")
            return

    def title(r):
        mark = labels.get(r["run_id"], {}).get("label", "·")
        return f"{mark}  {r['question_id'] or r['run_id']}  {r['question'][:80]}"

    chosen = st.selectbox("Run", runs, format_func=title, key="run")
    run_dir = Path(chosen["run_dir"])
    template = chosen.get("template") or chosen.get("assigned_template")
    cost = chosen.get("total_cost_usd")
    st.write(f"**{_literal(chosen['question'])}**")
    st.caption(f"{chosen['run_id']} · class {template} · {chosen['tier']} · status {chosen['status']} · "
               f"cost {'unknown' if cost is None else f'{cost:.4f} USD'} · {chosen.get('duration_s', '?')}s")
    if chosen.get("error"):
        st.error(chosen["error"])

    page_col, check_col = st.columns([3, 2])
    with page_col:
        st.subheader("One-pager")
        page = run_dir / "one_pager.md"
        st.markdown(_literal(page.read_text(encoding="utf-8")) if page.is_file() else "_No one-pager was written._")
    with check_col:
        st.subheader("Code checks")
        if template in TEMPLATES:
            for c in evaluate(run_dir, template):
                mark = "✅" if c.passed else ("❌" if c.gating else "⚠️")
                st.write(f"{mark} {c.name} {_literal(c.detail)}")
        else:
            st.write("No question class, so no checks.")
        judged = run_dir / "judge.json"
        if judged.is_file():
            verdict = json.loads(judged.read_text(encoding="utf-8"))
            st.subheader(f"Judge: {verdict['verdict']}")
            st.write(_literal(verdict["critique"]))

        st.subheader("Your label")
        previous = labels.get(chosen["run_id"], {})
        options = ["PASS", "FAIL"]
        label = st.radio("Verdict", options, horizontal=True, key=f"label-{chosen['run_id']}",
                         index=options.index(previous["label"]) if previous.get("label") in options else None)
        critique = st.text_area("Critique", value=previous.get("critique", ""), key=f"critique-{chosen['run_id']}")
        if st.button("Save label", type="primary", key="save"):
            try:
                save_label(labels_path(), chosen["run_id"], chosen["question_id"], template or "", label, critique)
                st.success("Saved.")
            except ValueError as exc:
                st.warning(str(exc))

    plan_tab, findings_tab, trace_tab, results_tab = st.tabs(["Plan", "Findings", "Trace", "Tool results"])
    with plan_tab:
        plan = run_dir / "plan.md"
        st.text(plan.read_text(encoding="utf-8") if plan.is_file() else "No plan.")
    with findings_tab:
        for item in load_findings(run_dir):
            st.json(item)
    trace_path = run_dir / "trace.jsonl"
    events = load_trace(trace_path) if trace_path.is_file() else []
    with trace_tab:
        st.dataframe([{
            "time": e["ts"][11:], "event": e["event"], "agent": e.get("agent_type", ""),
            "tool": e.get("tool_name", ""), "decision": e.get("decision", ""),
            "detail": e.get("reason") or e.get("error") or json.dumps(e.get("tool_input", ""))[:200],
        } for e in events], hide_index=True)
    with results_tab:
        for e in events:
            if e.get("result"):
                with st.expander(f"{e['agent_type']} · {e['tool_name']}"):
                    st.code(e["result"], language="json", wrap_lines=True)


if __name__ == "__main__":
    app()
