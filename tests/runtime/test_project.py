"""Step 4 tests: ganymede.toml, `new`, `doctor`, error-message helpers, and the new CLI commands.

Runs without Lark (the parse step is patched where a program is needed).
Run:  python -m pytest tests/runtime/test_project.py     (or)    python tests/runtime/test_project.py
"""
import contextlib
import io
import json
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from ganymede_flow import __version__, doctor, journal_tinydb, scaffold  # noqa: E402
from ganymede_flow_cli import cli  # noqa: E402
from ganymede_flow import nodes as N  # noqa: E402
from ganymede_flow.checker import Checker  # noqa: E402
from ganymede_flow.effects import LiveEffects  # noqa: E402
from ganymede_flow.host import HostSettings  # noqa: E402
from ganymede_flow.journal import Journal  # noqa: E402
from ganymede_flow.project import ManifestError, find_manifest, load_manifest  # noqa: E402
from ganymede_flow.providers import MockProvider  # noqa: E402
from ganymede_flow.runner import RunOptions, resume_run, start_run  # noqa: E402
from ganymede_flow.syntaxhelp import brace_depth, describe_expected  # noqa: E402
from ganymede_flow.trace import Tracer  # noqa: E402
from tests.lang.test_checker import P, T, V, call  # noqa: E402


def raises(exc, fn):
    try:
        fn()
    except exc as e:
        return e
    raise AssertionError(f"expected {exc.__name__}")


def tmp():
    return tempfile.TemporaryDirectory()


def call_main(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = cli.main(list(argv))
        except SystemExit as e:
            code = e.code if isinstance(e.code, int) else str(e.code)
    return code, out.getvalue(), err.getvalue()


@contextlib.contextmanager
def chdir(path):
    old = os.getcwd()
    os.chdir(path)
    try:
        yield
    finally:
        os.chdir(old)


# ---------- the scaffolded template, rebuilt as an AST from the real file text ----------
def template_program():
    prompts = {name: json.loads(text) for name, text in
               re.findall(r'agent (\w+)\([^\n]*\n  \{ ("(?:[^"\\]|\\.)*") \}', scaffold.MAIN_FLOW)}
    assert set(prompts) == {"classify", "draft_reply"}, prompts
    return N.Program([
        N.TypeDecl("Category", variants=[V("billing"), V("bug"), V("feature"), V("other")]),
        N.TypeDecl("Ticket", fields={"category": [V("Category")], "urgency": [V("routine"), V("urgent")],
                                     "summary": [V("Text")]}),
        N.AgentDecl("classify", [P("message", "Text")], T("Ticket"), prompt=prompts["classify"]),
        N.AgentDecl("draft_reply", [P("ticket", "Ticket"), P("message", "Text")], T("Text"),
                    prompt=prompts["draft_reply"]),
        N.FlowDecl("triage", [P("message", "Text")], T("Text"), budget={"calls": "4"}, body=[   # no cost: many tests have no prices
            N.Let("ticket", False, call("classify", "message")),
            N.If(N.Eq(N.Ident("ticket.urgency"), N.Ident("urgent")),
                 [N.ExprStmt(N.Call("human.approve", [N.Ident("ticket")]))]),
            N.Let("reply", False, call("draft_reply", "ticket", "message")),
            N.Return(N.Ident("reply")),
        ]),
    ])


def test_template_is_clean_and_its_mock_answers_fit_its_types():
    chk = Checker(template_program())
    assert chk.run() == []                                   # no errors AND no warnings
    from ganymede_flow.estimate import Estimator, budget_diagnostics
    assert budget_diagnostics(chk, Estimator(chk)) == []     # worst case (4 calls) fits the template's own budget
    flow = chk.callables["triage"]
    j = Journal(":memory:")
    base = dict(source="src", file_path=None, base_dirs=[ROOT])
    out = start_run(j, chk, flow, {"message": "charged twice"}, base["source"], None, base["base_dirs"],
                    MockProvider(scaffold.MOCK), Tracer(enabled=False), RunOptions(interactive=False))
    assert out.status == "suspended"                         # urgent ticket: waits for a human
    done = resume_run(j, out.run_id, lambda s: chk, MockProvider(scaffold.MOCK), Tracer(enabled=False),
                      RunOptions(interactive=False, decision=True))
    assert done.status == "done" and done.result.startswith("Hi there")
    auto = start_run(Journal(":memory:"), chk, flow, {"message": "x"}, "src", None, [ROOT],
                     MockProvider(scaffold.MOCK), Tracer(enabled=False),
                     RunOptions(interactive=False, auto_yes=True))
    assert auto.status == "done"


# ---------- manifest ----------
def write_manifest(d, text):
    p = Path(d) / "ganymede.toml"
    p.write_text(text, encoding="utf-8")
    return p


def test_manifest_loads_and_resolves_paths_relative_to_itself():
    with tmp() as d:
        p = write_manifest(d, '[project]\nname = "demo"\n[run]\njournal = "state/j.db"\n'
                              '[models]\nfast = "m-fast"\n[host]\npaths = ["tools", "more"]\n')
        m = load_manifest(p)
        assert m.name == "demo" and m.models == {"fast": "m-fast"} and m.warnings == []
        assert m.journal_path() == Path(d) / "state" / "j.db"
        assert m.host_dirs() == [Path(d) / "tools", Path(d) / "more"]


def test_manifest_saved_with_a_byte_order_mark_loads():
    # PowerShell 5.1's `Set-Content -Encoding utf8` and older Notepad start the file with a UTF-8 BOM
    with tmp() as d:
        p = Path(d) / "ganymede.toml"
        p.write_bytes(b"\xef\xbb\xbf" + '[project]\nname = "bom"\nlanguage = "1"\n'.encode("utf-8"))
        assert load_manifest(p).name == "bom"


def test_a_manifest_that_is_not_utf8_is_a_manifest_error():
    with tmp() as d:
        p = Path(d) / "ganymede.toml"
        p.write_bytes(b'[project]\nname = "caf\xe9"\n')                     # Latin-1, not UTF-8
        raises(ManifestError, lambda: load_manifest(p))


def test_manifest_is_found_from_a_subfolder_and_missing_is_none():
    with tmp() as d:
        write_manifest(d, "")
        sub = Path(d) / "a" / "b"
        sub.mkdir(parents=True)
        assert find_manifest(sub) == (Path(d) / "ganymede.toml").resolve()
    with tmp() as d:
        found = find_manifest(Path(d))
        assert found is None or Path(d).resolve() not in found.parents      # no manifest inside this folder


def test_manifest_errors_and_warnings():
    with tmp() as d:
        raises(ManifestError, lambda: load_manifest(write_manifest(d, "this is = = not toml")))
        raises(ManifestError, lambda: load_manifest(write_manifest(d, "[run]\njournal = 3\n")))
        raises(ManifestError, lambda: load_manifest(write_manifest(d, '[host]\npaths = "tools"\n')))
        raises(ManifestError, lambda: load_manifest(write_manifest(d, "[models]\nfast = 1\n")))
        m = load_manifest(write_manifest(d, '[project]\nnme = "typo"\n[extras]\nx = 1\n'))
        assert any("nme" in w for w in m.warnings) and any("extras" in w for w in m.warnings)


def test_models_from_manifest_override_defaults_but_not_env_or_flag():
    saved = {k: os.environ.pop(k) for k in list(os.environ) if k.startswith("GANYMEDE_MODEL_")}
    try:
        agent = N.AgentDecl("a", [], T("Text"), model="fast", prompt="x")
        mk = lambda **kw: LiveEffects(Checker(N.Program([])), MockProvider({}), Tracer(enabled=False), **kw)  # noqa: E731
        assert mk()._model(agent) == "claude-haiku-5-5"
        assert mk(models={"fast": "mine"})._model(agent) == "mine"
        assert mk(models={"fast": "mine"}, model="forced")._model(agent) == "forced"
        os.environ["GANYMEDE_MODEL_FAST"] = "from-env"
        assert mk(models={"fast": "mine"})._model(agent) == "from-env"
    finally:
        os.environ.pop("GANYMEDE_MODEL_FAST", None)
        os.environ.update(saved)


# ---------- scaffold ----------
def test_scaffold_creates_a_complete_project():
    with tmp() as d:
        target = Path(d) / "my-app"
        created = scaffold.create_project(target)
        assert sorted(created) == [".gitignore", "README.md", "ganymede.toml", "mock.json", "src/main.gmd"]
        m = load_manifest(target / "ganymede.toml")
        assert m.name == "my-app" and m.journal == ".ganymede/journal.db" and m.warnings == []
        assert ".ganymede/" in (target / ".gitignore").read_text()
        assert json.loads((target / "mock.json").read_text()) == scaffold.MOCK
        assert "gmd doctor" in (target / "README.md").read_text()
        assert '$env:ANTHROPIC_API_KEY = "..."' in (target / "README.md").read_text()      # PowerShell has no `export`
        assert "$env:ANTHROPIC_API_KEY" in doctor.check_api_key({}).hint


def test_a_new_project_shows_a_cost_passes_its_tests_and_catches_mistakes():
    with tmp() as d:
        proj = Path(d) / "p"
        call_main("new", str(proj))
        main = proj / "src" / "main.gmd"
        source = main.read_text(encoding="utf-8")
        with chdir(proj):
            code, out, _ = call_main("check")
            assert code == 0 and "0 errors, 0 warnings" in out, out
            code, out, _ = call_main("estimate", "src/main.gmd")
            assert code == 0 and "✓ cost" in out and "n/a" not in out, out
            code, out, err = call_main("test")
            assert code == 0 and "no tests found" not in out + err, out + err

            # the two mistakes the README and main.gmd suggest making
            for old, new, exit_code, expected in (("urgency == urgent", "urgencyy == urgent", 1, "error["),
                                                  ("cost: $0.25", "cost: $0.10", 0, "warning[B001]")):
                assert source.count(old) == 1, old
                main.write_text(source.replace(old, new), encoding="utf-8")
                code, out, err = call_main("check")
                assert code == exit_code and expected in out + err, out + err


def test_the_demo_is_the_starter_project():
    """demo/ is what `gmd new demo` writes; the playground opens it, so the two must not drift apart."""
    for rel, text in scaffold.render_files("demo").items():
        if rel != ".gitignore":
            assert Path(ROOT, "demo", rel).read_text(encoding="utf-8") == text, f"demo/{rel} differs from `gmd new demo`"


def test_scaffold_refuses_non_empty_dirs_and_bad_names():
    with tmp() as d:
        (Path(d) / "x.txt").write_text("hi")
        raises(scaffold.ScaffoldError, lambda: scaffold.create_project(Path(d)))
        raises(scaffold.ScaffoldError, lambda: scaffold.create_project(Path(d) / "new", name='bad"name'))
        scaffold.create_project(Path(d) / "ok", name="my app 2")                  # spaces are fine (quoted in TOML)
        assert load_manifest(Path(d) / "ok" / "ganymede.toml").name == "my app 2"


# ---------- syntax-error helpers ----------
def test_describe_expected_is_readable():
    got = describe_expected({"NAME", "LBRACE", "__ANON_3", "ESCAPED_STRING", "LET"}, {"__ANON_9": "->"})
    assert "a name" in got and "`{`" in got and "a string" in got and "`let`" in got and "ANON" not in got
    assert describe_expected({"__ANON_9"}, {"__ANON_9": "->"}) == "`->`"
    assert describe_expected({"__ANON_1"}) == "" and describe_expected(None) == ""
    many = describe_expected({f"KW{i}" for i in range(10)}, limit=3)
    assert many.endswith("or 7 more")


def test_brace_depth_ignores_strings_and_comments():
    assert brace_depth("flow f() { loop max 2 { ") == 2
    assert brace_depth("a { } }") == -1
    assert brace_depth('agent a() { "uses {x} and }" } // stray { in a comment') == 0


# ---------- did-you-mean ----------
def test_typos_get_suggestions():
    decls = [
        N.AgentDecl("planner", [P("task", "Text")], T("Text"), prompt="{task}"),
        N.FlowDecl("go", [P("task", "Text")], T("Text"),
                   [N.Return(N.Call("plannr", [N.Ident("taks")]))]),
    ]
    helps = {d.code + ":" + (d.help or "") for d in Checker(N.Program(decls)).run()}
    assert any("planner" in h for h in helps if h.startswith("E001")), helps
    assert any("task" in h for h in helps if h.startswith("E001")), helps


def test_unknown_type_gets_a_suggestion():
    decls = [N.TypeDecl("Ticket", fields={"s": [V("Text")]}),
             N.AgentDecl("a", [P("t", "Ticke")], T("Text"), prompt="{t}")]
    diags = Checker(N.Program(decls)).run()
    assert any(d.code == "E002" and "Ticket" in (d.help or "") for d in diags)


# ---------- doctor ----------
def test_environment_checks():
    assert doctor.check_python().status == "ok"
    assert doctor.check_lark().status in ("ok", "fail") and "lark" in doctor.check_lark().text
    assert doctor.check_api_key({"ANTHROPIC_API_KEY": "sk-x"}).status == "ok"
    assert "sk-x" not in doctor.check_api_key({"ANTHROPIC_API_KEY": "sk-x"}).text      # never echo the key
    missing = doctor.check_api_key({})
    assert missing.status == "warn" and "export" in missing.hint
    assert "from-env" in doctor.check_models(None, {"GANYMEDE_MODEL_FAST": "from-env"}).text


def test_manifest_check_states():
    with tmp() as d:
        checks, m = doctor.check_manifest(Path(d))
        assert m is None or Path(d).resolve() not in m.path.parents
        write_manifest(d, '[project]\nname = "x"\n')
        checks, m = doctor.check_manifest(Path(d))
        assert m is not None and checks[0].status == "ok"
        write_manifest(d, "= broken")
        checks, m = doctor.check_manifest(Path(d))
        assert m is None and checks[0].status == "fail"


def test_journal_check_reports_runs_waiting_for_a_human():
    with tmp() as d:
        path = Path(d) / "j.db"
        assert doctor.check_journal(path).status == "ok" and "not created" in doctor.check_journal(path).text
        j = Journal(path)
        j.create_run("run_1", "f", {}, "src", None, [])
        j.create_run("run_2", "f", {}, "src", None, [])
        j.set_status("run_1", "done")
        j.set_status("run_2", "suspended")
        j.close()
        c = doctor.check_journal(path)
        assert c.status == "warn" and "2 run" in c.text and "1 suspended" in c.text and "gmd runs" in c.hint
        (Path(d) / "junk.db").write_bytes(b"this is not a sqlite database at all, just bytes" * 5)
        assert doctor.check_journal(Path(d) / "junk.db").status == "fail"


def test_host_tool_check_finds_importable_and_broken_tools():
    mk = lambda target, lang="python": N.Program([N.ToolDecl("t", [P("path", "Text")], T("Text"), N.CapSpec([]),  # noqa: E731
                                                              host_lang=lang, host_target=target)])
    assert doctor.check_host_tools(mk("tests.fake_tools:write"), [ROOT], "f.gmd")[0].status == "ok"
    bad_mod = doctor.check_host_tools(mk("no_such_module_xyz:f"), [ROOT], "f.gmd")[0]
    assert bad_mod.status == "fail" and "[host] paths" in bad_mod.hint
    assert doctor.check_host_tools(mk("tests.fake_tools:nope"), [ROOT], "f.gmd")[0].status == "fail"
    assert doctor.check_host_tools(mk("m:f", lang="ts"), [ROOT], "f.gmd")[0].status == "fail"   # no such module (or no Node)


def test_host_tool_check_needs_node_only_for_ts_and_js_tools():
    # Force Node "missing" so the two code paths that can FAIL a tool (no Node vs. cannot import) are told apart,
    # instead of depending on whether this machine happens to have Node installed.
    mk = lambda target, lang="python": N.Program([N.ToolDecl("t", [P("path", "Text")], T("Text"), N.CapSpec([]),  # noqa: E731
                                                              host_lang=lang, host_target=target)])
    settings = HostSettings(mode="subprocess", node=None)
    original_which = shutil.which
    shutil.which = lambda name: None if name == "node" else original_which(name)
    try:
        py = doctor.check_host_tools(mk("tests.fake_tools:write"), [ROOT], "f.gmd", settings)[0]
        assert py.status == "ok"                                  # a Python tool does not need Node
        ts = doctor.check_host_tools(mk("m:f", lang="ts"), [ROOT], "f.gmd", settings)[0]
        assert ts.status == "fail" and "Node.js was not found" in ts.text
    finally:
        shutil.which = original_which


def test_host_mode_check_warns_only_when_inprocess():
    warn = doctor.check_host_mode(HostSettings(mode="inprocess"))
    assert warn.status == "warn" and "no isolation" in warn.text
    ok = doctor.check_host_mode(HostSettings(mode="subprocess"))
    assert ok.status == "ok" and "separate worker processes" in ok.text


def test_tinydb_journal_check_defaults_waiting_to_zero():
    original = journal_tinydb.summary
    try:
        with tmp() as d:
            f = Path(d) / "j.json"
            f.write_text('{"_meta": {"1": {"key": "format", "value": 4}}}')
            journal_tinydb.summary = lambda path: (4, [("done", 3), ("failed", 1)])
            c = doctor.check_tinydb_journal(f"tinydb:{f}")
            assert c.status == "ok" and "4 run" in c.text and c.hint == ""      # no "suspended" row: nothing waits

            journal_tinydb.summary = lambda path: (4, [("suspended", 2)])
            c = doctor.check_tinydb_journal(f"tinydb:{f}")
            assert c.status == "warn" and "2 run(s) waiting for approval" in c.hint
    finally:
        journal_tinydb.summary = original


def test_flow_file_check_summarises_a_program():
    with tmp() as d:
        f = Path(d) / "a.gmd"
        f.write_text("x")
        good = doctor.check_flow_file(f, lambda src: template_program(), Path(d), [ROOT])
        assert [c.status for c in good] == ["ok"] and "a.gmd: ok" in good[0].text
        broken = N.Program([N.FlowDecl("go", [], T("Text"), [N.Return(N.Ident("nope"))])])
        bad = doctor.check_flow_file(f, lambda src: broken, Path(d), [ROOT])
        assert bad[0].status == "fail" and "gmd check" in bad[0].hint


def test_format_checks_shows_hints_only_for_problems():
    text = doctor.format_checks([doctor.Check("ok", "fine", "ignored hint"),
                                 doctor.Check("warn", "meh", "do this")])
    assert "✓ fine" in text and "ignored hint" not in text and "⚠ meh" in text and "do this" in text


# ---------- CLI ----------
def test_cli_new_then_refuses_to_overwrite():
    with tmp() as d:
        target = os.path.join(d, "proj")
        code, out, _ = call_main("new", target)
        assert code == 0 and "src" in out and "--mock mock.json --yes" in out
        assert os.path.exists(os.path.join(target, "src", "main.gmd"))
        code, _, _ = call_main("new", target)
        assert isinstance(code, str) and "not empty" in code


def test_cli_version_stays_on_one_line_however_long():
    # a branch build's version holds the branch name twice; CI greps for the whole line
    long_line = "gmd 106+dependabot.github.actions.actions.upload.pages.artifact.5 " \
                "(ganymede-flow 106+dependabot.github.actions.actions.upload.pages.artifact.5)"
    saved_line, saved_columns = cli.VERSION_LINE, os.environ.get("COLUMNS")
    cli.VERSION_LINE, os.environ["COLUMNS"] = long_line, "40"
    try:
        code, out, err = call_main("--version")
    finally:
        cli.VERSION_LINE = saved_line
        if saved_columns is None:
            os.environ.pop("COLUMNS", None)
        else:
            os.environ["COLUMNS"] = saved_columns
    assert code == 0 and out == long_line + "\n" and err == ""


def test_cli_version_and_doctor_output():
    code, out, err = call_main("--version")
    assert code == 0 and f"ganymede-flow {__version__}" in (out + err)
    with tmp() as d:
        call_main("new", os.path.join(d, "p"))
        code, out, _ = call_main("doctor", os.path.join(d, "p"))
        assert f"ganymede-flow {__version__}" in out and "project p (language 1):" in out and "✓" in out
        expected = 1 if doctor.check_lark().status == "fail" else 0              # lark is the only hard dependency
        assert code == expected, out                                            # with real lark the template must parse too
        if doctor.check_lark().status == "fail":
            assert "pip install lark" in out and "not checked" in out


def patched_parse(program):
    original = cli.parse
    cli.parse = lambda source: program
    return original


def test_cli_check_defaults_to_every_flow_file_in_the_project():
    original = patched_parse(template_program())
    try:
        with tmp() as d:
            call_main("new", os.path.join(d, "p"))
            (Path(d) / "p" / "src" / "second.gmd").write_text("x")
            with chdir(os.path.join(d, "p")):
                code, out, _ = call_main("check")
            assert code == 0 and out.count("──") == 2 and "1 flow" in out and "0 errors" in out
    finally:
        cli.parse = original


def test_cli_run_uses_the_manifest_for_journal_and_suggests_flow_names():
    original = patched_parse(template_program())
    try:
        with tmp() as d:
            proj = os.path.join(d, "p")
            call_main("new", proj)
            src, mock = os.path.join(proj, "src", "main.gmd"), os.path.join(proj, "mock.json")
            with chdir(d):                                                       # run from OUTSIDE the project
                code, out, _ = call_main("run", src, "triage", "charged twice", "--mock", mock, "--yes", "--quiet")
            assert code == 0 and out.startswith("Hi there")
            assert os.path.exists(os.path.join(proj, ".ganymede", "journal.db"))     # journal path came from ganymede.toml
            code, _, _ = call_main("run", src, "triag", "x", "--mock", mock)
            assert isinstance(code, str) and "Did you mean `triage`" in code
    finally:
        cli.parse = original


def test_cli_run_without_a_key_points_at_doctor():
    original = patched_parse(template_program())
    saved = os.environ.pop("ANTHROPIC_API_KEY", None)
    try:
        with tmp() as d:
            src = os.path.join(d, "a.gmd")
            open(src, "w").write("x")
            code, _, _ = call_main("run", src, "triage", "hi")
            assert isinstance(code, str) and "doctor" in code and "ANTHROPIC_API_KEY" in code
    finally:
        cli.parse = original
        if saved is not None:
            os.environ["ANTHROPIC_API_KEY"] = saved


def test_cli_suggests_a_close_run_id():
    with tmp() as d:
        j = Journal(os.path.join(d, "j.db"))
        j.create_run("run_abcd1234", "f", {}, "src", None, [])
        j.close()
        code, _, _ = call_main("show", "run_abcd1235", "--journal", os.path.join(d, "j.db"))
        assert isinstance(code, str) and "Did you mean `run_abcd1234`" in code


def test_doctor_checks_each_file_with_its_own_manifest_and_tool_folder():
    """A file in a subfolder with its own ganymede.toml and tools must not be judged by the folder doctor started in."""
    with tmp() as d:
        sub = Path(d) / "app"
        sub.mkdir()
        (sub / "ganymede.toml").write_text('[prices."claude-sonnet-5-5"]\ninput = 1\noutput = 1\n', encoding="utf-8")
        (sub / "doctor_regression_tools.py").write_text("def read(path):\n    return path\n", encoding="utf-8")
        flow_file = sub / "a.gmd"
        flow_file.write_text("x")
        program = N.Program([
            N.ToolDecl("fs.read", [P("path", "Text")], T("Text"), N.CapSpec([N.Cap("fs.read")]),
                       host_target="doctor_regression_tools:read"),
            N.AgentDecl("a", [P("x", "Text")], T("Text"), prompt="{x}"),
            N.FlowDecl("go", [P("task", "Text")], T("Text"), [N.Return(call("a", "task"))], budget={"cost": "$1.00"}),
        ])
        original = cli.parse
        cli.parse = lambda source: program
        try:
            checks = cli._doctor_file_checks(flow_file, Path(d))            # root = the folder doctor "started" in
        finally:
            cli.parse = original
        assert [c.status for c in checks] == ["ok", "ok"], [(c.status, c.text) for c in checks]
        assert "doctor_regression_tools" not in sys.modules                 # not left behind for the next file


def test_a_broken_manifest_next_to_a_file_is_reported_not_raised():
    with tmp() as d:
        sub = Path(d) / "app"
        sub.mkdir()
        (sub / "ganymede.toml").write_text("= broken", encoding="utf-8")
        f = sub / "a.gmd"
        f.write_text("x")
        checks = cli._doctor_file_checks(f, Path(d))
        assert len(checks) == 1 and checks[0].status == "fail" and "ganymede.toml" in checks[0].hint


if __name__ == "__main__":
    failed = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print("ok  ", name)
            except BaseException as ex:  # noqa: BLE001
                failed += 1
                print("FAIL", name, "->", repr(ex))
    sys.exit(1 if failed else 0)


def test_tool_folders_never_reach_above_the_project():
    from ganymede_flow.project import tool_base_dirs
    with tmp() as d:
        root = Path(d).resolve() / "proj"
        (root / "src").mkdir(parents=True)
        top = tool_base_dirs(None, root / "main.gmd", root)             # a flow at the top: not the folder holding the project
        assert root.parent not in top and top == [root, root]
        nested = tool_base_dirs(None, root / "src" / "main.gmd", root)  # a src/ layout still finds tools in the root
        assert nested == [root / "src", root, root]
