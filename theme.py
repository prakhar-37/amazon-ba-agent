"""Amazon-aesthetic CSS for Amazon BA Agent. Injected once via st.html in app.py."""

CSS = """
<style>
/* ---------- hide Streamlit chrome ---------- */
#MainMenu, footer, .stDeployButton {visibility:hidden;}
header[data-testid="stHeader"], [data-testid="stToolbar"], [data-testid="stDecoration"] {display:none !important;}

:root{--navy:#232F3E;--dark:#131A22;--orange:#FF9900;--yellow:#FEBD69;--bg:#EAEDED;--line:#D5D9D9;}
html, body, .stApp {background:var(--bg) !important;}

/* ---------- page frame ---------- */
.block-container, [data-testid="stMainBlockContainer"]{padding:0 !important;max-width:100% !important;}
[data-testid="stMainBlockContainer"] [data-testid="stVerticalBlock"]{gap:0 !important;}
[data-testid="stHorizontalBlock"]{gap:0 !important;align-items:stretch !important;}
[data-testid="stColumn"]{padding:0 !important;}
.stMarkdown, [data-testid="stMarkdown"]{margin:0 !important;}
[data-testid="stMarkdownContainer"] p{margin:0;}

/* ---------- navbar + breadcrumb (in normal flow, never clipped) ---------- */
.ba-navbar{height:56px;background:var(--navy);display:flex;align-items:center;justify-content:space-between;
  padding:0 22px;box-sizing:border-box;}
.ba-navbar-left{display:flex;align-items:center;gap:12px;}
.ba-brand{color:#fff;font-weight:700;font-size:19px;letter-spacing:.1px;}
.ba-navbar-right{color:#fff;font-size:14px;font-weight:600;}
.ba-breadcrumb{height:34px;background:#F3F4F6;border-bottom:1px solid #E3E6E6;display:flex;align-items:center;
  padding:0 14px;font-size:12px;color:#555;box-sizing:border-box;}

/* ---------- LEFT RAIL ---------- */
.block-container .st-key-left_rail{background:var(--dark);min-height:calc(100vh - 90px);
  padding:22px 0 22px 0 !important;gap:12px !important;box-sizing:border-box;}
.st-key-left_rail [data-testid="stElementContainer"]{padding:0 10px !important;box-sizing:border-box;width:100% !important;}
.ba-section-title{color:var(--orange);font-weight:700;font-size:15px;margin:0 0 2px 0;}
.st-key-left_rail .stButton button{background:#fff !important;border:1px solid var(--line) !important;border-radius:7px !important;
  width:100% !important;height:auto !important;min-height:0 !important;padding:11px 12px !important;
  justify-content:flex-start !important;box-shadow:0 1px 2px rgba(0,0,0,.06);}
.st-key-left_rail .stButton button:hover{border-color:var(--orange) !important;background:#FFF8E7 !important;}
.st-key-left_rail .stButton button *{color:var(--dark) !important;white-space:normal !important;overflow:visible !important;
  text-overflow:clip !important;text-align:left !important;font-size:13.5px !important;line-height:1.4 !important;}
.ba-divider{border-top:1px solid #2B3540;margin:8px 0 10px 0;}
.ba-dataset-row{color:#fff;font-size:13.5px;display:flex;align-items:center;gap:8px;height:25px;}
.ba-dataset-row svg{flex-shrink:0;}
.st-key-left_rail .st-key-clear_chat{margin-top:14px;}
.st-key-left_rail .st-key-clear_chat button{background:var(--yellow) !important;border:none !important;
  justify-content:center !important;padding:10px !important;}
.st-key-left_rail .st-key-clear_chat button *{text-align:center !important;font-weight:700 !important;font-size:13.5px !important;}

/* ---------- CENTER RAIL ---------- */
.block-container .st-key-center_rail{padding:18px 14px 280px 14px !important;gap:12px !important;}
.ba-results-header{font-weight:700;font-size:17px;color:var(--dark);}
.ba-empty-state{background:#fff;border:1px solid #E3E6E6;border-radius:7px;padding:16px 18px;color:#555;font-size:14.5px;
  box-shadow:0 1px 2px rgba(0,0,0,.05);}
.st-key-center_rail [data-testid="stVerticalBlockBorderWrapper"]{background:#fff;}

/* ---------- RIGHT RAIL ---------- */
.block-container .st-key-right_rail{background:#fff;min-height:calc(100vh - 90px);padding:20px 0 24px 0 !important;
  border-left:1px solid #E3E6E6;gap:0 !important;box-sizing:border-box;}
.st-key-right_rail [data-testid="stElementContainer"]{padding:0 16px !important;box-sizing:border-box;width:100% !important;}
.ba-about-header{display:flex;align-items:center;gap:8px;font-size:15px;color:var(--dark);margin-bottom:4px;}
.ba-about-body{font-size:15px;color:#222;line-height:1.6;}
.ba-about-list{font-size:14.5px;color:#222;line-height:1.55;padding-left:22px;margin:8px 0 12px 0;}
.ba-about-list li{margin-bottom:5px;}
.ba-h{font-weight:700;font-size:17px;color:var(--dark);margin:2px 0 12px 0;}
.ba-muted{font-size:11.5px;color:#333;margin-bottom:14px;}
.ba-total{font-size:12.5px;font-weight:700;color:var(--dark);margin-bottom:14px;}
.ba-export-header{color:var(--orange);font-weight:700;font-size:14.5px;margin:12px 0 10px 0;}
.st-key-right_rail .stDownloadButton{margin-bottom:10px;}
.st-key-right_rail .stButton button, .st-key-right_rail .stDownloadButton button{width:100% !important;background:#fff !important;
  border:1px solid var(--line) !important;border-radius:6px !important;padding:9px !important;}
.st-key-right_rail .stDownloadButton button *{font-weight:600 !important;font-size:13px !important;}
.st-key-right_rail .stButton button:disabled, .st-key-right_rail .stDownloadButton button:disabled{background:#fff !important;}
.st-key-right_rail .stDownloadButton button:disabled *{color:#9AA0A6 !important;}

/* ---------- CHAT BAR (unchanged — approved) ---------- */
[data-testid="stBottom"]{position:fixed !important;bottom:120px !important;left:18% !important;width:52% !important;
  right:auto !important;background:transparent !important;z-index:50;}
[data-testid="stBottom"] > div, [data-testid="stBottomBlockContainer"]{background:transparent !important;padding:0 16px !important;max-width:100% !important;}
[data-testid="stChatInput"]{background:#fff !important;border:1px solid var(--line) !important;border-radius:8px !important;box-shadow:0 2px 8px rgba(0,0,0,.08);}
[data-testid="stChatInputSubmitButton"]{background:var(--orange) !important;color:#fff !important;border-radius:6px !important;}

/* live thinking status: step lines + spinner alignment */
.st-key-live_steps [data-testid="stMarkdownContainer"]{margin-bottom:0 !important;}
[data-testid="stMainBlockContainer"] .st-key-live_steps{gap:10px !important;padding:4px 0 6px;}
[data-testid="stExpander"] summary{align-items:center !important;}
[data-testid="stExpander"] summary > span, [data-testid="stExpander"] summary [data-testid="stExpanderIcon"]{display:inline-flex !important;align-items:center !important;align-self:center !important;}
[data-testid="stExpander"] summary p{line-height:1.3 !important;margin:0 !important;}
</style>
"""