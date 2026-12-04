"""Forgetting idle threads: `[run] thread_ttl`, applied when a run starts in a thread and swept by `gmd serve`,
plus `gmd threads expire` and `Project.expire_threads()`."""
import contextlib
import io
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "cli"))

import ganymede_flow  # noqa: E402
from ganymede_flow.api import GanymedeUsageError  # noqa: E402
from ganymede_flow.journal import Journal  # noqa: E402
from ganymede_flow.parser import parse  # noqa: E402
from ganymede_flow.project import ManifestError, load_manifest  # noqa: E402
from ganymede_flow.providers import MockProvider  # noqa: E402
from ganymede_flow_cli import cli  # noqa: E402
from ganymede_flow_cli.serve import Service  # noqa: E402

SOURCE = """
agent tutor(q: Text) -> Text
  memory 5 per thread
  { "Answer: {q}" }
flow ask(q: Text) -> Text {
  return tutor(q)
}
flow wait(q: Text) -> Text {
  let a = tutor(q)
  await human.approve(a)
  return a
}
"""
DAY = 86400


def project(ttl: str = None) -> Path:
    d = Path(tempfile.mkdtemp())
    run = f'[run]\nthread_ttl = "{ttl}"\n' if ttl else ""
    (d / "ganymede.toml").write_text(f'[project]\nname = "t"\n{run}', encoding="utf-8")
    (d / "main.gmd").write_text(SOURCE, encoding="utf-8")
    return d


def load(root):
    app = ganymede_flow.load(root, provider=MockProvider({"tutor": ["one", "two", "three"]}))
    app.mock = app._provider
    return app


def age(app, days: float) -> None:
    """Make everything in the journal `days` older."""
    with app.journal.db:
        app.journal.db.execute("UPDATE thread_memory SET ts = ts - ?", (days * DAY,))
        app.journal.db.execute("UPDATE runs SET created = created - ?, updated = updated - ?",
                               (days * DAY, days * DAY))


def sent(app) -> list:
    return [len(c["messages"]) for c in app.mock.calls]


# ---------------------------------------------------------------- the setting
def test_thread_ttl_is_a_time():
    d = project("30d")
    assert load_manifest(d / "ganymede.toml").thread_ttl == 30 * DAY
    for bad in ('"30"', '"soon"', "30", '"0d"'):
        (d / "ganymede.toml").write_text(f"[run]\nthread_ttl = {bad}\n", encoding="utf-8")
        with pytest.raises(ManifestError, match="thread_ttl"):
            load_manifest(d / "ganymede.toml")
    assert load_manifest(project() / "ganymede.toml").thread_ttl is None


# ---------------------------------------------------------------- the journal
def test_only_idle_threads_are_forgotten():
    with load(project()) as app:
        app.run("ask", "a", thread="old").value()
        age(app, 40)
        app.run("ask", "b", thread="new").value()
        assert app.journal.idle_threads(30 * DAY) == ["old"]
        assert app.journal.expire_threads(30 * DAY) == {"old": 1}
        assert app.thread_memory("old") == [] and len(app.thread_memory("new")) == 1
        assert len(app.runs(thread="old")) == 1                     # its runs stay
        assert app.journal.expire_threads(30 * DAY) == {}


def test_a_run_still_waiting_keeps_its_thread():
    with load(project()) as app:
        r = app.run("wait", "a", thread="t")
        assert r.suspended
        age(app, 40)
        assert app.journal.idle_threads(30 * DAY) == []
        app.cancel(r.run_id)
        age(app, 40)
        assert app.journal.idle_threads(30 * DAY) == ["t"]


def test_a_recent_run_keeps_its_thread():
    with load(project()) as app:
        app.run("ask", "a", thread="t").value()
        age(app, 40)
        with app.journal.db:
            app.journal.db.execute("UPDATE runs SET updated = ?", (app.journal.db.execute(
                "SELECT MAX(ts) FROM thread_memory").fetchone()[0] + 39 * DAY,))
        assert app.journal.idle_threads(30 * DAY) == []


# ---------------------------------------------------------------- when it happens
def test_a_run_in_an_idle_thread_starts_with_it_forgotten():
    with load(project("30d")) as app:
        app.run("ask", "a", thread="t").value()
        app.run("ask", "b", thread="t").value()
        assert sent(app) == [1, 3]                     # the second call saw the first exchange
        age(app, 31)
        app.run("ask", "c", thread="t").value()
        assert sent(app)[-1] == 1                      # forgotten before it started
        assert [e["question"] for e in app.thread_memory("t")] == ["Answer: c"]


def test_without_a_ttl_nothing_is_forgotten():
    with load(project()) as app:
        app.run("ask", "a", thread="t").value()
        age(app, 400)
        app.run("ask", "b", thread="t").value()
        assert sent(app) == [1, 3]


def test_serve_forgets_idle_threads():
    d = project("1d")
    with Journal(d / "j.db") as j:
        svc = Service(d, j, load_manifest(d / "ganymede.toml"),
                      provider_factory=lambda: MockProvider({"tutor": ["x"]}), parse_fn=parse, log=lambda m: None)
        try:
            svc.start("ask", ["a"], file="main.gmd", thread="t")
            assert svc.wait_idle(20)
            assert svc.expire_threads() == {}
            with j.db:
                j.db.execute("UPDATE thread_memory SET ts = ts - ?", (2 * DAY,))
                j.db.execute("UPDATE runs SET updated = updated - ?", (2 * DAY,))
            assert svc.expire_threads() == {"t": 1}
        finally:
            svc.shutdown()


# ---------------------------------------------------------------- by hand
def gmd(*argv) -> tuple:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = cli.main([str(a) for a in argv])
        except SystemExit as e:
            code, _ = 1, err.write(f"{e.code}\n")
    return code, out.getvalue(), err.getvalue()


def test_gmd_threads_expire(monkeypatch):
    d = project()
    with load(d) as app:
        app.run("ask", "a", thread="old").value()
        age(app, 10)
        journal = app.journal.path
    monkeypatch.chdir(d)
    code, _, err = gmd("threads", "expire", "--journal", journal)
    assert code == 1 and "--idle" in err
    code, out, _ = gmd("threads", "expire", "--idle", "7d", "--dry-run", "--journal", journal)
    assert code == 0 and "old" in out and "would be forgotten" in out
    code, out, _ = gmd("threads", "expire", "--idle", "30d", "--journal", journal)
    assert code == 0 and "forgot 0 threads" in out
    (d / "ganymede.toml").write_text('[project]\nname = "t"\n[run]\nthread_ttl = "7d"\n', encoding="utf-8")
    code, out, _ = gmd("threads", "expire", "--journal", journal)
    assert code == 0 and "old  (1 thing remembered)" in out and "forgot 1 thread idle for longer than run.thread_ttl" in out
    code, _, err = gmd("threads", "expire", "--idle", "soon", "--journal", journal)
    assert code == 1 and "--idle" in err


def test_project_expire_threads():
    with load(project("7d")) as app:
        app.run("ask", "a", thread="old").value()
        age(app, 10)
        assert app.expire_threads("30d") == []
        assert app.expire_threads(dry_run=True) == ["old"]
        assert app.expire_threads(5 * DAY) == ["old"]
        for bad in ("soon", 0, -1, True):
            with pytest.raises(GanymedeUsageError):
                app.expire_threads(bad)
    with load(project()) as app:
        with pytest.raises(GanymedeUsageError, match="thread_ttl"):
            app.expire_threads()
