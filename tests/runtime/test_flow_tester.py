"""Testing flows from Python: `Project.tester()` and `FlowTester`, with mocks given as Python functions or
values, `real` tools, and the arguments of every call."""
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import ganymede_flow  # noqa: E402
from ganymede_flow import FlowFailed, FlowTester, GanymedeUsageError, MockError, ToolFailure  # noqa: E402

SRC = """
type Ticket = { category: billing | bug, urgency: routine | urgent, summary: Text max 20 }
event paid: Int

agent classify(m: Text) -> Ticket { "Classify: {m}" }
agent draft_reply(t: Ticket, m: Text) -> Text { "Reply to {m}" }
tool double(n: Int) -> Int needs [] = python "doubler:double"

flow triage(m: Text) -> Text {
  let t = classify(m)
  if t.urgency == urgent { await human.approve(t) }
  return draft_reply(t, m)
}

flow edit(m: Text) -> Text {
  let d = draft_reply(classify(m), m)
  match human.review(d) {
    approved => return d
    edited(e) => return e
    rejected(why) => return "no: " + why
  }
}

flow order(m: Text) -> Text {
  let n: Int in 1..5 = await human.ask("How many?")
  match await event.wait("paid", 1h) {
    received(x) => return text.of(double(n) + x)
    timed_out => fail "late"
  }
}

flow both(a: Text, b: Text) -> Text {
  return triage(a) + triage(b)
}

flow three(a: Text) -> Text {
  return triage(a) + triage(a) + triage(a)
}
"""
URGENT = {"category": "billing", "urgency": "urgent", "summary": "Charged twice"}
ROUTINE = {"category": "bug", "urgency": "routine", "summary": "Crash"}


@pytest.fixture
def app():
    d = Path(tempfile.mkdtemp())
    (d / "ganymede.toml").write_text('[project]\nname = "t"\n', encoding="utf-8")
    (d / "main.gmd").write_text(SRC, encoding="utf-8")
    (d / "doubler.py").write_text("def double(n):\n    return n * 2\n", encoding="utf-8")
    with ganymede_flow.load(d) as project:
        yield project


def test_mocks_are_python_functions_and_values(app):
    t = app.tester({"classify": lambda m: URGENT if "twice" in m else ROUTINE,
                    "draft_reply": lambda t, m: f"Sorry: {t['summary']}",
                    "human.approve": True})
    assert isinstance(t, FlowTester)
    assert t.run("triage", "I was charged twice") == "Sorry: Charged twice"
    assert t.calls("classify") == [{"m": "I was charged twice"}]
    assert t.calls("human.approve") == [{"value": URGENT}]                # plain Python data
    assert t.calls("draft_reply")[0]["t"]["urgency"] == "urgent"
    assert t.calls("triage") == [{"m": "I was charged twice"}]
    assert t.run("triage", m="It crashes") == "Sorry: Crash"              # calls start over for each run
    assert t.calls("human.approve") == [] and len(t.calls("classify")) == 1


def test_several_answers_are_taken_in_turn(app):
    t = app.tester().mock("classify", URGENT, ROUTINE).mock("draft_reply", "A", "B").mock("human.approve", True)
    assert t.run("both", "x", "y") == "AB"
    assert len(t.calls("human.approve")) == 1
    assert t.run("both", "x", "y") == "AB"                                 # each run starts from the first
    t = app.tester({"classify": ROUTINE}).mock("draft_reply", "A")
    assert t.run("both", "x", "y") == "AA"                                 # one answer: every call
    t = app.tester({"classify": ROUTINE}).mock("draft_reply", "A", "B")
    with pytest.raises(MockError, match="called 3 times, but its mock has 2 answers"):
        t.run("three", "x")
    with pytest.raises(TypeError):
        t.mock("classify")


def test_people_and_events(app):
    base = {"classify": ROUTINE, "draft_reply": "Hello there"}
    t = app.tester(base)
    assert t.mock("human.review", True).run("edit", "x") == "Hello there"
    assert t.mock("human.review", False).run("edit", "x") == "no: "
    assert t.mock("human.review", {"variant": "rejected", "value": "too long"}).run("edit", "x") == "no: too long"
    assert t.mock("human.review", {"variant": "edited", "value": "Better"}).run("edit", "x") == "Better"
    assert t.mock("human.review", lambda d: {"variant": "edited", "value": d.upper()}).run("edit", "x") == \
        "HELLO THERE"
    t = app.tester({"human.ask": lambda q: 3, "event.wait": {"variant": "received", "value": 4}}).real("double")
    assert t.run("order", "x") == "10"
    assert t.calls("human.ask") == [{"question": "How many?"}] and t.calls("event.wait") == [{"event": "paid"}]
    assert t.calls("double") == [{"n": 3}]                                  # a real tool's calls are kept too
    with pytest.raises(FlowFailed, match="late") as e:
        t.mock("event.wait", "timed_out").run("order", "x")
    assert e.value.kind == "flow_failed"


def test_a_rejection_fails_the_flow(app):
    t = app.tester({"classify": URGENT, "draft_reply": "x", "human.approve": "rejected"})
    t.mock("human.approve", {"variant": "rejected", "value": "not now"})
    with pytest.raises(FlowFailed) as e:
        t.run("triage", "x")
    assert e.value.kind == "declined" and "not now" in e.value.message
    assert t.calls("draft_reply") == []


def test_mistakes_are_reported(app):
    with pytest.raises(MockError, match=r"`draft_reply` was called, but it is not mocked"):
        app.tester({"classify": ROUTINE}).run("triage", "x")
    with pytest.raises(MockError, match=r"tester.real\('double'\)"):
        app.tester({"human.ask": 1, "event.wait": {"variant": "received", "value": 1}}).run("order", "x")
    with pytest.raises(MockError, match="does not fit"):                    # summary is Text max 20
        app.tester({"classify": {**ROUTINE, "summary": "x" * 21}, "draft_reply": "y"}).run("triage", "x")
    with pytest.raises(MockError, match="flows run as they are"):
        app.tester({"triage": "x"}).run("both", "a", "b")
    with pytest.raises(MockError, match="no agent or tool"):
        app.tester({"clasify": ROUTINE}).run("triage", "x")
    with pytest.raises(MockError, match="not a tool"):
        app.tester().real("classify").run("triage", "x")
    with pytest.raises(GanymedeUsageError):
        app.tester().run("triage", 3)
    with pytest.raises(GanymedeUsageError, match="no flow named"):
        app.tester().run("nope")


def test_nothing_is_journaled(app):
    app.tester({"classify": ROUTINE, "draft_reply": "x"}).run("triage", "x")
    assert app.runs() == []


def test_a_tool_mock_can_fail_with_tool_failure():
    d = Path(tempfile.mkdtemp())
    (d / "ganymede.toml").write_text('[project]\nname = "t"\n', encoding="utf-8")
    (d / "main.gmd").write_text("""
tool fetch(url: Text) -> Text needs [] = python "x:fetch"
agent sum(t: Text) -> Text { "Sum up {t}" }

flow get(url: Text) -> Text {
  match try fetch(url) {
    ok(v) => return v
    failed(err) => { if err.kind == tool_error { return "retry: " + fetch(url) } else { return "other" } }
  }
}

flow raw(url: Text) -> Text {
  return fetch(url)
}

flow summed(t: Text) -> Text {
  return sum(t)
}
""", encoding="utf-8")
    with ganymede_flow.load(d) as app:
        t = app.tester().mock("fetch", ToolFailure("429 rate limited"), "200 OK")    # fails, then succeeds
        assert t.run("get", "u") == "retry: 200 OK"
        assert len(t.calls("fetch")) == 2

        def flaky(url):
            raise ToolFailure("timed out: " + url)
        with pytest.raises(FlowFailed) as e:
            app.tester({"fetch": flaky}).run("raw", "u")
        assert e.value.kind == "tool_error" and "timed out: u" in e.value.message

        with pytest.raises(MockError, match="only a tool's mock"):
            app.tester({"sum": ToolFailure("x")}).run("summed", "a")
        with pytest.raises(MockError, match="only a tool's mock"):
            app.tester({"sum": lambda t: (_ for _ in ()).throw(ToolFailure("x"))}).run("summed", "a")
