"""Tests for tool_registry. Run: python demo\\test_registry.py"""
import inspect
import json
import sys
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import config  # noqa: E402
import data_loader  # noqa: E402
import tool_registry as tr  # noqa: E402

con = data_loader.connect(read_only=True)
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


EXPECTED = {"query_top_brands", "query_category_composition", "query_price_distribution", "query_product",
            "query_rating_leaders", "query_price_anomalies", "search_products",
            "catalog_report", "decompose_metric", "voc_summary"}


# ------------------------------------------------------------------ schemas
@test
def ten_tools_with_unique_snake_case_names():
    names = [t["name"] for t in tr.TOOLS]
    assert len(names) == 10 and set(names) == EXPECTED
    assert len(set(names)) == 10
    assert all(n == n.lower() and " " not in n for n in names)


@test
def descriptions_start_with_use_this_when():
    for t in tr.TOOLS:
        assert t["description"].startswith("Use this when the user asks about"), t["name"]
        n_sent = t["description"].count(". ") + 1
        assert 2 <= n_sent <= 4, (t["name"], n_sent)


@test
def schemas_are_valid_and_match_function_signatures():
    for t in tr.TOOLS:
        s = t["input_schema"]
        assert s["type"] == "object" and s["additionalProperties"] is False
        assert set(s["required"]) <= set(s["properties"])
        params = set(inspect.signature(tr._FUNCS[t["name"]]).parameters) - {"con"}
        assert set(s["properties"]) == params, (t["name"], set(s["properties"]), params)
        for p, spec in s["properties"].items():
            assert spec["type"] in {"string", "integer", "number"} and spec.get("description"), (t["name"], p)
        json.dumps(s)  # serializable


@test
def category_enum_on_every_category_arg():
    n = 0
    for t in tr.TOOLS:
        props = t["input_schema"]["properties"]
        if "category" in props:
            n += 1
            assert props["category"]["enum"] == ["electronics", "beauty", "grocery"], t["name"]
            assert "category" in t["input_schema"]["required"]
    assert n == 9  # every tool except query_product


@test
def cache_control_only_on_last_tool():
    marked = [t["name"] for t in tr.TOOLS if "cache_control" in t]
    assert marked == [tr.TOOLS[-1]["name"]]
    assert tr.TOOLS[-1]["cache_control"] == {"type": "ephemeral"}
    assert all("cache_control" not in t for t in tr.get_tools()[:-1])


# ----------------------------------------------------------------- dispatch
@test
def every_tool_dispatches_ok():
    calls = {
        "query_top_brands": {"category": "electronics", "limit": 5},
        "query_category_composition": {"category": "beauty"},
        "query_price_distribution": {"category": "grocery", "brand": "Nestle"},
        "query_product": {"parent_asin": con.execute(
            "SELECT parent_asin FROM products WHERE rating_number>5000 LIMIT 1").fetchone()[0]},
        "query_rating_leaders": {"category": "electronics", "min_ratings": 500, "limit": 5},
        "query_price_anomalies": {"category": "grocery", "z_threshold": 3},
        "search_products": {"category": "beauty", "keyword": "retinol serum", "limit": 5},
        "catalog_report": {"category": "grocery", "top_n": 3},
        "decompose_metric": {"category": "electronics", "brand": "Samsung"},
        "voc_summary": {"category": "electronics", "keyword": "battery"},
    }
    assert set(calls) == EXPECTED
    for name, args in calls.items():
        env = tr.execute_tool(name, args, con)
        assert set(env) == {"status", "result", "error"}, name
        assert env["status"] == "ok" and env["error"] is None and isinstance(env["result"], dict), (name, env)
        content = tr.to_model_content(env)
        assert len(content) <= config.TOOL_OUTPUT_MAX_CHARS, (name, len(content))
        json.loads(content)


@test
def invalid_category_rejected_before_query():
    for bad in ("toys", "all", "Electronics", ""):
        env = tr.execute_tool("query_top_brands", {"category": bad}, con)
        assert env["status"] == "error" and env["result"] is None
        assert "category" in env["error"], env["error"]


@test
def argument_validation_messages():
    cases = [
        ("query_top_brands", {}, "Missing required"),
        ("query_top_brands", {"category": "beauty", "limit": 0}, ">= 1"),
        ("query_top_brands", {"category": "beauty", "limit": 99}, "<= 20"),
        ("query_top_brands", {"category": "beauty", "limit": "five"}, "must be integer"),
        ("query_top_brands", {"category": "beauty", "limt": 5}, "Unknown argument"),
        ("query_product", {"parent_asin": "123"}, "invalid format"),
        ("search_products", {"category": "beauty", "keyword": "a"}, "at least 2"),
        ("query_price_anomalies", {"category": "beauty", "z_threshold": 9}, "<= 5"),
        ("catalog_report", {"category": "beauty", "top_n": True}, "got boolean"),
    ]
    for name, args, frag in cases:
        env = tr.execute_tool(name, args, con)
        assert env["status"] == "error" and frag in env["error"], (name, args, env["error"])


@test
def coercion_and_null_handling():
    env = tr.execute_tool("query_top_brands", {"category": "beauty", "limit": 3.0}, con)
    assert env["status"] == "ok"
    env = tr.execute_tool("query_price_distribution", {"category": "beauty", "brand": None}, con)
    assert env["status"] == "ok"
    env = tr.execute_tool("query_price_distribution", {"category": " beauty ".strip(), "brand": "  "}, con)
    assert env["status"] == "ok"
    env = tr.execute_tool("query_top_brands", None, con)
    assert env["status"] == "error"


@test
def unknown_tool_and_bad_args_type():
    env = tr.execute_tool("drop_table", {"category": "beauty"}, con)
    assert env["status"] == "error" and "Unknown tool" in env["error"]
    env = tr.execute_tool("query_top_brands", ["electronics"], con)
    assert env["status"] == "error"


@test
def tool_level_errors_are_normalized():
    env = tr.execute_tool("query_price_distribution", {"category": "electronics", "brand": "andisk"}, con)
    assert env["status"] == "error" and "SanDisk" in env["error"]  # did-you-mean survives
    env = tr.execute_tool("decompose_metric", {"category": "electronics", "brand": "Zzzxqq"}, con)
    assert env["status"] == "error" and "No brand" in env["error"]
    # a miss that is not an error: missing ASIN is a valid answer
    env = tr.execute_tool("query_product", {"parent_asin": "B000000000"}, con)
    assert env["status"] == "ok" and env["result"]["result_count"] == 0


@test
def never_raises_on_runtime_failure():
    dead = data_loader.connect(read_only=True)
    dead.close()
    env = tr.execute_tool("query_top_brands", {"category": "electronics"}, dead)
    assert env["status"] == "error" and "failed" in env["error"] and env["result"] is None
    env = tr.execute_tool("query_top_brands", {"category": "electronics"}, None)
    assert env["status"] == "error"


@test
def error_content_for_model_is_short():
    env = tr.execute_tool("query_top_brands", {"category": "toys"}, con)
    s = tr.to_model_content(env)
    assert json.loads(s).keys() == {"error"} and len(s) < 300


# ------------------------------------------------------------------- report
print(f"\n{'test':48s} {'result':6s} {'sec':>5s}")
for name, status, sec in results:
    print(f"{name:48s} {status:6s} {sec:5.1f}")
failed = [n for n, s, _ in results if s == "FAIL"]
print(f"\n{len(results) - len(failed)}/{len(results)} passed")

# token cost of the tool block (count_tokens is free)
try:
    import anthropic

    client = anthropic.Anthropic(api_key=config.ANTHROPIC_API_KEY)
    msg = [{"role": "user", "content": "x"}]
    for model in (config.MODEL_PRIMARY, config.MODEL_CHEAP):
        try:
            base = client.messages.count_tokens(model=model, messages=msg).input_tokens
            with_tools = client.messages.count_tokens(model=model, messages=msg, tools=tr.get_tools()).input_tokens
            print(f"tool block tokens ({model}): {with_tools - base}")
        except Exception as exc:  # noqa: BLE001
            print(f"tool block tokens ({model}): unavailable - {str(exc)[:90]}")
except Exception as exc:  # noqa: BLE001
    print("token count skipped:", exc)
sys.exit(1 if failed else 0)
