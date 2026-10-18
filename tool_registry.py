"""Tool schemas (Anthropic format) and a safe dispatcher for the 10 agent tools.

    TOOLS                         list of tool definitions to pass as `tools=` (last one is cache-marked)
    execute_tool(name, args, con) -> {"status": "ok"|"error", "result": dict|None, "error": str|None}
    to_model_content(envelope)    compact JSON string to send back as the tool_result content

execute_tool never raises: unknown tool, bad arguments and runtime failures all come back as
status="error" with a message the model can act on.
"""
import copy
import json
import re

import config
import mcauley_tools as mt
import project_tools as pt

CATEGORY_ENUM = list(config.CATEGORIES)  # ["electronics", "beauty", "grocery"]

_CATEGORY = {"type": "string", "enum": CATEGORY_ENUM,
             "description": "Product category dataset to query."}
_BRAND = {"type": "string", "description": "Optional brand/store name, e.g. 'Samsung' (case-insensitive, exact match)."}


def _limit(default: int) -> dict:
    return {"type": "integer", "minimum": 1, "maximum": 20,
            "description": f"Max rows to return (default {default}). Output is size-capped, so fewer rows may return."}


def _obj(props: dict, required: list[str]) -> dict:
    return {"type": "object", "properties": props, "required": required, "additionalProperties": False}


# name, callable, description, input_schema
_SPECS = [
    ("query_top_brands", mt.query_top_brands,
     "Use this when the user asks about which brands lead a category, who has the most reviews or demand, "
     "or how concentrated a market is. Ranks brands by total rating volume (a demand proxy, not sales) "
     "and returns share, weighted average rating and median price.",
     _obj({"category": _CATEGORY, "limit": _limit(20)}, ["category"])),

    ("query_category_composition", mt.query_category_composition,
     "Use this when the user asks about what a category is made of, which sub-categories are biggest, "
     "or where catalog share and demand diverge. Returns the sub-category (cat_l2) mix by product share "
     "and by rating-volume share, with median price.",
     _obj({"category": _CATEGORY}, ["category"])),

    ("query_price_distribution", mt.query_price_distribution,
     "Use this when the user asks about typical prices, price ranges or price tiers for a category or brand. "
     "Returns median, trimmed mean (p1-p99), raw mean and percentiles; use the median as the headline, "
     "since raw means are distorted by outlier listings. Only about a third of products carry a price.",
     _obj({"category": _CATEGORY, "brand": _BRAND}, ["category"])),

    ("query_product", mt.query_product,
     "Use this when the user asks about a specific product and gives its ASIN. Returns title, brand, "
     "sub-category path, rating, rating count, price, and its price percentile and rating-volume rank "
     "among peers in the same sub-category.",
     _obj({"parent_asin": {"type": "string", "pattern": "^[A-Za-z0-9]{10}$",
                           "description": "10-character ASIN, e.g. B00MCW7G9M."}}, ["parent_asin"])),

    ("query_rating_leaders", mt.query_rating_leaders,
     "Use this when the user asks about the best-rated or highest-quality products in a category. "
     "Ranks by average rating among products with at least min_ratings ratings, so one-review "
     "products do not dominate.",
     _obj({"category": _CATEGORY,
           "min_ratings": {"type": "integer", "minimum": 1, "maximum": 100000,
                           "description": "Minimum rating count to qualify (default 100)."},
           "limit": _limit(20)}, ["category"])),

    ("query_price_anomalies", mt.query_price_anomalies,
     "Use this when the user asks about unusually priced products, price outliers, suspicious listings "
     "or pricing errors. Flags products whose price is a z-score outlier on ln(price) within the category "
     "or brand, with direction (high/low) and counts.",
     _obj({"category": _CATEGORY, "brand": _BRAND,
           "z_threshold": {"type": "number", "minimum": 1, "maximum": 5,
                           "description": "Absolute z-score cutoff (default 2)."},
           "min_ratings": {"type": "integer", "minimum": 0, "maximum": 100000,
                           "description": "Ignore products with fewer ratings than this (default 10)."}},
          ["category"])),

    ("search_products", mt.search_products,
     "Use this when the user asks about finding products by name or keyword, such as 'wireless earbuds' or "
     "'green tea'. Every word must appear in the title; results are sorted by rating volume and the "
     "insight reports the total match count and median price.",
     _obj({"category": _CATEGORY,
           "keyword": {"type": "string", "minLength": 2, "maxLength": 80,
                       "description": "One or more words; all must appear in the product title."},
           "limit": _limit(20)}, ["category", "keyword"])),

    ("catalog_report", pt.catalog_report,
     "Use this when the user asks about an overview, snapshot or health check of a category, or what is "
     "going on in it. One call returns top brands, sub-category mix, price health, the top price anomaly and "
     "a short narrative; prefer it over chaining the individual queries. Static snapshot, no time trend.",
     _obj({"category": _CATEGORY,
           "top_n": {"type": "integer", "minimum": 1, "maximum": 10,
                     "description": "Brands to include (default 10; output is size-capped)."}},
          ["category"])),

    ("decompose_metric", pt.decompose_metric,
     "Use this when the user asks about why a brand or category over- or under-performs, or what drives its "
     "volume or revenue relative to a baseline. Splits proxy GMS per listing into traffic, conversion "
     "and ASP versus the category (if brand given) or the full catalog. PROXY MODE: built from rating "
     "counts and prices with a fixed 0.05 conversion, not real sales; always say so.",
     _obj({"category": _CATEGORY, "brand": _BRAND}, ["category"])),

    ("voc_summary", pt.voc_summary,
     "Use this when the user asks about customer reviews, complaints, praise, sentiment or review themes. "
     "ELECTRONICS ONLY (other categories return no_reviews_available). Joins written reviews to products and "
     "returns sample_size, avg_rating, pct_1_2_star, pct_4_5_star, pct_verified, plus top_complaints (1-2 star) "
     "and top_praise (4-5 star) excerpts, ranked by helpful votes, each with stars, verified purchase flag, "
     "helpful votes, brand and product. Optional brand and keyword (matched in review title/text) narrow it.",
     _obj({"category": _CATEGORY,
           "brand": _BRAND,
           "keyword": {"type": "string", "maxLength": 80,
                       "description": "Optional word matched in review title or text, e.g. 'battery'."},
           "limit": {"type": "integer", "minimum": 2, "maximum": 10,
                     "description": "Total excerpts, split complaints/praise (default 6). Output is size-capped, "
                                    "so excerpts may be shortened."}},
          ["category"])),
]

_FUNCS = {name: fn for name, fn, _, _ in _SPECS}
_SCHEMAS = {name: schema for name, _, _, schema in _SPECS}

TOOLS: list[dict] = [{"name": n, "description": d, "input_schema": s} for n, _, d, s in _SPECS]
# Cache breakpoint on the last tool: everything above it is cacheable.
TOOLS[-1]["cache_control"] = {"type": "ephemeral"}


def get_tools() -> list[dict]:
    """Deep copy of TOOLS, safe for the caller to mutate."""
    return copy.deepcopy(TOOLS)


# --------------------------------------------------------------- validation
_TYPES = {"string": str, "integer": int, "number": (int, float), "boolean": bool}


def _validate(name: str, args: dict) -> tuple[dict | None, str | None]:
    """Check args against the tool's input_schema. Returns (clean_args, error)."""
    schema = _SCHEMAS[name]
    props, required = schema["properties"], schema["required"]
    unknown = sorted(set(args) - set(props))
    if unknown:
        return None, f"Unknown argument(s) for {name}: {', '.join(unknown)}. Allowed: {', '.join(props)}."
    missing = [r for r in required if args.get(r) in (None, "")]
    if missing:
        return None, f"Missing required argument(s) for {name}: {', '.join(missing)}."
    clean = {}
    for key, val in args.items():
        if val is None:
            continue  # treat null as "not provided"
        spec = props[key]
        py = _TYPES[spec["type"]]
        if isinstance(val, bool) and spec["type"] != "boolean":
            return None, f"'{key}' must be {spec['type']}, got boolean."
        if spec["type"] == "integer" and isinstance(val, float) and val.is_integer():
            val = int(val)
        if not isinstance(val, py):
            return None, f"'{key}' must be {spec['type']}, got {type(val).__name__}."
        if "enum" in spec and val not in spec["enum"]:
            return None, f"'{key}' must be one of {spec['enum']}, got {val!r}."
        if "minimum" in spec and val < spec["minimum"]:
            return None, f"'{key}' must be >= {spec['minimum']}, got {val}."
        if "maximum" in spec and val > spec["maximum"]:
            return None, f"'{key}' must be <= {spec['maximum']}, got {val}."
        if isinstance(val, str):
            val = val.strip()
            if "minLength" in spec and len(val) < spec["minLength"]:
                return None, f"'{key}' must be at least {spec['minLength']} characters."
            if "maxLength" in spec and len(val) > spec["maxLength"]:
                return None, f"'{key}' must be at most {spec['maxLength']} characters."
            if "pattern" in spec and not re.match(spec["pattern"], val):
                return None, f"'{key}' has an invalid format: {val!r}."
        clean[key] = val
    return clean, None


# ----------------------------------------------------------------- dispatch
def _envelope(status: str, result: dict | None = None, error: str | None = None) -> dict:
    return {"status": status, "result": result, "error": error}


def execute_tool(name: str, args: dict | None, con) -> dict:
    """Run one tool. Always returns {"status", "result", "error"}; never raises."""
    try:
        if name not in _FUNCS:
            return _envelope("error", error=f"Unknown tool '{name}'. Available: {', '.join(_FUNCS)}.")
        if args is not None and not isinstance(args, dict):
            return _envelope("error", error=f"Arguments for {name} must be an object.")
        clean, err = _validate(name, dict(args or {}))
        if err:
            return _envelope("error", error=err)
        result = _FUNCS[name](con, **clean)
        if not isinstance(result, dict):
            return _envelope("error", error=f"{name} returned a non-dict result.")
        # Tool-level failures: project tools use {"error": ...}, mcauley tools use query_summary == "error".
        if "error" in result:
            return _envelope("error", error=str(result["error"]))
        if result.get("query_summary") == "error":
            return _envelope("error", error=str(result.get("insight", "Query failed.")))
        return _envelope("ok", result=result)
    except Exception as exc:  # noqa: BLE001 - dispatcher must never raise
        return _envelope("error", error=f"{name} failed: {type(exc).__name__}: {exc}"[:300])


def to_model_content(envelope: dict) -> str:
    """Compact JSON for the tool_result block. Errors are short so the model can self-correct."""
    body = envelope["result"] if envelope["status"] == "ok" else {"error": envelope["error"]}
    return json.dumps(body, separators=(",", ":"), ensure_ascii=False, default=str)


if __name__ == "__main__":
    print(f"Total tools: {len(TOOLS)}")
    for t in TOOLS:
        print(f"  - {t['name']}")
    # Smoke dispatch (read-only so it never fights the app for the DB lock)
    import duckdb

    con = duckdb.connect(str(config.DB_PATH), read_only=True)
    result = execute_tool("query_top_brands", {"category": "electronics", "limit": 5}, con)
    print(result["status"])
