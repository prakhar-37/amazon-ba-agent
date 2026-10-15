# BA Agent — analytics agent for Amazon Business Analysts

Tool-use agent over McAuley Amazon Reviews 2023 plus three analysis projects
(WBR, metric decomposition, voice of customer). Streamlit chat UI with an
agent-trace sidebar and per-query cost.

## Setup

- `python -m venv .venv` then `.\.venv\Scripts\Activate.ps1`
- `pip install -r requirements.txt`
- `.env` keys:
  - `ANTHROPIC_API_KEY` — required
  - `AGENT_MODE` — `normal` (Sonnet 4.5) or `cheap` (Haiku 4.5, for debugging)
  - `MAX_TOOL_ITERATIONS=6`, `MAX_TOKENS=1500`
- Smoke test: `python demo\smoke_test.py`

## Data

- `data/meta/` — McAuley meta JSONL (Electronics, Beauty, Grocery)
- `data/gz/` — original `.gz` downloads (safe to delete)
- `data/amazon.duckdb` — built by `python data_loader.py` (~10 s, ~560 MB)
- Table `products`: category, parent_asin, title, brand, average_rating,
  rating_number, price, cat_l2/l3/l4, date_first_available
- Sanity checks: `python demo\check_db.py`

## Known data limits

- Meta has no sales, traffic, rank or time series
  - `rating_number` is the only volume signal
  - Traffic / conversion for decomposition are proxies, flagged as mock
- `price` is null on ~63% of products; price stats use priced rows only
- Review text arrives in Phase 2b (separate download)

## Layout

| File | Job |
|---|---|
| `config.py` | env, paths, models, pricing, teal theme |
| `data_loader.py` | meta JSONL to DuckDB |
| `mcauley_tools.py` | query functions over DuckDB |
| `project_tools.py` | wrappers for WBR rollup, decomposition, VoC |
| `enrichment_tools.py` | review-based enrichment (Phase 2b) |
| `tool_registry.py` | tool schemas and dispatch |
| `agent.py` | tool-use loop, trace, cost |
| `app.py` | Streamlit UI |

## Cost controls

- Sonnet 4.5 primary, Haiku 4.5 debug
- Prompt caching on system prompt and tool schemas
- Tool outputs capped at ~450 tokens at the tool layer
- Max 6 tool iterations, 1500 output tokens per call
- Per-query cost shown in the sidebar
