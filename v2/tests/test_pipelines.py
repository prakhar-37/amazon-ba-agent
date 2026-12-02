"""Pipelines and the reviews/trends tools on a small synthetic database with known answers."""
import datetime as dt
import json

import duckdb
import pytest

from mcp_servers.common import db
from mcp_servers.common.util import add_months, to_ms
from mcp_servers.reviews_server import server as reviews
from mcp_servers.trends_server import server as trends
from pipelines import build_trends, build_voc

THEMES = {
    "battery": "The battery died quickly. Battery will not charge anymore, terrible battery.",
    "shipping": "Arrived broken. The package was crushed and the screen cracked in shipping box.",
    "wireless": "Bluetooth connection keeps dropping. Pairing fails and the wireless signal disconnects.",
}
PRAISE = "Excellent quality, works perfectly and I am very happy. Wonderful!"


def month_rows(month: dt.date, low_per_theme: int, good: int, day: int = 10):
    stamp = to_ms(month.replace(day=day))
    for t, (name, text) in enumerate(THEMES.items()):
        for i in range(low_per_theme):
            yield ("A1" if i % 2 else "A2", f"{name}-{month}-{i}", 1.0, f"{name} problem", text, i, True,
                   stamp + t * 1000 + i, "electronics")
    for i in range(good):
        yield ("A3", f"good-{month}-{i}", 5.0, "Great", PRAISE, 0, i % 2 == 0, stamp + 5000 + i, "electronics")


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    folder = tmp_path_factory.mktemp("fixture db")  # a space in the path, on purpose
    core, derived = folder / "core.duckdb", folder / "derived.duckdb"
    data, month = [], dt.date(2021, 1, 1)
    while month <= dt.date(2023, 2, 1):
        surge = month == dt.date(2022, 11, 1)  # one unusual month
        data += month_rows(month, low_per_theme=4, good=60 if surge else 10 + month.month % 3)
        month = add_months(month, 1)
    data += month_rows(dt.date(2023, 3, 1), low_per_theme=1, good=2, day=5)  # partial month
    data.append(data[0])  # an exact duplicate row
    con = duckdb.connect(str(core))
    con.execute("CREATE TABLE reviews (parent_asin VARCHAR, user_id VARCHAR, rating DOUBLE, title VARCHAR, "
                "text VARCHAR, helpful_vote INTEGER, verified_purchase BOOLEAN, timestamp BIGINT, category VARCHAR)")
    con.executemany("INSERT INTO reviews VALUES (?,?,?,?,?,?,?,?,?)", data)
    con.execute("CREATE TABLE products (category VARCHAR, parent_asin VARCHAR, title VARCHAR, brand VARCHAR, cat_l2 VARCHAR)")
    con.executemany("INSERT INTO products VALUES ('electronics', ?, ?, ?, ?)",
                    [("A1", "Phone", "Acme", "Phones"), ("A2", "Router", "Beta", "Networking"),
                     ("A3", "Speaker", "Acme", "Audio")])
    con.close()
    build_voc.build(core, derived, since="2021-01-01", k=3, log=lambda *_: None)
    build_trends.build(core, derived)
    return core, derived, data


@pytest.fixture(autouse=True)
def use_fixture(built, monkeypatch):
    monkeypatch.setenv("DUCKDB_PATH", str(built[0]))
    monkeypatch.setenv("DERIVED_DB_PATH", str(built[1]))


def q(path, sql, *params):
    con = duckdb.connect(str(path), read_only=True)
    try:
        return con.execute(sql, list(params)).fetchall()
    finally:
        con.close()


def call(tool, *args, **kwargs):
    return json.loads(tool(*args, **kwargs))


Q4 = ("electronics", "2022-10-01", "2022-12-31")


# ---------------------------------------------------------------- pipelines
def test_voc_counts_duplicates_once_with_copies(built):
    _, derived, data = built
    rows_, copies = q(derived, "SELECT COUNT(*), SUM(copies) FROM voc_sentiment")[0]
    assert copies == len(data) and rows_ == len(data) - 1


def test_every_low_star_review_is_clustered_and_themes_separate(built):
    _, derived, data = built
    low = sum(1 for r in data if r[2] <= 2)
    assert q(derived, "SELECT SUM(copies) FROM voc_review_cluster")[0][0] == low
    assert q(derived, "SELECT SUM(reviews) FROM voc_clusters")[0][0] == low
    mix = q(derived, "SELECT cluster_id, COUNT(DISTINCT split_part(user_id, '-', 1)) FROM voc_review_cluster GROUP BY 1")
    assert len(mix) == 3 and all(themes == 1 for _, themes in mix)
    sizes = [r[0] for r in q(derived, "SELECT reviews FROM voc_clusters ORDER BY cluster_id")]
    assert sizes == sorted(sizes, reverse=True)


def test_sentiment_follows_the_text(built):
    got = dict(q(built[1], "SELECT rating, AVG(compound) FROM voc_sentiment GROUP BY 1"))
    assert got[5.0] > 0.4 and got[1.0] < 0


def test_pipeline_is_repeatable(built, tmp_path):
    again = tmp_path / "again.duckdb"
    build_voc.build(built[0], again, since="2021-01-01", k=3, log=lambda *_: None)
    sql = "SELECT user_id, timestamp, cluster_id FROM voc_review_cluster ORDER BY ALL"
    assert q(again, sql) == q(built[1], sql)


def test_trend_totals_match_source(built):
    _, derived, data = built
    total, by_product = q(derived, "SELECT SUM(review_count) FILTER (parent_asin IS NULL), "
                                   "SUM(review_count) FILTER (parent_asin IS NOT NULL) FROM trend_monthly")[0]
    assert total == by_product == len(data)


def test_sample_cap_is_reported(built, tmp_path):
    out = tmp_path / "capped.duckdb"
    build_voc.build(built[0], out, since="2021-01-01", max_per_category=100, k=3, log=lambda *_: None)
    scored, sampled = q(out, "SELECT reviews_scored, sampled FROM voc_meta")[0]
    assert sampled is True and scored <= 101


# ------------------------------------------------------------ reviews tools
def test_clusters_with_previous_period():
    out = call(reviews.get_complaint_clusters, *Q4)
    assert out["low_star_reviews"] == 36 and out["previous_window"]["low_star_reviews"] == 36
    assert out["previous_window"]["start"] == "2022-07-01"
    assert sum(c["reviews"] for c in out["clusters"]) == 36


def test_clusters_without_comparable_previous_period():
    out = call(reviews.get_complaint_clusters, "electronics", "2021-01-01", "2021-03-31")
    assert out["previous_window"] is None and out["clusters"][0]["previous_reviews"] is None


def test_quotes_are_verbatim_and_counts_agree():
    clusters = call(reviews.get_complaint_clusters, *Q4)["clusters"]
    out = call(reviews.get_cluster_quotes, "electronics", clusters[0]["cluster_id"], "2022-10-01", "2022-12-31", 3)
    assert out["reviews_in_cluster"] == clusters[0]["reviews"] and len(out["quotes"]) == 3
    assert all(x["excerpt"] in THEMES.values() and x["verified"] for x in out["quotes"])
    assert [x["helpful_votes"] for x in out["quotes"]] == [3, 3, 3]


def test_search():
    out = call(reviews.search_reviews, "electronics", "Bluetooth pairing", "2022-10-01", "2022-12-31", 2, 2)
    assert out["matching_reviews"] == 12 and out["reviews_in_scope"] == 36 and len(out["quotes"]) == 2
    assert call(reviews.search_reviews, "electronics", "100%", "2022-10-01", "2022-12-31")["matching_reviews"] == 0


def test_sentiment_summary():
    out = call(reviews.sentiment_summary, *Q4)
    assert out["reviews"] == sum(x["reviews"] for x in out["by_star"]) > 36
    assert out["positive_pct"] + out["neutral_pct"] + out["negative_pct"] == pytest.approx(100, abs=0.2)


@pytest.mark.parametrize("fn,args", [
    (reviews.get_complaint_clusters, ("beauty", "2022-10-01", "2022-12-31")),
    (reviews.get_cluster_quotes, ("electronics", 99, "2022-10-01", "2022-12-31")),
    (reviews.search_reviews, ("electronics", " ", "2022-10-01", "2022-12-31")),
    (reviews.sentiment_summary, ("electronics", "2022-12-31", "2022-10-01")),
    (trends.yoy, ("beauty", "2022-10-01", "2022-12-31")),
    (trends.yoy, ("electronics", "2021-01-01", "2021-03-31")),  # nothing a year earlier
    (trends.get_series, ("electronics", "sales", "2022-10-01", "2022-12-31")),
])
def test_bad_requests(fn, args):
    with pytest.raises(ValueError):
        fn(*args)


def test_not_ready_without_pipeline_output(monkeypatch, tmp_path):
    monkeypatch.setenv("DERIVED_DB_PATH", str(tmp_path / "none.duckdb"))
    for fn in (reviews.sentiment_summary, trends.yoy):
        with pytest.raises(FileNotFoundError, match="server not ready"):
            fn(*Q4)


def test_derived_connection_is_locked_down(tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text("DUMMY", encoding="utf-8")
    with db.connect_derived("voc_clusters", "build_voc.py") as con:
        for sql in (f"SELECT * FROM read_text('{secret.as_posix()}')", "DELETE FROM derived.voc_clusters",
                    "SET enable_external_access = true"):
            with pytest.raises(duckdb.Error):
                con.execute(sql)


# ------------------------------------------------------------- trends tools
def test_series_flags_partial_month():
    out = call(trends.get_series, "electronics", "review_count", "2022-12-01", "2023-04-30")
    assert [p["month"] for p in out["series"]] == ["2022-12", "2023-01", "2023-02", "2023-03"]
    assert [p["partial"] for p in out["series"]] == [False, False, False, True]
    assert any("outside the data" in w for w in out["warnings"])


def test_yoy_excludes_partial_month():
    out = call(trends.yoy, "electronics", "2023-01-01", "2023-03-31")
    assert out["months"] == ["2023-01", "2023-02"] and out["compared_with"] == ["2022-01", "2022-02"]
    assert out["metrics"]["review_count"]["change"] == 0


def test_yoy_values():
    out = call(trends.yoy, "electronics", "2022-11-01", "2022-11-30")["metrics"]
    assert out["review_count"] == {"current": 72, "previous": 24, "change": 48, "change_pct": 200.0}
    assert out["pct_1_2_star"]["current"] == 16.7 and out["pct_1_2_star"]["previous"] == 50.0


def test_top_movers():
    out = call(trends.top_movers, "electronics", "2022-11-01", "2022-11-30", min_reviews=5)
    assert out["compared_with"] == ["2022-10"]
    top = out["movers"][0]
    assert (top["name"], top["current"], top["previous"], top["change"]) == ("Audio", 60, 11, 49)
    brands = call(trends.top_movers, "electronics", "2022-11-01", "2022-11-30", by="brand", min_reviews=5)
    assert {m["name"] for m in brands["movers"]} == {"Acme", "Beta"}
    assert call(trends.top_movers, "electronics", "2022-11-01", "2022-11-30", by="product",
                min_reviews=5)["movers"][0]["title"] == "Speaker"


def test_anomaly_is_found_and_partial_month_skipped():
    out = call(trends.detect_anomalies, "electronics", "review_count", "2022-01-01", "2023-03-31")
    assert [a["month"] for a in out["anomalies"]] == ["2022-11"]
    assert "2023-03" not in out["months_checked"]
