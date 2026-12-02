# BA Agent v2

Amazon Business Analyst agent: a router in front of an orchestrator-workers system, with an
optional evaluator-optimizer at the end. The lead runs on the Claude Agent SDK.

## Dataset

Source: McAuley Amazon Reviews 2023. Full corpus, as stated in the project plan (not held here):
about 571M reviews, 33 categories, May 1996 to Sep 2023, Unix millisecond timestamps.

**What is actually loaded** (`..\data\amazon.duckdb`, read-only, profiled 2026-12-01):

| Table | Rows | Coverage |
|---|---|---|
| `products` | 3,242,200 | electronics 1,610,012; beauty 1,028,914; grocery 603,274 |
| `reviews` | 500,000 | **electronics only**, 1998-03-03 to **2023-03-20** |

- `category` values are lowercase: `electronics`, `beauty`, `grocery`.
- `reviews.timestamp` is Unix milliseconds.
- The review sample is the first 500K lines of a file grouped by user. It is not random, so do not
  present its counts or shares as representative of Amazon or of the full corpus.
- There is no data for Q2 2023 onward after 20 Mar, so none for Q3 2023. March 2023 is partial.
  The latest full quarter is **Q4 2022** (13,507 reviews). Test questions use Q4 2022 Electronics.
- Join `reviews` to `products` on `(parent_asin, category)`; the pair is unique in `products`.
- `products` is one snapshot: no sales, traffic, rank, orders or history. `rating_number` is a
  demand proxy, not units sold. About 35% of products have a price.
- Anything about change over time can only come from `reviews`.

Every analyst prompt and the narrative writer must state the data window.

## Derived data (pipelines, no LLM)

`data\derived.duckdb` (gitignored) is built from the source database and must exist before the
`reviews` and `trends` servers work:

    uv run python pipelines\build_trends.py     # about 15 s
    uv run python pipelines\build_voc.py        # about 1 to 2 min

- Sentiment (VADER) and complaint clusters cover reviews from 2021-01-01: 115,085 rows, of which
  17,778 have 1-2 stars, in 12 clusters. Trends cover the full history, by month.
- The source has exact duplicate reviews; derived tables keep one row with `copies`, so totals match
  the source across all three servers.
- Clustering is TF-IDF, truncated SVD (30 dimensions), then MiniBatchKMeans. It rebuilds identically,
  but agreement across random seeds is only moderate (adjusted Rand index about 0.44), so clusters are
  rough groupings. Raw TF-IDF without SVD collapsed into one cluster plus singletons.
- VADER scores about a quarter of 1-2 star reviews as positive text. Do not treat it as ground truth.

## Invariants

- **The lead never calls MCP tools directly.** It delegates. Enforced by a PreToolUse hook that
  denies `mcp__*` calls without a subagent `agent_id`, and tested against `trace.jsonl`.
  `allowed_tools` does not restrict tools, so it is not enough.
- Match both `Task` and `Agent` tool names.
- Each analyst writes `runs\<id>\<role>_findings.json` and replies to the lead with at most
  150 words plus the path. A second wave writes `<role>_wave2_findings.json`: the CLI refuses to
  overwrite an unread file, so a second wave with no name of its own loses its work (the main
  failure in the first live evals).
- The writer reads findings files only, never raw tool output. It adds no new numbers and labels
  unsupported claims as hypotheses.
- Four subagents: `sql-analyst` (duckdb), `voc-analyst` (reviews), `trend-analyst` (trends),
  `narrative-writer` (no MCP; Read, Glob, Write only).
- DuckDB connections are short-lived, `read_only=True`, `enable_external_access=False`
  (`mcp_servers\common\db.py`). Read-only alone still allows reading local files.
- Every MCP server imports `mcp_servers\common\db.py` before serving (it preloads numpy and pandas;
  a lazy import deadlocks stdio on Windows). Heavy libraries such as scikit-learn must also be
  imported at module top, and every server needs a real stdio test, not only direct calls.
- Run servers with `v2\.venv\Scripts\python.exe`; the system Python lacks the packages.
- v1 query SQL is reused by importing v1 through `mcp_servers\common\v1.py`.
- Everything outside `v2\` is v1 and read-only.
- Never commit a DuckDB file or `.env`.
- `mcp` stays `>=1.27,<2`. Do not upgrade to 2.x without the owner's approval.
- DuckDB stays below 2.0, matching v1.

## Models and budget

`MODEL_TIER` selects models:

| Tier | Lead and writer | sql-analyst, voc-analyst | trend-analyst |
|---|---|---|---|
| `cheap` (default) | Haiku 5.5 | Haiku 5.5 | Haiku 5.5 |
| `demo` | Opus 5.5 | Sonnet 5.5 | Haiku 5.5 |

- `demo` is for the single final recording only (one run of each template). Sonnet otherwise only
  for one final smoke test.
- Total API spend through shipping stays under $15. All eval runs together stay under $5.
- Log `total_cost_usd` per run. Cache successful runs under `runs\<id>\` and reuse them.

## VP question templates

Defined in `orchestrator\templates.py`. Analysts, waves and tool calls are enforced by the hook; cost
and latency caps are checked after the run (cheap tier). The caps are initial guesses, not measured.

| Template | Question it answers | Analysts | Tool calls each | Waves | Cost cap | Latency cap |
|---|---|---|---|---|---|---|
| `monday_brief` | What changed, and what needs attention this week? | voc, trend | 5 | 1 | $0.10 | 240 s |
| `ceo_slide` | What should the one slide for the CEO say? | sql, voc, trend | 5 | 1 | $0.12 | 300 s |
| `resource_allocation` | Where should the next unit of team time or budget go? | sql, voc | 6 | 2 | $0.12 | 300 s |
| `blind_spot_finder` | What are we missing or not measuring? | sql, voc, trend | 6 | 2 | $0.15 | 360 s |
| `deep_dive` | Why is one specific thing happening? | sql, voc, trend | 6 | 2 | $0.15 | 360 s |

Routing: the lead's `plan.md` must start with `class: <name>`, which fixes the template. Nothing can
be spawned before that. `--template` fixes it from outside (evals do this).

## Evals

    uv run python evals\run_evals.py --dry-run
    uv run python evals\run_evals.py              # paid
    uv run python evals\run_evals.py --recheck    # free
    uv run streamlit run evals\review_app.py      # label runs into evals\labels.csv

- 10 questions (2 per template), 1 run each, cheap tier, Haiku judge, $5 cap for all eval spend.
- A question passes when every gating check in `evals\assertions.py` passes and its judge says PASS.
- Judges in `evals\judges\` are hand-written and not calibrated against human labels.
- Number tracing matches values, not meaning.
- `orchestrator\fanout.py` is the fixed fan-out baseline (`--system fanout`). It is not evaluated.

## Spend controls

- The SDK's `max_budget_usd` caps each run ($0.20 cheap, $1.50 demo). It can be exceeded by about one
  more call per agent already running, so the cap is not exact.
- `runs\spend.jsonl` books every run (at its cap until the real cost is known) and refuses a run that
  could pass $15. Deleting `runs\` deletes that record.
- The agent process gets an empty `CLAUDE_CONFIG_DIR`, so it cannot fall back to a stored Claude login.
- The run cache key covers the question, tier and prompts only. Use `--fresh` after changing server
  code or rebuilding derived data.
- Every MCP tool is offered to the lead by the SDK; only the PreToolUse hook stops it.

## Testing without the API

`tests\fake_api.py` replays scripted turns on localhost, so `tests\test_e2e_offline.py` runs the real
SDK, CLI, hooks and MCP servers for free. It checks wiring only, never answer quality.

## Status

Prompts are frozen as of the final eval round (10/10, report in `runs\eval_reports\`). Changing any
file in `orchestrator\prompts\` or the templates changes every run's cache key, so all evals rerun.

## Demo app

`app\streamlit_app.py` reads `app\cached_runs\` by default (five real Haiku runs); live mode is a
toggle and cheap tier only. `app\agent_graph.py` draws the agent web and timeline from a trace.
Streamlit strips inline SVG, so the drawings are embedded as images with their styles inside. `app\demo_cache.py` copies a run into the cache and refuses anything that did not succeed
against Anthropic's API (`result.api_base`), so scripted output cannot appear as a real result.

## Commands

    cd C:\ba-agent\v2
    uv run pytest
    uv run python -m orchestrator.main "question"     # paid: calls the API
    uv run streamlit run app\streamlit_app.py
