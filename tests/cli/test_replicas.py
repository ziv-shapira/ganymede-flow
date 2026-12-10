"""Several `gmd serve` processes on one journal: each run is worked on by one of them at a time.

Two Services over two Journal objects on the same SQLite file stand in for two servers on one PostgreSQL journal:
each Journal object is an owner of its own, and SQLite's single writer gives the same compare-and-set."""
import copy
import json
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from ganymede_flow.journal import Journal  # noqa: E402
from ganymede_flow.project import ServeConfig  # noqa: E402
from ganymede_flow.providers import MockProvider  # noqa: E402
from ganymede_flow_cli.serve import Service, ServiceError  # noqa: E402
from tests.cli.test_serve import ROUTINE, Fixture, poll  # noqa: E402


class Replica:
    """A second server: its own Journal object on the fixture's journal file, and its own Service."""

    def __init__(self, fx, config=None, script=None):
        self.journal = Journal(fx.root / "journal.db")
        self.service = Service(fx.root, self.journal, None, config=config or ServeConfig(),
                               provider_factory=lambda: MockProvider(copy.deepcopy(script or fx.script)),
                               parse_fn=fx._parse, log=lambda m: None)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.service.shutdown(grace=5)
        self.journal.close()


def blocking(gate):
    class Blocking(MockProvider):
        def complete(self, **kw):
            gate.wait(20)
            return super().complete(**kw)
    return Blocking


def expire(journal):
    """Make every lease `journal` holds run out, as if its process had stopped renewing them long ago."""
    journal.renew_leases(now=time.time() - 3600)


def test_a_server_starting_leaves_runs_another_server_is_working_on():
    gate = threading.Event()
    with Fixture(provider_factory=lambda: blocking(gate)(copy.deepcopy(ROUTINE))) as fx:
        run_id = fx.service.start("triage", ["x"])["run_id"]
        poll(lambda: fx.service.summary(run_id)["status"] == "running")
        with Replica(fx, ServeConfig(resume_interrupted=True)) as b:
            assert b.service.recover() == []                              # before: marked interrupted, and resumed
            assert b.journal.run_owner(run_id)[:2] == ("running", fx.journal.owner)
            gate.set()
            fx.wait()
            assert fx.service.summary(run_id)["status"] == "done"
            assert [s["name"] for s in fx.journal.steps(run_id)] == ["classify", "draft_reply"]   # once each


def test_a_server_shutting_down_leaves_the_other_servers_runs_alone():
    gate = threading.Event()
    with Fixture(provider_factory=lambda: blocking(gate)(copy.deepcopy(ROUTINE))) as fx:
        run_id = fx.service.start("triage", ["x"])["run_id"]
        poll(lambda: fx.service.summary(run_id)["status"] == "running")
        with Replica(fx) as b:
            b.service.shutdown(grace=0.1)
            assert b.journal.run_owner(run_id)[:2] == ("running", fx.journal.owner)
        gate.set()
        fx.wait()
        assert fx.service.summary(run_id)["status"] == "done"


def test_runs_of_a_server_that_died_are_taken_over_once_its_leases_run_out():
    gate = threading.Event()
    with Fixture(provider_factory=lambda: blocking(gate)(copy.deepcopy(ROUTINE))) as fx:
        run_id = fx.service.start("triage", ["x"])["run_id"]
        poll(lambda: fx.service.summary(run_id)["status"] == "running")
        with Replica(fx, ServeConfig(resume_interrupted=True), script=ROUTINE) as b:
            expire(fx.journal)                                            # the first server "died" mid-call
            assert b.service.adopt_orphans() == [run_id]
            assert b.service.wait_idle(20) and b.service.summary(run_id)["status"] == "done"
            gate.set()                                                    # the first one wakes up, too late
            fx.wait()
            run = b.service.summary(run_id)
            assert run["status"] == "done" and run["result"] == "Hello there"
            assert [s["name"] for s in b.journal.steps(run_id)] == ["classify", "draft_reply"]


def test_a_runner_that_lost_its_run_stops_without_writing():
    gate = threading.Event()
    with Fixture(provider_factory=lambda: blocking(gate)(copy.deepcopy(ROUTINE))) as fx:
        run_id = fx.service.start("triage", ["x"])["run_id"]
        poll(lambda: fx.service.summary(run_id)["status"] == "running")
        with Replica(fx) as b:
            assert b.journal.claim_run(run_id, ("running",), "queued", now=time.time() + 3600)
            gate.set()                                   # classify returns; the next step sees the run is not its own
            fx.wait()
            assert b.journal.run_owner(run_id)[:2] == ("queued", b.journal.owner)
            assert "draft_reply" not in [s["name"] for s in b.journal.steps(run_id)]


def test_one_approval_wins_when_two_servers_get_one_at_once():
    with Fixture() as fx:
        run_id = fx.service.start("triage", ["x"])["run_id"]
        fx.wait()
        assert fx.service.summary(run_id)["status"] == "suspended"
        with Replica(fx) as b:
            barrier, results = threading.Barrier(2), []

            def approve(service, who):
                barrier.wait()
                try:
                    service.approve(run_id, True, who)
                    results.append(who)
                except ServiceError as e:
                    results.append(e.code)

            threads = [threading.Thread(target=approve, args=(s, w))
                       for s, w in ((fx.service, "a"), (b.service, "b"))]
            for t in threads:
                t.start()
            for t in threads:
                t.join(20)
            fx.wait()
            assert b.service.wait_idle(20)
            winners = [r for r in results if r in ("a", "b")]
            assert len(winners) == 1 and len(results) == 2, results
            assert fx.service.summary(run_id)["status"] == "done"
            decision = json.loads(fx.journal.get_step(run_id, "1")["output"])
            assert decision["source"] == f"http:{winners[0]}"
            assert len([s for s in fx.journal.steps(run_id) if s["name"] == "draft_reply"]) == 1


def test_a_timed_wake_is_taken_by_one_server():
    with Fixture() as fx:
        run_id = fx.service.start("triage", ["x"])["run_id"]
        fx.wait()
        with Replica(fx) as b:
            assert fx.journal.claim_run(run_id, ("suspended",), "queued")      # the first server woke it
            assert b.service.wake_due(now=10.0**12) == []
            fx.journal.set_status(run_id, "suspended")


def test_resume_from_the_python_api_refuses_a_run_another_process_works_on():
    import ganymede_flow
    from ganymede_flow.api import GanymedeUsageError
    with Fixture() as fx:
        run_id = fx.service.start("triage", ["x"])["run_id"]
        fx.wait()
        assert fx.journal.claim_run(run_id, ("suspended",), "running")
        (fx.root / "src" / "main.gmd").write_text(
            'flow triage(m: Text) -> Text { return m }\n', encoding="utf-8")
        with ganymede_flow.load(fx.root / "src" / "main.gmd", journal=str(fx.root / "journal.db"), mock={}) as app:
            try:
                app.resume(run_id, approve=True)
            except GanymedeUsageError as e:
                assert "being worked on by" in str(e) and fx.journal.owner in str(e)
            else:
                raise AssertionError("resumed a run another process owns")
        fx.journal.set_status(run_id, "suspended")
