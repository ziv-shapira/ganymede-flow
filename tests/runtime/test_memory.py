"""`memory N` on agents: every call of the agent in a run sees its last N questions and answers."""
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import ganymede_flow  # noqa: E402
from ganymede_flow.checker import Checker, check  # noqa: E402
from ganymede_flow.estimate import EstimateConfig, Estimator  # noqa: E402
from ganymede_flow.parser import GanymedeSyntaxError, parse  # noqa: E402
from ganymede_flow.providers import MockProvider  # noqa: E402

TUTOR = """
type Mark = { score: Int, note: Text }
agent tutor(q: Text) -> Text
  memory 2
  { "Answer: {q}" }
agent grade(q: Text) -> Mark memory 1 { "Grade: {q}" }
agent plain(q: Text) -> Text { "Plain: {q}" }
"""


def codes(src: str) -> list:
    return sorted(d.code for d in check(parse(src)))


def project(source: str) -> str:
    d = tempfile.mkdtemp()
    (Path(d) / "ganymede.toml").write_text('[project]\nname = "t"\n', encoding="utf-8")
    (Path(d) / "main.gmd").write_text(source, encoding="utf-8")
    return d


def load(root: str, script: dict, **kw):
    """A project whose runs all share one scripted provider, so a test can see what every call sent."""
    app = ganymede_flow.load(root, provider=MockProvider(script), **kw)
    app.mock_provider = app._provider
    return app


def conversations(app, label: str) -> list:
    """What each call of agent `label` sent the model, as (role, text) pairs."""
    calls = app.mock_provider.calls
    return [[(m["role"], m["content"]) for m in c["messages"]] for c in calls if c["label"] == label]


# ---------------------------------------------------------------- syntax and checking
def test_memory_is_a_keyword_and_an_agent_clause():
    assert codes(TUTOR) == []
    with pytest.raises(GanymedeSyntaxError):
        parse("flow f(x: Text) -> Text {\n  let memory = x\n  return x\n}")


def test_memory_must_be_at_least_1():
    assert codes('agent a(q: Text) -> Text memory 0 { "{q}" }') == ["E085"]


def test_a_memory_agent_cannot_run_in_parallel():
    par = TUTOR + 'flow f(a: Text) -> Text {\n  par {\n    let x = tutor(a)\n    let y = plain(a)\n  }\n  return x\n}'
    assert codes(par) == ["E084"]
    each = TUTOR + "flow f(ts: [Text]) -> [Text] {\n  return par for t in ts max 5 { tutor(t) }\n}"
    assert codes(each) == ["E084"]
    via = TUTOR + ("flow ask(a: Text) -> Text {\n  return tutor(a)\n}\n"
                   "flow f(ts: [Text]) -> [Text] {\n  return par for t in ts max 5 { ask(t) }\n}")
    assert codes(via) == ["E084"]                                   # through a called flow
    fine = TUTOR + "flow f(ts: [Text]) -> [Text] {\n  return par for t in ts max 5 { plain(t) }\n}"
    assert codes(fine) == []


# ---------------------------------------------------------------- running
RUN = TUTOR + """
flow ask(q: Text) -> Text {
  return tutor(q)
}
flow lesson(a: Text) -> Text {
  let one = tutor("first")
  let two = ask("second")
  let three = tutor("third")
  let p = plain("x")
  let q = plain("y")
  return three
}
"""


def test_each_call_sees_the_last_n_questions_and_answers():
    with load(project(RUN), {"tutor": ["A1", "A2", "A3"], "plain": ["P"]},
                            journal=":memory:") as app:
        assert app.run("lesson", "go").value() == "A3"
        calls = conversations(app, "tutor")
        assert calls[0] == [("user", "Answer: first")]
        assert calls[1] == [("user", "Answer: first"), ("assistant", "A1"), ("user", "Answer: second")]  # a sub-flow shares it
        assert calls[2] == [("user", "Answer: first"), ("assistant", "A1"), ("user", "Answer: second"),
                            ("assistant", "A2"), ("user", "Answer: third")]
        assert conversations(app, "plain")[1] == [("user", "Plain: y")]              # no memory: fresh each time


def test_only_the_last_n_are_kept():
    src = TUTOR.replace("memory 2", "memory 1") + RUN[len(TUTOR):]
    with load(project(src), {"tutor": ["A1", "A2", "A3"], "plain": ["P"]},
                            journal=":memory:") as app:
        app.run("lesson", "go")
        assert conversations(app, "tutor")[2] == [("user", "Answer: second"), ("assistant", "A2"),
                                                  ("user", "Answer: third")]


def test_a_structured_answer_is_remembered_as_json():
    src = TUTOR + 'flow f(a: Text) -> Int {\n  let x = grade("one")\n  let y = grade("two")\n  return y.score\n}'
    with load(project(src), {"grade": [{"score": 3, "note": "ok"}, {"score": 5, "note": "good"}]},
                            journal=":memory:") as app:
        assert app.run("f", "go").value() == 5
        remembered = conversations(app, "grade")[1][1]
        assert remembered[0] == "assistant" and '"score": 3' in remembered[1] and '"note": "ok"' in remembered[1]


def test_memory_is_per_run():
    with load(project(RUN), {"tutor": ["A"], "plain": ["P"]}, journal=":memory:") as app:
        app.run("lesson", "go")
        app.run("lesson", "go")
        assert conversations(app, "tutor")[3] == [("user", "Answer: first")]     # the second run starts fresh


def test_a_resumed_run_rebuilds_memory_from_the_journal():
    src = TUTOR + """
flow f(a: Text) -> Text {
  let one = tutor("first")
  await human.approve(one)
  return tutor("second")
}
"""
    with load(project(src), {"tutor": ["A1", "A2"]}, journal=":memory:") as app:
        r = app.run("f", "go")
        assert r.suspended
        done = app.resume(r.run_id, approve=True)
        assert done.done and done.replayed >= 1
        last = conversations(app, "tutor")[-1]
        assert last == [("user", "Answer: first"), ("assistant", "A1"), ("user", "Answer: second")]


def test_a_failed_call_is_not_remembered():
    src = TUTOR + """
flow f(a: Text) -> Text {
  let one = try grade("first")
  return tutor("second")
}
agent never(q: Text) -> Text { "{q}" }
"""
    src = src.replace("memory 1", "memory 2")
    with load(project(src), {"grade": ["not json"], "tutor": ["T"]}, journal=":memory:") as app:
        assert app.run("f", "go").value() == "T"
        grade_calls = conversations(app, "grade")
        assert all(m[0] == ("user", "Grade: first") for m in grade_calls)        # retries never saw a past answer


# ---------------------------------------------------------------- estimates
def test_the_estimate_counts_the_remembered_input():
    chk = Checker(parse(TUTOR))
    chk.run()
    cfg = EstimateConfig()
    est = Estimator(chk, cfg)
    with_memory, without = est.agent(chk.callables["tutor"]), est.agent(chk.callables["plain"])
    assert with_memory.tin - without.tin == with_memory.calls * 2 * (cfg.input_tokens + cfg.max_tokens)
