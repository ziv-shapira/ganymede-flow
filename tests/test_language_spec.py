"""docs/language.md must match the code: every diagnostic code and keyword, and the `language` version rules."""
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from ganymede_flow import project, scaffold  # noqa: E402
from ganymede_flow.project import ManifestError, load_manifest  # noqa: E402

SPEC = (ROOT / "docs" / "language.md").read_text(encoding="utf-8")
CODE = re.compile(r'"([EWB]\d{3})"')


def emitted_codes() -> set:
    return {c for p in (ROOT / "ganymede_flow").rglob("*.py") for c in CODE.findall(p.read_text(encoding="utf-8"))}


def documented_codes() -> set:
    section = SPEC.split("## Diagnostic codes", 1)[1].split("\n## ", 1)[0]
    return set(re.findall(r"^\| ([EWB]\d{3}) \|", section, re.M))


def test_every_diagnostic_code_is_documented_and_nothing_else():
    emitted, documented = emitted_codes(), documented_codes()
    assert emitted, "found no diagnostic codes in the engine: the pattern is out of date"
    assert emitted - documented == set(), f"add these to docs/language.md: {sorted(emitted - documented)}"
    assert documented - emitted == set(), f"documented but never emitted: {sorted(documented - emitted)}"


def test_every_keyword_in_the_grammar_is_listed():
    grammar = re.sub(r"//[^\n]*", "", (ROOT / "ganymede_flow" / "ganymede.lark").read_text(encoding="utf-8"))
    keywords = set(re.findall(r'"([a-z_]+)"', grammar))
    listed = SPEC.split("- **Keywords**:", 1)[1].split("\n- ", 1)[0].split("\n\n", 1)[0]
    missing = sorted(k for k in keywords if f" {k} " not in f" {' '.join(listed.replace('`', ' ').split())} ")
    assert missing == [], f"keywords missing from docs/language.md: {missing}"


def codes(src: str) -> list:
    from ganymede_flow.checker import check
    from ganymede_flow.parser import parse
    return sorted(d.code for d in check(parse(src)))


ENDS = """
type Verdict = ok | bad(Text)
agent judge(x: Text) -> Verdict { "Judge {x}" }
flow f(x: Text) -> Text {
%s
}
"""


def test_every_path_through_a_flow_must_end_in_return_or_fail():
    ending = [
        'return x',
        'fail "no"',
        'if x == "a" { return x } else { fail "no" }',
        'match judge(x) { ok => return x  bad(why) => { return why } }',
        'match judge(x) { ok => return x  _ => fail "no" }',
        'within { calls: 1 } { return x }',
        'within { calls: 1 } { return x } on_exceed { fail "over" }',
        '{ let y = x  return y }',
        'loop max 2 { return x }\nfail "ran out"',
    ]
    for body in ending:
        assert "E068" not in codes(ENDS % body), body
    falling = [
        'let y = x',
        'if x == "a" { return x }',
        'if x == "a" { return x } else { let y = x }',
        'match judge(x) { ok => return x  bad(why) => { let y = why } }',
        'within { calls: 1 } { return x } on_exceed { let y = x }',
        'loop max 2 { return x }',
    ]
    for body in falling:
        assert "E068" in codes(ENDS % body), body


def test_a_unit_flow_may_end_without_return():
    assert codes('flow f(x: Text) -> Unit { let y = x }') == []


LITERALS = """
tool score(x: Float) -> Float needs [] = python "m:f"
tool count(x: Int) -> Int needs [] = python "m:f"
flow f(x: Text) -> Bool {
%s
}
"""


def test_number_literals_are_int_or_float_by_their_decimal_point():
    assert codes(LITERALS % 'let a = score(1.5)\nlet b = count(2)\nreturn true') == []
    assert "E012" in codes(LITERALS % 'let a = score(2)\nreturn true')
    assert "E012" in codes(LITERALS % 'let a = count(2.0)\nreturn true')


def test_true_and_false_are_bool_literals():
    assert codes(LITERALS % 'return false') == []
    assert codes(LITERALS % 'let mut b = true\nb = false\nreturn b') == []


def test_if_needs_a_bool():
    for cond in ('true', 'x == "a"', 'x != "a"'):
        assert codes(LITERALS % f'if {cond} {{ return true }}\nreturn false') == [], cond
    for cond in ('x', '1', '1.5', '"yes"'):
        assert "E069" in codes(LITERALS % f'if {cond} {{ return true }}\nreturn false'), cond


def test_literals_run_as_the_right_values():
    import ganymede_flow
    src = """
flow pick(x: Text) -> Float { if x == "a" { return 2.0 } else { return 1.5 } }
flow whole(x: Text) -> Int { if false { return 1 } else { return 2 } }
flow yes(x: Text) -> Bool { return true }
"""
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "lit.gmd"
        p.write_text(src, encoding="utf-8")
        for flow, arg, expected, kind in (("pick", "a", 2.0, float), ("pick", "b", 1.5, float),
                                          ("whole", "a", 2, int), ("yes", "a", True, bool)):
            got = ganymede_flow.run(p, flow, arg, journal=":memory:", mock={})     # no model calls
            assert got == expected and type(got) is kind, (flow, arg, got)


def test_capitalized_names_in_a_type_body_are_types():
    """A typo of a type (`Txet`) used to become a new variant silently; capitalized names are types now."""
    assert codes("type T = { a: Txet }") == ["E002"]
    assert codes("type U = Nope | other") == ["E002"]
    assert codes("type W = { tags: [Tikcet] }") == ["E002"]
    assert codes("type V = ok | Bad(Text)") == ["E002"]
    assert codes("type V = ok | bad(Txet)") == ["E002"]
    # declared types (in any order), built-ins and lowercase variants are fine
    assert codes("type X = { l: Level, xs: [Level], r: R, e: Error, u: up | down }\n"
                 "type Level = low | high\ntype R = { n: Int }\ntype O = R | timeout") == []


def test_an_unknown_capitalized_name_hints_at_a_lowercase_variant():
    from ganymede_flow.checker import check
    from ganymede_flow.parser import parse
    (d,) = check(parse("type U = Zebra | other"))
    assert "`zebra`" in d.help and "lowercase" in d.help


def test_host_agents_are_reserved():
    assert "E067" in codes('agent a(x: Text) -> Text = python "m:f"\nflow f(x: Text) -> Text { return a(x) }')


def manifest(text: str):
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "ganymede.toml"
        p.write_text(text, encoding="utf-8")
        return load_manifest(p)


def refused(text: str) -> str:
    try:
        manifest(text)
    except ManifestError as e:
        return str(e)
    raise AssertionError("expected ManifestError")


def test_language_version_defaults_to_1_and_is_known():
    assert manifest('[project]\nname = "x"\n').language == "1"
    m = manifest('[project]\nlanguage = "1"\n')
    assert m.language == "1" and m.warnings == []


def test_a_newer_language_version_is_refused_with_an_upgrade_hint():
    msg = refused('[project]\nlanguage = "2"\n')
    assert "version 2" in msg and "supports up to version 1" in msg and "Upgrade" in msg


def test_malformed_or_unknown_language_versions_are_refused():
    for bad in ("1", '"1.0"', '"one"', '"01"', '""'):
        assert "version number in quotes" in refused(f"[project]\nlanguage = {bad}\n"), bad
    assert "no ganymede-flow language version 0" in refused('[project]\nlanguage = "0"\n')


def test_new_projects_declare_the_current_language_version():
    with tempfile.TemporaryDirectory() as d:
        scaffold.create_project(Path(d) / "app", "app")
        m = load_manifest(Path(d) / "app" / "ganymede.toml")
        assert m.language == project.LANGUAGE_DEFAULT and m.warnings == []
    assert f'language = "{project.LANGUAGE_DEFAULT}"' in SPEC
