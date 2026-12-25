"""Tests in the language and evals (P-10): `test` declarations with `mock`, `real`, `expect` and `calls()`, the
checks E092-E095 and W007, `gmd test` / `Project.test`, input-matched (`when`) mock scripts, and `gmd eval` /
`Project.eval`."""
import contextlib
import io
import json
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import ganymede_flow  # noqa: E402
from ganymede_flow import api  # noqa: E402
from ganymede_flow.checker import check  # noqa: E402
from ganymede_flow.errors import ProviderError  # noqa: E402
from ganymede_flow.modules import compile_text  # noqa: E402
from ganymede_flow.parser import GanymedeSyntaxError, parse  # noqa: E402
from ganymede_flow.providers import MockProvider  # noqa: E402
from ganymede_flow.testing import arm_coverage, run_unit  # noqa: E402
from ganymede_flow_cli import cli  # noqa: E402

SRC = """
type Ticket = { category: billing | bug, urgency: routine | urgent, summary: Text max 20 }
type Draft = Text max 30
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
  let d: Draft = draft_reply(classify(m), m)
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

flow twice(m: Text) -> Text within { calls: 1 } {
  let a = classify(m)
  let b = classify(m)
  return b.summary
}

test "urgent tickets are approved first" {
  mock classify(m) = { category: billing, urgency: urgent, summary: "Charged twice" }
  mock draft_reply(t, m) {
    if t.urgency == urgent { return "Sorry: " + t.summary }
    return "Hi"
  }
  mock human.approve(v) = approved
  expect triage("I was charged twice!") == "Sorry: Charged twice"
  expect calls(human.approve) == 1
  expect calls(classify) == 1
  expect calls(triage) == 1
}
"""
OK = "test \"urgent tickets are approved first\""


def codes(src: str) -> list:
    return sorted(d.code for d in check(parse(src)))


def results(src: str, **options) -> dict:
    unit = compile_text(src)
    assert not unit.errors, [(d.code, d.message) for d in unit.errors]
    return {r.name: r for r in run_unit(unit, **options)}


def with_test(body: str) -> str:
    return SRC + "\ntest \"t\" {\n" + body + "\n}\n"


def tools_dir() -> Path:
    d = Path(tempfile.mkdtemp())
    (d / "doubler.py").write_text("def double(n):\n    return n * 2\n", encoding="utf-8")
    return d


REVIEWED_RECORD = """
type Inv = { n: Text, total: Int in 0..100 }
agent read(m: Text) -> Inv { "{m}" }
flow f(m: Text) -> Int {
  let inv = read(m)
  match human.review(inv) {
    approved => return inv.total
    edited(e) => return e.total
    rejected(why) => return 0
  }
}
"""


@pytest.mark.parametrize("edit, passed, why", [
    ("{ v with total: 7 }", True, ""),
    ("{ v with total: 700 }", False, "total"),      # the edit is still checked against the reviewed type
    ("{ v with nope: 1 }", False, "nope"),
])
def test_a_review_mock_may_copy_the_value_it_is_given(edit, passed, why):
    src = (REVIEWED_RECORD + 'test "t" {\n  mock read(m) = { n: "a", total: 5 }\n'
           f'  mock human.review(v) = edited({edit})\n  expect f("x") == 7\n}}\n')
    r = results(src)["t"]
    assert r.passed is passed, r.message
    assert why in r.message


FAIL_WITH_TEXT = """
agent name(m: Text) -> Text { "{m}" }
flow f(n: Int) -> Text {
  if n > 3 { fail "too many: " + text.of(n) }
  return "ok"
}
flow g(m: Text) -> Text { fail "bad " + name(m) }
"""


def test_fail_takes_any_text():
    src = FAIL_WITH_TEXT + """test "t" {
  mock name(m) = "X"
  match try f(5) {
    ok(r) => expect false
    failed(e) => expect e.message == "too many: 5"
  }
  match try g("a") {
    ok(r) => expect false
    failed(e) => expect e.message == "bad X"
  }
}
"""
    r = results(src)["t"]
    assert r.passed, r.message


def test_fail_needs_text_and_its_calls_must_be_mocked():
    assert codes("flow f(n: Int) -> Text { fail n }") == ["E012"]
    assert "E093" in codes(FAIL_WITH_TEXT + 'test "t" {\n  expect g("a") == "x"\n}\n')     # `name` is not mocked


# ---------------------------------------------------------------- checking
def test_the_example_checks_clean():
    assert codes(SRC) == []


def test_test_mock_real_expect_are_keywords():
    for word in ("test", "mock", "real", "expect"):
        with pytest.raises(GanymedeSyntaxError):
            parse(f"flow f(x: Text) -> Text {{\n  let {word} = x\n  return x\n}}\n")


def test_bad_mock_and_real_targets_are_e092():
    assert "E092" in codes(with_test('  mock triage(m) = "x"'))                     # a flow
    assert "E092" in codes(with_test('  mock nosuch(m) = "x"'))                     # not declared
    assert "E092" in codes(with_test('  mock text.of(v) = "x"'))                    # a builtin
    twice = '  mock draft_reply(t, m) = "a"\n  mock draft_reply(t, m) = "b"\n'
    assert "E092" in codes(with_test(twice + '  mock classify(m) = { category: bug, urgency: routine, summary: "s" }\n'
                                             '  mock human.review(v) = approved\n  expect edit("x") == "a"'))
    assert "E092" in codes(with_test("  real classify"))                           # an agent
    assert "E092" in codes(with_test("  real triage"))                             # a flow
    assert "E092" in codes(with_test("  mock double(n) = 1\n  real double\n  expect double(1) == 1"))


def test_what_a_test_may_reach_must_be_mocked_e093():
    unmocked = codes(with_test('  mock classify(m) = { category: bug, urgency: routine, summary: "s" }\n'
                               '  expect triage("x") == "y"'))
    assert "E093" in unmocked                       # draft_reply and human.approve, through triage
    assert "E093" in codes(with_test("  expect double(2) == 4"))                    # a tool, called directly
    assert "E093" not in codes(with_test("  real double\n  expect double(2) == 4"))


def test_mocks_only_compute_e094():
    src = with_test('  mock classify(m) = { category: bug, urgency: routine, summary: draft_reply(m, m) }\n'
                    '  expect classify("x").summary == "s"')
    assert "E094" in codes(src)


def test_expect_and_calls_belong_in_tests_e095():
    assert "E095" in codes(SRC + 'flow g(x: Text) -> Text {\n  expect x == "a"\n  return x\n}\n')
    assert "E095" in codes(SRC + 'flow g(x: Text) -> Int {\n  return calls(classify)\n}\n')
    assert "E095" in codes(with_test('  expect "not a bool"'))


def test_a_tool_that_returns_nothing_is_mocked_with_an_empty_block():
    src = """
tool save(path: Text) -> Unit needs [fs.write] = python "m:f"
flow keep(path: Text) -> Text grants [fs.write] {
  save(path)
  return path
}
test "saves once" {
  mock save(p) {}
  expect keep("a") == "a"
  expect calls(save) == 1
}
"""
    assert codes(src) == []
    [result] = run_unit(compile_text(src))
    assert result.passed, result.message


def test_mock_parameters_and_returns_are_checked():
    assert "E014" in codes(with_test('  mock classify(a, b) = { category: bug, urgency: routine, summary: "s" }\n'
                                     '  expect classify("x").summary == "s"'))
    assert "E068" in codes(with_test('  mock double(n) {\n    if n > 1 { return 1 }\n  }\n  expect double(2) == 1'))
    assert "E012" in codes(with_test('  mock double(n) = "two"\n  expect double(2) == 1'))     # wrong type
    assert codes(with_test("  mock double() = 7\n  expect double(2) == 7")) == []               # no names: fine


def test_unused_mocks_are_w007():
    assert "W007" in codes(with_test("  mock double(n) = 1\n  expect 1 == 1"))
    assert "W007" in codes(with_test("  real double\n  expect 1 == 1"))


def test_tests_are_not_flows():
    with tempfile.TemporaryDirectory() as d:
        (Path(d) / "main.gmd").write_text(SRC, encoding="utf-8")
        with api.Project(d, mock={}, journal=":memory:") as p:
            assert "triage" in p.flows() and not any("urgent" in f for f in p.flows())


# ---------------------------------------------------------------- running
def test_a_passing_test():
    r = results(SRC)["urgent tickets are approved first"]
    assert r.passed and r.status == "passed" and r.message == "" and r.line > 0


def test_a_failing_expect_shows_both_sides():
    r = results(with_test('  mock classify(m) = { category: billing, urgency: routine, summary: "x" }\n'
                          '  mock draft_reply(t, m) = "Hi"\n  mock human.approve(v) = approved\n'
                          '  expect triage("x") == "Hello"'))["t"]
    assert not r.passed and r.status == "failed"
    assert '"Hi"' in r.message and '"Hello"' in r.message and "line" in r.message


def test_a_rejection_reaches_try():
    r = results(with_test('  mock classify(m) = { category: billing, urgency: urgent, summary: "x" }\n'
                          '  mock draft_reply(t, m) = "Hi"\n  mock human.approve(v) = rejected("no")\n'
                          '  match try triage("x") {\n    ok(v) => fail "should not"\n'
                          '    failed(e) => expect e.kind == declined\n  }'))["t"]
    assert r.passed, r.message


def test_a_mock_answer_must_fit_the_limits():
    r = results(with_test('  mock classify(m) = { category: billing, urgency: routine, summary: "s" }\n'
                          '  mock draft_reply(t, m) = "this reply is much longer than thirty characters"\n'
                          '  mock human.review(v) = approved\n  expect edit("x") == "y"'))["t"]
    assert not r.passed and "30" in r.message                       # Draft is Text max 30


def test_people_and_events_are_mocked():
    out = results(with_test('  mock classify(m) = { category: bug, urgency: routine, summary: "s" }\n'
                            '  mock draft_reply(t, m) = "Hi"\n  mock human.review(v) = edited("Better")\n'
                            '  mock human.ask(q) = 3\n  mock event.wait(name) = received(4)\n  real double\n'
                            '  expect edit("x") == "Better"\n'
                            '  expect order("x") == "10"\n  expect calls(double) == 1'), base_dirs=[tools_dir()])
    assert out["t"].passed, out["t"].message


def test_a_person_answer_that_does_not_fit_fails_the_test():
    r = results(with_test('  mock human.ask(q) = 9\n  mock event.wait(name) = timed_out\n  real double\n'
                          '  expect order("x") == "1"'), base_dirs=[tools_dir()])["t"]
    assert not r.passed and "human.ask" in r.message and "1..5" in r.message


def test_a_mocked_tool_answers_instead_of_the_real_one():
    r = results(with_test('  mock human.ask(q) = 2\n  mock event.wait(name) = received(1)\n'
                          '  mock double(n) = 100\n  expect order("x") == "101"'))["t"]
    assert r.passed, r.message


def test_budgets_count_mocked_calls():
    r = results(with_test('  mock classify(m) = { category: bug, urgency: routine, summary: "s" }\n'
                          '  expect twice("x") == "s"'))["t"]
    assert not r.passed and "budget" in r.message


def test_a_failure_nothing_catches_fails_the_test():
    r = results(with_test('  mock human.ask(q) = 2\n  mock event.wait(name) = timed_out\n  real double\n'
                          '  expect order("x") == "1"'), base_dirs=[tools_dir()])["t"]
    assert not r.passed and "late" in r.message


def test_run_unit_filters_by_name():
    unit = compile_text(SRC + 'test "other" {\n  expect 1 == 1\n}\n')
    assert [r.name for r in run_unit(unit, name="OTHER")] == ["other"]
    assert len(run_unit(unit)) == 2


# ---------------------------------------------------------------- Python and CLI
def project(extra: str = "") -> Path:
    d = Path(tempfile.mkdtemp())
    (d / "ganymede.toml").write_text('[project]\nname = "t"\n', encoding="utf-8")
    (d / "main.gmd").write_text(SRC + extra, encoding="utf-8")
    (d / "doubler.py").write_text("def double(n):\n    return n * 2\n", encoding="utf-8")
    return d


FAILING = 'test "fails" {\n  mock double(n) = 3\n  expect double(1) == 2\n}\n'


def test_project_test():
    with api.Project(project(FAILING), journal=":memory:") as p:
        out = {r.name: r for r in p.test()}
        assert out["urgent tickets are approved first"].passed and not out["fails"].passed
        assert out["fails"].file == "main.gmd"
        assert [r.name for r in p.test("fails")] == ["fails"]
    assert ganymede_flow.TestResult is not None and ganymede_flow.EvalResult is not None


def test_project_test_refuses_a_broken_file_with_tests():
    with api.Project(project('test "x" {\n  expect nosuch == 1\n}\n'), journal=":memory:") as p:
        with pytest.raises(api.GanymedeCheckError):
            p.test()


def gmd(*argv) -> tuple:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = cli.main([str(a) for a in argv])
        except SystemExit as e:                     # how commands refuse: the message is the exit's argument
            code, _ = 1, err.write(f"{e.code}\n")
    return code, out.getvalue(), err.getvalue()


def test_gmd_test_passes_and_fails():
    d = project()
    code, out, _ = gmd("test", d / "main.gmd")
    assert code == 0 and "✓ urgent tickets are approved first" in out and "1 test passed, 0 failed" in out
    d = project(FAILING)
    code, out, _ = gmd("test", d / "main.gmd", "--quiet")
    assert code == 1 and "✗ fails" in out and "✓" not in out and "left side is 3" in out
    code, out, _ = gmd("test", d / "main.gmd", "-k", "urgent")
    assert code == 0 and "fails" not in out


REVIEW_APPROVED = """test "approved" {
  mock classify(m) = { category: billing, urgency: routine, summary: "s" }
  mock draft_reply(t, m) = "d"
  mock human.review(v) = approved
  match try edit("x") {
    ok(v) => expect v == "d"
    _ => expect false
  }
}
"""


def test_arm_coverage_lists_the_arms_no_test_runs():
    unit = compile_text(SRC + REVIEW_APPROVED)
    reached: set = set()
    run_unit(unit, reached=reached)
    cov = arm_coverage(unit, reached)
    missed = [(m.line, m.pattern) for m in cov.missed]
    # `edit` has three arms and `order` two; the test's own `match` is not counted
    assert cov.total == 5 and cov.reached == 1
    assert [p for _, p in missed] == ["edited", "rejected", "received", "timed_out"]
    lines = SRC.splitlines()
    assert all(lines[line - 1].strip().startswith(p) for line, p in missed)


def test_gmd_test_shows_match_arm_coverage():
    d = project(REVIEW_APPROVED)
    code, out, _ = gmd("test", d / "main.gmd")
    assert code == 0 and "match arms: 1 of 5 reached; no test reaches" in out
    assert "main.gmd:" in out and "  edited" in out and "  timed_out" in out
    code, out, _ = gmd("test", d / "main.gmd", "--quiet")
    assert code == 0 and "1 of 5 reached" in out
    code, out, _ = gmd("test", d / "main.gmd", "-k", "approved")
    assert code == 0 and "match arms" not in out


def test_gmd_test_says_when_every_arm_is_reached():
    src = ('type Size = big | small\n'
           'flow f(s: Size) -> Text {\n  match s {\n    big => return "B"\n    small => return "S"\n  }\n}\n'
           'test "both" {\n  expect f(big) == "B"\n  expect f(small) == "S"\n}\n')
    d = Path(tempfile.mkdtemp())
    (d / "main.gmd").write_text(src, encoding="utf-8")
    code, out, _ = gmd("test", d / "main.gmd")
    assert code == 0, out
    assert "match arms: all 2 reached" in out
    code, out, _ = gmd("test", d / "main.gmd", "--quiet")
    assert "match arms" not in out


def test_gmd_test_with_no_tests_and_broken_files():
    d = Path(tempfile.mkdtemp())
    (d / "a.gmd").write_text('flow f(x: Text) -> Text {\n  return x\n}\n', encoding="utf-8")
    code, out, _ = gmd("test", d / "a.gmd")
    assert code == 0 and "no tests found" in out
    (d / "b.gmd").write_text('test "x" {\n  expect nosuch == 1\n}\n', encoding="utf-8")
    code, out, err = gmd("test", d / "b.gmd")
    assert code == 1 and "E001" in err and "not checked" in out


# ---------------------------------------------------------------- input-matched mock scripts
def test_when_entries_answer_by_arguments_and_are_not_consumed():
    p = MockProvider({"a": [{"when": {"m": "x"}, "answer": "X"}, "first", "second"]})
    ask = lambda args: p.complete(model="m", system="", messages=[], label="a", arguments=args).text  # noqa: E731
    assert ask({"m": "x"}) == "X"
    assert ask({"m": "y"}) == "first"
    assert ask({"m": "x"}) == "X"
    assert ask({"m": "y"}) == "second"
    assert p.calls[0]["arguments"] == {"m": "x"}


def test_when_matches_records_on_the_fields_it_gives():
    p = MockProvider({"a": [{"when": {"t": {"kind": "bug"}}, "answer": "B"}]})
    ask = lambda args: p.complete(model="m", system="", messages=[], label="a", arguments=args).text  # noqa: E731
    assert ask({"t": {"kind": "bug", "id": 3}}) == "B"
    with pytest.raises(ProviderError, match="matching its arguments"):
        ask({"t": {"kind": "billing"}})


def test_when_entries_are_checked():
    with pytest.raises(ValueError):
        MockProvider({"a": [{"when": {"m": "x"}, "answer": {"tool_calls": []}}]})
    with pytest.raises(ValueError):
        MockProvider({"a": [{"when": {"m": "x"}, "reply": "X"}]})


def test_skip_on_resume_leaves_ordered_entries_for_when_answered_calls():
    p = MockProvider({"a": [{"when": {"m": "x"}, "answer": "X"}, "first", "second"]})
    p.skip("a", 1, {"m": "x"})
    assert p.complete(model="m", system="", messages=[], label="a", arguments={"m": "y"}).text == "first"
    p.skip("a", 1, {"m": "y"})
    assert p.complete(model="m", system="", messages=[], label="a", arguments={"m": "y"}).text == "second"


def test_runs_pass_the_agents_arguments_to_a_when_script():
    script = {"classify": [{"when": {"m": "crash"}, "answer": {"category": "bug", "urgency": "routine",
                                                                "summary": "Crash"}},
                           {"category": "billing", "urgency": "routine", "summary": "Money"}],
              "draft_reply": [{"when": {"t": {"category": "bug"}}, "answer": "We are on it"}, "Refunded"]}
    with api.Project(project(), mock=script, journal=":memory:") as p:
        assert p.run("triage", "crash").value() == "We are on it"
        assert p.run("triage", "money").value() == "Refunded"


# ---------------------------------------------------------------- evals
EVAL = """
flow exact(expected: Text, result: Text) -> Float {
  if expected == result { return 1.0 }
  return 0.0
}
flow words(m: Text, result: Text) -> Int {
  return 1
}
"""
CASES = [{"m": "crash", "expected": "We are on it"}, {"m": "money", "expected": "Refunded"},
         {"m": "other", "expected": "Something else"}]
SCRIPT = {"classify": [{"when": {"m": "crash"}, "answer": {"category": "bug", "urgency": "routine", "summary": "C"}},
                       {"category": "billing", "urgency": "routine", "summary": "M"}],
          "draft_reply": [{"when": {"t": {"category": "bug"}}, "answer": "We are on it"}, "Refunded"]}


def test_project_eval_scores_each_case():
    with api.Project(project(EVAL), mock=SCRIPT, journal=":memory:") as p:
        r = p.eval("triage", CASES, score="exact")
    assert [c.score for c in r.cases] == [1.0, 1.0, 0.0]
    assert abs(r.mean - 2 / 3) < 1e-9 and r.failures == 0 and r.cost_usd is None
    assert all(c.run_id for c in r.cases) and r.cases[0].result == "We are on it"


def test_a_case_that_does_not_finish_scores_zero_and_fails():
    with api.Project(project(EVAL), mock=SCRIPT, journal=":memory:") as p:
        r = p.eval("triage", [{"m": "x", "expected": "y"}, {"m": "crash", "expected": "We are on it"}],
                   score="exact")
        assert r.failures == 0
        urgent = {"classify": [{"category": "billing", "urgency": "urgent", "summary": "M"}], "draft_reply": ["R"]}
    with api.Project(project(EVAL), mock=urgent, journal=":memory:") as p:
        r = p.eval("triage", [{"m": "x", "expected": "R"}], score="exact")
        assert r.failures == 1 and r.cases[0].score == 0.0 and "does not wait" in r.cases[0].message
        assert p.get(r.cases[0].run_id).status == "cancelled"


def test_eval_refuses_what_cannot_work():
    with api.Project(project(EVAL), mock=SCRIPT, journal=":memory:") as p:
        with pytest.raises(api.GanymedeUsageError, match="must return Float"):
            p.eval("triage", CASES, score="words")
        with pytest.raises(api.GanymedeUsageError, match="has no expected"):
            p.eval("triage", [{"m": "x"}], score="exact")
        with pytest.raises(api.GanymedeUsageError, match="no flow named"):
            p.eval("triage", CASES, score="nosuch")
        with pytest.raises(api.GanymedeUsageError, match="no price"):
            p.eval("triage", CASES, score="exact", budget="$1")


def test_eval_cases_given_as_a_list_are_dicts_numbered_from_1():
    with api.Project(project(EVAL), mock=SCRIPT, journal=":memory:") as p:
        assert [c.index for c in p.eval("triage", CASES, score="exact").cases] == [1, 2, 3]   # as lines of a file
        for cases in ([], [CASES[0], "not a case"], ["not a case", CASES[0]]):
            with pytest.raises(api.GanymedeUsageError, match="non-empty list of dicts"):
                p.eval("triage", cases, score="exact")


def test_eval_budget_against_the_worst_case():
    d = project(EVAL)
    (d / "ganymede.toml").write_text('[project]\nname = "t"\n[models]\ndefault = "m1"\n'
                                     '[prices."m1"]\ninput = 3.0\noutput = 15.0\n', encoding="utf-8")
    with api.Project(d, mock=SCRIPT, journal=":memory:") as p:
        with pytest.raises(api.GanymedeUsageError, match="over the budget"):
            p.eval("triage", CASES, score="exact", budget=0.000001)
        r = p.eval("triage", CASES, score="exact", budget=100)
        assert r.cost_usd is not None and r.cost_usd > 0


def test_eval_files_baseline_and_cli():
    d = project(EVAL)
    (d / "cases.jsonl").write_text("\n".join(json.dumps(c) for c in CASES) + "\n\n", encoding="utf-8")
    (d / "mock.json").write_text(json.dumps(SCRIPT), encoding="utf-8")
    code, out, err = gmd("eval", d / "main.gmd", "triage", "--cases", d / "cases.jsonl", "--score", "exact",
                         "--mock", d / "mock.json", "--out", d / "base.json", "--journal", d / "j.db")
    assert code == 0 and "mean score 0.667 over 3 cases" in out, out + err
    saved = json.loads((d / "base.json").read_text(encoding="utf-8"))
    assert saved["mean"] > 0.6 and [c["index"] for c in saved["cases"]] == [1, 2, 3]

    worse = {"classify": [{"category": "billing", "urgency": "routine", "summary": "M"}], "draft_reply": ["Nope"]}
    (d / "worse.json").write_text(json.dumps(worse), encoding="utf-8")
    code, out, _ = gmd("eval", d / "main.gmd", "triage", "--cases", d / "cases.jsonl", "--score", "exact",
                       "--mock", d / "worse.json", "--baseline", d / "base.json", "--journal", d / "j.db")
    assert code == 1 and "baseline 0.667 (-0.667)" in out and "line 1: 1.00 → 0.00" in out

    with api.Project(d, mock=worse, journal=":memory:") as p:
        r = p.eval("triage", d / "cases.jsonl", score="exact", baseline=d / "base.json")
        assert r.changes() == [(1, 1.0, 0.0), (2, 1.0, 0.0)]

    (d / "bad.jsonl").write_text('{"m": "x", "expected": "y"}\n[1]\n', encoding="utf-8")
    code, _, err = gmd("eval", d / "main.gmd", "triage", "--cases", d / "cases.jsonl", "--score", "exact",
                       "--repeat", "0", "--mock", d / "mock.json", "--journal", d / "j.db")
    assert code == 1 and "repeat" in err
    code, _, err = gmd("eval", d / "main.gmd", "triage", "--cases", d / "bad.jsonl", "--score", "exact",
                       "--mock", d / "mock.json", "--journal", d / "j.db")
    assert code == 1 and "line 2" in err


# ---------------------------------------------------------------- several scorers, repeated runs
SCORERS = EVAL + """
flow polite(result: Text) -> Float {
  if result == "Nope" { return 0.0 }
  return 1.0
}
flow broken(result: Text) -> Float {
  fail "cannot score"
}
"""
ONE = {"category": "bug", "urgency": "routine", "summary": "C"}


def test_every_run_is_scored_by_every_scorer():
    with api.Project(project(SCORERS), mock=SCRIPT, journal=":memory:") as p:
        r = p.eval("triage", CASES, score=["exact", "polite"])
    assert r.scorers == ["exact", "polite"] and r.repeat == 1
    assert [c.scores for c in r.cases] == [{"exact": 1.0, "polite": 1.0}, {"exact": 1.0, "polite": 1.0},
                                           {"exact": 0.0, "polite": 1.0}]
    assert [c.score for c in r.cases] == [1.0, 1.0, 0.5]               # the mean over the scorers
    assert r.means == {"exact": 2 / 3, "polite": 1.0} and abs(r.mean - 5 / 6) < 1e-9
    assert r.spread == {"exact": 0.0, "polite": 0.0}


def test_a_failing_scorer_fails_the_run_for_every_scorer():
    with api.Project(project(SCORERS), mock=SCRIPT, journal=":memory:") as p:
        r = p.eval("triage", CASES[:1], score=["exact", "broken"])
    c = r.cases[0]
    assert c.status == "failed" and c.scores == {"exact": 0.0, "broken": 0.0} and r.failures == 1
    assert "the scorer `broken` failed" in c.message


def test_repeated_runs_measure_how_much_a_score_varies():
    provider = MockProvider({"classify": [ONE] * 4, "draft_reply": ["We are on it", "Nope", "We are on it",
                                                                     "We are on it"]})
    with api.Project(project(SCORERS), provider=provider, journal=":memory:") as p:
        r = p.eval("triage", CASES[:2], score=["exact", "polite"], repeat=2)
    first, second = r.cases
    assert [run.result for run in first.runs] == ["We are on it", "Nope"] and len({x.run_id for x in first.runs}) == 2
    assert first.scores == {"exact": 0.5, "polite": 0.5} and first.spread == 0.5
    assert second.scores == {"exact": 0.0, "polite": 1.0} and second.spread == 0.0
    assert r.spread == {"exact": 0.25, "polite": 0.25}
    saved = r.to_json()
    assert saved["repeat"] == 2 and len(saved["cases"][0]["runs"]) == 2 and saved["means"]["polite"] == 0.75


def test_several_scorers_and_repeat_are_checked_before_running():
    with api.Project(project(SCORERS), mock=SCRIPT, journal=":memory:") as p:
        for kwargs, why in (({"score": ["exact", "exact"]}, "more than once"), ({"score": []}, "at least one"),
                            ({"score": 3}, "list of them"), ({"score": "exact", "repeat": 0}, "repeat"),
                            ({"score": "exact", "repeat": True}, "repeat"),
                            ({"score": ["exact", "nosuch"]}, "no flow named `nosuch`")):
            with pytest.raises(api.GanymedeUsageError, match=why):
                p.eval("triage", CASES, **kwargs)
        assert p.runs() == []


def test_the_budget_counts_every_scorer_and_run():
    d = project(SCORERS)
    (d / "ganymede.toml").write_text('[project]\nname = "t"\n[models]\ndefault = "m1"\n'
                                     '[prices."m1"]\ninput = 3.0\noutput = 15.0\n', encoding="utf-8")
    with api.Project(d, mock=SCRIPT, journal=":memory:") as p:
        once = p.eval("triage", CASES, score="exact", budget=100)
        with pytest.raises(api.GanymedeUsageError, match=r"3 cases × 50 runs"):
            p.eval("triage", CASES, score="exact", repeat=50, budget=0.01)
        assert once.cost_usd is not None


def test_cli_several_scorers_repeat_and_baseline():
    d = project(SCORERS)
    (d / "cases.jsonl").write_text("\n".join(json.dumps(c) for c in CASES) + "\n", encoding="utf-8")
    (d / "mock.json").write_text(json.dumps(SCRIPT), encoding="utf-8")
    code, out, err = gmd("eval", d / "main.gmd", "triage", "--cases", d / "cases.jsonl", "--score", "exact",
                         "--score", "polite", "--repeat", "2", "--mock", d / "mock.json", "--out", d / "base.json",
                         "--journal", d / "j.db")
    assert code == 0, out + err
    assert "× 2 runs, scored by exact, polite" in err and "mean score 0.833 over 3 cases (2 runs each)" in out
    assert "exact 0.00 · polite 1.00" in out and "spread ±0.000" in out
    worse = {"classify": [ONE], "draft_reply": ["Nope"]}
    (d / "worse.json").write_text(json.dumps(worse), encoding="utf-8")
    code, out, _ = gmd("eval", d / "main.gmd", "triage", "--cases", d / "cases.jsonl", "--score", "exact",
                       "--score", "polite", "--mock", d / "worse.json", "--baseline", d / "base.json",
                       "--journal", d / "j.db")
    assert code == 1 and "polite           1.000 → 0.000 (-1.000)" in out


# ---------------------------------------------------------------- matching cases with a baseline
WORSE = {"classify": [ONE], "draft_reply": ["Nope"]}


def saved_eval(d, cases=CASES, score="exact", name="base.json"):
    """An eval of `cases` with SCRIPT, saved to be a baseline."""
    with api.Project(d, mock=SCRIPT, journal=":memory:") as p:
        p.eval("triage", cases, score=score).save(d / name)
    return d / name


def compared(d, cases, base, score="exact", mock=SCRIPT):
    with api.Project(d, mock=mock, journal=":memory:") as p:
        return p.eval("triage", cases, score=score, baseline=base)


def test_a_baseline_follows_cases_that_move():
    d = project(EVAL)
    r = compared(d, [dict(reversed(c.items())) for c in reversed(CASES)], saved_eval(d))
    assert r.changes() == [] and len(r.comparison.cases) == 3          # neither line nor key order matters
    assert not (r.comparison.added or r.comparison.removed or r.comparison.changed)


def test_added_and_removed_cases_are_listed_and_not_compared():
    d = project(EVAL)
    new = {"m": "new", "expected": "never said"}
    cmp = compared(d, [new, CASES[0], CASES[2]], saved_eval(d)).comparison
    assert [c.index for c in cmp.added] == [1]
    assert cmp.removed == [{"index": 2, "id": None, "input": CASES[1]}]
    assert (cmp.before, cmp.after) == (0.5, 0.5)                       # over CASES[0] and CASES[2] only


def test_an_id_keeps_a_case_whose_content_changed():
    d = project(EVAL)
    base = saved_eval(d, [{"$id": "a", **CASES[0]}, {"$id": "b", **CASES[1]}])
    r = compared(d, [{"$id": "b", **CASES[1]}, {"$id": "a", "m": "crash", "expected": "Sorry"}], base)
    assert [c.id for c in r.comparison.changed] == ["a"]
    assert r.changes() == [(2, 1.0, 0.0)] and not r.comparison.added and not r.comparison.removed
    assert json.loads(base.read_text(encoding="utf-8"))["cases"][0]["id"] == "a"


def test_giving_a_case_an_id_keeps_its_baseline():
    d = project(EVAL)
    cmp = compared(d, [{"$id": f"c{i}", **c} for i, c in enumerate(CASES)], saved_eval(d)).comparison
    assert len(cmp.cases) == 3 and not (cmp.added or cmp.removed or cmp.changed)


def test_identical_cases_pair_up_in_order():
    from ganymede_flow.evals import match_cases
    a, b = {"m": "a"}, {"m": "b"}
    assert match_cases([(1, a), (2, b), (3, a)], [(1, b), (2, a), (3, a), (4, a)]) == {1: 2, 2: 1, 3: 3}
    # An id is matched first, so a copy of its content earlier in the file does not take its place.
    named = {"$id": "x", **a}
    assert match_cases([(1, named), (2, a)], [(1, a), (2, named)]) == {1: 2, 2: 1}


def test_only_the_scorers_both_evals_have_are_compared():
    d = project(SCORERS)
    cmp = compared(d, CASES, saved_eval(d, score=["exact", "polite"]), score="exact").comparison
    assert cmp.removed_scorers == ["polite"] and list(cmp.means) == ["exact"]
    assert abs(cmp.before - 2 / 3) < 1e-9 and abs(cmp.after - 2 / 3) < 1e-9
    cmp = compared(d, CASES, saved_eval(d), score=["polite", "exact"]).comparison
    assert cmp.added_scorers == ["polite"] and abs(cmp.after - 2 / 3) < 1e-9


def test_a_baseline_with_nothing_in_common_is_refused_before_anything_runs():
    d = project(SCORERS)
    base = saved_eval(d)
    with api.Project(d, mock=SCRIPT, journal=":memory:") as p:
        with pytest.raises(api.GanymedeUsageError, match="none of the cases is in the baseline"):
            p.eval("triage", [{"m": "new", "expected": "x"}], score="exact", baseline=base)
        with pytest.raises(api.GanymedeUsageError, match="scored by exact, not by polite"):
            p.eval("triage", CASES, score="polite", baseline=base)
        assert p.runs() == []


def test_case_ids_are_text_and_not_shared():
    with api.Project(project(EVAL), mock=SCRIPT, journal=":memory:") as p:
        with pytest.raises(api.GanymedeUsageError, match='lines 1 and 3 have the same "\\$id": a'):
            p.eval("triage", [{"$id": "a", **CASES[0]}, CASES[1], {"$id": "a", **CASES[2]}], score="exact")
        for bad in (7, "", " ", None, ["a"]):
            with pytest.raises(api.GanymedeUsageError, match="must be text"):
                p.eval("triage", [{"$id": bad, **CASES[0]}], score="exact")
        assert p.runs() == []


def test_a_baseline_saved_before_there_were_several_scorers_still_compares():
    d = project(EVAL)
    (d / "old.json").write_text(json.dumps({
        "flow": "triage", "scorer": "exact", "mean": 1.0, "failures": 0, "cost_usd": None,
        "cases": [{"index": 1, "input": CASES[2], "score": 1.0}, {"index": 2, "input": CASES[0], "score": 1.0}]}),
        encoding="utf-8")
    r = compared(d, CASES, d / "old.json")
    assert r.changes() == [(3, 1.0, 0.0)] and [c.index for c in r.comparison.added] == [2]
    assert (r.comparison.before, r.comparison.after) == (1.0, 0.5)


def test_cli_compares_moved_cases_and_lists_the_rest():
    d = project(EVAL)
    base = saved_eval(d, [{"$id": "crash", **CASES[0]}, CASES[1], CASES[2]])
    for name, mock in (("mock.json", SCRIPT), ("worse.json", WORSE)):
        (d / name).write_text(json.dumps(mock), encoding="utf-8")
    cases = [{"m": "new", "expected": "never said"}, CASES[2], {"$id": "crash", **CASES[0]}]
    (d / "cases.jsonl").write_text("\n".join(json.dumps(c) for c in cases) + "\n", encoding="utf-8")
    run = ("eval", d / "main.gmd", "triage", "--cases", d / "cases.jsonl", "--score", "exact", "--baseline", base,
           "--journal", d / "j.db", "--mock")
    code, out, err = gmd(*run, d / "mock.json")
    # The new case pulls this eval's mean down to 0.333, but nothing both evals have got worse.
    assert code == 0 and "mean score 0.333" in out, out + err
    assert "baseline 0.500 → 0.500 (+0.000) over what both evals have: 2 cases" in out
    assert "not in the baseline: line 1" in out and "only in the baseline: line 2" in out
    code, out, _ = gmd(*run, d / "worse.json")
    assert code == 1 and "line 3 (crash): 1.00 → 0.00" in out


# ---------------------------------------------------------------- a gate for each scorer (--max-drop)
GATE = EVAL + """
flow fixed(now: Float, result: Text) -> Float {
  return now
}
flow other(also: Float, result: Text) -> Float {
  return also
}
"""


def gate_case(now, also):
    """A case the scorers `fixed` and `other` give these scores."""
    return {"$id": "c", "m": "crash", "now": now, "also": also}


def gated(before, after):
    """A project with a saved baseline of scores `before`, and an eval that scores `after` against it."""
    d = project(GATE)
    scorers = ["fixed", "other"]
    return d, compared(d, [gate_case(*after)], saved_eval(d, [gate_case(*before)], score=scorers), score=scorers)


def test_a_scorer_that_drops_is_found_behind_a_mean_that_rises():
    _, r = gated((0.9, 0.5), (0.8, 0.9))
    assert r.comparison.after > r.comparison.before
    assert r.regressions() == r.regressions(max_drop=0.05) == [("fixed", 0.9, 0.8)]
    assert r.regressions(max_drop=0.1) == []                           # a drop of exactly the tolerance is allowed
    _, r = gated((0.9, 0.5), (0.5, 0.5))
    assert [s for s, _, _ in r.regressions(0.1)] == [None, "fixed"]    # None: the overall mean


def test_regressions_needs_a_baseline_and_a_drop_between_0_and_1():
    d, r = gated((0.9, 0.5), (0.9, 0.5))
    for bad in (-0.1, 1.5, float("nan"), "0.1", True, None):
        with pytest.raises(api.GanymedeUsageError, match="from 0.0 to 1.0"):
            r.regressions(bad)
    with api.Project(d, mock=SCRIPT, journal=":memory:") as p:
        with pytest.raises(api.GanymedeUsageError, match="no baseline"):
            p.eval("triage", [gate_case(1.0, 1.0)], score="fixed").regressions()


def test_cli_max_drop_gates_each_scorer():
    d, _ = gated((0.9, 0.5), (0.9, 0.5))
    (d / "mock.json").write_text(json.dumps(SCRIPT), encoding="utf-8")

    def run(after, *more, baseline=("--baseline", d / "base.json")):
        (d / "cases.jsonl").write_text(json.dumps(gate_case(*after)) + "\n", encoding="utf-8")
        return gmd("eval", d / "main.gmd", "triage", "--cases", d / "cases.jsonl", "--score", "fixed", "--score",
                   "other", "--mock", d / "mock.json", "--journal", d / "j.db", *baseline, *more)

    code, out, err = run((0.8, 0.9))
    assert code == 0 and "dropped more" not in out, out + err          # opt-in: the overall mean rose
    code, out, _ = run((0.8, 0.9), "--max-drop", "0.05", "--repeat", "2")
    assert code == 1
    assert "fixed            0.900 → 0.800 (-0.100)  spread ±0.000  dropped more than 0.05" in out
    assert out.count("dropped more") == 1
    code, out, _ = run((0.89, 0.49), "--max-drop", "0.05")
    assert code == 0 and "(-0.010)" in out                             # a small drop everywhere is allowed
    assert run((0.89, 0.49))[0] == 1                                   # as before, without the option
    code, out, _ = run((0.5, 0.5), "--max-drop", "0")
    assert code == 1 and "baseline 0.700 (-0.200)  dropped more than 0\n" in out
    code, _, err = run((0.9, 0.5), "--max-drop", "2")
    assert code == 1 and "from 0.0 to 1.0" in err
    code, _, err = run((0.9, 0.5), "--max-drop", "0.1", baseline=())
    assert code == 1 and "needs a --baseline" in err


def test_cli_max_drop_with_a_baseline_without_scores_per_scorer():
    d = project(GATE)
    case = gate_case(0.8, 0.9)
    (d / "mock.json").write_text(json.dumps(SCRIPT), encoding="utf-8")
    (d / "cases.jsonl").write_text(json.dumps(case) + "\n", encoding="utf-8")
    (d / "old.json").write_text(json.dumps({"mean": 0.9, "cases": [{"index": 1, "input": case, "score": 0.9}]}),
                                encoding="utf-8")
    code, out, err = gmd("eval", d / "main.gmd", "triage", "--cases", d / "cases.jsonl", "--score", "fixed", "--mock",
                         d / "mock.json", "--journal", d / "j.db", "--baseline", d / "old.json", "--max-drop", "0.05")
    assert code == 1 and "only the overall mean was checked" in out, out + err


# ---------------------------------------------------------------- a mocked tool that fails
TOOL_FAILS = """
tool fetch(url: Text) -> Text needs [] = python "x:fetch"
agent sum(t: Text) -> Text { "Sum up {t}" }

flow get(url: Text) -> Text {
  match try fetch(url) {
    ok(v) => return v
    failed(err) => { if err.kind == tool_error { return "tool_error: " + err.message } else { return "other" } }
  }
}

flow get_raw(url: Text) -> Text {
  return fetch(url)
}
"""


def test_fail_tool_error_in_a_tool_mock_is_a_tool_error():
    r = results(TOOL_FAILS + """
test "rate limited" {
  mock fetch(url) {
    if url == "slow" { fail tool_error("timed out") }
    fail tool_error("429 rate limited: " + url)
  }
  expect get("a") == "tool_error: 429 rate limited: a"
  expect get("slow") == "tool_error: timed out"
  expect calls(fetch) == 2
}

test "uncaught" {
  mock fetch(url) { fail tool_error("503") }
  expect get_raw("a") == "x"
}

test "plain fail stays a flow failure" {
  mock fetch(url) { fail "nope" }
  expect get("a") == "other"
}
""")
    assert r["rate limited"].passed, r["rate limited"].message
    assert not r["uncaught"].passed and "503" in r["uncaught"].message
    assert r["plain fail stays a flow failure"].passed, r["plain fail stays a flow failure"].message


def test_fail_tool_error_outside_a_tool_mock_is_e102():
    assert codes(TOOL_FAILS + 'flow f() -> Text {\n  fail tool_error("x")\n}\n') == ["E102"]
    assert "E102" in codes(TOOL_FAILS + 'test "t" {\n  mock sum(t) { fail tool_error("x") }\n'
                                        '  mock fetch(u) = "a"\n  expect get("a") == "a"\n}\n')
    assert "E102" in codes(TOOL_FAILS + 'test "t" {\n  mock fetch(u) { fail tool_error("a", "b") }\n'
                                        '  expect get("a") == "a"\n}\n')
    assert "E012" in codes(TOOL_FAILS + 'test "t" {\n  mock fetch(u) { fail tool_error(1) }\n'
                                        '  expect get("a") == "a"\n}\n')


def test_a_mock_answers_by_call_number_with_calls():
    """`calls(NAME)` in NAME's own mock counts the call being answered (1 for the first), across the whole test."""
    r = results(TOOL_FAILS + """
flow retry(url: Text) -> Text {
  match try fetch(url) {
    ok(v) => return v
    failed(err) => return "retried: " + fetch(url)
  }
}

test "fails once, then answers" {
  mock fetch(url) {
    if calls(fetch) == 1 { fail tool_error("429 rate limited") }
    return "200 OK #" + text.of(calls(fetch))
  }
  expect retry("a") == "retried: 200 OK #2"
  expect retry("a") == "200 OK #3"
  expect calls(fetch) == 3
}

test "another name's count" {
  mock sum(t) = "s"
  mock fetch(url) {
    if calls(sum) == 0 { return "before" }
    return "after"
  }
  expect get("a") == "before"
}
""")
    assert r["fails once, then answers"].passed, r["fails once, then answers"].message
    assert r["another name's count"].passed, r["another name's count"].message
