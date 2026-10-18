"""Phase 8: run the three demo queries end-to-end on Sonnet and check pass criteria.
Run: python demo/phase8.py [1 2 3]   (costs ~$0.03-0.08 per query)"""
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import agent  # noqa: E402

QUERIES = {
    1: "For a WBR this week, I need to flag Electronics brands whose selection is growing but whose rating quality is slipping. Show me the top 5 at risk.",
    2: "How are Amazon Basics headphones performing in Electronics, and what are the top 3 complaints from verified buyers?",
    3: "I'm a buyer deciding whether to expand our Grocery assortment with a new premium coffee brand. What signals from the catalog should inform this decision?",
}


def tools_used(r):
    return [e["tool"] for e in r.trace if e.get("type") == "tool"]


def check(n, r):
    a, t = r.answer.lower(), tools_used(r)
    if n == 1:
        snap = bool(re.search(r"single (catalog )?snapshot|one snapshot|point[- ]in[- ]time|snapshot", a)) and \
               bool(re.search(r"cannot|can't|can not|not possible|unable|no time|doesn't|does not|isn't|not measur", a))
        return {"2+ tools": len(t) >= 2, "says growth not measurable from snapshot": snap}
    if n == 2:
        return {"3+ tools": len(t) >= 3, "verified cited": "verified" in a,
                "3 complaint themes (numbered/bulleted >=3)": len(re.findall(r"^\s*(?:\d+\.|[-*•])\s", r.answer, re.M)) >= 3}
    heads = ["data available", "data not available", "recommended next steps"]
    pos = [a.find(h) for h in heads]
    return {"4+ tools": len(t) >= 4, "ends with 3 headings in order": all(p >= 0 for p in pos) and pos == sorted(pos)}


if __name__ == "__main__":
    which = [int(x) for x in sys.argv[1:]] or [1, 2, 3]
    out = {}
    for n in which:
        r = agent.ask(QUERIES[n], mode="work")
        res = check(n, r)
        out[n] = {"cost": r.cost_usd, "tools": tools_used(r), "checks": res, "error": r.error,
                  "elapsed_s": r.elapsed_s, "model_calls": r.model_calls, "answer": r.answer,
                  "spend": r.session_spend_usd}
        print(f"\n===== Q{n}  ${r.cost_usd:.4f}  calls={r.model_calls}  {r.elapsed_s:.1f}s  tools={tools_used(r)}")
        print(r.answer)
        print("CHECKS:", res, "| error:", r.error, "| ledger total:", r.session_spend_usd)
        for e in r.trace:
            if e.get("type") == "tool":
                print(f"   - {e['tool']}({json.dumps(e['args'])}) {e['status']} {e['ms']}ms")
        Path(f"cache/phase8_q{n}.json").write_text(json.dumps(out[n], indent=1), encoding="utf-8")
