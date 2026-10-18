"""Streamlit UI for BA Agent — Amazon aesthetic."""
import streamlit as st
import theme
import agent
import ui_helpers
import data_loader

st.set_page_config(
    page_title="Business Analytics Agent",
    page_icon="📊",
    layout="wide",
    initial_sidebar_state="collapsed",
)

st.markdown(theme.CSS, unsafe_allow_html=True)

# Chat bar lift — DO NOT REMOVE
st.html("""
<style>
[data-testid="stBottom"] > div {
    position: fixed !important;
    bottom: 120px !important;
    left: calc(18% + 20px) !important;
    width: calc(52% - 40px) !important;
    z-index: 999 !important;
}
</style>
""")

LOGO_SVG = """<svg width="24" height="24" viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg">
<path d="M3 17C7 20 17 20 21 17" stroke="#FF9900" stroke-width="2.5" stroke-linecap="round"/>
<circle cx="12" cy="10" r="6" stroke="#FF9900" stroke-width="2"/>
</svg>"""

ICON_DATASET = "📦"
ICON_INFO = "ℹ️"

SUGGESTED = [
    "Which brands dominate Electronics selection, and where are the gaps?",
    "Run a WBR-style catalog health scan for Grocery.",
    "How is Amazon's private label performing vs third-party in Beauty?",
    "Surface pricing outliers in Electronics that need buyer review.",
    "What are the top-rated Beauty products with low review coverage?",
    "Break down Grocery assortment by subcategory and share.",
    "Benchmark premium headphones: top 10 by rating volume.",
]

# Session state
if "messages" not in st.session_state:
    st.session_state.messages = []
if "trace" not in st.session_state:
    st.session_state.trace = []
if "total_latency" not in st.session_state:
    st.session_state.total_latency = 0.0
if "total_cost" not in st.session_state:
    st.session_state.total_cost = 0.0
if "pending_prompt" not in st.session_state:
    st.session_state.pending_prompt = None

@st.cache_data(ttl=3600)
def dataset_counts():
    con = data_loader.connect(read_only=True)
    rows = con.execute(
        "SELECT category, COUNT(*) FROM products GROUP BY category"
    ).fetchall()
    con.close()
    return {r[0]: r[1] for r in rows}

counts = dataset_counts()

# Top navbar
st.markdown(f"""
<div class="ba-navbar">
    <div class="ba-navbar-left">{LOGO_SVG}<span class="ba-brand">Business Analytics Agent</span></div>
    <div class="ba-navbar-right">Hi, Prakhar</div>
</div>
<div class="ba-breadcrumb">Home &gt; BA Analytics &gt; Dashboard</div>
""", unsafe_allow_html=True)

# Chat input (floats via st.html lift)
prompt = st.chat_input("Ask about Amazon product data...")

# Three columns
left, center, right = st.columns([18, 52, 30], gap="small")

# ================= LEFT RAIL =================
with left:
    st.markdown('<div class="ba-rail-left">', unsafe_allow_html=True)
    st.markdown('<div class="ba-section-title">Suggested Queries</div>', unsafe_allow_html=True)
    for i, q in enumerate(SUGGESTED):
        if st.button(q, key=f"sug_{i}", use_container_width=True):
            st.session_state.pending_prompt = q
            st.rerun()

    st.markdown('<div class="ba-section-title" style="margin-top:20px;">Datasets</div>', unsafe_allow_html=True)
    for cat_key, label in [("electronics", "Electronics"), ("beauty", "Beauty"), ("grocery", "Grocery")]:
        n = counts.get(cat_key, 0)
        st.markdown(
            f'<div class="ba-dataset-row">{ICON_DATASET} {label} &nbsp;·&nbsp; {n:,}</div>',
            unsafe_allow_html=True
        )

    st.markdown('<div style="margin-top:24px;"></div>', unsafe_allow_html=True)
    if st.button("Clear chat", key="clear_chat", use_container_width=True):
        st.session_state.messages = []
        st.session_state.trace = []
        st.session_state.total_latency = 0.0
        st.session_state.total_cost = 0.0
        st.rerun()
    st.markdown('</div>', unsafe_allow_html=True)

# ================= CENTER RAIL =================
with center:
    st.markdown('<div class="ba-results-header">Results</div>', unsafe_allow_html=True)

    if not st.session_state.messages:
        st.markdown(
            '<div class="ba-empty-state">Ask about brands, pricing or category mix across '
            'Electronics, Beauty and Grocery, or pick a suggested query on the left.</div>',
            unsafe_allow_html=True
        )
    else:
        for msg in st.session_state.messages:
            role_class = "ba-msg-user" if msg["role"] == "user" else "ba-msg-assistant"
            st.markdown(f'<div class="{role_class}">{msg["content"]}</div>', unsafe_allow_html=True)

# ================= RIGHT RAIL =================
with right:
    st.markdown('<div class="ba-rail-right">', unsafe_allow_html=True)

    # About block
    st.markdown(f"""
    <div class="ba-about">
        <div class="ba-about-header">{ICON_INFO} About this Agent</div>
        <div class="ba-about-body">
            An AI business analyst for Amazon product data. It composes 10 analytical tools over
            3.2M real Amazon product records (McAuley dataset) to answer questions a BA would
            normally run SQL for.
        </div>
        <div class="ba-about-sub">What it can answer</div>
        <ul class="ba-about-list">
            <li>Top brands by rating volume, share, or price</li>
            <li>Catalog health checks (price coverage, duplicates, anomalies)</li>
            <li>Category composition and segment mix</li>
            <li>Metric decomposition (GMS proxy, traffic, ASP)</li>
            <li>Price distribution, outliers, premium / value tiers</li>
            <li>Product lookup by brand, keyword, or ASIN</li>
            <li>Rating leaders and voice-of-customer themes</li>
        </ul>
        <div class="ba-about-footer">
            Every answer shows the exact tools used, the SQL arguments, and the token cost —
            fully auditable.
        </div>
    </div>
    """, unsafe_allow_html=True)

    # Agent Trace
    st.markdown('<div class="ba-trace-header">Agent Trace</div>', unsafe_allow_html=True)
    if not st.session_state.trace:
        st.markdown('<div class="ba-trace-empty">No tool calls yet.</div>', unsafe_allow_html=True)
    else:
        for t in st.session_state.trace:
            st.markdown(f"""
            <div class="ba-trace-row">
                <div class="ba-trace-tool">{t.get('tool', 'unknown')}</div>
                <div class="ba-trace-meta">{t.get('latency', 0):.2f}s · ${t.get('cost', 0):.4f}</div>
            </div>
            """, unsafe_allow_html=True)

    st.markdown(
        f'<div class="ba-trace-totals"><b>Total latency:</b> {st.session_state.total_latency:.1f}s<br>'
        f'<b>Total cost:</b> ${st.session_state.total_cost:.4f}</div>',
        unsafe_allow_html=True
    )

    # Export Session block
    has_session = len(st.session_state.messages) > 0
    st.markdown('<div class="ba-export-header">Export Session</div>', unsafe_allow_html=True)
    st.button("Export to Markdown", key="exp_md", disabled=not has_session, use_container_width=True)
    st.button("Export to PDF", key="exp_pdf", disabled=not has_session, use_container_width=True)
    st.button("Export to Word", key="exp_word", disabled=not has_session, use_container_width=True)

    st.markdown('</div>', unsafe_allow_html=True)

# ================= RUN QUERY =================
query_to_run = prompt or st.session_state.pending_prompt
if query_to_run:
    st.session_state.pending_prompt = None
    st.session_state.messages.append({"role": "user", "content": query_to_run})

    with st.spinner("Running agent..."):
        result = agent.run_query(query_to_run)

    st.session_state.messages.append({"role": "assistant", "content": result.get("text", "")})
    st.session_state.trace.extend(result.get("trace", []))
    st.session_state.total_latency += result.get("latency", 0)
    st.session_state.total_cost += result.get("cost", 0)
    st.rerun()