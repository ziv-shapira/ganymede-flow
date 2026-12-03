"""Record literals `{ a: x }`, the copy form `{ r with a: x }`, and payload variants `rejected("why")`."""
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import ganymede_flow  # noqa: E402
from ganymede_flow.checker import check  # noqa: E402
from ganymede_flow.parser import GanymedeSyntaxError, parse  # noqa: E402

TYPES = """
type Diff    = { patch: Text }
type Abort   = { reason: Text }
type Note    = { reason: Text }
type Verdict = approved | rejected(Text)
type Ticket  = { summary: Text, tags: [Text], verdict: Verdict }
type Wrap    = { ticket: Ticket, n: Int }
"""


def codes(body: str, ret: str = "Ticket", extra: str = "") -> list:
    src = TYPES + extra + f"flow f(s: Text, n: Int, t: Ticket) -> {ret} {{\n{body}\n}}"
    return sorted(d.code for d in check(parse(src)))


def project(source: str, mock=None):
    d = tempfile.mkdtemp()
    (Path(d) / "ganymede.toml").write_text('[project]\nname = "t"\n', encoding="utf-8")
    (Path(d) / "main.gmd").write_text(source, encoding="utf-8")
    return ganymede_flow.load(d, mock=mock or {}, journal=":memory:")


# ---------------------------------------------------------------- checking
def test_with_is_reserved():
    with pytest.raises(GanymedeSyntaxError):
        parse("flow f(x: Text) -> Text {\n  let with = x\n  return x\n}")


def test_a_literal_is_the_record_type_with_exactly_its_fields():
    assert codes('return { summary: s, tags: [], verdict: approved }') == []
    assert codes('return { verdict: rejected(s), summary: s, tags: ["a", s] }') == []      # any order
    assert codes('let w = { ticket: { summary: s, tags: [], verdict: approved }, n: n }\nreturn w.ticket') == []
    assert codes('return { kind: tool_error, message: s }', ret="Error") == []            # the built-in record


def test_a_field_value_must_fit_its_type():
    assert "E012" in codes('return { summary: n, tags: [], verdict: approved }')
    assert "E012" in codes('return { summary: s, tags: [n], verdict: approved }')
    assert "E012" in codes('return { summary: s, tags: [], verdict: maybe }', extra="type M = maybe\n")


def test_fields_that_match_no_record_type_are_E074():
    assert "E074" in codes('return { summary: s }')
    assert "E074" in codes('return { summary: s, tags: [], verdict: approved, extra: 1 }')


def test_several_matching_types_are_E074_unless_the_destination_picks_one():
    assert "E074" in codes('let a = { reason: s }\nreturn t')
    assert codes('let a: Note = { reason: s }\nreturn t') == []
    assert codes('return { reason: s }', ret="Abort") == []
    assert codes('return { reason: s }', ret="Diff | Abort") == []
    assert codes('let mut a: Abort = { reason: s }\na = { reason: "x" }\nreturn t') == []
    assert codes('return keep({ reason: s })', extra='flow keep(a: Note) -> Ticket { fail "no" }\n') == []


def test_a_field_given_twice_is_E075():
    assert "E075" in codes('return { summary: s, summary: s, tags: [], verdict: approved }')


def test_with_copies_a_record_of_one_type():
    assert codes('return { t with summary: s }') == []
    assert codes('let u = { t with summary: s, verdict: rejected("no") }\nreturn u') == []
    assert "E018" in codes('return { t with title: s }')
    assert "E012" in codes('return { t with summary: n }')
    assert "E012" in codes('return { s with summary: s }')
    assert "E075" in codes('return { t with summary: s, summary: s }')


def test_a_payload_variant_is_built_like_a_call():
    assert codes('let v = rejected(s)\nreturn { t with verdict: v }') == []
    assert "E012" in codes('let v = rejected(n)\nreturn t')
    assert "E014" in codes('let v = rejected(s, s)\nreturn t')
    assert "E071" in codes('let v = try rejected(s)\nreturn t')


def test_a_variant_and_a_callable_may_not_share_a_name():
    assert "E003" in codes('return t', extra='tool rejected(x: Text) -> Text needs [] = python "m:f"\n')


def test_a_block_is_still_a_block():
    assert codes('if n > 1 { return t }\n{ let x = s }\nreturn t') == []


# ---------------------------------------------------------------- running
RUN = TYPES + """
agent draft(x: Text) -> Diff { "Draft {x}" }
flow build(x: Text) -> Diff | Abort {
  if x == "stop" { return { reason: "asked to stop" } }
  return draft(x)
}
flow outer(x: Text) -> Text {
  match build(x) {
    Diff(d) => return d.patch
    Abort(a) => return a.reason
  }
}
flow ticket(x: Text) -> Ticket {
  let t = { verdict: rejected("too long"), tags: ["a"], summary: x }
  return { t with summary: "changed" }
}
flow wrap(x: Text) -> Wrap {
  let mut w: Wrap = { ticket: { summary: x, tags: [], verdict: approved }, n: 1 }
  w = { w with n: 2 }
  return w
}
"""


def test_literals_run_as_records_and_variants():
    with project(RUN, {"draft": [{"patch": "p1"}]}) as app:
        assert app.run("ticket", "hi").value() == {"summary": "changed", "tags": ["a"],
                                                   "verdict": {"variant": "rejected", "value": "too long"}}
        assert app.run("wrap", "hi").value() == {"ticket": {"summary": "hi", "tags": [], "verdict": "approved"},
                                                 "n": 2}


def test_a_record_returned_into_a_union_can_be_matched_by_the_caller():
    with project(RUN, {"draft": [{"patch": "p1"}]}) as app:
        assert app.run("outer", "stop").value() == "asked to stop"     # built from a literal
        assert app.run("outer", "go").value() == "p1"                  # an agent's answer of type Diff
        assert app.run("build", "stop").value() == {"variant": "Abort", "value": {"reason": "asked to stop"}}


def test_record_fields_keep_the_declared_order():
    with project(RUN) as app:
        assert list(app.run("ticket", "hi").value()) == ["summary", "tags", "verdict"]
