"""Trends MCP server: monthly review metrics over time.

Tools: get_series, top_movers, detect_anomalies, yoy. Built by pipelines\\build_trends.py.

Everything is monthly. Dates are YYYY-MM-DD and select every month they touch. A month the data does
not fully cover (such as March 2023) is flagged as partial and left out of comparisons.
Metrics: review_count, avg_rating, pct_1_2_star, pct_4_5_star, pct_verified.
"""
import datetime as dt
import statistics
import sys
from pathlib import Path
from typing import Literal

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # v2\, for script execution

from mcp.server.fastmcp import FastMCP  # noqa: E402

from mcp_servers.common.db import connect_derived  # noqa: E402
from mcp_servers.common.util import (add_months, check_category, clip, parse_window, rounded, rows,  # noqa: E402
                                     to_json)

PIPELINE = "build_trends.py"
Metric = Literal["review_count", "avg_rating", "pct_1_2_star", "pct_4_5_star", "pct_verified"]
METRICS = ("review_count", "avg_rating", "pct_1_2_star", "pct_4_5_star", "pct_verified")
GROUPS = {"sub_category": "COALESCE(p.cat_l2, 'Unknown')", "brand": "COALESCE(p.brand, 'Unknown')",
          "product": "t.parent_asin"}
SUMS = ("review_count", "rating_sum", "low_star_count", "high_star_count", "verified_count")
MAX_MONTHS = 60

mcp = FastMCP("trends", instructions=(
    "Monthly metrics from a non-random sample of Electronics reviews ending 2023-03-20. Counts "
    "reflect that sample, not Amazon's sales or traffic. Always state the data window."))


# ----------------------------------------------------------------- helpers
def _value(metric: str, sums: dict):
    n = sums["review_count"]
    if metric == "review_count":
        return int(n)
    if not n:
        return None
    if metric == "avg_rating":
        return rounded(sums["rating_sum"] / n)
    column = {"pct_1_2_star": "low_star_count", "pct_4_5_star": "high_star_count",
              "pct_verified": "verified_count"}[metric]
    return rounded(100 * sums[column] / n, 1)


def _add(items: list[dict]) -> dict:
    return {k: sum(i[k] for i in items) for k in SUMS}


def _check_metric(metric: str) -> None:
    if metric not in METRICS:
        raise ValueError(f"Unknown metric '{metric}'. Use one of: {', '.join(METRICS)}.")


class _Data:
    """Category totals by month, and which months are complete."""

    def __init__(self, con, category: str):
        meta = rows(con, "SELECT first_day, last_day FROM derived.trend_meta WHERE category = ?", [category])
        if not meta:
            raise ValueError(f"No review history for {category}: review text exists for electronics only.")
        self.first_day, self.last_day = meta[0]["first_day"], meta[0]["last_day"]
        columns = ", ".join(SUMS)
        self.totals = {r["month"]: r for r in rows(
            con, f"SELECT month, {columns} FROM derived.trend_monthly "
                 "WHERE category = ? AND parent_asin IS NULL", [category])}

    def complete(self, month: dt.date) -> bool:
        return self.first_day <= month and add_months(month, 1) - dt.timedelta(days=1) <= self.last_day

    def total(self, month: dt.date) -> dict:
        return self.totals.get(month) or {k: 0 for k in SUMS}

    def window(self) -> dict:
        return {"first_day": str(self.first_day), "last_day": str(self.last_day)}


def _months(start: str, end: str) -> list[dt.date]:
    first, last = parse_window(start, end)
    month, months = first.replace(day=1), []
    while month <= last:
        months.append(month)
        month = add_months(month, 1)
        if len(months) > MAX_MONTHS:
            raise ValueError(f"Select at most {MAX_MONTHS} months.")
    return months


def _label(month: dt.date) -> str:
    return f"{month:%Y-%m}"


def _usable(data: _Data, months: list[dt.date], warnings: list[str]) -> list[dt.date]:
    dropped = [m for m in months if not data.complete(m)]
    if dropped:
        warnings.append("Left out (partial or no data): " + ", ".join(_label(m) for m in dropped) + ".")
    return [m for m in months if data.complete(m)]


def _compare(metric: str, current: dict, previous: dict) -> dict:
    now, before = _value(metric, current), _value(metric, previous)
    change = None if now is None or before is None else now - before
    if isinstance(change, float):
        change = rounded(change, 2)
    out = {"current": now, "previous": before, "change": change}
    if metric == "review_count":
        out["change_pct"] = rounded(100 * (now - before) / before, 1) if before else None
    return out


# --------------------------------------------------------------------- tools
@mcp.tool(structured_output=False)
def get_series(category: str, metric: Metric, start: str, end: str, parent_asin: str | None = None) -> str:
    """One metric by month, for a category or (with parent_asin) a single product."""
    check_category(category)
    _check_metric(metric)
    months = _months(start, end)
    with connect_derived("trend_monthly", PIPELINE) as con:
        data = _Data(con, category)
        product = None
        if parent_asin:
            columns = ", ".join(SUMS)
            product = {r["month"]: r for r in rows(
                con, f"SELECT month, {columns} FROM derived.trend_monthly WHERE category = ? AND parent_asin = ?",
                [category, parent_asin.strip().upper()])}
            if not product:
                raise ValueError(f"No reviews for product {parent_asin} in {category}.")
    series = []
    for month in months:
        if not data.first_day.replace(day=1) <= month <= data.last_day:
            continue
        sums = data.total(month) if product is None else product.get(month) or {k: 0 for k in SUMS}
        series.append({"month": _label(month), "value": _value(metric, sums),
                       "reviews": int(sums["review_count"]), "partial": not data.complete(month)})
    warnings = ["Non-random sample."]
    if len(series) < len(months):
        warnings.append("Some requested months are outside the data.")
    if any(p["partial"] for p in series):
        warnings.append("Partial months are flagged: do not compare them with full months.")
    return to_json({"category": category, "metric": metric, "parent_asin": parent_asin, "series": series,
                    "data_window": data.window(), "warnings": warnings})


@mcp.tool(structured_output=False)
def yoy(category: str, start: str, end: str) -> str:
    """Year over year: all metrics for the selected months against the same months a year earlier."""
    check_category(category)
    months = _months(start, end)
    if len(months) > 12:
        raise ValueError("Select at most 12 months for a year-over-year comparison.")
    with connect_derived("trend_monthly", PIPELINE) as con:
        data = _Data(con, category)
    warnings = ["Non-random sample."]
    used = [m for m in _usable(data, months, warnings) if data.complete(add_months(m, -12))]
    if not used:
        raise ValueError(f"No complete months to compare. Data runs {data.first_day} to {data.last_day}.")
    current = _add([data.total(m) for m in used])
    previous = _add([data.total(add_months(m, -12)) for m in used])
    return to_json({
        "category": category, "months": [_label(m) for m in used],
        "compared_with": [_label(add_months(m, -12)) for m in used],
        "metrics": {metric: _compare(metric, current, previous) for metric in METRICS},
        "data_window": data.window(), "warnings": warnings})


@mcp.tool(structured_output=False)
def top_movers(category: str, start: str, end: str, by: Literal["sub_category", "brand", "product"] = "sub_category",
               metric: Metric = "review_count", compare_start: str | None = None, compare_end: str | None = None,
               min_reviews: int = 30, limit: int = 8) -> str:
    """Groups whose metric changed most between two periods.

    Without compare_start and compare_end, compares with the same number of months just before.
    For review_count a group needs `min_reviews` across both periods; for rates, in each period.
    Products have very few reviews each, so prefer sub_category or brand.
    """
    check_category(category)
    _check_metric(metric)
    if by not in GROUPS:
        raise ValueError(f"by must be one of: {', '.join(GROUPS)}.")
    if not 1 <= limit <= 15 or min_reviews < 1:
        raise ValueError("limit must be 1-15 and min_reviews at least 1.")
    months = _months(start, end)
    if (compare_start is None) != (compare_end is None):
        raise ValueError("Give both compare_start and compare_end, or neither.")
    with connect_derived("trend_monthly", PIPELINE) as con:
        data = _Data(con, category)
        warnings = ["Non-random sample."]
        used = _usable(data, months, warnings)
        if not used:
            raise ValueError(f"No complete months selected. Data runs {data.first_day} to {data.last_day}.")
        if compare_start:
            base = _usable(data, _months(compare_start, compare_end), warnings)
        else:
            base = _usable(data, [add_months(used[0], -i) for i in range(len(used), 0, -1)], warnings)
        if not base:
            raise ValueError("The comparison period has no complete months.")
        if len(base) != len(used):
            warnings.append(f"Periods differ in length ({len(used)} vs {len(base)} months).")
        sums = ", ".join(f"SUM(t.{c}) AS {c}" for c in SUMS)

        def grouped(period: list[dt.date]) -> dict[str, dict]:
            marks = ", ".join("?" for _ in period)
            return {r["name"]: r for r in rows(con, f"""
                SELECT {GROUPS[by]} AS name, {sums} FROM derived.trend_monthly t
                LEFT JOIN products p ON p.parent_asin = t.parent_asin AND p.category = t.category
                WHERE t.category = ? AND t.parent_asin IS NOT NULL AND t.month IN ({marks})
                GROUP BY 1""", [category, *period])}

        now, before = grouped(used), grouped(base)
        empty = {k: 0 for k in SUMS}
        movers = []
        for name in set(now) | set(before):
            a, b = now.get(name, empty), before.get(name, empty)
            na, nb = a["review_count"], b["review_count"]
            if (na + nb < min_reviews) if metric == "review_count" else (min(na, nb) < min_reviews):
                continue
            movers.append({"name": name, **_compare(metric, a, b),
                           "current_reviews": int(na), "previous_reviews": int(nb)})
        movers.sort(key=lambda m: (-abs(m["change"] or 0), str(m["name"])))
        movers = movers[:limit]
        if by == "product" and movers:
            marks = ", ".join("?" for _ in movers)
            titles = dict(con.execute(f"SELECT parent_asin, title FROM products WHERE category = ? "
                                      f"AND parent_asin IN ({marks})", [category] + [m["name"] for m in movers]).fetchall())
            for mover in movers:
                mover["title"] = clip(titles.get(mover["name"]), 60)
    if not movers:
        warnings.append(f"No group has enough reviews (min_reviews={min_reviews}).")
    return to_json({
        "category": category, "by": by, "metric": metric, "months": [_label(m) for m in used],
        "compared_with": [_label(m) for m in base], "min_reviews": min_reviews, "movers": movers,
        "data_window": data.window(), "warnings": warnings})


@mcp.tool(structured_output=False)
def detect_anomalies(category: str, metric: Metric, start: str, end: str, z: float = 2.5,
                     baseline_months: int = 12) -> str:
    """Months that differ from the preceding months by more than `z` standard deviations.

    Each complete month is compared with the `baseline_months` complete months before it. Seasonal
    peaks can show up as anomalies.
    """
    check_category(category)
    _check_metric(metric)
    if not 1 <= z <= 5 or not 6 <= baseline_months <= 36:
        raise ValueError("z must be 1-5 and baseline_months 6-36.")
    months = _months(start, end)
    with connect_derived("trend_monthly", PIPELINE) as con:
        data = _Data(con, category)
    warnings = ["Non-random sample."]
    found, checked = [], []
    for month in _usable(data, months, warnings):
        history = [add_months(month, -i) for i in range(baseline_months, 0, -1)]
        if not all(data.complete(m) for m in history):
            continue
        values = [_value(metric, data.total(m)) for m in history]
        now = _value(metric, data.total(month))
        if now is None or any(v is None for v in values):
            continue
        mean, spread = statistics.fmean(values), statistics.stdev(values)
        if not spread:
            continue
        checked.append(month)
        score = (now - mean) / spread
        if abs(score) >= z:
            found.append({"month": _label(month), "value": now, "baseline_mean": rounded(mean),
                          "z": rounded(score), "direction": "high" if score > 0 else "low",
                          "reviews": int(data.total(month)["review_count"])})
    if not checked:
        warnings.append("No month had enough history to test.")
    return to_json({"category": category, "metric": metric, "z_threshold": z, "baseline_months": baseline_months,
                    "months_checked": [_label(m) for m in checked], "anomalies": found,
                    "data_window": data.window(), "warnings": warnings})


if __name__ == "__main__":
    mcp.run()
