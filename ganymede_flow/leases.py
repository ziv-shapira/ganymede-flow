"""Keeping runs owned while this process works on them.

A queued or running run carries the id of the journal object working on it (`owner`) and a time (`lease_until`)
after which another process may take it over (journal.py, "Ownership"). While anything in this process works on
runs, a heartbeat thread per journal object moves those leases forward every third of the lease. When the process
dies, the heartbeat stops with it, the leases run out, and `gmd serve` on another machine (or this one, restarted)
marks the runs interrupted and, if configured, resumes them.

    with leases.kept(journal):      # the runner, around executing a run; `gmd serve`, for as long as it serves
        ...

If the heartbeat cannot reach the journal for a whole lease, another process may take the run over. The runner
checks, before every step, that the run is still its own, and stops (without writing anything) when it is not.
"""
from __future__ import annotations

import threading
from contextlib import contextmanager
from typing import Iterator

_LOCK = threading.Lock()
_BEATS: dict = {}                       # id(journal) -> _Heartbeat


class _Heartbeat:
    def __init__(self, journal):
        self.journal, self.holders = journal, 0
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._beat, name="gmd-lease", daemon=True)

    def _beat(self) -> None:
        while not self.stop.wait(max(0.05, self.journal.lease_seconds / 3)):
            if getattr(self.journal, "closed", False):
                return
            try:
                self.journal.renew_leases()
            except Exception:  # noqa: BLE001  (an unreachable journal: the runner's ownership check stops the run)
                pass


@contextmanager
def kept(journal) -> Iterator[None]:
    """Renew `journal`'s leases in the background until the last holder in this process lets go."""
    with _LOCK:
        beat = _BEATS.get(id(journal))
        if beat is None or beat.journal is not journal:
            beat = _BEATS[id(journal)] = _Heartbeat(journal)
            try:
                beat.thread.start()
            except RuntimeError:        # no threads here (Pyodide, in the browser playground): with no other
                pass                    # process to take a run over, a lease that is not renewed costs nothing
        beat.holders += 1
    try:
        yield
    finally:
        with _LOCK:
            beat.holders -= 1
            if beat.holders == 0:
                beat.stop.set()
                if _BEATS.get(id(journal)) is beat:
                    del _BEATS[id(journal)]
