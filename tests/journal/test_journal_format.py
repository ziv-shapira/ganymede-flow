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

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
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
    """The machinery, with a stand-in for the format after the current one."""
    def to_next(db):
        db.execute("ALTER TABLE runs ADD COLUMN note TEXT")

    current, following = JOURNAL_FORMAT, JOURNAL_FORMAT + 1
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "j.db")
        with Journal(p) as j:
            j.create_run("run_a", "f", {}, "src", None, [])
        before = sha(p)
        saved = journal.JOURNAL_FORMAT, dict(journal.MIGRATIONS)
        journal.JOURNAL_FORMAT, journal.MIGRATIONS = following, {**saved[1], following: to_next}
        try:
            with Journal(p) as j:
                assert j.format == following and j.get_run("run_a")["flow"] == "f"    # data survives
            assert "note" in columns(p, "runs")
            backup = os.path.join(d, f"j.db.format{current}.bak")
            assert sha(backup) == before and file_format(backup) == current      # the untouched original
            with Journal(p):                                                     # already upgraded: no second copy
                pass
            assert [f for f in os.listdir(d) if f.endswith(".bak")] == [f"j.db.format{current}.bak"]
        finally:
            journal.JOURNAL_FORMAT, journal.MIGRATIONS = saved[0], saved[1]


# Format 1's tables exactly as 0.14.0 wrote them, so the upgrade is tested on a real old file.
FORMAT_1 = """
CREATE TABLE runs (
    run_id TEXT PRIMARY KEY, flow TEXT NOT NULL, args TEXT NOT NULL,
    source TEXT NOT NULL, source_hash TEXT NOT NULL, file_path TEXT, base_dirs TEXT NOT NULL,
    status TEXT NOT NULL, result TEXT, error TEXT, created REAL NOT NULL, updated REAL NOT NULL,
    trigger TEXT, engine_version TEXT, language TEXT
);
CREATE TABLE triggers (key TEXT PRIMARY KEY, run_id TEXT NOT NULL, created REAL NOT NULL);
CREATE TABLE journal (
    run_id TEXT NOT NULL, step TEXT NOT NULL, sub INTEGER NOT NULL DEFAULT 0,
    kind TEXT NOT NULL, name TEXT NOT NULL, flow TEXT, input_hash TEXT, input TEXT, output TEXT,
    status TEXT NOT NULL, rounds INTEGER DEFAULT 0, tokens_in INTEGER DEFAULT 0,
    tokens_out INTEGER DEFAULT 0, duration_ms INTEGER DEFAULT 0, error TEXT, ts REAL NOT NULL,
    convo TEXT, call_id TEXT, result TEXT, cost INTEGER DEFAULT 0,
    PRIMARY KEY (run_id, step, sub)
);
INSERT INTO runs VALUES ('run_00000001', 'triage', '{"message":"hi"}', 'flow triage(message: Text) -> Text {}',
    'abc', 'src/main.gmd', '[]', 'suspended', NULL, 'waiting for human.approve', 1.0, 2.0, 'cli', '0.14.0', '1');
INSERT INTO runs VALUES ('run_00000002', 'triage', '{"message":"yo"}', 'flow triage(message: Text) -> Text {}',
    'abc', 'src/main.gmd', '[]', 'done', '"ok"', NULL, 3.0, 4.0, 'api', '0.14.0', '1');
INSERT INTO triggers VALUES ('k-1', 'run_00000002', 3.0);
INSERT INTO journal (run_id, step, sub, kind, name, input, output, status, ts)
    VALUES ('run_00000001', '0', 0, 'agent', 'classify', '{"message":"hi"}', '"bug"', 'ok', 1.5);
INSERT INTO journal (run_id, step, sub, kind, name, input, status, ts)
    VALUES ('run_00000001', '1', 0, 'human', 'human.approve', '{"value":"bug"}', 'pending', 1.6);
"""


def test_a_format_1_journal_is_upgraded_to_the_current_format_with_its_runs():
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "j.db")
        write_db(p, FORMAT_1, user_version=1)
        before = sha(p)
        with Journal(p) as j:
            assert j.format == JOURNAL_FORMAT
            runs = {r["run_id"]: r for r in j.list_runs()}
            assert set(runs) == {"run_00000001", "run_00000002"}
            assert runs["run_00000001"]["thread"] is None and runs["run_00000002"]["trigger"] == "api"
            assert j.get_run("run_00000002")["result"] == '"ok"' and j.get_key("k-1") == "run_00000002"
            assert [s["status"] for s in j.steps("run_00000001")] == ["ok", "pending"]
            assert j.pending_step("run_00000001")["name"] == "human.approve"
            assert j.list_threads() == []
            j.create_run("run_00000003", "triage", {}, "src", None, [], thread="t")       # the new parts work
            j.add_exchange("t", "classify", "run_00000003", "0", "Q", "A")
            assert j.thread_history("t", "classify", None, 3) == [("Q", "A")]
        assert {"thread", "thread_upto", "wake_at"} <= columns(p, "runs")
        backup = os.path.join(d, "j.db.format1.bak")
        assert sha(backup) == before and file_format(backup) == 1


# Format 2 as 0.15.0's P-8 wrote it: format 1 plus threads.
FORMAT_2 = FORMAT_1.replace("trigger TEXT, engine_version TEXT, language TEXT\n",
                            "trigger TEXT, engine_version TEXT, language TEXT, thread TEXT, thread_upto INTEGER\n") \
    .replace("'cli', '0.14.0', '1')", "'cli', '0.14.0', '1', 'conv-1', 0)") \
    .replace("'api', '0.14.0', '1')", "'api', '0.14.0', '1', NULL, NULL)") + """
CREATE TABLE thread_memory (
    thread TEXT NOT NULL, agent TEXT NOT NULL, seq INTEGER NOT NULL, run_id TEXT NOT NULL, step TEXT NOT NULL,
    question TEXT NOT NULL, answer TEXT NOT NULL, ts REAL NOT NULL,
    PRIMARY KEY (thread, seq), UNIQUE (run_id, step)
);
CREATE INDEX thread_memory_agent ON thread_memory (thread, agent, seq);
INSERT INTO thread_memory VALUES ('conv-1', 'classify', 1, 'run_00000001', '0', 'Q', 'A', 1.5);
"""


def test_a_format_2_journal_is_upgraded_to_the_current_format_with_its_threads():
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "j.db")
        write_db(p, FORMAT_2, user_version=2)
        before = sha(p)
        with Journal(p) as j:
            assert j.format == JOURNAL_FORMAT
            assert j.get_run("run_00000001")["thread"] == "conv-1"
            assert j.thread_history("conv-1", "classify", None, 3) == [("Q", "A")]
            assert j.pending_step("run_00000001")["name"] == "human.approve"
            assert j.get_run("run_00000001")["wake_at"] is None and j.events("run_00000001") == []
            j.add_event("run_00000001", "paid", '{"ref": "x"}')                      # the new parts work
            assert [e["name"] for e in j.events("run_00000001")] == ["paid"]
            assert j.due_runs(10.0**12) == []
            assert j.thread_state("conv-1") == []                                   # format 4: thread state
            j.set_state("conv-1", "profile", {"plan": "pro"})
            assert j.get_state("conv-1", "profile") == (True, {"plan": "pro"})
            assert [t["state"] for t in j.list_threads()] == [["profile"]]
        assert "wake_at" in columns(p, "runs") and "value" in columns(p, "events")
        assert "value" in columns(p, "thread_state")
        backup = os.path.join(d, "j.db.format2.bak")
        assert sha(backup) == before and file_format(backup) == 2


# Format 4 as 0.15.0 to 1.4.0 wrote it: today's tables without the runs' `owner` and `lease_until`.
FORMAT_4 = journal.SCHEMA.replace(",\n    owner TEXT, lease_until REAL\n", "\n")
assert FORMAT_4 != journal.SCHEMA
FORMAT_4_RUNS = """
INSERT INTO runs (run_id, flow, args, source, source_hash, file_path, base_dirs, status, created, updated, language)
    VALUES ('run_left', 'triage', '{}', 'flow triage() -> Text {}', 'abc', NULL, '[]', 'running', 1.0, 2.0, '1');
INSERT INTO runs (run_id, flow, args, source, source_hash, file_path, base_dirs, status, created, updated, language)
    VALUES ('run_wait', 'triage', '{}', 'flow triage() -> Text {}', 'abc', NULL, '[]', 'suspended', 1.0, 2.0, '1');
"""


def test_a_format_4_journal_is_upgraded_and_its_runs_have_no_owner():
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "j.db")
        write_db(p, FORMAT_4 + ";" + FORMAT_4_RUNS, user_version=4)
        before = sha(p)
        with Journal(p) as j:
            assert j.format == JOURNAL_FORMAT == 5
            assert j.run_owner("run_left") == ("running", None, None)
            assert j.mark_orphans(own=False) == ["run_left"]        # left running by an older gmd: an orphan
            assert j.claim_run("run_wait", ("suspended",), "queued")
            assert j.run_owner("run_wait")[1] == j.owner
        assert {"owner", "lease_until"} <= columns(p, "runs")
        backup = os.path.join(d, "j.db.format4.bak")
        assert sha(backup) == before and file_format(backup) == 4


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
        j.create_run("run_v2", "f", {}, "src", None, [], language="2")
        j.set_status("run_v2", "suspended")
        never = lambda source: (_ for _ in ()).throw(AssertionError("must not parse"))  # noqa: E731
        out = resume_run(j, "run_v2", never, None, Tracer(enabled=False), RunOptions())
        assert out.status == "error" and "language version 2" in out.message and __version__ in out.message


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
