"""Quick sanity checks on the loaded `products` table."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import data_loader  # noqa: E402

c = data_loader.connect(read_only=True)


def q(sql: str) -> None:
    print(c.execute(sql).fetchdf().to_string(index=False), "\n")


q("""SELECT category,
            ROUND(100.0*COUNT(date_first_available)/COUNT(*),1) pct_date,
            MIN(date_first_available) mn, MAX(date_first_available) mx,
            MAX(price) max_price, QUANTILE_CONT(price,0.5) med_price
     FROM products GROUP BY 1""")
q("""SELECT cat_l2, COUNT(*) n FROM products WHERE category='electronics'
     GROUP BY 1 ORDER BY 2 DESC LIMIT 6""")
q("""SELECT brand, SUM(rating_number) ratings, ROUND(AVG(average_rating),2) avg_rating
     FROM products WHERE category='electronics' GROUP BY 1 ORDER BY 2 DESC LIMIT 5""")
q("""SELECT COUNT(*) bad_rows FROM products
     WHERE price > 10000 OR average_rating > 5 OR average_rating < 1""")
