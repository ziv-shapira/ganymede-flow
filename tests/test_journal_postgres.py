"""A journal in PostgreSQL (docs/journal.md): `journal = "postgresql://..."`, `--journal URL` or GANYMEDE_JOURNAL.

The first tests need no database. The rest run against a real server only when GMD_TEST_POSTGRES_URL names one
(CI starts one); each test gets a schema of its own, dropped afterwards."""
import os
import sys
import tempfile
import threading
import uuid
from pathlib import Path
from urllib.parse import quote, urlsplit, urlunsplit

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

pytest.importorskip("lark")

import ganymede_flow  # noqa: E402
from ganymede_flow import journal_pg  # noqa: E402
from ganymede_flow.doctor import check_journal  # noqa: E402
from ganymede_flow.journal import JOURNAL_FORMAT, Journal, file_format  # noqa: E402
from ganymede_flow.journal_crypto import JournalKeyError  # noqa: E402
from ganymede_flow.journal_pg import JournalDatabaseError, Row, redact, translate  # noqa: E402
from ganymede_flow.project import JOURNAL_ENV, journal_location, load_manifest  # noqa: E402
from ganymede_flow.providers import MockProvider  # noqa: E402

PG_URL = os.environ.get("GMD_TEST_POSTGRES_URL")
KEY = "pg-journal-test-key-0123456789abcdef"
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


# ---------------------------------------------------------------- no database needed
def test_urls_are_told_apart_from_paths():
    assert journal_pg.is_database_url("postgresql://h/db") and journal_pg.is_database_url("POSTGRES://h/db")
    assert not journal_pg.is_database_url("journal.db") and not journal_pg.is_database_url(Path("postgresql:"))


def test_the_password_never_shows():
    assert redact("postgresql://bob:s3cret@db.example:5433/gmd?sslmode=require") == \
        "postgresql://bob:***@db.example:5433/gmd?sslmode=require"
    assert redact("postgresql://bob@db/gmd") == "postgresql://bob@db/gmd"


def test_sqlite_sql_is_translated():
    assert translate("SELECT 1 FROM runs WHERE a=? AND b NOT GLOB 'gmd-enc1:*' AND c LIKE 'x%'") == \
        "SELECT 1 FROM runs WHERE a=%s AND b NOT LIKE 'gmd-enc1:%%' AND c LIKE 'x%%'"
    assert translate("INSERT INTO events (run_id) VALUES (?)").endswith(" RETURNING id")
    created = translate("CREATE TABLE t (id INTEGER PRIMARY KEY AUTOINCREMENT, n INTEGER, ts REAL NOT NULL)")
    assert created == "CREATE TABLE t (id BIGSERIAL PRIMARY KEY, n BIGINT, ts DOUBLE PRECISION NOT NULL)"


def test_rows_work_like_sqlite_rows():
    r = Row((1, "a"), ["id", "name"])
    assert dict(r) == {"id": 1, "name": "a"} and r[0] == 1 and r["name"] == "a" and tuple(r) == (1, "a")


def test_where_the_journal_is(tmp_path):
    (tmp_path / "ganymede.toml").write_text('[run]\njournal = "postgresql://h/fromtoml"\n', encoding="utf-8")
    m = load_manifest(tmp_path / "ganymede.toml")
    assert m.journal_path() == "postgresql://h/fromtoml"                    # a URL is not made a path
    assert journal_location(None, m, "default", {}) == "postgresql://h/fromtoml"
    assert journal_location(None, m, "default", {JOURNAL_ENV: "postgresql://h/env"}) == "postgresql://h/env"
    assert journal_location("x.db", m, "default", {JOURNAL_ENV: "postgresql://h/env"}) == Path("x.db")
    assert journal_location(None, None, "default", {}) == "default"


def test_ganymede_journal_names_the_journal_of_a_project(tmp_path, monkeypatch):
    (tmp_path / "main.gmd").write_text(SOURCE, encoding="utf-8")
    monkeypatch.setenv(JOURNAL_ENV, str(tmp_path / "elsewhere" / "j.db"))
    with ganymede_flow.load(tmp_path, provider=MockProvider(SCRIPT)) as app:
        assert app.run("go", "bob").value() == "hello"
    assert (tmp_path / "elsewhere" / "j.db").is_file() and not (tmp_path / ".ganymede").exists()


def test_without_psycopg_the_error_says_what_to_install(monkeypatch):
    monkeypatch.setitem(sys.modules, "psycopg", None)                     # as if it were not installed
    with pytest.raises(JournalDatabaseError, match=r"ganymede-flow\[postgres\]"):
        Journal("postgresql://bob:s3cret@localhost/gmd")
    c = check_journal("postgresql://bob:s3cret@localhost/gmd")
    assert c.status == "fail" and "s3cret" not in c.text + c.hint
    assert file_format("postgresql://bob:s3cret@localhost/gmd") is None


# ---------------------------------------------------------------- a real server (GMD_TEST_POSTGRES_URL)
needs_pg = pytest.mark.skipif(not PG_URL, reason="set GMD_TEST_POSTGRES_URL to run the PostgreSQL journal tests")


@pytest.fixture
def pg():
    """A URL whose tables land in a fresh schema."""
    psycopg = pytest.importorskip("psycopg")
    schema = "gmd_test_" + uuid.uuid4().hex[:10]
    with psycopg.connect(PG_URL, autocommit=True) as c:
        c.execute(f"CREATE SCHEMA {schema}")
    sep = "&" if "?" in PG_URL else "?"
    try:
        yield f"{PG_URL}{sep}options={quote(f'-csearch_path={schema}')}"
    finally:
        with psycopg.connect(PG_URL, autocommit=True) as c:
            c.execute(f"DROP SCHEMA {schema} CASCADE")


def project(url) -> Path:
    d = Path(tempfile.mkdtemp())
    (d / "ganymede.toml").write_text(f'[project]\nname = "t"\n[run]\njournal = "{url}"\n', encoding="utf-8")
    (d / "main.gmd").write_text(SOURCE, encoding="utf-8")
    return d


@needs_pg
def test_a_new_database_gets_the_current_format(pg):
    assert file_format(pg) == 0
    assert check_journal(pg).status == "ok" and "no journal there yet" in check_journal(pg).text
    with Journal(pg) as j:
        assert j.format == JOURNAL_FORMAT and j.is_postgres
    with Journal(pg) as j:                                               # opened again: nothing to do
        assert j.format == JOURNAL_FORMAT
    assert file_format(pg) == JOURNAL_FORMAT


@needs_pg
def test_runs_suspend_resume_and_take_events(pg):
    d = project(pg)
    with ganymede_flow.load(d, provider=MockProvider(SCRIPT)) as app:
        assert app.run("go", "bob").value() == "hello"
        r = app.run("wait", "x", thread="t1")
        assert r.suspended
        p = app.run("pay", "book")
        assert p.suspended
    with ganymede_flow.load(d, provider=MockProvider(SCRIPT)) as app:  # another process, as far as it can tell
        assert app.resume(r.run_id, approve=True).value() == "one"
        assert app.signal(p.run_id, "paid", {"amount": 3, "ref": "r-1"}).value() == "book: r-1"
        assert [t["thread"] for t in app.threads()] == ["t1"]
        assert len(app.thread_memory("t1")) == 1
        assert {x["status"] for x in app.runs()} == {"done"}
        assert app.clear_thread("t1") == 1 and app.thread_memory("t1") == []
    c = check_journal(pg)
    assert c.status == "ok" and "3 run(s)" in c.text and "PostgreSQL" in c.text


@needs_pg
def test_keys_steps_state_and_cancel(pg):
    with Journal(pg) as j:
        j.create_run("run_1", "go", {"x": 1}, "src", None, [])
        j.claim_key("k", "run_1")
        j.claim_key("k", "run_2")                                       # the first claim stays
        assert j.get_key("k") == "run_1"
        j.begin("run_1", "0", "agent", "hi", "go", "sha256:a", {"x": 1})
        j.add_sub("run_1", "0", 1, "tidy", "c1", {"text": "a"})
        j.add_sub("run_1", "0", 1, "tidy", "c1", {"text": "b"})         # replaced, not doubled
        j.finish_sub("run_1", "0", 1, True, {"content": "ok"}, 5)
        assert [s["input"] for s in j.subs("run_1", "0")] == ['{"text":"b"}']
        j.begin("run_1", "0", "agent", "hi", "go", "sha256:a", {"x": 2})  # starting over drops the sub-rows
        assert j.subs("run_1", "0") == [] and j.get_step("run_1", "0")["rounds"] == 0
        j.set_state("t", "count", 1)
        j.set_state("t", "count", 2)
        assert j.get_state("t", "count") == (True, 2) and len(j.thread_state("t")) == 1
        assert j.add_event("run_1", "paid", {"a": 1}) < j.add_event("run_1", "paid", {"a": 2})
        assert j.take_event("run_1", "paid", "3") == (True, {"a": 1})
        assert j.take_event("run_1", "paid", "3") == (True, {"a": 1})   # the same wait gets the same event
        assert j.cancel("run_1") and not j.cancel("run_1") and j.is_cancelled("run_1")


@needs_pg
def test_an_encrypted_postgres_journal(pg):
    with Journal(pg, KEY) as j:
        j.create_run("run_1", "go", {"secret": "hush"}, "src", None, [])
        assert j.get_run("run_1")["args"] == '{"secret":"hush"}'
        j.refuse_unsealed("run_1")                                      # everything is sealed: no refusal
    with Journal(pg) as j, pytest.raises(JournalKeyError):
        j.get_run("run_1")
    with Journal(pg) as j:
        j.create_run("run_2", "go", {}, "src", None, [])
    with Journal(pg, KEY) as j:
        with pytest.raises(JournalKeyError, match="not encrypted"):
            j.refuse_unsealed("run_2")
        assert j.encrypt_all() > 0
        j.refuse_unsealed("run_2")


@needs_pg
def test_two_processes_number_a_threads_memory_without_clashing(pg):
    Journal(pg).close()
    journals = [Journal(pg) for _ in range(4)]
    try:
        def add(j, n):
            for i in range(10):
                j.add_exchange("t", "tutor", f"run_{n}", str(i), "q", "a")
        workers = [threading.Thread(target=add, args=(j, n)) for n, j in enumerate(journals)]
        for w in workers:
            w.start()
        for w in workers:
            w.join()
        seqs = [e["seq"] for e in journals[0].thread_exchanges("t")]
        assert seqs == list(range(1, 41))                               # none lost, none twice
    finally:
        for j in journals:
            j.close()


@needs_pg
def test_messages_never_show_the_password(pg):
    parts = urlsplit(pg)
    bad = urlunsplit(parts._replace(netloc=f"nobody:wrong-password@{parts.hostname}:{parts.port or 5432}"))
    with pytest.raises(JournalDatabaseError) as e:
        Journal(bad)
    assert "wrong-password" not in str(e.value) and "nobody:***@" in str(e.value)
    assert "wrong-password" not in check_journal(bad).text