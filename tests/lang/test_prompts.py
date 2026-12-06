"""Prompt authoring (P-11): `\"\"\"` text over several lines, prompts read from files (`{ file "path" }`), and
prompt templates (`{for}`, `{if}` on a Bool or a variant, `{else if}`, `{else}`, `{end}`, `{{`), with their checks
(E070, E096, E097, E098) and
`--prompts` in `gmd run` and `gmd show`."""
import contextlib
import io
import json
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from ganymede_flow import api  # noqa: E402
from ganymede_flow.checker import check  # noqa: E402
from ganymede_flow.effects import render_prompt  # noqa: E402
from ganymede_flow.modules import compile_file, compile_stored, compile_text  # noqa: E402
from ganymede_flow.parser import GanymedeSyntaxError, parse  # noqa: E402
from ganymede_flow.prompts import dedent_block  # noqa: E402
from ganymede_flow_cli import cli  # noqa: E402

SRC = '''
type Ticket = { urgency: low | high, summary: Text, tags: [Text] }

agent summarize(tickets: [Ticket], strict: Bool, who: Text) -> Text
  { """
    Summarize these tickets for {who}.

    {for t in tickets}
    - [{t.urgency}] {t.summary}{for g in t.tags} #{g}{end}
    {end}
    {if strict}
    Mention only tickets that block a customer.
    {else}
    Mention every ticket.
    {end}
    """ }

flow brief(tickets: [Ticket], strict: Bool) -> Text {
  return summarize(tickets, strict, "on-call")
}
'''
TICKETS = [{"urgency": "high", "summary": "Down", "tags": ["db", "eu"]},
           {"urgency": "low", "summary": "Slow", "tags": []}]


def codes(src: str) -> list:
    return sorted(d.code for d in check(parse(src)))


def agent(src: str, name: str):
    unit = compile_text(src)
    assert not unit.errors, [(d.code, d.message) for d in unit.errors]
    return unit.chk.callables[name]


def diags(src: str) -> list:
    return [(d.code, d.pos.line, d.pos.col) for d in compile_text(src).diagnostics]


# ---------------------------------------------------------------- """ text
def test_text_blocks_drop_their_common_indentation():
    assert dedent_block("\n    a\n      b\n\n    c\n    ")[0] == "a\n  b\n\nc"
    assert dedent_block("one line")[0] == "one line"
    assert dedent_block("first\n    second\n    ")[0] == "first\nsecond"
    assert dedent_block("\r\n  x\r\n  y\r\n  ")[0] == "x\ny"


def test_text_blocks_work_anywhere_a_text_does():
    src = 'flow f(x: Text) -> Text {\n  let s = """\n      He said "hi" \\n\n        indented\n      """\n  return s\n}\n'
    assert codes(src) == []
    let = parse(src).decls[0].body[0]
    assert let.value.value == 'He said "hi" \\n\n  indented'           # no escapes in """ text


def test_a_prompt_renders_its_template():
    a = agent(SRC, "summarize")
    text = render_prompt(a, {"tickets": TICKETS, "strict": False, "who": "Ann"})
    assert text == ("Summarize these tickets for Ann.\n\n- [high] Down #db #eu\n- [low] Slow\n"
                    "Mention every ticket.\n")
    assert render_prompt(a, {"tickets": [], "strict": True, "who": "B"}).endswith(
        "for B.\n\nMention only tickets that block a customer.\n")


def test_template_details():
    src = ('type R = { n: Int, ok: Bool }\nagent a(r: R, xs: [R], s: Text) -> Text '
           '{ "{{x} {r} {if not r.ok}no{else}yes{end}{for x in xs}[{x.n}]{end} {s}" }\n')
    a = agent(src, "a")
    out = render_prompt(a, {"r": {"n": 1, "ok": True}, "xs": [{"n": 2, "ok": False}, {"n": 3, "ok": True}],
                            "s": "{end"})
    assert out == '{x} {"n": 1, "ok": true} yes[2][3] {end'
    assert render_prompt(agent('agent a(m: Text) -> Text { "{ \\"json\\": {m} }" }\n', "a"), {"m": "v"}) == \
        '{ "json": v }'


def test_a_prompt_is_sent_as_rendered():
    with tempfile.TemporaryDirectory() as d:
        (Path(d) / "main.gmd").write_text(SRC, encoding="utf-8")
        with api.Project(d, mock={"summarize": ["ok"]}, journal=":memory:") as p:
            provider = p._provider_now()
            p._provider = provider
            assert p.run("brief", TICKETS, True).value() == "ok"
            sent = provider.calls[0]["messages"][-1]["content"]
            assert '- ["high"] Down #db #eu' in sent and "block a customer" in sent and "{for" not in sent


# ---------------------------------------------------------------- checks
def test_tags_must_pair_up_e096():
    assert "E096" in codes('agent a(b: Bool) -> Text { "{if b} x" }\n')
    assert "E096" in codes('agent a(b: Bool) -> Text { "x {end}" }\n')
    assert "E096" in codes('agent a(b: Bool) -> Text { "x {else}" }\n')
    assert "E096" in codes('agent a(b: Bool) -> Text { "{if b}1{else}2{else}3{end}" }\n')
    assert codes('agent a(b: Bool) -> Text { "{if b}1{else}2{end}" }\n') == []


def test_for_needs_a_list_and_if_a_bool_e097():
    assert "E097" in codes('agent a(n: Int) -> Text { "{for x in n}{x}{end}" }\n')
    assert "E097" in codes('agent a(s: Text) -> Text { "{if s}y{end}" }\n')
    assert "E097" not in codes('agent a(s: [Text], b: Bool) -> Text { "{for x in s}{x}{end}{if not b}n{end}" }\n')


VARIANTS = '''
type Urgency = low | normal | high
type Ticket = { urgency: Urgency, summary: Text }
agent a(t: Ticket, ts: [Ticket], b: Bool) -> Text
  { """
    {if t.urgency == high}
    Page someone.
    {else if t.urgency == normal}
    Reply today.
    {else if not b}
    Reply this week.
    {else}
    No rush.
    {end}
    {for x in ts}{if x.urgency != low}!{end}{end}
    """ }
'''


def test_if_matches_variants():
    from ganymede_flow.values import Variant
    a = agent(VARIANTS, "a")

    def show(u, b=False, others=()):
        return render_prompt(a, {"t": {"urgency": Variant(u), "summary": "s"}, "b": b,
                                 "ts": [{"urgency": Variant(o), "summary": "s"} for o in others]})
    assert show("high", others=["low", "high", "normal"]) == "Page someone.\n!!"
    assert show("normal") == "Reply today.\n"
    assert show("low") == "Reply this week.\n"
    assert show("low", b=True) == "No rush.\n"


def test_else_if_pairs_up_e096():
    assert codes('agent a(b: Bool, c: Bool) -> Text { "{if b}1{else if c}2{end}" }\n') == []
    assert codes('agent a(b: Bool, c: Bool) -> Text { "{if b}1{else if c}2{else}3{end}{if c}4{end}" }\n') == []
    assert "E096" in codes('agent a(b: Bool, c: Bool) -> Text { "{else if c}2{end}" }\n')
    assert "E096" in codes('agent a(b: Bool, c: Bool) -> Text { "{if b}1{else}2{else if c}3{end}" }\n')
    assert "E096" in codes('agent a(b: Bool, c: Bool) -> Text { "{if b}1{else if c}2" }\n')
    assert "E097" in codes('agent a(b: Bool, c: Text) -> Text { "{if b}1{else if c}2{end}" }\n')


def test_if_compares_only_variants_it_can_be_e098():
    base = 'type U = low | high\ntype R = { u: U, s: Text, p: done(Text) | open }\n'
    assert codes(base + 'agent a(r: R) -> Text { "{if r.u == high}x{end}{if r.p != open}y{end}" }\n') == []
    assert "E098" in codes(base + 'agent a(r: R) -> Text { "{if r.u == hihg}x{end}" }\n')
    assert "E098" in codes(base + 'agent a(r: R) -> Text { "{if r.s == high}x{end}" }\n')
    assert "E098" in codes(base + 'agent a(r: R, n: Int) -> Text { "{if n != low}x{end}" }\n')
    e = [d for d in compile_text(base + 'agent a(r: R) -> Text { "{if r.u == hihg}x{end}" }\n').diagnostics][0]
    assert "has no variant `hihg`" in e.message and "high" in e.help


def test_loop_variables_are_in_scope_only_inside_their_loop():
    assert "E050" in codes('agent a(s: [Text]) -> Text { "{for x in s}{x}{end} {x}" }\n')
    assert "E018" in codes('type R = { n: Int }\nagent a(s: [R]) -> Text { "{for x in s}{x.m}{end}" }\n')
    assert "E050" in codes('agent a(s: [Text]) -> Text { "{for x in nope}{x}{end}" }\n')


def test_positions_inside_text_blocks():
    src = 'agent a(t: Text) -> Text\n  { """\n    ok {t}\n      {nope}\n    """ }\n'
    assert diags(src) == [("E050", 4, 7)]
    src = 'agent a(t: Text) -> Text { """first {nope}\n  x""" }\n'
    assert diags(src) == [("E050", 1, 37)]


# ---------------------------------------------------------------- prompt files
def project(prompt: str, gmd: str = 'agent c(m: Text) -> Text { file "prompts/c.md" }\n'
            'flow go(m: Text) -> Text {\n  return c(m)\n}\n') -> Path:
    d = Path(tempfile.mkdtemp())
    (d / "ganymede.toml").write_text('[project]\nname = "t"\n', encoding="utf-8")
    (d / "prompts").mkdir()
    (d / "prompts" / "c.md").write_text(prompt, encoding="utf-8")
    (d / "main.gmd").write_text(gmd, encoding="utf-8")
    return d


def test_a_prompt_file_is_read_and_checked():
    d = project("Classify this:\n{m}\n")
    unit = compile_file(d / "main.gmd")
    assert unit.diagnostics == []
    assert render_prompt(unit.chk.callables["c"], {"m": "hi"}) == "Classify this:\nhi\n"
    d = project("Classify:\n\n  {nope}\n")
    unit = compile_file(d / "main.gmd")
    (e,) = unit.diagnostics
    assert (e.code, e.pos.file, e.pos.line, e.pos.col) == ("E050", "prompts/c.md", 3, 3)
    assert "c.md:3:3" in unit.render(e).replace("\\", "/")


def test_bad_prompt_files_are_e070():
    for written in ("nope.md", "/abs.md", "main.gmd", "C:/x.md", ""):
        d = project("x", f'agent c(m: Text) -> Text {{ file "{written}" }}\n')
        assert [x.code for x in compile_file(d / "main.gmd").diagnostics] == ["E070"], written
    d = project("x")
    (d / "prompts" / "c.md").write_bytes(b"\xff\xfe bad")
    assert [x.code for x in compile_file(d / "main.gmd").diagnostics] == ["E070"]


def test_file_is_not_a_keyword():
    assert codes('tool read(file: Text) -> Text needs [] = python "m:f"\n') == []
    with pytest.raises(GanymedeSyntaxError, match="file"):
        parse('agent c(m: Text) -> Text { prompt "x.md" }\n')


def test_prompt_files_travel_with_the_run():
    d = project("Old prompt {m}")
    unit = compile_file(d / "main.gmd")
    bundle = json.loads(unit.stored)
    assert bundle["prompts"] == {"prompts/c.md": "Old prompt {m}"}
    assert unit.fresh()
    (d / "prompts" / "c.md").write_text("New prompt {m}", encoding="utf-8")
    assert not unit.fresh()
    again = compile_stored(unit.stored, d / "main.gmd")
    assert render_prompt(again.chk.callables["c"], {"m": "x"}) == "Old prompt x"


def test_a_project_rereads_a_changed_prompt_file():
    d = project("First {m}")
    with api.Project(d, mock={"c": ["ok"]}, journal=":memory:") as p:
        provider = p._provider_now()
        p._provider = provider
        p.run("go", "a")
        (d / "prompts" / "c.md").write_text("Second {m}", encoding="utf-8")
        p.run("go", "b")
        assert [c["messages"][-1]["content"] for c in provider.calls] == ["First a", "Second b"]


# ---------------------------------------------------------------- showing prompts
def gmd(*argv) -> tuple:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main([str(a) for a in argv])
    return code, out.getvalue(), err.getvalue()


def test_run_and_show_print_prompts():
    d = project("Classify:\n{m}\n")
    (d / "mock.json").write_text(json.dumps({"c": ["ok"]}), encoding="utf-8")
    code, out, err = gmd("run", d / "main.gmd", "go", "hello", "--mock", d / "mock.json", "--prompts",
                         "--journal", d / "j.db")
    assert code == 0 and "c prompt:" in err and "│ Classify:" in err and "│ hello" in err
    code, _, err = gmd("run", d / "main.gmd", "go", "hello", "--mock", d / "mock.json", "--journal", d / "j.db")
    assert "prompt:" not in err
    with api.Project(d, journal=d / "j.db") as p:
        run_id = p.runs()[0]["run_id"]
    (d / "prompts" / "c.md").write_text("Changed {m}", encoding="utf-8")
    code, out, _ = gmd("show", run_id, "--prompts", "--journal", d / "j.db")
    assert code == 0 and "│ Classify:" in out and "│ hello" in out and "Changed" not in out
