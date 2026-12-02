"""Hooks that write runs\\<id>\\trace.jsonl and enforce who may call what.

Adapted from the research-agent's subagent_tracker.py. Calls are attributed with the hook's
`agent_id` (absent on the lead's own thread), which stays correct when subagents run in parallel.

`allowed_tools` only auto-approves tools, so the rules live in the PreToolUse hook:
  * the lead never calls mcp__* tools; each analyst calls only its own server; the writer none
  * only the four defined subagents can be spawned, only by the lead, after the plan names the
    question's template, and only as the template's analysts, waves and tool-call budget allow;
    the writer starts only after every analyst of the template has been started
  * file tools stay inside the run directory, each agent writes only its own files, and only the
    plan, findings and one-pager can be read (never the trace or raw tool output)
  * a second-wave analyst writes <role>_wave2_findings.json, so earlier findings are kept
  * a one-pager over the word limit is sent back to the writer, a limited number of times

`solo_role` is for the fixed fan-out path, where one analyst or the writer runs as the main thread.
"""
import datetime as dt
import json
import re
from collections import Counter
from pathlib import Path

from claude_agent_sdk import HookMatcher

from orchestrator.agents import ANALYSTS, SUBAGENTS, WRITER
from orchestrator.templates import MAX_WORDS, TEMPLATES, Template, word_count

SPAWN_TOOLS = ("Agent", "Task")  # renamed in the SDK; match both
MAX_PAGE_REJECTIONS = 3  # after this an over-long page is accepted, and the eval check records it
FILE_TOOLS = ("Read", "Write", "Glob")
MAX_SPAWNS_PER_TYPE = 2  # the writer, and analysts before a template applies
STRIPPED_SPAWN_KEYS = ("model", "run_in_background", "isolation")  # the lead does not choose these
READABLE = re.compile(r"^(plan\.md|one_pager\.md|[a-z-]+(_wave2)?_findings\.json)$")
CLASS_LINE = re.compile(r"^class:\s*([a-z_]+)\s*$")
MAX_LOGGED_CHARS = 500
MAX_RESULT_CHARS = 6000  # MCP results are kept for error analysis
LEAD = "lead"


def _shorten(value, limit: int = MAX_LOGGED_CHARS):
    if isinstance(value, str) and len(value) > limit:
        return value[:limit] + f"…[+{len(value) - limit} chars]"
    if isinstance(value, dict):
        return {k: _shorten(v, limit) for k, v in value.items()}
    if isinstance(value, list):
        return [_shorten(v, limit) for v in value]
    return value


def _inside(path: str, root: Path) -> bool:
    candidate = Path(path)
    candidate = candidate if candidate.is_absolute() else root / candidate
    return candidate.resolve().is_relative_to(root.resolve())


def findings_files(role: str) -> tuple[str, str]:
    """File names an analyst may write: first wave, then the one extra wave."""
    return f"{role}_findings.json", f"{role}_wave2_findings.json"


def result_text(response) -> str:
    """Text of an MCP tool response, whatever shape the hook receives it in."""
    if isinstance(response, dict) and "content" in response:
        response = response["content"]
    if isinstance(response, list):
        return "\n".join(b.get("text", "") for b in response if isinstance(b, dict))
    return response if isinstance(response, str) else json.dumps(response, default=str)


class Tracer:
    def __init__(self, run_dir: Path, template: Template | None = None, solo_role: str | None = None):
        self.run_dir = Path(run_dir)
        self.path = self.run_dir / "trace.jsonl"
        self.template = template
        self.assigned = template is not None  # given by the caller, so the lead may not change it
        self.solo_role = solo_role
        self.spawns: Counter[str] = Counter()
        self.mcp_calls: Counter[str] = Counter()  # allowed calls per agent id
        self.page_rejections = 0

    def log(self, event: str, **fields) -> None:
        row = {"ts": dt.datetime.now().isoformat(timespec="milliseconds"), "event": event, **fields}
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")

    # ------------------------------------------------------------ rules
    def check(self, agent_type: str, tool_name: str, tool_input: dict, agent_id: str | None = None) -> str | None:
        """Reason to deny this call, or None. `agent_type` is LEAD on the lead's thread."""
        if tool_name.startswith("mcp__"):
            return self._check_mcp(agent_type, tool_name, agent_id)
        if tool_name in SPAWN_TOOLS:
            return self._check_spawn(agent_type, tool_input)
        if tool_name in FILE_TOOLS:
            return self._check_file(agent_type, tool_name, tool_input)
        return f"Tool {tool_name} is not available in this system."

    def _check_mcp(self, agent_type: str, tool_name: str, agent_id: str | None) -> str | None:
        if agent_type == LEAD:
            return "The lead never calls MCP tools. Delegate this to an analyst subagent."
        server = ANALYSTS.get(agent_type, (None,))[0]
        if tool_name.split("__")[1] != server:
            return f"{agent_type} may only use the '{server}' server." if server else \
                f"{agent_type} may not use MCP tools."
        if self.template and agent_id and self.mcp_calls[agent_id] >= self.template.max_tool_calls:
            return (f"Tool budget used ({self.template.max_tool_calls} calls). "
                    "Write your findings file now with what you have.")
        return None

    def _check_spawn(self, agent_type: str, tool_input: dict) -> str | None:
        if agent_type != LEAD:
            return "Only the lead can start subagents."
        kind = tool_input.get("subagent_type")
        if kind not in SUBAGENTS:
            return f"Unknown subagent_type {kind!r}. Use one of: {', '.join(SUBAGENTS)}."
        if not (self.run_dir / "plan.md").is_file():
            return "Write plan.md (first line 'class: <name>') before starting subagents."
        limit = MAX_SPAWNS_PER_TYPE
        if self.template and kind != WRITER:
            if kind not in self.template.analysts:
                return (f"{self.template.name} does not use {kind}. "
                        f"Its analysts: {', '.join(self.template.analysts)}.")
            limit = self.template.max_waves
        if self.template and kind == WRITER:
            missing = [a for a in self.template.analysts if not self.spawns[a]]
            if missing:
                return (f"Start {', '.join(missing)} first: {self.template.name} needs all its analysts "
                        "before the writer.")
        if self.spawns[kind] >= limit:
            return f"Spawn limit reached for {kind}. Continue with the findings you have."
        return None

    def _check_file(self, agent_type: str, tool_name: str, tool_input: dict) -> str | None:
        paths = [p for p in (tool_input.get("file_path"), tool_input.get("path")) if p]
        pattern = tool_input.get("pattern", "") if tool_name == "Glob" else ""
        if pattern and (Path(pattern).is_absolute() or ".." in pattern):
            paths.append(pattern.split("*")[0] or ".")
        if any(not _inside(p, self.run_dir) for p in paths):
            return f"File access is limited to the run directory {self.run_dir}."
        target = tool_input.get("file_path", "")
        if tool_name == "Read" and not READABLE.match(Path(target).name):
            return "Only plan.md, findings files and one_pager.md can be read."
        if tool_name == "Write":
            name = Path(target).name
            own = {LEAD: ("plan.md",), WRITER: ("one_pager.md",)}.get(agent_type) or findings_files(agent_type)
            if name not in own or Path(target).parent.name not in ("", self.run_dir.name):
                return f"{agent_type} may only write {' or '.join(str(self.run_dir / n) for n in own)}."
            if agent_type == LEAD:
                return self._check_plan(tool_input.get("content", ""))
            if agent_type == WRITER:
                return self._check_page(tool_input.get("content", ""))
            # No overwrite rule is needed: the CLI refuses to overwrite a file the agent has not
            # read, and analysts have no Read tool. That is why the second wave needs its own name.
        return None

    def _check_page(self, content: str) -> str | None:
        words = word_count(content)
        if words <= MAX_WORDS or self.page_rejections >= MAX_PAGE_REJECTIONS:
            return None
        self.page_rejections += 1
        return (f"The page is {words} words; the limit is {MAX_WORDS}. Cut it to at most {MAX_WORDS - 40} "
                "words, keeping every section, and write it again.")

    def _check_plan(self, content: str) -> str | None:
        """The plan's first line routes the question; it fixes the template for the rest of the run."""
        lines = content.strip().splitlines()
        match = CLASS_LINE.match(lines[0].strip()) if lines else None
        if not match or match.group(1) not in TEMPLATES:
            return f"The first line of plan.md must be 'class: <name>', one of: {', '.join(TEMPLATES)}."
        name = match.group(1)
        if self.template and name != self.template.name and (self.assigned or sum(self.spawns.values())):
            return f"The class is fixed as {self.template.name}."
        self.template = TEMPLATES[name]
        return None

    # ------------------------------------------------------------ hooks
    def _who(self, data) -> tuple[str | None, str]:
        agent_id = data.get("agent_id")
        if agent_id:
            return agent_id, data.get("agent_type", "unknown")
        if self.solo_role:
            return f"solo-{self.solo_role}", self.solo_role
        return None, LEAD

    async def pre_tool_use(self, data, tool_use_id, context):
        agent_id, agent_type = self._who(data)
        tool_name, tool_input = data["tool_name"], data.get("tool_input") or {}
        reason = self.check(agent_type, tool_name, tool_input, agent_id)
        self.log("pre_tool_use", tool_use_id=tool_use_id, agent_id=agent_id, agent_type=agent_type,
                 tool_name=tool_name, tool_input=_shorten(tool_input),
                 decision="deny" if reason else "allow", reason=reason)
        output = {"hookEventName": "PreToolUse"}
        if reason:
            return {"hookSpecificOutput": {**output, "permissionDecision": "deny",
                                           "permissionDecisionReason": reason}}
        if tool_name.startswith("mcp__"):
            self.mcp_calls[agent_id] += 1
        if tool_name in SPAWN_TOOLS:
            self.spawns[tool_input["subagent_type"]] += 1
            clean = {k: v for k, v in tool_input.items() if k not in STRIPPED_SPAWN_KEYS}
            if clean != tool_input:
                return {"hookSpecificOutput": {**output, "permissionDecision": "allow", "updatedInput": clean}}
        return {}

    async def post_tool_use(self, data, tool_use_id, context):
        agent_id, agent_type = self._who(data)
        response = data.get("tool_response")
        extra = {}
        if data["tool_name"].startswith("mcp__"):
            extra["result"] = _shorten(result_text(response), MAX_RESULT_CHARS)
        self.log("post_tool_use", tool_use_id=tool_use_id, agent_id=agent_id, agent_type=agent_type,
                 tool_name=data["tool_name"], output_chars=len(json.dumps(response, default=str)), **extra)
        return {}

    async def post_tool_use_failure(self, data, tool_use_id, context):
        agent_id, agent_type = self._who(data)
        self.log("tool_failure", tool_use_id=tool_use_id, agent_id=agent_id, agent_type=agent_type,
                 tool_name=data["tool_name"], error=_shorten(str(data.get("error"))))
        return {}

    async def subagent_event(self, data, tool_use_id, context):
        event = "subagent_start" if data["hook_event_name"] == "SubagentStart" else "subagent_stop"
        self.log(event, agent_id=data.get("agent_id"), agent_type=data.get("agent_type"))
        return {}

    def hooks(self) -> dict:
        return {
            # on_failure="block": if the guard itself crashes, the call must not go through
            "PreToolUse": [HookMatcher(hooks=[self.pre_tool_use], on_failure="block")],
            "PostToolUse": [HookMatcher(hooks=[self.post_tool_use])],
            "PostToolUseFailure": [HookMatcher(hooks=[self.post_tool_use_failure])],
            "SubagentStart": [HookMatcher(hooks=[self.subagent_event])],
            "SubagentStop": [HookMatcher(hooks=[self.subagent_event])],
        }


# ------------------------------------------------------------ reading traces
def load_trace(path: Path) -> list[dict]:
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def lead_mcp_calls(events: list[dict], include_denied: bool = False) -> list[dict]:
    """MCP calls made on the lead's own thread. The invariant is that this is empty."""
    return [e for e in events
            if e.get("tool_name", "").startswith("mcp__") and not e.get("agent_id")
            and ((e["event"] == "pre_tool_use" and (include_denied or e.get("decision") != "deny"))
                 or e["event"] in ("post_tool_use", "tool_failure"))]


def spawned(events: list[dict]) -> list[str]:
    """Every subagent started, in order: allowed spawns by the lead, or fan-out starts."""
    return [e["agent_type"] if e["event"] == "fanout_start" else e["tool_input"].get("subagent_type")
            for e in events
            if e["event"] == "fanout_start" or (
                e["event"] == "pre_tool_use" and e.get("tool_name") in SPAWN_TOOLS and e.get("decision") == "allow")]
