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

Encryption (journal_crypto.py): given a key, the content columns (RUN_CONTENT, STEP_CONTENT) are sealed as they
are written and opened as they are read, so everything above this class sees plain values either way.

Format versions (docs/journal.md): the file's format number is SQLite's `PRAGMA user_version`. Format 1 is
the first. Opening a journal brings an older format up to JOURNAL_FORMAT, after copying the file to
`<name>.format<N>.bak`; a newer format, or an SQLite file with no format number, is refused without touching
the file. Each run also records the engine version and the language version it was started with.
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
from .journal_crypto import DEFAULT_KEY_ENV, HMAC_PREFIX, JournalKeyError, Sealer, is_sealed, no_key_error
from .values import decode, encode

JOURNAL_FORMAT = 1                     # bump with a new entry in MIGRATIONS whenever SCHEMA or replay changes
RUN_CONTENT = ("args", "source", "result", "error")                 # sealed when the journal has a key
STEP_CONTENT = ("input", "output", "error", "convo", "result")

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

class JournalFormatError(GanymedeError):
    """The journal file uses a format this version of ganymede-flow cannot read."""


def _statements(script: str) -> list:
    return [s.strip() for s in script.split(";") if s.strip()]


# MIGRATIONS[n] takes a format n-1 journal to format n, given the open connection, inside the upgrade's
# transaction. Format 1 is the first released format, so there are none yet. When SCHEMA or replay changes:
# bump JOURNAL_FORMAT, add MIGRATIONS[JOURNAL_FORMAT], and keep every entry (a journal may skip versions).
MIGRATIONS: dict = {}
assert sorted(MIGRATIONS) == list(range(2, JOURNAL_FORMAT + 1)), "every format after 1 needs a migration"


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


def _run_at(run_id, column) -> str:
    return f"run {run_id}|{column}"


def _step_at(run_id, step, sub, column) -> str:
    return f"run {run_id}|{step}|{sub}|{column}"


class Journal:
    def __init__(self, path, key: Optional[str] = None, key_env: str = DEFAULT_KEY_ENV):
        """`key`: seal what is written from now on (see journal_crypto.py), and open what was sealed before."""
        self.key_env = key_env
        self.sealer = Sealer(key, key_env) if key else None     # refused before the file is touched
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
        if self.path == ":memory:":
            return
        target = Path(f"{self.path}.format{found}.bak")
        if target.exists():
            target = Path(f"{self.path}.format{found}.{int(time.time())}.bak")
        # A plain copy, not sqlite3's online backup (which cannot progress while this connection holds the
        # write lock). It is consistent: we hold that lock and have written nothing, so no one else is
        # writing and the file on disk is complete. Uncommitted data would sit in a WAL file, which we never use.
        shutil.copyfile(self.path, target)

    # ---------------- encryption ----------------
    def _seal(self, text: Optional[str], where: str) -> Optional[str]:
        return self.sealer.seal(text, where) if self.sealer else text

    def _key_hash(self, h: Optional[str]) -> Optional[str]:
        return self.sealer.keyed_hash(h) if self.sealer else h

    def same_input(self, stored: Optional[str], h: str) -> bool:
        """Does a journaled step's input hash match `h` (a plain `sha256:` digest)? Works for keyed hashes too."""
        return self.sealer.same_hash(stored, h) if self.sealer else stored == h

    def _open(self, row: dict) -> dict:
        """Open the sealed values of a `runs` or `journal` row (a row of other columns passes through)."""
        run_id = row.get("run_id")
        if "step" in row and "sub" in row:
            columns, where = STEP_CONTENT, lambda c: _step_at(run_id, row["step"], row["sub"], c)
        else:
            columns, where = RUN_CONTENT, lambda c: _run_at(run_id, c)
        for c in columns:
            if is_sealed(row.get(c)):
                if self.sealer is None:
                    raise no_key_error(run_id, self.key_env)
                row[c] = self.sealer.open(row[c], where(c))
        return row

    def _one(self, sql, params=()):
        with self._lock:
            row = self.db.execute(sql, params).fetchone()
        return self._open(dict(row)) if row else None

    def _all(self, sql, params=()):
        with self._lock:
            return [self._open(dict(r)) for r in self.db.execute(sql, params).fetchall()]

    def refuse_unsealed(self, run_id: str) -> None:
        """With a key, a run is resumed only when everything in it is sealed and every replay hash is keyed.

        A plain value cannot show whether it was written by Ganymede or put there later by someone who can write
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
            if value is None:
                return None, None
            if not is_sealed(value):
                counts[0] += 1
                return value, self.sealer.seal(value, where)
            if old is None:
                return None, value                  # left as it is (encrypt: it is under this key already)
            for s in (old, self.sealer):
                try:
                    text = s.open(value, where)
                except JournalKeyError:
                    continue
                counts[1] += 1
                return text, self.sealer.seal(text, where)
            raise JournalKeyError(f"cannot decrypt {where.split('|')[0]} with the key in {old.env_name} or the "
                                  f"one in {self.key_env}; nothing was changed")

        def hashed(stored, recompute):
            """A replay hash under this key. A plain `sha256:` one is keyed as it is; one keyed under the old
            key cannot be unkeyed, so it is computed again from the opened value."""
            if stored is None or old is None or not stored.startswith(HMAC_PREFIX):
                return self._key_hash(stored)
            return self._key_hash(recompute())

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
        with self._lock:
            self.db.execute("VACUUM")
        return tuple(counts)

    def _key_hash_source(self, h: Optional[str]) -> Optional[str]:
        """`source_hash` is a bare hex digest; keyed, it takes the `hmac-sha256:` form."""
        return self._key_hash(h if h is None or ":" in h else f"sha256:{h}") if self.sealer else h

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
                   (run_id, flow, self._seal(dumps(args), _run_at(run_id, "args")),
                    self._seal(source, _run_at(run_id, "source")),
                    self._key_hash_source(hashlib.sha256(source.encode("utf-8")).hexdigest()),
                    file_path, json.dumps([str(d) for d in base_dirs]), "running", None, None, now, now, trigger,
                    __version__, language))

    def get_run(self, run_id) -> Optional[dict]:
        return self._one("SELECT * FROM runs WHERE run_id=?", (run_id,))

    def set_status(self, run_id, status, result=None, error=None) -> None:
        self._exec("UPDATE runs SET status=?, result=?, error=?, updated=? WHERE run_id=?",
                   (status, self._seal(None if result is None else dumps(result), _run_at(run_id, "result")),
                    self._seal(error, _run_at(run_id, "error")), time.time(), run_id))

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

    def pend(self, run_id, step, kind, name, flow, input_hash, input_value) -> None:
        self._write_step(run_id, step, kind, name, flow, input_hash, input_value, "pending")

    def record(self, run_id, step, kind, name, flow, input_hash, input_value, output) -> None:
        """Write a step that completed in one go (e.g. a human decision)."""
        self._write_step(run_id, step, kind, name, flow, input_hash, input_value, "ok", output)

    def finish(self, run_id, step, output, rounds=0, tokens_in=0, tokens_out=0, duration_ms=0, cost=0) -> None:
        self._exec("UPDATE journal SET status='ok', output=?, rounds=?, tokens_in=?, tokens_out=?, duration_ms=?,"
                   " cost=?, error=NULL, ts=? WHERE run_id=? AND step=? AND sub=0",
                   (self._seal(dumps(output), _step_at(run_id, step, 0, "output")), rounds, tokens_in, tokens_out,
                    duration_ms, cost, time.time(), run_id, str(step)))

    def mark_breach(self, run_id, step, record, rounds=0, tokens_in=0, tokens_out=0, duration_ms=0, cost=0) -> None:
        """A budget stopped this step. Recorded as its outcome so replay raises the same breach, whatever
        the timing was (this matters inside `par`), and with the spend it had already caused."""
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
        self._exec("INSERT OR REPLACE INTO journal (run_id, step, sub, kind, name, call_id, input, status, ts)"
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
