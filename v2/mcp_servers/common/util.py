"""Small helpers shared by the reviews and trends servers."""
import datetime as dt
import json
import math

CATEGORIES = ("electronics", "beauty", "grocery")


def to_json(obj) -> str:
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False, default=str, allow_nan=False)


def rounded(value, digits: int = 2):
    if value is None or (isinstance(value, float) and not math.isfinite(value)):
        return None
    return round(float(value), digits)


def pct(part, whole, digits: int = 1):
    return round(100 * part / whole, digits) if whole else None


def clip(text: str | None, limit: int) -> str | None:
    if text is None:
        return None
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def rows(con, sql: str, params: list | None = None) -> list[dict]:
    cur = con.execute(sql, params or [])
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def check_category(category: str) -> None:
    if category not in CATEGORIES:
        raise ValueError(f"Unknown category '{category}'. Use one of: {', '.join(CATEGORIES)}.")


def parse_window(start: str, end: str) -> tuple[dt.date, dt.date]:
    """Two YYYY-MM-DD dates, both inclusive."""
    try:
        first, last = dt.date.fromisoformat(start), dt.date.fromisoformat(end)
    except (ValueError, TypeError) as exc:
        raise ValueError("start and end must be dates in YYYY-MM-DD form.") from exc
    if first > last:
        raise ValueError("start must be on or before end.")
    return first, last


def to_ms(day: dt.date) -> int:
    """Unix milliseconds at 00:00 UTC."""
    return int(dt.datetime(day.year, day.month, day.day, tzinfo=dt.timezone.utc).timestamp() * 1000)


def from_ms(ms: int) -> dt.date:
    return dt.datetime.fromtimestamp(ms / 1000, dt.timezone.utc).date()


def add_months(month: dt.date, n: int) -> dt.date:
    """First day of the month `n` months after `month`'s month."""
    index = month.year * 12 + month.month - 1 + n
    return dt.date(index // 12, index % 12 + 1, 1)
