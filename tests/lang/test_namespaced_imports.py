"""`import "path.gmd" as name` (docs/language.md#import): the imported file's types, capability sets, tools,
agents and flows are written `name.x`; variants, events and states keep their names."""
import contextlib
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

pytest.importorskip("lark")

import ganymede_flow  # noqa: E402
from ganymede_flow.modules import compile_file, compile_stored  # noqa: E402

GH = """
type Issue = { title: Text, level: Level }
type Level = low | high
caps reading = [net]
flow make(t: Text) -> Issue { return { title: t, level: rank(t) } }
flow rank(t: Text) -> Level { if t == "x" { return high } else { return low } }
flow titles(xs: [Issue]) -> [Text] { return par for i in xs max 5 { i.title } }
"""


@contextlib.contextmanager
def files(texts: dict):
    with tempfile.TemporaryDirectory() as d:
        for name, text in texts.items():
            p = Path(d) / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text, encoding="utf-8")
        yield Path(d)


def names(unit) -> set:
    return {getattr(d, "name", None) for d in unit.program.decls}


def test_names_of_a_file_imported_as_get_its_prefix():
    main = ('import "lib/gh.gmd" as gh\n'
            'flow go(t: Text) -> gh.Level { let i: gh.Issue = gh.make(t)\n'
            '  match i.level { high => return high  low => return low } }\n')
    with files({"main.gmd": main, "lib/gh.gmd": GH}) as d:
        unit = compile_file(d / "main.gmd")
        assert unit.ok, [unit.render(x) for x in unit.diagnostics]
        assert {"gh.Issue", "gh.Level", "gh.reading", "gh.make", "gh.rank", "gh.titles", "go"} <= names(unit)
        assert "make" not in names(unit)
        assert ganymede_flow.run(d / "main.gmd", "go", "x", journal=":memory:", mock={}) == "high"


def test_the_unprefixed_name_is_unknown():
    main = 'import "lib/gh.gmd" as gh\nflow go(t: Text) -> Text { return make(t).title }\n'
    with files({"main.gmd": main, "lib/gh.gmd": GH}) as d:
        unit = compile_file(d / "main.gmd")
        assert [e.code for e in unit.errors] == ["E001"]


def test_two_files_may_declare_the_same_names_under_different_prefixes():
    other = 'flow make(t: Text) -> Text { return t + "!" }\n'
    main = ('import "lib/gh.gmd" as gh\nimport "lib/other.gmd" as other\n'
            'flow go(t: Text) -> Text { return other.make(gh.make(t).title) }\n')
    with files({"main.gmd": main, "lib/gh.gmd": GH, "lib/other.gmd": other}) as d:
        unit = compile_file(d / "main.gmd")
        assert unit.ok, [unit.render(x) for x in unit.diagnostics]
        assert ganymede_flow.run(d / "main.gmd", "go", "a", journal=":memory:", mock={}) == "a!"


def test_a_file_sees_its_own_flat_imports_unprefixed_and_nested_aliases_chain():
    types = 'type Issue = { title: Text }\n'
    util = 'flow shout(t: Text) -> Text { return t + "!" }\n'
    gh = ('import "types.gmd"\nimport "util.gmd" as u\n'
          'flow make(t: Text) -> Issue { return { title: u.shout(t) } }\n')
    main = 'import "lib/gh.gmd" as gh\nflow go(t: Text) -> gh.Issue { return gh.make(t) }\n'
    with files({"main.gmd": main, "lib/gh.gmd": gh, "lib/types.gmd": types, "lib/util.gmd": util}) as d:
        unit = compile_file(d / "main.gmd")
        assert unit.ok, [unit.render(x) for x in unit.diagnostics]
        assert {"gh.Issue", "gh.make", "gh.u.shout"} <= names(unit)
        assert ganymede_flow.run(d / "main.gmd", "go", "a", journal=":memory:", mock={}) == {"title": "a!"}


def test_a_file_imported_flat_and_as_keeps_one_declaration():
    types = 'type Issue = { title: Text }\n'
    gh = 'import "types.gmd"\nflow make(t: Text) -> Issue { return { title: t } }\n'
    main = ('import "lib/types.gmd"\nimport "lib/gh.gmd" as gh\n'
            'flow go(t: Text) -> Issue { let i: gh.Issue = gh.make(t)\n  return i }\n')
    with files({"main.gmd": main, "lib/gh.gmd": gh, "lib/types.gmd": types}) as d:
        unit = compile_file(d / "main.gmd")
        assert unit.ok, [unit.render(x) for x in unit.diagnostics]
        assert "Issue" in names(unit) and "gh.Issue" not in names(unit)


def test_agents_tools_tests_and_capability_sets_are_renamed_inside_the_file():
    gh = ('caps reading = [fs.read]\n'
          'tool load(p: Text) -> Text needs reading = python "os.path:basename"\n'
          'agent summarize(t: Text) -> Text uses reading tools [load] { "Summarize {t}" }\n'
          'test "summarizes" { mock summarize(t) = "s"\n  expect summarize("x") == "s"\n'
          '  expect calls(summarize) == 1 }\n')
    main = 'import "gh.gmd" as gh\nflow go(t: Text) -> Text grants [fs.read] { return gh.summarize(t) }\n'
    with files({"main.gmd": main, "gh.gmd": gh}) as d:
        unit = compile_file(d / "main.gmd")
        assert unit.ok, [unit.render(x) for x in unit.diagnostics]
        agent = next(x for x in unit.program.decls if getattr(x, "name", "") == "gh.summarize")
        assert agent.tools == ["gh.load"]
        tool = next(x for x in unit.program.decls if getattr(x, "name", "") == "gh.load")
        assert tool.needs.set_ref == "gh.reading"
        assert ganymede_flow.run(d / "main.gmd", "go", "a", journal=":memory:", mock={"gh.summarize": "s"}) == "s"


def test_variants_keep_their_names():
    main = 'import "lib/gh.gmd" as gh\nflow go(t: Text) -> Bool { return gh.rank(t) == high }\n'
    with files({"main.gmd": main, "lib/gh.gmd": GH}) as d:
        unit = compile_file(d / "main.gmd")
        assert unit.ok, [unit.render(x) for x in unit.diagnostics]
        assert ganymede_flow.run(d / "main.gmd", "go", "x", journal=":memory:", mock={}) is True


@pytest.mark.parametrize("alias, why", [("list", "built-in"), ("text", "built-in"), ("human", "built-in")])
def test_an_alias_that_names_built_ins_is_E070(alias, why):
    main = f'import "lib/gh.gmd" as {alias}\nflow go(t: Text) -> Text {{ return t }}\n'
    with files({"main.gmd": main, "lib/gh.gmd": GH}) as d:
        unit = compile_file(d / "main.gmd")
        (err,) = unit.errors
        assert err.code == "E070" and why in err.message and err.pos.line == 1


def test_one_alias_twice_in_a_file_is_E070():
    main = 'import "lib/gh.gmd" as gh\nimport "lib/b.gmd" as gh\nflow go(t: Text) -> Text { return t }\n'
    with files({"main.gmd": main, "lib/gh.gmd": GH, "lib/b.gmd": "flow b(x: Text) -> Text { return x }"}) as d:
        unit = compile_file(d / "main.gmd")
        assert [e.code for e in unit.errors] == ["E070"] and unit.errors[0].pos.line == 2


def test_a_stored_bundle_namespaces_the_same_way():
    main = 'import "lib/gh.gmd" as gh\nflow go(t: Text) -> gh.Level { return gh.rank(t) }\n'
    with files({"main.gmd": main, "lib/gh.gmd": GH}) as d:
        stored = compile_file(d / "main.gmd").stored
        again = compile_stored(stored, d / "main.gmd")
        assert again.ok and "gh.rank" in names(again)
