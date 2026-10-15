"""Tool-use agent loop with trace and per-query cost.

    from agent import ask
    r = ask("Who are the top brands in electronics?")
    r.answer, r.cost_usd, r.trace

CLI:  python agent.py "your question" [--mode work|cheap] [--trace] [--json]

Cost controls: max MAX_TOOL_ITERATIONS model calls (the last one is forced to answer with
tool_choice=none), max_tokens per call, prompt-cache breakpoints on tools, system prompt and
the newest message, and a persistent spend ledger that refuses queries past BUDGET_USD.
"""
import argparse
import copy
import datetime as dt
import json
import sys
import time
from dataclasses import asdict, dataclass, field

import anthropic

import config
import data_loader
import tool_registry

LEDGER_PATH = config.CACHE_DIR / "spend_log.jsonl"
HISTORY_MESSAGES = 8  # text-only messages carried between turns
CACHE = {"type": "ephemeral"}

SYSTEM_PROMPT = """You are an analytics assistant for Amazon business analysts. You answer questions about a product catalog (McAuley Amazon Reviews 2023 metadata) covering three categories: electronics, beauty (Beauty & Personal Care) and grocery (Grocery & Gourmet Food).

How to work:
- Use the tools for every number you state. Never guess a brand, ASIN, price or count.
- Choose the fewest tool calls that answer the question. Prefer catalog_report for overviews and chain query tools for drill-downs. Batch independent calls in one turn.
- If the category is unclear, pick the most likely one and say which. For cross-category questions, call the tool once per category.
- If a tool returns an error, correct the arguments and retry once, then explain.

What the data can and cannot do:
- It is catalog metadata only: no sales, traffic, rank, orders or time series. rating_number (review count) is a demand proxy, not units sold.
- Only about a third of products have a price. Quote the median or trimmed mean; the raw mean is skewed by outliers.
- decompose_metric is PROXY MODE (ratings as traffic, fixed 0.05 conversion). Whenever you cite it, say it is a proxy and not real sales data.
- Review text is not loaded. If voc_summary returns pending_review_data, say so in one sentence and offer the suggested catalog tools instead.
- Tool output can be size-capped (fewer rows than requested). When it matters, say what was shown and offer a drill-down.

Answer style:
- Lead with the answer. Use short bullet points with numbers and units ($, %, counts).
- Keep it under 200 words unless the user asks for more detail.
- Do not use the words framework, ecosystem, paradigm, holistic or synergy.
- End with one 'Next:' suggestion only when it adds value."""


# ------------------------------------------------------------------ result
@dataclass
class AgentResult:
    answer: str = ""
    trace: list[dict] = field(default_factory=list)
    cost_usd: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    model_calls: int = 0
    tool_calls: int = 0
    model: str = ""
    stop_reason: str = ""
    error: str | None = None
    elapsed_s: float = 0.0
    history: list[dict] = field(default_factory=list)  # text-only, pass back as `history=`
    session_spend_usd: float = 0.0


# ------------------------------------------------------------------ ledger
def total_spend(path=LEDGER_PATH) -> float:
    """Sum of logged query costs."""
    try:
        with open(path, encoding="utf-8") as f:
            return sum(json.loads(line).get("cost_usd", 0.0) for line in f if line.strip())
    except FileNotFoundError:
        return 0.0


def _log_query(path, question: str, r: AgentResult) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    row = {"ts": dt.datetime.now().isoformat(timespec="seconds"), "model": r.model,
           "question": question[:200], "cost_usd": round(r.cost_usd, 6),
           "in": r.input_tokens, "out": r.output_tokens, "cache_read": r.cache_read_tokens,
           "cache_write": r.cache_write_tokens, "model_calls": r.model_calls,
           "tool_calls": r.tool_calls, "error": r.error}
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(row) + "\n")


# ----------------------------------------------------------------- helpers
_default_con = None


def _connection():
    """Shared read-only DuckDB connection; callers use a per-query cursor (thread safe)."""
    global _default_con
    if _default_con is None:
        _default_con = data_loader.connect(read_only=True)
    return _default_con


def _blocks_to_dicts(content) -> list[dict]:
    """SDK content blocks -> plain dicts safe to resend (text and tool_use only)."""
    out = []
    for b in content:
        if b.type == "text":
            if b.text.strip():
                out.append({"type": "text", "text": b.text})
        elif b.type == "tool_use":
            out.append({"type": "tool_use", "id": b.id, "name": b.name, "input": b.input})
    return out


def _with_cache_breakpoint(messages: list[dict]) -> list[dict]:
    """Copy of messages with the single message-level cache breakpoint on the last block."""
    msgs = copy.deepcopy(messages)
    for m in msgs:
        if isinstance(m["content"], list):
            for b in m["content"]:
                b.pop("cache_control", None)
    last = msgs[-1]
    if isinstance(last["content"], str):
        last["content"] = [{"type": "text", "text": last["content"]}]
    last["content"][-1]["cache_control"] = CACHE
    return msgs


def _answer_text(content) -> str:
    return "\n".join(b.text for b in content if b.type == "text" and b.text.strip()).strip()


def _preview(s: str, n: int = 160) -> str:
    return s if len(s) <= n else s[: n - 1] + "…"


# ------------------------------------------------------------------- agent
def ask(question: str, history: list[dict] | None = None, mode: str | None = None, con=None,
        client=None, ledger=LEDGER_PATH, max_iterations: int | None = None,
        enforce_budget: bool = True) -> AgentResult:
    """Run one question through the tool-use loop. Never raises; errors land in result.error."""
    t_start = time.time()
    model = config.model_for(mode)
    max_iter = max_iterations or config.MAX_TOOL_ITERATIONS
    res = AgentResult(model=model, session_spend_usd=round(total_spend(ledger), 4))
    prior = list(history or [])[-HISTORY_MESSAGES:]
    res.history = prior

    def finish() -> AgentResult:
        res.elapsed_s = round(time.time() - t_start, 2)
        res.session_spend_usd = round(total_spend(ledger), 4)
        if res.model_calls or res.error:
            _log_query(ledger, question, res)
            res.session_spend_usd = round(total_spend(ledger), 4)
        return res

    if not question or not question.strip():
        res.error = "Empty question."
        return res
    if model not in config.PRICING:
        res.error = f"No pricing configured for model '{model}'. Add it to config.PRICING."
        return res
    if not config.ANTHROPIC_API_KEY and client is None:
        res.error = "ANTHROPIC_API_KEY is not set in .env."
        return res
    if enforce_budget and total_spend(ledger) >= config.BUDGET_USD:
        res.error = f"Budget cap reached (${total_spend(ledger):.2f} of ${config.BUDGET_USD:.2f}). Query not sent."
        return res

    client = client or anthropic.Anthropic(api_key=config.ANTHROPIC_API_KEY)
    cursor = (con or _connection()).cursor()
    tools = tool_registry.get_tools()
    system = [{"type": "text", "text": SYSTEM_PROMPT, "cache_control": CACHE}]
    messages = prior + [{"role": "user", "content": question.strip()}]

    try:
        for step in range(1, max_iter + 1):
            last_call = step == max_iter
            kwargs = dict(model=model, max_tokens=config.MAX_TOKENS, system=system, tools=tools,
                          messages=_with_cache_breakpoint(messages))
            if last_call:
                kwargs["tool_choice"] = {"type": "none"}  # force an answer within the cap

            t0 = time.time()
            resp = client.messages.create(**kwargs)
            u = resp.usage
            call_cost = config.cost_usd(u, model)
            res.model_calls += 1
            res.cost_usd += call_cost
            res.input_tokens += u.input_tokens or 0
            res.output_tokens += u.output_tokens or 0
            res.cache_read_tokens += getattr(u, "cache_read_input_tokens", 0) or 0
            res.cache_write_tokens += getattr(u, "cache_creation_input_tokens", 0) or 0
            res.stop_reason = resp.stop_reason or ""
            res.trace.append({
                "type": "model", "step": step, "model": resp.model, "stop": resp.stop_reason,
                "in": u.input_tokens, "out": u.output_tokens,
                "cache_read": getattr(u, "cache_read_input_tokens", 0) or 0,
                "cache_write": getattr(u, "cache_creation_input_tokens", 0) or 0,
                "cost_usd": round(call_cost, 6), "ms": int((time.time() - t0) * 1000)})

            messages.append({"role": "assistant", "content": _blocks_to_dicts(resp.content)})
            tool_uses = [b for b in resp.content if b.type == "tool_use"]

            if resp.stop_reason != "tool_use" or not tool_uses:
                res.answer = _answer_text(resp.content)
                if resp.stop_reason == "max_tokens":
                    res.answer += "\n\n_(Answer was cut off at the token limit.)_"
                break

            results = []
            for tu in tool_uses:
                t1 = time.time()
                env = tool_registry.execute_tool(tu.name, tu.input, cursor)
                content = tool_registry.to_model_content(env)
                res.tool_calls += 1
                res.trace.append({
                    "type": "tool", "step": step, "tool": tu.name, "args": tu.input,
                    "status": env["status"], "error": env["error"], "chars": len(content),
                    "ms": int((time.time() - t1) * 1000), "preview": _preview(content)})
                results.append({"type": "tool_result", "tool_use_id": tu.id, "content": content,
                                "is_error": env["status"] == "error"})
            messages.append({"role": "user", "content": results})
        else:
            res.error = "Loop ended without a final answer."
    except anthropic.NotFoundError as exc:
        res.error = f"Model '{model}' not available to this API key: {str(exc)[:120]}"
    except anthropic.AuthenticationError:
        res.error = "Authentication failed: check ANTHROPIC_API_KEY in .env."
    except anthropic.RateLimitError:
        res.error = "Rate limited by the API. Wait a moment and retry."
    except anthropic.APIStatusError as exc:
        res.error = f"API error {exc.status_code}: {str(exc.message)[:160]}"
    except anthropic.APIConnectionError as exc:
        res.error = f"Network error reaching the API: {str(exc)[:120]}"
    except Exception as exc:  # noqa: BLE001 - UI must never crash on an agent failure
        res.error = f"Unexpected error: {type(exc).__name__}: {str(exc)[:160]}"
    finally:
        try:
            cursor.close()
        except Exception:  # noqa: BLE001
            pass

    if res.answer:
        res.history = (prior + [{"role": "user", "content": question.strip()},
                                {"role": "assistant", "content": res.answer}])[-HISTORY_MESSAGES:]
    elif not res.error:
        res.error = "The model returned no text."
    res.cost_usd = round(res.cost_usd, 6)
    return finish()


# --------------------------------------------------------------------- CLI
def _print_result(r: AgentResult, show_trace: bool) -> None:
    print("\n" + (r.answer or f"[no answer] {r.error}"))
    if r.error and r.answer:
        print(f"\n[warning] {r.error}")
    if show_trace:
        print("\n--- trace ---")
        for e in r.trace:
            if e["type"] == "model":
                print(f"  [{e['step']}] model {e['model']}  in={e['in']} out={e['out']} "
                      f"cache_r={e['cache_read']} cache_w={e['cache_write']}  "
                      f"${e['cost_usd']:.4f}  {e['ms']}ms  stop={e['stop']}")
            else:
                print(f"  [{e['step']}] tool  {e['tool']}({json.dumps(e['args'])})  "
                      f"{e['status']}  {e['chars']} chars  {e['ms']}ms")
    print(f"\n--- {r.model} | {r.model_calls} model calls, {r.tool_calls} tool calls | "
          f"in {r.input_tokens:,} (cache read {r.cache_read_tokens:,}, write {r.cache_write_tokens:,}) "
          f"out {r.output_tokens:,} | query ${r.cost_usd:.4f} | "
          f"spent ${r.session_spend_usd:.3f} of ${config.BUDGET_USD:.2f} | {r.elapsed_s}s ---")


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="Ask the catalog agent a question")
    ap.add_argument("question", nargs="+")
    ap.add_argument("--mode", choices=["work", "cheap"], help="override AGENT_MODE")
    ap.add_argument("--trace", action="store_true", help="print the tool/model trace")
    ap.add_argument("--json", action="store_true", help="print the full result as JSON")
    args = ap.parse_args()

    r = ask(" ".join(args.question), mode=args.mode)
    if args.json:
        print(json.dumps(asdict(r), indent=2, default=str))
    else:
        _print_result(r, args.trace)
    sys.exit(1 if r.error and not r.answer else 0)


if __name__ == "__main__":
    main()
