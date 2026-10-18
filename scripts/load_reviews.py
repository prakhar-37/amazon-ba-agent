"""Load the downloaded Electronics reviews JSONL into the existing DuckDB.

Run once: python scripts/load_reviews.py
Takes 2-5 minutes on 500K rows.
"""
import time
from pathlib import Path

import duckdb

DB = Path("data/amazon.duckdb")
SRC = Path("data/reviews_electronics_sample.jsonl")

if not DB.exists():
    raise SystemExit(f"[ERROR] DuckDB not found at {DB}")
if not SRC.exists():
    raise SystemExit(f"[ERROR] Reviews JSONL not found at {SRC}")

print(f"[1/5] Opening DuckDB at {DB}")
con = duckdb.connect(str(DB))

print("[2/5] Creating reviews table if missing")
con.execute("""
CREATE TABLE IF NOT EXISTS reviews (
    parent_asin VARCHAR,
    user_id VARCHAR,
    rating DOUBLE,
    title VARCHAR,
    text VARCHAR,
    helpful_vote INTEGER,
    verified_purchase BOOLEAN,
    timestamp BIGINT,
    category VARCHAR
)
""")

print("[3/5] Clearing any existing Electronics reviews (for clean re-run)")
con.execute("DELETE FROM reviews WHERE category = 'electronics'")

print(f"[4/5] Bulk-loading reviews from {SRC} (this takes 2-5 min)...")
t0 = time.time()
con.execute(f"""
INSERT INTO reviews
SELECT
    parent_asin,
    user_id,
    rating,
    title,
    text,
    COALESCE(helpful_vote, 0) AS helpful_vote,
    COALESCE(verified_purchase, FALSE) AS verified_purchase,
    timestamp,
    'electronics' AS category
FROM read_json_auto('{SRC.as_posix()}', format='newline_delimited', ignore_errors=true)
""")
elapsed = time.time() - t0

count = con.execute("SELECT COUNT(*) FROM reviews").fetchone()[0]
print(f"      Loaded {count:,} reviews in {elapsed:.1f}s")

print("[5/5] Building indexes for join performance")
con.execute("CREATE INDEX IF NOT EXISTS idx_reviews_asin ON reviews(parent_asin)")
con.execute("CREATE INDEX IF NOT EXISTS idx_reviews_cat ON reviews(category)")
con.execute("CREATE INDEX IF NOT EXISTS idx_reviews_rating ON reviews(rating)")

print("\n[SANITY] Rating distribution:")
for row in con.execute("""
    SELECT rating, COUNT(*) AS n
    FROM reviews
    WHERE category = 'electronics'
    GROUP BY rating ORDER BY rating
""").fetchall():
    print(f"   {row[0]:.1f} stars -> {row[1]:,}")

print(f"\n[SANITY] Verified-purchase share:")
row = con.execute("""
    SELECT
        SUM(CASE WHEN verified_purchase THEN 1 ELSE 0 END) * 100.0 / COUNT(*) AS pct
    FROM reviews WHERE category = 'electronics'
""").fetchone()
print(f"   {row[0]:.1f}% verified")

print(f"\n[SANITY] Join coverage with products table:")
row = con.execute("""
    SELECT COUNT(DISTINCT r.parent_asin) AS matched_asins
    FROM reviews r
    INNER JOIN products p ON r.parent_asin = p.parent_asin
    WHERE r.category = 'electronics'
""").fetchone()
print(f"   {row[0]:,} unique ASINs matched to products")

con.close()
print("\n[DONE] Reviews integrated. VoC tool can now return real data.")