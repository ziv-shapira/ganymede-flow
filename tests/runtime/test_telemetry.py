"""OpenTelemetry traces (docs/observability.md): spans for runs, agents and tools, sent as OTLP/HTTP JSON to the
collector the standard OTEL_* environment variables name."""
import contextlib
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
from ganymede_flow import telemetry  # noqa: E402
from ganymede_flow.providers import MockProvider  # noqa: E402

SOURCE = """
tool tidy(text: Text) -> Text needs [] = python "textwrap:dedent"
agent hi(x: Text) -> Text tools [tidy] { "Say hi to {x}" }
flow go(x: Text) -> Text { let a = hi(x)  return tidy(a) }
flow wait(x: Text) -> Text { human.approve(x)  return x }
"""
SCRIPT = {"hi": [{"tool_calls": [{"name": "tidy", "input": {"text": "a"}}]}, "hello"]}


@contextlib.contextmanager
def collector():
    got = []

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            got.append({"path": self.path, "headers": {k.lower(): v for k, v in self.headers.items()},
                        "body": json.loads(self.rfile.read(int(self.headers["Content-Length"])))})
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, *a):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}", got
    finally:
        server.shutdown()
        server.server_close()


def spans_of(got) -> list:
    return [s for req in got for rs in req["body"]["resourceSpans"] for ss in rs["scopeSpans"] for s in ss["spans"]]


def attrs(span) -> dict:
    return {a["key"]: next(iter(a["value"].values())) for a in span["attributes"]}


def run(flow, *args, script=SCRIPT, **kw):
    d = Path(tempfile.mkdtemp())
    (d / "main.gmd").write_text(SOURCE, encoding="utf-8")
    with ganymede_flow.load(d, provider=MockProvider(script)) as app:
        r = app.run(flow, *args, **kw)
        telemetry.flush()
        return app, r


def test_nothing_is_sent_without_an_endpoint(monkeypatch):
    for k in ("OTEL_EXPORTER_OTLP_ENDPOINT", "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT"):
        monkeypatch.delenv(k, raising=False)
    assert telemetry.endpoint() is None
    assert run("go", "bob")[1].value() == "hello"


def test_a_run_sends_one_trace_of_run_agent_and_tool_spans(monkeypatch):
    with collector() as (url, got):
        monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", url)
        monkeypatch.setenv("OTEL_EXPORTER_OTLP_HEADERS", "x-api-key=abc%20def,other=1")
        monkeypatch.setenv("OTEL_SERVICE_NAME", "support-bot")
        _, r = run("go", "bob")
    assert r.value() == "hello"
    (req,) = got
    assert req["path"] == "/v1/traces" and req["headers"]["x-api-key"] == "abc def"
    resource = attrs(req["body"]["resourceSpans"][0]["resource"])
    assert resource["service.name"] == "support-bot"
    spans = {s["name"]: s for s in spans_of(got)}
    assert set(spans) == {"run go", "agent hi", "tool tidy"}
    root, agent = spans["run go"], spans["agent hi"]
    tools = [s for s in spans_of(got) if s["name"] == "tool tidy"]
    assert len(tools) == 2                                       # one from the agent, one from the flow
    assert "parentSpanId" not in root and agent["parentSpanId"] == root["spanId"]
    assert sorted(t["parentSpanId"] for t in tools) == sorted([agent["spanId"], root["spanId"]])
    assert len({s["traceId"] for s in spans_of(got)}) == 1 and root["traceId"] == telemetry.trace_id_of(r.run_id)
    assert attrs(root)["ganymede.status"] == "done" and attrs(root)["ganymede.run_id"] == r.run_id
    assert int(attrs(agent)["gen_ai.usage.output_tokens"]) > 0 and attrs(agent)["gen_ai.request.model"]
    assert all(s["status"]["code"] == 1 for s in spans_of(got))
    assert "bob" not in json.dumps(req["body"]) and "hello" not in json.dumps(req["body"])   # no content sent


def test_a_resumed_run_continues_the_same_trace(monkeypatch):
    with collector() as (url, got):
        monkeypatch.setenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", url + "/custom")
        app, r = run("wait", "x")
        assert r.suspended
        d = app.root
    with collector() as (url2, got2):
        monkeypatch.setenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", url2 + "/custom")
        with ganymede_flow.load(d, provider=MockProvider({})) as app2:
            app2.resume(r.run_id, approve=True)
            telemetry.flush()
    (first,), (second,) = [s for s in spans_of(got)], [s for s in spans_of(got2)]
    assert got[0]["path"] == "/custom"
    assert first["name"] == "run wait" and second["name"] == "resume wait"
    assert first["traceId"] == second["traceId"]
    assert attrs(first)["ganymede.status"] == "suspended" and first["status"]["code"] == 1


def test_a_failed_run_is_an_error_span(monkeypatch):
    with collector() as (url, got):
        monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", url)
        _, r = run("go", "bob", script={})
    assert r.status == "error"
    root = next(s for s in spans_of(got) if s["name"] == "run go")
    assert root["status"]["code"] == 2 and "mock script" in root["status"]["message"]
    agent = next(s for s in spans_of(got) if s["name"] == "agent hi")
    assert agent["status"]["code"] == 2


def test_a_collector_that_is_down_only_warns(monkeypatch, capsys):
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://127.0.0.1:9")
    assert run("go", "bob")[1].value() == "hello"
    assert "could not send OpenTelemetry traces" in capsys.readouterr().err


def test_otel_sdk_disabled_turns_it_off():
    assert telemetry.endpoint({"OTEL_EXPORTER_OTLP_ENDPOINT": "http://x", "OTEL_SDK_DISABLED": "true"}) is None
    assert telemetry.endpoint({"OTEL_EXPORTER_OTLP_ENDPOINT": "http://x/"}) == "http://x/v1/traces"
