"""Agent definitions, prompts and options. No API calls."""
import importlib
import json

import anyio
import pytest

from orchestrator import main
from orchestrator.agents import ANALYSTS, DATA_WINDOW, SERVER_TOOLS, SUBAGENTS, WRITER, build_agents, load_prompt
from orchestrator.tracing import Tracer

PROMPT_FILES = ["lead.md", "sql_analyst.md", "voc_analyst.md", "trend_analyst.md", "narrative_writer.md"]


@pytest.fixture
def agents(tmp_path):
    return build_agents({k: main.MODEL_TIERS["cheap"][k] for k in SUBAGENTS}, tmp_path)


@pytest.mark.parametrize("server", SERVER_TOOLS)
def test_server_tool_list_matches_the_server(server):
    module = importlib.import_module(f"mcp_servers.{server}_server.server")
    assert {t.name for t in anyio.run(module.mcp.list_tools)} == set(SERVER_TOOLS[server])


def test_four_agents_each_scoped_to_one_server(agents):
    assert set(agents) == set(SUBAGENTS) and len(agents) == 4
    for name, (server, _, _) in ANALYSTS.items():
        assert agents[name].mcpServers == [server]
        mcp = [t for t in agents[name].tools if t.startswith("mcp__")]
        assert mcp and all(t.startswith(f"mcp__{server}__") for t in mcp)
        assert set(agents[name].tools) - set(mcp) == {"Write"}


def test_writer_has_no_mcp(agents):
    writer = agents[WRITER]
    assert writer.tools == ["Read", "Glob", "Write"]
    assert writer.mcpServers == [] and writer.disallowedTools == ["mcp__*"]


@pytest.mark.parametrize("filename", PROMPT_FILES)
def test_prompts_state_data_window_and_have_no_placeholders(tmp_path, filename):
    prompt = load_prompt(filename, tmp_path)
    assert prompt.startswith("ROLE: ")
    assert DATA_WINDOW in prompt and "{{" not in prompt
    assert str(tmp_path) in prompt


@pytest.mark.parametrize("name", ANALYSTS)
def test_analyst_prompts_enforce_schema_and_short_reply(tmp_path, name):
    prompt = load_prompt(ANALYSTS[name][1], tmp_path)
    for key in ('"role"', '"question"', '"claims"', '"caveats"', '"open_questions"'):
        assert key in prompt
    assert f'"role": "{name}"' in prompt and f"{name}_findings.json" in prompt
    assert "at most 150 words" in prompt


def test_lead_prompt_has_the_brief_headings(tmp_path):
    prompt = load_prompt("lead.md", tmp_path)
    for heading in ("OBJECTIVE:", "SCOPE:", "NOT YOUR JOB:", "TOOLS:", "OUTPUT:", "IN PARALLEL", "ONE extra wave"):
        assert heading in prompt


# ------------------------------------------------------------ tiers, options
def test_cheap_tier_is_all_haiku_and_default(monkeypatch):
    monkeypatch.delenv("MODEL_TIER", raising=False)
    assert main.model_tier() == "cheap"
    assert set(main.MODEL_TIERS["cheap"].values()) == {main.HAIKU}


def test_demo_tier_models():
    demo = main.MODEL_TIERS["demo"]
    assert demo["lead"] == demo[WRITER] == main.OPUS
    assert demo["sql-analyst"] == demo["voc-analyst"] == main.SONNET
    assert demo["trend-analyst"] == main.HAIKU


def test_unknown_tier_is_rejected():
    with pytest.raises(ValueError):
        main.model_tier("fast")


@pytest.mark.parametrize("tier", main.MODEL_TIERS)
def test_options(tmp_path, tier):
    options = main.build_options(tmp_path, tier, Tracer(tmp_path), "k", tmp_path / "cfg")
    assert options.strict_mcp_config is True
    assert options.allowed_tools == ["Agent", "Task", "Read", "Write", "Glob",
                                     "mcp__duckdb__*", "mcp__reviews__*", "mcp__trends__*"]
    assert set(options.mcp_servers) == {"duckdb", "reviews", "trends"}
    assert options.max_budget_usd == main.RUN_BUDGET_USD[tier]
    assert options.setting_sources == [] and options.permission_mode == "dontAsk"
    assert "PreToolUse" in options.hooks and options.env["CLAUDE_CONFIG_DIR"] == str(tmp_path / "cfg")
    if tier == "cheap":
        assert options.env["ANTHROPIC_DEFAULT_OPUS_MODEL"] == main.HAIKU


# -------------------------------------------------------------------- budget
def test_ledger_counts_latest_entry_per_run(tmp_path):
    ledger = tmp_path / "spend.jsonl"
    main.book(ledger, "a", 0.20, "reserved")
    main.book(ledger, "a", 0.01, "final")
    main.book(ledger, "b", 0.20, "reserved")  # crashed run stays at its cap
    assert main.total_spend([ledger, tmp_path / "missing.jsonl"]) == pytest.approx(0.21)


def test_run_refused_when_budget_would_be_passed(tmp_path):
    ledger = tmp_path / "spend.jsonl"
    main.book(ledger, "old", main.PROJECT_BUDGET_USD - 0.05, "final")
    with pytest.raises(RuntimeError, match="Budget"):
        anyio.run(lambda: main.run_question("q", "cheap", "k", runs_dir=tmp_path, extra_ledgers=()))
    assert not [p for p in tmp_path.iterdir() if p.is_dir()]


def test_cache_key_changes_with_question_and_tier():
    keys = {main.cache_key("a", "cheap"), main.cache_key("b", "cheap"), main.cache_key("a", "demo")}
    assert len(keys) == 3


def test_outer_claude_variables_are_removed_then_restored(monkeypatch):
    import os
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "outer")
    with main.clean_environment():
        assert "CLAUDE_CODE_SESSION_ID" not in os.environ
    assert os.environ["CLAUDE_CODE_SESSION_ID"] == "outer"


# ---------------------------------------------------------------- findings
GOOD = {"role": "sql-analyst", "question": "q", "caveats": [], "open_questions": [],
        "claims": [{"claim": "c", "evidence": "e", "type": "finding"}]}


@pytest.mark.parametrize("change,ok", [({}, True), ({"role": "voc-analyst"}, False), ({"claims": "x"}, False),
                                       ({"claims": [{"claim": "c"}]}, False), ({"caveats": None}, False)])
def test_validate_findings(tmp_path, change, ok):
    path = tmp_path / "sql-analyst_findings.json"
    path.write_text(json.dumps({**GOOD, **change}), encoding="utf-8")
    assert (main.validate_findings(path, "sql-analyst") == []) is ok


def test_validate_findings_bad_json(tmp_path):
    path = tmp_path / "x.json"
    path.write_text("{not json", encoding="utf-8")
    assert main.validate_findings(path, "sql-analyst")
