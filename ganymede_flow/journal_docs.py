"""A journal over a small table store: the one implementation behind the in-memory mock and TinyDB.

`Journal` (SQLite) leans on SQL. This class keeps the same rows (same tables, same columns, same values) in a
`TableStore`, which has to do only five things: select rows, insert, update, delete, and run a transaction. A backend
is then ~60 lines: MemoryStore here (the mock for tests) and TinyStore in journal_tinydb.py.

What it does not have, and SQLite does: a second process writing the same journal at the same time (the lock is
in-process), and a format migration (documents backends start at JOURNAL_FORMAT). docs/journal.md says so.
"""
from __future__ import annotations

import copy
import hashlib
import json
import threading
import time
from contextlib import contextmanager
from typing import Any, Callable, Iterator, Optional, Protocol

from .journal import (FINAL, JOURNAL_FORMAT, LEASE_SECONDS, LIVE, ORPHANED, JournalFormatError, ThreadError,  # noqa: F401
                      _not_a_journal, _too_new, check_thread_id, digest, dumps, loads, new_owner, path_key)
from .journal_crypto import DEFAULT_KEY_ENV, HMAC_PREFIX, JournalKeyError, Sealer, is_sealed, no_key_error
from .journal_seal import (RUN_CONTENT, STEP_CONTENT, THREAD_CONTENT, Sealing, _event_at, _run_at, _state_at,
                           _step_at, _thread_at)

TABLES = ("runs", "triggers", "journal", "thread_memory", "events", "thread_state")
COLUMNS = {
    "runs": ("run_id", "flow", "args", "source", "source_hash", "file_path", "base_dirs", "status", "result", "error",
             "created", "updated", "trigger", "engine_version", "language", "thread", "thread_upto", "wake_at",
             "owner", "lease_until"),
    "triggers": ("key", "run_id", "created"),
    "journal": ("run_id", "step", "sub", "kind", "name", "flow", "input_hash", "input", "output", "status", "rounds",
                "tokens_in", "tokens_out", "duration_ms", "error", "ts", "convo", "call_id", "result", "cost"),
    "thread_memory": ("thread", "agent", "seq", "run_id", "step", "question", "answer", "ts"),
    "events": ("id", "run_id", "name", "value", "ts", "step"),
    "thread_state": ("thread", "name", "value", "run_id", "step", "source", "ts"),
}
DEFAULTS = {"journal": {"sub": 0, "rounds": 0, "tokens_in": 0, "tokens_out": 0, "duration_ms": 0, "cost": 0}}
RUN_LIST = ("run_id", "flow", "status", "created", "updated", "file_path", "trigger", "thread")   # what list_runs shows
WAITING = ("running", "queued", "suspended")        # runs of a thread that expect its memory to be there

Pred = Callable[[dict], bool]


class TableStore(Protocol):
    """What DocJournal needs of its storage. Rows are plain dicts of JSON values; every method is atomic, and
    `transaction()` makes a group of them one unit: all kept, or (on an exception) none."""

    format: int

    def transaction(self): ...
    def select(self, table: str, pred: Optional[Pred] = None) -> list: ...
    def insert(self, table: str, row: dict) -> None: ...
    def update(self, table: str, pred: Pred, changes: dict) -> int: ...
    def delete(self, table: str, pred: Pred) -> int: ...
    def compact(self) -> None: ...
    def close(self) -> None: ...


class MemoryStore:
    """Tables in Python lists. A transaction snapshots them and puts the snapshot back on an exception."""

    def __init__(self):
        self.format = 0
        self.tables: dict = {t: [] for t in TABLES}
        self._lock = threading.RLock()
        self._depth = 0

    @contextmanager
    def transaction(self) -> Iterator[None]:
        with self._lock:
            outer = self._depth == 0
            snapshot = copy.deepcopy((self.format, self.tables)) if outer else None
            self._depth += 1
            try:
                yield
            except BaseException:
                if outer:
                    self.format, self.tables = snapshot
                raise
            finally:
                self._depth -= 1

    def select(self, table, pred=None) -> list:
        with self._lock:
            return [dict(r) for r in self.tables[table] if pred is None or pred(r)]

    def insert(self, table, row) -> None:
        with self._lock:
            self.tables[table].append(dict(row))

    def update(self, table, pred, changes) -> int:
        with self._lock:
            hit = [r for r in self.tables[table] if pred(r)]
            for r in hit:
                r.update(changes)
            return len(hit)

    def delete(self, table, pred) -> int:
        with self._lock:
            keep = [r for r in self.tables[table] if not pred(r)]
            n = len(self.tables[table]) - len(keep)
            self.tables[table] = keep
            return n

    def compact(self) -> None:
        pass

    def close(self) -> None:
        pass


class DocJournal(Sealing):
    """The journal's behaviour, as `Journal` has it, over a TableStore. See journal_store.JournalStore."""

    def __init__(self, store: TableStore, path: str, key: Optional[str] = None, key_env: str = DEFAULT_KEY_ENV):
        self._init_sealing(key, key_env)
        self.store, self.path = store, path
        self.closed = False
        self._lock = threading.RLock()
        self.owner = new_owner()                       # see Journal: who this object is, for the runs it works on
        self.lease_seconds = LEASE_SECONDS
        try:
            self._upgrade()
        except BaseException:
            self.close()
            raise

    # ---------------- lifecycle ----------------
    def close(self) -> None:
        if not self.closed:
            self.closed = True
            with self._lock:
                self.store.close()

    def __enter__(self) -> "DocJournal":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    @property
    def format(self) -> int:
        return self.store.format

    def _upgrade(self) -> None:
        """A new journal starts at JOURNAL_FORMAT; a newer one is refused. The only older document format is 4,
        whose runs gain `owner` and `lease_until` (none: as in Journal's format 5 migration)."""
        with self._lock, self.store.transaction():
            found = self.store.format
            if found > JOURNAL_FORMAT:
                raise _too_new(self.path, found)
            if found == 0:
                if any(self.store.select(t) for t in TABLES):
                    raise _not_a_journal(self.path)
                self.store.format = JOURNAL_FORMAT
            elif found == 4:
                self.store.update("runs", lambda r: True, {"owner": None, "lease_until": None})
                self.store.format = JOURNAL_FORMAT
            elif found < JOURNAL_FORMAT:
                raise _not_a_journal(self.path)

    # ---------------- helpers ----------------
    def _row(self, table: str, **values) -> dict:
        row = {c: None for c in COLUMNS[table]}
        row.update(DEFAULTS.get(table, {}))
        row.update(values)
        return row

    def _one(self, table, pred) -> Optional[dict]:
        with self._lock:
            rows = self.store.select(table, pred)
        return self._open(rows[0]) if rows else None

    def _all(self, table, pred=None) -> list:
        with self._lock:
            return [self._open(r) for r in self.store.select(table, pred)]

    def _step_pred(self, run_id, step, sub=None) -> Pred:
        step = str(step)
        return lambda r: r["run_id"] == run_id and r["step"] == step and (sub is None or r["sub"] == sub)

    def _set_step(self, run_id, step, changes: dict, sub: int = 0) -> None:
        with self._lock, self.store.transaction():
            self.store.update("journal", self._step_pred(run_id, step, sub), changes)

    def _set_run(self, pred: Pred, changes: dict) -> int:
        with self._lock, self.store.transaction():
            return self.store.update("runs", pred, changes)

    # ---------------- encryption ----------------
    def refuse_unsealed(self, run_id: str) -> None:
        """See Journal.refuse_unsealed: with a key, a run resumes only when everything in it is sealed."""
        if self.sealer is None:
            return

        def plain(v):
            return v is not None and not is_sealed(v)

        def hashed_plain(v):
            return v is not None and not v.startswith(HMAC_PREFIX)

        with self._lock:
            bad = any(any(plain(r[c]) for c in RUN_CONTENT) or not (r["source_hash"] or "").startswith(HMAC_PREFIX)
                      for r in self.store.select("runs", lambda r: r["run_id"] == run_id))
            bad = bad or any(any(plain(r[c]) for c in STEP_CONTENT) or hashed_plain(r["input_hash"])
                             for r in self.store.select("journal", lambda r: r["run_id"] == run_id))
            bad = bad or any(plain(r["value"]) for r in self.store.select("events", lambda r: r["run_id"] == run_id))
        if bad:
            raise JournalKeyError(
                f"run `{run_id}` holds values that are not encrypted, so it is not resumed: a plain value cannot show "
                f"whether the journal file was changed. If the run was started before the journal key was set, run "
                f"`gmd journal encrypt` and resume it again.")

    def encrypted_runs(self) -> int:
        with self._lock:
            ids = {r["run_id"] for r in self.store.select("runs") if any(is_sealed(r[c]) for c in RUN_CONTENT)}
            ids |= {r["run_id"] for r in self.store.select("journal") if any(is_sealed(r[c]) for c in STEP_CONTENT)}
            ids |= {r["run_id"] for r in self.store.select("thread_memory")
                    if any(is_sealed(r[c]) for c in THREAD_CONTENT)}
            ids |= {r["run_id"] for r in self.store.select("events") if is_sealed(r["value"])}
        return len(ids)

    def encrypt_all(self) -> int:
        return self._rewrite(old=None)[0]

    def rekey(self, old_key: str, old_env: str) -> int:
        old = Sealer(old_key, old_env)
        if old.same_key(self.sealer):
            raise JournalKeyError(f"{old_env} holds the same key as {self.key_env}: set {self.key_env} to the new "
                                  f"key and {old_env} to the old one")
        plain, sealed = self._rewrite(old=old)
        return plain + sealed

    def _rewrite(self, old) -> tuple:
        """Seal every content value under this journal's key in one transaction (see Journal._rewrite)."""
        if self.sealer is None:
            raise no_key_error("(any)", self.key_env)
        counts = [0, 0]

        def fresh(value, where):
            return self._reseal(value, where, old, counts)

        def hashed(stored, recompute):
            return self._rehash(stored, recompute, old)

        with self._lock, self.store.transaction():
            for r in self.store.select("runs"):
                out = {c: fresh(r[c], _run_at(r["run_id"], c)) for c in RUN_CONTENT}
                source = out["source"][0]
                h = (self._key_hash_source(r["source_hash"]) if old is None or source is None
                     else self._key_hash_source(hashlib.sha256(source.encode("utf-8")).hexdigest()))
                self.store.update("runs", lambda x, i=r["run_id"]: x["run_id"] == i,
                                  {**{c: v for c, (_, v) in out.items()}, "source_hash": h})
            for r in self.store.select("journal"):
                out = {c: fresh(r[c], _step_at(r["run_id"], r["step"], r["sub"], c)) for c in STEP_CONTENT}
                h = hashed(r["input_hash"], lambda: digest({"kind": r["kind"], "name": r["name"],
                                                            "input": loads(out["input"][0])}))
                self.store.update("journal", self._step_pred(r["run_id"], r["step"], r["sub"]),
                                  {**{c: v for c, (_, v) in out.items()}, "input_hash": h})
            for r in self.store.select("thread_memory"):
                out = {c: fresh(r[c], _thread_at(r["thread"], r["run_id"], r["step"], c)) for c in THREAD_CONTENT}
                self.store.update("thread_memory", lambda x, t=r["thread"], s=r["seq"]: x["thread"] == t and x["seq"] == s,
                                  {"question": out["question"][1], "answer": out["answer"][1]})
            for r in self.store.select("events"):
                _, sealed = fresh(r["value"], _event_at(r["run_id"], r["id"], r["name"]))
                self.store.update("events", lambda x, i=r["id"]: x["id"] == i, {"value": sealed})
            for r in self.store.select("thread_state"):
                _, sealed = fresh(r["value"], _state_at(r["thread"], r["name"]))
                self.store.update("thread_state", lambda x, t=r["thread"], n=r["name"]: x["thread"] == t and x["name"] == n,
                                  {"value": sealed})
        self.store.compact()
        return tuple(counts)

    # ---------------- runs ----------------
    def create_run(self, run_id, flow, args, source, file_path, base_dirs, trigger: str = "cli",
                   language: str = "1", thread: Optional[str] = None) -> None:
        from . import __version__
        check_thread_id(thread)
        now = time.time()
        with self._lock, self.store.transaction():
            upto = None
            if thread is not None:
                upto = max((r["seq"] for r in self.store.select("thread_memory", lambda r: r["thread"] == thread)),
                           default=0)
            if self.store.select("runs", lambda r: r["run_id"] == run_id):
                raise ValueError(f"run {run_id} exists already")          # SQLite: a primary-key violation
            self.store.insert("runs", self._row(
                "runs", run_id=run_id, flow=flow, args=self._seal(dumps(args), _run_at(run_id, "args")),
                source=self._seal(source, _run_at(run_id, "source")),
                source_hash=self._key_hash_source(hashlib.sha256(source.encode("utf-8")).hexdigest()),
                file_path=file_path, base_dirs=json.dumps([str(d) for d in base_dirs]), status="running",
                created=now, updated=now, trigger=trigger, engine_version=__version__, language=language,
                thread=thread, thread_upto=upto, owner=self.owner, lease_until=now + self.lease_seconds))

    def get_run(self, run_id) -> Optional[dict]:
        return self._one("runs", lambda r: r["run_id"] == run_id)

    def set_status(self, run_id, status, result=None, error=None, wake_at: Optional[float] = None) -> None:
        """See Journal.set_status: a run another object owns is left alone."""
        changes = {"status": status, "result": self._seal(None if result is None else dumps(result),
                                                          _run_at(run_id, "result")),
                   "error": self._seal(error, _run_at(run_id, "error")), "updated": time.time(), "wake_at": wake_at}
        if status not in LIVE:
            changes.update(owner=None, lease_until=None)
        self._set_run(lambda r: r["run_id"] == run_id and r["status"] != "cancelled"
                      and r.get("owner") in (None, self.owner), changes)

    def _claimable(self, r: dict, now: float) -> bool:
        if r["status"] not in LIVE or r.get("owner") is None or r.get("lease_until") is None:
            return True
        return r["lease_until"] < now or (r["status"] == "queued" and r["owner"] == self.owner)

    def claim_run(self, run_id, from_statuses, to_status: str = "running", now: Optional[float] = None) -> bool:
        """See Journal.claim_run."""
        assert to_status in LIVE
        now = time.time() if now is None else now
        froms = tuple(from_statuses)
        return self._set_run(lambda r: r["run_id"] == run_id and r["status"] in froms and self._claimable(r, now), {
            "status": to_status, "owner": self.owner, "lease_until": now + self.lease_seconds, "updated": now}) > 0

    def renew_leases(self, now: Optional[float] = None) -> int:
        now = time.time() if now is None else now
        return self._set_run(lambda r: r.get("owner") == self.owner and r["status"] in LIVE,
                             {"lease_until": now + self.lease_seconds})

    def run_owner(self, run_id) -> tuple:
        with self._lock:
            rows = self.store.select("runs", lambda r: r["run_id"] == run_id)
        return (rows[0]["status"], rows[0].get("owner"), rows[0].get("lease_until")) if rows else (None, None, None)

    def cancel(self, run_id) -> bool:
        return self._set_run(lambda r: r["run_id"] == run_id and r["status"] not in FINAL, {
            "status": "cancelled", "error": self._seal("cancelled", _run_at(run_id, "error")), "wake_at": None,
            "updated": time.time(), "owner": None, "lease_until": None}) > 0

    def is_cancelled(self, run_id) -> bool:
        with self._lock:
            return any(r["status"] == "cancelled" for r in self.store.select("runs", lambda r: r["run_id"] == run_id))

    def due_runs(self, now: float) -> list:
        with self._lock:
            rows = self.store.select("runs", lambda r: r["status"] == "suspended" and r["wake_at"] is not None
                                     and r["wake_at"] <= now)
        return [r["run_id"] for r in sorted(rows, key=lambda r: r["wake_at"])]

    def list_runs(self, status: Optional[str] = None, limit: Optional[int] = None,
                  thread: Optional[str] = None) -> list:
        want = [(c, v) for c, v in (("status", status), ("thread", thread)) if v]
        with self._lock:
            rows = self.store.select("runs", lambda r: all(r[c] == v for c, v in want))
        rows.sort(key=lambda r: r["created"], reverse=True)
        if limit:
            rows = rows[:int(limit)]
        return [self._open({c: r[c] for c in RUN_LIST}) for r in rows]

    def mark_orphans(self, own: bool = True, now: Optional[float] = None) -> list:
        """See Journal.mark_orphans: queued or running runs whose owner is gone (or, with `own`, is this object)."""
        now = time.time() if now is None else now

        def orphan(r):
            if r["status"] not in LIVE:
                return False
            if r.get("owner") is None or r.get("lease_until") is None or r["lease_until"] < now:
                return True
            return own and r["owner"] == self.owner

        with self._lock, self.store.transaction():
            rows = self.store.select("runs", orphan)
            for r in rows:
                self.store.update("runs", lambda x, i=r["run_id"]: x["run_id"] == i, {
                    "status": "interrupted", "updated": now, "owner": None, "lease_until": None,
                    "error": r["error"] if r["error"] is not None else self._seal(ORPHANED, _run_at(r["run_id"], "error"))})
        return [r["run_id"] for r in rows]

    def pending_step(self, run_id) -> Optional[dict]:
        rows = self.pending_steps(run_id)
        return rows[0] if rows else None

    # ---------------- idempotency keys ----------------
    def get_key(self, key: str) -> Optional[str]:
        row = self._one("triggers", lambda r: r["key"] == key)
        return row["run_id"] if row else None

    def claim_key(self, key: str, run_id: str) -> None:
        with self._lock, self.store.transaction():
            if not self.store.select("triggers", lambda r: r["key"] == key):
                self.store.insert("triggers", self._row("triggers", key=key, run_id=run_id, created=time.time()))

    # ---------------- steps ----------------
    def get_step(self, run_id, step) -> Optional[dict]:
        return self._one("journal", self._step_pred(run_id, step, 0))

    def subs(self, run_id, step) -> list:
        step = str(step)
        rows = self._all("journal", lambda r: r["run_id"] == run_id and r["step"] == step and r["sub"] > 0)
        return sorted(rows, key=lambda r: r["sub"])

    def steps(self, run_id) -> list:
        rows = self._all("journal", lambda r: r["run_id"] == run_id)
        return sorted(rows, key=lambda r: (path_key(r["step"]), r["sub"]))

    def _write_step(self, run_id, step, kind, name, flow, input_hash, input_value, status, output=None) -> None:
        with self._lock, self.store.transaction():
            self.store.delete("journal", self._step_pred(run_id, step))          # with sub-rows
            self.store.insert("journal", self._row(
                "journal", run_id=run_id, step=str(step), sub=0, kind=kind, name=name, flow=flow,
                input_hash=self._key_hash(input_hash),
                input=self._seal(dumps(input_value), _step_at(run_id, step, 0, "input")),
                output=self._seal(None if output is None else dumps(output), _step_at(run_id, step, 0, "output")),
                status=status, ts=time.time()))

    def begin(self, run_id, step, kind, name, flow, input_hash, input_value) -> None:
        self._write_step(run_id, step, kind, name, flow, input_hash, input_value, "started")

    def set_started(self, run_id, step) -> None:
        self._set_step(run_id, step, {"status": "started", "error": None, "ts": time.time()})

    def pend(self, run_id, step, kind, name, flow, input_hash, input_value, output=None) -> None:
        self._write_step(run_id, step, kind, name, flow, input_hash, input_value, "pending", output)

    def pending_steps(self, run_id) -> list:
        rows = self._all("journal", lambda r: r["run_id"] == run_id and r["sub"] == 0 and r["status"] == "pending")
        return sorted(rows, key=lambda r: path_key(r["step"]))

    def next_wake(self, run_id) -> Optional[float]:
        ends = [(loads(r["output"]) or {}).get("until") for r in self.pending_steps(run_id)
                if r["kind"] in ("event", "time") and r["output"]]
        ends = [e for e in ends if e is not None]
        return min(ends) if ends else None

    def record(self, run_id, step, kind, name, flow, input_hash, input_value, output) -> None:
        self._write_step(run_id, step, kind, name, flow, input_hash, input_value, "ok", output)

    def finish(self, run_id, step, output, rounds=0, tokens_in=0, tokens_out=0, duration_ms=0, cost=0) -> None:
        self._set_step(run_id, step, {
            "status": "ok", "output": self._seal(dumps(output), _step_at(run_id, step, 0, "output")),
            "rounds": rounds, "tokens_in": tokens_in, "tokens_out": tokens_out, "duration_ms": duration_ms,
            "cost": cost, "error": None, "ts": time.time()})

    def mark_breach(self, run_id, step, record, rounds, tokens_in, tokens_out, duration_ms, cost) -> None:
        self._set_step(run_id, step, {
            "status": "breach", "error": self._seal(json.dumps(record), _step_at(run_id, step, 0, "error")),
            "rounds": rounds, "tokens_in": tokens_in, "tokens_out": tokens_out, "duration_ms": duration_ms,
            "cost": cost, "ts": time.time()})

    def mark_caught(self, run_id, step, record, rounds=0, tokens_in=0, tokens_out=0, duration_ms=0, cost=0) -> None:
        self._set_step(run_id, step, {
            "status": "caught",
            "error": self._seal(json.dumps(record, ensure_ascii=False), _step_at(run_id, step, 0, "error")),
            "rounds": rounds, "tokens_in": tokens_in, "tokens_out": tokens_out, "duration_ms": duration_ms,
            "cost": cost, "ts": time.time()})

    def mark_error(self, run_id, step, error) -> None:
        self._set_step(run_id, step, {"status": "error", "error": self._seal(error, _step_at(run_id, step, 0, "error")),
                                      "ts": time.time()})

    # ---------------- agent conversation checkpoints ----------------
    def save_checkpoint(self, run_id, step, messages, rounds, spent=None) -> None:
        s = spent or {}
        self._set_step(run_id, step, {
            "convo": self._seal(json.dumps(messages, ensure_ascii=False), _step_at(run_id, step, 0, "convo")),
            "rounds": rounds, "tokens_in": s.get("in", 0), "tokens_out": s.get("out", 0), "cost": s.get("cost", 0),
            "duration_ms": s.get("ms", 0), "ts": time.time()})

    def load_checkpoint(self, run_id, step) -> Optional[dict]:
        row = self.get_step(run_id, step)
        if row is None or not row.get("convo"):
            return None
        return {"messages": json.loads(row["convo"]), "rounds": row["rounds"] or 0,
                "spent": {"in": row["tokens_in"] or 0, "out": row["tokens_out"] or 0,
                          "cost": row["cost"] or 0, "ms": row["duration_ms"] or 0}}

    # ---------------- tool calls made inside an agent ----------------
    def find_sub(self, run_id, step, call_id) -> Optional[dict]:
        step = str(step)
        return self._one("journal", lambda r: r["run_id"] == run_id and r["step"] == step and r["sub"] > 0
                         and r["call_id"] == call_id)

    def next_sub(self, run_id, step) -> int:
        with self._lock:
            rows = self.store.select("journal", self._step_pred(run_id, step))
        return max((r["sub"] for r in rows), default=0) + 1

    def add_sub(self, run_id, step, sub, name, call_id, input_value) -> None:
        with self._lock, self.store.transaction():
            self.store.delete("journal", self._step_pred(run_id, step, sub))
            self.store.insert("journal", self._row(
                "journal", run_id=run_id, step=str(step), sub=sub, kind="tool", name=name, call_id=call_id,
                input=self._seal(dumps(input_value), _step_at(run_id, step, sub, "input")), status="started",
                ts=time.time()))

    def finish_sub(self, run_id, step, sub, ok, block, duration_ms) -> None:
        text = block.get("content") if isinstance(block, dict) else str(block)
        self._set_step(run_id, step, {
            "status": "ok" if ok else "error",
            "output": self._seal(dumps(text) if ok else None, _step_at(run_id, step, sub, "output")),
            "error": self._seal(None if ok else text, _step_at(run_id, step, sub, "error")),
            "result": self._seal(json.dumps(block, ensure_ascii=False), _step_at(run_id, step, sub, "result")),
            "duration_ms": duration_ms, "ts": time.time()}, sub=sub)

    # ---------------- events (`event.wait`) ----------------
    def add_event(self, run_id, name: str, value: Any) -> int:
        with self._lock, self.store.transaction():
            event_id = max((r["id"] for r in self.store.select("events")), default=0) + 1
            self.store.insert("events", self._row(
                "events", id=event_id, run_id=run_id, name=name, ts=time.time(),
                value=self._seal(dumps(value), _event_at(run_id, event_id, name))))
        return event_id

    def take_event(self, run_id, name: str, step) -> tuple:
        with self._lock, self.store.transaction():
            mine = self.store.select("events", lambda r: r["run_id"] == run_id and r["name"] == name
                                     and r["step"] == str(step))
            if mine:
                row = mine[0]
            else:
                free = sorted(self.store.select("events", lambda r: r["run_id"] == run_id and r["name"] == name
                                                and r["step"] is None), key=lambda r: r["id"])
                if not free:
                    return False, None
                row = free[0]
                self.store.update("events", lambda r: r["id"] == row["id"], {"step": str(step)})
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
        with self._lock:
            rows = sorted(self.store.select("events", lambda r: r["run_id"] == run_id), key=lambda r: r["id"])
        return [{c: r[c] for c in ("id", "name", "ts", "step")} for r in rows]

    # ---------------- thread memory ----------------
    def add_exchange(self, thread, agent, run_id, step, question: str, answer: str) -> None:
        with self._lock, self.store.transaction():
            if self.store.select("thread_memory", lambda r: r["run_id"] == run_id and r["step"] == str(step)):
                return                                              # once per step
            seq = max((r["seq"] for r in self.store.select("thread_memory", lambda r: r["thread"] == thread)),
                      default=0) + 1
            self.store.insert("thread_memory", self._row(
                "thread_memory", thread=thread, agent=agent, seq=seq, run_id=run_id, step=str(step),
                question=self._seal(question, _thread_at(thread, run_id, step, "question")),
                answer=self._seal(answer, _thread_at(thread, run_id, step, "answer")), ts=time.time()))

    def thread_history(self, thread, agent, upto: Optional[int], n: int) -> list:
        with self._lock:
            rows = self.store.select("thread_memory", lambda r: r["thread"] == thread and r["agent"] == agent
                                     and (upto is None or r["seq"] <= upto))
        rows = sorted(rows, key=lambda r: r["seq"], reverse=True)[:int(n)]
        return [(r["question"], r["answer"]) for r in map(self._open_exchange, reversed(rows))]

    def thread_exchanges(self, thread, agent: Optional[str] = None) -> list:
        with self._lock:
            rows = self.store.select("thread_memory", lambda r: r["thread"] == thread and (not agent or r["agent"] == agent))
        return [self._open_exchange(r) for r in sorted(rows, key=lambda r: r["seq"])]

    def list_threads(self) -> list:
        out: dict = {}
        with self._lock:
            runs, memory, state = (self.store.select(t) for t in ("runs", "thread_memory", "thread_state"))

        def entry(t, last):
            return out.setdefault(t, {"thread": t, "runs": 0, "exchanges": 0, "agents": [], "state": [], "last": last})

        for r in runs:
            if r["thread"] is not None:
                e = entry(r["thread"], r["updated"])
                e["runs"] += 1
                e["last"] = max(e["last"], r["updated"])
        seen = set()
        for r in memory:
            e = entry(r["thread"], r["ts"])
            e["exchanges"] += 1
            if (r["thread"], r["agent"]) not in seen:
                seen.add((r["thread"], r["agent"]))
                e["agents"].append(r["agent"])
            e["last"] = max(e["last"] or 0, r["ts"])
        for r in state:
            e = entry(r["thread"], r["ts"])
            e["state"].append(r["name"])
            e["last"] = max(e["last"] or 0, r["ts"])
        for e in out.values():
            e["agents"].sort()
            e["state"].sort()
        return sorted(out.values(), key=lambda e: -(e["last"] or 0))

    def _idle(self, idle_seconds: float, now: Optional[float], thread: Optional[str]) -> list:
        cutoff = (time.time() if now is None else now) - idle_seconds
        latest: dict = {}
        for r in (*self.store.select("thread_memory"), *self.store.select("thread_state")):
            if thread is None or r["thread"] == thread:
                latest[r["thread"]] = max(latest.get(r["thread"], r["ts"]), r["ts"])
        runs = self.store.select("runs", lambda r: r["thread"] is not None)
        busy = {r["thread"] for r in runs if r["updated"] >= cutoff or r["status"] in WAITING}
        return sorted(t for t, ts in latest.items() if ts < cutoff and t not in busy)

    def idle_threads(self, idle_seconds: float, now: Optional[float] = None, thread: Optional[str] = None) -> list:
        with self._lock:
            return self._idle(idle_seconds, now, thread)

    def expire_threads(self, idle_seconds: float, now: Optional[float] = None, thread: Optional[str] = None) -> dict:
        out = {}
        for t in self.idle_threads(idle_seconds, now, thread):
            with self._lock, self.store.transaction():
                if t not in self._idle(idle_seconds, now, t):      # checked again inside the transaction
                    continue
                n = self.store.delete("thread_memory", lambda r: r["thread"] == t)
                n += self.store.delete("thread_state", lambda r: r["thread"] == t)
            if n:
                out[t] = n
        if any(out.values()):
            self.store.compact()
        return out

    # ---------------- thread state ----------------
    def set_state(self, thread, name: str, value: Any, *, run_id: Optional[str] = None, step=None,
                  source: str = "run") -> None:
        text = json.dumps(value, ensure_ascii=False, sort_keys=True)
        with self._lock, self.store.transaction():
            self.store.delete("thread_state", lambda r: r["thread"] == thread and r["name"] == name)
            self.store.insert("thread_state", self._row(
                "thread_state", thread=thread, name=name, value=self._seal(text, _state_at(thread, name)),
                run_id=run_id, step=None if step is None else str(step), source=source, ts=time.time()))

    def get_state(self, thread, name: str) -> tuple:
        with self._lock:
            rows = self.store.select("thread_state", lambda r: r["thread"] == thread and r["name"] == name)
        return (False, None) if not rows else (True, self._open_state(rows[0])["value"])

    def thread_state(self, thread) -> list:
        with self._lock:
            rows = self.store.select("thread_state", lambda r: r["thread"] == thread)
        return [self._open_state(r) for r in sorted(rows, key=lambda r: r["name"])]

    def clear_thread(self, thread, agent: Optional[str] = None, state: Optional[str] = None) -> tuple:
        everything = not agent and not state
        exchanges = values = 0
        with self._lock, self.store.transaction():
            if everything or agent:
                exchanges = self.store.delete("thread_memory", lambda r: r["thread"] == thread
                                              and (not agent or r["agent"] == agent))
            if everything or state:
                values = self.store.delete("thread_state", lambda r: r["thread"] == thread
                                           and (not state or r["name"] == state))
        if exchanges or values:
            self.store.compact()
        return exchanges, values


class MemoryJournal(DocJournal):
    """The journal for tests: everything in Python objects, nothing on disk, no dependency. Same behaviour as the
    others (tests/journal/test_journal_contract.py runs one set of checks on all three)."""

    def __init__(self, key: Optional[str] = None, key_env: str = DEFAULT_KEY_ENV, store: Optional[MemoryStore] = None):
        """`store`: the MemoryStore of another MemoryJournal, to "reopen" it (as one opens a file again), e.g. with
        another key; closing a journal does not empty its store."""
        super().__init__(store if store is not None else MemoryStore(), "memory:", key, key_env)
