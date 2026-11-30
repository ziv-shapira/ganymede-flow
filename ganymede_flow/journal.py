"""Journal of a run, stored in SQLite (stdlib, zero setup).

Two tables:
  runs     one row per run: pinned source, arguments, status, result
  journal  one row per effect.
           `step` is a path string naming a top-level effect by its position in the program:
               "0", "1", "2"      sequential effects, in execution order
               "3.0.0", "3.1.0"   effects inside branch 0 / branch 1 of the `par` that took slot 3
           so ids never depend on which parallel branch happens to finish first.
           `sub` > 0 rows are the tool calls an agent made while handling that step.
           For agent rows, `convo` is a checkpoint of the model conversation, written after every
           completed model turn, so an interrupted agent continues instead of starting over.

Run statuses:  queued | running | suspended | done | failed (a `fail` statement) | error (resumable) | interrupted
Step statuses: started | ok | error | pending (waiting for a human) | breach (a budget stopped it; replayed as the same breach)

Format versions (docs/journal.md): the file's format number is SQLite's `PRAGMA user_version`. Opening a
journal brings an older format up to JOURNAL_FORMAT, after copying the file to `<name>.format<N>.bak`;
a newer format is refused without touching the file. Each run also records the engine version and the
language version it was started with.
"""
from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Optional

from .errors import GanymedeError
from .values import decode, encode

JOURNAL_FORMAT = 1                     # bump with a new entry in MIGRATIONS whenever SCHEMA or replay changes

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY, flow TEXT NOT NULL, args TEXT NOT NULL,
    source TEXT NOT NULL, source_hash TEXT NOT NULL, file_path TEXT, base_dirs TEXT NOT NULL,
    status TEXT NOT NULL, result TEXT, error TEXT, created REAL NOT NULL, updated REAL NOT NULL,
    trigger TEXT, engine_version TEXT, language TEXT
);
CREATE TABLE IF NOT EXISTS triggers (
    key TEXT PRIMARY KEY, run_id TEXT NOT NULL, created REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS journal (
    run_id TEXT NOT NULL, step TEXT NOT NULL, sub INTEGER NOT NULL DEFAULT 0,
    kind TEXT NOT NULL, name TEXT NOT NULL, flow TEXT, input_hash TEXT, input TEXT, output TEXT,
    status TEXT NOT NULL, rounds INTEGER DEFAULT 0, tokens_in INTEGER DEFAULT 0,
    tokens_out INTEGER DEFAULT 0, duration_ms INTEGER DEFAULT 0, error TEXT, ts REAL NOT NULL,
    convo TEXT, call_id TEXT, result TEXT, cost INTEGER DEFAULT 0,
    PRIMARY KEY (run_id, step, sub)
);
"""

_OLD_COLUMNS = ("run_id, step, sub, kind, name, flow, input_hash, input, output, status, rounds, "
                "tokens_in, tokens_out, duration_ms, error, ts")


class JournalFormatError(GanymedeError):
    """The journal file uses a format this version of ganymede-flow cannot read."""


def _statements(script: str) -> list:
    return [s.strip() for s in script.split(";") if s.strip()]


def _columns(db, table: str) -> dict:
    return {r["name"]: r["type"] for r in db.execute(f"PRAGMA table_info({table})")}


def _to_format_1(db) -> None:
    """Journals from before format numbers existed (user_version 0). They come in several shapes, told apart
    by their columns: integer steps and no checkpoints, no `cost`, no `trigger`, no recorded versions."""
    cols = _columns(db, "journal")
    if cols and not ("convo" in cols and cols.get("step", "").upper() == "TEXT"):
        db.execute("ALTER TABLE journal RENAME TO journal_old")
        for s in _statements(SCHEMA):
            db.execute(s)
        db.execute(f"INSERT INTO journal ({_OLD_COLUMNS}) SELECT run_id, CAST(step AS TEXT), sub, kind, name, "
                   f"flow, input_hash, input, output, status, rounds, tokens_in, tokens_out, duration_ms, "
                   f"error, ts FROM journal_old")
        db.execute("DROP TABLE journal_old")
    elif cols and "cost" not in cols:
        db.execute("ALTER TABLE journal ADD COLUMN cost INTEGER DEFAULT 0")
    for s in _statements(SCHEMA):                   # tables an older journal never had (e.g. `triggers`)
        db.execute(s)
    run_cols = _columns(db, "runs")
    for col in ("trigger", "engine_version", "language"):
        if col not in run_cols:
            db.execute(f"ALTER TABLE runs ADD COLUMN {col} TEXT")


# MIGRATIONS[n] brings a format n-1 journal to format n. Keep every entry: a journal may skip versions.
MIGRATIONS = {1: _to_format_1}
assert sorted(MIGRATIONS) == list(range(1, JOURNAL_FORMAT + 1)), "every format needs a migration"


def file_format(path) -> Optional[int]:
    """The format number of an existing journal file, read without changing it; None if it is not a journal."""
    try:
        db = sqlite3.connect(f"{Path(path).resolve().as_uri()}?mode=ro", uri=True)
        try:
            return db.execute("PRAGMA user_version").fetchone()[0]
        finally:
            db.close()
    except sqlite3.DatabaseError:
        return None


def _too_new(path, found: int) -> JournalFormatError:
    from . import __version__
    return JournalFormatError(
        f"journal {path} uses format {found}, written by a newer ganymede-flow; version {__version__} reads up to "
        f"format {JOURNAL_FORMAT}. Upgrade ganymede-flow and ganymede-flow-cli to use it, or point --journal at "
        f"another file. The file was not changed.")


def dumps(v: Any) -> str:
    return json.dumps(encode(v), ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def loads(s: Optional[str]) -> Any:
    return None if s is None else decode(json.loads(s))


def digest(v: Any) -> str:
    return "sha256:" + hashlib.sha256(dumps(v).encode("utf-8")).hexdigest()


def new_run_id() -> str:
    return "run_" + uuid.uuid4().hex[:8]


def path_key(step) -> tuple:
    """Sort key for step paths: "2" < "3" < "3.0.0" < "3.1.0" < "10"."""
    return tuple(int(x) for x in str(step).split("."))


class Journal:
    def __init__(self, path):
        path = str(path)
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self._lock = threading.RLock()                 # parallel `par` branches share one connection
        self.closed = False
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        try:
            self._upgrade()
        except BaseException:
            self.close()
            raise

    def close(self) -> None:
        """Release the file. Windows cannot delete or move a database that is still open."""
        if not self.closed:
            self.closed = True
            with self._lock:
                self.db.close()

    def __enter__(self) -> "Journal":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    @property
    def format(self) -> int:
        return self.db.execute("PRAGMA user_version").fetchone()[0]

    def _upgrade(self) -> None:
        """Create a new journal at JOURNAL_FORMAT, or bring an older one up to it; refuse a newer one.

        Runs under a write lock (BEGIN IMMEDIATE), so two processes opening the same old file cannot both
        migrate it; each step and the new format number commit together or not at all."""
        if self.format == JOURNAL_FORMAT:
            return
        if self.format > JOURNAL_FORMAT:
            raise _too_new(self.path, self.format)
        saved, self.db.isolation_level = self.db.isolation_level, None     # explicit transactions below
        try:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                found = self.format                     # re-read under the lock: another process may have won
                if found > JOURNAL_FORMAT:
                    raise _too_new(self.path, found)
                is_new = not self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table'").fetchone()
                if is_new:
                    for s in _statements(SCHEMA):
                        self.db.execute(s)
                elif found < JOURNAL_FORMAT:
                    self._backup(found)
                    for n in range(found + 1, JOURNAL_FORMAT + 1):
                        MIGRATIONS[n](self.db)
                self.db.execute(f"PRAGMA user_version = {JOURNAL_FORMAT}")
                self.db.execute("COMMIT")
            except BaseException:
                self.db.execute("ROLLBACK")
                raise
        finally:
            self.db.isolation_level = saved

    def _backup(self, found: int) -> None:
        """Keep a copy of the file as it was before migrating, so an upgrade can always be undone by hand."""
        if self.path == ":memory:":
            return
        target = Path(f"{self.path}.format{found}.bak")
        if target.exists():
            target = Path(f"{self.path}.format{found}.{int(time.time())}.bak")
        # A plain copy, not sqlite3's online backup (which cannot progress while this connection holds the
        # write lock). It is consistent: we hold that lock and have written nothing, so no one else is
        # writing and the file on disk is complete. Uncommitted data would sit in a WAL file, which we never use.
        shutil.copyfile(self.path, target)

    def _one(self, sql, params=()):
        with self._lock:
            row = self.db.execute(sql, params).fetchone()
        return dict(row) if row else None

    def _all(self, sql, params=()):
        with self._lock:
            return [dict(r) for r in self.db.execute(sql, params).fetchall()]

    def _exec(self, sql, params=()):
        with self._lock, self.db:
            self.db.execute(sql, params)

    # ---------------- runs ----------------
    def create_run(self, run_id, flow, args, source, file_path, base_dirs, trigger: str = "cli",
                   language: str = "1") -> None:
        """`trigger` records what started the run: cli, api, hook:<name>, schedule:<name>, recovery.
        The engine version and the source's language version are recorded so a later resume can check them."""
        from . import __version__
        now = time.time()
        self._exec("INSERT INTO runs (run_id, flow, args, source, source_hash, file_path, base_dirs, status, result,"
                   " error, created, updated, trigger, engine_version, language) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   (run_id, flow, dumps(args), source, hashlib.sha256(source.encode("utf-8")).hexdigest(),
                    file_path, json.dumps([str(d) for d in base_dirs]), "running", None, None, now, now, trigger,
                    __version__, language))

    def get_run(self, run_id) -> Optional[dict]:
        return self._one("SELECT * FROM runs WHERE run_id=?", (run_id,))

    def set_status(self, run_id, status, result=None, error=None) -> None:
        self._exec("UPDATE runs SET status=?, result=?, error=?, updated=? WHERE run_id=?",
                   (status, None if result is None else dumps(result), error, time.time(), run_id))

    def list_runs(self, status: Optional[str] = None, limit: Optional[int] = None) -> list:
        sql = "SELECT run_id, flow, status, created, updated, file_path, trigger FROM runs"
        params: list = []
        if status:
            sql += " WHERE status=?"
            params.append(status)
        sql += " ORDER BY created DESC"
        if limit:
            sql += " LIMIT ?"
            params.append(int(limit))
        return self._all(sql, tuple(params))

    def mark_orphans(self) -> list:
        """Runs still marked queued/running belong to a process that no longer exists: mark them interrupted
        (so they can be resumed) and return their ids."""
        with self._lock:
            ids = [r["run_id"] for r in self._all("SELECT run_id FROM runs WHERE status IN ('queued','running')")]
            if ids:
                self._exec("UPDATE runs SET status='interrupted', updated=?, error=COALESCE(error, "
                           "'the process stopped while this run was in progress') "
                           "WHERE status IN ('queued','running')", (time.time(),))
        return ids

    def pending_step(self, run_id) -> Optional[dict]:
        """The step waiting for a human, if any."""
        rows = self._all("SELECT * FROM journal WHERE run_id=? AND sub=0 AND status='pending'", (run_id,))
        return sorted(rows, key=lambda r: path_key(r["step"]))[0] if rows else None

    # ---------------- idempotency keys (webhook retries, API clients that retry) ----------------
    def get_key(self, key: str) -> Optional[str]:
        row = self._one("SELECT run_id FROM triggers WHERE key=?", (key,))
        return row["run_id"] if row else None

    def claim_key(self, key: str, run_id: str) -> None:
        self._exec("INSERT OR IGNORE INTO triggers (key, run_id, created) VALUES (?,?,?)", (key, run_id, time.time()))

    # ---------------- steps ----------------
    def get_step(self, run_id, step) -> Optional[dict]:
        return self._one("SELECT * FROM journal WHERE run_id=? AND step=? AND sub=0", (run_id, str(step)))

    def subs(self, run_id, step) -> list:
        return self._all("SELECT * FROM journal WHERE run_id=? AND step=? AND sub>0 ORDER BY sub",
                         (run_id, str(step)))

    def steps(self, run_id) -> list:
        rows = self._all("SELECT * FROM journal WHERE run_id=?", (run_id,))
        return sorted(rows, key=lambda r: (path_key(r["step"]), r["sub"]))

    def _write_step(self, run_id, step, kind, name, flow, input_hash, input_value, status, output=None) -> None:
        with self._lock, self.db:
            self.db.execute("DELETE FROM journal WHERE run_id=? AND step=? AND sub>0", (run_id, str(step)))
            self.db.execute(
                "INSERT OR REPLACE INTO journal (run_id, step, sub, kind, name, flow, input_hash, input, output,"
                " status, ts) VALUES (?,?,0,?,?,?,?,?,?,?,?)",
                (run_id, str(step), kind, name, flow, input_hash, dumps(input_value),
                 None if output is None else dumps(output), status, time.time()))

    def begin(self, run_id, step, kind, name, flow, input_hash, input_value) -> None:
        """Start a step from scratch (drops any earlier attempt's sub-rows and checkpoint)."""
        self._write_step(run_id, step, kind, name, flow, input_hash, input_value, "started")

    def set_started(self, run_id, step) -> None:
        """Continue an interrupted step in place: keeps its checkpoint and tool-call records."""
        self._exec("UPDATE journal SET status='started', error=NULL, ts=? WHERE run_id=? AND step=? AND sub=0",
                   (time.time(), run_id, str(step)))

    def pend(self, run_id, step, kind, name, flow, input_hash, input_value) -> None:
        self._write_step(run_id, step, kind, name, flow, input_hash, input_value, "pending")

    def record(self, run_id, step, kind, name, flow, input_hash, input_value, output) -> None:
        """Write a step that completed in one go (e.g. a human decision)."""
        self._write_step(run_id, step, kind, name, flow, input_hash, input_value, "ok", output)

    def finish(self, run_id, step, output, rounds=0, tokens_in=0, tokens_out=0, duration_ms=0, cost=0) -> None:
        self._exec("UPDATE journal SET status='ok', output=?, rounds=?, tokens_in=?, tokens_out=?, duration_ms=?,"
                   " cost=?, error=NULL, ts=? WHERE run_id=? AND step=? AND sub=0",
                   (dumps(output), rounds, tokens_in, tokens_out, duration_ms, cost, time.time(), run_id, str(step)))

    def mark_breach(self, run_id, step, record, rounds=0, tokens_in=0, tokens_out=0, duration_ms=0, cost=0) -> None:
        """A budget stopped this step. Recorded as its outcome so replay raises the same breach, whatever
        the timing was (this matters inside `par`), and with the spend it had already caused."""
        self._exec("UPDATE journal SET status='breach', error=?, rounds=?, tokens_in=?, tokens_out=?, duration_ms=?,"
                   " cost=?, ts=? WHERE run_id=? AND step=? AND sub=0",
                   (json.dumps(record), rounds, tokens_in, tokens_out, duration_ms, cost, time.time(),
                    run_id, str(step)))

    def mark_error(self, run_id, step, error) -> None:
        self._exec("UPDATE journal SET status='error', error=?, ts=? WHERE run_id=? AND step=? AND sub=0",
                   (error, time.time(), run_id, str(step)))

    # ---------------- agent conversation checkpoints ----------------
    def save_checkpoint(self, run_id, step, messages, rounds, spent=None) -> None:
        """`spent` = {"in", "out", "cost", "ms"} so far, so budgets stay exact across a resume."""
        s = spent or {}
        self._exec("UPDATE journal SET convo=?, rounds=?, tokens_in=?, tokens_out=?, cost=?, duration_ms=?, ts=?"
                   " WHERE run_id=? AND step=? AND sub=0",
                   (json.dumps(messages, ensure_ascii=False), rounds, s.get("in", 0), s.get("out", 0),
                    s.get("cost", 0), s.get("ms", 0), time.time(), run_id, str(step)))

    def load_checkpoint(self, run_id, step) -> Optional[dict]:
        row = self.get_step(run_id, step)
        if row is None or not row.get("convo"):
            return None
        return {"messages": json.loads(row["convo"]), "rounds": row["rounds"] or 0,
                "spent": {"in": row["tokens_in"] or 0, "out": row["tokens_out"] or 0,
                          "cost": row["cost"] or 0, "ms": row["duration_ms"] or 0}}

    # ---------------- tool calls made inside an agent ----------------
    def find_sub(self, run_id, step, call_id) -> Optional[dict]:
        return self._one("SELECT * FROM journal WHERE run_id=? AND step=? AND sub>0 AND call_id=?",
                         (run_id, str(step), call_id))

    def next_sub(self, run_id, step) -> int:
        row = self._one("SELECT COALESCE(MAX(sub), 0) AS m FROM journal WHERE run_id=? AND step=?",
                        (run_id, str(step)))
        return int(row["m"]) + 1

    def add_sub(self, run_id, step, sub, name, call_id, input_value) -> None:
        self._exec("INSERT OR REPLACE INTO journal (run_id, step, sub, kind, name, call_id, input, status, ts)"
                   " VALUES (?,?,?,'tool',?,?,?,'started',?)",
                   (run_id, str(step), sub, name, call_id, dumps(input_value), time.time()))

    def finish_sub(self, run_id, step, sub, ok, block, duration_ms) -> None:
        text = block.get("content") if isinstance(block, dict) else str(block)
        self._exec("UPDATE journal SET status=?, output=?, error=?, result=?, duration_ms=?, ts=?"
                   " WHERE run_id=? AND step=? AND sub=?",
                   ("ok" if ok else "error", dumps(text) if ok else None, None if ok else text,
                    json.dumps(block, ensure_ascii=False), duration_ms, time.time(), run_id, str(step), sub))
