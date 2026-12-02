"""The templates, questions, judges and the free code checks."""
import json

import pytest

from evals import assertions as a
from evals import run_evals
from orchestrator.agents import ANALYSTS, load_prompt
from orchestrator.templates import TEMPLATES

NAMES = ["monday_brief", "ceo_slide", "resource_allocation", "blind_spot_finder", "deep_dive"]


def test_five_templates_with_budgets_and_judges():
    assert list(TEMPLATES) == NAMES
    for t in TEMPLATES.values():
        assert t.analysts and set(t.analysts) <= set(ANALYSTS)
        assert t.max_tool_calls >= 1 and t.max_waves in (1, 2)
        assert t.sections[0] == "Headline" and t.sections[-1] == "Caveats and data window"
        assert 0 < t.max_cost_usd <= 0.20 and t.max_latency_s > 0
        assert (run_evals.JUDGES_DIR / t.judge).is_file()
    assert len({t.judge for t in TEMPLATES.values()}) == 5


def test_two_questions_per_template():
    questions = run_evals.load_questions()
    assert len(questions) == 10
    assert all(sum(q["template"] == n for q in questions) == 2 for n in NAMES)
    assert all("2022" in q["question"] for q in questions)


@pytest.mark.parametrize("name", NAMES)
def test_judges_are_binary_with_examples_and_critique_first(name):
    text = (run_evals.JUDGES_DIR / TEMPLATES[name].judge).read_text(encoding="utf-8")
    assert "PASS:" in text and "FAIL:" in text and "Borderline" in text
    assert "critique first" in text
    assert list(run_evals.JUDGE_SCHEMA["properties"]) == ["critique", "verdict"]


def test_prompts_carry_every_class(tmp_path):
    lead, writer = load_prompt("lead.md", tmp_path), load_prompt("narrative_writer.md", tmp_path)
    for t in TEMPLATES.values():
        assert f"- {t.name}: " in lead
        assert f"- {t.name}: " + ", ".join(f"## {s}" for s in t.sections) in writer
    assert "Choose the one class" in lead
    assert "already decided: ceo_slide" in load_prompt("lead.md", tmp_path, TEMPLATES["ceo_slide"])


# ------------------------------------------------------------------- checks
FINDINGS = [{"role": "sql-analyst", "question": "q", "caveats": ["Reviews end 2023-03-20."], "open_questions": [],
             "claims": [{"claim": "13,507 reviews; 13.7% had 1-2 stars, change -8.6", "evidence": "yoy",
                         "type": "finding"}]}]
PAGE = """## Headline
Fewer verified buyers in Q4 2022.

## Evidence
1. There were 13507 reviews and 13.7% were 1–2 star. Verified share moved 8.6 points.

## Likely causes
Hypothesis: a change in who reviews.

## Next steps
Check 5-star reviews from unverified buyers.

## Caveats and data window
Review data ends 20 March 2023. The sample is not random.
"""
QUESTION = "Why did the verified share drop in Q4 2022?"


def test_a_good_page_passes_every_page_check():
    t = TEMPLATES["deep_dive"]
    checks = [a.check_words(PAGE), a.check_sections(PAGE, t), a.check_numbers(PAGE, FINDINGS, QUESTION),
              a.check_data_window(PAGE)]
    assert [(c.name, c.passed, c.detail) for c in checks if not c.passed] == []


@pytest.mark.parametrize("invented", ["42%", "12,000 reviews", "a 2.5x rise", "13.8%"])
def test_invented_numbers_are_caught(invented):
    check = a.check_numbers(PAGE.replace("a change in who reviews", invented), FINDINGS, QUESTION)
    assert not check.passed and "not in any findings file" in check.detail


def test_numbers_without_findings_fail():
    assert not a.check_numbers(PAGE, [], QUESTION).passed
    assert not a.check_numbers("", FINDINGS, QUESTION).passed


@pytest.mark.parametrize("words,ok", [(350, True), (351, False), (0, False)])
def test_word_limit(words, ok):
    assert a.check_words("## " + "word " * words).passed is ok


def test_sections_missing_or_out_of_order():
    t = TEMPLATES["deep_dive"]
    assert "Next steps" in a.check_sections(PAGE.replace("## Next steps", "## Actions"), t).detail
    swapped = PAGE.replace("## Evidence", "## TMP").replace("## Likely causes", "## Evidence") \
        .replace("## TMP", "## Likely causes")
    assert a.check_sections(swapped, t).detail == "wrong order"
    assert not a.check_sections(PAGE, TEMPLATES["ceo_slide"]).passed


@pytest.mark.parametrize("caveat,ok", [
    ("Reviews end 2023-03-20.", True), ("Data runs to March 20, 2023.", True), ("Data through 20 Mar 2023.", True),
    ("Sample is not random.", False), ("Data ends Sep 2023.", False),
])
def test_data_window_must_be_in_caveats(caveat, ok):
    page = f"## Headline\nx 2023-03-20\n\n## Caveats and data window\n{caveat}\n"
    assert a.check_data_window(page).passed is ok


def test_grounding_is_advisory():
    events = [{"result": json.dumps({"current": 13507, "pct": 13.7})}]
    check = a.check_grounding(FINDINGS, events, QUESTION)
    assert not check.passed and not check.gating and "8.6" in check.detail
    events.append({"result": '{"change":-8.6}'})
    assert a.check_grounding(FINDINGS, events, QUESTION).passed
    assert a.passed([a.Check("x", True), check])
