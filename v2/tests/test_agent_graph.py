"""The agent web: timeline from trace events, states over time, and the SVG it draws."""
import base64
import re
import xml.etree.ElementTree as ET

import pytest

from app import agent_graph as g

ALL = ("sql-analyst", "voc-analyst", "trend-analyst")


def stamp(t: float) -> str:
    whole = int(t)
    return f"2026-12-01T10:{whole // 60:02d}:{whole % 60 + (t - whole):06.3f}"


def ev(t, event, agent=None, **fields):
    return {"ts": stamp(t), "event": event, "agent_type": agent, **fields}


def call(t0, t1, agent, tool, call_id, **extra):
    return [ev(t0, "pre_tool_use", agent, tool_name=tool, tool_use_id=call_id, decision="allow", **extra),
            ev(t1, "post_tool_use", agent, tool_name=tool, tool_use_id=call_id)]


def run_events(skip_trend=False):
    events = [ev(0, "run_start"), ev(8, "pre_tool_use", "lead", tool_name="Agent", decision="allow",
                                    tool_input={"subagent_type": "sql-analyst"}),
              ev(9, "subagent_start", "sql-analyst"), ev(9, "subagent_start", "voc-analyst")]
    if not skip_trend:
        events.append(ev(10, "subagent_start", "trend-analyst"))
    events += call(11, 11.3, "sql-analyst", "mcp__duckdb__run_sql", "a")
    events.append(ev(12, "pre_tool_use", "lead", tool_name="mcp__duckdb__list_tables", decision="deny",
                     reason="The lead never calls MCP tools. Delegate this to an analyst subagent."))
    events += [ev(20, "subagent_stop", "sql-analyst"), ev(22, "subagent_stop", "voc-analyst")]
    if not skip_trend:
        events.append(ev(23, "subagent_stop", "trend-analyst"))
    events += [ev(24, "subagent_start", "sql-analyst"), ev(30, "subagent_stop", "sql-analyst"),
               ev(31, "subagent_start", "narrative-writer"), ev(40, "subagent_stop", "narrative-writer"),
               ev(42, "run_end", status="ok")]
    return events


@pytest.fixture
def tl():
    return g.build_timeline(run_events(), planned=ALL)


def test_timeline_intervals_calls_and_blocks(tl):
    assert (tl.duration, tl.end) == (42.0, 42.0)
    assert tl.intervals["sql-analyst"] == [[9.0, 20.0], [24.0, 30.0]]
    assert [(c.agent, c.server, c.tool, c.start, c.stop) for c in tl.calls] == \
        [("sql-analyst", "duckdb", "run_sql", 11.0, pytest.approx(11.3))]
    assert len(tl.blocks) == 1 and tl.blocks[0][1] == "lead"


@pytest.mark.parametrize("t,expected", [
    (0.5, "running"), (8.9, "running"), (10, "delegating"), (23.5, "running"), (25, "delegating"),
    (35, "delegating"), (41, "running"), (42, "done"), (60, "done")])
def test_lead_runs_between_delegations_and_waits_while_its_team_works(tl, t, expected):
    assert g.state_at(tl, "lead", t) == expected


@pytest.mark.parametrize("agent,t,expected", [
    ("sql-analyst", 5, "idle"), ("sql-analyst", 15, "running"), ("sql-analyst", 21, "done"),
    ("sql-analyst", 25, "running"), ("sql-analyst", 31, "done"),
    ("narrative-writer", 20, "idle"), ("narrative-writer", 35, "running"), ("narrative-writer", 41, "done")])
def test_subagent_states(tl, agent, t, expected):
    assert g.state_at(tl, agent, t) == expected


def test_second_wave_is_counted(tl):
    assert [g.waves_started(tl, "sql-analyst", t) for t in (5, 15, 25)] == [0, 1, 2]


def test_analysts_the_class_does_not_use_are_marked_unused():
    only_voc = g.build_timeline(run_events(skip_trend=True), planned=("voc-analyst", "sql-analyst"))
    assert g.state_at(only_voc, "trend-analyst", 15) == "unused"
    assert g.state_at(g.build_timeline(run_events(skip_trend=True), planned=ALL), "trend-analyst", 15) == "idle"
    assert g.state_at(g.build_timeline(run_events(skip_trend=True)), "trend-analyst", 15) == "idle"  # class unknown


def test_server_lights_up_for_a_call_and_stays_visible_briefly(tl):
    assert g.server_active(tl, "duckdb", 11.1)
    assert g.server_active(tl, "duckdb", 11.7)  # a 0.3 s call stays visible for 0.8 s
    assert not g.server_active(tl, "duckdb", 11.9)
    assert not g.server_active(tl, "reviews", 11.1)


def test_blocks_are_marked_for_a_few_seconds(tl):
    assert g.recent_block(tl, "lead", 12.5).startswith("list_tables: The lead never calls MCP tools")
    assert g.recent_block(tl, "lead", 16) is None and g.recent_block(tl, "lead", 11.9) is None


def test_live_run_has_no_end_and_uses_the_clock():
    live = g.build_timeline(run_events()[:-1], planned=ALL, now=44.5)
    assert live.end is None and live.duration == 44.5
    assert g.state_at(live, "lead", 44.5) == "running"


def test_times_stay_right_across_midnight():
    events = [{"ts": "2026-12-01T23:59:59.000", "event": "run_start"},
              {"ts": "2026-12-02T00:00:02.000", "event": "subagent_start", "agent_type": "voc-analyst"}]
    assert g.build_timeline(events).intervals["voc-analyst"] == [[3.0, None]]


def test_fanout_has_no_lead():
    events = [ev(0, "run_start"), ev(1, "fanout_start", "voc-analyst"), ev(5, "fanout_stop", "voc-analyst"),
              ev(6, "run_end", status="ok")]
    fan = g.build_timeline(events)
    assert fan.solo and g.state_at(fan, "lead", 3) == "unused" and g.state_at(fan, "voc-analyst", 3) == "running"
    assert ">code<" in g.graph_svg(fan, 3)


# ------------------------------------------------------------------ drawing
def parse(svg: str):
    return ET.fromstring(svg)  # raises if the markup is malformed


@pytest.mark.parametrize("t", [0, 11.1, 12.5, 25, 42])
def test_svgs_are_well_formed_and_self_contained(tl, t):
    for svg in (g.graph_svg(tl, t), g.gantt_svg(tl, t)):
        parse(svg)
        assert svg.startswith(f"<svg {g.SVG_OPEN}")
        assert "<style>" in svg  # an embedded image cannot see the page's styles
        assert "http" not in svg.replace(g.SVG_OPEN, "") and "<script" not in svg


def test_graph_shows_who_is_running(tl):
    mid = g.graph_svg(tl, 15)
    assert 'class="ag-node running"' in mid and "running · duckdb.run_sql" in mid
    assert mid.count('class="ag-node running"') == 3  # sql, voc, trend
    assert 'class="ag-edge on"' in mid
    assert 'class="ag-node delegating"' in mid  # the lead is waiting
    end = g.graph_svg(tl, 42)
    assert "running" not in end.replace("running ", "") and 'class="ag-node done"' in end


def test_graph_shows_waves_blocks_and_server_activity(tl):
    assert "wave 2" in g.graph_svg(tl, 25) and "wave 2" not in g.graph_svg(tl, 15)
    blocked = g.graph_svg(tl, 12.5)
    assert "blocked · list_tables" in blocked and "ag-node done blocked" not in blocked
    assert 'class="ag-server active"' in g.graph_svg(tl, 11.1)
    assert "1 call" in g.graph_svg(tl, 11.5) and "data server" in g.graph_svg(tl, 5)


def test_text_from_a_trace_cannot_inject_markup():
    events = [ev(0, "run_start"), ev(1, "subagent_start", "voc-analyst"),
              *call(2, 3, "voc-analyst", "mcp__reviews__<script>alert(1)</script>", "x"),
              ev(4, "pre_tool_use", "voc-analyst", tool_name="Write", decision="deny", reason='<img src=x onerror="y">.')]
    hostile = g.build_timeline(events, planned=ALL)
    for svg in (g.graph_svg(hostile, 4.5), g.gantt_svg(hostile, 4.5)):
        parse(svg)
        assert "<script" not in svg and "<img" not in svg
    assert "&lt;script&gt;" in g.gantt_svg(hostile, 4.5)


def test_every_box_has_a_light_fill_unless_it_is_active_or_finished():
    """An SVG rect with no fill is drawn black: the unused server box once was."""
    for selector in (".ag-node.idle rect", ".ag-node.unused rect", ".ag-node.delegating rect",
                     ".ag-server.idle rect", ".ag-server.unused rect"):
        rule = re.search(re.escape(selector) + r" \{([^}]*)\}", g.SVG_CSS)
        assert rule and "fill:" in rule.group(1), selector


def test_timeline_shows_bars_calls_and_a_cursor(tl):
    svg = g.gantt_svg(tl, 15)
    assert "15.0s" in svg and 'class="cursor"' in svg
    assert svg.count("run_sql") == 1  # the data call, as a tooltip on its tick
    for agent in ("lead", *g.SUB_AGENTS):
        assert f">{agent}<" in svg
    assert "×" in g.gantt_svg(tl, 20) and "×" not in g.gantt_svg(tl, 5)  # the block, once it has happened


def test_chart_panel_embeds_both_drawings_as_images_and_has_a_key(tl):
    panel = g.chart_html(tl, 15)
    assert "<svg" not in panel  # Streamlit would strip inline SVG
    assert 'class="ag-wrap"' in panel and "running now" in panel and "blocked by a rule" in panel
    parse(f"<div>{panel}</div>")
    images = [base64.b64decode(m).decode("utf-8") for m in re.findall(r"base64,([A-Za-z0-9+/=]+)", panel)]
    assert images == [g.graph_svg(tl, 15), g.gantt_svg(tl, 15)]


def test_a_trace_with_no_events_still_draws():
    empty = g.build_timeline([], planned=ALL)
    parse(g.graph_svg(empty, 0))
    parse(g.gantt_svg(empty, 0))
