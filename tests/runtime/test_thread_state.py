"""`state NAME: T per thread`: typed facts a thread keeps across its runs. Reads are live and journaled, writes
replace the whole value, a value that no longer fits fails the read, and state can be shown, set and cleared from
the CLI, Python and HTTP."""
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
from ganymede_flow import GanymedeUsageError  # noqa: E402
from ganymede_flow.checker import check  # noqa: E402
from ganymede_flow.journal import Journal, JournalKeyError  # noqa: E402
from ganymede_flow.journal_crypto import MIN_KEY_LENGTH  # noqa: E402
from ganymede_flow.parser import GanymedeSyntaxError, parse  # noqa: E402
from ganymede_flow.providers import MockProvider  # noqa: E402
from ganymede_flow import testing  # noqa: E402
from ganymede_flow_cli import cli  # noqa: E402

try:
    import cryptography  # noqa: F401
    HAS_CRYPTO = True
except ImportError:
    HAS_CRYPTO = False
needs_crypto = pytest.mark.skipif(not HAS_CRYPTO, reason='needs `pip install "ganymede-flow[encrypt]"`')
KEY = "k" * MIN_KEY_LENGTH

SOURCE = """
type Profile = { name: Text, plan: free | pro, visits: Int in 0..100 }

state profile: Profile per thread = { name: "", plan: free, visits: 0 }

agent greet(name: Text, plan: free | pro) -> Text { "Greet {name}" }

flow visit(name: Text) -> Int {
  let p = thread.profile
  thread.profile = { p with name: name, visits: p.visits + 1 }
  return thread.profile.visits
}

flow plan() -> free | pro {
  return thread.profile.plan
}

flow nested(name: Text) -> Int {
  return visit(name)
}

flow wait(name: Text) -> Int {
  let before = thread.profile.visits
  await human.approve(before)
  thread.profile = { thread.profile with visits: before + 10 }
  return thread.profile.visits
}

flow greeting() -> Text {
  let p = thread.profile
  return greet(p.name, p.plan)
}

flow too_many(n: Int) -> Int {
  thread.profile = { name: "x", plan: free, visits: n }
  return 1
}

flow stateless(x: Text) -> Text {
  return x
}
"""


def project(source: str = SOURCE) -> Path:
    d = Path(tempfile.mkdtemp())
    (d / "ganymede.toml").write_text('[project]\nname = "t"\n', encoding="utf-8")
    (d / "main.gmd").write_text(source, encoding="utf-8")
    return d


def load(root, script=None, **kw):
    return ganymede_flow.load(root, provider=MockProvider(script or {}), **kw)


def codes(src: str) -> list:
    return [d.code for d in check(parse(src)) if d.is_error]


# ---------------------------------------------------------------- the checker
def test_the_checker_knows_states():
    base = 'type P = { n: Int in 0..10 }\nstate s: P per thread = { n: 0 }\n'
    assert codes(base + "flow f() -> Int { return thread.s.n }") == []
    assert codes(base + "flow f() -> Int { thread.s = { n: 1 }\n return 1 }") == []
    assert codes(base + "flow f() -> Int { thread.s = { thread.s with n: 2 }\n return 1 }") == []
    assert codes(base + "flow f() -> Int { return thread.t.n }") == ["E099"]           # not declared
    assert codes(base + "flow f() -> Int { thread.s.n = 3\n return 1 }") == ["E099"]  # one field alone
    assert codes(base + 'flow f() -> Int { thread.s = { n: "no" }\n return 1 }') == ["E012"]
    assert codes(base + "flow f() -> Int { thread.s = 3\n return 1 }") == ["E012"]
    assert "E012" in codes('type P = { n: Int }\nstate s: P per thread = { n: "no" }\n')
    assert codes('type P = { n: Int }\nagent a(x: Text) -> Int { "{x}" }\n'
                 'state s: P per thread = { n: a("x") }\n') == ["E099"]                  # a default only computes
    assert "E003" in codes('state s: Int per thread = 0\nstate s: Int per thread = 1\n')


def test_the_unknown_state_message_suggests_a_name():
    diags = check(parse('state profile: Int per thread = 0\nflow f() -> Int { return thread.profle }'))
    d = next(d for d in diags if d.code == "E099")
    assert "profle" in d.message and "profile" in (d.help or "")


def test_a_mock_cannot_use_state():
    src = SOURCE + """
test "t" {
  mock greet(n, p) = thread.profile.name
  expect greeting() == ""
}
"""
    assert "E094" in codes(src)


def test_state_is_a_keyword():
    with pytest.raises(GanymedeSyntaxError):
        parse("flow f(state: Text) -> Text { return state }")


# ---------------------------------------------------------------- running
def test_state_is_kept_per_thread_across_runs(tmp_path):
    with load(project(), journal=tmp_path / "j.db") as app:
        assert app.run("visit", "Ann", thread="a").value() == 1
        assert app.run("visit", "Ann", thread="a").value() == 2
        assert app.run("nested", "Bob", thread="b").value() == 1                     # through another flow
        assert app.run("plan", thread="a").value() == "free"
        assert app.thread_state("a") == {"profile": {"name": "Ann", "plan": "free", "visits": 2}}
        assert app.thread_state("b")["profile"]["name"] == "Bob"
        assert app.thread_state("nobody") == {}
        [a] = [t for t in app.threads() if t["thread"] == "a"]
        assert a["state"] == ["profile"] and a["exchanges"] == 0


def test_a_flow_that_uses_state_needs_a_thread(tmp_path):
    with load(project(), journal=tmp_path / "j.db") as app:
        with pytest.raises(GanymedeUsageError, match=r"thread\.profile.*needs a thread"):
            app.run("nested", "x")
        assert app.run("stateless", "x").value() == "x"
        assert app.runs() == [r for r in app.runs() if r["flow"] == "stateless"]     # no run was created


def test_reads_are_live_and_a_resumed_run_replays_what_it_read(tmp_path):
    with load(project(), journal=tmp_path / "j.db") as app:
        r = app.run("wait", "x", thread="t")
        assert r.status == "suspended"
        app.set_thread_state("t", "profile", {"name": "Set", "plan": "pro", "visits": 40})
        done = app.resume(r.run_id, approve=True)
        # `before` was read (and journaled) before the wait: 0. The read after the wait is live: it sees "Set".
        assert done.value() == 10
        assert app.thread_state("t")["profile"] == {"name": "Set", "plan": "pro", "visits": 10}
        steps = [s for s in app.journal.steps(r.run_id) if s["kind"] == "state" and s["sub"] == 0]
        assert len(steps) == 4                                                         # read, read, write, read


def test_a_replayed_write_is_not_written_again(tmp_path):
    with load(project(), journal=tmp_path / "j.db") as app:
        r = app.run("visit", "x", thread="t")
        assert r.value() == 1
        app.set_thread_state("t", "profile", {"name": "later", "plan": "free", "visits": 50})
        app.journal.set_status(r.run_id, "interrupted")
        assert app.resume(r.run_id).value() == 1                                       # replayed, not re-read
        assert app.thread_state("t")["profile"]["visits"] == 50                        # and not written again


def test_a_write_must_fit_the_limits_of_its_type(tmp_path):
    with load(project(), journal=tmp_path / "j.db") as app:
        r = app.run("too_many", 500, thread="t")
        assert r.status in ("failed", "error") and "limits" in r.message
        assert app.thread_state("t") == {}


def test_state_reaches_agents_only_as_arguments(tmp_path):
    provider = MockProvider({"greet": ["hi"]})
    with ganymede_flow.load(project(), provider=provider, journal=tmp_path / "j.db") as app:
        app.set_thread_state("t", "profile", {"name": "Dana", "plan": "pro", "visits": 0})
        assert app.run("greeting", thread="t").value() == "hi"


def test_a_value_that_no_longer_fits_fails_the_read_and_the_run_can_resume(tmp_path):
    db = tmp_path / "j.db"
    with load(project(), journal=db) as app:
        app.journal.set_state("t", "profile", {"name": "old", "visits": 1}, source="python")     # no `plan`
        r = app.run("visit", "x", thread="t")
        assert r.status == "error"
        assert "state `profile`" in r.message and "no longer fits" in r.message
        assert "gmd threads clear t --state profile" in r.message
        assert app.clear_thread("t", state="profile") == 1
        assert app.resume(r.run_id).value() == 1


def test_without_the_journal_state_cannot_be_used():
    from ganymede_flow.effects import LiveEffects
    from ganymede_flow.errors import FlowFail
    fx = LiveEffects.__new__(LiveEffects)
    with pytest.raises(FlowFail, match="needs the journal") as e:
        fx.state_read("profile", None)
    assert not e.value.catchable


# ---------------------------------------------------------------- setting and clearing from Python
def test_set_thread_state_checks_the_declared_type(tmp_path):
    with load(project(), journal=tmp_path / "j.db") as app:
        app.set_thread_state("t", "profile", {"name": "A", "plan": "pro", "visits": 3})
        assert app.run("plan", thread="t").value() == "pro"
        row = app.journal.thread_state("t")[0]
        assert row["source"] == "python" and row["run_id"] is None
        with pytest.raises(GanymedeUsageError, match="no `state profle`.*profile"):
            app.set_thread_state("t", "profle", {})
        with pytest.raises(GanymedeUsageError, match="state `profile`"):
            app.set_thread_state("t", "profile", {"name": "A", "plan": "gold", "visits": 3})
        with pytest.raises(GanymedeUsageError, match="state `profile`"):
            app.set_thread_state("t", "profile", {"name": "A", "plan": "pro", "visits": 300})   # limits too
        with pytest.raises(GanymedeUsageError):
            app.set_thread_state("", "profile", {"name": "A", "plan": "pro", "visits": 3})


def test_clear_thread_forgets_memory_and_state(tmp_path):
    src = SOURCE + """
agent tutor(q: Text) -> Text
  memory 3 per thread
  { "Answer: {q}" }
flow both(q: Text) -> Text {
  thread.profile = { name: q, plan: free, visits: 1 }
  return tutor(q)
}
"""
    with load(project(src), {"tutor": ["A1", "A2"]}, journal=tmp_path / "j.db") as app:
        app.run("both", "x", thread="t")
        assert app.clear_thread("t", agent="tutor") == 1                                 # memory only
        assert app.thread_state("t") != {}
        app.run("both", "y", thread="t")
        assert app.clear_thread("t") == 2                                                # 1 exchange + 1 value
        assert app.thread_state("t") == {} and app.thread_memory("t") == []


def test_idle_threads_forget_their_state(tmp_path):
    with load(project(), journal=tmp_path / "j.db") as app:
        app.run("visit", "x", thread="old")
        app.journal._exec("UPDATE thread_state SET ts = ts - 864000")
        app.journal._exec("UPDATE runs SET created = created - 864000, updated = updated - 864000")
        app.set_thread_state("fresh", "profile", {"name": "", "plan": "free", "visits": 0})
        assert app.expire_threads("5d", dry_run=True) == ["old"]                       # a write is activity
        assert app.expire_threads("5d") == ["old"]
        assert app.thread_state("old") == {} and app.thread_state("fresh") != {}


# ---------------------------------------------------------------- tests and FlowTester
def test_test_declarations_start_from_defaults_and_can_expect_state():
    src = SOURCE + """
test "two visits" {
  expect visit("Ann") == 1
  expect visit("Ann") == 2
  expect thread.profile.visits == 2
  expect thread.profile.name == "Ann"
}
test "fresh again" {
  expect thread.profile.visits == 0
  expect visit("Bob") == 1
}
"""
    prog = parse(src)
    chk = check(prog)
    assert not [d for d in chk if d.is_error]
    from ganymede_flow.modules import compile_file
    d = project(src)
    unit = compile_file(d / "main.gmd", parse=parse)
    results = [testing.run_test(unit.chk, t) for t in testing.tests_of(unit)]
    assert [(r.name, r.passed, r.message) for r in results] == [("two visits", True, ""), ("fresh again", True, "")]


def test_flow_tester_takes_starting_state_and_shows_the_result():
    with load(project()) as app:
        t = app.tester()
        assert t.run("visit", "Ann") == 1
        assert t.state == {"profile": {"name": "Ann", "plan": "free", "visits": 1}}
        assert t.run("visit", "Ann", state={"profile": {"name": "Z", "plan": "pro", "visits": 7}}) == 8
        assert t.state["profile"]["plan"] == "pro"
        assert t.run("plan") == "free"                                                   # each run starts afresh
        assert t.state == {}
        with pytest.raises(ganymede_flow.MockError, match="no `state nope`"):
            t.run("plan", state={"nope": 1})
        with pytest.raises(ganymede_flow.MockError, match="does not fit"):
            t.run("plan", state={"profile": {"name": "x"}})


# ---------------------------------------------------------------- the journal
def test_state_rows_are_bound_and_replaced(tmp_path):
    with Journal(tmp_path / "j.db") as j:
        assert j.get_state("t", "s") == (False, None)
        j.set_state("t", "s", {"a": 1}, run_id="run_00000001", step="2")
        j.set_state("t", "s", {"a": 2}, run_id="run_00000001", step="5")
        assert j.get_state("t", "s") == (True, {"a": 2})
        [row] = j.thread_state("t")
        assert row["step"] == "5" and row["source"] == "run"
        assert j.clear_thread("t", state="other") == (0, 0)
        assert j.clear_thread("t") == (0, 1)


@needs_crypto
def test_state_is_encrypted_and_bound_to_its_thread_and_name(tmp_path):
    db = tmp_path / "j.db"
    with Journal(db, key=KEY) as j:
        j.set_state("t", "s", {"secret": "SECRET-VALUE"})
        assert j.get_state("t", "s") == (True, {"secret": "SECRET-VALUE"})
    con = sqlite3.connect(db)
    try:
        raw = json.dumps([list(r) for r in con.execute("SELECT * FROM thread_state")])
        assert "SECRET-VALUE" not in raw and "gmd-enc1:" in raw
        con.execute("UPDATE thread_state SET thread='u'")                              # moved to another thread
        con.commit()
    finally:
        con.close()
    with Journal(db, key=KEY) as j, pytest.raises(JournalKeyError):
        j.get_state("u", "s")
    with Journal(db) as j, pytest.raises(JournalKeyError, match="encrypted state"):
        j.thread_state("u")


# ---------------------------------------------------------------- the command line
def gmd(*argv) -> tuple:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = cli.main([*argv])
        except SystemExit as e:
            code = e.code if isinstance(e.code, int) else str(e.code)
    return code, out.getvalue(), err.getvalue()


def test_the_cli_shows_and_clears_state(tmp_path):
    root = project()
    mock = tmp_path / "mock.json"
    mock.write_text("{}", encoding="utf-8")
    db = str(tmp_path / "j.db")
    main = str(root / "main.gmd")
    code, _, _ = gmd("run", main, "visit", "x", "--mock", str(mock), "--journal", db)
    assert "needs a thread" in str(code)
    code, _, _ = gmd("run", main, "visit", "Ann", "--mock", str(mock), "--journal", db, "--thread", "c", "--quiet")
    assert code == 0
    code, out, _ = gmd("threads", "--journal", db)
    assert code == 0 and "thread.profile" in out
    code, out, _ = gmd("threads", "show", "c", "--journal", db)
    assert code == 0 and "thread.profile" in out and '"Ann"' in out
    code, out, _ = gmd("threads", "clear", "c", "--state", "profile", "--journal", db)
    assert code == 0 and "forgot 0 exchanges and 1 state value of state `profile` in thread `c`" in out
    code, out, _ = gmd("threads", "show", "c", "--journal", db)
    assert "remembers nothing" in out


# ---------------------------------------------------------------- gmd serve
def test_the_http_api_shows_sets_and_clears_state():
    from tests.cli.test_serve import ADMIN, Api
    with Api(script={}, program=parse(SOURCE)) as http:
        status, body, _ = http.request("POST", "/runs", {"flow": "visit", "args": ["x"]}, ADMIN)
        assert status == 400 and body["error"]["code"] == "bad_thread" and "thread.profile" in body["error"]["message"]
        status, body, _ = http.request("PUT", "/threads/u%201/state/profile",
                                       {"value": {"name": "Dana", "plan": "pro", "visits": 4}}, ADMIN)
        assert status == 200 and body["value"]["plan"] == "pro"
        status, body, _ = http.request("PUT", "/threads/u%201/state/nope", {"value": 1}, ADMIN)
        assert status == 404 and body["error"]["code"] == "unknown_state"
        status, body, _ = http.request("PUT", "/threads/u%201/state/profile", {"value": {"name": 1}}, ADMIN)
        assert status == 400 and body["error"]["code"] == "bad_state"
        status, body, _ = http.request("PUT", "/threads/u%201/state/profile", {}, ADMIN)
        assert status == 400 and body["error"]["code"] == "bad_request"
        status, body, _ = http.request("POST", "/runs", {"flow": "visit", "args": ["x"], "thread": "u 1"}, ADMIN)
        assert status == 202
        http.fx.wait()
        status, body, _ = http.request("GET", "/threads/u%201", token=ADMIN)
        assert status == 200 and body["memory"] == []
        [s] = body["state"]
        assert s["name"] == "profile" and s["value"]["visits"] == 5 and s["source"] == "run" and s["run_id"]
        status, body, _ = http.request("GET", "/threads", token=ADMIN)
        assert [t["state"] for t in body["threads"]] == [["profile"]]
        status, body, _ = http.request("DELETE", "/threads/u%201?state=profile", token=ADMIN)
        assert status == 200 and body["forgotten"] == 1
        status, body, _ = http.request("GET", "/threads/u%201", token=ADMIN)
        assert body["state"] == []
