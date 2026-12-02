# Ground truth: Electronics, Q4 2022

From the local 500K-review sample (not a random sample). Window: 2022-10-01 to 2022-12-31, UTC.
Duplicate (category, parent_asin) rows in `products`: 0.

## Q1: sub-categories (`cat_l2`) by review count

| sub_category | reviews | share_pct | avg_rating |
|---|---|---|---|
| Computers & Accessories | 5429 | 40.2 | 4.25 |
| Headphones, Earbuds & Accessories | 1600 | 11.8 | 4.08 |
| Camera & Photo | 1256 | 9.3 | 4.27 |
| Unknown | 1051 | 7.8 | 4.12 |
| Television & Video | 947 | 7.0 | 4.25 |
| Accessories & Supplies | 725 | 5.4 | 4.46 |

## Q2: context a one-slide answer could draw on

| quarter | reviews | avg_rating | pct_1_2_star | pct_verified |
|---|---|---|---|---|
| Q4 2021 | 11033 | 4.14 | 16.3 | 87.5 |
| Q3 2022 | 12952 | 4.14 | 16.3 | 85.8 |
| Q4 2022 | 13507 | 4.22 | 13.7 | 78.9 |

## Do the v1 tools run? (direct dispatch, no LLM)

| Tool | Status | Has a date argument |
|---|---|---|
| `query_top_brands` | ok | no |
| `query_category_composition` | ok | no |
| `query_price_distribution` | ok | no |
| `query_rating_leaders` | ok | no |
| `query_price_anomalies` | ok | no |
| `search_products` | ok | no |
| `catalog_report` | ok | no |
| `decompose_metric` | ok | no |
| `voc_summary` | ok | no |
| `query_product` | ok | no |
