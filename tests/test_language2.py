"""Language 2: `and` / `or` / `not`, ordering comparisons, `( )`, `try`, `human.review`, and that language 1 is
untouched by any of it."""
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import ganymede_flow  # noqa: E402
from ganymede_flow.checker import check  # noqa: E402
from ganymede_flow.journal import Journal  # noqa: E402
from ganymede_flow.parser import GanymedeSyntaxError, parse  # noqa: E402


def codes(src: str, language: str = "2") -> list:
    return sorted(d.code for d in check(parse(src, language), language))


def flow(body: str, ret: str = "Bool", params: str = "n: Int, x: Float, b: Bool, t: Text") -> str:
    return f"flow f({params}) -> {ret} {{\n{body}\n}}"


# ---------------------------------------------------------------- versions
def test_language_1_still_accepts_the_new_words_as_names():
    src = 'flow f(and: Text) -> Text {\n  let or = and\n  let not = or\n  let try = not\n  return try\n}'
    assert codes(src, "1") == []


@pytest.mark.parametrize("word", ["and", "or", "not", "try"])
def test_language_2_reserves_them(word):
    with pytest.raises(GanymedeSyntaxError):
        parse(f"flow f(x: Text) -> Text {{\n  let {word} = x\n  return x\n}}", "2")


def test_language_1_has_none_of_the_new_syntax():
    for expr in ("n < 2", "b and b", "not b", "(b)"):
        with pytest.raises(GanymedeSyntaxError):
            parse(flow(f"return {expr}"), "1")


def test_a_language_1_program_means_the_same_in_language_2():
    src = flow('if t == "a" { return true }\nreturn b != false')
    assert codes(src, "1") == codes(src, "2") == []


# ---------------------------------------------------------------- operators
def test_boolean_and_ordering_operators_check():
    for expr in ("b and b", "b or not b", "not (n < 2)", "n <= 2 and x > 0.5", "x >= 1.0 or n != 3",
                 '(t == "a" or t == "b") and not b', "n < 2 == b"):
        assert codes(flow(f"return {expr}")) == [], expr


def test_operands_of_and_or_not_must_be_bools():
    for expr in ("b and n", "t or b", "not t", "not n"):
        assert "E072" in codes(flow(f"return {expr}")), expr


def test_ordering_compares_two_ints_or_two_floats():
    for expr in ("n < x", "x > 1", "t < t", "b <= b"):
        assert "E073" in codes(flow(f"return {expr}")), expr
    assert codes(flow("return x > 0.8")) == []


def test_not_binds_looser_than_a_comparison():
    (f,) = parse(flow("return not n < 2"), "2").decls
    assert type(f.body[0].value).__name__ == "Not"


def project(source: str, mock=None, journal=":memory:"):
    d = tempfile.mkdtemp()
    (Path(d) / "ganymede.toml").write_text('[project]\nname = "t"\nlanguage = "2"\n', encoding="utf-8")
    (Path(d) / "main.gmd").write_text(source, encoding="utf-8")
    return ganymede_flow.load(d, mock=mock or {}, journal=journal)


def test_operators_run():
    src = """
flow f(n: Int, x: Float) -> Bool { return (n > 2 and x <= 0.5) or not (n != 7) }
flow count(n: Int) -> Int {
  let mut seen: [Int] = []
  loop max 10 {
    if not (list.len(seen) < n) { return list.len(seen) }
    seen = list.append(seen, 0)
  }
  return list.len(seen)
}
"""
    with project(src) as app:
        for args, expected in (((3, 0.5), True), ((3, 0.6), False), ((7, 9.0), True), ((1, 0.0), False)):
            assert app.run("f", *args).value() is expected, args
        assert app.run("count", 4).value() == 4


def test_and_or_short_circuit():
    """The right side of `and`/`or` only runs (and only calls its agent) when it decides the result."""
    src = """
agent judge(t: Text) -> Bool { "Is {t} fine?" }
flow f(skip: Bool, t: Text) -> Bool { return skip or judge(t) }
"""
    from ganymede_flow.providers import MockProvider
    provider = MockProvider({"judge": [True]})
    d = tempfile.mkdtemp()
    (Path(d) / "ganymede.toml").write_text('[project]\nlanguage = "2"\n', encoding="utf-8")
    (Path(d) / "main.gmd").write_text(src, encoding="utf-8")
    with ganymede_flow.load(d, provider=provider, journal=":memory:") as app:
        assert app.run("f", True, "x").value() is True
        assert provider.calls == []
        assert app.run("f", False, "x").value() is True
        assert len(provider.calls) == 1


# ---------------------------------------------------------------- try
TRY = """
type Ticket = { urgency: routine | urgent }
agent classify(m: Text) -> Ticket { "Classify {m}" }
flow strict(m: Text) -> Text { fail "no" }
flow f(m: Text) -> Text {
  match try classify(m) {
    ok(t)       => { match t.urgency { urgent => return "urgent"  routine => return "routine" } }
    failed(err) => { match err.kind {
      invalid_answer => return "invalid"
      _              => return err.message
    } }
  }
}
"""


def test_try_types_its_result():
    good = TRY
    assert codes(good) == []
    missing = good.replace("    failed(err) => {", "    _failed(err) => {")
    assert "E017" in codes(missing)
    no_failed_arm = """
agent a(m: Text) -> Text { "{m}" }
flow f(m: Text) -> Text { match try a(m) { ok(x) => return x } }
"""
    assert "E013" in codes(no_failed_arm)
    wrong_payload = """
agent a(m: Text) -> Int { "{m}" }
flow f(m: Text) -> Text { match try a(m) { ok(x) => return x  failed(e) => return e.message } }
"""
    assert "E012" in codes(wrong_payload)


def test_try_needs_something_that_can_fail():
    assert "E071" in codes(flow("let r = try list.len([1])\nreturn true"))
    assert "E071" in codes(flow("let r = try human.review(t)\nreturn true"))
    assert "E001" in codes(flow("let r = try nope(t)\nreturn true"))


def test_error_is_built_in_in_language_2_only():
    src = "type Error = { why: Text }\nflow f(x: Text) -> Text { return x }"
    assert codes(src, "1") == []
    assert "E003" in codes(src, "2")


def test_try_catches_an_invalid_answer():
    with project(TRY, {"classify": ["not json at all"]}) as app:
        assert app.run("f", "help").value() == "invalid"
    with project(TRY, {"classify": [{"urgency": "urgent"}]}) as app:
        assert app.run("f", "help").value() == "urgent"


KINDS = """
flow inner(m: Text) -> Text { fail "inner gave up" }
flow approver(m: Text) -> Text {
  await human.approve(m)
  return m
}
flow f(m: Text) -> Text {
  match try inner(m) {
    ok(x) => return x
    failed(e) => { if e.kind == flow_failed { return e.message } else { fail "wrong kind" } }
  }
}
flow g(m: Text) -> Text {
  match try approver(m) {
    ok(x) => return x
    failed(e) => { if e.kind == declined { return "declined" } else { fail "wrong kind" } }
  }
}
"""


def test_try_reports_the_kind_of_failure():
    with project(KINDS) as app:
        assert app.run("f", "x").value() == "inner gave up"
        r = app.run("g", "x")
        assert r.suspended
        assert app.resume(r.run_id, approve=False).value() == "declined"


def test_try_does_not_catch_a_budget_breach():
    src = """
agent a(m: Text) -> Text { "{m}" }
flow f(m: Text) -> Text within { calls: 1 } {
  let one = a(m)
  match try a(m) { ok(x) => return x  failed(e) => return "caught" }
}
"""
    with project(src, {"a": ["hi"]}) as app:
        r = app.run("f", "x")
        assert r.status == "failed" and "budget" in r.message


def test_a_caught_failure_is_journaled_and_replayed_on_resume():
    src = """
type T = { v: Int }
agent a(m: Text) -> T { "{m}" }
flow f(m: Text) -> Text {
  let r = try a(m)
  let verdict = human.review(m)
  match r {
    ok(t) => return "ok"
    failed(e) => { match verdict { approved => return e.message  rejected(why) => return why } }
  }
}
"""
    d = tempfile.mkdtemp()
    jp = str(Path(d) / "j.db")
    with project(src, {"a": ["garbage"]}, journal=jp) as app:
        r = app.run("f", "x")
        assert r.suspended
        steps = app.journal.steps(r.run_id)
        assert [s["status"] for s in steps if s["sub"] == 0] == ["caught", "pending"]
    # a different script now: had the step been re-run, `a` would succeed and the flow would return "ok"
    with project(src, {"a": [{"v": 1}]}, journal=jp) as app:
        done = app.resume(r.run_id, approve=False, reason="try again")
        assert done.value() == "try again" and done.replayed >= 1


# ---------------------------------------------------------------- human.review
REVIEW = """
agent writer(spec: Text, feedback: Text) -> Text { "Write {spec}. Feedback: {feedback}" }
flow write_doc(spec: Text) -> Text within { calls: 20 } {
  let mut feedback = ""
  loop max 3 {
    let draft = writer(spec, feedback)
    match await human.review(draft) {
      approved       => return draft
      rejected(note) => feedback = note
    }
  }
  fail "not approved after 3 rounds"
}
"""


def test_human_review_checks():
    assert codes(REVIEW) == []
    assert "E014" in codes(flow("let r = human.review(t, t)\nreturn true"))
    v1 = 'flow f(t: Text) -> Text {\n  let r = human.review(t)\n  return t\n}'
    assert "E001" in codes(v1, "1")                                # language 1 has no human.review


def test_the_revise_loop_takes_a_reason_and_continues():
    d = tempfile.mkdtemp()
    jp = str(Path(d) / "j.db")
    script = {"writer": ["draft one", "draft two"]}
    with project(REVIEW, script, journal=jp) as app:
        r = app.run("write_doc", "a memo")
        assert r.suspended and r.awaiting["asking"] == "draft one"
        r = app.resume(r.run_id, approve=False, reason="shorter, please")
        assert r.suspended and r.awaiting["asking"] == "draft two"
        done = app.resume(r.run_id, approve=True)
        assert done.value() == "draft two"
        steps = [s for s in app.journal.steps(r.run_id) if s["kind"] == "human"]
        assert [s["name"] for s in steps] == ["human.review", "human.review"]
        assert '"reason":"shorter, please"' in steps[0]["output"]


def test_the_reason_reaches_the_next_prompt():
    from ganymede_flow.providers import MockProvider
    provider = MockProvider({"writer": ["draft one", "draft two"]})
    d = tempfile.mkdtemp()
    (Path(d) / "ganymede.toml").write_text('[project]\nlanguage = "2"\n', encoding="utf-8")
    (Path(d) / "main.gmd").write_text(REVIEW, encoding="utf-8")
    with ganymede_flow.load(d, provider=provider, journal=str(Path(d) / "j.db")) as app:
        r = app.run("write_doc", "a memo")
        app.resume(r.run_id, approve=False, reason="cite the policy")
    assert "cite the policy" in provider.calls[-1]["messages"][0]["content"]


def test_estimate_counts_calls_inside_the_new_expressions():
    src = """
agent a(m: Text) -> Bool { "{m}" }
flow f(m: Text) -> Bool { return a(m) and not a(m) }
flow g(m: Text) -> Bool { match try a(m) { ok(x) => return x  failed(e) => return false } }
"""
    with project(src) as app:
        assert app.estimate("f")["calls"] == 2 * app.estimate("g")["calls"] > 0


def test_journal_statuses_survive_reopening():
    with Journal(":memory:") as j:
        j.create_run("r", "f", {}, "src", None, [], language="2")
        j.begin("r", "0", "agent", "a", "f", "h", {})
        j.mark_caught("r", "0", {"kind": "invalid_answer", "message": "m"})
        assert j.get_step("r", "0")["status"] == "caught"
