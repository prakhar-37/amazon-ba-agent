/* ========== NAVBAR + BREADCRUMB ========== */
.ba-navbar {
    background: #232F3E;
    color: white;
    padding: 14px 24px;
    display: flex;
    justify-content: space-between;
    align-items: center;
    position: fixed;
    top: 0; left: 0; right: 0;
    z-index: 100;
    height: 56px;
    box-sizing: border-box;
}
.ba-navbar-left { display: flex; align-items: center; gap: 10px; }
.ba-brand { font-weight: 700; font-size: 17px; color: white; }
.ba-navbar-right { color: white; font-size: 14px; }
.ba-breadcrumb {
    position: fixed; top: 56px; left: 0; right: 0;
    background: #f3f4f6; padding: 8px 24px;
    font-size: 13px; color: #555; z-index: 99;
    border-bottom: 1px solid #e5e7eb;
}
.block-container { padding-top: 110px !important; }

/* ========== LEFT RAIL ========== */
.ba-rail-left {
    background: #131A22; color: white;
    padding: 20px 16px; border-radius: 0;
    min-height: calc(100vh - 110px);
}
.ba-rail-left .ba-section-title {
    color: #FF9900; font-weight: 700; font-size: 15px;
    margin-bottom: 12px; text-transform: none;
}
.ba-rail-left .stButton > button {
    background: white; color: #131A22;
    border: 1px solid #d5d9d9; border-radius: 8px;
    text-align: left; font-size: 13px;
    padding: 10px 12px; margin-bottom: 8px;
    white-space: normal; line-height: 1.3;
    box-shadow: 0 1px 2px rgba(0,0,0,0.05);
}
.ba-rail-left .stButton > button:hover {
    border-color: #FF9900; background: #fff8e7;
}
.ba-rail-left .stButton > button[kind="secondary"]:last-child,
.ba-rail-left div[data-testid="stButton"]:last-of-type > button {
    background: #FEBD69; color: #131A22;
    font-weight: 700; border: none;
}
.ba-dataset-row {
    color: #FF9900; padding: 4px 0; font-size: 13px;
}

/* ========== CENTER RAIL ========== */
.ba-results-header {
    font-weight: 700; font-size: 18px;
    color: #131A22; margin-bottom: 12px;
}
.ba-empty-state {
    background: white; padding: 14px 18px;
    border-radius: 8px; color: #555;
    border: 1px solid #e5e7eb; font-size: 14px;
}
.ba-msg-user {
    background: #232F3E; color: white;
    padding: 10px 14px; border-radius: 8px;
    margin: 8px 0; font-size: 14px;
}
.ba-msg-assistant {
    background: white; color: #131A22;
    padding: 12px 16px; border-radius: 8px;
    margin: 8px 0; border: 1px solid #e5e7eb;
    font-size: 14px; line-height: 1.5;
}

/* ========== RIGHT RAIL ========== */
.ba-rail-right {
    background: white; padding: 16px;
    min-height: calc(100vh - 110px);
    border-left: 1px solid #e5e7eb;
}
.ba-about { margin-bottom: 20px; }
.ba-about-header {
    font-weight: 700; font-size: 14px; color: #FF9900;
    margin-bottom: 8px;
}
.ba-about-body {
    font-size: 13px; color: #333; line-height: 1.5;
    margin-bottom: 10px;
}
.ba-about-sub {
    font-weight: 700; font-size: 13px; color: #131A22;
    margin: 10px 0 6px 0;
}
.ba-about-list {
    font-size: 12.5px; color: #333; padding-left: 18px;
    margin: 0 0 10px 0;
}
.ba-about-list li { margin-bottom: 3px; }
.ba-about-footer {
    font-size: 12.5px; color: #555;
    border-top: 1px solid #eee; padding-top: 10px;
    margin-top: 8px;
}
.ba-trace-header {
    font-weight: 700; font-size: 15px; color: #131A22;
    margin: 16px 0 8px 0;
    border-top: 1px solid #e5e7eb; padding-top: 14px;
}
.ba-trace-empty { color: #666; font-size: 13px; margin-bottom: 10px; }
.ba-trace-row {
    padding: 6px 0; border-bottom: 1px dashed #eee;
    font-size: 12.5px;
}
.ba-trace-tool { font-weight: 600; color: #232F3E; }
.ba-trace-meta { color: #666; font-size: 11px; }
.ba-trace-totals {
    margin-top: 10px; font-size: 13px; color: #131A22;
}
.ba-export-header {
    font-weight: 700; font-size: 14px; color: #FF9900;
    margin: 18px 0 10px 0;
    border-top: 1px solid #e5e7eb; padding-top: 14px;
}
.ba-rail-right .stButton > button {
    background: white; color: #131A22;
    border: 1px solid #d5d9d9; border-radius: 6px;
    font-size: 13px; padding: 8px; margin-bottom: 6px;
    font-weight: 600;
}
.ba-rail-right .stButton > button:disabled {
    background: #f5f5f5; color: #999; border-color: #e5e7eb;
}

/* ========== CHAT INPUT ========== */
[data-testid="stChatInput"] textarea {
    background: white !important; border-radius: 8px !important;
    border: 1px solid #d5d9d9 !important;
}
[data-testid="stChatInputSubmitButton"] {
    background: #FF9900 !important; color: white !important;
}