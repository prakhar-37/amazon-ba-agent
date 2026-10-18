"""Tests for the Streamlit UI: static checks plus a headless run via streamlit.testing.
Run: python demo\\test_app.py"""
import ast
import sys
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import theme  # noqa: E402
import ui_helpers as ui  # noqa: E402

results = []


def test(fn):
    t0 = time.time()
    try:
        fn()
        results.append((fn.__name__, "PASS", time.time() - t0))
    except Exception:
        results.append((fn.__name__, "FAIL", time.time() - t0))
        traceback.print_exc()
    return fn


SRC = (ROOT / "app.py").read_text(encoding="utf-8")


# ------------------------------------------------------------- static
@test
def app_parses_and_stays_presentation_only():
    tree = ast.parse(SRC)  # smoke-import without executing
    imported = {n.names[0].name for n in ast.walk(tree) if isinstance(n, ast.Import)}
    assert {"streamlit", "agent", "config", "theme"} <= imported
    assert "anthropic" not in imported and "duckdb" not in imported  # no heavy lifting in the UI
    assert SRC.count("agent.ask(") == 1


@test
def css_is_injected_first_and_matches_tokens():
    assert SRC.index("st.set_page_config") < SRC.index("st.markdown(theme.CSS, unsafe_allow_html=True)")
    assert SRC.index("st.markdown(theme.CSS") < SRC.index("st.columns(")
    css = theme.CSS
    for hexv in ("#232F3E", "#131A22", "#FF9900", "#FEBD69", "#007185", "#EAEDED", "#0F1111", "#D5D9D9",
                 "#007600", "#B12704", "#FFA41C"):
        assert hexv.lower() in css.lower(), hexv
    assert "#MainMenu,footer,header{visibility:hidden}" in css
    assert '"Amazon Ember","Helvetica Neue",Arial,sans-serif' in css


@test
def design_rules_hold():
    css = theme.CSS.lower()
    assert "#008080" not in css and "#008080" not in SRC.lower()  # no old teal
    assert "gradient" not in css
    import re
    radii = [float(x) for x in re.findall(r"border-radius:\s*([\d.]+)px", css)]
    assert radii and max(radii) <= 8, radii
    assert re.findall(r"border-radius:\s*(\d+)%", css) == ["50"]  # only the spinner circle
    shadows = re.findall(r"--shadow(?:-h)?:0 (\d+)px (\d+)px rgba", css)
    assert len(shadows) == 2 and max(int(b) for _, b in shadows) <= 5, shadows  # tokens: 1px 2px, 2px 5px
    assert not re.findall(r"box-shadow:\s*\d", css) or all(  # no ad-hoc shadows outside the tokens
        int(m) <= 5 for m in re.findall(r"box-shadow:\s*\d+(?:px)?\s+\d+px\s+(\d+)px", css))
    assert 'primarycolor = "#ff9900"' in (ROOT / ".streamlit" / "config.toml").read_text().lower()


# ---------------------------------------------------------- helpers
@test
def headline_and_dollar_escaping():
    h, b = ui.split_headline("**Beauty is 37% lower** than pool.\n\n- a\n- b")
    assert h == "Beauty is 37% lower than pool." and b.startswith("- a")
    assert ui.split_headline("- only bullets\n- more")[0] == ""
    assert ui.escape_dollars("ASP $24.88 vs $44.24") == "ASP \\$24.88 vs \\$44.24"
    assert ui.escape_dollars(ui.escape_dollars("$5")) == "\\$5"  # idempotent


@test
def stat_cards_from_trace():
    import json
    brands = {"data": [{"brand": "Amazon", "share_pct": 6.5, "ratings": 18950257},
                       {"brand": "Apple", "share_pct": 2.1, "ratings": 6001498}]}
    dec = {"proxy_mode": True, "baseline": "all", "metrics": {
        "gms_proxy": {"delta_pct": -37.0}, "traffic": {"delta_pct": 12.0}, "asp": {"delta_pct": -44.0}}}
    t1 = [{"type": "tool", "tool": "query_top_brands", "status": "ok", "output": json.dumps(brands)}]
    c = ui.stat_cards(t1)
    assert [x["label"] for x in c] == ["Amazon", "Apple"] and c[0]["value"] == "6.5%"
    t2 = [{"type": "tool", "tool": "decompose_metric", "status": "ok",
           "output": json.dumps(dec, separators=(",", ":"))}]
    c2 = ui.stat_cards(t2)
    assert [x["tone"] for x in c2] == ["down", "up", "down"] and c2[0]["value"] == "-37.0%"
    assert ui.has_proxy(t2) and not ui.has_proxy(t1)
    assert ui.stat_cards([{"type": "tool", "tool": "voc_summary", "status": "ok", "output": "{}"}]) == []
    assert ui.stat_cards([]) == []


@test
def exports():
    msgs = [{"role": "user", "content": "q?"},
            {"role": "assistant", "content": "Answer.", "proxy": True, "cost": 0.0123, "latency": 4.2,
             "trace": [{"type": "tool", "tool": "query_top_brands", "args": {"category": "beauty"},
                        "status": "ok", "ms": 55, "preview": "{...}"}]}]
    md = ui.to_markdown(msgs, "claude-sonnet-4-6")
    assert "## You" in md and "## Agent" in md and "query_top_brands" in md and "$0.0123" in md
    assert "Proxy data" in md
    html_doc = ui.to_html(md)
    assert html_doc.startswith("<!doctype html>") and "<h2" in html_doc
    pdf = ui.to_pdf(md)
    assert pdf is None or pdf[:4] == b"%PDF"


@test
def typewriter_reassembles_text():
    out = "".join(ui.typewriter("Price $10 and more text here", chunk=5, delay=0))
    assert out == "Price \\$10 and more text here"


# --------------------------------------------------------- headless run
@test
def app_boots_headless_with_state_and_layout():
    from streamlit.testing.v1 import AppTest
    at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=60).run()
    assert not at.exception, [e.value for e in at.exception]
    for key in ("messages", "agent_history", "session_spend", "queries", "last_trace", "last_totals"):
        assert key in at.session_state, key
    assert at.session_state["messages"] == [] and at.session_state["queries"] == 0
    md = " ".join(m.value for m in at.markdown)
    assert "<style>" in md and "Business Analytics Agent" in md and "Suggested Queries" in md
    assert "Datasets" in md and "1,610,012" in md and "Agent Trace" in md
    assert len(at.button) >= 4  # 3 suggested + clear
    assert len(at.chat_input) == 1 and at.chat_input[0].placeholder == "Ask about Amazon product data..."
    assert "Spend $" in md and "/ $5.00" in md


@test
def clear_chat_resets_state():
    from streamlit.testing.v1 import AppTest
    at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=60).run()
    at.session_state["queries"] = 3
    at.session_state["session_spend"] = 0.5
    at.session_state["messages"] = [{"role": "user", "content": "hi"}]
    at.run()
    next(b for b in at.button if b.label == "Clear chat").click().run()
    assert at.session_state["queries"] == 0 and at.session_state["messages"] == []
    assert at.session_state["session_spend"] == 0.0


# ------------------------------------------------------------- report
print(f"\n{'test':48s} {'result':6s} {'sec':>5s}")
for name, status, sec in results:
    print(f"{name:48s} {status:6s} {sec:5.1f}")
failed = [n for n, s, _ in results if s == "FAIL"]
print(f"\n{len(results) - len(failed)}/{len(results)} passed")
sys.exit(1 if failed else 0)
