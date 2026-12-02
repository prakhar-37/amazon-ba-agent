"""DuckDB MCP server (stdio, FastMCP v1 API).

    v2\\.venv\\Scripts\\python.exe v2\\mcp_servers\\duckdb_server\\server.py

Tools: list_tables, describe_table, get_category_kpis, run_sql, catalog_report,
decompose_metric, price_anomalies. Resource: schema://tables.
Every call opens its own read-only connection (mcp_servers.common.db). Results are compact JSON.
"""
import datetime as dt
import json
import math
import re
import sys
import threading
from pathlib import Path
from typing import Literal

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # v2\, for script execution

import duckdb  # noqa: E402
from mcp.server.fastmcp import FastMCP  # noqa: E402

from mcp_servers.common.db import connect  # noqa: E402
from mcp_servers.common.v1 import mcauley_tools as v1_queries  # noqa: E402
from mcp_servers.common.v1 import project_tools as v1_project  # noqa: E402

Category = Literal["electronics", "beauty", "grocery"]
CATEGORIES = ("electronics", "beauty", "grocery")

MAX_ROWS = 200
MAX_CELL_CHARS = 500
MAX_RESULT_CHARS = 12_000  # keeps one query result to a few thousand tokens
QUERY_TIMEOUT_S = 30.0

FORBIDDEN = ("insert", "update", "delete", "drop", "create", "alter", "attach", "copy",
             "install", "load", "pragma")
# Comments, string literals and quoted identifiers: removed before the keyword check
_NON_CODE = re.compile(r"--[^\n]*|/\*.*?\*/|'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"", re.S)

mcp = FastMCP("duckdb", instructions=(
    "Read-only access to Amazon product metadata (electronics, beauty, grocery) and a non-random "
    "sample of Electronics reviews ending 2023-03-20. Always state the data window."))


# ----------------------------------------------------------------- helpers
def _clean(value):
    """Make a DuckDB value JSON-safe and bounded."""
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, str) and len(value) > MAX_CELL_CHARS:
        return value[:MAX_CELL_CHARS - 1] + "…"
    if isinstance(value, dict):
        return {str(k): _clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(v) for v in value]
    return value


def _json(obj) -> str:
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False, default=str)


def _rows(con, sql: str, params: list | None = None) -> list[dict]:
    cur = con.execute(sql, params or [])
    cols = [d[0] for d in cur.description]
    return [{c: _clean(v) for c, v in zip(cols, row)} for row in cur.fetchall()]


def _table_names(con) -> list[str]:
    return [r[0] for r in con.execute("SHOW TABLES").fetchall()]


def _schema(con, table: str) -> dict:
    """`table` must come from _table_names: it is placed in the SQL text."""
    columns = con.execute(
        "SELECT column_name, data_type FROM information_schema.columns "
        "WHERE table_name = ? ORDER BY ordinal_position", [table]).fetchall()
    rows = con.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
    return {"table": table, "row_count": rows, "columns": [{"name": n, "type": t} for n, t in columns]}


def _check_category(category: str) -> None:
    if category not in CATEGORIES:
        raise ValueError(f"Unknown category '{category}'. Use one of: {', '.join(CATEGORIES)}.")


def _v1_result(result: dict) -> str:
    """v1 reports failures inside the result; raise so MCP marks the call as an error."""
    if "error" in result:
        raise ValueError(str(result["error"]))
    if result.get("query_summary") == "error":
        raise ValueError(str(result.get("insight", "Query failed.")))
    return _json(result)


# --------------------------------------------------------------------- tools
@mcp.tool(structured_output=False)
def list_tables() -> str:
    """List the database tables with their row counts."""
    with connect() as con:
        return _json([{"table": t, "row_count": _schema(con, t)["row_count"]} for t in _table_names(con)])


@mcp.tool(structured_output=False)
def describe_table(table: str) -> str:
    """Columns, types and row count of one table."""
    with connect() as con:
        names = _table_names(con)
        if table not in names:
            raise ValueError(f"Unknown table '{table}'. Available: {', '.join(names)}.")
        return _json(_schema(con, table))


@mcp.tool(structured_output=False)
def get_category_kpis(category: Category, start: str, end: str) -> str:
    """KPIs for a category. `start` and `end` are dates (YYYY-MM-DD), both inclusive.

    Only review KPIs follow the date window, and review text exists for electronics only.
    Catalog KPIs are a single snapshot and do not change with the window.
    """
    _check_category(category)
    try:
        first, last = dt.date.fromisoformat(start), dt.date.fromisoformat(end)
    except ValueError as exc:
        raise ValueError("start and end must be dates in YYYY-MM-DD form.") from exc
    if first > last:
        raise ValueError("start must be on or before end.")
    as_ms = lambda d: int(dt.datetime(d.year, d.month, d.day, tzinfo=dt.timezone.utc).timestamp() * 1000)  # noqa: E731

    with connect() as con:
        catalog = _rows(con, """
            SELECT COUNT(*) AS products, ROUND(100.0 * COUNT(price) / COUNT(*), 1) AS pct_priced,
                   ROUND(MEDIAN(price), 2) AS median_price, SUM(rating_number) AS total_ratings,
                   ROUND(SUM(average_rating * rating_number) / NULLIF(SUM(rating_number), 0), 2)
                       AS rating_weighted_avg
            FROM products WHERE category = ?""", [category])[0]
        span = con.execute("SELECT MIN(timestamp), MAX(timestamp) FROM reviews WHERE category = ?",
                           [category]).fetchone()
        out = {"category": category, "window": {"start": start, "end": end},
               "reviews": None, "catalog_snapshot": catalog, "warnings": []}
        if span[0] is None:
            out["warnings"].append(f"No review text is loaded for {category}; only snapshot catalog KPIs.")
            return _json(out)
        data_start, data_end = (dt.datetime.fromtimestamp(ms / 1000, dt.timezone.utc).date() for ms in span)
        out["review_data_window"] = {"start": data_start, "end": data_end}
        out["reviews"] = _rows(con, """
            SELECT COUNT(*) AS review_count, COUNT(DISTINCT parent_asin) AS products_reviewed,
                   ROUND(AVG(rating), 2) AS avg_rating,
                   ROUND(100.0 * AVG((rating <= 2)::INT), 1) AS pct_1_2_star,
                   ROUND(100.0 * AVG((rating >= 4)::INT), 1) AS pct_4_5_star,
                   ROUND(100.0 * AVG(verified_purchase::INT), 1) AS pct_verified
            FROM reviews WHERE category = ? AND timestamp >= ? AND timestamp < ?""",
                              [category, as_ms(first), as_ms(last + dt.timedelta(days=1))])[0]
    out["warnings"].append("Review KPIs come from a non-random sample.")
    if first < data_start or last > data_end:
        out["warnings"].append(f"Window extends beyond the review data ({data_start} to {data_end}).")
    if not out["reviews"]["review_count"]:
        out["warnings"].append("No reviews fall inside this window.")
    return _json(out)


def _validate_sql(sql: str) -> str:
    """Return the single SELECT/WITH statement in `sql`, or raise."""
    try:
        statements = duckdb.extract_statements(sql)
    except duckdb.Error as exc:
        raise ValueError(f"SQL could not be parsed: {str(exc)[:300]}") from exc
    if len(statements) != 1:
        raise ValueError("Send exactly one statement.")
    code = _NON_CODE.sub(" ", sql).strip().lstrip("( \t\r\n").lower()
    if not re.match(r"(select|with)\b", code):
        raise ValueError("Only SELECT or WITH queries are allowed.")
    if statements[0].type != duckdb.StatementType.SELECT:
        raise ValueError("Only SELECT or WITH queries are allowed.")
    banned = sorted({w for w in FORBIDDEN if re.search(rf"\b{w}\b", code)})
    if banned:
        raise ValueError(f"Forbidden keyword(s): {', '.join(banned)}.")
    return sql


@mcp.tool(structured_output=False)
def run_sql(sql: str) -> str:
    """Run one read-only SELECT or WITH query (DuckDB SQL). At most 200 rows are returned.

    Long text cells and very large results are truncated, so select only the columns you need and
    aggregate in SQL. reviews.timestamp is Unix milliseconds: make_timestamp(timestamp * 1000).
    """
    _validate_sql(sql)
    with connect() as con:
        timer = threading.Timer(QUERY_TIMEOUT_S, con.interrupt)
        timer.start()
        try:
            cur = con.execute(sql)
            columns = [d[0] for d in cur.description]
            fetched = cur.fetchmany(MAX_ROWS + 1)
        except duckdb.InterruptException as exc:
            raise ValueError(f"Query exceeded {QUERY_TIMEOUT_S:.0f}s and was stopped.") from exc
        except duckdb.Error as exc:
            raise ValueError(f"Query failed: {str(exc)[:400]}") from exc
        finally:
            timer.cancel()
    rows = [_clean(list(r)) for r in fetched[:MAX_ROWS]]
    truncated = len(fetched) > MAX_ROWS
    while len(rows) > 1 and len(_json(rows)) > MAX_RESULT_CHARS:
        rows = rows[:len(rows) // 2]
        truncated = True
    if len(_json(rows)) > MAX_RESULT_CHARS:
        raise ValueError("A single row is too large. Select fewer or shorter columns.")
    return _json({"columns": columns, "row_count": len(rows), "truncated": truncated, "rows": rows})


@mcp.tool(structured_output=False)
def catalog_report(category: Category) -> str:
    """Snapshot of a category: top brands, sub-category mix, price health, anomalies, narrative.

    Static catalog metadata with no time dimension. Rating counts are a demand proxy, not sales.
    """
    with connect() as con:
        return _v1_result(v1_project.catalog_report(con, category))


@mcp.tool(structured_output=False)
def decompose_metric(category: Category, brand: str | None = None) -> str:
    """PROXY decomposition of GMS per listing into traffic, conversion and ASP, versus a baseline.

    With `brand`, compares the brand with its category; without, the category with all three.
    Not real sales data: traffic is rating counts, conversion is fixed at 0.05. Say so when citing it.
    No time periods are involved.
    """
    with connect() as con:
        return _v1_result(v1_project.decompose_metric(con, category, brand))


@mcp.tool(structured_output=False)
def price_anomalies(category: Category, z: float = 2.5) -> str:
    """Products whose ln(price) is more than `z` standard deviations from the category's typical price.

    Priced products with at least 10 ratings only. `z` must be between 1 and 5.
    """
    _check_category(category)
    if not 1 <= z <= 5:
        raise ValueError("z must be between 1 and 5.")
    with connect() as con:
        return _v1_result(v1_queries.query_price_anomalies(con, category, z_threshold=z))


# ------------------------------------------------------------------ resource
@mcp.resource("schema://tables", mime_type="application/json")
def schema_tables() -> str:
    """All tables with their columns and row counts."""
    with connect() as con:
        return _json([_schema(con, t) for t in _table_names(con)])


if __name__ == "__main__":
    mcp.run()
