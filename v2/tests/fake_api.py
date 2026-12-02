"""A local stand-in for the Messages API that replays scripted turns. No model, no network, no cost.

It lets the real SDK, CLI, hooks and MCP servers run end to end. It proves wiring only: the
"agents" here follow a script, so it says nothing about how a real model will behave.

Each system prompt starts with "ROLE: <name>"; the turn number is the count of tool-result
messages already in the conversation.
"""
import itertools
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

USAGE_IN, USAGE_OUT = 1000, 100


def tool(name: str, **tool_input) -> dict:
    return {"type": "tool_use", "name": name, "input": tool_input}


def say(text: str) -> dict:
    return {"type": "text", "text": text}


def _blocks(content) -> list[dict]:
    return content if isinstance(content, list) else [{"type": "text", "text": content or ""}]


def _text(content) -> str:
    return "\n".join(b.get("text", "") for b in _blocks(content))


class FakeAPI:
    def __init__(self, script, input_tokens=lambda role: USAGE_IN, judge="PASS", fail_status=None):
        """`script(role, turn, request) -> list of content blocks`. `input_tokens(role)` sets usage.

        Requests asking for structured output are answered as the judge. With `fail_status`,
        every message request gets that HTTP error.
        """
        self.script = script
        self.input_tokens = input_tokens
        self.judge = judge
        self.fail_status = fail_status
        self.judge_requests: list[dict] = []
        self.requests: list[dict] = []  # role, turn, model, tools offered
        self.tool_results: list[dict] = []  # role, text, is_error
        self._ids = itertools.count(1)
        self._lock = threading.Lock()
        self._seen_results: set[str] = set()

    def handle(self, body: dict) -> dict:
        match = re.search(r"^ROLE: ([a-z-]+)", _text(body.get("system")), re.M)
        role = match.group(1) if match else None
        results = [[b for b in _blocks(m["content"]) if b.get("type") == "tool_result"]
                   for m in body.get("messages", []) if m["role"] == "user"]
        turn = sum(1 for blocks in results if blocks)
        with self._lock:
            self.requests.append({"role": role, "turn": turn, "model": body.get("model"),
                                  "tools": [t.get("name") for t in body.get("tools", [])]})
            for block in itertools.chain.from_iterable(results):
                if role and block["tool_use_id"] not in self._seen_results:
                    self._seen_results.add(block["tool_use_id"])
                    self.tool_results.append({"role": role, "is_error": bool(block.get("is_error")),
                                              "text": _text(block.get("content"))})
        if (body.get("output_config") or {}).get("format"):
            self.judge_requests.append(body)
            blocks = [say(json.dumps({"critique": "Scripted critique.", "verdict": self.judge}))]
        else:
            blocks = self.script(role, turn, body) if role else [say("ok")]
        content = [{**b, "id": f"toolu_{next(self._ids):06d}"} if b["type"] == "tool_use" else b for b in blocks]
        stop = "tool_use" if any(b["type"] == "tool_use" for b in content) else "end_turn"
        return {"id": f"msg_{next(self._ids):06d}", "type": "message", "role": "assistant",
                "model": body.get("model"), "content": content, "stop_reason": stop, "stop_sequence": None,
                "usage": {"input_tokens": self.input_tokens(role), "output_tokens": USAGE_OUT,
                          "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0}}

    # ---------------------------------------------------------------- http
    def __enter__(self):
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _send(self, status: int, content_type: str, payload: bytes):
                self.send_response(status)
                self.send_header("content-type", content_type)
                self.send_header("content-length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def do_GET(self):
                self._send(200, "application/json", b"{}")

            do_HEAD = do_GET

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("content-length", 0))) or b"{}")
                if "count_tokens" in self.path:
                    self._send(200, "application/json", json.dumps({"input_tokens": USAGE_IN}).encode())
                elif "/v1/messages" not in self.path:
                    self._send(200, "application/json", b"{}")
                elif fake.fail_status:
                    error = {"type": "error", "error": {"type": "authentication_error", "message": "scripted"}}
                    self._send(fake.fail_status, "application/json", json.dumps(error).encode())
                else:
                    try:
                        reply = fake.handle(body)
                    except Exception as exc:  # noqa: BLE001 - a broken script must fail loudly, once
                        error = {"type": "error", "error": {"type": "invalid_request_error",
                                                            "message": f"fake API script failed: {exc!r}"}}
                        self._send(400, "application/json", json.dumps(error).encode())
                        return
                    if body.get("stream"):
                        self._send(200, "text/event-stream", _sse(reply).encode())
                    else:
                        self._send(200, "application/json", json.dumps(reply).encode())

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *exc):
        self._server.shutdown()
        self._server.server_close()


def _sse(message: dict) -> str:
    events = [("message_start", {"message": {**message, "content": [], "stop_reason": None}})]
    for i, block in enumerate(message["content"]):
        if block["type"] == "tool_use":
            start = {**block, "input": {}}
            delta = {"type": "input_json_delta", "partial_json": json.dumps(block["input"])}
        else:
            start = {"type": "text", "text": ""}
            delta = {"type": "text_delta", "text": block["text"]}
        events += [("content_block_start", {"index": i, "content_block": start}),
                   ("content_block_delta", {"index": i, "delta": delta}),
                   ("content_block_stop", {"index": i})]
    events += [("message_delta", {"delta": {"stop_reason": message["stop_reason"], "stop_sequence": None},
                                  "usage": {"output_tokens": USAGE_OUT}}),
               ("message_stop", {})]
    return "".join(f"event: {name}\ndata: {json.dumps({'type': name, **data})}\n\n" for name, data in events)
