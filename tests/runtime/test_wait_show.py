"""`event.wait("paid", 24h, url)`: a run shows a value while it waits for an event (a BUY link, a job's page), in
`awaiting.asking.show`, so whoever started it can hand it on before the event comes."""
import json
import os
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
from tests.runtime.test_project import call_main, chdir  # noqa: E402

SRC = """
type Paid = { amount_total: Int }
type Offer = { url: Text, price: Int }
event paid: Paid "Stripe says the checkout was paid."

flow link_for(item: Text) -> Text {
  return "https://pay.example/c/" + item + "?client_reference_id=" + run.id()
}

flow buy(item: Text) -> Text {
  let url = link_for(item)
  match await event.wait("paid", 24h, url) {
    received(p) => return item + " " + text.of(p.amount_total)
    timed_out   => fail "not paid"
  }
}

flow offer(item: Text) -> Text {
  match await event.wait("paid", 24h, { url: "https://pay.example/" + item, price: 4900 }) {
    received(p) => return "ok"
    timed_out   => fail "not paid"
  }
}

flow plain() -> Text {
  match await event.wait("paid", 24h) {
    received(p) => return "ok"
    timed_out   => fail "not paid"
  }
}
"""


def codes(src: str) -> list:
    return sorted(x.code for x in check(parse(src)) if x.is_error)


def test_event_wait_takes_an_optional_value_to_show():
    assert codes(SRC) == []
    head = 'type P = { a: Int }\nevent paid: P\nflow f() -> Text {\n  match await event.wait('
    tail = ') {\n    received(p) => return "ok"\n    timed_out => fail "no"\n  }\n}\n'
    assert codes(head + '"paid", 1h, "x", "y"' + tail) == ["E014"]
    assert codes(head + '"paid"' + tail) == ["E014"]
    assert "E090" in codes(head + '"paid", "x", 1h' + tail)          # the length is still the second argument
    assert "E001" in codes(head + '"paid", 1h, nothing_called_this()' + tail)   # what it shows is checked


@pytest.fixture
def svc(tmp_path):
    (tmp_path / "main.gmd").write_text(SRC, encoding="utf-8")
    journal = Journal(tmp_path / "j.db")
    s = Service(tmp_path, journal, None, config=ServeConfig(), provider_factory=lambda: MockProvider({}),
                parse_fn=parse, log=lambda m: None)
    yield s
    s.shutdown(grace=5)
    journal.close()


def suspended(s, flow, args):
    run_id = s.start(flow, args)["run_id"]
    assert s.wait_idle(20)
    summary = s.summary(run_id)
    assert summary["status"] == "suspended", summary
    return run_id, summary["awaiting"]


def test_a_waiting_run_shows_the_value_and_finishes_when_the_event_comes(svc):
    run_id, awaiting = suspended(svc, "buy", ["book"])
    assert awaiting["kind"] == "event"
    assert awaiting["asking"] == {"event": "paid",
                                  "show": f"https://pay.example/c/book?client_reference_id={run_id}"}
    svc.send_event(run_id, "paid", {"amount_total": 4900})         # resuming computes the same value again
    assert svc.wait_idle(20)
    assert svc.summary(run_id)["result"] == "book 4900"


def test_any_value_can_be_shown_and_a_wait_without_one_shows_nothing(svc):
    _, awaiting = suspended(svc, "offer", ["book"])
    assert awaiting["asking"] == {"event": "paid", "show": {"url": "https://pay.example/book", "price": 4900}}
    _, awaiting = suspended(svc, "plain", [])
    assert awaiting["asking"] == {"event": "paid"}                    # as before


def test_in_a_test_the_shown_value_changes_nothing():
    chk = Checker(parse(SRC + 'test "paid" {\n  mock event.wait(e) = received({ amount_total: 5 })\n'
                              '  expect buy("book") == "book 5"\n}\n'))
    assert [d for d in chk.run() if d.is_error] == []
    result = run_test(chk, chk.tests["paid"])
    assert result.passed, result.message


def test_gmd_run_prints_what_the_run_shows(tmp_path):
    (tmp_path / "ganymede.toml").write_text('[project]\nname = "t"\n', encoding="utf-8")
    (tmp_path / "main.gmd").write_text(SRC, encoding="utf-8")
    (tmp_path / "mock.json").write_text("{}", encoding="utf-8")         # no agents: nothing to script
    with chdir(tmp_path):
        code, out, err = call_main("run", "main.gmd", "buy", "book", "--mock", "mock.json")
    assert code == 10                                                    # suspended
    assert "showing:" in err and "https://pay.example/c/book?client_reference_id=run_" in err, err
    assert "waiting for event `paid`" in err
