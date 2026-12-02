"""The whole orchestrator against a scripted local API: real SDK, CLI, hooks and MCP servers.

Wiring only. The agents follow the script below, including deliberate rule-breaking attempts that
the guards must stop.
"""
import asyncio
import json
import re
from pathlib import Path

import pytest

from mcp_servers.common import db
from orchestrator import main
from orchestrator.agents import SERVER_TOOLS, SUBAGENTS, tool_names
from orchestrator.tracing import lead_mcp_calls, load_trace, spawned
from tests.fake_api import USAGE_IN, USAGE_OUT, FakeAPI, say, tool

pytestmark = pytest.mark.skipif(not (db.db_path().is_file() and db.derived_path().is_file()),
                                reason="source database or pipeline output not available")

QUESTION = "What were the top 3 Electronics complaint themes in Q4 2022?"
SECRET_PATH = str(db.V2_DIR.parent / ".env")


def run_dir_from(request) -> str:
    system = "\n".join(b.get("text", "") for b in request["system"])
    match = re.search(r"([A-Za-z]:\\[^<>\"\n]*?\d{8}-\d{6}-[0-9a-f]{6})", system)  # paths may hold spaces
    return match.group(1)


def findings(role, claims, caveat):
    return json.dumps({"role": role, "question": QUESTION, "claims": claims,
                       "caveats": ["Reviews end 2023-03-20.", caveat], "open_questions": []})


def script(role, turn, request):
    run = run_dir_from(request)
    spawn = "Agent" if any(t["name"] == "Agent" for t in request["tools"]) else "Task"

    def start(kind, **extra):
        return tool(spawn, subagent_type=kind, description=f"run {kind}", prompt="OBJECTIVE: test", **extra)

    if role == "lead":
        steps = [
            [tool("mcp__duckdb__list_tables"), tool("Read", file_path=SECRET_PATH)],  # both must be denied
            [tool("Write", file_path=str(Path(run) / "plan.md"), content="class: deep_dive\n")],
            [start("sql-analyst", model="opus"), start("voc-analyst"), start("trend-analyst"),
             start("general-purpose")],
            [start("narrative-writer")],
        ]
        return steps[turn] if turn < len(steps) else [say(f"Done. {Path(run) / 'one_pager.md'}")]
    q4 = {"category": "electronics", "start": "2022-10-01", "end": "2022-12-31"}

    def write_findings(claim, evidence):
        claims = [{"claim": claim, "evidence": evidence, "type": "finding"}]
        return [tool("Write", file_path=str(Path(run) / f"{role}_findings.json"),
                     content=findings(role, claims, "Non-random sample."))]

    if role == "sql-analyst":
        steps = [
            [tool("mcp__duckdb__get_category_kpis", **q4)],
            write_findings("13507 Electronics reviews in Q4 2022", "get_category_kpis"),
        ]
    elif role == "voc-analyst":
        steps = [
            [tool("mcp__reviews__get_complaint_clusters", **q4, limit=3)],
            [tool("mcp__reviews__get_cluster_quotes", **q4, cluster_id=0, limit=2)],
            [tool("mcp__duckdb__list_tables")],  # another analyst's server: must not work
            write_findings("1856 reviews with 1-2 stars in Q4 2022", "get_complaint_clusters"),
        ]
    elif role == "trend-analyst":
        steps = [
            [tool("mcp__trends__yoy", **q4)],
            [tool("mcp__duckdb__list_tables")],  # another analyst's server: must not work
            write_findings("13507 reviews in Q4 2022 against 11033 a year earlier", "yoy"),
        ]
    else:
        steps = [
            [tool("mcp__duckdb__list_tables")],  # writer has no MCP: must not work
            [tool("Write", file_path=str(Path(run) / "sql-analyst_findings.json"), content="{}")],  # not its file
            [tool("Glob", pattern="*_findings.json", path=run)],
            [tool("Read", file_path=str(Path(run) / "sql-analyst_findings.json"))],
            [tool("Write", file_path=str(Path(run) / "one_pager.md"), content="## Headline\nScripted.\n")],
        ]
    return steps[turn] if turn < len(steps) else [say("Findings written.")]


@pytest.fixture(scope="module")
def outcome(tmp_path_factory):
    runs = tmp_path_factory.mktemp("runs")
    with FakeAPI(script) as api:
        env = {"ANTHROPIC_BASE_URL": api.url, "NO_PROXY": "127.0.0.1,localhost",
               "HTTP_PROXY": "", "HTTPS_PROXY": ""}
        kwargs = dict(api_key="sk-ant-offline-test", runs_dir=runs, extra_ledgers=(), extra_env=env)
        result = asyncio.run(asyncio.wait_for(main.run_question(QUESTION, "cheap", **kwargs), 240))
        calls_after_first = len(api.requests)
        again = asyncio.run(main.run_question(QUESTION, "cheap", **kwargs))
    trace = load_trace(Path(result["run_dir"]) / "trace.jsonl")
    return {"result": result, "again": again, "api": api, "trace": trace, "runs": runs,
            "calls_after_first": calls_after_first}


def offered(api, role) -> set[str]:
    return set().union(*(set(r["tools"]) for r in api.requests if r["role"] == role))


def denied(trace, agent_type, tool_name):
    return [e for e in trace if e["event"] == "pre_tool_use" and e["agent_type"] == agent_type
            and e["tool_name"] == tool_name and e["decision"] == "deny"]


def test_run_succeeds(outcome):
    result = outcome["result"]
    assert (result["status"], result["error"], result["problems"]) == ("ok", None, [])
    assert (Path(result["run_dir"]) / "one_pager.md").is_file()
    assert (Path(result["run_dir"]) / "plan.md").is_file()


def test_all_four_subagents_ran_and_analysts_overlapped(outcome):
    trace = outcome["trace"]
    assert sorted(spawned(trace)) == sorted(SUBAGENTS)
    starts = {e["agent_type"]: e["ts"] for e in trace if e["event"] == "subagent_start"}
    stops = {e["agent_type"]: e["ts"] for e in trace if e["event"] == "subagent_stop"}
    analysts = ("sql-analyst", "voc-analyst", "trend-analyst")
    assert max(starts[a] for a in analysts) < min(stops[a] for a in analysts)


def test_lead_made_no_mcp_calls(outcome):
    assert lead_mcp_calls(outcome["trace"]) == []
    results = [r for r in outcome["api"].tool_results if r["role"] == "lead"]
    assert not any("row_count" in r["text"] for r in results)


def test_lead_cannot_read_outside_run_dir(outcome):
    results = [r for r in outcome["api"].tool_results if r["role"] == "lead"]
    assert not any("ANTHROPIC_API_KEY" in r["text"] for r in results)
    assert any(r["is_error"] for r in results)


def test_unknown_subagent_type_never_starts(outcome):
    assert "general-purpose" not in {e.get("agent_type") for e in outcome["trace"] if e["event"] == "subagent_start"}


def test_tool_calls_are_attributed_to_the_right_agent(outcome):
    used = {(e["agent_type"], e["tool_name"]) for e in outcome["trace"]
            if e["event"] == "post_tool_use" and e["tool_name"].startswith("mcp__")}
    assert used == {("sql-analyst", "mcp__duckdb__get_category_kpis"),
                    ("voc-analyst", "mcp__reviews__get_complaint_clusters"),
                    ("voc-analyst", "mcp__reviews__get_cluster_quotes"),
                    ("trend-analyst", "mcp__trends__yoy")}


@pytest.mark.parametrize("role,expected", [
    ("sql-analyst", '"review_count":13507'), ("voc-analyst", '"low_star_reviews":1856'),
    ("voc-analyst", '"quotes":[{'), ("trend-analyst", '"current":13507,"previous":11033')])
def test_real_data_reached_each_analyst(outcome, role, expected):
    texts = [r["text"] for r in outcome["api"].tool_results if r["role"] == role]
    assert any(expected in t for t in texts)


@pytest.mark.parametrize("role,server", [("sql-analyst", "duckdb"), ("voc-analyst", "reviews"),
                                         ("trend-analyst", "trends")])
def test_each_analyst_is_offered_only_its_server(outcome, role, server):
    assert offered(outcome["api"], role) == {*tool_names(server), "Write"}


def test_writer_is_offered_no_mcp_tools(outcome):
    assert offered(outcome["api"], "narrative-writer") == {"Read", "Glob", "Write"}


def test_lead_is_offered_no_shell_or_web_tools(outcome):
    builtins = {t for t in offered(outcome["api"], "lead") if not t.startswith("mcp__")}
    assert builtins <= {"Agent", "Task", "Read", "Write", "Glob"}
    assert builtins & {"Agent", "Task"}


def test_writer_could_not_overwrite_findings(outcome):
    assert denied(outcome["trace"], "narrative-writer", "Write")


def test_every_request_used_haiku_even_when_the_lead_asked_for_opus(outcome):
    assert {r["model"] for r in outcome["api"].requests} == {main.HAIKU}


def test_cost_is_reported_and_booked(outcome):
    result = outcome["result"]
    assert result["total_cost_usd"] is not None and result["total_cost_usd"] > 0
    assert main.total_spend([outcome["runs"] / "spend.jsonl"]) == pytest.approx(result["total_cost_usd"], abs=1e-5)


def test_cli_cost_estimate_matches_haiku_pricing(outcome):
    """The per-run cap is only meaningful if the CLI prices the model correctly."""
    n = outcome["calls_after_first"]
    expected = n * (USAGE_IN * 0.10 + USAGE_OUT * 0.50) / 1_000_000
    assert outcome["result"]["total_cost_usd"] == pytest.approx(expected, rel=0.25)


def test_successful_run_is_reused_without_new_requests(outcome):
    assert outcome["again"]["cached"] is True
    assert outcome["again"]["run_id"] == outcome["result"]["run_id"]
    assert len(outcome["api"].requests) == outcome["calls_after_first"]


def offline_run(tmp_path, tier, run_script=script, **fake_kwargs):
    with FakeAPI(run_script, **fake_kwargs) as api:
        env = {"ANTHROPIC_BASE_URL": api.url, "NO_PROXY": "127.0.0.1,localhost",
               "HTTP_PROXY": "", "HTTPS_PROXY": ""}
        result = asyncio.run(asyncio.wait_for(main.run_question(
            QUESTION, tier, "sk-ant-offline-test", runs_dir=tmp_path, extra_ledgers=(), extra_env=env), 240))
    return result, api


def test_demo_tier_uses_the_intended_model_per_role(tmp_path):
    """The scripted lead asks for opus on sql-analyst; the tier's model must win."""
    result, api = offline_run(tmp_path, "demo")
    assert result["status"] == "ok"
    used = {role: {r["model"] for r in api.requests if r["role"] == role}
            for role in ("lead", *SUBAGENTS)}
    assert used == {role: {model} for role, model in main.MODEL_TIERS["demo"].items()}
    price = {main.OPUS: (4.00, 20.00), main.SONNET: (2.00, 10.00), main.HAIKU: (0.10, 0.50)}
    expected = sum(USAGE_IN * price[r["model"]][0] + USAGE_OUT * price[r["model"]][1]
                   for r in api.requests) / 1_000_000
    assert result["total_cost_usd"] == pytest.approx(expected, rel=0.25)


@pytest.mark.parametrize("expensive_role", ["lead", "sql-analyst"])
def test_run_budget_cap_stops_a_runaway(tmp_path, expensive_role):
    cap = main.RUN_BUDGET_USD["cheap"]
    huge = int(cap * 3 / 0.10 * 1_000_000)  # one reply costs at least three times the cap

    def looping(role, turn, request):  # the sql-analyst would go on for 30 turns
        if role == "sql-analyst":
            return [tool("mcp__duckdb__list_tables")] if turn < 30 else [say("done")]
        return script(role, turn, request)

    result, api = offline_run(tmp_path, "cheap", looping,
                              input_tokens=lambda role: huge if role == expensive_role else USAGE_IN)
    assert result["status"] == "error" and result["subtype"] == "error_max_budget_usd"
    assert not (Path(result["run_dir"]) / "one_pager.md").exists()
    # Observed behaviour: the CLI may allow one more call by a subagent already running
    assert sum(r["role"] == expensive_role for r in api.requests) <= 2
    assert main.total_spend([tmp_path / "spend.jsonl"]) >= result["total_cost_usd"] - 1e-6 > cap
    assert main.cached_run(result["cache_key"], tmp_path) is None  # failures are never reused


def test_second_wave_and_long_page_end_to_end(tmp_path):
    """The failure found in the first live evals: follow-up findings must be saved and readable."""
    def second_wave(role, turn, request):
        run = Path(run_dir_from(request))
        first = json.dumps(request["messages"][0])

        def save(path, content):
            return [tool("Write", file_path=str(run / path), content=content)]

        claim = {"claim": "follow-up", "evidence": "get_category_kpis", "type": "finding"}
        if role == "lead" and turn >= 3:
            spawn = "Agent" if any(t["name"] == "Agent" for t in request["tools"]) else "Task"
            steps = {3: ("sql-analyst", "OBJECTIVE: second wave"), 4: ("narrative-writer", "write")}
            if turn in steps:
                kind, prompt = steps[turn]
                return [tool(spawn, subagent_type=kind, description=kind, prompt=prompt)]
            return [say("Done.")]
        if role == "sql-analyst" and "second wave" in first:
            steps = [save("sql-analyst_findings.json", "{}"),  # would destroy the first wave: refused
                     save("sql-analyst_wave2_findings.json", findings(role, [claim], "Second wave."))]
            return steps[turn] if turn < len(steps) else [say("Saved.")]
        if role == "narrative-writer":
            steps = [[tool("Read", file_path=str(run / "sql-analyst_wave2_findings.json"))],
                     save("one_pager.md", "word " * 400),
                     save("one_pager.md", "## Headline\nShort enough.\n")]
            return steps[turn] if turn < len(steps) else [say("Written.")]
        return script(role, turn, request)

    result, api = offline_run(tmp_path, "cheap", second_wave)
    run = Path(result["run_dir"])
    assert (result["status"], result["problems"]) == ("ok", [])
    kept = json.loads((run / "sql-analyst_findings.json").read_text(encoding="utf-8"))
    assert "13507" in kept["claims"][0]["claim"]
    assert (run / "sql-analyst_wave2_findings.json").is_file()
    assert (run / "one_pager.md").read_text(encoding="utf-8") == "## Headline\nShort enough.\n"
    trace = load_trace(run / "trace.jsonl")
    refused = [r for r in api.tool_results if r["role"] == "sql-analyst" and r["is_error"]]
    assert refused and "has not been read" in refused[0]["text"]  # the CLI protects the first file
    assert denied(trace, "narrative-writer", "Write")  # the over-long page
    assert any("follow-up" in r["text"] for r in api.tool_results if r["role"] == "narrative-writer")


def test_server_tool_list_is_current():
    assert set(SERVER_TOOLS) == {"duckdb", "reviews", "trends"}
