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
MODEL_NAME = os.getenv("MODEL_NAME", "claude-sonnet-4-6")          # AGENT_MODE=work
MODEL_CHEAP = os.getenv("MODEL_CHEAP", "claude-haiku-4-5-20251001")  # AGENT_MODE=cheap
AGENT_MODE = os.getenv("AGENT_MODE", "work").strip().lower()       # "work" | "cheap"
if AGENT_MODE not in ("work", "cheap"):
    raise ValueError(f"AGENT_MODE must be 'work' or 'cheap', got {AGENT_MODE!r}")


def model_for(mode: str | None = None) -> str:
    """Model id for a mode ('work' or 'cheap'); defaults to the configured AGENT_MODE."""
    return MODEL_CHEAP if (mode or AGENT_MODE) == "cheap" else MODEL_NAME


MODEL = model_for()

MAX_TOOL_ITERATIONS = int(os.getenv("MAX_TOOL_ITERATIONS", "6"))
MAX_TOKENS = int(os.getenv("MAX_TOKENS", "1500"))
# Compact JSON of ids/numbers runs ~2.3 chars/token (measured), so 1200 chars ~ 500 tokens.
TOOL_OUTPUT_MAX_CHARS = 1200

ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")

# ------------------------------------------------------------- cost / pricing
BUDGET_USD = 5.00
# USD per million tokens: input, output, cache write (5 min, 1.25x in), cache read (0.1x in)
PRICING = {
    # Sonnet 4.6 rates are assumed equal to Sonnet 4.5 - verify in the console.
    "claude-sonnet-4-6": {"in": 3.00, "out": 15.00, "cache_write": 3.75, "cache_read": 0.30},
    "claude-haiku-4-5-20251001": {"in": 1.00, "out": 5.00, "cache_write": 1.25, "cache_read": 0.10},
}
PRICING["claude-haiku-4-5"] = PRICING["claude-haiku-4-5-20251001"]  # alias


def cost_usd(usage, model: str | None = None) -> float:
    """Dollar cost of one Messages API response's `usage` object.

    Raises KeyError for a model with no PRICING entry, so a model switch can't silently
    bill at the wrong rate.
    """
    p = PRICING[model or MODEL]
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
