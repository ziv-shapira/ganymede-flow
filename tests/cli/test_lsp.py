"""`gmd lsp` tests: the message handler with injected parsing, plus one end-to-end run of the real command
over stdio (which also works without Lark: it then reports the missing parser as a diagnostic).
Run:  python -m pytest tests/cli/test_lsp.py     (or)    python tests/cli/test_lsp.py
"""
import io
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from ganymede_flow import nodes as N  # noqa: E402
from ganymede_flow.diagnostics import Diagnostic  # noqa: E402
from ganymede_flow_cli.lsp import Document, Server, encode, read_message, uri_to_path  # noqa: E402
from ganymede_flow.parser import GanymedeSyntaxError, MissingDependency  # noqa: E402

V = N.Variant
SOURCE = """type Plan = { risk: low | high }
agent planner(task: Text) -> Plan
  { "Plan: {task}" }
flow go(task: Text) -> Plan
  within { calls: 5 }
{
  let p = planner(task)
  return p
}
"""


def program(call_name="planner", budget=None):
    """The AST for SOURCE, with real positions (1-based line, col), as the parser would produce."""
    return N.Program([
        N.TypeDecl("Plan", fields={"risk": [V("low"), V("high")]}, pos=N.Pos(1, 6)),
        N.AgentDecl("planner", [N.Param("task", [V("Text")], N.Pos(2, 15))], [V("Plan")], prompt="Plan: {task}",
                    prompt_pos=N.Pos(3, 5), pos=N.Pos(2, 7)),
        N.FlowDecl("go", [N.Param("task", [V("Text")], N.Pos(4, 9))], [V("Plan")],
                   [N.Let("p", False, N.Call(call_name, [N.Ident("task", N.Pos(7, 19))], pos=N.Pos(7, 11)), N.Pos(7, 3)),
                    N.Return(N.Ident("p", N.Pos(8, 10)), N.Pos(8, 3))],
                   budget=budget if budget is not None else {"calls": "5"}, pos=N.Pos(4, 6)),
    ])


def uri(name="main.gmd"):
    return Path(tempfile.gettempdir(), "flow-lsp-test", name).resolve().as_uri()


def server(prog=None, parse=None):
    return Server(parse_fn=parse or (lambda text: prog or program()))


def open_doc(srv, text=SOURCE, u=None, version=1):
    out = srv.handle({"jsonrpc": "2.0", "method": "textDocument/didOpen",
                      "params": {"textDocument": {"uri": u or uri(), "languageId": "ganymede", "version": version,
                                                  "text": text}}})
    assert len(out) == 1 and out[0]["method"] == "textDocument/publishDiagnostics"
    return out[0]["params"]["diagnostics"]


def request(srv, method, line, character, u=None, mid=7):
    out = srv.handle({"jsonrpc": "2.0", "id": mid, "method": method,
                      "params": {"textDocument": {"uri": u or uri()}, "position": {"line": line, "character": character}}})
    assert len(out) == 1 and out[0]["id"] == mid
    return out[0].get("result"), out[0].get("error")


# ====================================================================== wire format
def test_messages_are_framed_with_content_length_in_bytes():
    msg = {"jsonrpc": "2.0", "id": 1, "result": {"text": "naïve ✓ 😀"}}
    raw = encode(msg)
    header, body = raw.split(b"\r\n\r\n", 1)
    assert header == b"Content-Length: " + str(len(body)).encode() and len(body) > len(json.dumps(msg, ensure_ascii=False))
    stream = io.BytesIO(raw + encode({"jsonrpc": "2.0", "method": "exit"}))
    assert read_message(stream) == msg and read_message(stream)["method"] == "exit" and read_message(stream) is None


def test_initialize_advertises_what_the_server_does():
    out = server().handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    caps = out[0]["result"]["capabilities"]
    assert caps["textDocumentSync"]["change"] == 1 and caps["hoverProvider"] and caps["definitionProvider"]
    assert caps["documentSymbolProvider"] and "completionProvider" in caps
    assert out[0]["result"]["serverInfo"]["name"] == "ganymede"


# ====================================================================== diagnostics
def test_a_clean_document_has_no_diagnostics():
    assert open_doc(server()) == []


def test_check_errors_become_diagnostics_with_exact_ranges_and_help():
    diags = open_doc(server(program(call_name="plannr")))
    d = next(x for x in diags if x["code"] == "E001")
    assert d["severity"] == 1 and d["source"] == "ganymede"
    assert d["range"] == {"start": {"line": 6, "character": 10}, "end": {"line": 6, "character": 16}}
    assert "did you mean `planner`?" in d["message"]


def test_syntax_errors_and_a_missing_parser_are_reported_not_raised():
    def bad(text):
        raise GanymedeSyntaxError(Diagnostic("error", "E000", "syntax error: unexpected `}`", N.Pos(3, 4), 1))
    d = open_doc(server(parse=bad))[0]
    assert d["code"] == "E000" and d["range"]["start"] == {"line": 2, "character": 3}

    def no_lark(text):
        raise MissingDependency("the `lark` package is not installed. Run:  pip install lark")
    d = open_doc(server(parse=no_lark))[0]
    assert d["code"] == "E999" and "pip install lark" in d["message"] and d["range"]["start"] == {"line": 0, "character": 0}


def test_budget_warnings_appear_in_the_editor_as_warnings():
    diags = open_doc(server(program(budget={"calls": "1"})))
    b = next(x for x in diags if x["code"] == "B001")
    assert b["severity"] == 2 and "calls 3 > 1" in b["message"] and "note:" in b["message"]


def test_edits_reanalyse_and_closing_clears_diagnostics():
    progs = {"ok": program(), "bad": program(call_name="nope")}
    srv = Server(parse_fn=lambda text: progs["bad" if "nope" in text else "ok"])
    assert open_doc(srv) == []
    out = srv.handle({"jsonrpc": "2.0", "method": "textDocument/didChange",
                      "params": {"textDocument": {"uri": uri(), "version": 2},
                                 "contentChanges": [{"text": SOURCE.replace("planner(task)", "nope(task)")}]}})
    params = out[0]["params"]
    assert params["version"] == 2 and [d["code"] for d in params["diagnostics"]] == ["E001"]
    out = srv.handle({"jsonrpc": "2.0", "method": "textDocument/didClose", "params": {"textDocument": {"uri": uri()}}})
    assert out[0]["params"]["diagnostics"] == [] and uri() not in srv.docs


# ====================================================================== hover, definition, symbols, completion
def test_hover_shows_signatures_variants_and_builtins():
    srv = server()
    open_doc(srv)
    result, _ = request(srv, "textDocument/hover", 6, 12)                          # on `planner` in the flow body
    assert "agent planner(task: Text) -> Plan" in result["contents"]["value"]
    result, _ = request(srv, "textDocument/hover", 0, 27)                          # on `high`
    assert "variant of `Plan`" in result["contents"]["value"] and "type Plan = { risk: low | high }" in result["contents"]["value"]
    result, _ = request(srv, "textDocument/hover", 3, 6)                           # on the flow's own name
    assert "flow go(task: Text) -> Plan" in result["contents"]["value"] and "within { calls: 5 }" in result["contents"]["value"]
    assert request(srv, "textDocument/hover", 7, 2)[0] is None                     # on `return`: nothing to say
    srv.docs[uri()] = Document(uri(), "  await human.approve(x)\n")
    srv.docs[uri()].program = program()
    assert "suspends" in request(srv, "textDocument/hover", 0, 12)[0]["contents"]["value"]


def test_go_to_definition_finds_the_declaration():
    srv = server()
    open_doc(srv)
    loc, _ = request(srv, "textDocument/definition", 6, 13)
    assert loc == {"uri": uri(), "range": {"start": {"line": 1, "character": 6}, "end": {"line": 1, "character": 13}}}
    loc, _ = request(srv, "textDocument/definition", 3, 24)                        # `Plan` in the flow's return type
    assert loc["range"]["start"] == {"line": 0, "character": 5}
    assert request(srv, "textDocument/definition", 6, 6)[0] is None                # a local variable: not a declaration


def test_outline_lists_declarations():
    srv = server()
    open_doc(srv)
    out = srv.handle({"jsonrpc": "2.0", "id": 3, "method": "textDocument/documentSymbol",
                      "params": {"textDocument": {"uri": uri()}}})
    assert [(s["name"], s["detail"], s["kind"]) for s in out[0]["result"]] == [
        ("Plan", "type", 23), ("planner", "agent", 12), ("go", "flow", 12)]


def test_completion_offers_keywords_names_variants_and_builtins():
    srv = server()
    open_doc(srv)
    items, _ = request(srv, "textDocument/completion", 6, 0)
    labels = {i["label"]: i for i in items}
    assert {"agent", "within", "on_exceed", "calls", "human.approve", "planner", "Plan", "go", "low", "high"} <= set(labels)
    assert labels["low"]["detail"] == "variant of Plan" and "agent planner" in labels["planner"]["detail"]


def test_requests_for_unopened_documents_return_null():
    assert request(server(), "textDocument/hover", 0, 0, u=uri("never-opened.gmd"))[0] is None


# ====================================================================== positions
def test_positions_count_utf16_code_units_like_editors_do():
    doc = Document(uri(), 'let s = "😀" plannr\n')
    r = doc.range(1, 13, 6)                                  # `plannr` starts at character index 12 (1-based col 13)
    assert r["start"]["character"] == 13 and r["end"]["character"] == 19      # the emoji is 2 UTF-16 units
    assert doc.word_at(0, 15) == "plannr" and doc.word_at(0, 9) is None


def test_file_uris_map_to_paths_on_any_platform():
    assert uri_to_path("file:///C:/work/a%20b.gmd") == Path("C:/work/a b.gmd")
    assert uri_to_path("file:///home/me/x.gmd") == Path("/home/me/x.gmd")
    assert uri_to_path("untitled:Untitled-1") is None


# ====================================================================== protocol behaviour
def test_unknown_requests_get_an_error_and_unknown_notifications_are_ignored():
    srv = server()
    out = srv.handle({"jsonrpc": "2.0", "id": 9, "method": "textDocument/formatting", "params": {}})
    assert out[0]["error"]["code"] == -32601
    assert srv.handle({"jsonrpc": "2.0", "method": "$/someNotification", "params": {}}) == []


def test_a_failing_handler_answers_with_an_error_and_the_server_keeps_going():
    srv = server()
    open_doc(srv)

    def boom(doc, pos):
        raise RuntimeError("bad day")
    srv.hover = boom
    stream = io.BytesIO(
        encode({"jsonrpc": "2.0", "id": 1, "method": "textDocument/hover",
                "params": {"textDocument": {"uri": uri()}, "position": {"line": 0, "character": 0}}})
        + encode({"jsonrpc": "2.0", "id": 2, "method": "shutdown"})
        + encode({"jsonrpc": "2.0", "method": "exit"}))
    out = io.BytesIO()
    assert srv.serve(stream, out) == 0
    out.seek(0)
    first, second = read_message(out), read_message(out)
    assert first["id"] == 1 and first["error"]["code"] == -32603 and "bad day" in first["error"]["message"]
    assert second == {"jsonrpc": "2.0", "id": 2, "result": None}


def test_exit_without_shutdown_is_an_error_exit_code():
    srv = server()
    srv.handle({"jsonrpc": "2.0", "method": "exit"})
    assert srv.exit_code == 1


# ====================================================================== the real command, over stdio
def test_the_flow_lsp_command_speaks_lsp_over_stdio():
    text = SOURCE.replace("planner(task)", "plannr(task)")                       # one deliberate error
    msgs = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"processId": None, "capabilities": {}}},
        {"jsonrpc": "2.0", "method": "initialized", "params": {}},
        {"jsonrpc": "2.0", "method": "textDocument/didOpen",
         "params": {"textDocument": {"uri": uri(), "languageId": "ganymede", "version": 1, "text": text}}},
        {"jsonrpc": "2.0", "id": 2, "method": "shutdown"},
        {"jsonrpc": "2.0", "method": "exit"},
    ]
    proc = subprocess.run([sys.executable, "-m", "ganymede_flow_cli", "lsp"], input=b"".join(encode(m) for m in msgs),
                          capture_output=True, cwd=ROOT, timeout=60,
                          # works from a checkout too: the CLI package lives in cli/
                          env={**os.environ, "PYTHONPATH": os.pathsep.join(
                              [str(ROOT), os.path.join(str(ROOT), "cli"), os.environ.get("PYTHONPATH", "")])})
    assert proc.returncode == 0, proc.stderr.decode(errors="replace")
    stream = io.BytesIO(proc.stdout)
    replies = []
    while (m := read_message(stream)) is not None:
        replies.append(m)
    assert replies[0]["id"] == 1 and replies[0]["result"]["serverInfo"]["name"] == "ganymede"
    diags = replies[1]["params"]["diagnostics"]
    codes = [d["code"] for d in diags]
    try:
        import lark  # noqa: F401
        assert "E001" in codes and any("did you mean `planner`" in d["message"] for d in diags)   # real parser
    except ImportError:
        assert codes == ["E999"] and "pip install lark" in diags[0]["message"]                    # no parser here
    assert replies[2] == {"jsonrpc": "2.0", "id": 2, "result": None}


if __name__ == "__main__":
    failed = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print("ok  ", name)
            except BaseException as ex:  # noqa: BLE001
                failed += 1
                print("FAIL", name, "->", repr(ex)[:300])
    sys.exit(1 if failed else 0)
