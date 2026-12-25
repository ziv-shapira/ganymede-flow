"""Scripted answers in evals (P-16 step 3): a case's `"$answers"` for people, events and tools, and `--real`. What
matters most here is what must not happen: an approval given by a script never lets a real tool run."""
import contextlib
import io
import json
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from ganymede_flow import api  # noqa: E402
from ganymede_flow_cli import cli  # noqa: E402
from ganymede_flow_cli.commands.runs_show_threads import summarize_runs  # noqa: E402

SRC = """
event paid: Int

tool find(id: Text) -> Int needs [fs.write] idempotent = python "shop:find"
tool pay(id: Text, cents: Int) -> Text needs [fs.write] = python "shop:pay"
tool refund(id: Text) -> Text needs [fs.write] approval = python "shop:refund"
tool log(line: Text) -> Unit needs [fs.write] = python "shop:log"

agent draft(id: Text) -> Text { "Draft {id}" }
agent helper(id: Text) -> Text uses [fs.write] tools [refund] { "Help {id}" }

flow desk(id: Text) -> Text grants [fs.write] {
  let cents = find(id)
  let text = draft(id)
  match try human.approve(text) {
    ok(u) => return text + " " + pay(id, cents)
    failed(e) => return "no: " + e.message
  }
}

flow drafts(id: Text) -> Text grants [fs.write] {
  let mut n = 0
  loop max 3 {
    n = n + 1
    match human.review(draft(id)) {
      approved => return "sent after " + text.of(n)
      edited(e) => return e
      rejected(why) => log(why)
    }
  }
  fail "three drafts sent back"
}

flow wait(id: Text) -> Text {
  let n: Int in 1..5 = human.ask("How many?")
  time.sleep(2h)
  match event.wait("paid", 48h) {
    received(x) => return text.of(n + x)
    timed_out => return "late"
  }
}

flow help(id: Text) -> Text grants [fs.write] { return helper(id) }

flow both(id: Text) -> Text grants [fs.write] {
  let found = par for x in ["a", "b", "c"] max 3 { find(x) }
  return text.of(list.len(found))
}

flow exact(expected: Text, result: Text) -> Float {
  if expected == result { return 1.0 }
  return 0.0
}
"""
TOOLS = """from pathlib import Path
HERE = Path(__file__).resolve().parent

def _note(what):
    with open(HERE / "effects.txt", "a", encoding="utf-8") as f:
        f.write(what + "\\n")

def find(id):
    _note("find " + id)
    return 700

def pay(id, cents):
    _note("pay")
    return "paid"

def refund(id):
    _note("refund")
    return "refunded"

def log(line):
    _note("log")
"""
MOCK = {"draft": ["Dear you"], "helper": ["done"]}
REFUND = {"helper": [{"tool_calls": [{"name": "refund", "input": {"id": "7"}}]}, "done"]}


def project() -> Path:
    d = Path(tempfile.mkdtemp())
    (d / "ganymede.toml").write_text('[project]\nname = "t"\n', encoding="utf-8")
    (d / "main.gmd").write_text(SRC, encoding="utf-8")
    (d / "shop.py").write_text(TOOLS, encoding="utf-8")
    return d


def effects(d: Path) -> list:
    f = d / "effects.txt"
    return f.read_text(encoding="utf-8").split("\n")[:-1] if f.exists() else []


def case(answers, expected="", id="7") -> dict:
    return {"id": id, "expected": expected, "$answers": answers}


@contextlib.contextmanager
def opened(mock=MOCK):
    d = project()
    with api.Project(d, mock=mock, journal=":memory:") as p:
        yield d, p


def rejected(why):
    return {"variant": "rejected", "value": why}


def test_the_tools_here_do_leave_a_trace_when_they_run():
    """The control for every `effects(d) == []` below: approved by a person, the same flow pays."""
    with opened() as (d, p):
        run = p.run("desk", "7")
        assert p.resume(run.run_id, approve=True).result == "Dear you paid"
        assert effects(d) == ["find 7", "pay"]


def test_a_scripted_approval_runs_no_real_tool():
    with opened() as (d, p):
        r = p.eval("desk", [case({"find": 700, "pay": "sent", "human.approve": "approved"}, "Dear you sent"),
                            case({"find": 700, "pay": "sent", "human.approve": rejected("too much")})],
                   score="exact")
        assert r.failures == 0 and r.cases[0].score == 1.0 and "too much" in r.cases[1].result
        assert effects(d) == []


def test_a_tool_without_an_answer_is_refused_before_anything_runs():
    with opened() as (d, p):
        good = case({"find": 700, "pay": "sent", "human.approve": "approved"})
        with pytest.raises(api.GanymedeUsageError, match="case on line 2: flow `desk` may call `find`, `pay`"):
            p.eval("desk", [good, case({"human.approve": "approved"})], score="exact")
        # The tool only an agent may call counts too.
        with pytest.raises(api.GanymedeUsageError, match="may call `refund`"):
            p.eval("help", [case({"human.approve": "approved"})], score="exact")
        assert p.runs() == [] and effects(d) == []


def test_a_call_no_entry_matches_fails_instead_of_running_the_tool():
    with opened() as (d, p):
        only = {"script": [{"when": {"id": "other"}, "answer": "sent"}]}
        r = p.eval("desk", [case({"find": 700, "pay": only, "human.approve": "approved"})], score="exact")
        assert r.failures == 1 and "no answer for this call of tool `pay`" in r.cases[0].message
        assert effects(d) == []


def test_real_runs_only_the_idempotent_tools_it_names():
    answers = {"pay": "sent", "human.approve": "approved"}
    with opened() as (d, p):
        r = p.eval("desk", [case(answers, "Dear you sent")], score="exact", real="find")
        assert r.mean == 1.0 and effects(d) == ["find 7"]
        for real, why in ((["find", "pay"], "`pay` is not `idempotent`"), (["fnd"], "did you mean `find`"),
                          (["draft"], "not a tool")):
            with pytest.raises(api.GanymedeUsageError, match=why):
                p.eval("desk", [case({"human.approve": "approved"})], score="exact", real=real)
        with pytest.raises(api.GanymedeUsageError, match="both answered and run for real"):
            p.eval("desk", [case({**answers, "find": 1})], score="exact", real=["find"])
        with pytest.raises(api.GanymedeUsageError, match="no case has"):
            p.eval("desk", [{"id": "7", "expected": ""}], score="exact", real=["find"])
        assert effects(d) == ["find 7"]


@pytest.mark.parametrize("answer, result", [("approved", "refunded"), (rejected("not yet"), "not yet")])
def test_an_agents_tool_call_is_approved_and_answered_by_the_script(answer, result):
    script = {"script": [{"when": {"value": {"tool": "refund"}}, "answer": answer}]}
    with opened(REFUND) as (d, p):
        r = p.eval("help", [case({"refund": "refunded", "human.approve": script}, "done")], score="exact")
        assert r.mean == 1.0 and effects(d) == []
        steps = p.journal.steps(r.cases[0].run_id)
        assert [s["name"] for s in steps if s["kind"] == "human"] == ["human.approve"]
        assert result in "".join(str(s.get("result")) for s in steps)


def test_a_script_is_used_in_order_and_starts_again_for_every_run():
    answers = {"log": None, "human.review": {"script": [rejected("shorter"), "approved"]}}
    with opened() as (d, p):
        r = p.eval("drafts", [case(answers, "sent after 2")], score="exact", repeat=3)
        assert [x.result for x in r.cases[0].runs] == ["sent after 2"] * 3 and r.mean == 1.0
        assert effects(d) == []


def test_questions_events_and_sleep_take_no_time():
    with opened() as (_, p):
        r = p.eval("wait", [case({"human.ask": 2, "event.wait": {"variant": "received", "value": 5}}, "7"),
                            case({"human.ask": 2, "event.wait": "timed_out"}, "late"),
                            case({"human.ask": 9, "event.wait": "timed_out"}),
                            case({"human.ask": 2, "event.wait": {"variant": "received", "value": "x"}})],
                   score="exact")
        assert [c.score for c in r.cases] == [1.0, 1.0, 0.0, 0.0], [c.message for c in r.cases]
        assert "`human.ask` does not fit" in r.cases[2].message and "`event.wait` does not fit" in r.cases[3].message


def test_parallel_calls_are_answered_by_what_they_ask():
    script = {"script": [{"when": {"id": "a"}, "answer": 1}, 2]}
    with opened() as (d, p):
        assert p.eval("both", [case({"find": script}, "3")], score="exact").mean == 1.0
        assert effects(d) == []


def test_answers_that_cannot_work_are_refused_before_anything_runs():
    ok = {"find": 700, "pay": "sent"}
    bad = [
        ({**ok, "human.approve": {"variant": "edited", "value": "x"}}, "cannot be answered with `edited`"),
        ({**ok, "human.approve": "rejected"}, "is answered with"),
        ({**ok, "human.approve": True}, "is answered with"),
        ({**ok, "event.wait": "received"}, "is answered with"),
        ({**ok, "find": "many"}, "tool `find` does not fit"),
        ({**ok, "log": "x"}, "its answer is null"),
        ({**ok, "draft": "Dear"}, "is an agent"),
        ({**ok, "human.aprove": "approved"}, "did you mean `human.approve`"),
        ({**ok, "pay": {"script": []}}, "at least one answer"),
        ({**ok, "pay": {"script": [{"when": {"id": "7"}}]}}, 'an entry with "when"'),
        ({**ok, "pay": {"script": [{"when": {"order": "7"}, "answer": "sent"}]}}, "has no argument `order`"),
        (["approved"], "must be an object"),
    ]
    with opened() as (d, p):
        for answers, why in bad:
            with pytest.raises(api.GanymedeUsageError, match=why):
                p.eval("desk", [case(answers)], score="exact")
        assert p.runs() == [] and effects(d) == []


def test_a_missing_answer_from_a_person_is_named():
    with opened() as (_, p):
        r = p.eval("desk", [case({"find": 700, "pay": "sent"})], score="exact")
        assert r.failures == 1 and "stopped to wait at `human.approve`" in r.cases[0].message
        assert p.get(r.cases[0].run_id).status == "cancelled"


def test_scripted_decisions_and_eval_runs_are_told_apart_in_the_journal():
    with opened() as (_, p):
        r = p.eval("desk", [case({"find": 700, "pay": "sent", "human.approve": "approved"})], score="exact")
        assert {x["trigger"] for x in p.runs()} == {"eval"} and len(p.runs()) == 2       # the flow and its scorer
        step = next(s for s in p.journal.steps(r.cases[0].run_id) if s["kind"] == "human")
        assert json.loads(step["output"]) == {"approved": True, "source": "eval script"}
        assert summarize_runs(p.journal) == []


def test_an_evals_run_cannot_be_resumed_into_the_real_tools():
    with opened() as (d, p):
        only = {"script": [{"when": {"id": "other"}, "answer": "sent"}]}
        r = p.eval("desk", [case({"find": 700, "pay": only, "human.approve": "approved"})], score="exact")
        run_id = r.cases[0].run_id
        assert p.get(run_id).status == "error"                 # a run that `resume` would otherwise continue
        from ganymede_flow.runner import RunOptions, resume_run
        o = resume_run(p.journal, run_id, None, None, None, RunOptions(rerun=True))
        assert o.status == "error" and "started by an eval" in o.message and effects(d) == []


def test_the_cli_takes_answers_and_never_prompts(monkeypatch):
    d = project()
    (d / "mock.json").write_text(json.dumps(MOCK), encoding="utf-8")
    (d / "cases.jsonl").write_text("\n".join(json.dumps(c) for c in [
        case({"pay": "sent", "human.approve": "approved"}, "Dear you sent"),
        {"id": "7", "expected": ""}]) + "\n", encoding="utf-8")

    class Terminal(io.StringIO):
        def isatty(self):
            return True

        def readline(self, *a):
            raise AssertionError("an eval asked somebody")

    monkeypatch.setattr(sys, "stdin", Terminal())
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(["eval", str(d / "main.gmd"), "desk", "--cases", str(d / "cases.jsonl"), "--score", "exact",
                         "--real", "find", "--mock", str(d / "mock.json"), "--journal", str(d / "j.db")])
    assert code == 0, err.getvalue()
    assert "✓ line 1    1.00" in out.getvalue() and "stopped to wait at `human.approve`" in out.getvalue()
    assert effects(d) == ["find 7", "find 7"]                  # no payment in either case
