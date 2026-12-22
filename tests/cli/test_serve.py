"""`gmd serve` tests: the service rules, the scheduler, and the HTTP API over a real socket.

Flows come from hand-built ASTs (the parse step is injected), the model is a mock, and the journal is SQLite
in a temp folder; no Lark and no network.
Run:  python -m pytest tests/cli/test_serve.py     (or)    python tests/cli/test_serve.py
"""
import copy
import http.client
import json
import os
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from ganymede_flow import scaffold  # noqa: E402
from ganymede_flow_cli import cli  # noqa: E402
from ganymede_flow import nodes as N  # noqa: E402
from ganymede_flow.diagnostics import Diagnostic  # noqa: E402
from ganymede_flow_cli.httpapi import Auth, make_server  # noqa: E402
from ganymede_flow.journal import Journal  # noqa: E402
from ganymede_flow.parser import GanymedeSyntaxError, parse  # noqa: E402
from ganymede_flow.project import HookConfig, ScheduleConfig, ServeConfig, load_manifest  # noqa: E402
from ganymede_flow.providers import MockProvider  # noqa: E402
from ganymede_flow_cli.serve import Scheduler, Service, ServiceError  # noqa: E402
from tests.lang.test_checker import P, T  # noqa: E402
from tests.runtime.test_project import call_main, raises, template_program, write_manifest  # noqa: E402

URGENT = scaffold.MOCK
ROUTINE = {"classify": [{"category": "bug", "urgency": "routine", "summary": "x"}], "draft_reply": ["Hello there"]}
SECRET = "hook-secret-for-tests"


def pair_program():
    """flow pair(a, b) -> Text : two Text parameters, no agents (finishes instantly)."""
    return N.Program([N.FlowDecl("pair", [P("a", "Text"), P("b", "Text")], T("Text"), [N.Return(N.Ident("a"))])])


class Fixture:
    """A project folder, a journal, and a Service wired to a mock model."""

    def __init__(self, script=None, program=None, config=None, provider_factory=None, manifest=None):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name).resolve()
        (self.root / "src").mkdir()
        (self.root / "src" / "main.gmd").write_text("// content is irrelevant: parse is injected", encoding="utf-8")
        self.script = script if script is not None else URGENT
        self.program = program or template_program()
        self.journal = Journal(self.root / "journal.db")
        self.service = Service(
            self.root, self.journal, manifest, config=config or ServeConfig(),
            provider_factory=provider_factory or (lambda: MockProvider(copy.deepcopy(self.script))),
            parse_fn=self._parse, log=lambda m: None)

    def _parse(self, source):
        if "BROKEN" in source:
            raise GanymedeSyntaxError(Diagnostic("error", "E000", "syntax error: unexpected `BROKEN`", N.Pos(1, 1)))
        return self.program

    def add_file(self, rel, text="x"):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def wait(self, timeout=20):
        assert self.service.wait_idle(timeout), "runs did not finish in time"

    def close(self):
        self.service.shutdown(grace=5)
        self.journal.close()
        self._tmp.cleanup()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def raises_service(status, fn):
    try:
        fn()
    except ServiceError as e:
        assert e.status == status, f"expected {status}, got {e.status}: {e.message}"
        return e
    raise AssertionError(f"expected a ServiceError {status}")


def poll(fn, timeout=20, interval=0.02):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        value = fn()
        if value:
            return value
        time.sleep(interval)
    raise AssertionError("condition not reached in time")


class Env:
    """Set environment variables for the duration of a test."""

    def __init__(self, **kv):
        self.kv, self.saved = kv, {}

    def __enter__(self):
        for k, v in self.kv.items():
            self.saved[k] = os.environ.get(k)
            os.environ[k] = v

    def __exit__(self, *exc):
        for k, v in self.saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


# ====================================================================== configuration
def test_serve_section_of_flow_toml():
    with tempfile.TemporaryDirectory() as d:
        m = load_manifest(write_manifest(d, '[serve]\nport = 9000\nmax_concurrent_runs = 2\n'
                                            '[[serve.hooks]]\nname = "ticket"\nflow = "triage"\nsecret_env = "S"\n'
                                            '[[serve.schedules]]\nname = "morning"\nflow = "digest"\nat = "09:00"\nargs = ["d"]\n'
                                            '[[serve.schedules]]\nname = "poll"\nflow = "check"\nevery = "5min"\n'))
        assert (m.serve.port, m.serve.max_concurrent_runs, m.warnings) == (9000, 2, [])
        assert m.serve.hooks[0].secret_env == "S" and m.serve.schedules[1].every_ms == 300_000
        assert m.serve.hooks[0].signature == "timestamped"                                    # the default
        gh = load_manifest(write_manifest(d, '[[serve.hooks]]\nname = "gh"\nflow = "f"\nsecret_env = "S"\n'
                                             'signature = "body"\n'))
        assert gh.serve.hooks[0].signature == "body"
        assert m.serve.schedules[0].at == "09:00" and m.serve.schedules[0].args == ["d"]
        from ganymede_flow.project import ManifestError
        for bad in ('[[serve.hooks]]\nname = "t"\nflow = "f"\n',                                  # unsigned hook
                    '[[serve.schedules]]\nname = "s"\nflow = "f"\n',                              # no every/at
                    '[[serve.schedules]]\nname = "s"\nflow = "f"\nevery = "1s"\nat = "09:00"\n',  # both
                    '[[serve.schedules]]\nname = "s"\nflow = "f"\nat = "25:00"\n',
                    '[[serve.schedules]]\nname = "s"\nflow = "f"\nevery = "5"\n',
                    '[[serve.hooks]]\nname = "bad name"\nflow = "f"\nsecret_env = "S"\n',
                    '[[serve.hooks]]\nname = "t"\nflow = "f"\nsecret_env = "S"\nsignature = "none"\n',
                    "[serve]\nport = 70000\n"):
            raises(ManifestError, lambda: load_manifest(write_manifest(d, bad)))


# ====================================================================== the flows a project serves
def test_lists_served_flows_and_reports_files_that_do_not_parse():
    with Fixture() as fx:
        fx.add_file("src/bad.gmd", "BROKEN")
        out = fx.service.flows()
        assert [(f["name"], f["file"]) for f in out["flows"]] == [("triage", os.path.join("src", "main.gmd"))]
        assert out["flows"][0]["params"] == [{"name": "message", "type": "Text"}]
        assert out["flows"][0]["budget"] == {"calls": "4"}
        assert out["files_with_errors"][0]["file"].endswith("bad.gmd")
        assert "BROKEN" in out["files_with_errors"][0]["errors"][0]


def test_unknown_ambiguous_and_out_of_project_flows_are_clear_errors():
    with Fixture() as fx:
        e = raises_service(404, lambda: fx.service.start("triag", ["x"]))
        assert "Did you mean `triage`" in e.message
        fx.add_file("src/other.gmd")
        e = raises_service(409, lambda: fx.service.start("triage", ["x"]))
        assert "`file`" in e.message
        assert fx.service.start("triage", ["x"], file=os.path.join("src", "main.gmd"))["status"] in (
            "queued", "running", "suspended")
        raises_service(400, lambda: fx.service.start("triage", ["x"], file=os.path.join("..", "elsewhere.gmd")))
        fx.wait()


def test_arguments_are_type_checked_by_position_or_by_name():
    with Fixture(program=pair_program()) as fx:
        assert fx.service.start("pair", ["a", "b"])["args"] == {"a": "a", "b": "b"}
        assert fx.service.start("pair", {"b": "2", "a": "1"})["args"] == {"a": "1", "b": "2"}
        raises_service(400, lambda: fx.service.start("pair", ["only one"]))
        raises_service(400, lambda: fx.service.start("pair", {"a": "1", "c": "3"}))
        raises_service(400, lambda: fx.service.start("pair", ["a", 5]))
        raises_service(400, lambda: fx.service.start("pair", "nope"))
        fx.wait()


def test_a_text_argument_outside_its_limits_is_refused():
    program = parse('flow ref(id: Text matching "^T-[0-9]+$") -> Text { return id }')
    with Fixture(program=program) as fx:
        assert fx.service.start("ref", ["T-101"])["args"] == {"id": "T-101"}
        assert "does not match the pattern" in raises_service(400, lambda: fx.service.start("ref", ["nope"])).message
        fx.wait()


def test_a_cost_budget_without_a_price_is_refused_with_422():
    program = template_program()
    program.decls[-1].budget = {"cost": "$1.00"}
    with Fixture(program=program) as fx:
        e = raises_service(422, lambda: fx.service.start("triage", ["x"]))
        assert "claude-sonnet-5-5" in e.message and fx.journal.list_runs() == []


# ====================================================================== runs and approvals
def test_a_run_starts_suspends_for_approval_and_completes_when_approved():
    with Fixture() as fx:
        started = fx.service.start("triage", ["charged twice"])
        assert started["trigger"] == "api" and started["status"] in ("queued", "running")
        fx.wait()
        run = fx.service.get_run(started["run_id"])
        assert run["status"] == "suspended" and run["awaiting"]["step"] == "1"
        assert run["awaiting"]["asking"]["urgency"] == "urgent"
        assert [s["name"] for s in run["steps"]] == ["classify", "human.approve"]

        fx.service.approve(started["run_id"], True, "admin")
        fx.wait()
        done = fx.service.get_run(started["run_id"])
        assert done["status"] == "done" and done["result"].startswith("Hi there")
        decision = json.loads(fx.journal.get_step(started["run_id"], "1")["output"])
        assert decision == {"approved": True, "source": "http:admin"}                # who decided is on record


def test_a_rejection_ends_the_run_and_is_recorded():
    with Fixture() as fx:
        run_id = fx.service.start("triage", ["x"])["run_id"]
        fx.wait()
        fx.service.approve(run_id, False, "approver")
        fx.wait()
        run = fx.service.get_run(run_id)
        assert run["status"] == "failed" and run["error"] == "human declined"
        assert json.loads(fx.journal.get_step(run_id, "1")["output"])["source"] == "http:approver"


def test_approvals_only_apply_to_runs_that_are_waiting_for_one():
    with Fixture(script=ROUTINE) as fx:
        raises_service(404, lambda: fx.service.approve("run_00000000", True, "admin"))
        run_id = fx.service.start("triage", ["x"])["run_id"]
        fx.wait()
        assert fx.service.get_run(run_id)["status"] == "done"
        assert raises_service(409, lambda: fx.service.approve(run_id, True, "admin")).code == "not_awaiting_approval"


def test_an_approval_cannot_be_applied_twice():
    with Fixture() as fx:
        run_id = fx.service.start("triage", ["x"])["run_id"]
        fx.wait()
        fx.service.approve(run_id, True, "admin")
        raises_service(409, lambda: fx.service.approve(run_id, True, "admin"))       # busy or already done: never twice
        fx.wait()
        assert fx.service.get_run(run_id)["status"] == "done"


def test_errored_runs_can_be_resumed_but_other_states_cannot():
    attempts = []

    def factory():
        attempts.append(1)
        return MockProvider(copy.deepcopy(URGENT if len(attempts) > 1 else {}))       # first attempt has no answers

    with Fixture(provider_factory=factory) as fx:
        run_id = fx.service.start("triage", ["x"])["run_id"]
        fx.wait()
        assert fx.service.get_run(run_id)["status"] == "error"
        fx.service.resume(run_id, "admin")
        fx.wait()
        assert fx.service.get_run(run_id)["status"] == "suspended"                     # progressed to the approval
        e = raises_service(409, lambda: fx.service.resume(run_id, "admin"))
        assert e.code == "not_resumable" and "approve" in e.message


def test_runs_wait_in_a_queue_when_the_pool_is_full():
    gate = threading.Event()

    class Blocking(MockProvider):
        def complete(self, **kw):
            gate.wait(20)
            return super().complete(**kw)

    with Fixture(config=ServeConfig(max_concurrent_runs=1),
                 provider_factory=lambda: Blocking(copy.deepcopy(ROUTINE))) as fx:
        first = fx.service.start("triage", ["a"])["run_id"]
        second = fx.service.start("triage", ["b"])["run_id"]
        poll(lambda: fx.service.summary(first)["status"] == "running")
        assert fx.service.summary(second)["status"] == "queued"
        gate.set()
        fx.wait()
        assert [fx.service.summary(r)["status"] for r in (first, second)] == ["done", "done"]


def test_idempotency_keys_make_retries_safe():
    with Fixture(script=ROUTINE) as fx:
        a = fx.service.start("triage", ["x"], idempotency_key="k-1")
        b = fx.service.start("triage", ["x"], idempotency_key="k-1")
        c = fx.service.start("triage", ["x"], idempotency_key="k-2")
        assert a["run_id"] == b["run_id"] and b["duplicate"] and not a.get("duplicate")
        assert c["run_id"] != a["run_id"] and len(fx.journal.list_runs()) == 2
        fx.wait()


# ====================================================================== webhooks
def hook_fixture(program=None, flow="triage", script=ROUTINE, signature="timestamped"):
    return Fixture(script=script, program=program,
                   config=ServeConfig(hooks=[HookConfig("ticket", flow, "TICKET_SECRET", signature=signature)]))


def signed(body: bytes, timestamp=None, secret=SECRET):
    ts = int(time.time()) if timestamp is None else timestamp
    return {"x-ganymede-timestamp": str(ts), "x-ganymede-signature": Service.sign(secret, body, ts)}


def test_a_signed_webhook_starts_a_run_with_the_body_as_the_single_text_argument():
    with Env(TICKET_SECRET=SECRET), hook_fixture() as fx:
        body = "My invoice is wrong".encode()
        run = fx.service.trigger_hook("ticket", body, signed(body))
        assert run["trigger"] == "hook:ticket" and run["args"] == {"message": "My invoice is wrong"}
        fx.wait()


def test_webhooks_reject_bad_signatures_before_doing_anything():
    with Env(TICKET_SECRET=SECRET), hook_fixture() as fx:
        body = b"hello"
        now = str(int(time.time()))
        for headers in ({"x-ganymede-timestamp": now},
                        {"x-ganymede-timestamp": now, "x-ganymede-signature": "sha256=" + "0" * 64},
                        signed(body, secret="wrong"),
                        signed(b"different body"),
                        {"x-ganymede-timestamp": now, "x-ganymede-signature": "é"},
                        {"x-ganymede-timestamp": now, "x-ganymede-signature": Service.sign(SECRET, body)},   # body only
                        # re-stamped; signed at `now` explicitly, or a second ticking over could make them equal
                        {**signed(body, timestamp=int(now)), "x-ganymede-timestamp": str(int(now) + 1)}):
            assert raises_service(401, lambda: fx.service.trigger_hook("ticket", body, headers)).code == "bad_signature"
        for headers in ({}, {"x-ganymede-signature": Service.sign(SECRET, body)},
                        {"x-ganymede-timestamp": "soon", "x-ganymede-signature": "x"}):
            assert raises_service(401, lambda: fx.service.trigger_hook("ticket", body, headers)).code == "bad_timestamp"
        assert fx.journal.list_runs() == []
        raises_service(404, lambda: fx.service.trigger_hook("nope", body, signed(body)))
        assert fx.service.trigger_hook("ticket", body, signed(body))
        fx.wait()


def test_timestamped_webhooks_cannot_be_replayed():
    with Env(TICKET_SECRET=SECRET), hook_fixture() as fx:
        body = b"refund please"
        headers = signed(body)
        first = fx.service.trigger_hook("ticket", body, headers)
        for extra in ({}, {"x-delivery-id": "a-new-id"}, {"idempotency-key": "another"}):   # unsigned headers
            again = fx.service.trigger_hook("ticket", body, {**headers, **extra})
            assert again["run_id"] == first["run_id"] and again["duplicate"]
        later = time.time() + 301
        fx.service.clock = lambda: later                                     # the same capture, 5 minutes on
        assert raises_service(401, lambda: fx.service.trigger_hook("ticket", body, headers)).code == "bad_timestamp"
        early = time.time() - 301
        fx.service.clock = lambda: early                                     # ...or stamped in the future
        assert raises_service(401, lambda: fx.service.trigger_hook("ticket", b"x", signed(b"x"))).code == "bad_timestamp"
        assert len(fx.journal.list_runs()) == 1
        fx.wait()


def test_body_signed_hooks_accept_github_style_deliveries():
    with Env(TICKET_SECRET=SECRET), hook_fixture(signature="body") as fx:
        body = b"push event"
        github = {"x-hub-signature-256": Service.sign(SECRET, body), "x-github-delivery": "d-1"}
        first = fx.service.trigger_hook("ticket", body, github)
        assert fx.service.trigger_hook("ticket", body, github)["run_id"] == first["run_id"]  # redelivery
        assert raises_service(401, lambda: fx.service.trigger_hook(
            "ticket", body, {"x-hub-signature-256": Service.sign(SECRET, b"other")})).code == "bad_signature"
        fx.wait()


def test_body_signed_hooks_run_a_body_once_whatever_delivery_id_comes_with_it():
    # The delivery id is not signed: someone who captured a delivery could resend it with a new one, or none,
    # and start another run (limit 5 before 0.14.0). The signature is the idempotency key now.
    with Env(TICKET_SECRET=SECRET), hook_fixture(signature="body") as fx:
        body = b"push event"
        signature = Service.sign(SECRET, body)
        first = fx.service.trigger_hook("ticket", body, {"x-hub-signature-256": signature, "x-github-delivery": "d-1"})
        for replay in ({"x-github-delivery": "d-2"}, {"x-delivery-id": "forged"}, {}):
            again = fx.service.trigger_hook("ticket", body, {"x-hub-signature-256": signature, **replay})
            assert again["run_id"] == first["run_id"] and again["duplicate"] is True
        other = fx.service.trigger_hook("ticket", b"another event",
                                        {"x-hub-signature-256": Service.sign(SECRET, b"another event")})
        assert other["run_id"] != first["run_id"]
        fx.wait()


def test_a_hook_with_no_secret_configured_on_the_server_refuses_everything():
    saved = os.environ.pop("TICKET_SECRET", None)
    try:
        with hook_fixture() as fx:
            e = raises_service(500, lambda: fx.service.trigger_hook("ticket", b"x", signed(b"x")))
            assert e.code == "hook_misconfigured"
            assert any("TICKET_SECRET" in p for p in fx.service.validate())             # ...and serve would not start
    finally:
        if saved is not None:
            os.environ["TICKET_SECRET"] = saved


def test_multi_parameter_flows_take_a_json_object_body_and_redeliveries_are_deduplicated():
    with Env(TICKET_SECRET=SECRET), hook_fixture(program=pair_program(), flow="pair") as fx:
        body = json.dumps({"a": "one", "b": "two"}).encode()
        headers = {**signed(body), "x-delivery-id": "delivery-77"}
        first = fx.service.trigger_hook("ticket", body, headers)
        again = fx.service.trigger_hook("ticket", body, headers)
        assert first["args"] == {"a": "one", "b": "two"} and again["run_id"] == first["run_id"] and again["duplicate"]
        plain = b"not json"
        raises_service(400, lambda: fx.service.trigger_hook("ticket", plain, signed(plain)))
        fx.wait()


def test_validate_reports_everything_that_should_stop_startup():
    cfg = ServeConfig(hooks=[HookConfig("a", "triage", "NOT_SET_ANYWHERE"), HookConfig("b", "ghost", "NOT_SET_ANYWHERE")],
                      schedules=[ScheduleConfig("s", "triage", args=[1, 2], every_ms=60000)])
    os.environ.pop("NOT_SET_ANYWHERE", None)
    with Fixture(config=cfg) as fx:
        problems = " | ".join(fx.service.validate())
        assert "NOT_SET_ANYWHERE" in problems and "ghost" in problems and "schedule `s`" in problems


# ====================================================================== schedules
def test_interval_schedules_fire_on_time_without_catching_up():
    cfg = ServeConfig(schedules=[ScheduleConfig("poll", "triage", ["tick"], every_ms=60_000)])
    with Fixture(script=ROUTINE, config=cfg) as fx:
        sched = Scheduler(fx.service, cfg.schedules, clock=lambda: 1000.0)
        assert sched.tick(1030.0) == []                                   # not yet due
        assert sched.tick(1060.0) == ["poll"]
        fx.wait()
        assert sched.tick(1061.0) == []
        assert sched.tick(1060.0 + 10 * 3600) == ["poll"]                 # down for 10 hours: ONE run, not 600
        fx.wait()
        runs = fx.journal.list_runs()
        assert len(runs) == 2 and {r["trigger"] for r in runs} == {"schedule:poll"}


def test_a_schedule_does_not_pile_up_while_its_last_run_is_still_active():
    cfg = ServeConfig(schedules=[ScheduleConfig("poll", "triage", ["tick"], every_ms=60_000)])
    with Fixture(script=URGENT, config=cfg) as fx:                         # urgent: each run waits for a human
        sched = Scheduler(fx.service, cfg.schedules, clock=lambda: 0.0)
        assert sched.tick(60.0) == ["poll"]
        fx.wait()
        assert sched.tick(120.0) == [] and sched.skipped[0][0] == "poll"
        assert len(fx.journal.list_runs()) == 1


def test_daily_schedules_fire_at_the_next_local_occurrence():
    at = ScheduleConfig("morning", "triage", at="09:00")
    assert Scheduler._next(at, datetime(2030, 1, 1, 8, 0).timestamp()) == datetime(2030, 1, 1, 9, 0).timestamp()
    assert Scheduler._next(at, datetime(2030, 1, 1, 9, 30).timestamp()) == datetime(2030, 1, 2, 9, 0).timestamp()
    assert Scheduler._next(at, datetime(2030, 1, 1, 9, 0).timestamp()) == datetime(2030, 1, 2, 9, 0).timestamp()


def test_a_schedule_that_cannot_start_is_recorded_not_fatal():
    cfg = ServeConfig(schedules=[ScheduleConfig("bad", "ghost", every_ms=1000)])
    with Fixture(config=cfg) as fx:
        sched = Scheduler(fx.service, cfg.schedules, clock=lambda: 0.0)
        assert sched.tick(5.0) == [] and sched.errors and "ghost" in sched.errors[0][2]


# ====================================================================== crash recovery
def test_runs_orphaned_by_a_crash_become_interrupted_or_are_resumed():
    with Fixture(script=ROUTINE) as fx:
        run_id = fx.service.start("triage", ["x"])["run_id"]
        fx.wait()
        fx.journal.set_status(run_id, "running")                          # the process "died" mid-run
        quiet = Service(fx.root, fx.journal, None, provider_factory=fx.service.provider_factory,
                        parse_fn=fx._parse, log=lambda m: None)
        assert quiet.recover() == [run_id] and quiet.summary(run_id)["status"] == "interrupted"
        quiet.shutdown(1)

        fx.journal.set_status(run_id, "running")
        auto = Service(fx.root, fx.journal, None, config=ServeConfig(resume_interrupted=True),
                       provider_factory=fx.service.provider_factory, parse_fn=fx._parse, log=lambda m: None)
        assert auto.recover() == [run_id]
        assert auto.wait_idle(20) and auto.summary(run_id)["status"] == "done"
        auto.shutdown(1)


def test_shutdown_marks_work_it_could_not_finish_as_interrupted():
    gate = threading.Event()

    class Blocking(MockProvider):
        def complete(self, **kw):
            gate.wait(20)
            return super().complete(**kw)

    with Fixture(provider_factory=lambda: Blocking(copy.deepcopy(ROUTINE))) as fx:
        run_id = fx.service.start("triage", ["x"])["run_id"]
        poll(lambda: fx.service.summary(run_id)["status"] == "running")
        fx.service.shutdown(grace=0.2)
        assert fx.service.summary(run_id)["status"] == "interrupted"      # resumable on the next start
        gate.set()
        fx.service.wait_idle(20)


# ====================================================================== HTTP, over a real socket
class Http:
    def __init__(self, fx, auth, max_body=1_000_000):
        self.fx = fx
        self.server = make_server(fx.service, auth, "127.0.0.1", 0, max_body)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def request(self, method, path, body=None, token=None, headers=None, raw=None):
        h = dict(headers or {})
        if token:
            h["Authorization"] = f"Bearer {token}"
        data = raw if raw is not None else (None if body is None else json.dumps(body).encode())
        if data is not None:
            h.setdefault("Content-Type", "application/json")
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=data, method=method, headers=h)
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                return resp.status, json.loads(resp.read() or b"null"), resp.headers
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"null"), e.headers

    def close(self):
        self.server.shutdown()
        self.server.server_close()


ADMIN, APPROVER = "admin-token-123", "approver-token-456"


class Api:
    """A Fixture plus a real HTTP server in front of it."""

    def __init__(self, script=URGENT, max_body=1_000_000, auth=None, **kw):
        self.fx = Fixture(script=script, **kw)
        self.http = Http(self.fx, auth or Auth(ADMIN, APPROVER), max_body=max_body)

    def __enter__(self):
        return self.http

    def __exit__(self, *exc):
        self.http.close()
        self.fx.close()


def test_http_health_needs_no_token_but_everything_else_does():
    with Api() as api:
        status, body = api.request("GET", "/health")[:2]
        assert status == 200 and body["status"] == "ok" and body["api"] == "1" and body["version"]
        for path in ("/flows", "/runs"):
            status, body, headers = api.request("GET", path)
            assert status == 401 and body["error"]["code"] == "unauthorized" and "Bearer" in headers["WWW-Authenticate"]
            assert api.request("GET", path, token="wrong-token")[0] == 401
        assert api.request("GET", "/flows", token=ADMIN)[1]["flows"][0]["name"] == "triage"


def test_http_full_flow_with_separate_admin_and_approver_roles():
    with Api() as api:
        status, run, _ = api.request("POST", "/runs", {"flow": "triage", "args": ["charged twice"]}, token=ADMIN)
        assert status == 202 and run["run_id"].startswith("run_")
        run_id = run["run_id"]
        poll(lambda: (lambda r: r if r["status"] == "suspended" else None)(
            api.request("GET", f"/runs/{run_id}", token=ADMIN)[1]))
        view = api.request("GET", f"/runs/{run_id}", token=APPROVER)[1]
        assert view["awaiting"]["asking"]["urgency"] == "urgent"
        assert not {"args", "result", "error", "steps", "file", "trigger"} & set(view)   # only what to decide on

        # the approver can read and decide, nothing more
        assert api.request("GET", "/runs", token=APPROVER)[0] == 403
        assert api.request("POST", "/runs", {"flow": "triage", "args": ["x"]}, token=APPROVER)[0] == 403
        assert api.request("POST", f"/runs/{run_id}/resume", {}, token=APPROVER)[0] == 403
        assert api.request("POST", f"/runs/{run_id}/approve", {"approved": "yes"}, token=APPROVER)[0] == 400
        status, answer, _ = api.request("POST", f"/runs/{run_id}/approve", {"approved": True}, token=APPROVER)
        assert status == 202 and "args" not in answer
        done = poll(lambda: (lambda r: r if r["status"] == "done" else None)(
            api.request("GET", f"/runs/{run_id}", token=ADMIN)[1]))
        assert done["result"].startswith("Hi there")
        # once decided, the run is out of the approver's sight: the same 404 as a run that never existed
        for path, body in ((f"/runs/{run_id}", None), (f"/runs/{run_id}/approve", {"approved": True})):
            status, error, _ = api.request("GET" if body is None else "POST", path, body, token=APPROVER)
            never = api.request("GET" if body is None else "POST", path.replace(run_id, "run_00000000"), body,
                                token=APPROVER)
            assert (status, error) == (never[0], {"error": {**never[1]["error"], "message": never[1]["error"][
                "message"].replace("run_00000000", run_id)}})
        assert api.request("POST", f"/runs/{run_id}/approve", {"approved": True}, token=ADMIN)[0] == 409   # not twice
        listed = api.request("GET", "/runs?status=done&limit=5", token=ADMIN)[1]["runs"]
        assert [r["run_id"] for r in listed] == [run_id]


def test_http_errors_are_precise():
    with Api(max_body=200) as api:
        assert api.request("POST", "/runs", raw=b"{not json", token=ADMIN)[1]["error"]["code"] == "bad_json"
        assert api.request("POST", "/runs", [1, 2], token=ADMIN)[1]["error"]["code"] == "bad_json"
        assert api.request("POST", "/runs", {}, token=ADMIN)[1]["error"]["code"] == "bad_request"
        assert api.request("POST", "/runs", {"flow": "ghost"}, token=ADMIN)[0] == 404
        assert api.request("POST", "/runs", {"flow": "triage", "args": ["x" * 5000]}, token=ADMIN)[0] == 413
        assert api.request("GET", "/nowhere", token=ADMIN)[0] == 404
        assert api.request("DELETE", "/runs", token=ADMIN)[0] == 405
        assert api.request("GET", "/runs/run_00000000", token=ADMIN)[0] == 404
        assert api.request("GET", "/runs/not-an-id", token=ADMIN)[0] == 404
        assert api.request("GET", "/runs?limit=abc", token=ADMIN)[1]["error"]["code"] == "bad_query"


def test_http_idempotency_key_header():
    with Api(script=ROUTINE) as api:
        h = {"Idempotency-Key": "client-key-1"}
        s1, r1, _ = api.request("POST", "/runs", {"flow": "triage", "args": ["x"]}, token=ADMIN, headers=h)
        s2, r2, _ = api.request("POST", "/runs", {"flow": "triage", "args": ["x"]}, token=ADMIN, headers=h)
        assert (s1, s2) == (202, 200) and r1["run_id"] == r2["run_id"] and r2["duplicate"] is True
        api.fx.wait()


def test_http_webhook_uses_the_signature_not_the_token():
    cfg = ServeConfig(hooks=[HookConfig("ticket", "triage", "TICKET_SECRET")])
    with Env(TICKET_SECRET=SECRET), Api(script=ROUTINE, config=cfg) as api:
        body = b"printer is on fire"
        ts = int(time.time())
        sig = {"X-Ganymede-Timestamp": str(ts), "X-Ganymede-Signature": Service.sign(SECRET, body, ts)}
        status, run, _ = api.request("POST", "/hooks/ticket", raw=body, headers=sig)       # no bearer token needed
        assert status == 202 and run["trigger"] == "hook:ticket"
        assert api.request("POST", "/hooks/ticket", raw=body, token=ADMIN)[0] == 401        # a token is not a signature
        assert api.request("POST", "/hooks/ticket", raw=body, headers={"X-Ganymede-Signature": "sha256=00"})[0] == 401
        api.fx.wait()


def test_http_rejected_posts_are_drained_so_the_response_arrives_and_the_connection_stays_usable():
    """Regression (Windows, WinError 10053): replying to a POST without reading its body and then closing made the
    OS reset the connection, which could destroy the response. The server now reads the unread body first."""
    with Api() as api:
        conn = http.client.HTTPConnection("127.0.0.1", api.port, timeout=10)
        payload = json.dumps({"flow": "triage", "args": ["x" * 200_000]})          # big enough to sit unread in a buffer
        for _ in range(3):                                                          # rejected, but on ONE connection
            conn.request("POST", "/runs", body=payload, headers={"Content-Type": "application/json"})   # no token
            resp = conn.getresponse()
            assert resp.status == 401 and resp.getheader("Connection") != "close"
            assert json.loads(resp.read())["error"]["code"] == "unauthorized"
        conn.request("GET", "/health")                                              # still in step afterwards
        assert conn.getresponse().status == 200
        conn.close()


def test_http_a_body_far_beyond_the_limit_is_refused_and_the_connection_closed():
    with Api(max_body=200) as api:
        conn = http.client.HTTPConnection("127.0.0.1", api.port, timeout=10)
        conn.putrequest("POST", "/runs")
        conn.putheader("Authorization", f"Bearer {ADMIN}")
        conn.putheader("Content-Type", "application/json")
        conn.putheader("Content-Length", str(10_000_000))                          # announced, never sent
        conn.endheaders()
        resp = conn.getresponse()
        assert resp.status == 413 and resp.getheader("Connection") == "close"
        conn.close()


def test_http_every_rejection_of_a_post_with_a_body_gets_its_response():
    """The exact failing call from the Windows run, repeated: the approver's forbidden resume, with a body."""
    with Api() as api:
        status, run, _ = api.request("POST", "/runs", {"flow": "triage", "args": ["x"]}, token=ADMIN)
        run_id = run["run_id"]
        for _ in range(25):
            assert api.request("POST", f"/runs/{run_id}/resume", {"rerun": False}, token=APPROVER)[0] == 403
            assert api.request("POST", "/runs", {"flow": "triage", "args": ["y" * 50_000]})[0] == 401
        api.fx.wait()


def test_open_mode_skips_tokens():
    with Api(script=ROUTINE, auth=Auth(open=True)) as api:
        assert api.request("GET", "/flows")[0] == 200
        assert api.request("POST", "/runs", {"flow": "triage", "args": ["x"]})[0] == 202
        api.fx.wait()


# ====================================================================== the command's startup refusals
def test_cli_serve_refuses_unsafe_or_incomplete_setups():
    original = cli.parse
    cli.parse = lambda source: template_program()
    saved = os.environ.pop("ANTHROPIC_API_KEY", None)
    try:
        with tempfile.TemporaryDirectory() as d:
            code, _, _ = call_main("serve", d, "--no-auth", "--host", "0.0.0.0", "--mock", "x.json")
            assert isinstance(code, str) and "loopback" in code
            code, _, _ = call_main("serve", d, "--port", "0")
            assert isinstance(code, str) and "ANTHROPIC_API_KEY" in code
    finally:
        cli.parse = original
        if saved is not None:
            os.environ["ANTHROPIC_API_KEY"] = saved


def test_cli_serve_will_not_start_with_a_hook_whose_secret_is_missing():
    original = cli.parse
    cli.parse = lambda source: template_program()
    os.environ.pop("DEFINITELY_UNSET_SECRET", None)
    try:
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "src").mkdir()
            (Path(d) / "src" / "main.gmd").write_text("x")
            (Path(d) / "ganymede.toml").write_text('[[serve.hooks]]\nname = "t"\nflow = "triage"\n'
                                               'secret_env = "DEFINITELY_UNSET_SECRET"\n')
            (Path(d) / "mock.json").write_text("{}")
            code, _, err = call_main("serve", d, "--port", "0", "--mock", str(Path(d) / "mock.json"))
            assert code == 1 and "DEFINITELY_UNSET_SECRET" in err and "not starting" in err
    finally:
        cli.parse = original


def test_cli_serve_names_the_variables_it_rejects_but_never_prints_their_values():
    values = {"LEAK_HOOK_SECRET": "hook-secret-value-1f9", "LEAK_NOTIFY_URL": "ftp://notify-url-value-7c2",
              "LEAK_NOTIFY_SECRET": "notify-secret-value-4ab"}
    original = cli.parse
    cli.parse = lambda source: template_program()
    os.environ.update(values)
    try:
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "src").mkdir()
            (Path(d) / "src" / "main.gmd").write_text("x")
            (Path(d) / "ganymede.toml").write_text(
                '[[serve.hooks]]\nname = "t"\nflow = "no_such_flow"\nsecret_env = "LEAK_HOOK_SECRET"\n'
                '[[serve.notify]]\nname = "ops"\nurl_env = "LEAK_NOTIFY_URL"\nsecret_env = "LEAK_NOTIFY_SECRET"\n')
            (Path(d) / "mock.json").write_text("{}")
            code, out, err = call_main("serve", d, "--port", "0", "--mock", str(Path(d) / "mock.json"))
            assert code == 1 and "not starting" in err and "LEAK_NOTIFY_URL" in err and "no_such_flow" in err
            for value in values.values():
                assert value not in err and value not in out
    finally:
        cli.parse = original
        for name in values:
            os.environ.pop(name, None)


if __name__ == "__main__":
    failed = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print("ok  ", name)
            except BaseException as ex:  # noqa: BLE001
                failed += 1
                print("FAIL", name, "->", repr(ex)[:300])
    sys.exit(1 if failed else 0)


def test_a_client_that_hangs_up_leaves_no_traceback(capsys):
    """A client resetting a kept-alive connection is ordinary: `gmd serve` prints no traceback for it."""
    import socket
    import struct
    with Fixture() as fx:
        server = make_server(fx.service, Auth(None), "127.0.0.1", 0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            for _ in range(3):
                s = socket.create_connection(("127.0.0.1", server.server_address[1]))
                s.sendall(b"GET /health HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
                assert b"200" in s.recv(4096)                       # the server now waits for the next request
                s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
                s.close()                                           # closing with linger 0 resets the connection
            time.sleep(0.5)
        finally:
            server.shutdown()
            server.server_close()
    err = capsys.readouterr().err
    assert "Traceback" not in err and "ConnectionResetError" not in err
