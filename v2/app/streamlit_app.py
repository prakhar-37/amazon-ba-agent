"""Demo app: a question, the spawn log and the one-pager.

    cd C:\\ba-agent\\v2
    uv run streamlit run app\\streamlit_app.py

"Recorded runs" reads app\\cached_runs\\ and needs no network or key. "Live" is off until its
toggle is switched on; it always uses the cheap tier (Opus is only for recording the demo from the
command line). BA_RUNS_DIR and BA_CACHE_DIR override the locations.
"""
import asyncio
import json
import os
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import streamlit as st  # noqa: E402

from app.agent_graph import CSS as GRAPH_CSS  # noqa: E402
from app.agent_graph import build_timeline, chart_html, elapsed_since_start  # noqa: E402
from app.demo_cache import CACHE_DIR  # noqa: E402
from evals.assertions import evaluate, load_findings  # noqa: E402
from orchestrator import main as orchestrator  # noqa: E402
from orchestrator.templates import TEMPLATES  # noqa: E402
from orchestrator.tracing import SPAWN_TOOLS, lead_mcp_calls  # noqa: E402

INK, NAVY, ORANGE, ORANGE_DARK = "#131A22", "#232F3E", "#FF9900", "#C45500"  # the palette the page uses
LIVE_TIER = "cheap"
POLL_SECONDS = 0.5
FRAME_SECONDS = 0.12  # replay: one frame this often, advancing the run by speed x this
AUTO = "Let the lead choose"

CSS = f"""<style>
@import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&display=swap');
html, body, .stApp, [class*="st-"], button, input, textarea {{
  font-family:'Inter','Segoe UI','Helvetica Neue',Arial,sans-serif; }}
.stApp {{ background:#EAEDED; color:#0F1111; }}
[data-testid="stHeader"] {{ background:transparent; }}
.block-container {{ max-width:1280px; padding-top:1.4rem; }}
.ba-header {{ background:{INK}; color:#fff; border-radius:8px; border-bottom:4px solid {ORANGE};
  padding:18px 24px 16px; margin-bottom:14px; box-shadow:0 2px 6px rgba(15,17,17,.25); }}
.ba-header .eyebrow {{ color:{ORANGE}; font-size:.72rem; font-weight:700; letter-spacing:.14em; text-transform:uppercase; }}
.ba-header h1 {{ color:#fff; font-size:1.7rem; font-weight:700; letter-spacing:-.01em; margin:2px 0 0; padding:0; }}
.ba-header p {{ margin:6px 0 0; color:#C8CED6; font-size:.9rem; line-height:1.45; }}
h1, h2, h3, h4 {{ color:#0F1111; font-weight:700; letter-spacing:-.01em; }}
[data-testid="stMetric"] {{ background:#fff; border:1px solid #D5D9D9; border-top:3px solid {ORANGE};
  border-radius:8px; padding:10px 14px; box-shadow:0 1px 3px rgba(15,17,17,.08); }}
[data-testid="stMetricLabel"] p {{ color:#565959; font-size:.8rem; font-weight:500; }}
[data-testid="stMetricValue"] {{ color:#0F1111; font-weight:700; font-size:1.7rem; }}
[data-testid="stMetricValue"] div {{ white-space:normal; overflow:visible; text-overflow:clip; }}
.stTabs [data-baseweb="tab"] p {{ font-weight:600; font-size:1rem; }}
.stTabs [aria-selected="true"] p {{ color:{ORANGE_DARK}; }}
.stTabs [data-baseweb="tab-highlight"] {{ background:{ORANGE}; height:3px; }}
[data-testid="stBaseButton-primary"] {{ background:#FFD814; border:1px solid #FCD200; color:#0F1111;
  font-weight:600; border-radius:20px; }}
[data-testid="stBaseButton-primary"]:hover {{ background:#F7CA00; border-color:#F2C200; color:#0F1111; }}
[data-testid="stBaseButton-secondary"] {{ background:#fff; border:1px solid #D5D9D9; color:#0F1111;
  border-radius:20px; font-weight:500; }}
[data-testid="stBaseButton-secondary"]:hover {{ background:#F7FAFA; border-color:{ORANGE}; color:#0F1111; }}
[data-testid="stExpander"] {{ background:#fff; border:1px solid #D5D9D9; border-radius:8px; }}
[data-testid="stAlert"] {{ border-radius:8px; }}
a {{ color:#007185; }}
{GRAPH_CSS}
</style>"""


def runs_dir() -> Path:
    return Path(os.getenv("BA_RUNS_DIR") or orchestrator.RUNS_DIR)


def cache_dir() -> Path:
    return Path(os.getenv("BA_CACHE_DIR") or CACHE_DIR)


# ----------------------------------------------------------------- reading
def read_events(run_dir: Path) -> list[dict]:
    """Trace events, skipping a line that is still being written."""
    path = run_dir / "trace.jsonl"
    events = []
    if path.is_file():
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return events


def _seconds(stamp: str) -> float:
    hours, minutes, seconds = stamp.split("T")[1].split(":")
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds)


def spawn_log(events: list[dict]) -> list[dict]:
    """The trace as a readable timeline: who started, what they called, what was blocked."""
    rows, origin = [], None
    for e in events:
        origin = _seconds(e["ts"]) if origin is None else origin
        kind, agent, tool = e["event"], e.get("agent_type") or "", e.get("tool_name") or ""
        short = tool.split("__")[-1]
        if kind == "pre_tool_use" and e.get("decision") == "deny":
            what = f"BLOCKED {short}: {e.get('reason')}"
        elif kind == "pre_tool_use" and tool in SPAWN_TOOLS:
            what = f"delegates to {e['tool_input'].get('subagent_type')}"
        elif kind in ("subagent_start", "fanout_start"):
            what = "started"
        elif kind in ("subagent_stop", "fanout_stop"):
            what = "finished"
        elif kind == "post_tool_use" and tool.startswith("mcp__"):
            what = f"called {tool.split('__')[1]}.{short}"
        elif kind == "post_tool_use" and tool == "Write":
            what = "wrote a file"
        elif kind == "tool_failure":
            what = f"tool failed: {short}"
        elif kind == "run_start":
            agent, what = "run", "started"
        elif kind == "run_end":
            agent, what = "run", f"ended: {e.get('status')}"
        else:
            continue
        # the modulo keeps offsets right across midnight
        rows.append({"seconds": round((_seconds(e["ts"]) - origin) % 86400, 1), "agent": agent, "what": what})
    return rows


def peak_parallel(events: list[dict]) -> int:
    running = peak = 0
    for e in events:
        if e["event"] in ("subagent_start", "fanout_start"):
            running += 1
            peak = max(peak, running)
        elif e["event"] in ("subagent_stop", "fanout_stop"):
            running -= 1
    return peak


def cached_results() -> list[tuple[Path, dict]]:
    found = []
    for path in sorted(cache_dir().glob("*/result.json")):
        found.append((path.parent, json.loads(path.read_text(encoding="utf-8"))))
    return found


def literal(text: str) -> str:
    return text.replace("$", "\\$")  # Streamlit markdown reads $...$ as maths


# --------------------------------------------------------------- rendering
def show_log(target, events: list[dict], run_dir: Path | None = None) -> None:
    rows = spawn_log(events)
    if run_dir:  # keep local folder paths off the screen
        for row in rows:
            row["what"] = row["what"].replace(str(run_dir), "<run>")
    target.dataframe(rows, hide_index=True, height=min(38 + 35 * len(rows), 1400), column_config={
        "seconds": st.column_config.NumberColumn("t (s)", format="%.1f", width=70),
        "agent": st.column_config.TextColumn("Agent", width=160),
        "what": st.column_config.TextColumn("Event", width=900)})


def planned_analysts(template: str | None) -> tuple[str, ...] | None:
    return TEMPLATES[template].analysts if template in TEMPLATES else None


def show_agent_web(events: list[dict], result: dict) -> None:
    """The agent web and timeline for a finished run, with a slider and a replay button."""
    tl = build_timeline(events, planned_analysts(result.get("template")))
    key = result["run_id"]
    st.subheader("Agent web")
    play_col, speed_col, pos_col = st.columns([1, 1, 4])
    speed = speed_col.select_slider("Replay speed", [1, 2, 4, 8], value=4, format_func=lambda v: f"{v}×",
                                    key=f"speed-{key}")
    t = pos_col.slider("Position in the run (seconds)", 0.0, float(tl.duration), float(tl.duration), 0.5,
                       key=f"pos-{key}")
    panel = st.empty()
    panel.html(chart_html(tl, t))
    if play_col.button("▶ Replay", key=f"play-{key}", type="primary"):
        at = 0.0
        while at < tl.duration:
            panel.html(chart_html(tl, at))
            time.sleep(FRAME_SECONDS)
            at += speed * FRAME_SECONDS
        panel.html(chart_html(tl, tl.duration))


def show_run(run_dir: Path, result: dict, with_log: bool = True) -> None:
    if result.get("api_base") != "default":
        st.warning("SIMULATED RUN: scripted test output, not a model's answer.")
    events = read_events(run_dir)
    cost, template = result.get("total_cost_usd"), result.get("template")
    columns = st.columns(5)
    columns[0].metric("Class", template or "none")
    columns[1].metric("Cost", "unknown" if cost is None else f"${cost:.3f}")
    columns[2].metric("Time", f"{result.get('duration_s', 0):.0f} s")
    columns[3].metric("Most agents at once", peak_parallel(events))
    columns[4].metric("Lead MCP calls", len(lead_mcp_calls(events)))
    st.caption(f"run {result['run_id']} · tier {result['tier']} · status {result['status']}")
    if result.get("error"):
        st.error(result["error"])
    show_agent_web(events, result)

    page = run_dir / "one_pager.md"
    with st.container(border=True):
        st.markdown(literal(page.read_text(encoding="utf-8")) if page.is_file() else "_No one-pager was written._")
    if with_log:
        st.subheader("Spawn log")
        show_log(st, events, run_dir)

    if template in TEMPLATES:
        checks = evaluate(run_dir, template)
        failed = sum(c.gating and not c.passed for c in checks)
        with st.expander(f"Code checks: {'all passed' if not failed else f'{failed} failed'}"):
            for c in checks:
                mark = "✅" if c.passed else ("❌" if c.gating else "⚠️")
                st.write(f"{mark} {c.name} {literal(c.detail)}")
            verdict = run_dir / "judge.json"
            if verdict.is_file():
                data = json.loads(verdict.read_text(encoding="utf-8"))
                st.write(f"**Judge: {data['verdict']}** (uncalibrated). {literal(data['critique'])}")
    with st.expander("Plan and findings"):
        plan = run_dir / "plan.md"
        st.text(plan.read_text(encoding="utf-8") if plan.is_file() else "No plan.")
        for item in load_findings(run_dir):
            st.json(item)
    with st.expander("Raw trace"):
        st.json(events, expanded=False)


# -------------------------------------------------------------------- live
@st.cache_resource
def live_lock() -> threading.Lock:
    return threading.Lock()  # one live run at a time per app process


def start_live(question: str, template: str | None, api_key: str, fresh: bool) -> tuple[threading.Thread, dict]:
    """Run the orchestrator on a worker thread; `state` receives run_dir, then result or error."""
    state: dict = {}
    lock = live_lock()

    def work():
        # Windows needs the proactor loop to start subprocesses, whatever the server's policy is
        factory = asyncio.ProactorEventLoop if sys.platform == "win32" else None
        try:
            with asyncio.Runner(loop_factory=factory) as runner:
                state["result"] = runner.run(orchestrator.run_question(
                    question, LIVE_TIER, api_key, runs_dir=runs_dir(), template=template, fresh=fresh,
                    on_start=lambda run_dir: state.update(run_dir=run_dir)))
        except BaseException as exc:  # noqa: BLE001 - report any failure to the page
            state["error"] = f"{type(exc).__name__}: {exc}"
        finally:
            lock.release()

    thread = threading.Thread(target=work, daemon=True)
    thread.start()  # runs to completion even if the page is closed, so spend is always booked
    return thread, state


def live_tab() -> None:
    if not st.toggle("Live mode: calls the API and costs money", key="live"):
        st.info("Live mode is off. Recorded runs work without a network or a key.")
        return
    spent = orchestrator.total_spend([runs_dir() / "spend.jsonl", orchestrator.BASELINE_LEDGER])
    st.caption(f"Cheap tier (Haiku) · cap ${orchestrator.RUN_BUDGET_USD[LIVE_TIER]:.2f} per run · "
               f"spent ${spent:.3f} of ${orchestrator.PROJECT_BUDGET_USD:.2f}")
    question = st.text_area("Question", key="question",
                            placeholder="What were the top 3 Electronics complaint themes in Q4 2022?")
    choice = st.selectbox("Question class", [AUTO, *TEMPLATES], key="template")
    fresh = st.checkbox("Run again even if this question has a saved result (costs money)", key="fresh")
    if not st.button("Run", type="primary", key="run_live"):
        return
    if not question.strip():
        st.warning("Type a question first.")
        return
    question, template = question.strip(), None if choice == AUTO else choice

    saved = None if fresh else orchestrator.cached_run(
        orchestrator.cache_key(question, LIVE_TIER, "orchestrator", template), runs_dir())
    if saved:
        st.success("Saved result reused. No API call.")
        show_run(runs_dir() / saved["run_id"], saved)
        return

    api_key, source = orchestrator.load_api_key()
    if not api_key:
        st.error("No ANTHROPIC_API_KEY found. Recorded runs still work.")
        return
    try:
        orchestrator.check_key(api_key, source)
    except SystemExit as exc:
        st.error(str(exc))
        return
    if not live_lock().acquire(blocking=False):
        st.warning("A live run is already in progress.")
        return

    thread, state = start_live(question, template, api_key, fresh)
    web_box, log_box = st.empty(), st.empty()
    with web_box.container():
        st.subheader("Agent web (live)")
        chart = st.empty()
    with log_box.container():
        st.subheader("Spawn log")
        log = st.empty()
    with st.spinner("Agents are working…"):
        while thread.is_alive():
            if "run_dir" in state:
                events = read_events(state["run_dir"])
                planned = planned_analysts(orchestrator.routed_template(state["run_dir"]))
                chart.html(chart_html(build_timeline(events, planned, now=elapsed_since_start(events)),
                                      elapsed_since_start(events)))
                show_log(log, events, state["run_dir"])
            time.sleep(POLL_SECONDS)
        thread.join()
    web_box.empty()  # the finished run is shown below with a replay control
    log_box.empty()
    if "error" in state:
        st.error(state["error"])
        return
    result = state["result"]
    run_dir = runs_dir() / result["run_id"]
    if result["status"] != "ok":
        st.warning("The run did not complete cleanly: " + "; ".join(result["problems"] or [str(result["error"])]))
    show_run(run_dir, result)


def recorded_tab() -> None:
    runs = cached_results()
    if not runs:
        st.info("No recorded runs yet. After a successful run, add it with:\n\n"
                "`uv run python app\\demo_cache.py <run_id> --name 1-monday-brief`")
        return
    chosen = st.selectbox("Recorded run", runs, key="recorded",
                          format_func=lambda item: f"{item[1].get('template') or '?'}: {item[1]['question']}")
    st.write(f"**{literal(chosen[1]['question'])}**")
    show_run(*chosen)


def app() -> None:
    st.set_page_config(page_title="BA Agent", page_icon="📊", layout="wide")
    st.html(CSS)
    st.markdown('<div class="ba-header"><div class="eyebrow">Multi-agent analytics</div>'
                "<h1>Business Analyst Agent</h1><p>A lead agent delegates to analyst "
                "agents, then a writer produces one page. Review data ends 20 March 2023 and is a non-random "
                "Electronics sample.</p></div>", unsafe_allow_html=True)
    recorded, live = st.tabs(["Recorded runs", "Live"])
    with recorded:
        recorded_tab()
    with live:
        live_tab()


if __name__ == "__main__":
    app()
