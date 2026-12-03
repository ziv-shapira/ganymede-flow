"""Checks on declarations and `match` found missing in the 0.10.0 review: duplicates (E003), recursive types (E081),
bindings on bare variants (E082), lowercase type names (E083), unreachable arms (W005), and nested unions at
run time."""
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import ganymede_flow  # noqa: E402
from ganymede_flow.checker import check  # noqa: E402
from ganymede_flow.parser import parse  # noqa: E402


def codes(src: str) -> list:
    return sorted(d.code for d in check(parse(src)))


def project(source: str, mock=None):
    d = tempfile.mkdtemp()
    (Path(d) / "ganymede.toml").write_text('[project]\nname = "t"\n', encoding="utf-8")
    (Path(d) / "main.gmd").write_text(source, encoding="utf-8")
    return ganymede_flow.load(d, mock=mock or {}, journal=":memory:")


FLOW = "flow f(x: Text) -> Text {\n  return x\n}\n"


# ---------------------------------------------------------------- E003
def test_a_record_field_declared_twice_is_E003():
    diags = check(parse("type T = { a: Text, b: Int, a: Int }\n" + FLOW))
    assert [d.code for d in diags] == ["E003"]
    assert diags[0].pos.line == 1 and diags[0].pos.col > 25           # points at the second `a`


def test_a_parameter_declared_twice_is_E003():
    assert codes("flow f(x: Text, x: Int) -> Text {\n  return \"a\"\n}") == ["E003"]
    assert codes('agent a(x: Text, x: Text) -> Text { "hi {x}" }\n' + FLOW) == ["E003"]
    assert codes('tool t(x: Text, x: Text) -> Text needs [] = python "m:f"\n' + FLOW) == ["E003"]


def test_a_name_bound_twice_in_par_is_E003():
    src = 'flow f(x: Text) -> Text {\n  par {\n    let a = x\n    let a = x\n  }\n  return a\n}'
    assert codes(src) == ["E003"]


def test_a_variant_has_one_payload_type_everywhere():
    assert codes("type A = done(Text) | no\ntype B = done(Int) | no\n" + FLOW) == ["E003"]
    assert codes("type A = done(Text) | no\ntype B = done | no\n" + FLOW) == ["E003"]
    assert codes("type A = done(Text) | no\ntype B = done(Text) | yes\n" + FLOW) == []    # the same: fine


def test_built_in_types_cannot_be_declared():
    for name in ("Text", "Int", "Float", "Bool", "Unit", "Error"):
        assert "E003" in codes(f"type {name} = Int\n" + FLOW), name


# ---------------------------------------------------------------- E081, E083
def test_a_type_that_contains_itself_is_E081():
    assert codes("type Node = { next: Node }\n" + FLOW) == ["E081"]
    assert codes("type Node = { kids: [Node] }\n" + FLOW) == ["E081"]
    assert codes("type A = { b: B }\ntype B = { a: A | none }\n" + FLOW) == ["E081"]      # reported once
    assert codes("type A = wrap(A) | none\n" + FLOW) == ["E081"]
    assert codes("type A = B\ntype B = A\n" + FLOW) == ["E081"]
    assert codes("type A = { b: B }\ntype B = { n: Int }\n" + FLOW) == []


def test_a_lowercase_type_name_is_E083():
    assert codes("type ticket = { a: Text }\n" + FLOW) == ["E083"]


# ---------------------------------------------------------------- match
MATCH = """
type Diff  = { patch: Text }
type Abort = { reason: Text }
type Level = low | high | other(Text)
flow g(l: Level) -> Text {
  match l {
ARMS
  }
  return "x"
}
"""


def test_binding_a_payload_the_variant_lacks_is_E082():
    assert codes(MATCH.replace("ARMS", "    low(x) => return \"a\"\n    _ => return \"b\"")) == ["E082"]
    assert codes(MATCH.replace("ARMS", "    _(x) => return \"b\"")) == ["E082"]
    assert codes(MATCH.replace("ARMS", "    other(x) => return x\n    _ => return \"b\"")) == []


def test_an_arm_that_never_runs_is_W005():
    assert codes(MATCH.replace("ARMS", "    _ => return \"a\"\n    low => return \"b\"")) == ["W005"]
    assert codes(MATCH.replace("ARMS", "    low => return \"a\"\n    low => return \"b\"\n    _ => return \"c\"")) == ["W005"]


def test_a_record_arm_binds_the_record():
    src = """
type Diff  = { patch: Text }
type Abort = { reason: Text }
agent draft(x: Text) -> Diff | Abort { "{x}" }
flow g(x: Text) -> Text {
  match draft(x) {
    Diff(d) => return d.patch
    Abort(a) => return a.reson
  }
}
"""
    diags = check(parse(src))
    assert [d.code for d in diags] == ["E018"]                      # `a` is an Abort, which has no `reson`


def test_a_list_type_declares_its_variants():
    src = "type Levels = [low | high]\nflow f(x: Text) -> Levels {\n  return [low, high]\n}"
    assert codes(src) == []


# ---------------------------------------------------------------- prompts
def test_a_prompt_field_must_exist():
    src = 'type T = { title: Text }\nagent a(t: T) -> Text { "Read {t.titel}" }\n' + FLOW
    assert codes(src) == ["E018"]
    assert codes(src.replace("titel", "title")) == []


# ---------------------------------------------------------------- run time
def test_nested_unions_accept_every_member():
    src = """
type Verdict = approved | rejected(Text)
type Outcome = Verdict | timeout
agent judge(x: Text) -> Outcome { "{x}" }
flow f(x: Text) -> Text {
  match judge(x) {
    approved => return "yes"
    rejected(why) => return why
    timeout => return "late"
  }
}
"""
    assert codes(src) == []
    for answer, want in [({"variant": "approved"}, "yes"), ({"variant": "timeout"}, "late"), ({"variant": "rejected", "value": "bad"}, "bad")]:
        with project(src, {"judge": [answer]}) as app:
            assert app.run("f", "go").value() == want
