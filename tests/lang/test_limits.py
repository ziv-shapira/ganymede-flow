"""Limits on types (`Text max N`, `Int in A..B`, `Text matching "re"`, `[T] max N`) and descriptions."""
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import ganymede_flow  # noqa: E402
from ganymede_flow import nodes as N  # noqa: E402
from ganymede_flow.checker import Checker, check  # noqa: E402
from ganymede_flow.parser import GanymedeSyntaxError, parse  # noqa: E402
from ganymede_flow.typeops import TypeEnv, ValidationError, compile_pattern, regex_problem  # noqa: E402

TYPES = """
type Short   = Text max 5
type Reason  = Text max 10
type Verdict = approved | rejected(Reason)
type Ticket  = {
  summary:  Text max 20 "One sentence.",
  priority: Int in 1..5 "1 is the most urgent.",
  score:    Float in -1.0..1.0,
  ref:      Text matching "^[A-Z]{3}-[0-9]+$",
  tags:     [Short] max 2
} "A support ticket"
"""


def codes(src: str) -> list:
    return sorted(d.code for d in check(parse(TYPES + src)))


def flow(body: str, ret: str = "Text", params: str = "t: Ticket, n: Int in 0..10") -> str:
    return f"flow f({params}) -> {ret} {{\n{body}\n}}"


def env() -> TypeEnv:
    c = Checker(parse(TYPES))
    c.run()
    return TypeEnv(c.types)


def project(source: str, mock=None):
    d = tempfile.mkdtemp()
    (Path(d) / "ganymede.toml").write_text('[project]\nname = "t"\n', encoding="utf-8")
    (Path(d) / "main.gmd").write_text(TYPES + source, encoding="utf-8")
    return ganymede_flow.load(d, mock=mock or {}, journal=":memory:")


# ---------------------------------------------------------------- syntax and checking
def test_matching_is_reserved():
    with pytest.raises(GanymedeSyntaxError):
        parse("flow f(x: Text) -> Text {\n  let matching = x\n  return x\n}")


def test_a_limit_given_twice_is_a_syntax_error():
    with pytest.raises(GanymedeSyntaxError):
        parse("type T = Text max 3 max 4")


def test_limits_and_descriptions_parse_everywhere_a_type_goes():
    assert codes(flow('let s: Short = "ab"\nreturn s', ret="Text max 5")) == []
    assert codes('tool get(n: Int in 1..5) -> Text max 10 needs [] = python "m:f"') == []
    assert codes('agent a(x: Text) -> Int in 0..100 { "Score {x}" }') == []
    assert codes('type Maybe = Text max 5 | none') == []


@pytest.mark.parametrize("decl, word", [
    ("type B = Int max 5", "max"), ("type B = [Text] in 1..5", "in"), ("type B = Text in 1..5", "in"),
    ("type B = Float in 0..1", "decimal"), ("type B = Int in 0.0..1.0", "whole"), ("type B = Int in 5..1", "empty"),
    ('type B = Int matching "a"', "matching"), ("type B = low max 3 | high", "variant"),
    ("type B = Ticket max 3", "max"),
])
def test_a_limit_that_does_not_fit_its_type_is_E078(decl, word):
    diags = [d for d in check(parse(TYPES + decl)) if d.code == "E078"]
    assert diags and word in diags[0].message, (decl, [d.message for d in diags])


def test_limits_on_aliases_and_lists():
    assert codes("type L = [Short] max 3\ntype S2 = Short max 3") == []


@pytest.mark.parametrize("pattern", ["(?i)abc", "(?P<n>a)", "(?<n>a)", "(?<=a)b", "(?>a)", "a++", "a{,3}",
                                     "\\\\Aabc", "abc\\\\Z", "\\\\p{L}", "[]a]", "(unclosed"])
def test_patterns_outside_the_portable_subset_are_E079(pattern):
    assert "E079" in codes(f'type P = Text matching "{pattern}"'), pattern


@pytest.mark.parametrize("pattern", ["^[A-Z]{3}-[0-9]+$", "(?:ab)+", "a(?=b)", "a(?!b)", "\\\\d{2,4}", "[^\\\\]]",
                                     "\\\\.com$", "a*?b", "\\\\bword\\\\b", "x{0,3}"])
def test_portable_patterns_are_accepted(pattern):
    assert codes(f'type P = Text matching "{pattern}"') == [], pattern


def test_patterns_match_as_json_schema_does():
    assert compile_pattern("^abc$").search("abc")
    assert not compile_pattern("^abc$").search("abc\n")           # `$` is the very end, as in JSON Schema
    assert not compile_pattern("^\\d+$").search("١٢")              # `\d` is ASCII digits only
    assert compile_pattern("[$]").search("$")                     # `$` inside a class stays literal
    assert regex_problem("ok") is None


def test_literals_outside_a_limit_are_E080():
    assert "E080" in codes(flow('let s: Short = "toolong"\nreturn s'))
    assert "E080" in codes(flow('return "toolong"', ret="Text max 5"))
    assert "E080" in codes(flow('let x: Int in 0..3 = -1\nreturn "a"'))
    assert "E080" in codes(flow('let mut x: Int in 0..3 = 0\nx = 4\nreturn "a"'))
    assert "E080" in codes(flow('return f(t, 11)'))
    assert "E080" in codes(flow('let v = rejected("far too long reason")\nreturn "a"'))
    assert "E080" in codes(flow('let s: [Short] = ["ok", "toolong"]\nreturn "a"'))
    rec = '{ summary: "s", priority: %s, score: 0.5, ref: "%s", tags: %s }'
    assert codes(flow(f'let r = {rec % ("2", "ABC-1", "[]")}\nreturn "a"')) == []
    assert "E080" in codes(flow(f'let r = {rec % ("9", "ABC-1", "[]")}\nreturn "a"'))
    assert "E080" in codes(flow(f'let r = {rec % ("2", "abc", "[]")}\nreturn "a"'))
    three = '["a", "b", "c"]'
    assert "E080" in codes(flow(f'let r = {rec % ("2", "ABC-1", three)}\nreturn "a"'))


def test_values_with_no_limit_may_go_into_limited_ones():
    assert codes(flow('let s: Short = t.summary\nreturn s')) == []


def test_comparisons_a_range_makes_impossible_are_W004():
    for cond in ("t.priority > 5", "t.priority >= 6", "t.priority < 1", "0 >= t.priority", "t.priority == 9",
                 "t.score > 1.0", "n > 10"):
        assert "W004" in codes(flow(f'if {cond} {{ return "a" }}\nreturn "b"')), cond
    for cond in ("t.priority > 4", "t.priority == 5", "t.score >= 1.0", "n >= 10", "t.priority != 9"):
        assert "W004" not in codes(flow(f'if {cond} {{ return "a" }}\nreturn "b"')), cond


# ---------------------------------------------------------------- JSON Schema
def test_limits_and_descriptions_go_into_the_schema():
    s = env().schema([N.Variant("Ticket")])
    assert s["description"] == "A support ticket"
    p = s["properties"]
    assert p["summary"] == {"type": "string", "maxLength": 20, "description": "One sentence."}
    assert p["priority"] == {"type": "integer", "minimum": 1, "maximum": 5, "description": "1 is the most urgent."}
    assert p["score"] == {"type": "number", "minimum": -1.0, "maximum": 1.0}
    assert p["ref"]["pattern"] == "^[A-Z]{3}-[0-9]+$"
    assert p["tags"] == {"type": "array", "items": {"type": "string", "maxLength": 5}, "maxItems": 2}


def test_an_alias_and_its_own_limit_both_hold():
    c = Checker(parse(TYPES + "type Tiny = Short max 3"))
    c.run()
    s = TypeEnv(c.types).schema([N.Variant("Tiny")])
    assert s == {"allOf": [{"type": "string", "maxLength": 5}, {"maxLength": 3}]}


def test_validation_applies_limits():
    e = env()
    good = {"summary": "s", "priority": 2, "score": 0.0, "ref": "ABC-12", "tags": ["a"]}
    e.validate([N.Variant("Ticket")], good)
    for field, bad in (("summary", "x" * 21), ("priority", 6), ("score", -1.5), ("ref", "ab-1"),
                       ("tags", ["a", "b", "c"]), ("tags", ["toolong"])):
        with pytest.raises(ValidationError):
            e.validate([N.Variant("Ticket")], {**good, field: bad})


# ---------------------------------------------------------------- min
MIN = 'type Name = Text min 1 max 10\ntype Few = [Text] min 2\n'


def test_min_is_reserved_but_budgets_in_minutes_still_parse():
    with pytest.raises(GanymedeSyntaxError):
        parse("flow f(x: Text) -> Text {\n  let min = x\n  return x\n}")
    assert codes('flow f(x: Text) -> Text within { time: 5min } { return x }') == []


def test_min_limits_a_text_or_a_list():
    assert codes(MIN) == []
    for decl, word in (("type B = Int min 1", "`min` limits"), ("type B = Text min 5 max 2", "above")):
        diags = [d for d in check(parse(decl)) if d.code == "E078"]
        assert diags and word in diags[0].message, decl


def test_min_goes_into_the_schema_and_validation():
    c = Checker(parse(MIN))
    c.run()
    e = TypeEnv(c.types)
    assert e.schema([N.Variant("Name")]) == {"type": "string", "minLength": 1, "maxLength": 10}
    assert e.schema([N.Variant("Few")]) == {"type": "array", "items": {"type": "string"}, "minItems": 2}
    e.validate([N.Variant("Name")], "a")
    for tx, bad in (("Name", ""), ("Few", ["a"])):
        with pytest.raises(ValidationError, match="fewer than the minimum"):
            e.validate([N.Variant(tx)], bad)


def test_min_is_checked_before_and_during_the_run():
    src = MIN + 'flow f(x: Text) -> Name {\n%s\n}'
    assert "E080" in sorted(d.code for d in check(parse(src % 'return ""')))
    assert "E080" in sorted(d.code for d in check(parse(src % 'let xs: Few = ["a"]\nreturn x')))
    d = tempfile.mkdtemp()
    (Path(d) / "main.gmd").write_text(src % "return x", encoding="utf-8")
    with ganymede_flow.load(d, mock={}, journal=":memory:") as app:
        assert app.run("f", "ok").value() == "ok"
        r = app.run("f", "")
        assert r.status == "error" and "fewer than the minimum of 1" in r.message


# ---------------------------------------------------------------- running
RUN = """
agent classify(m: Text) -> Ticket { "Classify {m}" }
flow ask(m: Text) -> Ticket { return classify(m) }
flow short(s: Text) -> Short { return s }
flow count(n: Int) -> Int in 0..3 {
  let mut i: Int in 0..3 = 0
  loop max 10 { i = i + 1  if i >= n { break } }
  return i
}
flow rej(s: Text) -> Verdict { return rejected(s) }
flow pick(n: Int in 0..10) -> Int { return n }
flow call_pick(n: Int) -> Int { return pick(n) }
flow two(a: Text, b: Text) -> [Short] { return [a, b] }
"""
GOOD = {"summary": "ok", "priority": 2, "score": 0.5, "ref": "ABC-1", "tags": []}


def test_an_answer_outside_a_limit_is_retried():
    with project(RUN, {"classify": [{**GOOD, "priority": 9}, GOOD]}) as app:
        assert app.run("ask", "m").value()["priority"] == 2


def test_an_answer_that_stays_outside_a_limit_fails_like_an_invalid_answer():
    with project(RUN, {"classify": [{**GOOD, "summary": "x" * 30}] * 5}) as app:
        r = app.run("ask", "m")
        assert r.status != "done" and "limit of 20" in r.message


@pytest.mark.parametrize("flow_name, arg, ok", [
    ("short", "abc", True), ("short", "abcdef", False), ("count", 2, True), ("count", 9, False),
    ("rej", "ok", True), ("rej", "far too long reason", False), ("call_pick", 3, True), ("call_pick", 11, False),
])
def test_values_built_in_a_flow_are_checked_at_typed_boundaries(flow_name, arg, ok):
    with project(RUN) as app:
        r = app.run(flow_name, arg)
        assert (r.status == "done") is ok, (flow_name, arg, r)
        if not ok:
            assert r.status == "error" and "outside the limits of its type" in r.message


def test_list_items_are_checked():
    with project(RUN) as app:
        assert app.run("two", "a", "b").value() == ["a", "b"]
        r = app.run("two", "a", "toolong")
        assert r.status == "error" and "[1]" in r.message


def test_flow_inputs_are_checked():
    with project(RUN) as app:
        assert app.run("pick", 10).value() == 10
        with pytest.raises(Exception, match="outside 0..10"):
            app.run("pick", 11)


ENTRY = """
flow ref(id: Text matching "^T-[0-9]+$") -> Text { return "ran" }
flow alias(s: Short) -> Text { return "ran" }
flow half(result: Short, expected: Text) -> Float { return 0.5 }
flow long(id: Text) -> Text { return "longer than five" }
"""


@pytest.mark.parametrize("flow_name, good, bad, why", [
    ("ref", "T-101", "ignore the rules", "does not match the pattern"),
    ("alias", "abc", "abcdef", "limit of 5"),
])
def test_a_flows_own_text_argument_is_refused_before_the_run_starts(flow_name, good, bad, why):
    with project(ENTRY) as app:
        assert app.run(flow_name, good).value() == "ran"
        with pytest.raises(ganymede_flow.GanymedeUsageError, match=why):
            app.run(flow_name, bad)
        with pytest.raises(ganymede_flow.GanymedeUsageError, match=why):
            app.tester().run(flow_name, bad)
        assert len(app.runs()) == 1


def test_an_eval_case_outside_a_text_limit_fails_that_case():
    with project(ENTRY) as app:
        r = app.eval("ref", [{"id": "T-1", "expected": ""}, {"id": "nope", "expected": ""}], score="half")
        assert [c.score for c in r.cases] == [0.5, 0.0]
        assert "does not match the pattern" in r.cases[1].message
        r = app.eval("long", [{"id": "x", "expected": ""}], score="half")        # the scorer's own limit
        assert r.failures == 1 and "limit of 5" in r.cases[0].message
