"""Tests for agent.py. Unit tests use a scripted fake client (no API cost).
Live tests (real API, ~$0.05 total) run only with --live.   python demo\\test_agent.py [--live]"""
import json
import sys
import tempfile
import time
import traceback
from pathlib import Path
from types import SimpleNamespace as NS

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import agent  # noqa: E402
import config  # noqa: E402
import data_loader  # noqa: E402

LIVE = "--live" in sys.argv
con = data_loader.connect(read_only=True)
TMP = Path(tempfile.mkdtemp())
results = []


def test(fn):
    t0 = time.time()
    try:
        fn()
        results.append((fn.__name__, "PASS", time.time() - t0))
    except Exception:
        results.append((fn.__name__, "FAIL", time.time() - t0))
        traceback.print_exc()
    return fn


# ------------------------------------------------------------ fake client
def usage(i=1000, o=100, cr=0, cw=0):
    return NS(input_tokens=i, output_tokens=o, cache_read_input_tokens=cr, cache_creation_input_tokens=cw)


def text(t):
    return NS(type="text", text=t)


def tool_use(i, name, **args):
    return NS(type="tool_use", id=f"toolu_{i}", name=name, input=args)


def response(content, stop, u=None, model="claude-sonnet-4-6"):
    return NS(content=content, stop_reason=stop, usage=u or usage(), model=model)


class FakeClient:
    def __init__(self, script):
        self.script, self.calls = list(script), []
        self.messages = NS(create=self._create)

    def _create(self, **kw):
        self.calls.append(kw)
        nxt = self.script.pop(0) if self.script else None
        if callable(nxt):
            nxt = nxt(kw)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt


def ledger():
    return TMP / f"ledger_{time.time_ns()}.jsonl"


# ------------------------------------------------------------------ units
@test
def cost_math_and_mode_switch():
    u = usage(1000, 500, 2000, 4000)
    p = config.PRICING["claude-sonnet-4-6"]
    want = (1000 * p["in"] + 500 * p["out"] + 4000 * p["cache_write"] + 2000 * p["cache_read"]) / 1e6
    assert abs(config.cost_usd(u, "claude-sonnet-4-6") - want) < 1e-12
    assert config.model_for("cheap") == config.MODEL_CHEAP == "claude-haiku-4-5-20251001"
    assert config.model_for("work") == config.MODEL_NAME == "claude-sonnet-4-6"
    try:
        config.cost_usd(u, "claude-unknown")
        raise AssertionError("should raise KeyError")
    except KeyError:
        pass


@test
def cache_breakpoint_single_and_non_mutating():
    msgs = [{"role": "user", "content": "hi"},
            {"role": "assistant", "content": [{"type": "text", "text": "a"}]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "1", "content": "x",
                                          "cache_control": agent.CACHE}]},
            {"role": "assistant", "content": [{"type": "text", "text": "b"}]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "2", "content": "y"}]}]
    out = agent._with_cache_breakpoint(msgs)
    marks = [(i, j) for i, m in enumerate(out) if isinstance(m["content"], list)
             for j, b in enumerate(m["content"]) if "cache_control" in b]
    assert marks == [(4, 0)]
    assert "cache_control" in msgs[2]["content"][0] and "cache_control" not in msgs[4]["content"][0]
    out2 = agent._with_cache_breakpoint([{"role": "user", "content": "plain string"}])
    assert out2[0]["content"][0]["cache_control"] == agent.CACHE


@test
def loop_tool_then_answer_with_trace_and_cost():
    fc = FakeClient([
        response([text("Checking."), tool_use(1, "query_top_brands", category="electronics", limit=3)],
                 "tool_use", usage(2000, 80, 0, 3000)),
        response([text("Amazon leads.")], "end_turn", usage(2600, 40, 3000, 0)),
    ])
    r = agent.ask("Top brands in electronics?", con=con, client=fc, ledger=ledger())
    assert r.error is None and r.answer == "Amazon leads."
    assert [e["type"] for e in r.trace] == ["model", "tool", "model"]
    tool = r.trace[1]
    assert tool["tool"] == "query_top_brands" and tool["status"] == "ok" and tool["chars"] <= 1200
    p = config.PRICING["claude-sonnet-4-6"]
    want = ((2000 + 2600) * p["in"] + (80 + 40) * p["out"] + 3000 * p["cache_write"]
            + 3000 * p["cache_read"]) / 1e6
    assert abs(r.cost_usd - round(want, 6)) < 1e-9, (r.cost_usd, want)
    assert (r.model_calls, r.tool_calls) == (2, 1)
    assert (r.cache_read_tokens, r.cache_write_tokens) == (3000, 3000)
    # request shape on call 1: tools + system cached, max_tokens, last message marked
    k = fc.calls[0]
    assert k["max_tokens"] == config.MAX_TOKENS == 1500 and k["model"] == "claude-sonnet-4-6"
    assert [t["name"] for t in k["tools"] if "cache_control" in t] == ["voc_summary"]
    assert k["system"][0]["cache_control"] == agent.CACHE
    assert k["messages"][-1]["content"][-1]["cache_control"] == agent.CACHE
    assert "tool_choice" not in k
    # call 2 carries the assistant tool_use + our tool_result
    m2 = fc.calls[1]["messages"]
    assert m2[1]["role"] == "assistant" and m2[1]["content"][-1]["type"] == "tool_use"
    tr = m2[2]["content"][0]
    assert tr["type"] == "tool_result" and tr["tool_use_id"] == "toolu_1" and not tr["is_error"]
    assert json.loads(tr["content"])["data"][0]["brand"] == "Amazon"
    assert r.history[-2:] == [{"role": "user", "content": "Top brands in electronics?"},
                              {"role": "assistant", "content": "Amazon leads."}]


@test
def parallel_tool_calls_and_tool_errors_are_fed_back():
    fc = FakeClient([
        response([tool_use(1, "query_top_brands", category="toys"),
                  tool_use(2, "query_category_composition", category="beauty")], "tool_use"),
        response([text("Fixed.")], "end_turn"),
    ])
    r = agent.ask("q", con=con, client=fc, ledger=ledger())
    assert r.tool_calls == 2 and r.error is None
    blocks = fc.calls[1]["messages"][-1]["content"]
    assert [b["is_error"] for b in blocks] == [True, False]
    assert "category" in blocks[0]["content"]


@test
def iteration_cap_forces_final_answer():
    def looping(kw):
        if kw.get("tool_choice") == {"type": "none"}:
            return response([text("Best effort answer.")], "end_turn")
        return response([tool_use(len(fc.calls), "voc_summary", category="beauty")], "tool_use")
    fc = FakeClient([looping] * 10)
    r = agent.ask("q", con=con, client=fc, ledger=ledger(), max_iterations=3)
    assert r.model_calls == 3 and r.tool_calls == 2
    assert fc.calls[-1]["tool_choice"] == {"type": "none"}
    assert all("tool_choice" not in c for c in fc.calls[:-1])
    assert r.answer == "Best effort answer." and r.error is None


@test
def on_event_streams_tool_start_and_finish_in_order():
    fc = FakeClient([
        response([tool_use(1, "query_category_composition", category="beauty")], "tool_use"),
        response([text("Done.")], "end_turn"),
    ])
    seen = []
    r = agent.ask("q", con=con, client=fc, ledger=ledger(), on_event=seen.append)
    assert [(e["type"], e.get("tool", e.get("step"))) for e in seen] == [
        ("model", 1), ("tool_start", "query_category_composition"),
        ("tool", "query_category_composition"), ("model", 2)]
    tool = seen[2]
    assert tool["output"] and len(tool["preview"]) <= 300 and tool["output"] == r.trace[1]["output"]
    # a throwing callback must not break the run
    fc2 = FakeClient([response([text("ok")], "end_turn")])
    r2 = agent.ask("q", con=con, client=fc2, ledger=ledger(),
                   on_event=lambda e: (_ for _ in ()).throw(RuntimeError("ui bug")))
    assert r2.answer == "ok" and r2.error is None


@test
def on_step_fires_once_per_tool_call_with_name_args_latency_cost():
    fc = FakeClient([
        response([tool_use(1, "query_category_composition", category="beauty"),
                  tool_use(2, "query_top_brands", category="beauty", limit=3)], "tool_use"),
        response([text("Done.")], "end_turn"),
    ])
    steps = []
    r = agent.ask("q", con=con, client=fc, ledger=ledger(), on_step=lambda *a: steps.append(a))
    assert [s[0] for s in steps] == ["query_category_composition", "query_top_brands"]
    assert steps[0][1] == {"category": "beauty"} and steps[1][1]["limit"] == 3
    assert all(s[2] >= 0 for s in steps)
    call_cost = r.trace[0]["cost_usd"]
    assert abs(sum(s[3] for s in steps) - call_cost) < 1e-5  # parallel calls split the requesting call's cost
    assert [e["cost_usd"] for e in r.trace if e["type"] == "tool"] == [s[3] for s in steps]
    # a throwing on_step must not break the run
    fc2 = FakeClient([response([tool_use(1, "query_top_brands", category="beauty")], "tool_use"), response([text("ok")], "end_turn")])
    r2 = agent.ask("q", con=con, client=fc2, ledger=ledger(), on_step=lambda *a: 1 / 0)
    assert r2.answer == "ok" and r2.error is None


@test
def system_prompt_contains_phase6_fixes():
    p = agent.SYSTEM_PROMPT
    assert "hypothesis" in p and "Use 'ratings'" in p and "proxy GMS" in p


@test
def max_tokens_truncation_is_flagged():
    fc = FakeClient([response([text("Half an ans")], "max_tokens")])
    r = agent.ask("q", con=con, client=fc, ledger=ledger())
    assert "cut off" in r.answer


@test
def api_failure_returns_error_not_exception():
    fc = FakeClient([RuntimeError("boom")])
    r = agent.ask("q", con=con, client=fc, ledger=ledger())
    assert r.error and "boom" in r.error and r.answer == ""


@test
def budget_cap_blocks_query_without_calling_api():
    lg = ledger()
    lg.write_text(json.dumps({"cost_usd": config.BUDGET_USD + 0.01}) + "\n")
    fc = FakeClient([response([text("x")], "end_turn")])
    r = agent.ask("q", con=con, client=fc, ledger=lg)
    assert "Budget cap" in r.error and fc.calls == []


@test
def ledger_accumulates_and_history_is_trimmed():
    lg = ledger()
    fc = FakeClient([response([text("a")], "end_turn", usage(1000, 100))] * 2)
    r1 = agent.ask("one", con=con, client=fc, ledger=lg)
    hist = [{"role": "user", "content": f"u{i}"} if i % 2 == 0 else {"role": "assistant", "content": f"a{i}"}
            for i in range(20)]
    r2 = agent.ask("two", history=hist, con=con, client=fc, ledger=lg)
    assert abs(agent.total_spend(lg) - (r1.cost_usd + r2.cost_usd)) < 1e-5
    assert len(r2.history) == agent.HISTORY_MESSAGES
    assert len(fc.calls[1]["messages"]) == agent.HISTORY_MESSAGES + 1


@test
def input_validation_errors():
    assert agent.ask("   ", con=con, ledger=ledger()).error == "Empty question."
    r = agent.ask("q", con=con, client=FakeClient([]), ledger=ledger(), mode="cheap")
    assert r.model == "claude-haiku-4-5-20251001"


# ------------------------------------------------------------------ live
if LIVE:
    @test
    def live_cheap_top_brands():
        r = agent.ask("Who are the top 3 brands in electronics by review volume?", mode="cheap", con=con)
        assert r.error is None, r.error
        assert any(e.get("tool") == "query_top_brands" for e in r.trace)
        assert "Amazon" in r.answer and 0 < r.cost_usd < 0.05, (r.cost_usd, r.answer)
        print(f"   [live cheap] ${r.cost_usd:.4f} calls={r.model_calls} cache_w={r.cache_write_tokens} "
              f"cache_r={r.cache_read_tokens}\n   {r.answer[:300]!r}")

    @test
    def live_cheap_voc_routes_away():
        r = agent.ask("What do customers complain about most in beauty reviews?", mode="cheap", con=con)
        assert r.error is None, r.error
        assert any(e.get("tool") == "voc_summary" for e in r.trace)
        assert "review" in r.answer.lower() and ("not" in r.answer.lower() or "n't" in r.answer.lower())
        print(f"   [live voc] ${r.cost_usd:.4f}\n   {r.answer[:300]!r}")

    @test
    def live_work_model_and_cache_hit():
        q = "Give me a quick health check of the grocery category."
        r1 = agent.ask(q, mode="work", con=con)
        assert r1.error is None, r1.error
        assert any(e.get("tool") == "catalog_report" for e in r1.trace)
        r2 = agent.ask(q, mode="work", con=con)
        print(f"   [live work] run1 ${r1.cost_usd:.4f} (w={r1.cache_write_tokens} r={r1.cache_read_tokens}) | "
              f"run2 ${r2.cost_usd:.4f} (w={r2.cache_write_tokens} r={r2.cache_read_tokens})")
        assert r1.model.startswith("claude-sonnet-4-6")
        assert r2.cache_read_tokens > 0, "no cache read on second identical query"
        print(f"   {r1.answer[:400]!r}")

# ----------------------------------------------------------------- report
print(f"\n{'test':48s} {'result':6s} {'sec':>5s}")
for name, status, sec in results:
    print(f"{name:48s} {status:6s} {sec:5.1f}")
failed = [n for n, s, _ in results if s == "FAIL"]
print(f"\n{len(results) - len(failed)}/{len(results)} passed" + ("" if LIVE else "  (live tests skipped; use --live)"))
print(f"ledger total: ${agent.total_spend():.4f} of ${config.BUDGET_USD:.2f}")
sys.exit(1 if failed else 0)
