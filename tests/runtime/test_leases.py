"""Run leases where threads cannot start: the browser playground runs the engine in Pyodide, which has none, so the
lease heartbeat is skipped there instead of failing every run."""
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import ganymede_flow  # noqa: E402
from ganymede_flow import leases, scaffold  # noqa: E402


class _NoThreads(threading.Thread):
    def start(self):
        raise RuntimeError("can't start new thread")      # what Pyodide says


def test_a_run_finishes_where_no_thread_can_start(monkeypatch):
    monkeypatch.setattr(leases.threading, "Thread", _NoThreads)
    with tempfile.TemporaryDirectory() as d:
        root = Path(d) / "app"
        scaffold.create_project(root)
        with ganymede_flow.load(root, mock=root / "mock.json", journal=":memory:") as app:
            for _ in range(2):                              # and again, once the first heartbeat is let go
                r = app.run("triage", "I was charged twice!", auto_approve=True)
                assert r.done and r.result.startswith("Hi there")
    assert leases._BEATS == {}


def test_the_heartbeat_still_runs_where_threads_can_start():
    class J:
        lease_seconds, closed, renewed = 0.15, False, 0

        def renew_leases(self):
            J.renewed += 1
    journal = J()
    with leases.kept(journal):
        assert leases._BEATS[id(journal)].thread.is_alive()
        leases._BEATS[id(journal)].thread.join(0.3)
    assert J.renewed >= 1 and id(journal) not in leases._BEATS
