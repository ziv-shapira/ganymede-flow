"""Webhooks that send an event to a run: `[[serve.hooks]]` with `event`, `run_field` and `value_field`."""
import json
import os
import sys
import tempfile
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "cli"))

from ganymede_flow.journal import Journal  # noqa: E402
from ganymede_flow.parser import parse  # noqa: E402
from ganymede_flow.project import HookConfig, ManifestError, ServeConfig, load_manifest  # noqa: E402
from ganymede_flow.providers import MockProvider  # noqa: E402
from ganymede_flow_cli.serve import Service, ServiceError  # noqa: E402

SRC = """
type Payment = { amount: Int, ref: Text }
event paid: Payment "The payment provider confirmed a payment."

flow checkout(item: Text) -> Text {
  match await event.wait("paid", 48h) {
    received(p) => return item + ": " + p.ref
    timed_out   => fail "no payment"
  }
}

flow other(item: Text) -> Text {
  match await event.wait("paid", 48h) {
    received(p) => return p.ref
    timed_out   => fail "no payment"
  }
}
"""
SECRET = "event-hook-secret-for-tests"


def signed(body: bytes) -> dict:
    ts = int(time.time())
    return {"x-ganymede-timestamp": str(ts), "x-ganymede-signature": Service.sign(SECRET, body, ts)}


def as_body(value) -> bytes:
    return json.dumps(value).encode("utf-8")


@pytest.fixture
def svc(monkeypatch, tmp_path):
    monkeypatch.setenv("PAY_SECRET", SECRET)
    (tmp_path / "main.gmd").write_text(SRC, encoding="utf-8")

    def make(**hook):
        hook = {"flow": None, "run_field": "metadata.run_id", **hook}
        cfg = ServeConfig(hooks=[HookConfig("pay", hook.pop("flow"), "PAY_SECRET", event="paid", **hook)])
        s = Service(tmp_path, journal, None, config=cfg, provider_factory=lambda: MockProvider({}), parse_fn=parse,
                    log=lambda m: None)
        made.append(s)
        return s

    journal, made = Journal(tmp_path / "j.db"), []
    yield make
    for s in made:
        s.shutdown(grace=5)
    journal.close()


def waiting(s, flow="checkout") -> str:
    run_id = s.start(flow, ["book"])["run_id"]
    assert s.wait_idle(20)
    assert s.summary(run_id)["status"] == "suspended"
    return run_id


def test_a_delivery_sends_its_event_to_the_run_it_names(svc):
    s = svc(value_field="data")
    run_id = waiting(s)
    body = as_body({"metadata": {"run_id": run_id}, "data": {"amount": 5, "ref": "R-1"}})
    out = s.trigger_hook("pay", body, signed(body))
    assert out["run_id"] == run_id and out["delivered"] is True
    assert s.wait_idle(20)
    assert s.summary(run_id)["result"] == "book: R-1"
    assert s.validate() == []


def test_without_value_field_the_whole_body_is_the_value(svc):
    s = svc(run_field="ref")
    run_id = waiting(s)
    body = as_body({"amount": 5, "ref": run_id})
    assert s.trigger_hook("pay", body, signed(body))["delivered"]
    assert s.wait_idle(20)
    assert s.summary(run_id)["result"] == f"book: {run_id}"


def test_a_resent_delivery_is_sent_once(svc):
    s = svc(value_field="data")
    run_id = waiting(s)
    body = as_body({"metadata": {"run_id": run_id}, "data": {"amount": 5, "ref": "R-1"}})
    headers = signed(body)
    assert s.trigger_hook("pay", body, headers)["delivered"]
    again = s.trigger_hook("pay", body, headers)
    assert again["run_id"] == run_id and again["duplicate"] and not again["delivered"]
    assert s.wait_idle(20)
    assert len(s.journal.events(run_id)) == 1


def test_bad_deliveries_send_nothing(svc):
    s = svc(value_field="data")
    run_id = waiting(s)

    def code(value, raw=None):
        body = raw if raw is not None else as_body(value)
        with pytest.raises(ServiceError) as e:
            s.trigger_hook("pay", body, signed(body))
        return e.value.status, e.value.code

    assert code(None, b"not json") == (400, "bad_body")
    assert code({"data": {"amount": 5, "ref": "R"}}) == (400, "bad_body")                       # no run id
    assert code({"metadata": {"run_id": 7}, "data": {}}) == (400, "bad_body")                    # not a string
    assert code({"metadata": {"run_id": run_id}}) == (400, "bad_body")                           # no value
    assert code({"metadata": {"run_id": "nope"}, "data": {"amount": 5, "ref": "R"}}) == (404, "unknown_run")
    assert code({"metadata": {"run_id": run_id}, "data": {"amount": "five"}}) == (400, "bad_event")
    assert s.journal.events(run_id) == []
    s.cancel(run_id)
    assert code({"metadata": {"run_id": run_id}, "data": {"amount": 5, "ref": "R"}}) == (409, "run_ended")
    with pytest.raises(ServiceError) as e:                        # still signed first
        s.trigger_hook("pay", b"{}", {"x-ganymede-timestamp": str(int(time.time())), "x-ganymede-signature": "x"})
    assert e.value.code == "bad_signature"


def test_a_hook_naming_a_flow_only_reaches_its_runs(svc):
    s = svc(flow="checkout", value_field="data")
    mine, theirs = waiting(s), waiting(s, "other")
    for run_id, ok in ((theirs, False), (mine, True)):
        body = as_body({"metadata": {"run_id": run_id}, "data": {"amount": 1, "ref": "R"}})
        if ok:
            assert s.trigger_hook("pay", body, signed(body))["delivered"]
        else:
            with pytest.raises(ServiceError) as e:
                s.trigger_hook("pay", body, signed(body))
            assert e.value.code == "unknown_run"
    assert s.wait_idle(20)
    assert s.journal.events(theirs) == []


def test_validate_checks_the_event_is_declared(svc):
    assert svc(flow="checkout").validate() == []
    s = svc()
    s.cfg.hooks[0].event = "refunded"
    assert s.validate() == ["hook `pay`: no served file declares event `refunded`"]
    s = svc(flow="checkout")
    s.cfg.hooks[0].event = "refunded"
    assert s.validate() == ["hook `pay`: flow `checkout`'s file does not declare event `refunded`"]
    s = svc(flow="ghost")
    assert "no served flow named `ghost`" in s.validate()[0]


# ---------------------------------------------------------------- ganymede.toml
def manifest(text: str):
    d = Path(tempfile.mkdtemp())
    (d / "ganymede.toml").write_text(text, encoding="utf-8")
    return load_manifest(d / "ganymede.toml")


def test_event_hooks_in_the_manifest():
    h = manifest('[[serve.hooks]]\nname = "pay"\nevent = "paid"\nrun_field = "metadata.run_id"\n'
                 'value_field = "data.0"\nsecret_env = "S"\n').serve.hooks[0]
    assert (h.event, h.flow, h.run_field, h.value_field) == ("paid", None, "metadata.run_id", "data.0")
    base = '[[serve.hooks]]\nname = "pay"\nsecret_env = "S"\n'
    for bad, why in (("", "needs `flow`"),
                     ('event = "paid"\n', "run_field"),
                     ('event = "paid"\nrun_field = ""\n', "dotted path"),
                     ('event = "paid"\nrun_field = "a..b"\n', "dotted path"),
                     ('event = "paid"\nrun_field = "a"\nvalue_field = 3\n', "dotted path"),
                     ('flow = "f"\nrun_field = "a"\n', "only goes with `event`"),
                     ('flow = "f"\nfields = "a"\n', "unknown key"),
                     ('event = "no good"\nrun_field = "a"\n', "event name")):
        with pytest.raises(ManifestError, match=why):
            manifest(base + bad)
