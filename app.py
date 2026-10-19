"""Streamlit UI for Amazon BA Agent — Amazon aesthetic."""
import html
import io
import json
import time
import traceback

import streamlit as st

import agent
import data_loader
import theme
import ui_helpers as ui

st.set_page_config(page_title="Amazon BA Agent", page_icon="📊",
                   layout="wide", initial_sidebar_state="collapsed")
st.html(theme.CSS)

# Amazon-style smile (orange curve + arrow tip)
LOGO_SVG = ('<svg width="28" height="14" viewBox="0 0 28 14" fill="none">'
            '<path d="M2 3C8 11.5 19 11.5 25 4" stroke="#FF9900" stroke-width="2.6" stroke-linecap="round"/>'
            '<path d="M21 3.2L25.3 3.6L24.7 7.8" stroke="#FF9900" stroke-width="2.2" '
            'stroke-linecap="round" stroke-linejoin="round"/></svg>')
DB_SVG = ('<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="#FF9900" stroke-width="2">'
          '<ellipse cx="12" cy="5" rx="8" ry="3"/><path d="M4 5v14c0 1.7 3.6 3 8 3s8-1.3 8-3V5"/>'
          '<path d="M4 12c0 1.7 3.6 3 8 3s8-1.3 8-3"/></svg>')
INFO_SVG = ('<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="#FF9900" stroke-width="2">'
            '<circle cx="12" cy="12" r="10"/><path d="M12 11v6" stroke-linecap="round"/>'
            '<circle cx="12" cy="7.5" r="1" fill="#FF9900" stroke="none"/></svg>')

SUGGESTED = [
    "For a WBR this week, I need to flag Electronics brands whose selection is growing but whose rating quality is slipping. Show me the top 5 at risk.",
    "How are Amazon Basics headphones performing in Electronics, and what are the top 3 complaints from verified buyers?",
    "I'm a buyer deciding whether to expand our Grocery assortment with a new premium coffee brand. What signals from the catalog should inform this decision?",
    "Surface pricing outliers in Electronics that need buyer review.",
    "What are the top-rated Beauty products with low review coverage?",
    "Break down Grocery assortment by subcategory and share.",
    "Benchmark premium headphones: top 10 by rating volume.",
]

# ---------- state ----------
for k, v in {"messages": [], "total_latency": 0.0, "total_cost": 0.0,
             "pending_prompt": None, "running": False}.items():
    st.session_state.setdefault(k, v)


@st.cache_data(ttl=3600)
def dataset_counts():
    fallback = {"electronics": 1610012, "beauty": 1028914, "grocery": 603274}
    try:
        con = data_loader.connect(read_only=True)
        rows = con.execute("SELECT category, COUNT(*) FROM products GROUP BY category").fetchall()
        con.close()
        got = {str(r[0]).lower(): r[1] for r in rows}
        return {k: got.get(k, v) for k, v in fallback.items()}
    except Exception:
        return fallback


def call_agent(q, on_step=None):
    """Run the agent and return the pieces the UI needs. Never raises."""
    t0 = time.time()
    try:
        r = agent.ask(q, on_step=on_step)
    except Exception:
        return {"text": "**Agent error — paste this to Claude:**\n```\n" + traceback.format_exc() + "\n```",
                "trace": [], "latency": time.time() - t0, "cost": 0.0, "error": True}
    tools = [{k: e.get(k) for k in ("tool", "args", "ms", "cost_usd", "status")}
             for e in r.trace if e.get("type") == "tool"]
    return {"text": r.answer or f"**Error:** {r.error}", "trace": tools, "latency": r.elapsed_s,
            "cost": r.cost_usd, "error": bool(r.error)}


def plural(n):
    return f"{n} tool" + ("" if n == 1 else "s")


def fmt_args(args):
    return ", ".join(f"{k}={v}" for k, v in (args or {}).items()) or "no args"


def trace_expander(m):
    """Collapsed per-answer trace: real tool names, JSON args, latency, cost.
    One HTML block per tool call: stacked st.markdown/st.code elements overlap under the tight theme gaps."""
    tools = m.get("trace") or []
    label = f"How I got this ({plural(len(tools))} · {m.get('latency', 0):.1f}s · ${m.get('cost', 0):.4f})"
    st.markdown("&nbsp;\n\n&nbsp;")  # spacer: Streamlit strips inline styles; the answer's last line overflows its box
    with st.expander(label, expanded=False):
        if not tools:
            st.markdown('<div class="ba-muted">No tool calls were needed.</div>', unsafe_allow_html=True)
        blocks = []
        for i, t in enumerate(tools, 1):
            args = html.escape(json.dumps(t["args"], indent=2, default=str))
            err = "" if t["status"] == "ok" else " · error"
            blocks.append(
                f'<div style="margin:6px 0 12px"><b>{i}. {html.escape(t["tool"])}</b> '
                f'· {t["ms"] / 1000:.1f}s · ${t["cost_usd"] or 0:.4f}{err}'
                f'<pre style="background:#F6F8F8;border:1px solid #D5D9D9;border-radius:8px;padding:8px 10px;'
                f'margin:6px 0 0;font-size:12px;white-space:pre-wrap;word-break:break-all">{args}</pre></div>')
        rest = m.get("cost", 0) - sum(t["cost_usd"] or 0 for t in tools)
        if tools and rest > 0:
            blocks.append(f'<div style="font-size:12px;color:#565959">Tool cost = the model call that requested it. '
                          f'Writing the answer: ${rest:.4f}.</div>')
        if blocks:
            st.markdown("".join(blocks), unsafe_allow_html=True)


def scroll_to_end():
    """Scroll the newest content into view (anchor sits below the bottom padding)."""
    st.html('<div id="ba-end"></div><script>document.getElementById("ba-end")'
            '.scrollIntoView({behavior:"smooth",block:"end"});</script>', unsafe_allow_javascript=True)


def start(q):
    st.session_state.pending_prompt = q
    st.session_state.running = True


def session_markdown():
    out = ["# Amazon BA Agent Session\n"]
    for m in st.session_state.messages:
        out.append(("## Q: " if m["role"] == "user" else "") + m["content"] + "\n")
    out.append(f"\n---\nTotal latency: {st.session_state.total_latency:.1f}s · "
               f"Total cost: ${st.session_state.total_cost:.4f}\n")
    return "\n".join(out)


def session_docx():
    try:
        from docx import Document
    except ImportError:
        return None
    doc = Document()
    doc.add_heading("Amazon BA Agent Session", 0)
    for m in st.session_state.messages:
        if m["role"] == "user":
            doc.add_heading(m["content"], level=2)
        else:
            doc.add_paragraph(m["content"])
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def session_pdf():
    try:
        from fpdf import FPDF
    except ImportError:
        return None
    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("Helvetica", size=10)
    txt = session_markdown().encode("latin-1", "replace").decode("latin-1")
    pdf.multi_cell(0, 5, txt)
    return bytes(pdf.output())


counts = dataset_counts()

# ---------- navbar ----------
st.markdown(f"""
<div class="ba-navbar">
  <div class="ba-navbar-left">{LOGO_SVG}<span class="ba-brand">Amazon BA Agent</span></div>
  <div class="ba-navbar-right">Prakhar Sharma</div>
</div>
<div class="ba-breadcrumb">Home &nbsp;/&nbsp; BA Analytics &nbsp;/&nbsp; Dashboard</div>
""", unsafe_allow_html=True)

busy = st.session_state.running
prompt = st.chat_input("Ask about Amazon product data...", disabled=busy)
if prompt and not busy:
    start(prompt)
    st.rerun()

left, center, right = st.columns([18, 52, 30])

# ---------- LEFT ----------
with left:
    with st.container(key="left_rail"):
        st.markdown('<div class="ba-section-title">Suggested Queries</div>', unsafe_allow_html=True)
        for i, q in enumerate(SUGGESTED):
            if st.button(q, key=f"sug_{i}", use_container_width=True, disabled=busy):
                start(q)
                st.rerun()

        st.markdown('<div class="ba-divider"></div><div class="ba-section-title">Datasets</div>',
                    unsafe_allow_html=True)
        rows = "".join(
            f'<div class="ba-dataset-row">{DB_SVG}<span>{label} &nbsp;·&nbsp; {counts[key]:,}</span></div>'
            for key, label in [("electronics", "Electronics"), ("beauty", "Beauty"), ("grocery", "Grocery")]
        )
        st.markdown(rows, unsafe_allow_html=True)

        if st.button("Clear chat", key="clear_chat", use_container_width=True, disabled=busy):
            st.session_state.messages = []
            st.session_state.total_latency = 0.0
            st.session_state.total_cost = 0.0
            st.rerun()

# ---------- CENTER ----------
with center:
    with st.container(key="center_rail"):
        st.markdown('<div class="ba-results-header">Results</div>', unsafe_allow_html=True)
        if not st.session_state.messages and not busy:
            st.markdown('<div class="ba-empty-state">Ask about brands, pricing or category mix across '
                        'Electronics, Beauty and Grocery, or pick a suggested query on the left.</div>',
                        unsafe_allow_html=True)
        for m in st.session_state.messages:
            with st.container(border=True):
                if m["role"] == "user":
                    st.markdown(f"**Q: {m['content']}**")
                else:
                    st.markdown(ui.escape_dollars(m["content"]))
                    trace_expander(m)

        # a query is running: show its question now, then the live thinking status under it
        q = st.session_state.pending_prompt if busy else None
        if q:
            with st.container(border=True):
                st.markdown(f"**Q: {q}**")
            status = st.status("Agent is thinking…", expanded=True)
            steps_box = status.container(key="live_steps")  # own block so step lines can be spaced in CSS
            steps = {"n": 0}

            def on_step(tool, args, latency, cost):
                steps["n"] += 1
                steps_box.write(f"🔧 {tool} · {fmt_args(args)} · {latency:.1f}s · ${cost:.4f}")
                status.update(label=f"Agent is thinking… (step {steps['n'] + 1})", expanded=True)

            scroll_to_end()
            try:
                r = call_agent(q, on_step)
                n = len(r["trace"])
                status.update(label=f"Done · {plural(n)} · {r['latency']:.1f}s · ${r['cost']:.4f}",
                              state="error" if r["error"] else "complete", expanded=False)
                st.session_state.messages += [
                    {"role": "user", "content": q},
                    {"role": "assistant", "content": r["text"], "trace": r["trace"],
                     "latency": r["latency"], "cost": r["cost"]}]
                st.session_state.total_latency += r["latency"]
                st.session_state.total_cost += r["cost"]
                time.sleep(0.6)  # let the Done state register before the page re-renders
            finally:
                st.session_state.pending_prompt = None
                st.session_state.running = False
            st.session_state.scroll = True
            st.rerun()
        elif st.session_state.pop("scroll", False):
            scroll_to_end()

# ---------- RIGHT ----------
with right:
    with st.container(key="right_rail"):
        st.markdown(f"""
<div class="ba-about-header">{INFO_SVG}<span>About this Agent</span></div>
<div class="ba-about-body">An AI business analyst for Amazon product data. It composes 10 analytical tools over
3.2M real Amazon product records (McAuley dataset) to answer questions a BA would normally run SQL for.</div>
<div class="ba-about-body">What it can answer</div>
<ul class="ba-about-list">
<li>Top brands by rating volume, share, or price</li>
<li>Catalog health checks (price coverage, duplicates, anomalies)</li>
<li>Category composition and segment mix</li>
<li>Metric decomposition (GMS proxy, traffic, ASP)</li>
<li>Price distribution, outliers, premium / value tiers</li>
<li>Product lookup by brand, keyword, or ASIN</li>
<li>Rating leaders and voice-of-customer themes</li>
</ul>
<div class="ba-about-body" style="margin-bottom:6px;">Every answer shows the exact tools used, the SQL arguments,
and the token cost — fully auditable.</div>
""", unsafe_allow_html=True)

        st.markdown(f'<div class="ba-total">Total latency: {st.session_state.total_latency:.1f}s</div>'
                    f'<div class="ba-total">Total cost: ${st.session_state.total_cost:.4f}</div>'
                    f'<div class="ba-export-header">Export Session</div>',
                    unsafe_allow_html=True)

        has = bool(st.session_state.messages)
        st.download_button("Export to Markdown", data=session_markdown() if has else "",
                           file_name="ba_session.md", disabled=not has, use_container_width=True)
        pdf_bytes = session_pdf() if has else None
        st.download_button("Export to PDF", data=pdf_bytes or b"", file_name="ba_session.pdf",
                           disabled=pdf_bytes is None, use_container_width=True)
        docx_bytes = session_docx() if has else None
        st.download_button("Export to Word", data=docx_bytes or b"", file_name="ba_session.docx",
                           disabled=docx_bytes is None, use_container_width=True)
