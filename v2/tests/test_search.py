"""search_reviews matches whole words: the live evals showed "phone" counting every "headphone"."""
import json

import duckdb
import pytest

from mcp_servers.common.util import to_ms
from mcp_servers.reviews_server import server as reviews
from orchestrator.agents import load_prompt

import datetime as dt

TEXTS = [
    "My phone will not pair.",
    "Both phones lost signal",
    "These headphones hurt",
    "The earphone broke",
    "Phone-case cracked",
    "I use it with my smartphone",
    "phone",
    "Great box, two boxes actually",
    "Costs 100% more than the c++ book (v2.0)",
]


@pytest.fixture
def small_db(tmp_path, monkeypatch):
    path = tmp_path / "search.duckdb"
    con = duckdb.connect(str(path))
    con.execute("CREATE TABLE reviews (parent_asin VARCHAR, user_id VARCHAR, rating DOUBLE, title VARCHAR, "
                "text VARCHAR, helpful_vote INTEGER, verified_purchase BOOLEAN, timestamp BIGINT, category VARCHAR)")
    con.execute("CREATE TABLE products (category VARCHAR, parent_asin VARCHAR, title VARCHAR)")
    stamp = to_ms(dt.date(2022, 11, 1))
    con.executemany("INSERT INTO reviews VALUES ('A', ?, 1.0, '', ?, 0, true, ?, 'electronics')",
                    [(f"u{i}", text, stamp + i) for i, text in enumerate(TEXTS)])
    con.close()
    monkeypatch.setenv("DUCKDB_PATH", str(path))


def found(query):
    out = json.loads(reviews.search_reviews("electronics", query, "2022-11-01", "2022-11-30", 5, 8))
    return out, {q["excerpt"] for q in out["quotes"]}


def test_phone_does_not_match_headphone(small_db):
    out, excerpts = found("phone")
    assert out["matching_reviews"] == 4
    assert excerpts == {"My phone will not pair.", "Both phones lost signal", "Phone-case cracked", "phone"}
    assert any("not reviews about a product or category" in w for w in out["warnings"])


@pytest.mark.parametrize("query,count", [
    ("headphone", 1), ("headphones", 1), ("earphone", 1), ("smartphone", 1), ("box", 1),
    ("phone signal", 1), ("100%", 1), ("c++", 1), ("(v2.0)", 1), ("v2x0", 0), ("hone", 0), (".*", 0),
])
def test_whole_words_plurals_and_special_characters(small_db, query, count):
    assert found(query)[0]["matching_reviews"] == count


def test_prompts_keep_keyword_counts_apart_from_group_counts(tmp_path):
    flat = lambda name: " ".join(load_prompt(name, tmp_path).split())  # noqa: E731
    assert r"'\bphones?\b'" in flat("sql_analyst.md") and "never by searching review text" in flat("sql_analyst.md")
    assert "mention the words" in flat("voc_analyst.md")
    assert "reviews mentioning" in flat("narrative_writer.md")
