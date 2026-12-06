"""Arithmetic `+ - * / %` and unary `-`, joining Text with `+`, `text.of`, and `break` (docs/language.md)."""
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import ganymede_flow  # noqa: E402
from ganymede_flow.checker import check  # noqa: E402
from ganymede_flow.parser import GanymedeSyntaxError, parse  # noqa: E402

TYPES = "type Level = low | high\ntype Tagged = tag(Text)\ntype R = { n: Int }\n"


def codes(body: str, ret: str = "Int") -> list:
    src = TYPES + f"flow f(n: Int, x: Float, t: Text, b: Bool, l: Level, r: R, xs: [Int]) -> {ret} {{\n{body}\n}}"
    return sorted(d.code for d in check(parse(src)))


def project(source: str):
    d = tempfile.mkdtemp()
    (Path(d) / "ganymede.toml").write_text('[project]\nname = "t"\n', encoding="utf-8")
    (Path(d) / "main.gmd").write_text(source, encoding="utf-8")
    return ganymede_flow.load(d, mock={}, journal=":memory:")


def run(body: str, ret: str = "Int", *args, params: str = "n: Int"):
    with project(TYPES + f"flow f({params}) -> {ret} {{\n{body}\n}}") as app:
        return app.run("f", *args).value()


def fails(body: str, *args, params: str = "n: Int") -> str:
    with project(TYPES + f"flow f({params}) -> Int {{\n{body}\n}}") as app:
        r = app.run("f", *args)
        assert r.status == "error", r
        return r.message


# ---------------------------------------------------------------- checking
@pytest.mark.parametrize("word", ["break"])
def test_break_is_reserved(word):
    with pytest.raises(GanymedeSyntaxError):
        parse(f"flow f(x: Text) -> Text {{\n  let {word} = x\n  return x\n}}")


def test_arithmetic_on_two_ints_or_two_floats():
    for expr in ("n + 1", "n - 1", "n * 2", "n / 2", "n % 2", "-n", "-(n + 1) * 2", "xs[0] + r.n", "list.len(xs) + 1"):
        assert codes(f"return {expr}") == [], expr
    for expr in ("x + 1.5", "x / 2.0", "-x", "x % 2.0"):
        assert codes(f"return {expr}", ret="Float") == [], expr


def test_mixed_or_wrong_operands_are_E076():
    for expr in ("n + x", "n + 1.0", "n * t", "t - t", "b + b", "l + l", "-t", "-b", "t * 2", "r + r"):
        assert "E076" in codes(f"let y = {expr}\nreturn n"), expr


def test_plus_joins_two_texts():
    assert codes('return t + " and " + t', ret="Text") == []
    assert "E076" in codes('return t + n', ret="Text")
    assert codes('return "n = " + text.of(n)', ret="Text") == []


def test_precedence():
    (f,) = parse("flow f(n: Int) -> Bool { return 1 + 2 * 3 < n - -1 }").decls
    cmp = f.body[0].value
    assert type(cmp).__name__ == "Compare"
    assert cmp.left.op == "+" and cmp.left.right.op == "*"
    assert cmp.right.op == "-" and type(cmp.right.right).__name__ == "Neg"


def test_text_of_takes_numbers_bools_and_plain_variants():
    for arg in ("n", "x", "b", "l", "low", "n + 1"):
        assert codes(f"return text.of({arg})", ret="Text") == [], arg
    for arg in ("t", "r", "xs", 'tag("a")'):
        assert "E012" in codes(f"return text.of({arg})", ret="Text"), arg
    assert "E014" in codes("return text.of(n, n)", ret="Text")
    assert "E071" in codes("let y = try text.of(n)\nreturn n")
    assert "E003" in sorted(d.code for d in check(parse('tool text.of(x: Int) -> Text needs [] = python "m:f"')))


def test_break_must_be_inside_a_loop():
    assert codes("loop max 3 { break }\nreturn n") == []
    assert codes("for y in xs max 3 { if y > 2 { break } }\nreturn n") == []
    assert codes("loop max 3 { match l { low => break  high => { within { calls: 1 } { break } } } }\nreturn n") == []
    assert "E077" in codes("break\nreturn n")
    assert "E077" in codes("if b { break }\nreturn n")
    assert "E077" in codes("loop max 2 { let y = n }\nbreak\nreturn n")


def test_a_loop_that_may_break_still_needs_a_return_after_it():
    assert "E068" in codes("loop max 3 { break }")


# ---------------------------------------------------------------- running
def test_int_arithmetic_runs():
    assert run("return 1 + 2 * 3 - 4", "Int", 0) == 3
    assert run("return -n * 2", "Int", 5) == -10


@pytest.mark.parametrize("a, b, q, r", [(7, 2, 3, 1), (-7, 2, -3, -1), (7, -2, -3, 1), (-7, -2, 3, -1)])
def test_int_division_rounds_toward_zero_and_remainder_keeps_the_sign(a, b, q, r):
    assert run(f"return n / {b}" if b > 0 else f"return n / -{-b}", "Int", a) == q
    assert run(f"return n % {b}" if b > 0 else f"return n % -{-b}", "Int", a) == r


def test_float_arithmetic_runs():
    assert run("return x / 2.0 + 0.25", "Float", 1.5, params="x: Float") == 1.0
    assert run("return x % 2.0", "Float", -5.5, params="x: Float") == -1.5


def test_text_joins_and_text_of_runs():
    body = 'return t + ": " + text.of(n) + " " + text.of(1.5) + " " + text.of(n > 1) + " " + text.of(high)'
    assert run(body, "Text", "x", 3, params="t: Text, n: Int") == "x: 3 1.5 true high"


def test_division_by_zero_fails_the_run():
    assert "division by zero" in fails("return 1 / n", 0)
    assert "division by zero" in fails("return 1 % n", 0)
    assert "division by zero" in fails("let y = 1.0 / 0.0\nreturn n", 0)


def test_int_overflow_fails_the_run():
    big = 2 ** 63 - 1
    assert run(f"return {big}", "Int", 0) == big
    assert "too large for an Int" in fails(f"return {big} + n", 1)
    assert "too large for an Int" in fails(f"return -{big} - 1 - n", 1)
    assert "too large for an Int" in fails(f"return {big + 1}", 0)


def test_int_literals_are_exact():
    assert run("return 9007199254740993", "Int", 0) == 9007199254740993      # 2**53 + 1


def test_try_does_not_catch_arithmetic_errors():
    src = TYPES + """
flow div(n: Int) -> Int { return 10 / n }
flow f(n: Int) -> Int {
  match try div(n) {
    ok(v) => return v
    failed(e) => return -1
  }
}
"""
    with project(src) as app:
        assert app.run("f", 2).value() == 5
        r = app.run("f", 0)
        assert r.status == "error" and "division by zero" in r.message


def test_break_leaves_the_innermost_loop():
    body = """
let mut count = 0
loop max 5 {
  for y in [1, 2, 3, 4] max 4 {
    if y > 2 { break }
    count = count + 1
  }
  if count >= 6 { break }
}
return count
"""
    assert run(body, "Int", 0) == 6


def test_break_inside_a_within_block_leaves_the_loop():
    body = """
let mut i = 0
loop max 10 {
  within { calls: 1 } {
    i = i + 1
    if i == n { break }
  }
}
return i
"""
    assert run(body, "Int", 3) == 3
