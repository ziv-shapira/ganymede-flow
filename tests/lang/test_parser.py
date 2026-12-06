"""End-to-end tests: .gmd source -> Lark -> AST -> checker.

Needs `pip install lark`. Run:  python -m pytest tests/lang/test_parser.py
"""
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT))

pytest.importorskip("lark")

from ganymede_flow import nodes as N  # noqa: E402
from ganymede_flow.checker import check  # noqa: E402
from ganymede_flow.parser import GanymedeSyntaxError, parse  # noqa: E402

EX = ROOT / "examples"


def codes(path):
    return sorted(d.code for d in check(parse((EX / path).read_text(encoding="utf-8"))))


def test_grammar_builds():
    parse("")                                           # empty program is valid


def test_ok_example_parses_with_expected_shape():
    prog = parse((EX / "build_ok.gmd").read_text(encoding="utf-8"))
    kinds = [type(d).__name__ for d in prog.decls]
    assert kinds.count("TypeDecl") == 3
    assert kinds.count("AgentDecl") == 4
    assert kinds.count("FlowDecl") == 1
    flow = next(d for d in prog.decls if isinstance(d, N.FlowDecl))
    assert flow.budget == {"cost": "$0.50", "time": "5min", "calls": "20"}
    assert isinstance(flow.body[0], N.Let) and flow.body[0].mut


def test_ok_example_is_clean():
    assert codes("build_ok.gmd") == []


def test_bad_example_reports_every_planted_problem():
    got = set(codes("build_bad.gmd"))
    assert {"E031", "E032", "E012", "E013", "E015", "E050", "W004"} <= got


def test_unbounded_loop_is_a_syntax_error_with_hint():
    with pytest.raises(GanymedeSyntaxError) as exc:
        parse((EX / "loop_unbounded.gmd").read_text(encoding="utf-8"))
    assert exc.value.diag.code == "E020"


def test_keywords_are_not_identifiers_prefixes():
    # `letter` must lex as a name, not as `let` + `ter`
    prog = parse('flow f(letter: Text) -> Text { return letter }')
    assert prog.decls[0].params[0].name == "letter"


def test_idempotent_marker_is_parsed():
    prog = parse('tool t(path: Text) -> Text needs [fs.read] idempotent = python "m:f"\n'
                 'tool u(path: Text) -> Text needs [fs.read] = python "m:g"')
    assert prog.decls[0].idempotent is True and prog.decls[1].idempotent is False
    assert prog.decls[0].host_target == "m:f"


def test_build_ok_marks_reads_idempotent_and_writes_not():
    prog = parse((EX / "build_ok.gmd").read_text(encoding="utf-8"))
    tools = {d.name: d.idempotent for d in prog.decls if isinstance(d, N.ToolDecl)}
    assert tools == {"fs.read": True, "fs.write": False}


def test_par_block_parses():
    prog = parse('agent a(x: Text) -> Text { "{x}" }\n'
                 'flow f(t: Text) -> Text { par { let p = a(t)\n let q = a(t) }\n return p }')
    flow = prog.decls[1]
    assert isinstance(flow.body[0], N.Par) and [l.name for l in flow.body[0].lets] == ["p", "q"]
