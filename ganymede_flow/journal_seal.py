"""What every journal backend shares: which columns hold content, where each value is bound, and how it is sealed.

Journal (SQLite, journal.py), DocJournal (journal_docs.py: the in-memory mock and TinyDB) all seal and open values
the same way, so the rules live here once. Encryption itself is journal_crypto.py; this is the journal's use of it.
"""
from __future__ import annotations

from typing import Callable, Optional

from .journal_crypto import HMAC_PREFIX, JournalKeyError, Sealer, is_sealed, no_key_error

RUN_CONTENT = ("args", "source", "result", "error")                 # sealed when the journal has a key
STEP_CONTENT = ("input", "output", "error", "convo", "result")
THREAD_CONTENT = ("question", "answer")


def _run_at(run_id, column) -> str:
    return f"run {run_id}|{column}"


def _step_at(run_id, step, sub, column) -> str:
    return f"run {run_id}|{step}|{sub}|{column}"


def _event_at(run_id, event_id, name) -> str:
    return f"run {run_id}|event {event_id}|{name}|value"


def _state_at(thread, name) -> str:
    """Bound to the thread and the state's name: a value moved to another thread or state fails to open."""
    return f"thread {thread}|state {name}|value"


def _thread_at(thread, run_id, step, column) -> str:
    """Bound to the thread too: an exchange moved to another thread fails to open."""
    return f"run {run_id}|{step}|thread {thread}|{column}"


class Sealing:
    """Mixin: a journal's key, and sealing and opening of the values it stores."""

    sealer: Optional[Sealer]
    key_env: str

    def _init_sealing(self, key: Optional[str], key_env: str) -> None:
        self.key_env = key_env
        self.sealer = Sealer(key, key_env) if key else None     # refused before anything is touched

    def _seal(self, text: Optional[str], where: str) -> Optional[str]:
        return self.sealer.seal(text, where) if self.sealer else text

    def _key_hash(self, h: Optional[str]) -> Optional[str]:
        return self.sealer.keyed_hash(h) if self.sealer else h

    def _key_hash_source(self, h: Optional[str]) -> Optional[str]:
        """`source_hash` is a bare hex digest; keyed, it takes the `hmac-sha256:` form."""
        return self._key_hash(h if h is None or ":" in h else f"sha256:{h}") if self.sealer else h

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

    def _open_exchange(self, r: dict) -> dict:
        """With a key, a plain exchange is refused rather than shown to a model: nobody can vouch for it."""
        for c in THREAD_CONTENT:
            if is_sealed(r[c]):
                if self.sealer is None:
                    raise no_key_error(r["run_id"], self.key_env)
                r[c] = self.sealer.open(r[c], _thread_at(r["thread"], r["run_id"], r["step"], c))
            elif self.sealer is not None:
                raise JournalKeyError(
                    f"thread `{r['thread']}` holds memory that is not encrypted, so it is not given to a model: a "
                    f"plain value cannot show whether the journal file was changed. If it was written before the "
                    f"journal key was set, run `gmd journal encrypt`.")
        return r

    def _open_state(self, r: dict) -> dict:
        import json
        v = r["value"]
        if is_sealed(v):
            if self.sealer is None:
                raise JournalKeyError(f"thread `{r['thread']}` holds encrypted state; set {self.key_env} to the key "
                                      f"it was written with to read it")
            v = self.sealer.open(v, _state_at(r["thread"], r["name"]))
        elif self.sealer is not None:
            raise JournalKeyError(
                f"thread `{r['thread']}` holds state `{r['name']}` that is not encrypted, so it is not used: a plain "
                f"value cannot show whether the journal file was changed. If it was written before the journal key "
                f"was set, run `gmd journal encrypt`.")
        return {**r, "value": json.loads(v)}

    def _reseal(self, value, where: str, old: Optional[Sealer], counts: list) -> tuple:
        """(plain text, sealed value) for one stored value, for `encrypt` (old=None) and `rekey`. `counts` is
        [plain values sealed, sealed values re-sealed]. (None, None) for a null; the plain text is None when the
        value was left as it is (sealed already, and nothing to rekey)."""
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

    def _rehash(self, stored: Optional[str], recompute: Callable[[], str], old: Optional[Sealer]) -> Optional[str]:
        """A replay hash under this key. A plain `sha256:` one is keyed as it is; one keyed under the old
        key cannot be unkeyed, so it is computed again from the opened value."""
        if stored is None or old is None or not stored.startswith(HMAC_PREFIX):
            return self._key_hash(stored)
        return self._key_hash(recompute())
