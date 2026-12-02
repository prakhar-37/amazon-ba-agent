"""The agent web: who is running, and when, drawn from a run's trace.

Pure functions, no Streamlit: `build_timeline(events)` turns trace events into intervals, and
`graph_svg` / `gantt_svg` draw the state at time `t` as standalone SVG, and `chart_html` embeds both
as images (Streamlit removes inline SVG). The frame and key are styled by `CSS`, which the app adds
to the page once. Nothing here loads anything from the network.
"""
import base64
import datetime as dt
import html
from dataclasses import dataclass, field

SUB_AGENTS = ("sql-analyst", "voc-analyst", "trend-analyst", "narrative-writer")
ANALYSTS = SUB_AGENTS[:3]
SERVER_OF = {"sql-analyst": "duckdb", "voc-analyst": "reviews", "trend-analyst": "trends"}
ROLE = {"lead": "plans and delegates", "sql-analyst": "catalog and SQL", "voc-analyst": "complaints and quotes",
        "trend-analyst": "months and movers", "narrative-writer": "writes the page"}
STARTS = ("subagent_start", "fanout_start")
STOPS = ("subagent_stop", "fanout_stop")
SPAWN_TOOLS = ("Agent", "Task")
MIN_CALL_SECONDS = 0.8  # a data call this short would otherwise flash by unseen
BLOCK_SECONDS = 3.0  # how long a blocked call stays marked

# agent -> centre of its box in the 900 x 470 diagram
POS = {"lead": (450, 235), "sql-analyst": (205, 105), "voc-analyst": (695, 105),
       "trend-analyst": (205, 365), "narrative-writer": (695, 365)}
SERVER_POS = {"duckdb": (70, 40), "reviews": (830, 40), "trends": (70, 435)}
NODE_W, NODE_H, SERVER_W, SERVER_H = 176, 68, 118, 38

COLORS = {"lead": "#232F3E", "sql-analyst": "#146EB4", "voc-analyst": "#FF9900", "trend-analyst": "#067D62",
          "narrative-writer": "#C45500"}

# Page styles: the frame and the key, which are ordinary HTML.
CSS = """
.ag-wrap { border:1px solid #D5D9D9; border-radius:8px; padding:12px 16px 6px; background:#fff;
           box-shadow:0 2px 5px rgba(15,17,17,.12); }
.ag-img { width:100%; height:auto; display:block; }
.ag-legend { display:flex; flex-wrap:wrap; gap:6px 18px; font-size:12px; color:#565959; padding:4px 2px 8px; }
.ag-legend i { display:inline-block; width:12px; height:12px; border-radius:3px; margin-right:6px; vertical-align:-1px; }
"""

# Drawing styles. Streamlit strips inline SVG from HTML, so each drawing is embedded as an image,
# and an image cannot see the page's styles: they travel inside the SVG instead.
SVG_CSS = """
svg { font-family:"Segoe UI","Helvetica Neue",Arial,sans-serif; }
.ag-node rect { stroke-width:2; }
.ag-node text { fill:#0F1111; }
.ag-node .n1 { font-weight:700; font-size:15px; }
.ag-node .n2 { font-size:11px; fill:#565959; }
.ag-node .n3 { font-size:11px; font-weight:600; }
.ag-node.idle rect { fill:#F7F8F8; stroke:#D5D9D9; }
.ag-node.idle .n3 { fill:#767676; }
.ag-node.unused rect { fill:#F7F8F8; stroke:#E3E6E6; stroke-dasharray:5 4; }
.ag-node.unused text { fill:#979797; }
.ag-node.running rect { fill:#FFF1D6; stroke:#FF9900; stroke-width:4; animation:ag-pulse 1s ease-in-out infinite; }
.ag-node.delegating rect { fill:#FFF8EA; stroke:#FF9900; stroke-dasharray:6 4; }
.ag-node.done rect { fill:#232F3E; stroke:#232F3E; }
.ag-node.done text { fill:#FFFFFF; }
.ag-node.done .n2 { fill:#C8CED6; }
.ag-node.blocked rect { stroke:#B12704; stroke-width:4; }
.ag-node .warn { fill:#B12704 !important; font-size:11px; font-weight:700; }
.ag-node.done .warn { fill:#FFB4A0 !important; }
.ag-node .wave { font-size:10px; font-weight:700; fill:#C45500; }
.ag-node.done .wave { fill:#FFC266; }
@keyframes ag-pulse { 0%,100% { stroke-width:3; } 50% { stroke-width:8; } }
.ag-edge { stroke:#D5D9D9; stroke-width:2; fill:none; }
.ag-edge.on { stroke:#FF9900; stroke-width:4; stroke-dasharray:8 6; animation:ag-flow .7s linear infinite; }
@keyframes ag-flow { to { stroke-dashoffset:-14; } }
.ag-server rect { stroke-width:2; }
.ag-server text { fill:#37475A; }
.ag-server .s1 { font-size:12px; font-weight:700; }
.ag-server .s2 { font-size:10px; }
.ag-server.idle rect { fill:#F7F8F8; stroke:#D5D9D9; }
.ag-server.active rect { fill:#FF9900; stroke:#C45500; stroke-width:3; animation:ag-pulse 1s ease-in-out infinite; }
.ag-server.active text { fill:#0F1111; }
.ag-server.unused rect { fill:#F7F8F8; stroke-dasharray:4 3; stroke:#E3E6E6; }
.ag-server.unused text { fill:#979797; }
.ag-gantt text { font-size:11px; fill:#565959; }
.ag-gantt .row-label { font-weight:600; fill:#0F1111; }
.ag-gantt .grid { stroke:#E3E6E6; stroke-width:1; }
.ag-gantt .cursor { stroke:#C45500; stroke-width:2; stroke-dasharray:4 3; }
.ag-gantt .cursor-label { fill:#C45500; font-weight:700; }
"""

SVG_OPEN = 'xmlns="http://www.w3.org/2000/svg"'


@dataclass
class Call:
    agent: str
    server: str
    tool: str
    start: float
    stop: float | None = None
    failed: bool = False


@dataclass
class Timeline:
    duration: float = 1.0
    end: float | None = None  # when the run ended; None while it is still going
    intervals: dict[str, list[list]] = field(default_factory=dict)  # agent -> [[start, stop|None], ...]
    calls: list[Call] = field(default_factory=list)
    blocks: list[tuple[float, str, str]] = field(default_factory=list)  # time, agent, short reason
    planned: tuple[str, ...] | None = None  # analysts the question's class uses, once known
    solo: bool = False  # the fixed fan-out path: no lead agent


def _seconds(stamp: str) -> float:
    hours, minutes, seconds = stamp.split("T")[1].split(":")
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds)


def elapsed_since_start(events: list[dict]) -> float:
    """Wall-clock seconds since the first event, for a run that is still going."""
    if not events:
        return 0.0
    return max((dt.datetime.now() - dt.datetime.fromisoformat(events[0]["ts"])).total_seconds(), 0.0)


def build_timeline(events: list[dict], planned: tuple[str, ...] | None = None, now: float | None = None) -> Timeline:
    tl = Timeline(planned=tuple(planned) if planned is not None else None)
    if not events:
        return tl
    origin = _seconds(events[0]["ts"])
    open_calls: dict[str, Call] = {}
    latest = 0.0
    for e in events:
        t = (_seconds(e["ts"]) - origin) % 86400  # the modulo keeps offsets right across midnight
        latest = max(latest, t)
        kind, agent, tool = e["event"], e.get("agent_type") or "", e.get("tool_name") or ""
        if kind in STARTS:
            tl.intervals.setdefault(agent, []).append([t, None])
            tl.solo = tl.solo or kind == "fanout_start"
        elif kind in STOPS:
            for interval in tl.intervals.get(agent, []):
                if interval[1] is None:
                    interval[1] = t
                    break
        elif kind == "pre_tool_use" and e.get("decision") == "deny":
            reason = (e.get("reason") or "").split(".")[0]
            tl.blocks.append((t, agent, f"{tool.split('__')[-1]}: {reason}"))
        elif kind == "pre_tool_use" and tool.startswith("mcp__"):
            call = Call(agent, tool.split("__")[1], tool.split("__")[-1], t)
            open_calls[e["tool_use_id"]] = call
            tl.calls.append(call)
        elif kind in ("post_tool_use", "tool_failure") and e.get("tool_use_id") in open_calls:
            call = open_calls.pop(e["tool_use_id"])
            call.stop, call.failed = t, kind == "tool_failure"
        elif kind == "run_end":
            tl.end = t
    tl.duration = max(tl.end if tl.end is not None else (now if now is not None else latest), 1.0)
    return tl


# ------------------------------------------------------------------- state
def _running(intervals: list[list], t: float) -> bool:
    return any(s <= t and (e is None or t < e) for s, e in intervals)


def state_at(tl: Timeline, agent: str, t: float) -> str:
    """idle, running, delegating (the lead waiting for its team), done or unused."""
    if agent == "lead":
        if tl.solo:
            return "unused"
        if tl.end is not None and t >= tl.end:
            return "done"
        if any(_running(tl.intervals.get(a, []), t) for a in SUB_AGENTS):
            return "delegating"
        return "running"
    intervals = tl.intervals.get(agent, [])
    if _running(intervals, t):
        return "running"
    if any(s <= t for s, _ in intervals):
        return "done"
    if tl.planned is not None and agent in ANALYSTS and agent not in tl.planned:
        return "unused"
    return "idle"


def waves_started(tl: Timeline, agent: str, t: float) -> int:
    return sum(1 for s, _ in tl.intervals.get(agent, []) if s <= t)


def last_call(tl: Timeline, agent: str, t: float) -> Call | None:
    seen = [c for c in tl.calls if c.agent == agent and c.start <= t]
    return seen[-1] if seen else None


def server_active(tl: Timeline, server: str, t: float) -> bool:
    return any(c.server == server and c.start <= t < max(c.stop if c.stop is not None else 1e9, c.start + MIN_CALL_SECONDS)
               for c in tl.calls)


def recent_block(tl: Timeline, agent: str, t: float) -> str | None:
    hits = [reason for when, who, reason in tl.blocks if who == agent and when <= t < when + BLOCK_SECONDS]
    return hits[-1] if hits else None


# ----------------------------------------------------------------- drawing
def _short(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _edge(a: tuple, b: tuple, on: bool) -> str:
    return f'<line class="ag-edge{" on" if on else ""}" x1="{a[0]}" y1="{a[1]}" x2="{b[0]}" y2="{b[1]}"/>'


def _status_text(tl: Timeline, agent: str, state: str, t: float) -> str:
    if state == "unused":
        return "not used for this question" if agent != "lead" else "fixed code path, no lead"
    if state == "idle":
        return "not started"
    if state == "delegating":
        return "waiting for its team"
    if state == "done":
        return "finished"
    call = last_call(tl, agent, t)
    if call and agent in ANALYSTS:
        return _short(f"running · {call.server}.{call.tool}", 30)
    return "running"


def graph_svg(tl: Timeline, t: float) -> str:
    parts = [f'<svg {SVG_OPEN} class="ag-svg" viewBox="0 0 900 470" role="img" aria-label="Agents and what each is doing">'
             f"<style>{SVG_CSS}</style>"]
    states = {agent: state_at(tl, agent, t) for agent in POS}
    for agent in SUB_AGENTS:  # spokes first, so the boxes sit on top
        parts.append(_edge(POS["lead"], POS[agent], states[agent] == "running"))
    for agent, server in SERVER_OF.items():
        parts.append(_edge(POS[agent], SERVER_POS[server], server_active(tl, server, t)))

    for server, (x, y) in SERVER_POS.items():
        agent = next(a for a, s in SERVER_OF.items() if s == server)
        unused = states[agent] == "unused"
        calls = sum(1 for c in tl.calls if c.server == server and c.start <= t)
        cls = "unused" if unused else ("active" if server_active(tl, server, t) else "idle")
        label = "data server" if not calls else f"{calls} call{'s' if calls != 1 else ''}"
        parts.append(
            f'<g class="ag-server {cls}"><rect x="{x - SERVER_W // 2}" y="{y - SERVER_H // 2}" width="{SERVER_W}" '
            f'height="{SERVER_H}" rx="8"/><text class="s1" x="{x}" y="{y - 3}" text-anchor="middle">{html.escape(server)}</text>'
            f'<text class="s2" x="{x}" y="{y + 11}" text-anchor="middle">{html.escape(label)}</text></g>')

    for agent, (x, y) in POS.items():
        state = states[agent]
        block = recent_block(tl, agent, t)
        waves = waves_started(tl, agent, t)
        cls = f"{state}{' blocked' if block else ''}"
        name = "lead" if not (agent == "lead" and tl.solo) else "code"
        parts.append(
            f'<g class="ag-node {cls}"><rect x="{x - NODE_W // 2}" y="{y - NODE_H // 2}" width="{NODE_W}" height="{NODE_H}" rx="12"/>'
            f'<text class="n1" x="{x}" y="{y - 14}" text-anchor="middle">{html.escape(name if agent == "lead" else agent)}</text>'
            f'<text class="n2" x="{x}" y="{y + 2}" text-anchor="middle">{html.escape(ROLE[agent])}</text>'
            f'<text class="n3" x="{x}" y="{y + 19}" text-anchor="middle">{html.escape(_status_text(tl, agent, state, t))}</text>')
        if waves > 1:
            parts.append(f'<text class="wave" x="{x + NODE_W // 2 - 8}" y="{y - NODE_H // 2 + 14}" text-anchor="end">wave {waves}</text>')
        if block:
            parts.append(f'<text class="warn" x="{x}" y="{y + NODE_H // 2 + 15}" text-anchor="middle">'
                         f'blocked · {html.escape(_short(block, 36))}</text>')
        parts.append("</g>")
    parts.append("</svg>")
    return "".join(parts)


def _ticks(duration: float) -> list[float]:
    step = next(s for s in (2, 5, 10, 15, 20, 30, 60, 120, 300) if duration / s <= 10)
    return [float(v) for v in range(0, int(duration) + 1, step)]


def gantt_svg(tl: Timeline, t: float) -> str:
    rows = ["lead", *SUB_AGENTS]
    left, right, top, row_h = 132, 20, 22, 30  # `top` leaves room for the time label above the rows
    width, plot = 900, 900 - 132 - 20
    height = top + row_h * len(rows) + 30
    scale = lambda s: left + plot * min(max(s, 0.0), tl.duration) / tl.duration  # noqa: E731
    parts = [f'<svg {SVG_OPEN} class="ag-svg ag-gantt" viewBox="0 0 {width} {height}" role="img" '
             f'aria-label="Timeline of agent activity"><style>{SVG_CSS}</style>']
    for tick in _ticks(tl.duration):
        parts.append(f'<line class="grid" x1="{scale(tick):.1f}" y1="{top}" x2="{scale(tick):.1f}" y2="{height - 26}"/>'
                     f'<text x="{scale(tick):.1f}" y="{height - 10}" text-anchor="middle">{tick:g}s</text>')

    def bar(y, start, stop, color, opacity=1.0, outline=False):
        stop = tl.duration if stop is None else stop
        w = max(scale(stop) - scale(start), 2.0)
        style = f'fill="{"#FFFFFF" if outline else color}" stroke="{color}" stroke-width="{2 if outline else 0}"'
        return (f'<rect x="{scale(start):.1f}" y="{y + 5}" width="{w:.1f}" height="{row_h - 14}" rx="4" {style} '
                f'opacity="{opacity}"/>')

    for i, agent in enumerate(rows):
        y = top + i * row_h
        parts.append(f'<text class="row-label" x="{left - 10}" y="{y + row_h / 2 + 4}" text-anchor="end">{html.escape(agent)}</text>')
        segments = []  # (start, stop, style) with style "run" or "wait"
        if agent == "lead":
            if not tl.solo:
                points = sorted({0.0, tl.end if tl.end is not None else tl.duration,
                                 *[v for a in SUB_AGENTS for s, e in tl.intervals.get(a, []) for v in (s, e) if v is not None]})
                for a, b in zip(points, points[1:]):
                    mid = (a + b) / 2
                    segments.append((a, b, "wait" if any(_running(tl.intervals.get(x, []), mid) for x in SUB_AGENTS) else "run"))
        else:
            segments = [(s, e, "run") for s, e in tl.intervals.get(agent, [])]
        for start, stop, style in segments:
            outline = style == "wait"
            parts.append(bar(y, start, stop, COLORS[agent], 0.18, outline))  # the whole bar, faint
            if start < t:  # the part already played
                parts.append(bar(y, start, min(stop if stop is not None else t, t), COLORS[agent], 1.0, outline))
        for call in (c for c in tl.calls if c.agent == agent and c.start <= t):
            end = call.stop if call.stop is not None else t
            parts.append(f'<rect x="{scale(call.start):.1f}" y="{y + 9}" width="{max(scale(end) - scale(call.start), 3):.1f}" '
                         f'height="{row_h - 22}" rx="2" fill="#0F1111"><title>{html.escape(call.server + "." + call.tool)}</title></rect>')
        for when, who, reason in tl.blocks:
            if who == agent and when <= t:
                parts.append(f'<text x="{scale(when):.1f}" y="{y + row_h / 2 + 5}" text-anchor="middle" fill="#B12704" '
                             f'font-weight="700">×<title>{html.escape(reason)}</title></text>')
    cx = scale(t)
    parts.append(f'<line class="cursor" x1="{cx:.1f}" y1="{top}" x2="{cx:.1f}" y2="{height - 26}"/>')
    label_x = min(max(cx, left + 30), width - 40)
    parts.append(f'<text class="cursor-label" x="{label_x:.1f}" y="{top - 8}" text-anchor="middle">{min(t, tl.duration):.1f}s</text>')
    parts.append("</svg>")
    return "".join(parts)


def legend_html() -> str:
    items = [("#FFF1D6", "running now (pulsing outline)"), ("#FFF8EA", "lead waiting for its team"),
             ("#232F3E", "finished"), ("#F7F8F8", "not started or not used"), ("#0F1111", "data call"),
             ("#B12704", "blocked by a rule")]
    chips = "".join(f'<span><i style="background:{c};border:1px solid #A6A6A6"></i>{html.escape(label)}</span>' for c, label in items)
    return f'<div class="ag-legend">{chips}</div>'


def _image(svg: str, alt: str) -> str:
    data = base64.b64encode(svg.encode("utf-8")).decode("ascii")
    return f'<img class="ag-img" alt="{html.escape(alt)}" src="data:image/svg+xml;base64,{data}"/>'


def chart_html(tl: Timeline, t: float) -> str:
    """The whole panel at time `t`: the web, the timeline under it, and a key."""
    return (f'<div class="ag-wrap">{_image(graph_svg(tl, t), "Agents and what each is doing")}'
            f'{_image(gantt_svg(tl, t), "Timeline of agent activity")}{legend_html()}</div>')
