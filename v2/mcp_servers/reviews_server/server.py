"""Reviews MCP server: voice of customer from review text.

Tools: get_complaint_clusters, get_cluster_quotes, search_reviews, sentiment_summary,
append_voc_insight. Resource: memo://voc_insights.

Clusters and sentiment come from pipelines\\build_voc.py (reviews from its --since date onward).
Dates are YYYY-MM-DD, both inclusive. The memo follows the sqlite reference server's
insights-memo pattern: it lives in this process and is lost when the server stops.
"""
import datetime as dt
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # v2\, for script execution

from mcp.server.fastmcp import Context, FastMCP  # noqa: E402
from pydantic import AnyUrl  # noqa: E402

from mcp_servers.common.db import connect, connect_derived  # noqa: E402
from mcp_servers.common.util import (check_category, clip, from_ms, parse_window, pct, rounded,  # noqa: E402
                                     rows, to_json, to_ms)

PIPELINE = "build_voc.py"
MEMO_URI = "memo://voc_insights"
QUOTE_CHARS = 300
MAX_QUOTES = 8
MAX_INSIGHTS = 20

mcp = FastMCP("reviews", instructions=(
    "Voice of customer from a non-random sample of Electronics reviews ending 2023-03-20. "
    "Always state the data window. Quote reviews verbatim."))
_insights: list[str] = []

# One row per distinct review (the source has exact duplicates)
_DISTINCT_REVIEWS = """(SELECT category, parent_asin, user_id, timestamp, ANY_VALUE(rating) AS rating,
    ANY_VALUE(title) AS title, ANY_VALUE(text) AS text, MAX(helpful_vote) AS helpful_vote,
    ANY_VALUE(verified_purchase) AS verified_purchase, COUNT(*) AS copies
    FROM reviews WHERE category = ? AND timestamp >= ? AND timestamp < ?
    GROUP BY category, parent_asin, user_id, timestamp)"""


# ----------------------------------------------------------------- helpers
def _text(raw: str | None) -> str:
    """Review text as written, with HTML line breaks turned into spaces."""
    return " ".join((raw or "").replace("<br />", " ").replace("<br/>", " ").replace("<br>", " ").split())


def _quote(row: dict, excerpt: str) -> dict:
    return {"date": str(from_ms(row["timestamp"])), "stars": int(row["rating"]),
            "verified": bool(row["verified_purchase"]), "helpful_votes": int(row["helpful_vote"]),
            "product": clip(row["product"], 60), "title": clip(_text(row["title"]), 80), "excerpt": excerpt}


def _coverage(con, category: str) -> dict:
    found = rows(con, "SELECT * FROM derived.voc_meta WHERE category = ?", [category])
    if not found:
        raise ValueError(f"No review analysis for {category}: review text exists for electronics only.")
    return found[0]


def _window(con, category: str, start: str, end: str) -> tuple[dt.date, dt.date, dict, list[str]]:
    """Parsed window, build coverage and warnings."""
    check_category(category)
    first, last = parse_window(start, end)
    meta = _coverage(con, category)
    since, until = dt.date.fromisoformat(meta["since"]), dt.date.fromisoformat(meta["until"])
    warnings = ["Non-random sample."]
    if first < since or last > until:
        warnings.append(f"Clusters and sentiment cover {since} to {until}; this window goes beyond that.")
    if meta["sampled"]:
        warnings.append(f"Only {meta['reviews_scored']:,} of {meta['reviews_available']:,} reviews were scored.")
    return first, last, meta, warnings


def _whole_word(term: str) -> str:
    """Regex for one lowercase search word: not inside a longer word; plural s or es allowed.

    Valid for both Python's re and DuckDB's RE2.
    """
    return rf"(?:^|[^a-z0-9]){re.escape(term)}(?:s|es)?(?:$|[^a-z0-9])"


def _check_limit(limit: int, maximum: int) -> None:
    if not 1 <= limit <= maximum:
        raise ValueError(f"limit must be between 1 and {maximum}.")


# --------------------------------------------------------------------- tools
@mcp.tool(structured_output=False)
def get_complaint_clusters(category: str, start: str, end: str, limit: int = 8) -> str:
    """Complaint themes: machine-made clusters of 1-2 star reviews, largest first in the window.

    Each has keyword terms, the review count and share in the window, and the same for the period of
    equal length just before. Cluster names are keywords only: read quotes before naming a theme.
    """
    _check_limit(limit, 12)
    with connect_derived("voc_clusters", PIPELINE) as con:
        first, last, meta, warnings = _window(con, category, start, end)
        previous_first = first - (last - first) - dt.timedelta(days=1)

        def counts(a: dt.date, b: dt.date) -> dict[int, int]:
            return dict(con.execute(
                "SELECT cluster_id, SUM(copies) FROM derived.voc_review_cluster "
                "WHERE category = ? AND timestamp >= ? AND timestamp < ? GROUP BY 1",
                [category, to_ms(a), to_ms(b + dt.timedelta(days=1))]).fetchall())

        now = counts(first, last)
        comparable = previous_first >= dt.date.fromisoformat(meta["since"])
        before = counts(previous_first, first - dt.timedelta(days=1)) if comparable else {}
        names = {r["cluster_id"]: r for r in rows(
            con, "SELECT cluster_id, label, top_terms FROM derived.voc_clusters WHERE category = ?", [category])}
    total, total_before = sum(now.values()), sum(before.values())
    clusters = [{"cluster_id": i, "label": names[i]["label"], "top_terms": names[i]["top_terms"],
                 "reviews": int(n), "share_pct": pct(n, total),
                 "previous_reviews": int(before.get(i, 0)) if comparable else None,
                 "previous_share_pct": pct(before.get(i, 0), total_before) if comparable else None}
                for i, n in sorted(now.items(), key=lambda kv: (-kv[1], kv[0]))[:limit]]
    if not total:
        warnings.append("No 1-2 star reviews in this window.")
    if not comparable:
        warnings.append("No comparable previous period inside the analysed data.")
    return to_json({
        "category": category, "window": {"start": start, "end": end}, "low_star_reviews": int(total),
        "previous_window": {"start": str(previous_first), "end": str(first - dt.timedelta(days=1)),
                            "low_star_reviews": int(total_before)} if comparable else None,
        "clusters": clusters, "warnings": warnings})


@mcp.tool(structured_output=False)
def get_cluster_quotes(category: str, cluster_id: int, start: str, end: str, limit: int = 5) -> str:
    """Verbatim excerpts from one complaint cluster, most helpful and most typical first."""
    _check_limit(limit, MAX_QUOTES)
    with connect_derived("voc_review_cluster", PIPELINE) as con:
        first, last, _, warnings = _window(con, category, start, end)
        info = rows(con, "SELECT label, top_terms FROM derived.voc_clusters WHERE category = ? AND cluster_id = ?",
                    [category, cluster_id])
        if not info:
            raise ValueError(f"No cluster {cluster_id} for {category}. Use get_complaint_clusters for ids.")
        a, b = to_ms(first), to_ms(last + dt.timedelta(days=1))
        in_cluster = con.execute(
            "SELECT COALESCE(SUM(copies), 0) FROM derived.voc_review_cluster WHERE category = ? "
            "AND cluster_id = ? AND timestamp >= ? AND timestamp < ?", [category, cluster_id, a, b]).fetchone()[0]
        found = rows(con, f"""
            SELECT r.*, p.title AS product
            FROM derived.voc_review_cluster c
            JOIN {_DISTINCT_REVIEWS} r USING (category, parent_asin, user_id, timestamp)
            LEFT JOIN products p ON p.parent_asin = r.parent_asin AND p.category = r.category
            WHERE c.cluster_id = ? AND LENGTH(TRIM(r.text)) > 20
            ORDER BY r.helpful_vote DESC, c.distance, r.timestamp, r.user_id LIMIT ?""",
                     [category, a, b, cluster_id, limit])
    return to_json({
        "category": category, "cluster_id": cluster_id, **info[0], "window": {"start": start, "end": end},
        "reviews_in_cluster": int(in_cluster),
        "quotes": [_quote(r, clip(_text(r["text"]), QUOTE_CHARS)) for r in found], "warnings": warnings})


@mcp.tool(structured_output=False)
def search_reviews(category: str, query: str, start: str, end: str, max_stars: int = 5, limit: int = 5) -> str:
    """Reviews whose title or text mentions every word of `query`, matched as whole words.

    A trailing s or es is also accepted ("phone" finds "phones", never "headphone"). `max_stars=2`
    limits to complaints. Returns the match count, its share of all reviews in the window with the
    same star limit, and the most helpful excerpts around the first match. The count is reviews that
    mention the words. It is not the number of reviews about a product or category.
    """
    check_category(category)
    first, last = parse_window(start, end)
    _check_limit(limit, MAX_QUOTES)
    if not 1 <= max_stars <= 5:
        raise ValueError("max_stars must be between 1 and 5.")
    terms = list(dict.fromkeys(query.lower().split()))[:5]
    if not terms or max(len(t) for t in terms) < 2:
        raise ValueError("query needs at least one word of two or more characters.")
    window = [category, to_ms(first), to_ms(last + dt.timedelta(days=1))]
    haystack = "LOWER(COALESCE(r.title, '') || ' ' || COALESCE(r.text, ''))"
    patterns = [_whole_word(t) for t in terms]
    match = " AND ".join(f"regexp_matches({haystack}, ?)" for _ in patterns)
    with connect() as con:
        totals = rows(con, f"""
            SELECT COALESCE(SUM(r.copies), 0) AS in_scope,
                   COALESCE(SUM(r.copies) FILTER (WHERE {match}), 0) AS matching,
                   COALESCE(SUM(r.copies) FILTER (WHERE {match} AND r.rating <= 2), 0) AS low_star
            FROM {_DISTINCT_REVIEWS} r WHERE r.rating <= ?""", patterns + patterns + window + [max_stars])[0]
        found = rows(con, f"""
            SELECT r.*, p.title AS product FROM {_DISTINCT_REVIEWS} r
            LEFT JOIN products p ON p.parent_asin = r.parent_asin AND p.category = r.category
            WHERE r.rating <= ? AND {match}
            ORDER BY r.helpful_vote DESC, r.timestamp DESC, r.user_id LIMIT ?""",
                     window + [max_stars] + patterns + [limit])

    def around(row: dict) -> str:
        text = _text(row["text"])
        hit = re.search(patterns[0], text.lower())
        at = hit.start() if hit else 0  # the match may be in the title only
        begin = max(at - QUOTE_CHARS // 3, 0)
        piece = text[begin:begin + QUOTE_CHARS]
        return ("…" if begin else "") + piece + ("…" if begin + QUOTE_CHARS < len(text) else "")

    warnings = ["Non-random sample.",
                "Counts reviews that mention the words, not reviews about a product or category. "
                "Check excerpts for relevance."]
    if not totals["in_scope"]:
        warnings.append("No review text in this category and window.")
    return to_json({
        "category": category, "query": terms, "window": {"start": start, "end": end}, "max_stars": max_stars,
        "reviews_in_scope": int(totals["in_scope"]), "matching_reviews": int(totals["matching"]),
        "matching_share_pct": pct(totals["matching"], totals["in_scope"], 2),
        "matching_1_2_star": int(totals["low_star"]),
        "quotes": [_quote(r, around(r)) for r in found], "warnings": warnings})


@mcp.tool(structured_output=False)
def sentiment_summary(category: str, start: str, end: str) -> str:
    """Text sentiment (VADER) in a window, overall and by star rating, with text/star mismatches.

    VADER is word-based: it misses sarcasm and often scores factual complaints as neutral or positive.
    """
    with connect_derived("voc_sentiment", PIPELINE) as con:
        first, last, _, warnings = _window(con, category, start, end)
        params = [category, to_ms(first), to_ms(last + dt.timedelta(days=1))]
        where = "FROM derived.voc_sentiment WHERE category = ? AND timestamp >= ? AND timestamp < ?"
        total = rows(con, f"""
            SELECT COALESCE(SUM(copies), 0) AS n, SUM(compound * copies) / SUM(copies) AS compound,
                   SUM(copies) FILTER (WHERE sentiment = 'positive') AS positive,
                   SUM(copies) FILTER (WHERE sentiment = 'neutral') AS neutral,
                   SUM(copies) FILTER (WHERE sentiment = 'negative') AS negative,
                   SUM(copies) FILTER (WHERE rating >= 4) AS high,
                   SUM(copies) FILTER (WHERE rating >= 4 AND sentiment = 'negative') AS high_negative,
                   SUM(copies) FILTER (WHERE rating <= 2) AS low,
                   SUM(copies) FILTER (WHERE rating <= 2 AND sentiment = 'positive') AS low_positive
            {where}""", params)[0]
        by_star = rows(con, f"SELECT CAST(rating AS INTEGER) AS stars, SUM(copies) AS reviews, "
                            f"ROUND(SUM(compound * copies) / SUM(copies), 3) AS avg_compound {where} "
                            f"GROUP BY 1 ORDER BY 1", params)
    if not total["n"]:
        warnings.append("No scored reviews in this window.")
    return to_json({
        "category": category, "window": {"start": start, "end": end}, "reviews": int(total["n"]),
        "avg_compound": rounded(total["compound"], 3),
        "positive_pct": pct(total["positive"] or 0, total["n"]),
        "neutral_pct": pct(total["neutral"] or 0, total["n"]),
        "negative_pct": pct(total["negative"] or 0, total["n"]),
        "by_star": [{**r, "reviews": int(r["reviews"])} for r in by_star],
        "high_star_but_negative_text_pct": pct(total["high_negative"] or 0, total["high"]),
        "low_star_but_positive_text_pct": pct(total["low_positive"] or 0, total["low"]),
        "warnings": warnings})


# ---------------------------------------------------------------------- memo
def _memo() -> str:
    if not _insights:
        return "No voice-of-customer insights recorded yet."
    return "Voice-of-customer insights\n\n" + "\n".join(f"- {i}" for i in _insights)


@mcp.tool(structured_output=False)
async def append_voc_insight(insight: str, ctx: Context = None) -> str:
    """Add one finding to the memo://voc_insights memo."""
    text = clip(insight, 500)
    if not text:
        raise ValueError("insight must not be empty.")
    if len(_insights) >= MAX_INSIGHTS:
        raise ValueError(f"The memo is full ({MAX_INSIGHTS} insights).")
    _insights.append(text)
    if ctx is not None:  # tell subscribed clients the memo changed
        await ctx.session.send_resource_updated(AnyUrl(MEMO_URI))
    return to_json({"recorded": len(_insights)})


@mcp.resource(MEMO_URI, mime_type="text/plain")
def voc_insights() -> str:
    """Insights recorded with append_voc_insight."""
    return _memo()


if __name__ == "__main__":
    mcp.run()
