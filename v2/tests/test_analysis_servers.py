"""reviews and trends on the real data: agreement with direct SQL, and every tool over real stdio."""
import datetime as dt
import json
import sys

import anyio
import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from mcp_servers.common import db
from mcp_servers.reviews_server import server as reviews
from mcp_servers.trends_server import server as trends
from orchestrator.agents import SERVER_TOOLS

pytestmark = pytest.mark.skipif(not (db.db_path().is_file() and db.derived_path().is_file()),
                                reason="source database or pipeline output not available")
Q4 = {"category": "electronics", "start": "2022-10-01", "end": "2022-12-31"}
Q4_SQL = "category = 'electronics' AND timestamp >= epoch_ms(TIMESTAMP '2022-10-01') AND timestamp < epoch_ms(TIMESTAMP '2023-01-01')"


def source(select: str):
    with db.connect() as con:
        return con.execute(f"SELECT {select} FROM reviews WHERE {Q4_SQL}").fetchone()


def test_totals_agree_across_all_three_servers():
    total, low = source("COUNT(*), COUNT(*) FILTER (WHERE rating <= 2)")
    assert json.loads(reviews.sentiment_summary(**Q4))["reviews"] == total
    assert json.loads(reviews.get_complaint_clusters(**Q4))["low_star_reviews"] == low
    assert json.loads(trends.yoy(**Q4))["metrics"]["review_count"]["current"] == total
    assert json.loads(reviews.search_reviews(**Q4, query="the", max_stars=2))["reviews_in_scope"] == low


def test_clusters_are_not_degenerate():
    clusters = json.loads(reviews.get_complaint_clusters(**Q4, limit=12))["clusters"]
    assert len(clusters) == 12
    assert max(c["share_pct"] for c in clusters) < 40 and min(c["reviews"] for c in clusters) >= 20


STDIO_CALLS = {
    "reviews": [("get_complaint_clusters", Q4), ("get_cluster_quotes", {**Q4, "cluster_id": 0}),
                ("search_reviews", {**Q4, "query": "battery"}), ("sentiment_summary", Q4),
                ("append_voc_insight", {"insight": "stdio check"})],
    "trends": [("yoy", Q4), ("get_series", {**Q4, "metric": "avg_rating"}), ("top_movers", Q4),
               ("detect_anomalies", {**Q4, "metric": "pct_verified"})],
}


async def over_stdio(name: str):
    script = db.V2_DIR / "mcp_servers" / f"{name}_server" / "server.py"
    params = StdioServerParameters(command=sys.executable, args=[str(script)])
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write, read_timeout_seconds=dt.timedelta(seconds=60)) as session:
            await session.initialize()
            results = {tool: await session.call_tool(tool, args) for tool, args in STDIO_CALLS[name]}
            memo = (await session.read_resource("memo://voc_insights")).contents[0].text if name == "reviews" else ""
    return results, memo


@pytest.mark.parametrize("name", STDIO_CALLS)
def test_every_tool_over_stdio(name):
    assert {tool for tool, _ in STDIO_CALLS[name]} == set(SERVER_TOOLS[name])
    results, memo = anyio.run(over_stdio, name)
    assert not {t: r.content[0].text for t, r in results.items() if r.isError}
    if name == "reviews":
        assert "- stdio check" in memo
