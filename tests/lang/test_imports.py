"""`import "path.gmd"` (docs/language.md#import): merging files, errors per file, pinned bundles in the journal,
and how the CLI, the Python API and the language server see imported declarations."""
import contextlib
import io
import json
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

pytest.importorskip("lark")

import ganymede_flow  # noqa: E402
from ganymede_flow.modules import compile_file, compile_stored, resolve  # noqa: E402
from ganymede_flow_cli import cli  # noqa: E402
from ganymede_flow_cli.lsp import Document, Server  # noqa: E402

LIB = """
type Level = low | high
flow tag(x: Text) -> Text { return "v1" }
"""
MAIN = """
import "lib/tags.gmd"
flow go(x: Text) -> Level { if tag(x) == "v1" { return high } else { return low } }
"""


@contextlib.contextmanager
def files(texts: dict):
    """A temp folder with the given files, keyed by relative path."""
    with tempfile.TemporaryDirectory() as d:
        for name, text in texts.items():
            p = Path(d) / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text, encoding="utf-8")
        yield Path(d)


def codes(unit) -> list:
    return sorted(d.code for d in unit.diagnostics)


# ---------- resolving and merging ----------
def test_paths_resolve_relative_to_the_importing_file():
    assert resolve("main.gmd", "lib/a.gmd") == "lib/a.gmd"
    assert resolve("lib/a.gmd", "b.gmd") == "lib/b.gmd"
    assert resolve("lib/a.gmd", "../c.gmd") == "c.gmd"
    for bad in ("/abs/a.gmd", "C:/a.gmd", "lib\\a.gmd", "a.txt", "a"):
        assert resolve("main.gmd", bad) is None, bad


def test_imported_declarations_are_part_of_the_program():
    with files({"main.gmd": MAIN, "lib/tags.gmd": LIB}) as d:
        unit = compile_file(d / "main.gmd")
        assert unit.ok, [unit.render(x) for x in unit.diagnostics]
        assert list(unit.sources) == ["main.gmd", "lib/tags.gmd"]
        go = next(x for x in unit.program.decls if getattr(x, "name", "") == "go")
        tag = next(x for x in unit.program.decls if getattr(x, "name", "") == "tag")
        assert unit.owns(go) and not unit.owns(tag) and tag.pos.file == "lib/tags.gmd"
        assert ganymede_flow.run(d / "main.gmd", "go", "a", journal=":memory:", mock={}) == "high"


def test_diamonds_and_cycles_are_read_once():
    with files({"main.gmd": 'import "b.gmd"\nimport "c.gmd"\nflow go(x: Text) -> Text { return d(x) }',
                "b.gmd": 'import "d.gmd"\nimport "main.gmd"', "c.gmd": 'import "d.gmd"',
                "d.gmd": 'flow d(x: Text) -> Text { return x }'}) as d:
        unit = compile_file(d / "main.gmd")
        assert unit.ok and sorted(unit.sources) == ["b.gmd", "c.gmd", "d.gmd", "main.gmd"]


def test_a_byte_order_mark_is_ignored():
    """Some Windows editors and PowerShell 5.1 start UTF-8 files with a BOM; it must not be a syntax error."""
    with files({"main.gmd": "﻿" + MAIN, "lib/tags.gmd": "﻿" + LIB}) as d:
        unit = compile_file(d / "main.gmd")
        assert unit.ok, [unit.render(x) for x in unit.diagnostics]
        assert unit.fresh()                                                   # and the cache still recognises it


# ---------- errors ----------
def test_a_missing_or_malformed_import_is_E070_on_the_import_line():
    for written in ("lib/nope.gmd", "/abs/x.gmd", "x.txt"):
        with files({"main.gmd": f'\nimport "{written}"\nflow go(x: Text) -> Text {{ return x }}'}) as d:
            unit = compile_file(d / "main.gmd")
            assert codes(unit) == ["E070"] and unit.program is None, written
            assert unit.diagnostics[0].pos.line == 2


def test_errors_in_an_imported_file_point_at_that_file():
    with files({"main.gmd": MAIN, "lib/tags.gmd": LIB.replace('return "v1"', "return nope")}) as d:
        unit = compile_file(d / "main.gmd")
        (err,) = unit.errors
        assert err.code == "E001" and err.pos.file == "lib/tags.gmd"
        shown = unit.render(err)
        assert str(Path("lib") / "tags.gmd") in shown and "return nope" in shown


def test_errors_inside_record_literals_and_limits_point_at_the_imported_file():
    lib = ('type R = { n: Int in 0..5 }\ntype Bad = Int max 3\n'
           'flow mk(x: Text) -> R { return { n: 9 } }\nflow mk2(x: Text) -> R { return { n: nope } }\n')
    with files({"main.gmd": 'import "lib/r.gmd"\nflow go(x: Text) -> R { return mk(x) }', "lib/r.gmd": lib}) as d:
        unit = compile_file(d / "main.gmd")
        assert sorted((e.code, e.pos.file) for e in unit.errors) == [
            ("E001", "lib/r.gmd"), ("E078", "lib/r.gmd"), ("E080", "lib/r.gmd")]


def test_a_syntax_error_in_an_imported_file_points_at_that_file():
    with files({"main.gmd": MAIN, "lib/tags.gmd": "flow broken("}) as d:
        unit = compile_file(d / "main.gmd")
        assert unit.program is None and [(x.code, x.pos.file) for x in unit.errors] == [("E000", "lib/tags.gmd")]


def test_a_name_declared_in_two_files_is_a_duplicate_naming_the_first_file():
    with files({"main.gmd": MAIN + '\nflow tag(x: Text) -> Text { return x }', "lib/tags.gmd": LIB}) as d:
        unit = compile_file(d / "main.gmd")
        dup = next(x for x in unit.errors if x.code == "E003")
        assert "lib/tags.gmd" in " ".join(dup.notes) or dup.pos.file == "lib/tags.gmd"


# ---------- the journal keeps every file ----------
def test_a_bundle_round_trips_and_ignores_later_edits():
    with files({"main.gmd": MAIN, "lib/tags.gmd": LIB}) as d:
        stored = compile_file(d / "main.gmd").stored
        assert json.loads(stored)["files"]["lib/tags.gmd"] == LIB
        (d / "lib" / "tags.gmd").write_text(LIB.replace("v1", "v2"), encoding="utf-8")
        again = compile_stored(stored, d / "main.gmd")
        assert again.ok and again.sources["lib/tags.gmd"] == LIB


def test_a_file_without_imports_is_stored_as_plain_text():
    with files({"main.gmd": LIB}) as d:
        assert compile_file(d / "main.gmd").stored == LIB


def test_resume_runs_the_imported_code_the_run_started_with():
    main = 'import "lib/tags.gmd"\nflow go(x: Text) -> Text {\n  human.approve(x)\n  return tag(x)\n}'
    with files({"main.gmd": main, "lib/tags.gmd": LIB}) as d:
        with ganymede_flow.load(d / "main.gmd", journal=d / "j.db", mock={}) as app:
            r = app.run("go", "a")
            assert r.suspended
            (d / "lib" / "tags.gmd").write_text(LIB.replace("v1", "v2"), encoding="utf-8")
            assert app.resume(r.run_id, approve=True).result == "v1"
            assert app.run("go", "b", auto_approve=True).result == "v2"       # a new run sees the edit


# ---------- the CLI, the project API and the editor ----------
def test_gmd_check_shows_errors_in_imported_files():
    with files({"main.gmd": MAIN, "lib/tags.gmd": LIB.replace('return "v1"', "return nope")}) as d:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = cli.main(["check", str(d / "main.gmd")])
        assert code == 1 and "tags.gmd:3" in out.getvalue() and "(and 1 imported file)" in out.getvalue()


def test_a_project_lists_each_flow_once_in_the_file_that_declares_it():
    with files({"ganymede.toml": '[project]\nname = "x"\n', "main.gmd": MAIN, "lib/tags.gmd": LIB}) as d:
        with ganymede_flow.load(d, journal=":memory:", mock={}) as app:
            assert sorted(app.flows()) == ["go", "tag"]
            assert app.run("tag", "x").result == "v1"                         # not ambiguous


def test_the_language_server_reports_imported_errors_on_the_import_line_and_jumps_into_imports():
    with files({"main.gmd": MAIN, "lib/tags.gmd": LIB}) as d:
        srv = Server()
        doc = Document((d / "main.gmd").as_uri(), MAIN)
        assert srv.analyse(doc) == []
        line = MAIN.splitlines().index("flow go(x: Text) -> Level { if tag(x) == \"v1\" { return high } else { return low } }")
        target = srv.definition(doc, {"line": line, "character": MAIN.splitlines()[line].index("tag(") + 1})
        assert target["uri"].endswith("lib/tags.gmd")

        (d / "lib" / "tags.gmd").write_text(LIB.replace('return "v1"', "return nope"), encoding="utf-8")
        (diag,) = srv.analyse(Document((d / "main.gmd").as_uri(), MAIN))
        assert diag["range"]["start"]["line"] == 1 and "lib/tags.gmd has 1 error" in diag["message"]
