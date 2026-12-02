"""DuckDB server tools, called directly (no stdio)."""
import json
import os
import sys

import pytest

from mcp_servers.common import db, v1
from mcp_servers.duckdb_server import server

pytestmark = pytest.mark.skipif(not db.db_path().is_file(), reason="DuckDB file not available")


def call(tool, *args, **kwargs):
    return json.loads(tool(*args, **kwargs))


# ------------------------------------------------------------------- schema
def test_list_tables():
    counts = {r["table"]: r["row_count"] for r in call(server.list_tables)}
    assert counts == {"products": 3_242_200, "reviews": 500_000}


def test_describe_table():
    out = call(server.describe_table, "reviews")
    assert out["row_count"] == 500_000
    assert {"name": "timestamp", "type": "BIGINT"} in out["columns"]


@pytest.mark.parametrize("table", ["nope", 'reviews"; DROP TABLE products; --', ""])
def test_describe_table_rejects_unknown(table):
    with pytest.raises(ValueError, match="Unknown table"):
        server.describe_table(table)


def test_schema_resource():
    assert [t["table"] for t in json.loads(server.schema_tables())] == ["products", "reviews"]


# --------------------------------------------------------------------- KPIs
def test_kpis_q4_2022_match_baseline_reference():
    out = call(server.get_category_kpis, "electronics", "2022-10-01", "2022-12-31")
    assert out["reviews"]["review_count"] == 13_507
    assert out["reviews"]["avg_rating"] == 4.22
    assert out["reviews"]["pct_1_2_star"] == 13.7
    assert out["catalog_snapshot"]["products"] == 1_610_012
    assert out["review_data_window"]["end"] == "2023-03-20"


def test_kpis_end_date_is_inclusive():
    one_day = call(server.get_category_kpis, "electronics", "2022-12-31", "2022-12-31")
    assert one_day["reviews"]["review_count"] > 0


def test_kpis_q3_2023_is_empty_and_says_so():
    out = call(server.get_category_kpis, "electronics", "2023-07-01", "2023-09-30")
    assert out["reviews"]["review_count"] == 0
    assert any("No reviews" in w for w in out["warnings"])
    assert any("beyond the review data" in w for w in out["warnings"])


def test_kpis_category_without_reviews():
    out = call(server.get_category_kpis, "beauty", "2022-10-01", "2022-12-31")
    assert out["reviews"] is None and out["catalog_snapshot"]["products"] == 1_028_914


@pytest.mark.parametrize("args", [("toys", "2022-10-01", "2022-12-31"),
                                  ("electronics", "Q4 2022", "2022-12-31"),
                                  ("electronics", "2022-12-31", "2022-10-01")])
def test_kpis_bad_input(args):
    with pytest.raises(ValueError):
        server.get_category_kpis(*args)


# ------------------------------------------------------------------ run_sql
def test_run_sql_select():
    out = call(server.run_sql, "SELECT COUNT(*) AS n FROM reviews")
    assert out == {"columns": ["n"], "row_count": 1, "truncated": False, "rows": [[500_000]]}


@pytest.mark.parametrize("sql", [
    "WITH a AS (SELECT 1 AS x) SELECT x FROM a",
    "  -- leading comment\n select 1;",
    "/* drop */ SELECT 1",
    "SELECT COUNT(*) FROM products WHERE title ILIKE '%drop%' OR title ILIKE '%copy%'",
    "(SELECT 1) UNION ALL (SELECT 2)",
])
def test_run_sql_allows_reads(sql):
    assert call(server.run_sql, sql)["row_count"] >= 1


@pytest.mark.parametrize("sql", [
    "INSERT INTO reviews SELECT * FROM reviews",
    "UPDATE reviews SET rating = 1",
    "DELETE FROM reviews",
    "DROP TABLE reviews",
    "CREATE TABLE t (x INT)",
    "ALTER TABLE reviews ADD COLUMN x INT",
    "ATTACH 'x.duckdb' AS x",
    "COPY reviews TO 'x.csv'",
    "INSTALL httpfs",
    "LOAD httpfs",
    "PRAGMA database_list",
    "SET threads = 1",
    "SHOW TABLES",
    "EXPLAIN SELECT 1",
    "SELECT 1; DROP TABLE reviews",
    "SELECT 1; SELECT 2",
    "WITH a AS (SELECT 1) DELETE FROM reviews",
    "-- SELECT\nDROP TABLE reviews",
    "",
    "not sql at all",
])
def test_run_sql_rejects(sql):
    with pytest.raises(ValueError):
        server.run_sql(sql)
    assert call(server.run_sql, "SELECT COUNT(*) FROM reviews")["rows"] == [[500_000]]


@pytest.mark.parametrize("source", ["read_text('{f}')", "read_csv('{f}')", "'{f}'", "glob('{f}')"])
def test_run_sql_cannot_read_local_files(tmp_path, source):
    secret = tmp_path / "secret.csv"
    secret.write_text("k\nDUMMY\n", encoding="utf-8")
    with pytest.raises(ValueError) as err:
        server.run_sql(f"SELECT * FROM {source.format(f=secret.as_posix())}")
    assert "DUMMY" not in str(err.value)


def test_run_sql_cannot_read_environment(monkeypatch):
    monkeypatch.setenv("BA_TEST_SECRET", "DUMMY-ENV")
    try:
        out = server.run_sql("SELECT getenv('BA_TEST_SECRET')")
    except ValueError:
        return
    assert "DUMMY-ENV" not in out


def test_run_sql_row_cap():
    out = call(server.run_sql, "SELECT range FROM range(1000)")
    assert out["row_count"] == 200 and out["truncated"] is True


def test_run_sql_output_size_cap():
    raw = server.run_sql("SELECT text FROM reviews WHERE LENGTH(text) > 600 LIMIT 200")
    assert len(raw) < server.MAX_RESULT_CHARS + 300
    assert json.loads(raw)["truncated"] is True


def test_run_sql_timeout(monkeypatch):
    monkeypatch.setattr(server, "QUERY_TIMEOUT_S", 0.2)
    with pytest.raises(ValueError, match="stopped"):
        server.run_sql("SELECT COUNT(*) FROM range(1000000000) a, range(1000) b WHERE a.range % 7 = b.range")


def test_run_sql_large_sort_works_without_external_access():
    sql = "SELECT parent_asin, title FROM products ORDER BY title, parent_asin LIMIT 5"
    assert call(server.run_sql, sql)["row_count"] == 5


# ------------------------------------------------------------ v1 wrappers
def direct(fn, *args, **kwargs):
    with db.connect() as con:
        return json.loads(json.dumps(fn(con, *args, **kwargs), default=str))


def test_catalog_report_matches_v1():
    assert call(server.catalog_report, "grocery") == direct(v1.project_tools.catalog_report, "grocery")


@pytest.mark.parametrize("brand", [None, "Samsung"])
def test_decompose_metric_matches_v1(brand):
    out = call(server.decompose_metric, "electronics", brand)
    assert out == direct(v1.project_tools.decompose_metric, "electronics", brand)
    assert out["proxy_mode"] is True


def test_price_anomalies_defaults_to_z_2_5():
    out = call(server.price_anomalies, "electronics")
    assert out == direct(v1.mcauley_tools.query_price_anomalies, "electronics", z_threshold=2.5)
    assert "|z|>=2.5" in out["query_summary"]
    assert out != call(server.price_anomalies, "electronics", 2.0)


def test_v1_errors_become_tool_errors():
    with pytest.raises(ValueError, match="No brand"):
        server.decompose_metric("electronics", "NoSuchBrandXYZ")


@pytest.mark.parametrize("z", [0.5, 9])
def test_price_anomalies_bad_z(z):
    with pytest.raises(ValueError):
        server.price_anomalies("electronics", z)


# --------------------------------------------------------------- isolation
def test_v1_import_leaves_no_trace():
    assert str(v1.V1_DIR) not in sys.path
    assert "AGENT_MODE" not in os.environ and "MODEL_CHEAP" not in os.environ
    assert not list((v1.V1_DIR / "__pycache__").glob("*.cpython-313*.pyc"))


# ------------------------------------------------------------ registration
def test_registered_tools_and_resource():
    import anyio

    tools = {t.name for t in anyio.run(server.mcp.list_tools)}
    assert tools == {"list_tables", "describe_table", "get_category_kpis", "run_sql",
                     "catalog_report", "decompose_metric", "price_anomalies"}
    assert [str(r.uri) for r in anyio.run(server.mcp.list_resources)] == ["schema://tables"]
