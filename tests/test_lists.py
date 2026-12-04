"""Lists in language 1: literals, `[A | B]` types, `xs[i]`, `let x: T`, `for x in xs max N`, and the list.*
built-ins (docs/language.md)."""
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

pytest.importorskip("lark")

import ganymede_flow  # noqa: E402
from ganymede_flow import nodes as N  # noqa: E402
from ganymede_flow.checker import Checker, check  # noqa: E402
from ganymede_flow.estimate import Estimator  # noqa: E402
from ganymede_flow.parser import GanymedeSyntaxError, parse  # noqa: E402

HEAD = """
type Ticket = routine | urgent
tool notify(who: [Text]) -> Int needs [] = python "m:f"
tool triage(t: [Ticket]) -> Text needs [] = python "m:f"
"""


def codes(body: str, ret: str = "Text") -> list:
    return sorted(d.code for d in check(parse(HEAD + f"flow f(x: Text) -> {ret} {{\n{body}\n}}")))


def run(src: str, flow: str, *args):
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "lists.gmd"
        p.write_text(src, encoding="utf-8")
        return ganymede_flow.run(p, flow, *args, journal=":memory:", mock={})


# ---------- checking ----------
def test_literals_fit_list_types_by_their_items():
    assert codes('let n = notify(["a", x])\nreturn x') == []
    assert codes('let n = notify([])\nreturn x') == []                         # [] fits every list type
    assert codes('let t = triage([routine])\nreturn t') == []                  # [routine] fits [Ticket]
    assert "E012" in codes('let n = notify([1])\nreturn x')
    assert "E012" in codes('let n = notify(x)\nreturn x')


def test_aliases_inside_list_types_are_the_same_type():
    src = HEAD + 'type Kind = urgent | routine\nflow g(ts: [Kind]) -> Text { return triage(ts) }'
    assert [d.code for d in check(parse(src))] == []


def test_let_with_a_declared_type():
    assert codes('let mut seen: [Text] = []\nseen = list.append(seen, x)\nreturn x') == []
    assert "E012" in codes('let mut seen = []\nseen = list.append(seen, x)\nreturn x')    # [] is too narrow
    assert "E012" in codes('let n: Int = x\nreturn x')
    assert "E002" in codes('let n: Nope = x\nreturn x')


def test_for_binds_each_item_with_its_type():
    assert codes('for t in [routine, urgent] max 2 { let r = triage([t]) }\nreturn x') == []
    assert "E012" in codes('for s in ["a"] max 2 { let r = triage([s]) }\nreturn x')
    assert "E012" in codes('for c in x max 2 { }\nreturn x')                # not a list
    assert "E001" in codes('for t in ["a"] max 2 { }\nreturn t')            # `t` is gone after the body


def test_for_needs_a_bound():
    with pytest.raises(GanymedeSyntaxError) as e:
        parse('flow f(x: Text) -> Text {\n  for t in ["a"] { }\n  return x\n}')
    assert e.value.diag.code == "E020"


def test_a_for_never_counts_as_ending_the_flow():
    assert "E068" in codes('for t in ["a"] max 1 { return x }')
    assert "E068" not in codes('for t in ["a"] max 1 { return x }\nfail "empty"')


def test_indexing_is_type_checked():
    assert codes('return ["a", x][1]') == []
    assert codes('let xs = [["a"], [x]]\nreturn xs[0][1]') == []
    assert "E012" in codes('return ["a"]["0"]')                             # the index is an Int
    assert "E012" in codes('return x[0]')                                   # only a list can be indexed
    assert "E012" in codes('let n: Int = ["a"][0]\nreturn x')               # the item type is Text


def test_fields_after_an_index():
    rec = 'type Person = { name: Text, age: Int }\ntool people(x: Text) -> [Person] needs [] = python "m:f"\n'
    src = rec + 'flow f(x: Text) -> Text {\n  return people(x)[0].name\n}'
    assert [d.code for d in check(parse(HEAD + src))] == []
    bad = rec + 'flow f(x: Text) -> Text {\n  return people(x)[0].nmae\n}'
    assert "E018" in [d.code for d in check(parse(HEAD + bad))]


def test_a_statement_on_its_own_must_be_a_call():
    with pytest.raises(GanymedeSyntaxError):
        parse('flow f(x: Text) -> Text {\n  x\n  return x\n}')
    # whitespace is insignificant, so a `[` on the next line indexes what came before (one reading only)
    prog = parse('flow f(x: Text) -> Text {\n  let y = x\n  ["a"]\n  return x\n}')
    assert isinstance(prog.decls[0].body[0].value, N.Index) and len(prog.decls[0].body) == 2


def test_unions_inside_list_types():
    src = HEAD + ('tool levels(x: Text) -> [low | high] needs [] = python "m:f"\n'
                  'type Level = low | high\n'
                  'flow g(x: Text) -> [Level] { return levels(x) }\n'
                  'flow h(x: Text) -> [low | high] { return [low, low] }\n'
                  'flow i(x: Text) -> [Text | Int] { return ["a", 1] }\n')
    assert [d.code for d in check(parse(src))] == []
    bad = HEAD + 'type Level = low | high\nflow g(x: Text) -> [low] { return [low, high] }'
    assert "E012" in [d.code for d in check(parse(bad))]
    assert "E002" in [d.code for d in check(parse(HEAD + 'flow g(x: Text) -> [Nope | Text] { return [] }'))]


def test_union_list_items_are_validated_and_described_to_the_model():
    from ganymede_flow.typeops import TypeEnv, ValidationError
    from ganymede_flow import nodes as N
    env, tx = TypeEnv({}), [N.Variant("[low | high]")]
    assert env.schema(tx) == {"type": "array", "items": {"type": "string", "enum": ["low", "high"]}}
    assert [v.name for v in env.validate(tx, ["low", "high"])] == ["low", "high"]
    with pytest.raises(ValidationError):
        env.validate(tx, ["medium"])
    mixed = [N.Variant("[Text | Int]")]
    assert env.validate(mixed, ["a", 2]) == ["a", 2]                  # Texts and numbers are written as themselves
    assert env.validate(mixed, [{"variant": "Text", "value": "a"}, {"variant": "Int", "value": 2}]) == ["a", 2]
    assert env.schema(mixed)["items"] == {"anyOf": [{"type": "string"}, {"type": "integer"}]}


def test_builtins_are_type_checked():
    assert codes('let n: Int = list.len(["a"])\nreturn x') == []
    assert codes('if list.contains(["a"], x) { return x }\nreturn x') == []
    assert "E012" in codes('let n = list.len(x)\nreturn x')                 # the first argument is a list
    assert "E014" in codes('let n = list.len()\nreturn x')
    assert "W004" in codes('if list.contains(["a"], 1) { return x }\nreturn x')
    assert "E012" in codes('let n = notify(list.append(["a"], 1))\nreturn x')   # [Int | Text] is not [Text]


def test_builtin_names_cannot_be_declared():
    src = 'tool list.len(x: Text) -> Int needs [] = python "m:f"\nflow f(x: Text) -> Int { return 1 }'
    assert "E003" in [d.code for d in check(parse(src))]


def test_lists_compare_without_a_false_warning():
    assert codes('if [x] == [] { return x }\nreturn x') == []


# ---------- running ----------
SRC = """
type Ticket = routine | urgent
flow count(x: Text) -> Int {
  let mut out: [Text] = []
  for w in ["a", x, "c"] max 5 {
    if w != "skip" { out = list.append(out, w) }
  }
  return list.len(out)
}
flow second(x: Text) -> Text { return ["a", x, "c"][1] }
flow has(x: Text) -> Bool { return list.contains([routine, urgent], urgent) }
flow over(x: Text) -> Int {
  for w in ["a", "b", "c"] max 2 { }
  return 0
}
flow out_of_range(x: Text) -> Text { return [x][3] }
flow lists(x: Text) -> [Text] { return list.append([x], "z") }
"""


def test_for_and_builtins_run():
    assert run(SRC, "count", "b") == 3
    assert run(SRC, "count", "skip") == 2
    assert run(SRC, "second", "b") == "b"
    assert run(SRC, "has", "b") is True
    assert run(SRC, "lists", "a") == ["a", "z"]


@pytest.mark.parametrize("flow, message", [("over", "3 items, more than 2"),
                                           ("out_of_range", "index 3 is out of range")])
def test_runtime_list_errors_fail_the_run_clearly(flow, message):
    with pytest.raises(ganymede_flow.RunFailed) as e:
        run(SRC, flow, "a")
    assert message in str(e.value)


def test_estimate_counts_max_iterations_and_calls_in_the_list():
    src = ('agent a(x: Text) -> Text { "{x}" }\n'
           'flow f(x: Text) -> Text { for w in [a(x)] max 4 { let r = a(w) }\nreturn x }')
    chk = Checker(parse(src))
    assert [d for d in chk.run() if d.is_error] == []
    assert Estimator(chk).flow(chk.callables["f"], cap=False).calls == 1 + 4   # one call building the list, 4 items
