"""Offline voice-of-customer build: VADER sentiment and complaint clusters. No LLM.

    cd C:\\ba-agent\\v2
    uv run python pipelines\\build_voc.py

Takes reviews dated --since or later (up to --max-per-category per category, picked by a hash of the
review key), scores sentiment, then clusters the 1-2 star ones: TF-IDF, reduced with truncated SVD,
then MiniBatchKMeans. The run is repeatable (fixed seed), but cluster membership shifts noticeably
with a different seed, so treat clusters as rough groupings and read the quotes.
Writes voc_sentiment, voc_review_cluster, voc_clusters and voc_meta into the derived database.
Exact duplicate source rows become one row with `copies`, so counts still match the source.
"""
import argparse
import datetime as dt
import html
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import duckdb  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
from sklearn.cluster import MiniBatchKMeans  # noqa: E402
from sklearn.decomposition import TruncatedSVD  # noqa: E402
from sklearn.feature_extraction.text import ENGLISH_STOP_WORDS, TfidfVectorizer  # noqa: E402
from sklearn.preprocessing import Normalizer  # noqa: E402
from vaderSentiment.vaderSentiment import SentimentIntensityAnalyzer  # noqa: E402

from mcp_servers.common.db import db_path, derived_path  # noqa: E402
from mcp_servers.common.util import to_ms  # noqa: E402

SINCE = "2021-01-01"
MAX_PER_CATEGORY = 150_000
N_CLUSTERS = 12
LSA_DIMENSIONS = 30
SEED = 42
# Words that say little about what went wrong
EXTRA_STOPWORDS = {
    "product", "item", "amazon", "bought", "buy", "buying", "purchase", "purchased", "ordered", "order",
    "just", "like", "use", "used", "using", "one", "would", "could", "get", "got", "really", "even",
    "also", "great", "good", "bad", "nice", "love", "star", "stars", "review", "don", "didn", "doesn",
    "isn", "wasn", "won", "couldn", "wouldn", "ve", "ll", "re", "did", "does", "thing", "money",
}
_TAG = re.compile(r"<[^>]{0,40}>")
_SENTENCE = re.compile(r"(?<=[.!?])\s+|\n+")


def clean_text(text: str) -> str:
    return " ".join(_TAG.sub(" ", html.unescape(text or "")).split())


def sentiment_scores(texts: list[str]) -> list[float]:
    """Mean VADER compound over sentences (VADER is built for sentence-level text)."""
    analyzer = SentimentIntensityAnalyzer()
    out = []
    for text in texts:
        parts = [s for s in _SENTENCE.split(text) if s.strip()]
        out.append(float(np.mean([analyzer.polarity_scores(s)["compound"] for s in parts])) if parts else 0.0)
    return out


def label_of(compound: float) -> str:
    return "positive" if compound >= 0.05 else "negative" if compound <= -0.05 else "neutral"


def top_terms(centroid: np.ndarray, overall: np.ndarray, vocab: np.ndarray, n: int = 8) -> list[str]:
    """Terms that set a cluster apart, skipping ones that repeat an earlier term's words."""
    chosen: list[str] = []
    for i in np.argsort(centroid - overall)[::-1]:
        words = set(vocab[i].split())
        if centroid[i] > 0 and not any(words <= set(c.split()) or set(c.split()) <= words for c in chosen):
            chosen.append(str(vocab[i]))
        if len(chosen) == n:
            break
    return chosen


def cluster(low: pd.DataFrame, k: int) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Assign each low-star review to a cluster. Cluster 0 is the largest."""
    min_df = 5 if len(low) >= 500 else 1
    vectorizer = TfidfVectorizer(
        stop_words=sorted(ENGLISH_STOP_WORDS | EXTRA_STOPWORDS), ngram_range=(1, 2), min_df=min_df,
        max_df=0.4, max_features=20_000, sublinear_tf=True)
    documents = [d.lower().replace("n't", " not") for d in low["document"]]
    matrix = vectorizer.fit_transform(documents)
    # Clustering raw TF-IDF collapsed into one cluster plus singletons, so compress it first (LSA)
    dims = min(LSA_DIMENSIONS, matrix.shape[0] - 1, matrix.shape[1] - 1)
    reduced = Normalizer(copy=False).fit_transform(
        TruncatedSVD(n_components=dims, random_state=SEED).fit_transform(matrix))
    n = len(low)
    model = MiniBatchKMeans(n_clusters=min(k, n), random_state=SEED, n_init=20, batch_size=n, init_size=n,
                            max_iter=300, max_no_improvement=50, reassignment_ratio=0.0)
    raw = model.fit_predict(reduced)
    distances = model.transform(reduced)[np.arange(n), raw]
    sizes = pd.Series(low["copies"].to_numpy()).groupby(raw).sum().sort_values(ascending=False, kind="stable")
    new_id = {old: new for new, old in enumerate(sizes.index)}

    assigned = low[["category", "parent_asin", "user_id", "timestamp", "copies"]].copy()
    assigned["cluster_id"] = [new_id[c] for c in raw]
    assigned["distance"] = distances

    overall = np.asarray(matrix.mean(axis=0)).ravel()
    vocab = vectorizer.get_feature_names_out()
    total = int(low["copies"].sum())
    summary = []
    for old, new in new_id.items():
        member = raw == old
        terms = top_terms(np.asarray(matrix[member].mean(axis=0)).ravel(), overall, vocab)
        weights = low["copies"].to_numpy()[member]
        summary.append({
            "category": low["category"].iloc[0], "cluster_id": new, "label": " / ".join(terms[:3]),
            "top_terms": ", ".join(terms), "reviews": int(weights.sum()),
            "avg_rating": float(np.average(low["rating"].to_numpy()[member], weights=weights)),
            "share_pct": round(100 * float(weights.sum()) / total, 1)})
    return assigned, pd.DataFrame(summary).sort_values("cluster_id")


def load_reviews(con, since: str, max_per_category: int) -> pd.DataFrame:
    return con.execute("""
        WITH keyed AS (
            SELECT category, parent_asin, user_id, timestamp, ANY_VALUE(rating) AS rating,
                   ANY_VALUE(title) AS title, ANY_VALUE(text) AS text, COUNT(*) AS copies
            FROM core.reviews WHERE timestamp >= ?
            GROUP BY category, parent_asin, user_id, timestamp),
        sampled AS (
            SELECT *, COUNT(*) OVER (PARTITION BY category) AS available FROM keyed
            QUALIFY ROW_NUMBER() OVER (PARTITION BY category
                    ORDER BY hash(parent_asin, user_id, timestamp), parent_asin, user_id, timestamp) <= ?)
        SELECT * FROM sampled ORDER BY category, timestamp, parent_asin, user_id""",
                       [to_ms(dt.date.fromisoformat(since)), max_per_category]).df()


def build(core: Path, out: Path, since: str = SINCE, max_per_category: int = MAX_PER_CATEGORY,
          k: int = N_CLUSTERS, log=print) -> dict:
    out.parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(out))
    try:
        quoted = str(core).replace("'", "''")
        con.execute(f"ATTACH '{quoted}' AS core (READ_ONLY)")
        reviews = load_reviews(con, since, max_per_category)
        if reviews.empty:
            raise SystemExit(f"No reviews dated {since} or later.")
        started = time.time()
        reviews["document"] = [clean_text(f"{t or ''}. {x or ''}") for t, x in zip(reviews["title"], reviews["text"])]
        reviews["compound"] = sentiment_scores(reviews["document"].tolist())
        reviews["sentiment"] = [label_of(c) for c in reviews["compound"]]
        log(f"[voc] scored {len(reviews):,} distinct reviews in {time.time() - started:.0f}s")

        assignments, clusters, meta = [], [], []
        for category, group in reviews.groupby("category", sort=True):
            low = group[group["rating"] <= 2].reset_index(drop=True)
            if len(low) < 2:
                log(f"[voc] {category}: too few 1-2 star reviews to cluster")
                continue
            started = time.time()
            assigned, summary = cluster(low, k)
            assignments.append(assigned)
            clusters.append(summary)
            meta.append({
                "category": category, "since": since,
                "until": str(pd.to_datetime(int(group["timestamp"].max()), unit="ms").date()),
                "reviews_scored": int(group["copies"].sum()),
                "reviews_available": int(group["available"].iloc[0]),
                "sampled": bool(len(group) < group["available"].iloc[0]),
                "low_star_clustered": int(low["copies"].sum()), "clusters": int(len(summary)),
                "built_at": dt.datetime.now().isoformat(timespec="seconds")})
            log(f"[voc] {category}: clustered {len(low):,} low-star reviews into {len(summary)} "
                f"in {time.time() - started:.0f}s")
        if not meta:
            raise SystemExit("Nothing to cluster.")

        tables = {
            "voc_sentiment": reviews[["category", "parent_asin", "user_id", "timestamp", "rating",
                                      "compound", "sentiment", "copies"]],
            "voc_review_cluster": pd.concat(assignments, ignore_index=True),
            "voc_clusters": pd.concat(clusters, ignore_index=True),
            "voc_meta": pd.DataFrame(meta),
        }
        con.execute("BEGIN")
        for name, frame in tables.items():
            con.register("frame", frame)
            con.execute(f"CREATE OR REPLACE TABLE {name} AS SELECT * FROM frame")
            con.unregister("frame")
        con.execute("COMMIT")
        return {name: len(frame) for name, frame in tables.items()}
    finally:
        con.close()


def main() -> None:
    ap = argparse.ArgumentParser(description="Build sentiment and complaint clusters")
    ap.add_argument("--since", default=SINCE)
    ap.add_argument("--max-per-category", type=int, default=MAX_PER_CATEGORY)
    ap.add_argument("--clusters", type=int, default=N_CLUSTERS)
    args = ap.parse_args()
    counts = build(db_path(), derived_path(), args.since, args.max_per_category, args.clusters)
    print(f"[voc] wrote {counts} to {derived_path()}")
    con = duckdb.connect(str(derived_path()), read_only=True)
    print(con.execute("SELECT cluster_id, reviews, share_pct, ROUND(avg_rating, 2) AS stars, top_terms "
                      "FROM voc_clusters ORDER BY category, cluster_id").df().to_string(index=False))
    con.close()


if __name__ == "__main__":
    main()
