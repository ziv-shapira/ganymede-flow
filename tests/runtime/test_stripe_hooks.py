"""`signature = "stripe"`: a hook takes Stripe's webhooks as Stripe signs them (`Stripe-Signature: t=...,v1=...`),
so a checkout's callback can wake the run that made it with no relay in between."""
import hashlib
import hmac
import json
import sys
import tempfile
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "cli"))

pytest.importorskip("lark")

from ganymede_flow.journal import Journal  # noqa: E402
from ganymede_flow.parser import parse  # noqa: E402
from ganymede_flow.project import HookConfig, ManifestError, ServeConfig, load_manifest  # noqa: E402
from ganymede_flow.providers import MockProvider  # noqa: E402
from ganymede_flow_cli.serve import Service, ServiceError  # noqa: E402

SECRET = "whsec_test_secret_for_stripe_hooks"          # Stripe's signing secrets are used as they are, prefix and all

SRC = """
type Session = { client_reference_id: Text, amount_total: Int }
event paid: Session "Stripe says the checkout was paid."

flow buy(item: Text) -> Text {
  match await event.wait("paid", 24h) {
    received(s) => return item + " " + text.of(s.amount_total)
    timed_out   => fail "not paid"
  }
}

flow record(body: Text) -> Text {
  return text.of(text.len(body))
}
"""


def stripe_header(body: bytes, *, secret: str = SECRET, ts=None, extra_v1=()) -> dict:
    """What Stripe sends: `t=<unix seconds>,v1=<hex HMAC-SHA256 of "<t>.<body>">`."""
    ts = int(time.time()) if ts is None else ts
    sig = hmac.new(secret.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
    return {"stripe-signature": ",".join([f"t={ts}", *(f"v1={v}" for v in extra_v1), f"v1={sig}", "v0=ignored"])}


def completed(run_id: str, event_id: str = "evt_1", amount: int = 4900) -> bytes:
    return json.dumps({"id": event_id, "type": "checkout.session.completed",
                       "data": {"object": {"client_reference_id": run_id, "amount_total": amount}}}).encode()


@pytest.fixture
def svc(monkeypatch, tmp_path):
    monkeypatch.setenv("STRIPE_SECRET", SECRET)
    (tmp_path / "main.gmd").write_text(SRC, encoding="utf-8")
    cfg = ServeConfig(hooks=[
        HookConfig("stripe", "buy", "STRIPE_SECRET", signature="stripe", event="paid",
                   run_field="data.object.client_reference_id", value_field="data.object"),
        HookConfig("stripe-start", "record", "STRIPE_SECRET", signature="stripe")])
    journal = Journal(tmp_path / "j.db")
    s = Service(tmp_path, journal, None, config=cfg, provider_factory=lambda: MockProvider({}), parse_fn=parse,
                log=lambda m: None)
    yield s
    s.shutdown(grace=5)
    journal.close()


def waiting(s) -> str:
    run_id = s.start("buy", ["book"])["run_id"]
    assert s.wait_idle(20)
    assert s.summary(run_id)["status"] == "suspended"
    return run_id


def refused(s, body: bytes, headers: dict, hook: str = "stripe") -> tuple:
    with pytest.raises(ServiceError) as e:
        s.trigger_hook(hook, body, headers)
    return e.value.status, e.value.code


def test_a_stripe_delivery_wakes_the_run_it_names(svc):
    run_id = waiting(svc)
    body = completed(run_id)
    out = svc.trigger_hook("stripe", body, stripe_header(body))
    assert out["run_id"] == run_id and out["delivered"] is True
    assert svc.wait_idle(20)
    assert svc.summary(run_id)["result"] == "book 4900"
    assert svc.validate() == []


def test_a_retried_event_is_sent_once_though_stripe_signs_it_anew(svc):
    run_id = waiting(svc)
    body = completed(run_id)
    assert svc.trigger_hook("stripe", body, stripe_header(body, ts=int(time.time()) - 60))["delivered"]
    again = svc.trigger_hook("stripe", body, stripe_header(body))           # a later retry: new t, new signature
    assert again["run_id"] == run_id and again["duplicate"] and not again["delivered"]
    assert svc.wait_idle(20)
    assert len(svc.journal.events(run_id)) == 1


def test_any_v1_may_match_while_a_secret_is_rolled(svc):
    run_id = waiting(svc)
    body = completed(run_id)
    assert svc.trigger_hook("stripe", body, stripe_header(body, extra_v1=["0" * 64]))["delivered"]


def test_a_retried_event_starts_one_run(svc):
    body = json.dumps({"id": "evt_start", "type": "invoice.paid"}).encode()
    first = svc.trigger_hook("stripe-start", body, stripe_header(body, ts=int(time.time()) - 30))
    again = svc.trigger_hook("stripe-start", body, stripe_header(body))
    assert again["run_id"] == first["run_id"] and again["duplicate"]


def test_bad_deliveries_are_refused_and_send_nothing(svc):
    run_id = waiting(svc)
    body = completed(run_id)
    assert refused(svc, body, {}) == (401, "bad_signature")
    assert refused(svc, body, {"stripe-signature": "v1=abc"}) == (401, "bad_signature")              # no t
    assert refused(svc, body, {"stripe-signature": f"t={int(time.time())}"}) == (401, "bad_signature")  # no v1
    assert refused(svc, body, stripe_header(body, secret="whsec_someone_else")) == (401, "bad_signature")
    assert refused(svc, completed(run_id, amount=1), stripe_header(body)) == (401, "bad_signature")   # body changed
    assert refused(svc, body, stripe_header(body, ts=int(time.time()) - 3600)) == (401, "bad_timestamp")
    ts = int(time.time())                                    # our own scheme does not open a Stripe hook
    assert refused(svc, body, {"x-ganymede-timestamp": str(ts),
                               "x-ganymede-signature": Service.sign(SECRET, body, ts)}) == (401, "bad_signature")
    assert svc.journal.events(run_id) == []
    assert svc.summary(run_id)["status"] == "suspended"


def test_stripe_is_a_signature_the_manifest_takes():
    d = Path(tempfile.mkdtemp())
    (d / "ganymede.toml").write_text('[[serve.hooks]]\nname = "stripe"\nevent = "paid"\nsignature = "stripe"\n'
                                     'run_field = "data.object.client_reference_id"\nsecret_env = "S"\n',
                                     encoding="utf-8")
    assert load_manifest(d / "ganymede.toml").serve.hooks[0].signature == "stripe"
    (d / "ganymede.toml").write_text('[[serve.hooks]]\nname = "x"\nflow = "f"\nsignature = "paypal"\n'
                                     'secret_env = "S"\n', encoding="utf-8")
    with pytest.raises(ManifestError, match='"stripe"'):
        load_manifest(d / "ganymede.toml")
