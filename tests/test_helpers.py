"""Built-in helpers for text, lists and numbers (docs/language.md, "Built-in helpers"): typed by the checker,
pure at run time, and total for well-typed arguments."""
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "cli"))

import ganymede_flow  # noqa: E402
from ganymede_flow import stdlib  # noqa: E402
from ganymede_flow.checker import BUILTINS, check  # noqa: E402
from ganymede_flow.parser import parse  # noqa: E402
from ganymede_flow.values import Variant  # noqa: E402


def codes(body: str, ret: str = "Int", params: str = "t: Text, n: Int, x: Float, ts: [Text], ns: [Int]") -> list:
    src = f"flow f({params}) -> {ret} {{\n  {body}\n}}\n"
    return sorted(d.code for d in check(parse(src)))


def run(src: str, flow: str, *args):
    d = Path(tempfile.mkdtemp())
    (d / "main.gmd").write_text(src, encoding="utf-8")
    with ganymede_flow.load(d, mock={}) as app:
        return app.run(flow, *args).value()


def call(name, *args, **kw):
    return stdlib.call(name, list(args), **kw)


# ---------------------------------------------------------------- the checker
@pytest.mark.parametrize("expr,ret", [
    ("text.len(t)", "Int"), ("text.lower(t)", "Text"), ("text.upper(t)", "Text"), ("text.trim(t)", "Text"),
    ('text.contains(t, "a")', "Bool"), ('text.starts_with(t, "a")', "Bool"), ('text.ends_with(t, "a")', "Bool"),
    ('text.replace(t, "a", "b")', "Text"), ('text.split(t, ",")', "[Text]"), ('text.join(ts, ", ")', "Text"),
    ("text.slice(t, 0, 3)", "Text"),
    ("list.slice(ns, 1, 2)", "[Int]"), ("list.concat(ns, [1])", "[Int]"), ("list.reverse(ts)", "[Text]"),
    ("list.sort(ts)", "[Text]"), ("list.unique(ns)", "[Int]"), ("list.sum(ns)", "Int"),
    ("list.sum([1.5])", "Float"), ("list.min(ns, 0)", "Int"), ('list.max(ts, "")', "Text"),
    ("math.min(n, 1)", "Int"), ("math.max(x, 1.0)", "Float"), ("math.abs(x)", "Float"), ("math.round(x)", "Int"),
    ("math.floor(x)", "Int"), ("math.ceil(n)", "Int"), ("math.to_float(n)", "Float"),
])
def test_each_helper_has_its_type(expr, ret):
    assert codes(f"return {expr}", ret) == [], expr


@pytest.mark.parametrize("expr", [
    "text.len(n)", "text.lower(ns)", 'text.contains(t, 1)', "text.slice(t, 0, x)", "text.join(ns, \",\")",
    'text.join(ts, 1)', "list.slice(t, 0, 1)", "list.sort([[1]])", "list.sum(ts)", "list.max(ns, \"x\")",
    "math.min(n, x)", "math.abs(t)", "math.round(t)", "math.to_float(x)", "list.concat(ns, t)",
])
def test_wrong_argument_types_are_e012(expr):
    assert "E012" in codes(f"let v = {expr}\n  return 1"), expr


def test_wrong_argument_counts_are_e014():
    for expr in ("text.lower()", "text.split(t)", 'text.replace(t, "a")', "list.max(ns)", "math.min(n)",
                 "math.round(x, 2)"):
        assert "E014" in codes(f"let v = {expr}\n  return 1"), expr


def test_hints_point_at_the_conversion():
    def help_of(body):
        src = f"flow f(t: Text, n: Int, x: Float) -> Int {{\n  {body}\n}}\n"
        return next(d.help for d in check(parse(src)) if d.code == "E012")
    assert "text.of" in help_of("let v = text.len(n)\n  return 1")
    assert "math.to_float" in help_of("let v = math.min(x, n)\n  return 1")
    assert "math.round" in help_of("let v = text.slice(\"a\", x, 1)\n  return 1")


def test_parsing_returns_a_variant_to_match():
    assert codes("match text.to_int(t) {\n number(v) => return v\n not_a_number => return 0\n }") == []
    assert codes("match text.to_float(t) {\n number(v) => return math.round(v)\n not_a_number => return 0\n }") == []
    assert "E013" in codes("match text.to_int(t) {\n number(v) => return v\n }")             # must handle both
    assert "E012" in codes("return text.to_int(t)")                                          # not an Int


def test_helpers_are_built_in():
    assert set(stdlib.HELPERS) <= BUILTINS
    assert "E003" in sorted(d.code for d in check(parse('tool text.lower(x: Text) -> Text needs [] = python "m:f"')))
    assert "E071" in codes("let v = try math.abs(n)\n  return 1")
    src = 'flow f() -> Int { return 1 }\ntest "t" {\n  mock text.lower(v) = "x"\n  expect f() == 1\n}\n'
    assert "E092" in sorted(d.code for d in check(parse(src)))


# ---------------------------------------------------------------- run time
def test_text_helpers():
    assert call("text.len", "héllo") == 5
    assert call("text.lower", "AbC") == "abc" and call("text.upper", "AbC") == "ABC"
    assert call("text.trim", "  a b \n") == "a b"
    assert call("text.contains", "abc", "") is True and call("text.contains", "abc", "d") is False
    assert call("text.starts_with", "abc", "ab") and call("text.ends_with", "abc", "bc")
    assert call("text.replace", "aXbX", "X", "-") == "a-b-" and call("text.replace", "ab", "", "-") == "ab"
    assert call("text.split", "a,,b", ",") == ["a", "", "b"]
    assert call("text.split", "  the  cat\tsat ", "") == ["the", "cat", "sat"]
    assert call("text.join", ["a", "b"], ", ") == "a, b" and call("text.join", [], ",") == ""
    assert call("text.slice", "hello", 1, 3) == "el" and call("text.slice", "hello", -3, 99) == "llo"
    assert call("text.slice", "hello", 4, 1) == ""


def test_parsing_text():
    assert call("text.to_int", " -42 ") == Variant("number", -42)
    assert call("text.to_int", "+7") == Variant("number", 7)
    for bad in ("", "1.5", "1_000", "٣", "abc", "9223372036854775808", "0x10"):
        assert call("text.to_int", bad) == Variant("not_a_number"), bad
    assert call("text.to_int", "9223372036854775807") == Variant("number", 2 ** 63 - 1)
    assert call("text.to_float", "1.5") == Variant("number", 1.5)
    assert call("text.to_float", "-2") == Variant("number", -2.0)
    assert call("text.to_float", ".5e1") == Variant("number", 5.0)
    for bad in ("", "nan", "inf", "1e999", "1.2.3", "abc"):
        assert call("text.to_float", bad) == Variant("not_a_number"), bad


def test_list_helpers():
    assert call("list.slice", [1, 2, 3, 4], 1, 3) == [2, 3] and call("list.slice", [1, 2], 5, 9) == []
    assert call("list.concat", [1], [2, 3]) == [1, 2, 3]
    xs = [3, 1, 2]
    assert call("list.reverse", xs) == [2, 1, 3] and call("list.sort", xs) == [1, 2, 3] and xs == [3, 1, 2]
    assert call("list.sort", ["b", "B", "a"]) == ["B", "a", "b"]
    assert call("list.unique", [{"a": 1}, {"a": 1}, {"a": 2}]) == [{"a": 1}, {"a": 2}]
    assert call("list.unique", [Variant("x"), Variant("y"), Variant("x")]) == [Variant("x"), Variant("y")]
    assert call("list.sum", [1, 2, 3]) == 6 and call("list.sum", []) == 0
    assert call("list.sum", [], as_float=True) == 0.0 and isinstance(call("list.sum", [], as_float=True), float)
    assert call("list.sum", [0.1] * 10, as_float=True) == 1.0
    assert call("list.min", [3, 1], 0) == 1 and call("list.max", [3, 1], 0) == 3
    assert call("list.max", [], -1) == -1 and call("list.min", [], "none") == "none"
    with pytest.raises(ValueError, match="too large for an Int"):
        call("list.sum", [2 ** 62, 2 ** 62])


def test_math_helpers():
    assert call("math.min", 2, 1) == 1 and call("math.max", 1.5, 2.5) == 2.5
    assert call("math.abs", -3) == 3 and call("math.abs", -1.5) == 1.5
    assert [call("math.round", v) for v in (2.5, -2.5, 2.4, -2.6, 7)] == [3, -3, 2, -3, 7]
    assert call("math.floor", -1.5) == -2 and call("math.ceil", -1.5) == -1 and call("math.ceil", 4) == 4
    assert call("math.to_float", 3) == 3.0 and isinstance(call("math.to_float", 3), float)
    with pytest.raises(ValueError):
        call("math.round", 1e300)
    with pytest.raises(ValueError):
        call("math.abs", -(2 ** 63))


SOURCE = """
flow words(t: Text) -> [Text] {
  return list.unique(text.split(text.lower(text.trim(t)), ""))
}
flow doubled(t: Text) -> Int {
  match text.to_int(t) {
    number(n) => return n * 2
    not_a_number => return -1
  }
}
flow mean(xs: [Float]) -> Float {
  return list.sum(xs) / math.to_float(math.max(list.len(xs), 1))
}
flow top(xs: [Int]) -> Text {
  return text.join(par for n in list.slice(list.reverse(list.sort(xs)), 0, 2) max 2 { text.of(n) }, " > ")
}
flow huge() -> Int {
  return math.abs(-9223372036854775807 - 1)
}
"""


def test_helpers_run_in_flows():
    assert run(SOURCE, "words", "  The cat THE  dog ") == ["the", "cat", "dog"]
    assert run(SOURCE, "doubled", " 21 ") == 42 and run(SOURCE, "doubled", "x") == -1
    assert run(SOURCE, "mean", [1.0, 2.0, 4.5]) == 2.5 and run(SOURCE, "mean", []) == 0.0
    assert run(SOURCE, "top", [3, 9, 1, 7]) == "9 > 7"


def test_an_int_result_outside_64_bits_fails_the_run():
    d = Path(tempfile.mkdtemp())
    (d / "main.gmd").write_text(SOURCE, encoding="utf-8")
    with ganymede_flow.load(d, mock={}) as app:
        r = app.run("huge")
        assert r.status in ("failed", "error") and "math.abs" in r.message and "too large" in r.message


def test_every_helper_is_documented():
    doc = (ROOT / "docs" / "language.md").read_text(encoding="utf-8")
    for name in stdlib.HELPERS:
        assert f"`{name}(" in doc, name
