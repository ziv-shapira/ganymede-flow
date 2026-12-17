"""`partial(T)`: a result cut short by a budget, returned from `on_exceed` (docs/language.md, Budgets)."""
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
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


SRC = """
type Summary = { text: Text }
type Report = { summaries: [Summary] max 20 }
agent summarize(t: Text) -> Summary { "Summarize: {t}" }

flow summarize_all(tickets: [Text] max 20) -> Report | partial(Report) {
  let mut done: [Summary] = []
  within { calls: 3 } {
    for t in tickets max 20 { done = list.append(done, summarize(t)) }
  } on_exceed {
    return partial({ summaries: done })
  }
  return { summaries: done }
}

flow count(tickets: [Text] max 20) -> Int {
  match summarize_all(tickets) {
    Report(r)  => return list.len(r.summaries)
    partial(r) => return 0 - list.len(r.summaries)
  }
}

flow pass_on(tickets: [Text] max 20) -> Report | partial(Report) {
  match summarize_all(tickets) {
    Report(r)  => return r
    partial(r) => return partial(r)
  }
}
"""


def test_partial_needs_no_declaration():
    assert codes(SRC) == []


def test_partial_works_in_a_type_alias_too():
    src = SRC.replace("-> Report | partial(Report) {\n  let mut", "-> Weekly {\n  let mut") \
        + "\ntype Weekly = Report | partial(Report)\n"
    assert codes(src) == []


def test_each_flow_gives_partial_its_own_payload_type():
    src = SRC + """
flow lengths(xs: [Text] max 5) -> Int | partial(Int) {
  within { calls: 1 } { return list.len(xs) } on_exceed { return partial(0) }
}
"""
    assert codes(src) == []


def test_a_caller_must_handle_the_partial_case():
    src = SRC + """
flow careless(tickets: [Text] max 20) -> Int {
  let r: Report = summarize_all(tickets)
  return list.len(r.summaries)
}
"""
    assert "E012" in codes(src)
    no_arm = SRC.replace("    partial(r) => return 0 - list.len(r.summaries)\n", "")
    assert "E013" in codes(no_arm)


def test_the_payload_must_fit():
    src = SRC.replace("return partial({ summaries: done })", "return partial(done)")
    assert "E012" in codes(src)


def test_a_silent_partial_is_w009():
    src = SRC.replace("return partial({ summaries: done })", "return { summaries: done }")
    assert codes(src) == ["W009"]
    # a flow that does not declare `partial` is not told to
    plain = """
type Report = { n: Int }
flow f() -> Report { within { calls: 1 } { return { n: 1 } } on_exceed { return { n: 0 } } }
"""
    assert codes(plain) == []


def test_a_program_that_declares_its_own_partial_keeps_it():
    own = """
type Status = done | partial
flow f() -> Status { within { calls: 1 } { return done } on_exceed { return partial } }
"""
    assert codes(own) == []
    mixed = own + "flow g() -> Int | partial(Int) { return 1 }\n"
    assert "E003" in codes(mixed)


def test_try_has_nothing_to_catch_in_partial():
    assert "E071" in codes(SRC + "flow t() -> Int { let r = try partial(1)\n return 1 }\n")


def test_a_breach_returns_partial_and_callers_see_it():
    mock = {"summarize": [{"text": str(i)} for i in range(20)]}
    with project(SRC, mock) as app:
        assert app.run("count", ["a", "b"]).value() == 2
    with project(SRC, mock) as app:
        assert app.run("count", ["a", "b", "c", "d", "e"]).value() == -3
    with project(SRC, mock) as app:
        r = app.run("summarize_all", ["a", "b", "c", "d", "e"])
        assert r.value() == {"variant": "partial", "value": {"summaries": [{"text": "0"}, {"text": "1"},
                                                                           {"text": "2"}]}}
        complete = app.run("summarize_all", ["a"]).value()
        assert complete == {"variant": "Report", "value": {"summaries": [{"text": "0"}]}}


def test_the_result_schema_shows_the_partial_case():
    with project(SRC) as app:
        (s,) = [f for f in app.flow_schemas() if f["name"] == "summarize_all"]
        assert "partial" in json.dumps(s)
