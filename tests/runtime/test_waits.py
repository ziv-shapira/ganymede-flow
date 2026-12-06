"""Waiting for input, events and time, and cancelling runs (P-9): `human.ask`, `event NAME: Type` with
`event.wait`, `time.sleep`, durations, `gmd signal` / `gmd cancel`, `app.signal` / `app.cancel`, and the
HTTP answer, events and cancel endpoints."""
import contextlib
import copy
import io
import json
import sys
import tempfile
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import ganymede_flow  # noqa: E402
from ganymede_flow import api, journaled  # noqa: E402
from ganymede_flow.checker import check  # noqa: E402
from ganymede_flow.journal import Journal  # noqa: E402
from ganymede_flow.parser import parse  # noqa: E402
from ganymede_flow.providers import MockProvider  # noqa: E402
from ganymede_flow.runner import EXIT_CANCELLED  # noqa: E402
from ganymede_flow_cli import cli  # noqa: E402
from ganymede_flow_cli.httpapi import Auth  # noqa: E402
from ganymede_flow_cli.serve import Service, ServiceError  # noqa: E402
from tests.cli.test_serve import ADMIN, APPROVER, Http, poll  # noqa: E402

SRC = """
type Payment = { amount: Int, ref: Text }
event payment_received: Payment "The payment provider confirmed a payment."

agent helper(x: Text) -> Text { "Help with {x}" }

flow order(item: Text) -> Text {
  let qty: Int in 1..100 = await human.ask("How many?")
  match await event.wait("payment_received", 48h) {
    received(p) => return p.ref + " x" + text.of(qty)
    timed_out   => fail "no payment"
  }
}

flow nap(x: Text) -> Text {
  await time.sleep(1h)
  return x
}

flow name(x: Text) -> Text {
  return await human.ask("Your name?")
}

flow slow(x: Text) -> Text {
  let a = helper(x)
  let b = helper(a)
  return b
}
"""
SCRIPT = {"helper": ["one", "two"]}


def codes(src: str) -> list:
    return sorted(d.code for d in check(parse(src)))


def project() -> Path:
    d = Path(tempfile.mkdtemp())
    (d / "ganymede.toml").write_text('[project]\nname = "t"\n', encoding="utf-8")
    (d / "main.gmd").write_text(SRC, encoding="utf-8")
    return d


@pytest.fixture
def clock(monkeypatch):
    now = [1_000_000.0]
    monkeypatch.setattr(journaled, "_now", lambda: now[0])
    return now


# ---------------------------------------------------------------- checking
FLOW = "flow f(x: Text) -> Text {{\n{body}\n  return x\n}}\n"


def test_the_example_checks_clean():
    assert codes(SRC) == []


def test_human_ask_needs_to_know_its_answer_type():
    assert "E089" in codes(FLOW.format(body='  await human.ask("q?")'))
    assert "E089" not in codes(FLOW.format(body='  let n: Int = await human.ask("q?")'))
    assert "E012" in codes(FLOW.format(body='  let n: Int = await human.ask(3)'))      # the question is Text
    assert "E014" in codes(FLOW.format(body='  let n: Int = await human.ask("a", "b")'))


def test_durations_only_as_the_length_of_a_wait():
    assert "E090" in codes(FLOW.format(body="  let d = 30min"))
    assert "E090" in codes(FLOW.format(body="  await time.sleep(0s)"))
    assert "E090" in codes(FLOW.format(body="  await time.sleep(3)"))
    for ok in ("30s", "5min", "2h", "7d"):
        assert codes(FLOW.format(body=f"  await time.sleep({ok})")) == [], ok


def test_event_wait_needs_a_declared_event_named_by_a_literal():
    decl = 'event go: Text\n'
    wait = '  match await event.wait({name}, 1h) {{\n    received(v) => return v\n    timed_out => return x\n  }}'
    assert codes(decl + FLOW.format(body=wait.format(name='"go"'))) == []
    assert "E091" in codes(decl + FLOW.format(body=wait.format(name='"og"')))
    assert "E091" in codes(decl + FLOW.format(body=wait.format(name="x")))
    missing = decl + FLOW.format(body='  match await event.wait("go", 1h) {\n    received(v) => return v\n  }')
    assert "E013" in codes(missing)                                   # timed_out must be handled
    assert "E002" in codes("event go: Txet\n")                        # the event's type is checked


def test_event_is_a_keyword():
    with pytest.raises(Exception):
        parse("flow f(event: Text) -> Text { return event }")


# ---------------------------------------------------------------- Python
def test_answer_event_and_timeout_from_python(clock):
    with ganymede_flow.load(project(), mock=SCRIPT, journal=":memory:") as app:
        r = app.run("order", "widget")
        assert r.suspended and r.awaiting["kind"] == "input" and r.awaiting["asking"] == "How many?"
        with pytest.raises(api.GanymedeUsageError):
            app.resume(r.run_id, answer=500)                           # outside 1..100
        with pytest.raises(api.GanymedeUsageError):
            app.resume(r.run_id, answer="three")
        assert app.get(r.run_id).status == "suspended"
        r = app.resume(r.run_id, answer=3)
        assert r.suspended and r.awaiting["kind"] == "event"
        assert r.awaiting["until"] == pytest.approx(clock[0] + 48 * 3600)
        with pytest.raises(api.GanymedeUsageError):
            app.signal(r.run_id, "payment_received", {"amount": "x"})   # does not fit Payment
        with pytest.raises(api.GanymedeUsageError):
            app.signal(r.run_id, "refund", {})                          # not declared
        assert app.journal.events(r.run_id) == []                       # nothing refused was kept
        done = app.signal(r.run_id, "payment_received", {"amount": 5, "ref": "PAY-1"})
        assert done.value() == "PAY-1 x3"

        t = app.run("order", "w")
        app.resume(t.run_id, answer=1)
        clock[0] += 47 * 3600
        assert app.resume(t.run_id).suspended                           # not yet
        clock[0] += 2 * 3600
        out = app.resume(t.run_id)
        assert out.status == "failed" and "no payment" in app.get(t.run_id).message


def test_an_event_sent_before_the_run_waits_is_kept(clock):
    with ganymede_flow.load(project(), mock=SCRIPT, journal=":memory:") as app:
        r = app.run("order", "e")
        kept = app.signal(r.run_id, "payment_received", {"amount": 1, "ref": "EARLY"})
        assert kept.suspended and kept.awaiting["kind"] == "input"
        assert app.resume(r.run_id, answer=2).value() == "EARLY x2"
        [event] = app.journal.events(r.run_id)
        assert event["step"] is not None                                 # taken by the wait


def test_a_taken_event_is_replayed_not_taken_again(clock):
    with ganymede_flow.load(project(), mock=SCRIPT, journal=":memory:") as app:
        r = app.run("order", "e")
        app.signal(r.run_id, "payment_received", {"amount": 1, "ref": "A"})
        app.signal(r.run_id, "payment_received", {"amount": 2, "ref": "B"})
        r = app.resume(r.run_id, answer=2)
        assert r.value() == "A x2"
        step = app.journal.events(r.run_id)[0]["step"]
        assert app.journal.take_event(r.run_id, "payment_received", step)[0] is True       # the same one
        assert [e["step"] for e in app.journal.events(r.run_id)][1] is None                # B is still kept


def test_time_sleep_waits_until_its_time(clock):
    with ganymede_flow.load(project(), mock=SCRIPT, journal=":memory:") as app:
        r = app.run("nap", "z")
        assert r.suspended and r.awaiting["kind"] == "time"
        assert app.journal.due_runs(clock[0]) == []
        assert app.resume(r.run_id).suspended
        clock[0] += 3601
        assert app.journal.due_runs(clock[0]) == [r.run_id]
        assert app.resume(r.run_id).value() == "z"


def test_a_cancelled_run_stays_cancelled(clock):
    with ganymede_flow.load(project(), mock=SCRIPT, journal=":memory:") as app:
        r = app.run("nap", "c")
        assert app.cancel(r.run_id).status == "cancelled"
        out = app.resume(r.run_id)
        assert out.status == "cancelled"
        with pytest.raises(api.GanymedeUsageError, match="already ended"):
            app.cancel(r.run_id)
        with pytest.raises(api.GanymedeUsageError):
            app.signal(r.run_id, "payment_received", {"amount": 1, "ref": "x"})
        app.journal.set_status(r.run_id, "done")                        # code finishing late cannot undo it
        assert app.get(r.run_id).status == "cancelled"


def test_events_are_sealed_in_an_encrypted_journal(clock):
    key = "k" * 32
    d = project()
    with Journal(d / "j.db", key=key) as j:
        j.create_run("run_x", "order", {}, "src", None, [])
        j.add_event("run_x", "payment_received", {"amount": 1, "ref": "secret-ref"})
    raw = (d / "j.db").read_bytes()
    assert b"secret-ref" not in raw
    with Journal(d / "j.db", key=key) as j:
        ok, value = j.take_event("run_x", "payment_received", "1")
        assert ok and value == {"amount": 1, "ref": "secret-ref"}


# ---------------------------------------------------------------- the command line
def call_main(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(list(argv))
    return code, out.getvalue(), err.getvalue()


def run_id_in(text: str) -> str:
    return next(w for w in text.split() if w.startswith("run_"))


def test_gmd_answer_signal_and_cancel():
    d = project()
    mock, journal = d / "mock.json", d / "j.db"
    mock.write_text(json.dumps(SCRIPT), encoding="utf-8")
    common = ["--mock", str(mock), "--journal", str(journal), "--quiet"]
    _, _, err = call_main("run", str(d / "main.gmd"), "order", "x", *common)
    assert "--answer" in err
    run_id = run_id_in(err)
    with pytest.raises(SystemExit):
        call_main("resume", run_id, "--answer", "500", *common)
    _, _, err = call_main("resume", run_id, "--answer", "4", *common)
    assert "signal" in err and "payment_received" in err
    with pytest.raises(SystemExit, match="event not sent"):
        call_main("signal", run_id, "payment_received", '{"amount": 1}', *common)
    code, out, _ = call_main("signal", run_id, "payment_received", '{"amount": 1, "ref": "CLI"}', *common)
    assert code == 0 and out.strip() == "CLI x4"

    _, _, err = call_main("run", str(d / "main.gmd"), "name", "x", *common)
    run_id = run_id_in(err)
    code, out, _ = call_main("resume", run_id, "--answer", "Ada Lovelace", *common)     # Text: as typed
    assert code == 0 and out.strip() == "Ada Lovelace"

    _, _, err = call_main("run", str(d / "main.gmd"), "nap", "x", *common)
    run_id = run_id_in(err)
    code, out, _ = call_main("cancel", run_id, "--journal", str(journal))
    assert code == 0 and "cancelled" in out
    code, _, _ = call_main("resume", run_id, *common)
    assert code == EXIT_CANCELLED
    with pytest.raises(SystemExit, match="already ended"):
        call_main("cancel", run_id, "--journal", str(journal))


# ---------------------------------------------------------------- gmd serve
class Served:
    def __init__(self, provider_factory=None):
        self.root = project()
        self.journal = Journal(self.root / "j.db")
        self.svc = Service(self.root, self.journal, None,
                           provider_factory=provider_factory or (lambda: MockProvider(copy.deepcopy(SCRIPT))),
                           parse_fn=parse, log=lambda m: None)

    def start(self, flow, *args):
        run_id = self.svc.start(flow, list(args), file="main.gmd")["run_id"]
        assert self.svc.wait_idle(20)
        return run_id

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.svc.shutdown(grace=5)
        self.journal.close()


def raises_service(status, code, fn):
    with pytest.raises(ServiceError) as e:
        fn()
    assert (e.value.status, e.value.code) == (status, code), e.value.message


def test_the_service_answers_sends_events_and_cancels(clock):
    with Served() as s:
        run_id = s.start("order", "x")
        a = s.svc.summary(run_id)["awaiting"]
        assert a["kind"] == "input" and a["schema"]
        raises_service(400, "invalid_answer", lambda: s.svc.answer(run_id, 0, "admin"))
        raises_service(400, "bad_event", lambda: s.svc.send_event(run_id, "nope", {}))
        kept = s.svc.send_event(run_id, "payment_received", {"amount": 9, "ref": "S"})
        assert kept["delivered"] is False and kept["status"] == "suspended"
        s.svc.answer(run_id, 7, "admin")
        assert s.svc.wait_idle(20)
        assert s.svc.summary(run_id)["result"] == "S x7"
        raises_service(409, "run_ended", lambda: s.svc.send_event(run_id, "payment_received", {}))
        raises_service(409, "run_ended", lambda: s.svc.cancel(run_id))

        nap = s.start("nap", "z")
        assert s.svc.summary(nap)["awaiting"]["kind"] == "time"
        raises_service(409, "not_awaiting_answer", lambda: s.svc.answer(nap, "x", "admin"))
        assert s.svc.wake_due(clock[0]) == []
        clock[0] += 3601
        assert s.svc.wake_due(clock[0]) == [nap]
        assert s.svc.wait_idle(20)
        assert s.svc.summary(nap)["result"] == "z"


def test_a_running_run_stops_at_its_next_step_when_cancelled():
    gate, calls = threading.Event(), []

    class Blocking(MockProvider):
        def complete(self, **kw):
            calls.append(1)
            gate.wait(20)
            return super().complete(**kw)

    with Served(provider_factory=lambda: Blocking(copy.deepcopy(SCRIPT))) as s:
        run_id = s.svc.start("slow", ["x"], file="main.gmd")["run_id"]
        poll(lambda: calls)                                             # inside the first model call
        assert s.svc.cancel(run_id)["status"] == "cancelled"
        gate.set()
        assert s.svc.wait_idle(20)
        assert s.svc.summary(run_id)["status"] == "cancelled"
        assert len(calls) == 1                                          # the second call never started


# ---------------------------------------------------------------- HTTP
def test_http_answer_events_and_cancel(clock):
    with Served() as s:
        http = Http(type("Fx", (), {"service": s.svc}), Auth(ADMIN, APPROVER))
        try:
            run_id = s.start("order", "x")
            st, body, _ = http.request("GET", f"/runs/{run_id}", token=APPROVER)
            assert st == 200 and body["awaiting"]["kind"] == "input", body
            st, body, _ = http.request("POST", f"/runs/{run_id}/answer", {}, token=APPROVER)
            assert st == 400 and body["error"]["code"] == "bad_request"
            st, body, _ = http.request("POST", f"/runs/{run_id}/answer", {"value": 0}, token=APPROVER)
            assert st == 400 and body["error"]["code"] == "invalid_answer"
            st, body, _ = http.request("POST", f"/runs/{run_id}/answer", {"value": 2}, token=APPROVER)
            assert st == 202 and "result" not in body, body                  # the approver's limited view
            assert s.svc.wait_idle(20)
            assert s.svc.summary(run_id)["awaiting"]["kind"] == "event"
            st, _, _ = http.request("GET", f"/runs/{run_id}", token=APPROVER)
            assert st == 404                                                  # not a person's decision
            st, _, _ = http.request("POST", f"/runs/{run_id}/events/payment_received",
                                    {"value": {"amount": 1, "ref": "H"}}, token=APPROVER)
            assert st == 403                                                  # events are the admin's
            st, body, _ = http.request("POST", f"/runs/{run_id}/events/payment_received",
                                       {"value": {"amount": 1, "ref": "H"}}, token=ADMIN)
            assert st == 202 and body["delivered"] is True
            assert s.svc.wait_idle(20)
            assert s.svc.summary(run_id)["result"] == "H x2"

            nap = s.start("nap", "z")
            st, _, _ = http.request("POST", f"/runs/{nap}/cancel", token=APPROVER)
            assert st == 403
            st, body, _ = http.request("POST", f"/runs/{nap}/cancel", token=ADMIN)
            assert st == 200 and body["status"] == "cancelled"
            st, body, _ = http.request("POST", f"/runs/{nap}/cancel", token=ADMIN)
            assert st == 409 and body["error"]["code"] == "run_ended"
        finally:
            http.close()
