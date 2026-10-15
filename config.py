"""Central config: paths, models, cost caps, pricing, theme. Nothing else hard-codes these."""
import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

# ---------------------------------------------------------------------- paths
DATA_DIR = BASE_DIR / "data"
META_DIR = DATA_DIR / "meta"
REVIEWS_DIR = DATA_DIR / "reviews"
CACHE_DIR = BASE_DIR / "cache"
DEMO_DIR = BASE_DIR / "demo"
DB_PATH = DATA_DIR / "amazon.duckdb"

# dataset name -> meta file stem. Order = demo priority.
CATEGORIES = {
    "electronics": "meta_Electronics",
    "beauty": "meta_Beauty_and_Personal_Care",
    "grocery": "meta_Grocery_and_Gourmet_Food",
}

# --------------------------------------------------------------------- models
MODEL_PRIMARY = os.getenv("MODEL_PRIMARY", "claude-sonnet-4-5")
MODEL_CHEAP = os.getenv("MODEL_CHEAP", "claude-haiku-4-5")
AGENT_MODE = os.getenv("AGENT_MODE", "normal").lower()  # "normal" | "cheap"
MODEL = MODEL_CHEAP if AGENT_MODE == "cheap" else MODEL_PRIMARY

MAX_TOOL_ITERATIONS = int(os.getenv("MAX_TOOL_ITERATIONS", "6"))
MAX_TOKENS = int(os.getenv("MAX_TOKENS", "1500"))
# Compact JSON of ids/numbers runs ~2.3 chars/token (measured), so 1200 chars ~ 500 tokens.
TOOL_OUTPUT_MAX_CHARS = 1200

ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")

# ------------------------------------------------------------- cost / pricing
BUDGET_USD = 5.00
# USD per million tokens: input, output, cache write (5 min, 1.25x in), cache read (0.1x in)
PRICING = {
    "claude-sonnet-4-5": {"in": 3.00, "out": 15.00, "cache_write": 3.75, "cache_read": 0.30},
    "claude-haiku-4-5": {"in": 1.00, "out": 5.00, "cache_write": 1.25, "cache_read": 0.10},
}


def cost_usd(usage, model: str | None = None) -> float:
    """Dollar cost of one Messages API response's `usage` object."""
    p = PRICING.get(model or MODEL) or PRICING[MODEL_PRIMARY]
    g = lambda name: getattr(usage, name, 0) or 0  # noqa: E731
    return (
        g("input_tokens") * p["in"]
        + g("output_tokens") * p["out"]
        + g("cache_creation_input_tokens") * p["cache_write"]
        + g("cache_read_input_tokens") * p["cache_read"]
    ) / 1_000_000


# ---------------------------------------------------------------------- theme
TEAL = "#008080"
TEAL_DARK = "#006666"
TEAL_LIGHT = "#E0F2F2"
ALERT = "#C0392B"
