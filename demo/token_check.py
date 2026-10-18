"""Measure real token counts of tool outputs (count_tokens endpoint; no generation cost)."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import anthropic  # noqa: E402
import config  # noqa: E402
import data_loader  # noqa: E402
import mcauley_tools as t  # noqa: E402
import project_tools as pt  # noqa: E402

con = data_loader.connect(read_only=True)
client = anthropic.Anthropic(api_key=config.ANTHROPIC_API_KEY)
base = client.messages.count_tokens(model=config.MODEL_CHEAP, messages=[{"role": "user", "content": "x"}]).input_tokens

samples = {
    "top_brands(electronics,20)": t.query_top_brands(con, "electronics", 20),
    "composition(electronics)": t.query_category_composition(con, "electronics"),
    "price_dist(electronics)": t.query_price_distribution(con, "electronics"),
    "leaders(beauty)": t.query_rating_leaders(con, "beauty", 100, 20),
    "anomalies(grocery)": t.query_price_anomalies(con, "grocery"),
    "search(usb c cable)": t.search_products(con, "electronics", "usb c cable", 20),
    "catalog_report(electronics)": pt.catalog_report(con, "electronics"),
    "catalog_report(grocery)": pt.catalog_report(con, "grocery"),
    "decompose(electronics)": pt.decompose_metric(con, "electronics"),
    "decompose(elec,Amazon)": pt.decompose_metric(con, "electronics", "Amazon"),
    "voc_summary(amzn basics,headphone)": pt.voc_summary(con, "electronics", "Amazon Basics", "headphone"),
    "product": t.query_product(con, con.execute("SELECT parent_asin FROM products WHERE rating_number>5000 LIMIT 1").fetchone()[0]),
}
print(f"{'sample':30s} {'chars':>6s} {'tokens':>7s} rows")
for name, res in samples.items():
    s = json.dumps(res, separators=(",", ":"), default=str)
    n = client.messages.count_tokens(model=config.MODEL_CHEAP,
                                     messages=[{"role": "user", "content": s}]).input_tokens - base
    print(f"{name:30s} {len(s):6d} {n:7d} {res.get('result_count', '-')}")
