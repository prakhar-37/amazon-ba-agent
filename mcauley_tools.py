"""Query functions over the McAuley `products` table.

Every function takes a DuckDB connection first and returns:
    {"query_summary": str, "result_count": int, "data": list[dict] (<=20), "insight": str}

Output is kept small at this layer (short keys, truncated titles, row trimming to fit
config.TOOL_OUTPUT_MAX_CHARS) so the agent never receives a wall of JSON.

Price rules: every price stat uses priced rows only (~35% of the catalog), reports the
median and the 1st-99th percentile trimmed mean as primary, and keeps the raw mean in
`avg_price_raw` for reference.
"""
import json

import config

TABLE = "products"
MAX_ROWS = 20
TITLE_LEN = 36
CAT_L2 = "COALESCE(cat_l2, main_category, 'Unknown')"
VALID_CATEGORIES = tuple(config.CATEGORIES) + ("all",)


# ----------------------------------------------------------------- internals
def _rows(con, sql: str, params: list | None = None) -> list[dict]:
    cur = con.execute(sql, params or [])
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def _one(con, sql: str, params: list | None = None) -> dict:
    rows = _rows(con, sql, params)
    return rows[0] if rows else {}


def _where(category: str, brand: str | None = None, extra: str = "") -> tuple[str, list]:
    clauses, params = [], []
    if category != "all":
        clauses.append("category = ?")
        params.append(category)
    if brand:
        clauses.append("LOWER(brand) = LOWER(?)")
        params.append(brand.strip())
    if extra:
        clauses.append(extra)
    return (" AND ".join(clauses) or "TRUE"), params


def _clip(s: str | None, n: int = TITLE_LEN) -> str | None:
    if s is None:
        return None
    s = " ".join(s.split())
    return s if len(s) <= n else s[: n - 1] + "…"


def _r(x, nd: int = 2):
    return None if x is None else round(float(x), nd)


def _usd(x) -> str:
    return "n/a" if x is None else f"${x:,.2f}"


def _finish(summary: str, data: list[dict], insight: str) -> dict:
    """Assemble the result and trim trailing rows until it fits the tool-output cap."""
    data = data[:MAX_ROWS]
    n0 = len(data)
    out = {"query_summary": summary, "result_count": n0, "data": data, "insight": insight}

    def size() -> int:
        return len(json.dumps(out, separators=(",", ":"), default=str))

    while size() > config.TOOL_OUTPUT_MAX_CHARS and len(out["data"]) > 1:
        out["data"] = out["data"][:-1]
        out["result_count"] = len(out["data"])
        out["insight"] = f"{insight} (output capped: {len(out['data'])} of {n0} rows shown)"
    return out


def _error(msg: str) -> dict:
    return {"query_summary": "error", "result_count": 0, "data": [], "insight": msg}


def _bad_category(category: str) -> dict | None:
    if category not in VALID_CATEGORIES:
        return _error(f"Unknown category '{category}'. Use one of: {', '.join(VALID_CATEGORIES)}.")
    return None


def _brand_missing(con, category: str, brand: str) -> dict:
    where, params = _where(category, extra="brand ILIKE ?")
    near = _rows(con, f"""SELECT brand, SUM(rating_number) AS r FROM {TABLE}
                          WHERE {where} GROUP BY 1 ORDER BY 2 DESC LIMIT 3""",
                 params + [f"%{brand.strip()}%"])
    hint = (" Closest brands: " + ", ".join(n["brand"] for n in near) + ".") if near else ""
    return _error(f"No brand '{brand}' in {category}.{hint}")


def _scope(category: str, brand: str | None) -> str:
    return f"{category}" + (f" / {brand}" if brand else "")


# --------------------------------------------------------------------- tools
def query_top_brands(con, category: str, limit: int = 20) -> dict:
    """Top brands by total rating_number (review volume proxy)."""
    if (e := _bad_category(category)):
        return e
    limit = max(1, min(int(limit), MAX_ROWS))
    where, params = _where(category, extra="brand IS NOT NULL")
    total = _one(con, f"SELECT SUM(rating_number) AS t, COUNT(DISTINCT brand) AS nb FROM {TABLE} WHERE {where}", params)
    rows = _rows(con, f"""
        SELECT brand, SUM(rating_number) AS ratings, COUNT(*) AS products,
               SUM(average_rating * rating_number) / NULLIF(SUM(rating_number), 0) AS avg_rating,
               MEDIAN(price) AS med_price
        FROM {TABLE} WHERE {where} GROUP BY brand ORDER BY ratings DESC LIMIT ?""", params + [limit])
    t = total["t"] or 0
    data = [{"brand": _clip(r["brand"], 28), "ratings": int(r["ratings"]),
             "share_pct": _r(100 * r["ratings"] / t, 1) if t else None,
             "products": r["products"], "avg_rating": _r(r["avg_rating"]),
             "med_price": _r(r["med_price"])} for r in rows]
    top5 = sum(r["share_pct"] or 0 for r in data[:5])
    insight = (f"{data[0]['brand']} leads with {data[0]['share_pct']}% of rating volume; "
               f"top 5 hold {top5:.1f}% across {total['nb']:,} brands. "
               f"Rating volume is a demand proxy, not units sold.") if data else "No brands found."
    return _finish(f"Top {limit} brands in {category} by total rating_number", data, insight)


def query_category_composition(con, category: str) -> dict:
    """cat_l2 breakdown: product share, rating-volume share, median price."""
    if (e := _bad_category(category)):
        return e
    where, params = _where(category)
    rows = _rows(con, f"""
        SELECT {CAT_L2} AS segment, COUNT(*) AS products, SUM(rating_number) AS ratings,
               MEDIAN(price) AS med_price
        FROM {TABLE} WHERE {where} GROUP BY 1 ORDER BY products DESC""", params)
    if not rows:
        return _error(f"No products in {category}.")
    tp = sum(r["products"] for r in rows)
    tr = sum(r["ratings"] or 0 for r in rows) or 1

    def build(n_keep: int) -> list[dict]:
        keep, rest = rows[:n_keep], rows[n_keep:]
        out = [{"segment": _clip(r["segment"], 30), "products": r["products"],
                "share_pct": _r(100 * r["products"] / tp, 1),
                "ratings_share_pct": _r(100 * (r["ratings"] or 0) / tr, 1),
                "med_price": _r(r["med_price"])} for r in keep]
        if rest:  # fold the tail into one row so shares always sum to 100
            rp, rr = sum(r["products"] for r in rest), sum(r["ratings"] or 0 for r in rest)
            out.append({"segment": f"Other ({len(rest)} segments)", "products": rp,
                        "share_pct": _r(100 * rp / tp, 1),
                        "ratings_share_pct": _r(100 * rr / tr, 1), "med_price": None})
        return out

    n_keep = min(len(rows), MAX_ROWS - 1)
    while n_keep > 3 and len(json.dumps(build(n_keep), separators=(",", ":"))) > config.TOOL_OUTPUT_MAX_CHARS - 330:
        n_keep -= 1
    data = build(n_keep)
    named = data[:n_keep]
    # largest gap between catalog share and demand share
    gap = max(named, key=lambda d: abs(d["ratings_share_pct"] - d["share_pct"]))
    insight = (f"{len(rows)} segments; '{named[0]['segment']}' is {named[0]['share_pct']}% of products. "
               f"Biggest catalog-vs-demand gap: '{gap['segment']}' "
               f"({gap['share_pct']}% of products, {gap['ratings_share_pct']}% of rating volume).")
    return _finish(f"cat_l2 composition of {category} ({tp:,} products)", data, insight)


def query_price_distribution(con, category: str, brand: str | None = None) -> dict:
    """Median, trimmed mean (p1-p99) and percentiles. Priced rows only."""
    if (e := _bad_category(category)):
        return e
    where, params = _where(category, brand)
    n = _one(con, f"SELECT COUNT(*) AS n, COUNT(price) AS priced FROM {TABLE} WHERE {where}", params)
    if not n["n"]:
        return _brand_missing(con, category, brand) if brand else _error(f"No products in {category}.")
    if not n["priced"]:
        return _finish(f"Price distribution, {_scope(category, brand)}", [],
                       f"None of {n['n']:,} products have a price.")
    q = _one(con, f"""
        SELECT QUANTILE_CONT(price, 0.01) AS p1,  QUANTILE_CONT(price, 0.10) AS p10,
               QUANTILE_CONT(price, 0.25) AS p25, MEDIAN(price) AS median,
               QUANTILE_CONT(price, 0.75) AS p75, QUANTILE_CONT(price, 0.90) AS p90,
               QUANTILE_CONT(price, 0.99) AS p99, AVG(price) AS raw_mean
        FROM {TABLE} WHERE {where} AND price IS NOT NULL""", params)
    trimmed = _one(con, f"""SELECT AVG(price) AS m FROM {TABLE}
                            WHERE {where} AND price BETWEEN ? AND ?""", params + [q["p1"], q["p99"]])["m"]
    row = {"median_price": _r(q["median"]), "trimmed_mean_price": _r(trimmed),
           "avg_price_raw": _r(q["raw_mean"]), "p1": _r(q["p1"]), "p10": _r(q["p10"]),
           "p25": _r(q["p25"]), "p75": _r(q["p75"]), "p90": _r(q["p90"]), "p99": _r(q["p99"]),
           "n_priced": n["priced"], "n_products": n["n"],
           "pct_priced": _r(100 * n["priced"] / n["n"], 1)}
    skew = q["raw_mean"] / q["median"] if q["median"] else None
    skew_note = " (outlier-driven)" if skew and skew > 1.3 else ""
    insight = (f"Median {_usd(row['median_price'])}, trimmed mean {_usd(row['trimmed_mean_price'])}; "
               f"raw mean {_usd(row['avg_price_raw'])} is {skew:.1f}x the median{skew_note}. "
               f"{row['pct_priced']}% of products carry a price.")
    return _finish(f"Price distribution, {_scope(category, brand)} (priced rows only)", [row], insight)


def query_product(con, parent_asin: str) -> dict:
    """Full meta record for one ASIN, plus its price and rating-volume rank within cat_l2."""
    asin = (parent_asin or "").strip().upper()
    rows = _rows(con, f"""
        SELECT category, parent_asin, title, brand, main_category, cat_l2, cat_l3, cat_l4,
               average_rating, rating_number, price, date_first_available
        FROM {TABLE} WHERE parent_asin = ? LIMIT 3""", [asin])
    if not rows:
        return _finish(f"Product {asin}", [], f"ASIN {asin} not found in the loaded catalog.")
    data = []
    for r in rows:
        peers = _one(con, f"""
            SELECT COUNT(*) AS n, COUNT(price) AS np,
                   SUM(CASE WHEN price <= ? THEN 1 ELSE 0 END) AS cheaper_eq,
                   SUM(CASE WHEN rating_number >= ? THEN 1 ELSE 0 END) AS more_rated
            FROM {TABLE} WHERE category = ? AND {CAT_L2} = ?""",
                     [r["price"], r["rating_number"], r["category"], r["cat_l2"] or r["main_category"] or "Unknown"])
        data.append({
            "asin": r["parent_asin"], "title": _clip(r["title"], 90), "category": r["category"],
            "brand": r["brand"], "cat_path": " > ".join(x for x in (r["cat_l2"], r["cat_l3"], r["cat_l4"]) if x),
            "avg_rating": r["average_rating"], "ratings": r["rating_number"], "price": r["price"],
            "first_available": str(r["date_first_available"]) if r["date_first_available"] else None,
            "price_pctile_in_cat_l2": _r(100 * peers["cheaper_eq"] / peers["np"], 0)
            if r["price"] is not None and peers["np"] else None,
            "ratings_rank_in_cat_l2": f"{peers['more_rated']:,} of {peers['n']:,}",
        })
    d = data[0]
    insight = (f"{d['brand'] or 'Unknown brand'}; {d['avg_rating']} stars on {d['ratings']:,} ratings; "
               f"ranks #{d['ratings_rank_in_cat_l2']} by rating volume in its segment"
               + (f"; price at p{int(d['price_pctile_in_cat_l2'])} of segment." if d["price_pctile_in_cat_l2"] is not None
                  else "; no price listed."))
    return _finish(f"Product {asin}", data, insight)


def query_rating_leaders(con, category: str, min_ratings: int = 100, limit: int = 20) -> dict:
    """Highest average_rating among products with at least `min_ratings` ratings."""
    if (e := _bad_category(category)):
        return e
    limit = max(1, min(int(limit), MAX_ROWS))
    where, params = _where(category, extra="rating_number >= ? AND average_rating IS NOT NULL")
    pool = _one(con, f"SELECT COUNT(*) AS n, AVG(average_rating) AS m FROM {TABLE} WHERE {where}",
                params + [int(min_ratings)])
    rows = _rows(con, f"""
        SELECT parent_asin, title, brand, average_rating, rating_number, price
        FROM {TABLE} WHERE {where}
        ORDER BY average_rating DESC, rating_number DESC LIMIT ?""", params + [int(min_ratings), limit])
    data = [{"asin": r["parent_asin"], "title": _clip(r["title"]), "brand": _clip(r["brand"], 20),
             "rating": r["average_rating"], "ratings": r["rating_number"], "price": r["price"]} for r in rows]
    if not data:
        return _finish(f"Rating leaders in {category}", [], f"No products with >= {min_ratings} ratings.")
    top_brand = max({d["brand"] for d in data if d["brand"]},
                    key=lambda b: sum(1 for d in data if d["brand"] == b), default=None)
    insight = (f"{pool['n']:,} products have >= {min_ratings} ratings (mean {pool['m']:.2f}); "
               f"the top {len(data)} sit at {data[-1]['rating']}-{data[0]['rating']}"
               + (f", led by {top_brand}." if top_brand else "."))
    return _finish(f"Top {limit} by avg_rating in {category} with >= {min_ratings} ratings", data, insight)


def _anomaly_cte(category: str, brand: str | None) -> tuple[str, list]:
    where, params = _where(category, brand, "price > 0")
    return f"""
        WITH base AS (SELECT parent_asin, title, brand, price, rating_number, LN(price) AS lp
                      FROM {TABLE} WHERE {where}),
        bnd AS (SELECT QUANTILE_CONT(lp, 0.01) AS lo, QUANTILE_CONT(lp, 0.99) AS hi FROM base),
        st AS (SELECT AVG(lp) AS mu, STDDEV_SAMP(lp) AS sd
               FROM base, bnd WHERE lp BETWEEN lo AND hi),
        sc AS (SELECT b.*, (b.lp - st.mu) / NULLIF(st.sd, 0) AS z, EXP(st.mu) AS typical
               FROM base b, st)""", params


def anomaly_pool(con, category: str, brand: str | None = None,
                 z_threshold: float = 2.0, min_ratings: int = 10) -> dict:
    """Counts behind query_price_anomalies: n priced, flagged, high, typical price."""
    cte, params = _anomaly_cte(category, brand)
    return _one(con, cte + """ SELECT COUNT(*) AS n, ANY_VALUE(typical) AS typical,
                SUM(CASE WHEN ABS(z) >= ? AND rating_number >= ? THEN 1 ELSE 0 END) AS flagged,
                SUM(CASE WHEN z >= ? AND rating_number >= ? THEN 1 ELSE 0 END) AS high
                FROM sc""", params + [z_threshold, min_ratings, z_threshold, min_ratings])


def slice_stats(con, category: str, brand: str | None = None) -> dict:
    """Raw totals for a category/brand slice: products, priced, total ratings, weighted rating."""
    where, params = _where(category, brand)
    s = _one(con, f"""SELECT COUNT(*) AS products, COUNT(price) AS priced,
                             COALESCE(SUM(rating_number), 0) AS ratings,
                             SUM(average_rating * rating_number) / NULLIF(SUM(rating_number), 0) AS avg_rating
                      FROM {TABLE} WHERE {where}""", params)
    s["ratings"] = int(s["ratings"] or 0)
    return s


def query_price_anomalies(con, category: str, brand: str | None = None,
                          z_threshold: float = 2.0, min_ratings: int = 10) -> dict:
    """Products whose price is a z-score outlier within the category (or brand).

    z is computed on ln(price) because prices are right-skewed; mean/std come from the
    1st-99th percentile of ln(price) so junk listings don't inflate the std.
    """
    if (e := _bad_category(category)):
        return e
    cte, params = _anomaly_cte(category, brand)
    pool = anomaly_pool(con, category, brand, z_threshold, min_ratings)
    if not pool["n"]:
        return _brand_missing(con, category, brand) if brand else _finish(
            f"Price anomalies, {_scope(category, brand)}", [], "No priced products in scope.")
    rows = _rows(con, cte + """ SELECT parent_asin, title, brand, price, z, rating_number FROM sc
                WHERE ABS(z) >= ? AND rating_number >= ?
                ORDER BY ABS(z) DESC, rating_number DESC, parent_asin LIMIT ?""",
                 params + [z_threshold, min_ratings, MAX_ROWS])
    data = [{"asin": r["parent_asin"], "title": _clip(r["title"], 32), "brand": _clip(r["brand"], 16),
             "price": _r(r["price"]), "z": _r(r["z"], 1), "ratings": r["rating_number"]} for r in rows]
    flagged, high = int(pool["flagged"] or 0), int(pool["high"] or 0)
    insight = (f"{flagged:,} of {pool['n']:,} priced products ({100 * flagged / pool['n']:.1f}%) are beyond "
               f"{z_threshold} sigma on ln(price) with >= {min_ratings} ratings: {high:,} unusually high, "
               f"{flagged - high:,} unusually low. Typical (geometric-mean) price {_usd(pool['typical'])}.")
    return _finish(f"Price anomalies in {_scope(category, brand)}, |z|>={z_threshold} on ln(price), top {MAX_ROWS} by |z|",
                   data, insight)


def search_products(con, category: str, keyword: str, limit: int = 20) -> dict:
    """Case-insensitive title search; every word in `keyword` must appear. Sorted by rating volume."""
    if (e := _bad_category(category)):
        return e
    terms = [t for t in (keyword or "").split() if t][:5]
    if not terms:
        return _error("Empty keyword.")
    limit = max(1, min(int(limit), MAX_ROWS))
    where, params = _where(category, extra=" AND ".join(["title ILIKE ? ESCAPE '\\'"] * len(terms)))
    params += ["%" + t.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%" for t in terms]
    tot = _one(con, f"SELECT COUNT(*) AS n, MEDIAN(price) AS med, SUM(rating_number) AS r FROM {TABLE} WHERE {where}", params)
    rows = _rows(con, f"""
        SELECT parent_asin, title, brand, average_rating, rating_number, price
        FROM {TABLE} WHERE {where} ORDER BY rating_number DESC LIMIT ?""", params + [limit])
    data = [{"asin": r["parent_asin"], "title": _clip(r["title"]), "brand": _clip(r["brand"], 20),
             "rating": r["average_rating"], "ratings": r["rating_number"], "price": r["price"]} for r in rows]
    label = f"'{' '.join(terms)}' in {category}"
    if not data:
        return _finish(f"Title search {label}", [], "No matches. Try fewer or broader words.")
    brands = {}
    for r in rows:
        brands[r["brand"]] = brands.get(r["brand"], 0) + (r["rating_number"] or 0)
    lead = max(brands, key=brands.get)
    insight = (f"{tot['n']:,} titles match; median price {_usd(tot['med'])}; "
               f"{lead} leads the top {len(data)} by rating volume.")
    return _finish(f"Title search {label}, top {limit} by rating_number", data, insight)
