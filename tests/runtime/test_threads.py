"""`memory N per thread`: an agent remembers its last N questions and answers across every run started with the
same thread id, kept in the journal (format 2), encrypted with it, and managed with `gmd threads`."""
import contextlib
import io
import json
import sqlite3
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "cli"))

import ganymede_flow  # noqa: E402
from ganymede_flow.checker import check  # noqa: E402
from ganymede_flow.journal import Journal, JournalKeyError, ThreadError, check_thread_id  # noqa: E402
from ganymede_flow.journal_crypto import MIN_KEY_LENGTH  # noqa: E402
from ganymede_flow.parser import GanymedeSyntaxError, parse  # noqa: E402
from ganymede_flow.project import HookConfig, ScheduleConfig, ServeConfig  # noqa: E402
from ganymede_flow.providers import MockProvider  # noqa: E402
from ganymede_flow_cli import cli  # noqa: E402

try:
    import cryptography  # noqa: F401
    HAS_CRYPTO = True
except ImportError:
    HAS_CRYPTO = False
needs_crypto = pytest.mark.skipif(not HAS_CRYPTO, reason='needs `pip install "ganymede-flow[encrypt]"`')
KEY = "k" * MIN_KEY_LENGTH
OTHER_KEY = "o" * MIN_KEY_LENGTH

SOURCE = """
agent tutor(q: Text) -> Text
  memory 2 per thread
  { "Answer: {q}" }
agent scratch(q: Text) -> Text memory 2 { "Scratch: {q}" }
flow ask(q: Text) -> Text {
  let s = scratch(q)
  return tutor(q)
}
flow plain(q: Text) -> Text {
  return scratch(q)
}
flow wait(q: Text) -> Text {
  let a = tutor(q)
  await human.approve(a)
  return tutor("after")
}
"""


def project(source: str = SOURCE) -> Path:
    d = Path(tempfile.mkdtemp())
    (d / "ganymede.toml").write_text('[project]\nname = "t"\n', encoding="utf-8")
    (d / "main.gmd").write_text(source, encoding="utf-8")
    return d


def load(root, script: dict, **kw):
    """A project whose runs all share one scripted provider, so a test can see what every call sent."""
    app = ganymede_flow.load(root, provider=MockProvider(script), **kw)
    app.mock_provider = app._provider
    return app


def sent(app, label: str) -> list:
    """What each call of agent `label` sent the model, as (role, text) pairs."""
    return [[(m["role"], m["content"]) for m in c["messages"]] for c in app.mock_provider.calls if c["label"] == label]


def codes(src: str) -> list:
    return sorted(d.code for d in check(parse(src)))


# ---------------------------------------------------------------- syntax and checking
def test_per_thread_is_a_memory_clause():
    agent = next(d for d in parse(SOURCE).decls if getattr(d, "name", "") == "tutor")
    assert agent.memory == 2 and agent.per_thread
    other = next(d for d in parse(SOURCE).decls if getattr(d, "name", "") == "scratch")
    assert other.memory == 2 and not other.per_thread
    assert codes(SOURCE) == []


def test_per_and_thread_are_keywords():
    for name in ("per", "thread"):
        with pytest.raises(GanymedeSyntaxError):
            parse(f"flow f(x: Text) -> Text {{\n  let {name} = x\n  return x\n}}")
    with pytest.raises(GanymedeSyntaxError):
        parse('agent a(q: Text) -> Text memory 2 per run { "{q}" }')


def test_a_thread_agent_cannot_run_in_parallel():
    src = SOURCE + "flow many(qs: [Text]) -> [Text] {\n  return par for q in qs max 3 { tutor(q) }\n}"
    assert codes(src) == ["E084"]


def test_memory_per_thread_must_be_at_least_1():
    assert codes('agent a(q: Text) -> Text memory 0 per thread { "{q}" }') == ["E085"]


# ---------------------------------------------------------------- thread ids
def test_a_flow_that_may_call_a_thread_agent_needs_a_thread():
    with load(project(), {"tutor": ["T"], "scratch": ["S"]}, journal=":memory:") as app:
        with pytest.raises(ganymede_flow.GanymedeUsageError, match="needs a thread") as e:
            app.run("ask", "x")
        assert "`tutor`" in str(e.value) and app.runs() == []           # refused before a run was created
        assert app.run("plain", "x").value() == "S"                       # this one never calls `tutor`


def test_thread_ids_are_checked():
    for bad in ("", "   ", "a\nb", "tab\there", "x" * 201, 7):
        with pytest.raises(ThreadError):
            check_thread_id(bad)
    for good in ("user-42", "conversation 7", "ü" * 200, "a/b:c"):
        assert check_thread_id(good) == good
    with load(project(), {"tutor": ["T"], "scratch": ["S"]}, journal=":memory:") as app:
        with pytest.raises(ganymede_flow.GanymedeUsageError, match="printable"):
            app.run("ask", "x", thread="a\x00b")


# ---------------------------------------------------------------- remembering across runs
def test_a_thread_remembers_across_runs_and_another_thread_starts_fresh():
    script = {"tutor": ["A1", "A2", "B1"], "scratch": ["S"]}
    with load(project(), script, journal=":memory:") as app:
        assert app.run("ask", "one", thread="alice").value() == "A1"
        assert app.run("ask", "two", thread="alice").value() == "A2"
        assert app.run("ask", "hi", thread="bob").value() == "B1"
        calls = sent(app, "tutor")
        assert calls[0] == [("user", "Answer: one")]
        assert calls[1] == [("user", "Answer: one"), ("assistant", "A1"), ("user", "Answer: two")]
        assert calls[2] == [("user", "Answer: hi")]                               # bob saw nothing of alice's
        assert sent(app, "scratch")[1] == [("user", "Scratch: two")]              # `memory 2` alone: per run


def test_only_the_last_n_are_kept_across_runs():
    with load(project(), {"tutor": ["A1", "A2", "A3", "A4"], "scratch": ["S"]}, journal=":memory:") as app:
        for q in ("one", "two", "three", "four"):
            app.run("ask", q, thread="t")
        assert sent(app, "tutor")[3] == [("user", "Answer: two"), ("assistant", "A2"),
                                         ("user", "Answer: three"), ("assistant", "A3"), ("user", "Answer: four")]
        assert len(app.thread_memory("t")) == 4          # all kept; each call is shown only its last 2


def test_a_resumed_run_sees_the_thread_as_it_was_when_it_started(tmp_path):
    root = project()
    script = {"tutor": ["W1", "OTHER", "W2"], "scratch": ["S"]}
    with load(root, script, journal=tmp_path / "j.db") as app:
        waiting = app.run("wait", "first", thread="t")
        assert waiting.suspended
        assert app.run("ask", "meanwhile", thread="t").value() == "OTHER"     # another run adds to the thread
        done = app.resume(waiting.run_id, approve=True)
        assert done.value() == "W2"
        last = sent(app, "tutor")[-1]
        # its own earlier call, rebuilt from the journal; not the exchange the other run added after it started
        assert last == [("user", "Answer: first"), ("assistant", "W1"), ("user", "Answer: after")]
        memory = app.thread_memory("t")
        assert [(e["question"], e["answer"]) for e in memory] == [
            ("Answer: first", "W1"), ("Answer: meanwhile", "OTHER"), ("Answer: after", "W2")]   # nothing twice
        assert {e["run_id"] for e in memory} == {waiting.run_id, app.runs(thread="t")[0]["run_id"]}


def test_a_replayed_step_whose_exchange_was_never_written_adds_it(tmp_path):
    """If a process stopped between finishing the step and keeping its exchange, the replay keeps it."""
    root = project()
    with load(root, {"tutor": ["W1", "W2"], "scratch": ["S"]}, journal=tmp_path / "j.db") as app:
        waiting = app.run("wait", "first", thread="t")
        app.journal.db.execute("DELETE FROM thread_memory")
        app.journal.db.commit()
        app.resume(waiting.run_id, approve=True)
        assert [e["answer"] for e in app.thread_memory("t")] == ["W1", "W2"]


def test_threads_are_listed_shown_and_cleared():
    with load(project(), {"tutor": ["A1", "A2", "B1"], "scratch": ["S"]}, journal=":memory:") as app:
        a1 = app.run("ask", "one", thread="alice")
        app.run("ask", "two", thread="alice")
        app.run("ask", "hi", thread="bob")
        app.run("plain", "x")
        threads = {t["thread"]: t for t in app.threads()}
        assert set(threads) == {"alice", "bob"}
        assert threads["alice"]["runs"] == 2 and threads["alice"]["exchanges"] == 2
        assert threads["alice"]["agents"] == ["tutor"]
        assert [r["thread"] for r in app.runs(thread="alice")] == ["alice", "alice"]
        assert app.thread_memory("alice")[0] == {**app.thread_memory("alice")[0], "agent": "tutor",
                                                 "run_id": a1.run_id, "answer": "A1"}
        assert app.clear_thread("alice", agent="someone_else") == 0
        assert app.clear_thread("alice") == 2
        assert app.thread_memory("alice") == [] and len(app.runs(thread="alice")) == 2   # the runs stay
        app.run("ask", "three", thread="alice")
        assert sent(app, "tutor")[-1] == [("user", "Answer: three")]                     # forgotten


# ---------------------------------------------------------------- encryption
def raw_memory(db: Path) -> str:
    con = sqlite3.connect(db)
    try:
        return json.dumps([list(r) for r in con.execute("SELECT * FROM thread_memory")])
    finally:
        con.close()


@needs_crypto
def test_thread_memory_is_encrypted_and_bound_to_its_thread(tmp_path, monkeypatch):
    monkeypatch.setenv("GANYMEDE_JOURNAL_KEY", KEY)
    db = tmp_path / "j.db"
    with load(project(), {"tutor": ["SECRET-ANSWER", "A2"], "scratch": ["S"]}, journal=db) as app:
        app.run("ask", "secret-question", thread="t")
        assert app.thread_memory("t")[0]["answer"] == "SECRET-ANSWER"
    text = raw_memory(db)
    assert "SECRET-ANSWER" not in text and "secret-question" not in text and "gmd-enc1:" in text
    con = sqlite3.connect(db)
    con.execute("UPDATE thread_memory SET thread='u'")                    # moved to another thread
    con.commit()
    con.close()
    with Journal(db, key=KEY) as j, pytest.raises(JournalKeyError):
        j.thread_exchanges("u")


@needs_crypto
def test_with_a_key_plain_thread_memory_is_not_given_to_a_model(tmp_path, monkeypatch):
    db = tmp_path / "j.db"
    root = project()
    with load(root, {"tutor": ["PLAIN"], "scratch": ["S"]}, journal=db) as app:        # no key yet
        app.run("ask", "one", thread="t")
    monkeypatch.setenv("GANYMEDE_JOURNAL_KEY", KEY)
    with load(root, {"tutor": ["A2"], "scratch": ["S"]}, journal=db) as app:
        r = app.run("ask", "two", thread="t")
        assert r.status == "error" and "not encrypted" in r.message and "gmd journal encrypt" in r.message
        assert sent(app, "tutor") == []                                    # the model never saw it
        app.journal.encrypt_all()
        assert "PLAIN" not in raw_memory(db)
        assert app.resume(r.run_id).value() == "A2"
        assert sent(app, "tutor")[-1][:2] == [("user", "Answer: one"), ("assistant", "PLAIN")]


@needs_crypto
def test_rekey_reseals_thread_memory(tmp_path):
    db = tmp_path / "j.db"
    with Journal(db, key=KEY) as j:
        j.create_run("run_a", "f", {}, "src", None, [], thread="t")
        j.add_exchange("t", "tutor", "run_a", "0", "Q", "A")
        before = raw_memory(db)
    with Journal(db, key=OTHER_KEY) as j:
        assert j.rekey(KEY, "OLD") >= 2
        assert j.thread_history("t", "tutor", None, 5) == [("Q", "A")]
    assert raw_memory(db) != before
    with Journal(db, key=KEY) as j, pytest.raises(JournalKeyError):
        j.thread_history("t", "tutor", None, 5)


# ---------------------------------------------------------------- the command line
def gmd(*argv) -> tuple:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = cli.main([*argv])
        except SystemExit as e:
            code = e.code if isinstance(e.code, int) else str(e.code)
    return code, out.getvalue(), err.getvalue()


def test_the_cli_runs_in_a_thread_and_manages_threads(tmp_path):
    root = project()
    mock = tmp_path / "mock.json"
    mock.write_text(json.dumps({"tutor": ["CLI-ANSWER"], "scratch": ["S"]}), encoding="utf-8")
    db = str(tmp_path / "j.db")
    main = str(root / "main.gmd")
    code, _, _ = gmd("run", main, "ask", "x", "--mock", str(mock), "--journal", db)
    assert "needs a thread" in str(code) and "--thread" in str(code)
    code, _, _ = gmd("run", main, "ask", "hello", "--mock", str(mock), "--journal", db, "--thread", "cli-t", "--quiet")
    assert code == 0
    code, out, _ = gmd("threads", "--journal", db)
    assert code == 0 and "cli-t" in out and "1 run" in out and "1 exchange" in out and "tutor" in out
    code, out, _ = gmd("threads", "show", "cli-t", "--journal", db)
    assert code == 0 and "Answer: hello" in out and "CLI-ANSWER" in out
    code, out, _ = gmd("runs", "--thread", "cli-t", "--journal", db)
    assert code == 0 and "thread=cli-t" in out
    code, _, _ = gmd("threads", "clear", "--journal", db)
    assert "needs a thread id" in str(code)
    code, out, _ = gmd("threads", "clear", "cli-t", "--journal", db)
    assert code == 0 and "forgot 1 exchange" in out
    code, out, _ = gmd("threads", "show", "cli-t", "--journal", db)
    assert "remembers nothing" in out


# ---------------------------------------------------------------- gmd serve
def test_the_http_api_starts_runs_in_a_thread_and_manages_threads():
    from tests.cli.test_serve import ADMIN, Api
    with Api(script={"tutor": ["H1"], "scratch": ["S"]}, program=parse(SOURCE)) as http:
        status, body, _ = http.request("POST", "/runs", {"flow": "ask", "args": ["x"]}, ADMIN)
        assert status == 400 and body["error"]["code"] == "bad_thread"
        status, body, _ = http.request("POST", "/runs", {"flow": "ask", "args": ["x"], "thread": 5}, ADMIN)
        assert status == 400 and body["error"]["code"] == "bad_thread"
        status, body, _ = http.request("POST", "/runs", {"flow": "ask", "args": ["x"], "thread": "u 1"}, ADMIN)
        assert status == 202 and body["thread"] == "u 1"
        http.fx.wait()
        status, body, _ = http.request("GET", "/runs?thread=u%201", token=ADMIN)
        assert [r["thread"] for r in body["runs"]] == ["u 1"]
        status, body, _ = http.request("GET", "/threads", token=ADMIN)
        assert status == 200 and body["threads"][0]["thread"] == "u 1" and body["threads"][0]["exchanges"] == 1
        status, body, _ = http.request("GET", "/threads/u%201", token=ADMIN)
        assert status == 200 and body["memory"][0]["answer"] == "H1"
        status, body, _ = http.request("GET", "/threads/nobody", token=ADMIN)
        assert status == 404 and body["error"]["code"] == "unknown_thread"
        status, body, _ = http.request("DELETE", "/threads/u%201", token=ADMIN)
        assert status == 200 and body == {"thread": "u 1", "forgotten": 1}
        status, body, _ = http.request("GET", "/threads/u%201", token=ADMIN)
        assert status == 200 and body["memory"] == []                   # its run is still there


def test_the_approver_token_cannot_see_threads():
    from tests.cli.test_serve import APPROVER, Api
    with Api(script={"tutor": ["H1"], "scratch": ["S"]}, program=parse(SOURCE)) as http:
        for method in ("GET", "DELETE"):
            status, _, _ = http.request(method, "/threads/x", token=APPROVER)
            assert status == 403


def test_serve_refuses_hooks_and_schedules_on_flows_that_need_a_thread(monkeypatch):
    from tests.cli.test_serve import Fixture
    monkeypatch.setenv("HOOK_SECRET", "s")
    cfg = ServeConfig(hooks=[HookConfig("h", "ask", "HOOK_SECRET")],
                      schedules=[ScheduleConfig("s", "ask", args=["x"], every_ms=60_000)])
    with Fixture(program=parse(SOURCE), config=cfg) as fx:
        problems = fx.service.validate()
        assert any(p.startswith("hook `h`") and "without a thread" in p for p in problems), problems
        assert any(p.startswith("schedule `s`") and "without a thread" in p for p in problems), problems
