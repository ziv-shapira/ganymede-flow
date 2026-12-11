"""A fake Ollama server, for checking that ganymede-flow is installed and set up right without downloading a model.

It answers the OpenAI-compatible chat completions API on Ollama's port, as Ollama does, but no model runs behind
it. Every answer is made up:

- an agent that returns `Text` gets "[fake llama] ..." back;
- an agent that returns a typed value gets the simplest JSON that fits the JSON Schema it was sent, so typed flows
  run to the end (the first value of each choice, the lowest number allowed, one item in each list);
- an agent with tools is asked to call its first tool once, then answers, so the tool loop runs;
- a request with `"stream": true` (sent when someone watches a run) is answered as a stream of events.

What it cannot tell you is whether a real model gives good answers: for that, run Ollama with a real model.

    python fake_ollama.py                          # on http://127.0.0.1:11434, as Ollama
    python fake_ollama.py --models llama3.1        # refuse other models, as Ollama does for one not pulled
    python fake_ollama.py --no-tools --port 11500

Needs only Python's standard library. Stop it with Ctrl+C.
"""
import argparse
import json
import re
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SCHEMA_MARKER = "conforming to this JSON Schema:\n"   # how ganymede-flow asks for a typed answer


# ---------------------------------------------------------------- made-up answers
def sample(schema: dict):
    """The simplest value that fits `schema`: the JSON Schema subset ganymede-flow sends for its types."""
    if not isinstance(schema, dict):
        return None
    if "const" in schema:
        return schema["const"]
    if schema.get("enum"):
        return schema["enum"][0]
    if "anyOf" in schema:
        options = [o for o in schema["anyOf"] if o.get("type") != "null"] or schema["anyOf"]
        return sample(options[0])
    kind = schema.get("type")
    if kind == "string":
        return _text(schema)
    if kind in ("integer", "number"):
        low, high = schema.get("minimum"), schema.get("maximum")
        value = low if low is not None else (min(0, high) if high is not None else 0)
        return int(value) if kind == "integer" else float(value)
    if kind == "boolean":
        return False
    if kind == "null":
        return None
    if kind == "array":
        count = max(schema.get("minItems", 1), 1)
        if "maxItems" in schema:
            count = min(count, schema["maxItems"])
        return [sample(schema.get("items", {"type": "string"})) for _ in range(count)]
    if kind == "object" or "properties" in schema:
        return {name: sample(sub) for name, sub in (schema.get("properties") or {}).items()}
    return "fake"


def _text(schema: dict) -> str:
    low, high = schema.get("minLength", 0), schema.get("maxLength")
    candidates = ["fake answer", "fake", "a", "0", "A1", "x@example.com", ""]
    if "pattern" in schema:               # no general way to write a match: try a few, the run fails if none fits
        candidates = [c for c in candidates if re.search(schema["pattern"], c)] or ["fake answer"]
    text = candidates[0]
    if len(text) < low:
        text += "x" * (low - len(text))
    return text[:high] if high is not None else text


def answer(body: dict, use_tools: bool) -> dict:
    """The assistant message for a chat completions request: a tool call, typed JSON or text."""
    messages = body.get("messages") or []
    system = "\n".join(m.get("content") or "" for m in messages if m.get("role") == "system")
    since_user = []
    for m in reversed(messages):
        if m.get("role") == "user":
            break
        since_user.append(m)
    tools = body.get("tools") or []
    if use_tools and tools and not any(m.get("role") == "tool" for m in since_user):
        fn = tools[0].get("function") or {}
        args = sample(fn.get("parameters") or {"type": "object"}) or {}
        return {"role": "assistant", "content": None,
                "tool_calls": [{"id": f"call_{int(time.time() * 1000)}", "type": "function",
                                "function": {"name": fn.get("name", ""), "arguments": json.dumps(args)}}]}
    if SCHEMA_MARKER in system:
        try:
            schema, _ = json.JSONDecoder().raw_decode(system.split(SCHEMA_MARKER, 1)[1].lstrip())
        except ValueError:
            schema = {}
        return {"role": "assistant", "content": json.dumps(sample(schema))}
    last = next((m.get("content") for m in reversed(messages) if m.get("role") == "user"), "") or ""
    if not isinstance(last, str):        # content parts (images, documents): keep the text
        last = " ".join(p.get("text", "") for p in last if isinstance(p, dict))
    said = " ".join(last.split())
    return {"role": "assistant", "content": f"[fake llama] you said: {said[:80]}"}


# ---------------------------------------------------------------- the server
class Handler(BaseHTTPRequestHandler):
    server_version = "fake-ollama/1"
    models: tuple = ()           # empty: any model is "pulled"
    use_tools = True
    quiet = False

    def do_GET(self):
        path = self.path.split("?")[0].rstrip("/")
        names = list(self.models) or ["llama3.1"]
        if path == "/api/tags":
            self._json(200, {"models": [{"name": n, "model": n} for n in names]})
        elif path == "/v1/models":
            self._json(200, {"object": "list", "data": [{"id": n, "object": "model", "owned_by": "library"}
                                                        for n in names]})
        elif path in ("", "/"):
            self._send(200, b"Ollama is running", "text/plain; charset=utf-8")
        else:
            self._json(404, {"error": {"message": "404 page not found", "type": "invalid_request_error"}})

    def do_POST(self):
        if self.path.split("?")[0].rstrip("/") != "/v1/chat/completions":
            return self._json(404, {"error": {"message": "404 page not found", "type": "invalid_request_error"}})
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        except ValueError:
            return self._json(400, {"error": {"message": "invalid JSON", "type": "invalid_request_error"}})
        model = body.get("model", "")
        self._log(f"POST {self.path}  model={model}  stream={bool(body.get('stream'))}  "
                  f"tools={len(body.get('tools') or [])}  authorization={'Authorization' in self.headers}")
        if self.models and model not in self.models and model.split(":")[0] not in self.models:
            return self._json(404, {"error": {"message": f'model "{model}" not found, try pulling it first',
                                              "type": "api_error"}})
        message = answer(body, self.use_tools)
        finish = "tool_calls" if message.get("tool_calls") else "stop"
        usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
        if body.get("stream"):
            return self._stream(model, message, finish, usage,
                                bool((body.get("stream_options") or {}).get("include_usage")))
        self._json(200, {"id": "chatcmpl-fake", "object": "chat.completion", "created": int(time.time()),
                         "model": model, "system_fingerprint": "fake_ollama",
                         "choices": [{"index": 0, "message": message, "finish_reason": finish}], "usage": usage})

    def _stream(self, model, message, finish, usage, include_usage):
        """The reply as server-sent events, a few words per chunk, as Ollama streams one."""
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()
        base = {"id": "chatcmpl-fake", "object": "chat.completion.chunk", "created": int(time.time()),
                "model": model, "system_fingerprint": "fake_ollama"}

        def event(choices, **extra):
            data = dict(base, choices=choices, **extra)
            self.wfile.write(f"data: {json.dumps(data)}\n\n".encode())
            self.wfile.flush()

        event([{"index": 0, "delta": {"role": "assistant", "content": ""}, "finish_reason": None}])
        for piece in re.findall(r"\S+\s*", message.get("content") or ""):
            event([{"index": 0, "delta": {"content": piece}, "finish_reason": None}])
        for i, call in enumerate(message.get("tool_calls") or []):
            event([{"index": 0, "delta": {"tool_calls": [dict(call, index=i)]}, "finish_reason": None}])
        event([{"index": 0, "delta": {}, "finish_reason": finish}])
        if include_usage:
            event([], usage=usage)
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()
        self.close_connection = True

    def _json(self, status, payload):
        self._send(status, json.dumps(payload).encode(), "application/json")

    def _send(self, status, data, content_type):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _log(self, text):
        if not self.quiet:
            print(text, flush=True)

    def log_message(self, *args):     # the line _log prints is enough
        pass


def make_server(host="127.0.0.1", port=11434, models=(), use_tools=True, quiet=False) -> ThreadingHTTPServer:
    """A fake Ollama server, not yet serving: call `serve_forever()` on it (port 0 picks a free one)."""
    handler = type("FakeOllamaHandler", (Handler,), {"models": tuple(models), "use_tools": use_tools,
                                                     "quiet": quiet})
    server = ThreadingHTTPServer((host, port), handler)
    server.daemon_threads = True
    return server


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="A fake Ollama server: made-up answers, no model needed.")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=11434, help="default 11434, Ollama's port")
    p.add_argument("--models", default="", help="comma-separated model names to accept; others get Ollama's "
                                                "'not found' error (default: accept any)")
    p.add_argument("--no-tools", action="store_true", help="never ask to call a tool; just answer")
    args = p.parse_args(argv)
    models = [m.strip() for m in args.models.split(",") if m.strip()]
    try:
        server = make_server(args.host, args.port, models, not args.no_tools)
    except OSError as e:
        print(f"cannot listen on {args.host}:{args.port}: {e}. Is Ollama already running there? "
              f"Stop it, or pass --port and change base_url in ganymede.toml.", file=sys.stderr)
        return 1
    print(f"fake Ollama on http://{args.host}:{server.server_address[1]}/v1 (Ctrl+C to stop)", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
