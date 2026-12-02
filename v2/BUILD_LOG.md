# Build log: v1 to v2

How the project went from a single tool-use agent to a team of agents, in order. The v2 commits
were organised into these steps after the work was finished, so each commit shows one part of the
final code. An intermediate commit is not guaranteed to run on its own.

## Version 1 (October 2026)

A single Claude agent with ten tools over a DuckDB database of 3,242,200 Amazon products and
500,000 Electronics reviews, with a Streamlit chat UI, an agent trace and a per-query cost readout.

## Version 2 (December 2026)

### 1. Measure v1 first

- Ran v1 unchanged on two questions about Q4 2022 Electronics and computed the true answers from
  the data (`_baseline/`).
- Neither answer covered the quarter: no v1 tool accepted a date. One answer quoted lifetime shares
  as if they were quarterly, and missed that the verified-purchase share fell from 87.5% to 78.9%.

### 2. Foundations

- Python 3.13 project with `mcp` pinned below 2.0.
- A read-only DuckDB layer with external file access switched off, because read-only alone still
  lets a query read local files.
- Fixed a Windows deadlock: a lazy pandas import hung a stdio server.

### 3. Data and MCP servers

- Pipelines with no language model: monthly aggregates, VADER sentiment and complaint clusters.
- The first clustering put 99.9% of reviews in one group. Adding truncated SVD before
  MiniBatchKMeans fixed it. Stability is moderate (adjusted Rand index about 0.44).
- Three MCP servers: `duckdb`, `reviews`, `trends`.

### 4. Agents and guards

- Five question templates, a lead agent, three analysts and a writer on the Claude Agent SDK.
- Rules enforced in hooks: the lead never calls data tools, each analyst reaches only its own
  server, effort is capped per template, files are limited to the run folder, and every call is traced.
- Agents hand work over through findings files. The writer adds no new numbers.
- Model tiers, a per-run budget cap and a spend ledger.
- A scripted local stand-in for the API, so the real SDK, hooks and servers can be tested for free.

### 5. Evals

Ten questions, two per template, one run each, with code checks and one LLM judge per template.

| Round | Pass rate |
|---|---|
| First | 1 of 10 |
| Final | 10 of 10 |

What error analysis found, and what changed:

1. Follow-up findings were lost in 5 of 10 runs, because the file guard allowed one filename per
   analyst and an unread file cannot be overwritten. Added a second-wave findings file.
2. Pages ran long. A page over 350 words is now sent back to the writer.
3. CEO slides had no clear ask. The writer must now give one decision.
4. Questions were routed to the wrong template. Added routing rules.
5. A recommendation ranked on counts although the rate was below average. Priorities now need a rate.
6. "phone" matched "headphone". Search now matches whole words.

**Read the 10 of 10 with care.** Prompts were tuned on the same ten questions, each ran once, the
judges are not calibrated against human labels, and a spot check still found two wrong claims that
passed every check.

### 6. Demo app

- Streamlit app with recorded runs and a live mode.
- Agent web: shows which agent is running when, with data calls, blocked calls, a timeline and replay.
- Five real runs on the cheap model tier saved as the offline demo.
- Restyled from teal to an Amazon-style palette with the Inter typeface.

## Still to do

- Label runs by hand and calibrate the judges.
- Hold out new questions and repeat runs to measure variance.
- Record the demo model tier and measure its cost and latency.
