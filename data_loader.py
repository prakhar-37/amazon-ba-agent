"""Load McAuley meta JSONL into one DuckDB table (`products`).

Run:  python data_loader.py                 # load any category not yet loaded
      python data_loader.py --only grocery  # one category
      python data_loader.py --force         # reload even if present

Drops the heavy columns (images, videos, features, description) at read time, so the
5 GB Electronics file lands as a few hundred MB.
"""
import argparse
import time

import duckdb

import config

TABLE = "products"

DDL = f"""
CREATE TABLE IF NOT EXISTS {TABLE} (
    category            VARCHAR,    -- dataset: electronics | beauty | grocery
    parent_asin         VARCHAR,
    title               VARCHAR,
    main_category       VARCHAR,
    store               VARCHAR,    -- brand / seller as listed
    brand               VARCHAR,    -- store, falling back to details.Brand / Manufacturer
    average_rating      DOUBLE,
    rating_number       BIGINT,     -- review count: only volume signal in meta
    price               DOUBLE,     -- NULL for ~55% of rows
    cat_l2              VARCHAR,    -- categories[2]  (l1 is the dataset root)
    cat_l3              VARCHAR,
    cat_l4              VARCHAR,
    date_first_available DATE
)
"""

# Columns pulled from JSON. Everything uncertain is read as VARCHAR and cast in SQL.
_READ_COLS = """{
    'parent_asin': 'VARCHAR', 'title': 'VARCHAR', 'main_category': 'VARCHAR',
    'store': 'VARCHAR', 'average_rating': 'DOUBLE', 'rating_number': 'BIGINT',
    'price': 'VARCHAR', 'categories': 'VARCHAR[]', 'details': 'JSON'
}"""


def connect(read_only: bool = False) -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(str(config.DB_PATH), read_only=read_only)
    if not read_only:
        con.execute("SET memory_limit='6GB'")
        con.execute("SET preserve_insertion_order=false")  # lower memory on big inserts
    return con


def _insert_sql(category: str, path: str) -> str:
    return f"""
    INSERT INTO {TABLE}
    SELECT
        '{category}',
        parent_asin,
        title,
        main_category,
        NULLIF(TRIM(store), ''),
        COALESCE(NULLIF(TRIM(store), ''),
                 NULLIF(TRIM(json_extract_string(details, '$.Brand')), ''),
                 NULLIF(TRIM(json_extract_string(details, '$.Manufacturer')), '')),
        average_rating,
        rating_number,
        TRY_CAST(REPLACE(REPLACE(price, '$', ''), ',', '') AS DOUBLE),
        categories[2], categories[3], categories[4],
        TRY_STRPTIME(json_extract_string(details, '$."Date First Available"'), '%B %d, %Y')::DATE
    FROM read_json('{path}', format='newline_delimited', columns={_READ_COLS},
                   ignore_errors=true, maximum_object_size=33554432)
    WHERE parent_asin IS NOT NULL
    """


def load_category(con, category: str, force: bool = False) -> int:
    path = config.META_DIR / f"{config.CATEGORIES[category]}.jsonl"
    if not path.exists():
        raise FileNotFoundError(path)
    con.execute(DDL)
    existing = con.execute(f"SELECT COUNT(*) FROM {TABLE} WHERE category=?", [category]).fetchone()[0]
    if existing and not force:
        print(f"[load] {category}: {existing:,} rows already loaded (use --force to reload)")
        return existing
    con.execute(f"DELETE FROM {TABLE} WHERE category=?", [category])
    t0 = time.time()
    print(f"[load] {category}: reading {path.name} ({path.stat().st_size / 1e9:.1f} GB)...")
    con.execute(_insert_sql(category, path.as_posix()))
    n = con.execute(f"SELECT COUNT(*) FROM {TABLE} WHERE category=?", [category]).fetchone()[0]
    print(f"[load] {category}: {n:,} rows in {time.time() - t0:.0f}s")
    return n


def summarize(con) -> None:
    print("\n[summary] per category")
    print(con.execute(f"""
        SELECT category, COUNT(*) AS products,
               ROUND(100.0 * COUNT(price) / COUNT(*), 1) AS pct_priced,
               ROUND(100.0 * COUNT(brand) / COUNT(*), 1) AS pct_brand,
               ROUND(100.0 * COUNT(cat_l2) / COUNT(*), 1) AS pct_cat_l2,
               ROUND(AVG(price), 2) AS avg_price,
               SUM(rating_number) AS total_ratings
        FROM {TABLE} GROUP BY 1 ORDER BY 2 DESC""").fetchdf().to_string(index=False))


def main() -> None:
    ap = argparse.ArgumentParser(description="Load McAuley meta files into DuckDB")
    ap.add_argument("--only", choices=list(config.CATEGORIES))
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args()

    con = connect()
    for cat in ([args.only] if args.only else config.CATEGORIES):
        load_category(con, cat, force=args.force)
    summarize(con)
    con.close()
    print(f"\n[done] {config.DB_PATH} ({config.DB_PATH.stat().st_size / 1e6:.0f} MB)")


if __name__ == "__main__":
    main()
