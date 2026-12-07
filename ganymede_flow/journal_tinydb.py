"""A journal in a TinyDB file: `journal = "tinydb:.ganymede/journal.json"` (docs/journal.md, "A journal in TinyDB").

TinyDB (MIT licence, pure Python, no dependencies) keeps one JSON file of tables. `pip install "ganymede-flow[tinydb]"`.
DocJournal (journal_docs.py) holds the journal's behaviour; this file only gives it a place to keep the rows:

  - the whole file is read once and kept in memory; a transaction changes memory and writes the file once, when it
    commits, by writing a temporary file next to it and renaming it over the original. A crash or a full disk
    therefore leaves the last committed file, never half of a new one; an exception inside a transaction puts the
    committed state back.
  - the format number is kept in the `_meta` table.

It is for one process at a time and for journals of modest size: every change rewrites the file, and nothing stops
a second process from overwriting the first's changes (the lock is in-process). Use SQLite (the default) when
`gmd serve` and other commands work on the same journal, or for long histories.
"""
from __future__ import annotations

import json
import os
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Optional

from .journal_crypto import DEFAULT_KEY_ENV
from .journal_docs import DocJournal, TABLES
from .journal_store import JournalBackendError, backend_path

META = "_meta"


def _tinydb():
    try:
        import tinydb
        from tinydb.storages import Storage
    except ImportError:
        raise JournalBackendError('a TinyDB journal needs tinydb: pip install "ganymede-flow[tinydb]"') from None
    return tinydb, Storage


def read_format(path) -> Optional[int]:
    """The format number of a TinyDB journal file, read without changing it; None if it is not one. Needs no tinydb."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        meta = data.get(META, {})
        return int(next(iter(meta.values()))["value"]) if meta else 0
    except (OSError, ValueError, KeyError, StopIteration, AttributeError, TypeError):
        return None


def summary(path) -> tuple:
    """(format number, [(status, count)] of runs) of a TinyDB journal file, read without changing it. For `gmd doctor`."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    counts: dict = {}
    for doc in data.get("runs", {}).values():
        counts[doc["status"]] = counts.get(doc["status"], 0) + 1
    return read_format(path) or 0, sorted(counts.items(), key=lambda kv: -kv[1])


class TinyStore:
    """DocJournal's TableStore on a TinyDB database with an atomic, transaction-aware storage."""

    def __init__(self, path):
        tinydb, Storage = _tinydb()
        self.path = Path(path)
        self._lock = threading.RLock()
        self._depth = 0
        self._dirty = False
        self._data: dict = self._load()
        owner = self

        class _Storage(Storage):                    # TinyDB's storage interface: read() and write(data)
            def read(self):
                return owner._data or None

            def write(self, data):
                owner._data = data
                owner._dirty = True
                if owner._depth == 0:
                    owner._flush()

            def close(self):
                pass

        self._db = tinydb.TinyDB(storage=_Storage)

    # ---------------- the file ----------------
    def _load(self) -> dict:
        if not self.path.exists() or not self.path.read_text(encoding="utf-8").strip():
            return {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except ValueError:
            raise JournalBackendError(f"{self.path} is not a TinyDB journal (it is not JSON). Move it aside or "
                                      f"delete it, or point --journal at another file. The file was not changed.") \
                from None
        if not isinstance(data, dict):
            raise JournalBackendError(f"{self.path} is not a TinyDB journal. The file was not changed.")
        return data

    def _flush(self) -> None:
        if not self._dirty:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self._data, f, ensure_ascii=False, separators=(",", ":"))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.path)
        self._dirty = False

    @contextmanager
    def transaction(self) -> Iterator[None]:
        with self._lock:
            outer = self._depth == 0
            self._depth += 1
            try:
                yield
                if outer:
                    self._flush()
            except BaseException:
                if outer:
                    self._data, self._dirty = self._load(), False       # the file holds the last commit
                raise
            finally:
                self._depth -= 1

    # ---------------- rows ----------------
    def _table(self, name):
        return self._db.table(name, cache_size=0)

    def select(self, table, pred=None) -> list:
        with self._lock:
            return [dict(d) for d in self._table(table).all() if pred is None or pred(d)]

    def insert(self, table, row) -> None:
        with self._lock:
            self._table(table).insert(dict(row))

    def _ids(self, table, pred) -> list:
        return [d.doc_id for d in self._table(table).all() if pred(d)]

    def update(self, table, pred, changes) -> int:
        with self._lock:
            ids = self._ids(table, pred)
            if ids:
                self._table(table).update(dict(changes), doc_ids=ids)
            return len(ids)

    def delete(self, table, pred) -> int:
        with self._lock:
            ids = self._ids(table, pred)
            if ids:
                self._table(table).remove(doc_ids=ids)
            return len(ids)

    def compact(self) -> None:
        """The file holds only live rows (it is rewritten whole on every commit), so nothing is left to reclaim."""

    # ---------------- format number ----------------
    @property
    def format(self) -> int:
        with self._lock:
            rows = self._table(META).all()
        return int(rows[0]["value"]) if rows else 0

    @format.setter
    def format(self, n: int) -> None:
        with self._lock:
            t = self._table(META)
            t.truncate()
            t.insert({"key": "format", "value": n})

    def close(self) -> None:
        with self._lock:
            self._flush()


class TinyDBJournal(DocJournal):
    """See journal_store.JournalStore. `path` is the JSON file (not the `tinydb:` location)."""

    def __init__(self, path, key: Optional[str] = None, key_env: str = DEFAULT_KEY_ENV):
        path = backend_path(path) if str(path).lower().startswith("tinydb:") else str(path)
        super().__init__(TinyStore(path), path, key, key_env)
