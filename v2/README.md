# Business Analyst Agent v2

Answers leadership questions about Amazon product and review data. A lead agent plans and
delegates, analyst agents query data through MCP (Model Context Protocol) servers, and a writer
turns their findings into one page.

> **Status (2 Dec 2026):** runs end to end on real models. The final eval round passed 10 of 10
> questions on the code checks and the judges (the first round passed 1 of 10), for about $1.0 of API
> spend in total. **That does not mean every page is right:** spot checks found wrong claims that the
> checks and judges both missed (see Known limitations). The Opus demo tier has not been recorded; the
> demo cache holds five real Haiku 5.5 runs.

## Architecture

```
                      question
                         |
                 +-------v--------+     plan.md, first line "class: <template>"
                 |      LEAD      |     routes, delegates, checks gaps
                 |  no MCP calls  |
                 +-------+--------+
          in parallel    |
      +------------------+------------------+
      |                  |                  |
+-----v------+    +------v-----+    +-------v-------+
| sql-analyst|    | voc-analyst|    | trend-analyst |
+-----+------+    +------+-----+    +-------+-------+
      | MCP              | MCP              | MCP
+-----v------+    +------v-----+    +-------v-------+
|   duckdb   |    |  reviews   |    |    trends     |
+-----+------+    +------+-----+    +-------+-------+
      |                  +--------+---------+
      |                           |
 ..\data\amazon.duckdb    data\derived.duckdb   <- pipelines\ (no LLM)

 each analyst writes  runs\<id>\<role>_findings.json
                         |
                 +-------v--------+
                 | narrative-     |  reads findings only
                 | writer         |  writes one_pager.md
                 +----------------+

 PreToolUse hook on every call: permissions, effort budgets, trace.jsonl
```

The pattern is orchestrator-workers with routing at the front. The optional evaluator-optimizer
step is not built (`orchestrator\prompts\critic.md` is a stub). `orchestrator\fanout.py` is a
fixed, code-only version of the same flow, kept for comparison and not evaluated.

## Data

| Source | Contents |
|---|---|
| `..\data\amazon.duckdb` (v1's, read-only) | 3,242,200 products (Electronics, Beauty, Grocery); 500,000 Electronics reviews, 1998-03-03 to 2023-03-20 |
| `data\derived.duckdb` (built here) | Sentiment and 12 complaint clusters for reviews since 2021; monthly aggregates |

Limits that matter when reading any answer:

- The review sample is the head of a file grouped by user. It is **not random**.
- Review text exists for Electronics only. There is nothing after 20 March 2023.
- The product catalog is one snapshot: no sales, traffic or history.
- The source corpus (McAuley Amazon Reviews 2023) is much larger and is not held here.

## Setup

Needs Windows, [uv](https://docs.astral.sh/uv/) and v1's database in `..\data\`.

```powershell
cd C:\ba-agent\v2
uv sync                                    # Python 3.13 and dependencies
uv run python pipelines\build_trends.py    # about 15 seconds
uv run python pipelines\build_voc.py       # about 1 to 2 minutes
uv run pytest                              # no API calls
```

For anything that calls a model, put `ANTHROPIC_API_KEY=...` in `v2\.env` (copy `.env.example`).
Without it, `..\.env` is used. Always run through `uv run`: the system Python lacks the packages.

## Run

```powershell
uv run python -m orchestrator.main "What were the top 3 Electronics complaint themes in Q4 2022?"
uv run python -m orchestrator.main --template ceo_slide "..."
uv run streamlit run app\streamlit_app.py
```

Each run is saved in `runs\<id>\` (plan, findings, one-pager, trace, result). Asking the same
question again reuses a successful run; `--fresh` pays for a new one. Use `--fresh` after changing
server code or rebuilding derived data, because the cache key does not cover them.

## Five templates

| Template | Question it answers | Analysts | Tool calls each | Waves | Page sections between Headline and Caveats |
|---|---|---|---|---|---|
| `monday_brief` | What changed, and what needs attention this week? | voc, trend | 5 | 1 | What changed, Needs attention |
| `ceo_slide` | What should the one slide for the CEO say? | sql, voc, trend | 5 | 1 | Three points, The ask |
| `resource_allocation` | Where should the next unit of effort go? | sql, voc | 6 | 2 | Where to invest, Trade-offs |
| `blind_spot_finder` | What are we missing or not measuring? | sql, voc, trend | 6 | 2 | Blind spots, How to check |
| `deep_dive` | Why is one specific thing happening? | sql, voc, trend | 6 | 2 | Evidence, Likely causes, Next steps |

Definitions are in `orchestrator\templates.py`. Analysts, waves and tool calls are enforced during
the run; cost and latency caps are checked afterwards. The caps are unmeasured starting values.

## MCP server contracts

All servers are stdio, open DuckDB read-only with external file access disabled, return compact
JSON, and report bad requests as tool errors. Dates are `YYYY-MM-DD`, inclusive.

### duckdb (`mcp_servers\duckdb_server\server.py`)

| Tool | Returns |
|---|---|
| `list_tables()`, `describe_table(table)` | Tables, columns, row counts |
| `get_category_kpis(category, start, end)` | Review KPIs for the window plus a catalog snapshot |
| `run_sql(sql)` | One SELECT or WITH query: 200 rows, size cap, 30 s timeout |
| `catalog_report(category)` | v1's category snapshot |
| `decompose_metric(category, brand=None)` | v1's **proxy** split into traffic, conversion, price (not sales) |
| `price_anomalies(category, z=2.5)` | v1's price outliers |

Resource: `schema://tables`.

### reviews (`mcp_servers\reviews_server\server.py`)

| Tool | Returns |
|---|---|
| `get_complaint_clusters(category, start, end, limit=8)` | 1-2 star themes with counts, shares and the previous period |
| `get_cluster_quotes(category, cluster_id, start, end, limit=5)` | Verbatim excerpts with date, stars, verified flag |
| `search_reviews(category, query, start, end, max_stars=5, limit=5)` | Reviews mentioning every word (whole words; plural s or es allowed): count, share, excerpts |
| `sentiment_summary(category, start, end)` | VADER sentiment overall and by star rating |
| `append_voc_insight(insight)` | Adds to the memo |

Resource: `memo://voc_insights` (held in memory; lost when the server stops).

### trends (`mcp_servers\trends_server\server.py`)

Metrics: `review_count`, `avg_rating`, `pct_1_2_star`, `pct_4_5_star`, `pct_verified`. Partial
months are flagged and left out of comparisons.

| Tool | Returns |
|---|---|
| `get_series(category, metric, start, end, parent_asin=None)` | Monthly values |
| `yoy(category, start, end)` | All metrics against the same months a year earlier |
| `top_movers(category, start, end, by="sub_category", metric="review_count", compare_start=None, compare_end=None, min_reviews=30, limit=8)` | Largest changes by sub-category, brand or product |
| `detect_anomalies(category, metric, start, end, z=2.5, baseline_months=12)` | Months far from the preceding ones |

## Guards

Enforced in `orchestrator\tracing.py`, because the SDK's `allowed_tools` does not restrict anything
and the lead is offered every MCP tool:

- The lead never calls MCP tools. Each analyst reaches only its own server; the writer reaches none.
- Only the four subagents can start, only after the plan names a template, within its limits.
  The writer starts only after all of the template's analysts have.
- The lead cannot choose a subagent's model.
- File access stays in the run folder. Each agent writes only its own files; a second-wave analyst
  writes `<role>_wave2_findings.json`. Only the plan, findings and one-pager can be read.
- A one-pager over 350 words is sent back to the writer, at most three times.

## How to add a subagent

1. **Server** (skip if reusing one): add `mcp_servers\<server>_server\server.py` with FastMCP.
   Import `mcp_servers.common.db` before `mcp.run()`, and import heavy libraries at module top:
   a lazy import can deadlock a stdio server on Windows. Add a real stdio test.
2. `orchestrator\agents.py`: add the tools to `SERVER_TOOLS`, the agent to `ANALYSTS` as
   `(server, prompt file, max turns)`, and a line to `descriptions` in `build_agents`.
   Use lowercase and hyphens in the name.
3. `orchestrator\prompts\<file>.md`: first line `ROLE: <name>`; use `{{DATA_WINDOW}}` and
   `{{RUN_DIR}}`; require `<name>_findings.json` in the shared schema and a reply of at most 150 words.
4. `orchestrator\main.py`: give it a model in every tier of `MODEL_TIERS`. For a new server, also
   add it to `mcp_servers()` and `mcp__<server>__*` to `ALLOWED_TOOLS`.
5. `orchestrator\prompts\lead.md`: describe it under "Your team".
6. `orchestrator\templates.py`: list it in the templates that should use it.
7. Tests: update the agent count, prompt list and allowed tools in `tests\test_agents.py`, and add
   the agent to the scripted run in `tests\test_e2e_offline.py`.

## Evals

```powershell
uv run python evals\run_evals.py --dry-run   # what would run, and the worst-case cost
uv run python evals\run_evals.py             # paid
uv run python evals\run_evals.py --recheck   # code checks only, free
uv run streamlit run evals\review_app.py     # label runs into evals\labels.csv
```

- 10 questions, 2 per template, one run each on the cheap tier, with a $5 cap on all eval spend.
- Gating code checks: at most 350 words; required sections; every number on the page found in a
  findings file; data window stated; no MCP calls by the lead; cost and latency caps.
- One binary Haiku judge per template. A question passes only if the code checks and judge pass.
- **Limits:** one run gives no variance; judges are not calibrated against human labels; number
  tracing matches values, not meaning.

### Results so far (cheap tier, Haiku 5.5)

| Template | First round | Final round |
|---|---|---|
| `monday_brief` | 1/2 | 2/2 |
| `ceo_slide` | 0/2 | 2/2 |
| `resource_allocation` | 0/2 | 2/2 |
| `blind_spot_finder` | 0/2 | 2/2 |
| `deep_dive` | 0/2 | 2/2 |
| **All** | **1/10** | **10/10** |

Each round changed the prompts or tools in response to the failures, then reran the same questions,
so the final score says little about new questions. One final-round run was lost when the computer
went to sleep and was rerun. Spend across all rounds: $0.74 of the $5 eval budget.

What error analysis found, and what changed:

1. **Follow-up work was lost (fixed).** In 5 of 10 first-round runs the lead asked an analyst for a
   second round, but the file guard allowed one filename per analyst, and the agent's own tooling
   refuses to overwrite a file it has not read. The follow-up had nowhere to be saved, so its numbers
   reached the page unsaved (all three number-tracing failures). Fix: a separate
   `<role>_wave2_findings.json`. Afterwards, six follow-up files were saved and none of the pages had
   an untraceable number.
2. **Pages ran long (6 of 10).** A page over 350 words is now sent back to the writer.
3. **CEO slides had no clear ask.** The writer rules now require one decision, kept apart from its
   hypotheses.
4. **Wrong routing.** "Top 3 complaint themes" was classed as a Monday brief, which skips the SQL
   analyst. The lead now has per-class rules, and the writer waits for every analyst of the class.
5. **Counts instead of rates.** A recommendation picked the largest sub-category, whose low-star
   rate was below average. Priorities now need a rate next to the count.
6. **Keyword hits read as group totals.** "phone" matched "headphone". Search now matches whole words,
   and keyword counts must be worded as "reviews mentioning".

## Demo

The app opens on **Recorded runs**, which needs no network or key, and shows for each run:

- **Agent web:** the lead, its four subagents and the three data servers, drawn from the run's trace.
  Active agents pulse and their links animate; the lead shows "waiting for its team" while analysts
  work; data servers light up and count calls; rules that block a call flash red. Under it, a
  timeline shows who ran when, with a cursor.
- **Replay:** press **Replay** (1x to 8x) or drag the slider to see the run unfold.
- The one-pager, the spawn log, the code checks and judge verdict, the plan and findings, and the raw trace.

**Live** is off until switched on. It shows the same agent web updating as agents work, and always
uses the cheap tier.

`app\cached_runs\` holds five real Haiku 5.5 runs (one per template). Two final-round runs with known
wrong claims were left out. To record with the demo tier instead, set it, run a question, then copy
the run into the cache:

```powershell
$env:MODEL_TIER = "demo"
uv run python -m orchestrator.main --template monday_brief --confirm-demo "..."
uv run python app\demo_cache.py <run_id> --name 1-monday-brief
Remove-Item Env:MODEL_TIER
```

Only successful runs against Anthropic's API are accepted into `app\cached_runs\`. Keep the computer
awake while recording: a sleep mid-run loses the run.

## Models and spend

| Tier | Lead and writer | sql and voc analysts | trend analyst | Cap per run |
|---|---|---|---|---|
| `cheap` (default) | Haiku 5.5 | Haiku 5.5 | Haiku 5.5 | $0.20 |
| `demo` (`--confirm-demo`) | Opus 5.5 | Sonnet 5.5 | Haiku 5.5 | $1.50 |

`runs\spend.jsonl` records spend and refuses a run that could pass $15 in total. The per-run cap
can be exceeded by about one more call per agent already running. Deleting `runs\` deletes the
record, so also set a spend limit in the Anthropic Console.

## Known limitations

- **Passing is not correctness.** In a spot check of eight final pages, two wrong claims passed every
  check and every judge: one page called a complaint cluster's share of 1-2 star reviews "reviews
  mentioning" words "of the sample"; another said clusters overlap when each review is in exactly one.
- Analysts sometimes do their own arithmetic although told not to. The numbers trace to findings
  files, but in most runs some do not match a tool result (an advisory check reports this).
- The judges are hand-written, uncalibrated, and were not validated against human labels
  (`evals\labels.csv` is empty). Each question ran once.
- Cheap-tier runs cost about $0.01 to $0.04 and take 50 to 130 seconds. Opus-tier cost and latency
  are not measured; a long run could reach the $1.50 per-run cap.
- Search matches whole words with a trailing s or es, so "battery" misses "batteries".
- Complaint clusters are rough: they rebuild identically, but agreement across random seeds is only
  moderate (adjusted Rand index about 0.44). Analysts are told to read quotes before naming a theme.
- VADER scores about a quarter of Q4 2022 1-2 star reviews as positive text.
- Rejected API keys make the agent process retry for about three minutes; a free key check runs
  first to avoid that.
- The reused v1 queries are imported from `..\`, so v2 needs v1's folder as well as its database.
