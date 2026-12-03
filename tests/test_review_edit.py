"""`human.review` with an edited value: `approved | edited(T) | rejected(Text)`, and the ways a reviewer sends an
edit (Python, `gmd resume --edit`, HTTP, the console). A bad edit is refused and the run keeps waiting."""
import contextlib
import copy
import io
import json
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import ganymede_flow  # noqa: E402
from ganymede_flow import api  # noqa: E402
from ganymede_flow.checker import check  # noqa: E402
from ganymede_flow.effects import NO_EDIT, LiveEffects  # noqa: E402
from ganymede_flow.journal import Journal  # noqa: E402
from ganymede_flow.parser import parse  # noqa: E402
from ganymede_flow.providers import MockProvider  # noqa: E402
from ganymede_flow.trace import Tracer  # noqa: E402
from ganymede_flow.typeops import EditType, TypeEnv, variants_to_json  # noqa: E402
from ganymede_flow import nodes as N  # noqa: E402
from ganymede_flow_cli import cli  # noqa: E402
from ganymede_flow_cli.serve import Service, ServiceError  # noqa: E402

SRC = """
type Draft = Text max 20
type Memo  = { title: Text, words: Int in 0..500 }
agent writer(spec: Text) -> Text { "Write {spec}" }
agent memo(spec: Text) -> Memo { "Memo {spec}" }

flow text(spec: Text) -> Text {
  let d: Draft = writer(spec)
  match human.review(d) {
    approved      => return d
    edited(e)     => return e
    rejected(why) => return "rejected: " + why
  }
}

flow record(spec: Text) -> Text {
  let m = memo(spec)
  match human.review(m) {
    approved  => return m.title
    edited(e) => return e.title + " / " + text.of(e.words)
    rejected(why) => return why
  }
}

flow gate(spec: Text) -> Text {
  await human.approve(spec)
  return spec
}

flow twice(spec: Text) -> Text {
  let d: Draft = writer(spec)
  let r = human.review(d)
  await human.approve(spec)
  match r {
    approved      => return d
    edited(e)     => return e
    rejected(why) => return why
  }
}
"""
SCRIPT = {"writer": ["first draft"], "memo": [{"title": "Plan", "words": 120}]}


def codes(src: str) -> list:
    return sorted(d.code for d in check(parse(src)))


def project() -> Path:
    d = Path(tempfile.mkdtemp())
    (d / "ganymede.toml").write_text('[project]\nname = "t"\n', encoding="utf-8")
    (d / "main.gmd").write_text(SRC, encoding="utf-8")
    return d


# ---------------------------------------------------------------- checking
def test_the_result_has_an_edited_arm_of_the_reviewed_type():
    assert codes(SRC) == []
    missing = SRC.replace("    edited(e)     => return e\n    rejected(why) => return \"rejected: \" + why",
                          "    rejected(why) => return \"rejected: \" + why")
    assert "E013" in codes(missing)                                   # an edit must be handled
    wrong = SRC.replace('e.title + " / " + text.of(e.words)', "e.titel")
    assert "E018" in codes(wrong)                                     # `e` is a Memo


def test_the_journal_keeps_the_declared_type_with_its_limits():
    prog = parse(SRC)
    check(prog)
    flow = next(d for d in prog.decls if isinstance(d, N.FlowDecl) and d.name == "text")
    review = flow.body[1].subject
    assert review.review_type == [{"name": "Draft"}]
    assert variants_to_json([N.Variant("Text", limits=N.Limits(max=5, range=None))]) == \
        [{"name": "Text", "limits": {"max": 5}}]


# ---------------------------------------------------------------- Python
def test_approve_edit_and_reject_from_python():
    with ganymede_flow.load(project(), mock=SCRIPT, journal=":memory:") as app:
        r = app.run("text", "a memo")
        assert r.suspended and r.awaiting["asking"] == "first draft"
        assert app.resume(r.run_id, edit="better draft").value() == "better draft"
        r = app.run("text", "a memo")
        assert app.resume(r.run_id, approve=True).value() == "first draft"
        r = app.run("text", "a memo")
        assert app.resume(r.run_id, approve=False, reason="no").value() == "rejected: no"
        r = app.run("record", "x")
        assert app.resume(r.run_id, edit={"title": "Better", "words": 90}).value() == "Better / 90"


def test_a_bad_edit_is_refused_and_the_run_keeps_waiting():
    with ganymede_flow.load(project(), mock=SCRIPT, journal=":memory:") as app:
        r = app.run("text", "a memo")
        with pytest.raises(api.GanymedeUsageError, match="more than the limit of 20"):
            app.resume(r.run_id, edit="this edit is far longer than twenty characters")      # Draft's limit
        assert app.get(r.run_id).status == "suspended"
        assert app.resume(r.run_id, edit="short").value() == "short"
        r = app.run("record", "x")
        with pytest.raises(api.GanymedeUsageError):
            app.resume(r.run_id, edit={"title": "T", "words": 9999})                         # outside 0..500
        with pytest.raises(api.GanymedeUsageError):
            app.resume(r.run_id, edit={"title": "T"})                                        # missing field
        with pytest.raises(api.GanymedeUsageError):
            app.resume(r.run_id, edit={"title": "T", "words": 1}, approve=False)
        assert app.get(r.run_id).status == "suspended"


def test_human_approve_cannot_be_edited():
    with ganymede_flow.load(project(), mock=SCRIPT, journal=":memory:") as app:
        r = app.run("gate", "x")
        with pytest.raises(api.GanymedeUsageError, match="only `human.review`"):
            app.resume(r.run_id, edit="y")
        assert app.get(r.run_id).status == "suspended"


def test_an_edit_is_journaled_and_replayed():
    with ganymede_flow.load(project(), mock=SCRIPT, journal=":memory:") as app:
        r = app.run("twice", "a memo")
        r = app.resume(r.run_id, edit="edited")
        assert r.suspended                                             # now waiting on human.approve
        review = next(s for s in app.journal.steps(r.run_id) if s["name"] == "human.review")
        assert json.loads(review["output"])["edited"] is True
        done = app.resume(r.run_id, approve=True)
        assert done.value() == "edited" and done.replayed >= 2         # the edit came back from the journal


# ---------------------------------------------------------------- the command line
def call_main(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(list(argv))
    return code, out.getvalue(), err.getvalue()


def test_gmd_resume_edit():
    d = project()
    mock, journal = d / "mock.json", d / "j.db"
    mock.write_text(json.dumps(SCRIPT), encoding="utf-8")
    common = ["--mock", str(mock), "--journal", str(journal), "--quiet"]
    _, _, err = call_main("run", str(d / "main.gmd"), "text", "x", *common)
    assert "--edit" in err
    run_id = next(w for w in err.split() if w.startswith("run_"))
    with pytest.raises(SystemExit, match="still waiting"):
        call_main("resume", run_id, "--edit", "x" * 30, *common)
    code, out, err = call_main("resume", run_id, "--edit", "plain, no quotes", *common)
    assert code == 0 and out.strip() == "plain, no quotes", err

    _, _, err = call_main("run", str(d / "main.gmd"), "record", "x", *common)
    run_id = next(w for w in err.split() if w.startswith("run_"))
    with pytest.raises(SystemExit, match="JSON"):
        call_main("resume", run_id, "--edit", "not json", *common)
    edit = d / "edit.json"
    edit.write_text('{"title": "From a file", "words": 3}\n', encoding="utf-8")
    code, out, _ = call_main("resume", run_id, "--edit-file", str(edit), *common)
    assert code == 0 and out.strip() == "From a file / 3"


# ---------------------------------------------------------------- HTTP (the service behind it)
def test_the_http_service_checks_an_edit_before_resuming():
    d = project()
    with Journal(d / "j.db") as j:
        svc = Service(d, j, None, provider_factory=lambda: MockProvider(copy.deepcopy(SCRIPT)),
                      parse_fn=parse, log=lambda m: None)
        try:
            run = svc.start("text", ["x"], file="main.gmd")
            assert svc.wait_idle(20)
            run_id = run["run_id"]
            assert svc.summary(run_id)["awaiting"]["kind"] == "review"
            with pytest.raises(ServiceError) as e:
                svc.approve(run_id, True, "approver", None, "x" * 30)
            assert e.value.status == 400 and e.value.code == "invalid_edit"
            assert svc.summary(run_id)["status"] == "suspended"
            svc.approve(run_id, True, "approver", None, "from http")
            assert svc.wait_idle(20)
            s = svc.summary(run_id)
            assert s["result"] == "from http", s["error"]
        finally:
            svc.shutdown(grace=5)


# ---------------------------------------------------------------- the console
def test_the_console_offers_an_edit_and_asks_again_when_it_does_not_fit():
    chk_prog = parse(SRC)
    chk = check(chk_prog)
    answers = iter(["e", "far too long for a twenty character draft", "short"])
    fx = LiveEffects(type("C", (), {"callables": {}, "types": {}})(), None, Tracer(enabled=False),
                     input_fn=lambda prompt: next(answers), interactive=True)
    edit = EditType(TypeEnv({}), [{"name": "Text", "limits": {"max": 20}}])
    with contextlib.redirect_stderr(io.StringIO()) as err:
        assert fx.ask_person("draft", True, edit) == (True, None, "short")
    assert "does not fit" in err.getvalue()
    no = iter(["n", "too vague"])
    fx.input_fn = lambda prompt: next(no)
    with contextlib.redirect_stderr(io.StringIO()):
        assert fx.ask_person("draft", True, edit) == (False, "too vague", NO_EDIT)
