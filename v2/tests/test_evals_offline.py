"""The whole eval harness and the review app against the scripted local API. Wiring only."""
import asyncio
import json
import re
from pathlib import Path

import anthropic
import pytest
from streamlit.testing.v1 import AppTest

from evals import review_app, run_evals
from mcp_servers.common import db
from orchestrator import main
from orchestrator.templates import TEMPLATES
from orchestrator.tracing import load_trace, spawned
from tests.fake_api import FakeAPI, say, tool
from tests.test_e2e_offline import findings, run_dir_from

pytestmark = pytest.mark.skipif(not (db.db_path().is_file() and db.derived_path().is_file()),
                                reason="source database or pipeline output not available")
Q4 = {"category": "electronics", "start": "2022-10-01", "end": "2022-12-31"}
FIRST_CALL = {"sql-analyst": "mcp__duckdb__get_category_kpis", "voc-analyst": "mcp__reviews__sentiment_summary",
              "trend-analyst": "mcp__trends__yoy"}


def page_for(template, extra=""):
    parts = [f"## {s}\n{'There were 13507 reviews. ' if s == 'Headline' else 'Scripted. '}" for s in template.sections]
    return "\n\n".join(parts) + f"\nReview data ends 20 March 2023.{extra}\n"


def script(role, turn, request, extra=lambda template: ""):
    run = Path(run_dir_from(request))
    if role == "lead":
        system = "\n".join(b.get("text", "") for b in request["system"])
        template = TEMPLATES[re.search(r"already decided: ([a-z_]+)", system).group(1)]
        steps = [
            [tool("Write", file_path=str(run / "plan.md"), content=f"class: {template.name}\n")],
            [tool("Agent", subagent_type=a, description=a, prompt="OBJECTIVE: test") for a in template.analysts],
            [tool("Agent", subagent_type="narrative-writer", description="write", prompt="write it")],
        ]
    elif role in FIRST_CALL:
        claim = {"claim": "13507 reviews in Q4 2022", "evidence": FIRST_CALL[role], "type": "finding"}
        steps = [[tool(FIRST_CALL[role], **Q4)],
                 [tool("Write", file_path=str(run / f"{role}_findings.json"),
                       content=findings(role, [claim], "Non-random sample."))]]
    else:
        if turn == 0:
            return [tool("Read", file_path=str(run / "plan.md"))]
        name = re.search(r"class: ([a-z_]+)", json.dumps(request["messages"])).group(1)
        steps = [None, [tool("Write", file_path=str(run / "one_pager.md"),
                             content=page_for(TEMPLATES[name], extra(name)))]]
    return steps[turn] if turn < len(steps) else [say("Done.")]


def invented_number_for_deep_dive(role, turn, request):
    return script(role, turn, request, extra=lambda name: " Returns rose 42%." if name == "deep_dive" else "")


def env_for(api):
    return {"ANTHROPIC_BASE_URL": api.url, "NO_PROXY": "127.0.0.1,localhost", "HTTP_PROXY": "", "HTTPS_PROXY": ""}


def evaluate_all(api, runs, questions=None, **kwargs):
    client = anthropic.Anthropic(api_key="sk-ant-offline-test", base_url=api.url, max_retries=0)
    env = {**env_for(api), **kwargs.pop("env", {})}
    return asyncio.run(asyncio.wait_for(run_evals.run_all(
        questions or run_evals.load_questions(), "sk-ant-offline-test", runs_dir=runs, extra_env=env,
        client=client, extra_ledgers=(), log=lambda *_: None, **kwargs), 420))


@pytest.fixture(scope="module")
def evals(tmp_path_factory):
    runs = tmp_path_factory.mktemp("eval-runs")
    with FakeAPI(invented_number_for_deep_dive) as api:
        rows = evaluate_all(api, runs)
        calls = (len(api.requests), len(api.judge_requests))
        again = evaluate_all(api, runs)
        calls_again = (len(api.requests), len(api.judge_requests))
    return {"runs": runs, "rows": rows, "again": again, "calls": calls, "calls_again": calls_again, "api": api}


def test_all_ten_questions_run_once(evals):
    assert [r["status"] for r in evals["rows"]] == ["ok"] * 10
    assert len({r["run_id"] for r in evals["rows"]}) == 10
    assert evals["calls"][1] == 10


def test_checks_pass_except_the_planted_failure(evals):
    for row in evals["rows"]:
        if row["template"] == "deep_dive":
            assert row["code_pass"] is False and row["passed"] is False
            assert row["failed_checks"] == ["numbers_traceable: not in any findings file: 42"]
        else:
            assert (row["failed_checks"], row["passed"]) == ([], True), row


def test_each_run_used_only_its_template_analysts(evals):
    for row in evals["rows"]:
        trace = load_trace(evals["runs"] / row["run_id"] / "trace.jsonl")
        assert set(spawned(trace)) == {*TEMPLATES[row["template"]].analysts, "narrative-writer"}


def test_judge_uses_haiku_and_a_schema(evals):
    for request in evals["api"].judge_requests:
        assert request["model"] == main.HAIKU
        assert request["output_config"]["format"]["schema"] == run_evals.JUDGE_SCHEMA
        assert "<page>" in request["messages"][0]["content"]


def test_second_pass_costs_nothing(evals):
    assert evals["calls_again"] == evals["calls"]
    strip = lambda rows: [(r["id"], r["run_id"], r["passed"]) for r in rows]  # noqa: E731
    assert strip(evals["again"]) == strip(evals["rows"])


def test_eval_spend_includes_runs_and_judges(evals):
    runs = evals["runs"]
    eval_spend = main.total_spend([runs / "eval_spend.jsonl"])
    run_cost = sum(r["cost_usd"] for r in evals["rows"])
    assert eval_spend > run_cost > 0
    assert eval_spend == pytest.approx(main.total_spend([runs / "spend.jsonl"]), abs=1e-5)


def test_recheck_is_free_and_report_is_written(evals):
    rows = asyncio.run(run_evals.run_all(run_evals.load_questions(), "", runs_dir=evals["runs"], recheck=True,
                                         log=lambda *_: None))
    assert [r["passed"] for r in rows] == [r["passed"] for r in evals["rows"]]
    report = run_evals.write_report(rows, evals["runs"]).read_text(encoding="utf-8")
    assert "| deep_dive | 2 | 0/2 | 2/2 | 0/2 |" in report
    assert "| ALL | 10 | 8/10 | 10/10 | 8/10 |" in report
    assert "numbers_traceable ×2" in report


def test_judge_fail_fails_the_question(tmp_path):
    with FakeAPI(script, judge="FAIL") as api:
        row = evaluate_all(api, tmp_path, run_evals.load_questions("ceo_slide")[:1])[0]
    assert (row["code_pass"], row["judge"], row["passed"]) == (True, "FAIL", False)


def test_eval_budget_stops_new_runs(tmp_path):
    main.book(tmp_path / "eval_spend.jsonl", "earlier", run_evals.EVAL_BUDGET_USD - 0.10, "earlier")
    with FakeAPI(script) as api:
        rows = evaluate_all(api, tmp_path)
        assert (api.requests, api.judge_requests) == ([], [])
    assert all(r["status"] == "not run" and "eval budget" in r["note"] for r in rows)


def test_rejected_key_stops_after_one_run_and_is_retried_later(tmp_path):
    with FakeAPI(script, fail_status=401) as api:
        # Left to its defaults the CLI retries a 401 for about three minutes
        rows = evaluate_all(api, tmp_path, env={"CLAUDE_CODE_MAX_RETRIES": "0"})
    assert [r["status"] for r in rows] == ["error"]
    assert main.total_spend([tmp_path / "eval_spend.jsonl"]) <= main.RUN_BUDGET_USD["cheap"]
    assert run_evals.saved_eval_run(run_evals.load_questions()[0], tmp_path) is None


# ------------------------------------------------------------------- fan-out
def test_fanout_path_runs_without_a_lead(tmp_path):
    with FakeAPI(script) as api:
        result = asyncio.run(asyncio.wait_for(main.run_question(
            "What were the top 3 Electronics complaint themes in Q4 2022?", "cheap", "sk-ant-offline-test",
            runs_dir=tmp_path, extra_ledgers=(), extra_env=env_for(api), template="deep_dive", system="fanout"), 240))
        roles = {r["role"] for r in api.requests}
    assert (result["status"], result["error"], result["problems"]) == ("ok", None, [])
    assert roles == {*TEMPLATES["deep_dive"].analysts, "narrative-writer"}
    assert result["template"] == "deep_dive" and result["total_cost_usd"] > 0


def test_fanout_needs_a_template(tmp_path):
    with pytest.raises(ValueError, match="template"):
        asyncio.run(main.run_question("q", "cheap", "k", runs_dir=tmp_path, system="fanout"))


# ---------------------------------------------------------------- review app
def test_labels_are_replaced_not_duplicated(tmp_path):
    path = tmp_path / "labels.csv"
    review_app.save_label(path, "r1", "q1", "deep_dive", "PASS", "")
    review_app.save_label(path, "r2", "q2", "ceo_slide", "FAIL", 'says "42%", with a comma\nand a newline')
    review_app.save_label(path, "r1", "q1", "deep_dive", "FAIL", "changed my mind")
    labels = review_app.load_labels(path)
    assert list(labels) == ["r1", "r2"] and labels["r1"]["label"] == "FAIL"
    assert "newline" in labels["r2"]["critique"]
    with pytest.raises(ValueError, match="critique"):
        review_app.save_label(path, "r3", "q3", "deep_dive", "FAIL", "  ")


def test_labels_file_header_matches_the_app():
    header = (run_evals.EVALS_DIR / "labels.csv").read_text(encoding="utf-8").splitlines()[0]
    assert header == ",".join(review_app.FIELDS)


def test_review_app_shows_a_run_and_saves_a_label(evals, tmp_path, monkeypatch):
    labels = tmp_path / "labels.csv"
    monkeypatch.setenv("BA_RUNS_DIR", str(evals["runs"]))
    monkeypatch.setenv("BA_LABELS_CSV", str(labels))
    app = AppTest.from_file(str(run_evals.EVALS_DIR / "review_app.py"), default_timeout=60).run()
    assert not app.exception and app.title[0].value == "Trace review"
    assert any("Judge: PASS" in h.value for h in app.subheader)
    app.radio[0].set_value("FAIL").run()
    app.text_area[0].set_value("headline is a topic").run()
    app.button(key="save").click().run()
    assert not app.exception
    saved = list(review_app.load_labels(labels).values())
    assert len(saved) == 1 and saved[0]["label"] == "FAIL" and saved[0]["question_id"]


def test_review_app_with_no_runs(tmp_path, monkeypatch):
    monkeypatch.setenv("BA_RUNS_DIR", str(tmp_path))
    app = AppTest.from_file(str(run_evals.EVALS_DIR / "review_app.py"), default_timeout=60).run()
    assert not app.exception and "No saved runs" in app.info[0].value
