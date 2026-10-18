"""Shrink DuckDB for free-tier hosting: keep top rows per category."""
import duckdb
from pathlib import Path

SRC = "data/amazon.duckdb"
DST = "data/amazon_deploy.duckdb"
TOP_N_PER_CATEGORY = 10_000

print(f"Reading {SRC}...")
src = duckdb.connect(SRC, read_only=True)

print(f"Subsampling top {TOP_N_PER_CATEGORY:,} per category by rating_number...")
df = src.execute(f"""
    SELECT * FROM products
    QUALIFY ROW_NUMBER() OVER (
        PARTITION BY category 
        ORDER BY rating_number DESC NULLS LAST
    ) <= {TOP_N_PER_CATEGORY}
""").fetchdf()
src.close()

print(f"Writing {DST}...")
Path(DST).unlink(missing_ok=True)
dst = duckdb.connect(DST)
dst.execute("CREATE TABLE products AS SELECT * FROM df")
dst.execute("CREATE INDEX IF NOT EXISTS idx_cat ON products(category)")
dst.execute("CREATE INDEX IF NOT EXISTS idx_asin ON products(parent_asin)")

count = dst.execute("SELECT COUNT(*) FROM products").fetchone()[0]
by_cat = dst.execute("SELECT category, COUNT(*) FROM products GROUP BY 1").fetchall()
dst.close()

size_mb = Path(DST).stat().st_size / 1024 / 1024
print(f"\nDone.")
print(f"  Total rows: {count:,}")
for cat, c in by_cat:
    print(f"  {cat}: {c:,}")
print(f"  File size: {size_mb:.1f} MB")

if size_mb > 100:
    print(f"\nWarning: Still above 100 MB. Reduce TOP_N_PER_CATEGORY.")
else:
    print(f"\nReady for GitHub.")