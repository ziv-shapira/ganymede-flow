"""MCP tools: `= mcp "server:tool"` declarations, [mcp.NAME] servers in ganymede.toml, the stdio and streamable
HTTP transports (against small fake servers), results, errors, the checker's E101/W008 and `gmd doctor`'s probe."""
import json
import os
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import ganymede_flow  # noqa: E402
from ganymede_flow import nodes as N  # noqa: E402
from ganymede_flow.checker import Checker, check  # noqa: E402
from ganymede_flow.errors import HostError  # noqa: E402
from ganymede_flow.mcp import McpHub, compare_schema, tool_result  # noqa: E402
from ganymede_flow.parser import parse  # noqa: E402
from ganymede_flow.project import ManifestError, load_manifest  # noqa: E402
from ganymede_flow.providers import MockProvider  # noqa: E402
from ganymede_flow.typeops import TypeEnv  # noqa: E402

FAKE_SERVER = r'''
import json, os, sys, time
COUNT = 0
S = {"type": "string"}
TOOLS = [
    {"name": "echo", "inputSchema": {"type": "object", "properties": {"text": S}, "required": ["text"]}},
    {"name": "add", "inputSchema": {"type": "object", "properties": {"a": {"type": "integer"}, "b": {"type": "integer"}},
                                    "required": ["a", "b"]}},
    {"name": "words", "inputSchema": {"type": "object", "properties": {"text": S}}},
    {"name": "fail", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "count", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "keys", "inputSchema": {"type": "object", "properties": {"a": S, "b": S}, "required": ["a"]}},
    {"name": "env", "inputSchema": {"type": "object", "properties": {"name": S}, "required": ["name"]}},
    {"name": "pinged", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "sleep", "inputSchema": {"type": "object", "properties": {"s": {"type": "number"}}}},
]


def send(m):
    sys.stdout.write(json.dumps(m) + "\n")
    sys.stdout.flush()


def text(t):
    return {"content": [{"type": "text", "text": t}]}


print("starting", file=sys.stderr, flush=True)
for line in sys.stdin:
    msg = json.loads(line)
    if "id" not in msg or "method" not in msg:
        continue
    m, p, i = msg["method"], msg.get("params") or {}, msg["id"]
    if m == "initialize":
        send({"jsonrpc": "2.0", "id": i, "result": {"protocolVersion": p["protocolVersion"],
              "capabilities": {"tools": {}}, "serverInfo": {"name": "fake", "version": "1"}}})
    elif m == "tools/list":
        send({"jsonrpc": "2.0", "id": i, "result": {"tools": TOOLS}})
    elif m == "tools/call":
        n, a = p["name"], p.get("arguments") or {}
        if n == "echo":
            r = text(a["text"])
        elif n == "add":
            r = {"content": [{"type": "text", "text": str(a["a"] + a["b"])}], "structuredContent": {"sum": a["a"] + a["b"]}}
        elif n == "words":
            r = text(json.dumps(a.get("text", "").split()))
        elif n == "fail":
            r = {"content": [{"type": "text", "text": "no such order"}], "isError": True}
        elif n == "count":
            COUNT += 1
            r = text(str(COUNT))
        elif n == "keys":
            r = text(",".join(sorted(a)))
        elif n == "env":
            r = text(json.dumps(os.environ.get(a["name"])))
        elif n == "pinged":
            send({"jsonrpc": "2.0", "id": "srv-1", "method": "ping"})
            reply = json.loads(sys.stdin.readline())
            r = text("pong" if reply.get("id") == "srv-1" and reply.get("result") == {} else "bad")
        elif n == "sleep":
            time.sleep(a.get("s", 5))
            r = text("done")
        else:
            send({"jsonrpc": "2.0", "id": i, "error": {"code": -32602, "message": f"unknown tool {n}"}})
            continue
        send({"jsonrpc": "2.0", "id": i, "result": r})
    else:
        send({"jsonrpc": "2.0", "id": i, "error": {"code": -32601, "message": "no"}})
'''

SOURCE = '''
type Sum = { sum: Int }
type Level = low | high
tool echo(text: Text) -> Text needs [net] = mcp "fake:echo"
tool add(a: Int, b: Int) -> Sum needs [] = mcp "fake:add"
tool words(text: Text) -> [Text] needs [] = mcp "fake:words"
tool broken() -> Text needs [] = mcp "fake:fail"
tool count() -> Int needs [] = mcp "fake:count"
tool keys(a: Text, b: Text?) -> Text needs [] = mcp "fake:keys"
tool env(name: Text) -> Text? needs [] = mcp "fake:env"
tool pinged() -> Text needs [] = mcp "fake:pinged"
tool sleep(s: Float) -> Text needs [] = mcp "fake:sleep"
tool missing() -> Text needs [] = mcp "fake:nope"
tool level(text: Level) -> Text needs [] = mcp "fake:echo"

agent helper(q: Text) -> Text
  uses [net]
  tools [echo]
  { "Help with {q}" }

flow say(t: Text) -> Text grants [net] { return echo(t) }
flow sum(a: Int, b: Int) -> Int {
  let s = add(a, b)
  return s.sum
}
flow split(t: Text) -> [Text] { return words(t) }
flow caught() -> Text {
  match try broken() {
    ok(t) => return t
    failed(e) => return text.of(e.kind) + ": " + e.message
  }
}
flow twice() -> [Int] {
  let a = count()
  let b = count()
  return [a, b]
}
flow sent(b: Text?) -> Text { return keys("x", b) }
flow getenv(name: Text) -> Text? { return env(name) }
flow ping() -> Text { return pinged() }
flow slow() -> Text {
  match try sleep(5.0) {
    ok(t) => return t
    failed(e) => return text.of(e.kind)
  }
}
flow nope() -> Text { return missing() }
flow loud() -> Text { return level(high) }
flow ask(q: Text) -> Text grants [net] { return helper(q) }
'''


def project(source: str = SOURCE, mcp: str = "", server: str = FAKE_SERVER) -> Path:
    d = Path(tempfile.mkdtemp())
    (d / "fake_mcp.py").write_text(server, encoding="utf-8")
    cmd = json.dumps([sys.executable, "-u", str(d / "fake_mcp.py")])
    (d / "ganymede.toml").write_text(f'[project]\nname = "t"\n\n[mcp.fake]\ncommand = {cmd}\n{mcp}',
                                     encoding="utf-8")
    (d / "main.gmd").write_text(source, encoding="utf-8")
    return d


@pytest.fixture(scope="module")
def app():
    with ganymede_flow.load(project(mcp='env = ["GMD_MCP_VISIBLE"]\ntimeout_seconds = 1\n'), mock={}) as a:
        yield a


# ---------------------------------------------------------------- ganymede.toml
def manifest(text: str):
    d = Path(tempfile.mkdtemp())
    (d / "ganymede.toml").write_text(text, encoding="utf-8")
    return load_manifest(d / "ganymede.toml")


def test_servers_are_declared_in_the_manifest():
    m = manifest('[mcp.gh]\ncommand = ["npx", "-y", "srv"]\nenv = ["GH_TOKEN"]\n'
                 '[mcp.web]\nurl = "https://x.example/mcp"\nheaders = { Authorization = "Bearer ${T}" }\n'
                 'timeout_seconds = 5\n')
    assert m.mcp["gh"].command == ["npx", "-y", "srv"] and m.mcp["gh"].env == ("GH_TOKEN",)
    assert m.mcp["gh"].cwd == m.root
    assert m.mcp["web"].url == "https://x.example/mcp" and m.mcp["web"].timeout == 5.0
    assert m.mcp["web"].headers == {"Authorization": "Bearer ${T}"} and not m.warnings


@pytest.mark.parametrize("bad, why", [
    ('[mcp.a]\ncommand = ["x"]\nurl = "https://x"\n', "exactly one of"),
    ("[mcp.a]\nenv = []\n", "exactly one of"),
    ('[mcp.a]\ncommand = "x"\n', "list of strings"),
    ('[mcp.a]\nurl = "ftp://x"\n', "http"),
    ('[mcp.a]\ncommand = ["x"]\nenv = ["NOT-A-NAME"]\n', "environment variable names"),
    ('[mcp.a]\ncommand = ["x"]\nheaders = { A = "b" }\n', "remote server"),
    ('[mcp.a]\nurl = "https://x"\nenv = ["A"]\n', "local server"),
    ('[mcp.a]\ncommand = ["x"]\ntimeout_seconds = 0\n', "positive"),
    ('[mcp.a]\ncommand = ["x"]\nport = 1\n', "unknown key `port`"),
    ('[mcp."a b"]\ncommand = ["x"]\n', "letters, digits"),
])
def test_bad_server_entries_are_refused(bad, why):
    with pytest.raises(ManifestError, match=why):
        manifest(bad)


# ---------------------------------------------------------------- the checker
def codes(src: str, servers=None) -> list:
    return [d.code for d in check(parse(src), None, servers)]


def test_an_mcp_target_is_server_colon_tool():
    assert codes('tool t() -> Text needs [] = mcp "fake"', {"fake"}) == ["E101"]
    assert codes('tool t() -> Text needs [] = mcp "fa ke:t"', {"fake"}) == ["E101"]
    assert codes('tool t() -> Text needs [] = mcp "fake:t"', {"fake"}) == ["W008"]
    assert "E061" not in codes('tool t() -> Text needs [] = mcp "fake:t"')


def test_an_undeclared_server_is_an_error_when_there_is_a_manifest():
    diags = check(parse('tool t() -> Text needs [] = mcp "fkae:t"'), None, {"fake"})
    assert [d.code for d in diags] == ["E101"] and "did you mean `fake`" in diags[0].help
    assert codes('tool t() -> Text needs [] = mcp "other:t"') == ["W008"]          # no manifest: not checked


def test_w008_is_reported_once_per_server_and_replaces_w006():
    src = ('tool a() -> Text needs [db.write] = mcp "s1:a"\ntool b() -> Text needs [] = mcp "s1:b"\n'
           'tool c() -> Text needs [] = mcp "s2:c"')
    assert codes(src) == ["W008", "W008"]


def test_the_project_checks_servers_against_ganymede_toml():
    d = project('tool t() -> Text needs [] = mcp "other:t"\nflow f() -> Text { return t() }')
    from ganymede_flow.modules import compile_file
    assert [x.code for x in compile_file(d / "main.gmd").diagnostics] == ["E101"]


def test_callers_still_need_the_tools_capabilities():
    src = ('tool t(q: Text) -> Text needs [net] = mcp "s:t"\n'
           'flow f(q: Text) -> Text { return t(q) }')
    assert "E034" in codes(src)


# ---------------------------------------------------------------- running over stdio
def test_text_structured_and_json_results(app):
    assert app.run("say", "hello").value() == "hello"
    assert app.run("sum", 2, 3).value() == 5                    # structuredContent, checked as `Sum`
    assert app.run("split", "a b  c").value() == ["a", "b", "c"]    # text read as JSON for a non-Text type


def test_a_tool_error_is_caught_by_try(app):
    assert app.run("caught").value() == "tool_error: fake:fail: no such order"


def test_one_server_per_run(app):
    assert app.run("twice").value() == [1, 2]                   # the same process for both calls...
    assert app.run("twice").value() == [1, 2]                   # ...and a new one for the next run


def test_an_optional_argument_left_empty_is_not_sent(app):
    assert app.run("sent", None).value() == "a"
    assert app.run("sent", "y").value() == "a,b"


def test_a_variant_argument_is_sent_as_json(app):
    assert app.run("loud").value() == "high"


def test_the_server_sees_only_the_environment_it_is_given(app):
    os.environ["GMD_MCP_VISIBLE"], os.environ["GMD_MCP_HIDDEN"] = "yes", "secret"
    try:
        assert app.run("getenv", "GMD_MCP_VISIBLE").value() == "yes"
        assert app.run("getenv", "GMD_MCP_HIDDEN").value() is None
    finally:
        del os.environ["GMD_MCP_VISIBLE"], os.environ["GMD_MCP_HIDDEN"]


def test_the_client_answers_a_servers_ping(app):
    assert app.run("ping").value() == "pong"


def test_a_call_that_takes_too_long_is_stopped(app):
    assert app.run("slow").value() == "tool_error"
    assert app.run("say", "after").value() == "after"          # the server is started again


def test_a_tool_the_server_does_not_have(app):
    r = app.run("nope")
    assert r.status == "error" and "unknown tool nope" in r.message


def test_an_agent_calls_an_mcp_tool():
    mock = MockProvider({"helper": [{"tool_calls": [{"name": "echo", "input": {"text": "hi"}}]}, "done"]})
    with ganymede_flow.load(project(), provider=mock) as a:
        assert a.run("ask", "x").value() == "done"
    last = [c for c in mock.calls if c["label"] == "helper"][-1]
    results = [b["content"] for m in last["messages"] if isinstance(m["content"], list)
               for b in m["content"] if b.get("type") == "tool_result"]
    assert results == ["hi"]


def test_a_server_that_does_not_start():
    d = project()
    (d / "ganymede.toml").write_text('[project]\nname = "t"\n[mcp.fake]\ncommand = ["no-such-program-gmd"]\n',
                                     encoding="utf-8")
    with ganymede_flow.load(d, mock={}) as a:
        r = a.run("say", "x")
    assert r.status == "error" and "could not start MCP server `fake`" in r.message


# ---------------------------------------------------------------- results and schemas
def test_results_are_read_by_the_declared_type():
    assert tool_result({"content": [{"type": "text", "text": "a"}, {"type": "text", "text": "b"}]}, "s", "t", True) \
        == "a\nb"
    assert tool_result({"content": [], "structuredContent": {"x": 1}}, "s", "t", True) == '{"x": 1}'
    assert tool_result({"content": [{"type": "text", "text": "[1]"}]}, "s", "t", False) == [1]
    with pytest.raises(HostError, match="not JSON"):
        tool_result({"content": [{"type": "text", "text": "hello"}]}, "s", "t", False)
    with pytest.raises(HostError, match="s:t: boom"):
        tool_result({"content": [{"type": "text", "text": "boom"}], "isError": True}, "s", "t", True)


def test_declarations_are_compared_with_the_servers_schema():
    c = Checker(parse('tool t(a: Int, b: Text?, c: Float, d: Text) -> Text needs [] = mcp "s:t"'))
    c.run()
    decl, tenv = c.callables["t"], TypeEnv(c.types)
    listed = {"name": "t", "inputSchema": {"type": "object", "properties": {
        "a": {"type": "number"}, "b": {"type": "string"}, "c": {"type": "integer"}, "e": {"type": "string"}},
        "required": ["b", "e"]}}
    problems = compare_schema(decl, listed, tenv)
    assert "the server requires a parameter `e`, which is not declared" in problems
    assert "parameter `b` may be `none`, which is not sent, but the server requires it" in problems
    assert any("parameter `c` is declared as JSON number" in p for p in problems)
    assert any("has no parameter `d`" in p for p in problems)
    assert not any("`a`" in p for p in problems)                # an Int is a JSON number


def test_doctor_probes_mcp_tools():
    from ganymede_flow.doctor import check_flow_file
    from ganymede_flow.host import settings_for
    d = project()
    m = load_manifest(d / "ganymede.toml")
    checks = check_flow_file(d / "main.gmd", None, d, [d], m, settings_for(m, d))
    by_tool = {c.text.split("`")[1]: c for c in checks if "-> MCP" in c.text}
    assert by_tool["echo"].status == "ok" and by_tool["add"].status == "ok"
    assert by_tool["missing"].status == "fail" and "has no tool `nope`" in by_tool["missing"].text


def test_a_hub_without_the_server():
    hub = McpHub({})
    t = N.ToolDecl("t", [], [N.Variant("Text")], N.CapSpec([]), host_lang="mcp", host_target="gone:t")
    with pytest.raises(HostError, match="not declared in ganymede.toml"):
        hub.call(t, {})


# ---------------------------------------------------------------- streamable HTTP
class _Handler(BaseHTTPRequestHandler):
    seen: list = []

    def log_message(self, *a):
        pass

    def _reply(self, code, body=b"", ctype="application/json", headers=()):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        for k, v in headers:
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_DELETE(self):
        _Handler.seen.append(("DELETE", self.headers.get("Mcp-Session-Id")))
        self._reply(200)

    def do_POST(self):
        msg = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        _Handler.seen.append((msg.get("method"), self.headers.get("Mcp-Session-Id"),
                              self.headers.get("Authorization")))
        if self.headers.get("Authorization") != "Bearer tok-123":
            return self._reply(401, b'{"error": "unauthorized"}')
        if msg.get("method") != "initialize" and self.headers.get("Mcp-Session-Id") != "sess-1":
            return self._reply(400, b"no session")
        if "id" not in msg:
            return self._reply(202)
        i, m, p = msg["id"], msg["method"], msg.get("params") or {}
        if m == "initialize":
            body = {"jsonrpc": "2.0", "id": i, "result": {"protocolVersion": p["protocolVersion"],
                                                          "capabilities": {}, "serverInfo": {"name": "web"}}}
            return self._reply(200, json.dumps(body).encode(), headers=[("Mcp-Session-Id", "sess-1")])
        if m == "tools/call" and p["name"] == "stream":
            note = {"jsonrpc": "2.0", "method": "notifications/progress", "params": {"progress": 1}}
            res = {"jsonrpc": "2.0", "id": i, "result": {"content": [{"type": "text", "text": "streamed"}]}}
            body = f"event: message\ndata: {json.dumps(note)}\n\ndata: {json.dumps(res)}\n\n".encode()
            return self._reply(200, body, "text/event-stream")
        res = {"jsonrpc": "2.0", "id": i, "result": {"content": [{"type": "text", "text": "web " + p["arguments"]["q"]}]}}
        return self._reply(200, json.dumps(res).encode())


@pytest.fixture
def web():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    _Handler.seen = []
    yield f"http://127.0.0.1:{srv.server_address[1]}/mcp"
    srv.shutdown()
    srv.server_close()


WEB_SOURCE = '''
tool search(q: Text) -> Text needs [net] = mcp "web:search"
tool stream(q: Text) -> Text needs [net] = mcp "web:stream"
flow f(q: Text) -> Text grants [net] { return search(q) + " / " + stream(q) }
'''


def test_a_remote_server_over_http(web):
    d = project(WEB_SOURCE)
    (d / "ganymede.toml").write_text(f'[project]\nname = "t"\n[mcp.web]\nurl = "{web}"\n'
                                     'headers = { Authorization = "Bearer ${GMD_MCP_TOKEN}" }\n', encoding="utf-8")
    os.environ["GMD_MCP_TOKEN"] = "tok-123"
    try:
        with ganymede_flow.load(d, mock={}) as a:
            assert a.run("f", "cats").value() == "web cats / streamed"
    finally:
        del os.environ["GMD_MCP_TOKEN"]
    methods = [s[0] for s in _Handler.seen]
    assert methods[:2] == ["initialize", "notifications/initialized"] and ("DELETE", "sess-1") in _Handler.seen
    assert all(s[1] == "sess-1" for s in _Handler.seen[1:])


def test_a_missing_header_variable_is_reported(web):
    d = project(WEB_SOURCE)
    (d / "ganymede.toml").write_text(f'[project]\nname = "t"\n[mcp.web]\nurl = "{web}"\n'
                                     'headers = { Authorization = "Bearer ${GMD_MCP_UNSET}" }\n', encoding="utf-8")
    os.environ.pop("GMD_MCP_UNSET", None)
    with ganymede_flow.load(d, mock={}) as a:
        r = a.run("f", "x")
    assert r.status == "error" and "GMD_MCP_UNSET is not set" in r.message


# ---------------------------------------------------------------- transport edge cases (from a mutation-score run)
from types import SimpleNamespace  # noqa: E402

from ganymede_flow.mcp import HttpClient, McpClient, StdioClient  # noqa: E402


def _cfg(**kw):
    base = dict(name="srv", url="", headers={}, timeout=None, command=None, env=(), cwd=None)
    return SimpleNamespace(**{**base, **kw})


class _Script(BaseHTTPRequestHandler):
    """Answers each POST with whatever `reply(msg)` returns: (code, body, content type)."""
    reply = None
    posted: list = []

    def log_message(self, *a):
        pass

    def do_POST(self):
        msg = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"null")
        _Script.posted.append(msg)
        code, body, ctype = _Script.reply(msg)
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture
def scripted():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Script)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    _Script.posted = []

    def client(reply, max_bytes=1_000_000, timeout=5.0):
        _Script.reply = staticmethod(reply)
        c = HttpClient(_cfg(url=f"http://127.0.0.1:{srv.server_address[1]}/mcp"), timeout, max_bytes)
        c.headers = {}
        return c
    yield client
    srv.shutdown()
    srv.server_close()


def _json(body) -> tuple:
    return 200, json.dumps(body).encode(), "application/json"


def _ok(msg, result=None):
    return {"jsonrpc": "2.0", "id": msg["id"], "result": result or {"ok": True}}


@pytest.mark.parametrize("code, kind", [(401, "startup"), (403, "startup"), (500, "tool"), (404, "tool")])
def test_an_http_error_is_a_startup_error_only_when_access_is_refused(scripted, code, kind):
    c = scripted(lambda m: (code, b"nope", "text/plain"))
    with pytest.raises(HostError, match=f"answered HTTP {code}: nope") as e:
        c.request("tools/list")
    assert e.value.kind == kind


def test_a_server_that_cannot_be_reached_is_a_crash():
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()                                                   # nothing listens there now
    c = HttpClient(_cfg(url=f"http://127.0.0.1:{port}/mcp"), 5.0, 1000)
    c.headers = {}
    with pytest.raises(HostError, match="could not reach") as e:
        c.request("tools/list")
    assert e.value.kind == "crash"


def test_a_server_that_answers_too_slowly_is_a_timeout(scripted):
    import time
    c = scripted(lambda m: (time.sleep(1.5), _json(_ok(m)))[1], timeout=0.3)
    with pytest.raises(HostError) as e:
        c.request("tools/list")
    assert e.value.kind == "timeout"


def test_a_json_answer_of_exactly_the_limit_is_accepted(scripted):
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"pad": ""}}).encode()
    limit = len(body) + 10
    pad = "x" * (limit - len(body))
    c = scripted(lambda m: (200, json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": {"pad": pad}}).encode(),
                            "application/json"), max_bytes=limit)
    assert c.request("tools/list") == {"pad": pad}
    c = scripted(lambda m: (200, json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": {"pad": pad + "x"}})
                            .encode(), "application/json"), max_bytes=limit)
    with pytest.raises(HostError, match=f"more than {limit:,} bytes"):
        c.request("tools/list")


def test_an_answer_that_is_not_json_is_a_protocol_error(scripted):
    c = scripted(lambda m: (200, b"<html>hello</html>", "application/json"))
    with pytest.raises(HostError, match="did not answer with JSON") as e:
        c.request("tools/list")
    assert e.value.kind == "protocol"


def test_our_answer_is_picked_out_of_a_batch(scripted):
    c = scripted(lambda m: _json([{"jsonrpc": "2.0", "id": m["id"] + 100, "result": {"who": "other"}},
                                  "junk", _ok(m, {"who": "us"})]))
    assert c.request("tools/list") == {"who": "us"}


def _sse(*msgs, sep=" ") -> tuple:
    body = "".join(f"data:{sep}{json.dumps(m)}\n\n" for m in msgs).encode()
    return 200, body, "text/event-stream"


def test_an_event_stream_without_our_answer_is_a_protocol_error(scripted):
    c = scripted(lambda m: _sse({"jsonrpc": "2.0", "method": "notifications/progress"}))
    with pytest.raises(HostError, match="sent no answer to `tools/list`") as e:
        c.request("tools/list")
    assert e.value.kind == "protocol"


def test_data_lines_without_a_space_are_read(scripted):
    c = scripted(lambda m: _sse(_ok(m, {"tight": 1}), sep=""))
    assert c.request("tools/list") == {"tight": 1}


def test_an_event_stream_over_the_limit_is_refused(scripted):
    c = scripted(lambda m: _sse({"jsonrpc": "2.0", "method": "notifications/progress",
                                 "params": {"pad": "x" * 500}}, _ok(m)), max_bytes=200)
    with pytest.raises(HostError, match="more than 200 bytes"):
        c.request("tools/list")


def test_a_ping_inside_an_event_stream_is_answered_and_a_note_is_not(scripted):
    def reply(m):
        if "method" not in m:
            return 202, b"", "application/json"                 # our answer to the server's ping
        return _sse({"jsonrpc": "2.0", "method": "notifications/progress"},
                    {"jsonrpc": "2.0", "id": "srv-1", "method": "ping"}, _ok(m))
    c = scripted(reply)
    assert c.request("tools/list") == {"ok": True}
    answers = [m for m in _Script.posted if "method" not in m]
    assert answers == [{"jsonrpc": "2.0", "id": "srv-1", "result": {}}]


class _Pages(McpClient):
    def __init__(self, pages):
        super().__init__(_cfg(), 5.0, 1000)
        self.pages, self.asked = pages, []

    def _send(self, msg, timeout):
        self.asked.append((msg.get("params") or {}).get("cursor"))
        return {"id": msg["id"], "result": self.pages(len(self.asked))}


def test_tools_are_listed_across_pages():
    c = _Pages(lambda n: {"tools": [{"name": f"t{n}"}], "nextCursor": f"c{n}" if n < 3 else None})
    assert [t["name"] for t in c.tools()] == ["t1", "t2", "t3"]
    assert c.asked == [None, "c1", "c2"]


def test_listing_tools_stops_after_100_pages():
    c = _Pages(lambda n: {"tools": [], "nextCursor": "again"})
    assert c.tools() == [] and len(c.asked) == 100


def test_a_request_with_no_answer_is_a_protocol_error():
    class Silent(McpClient):
        def _send(self, msg, timeout):
            return None
    with pytest.raises(HostError, match="sent no answer to `tools/list`") as e:
        Silent(_cfg(), 5.0, 1000).request("tools/list")
    assert e.value.kind == "protocol"


def test_the_stderr_tail_is_the_last_six_lines():
    c = StdioClient(_cfg(command=["x"]), 5.0, 1000)
    assert c.tail() == "(no output)"
    c.err.extend(str(i) for i in range(10))
    assert c.tail() == "4 | 5 | 6 | 7 | 8 | 9"


EXITING_SERVER = r'''
import json, sys
for line in sys.stdin:
    msg = json.loads(line)
    if msg.get("method") == "initialize":
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": {}}) + "\n")
        sys.stdout.flush()
    elif msg.get("method") == "tools/call":
        print("giving up", file=sys.stderr, flush=True)
        sys.exit(3)
'''


def test_a_stdio_server_that_exits_mid_call_is_a_crash():
    d = Path(tempfile.mkdtemp())
    (d / "exits.py").write_text(EXITING_SERVER, encoding="utf-8")
    c = StdioClient(_cfg(command=[sys.executable, "-u", str(d / "exits.py")]), 10.0, 1000)
    c.start()
    try:
        with pytest.raises(HostError, match="exited") as e:
            c.call("anything", {})
        assert e.value.kind == "crash"
    finally:
        c.kill()


def test_a_hub_with_no_servers_says_none_are_declared():
    t = N.ToolDecl("t", [], [N.Variant("Text")], N.CapSpec([]), host_lang="mcp", host_target="gone:t")
    with pytest.raises(HostError, match=r"\(declared: none\)"):
        McpHub({}).call(t, {})
    with pytest.raises(HostError, match=r"\(declared: a, b\)"):
        McpHub({"b": None, "a": None}).call(t, {})
