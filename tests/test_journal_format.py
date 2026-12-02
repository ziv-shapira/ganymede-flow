"""Journal format versions: new journals are stamped, older formats are upgraded with a backup, newer ones and
files with no format number are refused untouched, and each run records the engine and language versions it
started with (docs/journal.md)."""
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

from ganymede_flow import __version__, doctor, journal  # noqa: E402
from ganymede_flow.journal import JOURNAL_FORMAT, Journal, JournalFormatError, file_format  # noqa: E402
from ganymede_flow.runner import RunOptions, resume_run  # noqa: E402
from ganymede_flow.trace import Tracer  # noqa: E402
from ganymede_flow_cli import cli  # noqa: E402

UNNUMBERED = "CREATE TABLE runs (run_id TEXT PRIMARY KEY); INSERT INTO runs VALUES ('run_x');"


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


def refused(path) -> str:
    try:
        Journal(path)
    except JournalFormatError as e:
        return str(e)
    raise AssertionError("expected JournalFormatError")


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


def test_a_file_with_no_format_number_is_refused_and_left_untouched():
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "j.db")
        write_db(p, UNNUMBERED)                                                # a pre-release journal, or any SQLite file
        before = sha(p)
        msg = refused(p)
        assert "no journal format number" in msg and "not changed" in msg
        assert sha(p) == before and not [f for f in os.listdir(d) if f.endswith(".bak")]
        os.remove(p)                                                           # the file was closed (Windows)


def test_an_older_format_is_upgraded_and_a_backup_is_kept():
    """Format 1 is the first, so there is no real migration yet: exercise the machinery with a stand-in format 2."""
    def to_2(db):
        db.execute("ALTER TABLE runs ADD COLUMN note TEXT")

    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "j.db")
        with Journal(p) as j:
            j.create_run("run_a", "f", {}, "src", None, [])
        before = sha(p)
        saved = journal.JOURNAL_FORMAT, dict(journal.MIGRATIONS)
        journal.JOURNAL_FORMAT, journal.MIGRATIONS = 2, {2: to_2}
        try:
            with Journal(p) as j:
                assert j.format == 2 and j.get_run("run_a")["flow"] == "f"    # data survives
            assert "note" in columns(p, "runs")
            backup = os.path.join(d, "j.db.format1.bak")
            assert sha(backup) == before and file_format(backup) == 1         # the untouched original
            with Journal(p):                                                   # already upgraded: no second copy
                pass
            assert [f for f in os.listdir(d) if f.endswith(".bak")] == ["j.db.format1.bak"]
        finally:
            journal.JOURNAL_FORMAT, journal.MIGRATIONS = saved[0], saved[1]


def test_a_newer_journal_is_refused_and_left_untouched():
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "j.db")
        write_db(p, UNNUMBERED, user_version=JOURNAL_FORMAT + 1)
        before = sha(p)
        msg = refused(p)
        assert f"format {JOURNAL_FORMAT + 1}" in msg and "Upgrade" in msg and "not changed" in msg
        assert sha(p) == before
        os.remove(p)                                                           # the file was closed (Windows)


def test_the_cli_reports_an_unreadable_journal_as_a_clean_error():
    with tempfile.TemporaryDirectory() as d:
        for version, expected in ((JOURNAL_FORMAT + 1, "newer ganymede-flow"), (0, "no journal format number")):
            p = os.path.join(d, f"j{version}.db")
            write_db(p, UNNUMBERED, user_version=version)
            try:
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    cli.main(["runs", "--journal", p])
            except SystemExit as e:
                assert str(e).startswith("error: ") and expected in str(e), str(e)
            else:
                raise AssertionError("expected SystemExit")


def test_resume_refuses_a_language_version_it_cannot_run():
    with Journal(":memory:") as j:
        j.create_run("run_v3", "f", {}, "src", None, [], language="3")
        j.set_status("run_v3", "suspended")
        never = lambda source: (_ for _ in ()).throw(AssertionError("must not parse"))  # noqa: E731
        out = resume_run(j, "run_v3", never, None, Tracer(enabled=False), RunOptions())
        assert out.status == "error" and "language version 3" in out.message and __version__ in out.message


def test_doctor_reports_the_journal_format():
    with tempfile.TemporaryDirectory() as d:
        current, unnumbered, newer = (Path(d) / n for n in ("a.db", "b.db", "c.db"))
        Journal(current).close()
        write_db(unnumbered, UNNUMBERED)
        write_db(newer, UNNUMBERED, user_version=JOURNAL_FORMAT + 1)
        c = doctor.check_journal(current)
        assert c.status == "ok" and f"format {JOURNAL_FORMAT}" in c.text
        c = doctor.check_journal(unnumbered)
        assert c.status == "fail" and "no journal format number" in c.text and file_format(unnumbered) == 0
        assert doctor.check_journal(newer).status == "fail"
