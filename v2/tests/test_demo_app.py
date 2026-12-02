"""The demo app and demo cache, against the scripted local API."""
import asyncio
import base64
import json
import re

import pytest
from streamlit.testing.v1 import AppTest

from app import demo_cache, streamlit_app
from mcp_servers.common import db
from orchestrator import main
from tests.fake_api import FakeAPI
from tests.test_e2e_offline import QUESTION, script

pytestmark = pytest.mark.skipif(not (db.db_path().is_file() and db.derived_path().is_file()),
                                reason="source database or pipeline output not available")
APP = str(db.V2_DIR / "app" / "streamlit_app.py")


@pytest.fixture(scope="module")
def finished(tmp_path_factory):
    runs = tmp_path_factory.mktemp("demo runs")  # a space in the path, on purpose
    with FakeAPI(script) as api:
        result = asyncio.run(asyncio.wait_for(main.run_question(
            QUESTION, "cheap", "sk-ant-offline-test", runs_dir=runs, extra_ledgers=(),
            extra_env={"ANTHROPIC_BASE_URL": api.url, "NO_PROXY": "127.0.0.1,localhost"}), 240))
    return runs / result["run_id"], result


@pytest.fixture
def places(tmp_path, monkeypatch):
    monkeypatch.setenv("BA_RUNS_DIR", str(tmp_path / "runs"))
    monkeypatch.setenv("BA_CACHE_DIR", str(tmp_path / "cache"))
    return tmp_path


def app_test():
    return AppTest.from_file(APP, default_timeout=150).run()


def text_of(elements):
    return " ".join(str(e.value) for e in elements)


# ------------------------------------------------------------------- cache
def test_test_runs_are_marked_and_kept_out_of_the_cache(finished, tmp_path):
    run_dir, result = finished
    assert result["api_base"].startswith("http://127.0.0.1")
    with pytest.raises(ValueError, match="test run"):
        demo_cache.export(run_dir, "x", tmp_path)
    assert not (tmp_path / "x").exists()


@pytest.mark.parametrize("url,expected", [("", "default"), ("https://api.anthropic.com/", "default"),
                                          ("http://127.0.0.1:9", "http://127.0.0.1:9")])
def test_api_base(monkeypatch, url, expected):
    monkeypatch.delenv("ANTHROPIC_BASE_URL", raising=False)
    assert main.api_base({"ANTHROPIC_BASE_URL": url}) == expected


def test_export_removes_local_paths_and_logs(finished, tmp_path):
    run_dir, _ = finished
    target = demo_cache.export(run_dir, "1-demo", tmp_path, allow_simulated=True)
    names = {p.name for p in target.iterdir()}
    assert {"result.json", "one_pager.md", "trace.jsonl", "plan.md", "sql-analyst_findings.json"} <= names
    assert "cli_stderr.log" not in names
    everything = "".join(p.read_text(encoding="utf-8") for p in target.iterdir())
    assert run_dir.name + "\\" not in everything and "demo runs" not in everything and "<run>" in everything
    for path in target.glob("*.json"):
        json.loads(path.read_text(encoding="utf-8"))
    assert streamlit_app.read_events(target)
    with pytest.raises(ValueError, match="already exists"):
        demo_cache.export(run_dir, "1-demo", tmp_path, allow_simulated=True)


@pytest.mark.parametrize("name", ["..\\out", "a/b", "", ".hidden"])
def test_export_rejects_unsafe_names(finished, tmp_path, name):
    if not name:
        return  # an empty name falls back to the run id
    with pytest.raises(ValueError, match="letters"):
        demo_cache.export(finished[0], name, tmp_path, allow_simulated=True)


def test_failed_runs_are_not_cached(tmp_path):
    run = tmp_path / "r"
    run.mkdir()
    (run / "result.json").write_text('{"status": "incomplete", "api_base": "default"}', encoding="utf-8")
    with pytest.raises(ValueError, match="successful"):
        demo_cache.export(run, "x", tmp_path / "cache")


# --------------------------------------------------------------------- log
def test_spawn_log_and_parallelism(finished):
    events = streamlit_app.read_events(finished[0])
    log = streamlit_app.spawn_log(events)
    assert log[0]["seconds"] == 0 and log[-1]["what"] == "ended: ok"
    said = " | ".join(f"{r['agent']} {r['what']}" for r in log)
    for expected in ("lead delegates to voc-analyst", "voc-analyst called reviews.get_complaint_clusters",
                     "BLOCKED list_tables", "narrative-writer finished"):
        assert expected in said
    assert streamlit_app.peak_parallel(events) == 3


def test_partial_trace_line_is_skipped(tmp_path):
    (tmp_path / "trace.jsonl").write_text('{"event":"run_start","ts":"2026-01-01T10:00:00.000"}\n{"event":"pre', "utf-8")
    assert len(streamlit_app.read_events(tmp_path)) == 1


# --------------------------------------------------------------------- app
def test_empty_cache_and_live_off_by_default(places):
    app = app_test()
    assert not app.exception
    assert "No recorded runs yet" in text_of(app.info) and "Live mode is off" in text_of(app.info)
    assert app.toggle(key="live").value is False and len(app.button) == 0


def test_recorded_run_needs_no_key_or_network(finished, places, monkeypatch):
    demo_cache.export(finished[0], "1-demo", places / "cache", allow_simulated=True)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://127.0.0.1:9")  # nothing listens here
    app = app_test()
    assert not app.exception
    assert "SIMULATED RUN" in text_of(app.warning)
    assert "Scripted." in text_of(app.markdown)
    assert {m.label: m.value for m in app.metric}["Lead MCP calls"] == "0"
    assert len(app.dataframe) == 1


def test_live_run_end_to_end_then_reused(places, monkeypatch):
    with FakeAPI(script) as api:
        monkeypatch.setenv("ANTHROPIC_BASE_URL", api.url)
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-offline-test")
        monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
        app = app_test()
        app.toggle(key="live").set_value(True).run()
        app.text_area(key="question").set_value(QUESTION).run()
        app.button(key="run_live").click().run()
        assert not app.exception and not app.error, text_of(app.error)
        assert "Scripted." in text_of(app.markdown)
        used = {r["model"] for r in api.requests}
        first = len(api.requests)
        app.button(key="run_live").click().run()
        assert len(api.requests) == first and "No API call" in text_of(app.success)
    assert used == {main.HAIKU}
    assert len(list((places / "runs").glob("*/result.json"))) == 1


def test_recorded_run_has_the_agent_web_with_replay(finished, places, monkeypatch):
    demo_cache.export(finished[0], "1-demo", places / "cache", allow_simulated=True)
    run_id = finished[1]["run_id"]
    app = app_test()
    assert not app.exception
    assert "Agent web" in [s.value for s in app.subheader]
    slider = app.slider(key=f"pos-{run_id}")
    assert slider.value == slider.max  # opens on the finished state
    assert slider.max >= 1.0
    def drawing():  # the agent web SVG inside the panel's first image
        panels = [str(h.value) for h in app.get("html") if 'class="ag-wrap"' in str(h.value)]
        assert len(panels) == 1
        return base64.b64decode(re.search(r"base64,([A-Za-z0-9+/=]+)", panels[0]).group(1)).decode("utf-8")

    assert 'class="ag-node done"' in drawing()
    slider.set_value(0.0).run()
    assert 'class="ag-node done"' not in drawing()  # nothing has finished at t=0
    app.button(key=f"play-{run_id}").click().run()  # plays through, then rests on the final frame
    assert not app.exception
    assert 'class="ag-node done"' in drawing()


def test_live_stays_cheap_even_if_demo_tier_is_set(places, monkeypatch):
    monkeypatch.setenv("MODEL_TIER", "demo")
    assert streamlit_app.LIVE_TIER == "cheap"


def test_live_reports_a_rejected_key_without_running(places, monkeypatch):
    with FakeAPI(script) as api:
        monkeypatch.setenv("ANTHROPIC_BASE_URL", api.url)
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-offline-test")

        def reject(key, source):
            raise SystemExit(f"The API rejected the key from {source} (401). Nothing was run.")

        monkeypatch.setattr(main, "check_key", reject)
        app = app_test()
        app.toggle(key="live").set_value(True).run()
        app.text_area(key="question").set_value("anything").run()
        app.button(key="run_live").click().run()
        assert "rejected the key" in text_of(app.error) and api.requests == []
    assert not (places / "runs").exists()
