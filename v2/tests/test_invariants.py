"""Invariants checked by parsing trace.jsonl, plus the guard rules that uphold them."""
import anyio
import pytest

from orchestrator.agents import load_prompt
from orchestrator.main import RUNS_DIR
from orchestrator.templates import TEMPLATES
from orchestrator.tracing import LEAD, Tracer, lead_mcp_calls, load_trace, spawned

RECORDED = sorted(RUNS_DIR.glob("*/trace.jsonl"))


@pytest.mark.parametrize("trace", RECORDED or [None], ids=lambda p: p.parent.name if p else "no-recorded-runs")
def test_lead_never_called_mcp_in_recorded_runs(trace):
    if trace is None:
        pytest.skip("no live runs recorded under runs\\ yet")
    assert lead_mcp_calls(load_trace(trace)) == []


def hook(tracer, tool_name, tool_input=None, agent=None, agent_id="id-1"):
    data = {"tool_name": tool_name, "tool_input": tool_input or {}}
    if agent:
        data.update(agent_id=agent_id, agent_type=agent)
    return anyio.run(tracer.pre_tool_use, data, "toolu_1", None)


def is_denied(output):
    return output.get("hookSpecificOutput", {}).get("permissionDecision") == "deny"


def write_plan(tracer, name="deep_dive"):
    """The lead writes the plan through the hook, then the file exists as it would after the tool ran."""
    path = tracer.run_dir / "plan.md"
    out = hook(tracer, "Write", {"file_path": str(path), "content": f"class: {name}\nwindow\n"})
    if not is_denied(out):
        path.write_text(f"class: {name}\n", encoding="utf-8")
    return out


@pytest.fixture
def tracer(tmp_path):
    return Tracer(tmp_path)


# ---------------------------------------------------------------------- MCP
def test_lead_mcp_is_denied_and_does_not_count(tracer):
    assert is_denied(hook(tracer, "mcp__duckdb__run_sql"))
    events = load_trace(tracer.path)
    assert lead_mcp_calls(events) == [] and len(lead_mcp_calls(events, include_denied=True)) == 1


def test_checker_catches_an_executed_lead_call(tracer):
    tracer.log("post_tool_use", agent_id=None, agent_type=LEAD, tool_name="mcp__duckdb__run_sql")
    assert len(lead_mcp_calls(load_trace(tracer.path))) == 1


@pytest.mark.parametrize("agent,tool,allowed", [
    ("sql-analyst", "mcp__duckdb__run_sql", True),
    ("voc-analyst", "mcp__reviews__search_reviews", True),
    ("trend-analyst", "mcp__trends__yoy", True),
    ("sql-analyst", "mcp__reviews__search_reviews", False),
    ("trend-analyst", "mcp__duckdb__run_sql", False),
    ("narrative-writer", "mcp__duckdb__run_sql", False),
    ("general-purpose", "mcp__duckdb__run_sql", False),
])
def test_server_scoping(tracer, agent, tool, allowed):
    assert is_denied(hook(tracer, tool, agent=agent)) is not allowed


@pytest.mark.parametrize("name", TEMPLATES)
def test_tool_budget_is_per_agent(tmp_path, name):
    tracer = Tracer(tmp_path, TEMPLATES[name])
    limit = TEMPLATES[name].max_tool_calls
    calls = [is_denied(hook(tracer, "mcp__trends__yoy", agent="trend-analyst", agent_id="a"))
             for _ in range(limit + 2)]
    assert calls == [False] * limit + [True, True]
    assert not is_denied(hook(tracer, "mcp__trends__yoy", agent="trend-analyst", agent_id="b"))
    assert not is_denied(hook(tracer, "Write", {"file_path": str(tmp_path / "trend-analyst_findings.json")},
                              agent="trend-analyst", agent_id="a"))


# ------------------------------------------------------------------ routing
def test_nothing_starts_before_the_plan(tracer):
    assert is_denied(hook(tracer, "Agent", {"subagent_type": "sql-analyst"}))
    assert not is_denied(write_plan(tracer))
    assert not is_denied(hook(tracer, "Agent", {"subagent_type": "sql-analyst"}))


@pytest.mark.parametrize("content", ["", "# Plan\nclass: deep_dive", "class: quarterly_review", "deep_dive"])
def test_plan_must_name_a_class_on_its_first_line(tracer, content):
    assert is_denied(hook(tracer, "Write", {"file_path": str(tracer.run_dir / "plan.md"), "content": content}))
    assert tracer.template is None


def test_plan_fixes_the_template(tracer):
    write_plan(tracer, "monday_brief")
    assert tracer.template.name == "monday_brief"
    assert is_denied(hook(tracer, "Agent", {"subagent_type": "sql-analyst"}))  # not a monday_brief analyst
    assert not is_denied(hook(tracer, "Agent", {"subagent_type": "voc-analyst"}))
    assert is_denied(write_plan(tracer, "deep_dive"))  # no re-routing once agents have started


def test_assigned_template_cannot_be_changed(tmp_path):
    tracer = Tracer(tmp_path, TEMPLATES["ceo_slide"])
    assert is_denied(write_plan(tracer, "deep_dive"))
    assert not is_denied(write_plan(tracer, "ceo_slide"))


@pytest.mark.parametrize("name", ["Agent", "Task"])
def test_spawn_rules_apply_to_both_tool_names(tracer, name):
    write_plan(tracer)
    assert hook(tracer, name, {"subagent_type": "sql-analyst", "prompt": "p"}) == {}
    assert is_denied(hook(tracer, name, {"subagent_type": "general-purpose"}))
    assert is_denied(hook(tracer, name, {"subagent_type": "sql-analyst"}, agent="sql-analyst"))
    assert spawned(load_trace(tracer.path)) == ["sql-analyst"]


@pytest.mark.parametrize("name,waves", [("monday_brief", 1), ("deep_dive", 2)])
def test_waves_follow_the_template(tracer, name, waves):
    write_plan(tracer, name)
    ask = {"subagent_type": "voc-analyst"}
    assert [is_denied(hook(tracer, "Agent", ask)) for _ in range(3)] == [False] * waves + [True] * (3 - waves)


def test_lead_cannot_choose_models(tracer):
    write_plan(tracer)
    out = hook(tracer, "Agent", {"subagent_type": "sql-analyst", "prompt": "p", "model": "opus",
                                 "run_in_background": True})
    assert out["hookSpecificOutput"]["updatedInput"] == {"subagent_type": "sql-analyst", "prompt": "p"}


# -------------------------------------------------------------------- files
@pytest.mark.parametrize("tool", ["Bash", "Edit", "WebFetch", "WebSearch", "PowerShell"])
def test_other_tools_are_denied(tracer, tool):
    assert is_denied(hook(tracer, tool))
    assert is_denied(hook(tracer, tool, agent="sql-analyst"))


@pytest.mark.parametrize("tool_input", [
    {"file_path": "C:\\ba-agent\\.env"}, {"file_path": "..\\..\\.env"}, {"pattern": "C:\\ba-agent\\*"},
    {"pattern": "..\\..\\*"}, {"path": "C:\\ba-agent", "pattern": "*"},
])
def test_file_tools_stay_inside_the_run_directory(tracer, tool_input):
    assert is_denied(hook(tracer, "Glob" if "pattern" in tool_input else "Read", tool_input))


@pytest.mark.parametrize("name,allowed", [
    ("plan.md", True), ("one_pager.md", True), ("voc-analyst_findings.json", True),
    ("voc-analyst_wave2_findings.json", True), ("voc-analyst_followup.json", False),
    ("trace.jsonl", False), ("result.json", False), ("cli_stderr.log", False), ("judge.json", False),
])
def test_writer_reads_findings_never_raw_tool_output(tracer, name, allowed):
    out = hook(tracer, "Read", {"file_path": str(tracer.run_dir / name)}, agent="narrative-writer")
    assert is_denied(out) is not allowed


@pytest.mark.parametrize("agent,name,allowed", [
    (None, "plan.md", True), (None, "one_pager.md", False), (None, "sql-analyst_findings.json", False),
    ("sql-analyst", "sql-analyst_findings.json", True), ("sql-analyst", "voc-analyst_findings.json", False),
    ("narrative-writer", "one_pager.md", True), ("narrative-writer", "sql-analyst_findings.json", False),
    ("sql-analyst", "sub\\sql-analyst_findings.json", False),
    ("sql-analyst", "sql-analyst_wave2_findings.json", True),
    ("sql-analyst", "voc-analyst_wave2_findings.json", False),
    ("sql-analyst", "sql-analyst_findings_connectivity.json", False),
    ("sql-analyst", "sql-analyst_wave3_findings.json", False),
    (None, "sql-analyst_wave2_notes.md", False),
])
def test_each_agent_writes_only_its_own_file(tracer, agent, name, allowed):
    out = hook(tracer, "Write", {"file_path": str(tracer.run_dir / name), "content": "class: deep_dive"},
               agent=agent)
    assert is_denied(out) is not allowed


def test_long_page_is_sent_back_a_limited_number_of_times(tracer):
    page = lambda words: hook(tracer, "Write",  # noqa: E731
                              {"file_path": str(tracer.run_dir / "one_pager.md"), "content": "word " * words},
                              agent="narrative-writer")
    assert not is_denied(page(350))
    out = page(351)
    assert is_denied(out) and "351 words" in out["hookSpecificOutput"]["permissionDecisionReason"]
    assert [is_denied(page(500)) for _ in range(4)] == [True, True, False, False]


@pytest.mark.parametrize("name", TEMPLATES)
def test_writer_waits_for_every_analyst_of_the_template(tmp_path, name):
    tracer = Tracer(tmp_path)
    write_plan(tracer, name)
    writer = {"subagent_type": "narrative-writer"}
    for analyst in TEMPLATES[name].analysts:
        refused = hook(tracer, "Agent", writer)
        assert is_denied(refused) and analyst in refused["hookSpecificOutput"]["permissionDecisionReason"]
        assert not is_denied(hook(tracer, "Agent", {"subagent_type": analyst}))
    assert not is_denied(hook(tracer, "Agent", writer))


def test_lead_prompt_explains_how_to_route_and_the_second_wave(tmp_path):
    prompt = load_prompt("lead.md", tmp_path)
    assert "Use deep_dive when no other class clearly fits" in prompt
    assert "_wave2_findings.json" in prompt and "no numbers" in prompt
    for filename in ("sql_analyst.md", "voc_analyst.md", "trend_analyst.md"):
        assert "_wave2_findings.json" in load_prompt(filename, tmp_path)


def test_priorities_need_rates_not_just_counts(tmp_path):
    assert "its count, its base and its rate" in " ".join(load_prompt("sql_analyst.md", tmp_path).split())
    writer = " ".join(load_prompt("narrative_writer.md", tmp_path).split())
    assert "Never choose or rank a priority on a count alone" in writer and "overall rate" in writer


def test_solo_role_is_not_treated_as_the_lead(tmp_path):
    tracer = Tracer(tmp_path, TEMPLATES["deep_dive"], solo_role="sql-analyst")
    assert not is_denied(hook(tracer, "mcp__duckdb__run_sql"))
    assert is_denied(hook(tracer, "mcp__reviews__search_reviews"))
    assert is_denied(hook(tracer, "Agent", {"subagent_type": "voc-analyst"}))
    assert lead_mcp_calls(load_trace(tracer.path)) == []
