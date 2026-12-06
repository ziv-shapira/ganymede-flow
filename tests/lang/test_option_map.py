"""Optional values (`T?`, which is `T | none`) and maps (`[Text: T]`): syntax, checking, the `map.` helpers, the
JSON a model sees and gives, and run-time behaviour."""
import json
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
from ganymede_flow.typeops import TypeEnv, ValidationError  # noqa: E402
from ganymede_flow.values import Variant, to_jsonable  # noqa: E402


def codes(src: str) -> list:
    return [d.code for d in check(parse(src)) if d.is_error]


def flow(body: str, sig: str = "() -> Int", types: str = "") -> list:
    return codes(f"{types}\nflow f{sig} {{\n{body}\n}}")


def tenv(src: str = "") -> TypeEnv:
    c = Checker(parse(src))
    c.run()
    return TypeEnv(c.types)


def app(source: str, mock=None):
    d = Path(tempfile.mkdtemp())
    (d / "main.gmd").write_text(source, encoding="utf-8")
    return ganymede_flow.load(d, mock=mock or {})


# ---------------------------------------------------------------- syntax
def test_optional_is_a_union_with_none():
    p = parse('type C = { phone: Text? max 20, tags: [Text?], seen: [Text]?, n: Int? | low }')
    f = p.decls[0].fields
    assert [v.name for v in f["phone"]] == ["Text", "none"] and f["phone"][0].limits.max == 20
    assert [v.name for v in f["tags"]] == ["[Text | none]"]
    assert [v.name for v in f["seen"]] == ["[Text]", "none"]
    assert [v.name for v in f["n"]] == ["Int", "none", "low"]
    assert [v.name for v in parse("type T = Text? | none").decls[0].variants] == ["Text", "none"]   # once


def test_a_payload_cannot_be_optional():
    with pytest.raises(GanymedeSyntaxError, match="payload cannot be optional"):
        parse("type R = found(Text?) | missing")


def test_map_types_and_literals_parse():
    p = parse('type S = [Text: Int | none]\nflow f() -> [Text: Int] {\n  let e: [Text: Int] = [:]\n'
              '  return ["a": 1, "b": 2]\n}')
    assert p.decls[0].variants[0].name == "[Text: Int | none]"
    ret = p.decls[1].body[1].value
    assert isinstance(ret, N.MapLit) and [k.value for k in ret.keys] == ["a", "b"]
    assert p.decls[1].body[0].value.keys == []


def test_map_keys_are_text():
    with pytest.raises(GanymedeSyntaxError, match="keys are Text"):
        parse("type S = [Int: Text]")


# ---------------------------------------------------------------- checking optionals
def test_none_and_values_fit_an_optional_but_it_does_not_fit_its_type():
    assert flow('let a: Text? = "x"\nlet b: Text? = none\nreturn 1') == []
    assert flow('let a: Text? = none\nlet b: Text = a\nreturn 1') == ["E012"]


def test_some_binds_the_value_without_none():
    ok = 'match x {\n  none => return "-"\n  some(t) => return t + "!"\n}'
    assert flow(ok, "(x: Text?) -> Text") == []
    assert flow('match x {\n  none => return "-"\n  Text(t) => return t + "!"\n}', "(x: Text?) -> Text") == []
    assert flow('match x {\n  some(t) => return t\n}', "(x: Text?) -> Text") == ["E013"]       # none is missing
    assert flow('match x {\n  some(t) => return t\n  _ => return "-"\n}', "(x: Text) -> Text") == ["E017"]


def test_an_arm_after_some_never_runs():
    src = 'flow f(x: Text?) -> Text {\n  match x {\n    some(t) => return t\n    Text(t) => return t\n' \
          '    none => return "-"\n  }\n}'
    assert "W005" in [d.code for d in check(parse(src))]


def test_some_and_none_with_a_payload_cannot_be_declared():
    assert codes("type T = some | other") == ["E003"]
    assert codes("type T = none(Text) | other") == ["E003"]
    assert codes("type T = Text | none") == []                     # what `Text?` means


def test_an_optional_record_field_is_matched():
    src = 'type C = { name: Text, phone: Text? }\nflow f(c: C) -> Text {\n  match c.phone {\n' \
          '    none => return c.name\n    some(p) => return p\n  }\n}'
    assert codes(src) == []


# ---------------------------------------------------------------- checking maps
def test_map_literals_take_their_values_type():
    assert flow('let m: [Text: Int] = ["a": 1]\nlet e: [Text: Int] = [:]\nreturn 1') == []
    assert flow('let m: [Text: Int | none] = ["a": 1, "b": none]\nreturn 1') == []
    assert flow('let m: [Text: Int] = ["a": "x"]\nreturn 1') == ["E012"]
    assert flow('let m = [1: 2]\nreturn 1') == ["E012"]                      # keys are Text
    assert flow('let m = ["a": 1, "a": 2]\nreturn 1') == ["E075"]
    assert flow('let m: [Text: Int] = [1, 2]\nreturn 1') == ["E012"]        # a list is not a map


def test_a_map_is_not_indexed():
    assert flow('let m = ["a": 1]\nreturn m["a"]') == ["E012"]


def test_map_helpers_are_typed():
    assert flow('let m = ["a": 1]\nreturn map.get_or(m, "a", 0) + map.len(m)') == []
    assert flow('let m = ["a": 1]\nreturn map.get(m, "a")') == ["E012"]       # Int? is not an Int
    assert flow('let m = ["a": 1]\nreturn map.get(m, "a")', "() -> Int?") == []
    assert set(flow('let m = ["a": 1]\nreturn map.get_or(m, "a", "zero")', "() -> Int")) == {"E012"}
    assert flow('return map.len([1, 2])') == ["E012"]
    assert flow('let m = ["a": 1]\nreturn map.len(map.set(m, 2, 3))') == ["E012"]          # a Text key
    assert flow('let m = ["a": 1]\nlet ks: [Text] = map.keys(m)\nlet vs: [Int] = map.values(m)\n'
                'let r: [Text: Int] = map.remove(m, "a")\nif map.has(r, "a") { return 1 }\nreturn 0') == []
    assert flow('let m = ["a": 1]\nlet n: [Text: Int] = map.set(m, "b", "x")\nreturn 1') == ["E012"]
    assert flow('return map.get(["a": 1])') == ["E014"]


def test_a_union_cannot_hold_a_map_and_a_record():
    assert codes("type R = { a: Int }\ntype U = [Text: Int] | R") == ["E100"]
    assert codes("type R = { a: Int }\ntype U = { xs: [[Text: Int] | R] }") == ["E100"]
    assert codes("type R = { a: Int }\ntype U = [Text: Int] | found(R)") == []


# ---------------------------------------------------------------- JSON
def test_an_optional_is_the_value_or_null():
    env, tx = tenv(), [N.Variant("Text"), N.Variant("none")]
    assert env.schema(tx) == {"anyOf": [{"type": "string"}, {"type": "null"}]}
    assert env.validate(tx, "a") == "a"
    assert env.validate(tx, None) == Variant("none")
    assert env.validate(tx, {"variant": "Text", "value": "a"}) == "a"           # the tagged form is accepted
    with pytest.raises(ValidationError, match="expected a Text or null"):
        env.validate(tx, 3)
    assert to_jsonable(Variant("none")) is None


def test_an_enum_with_none_is_a_name_or_null():
    env, tx = tenv(), [N.Variant("low"), N.Variant("high"), N.Variant("none")]
    assert env.schema(tx) == {"anyOf": [{"type": "string", "enum": ["low", "high"]}, {"type": "null"}]}
    assert env.validate(tx, None) == Variant("none") and env.validate(tx, "low") == Variant("low")


def test_an_optional_field_may_be_left_out():
    env = tenv("type C = { name: Text, phone: Text? }")
    s = env.schema([N.Variant("C")])
    assert s["required"] == ["name"]
    assert env.validate([N.Variant("C")], {"name": "A"}) == {"name": "A", "phone": Variant("none")}
    assert env.validate([N.Variant("C")], {"name": "A", "phone": None})["phone"] == Variant("none")
    with pytest.raises(ValidationError, match="missing field `name`"):
        env.validate([N.Variant("C")], {"phone": "1"})


def test_an_optional_record_is_the_object_or_null():
    env = tenv("type C = { name: Text }\ntype D = { id: Int }")
    tx = [N.Variant("C"), N.Variant("none")]
    assert env.schema(tx)["anyOf"][1] == {"type": "null"} and env.schema(tx)["anyOf"][0]["type"] == "object"
    assert env.validate(tx, {"name": "A"}) == {"name": "A"}
    assert env.validate(tx, {"variant": "C", "value": {"name": "A"}}) == {"name": "A"}
    two = [N.Variant("C"), N.Variant("D"), N.Variant("none")]                  # two records: tagged
    assert env.validate(two, {"variant": "D", "value": {"id": 1}}) == Variant("D", {"id": 1})
    assert env.validate(two, None) == Variant("none")


def test_plain_values_and_bare_variants_in_a_union():
    env, tx = tenv("type P = Text | Int | pending"), [N.Variant("P")]
    assert env.schema(tx) == {"anyOf": [{"type": "string"}, {"type": "integer"},
                                        {"type": "string", "enum": ["pending"]}]}
    assert env.validate(tx, "x") == "x" and env.validate(tx, 3) == 3
    assert env.validate(tx, "pending") == Variant("pending")                  # the variant wins
    with pytest.raises(ValidationError, match='expected a Text or a Int or "pending"'):
        env.validate(tx, True)


def test_maps_in_json():
    env, tx = tenv("type Short = Text max 3"), [N.Variant("[Text: Short | none]")]
    assert env.schema(tx) == {"type": "object", "additionalProperties": {
        "anyOf": [{"type": "string", "maxLength": 3}, {"type": "null"}]}}
    assert env.validate(tx, {"a": "x", "b": None}) == {"a": "x", "b": Variant("none")}
    with pytest.raises(ValidationError, match=r'\$\["a"\].*more than the limit'):
        env.validate(tx, {"a": "long"})
    with pytest.raises(ValidationError, match="expected a map"):
        env.validate(tx, ["a"])


# ---------------------------------------------------------------- running
SOURCE = '''
type Contact = { name: Text, phone: Text? }
agent find(q: Text) -> Contact? { "Find {q}" }
agent nick(q: Text) -> Text? { "Nickname of {q}" }

flow maybe(s: Bool) -> Text? {
  if s { return "a" }
  return none
}
flow show(s: Bool) -> Text {
  match maybe(s) {
    none => return "-"
    some(t) => return "got " + t
  }
}
flow show_typed(s: Bool) -> Text {
  match maybe(s) {
    none => return "-"
    Text(t) => return "text " + t
  }
}
flow is_none(s: Bool) -> Bool {
  return maybe(s) == none
}
flow phone(q: Text) -> Text {
  match find(q) {
    none => return "nobody"
    Contact(c) => match c.phone {
      none => return c.name + " has no phone"
      some(p) => return c.name + ": " + p
    }
  }
}
flow contact(q: Text) -> Contact? {
  return find(q)
}
flow nickname(q: Text) -> Text {
  match nick(q) {
    none => return q
    some(n) => return n
  }
}
flow tally(words: [Text]) -> [Text: Int] {
  let mut m: [Text: Int] = [:]
  for w in words max 100 {
    m = map.set(m, w, map.get_or(m, w, 0) + 1)
  }
  return m
}
flow lookup(m: [Text: Int], k: Text) -> Int? {
  return map.get(m, k)
}
flow edit() -> [Text] {
  let m = ["b": 1, "a": 2]
  let n = map.remove(map.set(map.set(m, "c", 3), "b", 9), "a")
  return list.concat(map.keys(n), [text.of(map.len(n)), text.of(map.has(n, "a")), text.of(map.values(n)[0])])
}
flow same() -> Bool {
  return ["a": 1, "b": 2] == ["b": 2, "a": 1]
}
flow missing() -> [Text: Int?] {
  return ["a": 1, "b": none]
}
'''


def test_a_flow_returns_and_matches_optionals():
    with app(SOURCE) as a:
        assert a.run("maybe", True).value() == "a"
        assert a.run("maybe", False).value() is None
        assert a.run("show", True).value() == "got a" and a.run("show", False).value() == "-"
        assert a.run("show_typed", True).value() == "text a"
        assert a.run("is_none", False).value() is True and a.run("is_none", True).value() is False


def test_agent_answers_with_optionals():
    answers = {"find": [{"name": "Ann"}, {"name": "Bo", "phone": "123"}, None,
                        {"variant": "Contact", "value": {"name": "Cy", "phone": None}}]}
    for expected in ("Ann has no phone", "Bo: 123", "nobody", "Cy has no phone"):
        with app(SOURCE, {"find": [answers["find"].pop(0)]}) as a:
            assert a.run("phone", "x").value() == expected
    with app(SOURCE, {"find": [{"name": "Ann"}]}) as a:
        assert a.run("contact", "x").value() == {"name": "Ann", "phone": None}
    with app(SOURCE, {"nick": ['"Annie"']}) as a:
        assert a.run("nickname", "Ann").value() == "Annie"
    with app(SOURCE, {"nick": ["null"]}) as a:
        assert a.run("nickname", "Ann").value() == "Ann"


def test_the_model_is_told_the_optional_field_may_be_left_out():
    from ganymede_flow.providers import MockProvider
    mock = MockProvider({"find": [{"name": "Ann"}]})
    d = Path(tempfile.mkdtemp())
    (d / "main.gmd").write_text(SOURCE, encoding="utf-8")
    with ganymede_flow.load(d, provider=mock) as a:
        a.run("contact", "x")
    system = "".join(mock.calls[0]["system"].split())
    assert '"required":["name"]' in system and '{"type":"null"}' in system


def test_maps_at_run_time():
    with app(SOURCE) as a:
        assert a.run("tally", ["a", "b", "a"]).value() == {"a": 2, "b": 1}
        assert a.run("lookup", {"x": 1}, "x").value() == 1
        assert a.run("lookup", {"x": 1}, "y").value() is None
        assert a.run("edit").value() == ["b", "c", "2", "false", "9"]       # a replaced key keeps its place
        assert a.run("same").value() is True
        assert a.run("missing").value() == {"a": 1, "b": None}


def test_a_map_argument_is_checked():
    with app(SOURCE) as a:
        with pytest.raises(ganymede_flow.GanymedeUsageError, match=r'argument `m`: \$\["x"\]: expected Int'):
            a.run("lookup", {"x": "one"}, "x")


def test_limits_hold_inside_optionals_and_maps():
    src = '''
type Short = Text max 3
flow long(s: Bool) -> Short? {
  if s { return "toolong" }
  return none
}
flow put(v: Text) -> [Text: Short] {
  return map.set([:], "k", v)
}
'''
    with app(src) as a:
        assert a.run("long", False).value() is None
        r = a.run("long", True)
        assert r.status == "error" and "limits" in r.message
        assert a.run("put", "abc").value() == {"k": "abc"}


def test_optionals_survive_a_resume(tmp_path):
    src = '''
flow f(x: Text?) -> Text? {
  human.approve(x)
  return x
}
'''
    d = Path(tempfile.mkdtemp())
    (d / "main.gmd").write_text(src, encoding="utf-8")
    db = tmp_path / "j.db"
    with ganymede_flow.load(d, journal=db, mock={}) as a:
        r = a.run("f", None)
        assert r.suspended and r.awaiting["asking"] is None
    with ganymede_flow.load(d, journal=db, mock={}) as a:
        assert a.resume(r.run_id, approve=True).value() is None
    assert json.dumps(to_jsonable({"m": {"a": Variant("none")}})) == '{"m": {"a": null}}'
