"""Offline monthly aggregates of reviews. No LLM.

    cd C:\\ba-agent\\v2
    uv run python pipelines\\build_trends.py

trend_monthly has one row per (category, month) with parent_asin NULL (the category total) and one
per (category, parent_asin, month). It stores sums, so any grouping can derive rates correctly.
trend_meta records the data's first and last day, used to flag partial months.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import duckdb  # noqa: E402

from mcp_servers.common.db import db_path, derived_path  # noqa: E402


def build(core: Path, out: Path) -> dict:
    out.parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(out))
    try:
        quoted = str(core).replace("'", "''")
        con.execute(f"ATTACH '{quoted}' AS core (READ_ONLY)")
        con.execute("BEGIN")
        con.execute("""
            CREATE OR REPLACE TABLE trend_monthly AS
            WITH r AS (
                SELECT category, parent_asin, rating, verified_purchase,
                       CAST(date_trunc('month', make_timestamp(timestamp * 1000)) AS DATE) AS month
                FROM core.reviews)
            SELECT category, parent_asin, month,
                   COUNT(*) AS review_count, SUM(rating) AS rating_sum,
                   COUNT(*) FILTER (WHERE rating <= 2) AS low_star_count,
                   COUNT(*) FILTER (WHERE rating >= 4) AS high_star_count,
                   COUNT(*) FILTER (WHERE verified_purchase) AS verified_count
            FROM r
            GROUP BY GROUPING SETS ((category, month), (category, parent_asin, month))
            ORDER BY category, parent_asin NULLS FIRST, month""")
        con.execute("""
            CREATE OR REPLACE TABLE trend_meta AS
            SELECT category,
                   CAST(make_timestamp(MIN(timestamp) * 1000) AS DATE) AS first_day,
                   CAST(make_timestamp(MAX(timestamp) * 1000) AS DATE) AS last_day
            FROM core.reviews GROUP BY category""")
        con.execute("COMMIT")
        return {t: con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ("trend_monthly", "trend_meta")}
    finally:
        con.close()


if __name__ == "__main__":
    print(f"[trends] wrote {build(db_path(), derived_path())} to {derived_path()}")
