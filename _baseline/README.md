# v1 baseline ("before" state)

Run on 2026-12-01 with `claude-sonnet-4-6`, v1 as-is. Spend: $0.0462 (v1's own estimate).
An earlier attempt the same day failed with `401 invalid x-api-key` before the key was replaced.

## Questions (moved to Q4 2022 Electronics)

| ID | Type | Question |
|---|---|---|
| Q1 | direct | What were the top 3 Electronics sub-categories by review volume in Q4 2022? |
| Q2 | ambiguous / VP-level | If I present one slide on Electronics in Q4 2022 to my CEO on Friday morning, what should it say? |

| | Latency | Cost | Model calls | Tool calls | Errors |
|---|---|---|---|---|---|
| Q1 | 15.24 s | $0.0233 | 2 | 1 | none |
| Q2 | 18.75 s | $0.0230 | 3 | 4 | none |

## What worked

- Both questions finished without errors and well inside the $5 cap.
- Q1 named the right three sub-categories in the right order.
- Answers were honest that they used a catalog snapshot, and labelled rating volume as such.
- Files outside `_baseline\` were not changed by the run.

## What broke

- **Neither answer covers Q4 2022.** Both say the quarter cannot be measured from "a single catalog
  snapshot", although every review has a timestamp.
- **Q1 shares are a different measure.** v1 gave lifetime rating volume (42.9%, 10.2%, 7.9%). The Q4
  2022 review counts are 5,429 (40.2%), 1,600 (11.8%) and 1,256 (9.3%). See `ground_truth.md`.

## Where v1 is weakest on Q2

- It opens by saying it cannot answer the question, then presents an all-time catalog overview.
- Its customer figures are all-time but sit on a slide asked to be about Q4 2022: 89% verified
  buyers, against 78.9% in Q4 2022.
- It misses the quarter's main tension: average rating rose (4.14 to 4.22 year on year) while
  verified-purchase share fell (87.5% to 78.9%).
- Causes in the code: no tool accepts a date, and the system prompt says there is no time series.

Transcripts with full tool output: `q1.md`, `q2.md`.

## v2 on the same Q2 wording (eval `cs-01`, Haiku 5.5, $0.017, 54 s)

v2 answered for Q4 2022, with year-on-year figures, and told the presenter to check the
verified-share drop first. It passed the code checks but **failed its judge**: the "ask" bundled two
actions. Run `v2\runs\20261201-172819-7a4abe`. The two systems use different models and data tools,
and this is one run each.

## Re-run

    C:\ba-agent\.venv\Scripts\python.exe -B C:\ba-agent\_baseline\run_baseline.py

Successful results are cached in `raw\` and are not re-run. Spend is logged to `spend_log.jsonl`
here, so v1's $5 cap applies to this log.
