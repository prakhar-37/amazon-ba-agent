"""The five VP question templates and their effort budgets.

The budgets are enforced by the PreToolUse hook (orchestrator\\tracing.py): which analysts may start,
how many waves, and how many tool calls each analyst gets. The cost and latency caps are checked
after the run by evals\\assertions.py; the SDK's own per-run cap is separate (main.RUN_BUDGET_USD).
"""
from dataclasses import dataclass

CAVEATS = "Caveats and data window"
MAX_WORDS = 350  # one-pager limit: enforced when the page is written, and checked by the evals


def word_count(page: str) -> int:
    return sum(1 for token in page.split() if any(c.isalnum() for c in token))


@dataclass(frozen=True)
class Template:
    name: str
    intent: str
    analysts: tuple[str, ...]
    max_tool_calls: int  # MCP calls per analyst, per wave
    max_waves: int
    sections: tuple[str, ...]  # headings the one-pager must have, in order
    max_cost_usd: float  # cheap tier
    max_latency_s: int
    judge: str  # file in evals\judges\


def _template(name, intent, analysts, max_tool_calls, max_waves, sections, max_cost_usd, max_latency_s, judge):
    return Template(name, intent, tuple(analysts), max_tool_calls, max_waves,
                    ("Headline", *sections, CAVEATS), max_cost_usd, max_latency_s, judge)


TEMPLATES: dict[str, Template] = {t.name: t for t in (
    _template("monday_brief", "What changed, and what needs attention this week?",
              ["voc-analyst", "trend-analyst"], 5, 1, ["What changed", "Needs attention"],
              0.10, 240, "attention-worthy.md"),
    _template("ceo_slide", "What should the one slide for the CEO say?",
              ["sql-analyst", "voc-analyst", "trend-analyst"], 5, 1, ["Three points", "The ask"],
              0.12, 300, "decision-ready.md"),
    _template("resource_allocation", "Where should the next unit of team time or budget go?",
              ["sql-analyst", "voc-analyst"], 6, 2, ["Where to invest", "Trade-offs"],
              0.12, 300, "actionable.md"),
    _template("blind_spot_finder", "What are we missing or not measuring?",
              ["sql-analyst", "voc-analyst", "trend-analyst"], 6, 2, ["Blind spots", "How to check"],
              0.15, 360, "blind-spot-genuine.md"),
    _template("deep_dive", "Why is one specific thing happening?",
              ["sql-analyst", "voc-analyst", "trend-analyst"], 6, 2, ["Evidence", "Likely causes", "Next steps"],
              0.15, 360, "explains-without-overclaiming.md"),
)}


def get(name: str) -> Template:
    if name not in TEMPLATES:
        raise ValueError(f"Unknown template {name!r}. Use one of: {', '.join(TEMPLATES)}.")
    return TEMPLATES[name]


def describe_for_lead() -> str:
    return "\n".join(
        f"- {t.name}: {t.intent} Analysts: {', '.join(t.analysts)}. At most {t.max_tool_calls} tool calls "
        f"per analyst. {'No extra wave.' if t.max_waves == 1 else 'One extra wave allowed.'}"
        for t in TEMPLATES.values())


def describe_sections() -> str:
    return "\n".join(f"- {t.name}: " + ", ".join(f"## {s}" for s in t.sections) for t in TEMPLATES.values())
