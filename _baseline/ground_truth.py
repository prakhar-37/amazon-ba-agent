"""Free reference numbers for the baseline questions (no LLM). Writes ground_truth.md.

Run:  C:\\ba-agent\\.venv\\Scripts\\python.exe -B C:\\ba-agent\\_baseline\\ground_truth.py
"""
import sys
from pathlib import Path

import duckdb

HERE = Path(__file__).resolve().parent
V1 = HERE.parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(V1))
import tool_registry  # noqa: E402

con = duckdb.connect(str(V1 / "data" / "amazon.duckdb"), read_only=True)
TS = "make_timestamp(r.timestamp * 1000)"  # Unix ms -> UTC timestamp


def window(start: str, end: str) -> str:
    return f"r.category = 'electronics' AND {TS} >= TIMESTAMP '{start}' AND {TS} < TIMESTAMP '{end}'"


def table(sql: str) -> list[str]:
    cur = con.execute(sql)
    cols = [d[0] for d in cur.description]
    out = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    out += ["| " + " | ".join(str(v) for v in row) + " |" for row in cur.fetchall()]
    return out


q4 = window("2022-10-01", "2023-01-01")
dupes = con.execute("SELECT COUNT(*) FROM (SELECT category, parent_asin FROM products "
                    "GROUP BY 1, 2 HAVING COUNT(*) > 1)").fetchone()[0]
join = "reviews r JOIN products p ON p.parent_asin = r.parent_asin AND p.category = r.category"

md = ["# Ground truth: Electronics, Q4 2022", "",
      "From the local 500K-review sample (not a random sample). Window: 2022-10-01 to 2022-12-31, UTC.",
      f"Duplicate (category, parent_asin) rows in `products`: {dupes}.", "",
      "## Q1: sub-categories (`cat_l2`) by review count", ""]
md += table(f"""
    SELECT COALESCE(p.cat_l2, 'Unknown') AS sub_category, COUNT(*) AS reviews,
           ROUND(100.0 * COUNT(*) / SUM(COUNT(*)) OVER (), 1) AS share_pct,
           ROUND(AVG(r.rating), 2) AS avg_rating
    FROM {join} WHERE {q4} GROUP BY 1 ORDER BY reviews DESC, 1 LIMIT 6""")
md += ["", "## Q2: context a one-slide answer could draw on", ""]
union = " UNION ALL ".join(
    f"""SELECT '{label}' AS quarter, COUNT(*) AS reviews, ROUND(AVG(r.rating), 2) AS avg_rating,
        ROUND(100.0 * AVG((r.rating <= 2)::INT), 1) AS pct_1_2_star,
        ROUND(100.0 * AVG(r.verified_purchase::INT), 1) AS pct_verified
        FROM reviews r WHERE {window(a, b)}"""
    for label, a, b in [("Q4 2021", "2021-10-01", "2022-01-01"), ("Q3 2022", "2022-07-01", "2022-10-01"),
                        ("Q4 2022", "2022-10-01", "2023-01-01")])
md += table(union)
md += ["", "## Do the v1 tools run? (direct dispatch, no LLM)", "",
       "| Tool | Status | Has a date argument |", "|---|---|---|"]
schemas = {t["name"]: t["input_schema"]["properties"] for t in tool_registry.get_tools()}
calls = {
    "query_top_brands": {"category": "electronics"}, "query_category_composition": {"category": "electronics"},
    "query_price_distribution": {"category": "electronics"}, "query_rating_leaders": {"category": "electronics"},
    "query_price_anomalies": {"category": "electronics"},
    "search_products": {"category": "electronics", "keyword": "headphones"},
    "catalog_report": {"category": "electronics"}, "decompose_metric": {"category": "electronics"},
    "voc_summary": {"category": "electronics"},
}
calls["query_product"] = {"parent_asin": con.execute(
    "SELECT parent_asin FROM products WHERE category = 'electronics' "
    "ORDER BY rating_number DESC, parent_asin LIMIT 1").fetchone()[0]}
for name, args in calls.items():
    env = tool_registry.execute_tool(name, args, con.cursor())
    dated = any(k in schemas[name] for k in ("start", "end", "date", "period", "quarter", "year", "month"))
    status = env["status"] if env["status"] == "ok" else f"error: {env['error']}"
    md.append(f"| `{name}` | {status} | {'yes' if dated else 'no'} |")
con.close()

text = "\n".join(md) + "\n"
(HERE / "ground_truth.md").write_text(text, encoding="utf-8")
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
print(text)
