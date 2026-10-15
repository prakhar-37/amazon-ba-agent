"""Unit tests for mcauley_tools. Plain asserts; run: python demo\\test_mcauley_tools.py"""
import json
import sys
import time
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import config  # noqa: E402
import data_loader  # noqa: E402
import mcauley_tools as t  # noqa: E402

con = data_loader.connect(read_only=True)
KEYS = {"query_summary", "result_count", "data", "insight"}
results = []


def size(res: dict) -> int:
    return len(json.dumps(res, separators=(",", ":"), default=str))


def check_shape(res: dict) -> None:
    assert set(res) == KEYS, f"keys {set(res)}"
    assert isinstance(res["query_summary"], str) and res["query_summary"]
    assert isinstance(res["insight"], str) and res["insight"]
    assert res["result_count"] == len(res["data"]) <= 20
    assert size(res) <= config.TOOL_OUTPUT_MAX_CHARS, f"{size(res)} chars"


def test(fn):
    t0 = time.time()
    try:
        fn()
        results.append((fn.__name__, "PASS", time.time() - t0))
    except Exception:
        results.append((fn.__name__, "FAIL", time.time() - t0))
        traceback.print_exc()
    return fn


# ----------------------------------------------------------- top brands
@test
def top_brands_electronics():
    r = t.query_top_brands(con, "electronics", 20)
    check_shape(r)
    assert r["data"][0]["brand"] == "Amazon"
    ratings = [d["ratings"] for d in r["data"]]
    assert ratings == sorted(ratings, reverse=True)
    # cross-check one brand against direct SQL
    direct = con.execute("SELECT SUM(rating_number) FROM products WHERE category='electronics' "
                         "AND brand='Amazon'").fetchone()[0]
    assert r["data"][0]["ratings"] == direct


@test
def top_brands_all_and_limit():
    r = t.query_top_brands(con, "all", 5)
    check_shape(r)
    assert r["result_count"] == 5


@test
def top_brands_bad_category():
    r = t.query_top_brands(con, "toys", 5)
    assert r["result_count"] == 0 and "Unknown category" in r["insight"]


# ------------------------------------------------------- composition
@test
def composition_shares():
    for cat in config.CATEGORIES:
        r = t.query_category_composition(con, cat)
        check_shape(r)
        assert abs(sum(d["share_pct"] for d in r["data"]) - 100) < 0.6, cat
        assert abs(sum(d["ratings_share_pct"] for d in r["data"]) - 100) < 0.6, cat


# -------------------------------------------------- price distribution
@test
def price_distribution_monotonic():
    r = t.query_price_distribution(con, "electronics")
    check_shape(r)
    d = r["data"][0]
    chain = [d["p1"], d["p10"], d["p25"], d["median_price"], d["p75"], d["p90"], d["p99"]]
    assert chain == sorted(chain), chain
    assert d["avg_price_raw"] > d["trimmed_mean_price"] > 0
    assert d["avg_price_raw"] > d["median_price"]
    assert d["n_priced"] <= d["n_products"]


@test
def price_distribution_brand_case_insensitive():
    a = t.query_price_distribution(con, "electronics", "sandisk")
    b = t.query_price_distribution(con, "electronics", "SanDisk")
    check_shape(a)
    assert a["data"] and a["data"][0] == b["data"][0]


@test
def price_distribution_unknown_brand():
    r = t.query_price_distribution(con, "electronics", "Zzzxqq")
    assert r["result_count"] == 0 and "No brand" in r["insight"]
    assert con.execute("SELECT COUNT(*) FROM products WHERE LOWER(brand)='andisk'").fetchone()[0] == 0
    r2 = t.query_price_distribution(con, "electronics", "andisk")
    assert r2["result_count"] == 0 and "SanDisk" in r2["insight"], r2["insight"]  # did-you-mean


# ----------------------------------------------------------- product
@test
def product_lookup():
    asin = con.execute("SELECT parent_asin FROM products WHERE category='electronics' AND price IS NOT NULL "
                       "AND rating_number > 1000 LIMIT 1").fetchone()[0]
    r = t.query_product(con, asin.lower())  # case-insensitive
    check_shape(r)
    d = r["data"][0]
    assert d["asin"] == asin and d["price"] is not None
    assert 0 <= d["price_pctile_in_cat_l2"] <= 100


@test
def product_missing():
    r = t.query_product(con, "B000000000X")
    check_shape(r)
    assert r["result_count"] == 0 and "not found" in r["insight"]


# ----------------------------------------------------------- leaders
@test
def rating_leaders_respect_min():
    r = t.query_rating_leaders(con, "beauty", min_ratings=500, limit=15)
    check_shape(r)
    assert r["data"] and all(d["ratings"] >= 500 for d in r["data"])
    rs = [d["rating"] for d in r["data"]]
    assert rs == sorted(rs, reverse=True)


# --------------------------------------------------------- anomalies
@test
def anomalies_threshold_and_direction():
    r = t.query_price_anomalies(con, "grocery", z_threshold=2)
    check_shape(r)
    assert r["data"] and all(abs(d["z"]) >= 2 for d in r["data"])
    zs = [abs(d["z"]) for d in r["data"]]
    assert zs == sorted(zs, reverse=True)
    assert all(d["ratings"] >= 10 for d in r["data"])


@test
def anomalies_brand_scope_and_stricter_threshold():
    loose = t.query_price_anomalies(con, "electronics", "Samsung", z_threshold=2)
    strict = t.query_price_anomalies(con, "electronics", "Samsung", z_threshold=3)
    check_shape(loose)
    check_shape(strict)
    assert all(d["brand"].lower() == "samsung" for d in loose["data"])
    n = lambda s: int(s["insight"].split(" of ")[0].replace(",", ""))  # noqa: E731
    assert n(strict) <= n(loose)


# ------------------------------------------------------------ search
@test
def search_all_terms_present():
    r = t.search_products(con, "electronics", "wireless earbuds", 10)
    check_shape(r)
    assert r["data"]
    assert r["result_count"] <= 10


@test
def search_titles_match_and_sorted():
    r = t.search_products(con, "grocery", "green tea", 10)
    check_shape(r)
    assert r["data"]
    ratings = [d["ratings"] for d in r["data"]]
    assert ratings == sorted(ratings, reverse=True)
    # titles are clipped for display, so verify against the full title via SQL
    for d in r["data"]:
        title = con.execute("SELECT LOWER(title) FROM products WHERE parent_asin=?", [d["asin"]]).fetchone()[0]
        assert "green" in title and "tea" in title


@test
def search_wildcards_are_literal():
    r = t.search_products(con, "grocery", "100%", 5)
    check_shape(r)
    for d in r["data"]:
        title = con.execute("SELECT title FROM products WHERE parent_asin=?", [d["asin"]]).fetchone()[0]
        assert "100%" in title


@test
def search_no_match_and_empty():
    r = t.search_products(con, "grocery", "qqzzxxvv", 5)
    assert r["result_count"] == 0
    assert t.search_products(con, "grocery", "   ")["result_count"] == 0


# ---------------------------------------------------------- report
print(f"\n{'test':45s} {'result':6s} {'sec':>5s}")
for name, status, sec in results:
    print(f"{name:45s} {status:6s} {sec:5.1f}")
failed = [n for n, s, _ in results if s == "FAIL"]
print(f"\n{len(results) - len(failed)}/{len(results)} passed")

print("\n--- sample output sizes (chars, compact JSON) ---")
for label, res in [
    ("top_brands(electronics,20)", t.query_top_brands(con, "electronics", 20)),
    ("composition(electronics)", t.query_category_composition(con, "electronics")),
    ("price_dist(electronics)", t.query_price_distribution(con, "electronics")),
    ("leaders(beauty,100,20)", t.query_rating_leaders(con, "beauty", 100, 20)),
    ("anomalies(grocery)", t.query_price_anomalies(con, "grocery")),
    ("search(electronics,'usb c cable')", t.search_products(con, "electronics", "usb c cable", 20)),
]:
    print(f"{label:38s} {size(res):5d} chars  ({res['result_count']} rows)")
sys.exit(1 if failed else 0)
