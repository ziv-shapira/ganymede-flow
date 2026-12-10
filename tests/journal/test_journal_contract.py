"""One set of checks for every journal backend (journal_store.JournalStore): SQLite, the in-memory mock and TinyDB.

A backend passes when it behaves the same here. The mock is what other tests can use instead of a file, and TinyDB
is a real file backend (`tinydb:FILE`); their file-specific tests are at the end."""
import json
import sys
import tempfile
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

pytest.importorskip("lark")

import ganymede_flow  # noqa: E402
from ganymede_flow import journal_tinydb  # noqa: E402
from ganymede_flow.doctor import check_journal  # noqa: E402
from ganymede_flow.journal import JOURNAL_FORMAT, Journal, JournalFormatError, ThreadError  # noqa: E402
from ganymede_flow.journal_backends import journal_exists, location_format, open_journal  # noqa: E402
from ganymede_flow.journal_crypto import JournalKeyError  # noqa: E402
from ganymede_flow.journal_docs import MemoryJournal, MemoryStore  # noqa: E402
from ganymede_flow.journal_store import JournalBackendError, JournalStore, is_backend_url  # noqa: E402
from ganymede_flow.project import JOURNAL_ENV, journal_location, load_manifest  # noqa: E402
from ganymede_flow.providers import MockProvider  # noqa: E402

KEY = "contract-test-key-0123456789abcdef0123"
OLD_KEY = "old-contract-test-key-0123456789abcdef"
BACKENDS = ["sqlite", "memory", "tinydb"]
_STORES: dict = {}


def make(kind, tmp_path, key=None, name="j"):
    if kind == "sqlite":
        return Journal(tmp_path / f"{name}.db", key)
    if kind == "memory":                                        # the same store again is the same "file" reopened
        return MemoryJournal(key, store=_STORES.setdefault(str(tmp_path / name), MemoryStore()))
    pytest.importorskip("tinydb")
    return open_journal(f"tinydb:{tmp_path / (name + '.json')}", key)


@pytest.fixture(params=BACKENDS)
def kind(request):
    return request.param


@pytest.fixture
def j(kind, tmp_path):
    with make(kind, tmp_path) as journal:
        yield journal


@pytest.fixture
def jk(kind, tmp_path):
    with make(kind, tmp_path, KEY) as journal:
        yield journal


def test_every_backend_is_a_journal_store(j):
    assert isinstance(j, JournalStore) and j.format == JOURNAL_FORMAT and not j.closed


# ---------------------------------------------------------------- runs
def test_a_run_and_its_status(j):
    j.create_run("run_1", "go", {"x": 1}, "src", "a.gmd", ["/d"], trigger="api")
    r = j.get_run("run_1")
    assert r["flow"] == "go" and r["status"] == "running" and r["trigger"] == "api" and r["thread"] is None
    assert r["args"] == '{"x":1}' and json.loads(r["base_dirs"]) == ["/d"] and r["thread_upto"] is None
    assert j.get_run("nope") is None
    j.set_status("run_1", "done", result={"v": 2})
    assert j.get_run("run_1")["status"] == "done" and j.get_run("run_1")["result"] == '{"v":2}'
    assert [x["run_id"] for x in j.list_runs(status="done")] == ["run_1"] and j.list_runs(status="failed") == []


def test_list_runs_is_newest_first_and_limited(j):
    for i in range(3):
        j.create_run(f"run_{i}", "go", {}, "src", None, [])
    ids = [r["run_id"] for r in j.list_runs()]
    assert sorted(ids) == ["run_0", "run_1", "run_2"] and len(j.list_runs(limit=2)) == 2
    assert set(j.list_runs()[0]) == {"run_id", "flow", "status", "created", "updated", "file_path", "trigger", "thread"}


def test_cancel_is_for_good(j):
    j.create_run("run_1", "go", {}, "src", None, [])
    assert j.cancel("run_1") and not j.cancel("run_1") and j.is_cancelled("run_1")
    j.set_status("run_1", "done")                                      # the code that ran it cannot undo it
    assert j.get_run("run_1")["status"] == "cancelled"
    j.create_run("run_2", "go", {}, "src", None, [])
    j.set_status("run_2", "done")
    assert not j.cancel("run_2") and not j.is_cancelled("run_2")


def test_orphans_become_interrupted_and_due_runs_are_found(j):
    j.create_run("run_1", "go", {}, "src", None, [])
    j.create_run("run_2", "go", {}, "src", None, [])
    j.set_status("run_2", "suspended", wake_at=50.0)
    assert j.mark_orphans() == ["run_1"]
    r = j.get_run("run_1")
    assert r["status"] == "interrupted" and "process stopped" in r["error"]
    assert j.due_runs(10.0) == [] and j.due_runs(60.0) == ["run_2"]


def test_idempotency_keys_keep_the_first_claim(j):
    j.create_run("run_1", "go", {}, "src", None, [])
    j.claim_key("k", "run_1")
    j.claim_key("k", "run_2")
    assert j.get_key("k") == "run_1" and j.get_key("other") is None


# ---------------------------------------------------------------- steps
def test_steps_replay_in_path_order_and_a_restart_drops_sub_rows(j):
    j.create_run("run_1", "go", {}, "src", None, [])
    for step in ("10", "3.1.0", "2", "3", "3.0.0"):
        j.record("run_1", step, "tool", "t", "go", "sha256:a", {"s": step}, step)
    assert [s["step"] for s in j.steps("run_1")] == ["2", "3", "3.0.0", "3.1.0", "10"]
    j.begin("run_1", "0", "agent", "hi", "go", "sha256:a", {"x": 1})
    j.add_sub("run_1", "0", 1, "tidy", "c1", {"text": "a"})
    j.add_sub("run_1", "0", 1, "tidy", "c1", {"text": "b"})            # replaced, not doubled
    j.finish_sub("run_1", "0", 1, True, {"content": "ok"}, 5)
    assert [s["input"] for s in j.subs("run_1", "0")] == ['{"text":"b"}']
    assert j.find_sub("run_1", "0", "c1")["status"] == "ok" and j.find_sub("run_1", "0", "zz") is None
    assert j.next_sub("run_1", "0") == 2
    j.begin("run_1", "0", "agent", "hi", "go", "sha256:a", {"x": 2})   # starting over drops the sub-rows
    assert j.subs("run_1", "0") == [] and j.get_step("run_1", "0")["rounds"] == 0 and j.next_sub("run_1", "0") == 1


def test_a_step_finishes_fails_or_breaches(j):
    j.create_run("run_1", "go", {}, "src", None, [])
    j.begin("run_1", 0, "agent", "hi", "go", "sha256:a", {"x": 1})
    j.finish("run_1", 0, {"out": 1}, rounds=2, tokens_in=3, tokens_out=4, duration_ms=5, cost=6)
    s = j.get_step("run_1", 0)
    assert (s["status"], s["output"], s["rounds"], s["tokens_in"], s["tokens_out"], s["cost"]) == \
        ("ok", '{"out":1}', 2, 3, 4, 6)
    j.mark_error("run_1", 0, "boom")
    assert j.get_step("run_1", 0)["status"] == "error" and j.get_step("run_1", 0)["error"] == "boom"
    j.mark_breach("run_1", 0, {"kind": "budget"}, 1, 2, 3, 4, 5)
    assert j.get_step("run_1", 0)["status"] == "breach" and j.get_step("run_1", 0)["cost"] == 5
    j.mark_caught("run_1", 0, {"kind": "k", "message": "é"})
    assert json.loads(j.get_step("run_1", 0)["error"]) == {"kind": "k", "message": "é"}
    j.set_started("run_1", 0)
    assert j.get_step("run_1", 0)["status"] == "started" and j.get_step("run_1", 0)["error"] is None


def test_pending_steps_and_when_to_wake(j):
    j.create_run("run_1", "go", {}, "src", None, [])
    j.pend("run_1", "4", "human", "human.approve", "go", "sha256:a", {})
    j.pend("run_1", "3", "time", "time.sleep", "go", "sha256:b", {}, output={"until": 90.0})
    j.pend("run_1", "5", "event", "event.wait", "go", "sha256:c", {}, output={"until": 70.0})
    assert [s["step"] for s in j.pending_steps("run_1")] == ["3", "4", "5"]
    assert j.pending_step("run_1")["step"] == "3" and j.next_wake("run_1") == 70.0
    assert j.pending_step("nope") is None and j.next_wake("nope") is None


def test_an_agent_checkpoint_keeps_the_spend(j):
    j.create_run("run_1", "go", {}, "src", None, [])
    j.begin("run_1", 0, "agent", "hi", "go", "sha256:a", {})
    assert j.load_checkpoint("run_1", 0) is None
    j.save_checkpoint("run_1", 0, [{"role": "user", "content": "hi"}], 2, {"in": 5, "out": 6, "cost": 7, "ms": 8})
    assert j.load_checkpoint("run_1", 0) == {"messages": [{"role": "user", "content": "hi"}], "rounds": 2,
                                             "spent": {"in": 5, "out": 6, "cost": 7, "ms": 8}}


# ---------------------------------------------------------------- events
def test_events_are_taken_oldest_first_once_per_wait(j):
    j.create_run("run_1", "go", {}, "src", None, [])
    first, second = j.add_event("run_1", "paid", {"a": 1}), j.add_event("run_1", "paid", {"a": 2})
    assert first < second and j.take_event("run_1", "nope", "3") == (False, None)
    assert j.take_event("run_1", "paid", "3") == (True, {"a": 1})
    assert j.take_event("run_1", "paid", "3") == (True, {"a": 1})      # the same wait gets the same event
    assert j.take_event("run_1", "paid", "4") == (True, {"a": 2})
    assert j.take_event("run_1", "paid", "5") == (False, None)
    assert [(e["name"], e["step"]) for e in j.events("run_1")] == [("paid", "3"), ("paid", "4")]


# ---------------------------------------------------------------- threads
def test_thread_memory_is_kept_once_per_step_and_read_up_to_a_point(j):
    j.create_run("run_1", "go", {}, "src", None, [], thread="t1")
    assert j.get_run("run_1")["thread_upto"] == 0
    for i in range(3):
        j.add_exchange("t1", "tutor", "run_1", str(i), f"q{i}", f"a{i}")
    j.add_exchange("t1", "tutor", "run_1", "1", "again", "again")      # a replay adds nothing
    j.add_exchange("t1", "other", "run_1", "9", "x", "y")
    assert [e["seq"] for e in j.thread_exchanges("t1")] == [1, 2, 3, 4]
    assert [e["agent"] for e in j.thread_exchanges("t1", "other")] == ["other"]
    assert j.thread_history("t1", "tutor", None, 2) == [("q1", "a1"), ("q2", "a2")]
    assert j.thread_history("t1", "tutor", 2, 5) == [("q0", "a0"), ("q1", "a1")]
    j.create_run("run_2", "go", {}, "src", None, [], thread="t1")
    assert j.get_run("run_2")["thread_upto"] == 4


def test_a_thread_id_is_checked(j):
    with pytest.raises(ThreadError):
        j.create_run("run_1", "go", {}, "src", None, [], thread="  ")


def test_thread_state(j):
    j.set_state("t", "count", 1)
    j.set_state("t", "count", 2, run_id="run_1", step=3, source="http:me")
    j.set_state("t", "name", {"a": [1]})
    assert j.get_state("t", "count") == (True, 2) and j.get_state("t", "zz") == (False, None)
    assert [s["name"] for s in j.thread_state("t")] == ["count", "name"]
    s = j.thread_state("t")[0]
    assert (s["run_id"], s["step"], s["source"]) == ("run_1", "3", "http:me")


def test_listing_clearing_and_expiring_threads(j):
    j.create_run("run_1", "go", {}, "src", None, [], thread="t1")
    j.set_status("run_1", "done")
    j.add_exchange("t1", "b", "run_1", "0", "q", "a")
    j.add_exchange("t1", "a", "run_1", "1", "q", "a")
    j.set_state("t1", "s", 1)
    j.set_state("t2", "s", 1)
    listed = {t["thread"]: t for t in j.list_threads()}
    assert listed["t1"]["runs"] == 1 and listed["t1"]["exchanges"] == 2 and listed["t1"]["agents"] == ["a", "b"]
    assert listed["t1"]["state"] == ["s"] and listed["t2"]["runs"] == 0 and listed["t2"]["state"] == ["s"]
    assert j.idle_threads(3600) == [] and j.idle_threads(3600, now=1e12) == ["t1", "t2"]
    j.create_run("run_2", "go", {}, "src", None, [], thread="t2")            # running: its thread is not idle
    assert j.idle_threads(3600, now=1e12) == ["t1"] and j.idle_threads(3600, now=1e12, thread="t2") == []
    assert j.expire_threads(3600, now=1e12) == {"t1": 3}
    assert j.thread_exchanges("t1") == [] and j.thread_state("t1") == [] and j.get_run("run_1") is not None
    assert j.clear_thread("t2", state="s") == (0, 1) and j.clear_thread("t2") == (0, 0)


# ---------------------------------------------------------------- encryption
def test_values_are_sealed_and_open_with_the_key(jk):
    jk.create_run("run_1", "go", {"secret": "hush"}, "src", None, [])
    assert jk.get_run("run_1")["args"] == '{"secret":"hush"}'
    jk.begin("run_1", 0, "agent", "hi", "go", "sha256:a", {"k": 1})
    jk.finish("run_1", 0, "out")
    assert jk.get_step("run_1", 0)["output"] == '"out"'
    assert jk.same_input(jk.get_step("run_1", 0)["input_hash"], "sha256:a")
    jk.refuse_unsealed("run_1")                                        # everything is sealed: no refusal
    jk.add_event("run_1", "e", 1)
    assert jk.take_event("run_1", "e", 2) == (True, 1)
    jk.set_state("t", "n", [1])
    assert jk.get_state("t", "n") == (True, [1])
    assert jk.encrypted_runs() == 1


def test_a_sealed_journal_needs_its_key_and_refuses_plain_values(kind, tmp_path):
    with make(kind, tmp_path, KEY) as j:
        j.create_run("run_1", "go", {"secret": "hush"}, "src", None, [])
        j.add_exchange("t", "a", "run_1", "0", "q", "a")
    with make(kind, tmp_path) as j:
        with pytest.raises(JournalKeyError):
            j.get_run("run_1")
        j.create_run("run_2", "go", {}, "src", None, [])
        j.add_exchange("t", "a", "run_2", "0", "plain q", "plain a")
    with make(kind, tmp_path, KEY) as j:
        with pytest.raises(JournalKeyError, match="not encrypted"):
            j.refuse_unsealed("run_2")
        with pytest.raises(JournalKeyError, match="not encrypted"):
            j.thread_history("t", "a", None, 5)
        assert j.encrypt_all() > 0 and j.encrypt_all() == 0
        j.refuse_unsealed("run_2")
        assert j.thread_history("t", "a", None, 5) == [("q", "a"), ("plain q", "plain a")]


def test_encrypt_all_and_rekey(kind, tmp_path):
    with make(kind, tmp_path) as j:
        j.create_run("run_1", "go", {"secret": "hush"}, "src", None, [])
        j.begin("run_1", 0, "agent", "hi", "go", "sha256:a", {"k": 1})
        j.add_event("run_1", "e", 1)
        j.add_exchange("t", "a", "run_1", "0", "q", "a")
        j.set_state("t", "n", 1)
    with make(kind, tmp_path, OLD_KEY) as j:
        n = j.encrypt_all()
        assert n > 0 and j.encrypted_runs() == 1
        j.refuse_unsealed("run_1")
    with make(kind, tmp_path, KEY) as j:
        assert j.rekey(OLD_KEY, "OLD_ENV") > 0
        j.refuse_unsealed("run_1")
        assert j.get_run("run_1")["args"] == '{"secret":"hush"}' and j.get_state("t", "n") == (True, 1)
        assert j.thread_history("t", "a", None, 1) == [("q", "a")]
        with pytest.raises(JournalKeyError):
            j.rekey(KEY, "SAME_ENV")                                   # the same key twice is refused
    with make(kind, tmp_path, "a-third-key-0123456789abcdef0123456") as j:
        with pytest.raises(JournalKeyError):
            j.rekey(OLD_KEY, "OLD_ENV")                                # neither key opens it: nothing changes
        with pytest.raises(JournalKeyError):
            j.get_run("run_1")


def test_a_key_that_is_too_short_is_refused_before_anything_is_created(kind, tmp_path):
    with pytest.raises(JournalKeyError):
        make(kind, tmp_path, "too-short")
    assert not list(tmp_path.iterdir())


# ---------------------------------------------------------------- a whole run, on each backend
SOURCE = """
type Payment = { amount: Int, ref: Text }
event paid: Payment "A payment arrived."
tool tidy(text: Text) -> Text needs [] = python "textwrap:dedent"
agent hi(x: Text) -> Text tools [tidy] { "Say hi to {x}" }
agent tutor(q: Text) -> Text
  memory 5 per thread
  { "Answer: {q}" }
flow go(x: Text) -> Text { let a = hi(x)  return tidy(a) }
flow wait(x: Text) -> Text { let a = tutor(x)  await human.approve(a)  return a }
flow pay(item: Text) -> Text {
  match await event.wait("paid", 48h) {
    received(p) => return item + ": " + p.ref
    timed_out   => fail "no payment"
  }
}
"""
SCRIPT = {"hi": [{"tool_calls": [{"name": "tidy", "input": {"text": "a"}}]}, "hello"], "tutor": ["one", "two", "three"]}


def project(location) -> Path:
    d = Path(tempfile.mkdtemp())
    (d / "ganymede.toml").write_text(f'[project]\nname = "t"\n[run]\njournal = "{location}"\n', encoding="utf-8")
    (d / "main.gmd").write_text(SOURCE, encoding="utf-8")
    return d


@pytest.mark.parametrize("location", ["j.db", "tinydb:j.json"])
def test_runs_suspend_resume_and_take_events(location):
    if location.startswith("tinydb:"):
        pytest.importorskip("tinydb")
    d = project(location)
    with ganymede_flow.load(d, provider=MockProvider(SCRIPT)) as app:
        assert app.run("go", "bob").value() == "hello"
        r = app.run("wait", "x", thread="t1")
        assert r.suspended
        p = app.run("pay", "book")
        assert p.suspended
    with ganymede_flow.load(d, provider=MockProvider(SCRIPT)) as app:     # another process, as far as it can tell
        assert app.resume(r.run_id, approve=True).value() == "one"
        assert app.signal(p.run_id, "paid", {"amount": 3, "ref": "r-1"}).value() == "book: r-1"
        assert [t["thread"] for t in app.threads()] == ["t1"]
        assert len(app.thread_memory("t1")) == 1
        assert {x["status"] for x in app.runs()} == {"done"}
        assert app.clear_thread("t1") == 1 and app.thread_memory("t1") == []
    c = check_journal(journal_location(None, load_manifest(d / "ganymede.toml"), None, {}))
    assert c.status == "ok" and "3 run(s)" in c.text


# ---------------------------------------------------------------- locations
def test_locations_are_told_apart():
    assert is_backend_url("tinydb:j.json") and is_backend_url("TINYDB:j.json")
    assert not is_backend_url("journal.db") and not is_backend_url(":memory:") and not is_backend_url(Path("tinydb:"))


def test_where_the_journal_is(tmp_path):
    (tmp_path / "ganymede.toml").write_text('[run]\njournal = "tinydb:data/j.json"\n', encoding="utf-8")
    m = load_manifest(tmp_path / "ganymede.toml")
    expected = f"tinydb:{tmp_path / 'data' / 'j.json'}"
    assert m.journal_path() == expected                                      # its file is relative to the manifest
    assert journal_location(None, m, "default", {}) == expected
    assert journal_location(None, m, "default", {JOURNAL_ENV: "tinydb:env.json"}) == "tinydb:env.json"
    assert journal_location("x.db", m, "default", {JOURNAL_ENV: "tinydb:env.json"}) == Path("x.db")
    assert journal_location(None, None, "default", {}) == "default"


def test_ganymede_journal_names_the_journal_of_a_project(tmp_path, monkeypatch):
    (tmp_path / "main.gmd").write_text(SOURCE, encoding="utf-8")
    monkeypatch.setenv(JOURNAL_ENV, str(tmp_path / "elsewhere" / "j.db"))
    with ganymede_flow.load(tmp_path, provider=MockProvider(SCRIPT)) as app:
        assert app.run("go", "bob").value() == "hello"
    assert (tmp_path / "elsewhere" / "j.db").is_file() and not (tmp_path / ".ganymede").exists()


# ---------------------------------------------------------------- TinyDB: the file
def test_a_tinydb_journal_survives_reopening(tmp_path):
    pytest.importorskip("tinydb")
    loc = f"tinydb:{tmp_path / 'sub' / 'j.json'}"
    assert not journal_exists(loc) and location_format(loc) is None
    with open_journal(loc) as j:
        j.create_run("run_1", "go", {"x": 1}, "src", None, [])
        j.set_state("t", "n", 1)
    assert journal_exists(loc) and location_format(loc) == JOURNAL_FORMAT
    with open_journal(loc) as j:
        assert j.get_run("run_1")["flow"] == "go" and j.get_state("t", "n") == (True, 1)
        assert j.add_event("run_1", "e", 1) == 1
    with open_journal(loc) as j:
        assert j.add_event("run_1", "e", 2) == 2                              # ids continue after a reopen


def test_a_failed_transaction_changes_nothing_in_memory_or_on_disk(tmp_path):
    pytest.importorskip("tinydb")
    path = tmp_path / "j.json"
    with open_journal(f"tinydb:{path}") as j:
        j.create_run("run_1", "go", {}, "src", None, [])
        before = path.read_text(encoding="utf-8")
        with pytest.raises(RuntimeError), j.store.transaction():
            j.store.insert("triggers", {"key": "k", "run_id": "run_1", "created": 1.0})
            j.store.update("runs", lambda r: True, {"status": "done"})
            raise RuntimeError("boom")
        assert j.get_run("run_1")["status"] == "running" and j.get_key("k") is None
        assert path.read_text(encoding="utf-8") == before
        assert not (tmp_path / "j.json.tmp").exists()


def test_the_file_is_written_whole_or_not_at_all(tmp_path, monkeypatch):
    pytest.importorskip("tinydb")
    path = tmp_path / "j.json"
    with open_journal(f"tinydb:{path}") as j:
        j.create_run("run_1", "go", {}, "src", None, [])
        before = path.read_text(encoding="utf-8")

        def crash(*a, **k):
            raise OSError("disk full")
        monkeypatch.setattr(journal_tinydb.os, "replace", crash)
        with pytest.raises(OSError):
            j.set_status("run_1", "done")
        monkeypatch.undo()
        assert json.loads(path.read_text(encoding="utf-8")) and path.read_text(encoding="utf-8") == before
        assert j.get_run("run_1")["status"] == "running"                       # memory went back to the file


def test_a_newer_or_foreign_tinydb_file_is_refused_untouched(tmp_path):
    pytest.importorskip("tinydb")
    newer, foreign, text = (tmp_path / n for n in ("newer.json", "foreign.json", "text.json"))
    newer.write_text(json.dumps({"_meta": {"1": {"key": "format", "value": JOURNAL_FORMAT + 1}}}), encoding="utf-8")
    foreign.write_text(json.dumps({"runs": {"1": {"run_id": "x"}}}), encoding="utf-8")
    text.write_text("not json", encoding="utf-8")
    before = {p: p.read_bytes() for p in (newer, foreign, text)}
    with pytest.raises(JournalFormatError, match="newer ganymede-flow"):
        open_journal(f"tinydb:{newer}")
    with pytest.raises(JournalFormatError, match="no journal format number"):
        open_journal(f"tinydb:{foreign}")
    with pytest.raises(JournalBackendError, match="not a TinyDB journal"):
        open_journal(f"tinydb:{text}")
    assert {p: p.read_bytes() for p in before} == before
    assert location_format(f"tinydb:{newer}") == JOURNAL_FORMAT + 1 and location_format(f"tinydb:{text}") is None
    assert check_journal(f"tinydb:{newer}").status == "fail" and check_journal(f"tinydb:{text}").status == "fail"


def test_doctor_reads_a_tinydb_journal_without_changing_it(tmp_path):
    pytest.importorskip("tinydb")
    loc = f"tinydb:{tmp_path / 'j.json'}"
    assert check_journal(loc).status == "ok" and "not created yet" in check_journal(loc).text
    with open_journal(loc) as j:
        j.create_run("run_1", "go", {}, "src", None, [])
        j.set_status("run_1", "suspended")
    before = (tmp_path / "j.json").read_bytes()
    c = check_journal(loc)
    assert c.status == "warn" and "TinyDB" in c.text and "1 run(s)" in c.text and "waiting for approval" in c.hint
    assert (tmp_path / "j.json").read_bytes() == before


def test_without_tinydb_the_error_says_what_to_install(monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, "tinydb", None)                      # as if it were not installed
    with pytest.raises(JournalBackendError, match=r"ganymede-flow\[tinydb\]"):
        open_journal(f"tinydb:{tmp_path / 'j.json'}")
    assert not (tmp_path / "j.json").exists()


# ---------------------------------------------------------------- owning runs (format 5)
def two(kind, tmp_path):
    """Two journal objects on the same journal, as two processes (or two servers) would have. Not TinyDB: it is for
    one process at a time (each object keeps the file's contents in memory), as docs/journal.md says."""
    if kind == "tinydb":
        pytest.skip("a TinyDB journal is for one process at a time")
    return make(kind, tmp_path), make(kind, tmp_path)


def test_a_run_belongs_to_the_object_that_created_it(j):
    j.create_run("run_1", "f", {}, "src", None, [])
    status, owner, lease_until = j.run_owner("run_1")
    assert status == "running" and owner == j.owner and lease_until > time.time()
    j.set_status("run_1", "suspended")                       # waiting: no one works on it
    assert j.run_owner("run_1") == ("suspended", None, None)
    assert j.run_owner("run_none") == (None, None, None)


def test_only_one_object_can_claim_a_run(kind, tmp_path):
    a, b = two(kind, tmp_path)
    with a, b:
        assert a.owner != b.owner
        a.create_run("run_1", "f", {}, "src", None, [])
        a.set_status("run_1", "suspended")
        assert a.claim_run("run_1", ("suspended",), "queued")
        assert not b.claim_run("run_1", ("suspended",), "queued")       # an approval reaching a second server
        assert not b.claim_run("run_1", ("queued", "running"), "running")    # a's lease is still running
        assert a.claim_run("run_1", ("queued",), "running")                 # a's own queue hands it on
        assert not a.claim_run("run_1", ("running",), "running")            # but it is not taken twice
        assert b.claim_run("run_1", ("running",), "running", now=time.time() + 3600)   # a's lease ran out
        assert b.run_owner("run_1")[1] == b.owner


def test_a_status_from_an_object_that_lost_the_run_changes_nothing(kind, tmp_path):
    a, b = two(kind, tmp_path)
    with a, b:
        a.create_run("run_1", "f", {}, "src", None, [])
        assert b.claim_run("run_1", ("running",), "running", now=time.time() + 3600)
        a.set_status("run_1", "done", result="stale")                      # a, paused past its lease, wakes up
        assert b.run_owner("run_1")[:2] == ("running", b.owner) and b.get_run("run_1")["result"] is None
        b.set_status("run_1", "done", result="fresh")
        assert b.run_owner("run_1") == ("done", None, None)


def test_orphans_are_runs_whose_owner_is_gone(kind, tmp_path):
    a, b = two(kind, tmp_path)
    with a, b:
        a.create_run("run_live", "f", {}, "src", None, [])
        a.create_run("run_dead", "f", {}, "src", None, [])
        b.create_run("run_mine", "f", {}, "src", None, [])
        a.set_status("run_dead", "suspended")
        a.set_status("run_dead", "running")                  # running, with no owner: left by an older gmd
        assert b.mark_orphans(own=False) == ["run_dead"]     # a is alive, and b's own run is being worked on
        assert b.run_owner("run_live")[:2] == ("running", a.owner)
        assert b.mark_orphans(own=True) == ["run_mine"]      # b shutting down
        assert b.mark_orphans(own=False, now=time.time() + 3600) == ["run_live"]      # a's lease ran out
        assert b.get_run("run_live")["error"] == "the process stopped while this run was in progress"


def test_renewing_moves_only_this_objects_leases(kind, tmp_path):
    a, b = two(kind, tmp_path)
    with a, b:
        a.create_run("run_a", "f", {}, "src", None, [])
        b.create_run("run_b", "f", {}, "src", None, [])
        later = time.time() + 1000
        assert a.renew_leases(now=later) == 1
        assert a.run_owner("run_a")[2] == later + a.lease_seconds
        assert a.run_owner("run_b")[2] < later


def test_an_orphan_in_an_encrypted_journal_can_still_be_resumed(kind, tmp_path):
    with make(kind, tmp_path, KEY) as jk:
        jk.create_run("run_1", "f", {}, "src", None, [])
        assert jk.mark_orphans() == ["run_1"]
        jk.refuse_unsealed("run_1")                          # its message is sealed like every other value
        assert jk.get_run("run_1")["error"] == "the process stopped while this run was in progress"
