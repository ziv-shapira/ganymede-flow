"""The Python API (`import ganymede_flow`). Parsing is patched with a prebuilt AST except in the last test, which uses
the real parser when Lark is installed.
Run:  python -m pytest tests/runtime/test_api.py     (or)    python tests/runtime/test_api.py
"""
import contextlib
import io
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

import ganymede_flow  # noqa: E402
from ganymede_flow import api, scaffold  # noqa: E402
from ganymede_flow import nodes as N  # noqa: E402
from ganymede_flow.diagnostics import Diagnostic  # noqa: E402
from ganymede_flow.parser import GanymedeSyntaxError  # noqa: E402
from tests.lang.test_checker import P, T  # noqa: E402
from tests.runtime.test_project import call_main, raises, template_program  # noqa: E402

ROUTINE = {"classify": [{"category": "bug", "urgency": "routine", "summary": "x"}], "draft_reply": ["Hello there"]}


@contextlib.contextmanager
def project(program=None, files=None):
    """A scaffolded project in a temp folder, with parsing patched to return `program`."""
    original = api.parse
    api.parse = (lambda source: program) if program is not None else (lambda source: template_program())
    with tempfile.TemporaryDirectory() as d:
        root = Path(d) / "app"
        scaffold.create_project(root)
        for rel, text in (files or {}).items():
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text(text, encoding="utf-8")
        try:
            yield root
        finally:
            api.parse = original


@contextlib.contextmanager
def no_api_key():
    saved = os.environ.pop("ANTHROPIC_API_KEY", None)
    try:
        yield
    finally:
        if saved is not None:
            os.environ["ANTHROPIC_API_KEY"] = saved


# ====================================================================== the package surface
def test_the_api_is_available_from_the_package_and_loaded_lazily():
    assert ganymede_flow.load is api.load and ganymede_flow.run is api.run and ganymede_flow.RunResult is api.RunResult
    raises(AttributeError, lambda: ganymede_flow.nope)
    assert set(ganymede_flow.__all__) >= {"load", "run", "Project", "RunResult", "GanymedeCheckError", "RunFailed"}


# ====================================================================== running, pausing, resuming
def test_a_run_pauses_for_a_person_and_resumes_with_an_answer():
    with project() as root, ganymede_flow.load(root, mock=scaffold.MOCK) as app:
        r = app.run("triage", "I was charged twice!")
        assert r.suspended and not r.done and r.awaiting["step"] == "1"
        assert r.awaiting["asking"] == {"category": "billing", "urgency": "urgent",
                                        "summary": "Customer says they were charged twice this month."}
        raises(api.RunFailed, r.value)
        done = app.resume(r.run_id, approve=True)
        assert done.done and done.result.startswith("Hi there") and done.replayed == 1 and done.value() == done.result
        assert app.get(r.run_id).status == "done"
        decision = json.loads(app.journal.get_step(r.run_id, "1")["output"])
        assert decision == {"approved": True, "source": "api:python"}               # who decided is on record
        assert (root / ".ganymede" / "journal.db").exists()                             # the project's own journal


def test_get_says_what_a_suspended_run_waits_for():
    with project() as root, ganymede_flow.load(root, mock=scaffold.MOCK, journal=":memory:") as app:
        r = app.run("triage", "x")
        waiting = app.get(r.run_id)
        assert waiting.suspended and waiting.awaiting == r.awaiting and waiting.awaiting["step"] == "1"
        app.resume(r.run_id, approve=True)
        assert app.get(r.run_id).awaiting is None                         # nothing to wait for once it is done


def test_rejecting_ends_the_run():
    with project() as root, ganymede_flow.load(root, mock=scaffold.MOCK, journal=":memory:") as app:
        r = app.resume(app.run("triage", "x").run_id, approve=False, by="ops-team")
        assert r.status == "failed" and r.message == "human declined" and r.result is None
        assert json.loads(app.journal.get_step(r.run_id, "1")["output"])["source"] == "api:ops-team"


def test_auto_approve_runs_straight_through_and_results_are_plain_python_data():
    program = template_program()
    program.decls[-1].ret = [N.Variant("Ticket")]                         # return the record itself
    program.decls[-1].body[-1] = N.Return(N.Ident("ticket"))
    with project(program) as root, ganymede_flow.load(root, mock=scaffold.MOCK, journal=":memory:") as app:
        r = app.run("triage", "x", auto_approve=True)
        assert r.done and r.result == {"category": "billing", "urgency": "urgent",
                                       "summary": "Customer says they were charged twice this month."}
        assert type(r.result["urgency"]) is str                           # enum values come back as plain strings


def test_the_one_call_helper_returns_the_value_or_raises():
    with project() as root:
        assert ganymede_flow.run(root, "triage", "x", mock=ROUTINE, journal=":memory:") == "Hello there"
        e = raises(api.RunFailed, lambda: ganymede_flow.run(root, "triage", "x", mock=scaffold.MOCK, journal=":memory:"))
        assert e.result.suspended and "suspended" in str(e)
        assert ganymede_flow.run(root, "triage", "x", mock=scaffold.MOCK, journal=":memory:", auto_approve=True).startswith("Hi")


def test_arguments_by_position_or_name_and_their_errors():
    program = N.Program([N.FlowDecl("pair", [P("a", "Text"), P("b", "Text")], T("Text"), [N.Return(N.Ident("b"))])])
    with project(program) as root, ganymede_flow.load(root, mock={}, journal=":memory:") as app:
        assert app.run("pair", "1", "2").result == "2" and app.run("pair", b="y", a="x").result == "y"
        for call in (lambda: app.run("pair", "only one"), lambda: app.run("pair", "1", b="2"),
                     lambda: app.run("pair", a="1", c="3"), lambda: app.run("pair", "1", 2)):
            raises(api.GanymedeUsageError, call)


def test_mock_scripts_and_custom_providers():
    with project() as root:
        (root / "routine.json").write_text(json.dumps(ROUTINE), encoding="utf-8")
        with ganymede_flow.load(root, mock=root / "routine.json", journal=":memory:") as app:
            assert app.run("triage", "x").result == "Hello there"
        from ganymede_flow.providers import MockProvider
        custom = MockProvider(ROUTINE)                                    # any object with complete(...)
        with ganymede_flow.load(root, provider=custom, journal=":memory:") as app:
            assert app.run("triage", "x").result == "Hello there" and len(custom.calls) == 2


def test_tracing_is_off_unless_asked_for():
    with project() as root:
        quiet = io.StringIO()
        with contextlib.redirect_stderr(quiet), ganymede_flow.load(root, mock=ROUTINE, journal=":memory:") as app:
            app.run("triage", "x")
        assert quiet.getvalue() == ""
        stream = io.StringIO()
        with ganymede_flow.load(root, mock=ROUTINE, journal=":memory:", trace=stream) as app:
            app.run("triage", "x")
        assert "classify" in stream.getvalue() and "draft_reply" in stream.getvalue()


# ====================================================================== problems are reported clearly
def test_unknown_flows_get_a_suggestion():
    with project() as root, ganymede_flow.load(root, mock=ROUTINE, journal=":memory:") as app:
        assert app.flows() == ["triage"]
        e = raises(api.GanymedeUsageError, lambda: app.run("triag", "x"))
        assert "did you mean `triage`" in str(e)


def test_a_flow_with_check_errors_raises_with_every_diagnostic_rendered():
    program = template_program()
    program.decls[-1].body[0] = N.Let("ticket", False, N.Call("clasify", [N.Ident("message")]))
    with project(program) as root, ganymede_flow.load(root, mock=ROUTINE, journal=":memory:") as app:
        e = raises(api.GanymedeCheckError, lambda: app.run("triage", "x"))
        assert "error[E001]" in str(e) and "did you mean `classify`?" in str(e) and e.diagnostics
        assert app.flows() == [] and any(d.code == "E001" for ds in app.check().values() for d in ds)


def test_a_file_that_does_not_parse_is_reported_by_check_and_on_run():
    def broken(source):
        raise GanymedeSyntaxError(Diagnostic("error", "E000", "syntax error: unexpected `}`", N.Pos(2, 1)))
    with project() as root:
        original, api.parse = api.parse, broken
        try:
            with ganymede_flow.load(root / "src" / "main.gmd", mock=ROUTINE, journal=":memory:") as app:
                assert [d.code for ds in app.check().values() for d in ds] == ["E000"]
                assert "E000" in str(raises(api.GanymedeCheckError, lambda: app.run("triage", "x")))
        finally:
            api.parse = original


def test_a_flow_defined_in_two_files_needs_file():
    with project(files={"src/other.gmd": "flow triage ..."}) as root, \
            ganymede_flow.load(root, mock=ROUTINE, journal=":memory:") as app:      # parsing is patched: same flows
        e = raises(api.GanymedeUsageError, lambda: app.run("triage", "x"))
        assert "more than one file" in str(e) and "main.gmd" in str(e) and "other.gmd" in str(e)
        assert app.run("triage", "x", file="src/other.gmd").result == "Hello there"


def test_no_model_access_and_missing_prices_are_usage_errors():
    with project() as root, no_api_key(), ganymede_flow.load(root, journal=":memory:") as app:
        assert "ANTHROPIC_API_KEY" in str(raises(api.GanymedeUsageError, lambda: app.run("triage", "x")))
    program = template_program()
    program.decls[-1].budget = {"cost": "$1.00"}
    unpriced = {"ganymede.toml": '[project]\nname = "app"\nlanguage = "1"\n'}
    with project(program, unpriced) as root, ganymede_flow.load(root, mock=ROUTINE, journal=":memory:") as app:
        assert "claude-sonnet-5-5" in str(raises(api.GanymedeUsageError, lambda: app.run("triage", "x")))
    raises(FileNotFoundError, lambda: ganymede_flow.load("definitely/not/here"))


def test_unknown_runs_are_usage_errors():
    with project() as root, ganymede_flow.load(root, mock=ROUTINE, journal=":memory:") as app:
        raises(api.GanymedeUsageError, lambda: app.resume("run_00000000", approve=True))
        raises(api.GanymedeUsageError, lambda: app.get("run_00000000"))


# ====================================================================== shared with the rest of the tool
def test_estimates_match_the_cli():
    with project() as root, ganymede_flow.load(root, mock=ROUTINE, journal=":memory:") as app:
        e = app.estimate("triage")
        assert e["calls"] == 4 and e["cost_usd"] == 0.23456 and e["seconds"] == 120.0


def test_runs_from_python_show_up_in_the_cli():
    with project() as root:
        with ganymede_flow.load(root, mock=scaffold.MOCK) as app:
            run_id = app.run("triage", "x").run_id
            assert app.runs()[0]["run_id"] == run_id
        code, out, _ = call_main("runs", "--journal", str(root / ".ganymede" / "journal.db"))
        assert code == 0 and run_id in out and "suspended" in out


def test_with_the_real_parser_when_lark_is_installed():
    try:
        import lark  # noqa: F401
    except ImportError:
        return                                                       # covered on machines that have Lark
    with tempfile.TemporaryDirectory() as d:
        root = Path(d) / "app"
        scaffold.create_project(root)
        with ganymede_flow.load(root, journal=":memory:") as app:         # the real parser, the real template
            assert app.flows() == ["triage"] and all(ds == [] for ds in app.check().values())
        reply = ganymede_flow.run(root, "triage", "I was charged twice!", mock=root / "mock.json", journal=":memory:",
                             auto_approve=True)
        assert reply.startswith("Hi there")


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
