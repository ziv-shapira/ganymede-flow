"""`approval` on a tool: an agent's call to it waits for a person. Approved calls run; rejected calls do not, and
the model is told; decisions are journaled under the agent's step and replayed on resume."""
import io
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "cli"))

import ganymede_flow  # noqa: E402
from ganymede_flow.checker import check  # noqa: E402
from ganymede_flow.parser import GanymedeSyntaxError, parse  # noqa: E402
from ganymede_flow.providers import MockProvider  # noqa: E402

SOURCE = """
tool refund(order: Text, amount: Int) -> Text "Refunds an order."
  needs [] approval = python "billing:refund"
tool lookup(order: Text) -> Text needs [] idempotent = python "billing:lookup"
agent support(message: Text) -> Text
  tools [lookup, refund]
  { "Help: {message}" }
flow main(message: Text) -> Text {
  return support(message)
}
flow direct(order: Text) -> Text {
  return refund(order, 1)
}
"""

TOOL_MODULE = '''
CALLS = []
def refund(order, amount):
    CALLS.append((order, amount))
    return f"refunded {amount} on {order} (call {len(CALLS)})"
def lookup(order):
    return f"order {order}: 40 EUR"
'''


def project(source: str = SOURCE) -> Path:
    d = Path(tempfile.mkdtemp())
    (d / "ganymede.toml").write_text('[project]\nname = "t"\n', encoding="utf-8")
    (d / "main.gmd").write_text(source, encoding="utf-8")
    (d / "billing.py").write_text(TOOL_MODULE, encoding="utf-8")
    return d


def call(name: str, **args) -> dict:
    return {"tool_calls": [{"name": name, "input": args}]}


def load(script: dict, root=None, **kw):
    mock = MockProvider(script)
    app = ganymede_flow.load(root or project(), provider=mock, journal=":memory:", **kw)
    return app, mock


def results(mock, label="support") -> list:
    """The tool results the model was sent, in order, on its last call."""
    last = [c for c in mock.calls if c["label"] == label][-1]
    return [b["content"] for m in last["messages"] if isinstance(m["content"], list)
            for b in m["content"] if b.get("type") == "tool_result"]


# ---------------------------------------------------------------- the language
def test_approval_parses_with_idempotent_in_either_order():
    for flags in ("approval", "idempotent approval", "approval idempotent"):
        prog = parse(f'tool t(x: Text) -> Text needs [] {flags} = python "m:f"')
        t = prog.decls[0]
        assert t.approval and t.idempotent == ("idempotent" in flags)
        assert not [d for d in check(prog) if d.is_error]
    assert not parse('tool t(x: Text) -> Text needs [] = python "m:f"').decls[0].approval
    with pytest.raises(GanymedeSyntaxError, match="written twice"):
        parse('tool t(x: Text) -> Text needs [] approval approval = python "m:f"')
    with pytest.raises(GanymedeSyntaxError):
        parse("flow approval(x: Text) -> Text { return x }")                       # a keyword now


# ---------------------------------------------------------------- deciding
def test_the_run_waits_for_the_call_and_runs_it_once_approved():
    app, mock = load({"support": [call("refund", order="A1", amount=5), "Done."]})
    with app:
        r = app.run("main", "refund me")
        assert r.suspended
        assert r.awaiting["kind"] == "approval" and r.awaiting["step"] == "0.1.0"
        assert r.awaiting["asking"] == {"agent": "support", "tool": "refund", "arguments": {"order": "A1", "amount": 5}}
        done = app.resume(r.run_id, approve=True)
        assert done.value() == "Done."
    assert results(mock) == ["refunded 5 on A1 (call 1)"]
    assert len([c for c in mock.calls if c["label"] == "support"]) == 2              # not asked again for the call


def test_a_rejected_call_does_not_run_and_the_model_is_told_why():
    app, mock = load({"support": [call("refund", order="A1", amount=500), "I could not refund that."]})
    with app:
        r = app.run("main", "refund me")
        done = app.resume(r.run_id, approve=False, reason="over the limit")
        assert done.value() == "I could not refund that."                             # the run does not fail
    [content] = results(mock)
    assert "declined" in content and "over the limit" in content and "did not run" in content


def test_other_tools_do_not_ask():
    app, mock = load({"support": [call("lookup", order="A1"), "40 EUR"]})
    with app:
        assert app.run("main", "how much?").value() == "40 EUR"


def test_each_call_is_asked_about_and_replayed_on_resume(tmp_path):
    """Each session is a new process, as `gmd resume` would be: a fresh provider on the same journal."""
    root, db = project(), tmp_path / "j.db"
    script = {"support": [call("refund", order="A1", amount=5), call("refund", order="A1", amount=5), "ok"]}

    def session():
        mock = MockProvider(script)
        return ganymede_flow.load(root, provider=mock, journal=db), mock

    app, _ = session()
    with app:
        r = app.run("main", "x")
        assert r.awaiting["step"] == "0.1.0"
    app, _ = session()
    with app:
        r = app.resume(r.run_id, approve=True)
        assert r.suspended and r.awaiting["step"] == "0.2.0"                           # the second call asks again
    app, mock = session()
    with app:
        done = app.resume(r.run_id, approve=False)
        assert done.value() == "ok"
        steps = [(s["step"], s["name"]) for s in app.journal.steps(r.run_id) if s["sub"] == 0]
        assert steps == [("0", "support"), ("0.1.0", "human.approve"), ("0.2.0", "human.approve")]
    first, second = results(mock)
    assert first.startswith("refunded 5 on A1") and "declined" in second


def test_auto_yes_approves_calls():
    app, mock = load({"support": [call("refund", order="A1", amount=5), "Done."]})
    with app:
        assert app.run("main", "x", auto_approve=True).value() == "Done."
    assert results(mock) == ["refunded 5 on A1 (call 1)"]


def test_a_flow_calling_the_tool_directly_is_not_asked():
    app, _ = load({})
    with app:
        assert app.run("direct", "B2").value() == "refunded 1 on B2 (call 1)"


def test_a_call_interrupted_after_approval_is_not_run_twice_silently(tmp_path):
    from ganymede_flow.journal import loads
    root, db = project(), tmp_path / "j.db"
    with ganymede_flow.load(root, provider=MockProvider({"support": [call("refund", order="A1", amount=5), "ok"]}),
                            journal=db) as app:
        r = app.run("main", "x")
        # Approved, and the tool started, but the process died before its result was recorded.
        p = app.journal.pending_step(r.run_id)
        app.journal.record(r.run_id, p["step"], "human", "human.approve", p["flow"], p["input_hash"],
                           loads(p["input"]), {"approved": True, "source": "test"})
        app.journal.set_status(r.run_id, "interrupted")
    with ganymede_flow.load(root, provider=MockProvider({"support": ["ok"]}), journal=db) as app:
        again = app.resume(r.run_id)
        assert again.status == "error" and "may or may not have run" in again.message
        assert app.resume(r.run_id, rerun=True).value() == "ok"                        # --rerun runs it again


def test_without_a_journal_the_call_is_asked_at_the_terminal():
    from ganymede_flow.checker import Checker
    from ganymede_flow.effects import LiveEffects
    from ganymede_flow.errors import FlowFail
    from ganymede_flow.trace import Tracer
    chk = Checker(parse(SOURCE))
    chk.run()
    agent, tool, args = chk.callables["support"], chk.callables["refund"], {"order": "A1", "amount": 5}

    def effects(answers=(), **kw):
        it = iter(answers)
        return LiveEffects(chk, None, Tracer(enabled=False), input_fn=lambda prompt="": next(it), **kw)

    assert effects(["y"], interactive=True)._approve_call(agent, tool, args, None) == (True, None)
    assert effects(["n", "no way"], interactive=True)._approve_call(agent, tool, args, None) == (False, "no way")
    assert effects(auto_yes=True)._approve_call(agent, tool, args, None) == (True, None)
    with pytest.raises(FlowFail, match="needs a person's approval") as e:
        effects(interactive=False)._approve_call(agent, tool, args, None)
    assert not e.value.catchable
