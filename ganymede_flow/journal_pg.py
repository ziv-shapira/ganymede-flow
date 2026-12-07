"""A journal in PostgreSQL (docs/journal.md, "A journal in PostgreSQL"): `journal = "postgresql://..."`.

Journal (journal.py) is written against the part of sqlite3 it uses. `connect` returns an object with that same
shape, backed by psycopg 3 (`pip install "ganymede-flow[postgres]"`), so the Journal class has one code path:

  execute(sql, params) -> cursor   with fetchone / fetchall / iteration / rowcount / lastrowid; rows index by
                                   position and by column name, and dict(row) works, as with sqlite3.Row
  with db: ...                     one transaction: committed on success, rolled back on an exception
  isolation_level                  accepted and ignored

The SQL is translated as it is sent: `?` placeholders, column types, `GLOB 'x*'` (as a case-sensitive LIKE), and a
few SQLite statements (`PRAGMA user_version`, `BEGIN IMMEDIATE`, `VACUUM`, the `sqlite_master` probe).

SQLite lets one writer in at a time, and Journal relies on that (`add_exchange` numbers a thread's memory with
MAX(seq) + 1, `take_event` reads and then marks an event). So every transaction here takes the same advisory lock
first: writes from every process that shares the database are serialized just as they are on one SQLite file.
Reads outside a transaction take no lock.

The format number lives in the table `gmd_meta`. Tables are created in the connection's current schema; choose
another with the URL's `options=-csearch_path=NAME`.
"""
from __future__ import annotations

import re
from typing import Any, Optional
from urllib.parse import urlsplit, urlunsplit

from .journal_store import JournalBackendError

SCHEMES = ("postgresql://", "postgres://")
LOCK_KEY = 0x676D645F6A726E6C          # "gmd_jrnl": the advisory lock every journal transaction takes
TABLES = ("runs", "triggers", "journal", "thread_memory", "events", "thread_state", "gmd_meta")
RETURNING = {"events": "id"}           # INSERTs whose new id is read back as cursor.lastrowid


class JournalDatabaseError(JournalBackendError):
    """A PostgreSQL journal that cannot be used: psycopg is missing, or the server cannot be reached."""


def is_database_url(target) -> bool:
    return isinstance(target, str) and target.lower().startswith(SCHEMES)


def redact(url: str) -> str:
    """The URL with its password replaced by `***`, for messages and listings."""
    parts = urlsplit(url)
    if parts.password is None:
        return url
    host = parts.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    netloc = f"{parts.username or ''}:***@{host}" + (f":{parts.port}" if parts.port else "")
    return urlunsplit(parts._replace(netloc=netloc))


def _psycopg():
    try:
        import psycopg
    except ImportError:
        raise JournalDatabaseError(
            'a PostgreSQL journal needs psycopg: pip install "ganymede-flow[postgres]"') from None
    return psycopg


class Row(tuple):
    """A result row: by position, by column name, and as a mapping (dict(row))."""

    def __new__(cls, values, names):
        row = super().__new__(cls, values)
        row._names = names
        return row

    def keys(self) -> list:
        return list(self._names)

    def __getitem__(self, key):
        if isinstance(key, str):
            try:
                return tuple.__getitem__(self, self._names.index(key))
            except ValueError:
                raise IndexError(f"no column {key!r}") from None
        return tuple.__getitem__(self, key)


class Cursor:
    """The rows of one statement, fetched at once (journal queries return little)."""

    def __init__(self, rows: list, rowcount: int = -1, lastrowid: Optional[int] = None):
        self._rows, self.rowcount, self.lastrowid = rows, rowcount, lastrowid

    def fetchone(self):
        return self._rows.pop(0) if self._rows else None

    def fetchall(self) -> list:
        rows, self._rows = self._rows, []
        return rows

    def __iter__(self):
        return iter(self.fetchall())


_GLOB = re.compile(r"\bGLOB '([^'*?\[%_]*)\*'")
_TYPES = ((re.compile(r"\bINTEGER PRIMARY KEY AUTOINCREMENT\b"), "BIGSERIAL PRIMARY KEY"),
          (re.compile(r"\bINTEGER\b"), "BIGINT"), (re.compile(r"\bREAL\b"), "DOUBLE PRECISION"))


def translate(sql: str) -> str:
    """SQLite's SQL, as Journal writes it, in PostgreSQL's."""
    s = _GLOB.sub(r"LIKE '\1%'", sql.strip())
    if s.upper().startswith(("CREATE TABLE", "ALTER TABLE")):
        for pattern, replacement in _TYPES:
            s = pattern.sub(replacement, s)
    m = re.match(r"INSERT INTO (\w+)", s)
    if m and m.group(1) in RETURNING:
        s += f" RETURNING {RETURNING[m.group(1)]}"
    return s.replace("%", "%%").replace("?", "%s")


class Connection:
    """The sqlite3.Connection subset Journal uses, on a psycopg connection in autocommit mode."""

    isolation_level: Any = None

    def __init__(self, url: str):
        psycopg = _psycopg()
        self.url = url
        try:
            self._conn = psycopg.connect(url, autocommit=True)
        except psycopg.Error as e:
            raise JournalDatabaseError(f"cannot open the journal at {redact(url)}: "
                                       f"{str(e).strip().splitlines()[0] if str(e).strip() else type(e).__name__}") \
                from None
        self._depth = 0

    # ---------------- transactions ----------------
    def __enter__(self) -> "Connection":
        if self._depth == 0:
            self._begin()
        self._depth += 1
        return self

    def __exit__(self, exc_type, *exc) -> None:
        self._depth -= 1
        if self._depth == 0:
            self._raw("ROLLBACK" if exc_type else "COMMIT")

    def _begin(self) -> None:
        self._raw("BEGIN")
        self._raw("SELECT pg_advisory_xact_lock(%s)", (LOCK_KEY,))

    def close(self) -> None:
        self._conn.close()

    # ---------------- statements ----------------
    def _raw(self, sql: str, params=()) -> Cursor:
        with self._conn.cursor() as cur:
            cur.execute(sql, tuple(params))
            names = [c.name for c in cur.description] if cur.description else None
            rows = [Row(r, names) for r in cur.fetchall()] if names else []
            return Cursor(rows, cur.rowcount)

    def execute(self, sql: str, params=()) -> Cursor:
        s = " ".join(sql.split())
        upper = s.upper()
        if upper == "PRAGMA USER_VERSION":
            return Cursor([Row((self._format(),), ["user_version"])])
        m = re.fullmatch(r"PRAGMA USER_VERSION = (\d+)", upper)
        if m:
            self._raw("CREATE TABLE IF NOT EXISTS gmd_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            self._raw("INSERT INTO gmd_meta (key, value) VALUES ('format', %s) "
                      "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value", (m.group(1),))
            return Cursor([])
        if upper == "BEGIN IMMEDIATE":
            self._begin()
            return Cursor([])
        if upper == "VACUUM":
            # PostgreSQL reclaims deleted rows itself (autovacuum); a VACUUM here would need the table's owner.
            return Cursor([])
        if upper.startswith("SELECT 1 FROM SQLITE_MASTER"):
            return self._raw("SELECT 1 FROM information_schema.tables WHERE table_schema = current_schema() "
                             f"AND table_name IN ({', '.join('%s' for _ in TABLES)})", TABLES)
        cur = self._raw(translate(sql), params)
        m = re.match(r"INSERT INTO (\w+)", s)
        if m and m.group(1) in RETURNING:
            row = cur.fetchone()
            cur.lastrowid = row[0] if row else None
        return cur

    def _format(self) -> int:
        if self._raw("SELECT to_regclass('gmd_meta')").fetchone()[0] is None:
            return 0
        row = self._raw("SELECT value FROM gmd_meta WHERE key = 'format'").fetchone()
        return int(row[0]) if row else 0


def connect(url: str) -> Connection:
    return Connection(url)


def summary(url: str) -> tuple:
    """(format number, [(status, count)] of runs) of a PostgreSQL journal, read without changing it; the format is 0
    and the list empty when the database holds no journal yet. For `gmd doctor`."""
    db = Connection(url)
    try:
        fmt = db._format()
        has_runs = db._raw("SELECT to_regclass('runs')").fetchone()[0] is not None
        rows = db._raw("SELECT status, COUNT(*) FROM runs GROUP BY status ORDER BY 2 DESC").fetchall() \
            if has_runs else []
        return fmt, [(s, int(n)) for s, n in rows]
    finally:
        db.close()
