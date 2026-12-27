"""CLI wiring tests: drive `main()` through run -> suspend -> runs/show -> resume.

The parse step is patched with a prebuilt AST, so this tests the commands, journal path and exit
codes (not the grammar; test_parser.py covers that and needs `pip install lark`).
"""
import argparse
import contextlib
import io
import json
import os
import re
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from ganymede_flow_cli import cli  # noqa: E402
from ganymede_flow import nodes as N  # noqa: E402
from tests.runtime.test_interp import approval_flow  # noqa: E402


def call_main(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(list(argv))
    return code, out.getvalue(), err.getvalue()


def test_suggested_commands_repeat_the_options_a_resume_needs():
    def again(**options):
        return cli._same_options(argparse.Namespace(**options))
    assert again(mock=None, journal=None) == "" == again()
    assert again(mock="mock.json", journal=None) == " --mock mock.json"
    assert again(mock="my mocks/m.json", journal="j.db") == ' --mock "my mocks/m.json" --journal j.db'
    assert again(mock=None, journal="postgresql://me:secret@db/runs") == ""     # never print a password


def test_run_suspends_then_resume_completes():
    decls, script = approval_flow("high")
    original_parse = cli.parse
    cli.parse = lambda source: N.Program(decls)
    try:
        with tempfile.TemporaryDirectory() as d:
            src, mock, journal = (os.path.join(d, n) for n in ("x.gmd", "mock.json", "j.db"))
            open(src, "w", encoding="utf-8").write("// source is irrelevant: parse is patched")
            json.dump(script, open(mock, "w", encoding="utf-8"))
            common = ["--mock", mock, "--journal", journal, "--quiet"]

            code, out, err = call_main("run", src, "build", "t", *common)
            assert code == 10 and out == ""
            assert "suspended" in err and "--approve" in err
            assert f"--approve --mock {mock} --journal {journal} " in err       # works as printed, with no API key
            run_id = re.search(r"run_[0-9a-f]{8}", err).group(0)

            code, out, _ = call_main("runs", "--journal", journal)
            assert code == 0 and run_id in out and "suspended" in out

            code, out, _ = call_main("show", run_id, "--journal", journal)
            assert code == 0 and "pending" in out and "planner" in out and "human.approve" in out

            code, out, err = call_main("resume", run_id, "--approve", *common)
            assert code == 0, err
            assert json.loads(out) == {"patch": "p"}

            code, out, _ = call_main("resume", run_id, *common)         # already finished: no re-execution
            assert code == 0 and json.loads(out) == {"patch": "p"}
    finally:
        cli.parse = original_parse


def test_reject_fails_the_run_with_exit_2():
    decls, script = approval_flow("high")
    original_parse = cli.parse
    cli.parse = lambda source: N.Program(decls)
    try:
        with tempfile.TemporaryDirectory() as d:
            src, mock, journal = (os.path.join(d, n) for n in ("x.gmd", "mock.json", "j.db"))
            open(src, "w", encoding="utf-8").write("x")
            json.dump(script, open(mock, "w", encoding="utf-8"))
            common = ["--mock", mock, "--journal", journal, "--quiet"]
            _, _, err = call_main("run", src, "build", "t", *common)
            run_id = re.search(r"run_[0-9a-f]{8}", err).group(0)
            code, _, _ = call_main("resume", run_id, "--reject", *common)
            assert code == 2
    finally:
        cli.parse = original_parse


def test_yes_flag_runs_straight_through_and_no_journal_leaves_no_file():
    decls, script = approval_flow("high")
    original_parse = cli.parse
    cli.parse = lambda source: N.Program(decls)
    try:
        with tempfile.TemporaryDirectory() as d:
            src, mock, journal = (os.path.join(d, n) for n in ("x.gmd", "mock.json", "j.db"))
            open(src, "w", encoding="utf-8").write("x")
            json.dump(script, open(mock, "w", encoding="utf-8"))
            code, out, _ = call_main("run", src, "build", "t", "--mock", mock, "--yes", "--no-journal",
                                     "--journal", journal, "--quiet")
            assert code == 0 and json.loads(out) == {"patch": "p"}
            assert not os.path.exists(journal)
    finally:
        cli.parse = original_parse


def test_a_run_without_journal_that_must_wait_fails():
    # its journal is in memory, so a run that stops to wait could never be continued: it is reported as failed
    decls, script = approval_flow("high")
    original_parse = cli.parse
    cli.parse = lambda source: N.Program(decls)
    try:
        with tempfile.TemporaryDirectory() as d:
            src, mock = (os.path.join(d, n) for n in ("x.gmd", "mock.json"))
            open(src, "w", encoding="utf-8").write("x")
            json.dump(script, open(mock, "w", encoding="utf-8"))
            code, _, err = call_main("run", src, "build", "t", "--mock", mock, "--no-journal")
            assert code == 2
            assert "cannot do with --no-journal" in err and "--yes" in err
            assert "suspended" not in err.split("cannot do with")[0].splitlines()[-1]
    finally:
        cli.parse = original_parse


def test_unknown_run_is_a_clean_error():
    with tempfile.TemporaryDirectory() as d:
        journal = os.path.join(d, "j.db")
        open(journal, "w").close()
        try:
            call_main("show", "run_deadbeef", "--journal", journal)
        except SystemExit as e:
            assert "no run" in str(e)
        else:
            raise AssertionError("expected SystemExit")


def _exit_message(*argv) -> str:
    try:
        call_main(*argv)
    except SystemExit as e:
        return str(e)
    raise AssertionError("expected SystemExit")


def test_missing_source_file_is_a_clean_error_with_a_hint():
    with tempfile.TemporaryDirectory() as d:
        open(os.path.join(d, "main.gmd"), "w", encoding="utf-8").write("x")
        old_ext = os.path.join(d, "main.flow")                       # the extension before the rename
        for cmd in (["run", old_ext, "triage"], ["estimate", old_ext], ["check", old_ext]):
            msg = _exit_message(*cmd)
            assert "does not exist" in msg and "Did you mean" in msg and "main.gmd" in msg, (cmd, msg)

        msg = _exit_message("run", os.path.join(d, "mian.gmd"), "triage")          # typo: closest .gmd nearby
        assert "does not exist" in msg and "main.gmd" in msg

        msg = _exit_message("run", os.path.join(d, "nothing", "x.gmd"), "triage")  # no folder, no hint
        assert "does not exist" in msg and "Did you mean" not in msg

        assert "is a folder" in _exit_message("run", d, "triage")


def test_every_command_closes_the_journal_it_opened():
    """Windows cannot delete an open SQLite file; this checks the cause on every platform."""
    decls, script = approval_flow("high")
    opened = []

    class Tracked(cli.Journal):
        def __init__(self, *a, **kw):
            super().__init__(*a, **kw)
            opened.append(self)

    original_parse, original_journal = cli.parse, cli.Journal
    cli.parse, cli.Journal = (lambda source: N.Program(decls)), Tracked
    try:
        with tempfile.TemporaryDirectory() as d:
            src, mock, journal = (os.path.join(d, n) for n in ("x.gmd", "mock.json", "j.db"))
            open(src, "w", encoding="utf-8").write("x")
            json.dump(script, open(mock, "w", encoding="utf-8"))
            common = ["--mock", mock, "--journal", journal, "--quiet"]
            _, _, err = call_main("run", src, "build", "t", *common)
            run_id = re.search(r"run_[0-9a-f]{8}", err).group(0)
            call_main("runs", "--journal", journal)
            call_main("show", run_id, "--journal", journal)
            call_main("resume", run_id, "--approve", *common)
            try:
                call_main("show", "run_nope0000", "--journal", journal)      # the error path must close too
            except SystemExit:
                pass
    finally:
        cli.parse, cli.Journal = original_parse, original_journal
    assert len(opened) == 5 and all(j.closed for j in opened)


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
