"""Every tool over real stdio. Guards against hangs that direct function calls cannot show."""
import datetime as dt
import sys

import anyio
import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from mcp_servers.common import db

pytestmark = pytest.mark.skipif(not db.db_path().is_file(), reason="DuckDB file not available")

SERVER = db.V2_DIR / "mcp_servers" / "duckdb_server" / "server.py"
CALLS = [
    ("list_tables", {}),  # first on purpose: this is the call that used to deadlock
    ("describe_table", {"table": "reviews"}),
    ("get_category_kpis", {"category": "electronics", "start": "2022-10-01", "end": "2022-12-31"}),
    ("run_sql", {"sql": "SELECT COUNT(*) AS n FROM reviews"}),
    ("catalog_report", {"category": "electronics"}),
    ("decompose_metric", {"category": "electronics", "brand": "Samsung"}),
    ("price_anomalies", {"category": "electronics"}),
]


async def _session_run():
    params = StdioServerParameters(command=sys.executable, args=[str(SERVER)])
    results = {}
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write, read_timeout_seconds=dt.timedelta(seconds=60)) as session:
            await session.initialize()
            for name, args in CALLS:
                results[name] = await session.call_tool(name, args)
            rejected = await session.call_tool("run_sql", {"sql": "DROP TABLE reviews"})
            resource = await session.read_resource("schema://tables")
    return results, rejected, resource


def test_all_tools_over_stdio():
    results, rejected, resource = anyio.run(_session_run)
    failed = {n: r.content[0].text for n, r in results.items() if r.isError}
    assert not failed
    assert rejected.isError and "Only SELECT" in rejected.content[0].text
    assert "products" in resource.contents[0].text
