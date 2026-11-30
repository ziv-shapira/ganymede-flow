"""Journal format versions: new journals are stamped, old ones are upgraded with a backup, newer ones are refused
untouched, and each run records the engine and language versions it started with (docs/journal.md)."""
import contextlib
import hashlib
import io
import os
import sqlite3
import sys
import tempfile
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from ganymede_flow import __version__, doctor  # noqa: E402
from ganymede_flow.journal import JOURNAL_FORMAT, Journal, JournalFormatError, file_format  # noqa: E402
from ganymede_flow.runner import RunOptions, resume_run  # noqa: E402
from ganymede_flow.trace import Tracer  # noqa: E402
from ganymede_flow_cli import cli  # noqa: E402

LEGACY = """
CREATE TABLE runs (run_id TEXT PRIMARY KEY, flow TEXT NOT NULL, args TEXT NOT NULL, source TEXT NOT NULL,
    source_hash TEXT NOT NULL, file_path TEXT, base_dirs TEXT NOT NULL, status TEXT NOT NULL,
    result TEXT, error TEXT, created REAL NOT NULL, updated REAL NOT NULL);
CREATE TABLE journal (run_id TEXT NOT NULL, step INTEGER NOT NULL, sub INTEGER NOT NULL DEFAULT 0,
    kind TEXT NOT NULL, name TEXT NOT NULL, flow TEXT, input_hash TEXT, input TEXT, output TEXT,
    status TEXT NOT NULL, rounds INTEGER DEFAULT 0, tokens_in INTEGER DEFAULT 0,
    tokens_out INTEGER DEFAULT 0, duration_ms INTEGER DEFAULT 0, error TEXT, ts REAL NOT NULL,
    PRIMARY KEY (run_id, step, sub));
INSERT INTO runs VALUES ('run_old', 'build', '{}', 'src', 'h', NULL, '[]', 'suspended', NULL, NULL, 1, 1);
INSERT INTO journal (run_id, step, sub, kind, name, status, ts) VALUES ('run_old', 0, 0, 'agent', 'planner', 'ok', 1);
"""


def write_db(path, script, user_version=0):
    db = sqlite3.connect(path)
    db.executescript(script)
    db.execute(f"PRAGMA user_version = {user_version}")
    db.commit()
    db.close()


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def columns(path, table):
    db = sqlite3.connect(path)
    try:
        return {r[1] for r in db.execute(f"PRAGMA table_info({table})")}
    finally:
        db.close()


def test_a_new_journal_is_stamped_with_the_current_format():
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "j.db")
        with Journal(p) as j:
            assert j.format == JOURNAL_FORMAT
        assert file_format(p) == JOURNAL_FORMAT
        assert {"engine_version", "language", "trigger"} <= columns(p, "runs")
        assert not [f for f in os.listdir(d) if f.endswith(".bak")]          # nothing to back up


def test_runs_record_the_engine_and_language_versions():
    with Journal(":memory:") as j:
        j.create_run("run_a", "f", {}, "src", None, [], language="1")
        run = j.get_run("run_a")
        assert run["engine_version"] == __version__ and run["language"] == "1"


def test_an_old_journal_is_upgraded_and_a_backup_is_kept():
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "j.db")
        write_db(p, LEGACY)
        before = sha(p)
        with Journal(p) as j:
            assert j.format == JOURNAL_FORMAT
            assert j.get_run("run_old")["status"] == "suspended"              # data survives
            assert j.get_step("run_old", "0")["name"] == "planner"            # integer steps became text
            assert j.get_run("run_old")["engine_version"] is None              # unknown, not invented
        backup = os.path.join(d, "j.db.format0.bak")
        assert sha(backup) == before and file_format(backup) == 0             # the untouched original
        with Journal(p):                                                       # already upgraded: no second copy
            pass
        assert [f for f in os.listdir(d) if f.endswith(".bak")] == ["j.db.format0.bak"]


def test_a_newer_journal_is_refused_and_left_untouched():
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "j.db")
        write_db(p, "CREATE TABLE runs (run_id TEXT);", user_version=JOURNAL_FORMAT + 1)
        before = sha(p)
        try:
            Journal(p)
        except JournalFormatError as e:
            msg = str(e)
        else:
            raise AssertionError("expected JournalFormatError")
        assert f"format {JOURNAL_FORMAT + 1}" in msg and "Upgrade" in msg and "not changed" in msg
        assert sha(p) == before
        os.remove(p)                                                           # the file was closed (Windows)


def test_the_cli_reports_a_newer_journal_as_a_clean_error():
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "j.db")
        write_db(p, "CREATE TABLE runs (run_id TEXT);", user_version=JOURNAL_FORMAT + 1)
        try:
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                cli.main(["runs", "--journal", p])
        except SystemExit as e:
            assert str(e).startswith("error: journal") and "newer ganymede-flow" in str(e)
        else:
            raise AssertionError("expected SystemExit")


def test_resume_refuses_a_language_version_it_cannot_run():
    with Journal(":memory:") as j:
        j.create_run("run_v2", "f", {}, "src", None, [], language="2")
        j.set_status("run_v2", "suspended")
        never = lambda source: (_ for _ in ()).throw(AssertionError("must not parse"))  # noqa: E731
        out = resume_run(j, "run_v2", never, None, Tracer(enabled=False), RunOptions())
        assert out.status == "error" and "language version 2" in out.message and __version__ in out.message


def test_doctor_reports_the_journal_format():
    with tempfile.TemporaryDirectory() as d:
        current, old, newer = (Path(d) / n for n in ("a.db", "b.db", "c.db"))
        Journal(current).close()
        write_db(old, LEGACY)
        write_db(newer, "CREATE TABLE runs (run_id TEXT);", user_version=JOURNAL_FORMAT + 1)
        assert doctor.check_journal(current).status == "ok" and f"format {JOURNAL_FORMAT}" in doctor.check_journal(current).text
        c = doctor.check_journal(old)
        assert c.status == "warn" and "upgraded" in c.hint and file_format(old) == 0   # doctor only reads
        assert doctor.check_journal(newer).status == "fail"
