"""AgentDefinitions for the four subagents, each scoped to at most one MCP server."""
from pathlib import Path

from claude_agent_sdk import AgentDefinition

from orchestrator.templates import Template, describe_for_lead, describe_sections

PROMPTS_DIR = Path(__file__).resolve().parent / "prompts"

# Tools each server exposes. tests/test_agents.py checks this against the servers themselves.
SERVER_TOOLS = {
    "duckdb": ("list_tables", "describe_table", "get_category_kpis", "run_sql",
               "catalog_report", "decompose_metric", "price_anomalies"),
    "reviews": ("get_complaint_clusters", "get_cluster_quotes", "search_reviews",
                "sentiment_summary", "append_voc_insight"),
    "trends": ("get_series", "top_movers", "detect_anomalies", "yoy"),
}
# analyst -> (MCP server, prompt file, max turns)
ANALYSTS = {
    "sql-analyst": ("duckdb", "sql_analyst.md", 12),
    "voc-analyst": ("reviews", "voc_analyst.md", 10),
    "trend-analyst": ("trends", "trend_analyst.md", 8),
}
WRITER = "narrative-writer"
WRITER_TOOLS = ("Read", "Glob", "Write")
SUBAGENTS = (*ANALYSTS, WRITER)

DATA_WINDOW = (
    "Reviews: Electronics only, a non-random sample of 500,000, dated 1998-03-03 to 2023-03-20 "
    "(March 2023 is partial; the latest full quarter is Q4 2022; there is nothing after 20 March "
    "2023, so no Q2 2023 beyond that date and no Q3 2023). Complaint clusters and sentiment scores "
    "cover reviews from 2021-01-01. Product catalog: Electronics, Beauty and Grocery, a single "
    "snapshot with no sales, traffic or history."
)


def load_prompt(filename: str, run_dir: Path, template: Template | None = None) -> str:
    """A prompt with its placeholders filled. `template` is set when the caller already routed."""
    assigned = (f"The class is already decided: {template.name}. Use it." if template
                else "Choose the one class that fits the question best.")
    values = {"RUN_DIR": str(run_dir), "DATA_WINDOW": DATA_WINDOW, "CLASSES": describe_for_lead(),
              "SECTIONS": describe_sections(), "ASSIGNED": assigned}
    text = (PROMPTS_DIR / filename).read_text(encoding="utf-8").strip()
    for key, value in values.items():
        text = text.replace("{{" + key + "}}", value)
    return text


def tool_names(server: str) -> list[str]:
    return [f"mcp__{server}__{tool}" for tool in SERVER_TOOLS[server]]


def build_agents(models: dict[str, str], run_dir: Path) -> dict[str, AgentDefinition]:
    """`models` maps each subagent name to a full model id."""
    descriptions = {
        "sql-analyst": "Quantifies the question from the product catalog and review tables (SQL).",
        "voc-analyst": "Voice of customer: complaint themes, quotes and sentiment from review text.",
        "trend-analyst": "Time series, movers, anomalies and year-over-year change.",
    }
    agents = {
        name: AgentDefinition(
            description=descriptions[name],
            prompt=load_prompt(prompt_file, run_dir),
            tools=[*tool_names(server), "Write"],
            mcpServers=[server],
            model=models[name],
            maxTurns=max_turns,
        )
        for name, (server, prompt_file, max_turns) in ANALYSTS.items()
    }
    agents[WRITER] = AgentDefinition(
        description="Writes the one-page answer from the analysts' findings files. Use last.",
        prompt=load_prompt("narrative_writer.md", run_dir),
        tools=list(WRITER_TOOLS),
        disallowedTools=["mcp__*"],
        mcpServers=[],
        model=models[WRITER],
        maxTurns=10,
    )
    return agents
