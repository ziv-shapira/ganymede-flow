"""Streaming a run's events (docs/streaming.md): the Python API, `gmd run --stream`, `gmd serve`'s event streams,
and the providers' streamed replies."""
import contextlib
import http.client
import io
import json
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

pytest.importorskip("lark")

import ganymede_flow  # noqa: E402
from ganymede_flow.providers import (AnthropicProvider, MockProvider, OpenAIProvider, collect_anthropic,  # noqa: E402
                                     collect_openai, sse_events)
from ganymede_flow_cli import cli  # noqa: E402
from ganymede_flow_cli.httpapi import Auth, make_server  # noqa: E402
from tests.cli.test_serve import ROUTINE, Fixture  # noqa: E402

SOURCE = """
tool shout(text: Text) -> Text needs [] = python "textwrap:dedent"
agent hi(x: Text) -> Text { "Say hi to {x}" }
flow go(x: Text) -> Text { let a = hi(x)  return shout(a) }
"""


def project() -> Path:
    d = Path(tempfile.mkdtemp())
    (d / "main.gmd").write_text(SOURCE, encoding="utf-8")
    return d


# ---------- the Python API ----------
def test_stream_yields_the_runs_events_in_order():
    with ganymede_flow.load(project(), provider=MockProvider({"hi": ["hello there friend"]})) as app:
        events = list(app.stream("go", "bob"))
    types = [e["type"] for e in events]
    assert types == ["run", "flow", "agent_start", "text", "text", "text", "agent", "tool", "finished"]
    assert "".join(e["text"] for e in events if e["type"] == "text") == "hello there friend"
    assert len({e["run_id"] for e in events}) == 1
    assert events[-1]["status"] == "done" and events[-1]["result"] == "hello there friend"
    assert events[2]["agent"] == "hi" and events[7]["tool"] == "shout" and events[7]["ok"] is True


def test_on_event_gets_the_same_events_and_run_returns_as_usual():
    seen = []
    with ganymede_flow.load(project(), provider=MockProvider({"hi": ["yo"]})) as app:
        r = app.run("go", "bob", on_event=seen.append)
    assert r.value() == "yo" and seen[-1]["type"] == "finished"


def test_a_usage_error_is_raised_from_the_stream():
    with ganymede_flow.load(project(), provider=MockProvider({"hi": ["yo"]})) as app:
        with pytest.raises(ganymede_flow.GanymedeUsageError):
            list(app.stream("nope", "bob"))


def test_without_listeners_the_provider_is_not_asked_to_stream():
    mock = MockProvider({"hi": ["yo"]})
    with ganymede_flow.load(project(), provider=mock) as app:
        app.run("go", "bob")
    assert "on_text" not in mock.calls[0]["options"]


def test_a_listener_that_raises_is_dropped_and_the_run_goes_on():
    def bad(event):
        raise RuntimeError("boom")
    with ganymede_flow.load(project(), provider=MockProvider({"hi": ["yo"]})) as app:
        assert app.run("go", "bob", on_event=bad).value() == "yo"


def test_a_resumed_run_says_so_and_replays():
    src = 'agent hi(x: Text) -> Text { "Hi {x}" }\nflow go(x: Text) -> Text { let a = hi(x)\n human.approve(a)\n return a }\n'
    d = Path(tempfile.mkdtemp())
    (d / "main.gmd").write_text(src, encoding="utf-8")
    with ganymede_flow.load(d, provider=MockProvider({"hi": ["yo"]})) as app:
        first = list(app.stream("go", "bob"))
        assert first[-1]["status"] == "suspended"
        seen = []
        app.resume(first[0]["run_id"], approve=True, on_event=seen.append)
    assert seen[0]["type"] == "run" and seen[0]["resumed"] is True
    assert any(e["type"] == "replayed" and e["name"] == "hi" for e in seen)
    assert seen[-1]["status"] == "done"


# ---------- gmd run --stream ----------
def test_gmd_run_stream_writes_json_lines_and_no_plain_result():
    d = project()
    (d / "mock.json").write_text(json.dumps({"hi": ["hey you"]}), encoding="utf-8")
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        code = cli.main(["run", str(d / "main.gmd"), "go", "bob", "--mock", str(d / "mock.json"), "--stream",
                         "--journal", str(d / "j.db")])
    assert code == 0
    events = [json.loads(line) for line in out.getvalue().splitlines()]
    assert events[0]["type"] == "run" and events[-1] == {**events[-1], "type": "finished", "result": "hey you"}


# ---------- gmd serve ----------
def read_sse(resp) -> list:
    events, data = [], []
    for raw in resp:
        line = raw.decode("utf-8").rstrip("\r\n")
        if line.startswith("data:"):
            data.append(line[5:].strip())
        elif line == "" and data:
            events.append(json.loads("\n".join(data)))
            data = []
            if events[-1]["type"] == "finished":
                break
    return events


@contextlib.contextmanager
def served(fx):
    server = make_server(fx.service, Auth("tok"), "127.0.0.1", 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield server.server_address[1]
    finally:
        server.shutdown()
        server.server_close()


def test_post_runs_with_stream_answers_with_server_sent_events():
    with Fixture(script=ROUTINE) as fx, served(fx) as port:
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
        c.request("POST", "/runs", json.dumps({"flow": "triage", "args": ["x"], "stream": True}),
                  {"Authorization": "Bearer tok", "Content-Type": "application/json"})
        resp = c.getresponse()
        assert resp.status == 200 and resp.getheader("Content-Type").startswith("text/event-stream")
        events = read_sse(resp)
        assert events[0]["type"] == "run" and events[-1]["type"] == "finished"
        assert any(e["type"] == "text" for e in events)
        assert events[-1]["status"] == fx.service.summary(events[0]["run_id"])["status"]


def test_streaming_a_finished_run_gives_its_finished_event_at_once():
    with Fixture(script=ROUTINE) as fx, served(fx) as port:
        run_id = fx.service.start("triage", ["x"])["run_id"]
        fx.wait()
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
        c.request("GET", f"/runs/{run_id}/stream", headers={"Authorization": "Bearer tok"})
        events = read_sse(c.getresponse())
        assert events == [{"type": "finished", "run_id": run_id, "status": fx.service.summary(run_id)["status"],
                           "result": fx.service.summary(run_id)["result"], "message": ""}]


def test_the_approver_token_cannot_stream():
    with Fixture(script=ROUTINE) as fx:
        server = make_server(fx.service, Auth("tok", "appr"), "127.0.0.1", 0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            run_id = fx.service.start("triage", ["x"])["run_id"]
            fx.wait()
            c = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=20)
            c.request("GET", f"/runs/{run_id}/stream", headers={"Authorization": "Bearer appr"})
            assert c.getresponse().status == 403
        finally:
            server.shutdown()
            server.server_close()


# ---------- providers ----------
ANTHROPIC_STREAM = [
    {"type": "message_start", "message": {"usage": {"input_tokens": 12, "output_tokens": 1}}},
    {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
    {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "Hel"}},
    {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "lo"}},
    {"type": "content_block_stop", "index": 0},
    {"type": "content_block_start", "index": 1,
     "content_block": {"type": "tool_use", "id": "toolu_1", "name": "fs__read", "input": {}}},
    {"type": "content_block_delta", "index": 1, "delta": {"type": "input_json_delta", "partial_json": '{"path": '}},
    {"type": "content_block_delta", "index": 1, "delta": {"type": "input_json_delta", "partial_json": '"a.txt"}'}},
    {"type": "content_block_stop", "index": 1},
    {"type": "message_delta", "delta": {"stop_reason": "tool_use"}, "usage": {"output_tokens": 30}},
    {"type": "message_stop"},
]


def sse_bytes(events, done=False) -> bytes:
    body = "".join(f"event: {e.get('type', 'x')}\ndata: {json.dumps(e)}\n\n" for e in events)
    return (body + ("data: [DONE]\n\n" if done else "")).encode("utf-8")


def test_sse_events_reads_data_lines():
    assert list(sse_events(io.BytesIO(sse_bytes([{"a": 1}, {"b": 2}], done=True)))) == [{"a": 1}, {"b": 2}]


def test_a_streamed_anthropic_reply_is_put_back_together():
    pieces = []
    payload = collect_anthropic(iter(ANTHROPIC_STREAM), pieces.append)
    assert pieces == ["Hel", "lo"]
    assert payload["content"][0] == {"type": "text", "text": "Hello"}
    assert payload["content"][1]["input"] == {"path": "a.txt"} and "_json" not in payload["content"][1]
    assert payload["stop_reason"] == "tool_use" and payload["usage"]["output_tokens"] == 30


def test_a_streamed_openai_reply_is_put_back_together():
    chunks = [{"choices": [{"delta": {"content": "Hi "}}]}, {"choices": [{"delta": {"content": "there"}}]},
              {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "c1", "function": {"name": "f", "arguments": '{"a"'}}]}}]},
              {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"arguments": ": 1}"}}]},
                            "finish_reason": "tool_calls"}]},
              {"choices": [], "usage": {"prompt_tokens": 5, "completion_tokens": 7}}]
    pieces = []
    payload = collect_openai(iter(chunks), pieces.append)
    assert pieces == ["Hi ", "there"]
    msg = payload["choices"][0]["message"]
    assert msg["content"] == "Hi there" and msg["tool_calls"][0]["function"]["arguments"] == '{"a": 1}'
    assert payload["usage"]["completion_tokens"] == 7


@contextlib.contextmanager
def fake_api(body: bytes):
    seen = {}

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            seen["body"] = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}", seen
    finally:
        server.shutdown()
        server.server_close()


def test_anthropic_provider_streams_when_given_on_text():
    with fake_api(sse_bytes(ANTHROPIC_STREAM)) as (url, seen):
        pieces = []
        turn = AnthropicProvider("k", url + "/v1/messages").complete(
            model="m", system="s", messages=[{"role": "user", "content": "q"}], on_text=pieces.append)
    assert seen["body"]["stream"] is True and pieces == ["Hel", "lo"]
    assert turn.text == "Hello" and turn.tool_calls[0].input == {"path": "a.txt"}
    assert turn.usage.input_tokens == 12 and turn.usage.output_tokens == 30 and turn.stop_reason == "tool_use"


def test_openai_provider_streams_when_given_on_text():
    chunks = [{"choices": [{"delta": {"content": "ok"}, "finish_reason": "stop"}]},
              {"choices": [], "usage": {"prompt_tokens": 3, "completion_tokens": 1}}]
    with fake_api(sse_bytes(chunks, done=True)) as (url, seen):
        pieces = []
        turn = OpenAIProvider("k", url).complete(model="m", system="s", messages=[{"role": "user", "content": "q"}],
                                                 on_text=pieces.append)
    assert seen["body"]["stream"] is True and seen["body"]["stream_options"] == {"include_usage": True}
    assert pieces == ["ok"] and turn.text == "ok" and turn.usage.output_tokens == 1
