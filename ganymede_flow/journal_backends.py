"""Which journal backend a location names, and opening it.

    .ganymede/journal.db            SQLite file (the default)
    :memory:                        SQLite in memory
    tinydb:.ganymede/journal.json   a TinyDB file (`pip install "ganymede-flow[tinydb]"`)
    postgresql://user@host/db       a PostgreSQL database (`pip install "ganymede-flow[postgres]"`)

The in-memory mock for tests (journal_docs.MemoryJournal) has no location: tests build it directly.
"""
from __future__ import annotations

from pathlib import Path
from typing import Optional

from .journal import Journal, file_format
from .journal_crypto import DEFAULT_KEY_ENV
from .journal_pg import is_database_url
from .journal_store import JournalStore, backend_path, is_backend_url


def open_journal(location, key: Optional[str] = None, key_env: str = DEFAULT_KEY_ENV) -> JournalStore:
    """The journal at `location` (a path, ":memory:" or a `tinydb:` location), sealing with `key` when given."""
    if is_backend_url(str(location)):
        from .journal_tinydb import TinyDBJournal           # imported here: tinydb is an optional package
        return TinyDBJournal(str(location), key, key_env)
    return Journal(location, key, key_env)              # SQLite, or PostgreSQL given a postgresql:// URL


def journal_exists(location) -> bool:
    """Is there a journal at this location already? (":memory:" never is; a PostgreSQL database is assumed to be
    there, and a missing journal in it is created, as before.)"""
    if is_database_url(str(location)):
        return True
    if is_backend_url(str(location)):
        return Path(backend_path(str(location))).exists()
    return str(location) != ":memory:" and Path(location).exists()


def location_format(location) -> Optional[int]:
    """The format number of the journal at `location`, read without changing it; None if it is not a journal."""
    if is_backend_url(str(location)):
        from .journal_tinydb import read_format
        return read_format(backend_path(str(location)))
    return file_format(location)
