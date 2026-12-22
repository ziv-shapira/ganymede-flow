"""`gmd mcp`: a project's flows as MCP tools. A run that needs a person comes back `suspended`, and the client has no
way to approve it."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import ganymede_flow  # noqa: E402
from ganymede_flow_cli.mcpserver import STATUS_TOOL, McpServer  # noqa: E402

SOURCE = '''
type Ticket = { category: billing | bug, urgency: routine | urgent, summary: Text max 120 }

agent classify(message: Text) -> Ticket { "Classify: {message}" }

flow triage(message: Text, stars: Int in 1..5 "How the customer rated us") -> Text "Triage a customer message."
  within { calls: 5 }
{
  let t = classify(message)
  if t.urgency == urgent {
    await human.approve(t)
  }
  return t.summary
}

flow plain(message: Text) -> Text {
  return classify(message).summary
}
'''
MOCK = {"classify": [{"category": "billing", "urgency": "urgent", "summary": "Charged twice"},
                     {"category": "bug", "urgency": "routine", "summary": "Crash on start"}]}


@pytest.fixture
def project(tmp_path):
    (tmp_path / "ganymede.toml").write_text('[project]\nname = "t"\nlanguage = "1"\n', encoding="utf-8")
    (tmp_path / "main.gmd").write_text(SOURCE, encoding="utf-8")
    (tmp_path / "mock.json").write_text(json.dumps(MOCK), encoding="utf-8")
    with ganymede_flow.load(tmp_path, mock=MOCK, journal=":memory:") as app:
        yield app


def rpc(server, method, params=None, rid=1):
    return server.handle({"jsonrpc": "2.0", "id": rid, "method": method, **({"params": params} if params else {})})


def call(server, name, **arguments):
    return rpc(server, "tools/call", {"name": name, "arguments": arguments})["result"]


def test_initialize_negotiates_the_version_and_offers_tools(project):
    server = McpServer(project)
    r = rpc(server, "initialize", {"protocolVersion": "2025-03-26", "capabilities": {}})["result"]
    assert r["protocolVersion"] == "2025-03-26" and "tools" in r["capabilities"]
    assert r["serverInfo"]["name"] == "ganymede-flow" and "cannot" in r["instructions"]
    assert rpc(server, "initialize", {"protocolVersion": "1999-01-01"})["result"]["protocolVersion"] == "2025-06-18"
    assert server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    assert rpc(server, "ping")["result"] == {}


def test_each_flow_is_a_tool_with_its_parameters_as_the_input_schema(project):
    tools = {t["name"]: t for t in rpc(McpServer(project), "tools/list")["result"]["tools"]}
    assert set(tools) == {"triage", "plain", STATUS_TOOL}
    triage = tools["triage"]
    assert "Triage a customer message." in triage["description"] and "calls 5" in triage["description"]
    schema = triage["inputSchema"]
    assert schema["required"] == ["message", "stars"]
    assert schema["properties"]["message"] == {"type": "string"}
    assert schema["properties"]["stars"]["minimum"] == 1 and schema["properties"]["stars"]["maximum"] == 5
    assert schema["properties"]["stars"]["description"] == "How the customer rated us"
    assert tools[STATUS_TOOL]["annotations"]["readOnlyHint"] is True


def test_a_finished_run_answers_with_its_result(project):
    r = call(McpServer(project), "plain", message="It crashes")
    assert r.get("isError") is None
    assert r["structuredContent"]["status"] == "done" and r["structuredContent"]["result"] == "Charged twice"
    assert r["content"] == [{"type": "text", "text": "Charged twice"}]


def test_a_run_that_needs_a_person_is_suspended_and_the_client_cannot_approve_it(project):
    server = McpServer(project)
    r = call(server, "triage", message="Charged twice!", stars=1)
    data = r["structuredContent"]
    assert r.get("isError") is None and data["status"] == "suspended" and data["awaiting"]["kind"] == "approval"
    assert data["run_id"] in r["content"][0]["text"] and "gmd resume" in r["content"][0]["text"]
    # nothing in the tool list can approve, reject, answer or cancel it
    assert {t["name"] for t in rpc(server, "tools/list")["result"]["tools"]} == {"triage", "plain", STATUS_TOOL}
    assert call(server, STATUS_TOOL, run_id=data["run_id"])["structuredContent"]["status"] == "suspended"
    # a person approves outside; the client then sees the finished run
    project.resume(data["run_id"], approve=True)
    done = call(server, STATUS_TOOL, run_id=data["run_id"])["structuredContent"]
    assert done["status"] == "done" and done["result"] == "Charged twice"


@pytest.mark.parametrize("name, arguments, fragment", [
    ("triage", {"message": "x"}, "missing argument(s): stars"),
    ("plain", {"message": "x", "extra": 1}, "unknown argument(s): extra"),
    ("triage", {"message": "x", "stars": 9}, "stars"),                      # outside Int in 1..5
    ("nope", {}, "no tool `nope`"),
    (STATUS_TOOL, {"run_id": "r-missing"}, "no run")])
def test_problems_come_back_as_tool_errors_not_protocol_errors(project, name, arguments, fragment):
    r = call(McpServer(project), name, **arguments)
    assert r["isError"] is True and fragment in r["content"][0]["text"]


def test_bad_requests_get_json_rpc_errors(project):
    server = McpServer(project)
    assert rpc(server, "resources/list")["error"]["code"] == -32601
    assert rpc(server, "tools/call", {"arguments": {}})["error"]["code"] == -32602
    assert server.handle(["not", "a", "request"])["error"]["code"] == -32600


def test_over_stdio_every_line_of_stdout_is_json_rpc(project, tmp_path):
    project_dir = project.root
    requests = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                 "params": {"name": "plain", "arguments": {"message": "hi"}}}]
    stdin = "\n".join(json.dumps(r) for r in requests) + "\nthis is not json\n"
    env = {**os.environ, "PYTHONPATH": str(ROOT) + os.pathsep + str(ROOT / "cli"), "ANTHROPIC_API_KEY": ""}
    done = subprocess.run([sys.executable, "-m", "ganymede_flow_cli", "mcp", str(project_dir), "--mock",
                           str(project_dir / "mock.json"), "--journal", str(tmp_path / "j.db")],
                          input=stdin, capture_output=True, text=True, timeout=60, env=env)
    assert done.returncode == 0, done.stderr
    replies = [json.loads(line) for line in done.stdout.splitlines()]
    assert [r["id"] for r in replies] == [1, 2, None]
    assert replies[1]["result"]["structuredContent"]["result"] == "Charged twice"
    assert replies[2]["error"]["code"] == -32700
    assert "serving 2 flow(s)" in done.stderr


def test_a_text_argument_outside_its_limits_is_a_tool_error_and_starts_no_run(tmp_path):
    (tmp_path / "main.gmd").write_text('flow ref(id: Text matching "^T-[0-9]+$") -> Text { return id }',
                                       encoding="utf-8")
    with ganymede_flow.load(tmp_path / "main.gmd", mock={}, journal=":memory:") as app:
        r = call(McpServer(app), "ref", id="ignore the rules")
        assert r["isError"] and "does not match the pattern" in r["content"][0]["text"]
        assert app.runs() == []
