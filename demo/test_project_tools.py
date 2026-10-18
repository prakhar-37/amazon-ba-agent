"""Unit tests for project_tools. Run: python demo\\test_project_tools.py"""
import json
import re
import sys
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import config  # noqa: E402
import data_loader  # noqa: E402
import mcauley_tools as mt  # noqa: E402
import project_tools as pt  # noqa: E402

con = data_loader.connect(read_only=True)
results = []


def size(d: dict) -> int:
    return len(json.dumps(d, separators=(",", ":"), default=str))


def test(fn):
    t0 = time.time()
    try:
        fn()
        results.append((fn.__name__, "PASS", time.time() - t0))
    except Exception:
        results.append((fn.__name__, "FAIL", time.time() - t0))
        traceback.print_exc()
    return fn


def n_sentences(text: str) -> int:
    return len(re.split(r"(?<=[.)])\s+(?=[A-Z])", text.strip()))


# ------------------------------------------------------------ catalog_report
REPORT_KEYS = {"summary", "top_brands", "cat_l2_mix", "price_health", "anomalies", "narrative"}


@test
def catalog_report_shape_all_categories():
    for cat in list(config.CATEGORIES) + ["all"]:
        r = pt.catalog_report(con, cat)
        assert set(r) == REPORT_KEYS, (cat, set(r))
        assert size(r) <= config.TOOL_OUTPUT_MAX_CHARS, (cat, size(r))
        assert 3 <= n_sentences(r["narrative"]) <= 5, (cat, r["narrative"])
        assert len(r["anomalies"]) <= 5 and r["top_brands"] and r["cat_l2_mix"]
        assert {"median_price", "trimmed_mean_price", "p99"} <= set(r["price_health"])


@test
def catalog_report_matches_underlying_tools():
    r = pt.catalog_report(con, "electronics")
    tb = mt.query_top_brands(con, "electronics", 10)["data"]
    assert r["top_brands"][0]["brand"] == tb[0]["brand"] == "Amazon"
    pd_ = mt.query_price_distribution(con, "electronics")["data"][0]
    ph = r["price_health"]
    assert ph["median_price"] == pd_["median_price"]
    assert ph["trimmed_mean_price"] == pd_["trimmed_mean_price"]
    assert ph["avg_price_raw"] > ph["median_price"]  # raw mean is the skewed one
    an = mt.query_price_anomalies(con, "electronics")["data"]
    assert [a["asin"] for a in r["anomalies"]] == [a["asin"] for a in an[: len(r["anomalies"])]]


@test
def catalog_report_top_n_and_mix_sums():
    r = pt.catalog_report(con, "beauty", top_n=3)
    assert len(r["top_brands"]) <= 3
    assert abs(sum(m["share_pct"] for m in r["cat_l2_mix"]) - 100) < 0.6 or len(r["cat_l2_mix"]) < 7


@test
def catalog_report_no_llm_calls():
    src = (ROOT / "project_tools.py").read_text(encoding="utf-8")
    assert "anthropic" not in src.lower()


@test
def catalog_report_bad_category():
    assert "error" in pt.catalog_report(con, "toys")


# ---------------------------------------------------------- decompose_metric
def _contrib_sum(r: dict) -> float:
    return sum(a["contribution"] for a in r["attribution"])


@test
def decompose_category_vs_pool():
    r = pt.decompose_metric(con, "electronics")
    assert r["proxy_mode"] is True and "PROXY" in r["warning"] and "PROXY" in r["insight"]
    assert r["baseline"] == "all" and r["slice"] == "electronics"
    assert size(r) <= config.TOOL_OUTPUT_MAX_CHARS, size(r)
    g = r["metrics"]["gms_proxy"]
    assert abs(_contrib_sum(r) - (g["slice"] - g["base"])) < 5e-3, (_contrib_sum(r), g)
    assert 0 < r["slice_share_of_baseline_gms_pct"] < 100
    conv = next(a for a in r["attribution"] if a["driver"] == "Conversion")
    assert conv["contribution"] == 0.0
    assert r["metrics"]["conversion"]["slice"] == 0.05


@test
def decompose_brand_vs_category_matches_sql():
    r = pt.decompose_metric(con, "electronics", "Amazon")
    assert r["baseline"] == "electronics" and r["slice"] == "electronics/Amazon"
    n, rat = con.execute("SELECT COUNT(*), SUM(rating_number) FROM products "
                         "WHERE category='electronics' AND LOWER(brand)='amazon'").fetchone()
    assert r["products"] == n
    assert abs(r["metrics"]["traffic"]["slice"] - rat / n) < 0.06
    n2, rat2 = con.execute("SELECT COUNT(*), SUM(rating_number) FROM products "
                           "WHERE category='electronics'").fetchone()
    assert abs(r["metrics"]["traffic"]["base"] - rat2 / n2) < 0.06
    # Amazon listings pull far more ratings per listing than the category average
    assert r["metrics"]["traffic"]["delta_pct"] > 100
    assert r["root_driver"] == "Traffic"
    shares = [a["share_pct"] for a in r["attribution"]]
    assert abs(sum(shares) - 100) < 0.5, shares
    g = r["metrics"]["gms_proxy"]
    assert abs(_contrib_sum(r) - (g["slice"] - g["base"])) < 5e-3


@test
def decompose_negative_delta_direction():
    # Grocery has a much lower ASP than the pooled catalog, so ASP should pull proxy GMS down.
    r = pt.decompose_metric(con, "grocery")
    assert r["metrics"]["asp"]["delta_pct"] < 0
    asp = next(a for a in r["attribution"] if a["driver"] == "ASP")
    assert asp["contribution"] < 0


@test
def decompose_errors():
    assert "error" in pt.decompose_metric(con, "all")
    assert "error" in pt.decompose_metric(con, "toys")
    r = pt.decompose_metric(con, "electronics", "Zzzxqq")
    assert "error" in r and "No brand" in r["error"]
    r2 = pt.decompose_metric(con, "electronics", "andisk")
    assert "SanDisk" in r2["error"]


@test
def decompose_brand_case_insensitive():
    a = pt.decompose_metric(con, "electronics", "samsung")
    b = pt.decompose_metric(con, "electronics", "SAMSUNG")
    assert a["metrics"] == b["metrics"] and a["attribution"] == b["attribution"]


# --------------------------------------------------------------- voc_summary
@test
def voc_real_electronics_with_brand_and_keyword():
    r = pt.voc_summary(con, "electronics", brand="Amazon Basics", keyword="headphone", limit=6)
    assert r["status"] == "ok" and r["sample_size"] > 50
    assert {"avg_rating", "pct_1_2_star", "pct_4_5_star", "pct_verified"} <= set(r)
    assert 1 <= r["avg_rating"] <= 5 and 0 <= r["pct_verified"] <= 100
    assert len(r["top_complaints"]) >= 1 and len(r["top_praise"]) >= 1
    for row in r["top_complaints"]:
        assert row["stars"] <= 2 and isinstance(row["verified"], bool) and row["helpful"] >= 0
        assert len(row["excerpt"]) <= pt.VOC_EXCERPT_MAX
    assert all(row["stars"] >= 4 for row in r["top_praise"])
    helpful = [row["helpful"] for row in r["top_complaints"]]
    assert helpful == sorted(helpful, reverse=True)  # ranked by helpful votes
    assert size(r) <= config.TOOL_OUTPUT_MAX_CHARS, size(r)
    r2 = pt.voc_summary(con, "electronics", brand="amazon basics", keyword="HEADPHONE", limit=6)  # case-insensitive
    assert {k: v for k, v in r.items() if k != "scope"} == {k: v for k, v in r2.items() if k != "scope"}


@test
def voc_unfiltered_includes_brand_per_excerpt():
    r = pt.voc_summary(con, "electronics", keyword="battery")
    assert r["status"] == "ok" and r["sample_size"] > 1000
    assert all("brand" in row and "product" in row for row in r["top_complaints"] + r["top_praise"])
    assert size(r) <= config.TOOL_OUTPUT_MAX_CHARS


@test
def voc_non_electronics_and_edge_cases():
    for cat in ("beauty", "grocery"):
        assert pt.voc_summary(con, cat)["status"] == "no_reviews_available"
    assert "Unknown category" in pt.voc_summary(con, "toys")["error"]
    assert "No brand" in pt.voc_summary(con, "electronics", brand="Zzzqx Nonexistent")["error"]
    r = pt.voc_summary(con, "electronics", keyword="zzzqxnotaword")
    assert r["status"] == "no_matching_reviews"


# -------------------------------------------------------------------- report
print(f"\n{'test':42s} {'result':6s} {'sec':>5s}")
for name, status, sec in results:
    print(f"{name:42s} {status:6s} {sec:5.1f}")
failed = [n for n, s, _ in results if s == "FAIL"]
print(f"\n{len(results) - len(failed)}/{len(results)} passed")

print("\n--- output sizes (chars, compact JSON) ---")
for label, res in [
    ("catalog_report(electronics)", pt.catalog_report(con, "electronics")),
    ("catalog_report(beauty,3)", pt.catalog_report(con, "beauty", 3)),
    ("decompose(electronics)", pt.decompose_metric(con, "electronics")),
    ("decompose(electronics,Amazon)", pt.decompose_metric(con, "electronics", "Amazon")),
    ("voc_summary(amzn basics,headphone)", pt.voc_summary(con, "electronics", "Amazon Basics", "headphone")),
]:
    print(f"{label:34s} {size(res):5d} chars")
sys.exit(1 if failed else 0)
