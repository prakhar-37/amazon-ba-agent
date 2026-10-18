"""Pure helpers for app.py: answer formatting, stat cards, exports. No Streamlit imports."""
import html
import io
import json
import re
import time
from datetime import datetime

PROXY_MARKER = '"proxy_mode":true'


# ------------------------------------------------------------------ answer
def split_headline(answer: str) -> tuple[str, str]:
    """First line as plain-text headline, rest as markdown body."""
    lines = (answer or "").strip().splitlines()
    if not lines or re.match(r"^\s*([-*\u2022]|\d+\.)\s", lines[0]):
        return "", (answer or "").strip()
    head = re.sub(r"[*_`#]+", "", lines[0]).strip()
    return head, "\n".join(lines[1:]).strip()


def escape_dollars(text: str) -> str:
    """Streamlit markdown treats $...$ as LaTeX; prices must render literally."""
    return (text or "").replace("\\$", "$").replace("$", "\\$")


def strip_emoji(text: str) -> str:
    """Strip emoji glyphs from agent output. Keeps punctuation and currency symbols."""
    if not text:
        return text
    emoji_pattern = re.compile(
        "[\U0001F300-\U0001F6FF"
        "\U0001F700-\U0001F77F"
        "\U0001F780-\U0001F7FF"
        "\U0001F800-\U0001F8FF"
        "\U0001F900-\U0001F9FF"
        "\U0001FA00-\U0001FAFF"
        "\U00002600-\U000026FF"
        "\U00002700-\U000027BF"
        "\U0001F000-\U0001F02F"
        "\U0001F0A0-\U0001F0FF"
        "\U0001F100-\U0001F1FF"
        "\U0001F200-\U0001F2FF]+",
        flags=re.UNICODE,
    )
    return emoji_pattern.sub("", text).strip()


def typewriter(text: str, chunk: int = 4, delay: float = 0.006):
    """Generator for st.write_stream: yields finished answer in small chunks."""
    text = escape_dollars(strip_emoji(text))
    for i in range(0, len(text), chunk):
        yield text[i:i + chunk]
        time.sleep(delay)


def has_proxy(trace: list[dict]) -> bool:
    return any(e.get("type") == "tool" and PROXY_MARKER in (e.get("output") or "") for e in trace)


# --------------------------------------------------------------- stat cards
def _money(x) -> str:
    return "n/a" if x is None else f"${x:,.2f}"


def _pct(x, signed=False) -> str:
    return "n/a" if x is None else (f"{x:+.1f}%" if signed else f"{x:.1f}%")


def _tone(x) -> str:
    return "" if not x else ("up" if x > 0 else "down")


def _rating_badge(rating) -> str:
    """Numeric rating with a star glyph (not emoji) suitable for stat values."""
    try:
        v = float(rating)
    except (TypeError, ValueError):
        return str(rating)
    return f"{v:.2f} \u2605"


def _card(label, value, sub="", tone=""):
    return {"label": str(label), "value": str(value), "sub": str(sub), "tone": tone}


def stat_cards(trace: list[dict]) -> list[dict]:
    """Up to 3 headline numbers from the last successful tool call."""
    for e in reversed(trace):
        if e.get("type") != "tool" or e.get("status") != "ok":
            continue
        try:
            r = json.loads(e["output"])
        except (KeyError, TypeError, ValueError):
            continue
        name, data = e["tool"], r.get("data") or []
        if name == "query_top_brands":
            return [_card(d["brand"], _pct(d["share_pct"]), f"{d['ratings']:,} ratings") for d in data[:3]]
        if name == "query_category_composition":
            return [_card(d["segment"], _pct(d["share_pct"]), f"{_pct(d['ratings_share_pct'])} of ratings")
                    for d in data[:3]]
        if name == "query_price_distribution" and data:
            d = data[0]
            return [_card("Median price", _money(d["median_price"]), f"{d['n_priced']:,} priced"),
                    _card("Trimmed mean", _money(d["trimmed_mean_price"]), "p1-p99"),
                    _card("Raw mean", _money(d["avg_price_raw"]), "outlier-skewed", "down")]
        if name in ("query_rating_leaders", "search_products"):
            return [_card(d.get("brand") or d["title"], _rating_badge(d["rating"]), f"{d['ratings']:,} ratings")
                    for d in data[:3]]
        if name == "query_price_anomalies":
            return [_card(d["title"], _money(d["price"]), f"z = {d['z']:+.1f}") for d in data[:3]]
        if name == "query_product" and data:
            d = data[0]
            return [_card("Rating", _rating_badge(d['avg_rating']), f"{d['ratings']:,} ratings"),
                    _card("Price", _money(d["price"]), f"p{d['price_pctile_in_cat_l2']:.0f} in segment"
                          if d.get("price_pctile_in_cat_l2") is not None else ""),
                    _card("Rank by ratings", d["ratings_rank_in_cat_l2"].split(" of ")[0], "in segment")]
        if name == "catalog_report":
            top, ph = (r.get("top_brands") or [{}])[0], r.get("price_health") or {}
            return [_card(top.get("brand", "Top brand"), _pct(top.get("share_pct")), "of rating volume"),
                    _card("Median price", _money(ph.get("median_price")), "priced rows only"),
                    _card("Priced products", _pct(ph.get("pct_priced")), "of catalog")]
        if name == "decompose_metric":
            m = r.get("metrics") or {}
            g, t, a = (m.get(k, {}).get("delta_pct") for k in ("gms_proxy", "traffic", "asp"))
            return [_card("Proxy GMS / listing", _pct(g, True), f"vs {r.get('baseline')}", _tone(g)),
                    _card("Traffic (ratings)", _pct(t, True), "per listing", _tone(t)),
                    _card("ASP", _pct(a, True), "trimmed mean", _tone(a))]
        return []
    return []


def stats_html(cards: list[dict]) -> str:
    if not cards:
        return ""
    cells = "".join(
        f'<div class="ba-stat"><div class="ba-stat-l">{html.escape(c["label"])}</div>'
        f'<div class="ba-stat-v {c["tone"]}">{html.escape(c["value"])}</div>'
        f'<div class="ba-stat-s">{html.escape(c["sub"])}</div></div>' for c in cards)
    return f'<div class="ba-stats">{cells}</div>'


# ------------------------------------------------------------------ exports
def to_markdown(messages: list[dict], model: str = "") -> str:
    out = [f"# Amazon BA Agent session", f"_Exported {datetime.now():%Y-%m-%d %H:%M}_"
           + (f" | model `{model}`" if model else ""), ""]
    for m in messages:
        if m["role"] == "user":
            out += [f"## You", m["content"], ""]
            continue
        out += ["## Agent", m.get("content") or f"**Error:** {m.get('error')}", ""]
        if m.get("proxy"):
            out += ["> Proxy data | not real sales", ""]
        tools = [e for e in m.get("trace", []) if e.get("type") == "tool"]
        if tools:
            out += ["<details><summary>Agent trace</summary>", ""]
            for e in tools:
                out += [f"- `{e['tool']}({json.dumps(e['args'])})` -> {e['status']}, {e['ms']} ms",
                        f"  - output: `{e.get('preview', '')}`"]
            out += ["", "</details>", ""]
        if m.get("cost") is not None:
            out += [f"_Cost ${m['cost']:.4f} | {m.get('latency', 0):.1f}s_", ""]
    return "\n".join(out)


def to_html(markdown_text: str) -> str:
    try:
        import markdown2
        body = markdown2.markdown(markdown_text, extras=["tables", "fenced-code-blocks"])
    except ImportError:
        body = "<pre>" + html.escape(markdown_text) + "</pre>"
    css = ("body{font-family:'Inter',Arial,sans-serif;max-width:800px;margin:24px auto;color:#0F1111}"
           "h1,h2{color:#232F3E}h2{border-bottom:2px solid #FF9900;padding-bottom:4px}"
           "code{background:#EAEDED;padding:1px 4px;border-radius:4px}")
    return f"<!doctype html><meta charset='utf-8'><style>{css}</style>{body}"


def to_pdf(markdown_text: str) -> bytes | None:
    """PDF bytes via weasyprint, or None when weasyprint is missing."""
    try:
        from weasyprint import HTML
        return HTML(string=to_html(markdown_text)).write_pdf()
    except Exception:  # noqa: BLE001
        return None


def to_docx(messages: list[dict], model: str = "") -> bytes | None:
    """Word .docx bytes via python-docx, or None when python-docx is missing."""
    try:
        from docx import Document
        from docx.shared import Pt, RGBColor, Inches
    except ImportError:
        return None

    doc = Document()
    for section in doc.sections:
        section.left_margin = Inches(0.8)
        section.right_margin = Inches(0.8)
        section.top_margin = Inches(0.8)
        section.bottom_margin = Inches(0.8)

    title = doc.add_heading("Amazon BA Agent — Session Export", level=0)
    for run in title.runs:
        run.font.color.rgb = RGBColor(0x23, 0x2F, 0x3E)

    meta = doc.add_paragraph()
    meta_run = meta.add_run(f"Exported {datetime.now():%Y-%m-%d %H:%M}"
                            + (f"  |  Model: {model}" if model else ""))
    meta_run.italic = True
    meta_run.font.size = Pt(9)
    meta_run.font.color.rgb = RGBColor(0x56, 0x59, 0x59)

    for m in messages:
        if m["role"] == "user":
            h = doc.add_heading("You", level=2)
            for run in h.runs:
                run.font.color.rgb = RGBColor(0x23, 0x2F, 0x3E)
            doc.add_paragraph(m["content"])
            continue

        h = doc.add_heading("Agent", level=2)
        for run in h.runs:
            run.font.color.rgb = RGBColor(0xFF, 0x99, 0x00)

        if m.get("proxy"):
            warn = doc.add_paragraph()
            warn_run = warn.add_run("Proxy data | not real sales")
            warn_run.bold = True
            warn_run.font.color.rgb = RGBColor(0xC4, 0x50, 0x00)

        content = m.get("content") or f"Error: {m.get('error', 'unknown')}"
        for para in content.split("\n\n"):
            if para.strip():
                doc.add_paragraph(para.strip())

        tools = [e for e in m.get("trace", []) if e.get("type") == "tool"]
        if tools:
            trace_head = doc.add_paragraph()
            trace_run = trace_head.add_run("Agent trace")
            trace_run.bold = True
            trace_run.font.size = Pt(10)
            for e in tools:
                tp = doc.add_paragraph(style="List Bullet")
                tp_run = tp.add_run(f"{e['tool']}({json.dumps(e['args'])}) -> "
                                    f"{e['status']}, {e['ms']} ms")
                tp_run.font.size = Pt(9)
                tp_run.font.name = "Consolas"

        if m.get("cost") is not None:
            cost = doc.add_paragraph()
            cost_run = cost.add_run(f"Cost ${m['cost']:.4f}  |  {m.get('latency', 0):.1f}s")
            cost_run.italic = True
            cost_run.font.size = Pt(9)
            cost_run.font.color.rgb = RGBColor(0x56, 0x59, 0x59)

    buf = io.BytesIO()
    doc.save(buf)
    buf.seek(0)
    return buf.getvalue()