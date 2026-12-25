"""Journal of a run, stored in SQLite (stdlib, zero setup).

Tables:
  runs     one row per run: pinned source, arguments, status, result; its thread, if it was started in one
  thread_memory  the questions and answers of `memory N per thread` agents, kept across a thread's runs
  thread_state   the latest value of each `state NAME: T per thread` of each thread
  triggers idempotency keys
  journal  one row per effect.
           `step` is a path string naming a top-level effect by its position in the program:
               "0", "1", "2"      sequential effects, in execution order
               "3.0.0", "3.1.0"   effects inside branch 0 / branch 1 of the `par` that took slot 3
           so ids never depend on which parallel branch happens to finish first.
           `sub` > 0 rows are the tool calls an agent made while handling that step.
           For agent rows, `convo` is a checkpoint of the model conversation, written after every
           completed model turn, so an interrupted agent continues instead of starting over.

Run statuses:  queued | running | suspended | done | failed (a `fail` statement) | error (resumable) | interrupted

Ownership (format 5): a queued or running run has an `owner` (the journal object, one per process, working on it)
and a `lease_until`, which that process keeps moving forward while it works (leases.py). Another process takes the
run over only once the lease has run out: `claim_run` is a compare-and-set, `mark_orphans` passes over runs whose
owner is still alive, and `set_status` from a process that no longer owns the run changes nothing. A queued or
running run with no owner (from before format 5, or set so by hand) belongs to no one alive.
Step statuses: started | ok | error | pending (waiting for a human) | breach (a budget stopped it; replayed as the same breach)

Encryption (journal_crypto.py): given a key, the content columns (RUN_CONTENT, STEP_CONTENT) are sealed as they
are written and opened as they are read, so everything above this class sees plain values either way.

Format versions (docs/journal.md): the file's format number is SQLite's `PRAGMA user_version`. Format 1 is
the first; format 2 added thread memory, 3 events, 4 thread state, 5 run ownership. Opening a journal brings an older format up to JOURNAL_FORMAT, after copying the file to
`<name>.format<N>.bak`; a newer format, or an SQLite file with no format number, is refused without touching
the file. Each run also records the engine version and the language version it was started with.

PostgreSQL (journal_pg.py): given a `postgresql://` URL instead of a path, the same class keeps the same tables in
that database, through an object with sqlite3's shape. The SQL below is the subset both understand (ON CONFLICT
DO NOTHING, not INSERT OR IGNORE; a DELETE before an INSERT, not INSERT OR REPLACE); journal_pg translates the rest.

Other backends (journal_store.py is the interface, journal_backends.py opens one by location): TinyDB
(`tinydb:<path>`) and an in-memory mock for tests keep the same rows as documents (journal_docs.py). This class is
the SQL one (SQLite, or PostgreSQL), and the default.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import socket
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Optional

from . import journal_pg
from .errors import GanymedeError
from .journal_crypto import DEFAULT_KEY_ENV, HMAC_PREFIX, JournalKeyError, Sealer, is_sealed, no_key_error
from .journal_seal import (RUN_CONTENT, STEP_CONTENT, THREAD_CONTENT, Sealing, _event_at, _run_at, _state_at,  # noqa: F401
                           _step_at, _thread_at)
from .values import decode, encode

JOURNAL_FORMAT = 5                     # bump with a new entry in MIGRATIONS whenever SCHEMA or replay changes
FINAL = ("done", "failed", "cancelled")                             # run statuses that never change again
LIVE = ("queued", "running")                    # run statuses that a process is working on: they have an owner
ORPHANED = "the process stopped while this run was in progress"
LEASE_SECONDS = 30.0                            # how long a run stays owned after its owner last renewed the lease


def new_owner() -> str:
    """An id for one journal object: who works on the runs it claims. Readable, so `gmd show` can say where."""
    return f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"

# Format 3 added `events` (sent to a run for `event.wait`, kept until it takes them) and the runs' `wake_at`
# (when a suspended run's timed wait ends, readable so `gmd serve` can wake it without the key).
EVENT_SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL, name TEXT NOT NULL, value TEXT,
    ts REAL NOT NULL, step TEXT
);
CREATE INDEX IF NOT EXISTS events_run ON events (run_id, name, id)
"""
MAX_THREAD_ID = 200

# Format 4 added `thread_state`: the latest value of each `state` of each thread, written by a run's step (run_id,
# step) or from outside (`set_thread_state`, source "python:..." or "http:..."; run_id NULL).
STATE_SCHEMA = """
CREATE TABLE IF NOT EXISTS thread_state (
    thread TEXT NOT NULL, name TEXT NOT NULL, value TEXT NOT NULL, run_id TEXT, step TEXT, source TEXT,
    ts REAL NOT NULL, PRIMARY KEY (thread, name)
)
"""

# Format 2 added `thread_memory` and the runs' `thread` and `thread_upto` columns (`memory N per thread`).
THREAD_SCHEMA = """
CREATE TABLE IF NOT EXISTS thread_memory (
    thread TEXT NOT NULL, agent TEXT NOT NULL, seq INTEGER NOT NULL, run_id TEXT NOT NULL, step TEXT NOT NULL,
    question TEXT NOT NULL, answer TEXT NOT NULL, ts REAL NOT NULL,
    PRIMARY KEY (thread, seq), UNIQUE (run_id, step)
);
CREATE INDEX IF NOT EXISTS thread_memory_agent ON thread_memory (thread, agent, seq)
"""

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY, flow TEXT NOT NULL, args TEXT NOT NULL,
    source TEXT NOT NULL, source_hash TEXT NOT NULL, file_path TEXT, base_dirs TEXT NOT NULL,
    status TEXT NOT NULL, result TEXT, error TEXT, created REAL NOT NULL, updated REAL NOT NULL,
    trigger TEXT, engine_version TEXT, language TEXT, thread TEXT, thread_upto INTEGER, wake_at REAL,
    owner TEXT, lease_until REAL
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
""" + ";" + THREAD_SCHEMA + ";" + EVENT_SCHEMA + ";" + STATE_SCHEMA


class JournalFormatError(GanymedeError):
    """The journal file uses a format this version of ganymede-flow cannot read."""


class ThreadError(GanymedeError):
    """A thread id that cannot be used, or a run that needs one and was not given one."""


def check_thread_id(thread: Optional[str]) -> Optional[str]:
    """A thread id is printable text of 1 to MAX_THREAD_ID characters, chosen by the caller (a user or
    conversation id, say). It is stored readable, like a run id, even when the journal is encrypted."""
    if thread is None:
        return None
    if not isinstance(thread, str) or not thread.strip() or len(thread) > MAX_THREAD_ID \
            or not thread.isprintable():
        raise ThreadError(f"a thread id must be printable text of 1 to {MAX_THREAD_ID} characters, not {thread!r}")
    return thread


def _statements(script: str) -> list:
    return [s.strip() for s in script.split(";") if s.strip()]


def _to_format_2(db) -> None:
    """Format 2: memory kept across the runs of a thread. Older runs have no thread; nothing is lost."""
    db.execute("ALTER TABLE runs ADD COLUMN thread TEXT")
    db.execute("ALTER TABLE runs ADD COLUMN thread_upto INTEGER")
    for s in _statements(THREAD_SCHEMA):
        db.execute(s)


# MIGRATIONS[n] takes a format n-1 journal to format n, given the open connection, inside the upgrade's
# transaction. When SCHEMA or replay changes: bump JOURNAL_FORMAT, add MIGRATIONS[JOURNAL_FORMAT], and keep
# every entry (a journal may skip versions).
def _to_format_3(db) -> None:
    """Format 3: events sent to runs, and when a suspended run's timed wait ends. Nothing older changes."""
    db.execute("ALTER TABLE runs ADD COLUMN wake_at REAL")
    for s in _statements(EVENT_SCHEMA):
        db.execute(s)


def _to_format_4(db) -> None:
    """Format 4: the state each thread keeps (`state NAME: T per thread`). Nothing older changes."""
    for s in _statements(STATE_SCHEMA):
        db.execute(s)


def _to_format_5(db) -> None:
    """Format 5: who is working on a queued or running run, and until when (`owner`, `lease_until`). Runs left
    queued or running by an older version get no owner, so they count as orphans, as they did before."""
    db.execute("ALTER TABLE runs ADD COLUMN owner TEXT")
    db.execute("ALTER TABLE runs ADD COLUMN lease_until REAL")


MIGRATIONS: dict = {2: _to_format_2, 3: _to_format_3, 4: _to_format_4, 5: _to_format_5}
assert sorted(MIGRATIONS) == list(range(2, JOURNAL_FORMAT + 1)), "every format after 1 needs a migration"


def file_format(path) -> Optional[int]:
    """The format number of an existing journal file, read without changing it; None if it is not a journal.
    A `postgresql://` URL is read too (0: no journal there yet; None: the server cannot be reached)."""
    if journal_pg.is_database_url(path):
        try:
            return journal_pg.summary(path)[0]
        except Exception:
            return None
    try:
        db = sqlite3.connect(f"{Path(path).resolve().as_uri()}?mode=ro", uri=True)
        try:
            return db.execute("PRAGMA user_version").fetchone()[0]
        finally:
            db.close()
    except sqlite3.DatabaseError:
        return None


def _not_a_journal(path) -> JournalFormatError:
    return JournalFormatError(
        f"{path} has no journal format number, so it is not a ganymede-flow journal (or comes from a build before "
        f"the first release). Move it aside or delete it, or point --journal at another file. The file was not "
        f"changed.")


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


class Journal(Sealing):
    """The journal in a SQLite file (or ":memory:"): the default backend. See journal_store.JournalStore."""

    def __init__(self, path, key: Optional[str] = None, key_env: str = DEFAULT_KEY_ENV):
        """`key`: seal what is written from now on (see journal_crypto.py), and open what was sealed before."""
        self._init_sealing(key, key_env)                # refused before the file is touched
        path = str(path)
        self.is_postgres = journal_pg.is_database_url(path)
        if path != ":memory:" and not self.is_postgres:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.url = path if self.is_postgres else None
        self.path = journal_pg.redact(path) if self.is_postgres else path    # shown in messages: no password
        self._lock = threading.RLock()                 # parallel `par` branches share one connection
        self.closed = False
        self.owner = new_owner()                       # who this object is, for the runs it works on
        self.lease_seconds = LEASE_SECONDS
        if self.is_postgres:
            self.db = journal_pg.connect(path)
        else:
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
                elif found == 0:
                    raise _not_a_journal(self.path)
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
        if self.path == ":memory:" or self.is_postgres:      # PostgreSQL: back it up with pg_dump (docs/journal.md)
            return
        target = Path(f"{self.path}.format{found}.bak")
        if target.exists():
            target = Path(f"{self.path}.format{found}.{int(time.time())}.bak")
        # A plain copy, not sqlite3's online backup (which cannot progress while this connection holds the
        # write lock). It is consistent: we hold that lock and have written nothing, so no one else is
        # writing and the file on disk is complete. Uncommitted data would sit in a WAL file, which we never use.
        shutil.copyfile(self.path, target)

    # ---------------- encryption (sealing itself: journal_seal.Sealing) ----------------
    def _one(self, sql, params=()):
        with self._lock:
            row = self.db.execute(sql, params).fetchone()
        return self._open(dict(row)) if row else None

    def _all(self, sql, params=()):
        with self._lock:
            return [self._open(dict(r)) for r in self.db.execute(sql, params).fetchall()]

    def refuse_unsealed(self, run_id: str) -> None:
        """With a key, a run is resumed only when everything in it is sealed and every replay hash is keyed.

        A plain value cannot show whether it was written by ganymede-flow or put there later by someone who can write
        the file, and a resume would replay it as genuine. Runs from before the key was set are sealed with
        `gmd journal encrypt`, after which they resume again. Without a key there is nothing to check."""
        if self.sealer is None:
            return
        with self._lock:
            plain = self.db.execute(
                "SELECT 1 FROM runs WHERE run_id=? AND (" + " OR ".join(
                    f"({c} IS NOT NULL AND {c} NOT GLOB 'gmd-enc1:*')" for c in RUN_CONTENT)
                + " OR source_hash NOT GLOB 'hmac-sha256:*')", (run_id,)).fetchone()
            plain = plain or self.db.execute(
                "SELECT 1 FROM journal WHERE run_id=? AND (" + " OR ".join(
                    f"({c} IS NOT NULL AND {c} NOT GLOB 'gmd-enc1:*')" for c in STEP_CONTENT)
                + " OR (input_hash IS NOT NULL AND input_hash NOT GLOB 'hmac-sha256:*')) LIMIT 1",
                (run_id,)).fetchone()
            plain = plain or self.db.execute(
                "SELECT 1 FROM events WHERE run_id=? AND value IS NOT NULL AND value NOT GLOB 'gmd-enc1:*' LIMIT 1",
                (run_id,)).fetchone()
        if plain:
            raise JournalKeyError(
                f"run `{run_id}` holds values that are not encrypted, so it is not resumed: a plain value cannot show "
                f"whether the journal file was changed. If the run was started before the journal key was set, run "
                f"`gmd journal encrypt` and resume it again.")

    def encrypted_runs(self) -> int:
        """How many runs hold at least one sealed value (readable without the key)."""
        with self._lock:
            ids = {r[0] for r in self.db.execute(
                "SELECT run_id FROM runs WHERE " + " OR ".join(f"{c} LIKE 'gmd-enc1:%'" for c in RUN_CONTENT))}
            ids |= {r[0] for r in self.db.execute(
                "SELECT run_id FROM journal WHERE " + " OR ".join(f"{c} LIKE 'gmd-enc1:%'" for c in STEP_CONTENT))}
            ids |= {r[0] for r in self.db.execute(
                "SELECT run_id FROM thread_memory WHERE " + " OR ".join(
                    f"{c} LIKE 'gmd-enc1:%'" for c in THREAD_CONTENT))}
            ids |= {r[0] for r in self.db.execute("SELECT run_id FROM events WHERE value LIKE 'gmd-enc1:%'")}
        return len(ids)

    def encrypt_all(self) -> int:
        """Seal every plain value and key every plain hash (`gmd journal encrypt`). Returns how many values were
        plain. Values sealed already are left as they were sealed."""
        return self._rewrite(old=None)[0]

    def rekey(self, old_key: str, old_env: str) -> int:
        """Re-seal everything under this journal's key, opening what is sealed with `old_key` (`gmd journal
        rekey`); plain values are sealed too. Returns how many values were written. Values already under the new
        key (a rekey run twice) are accepted; one that neither key opens stops it and changes nothing."""
        old = Sealer(old_key, old_env)
        if old.same_key(self.sealer):
            raise JournalKeyError(f"{old_env} holds the same key as {self.key_env}: set {self.key_env} to the new "
                                  f"key and {old_env} to the old one")
        plain, sealed = self._rewrite(old=old)
        return plain + sealed

    def _rewrite(self, old) -> tuple:
        """Seal every content value under this journal's key, in one transaction, then rebuild the file (VACUUM)
        so the old contents do not linger in SQLite's free pages. `old` (a Sealer or None) opens values sealed
        under a previous key; None leaves sealed values as they are. Returns (plain values sealed, sealed values
        re-sealed)."""
        if self.sealer is None:
            raise no_key_error("(any)", self.key_env)
        counts = [0, 0]

        def fresh(value, where):
            return self._reseal(value, where, old, counts)

        def hashed(stored, recompute):
            return self._rehash(stored, recompute, old)

        with self._lock, self.db:
            for r in self.db.execute("SELECT * FROM runs").fetchall():
                r = dict(r)
                out = {c: fresh(r[c], _run_at(r["run_id"], c)) for c in RUN_CONTENT}
                source = out["source"][0]
                h = (self._key_hash_source(r["source_hash"]) if old is None or source is None
                     else self._key_hash_source(hashlib.sha256(source.encode("utf-8")).hexdigest()))
                self.db.execute(f"UPDATE runs SET {', '.join(f'{c}=?' for c in RUN_CONTENT)}, source_hash=? "
                                f"WHERE run_id=?", (*(v for _, v in out.values()), h, r["run_id"]))
            for r in self.db.execute("SELECT * FROM journal").fetchall():
                r = dict(r)
                out = {c: fresh(r[c], _step_at(r["run_id"], r["step"], r["sub"], c)) for c in STEP_CONTENT}
                h = hashed(r["input_hash"], lambda: digest({"kind": r["kind"], "name": r["name"],
                                                            "input": loads(out["input"][0])}))
                self.db.execute(f"UPDATE journal SET {', '.join(f'{c}=?' for c in STEP_CONTENT)}, input_hash=? "
                                f"WHERE run_id=? AND step=? AND sub=?",
                                (*(v for _, v in out.values()), h, r["run_id"], r["step"], r["sub"]))
            for r in self.db.execute("SELECT * FROM thread_memory").fetchall():
                r = dict(r)
                out = {c: fresh(r[c], _thread_at(r["thread"], r["run_id"], r["step"], c)) for c in THREAD_CONTENT}
                self.db.execute("UPDATE thread_memory SET question=?, answer=? WHERE thread=? AND seq=?",
                                (out["question"][1], out["answer"][1], r["thread"], r["seq"]))
            for r in self.db.execute("SELECT * FROM events").fetchall():
                _, sealed = fresh(r["value"], _event_at(r["run_id"], r["id"], r["name"]))
                self.db.execute("UPDATE events SET value=? WHERE id=?", (sealed, r["id"]))
            for r in self.db.execute("SELECT * FROM thread_state").fetchall():
                _, sealed = fresh(r["value"], _state_at(r["thread"], r["name"]))
                self.db.execute("UPDATE thread_state SET value=? WHERE thread=? AND name=?",
                                (sealed, r["thread"], r["name"]))
        with self._lock:
            self.db.execute("VACUUM")
        return tuple(counts)

    def _exec(self, sql, params=()):
        with self._lock, self.db:
            self.db.execute(sql, params)

    # ---------------- runs ----------------
    def create_run(self, run_id, flow, args, source, file_path, base_dirs, trigger: str = "cli",
                   language: str = "1", thread: Optional[str] = None) -> None:
        """`trigger` records what started the run: cli, api, hook:<name>, schedule:<name>, recovery,
        eval. The engine version and the source's language version are recorded so a later resume can check them.
        A run in a `thread` also records how far that thread's memory went when it started (`thread_upto`): what
        it remembers from earlier runs stays the same when it is resumed, whatever other runs add meanwhile."""
        from . import __version__
        check_thread_id(thread)
        now = time.time()
        with self._lock, self.db:
            upto = None
            if thread is not None:
                upto = self.db.execute("SELECT COALESCE(MAX(seq), 0) FROM thread_memory WHERE thread=?",
                                       (thread,)).fetchone()[0]
            self.db.execute(
                "INSERT INTO runs (run_id, flow, args, source, source_hash, file_path, base_dirs, status, result,"
                " error, created, updated, trigger, engine_version, language, thread, thread_upto, owner, lease_until)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (run_id, flow, self._seal(dumps(args), _run_at(run_id, "args")),
                 self._seal(source, _run_at(run_id, "source")),
                 self._key_hash_source(hashlib.sha256(source.encode("utf-8")).hexdigest()),
                 file_path, json.dumps([str(d) for d in base_dirs]), "running", None, None, now, now, trigger,
                 __version__, language, thread, upto, self.owner, now + self.lease_seconds))

    def get_run(self, run_id) -> Optional[dict]:
        return self._one("SELECT * FROM runs WHERE run_id=?", (run_id,))

    def set_status(self, run_id, status, result=None, error=None, wake_at: Optional[float] = None) -> None:
        """A cancelled run stays cancelled, whatever the code that was running it says afterwards. `wake_at`: for a
        suspended run, when its earliest timed wait ends (`gmd serve` wakes it then).

        A run another process owns is left alone: a process whose lease ran out, and whose run was taken over,
        cannot overwrite what the new owner records. A status other than queued or running gives up the run."""
        keep = status in LIVE
        self._exec("UPDATE runs SET status=?, result=?, error=?, updated=?, wake_at=?"
                   + ("" if keep else ", owner=NULL, lease_until=NULL")
                   + " WHERE run_id=? AND status != 'cancelled' AND (owner IS NULL OR owner=?)",
                   (status, self._seal(None if result is None else dumps(result), _run_at(run_id, "result")),
                    self._seal(error, _run_at(run_id, "error")), time.time(), wake_at, run_id, self.owner))

    def claim_run(self, run_id, from_statuses, to_status: str = "running", now: Optional[float] = None) -> bool:
        """Take a run to work on, in one step that no other process can interleave with: it moves from one of
        `from_statuses` to `to_status` (queued or running), owned by this journal object. A run another process
        owns can be taken only once its lease has run out; a running run of this object's own cannot be taken
        again (it is being worked on), a queued one can (`gmd serve` queues a run before working on it).
        False, and nothing changes, if the run is not in one of those statuses or is someone else's."""
        assert to_status in LIVE
        now = time.time() if now is None else now
        froms = tuple(from_statuses)
        with self._lock, self.db:
            n = self.db.execute(
                "UPDATE runs SET status=?, owner=?, lease_until=?, updated=? WHERE run_id=? "
                f"AND status IN ({','.join('?' * len(froms))}) "
                "AND (status NOT IN ('queued', 'running') OR owner IS NULL OR lease_until IS NULL OR lease_until < ? "
                "OR (status = 'queued' AND owner = ?))",
                (to_status, self.owner, now + self.lease_seconds, now, run_id, *froms, now, self.owner)).rowcount
        return n > 0

    def renew_leases(self, now: Optional[float] = None) -> int:
        """Move forward the lease of every queued or running run this object owns; how many there were."""
        now = time.time() if now is None else now
        with self._lock, self.db:
            return self.db.execute(
                "UPDATE runs SET lease_until=? WHERE owner=? AND status IN ('queued', 'running')",
                (now + self.lease_seconds, self.owner)).rowcount

    def run_owner(self, run_id) -> tuple:
        """(status, owner, lease_until) of a run, read without opening anything sealed; (None, None, None) if
        there is no such run."""
        with self._lock:
            row = self.db.execute("SELECT status, owner, lease_until FROM runs WHERE run_id=?", (run_id,)).fetchone()
        return (row[0], row[1], row[2]) if row else (None, None, None)

    def cancel(self, run_id) -> bool:
        """Mark a run cancelled, for good. False if it had already ended (done, failed or cancelled)."""
        with self._lock, self.db:
            n = self.db.execute(
                "UPDATE runs SET status='cancelled', error=?, wake_at=NULL, updated=?, owner=NULL, lease_until=NULL "
                "WHERE run_id=? AND status NOT IN "
                f"({','.join('?' * len(FINAL))})",
                (self._seal("cancelled", _run_at(run_id, "error")), time.time(), run_id, *FINAL)).rowcount
        return n > 0

    def is_cancelled(self, run_id) -> bool:
        with self._lock:
            row = self.db.execute("SELECT status FROM runs WHERE run_id=?", (run_id,)).fetchone()
        return row is not None and row[0] == "cancelled"

    def due_runs(self, now: float) -> list:
        """Suspended runs whose timed wait (`time.sleep`, an `event.wait` timeout) has ended by `now`."""
        with self._lock:
            return [r[0] for r in self.db.execute(
                "SELECT run_id FROM runs WHERE status='suspended' AND wake_at IS NOT NULL AND wake_at <= ? "
                "ORDER BY wake_at", (now,))]

    def list_runs(self, status: Optional[str] = None, limit: Optional[int] = None,
                  thread: Optional[str] = None) -> list:
        sql = "SELECT run_id, flow, status, created, updated, file_path, trigger, thread FROM runs"
        params: list = []
        where = [(c, v) for c, v in (("status", status), ("thread", thread)) if v]
        if where:
            sql += " WHERE " + " AND ".join(f"{c}=?" for c, _ in where)
            params += [v for _, v in where]
        sql += " ORDER BY created DESC"
        if limit:
            sql += " LIMIT ?"
            params.append(int(limit))
        return self._all(sql, tuple(params))

    def mark_orphans(self, own: bool = True, now: Optional[float] = None) -> list:
        """Queued or running runs whose owner is gone: mark them interrupted (so they can be resumed) and return
        their ids. A run is orphaned when it has no owner or its owner's lease has run out; with `own`, also when
        this object owns it (its owner says its work is over: a server shutting down, or one just started).
        Runs another process is still working on are left alone."""
        now = time.time() if now is None else now
        where = ("status IN ('queued','running') AND (owner IS NULL OR lease_until IS NULL OR lease_until < ?"
                 + (" OR owner = ?)" if own else ")"))
        params = (now, self.owner) if own else (now,)
        with self._lock, self.db:
            ids = [r[0] for r in self.db.execute(f"SELECT run_id FROM runs WHERE {where}", params).fetchall()]
            for run_id in ids:                  # one by one: with a key, the message is sealed for its run
                self.db.execute("UPDATE runs SET status='interrupted', updated=?, owner=NULL, lease_until=NULL, "
                                f"error=COALESCE(error, ?) WHERE run_id=? AND {where}",
                                (now, self._seal(ORPHANED, _run_at(run_id, "error")), run_id, *params))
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
        self._exec("INSERT INTO triggers (key, run_id, created) VALUES (?,?,?) ON CONFLICT DO NOTHING",
                   (key, run_id, time.time()))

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
            self.db.execute("DELETE FROM journal WHERE run_id=? AND step=?", (run_id, str(step)))   # with sub-rows
            self.db.execute(
                "INSERT INTO journal (run_id, step, sub, kind, name, flow, input_hash, input, output,"
                " status, ts) VALUES (?,?,0,?,?,?,?,?,?,?,?)",
                (run_id, str(step), kind, name, flow, self._key_hash(input_hash),
                 self._seal(dumps(input_value), _step_at(run_id, step, 0, "input")),
                 self._seal(None if output is None else dumps(output), _step_at(run_id, step, 0, "output")),
                 status, time.time()))

    def begin(self, run_id, step, kind, name, flow, input_hash, input_value) -> None:
        """Start a step from scratch (drops any earlier attempt's sub-rows and checkpoint)."""
        self._write_step(run_id, step, kind, name, flow, input_hash, input_value, "started")

    def set_started(self, run_id, step) -> None:
        """Continue an interrupted step in place: keeps its checkpoint and tool-call records."""
        self._exec("UPDATE journal SET status='started', error=NULL, ts=? WHERE run_id=? AND step=? AND sub=0",
                   (time.time(), run_id, str(step)))

    def pend(self, run_id, step, kind, name, flow, input_hash, input_value, output=None) -> None:
        """A step waiting. `output` keeps what the wait must remember, such as when it ends ({"until": ...})."""
        self._write_step(run_id, step, kind, name, flow, input_hash, input_value, "pending", output)

    def pending_steps(self, run_id) -> list:
        """Every step the run is waiting on (several, in different `par` branches), in step order."""
        rows = self._all("SELECT * FROM journal WHERE run_id=? AND sub=0 AND status='pending'", (run_id,))
        return sorted(rows, key=lambda r: path_key(r["step"]))

    def next_wake(self, run_id) -> Optional[float]:
        """When the earliest timed wait the run is suspended in ends, or None."""
        ends = [(loads(r["output"]) or {}).get("until") for r in self.pending_steps(run_id)
                if r["kind"] in ("event", "time") and r["output"]]
        ends = [e for e in ends if e is not None]
        return min(ends) if ends else None

    # ---------------- events (`event.wait`) ----------------
    def add_event(self, run_id, name: str, value: Any) -> int:
        """Keep an event sent to a run until an `event.wait` of that name takes it. Returns its id."""
        with self._lock, self.db:
            cur = self.db.execute("INSERT INTO events (run_id, name, value, ts) VALUES (?,?,NULL,?)",
                                  (run_id, name, time.time()))
            event_id = cur.lastrowid
            self.db.execute("UPDATE events SET value=? WHERE id=?",
                            (self._seal(dumps(value), _event_at(run_id, event_id, name)), event_id))
        return event_id

    def take_event(self, run_id, name: str, step) -> tuple:
        """(True, value) for the event of `name` that the `event.wait` at `step` takes: the one it took already, if
        an earlier session got that far, else the oldest not taken. (False, None) if there is none."""
        with self._lock, self.db:
            row = self.db.execute("SELECT * FROM events WHERE run_id=? AND name=? AND step=?",
                                  (run_id, name, str(step))).fetchone()
            if row is None:
                row = self.db.execute("SELECT * FROM events WHERE run_id=? AND name=? AND step IS NULL "
                                      "ORDER BY id LIMIT 1", (run_id, name)).fetchone()
                if row is None:
                    return False, None
                self.db.execute("UPDATE events SET step=? WHERE id=?", (str(step), row["id"]))
        value = row["value"]
        if is_sealed(value):
            if self.sealer is None:
                raise no_key_error(run_id, self.key_env)
            value = self.sealer.open(value, _event_at(run_id, row["id"], name))
        elif self.sealer is not None:
            raise JournalKeyError(f"event `{name}` sent to run `{run_id}` is not encrypted, so it is not given to the "
                                  f"run: a plain value cannot show whether the journal file was changed")
        return True, loads(value)

    def events(self, run_id) -> list:
        """The events sent to a run, oldest first: {id, name, ts, step} (step: the wait that took it, or None)."""
        with self._lock:
            return [dict(r) for r in self.db.execute(
                "SELECT id, name, ts, step FROM events WHERE run_id=? ORDER BY id", (run_id,))]

    def record(self, run_id, step, kind, name, flow, input_hash, input_value, output) -> None:
        """Write a step that completed in one go (e.g. a human decision)."""
        self._write_step(run_id, step, kind, name, flow, input_hash, input_value, "ok", output)

    def finish(self, run_id, step, output, rounds=0, tokens_in=0, tokens_out=0, duration_ms=0, cost=0) -> None:
        self._exec("UPDATE journal SET status='ok', output=?, rounds=?, tokens_in=?, tokens_out=?, duration_ms=?,"
                   " cost=?, error=NULL, ts=? WHERE run_id=? AND step=? AND sub=0",
                   (self._seal(dumps(output), _step_at(run_id, step, 0, "output")), rounds, tokens_in, tokens_out,
                    duration_ms, cost, time.time(), run_id, str(step)))

    def mark_breach(self, run_id, step, record, rounds, tokens_in, tokens_out, duration_ms, cost) -> None:
        """A budget stopped this step. Recorded as its outcome so replay raises the same breach, whatever
        the timing was (this matters inside `par`), and with the spend it had already caused: no defaults, so a
        breach is never recorded as free by leaving the spend out."""
        self._exec("UPDATE journal SET status='breach', error=?, rounds=?, tokens_in=?, tokens_out=?, duration_ms=?,"
                   " cost=?, ts=? WHERE run_id=? AND step=? AND sub=0",
                   (self._seal(json.dumps(record), _step_at(run_id, step, 0, "error")), rounds, tokens_in,
                    tokens_out, duration_ms, cost, time.time(), run_id, str(step)))

    def mark_caught(self, run_id, step, record, rounds=0, tokens_in=0, tokens_out=0, duration_ms=0, cost=0) -> None:
        """The step failed inside a `try`, which turned the failure into a value. Like a breach,
        that failure is the step's outcome: replay raises it again, so the flow takes the same path. `record` is
        {"kind", "message"}, as the flow saw it."""
        self._exec("UPDATE journal SET status='caught', error=?, rounds=?, tokens_in=?, tokens_out=?, duration_ms=?,"
                   " cost=?, ts=? WHERE run_id=? AND step=? AND sub=0",
                   (self._seal(json.dumps(record, ensure_ascii=False), _step_at(run_id, step, 0, "error")), rounds,
                    tokens_in, tokens_out, duration_ms, cost, time.time(), run_id, str(step)))

    def mark_error(self, run_id, step, error) -> None:
        self._exec("UPDATE journal SET status='error', error=?, ts=? WHERE run_id=? AND step=? AND sub=0",
                   (self._seal(error, _step_at(run_id, step, 0, "error")), time.time(), run_id, str(step)))

    # ---------------- agent conversation checkpoints ----------------
    def save_checkpoint(self, run_id, step, messages, rounds, spent=None) -> None:
        """`spent` = {"in", "out", "cost", "ms"} so far, so budgets stay exact across a resume."""
        s = spent or {}
        self._exec("UPDATE journal SET convo=?, rounds=?, tokens_in=?, tokens_out=?, cost=?, duration_ms=?, ts=?"
                   " WHERE run_id=? AND step=? AND sub=0",
                   (self._seal(json.dumps(messages, ensure_ascii=False), _step_at(run_id, step, 0, "convo")),
                    rounds, s.get("in", 0), s.get("out", 0),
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
        with self._lock, self.db:
            self.db.execute("DELETE FROM journal WHERE run_id=? AND step=? AND sub=?", (run_id, str(step), sub))
            self.db.execute("INSERT INTO journal (run_id, step, sub, kind, name, call_id, input, status, ts)"
                            " VALUES (?,?,?,'tool',?,?,?,'started',?)",
                            (run_id, str(step), sub, name, call_id,
                             self._seal(dumps(input_value), _step_at(run_id, step, sub, "input")), time.time()))

    def finish_sub(self, run_id, step, sub, ok, block, duration_ms) -> None:
        text = block.get("content") if isinstance(block, dict) else str(block)
        self._exec("UPDATE journal SET status=?, output=?, error=?, result=?, duration_ms=?, ts=?"
                   " WHERE run_id=? AND step=? AND sub=?",
                   ("ok" if ok else "error",
                    self._seal(dumps(text) if ok else None, _step_at(run_id, step, sub, "output")),
                    self._seal(None if ok else text, _step_at(run_id, step, sub, "error")),
                    self._seal(json.dumps(block, ensure_ascii=False), _step_at(run_id, step, sub, "result")),
                    duration_ms, time.time(), run_id, str(step), sub))

    # ---------------- thread memory (`memory N per thread`) ----------------
    def add_exchange(self, thread, agent, run_id, step, question: str, answer: str) -> None:
        """Keep a finished call's question and answer in its thread. Once per step: a replay of the same step (a
        resumed run) adds nothing, and one whose earlier session stopped before this was written adds it now."""
        # One statement, so two processes adding to the same thread cannot take the same `seq`.
        self._exec("INSERT INTO thread_memory (thread, agent, seq, run_id, step, question, answer, ts)"
                   " SELECT ?, ?, COALESCE(MAX(seq), 0) + 1, ?, ?, ?, ?, ? FROM thread_memory WHERE thread=?"
                   " ON CONFLICT DO NOTHING",
                   (thread, agent, run_id, str(step),
                    self._seal(question, _thread_at(thread, run_id, step, "question")),
                    self._seal(answer, _thread_at(thread, run_id, step, "answer")), time.time(), thread))

    def thread_history(self, thread, agent, upto: Optional[int], n: int) -> list:
        """The last `n` (question, answer) pairs of `agent` in `thread`, oldest first, among those written before
        `upto` (the run's starting point; None for all)."""
        sql, params = "SELECT * FROM thread_memory WHERE thread=? AND agent=?", [thread, agent]
        if upto is not None:
            sql += " AND seq<=?"
            params.append(upto)
        with self._lock:
            rows = [dict(r) for r in self.db.execute(sql + " ORDER BY seq DESC LIMIT ?", (*params, int(n)))]
        return [(r["question"], r["answer"]) for r in map(self._open_exchange, reversed(rows))]

    def thread_exchanges(self, thread, agent: Optional[str] = None) -> list:
        """Everything a thread remembers, oldest first: {agent, seq, run_id, step, question, answer, ts}."""
        sql, params = "SELECT * FROM thread_memory WHERE thread=?", [thread]
        if agent:
            sql += " AND agent=?"
            params.append(agent)
        with self._lock:
            rows = [dict(r) for r in self.db.execute(sql + " ORDER BY seq", params)]
        return [self._open_exchange(r) for r in rows]

    def list_threads(self) -> list:
        """Every thread that has runs, memory or state: {thread, runs, exchanges, agents, state (names), last}, most
        recent first.
        Needs no key: thread ids, counts and times are not encrypted."""
        out: dict = {}
        with self._lock:
            for t, runs, last in self.db.execute(
                    "SELECT thread, COUNT(*), MAX(updated) FROM runs WHERE thread IS NOT NULL GROUP BY thread"):
                out[t] = {"thread": t, "runs": runs, "exchanges": 0, "agents": [], "state": [], "last": last}
            for t, agent, n, last in self.db.execute(
                    "SELECT thread, agent, COUNT(*), MAX(ts) FROM thread_memory GROUP BY thread, agent"):
                e = out.setdefault(t, {"thread": t, "runs": 0, "exchanges": 0, "agents": [], "state": [],
                                       "last": last})
                e["exchanges"] += n
                e["agents"].append(agent)
                e["last"] = max(e["last"] or 0, last)
            for t, name, last in self.db.execute("SELECT thread, name, ts FROM thread_state"):
                e = out.setdefault(t, {"thread": t, "runs": 0, "exchanges": 0, "agents": [], "state": [],
                                       "last": last})
                e["state"].append(name)
                e["last"] = max(e["last"] or 0, last)
        for e in out.values():
            e["agents"].sort()
            e["state"].sort()
        return sorted(out.values(), key=lambda e: -(e["last"] or 0))

    def idle_threads(self, idle_seconds: float, now: Optional[float] = None, thread: Optional[str] = None) -> list:
        """Threads (only `thread`, if given) that remember something (memory or state) and have been idle for
        longer than `idle_seconds`: no exchange added, no state written and no run of theirs created or changed
        since, and no run of theirs
        still waiting (running, queued or suspended), which would expect the memory to be there when it goes
        on. Needs no key."""
        sql, params = self._idle_sql(idle_seconds, now, thread)
        with self._lock:
            return sorted(r[0] for r in self.db.execute(sql, params))

    @staticmethod
    def _idle_sql(idle_seconds: float, now: Optional[float], thread: Optional[str]) -> tuple:
        cutoff = (time.time() if now is None else now) - idle_seconds
        where = "WHERE m.thread = ? " if thread is not None else ""
        kept = "(SELECT thread, ts FROM thread_memory UNION ALL SELECT thread, ts FROM thread_state)"
        sql = (f"SELECT m.thread FROM {kept} m {where}GROUP BY m.thread HAVING MAX(m.ts) < ?"
               " AND NOT EXISTS (SELECT 1 FROM runs r WHERE r.thread = m.thread"
               " AND (r.updated >= ? OR r.status IN ('running', 'queued', 'suspended')))")
        return sql, ([thread] if thread is not None else []) + [cutoff, cutoff]

    def expire_threads(self, idle_seconds: float, now: Optional[float] = None, thread: Optional[str] = None) -> dict:
        """Forget what idle threads remember (see `idle_threads`), memory and state, as `clear_thread` does:
        {thread: exchanges and state values deleted}. Their runs stay. Each delete checks again
        that the thread is idle, in the same transaction, so a run another process starts in it meanwhile keeps
        what it needs."""
        out = {}
        for t in self.idle_threads(idle_seconds, now, thread):
            sql, params = self._idle_sql(idle_seconds, now, t)
            with self._lock, self.db:
                if self.db.execute(sql, params).fetchone() is None:
                    continue
                n = self.db.execute("DELETE FROM thread_memory WHERE thread = ?", [t]).rowcount
                n += self.db.execute("DELETE FROM thread_state WHERE thread = ?", [t]).rowcount
            if n:
                out[t] = n
        if any(out.values()):
            with self._lock:
                self.db.execute("VACUUM")
        return out

    # ---------------- thread state (`state NAME: T per thread`) ----------------
    def set_state(self, thread, name: str, value: Any, *, run_id: Optional[str] = None, step=None,
                  source: str = "run") -> None:
        """Replace a thread's value of state `name` (plain JSON data, checked by the caller)."""
        text = json.dumps(value, ensure_ascii=False, sort_keys=True)
        with self._lock, self.db:
            self.db.execute("DELETE FROM thread_state WHERE thread=? AND name=?", (thread, name))
            self.db.execute("INSERT INTO thread_state (thread, name, value, run_id, step, source, ts)"
                            " VALUES (?,?,?,?,?,?,?)",
                            (thread, name, self._seal(text, _state_at(thread, name)), run_id,
                             None if step is None else str(step), source, time.time()))

    def get_state(self, thread, name: str) -> tuple:
        """(True, value as plain JSON data) if the thread holds state `name`, else (False, None)."""
        row = self._one("SELECT * FROM thread_state WHERE thread=? AND name=?", (thread, name))
        return (False, None) if row is None else (True, self._open_state(dict(row))["value"])

    def thread_state(self, thread) -> list:
        """Every state value a thread holds, by name: {name, value, run_id, step, source, ts}."""
        rows = self._all("SELECT * FROM thread_state WHERE thread=? ORDER BY name", (thread,))
        return [self._open_state(dict(r)) for r in rows]

    def clear_thread(self, thread, agent: Optional[str] = None, state: Optional[str] = None) -> tuple:
        """Forget what a thread remembers: its memory and its state, or only agent `agent`'s memory and state
        `state`, when either is given. Returns (exchanges deleted, state values deleted). Runs keep their record,
        steps included; only what later runs would see goes. The file is rebuilt (VACUUM) so the deleted text does
        not stay in its free space."""
        everything = not agent and not state
        with self._lock, self.db:
            exchanges = values = 0
            if everything or agent:
                exchanges = self.db.execute("DELETE FROM thread_memory WHERE thread=?" + (" AND agent=?" if agent
                                            else ""), [thread] + ([agent] if agent else [])).rowcount
            if everything or state:
                values = self.db.execute("DELETE FROM thread_state WHERE thread=?" + (" AND name=?" if state
                                         else ""), [thread] + ([state] if state else [])).rowcount
        if exchanges or values:
            with self._lock:
                self.db.execute("VACUUM")
        return exchanges, values
