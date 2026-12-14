"""`run.id()`: a flow hands its run's id to a tool, so an outside system (a payment provider, a CI job) can send
an event back to that run through an event hook."""
import json
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "cli"))

pytest.importorskip("lark")

from ganymede_flow.checker import Checker, check  # noqa: E402
from ganymede_flow.journal import Journal  # noqa: E402
from ganymede_flow.parser import parse  # noqa: E402
from ganymede_flow.project import HookConfig, ServeConfig  # noqa: E402
from ganymede_flow.providers import MockProvider  # noqa: E402
from ganymede_flow.testing import run_test  # noqa: E402
from ganymede_flow_cli.serve import Service  # noqa: E402

SECRET = "run-id-hook-secret-for-tests"
TOOL_MODULE = "run_id_checkout_tool"          # unique: tools are imported into this process (inprocess host)

SRC = f"""
type Paid = {{ amount: Int, ref: Text }}
event paid: Paid "The payment provider confirmed the checkout."

tool checkout_link(item: Text, run: Text) -> Text "A payment link that carries the run's id."
  needs [] idempotent = python "{TOOL_MODULE}:checkout_link"

flow inner_id() -> Text {{
  return run.id()
}}

flow buy(item: Text) -> Text {{
  let url = checkout_link(item, run.id())
  let same = inner_id() == run.id()
  match await event.wait("paid", 24h) {{
    received(p) => return url + " " + p.ref + " " + run.id() + " " + text.of(same)
    timed_out   => fail "not paid"
  }}
}}
"""

TOOL = '''
SEEN = []
def checkout_link(item, run):
    SEEN.append(run)
    return "https://pay.example/c/" + item + "?client_reference_id=" + run
'''


def codes(src: str) -> list:
    return sorted(x.code for x in check(parse(src)) if x.is_error)


def test_run_id_is_text_and_takes_no_arguments():
    assert codes('flow f() -> Text { return run.id() }') == []
    assert codes('flow f() -> Text { return run.id("x") }') == ["E014"]
    assert "E012" in codes('flow f() -> Int { return run.id() }')
    # `run` stays free as a name: `run.id()` is the built-in, `run.id` a field of a parameter called `run`
    assert codes('flow run() -> Text { return run.id() }') == []
    assert codes('type Run = { id: Text }\nflow f(run: Run) -> Text { return run.id + run.id() }') == []


def test_in_a_test_run_id_is_run_test():
    chk = Checker(parse('flow f() -> Text { return "ref-" + run.id() }\n'
                        'test "it is fixed" { expect f() == "ref-run_test" }\n'))
    assert [d for d in chk.run() if d.is_error] == []
    result = run_test(chk, chk.tests["it is fixed"])
    assert result.passed, result.message


@pytest.fixture
def svc(monkeypatch, tmp_path):
    monkeypatch.setenv("PAY_SECRET", SECRET)
    monkeypatch.syspath_prepend(str(tmp_path))
    (tmp_path / "main.gmd").write_text(SRC, encoding="utf-8")
    (tmp_path / f"{TOOL_MODULE}.py").write_text(TOOL, encoding="utf-8")
    cfg = ServeConfig(hooks=[HookConfig("pay", "buy", "PAY_SECRET", event="paid",
                                        run_field="data.object.client_reference_id", value_field="data.object")])
    journal = Journal(tmp_path / "j.db")
    s = Service(tmp_path, journal, None, config=cfg, provider_factory=lambda: MockProvider({}), parse_fn=parse,
                log=lambda m: None)
    yield s
    s.shutdown(grace=5)
    journal.close()
    sys.modules.pop(TOOL_MODULE, None)


def test_a_tool_gets_the_run_id_and_the_provider_s_webhook_finds_the_run_with_it(svc):
    run_id = svc.start("buy", ["book"])["run_id"]
    assert svc.wait_idle(20)
    assert svc.summary(run_id)["status"] == "suspended"
    seen = sys.modules[TOOL_MODULE].SEEN
    assert seen == [run_id]                                   # what the tool handed to the provider

    # the provider echoes the reference back, as Stripe does with `client_reference_id`
    body = json.dumps({"type": "checkout.session.completed",
                       "data": {"object": {"client_reference_id": seen[0], "amount": 4900, "ref": "cs_1"}}}).encode()
    ts = int(time.time())
    out = svc.trigger_hook("pay", body, {"x-ganymede-timestamp": str(ts),
                                         "x-ganymede-signature": Service.sign(SECRET, body, ts)})
    assert out["run_id"] == run_id and out["delivered"] is True
    assert svc.wait_idle(20)
    summary = svc.summary(run_id)
    assert summary["status"] == "done", summary
    # the same id after the run resumed, and in a sub-flow; the tool was not called again on resume
    assert summary["result"] == f"https://pay.example/c/book?client_reference_id={run_id} cs_1 {run_id} true"
    assert seen == [run_id]
