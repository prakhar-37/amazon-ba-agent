"""Free code checks on a finished run. No LLM.

Gating checks (all must pass): word limit, required sections, every number on the page traceable to
a findings file, data window stated, zero MCP calls by the lead, cost cap, latency cap.
Advisory checks (reported, not gating): the template's analysts all ran; numbers in the findings
appear in tool results.

Number tracing matches values, not meaning: a real number attached to the wrong claim still passes.
"""
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from orchestrator.agents import ANALYSTS, DATA_WINDOW  # noqa: E402
from orchestrator.main import RUN_BUDGET_USD  # noqa: E402
from orchestrator.templates import MAX_WORDS, TEMPLATES, Template, word_count  # noqa: E402
from orchestrator.tracing import lead_mcp_calls, load_trace, spawned  # noqa: E402

_NUMBER = re.compile(r"\d+(?:,\d{3})*(?:\.\d+)?")
# Digits that are labels rather than quantities
_IGNORED = [
    re.compile(r"^\s*\d+[.)]\s", re.M),  # numbered list markers
    re.compile(r"\b[1-5]\s*(?:-|–|to|or)\s*[1-5][\s-]*(?:stars?\b|★)", re.I),  # 1-2 star
    re.compile(r"\b[1-5][\s-]*(?:stars?\b|★)", re.I),
    re.compile(r"\bQ[1-4]\b"),
]
_WINDOW_STATED = re.compile(r"2023-03-20|20(?:th)? Mar(?:ch)?,? 2023|Mar(?:ch)?\.? 20,? 2023", re.I)


@dataclass
class Check:
    name: str
    passed: bool
    detail: str = ""
    gating: bool = True


def numbers(text: str) -> set[float]:
    for pattern in _IGNORED:
        text = pattern.sub(" ", text)
    return {float(m.replace(",", "")) for m in _NUMBER.findall(text)}


def _strings(value) -> list[str]:
    if isinstance(value, dict):
        return [s for v in value.values() for s in _strings(v)]
    if isinstance(value, list):
        return [s for v in value for s in _strings(v)]
    return [str(value)] if isinstance(value, (str, int, float)) and not isinstance(value, bool) else []


def _shown(values: set[float]) -> str:
    return ", ".join(f"{v:g}" if v < 1e6 else f"{v:.0f}" for v in sorted(values)[:10])


def check_words(page: str) -> Check:
    n = word_count(page)
    return Check("word_limit", 0 < n <= MAX_WORDS, f"{n} words (limit {MAX_WORDS})")


def check_sections(page: str, template: Template) -> Check:
    headings = [h.strip().rstrip(":").lower() for h in re.findall(r"^##\s+(.+)$", page, re.M)]
    wanted = [s.lower() for s in template.sections]
    missing = [s for s in template.sections if s.lower() not in headings]
    ordered = [h for h in headings if h in wanted] == wanted
    detail = f"missing: {', '.join(missing)}" if missing else "" if ordered else "wrong order"
    return Check("required_sections", ordered, detail)


def check_numbers(page: str, findings: list, question: str) -> Check:
    allowed = numbers(" ".join(_strings(findings))) | numbers(question) | numbers(DATA_WINDOW)
    untraced = numbers(page) - allowed
    return Check("numbers_traceable", bool(page) and not untraced,
                 f"not in any findings file: {_shown(untraced)}" if untraced else "" if page else "no page")


def check_data_window(page: str) -> Check:
    section = re.split(r"^##\s+Caveats.*$", page, flags=re.M | re.I)
    stated = len(section) > 1 and bool(_WINDOW_STATED.search(section[-1]))
    return Check("data_window_stated", stated, "" if stated else "caveats do not say reviews end 20 March 2023")


def check_grounding(findings: list, events: list[dict], question: str) -> Check:
    results = " ".join(e["result"] for e in events if e.get("result"))
    claimed = numbers(" ".join(c.get("claim", "") for f in findings if isinstance(f, dict)
                               for c in f.get("claims", []) if isinstance(c, dict)))
    loose = claimed - numbers(results) - numbers(question) - numbers(DATA_WINDOW)
    return Check("findings_grounded", not loose,
                 f"claim numbers not seen in tool results: {_shown(loose)}" if loose else "", gating=False)


def load_findings(run_dir: Path) -> list:
    found = []
    for path in sorted(run_dir.glob("*_findings.json")):
        try:
            found.append(json.loads(path.read_text(encoding="utf-8")))
        except (json.JSONDecodeError, UnicodeDecodeError):
            pass  # an unreadable file supports no numbers
    return found


def evaluate(run_dir: Path, template_name: str) -> list[Check]:
    run_dir = Path(run_dir)
    template = TEMPLATES[template_name]
    result = json.loads((run_dir / "result.json").read_text(encoding="utf-8"))
    page_path = run_dir / "one_pager.md"
    page = page_path.read_text(encoding="utf-8") if page_path.is_file() else ""
    trace = run_dir / "trace.jsonl"
    events = load_trace(trace) if trace.is_file() else []
    findings = load_findings(run_dir)

    calls = lead_mcp_calls(events)
    cap = template.max_cost_usd if result["tier"] == "cheap" else RUN_BUDGET_USD[result["tier"]]
    cost, seconds = result.get("total_cost_usd"), result.get("duration_s")
    missing = [a for a in template.analysts if a in ANALYSTS and a not in spawned(events)]
    return [
        check_words(page),
        check_sections(page, template),
        check_numbers(page, findings, result["question"]),
        check_data_window(page),
        Check("lead_no_mcp_calls", bool(events) and not calls, f"{len(calls)} call(s)" if calls else ""),
        Check("cost_cap", cost is not None and cost <= cap,
              f"${cost:.4f} of ${cap:.2f}" if cost is not None else "cost unknown"),
        Check("latency_cap", seconds is not None and seconds <= template.max_latency_s,
              f"{seconds}s of {template.max_latency_s}s"),
        Check("planned_analysts_ran", not missing, f"not started: {', '.join(missing)}" if missing else "",
              gating=False),
        check_grounding(findings, events, result["question"]),
    ]


def passed(checks: list[Check]) -> bool:
    return all(c.passed for c in checks if c.gating)


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit("usage: assertions.py <run_dir> <template>")
    for c in evaluate(Path(sys.argv[1]), sys.argv[2]):
        print(f"{'PASS' if c.passed else 'FAIL'}  {c.name}{'' if c.gating else ' (advisory)'}  {c.detail}")
