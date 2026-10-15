"""Project-level tools composed from mcauley_tools (meta-only build, no LLM calls).

    catalog_report   - one-call snapshot of a category: brands, mix, price health, anomalies
    decompose_metric - proxy GMS = Traffic x Conversion x ASP for a slice vs its baseline
    voc_summary      - stub: review text is not loaded in this build

Same decomposition math as amazon-metric-decomp (first-order terms + explicit interaction,
sums exactly to the change), re-implemented here so the three original projects stay untouched.
Every function takes a DuckDB connection first and returns a dict under TOOL_OUTPUT_MAX_CHARS.
"""
import json

import config
import mcauley_tools as mt

CONVERSION_PLACEHOLDER = 0.05
PROXY_WARNING = ("PROXY MODE - not real sales data. Traffic=sum(rating_number), "
                 "Conversion=0.05 constant, ASP=trimmed mean price (p1-p99).")


# ----------------------------------------------------------------- helpers
def _size(d: dict) -> int:
    return len(json.dumps(d, separators=(",", ":"), default=str))


def _shrink(out: dict, order: list[tuple[str, int]]) -> dict:
    """Trim list fields (key, min_len) one row at a time, in priority order, until it fits."""
    for key, floor in order:
        while _size(out) > config.TOOL_OUTPUT_MAX_CHARS and len(out[key]) > floor:
            out[key] = out[key][:-1]
    return out


def _err(msg: str) -> dict:
    return {"error": msg}


def _check_category(category: str) -> dict | None:
    if category not in mt.VALID_CATEGORIES:
        return _err(f"Unknown category '{category}'. Use one of: {', '.join(mt.VALID_CATEGORIES)}.")
    return None


def _pct_change(new: float, old: float) -> float | None:
    return None if not old else round(100 * (new / old - 1), 1)


def _money(x) -> str:
    return "n/a" if x is None else f"${x:,.2f}"


# ---------------------------------------------------------- catalog_report
def catalog_report(con, category: str, top_n: int = 10) -> dict:
    """Static catalog snapshot (replaces the WBR rollup in this meta-only build)."""
    if (e := _check_category(category)):
        return e
    top_n = max(1, min(int(top_n), 10))

    brands = mt.query_top_brands(con, category, top_n)
    mix = mt.query_category_composition(con, category)
    price = mt.query_price_distribution(con, category)
    anom = mt.query_price_anomalies(con, category)
    stats = mt.slice_stats(con, category)
    pool = mt.anomaly_pool(con, category)
    if not brands["data"] or not price["data"] or not stats["products"]:
        return _err(f"No usable data for '{category}'.")

    p = price["data"][0]
    top_brands = [{"brand": b["brand"], "share_pct": b["share_pct"], "rating": b["avg_rating"],
                   "med_price": b["med_price"]} for b in brands["data"][:top_n]]
    named_mix = [m for m in mix["data"] if not m["segment"].startswith("Other (")]
    cat_l2_mix = [{"segment": m["segment"], "share_pct": m["share_pct"],
                   "demand_pct": m["ratings_share_pct"]} for m in mix["data"]]
    price_health = {"median_price": p["median_price"], "trimmed_mean_price": p["trimmed_mean_price"],
                    "avg_price_raw": p["avg_price_raw"], "p99": p["p99"], "pct_priced": p["pct_priced"]}
    anomalies = [{"asin": a["asin"], "title": a["title"][:28], "price": a["price"], "z": a["z"]}
                 for a in anom["data"][:5]]

    # ---- text built with string formatting only
    lead = top_brands[0]
    k = min(5, len(top_brands))
    topk_share = round(sum(b["share_pct"] or 0 for b in top_brands[:k]), 1)
    big = named_mix[0]
    gap = max(named_mix, key=lambda m: abs(m["ratings_share_pct"] - m["share_pct"]))
    flagged, high = int(pool["flagged"] or 0), int(pool["high"] or 0)
    out_pct = round(100 * flagged / pool["n"], 1) if pool["n"] else 0.0
    skew = p["avg_price_raw"] / p["median_price"] if p["median_price"] else 1.0

    summary = (f"{category.title()}: {stats['products']:,} products; {lead['brand']} leads with "
               f"{lead['share_pct']}% of rating volume; median price {_money(p['median_price'])} "
               f"({p['pct_priced']}% priced); {out_pct}% price outliers.")
    sentences = [
        f"Top {k} brands hold {topk_share}% of rating volume, led by {lead['brand']} "
        f"(avg {lead['rating']} stars).",
        f"{big['segment']} is {big['share_pct']}% of products; "
        f"{gap['segment']} shows the widest catalog-vs-demand gap "
        f"({gap['share_pct']}% of products, {gap['ratings_share_pct']}% of rating volume).",
        f"Median price is {_money(p['median_price'])} vs a raw mean of {_money(p['avg_price_raw'])}"
        + (" (skewed by outliers)." if skew > 1.3 else "."),
        f"{flagged:,} priced listings ({out_pct}%) sit beyond 2 sigma on ln(price): "
        f"{high:,} high, {flagged - high:,} low.",
    ]
    out = {"summary": summary, "top_brands": top_brands, "cat_l2_mix": cat_l2_mix,
           "price_health": price_health, "anomalies": anomalies, "narrative": " ".join(sentences)}
    return _shrink(out, [("anomalies", 2), ("top_brands", 3), ("cat_l2_mix", 3),
                         ("anomalies", 1), ("top_brands", 1), ("cat_l2_mix", 1)])


# ------------------------------------------------------- decompose_metric
def _slice_metrics(con, category: str, brand: str | None) -> dict | None:
    """Per-listing proxy inputs for a slice, or None when the slice is empty/unpriced."""
    s = mt.slice_stats(con, category, brand)
    d = mt.query_price_distribution(con, category, brand)
    if not s["products"]:
        return None
    asp = d["data"][0]["trimmed_mean_price"] if d["data"] else None
    return {"products": s["products"], "ratings": s["ratings"],
            "traffic": s["ratings"] / s["products"], "asp": asp, "priced": s["priced"]}


def decompose_metric(con, category: str, brand: str | None = None) -> dict:
    """Proxy GMS = Traffic x Conversion x ASP, per listing, slice vs baseline.

    Slice = category (brand=None) or category/brand. Baseline = all three categories
    pooled (brand=None) or the whole category (brand given).
    """
    if (e := _check_category(category)):
        return e
    base_cat = category if brand else "all"
    if category == "all" and not brand:
        return _err("Pick a category or a brand: the baseline for 'all' is itself.")

    sl = _slice_metrics(con, category, brand)
    if sl is None:
        if brand:
            return _err(mt._brand_missing(con, category, brand)["insight"])
        return _err(f"No products in '{category}'.")
    bs = _slice_metrics(con, base_cat, None)
    if sl["asp"] is None or bs is None or bs["asp"] is None:
        return _err("Slice has no priced products, so ASP cannot be proxied.")

    c = CONVERSION_PLACEHOLDER
    gs, gb = sl["traffic"] * c * sl["asp"], bs["traffic"] * c * bs["asp"]
    d_g = gs - gb
    f_traffic = (sl["traffic"] - bs["traffic"]) * c * bs["asp"]
    f_conv = 0.0  # placeholder constant: zero by construction
    f_asp = (sl["asp"] - bs["asp"]) * bs["traffic"] * c
    interaction = d_g - f_traffic - f_conv - f_asp

    def share(x):
        return None if abs(d_g) < 1e-12 else round(100 * x / d_g, 1)

    attribution = [{"driver": "Traffic", "contribution": round(f_traffic, 4), "share_pct": share(f_traffic)},
                   {"driver": "Conversion", "contribution": 0.0, "share_pct": share(f_conv)},
                   {"driver": "ASP", "contribution": round(f_asp, 4), "share_pct": share(f_asp)},
                   {"driver": "Interaction", "contribution": round(interaction, 4), "share_pct": share(interaction)}]
    firsts = [("Traffic", f_traffic), ("ASP", f_asp)]
    same_dir = [x for x in firsts if d_g == 0 or x[1] * d_g > 0]
    root = max(same_dir or firsts, key=lambda x: abs(x[1]))[0]

    tb, tl = bs["ratings"] * bs["asp"], sl["ratings"] * sl["asp"]
    slice_name = f"{category}/{brand}" if brand else category
    base_name = base_cat
    out = {
        "proxy_mode": True,
        "warning": PROXY_WARNING,
        "slice": slice_name, "baseline": base_name, "basis": "per product listing",
        "products": sl["products"],
        "metrics": {
            "gms_proxy": {"slice": round(gs, 3), "base": round(gb, 3), "delta_pct": _pct_change(gs, gb)},
            "traffic": {"slice": round(sl["traffic"], 1), "base": round(bs["traffic"], 1),
                        "delta_pct": _pct_change(sl["traffic"], bs["traffic"])},
            "conversion": {"slice": c, "base": c, "delta_pct": 0.0},
            "asp": {"slice": round(sl["asp"], 2), "base": round(bs["asp"], 2),
                    "delta_pct": _pct_change(sl["asp"], bs["asp"])},
        },
        "attribution": attribution,
        "root_driver": root,
        "slice_share_of_baseline_gms_pct": round(100 * tl / tb, 2) if tb else None,
    }
    direction = "higher" if d_g > 0 else "lower"
    out["insight"] = (
        f"PROXY: {slice_name} has {abs(out['metrics']['gms_proxy']['delta_pct'] or 0):.0f}% {direction} "
        f"proxy GMS per listing than {base_name}; {root} drives most of it "
        f"(traffic {out['metrics']['traffic']['delta_pct']:+.0f}%, ASP {out['metrics']['asp']['delta_pct']:+.0f}%). "
        f"Conversion is a fixed 0.05, so it explains nothing by construction.")
    return out


# ------------------------------------------------------------ voc_summary
def voc_summary(con=None, category: str | None = None, keyword: str | None = None) -> dict:
    """Stub: review text is not loaded, so the agent should route to catalog tools."""
    return {
        "status": "pending_review_data",
        "message": ("Review text not loaded in this build. Ask about product catalog, brands, "
                    "pricing, or category composition instead."),
        "suggested_tools": ["catalog_report", "query_top_brands", "query_price_anomalies"],
    }
