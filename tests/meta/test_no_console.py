"""When stdin looks interactive but nobody can answer (on Windows, stdin redirected from NUL reports isatty() == True),
an approval must suspend the run, not crash it with EOFError."""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from ganymede_flow import scaffold  # noqa: E402
from ganymede_flow.errors import FlowFail  # noqa: E402
from ganymede_flow.journal import Journal  # noqa: E402
from ganymede_flow.modules import compile_file  # noqa: E402
from ganymede_flow.project import load_manifest  # noqa: E402
from ganymede_flow.providers import MockProvider  # noqa: E402
from ganymede_flow.runner import RunOptions, start_run  # noqa: E402
from ganymede_flow.trace import Tracer  # noqa: E402

REVIEW = """
flow f(x: Text) -> Text {
  match human.review(x) { approved => return x  edited(y) => return y  rejected(why) => return why }
}
"""


def eof(_prompt=""):
    raise EOFError


def project(source: str) -> Path:
    d = Path(tempfile.mkdtemp())
    (d / "main.gmd").write_text(source, encoding="utf-8")
    return d / "main.gmd"


def start(path: Path, flow: str, args: dict, journal: Journal, provider=None, prices=None):
    unit = compile_file(path)
    assert unit.ok, unit.diagnostics
    return start_run(journal, unit.chk, unit.chk.callables[flow], args, unit.stored, path, [path.parent],
                     provider or MockProvider({}), Tracer(enabled=False),
                     RunOptions(interactive=True, input_fn=eof, prices=prices or {}))


def test_an_approval_with_no_one_at_the_console_suspends():
    path = scaffold_main()
    script = {"classify": [{"category": "billing", "urgency": "urgent", "summary": "s"}], "draft_reply": ["hi"]}
    with Journal(":memory:") as j:
        out = start(path, "triage", {"message": "help"}, j, MockProvider(script),
                    load_manifest(path.parent.parent / "ganymede.toml").prices)
        assert out.status == "suspended", out.message
        assert j.pending_step(out.run_id)["name"] == "human.approve"


def test_a_review_with_no_one_at_the_console_suspends():
    with Journal(":memory:") as j:
        out = start(project(REVIEW), "f", {"x": "draft"}, j)
        assert out.status == "suspended", out.message
        assert j.pending_step(out.run_id)["name"] == "human.review"


def test_end_of_input_while_asking_why_suspends_too():
    answers = iter(["n"])

    def once(_prompt=""):
        try:
            return next(answers)
        except StopIteration:
            raise EOFError from None

    path = project(REVIEW)
    unit = compile_file(path)
    with Journal(":memory:") as j:
        out = start_run(j, unit.chk, unit.chk.callables["f"], {"x": "draft"}, unit.stored, path, [path.parent],
                        MockProvider({}), Tracer(enabled=False),
                        RunOptions(interactive=True, input_fn=once))
        assert out.status == "suspended", out.message


def test_without_a_journal_it_fails_cleanly_and_try_does_not_hide_it():
    from ganymede_flow.effects import LiveEffects
    from ganymede_flow.interp import Interpreter
    unit = compile_file(project(REVIEW))
    fx = LiveEffects(unit.chk, MockProvider({}), Tracer(enabled=False), interactive=True, input_fn=eof)
    try:
        Interpreter(unit.chk, fx, Tracer(enabled=False)).run_flow(unit.chk.callables["f"], {"x": "d"})
    except FlowFail as e:
        assert not e.catchable and "nobody" in e.message
    else:
        raise AssertionError("expected FlowFail")


def scaffold_main() -> Path:
    d = Path(tempfile.mkdtemp()) / "app"
    scaffold.create_project(d, "app")
    return d / "src" / "main.gmd"


def test_gmd_run_with_stdin_from_the_null_device_suspends():
    """The real command, stdin redirected from os.devnull (on Windows that is NUL, which claims to be a console)."""
    path = scaffold_main()
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(ROOT), str(ROOT / "cli")])}
    p = subprocess.run([sys.executable, "-m", "ganymede_flow_cli", "run", str(path), "triage", "help me",
                        "--mock", str(path.parent.parent / "mock.json")],
                       stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8",
                       cwd=path.parent.parent, env=env, timeout=120)
    assert p.returncode == 10, p.stderr                       # EXIT_SUSPENDED
    assert "EOFError" not in p.stderr and "resume with:" in p.stderr
