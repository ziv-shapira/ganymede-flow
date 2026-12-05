"""Journal encryption: with GANYMEDE_JOURNAL_KEY set, what runs handled is sealed in the journal (AES-256-GCM),
while run ids, flows, statuses and times stay readable. Plain runs from before stay readable, and
`gmd journal encrypt` seals them."""
import contextlib
import io
import json
import sqlite3
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "cli"))

import ganymede_flow  # noqa: E402
from ganymede_flow.journal import Journal  # noqa: E402
from ganymede_flow.journal_crypto import MIN_KEY_LENGTH, JournalKeyError, new_key  # noqa: E402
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
agent shout(t: Text) -> Text { "{t}" }
flow f(t: Text) -> Text {
  let a = shout(t)
  await human.approve(a)
  return a
}
"""
MOCK = {"shout": ["SECRET-ANSWER"]}


def project(toml: str = "") -> Path:
    d = Path(tempfile.mkdtemp())
    (d / "ganymede.toml").write_text('[project]\nname = "t"\n' + toml, encoding="utf-8")
    (d / "main.gmd").write_text(SOURCE, encoding="utf-8")
    return d


def raw_text(db: Path) -> str:
    """Everything in the journal file's tables, as one string: what someone with the file but no key sees."""
    con = sqlite3.connect(db)
    try:
        rows = [r for t in ("runs", "journal") for r in con.execute(f"SELECT * FROM {t}")]
    finally:
        con.close()
    return json.dumps(rows, default=str)


def start(root: Path, journal: Path):
    with ganymede_flow.load(root, mock=MOCK, journal=journal) as app:
        r = app.run("f", "top-secret-argument")
        assert r.suspended
        return r.run_id


# ---------------------------------------------------------------- without the cryptography package
def test_a_short_key_is_refused_before_the_journal_is_touched(tmp_path):
    with pytest.raises(JournalKeyError, match=f"at least {MIN_KEY_LENGTH}"):
        Journal(tmp_path / "j.db", "too-short")
    assert not (tmp_path / "j.db").exists()


@pytest.mark.skipif(HAS_CRYPTO, reason="only when cryptography is not installed")
def test_a_key_without_the_library_says_what_to_install(tmp_path):
    with pytest.raises(JournalKeyError, match=r"ganymede-flow\[encrypt\]"):
        Journal(tmp_path / "j.db", KEY)


def test_reading_a_sealed_run_without_a_key_says_which_variable_to_set(tmp_path):
    with Journal(tmp_path / "j.db") as j:
        j.create_run("run_1", "f", {"t": "x"}, "src", None, [])
        j.db.execute("UPDATE runs SET args='gmd-enc1:AAAA' WHERE run_id='run_1'")
        j.db.commit()
        assert [r["run_id"] for r in j.list_runs()] == ["run_1"]          # listing needs no key
        with pytest.raises(JournalKeyError, match="GANYMEDE_JOURNAL_KEY"):
            j.get_run("run_1")


def test_keygen_prints_a_long_random_key():
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        assert cli.main(["journal", "keygen"]) == 0
    key = out.getvalue().strip()
    assert len(key) >= MIN_KEY_LENGTH and key != new_key()


def test_encrypt_needs_the_key(tmp_path, monkeypatch):
    monkeypatch.delenv("GANYMEDE_JOURNAL_KEY", raising=False)
    with pytest.raises(SystemExit, match="GANYMEDE_JOURNAL_KEY"):
        cli.main(["journal", "encrypt", "--journal", str(tmp_path / "j.db")])


# ---------------------------------------------------------------- with it
@needs_crypto
def test_contents_are_sealed_and_metadata_stays_readable(monkeypatch):
    monkeypatch.setenv("GANYMEDE_JOURNAL_KEY", KEY)
    root = project()
    db = root / "j.db"
    run_id = start(root, db)
    text = raw_text(db)
    for secret in ("top-secret-argument", "SECRET-ANSWER", "shout(t: Text)"):     # argument, answer, source
        assert secret not in text
    assert "gmd-enc1:" in text and "hmac-sha256:" in text
    assert run_id in text and '"suspended"' in text and '"shout"' in text         # ids, status, step names

    monkeypatch.delenv("GANYMEDE_JOURNAL_KEY")
    with Journal(db) as j:
        assert [r["run_id"] for r in j.list_runs()] == [run_id]
        with pytest.raises(JournalKeyError, match="is encrypted"):
            j.get_run(run_id)

    monkeypatch.setenv("GANYMEDE_JOURNAL_KEY", KEY)
    with ganymede_flow.load(root, mock=MOCK, journal=db) as app:
        done = app.resume(run_id, approve=True)
        assert done.done and done.value() == "SECRET-ANSWER"                    # replayed from sealed steps
    assert "SECRET-ANSWER" not in raw_text(db)


@needs_crypto
def test_the_wrong_key_is_refused(monkeypatch):
    monkeypatch.setenv("GANYMEDE_JOURNAL_KEY", KEY)
    root = project()
    run_id = start(root, root / "j.db")
    with Journal(root / "j.db", OTHER_KEY) as j:
        with pytest.raises(JournalKeyError, match="different key"):
            j.get_run(run_id)


@needs_crypto
def test_a_sealed_value_cannot_be_moved_to_another_run(tmp_path):
    with Journal(tmp_path / "j.db", KEY) as j:
        j.create_run("run_a", "f", {"t": "a"}, "src", None, [])
        j.create_run("run_b", "f", {"t": "b"}, "src", None, [])
        j.db.execute("UPDATE runs SET args=(SELECT args FROM runs WHERE run_id='run_a') WHERE run_id='run_b'")
        j.db.commit()
        assert j.get_run("run_a")["args"] == '{"t":"a"}'
        with pytest.raises(JournalKeyError):
            j.get_run("run_b")


@needs_crypto
def test_encrypted_runs_counts_each_run_once_whatever_holds_its_sealed_values(tmp_path):
    with Journal(tmp_path / "j.db", KEY) as j:
        assert j.encrypted_runs() == 0
        j.create_run("run_a", "f", {"t": "a"}, "src", None, [])
        j.create_run("run_b", "f", {"t": "b"}, "src", None, [])
        j.add_exchange("thread-1", "shout", "run_a", "0", "question", "answer")    # thread memory too
        j.add_exchange("thread-1", "shout", "run_b", "0", "question", "answer")
        assert j.encrypted_runs() == 2


@needs_crypto
def test_plain_runs_stay_readable_and_gmd_journal_encrypt_seals_them(monkeypatch):
    monkeypatch.delenv("GANYMEDE_JOURNAL_KEY", raising=False)
    root = project()
    db = root / "j.db"
    run_id = start(root, db)                                                      # written in plain text
    assert "top-secret-argument" in raw_text(db)

    monkeypatch.setenv("GANYMEDE_JOURNAL_KEY", KEY)
    with Journal(db, KEY) as j:
        assert j.get_run(run_id)["status"] == "suspended" and j.encrypted_runs() == 0
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        assert cli.main(["journal", "encrypt", "--journal", str(db)]) == 0
    assert "1 run now need" in out.getvalue()
    assert "top-secret-argument" not in raw_text(db) and "SECRET-ANSWER" not in raw_text(db)
    assert b"top-secret-argument" not in db.read_bytes()                         # not left in free pages either
    with contextlib.redirect_stdout(io.StringIO()):
        assert cli.main(["journal", "encrypt", "--journal", str(db)]) == 0       # twice is harmless

    with ganymede_flow.load(root, mock=MOCK, journal=db) as app:                  # keyed hashes still replay
        assert app.resume(run_id, approve=True).value() == "SECRET-ANSWER"


@needs_crypto
def test_the_variable_name_comes_from_the_manifest(monkeypatch):
    monkeypatch.delenv("GANYMEDE_JOURNAL_KEY", raising=False)
    monkeypatch.setenv("MY_JOURNAL_KEY", KEY)
    root = project('[run]\njournal_key_env = "MY_JOURNAL_KEY"\n')
    start(root, root / "j.db")
    assert "top-secret-argument" not in raw_text(root / "j.db")


# ---------------------------------------------------------------- changing the key
def rekey(db: Path) -> str:
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        assert cli.main(["journal", "rekey", "--journal", str(db)]) == 0
    return out.getvalue()


@needs_crypto
def test_rekey_moves_every_run_to_the_new_key(monkeypatch):
    monkeypatch.setenv("GANYMEDE_JOURNAL_KEY", KEY)
    root = project()
    db = root / "j.db"
    run_id = start(root, db)
    before = raw_text(db)

    monkeypatch.setenv("GANYMEDE_JOURNAL_KEY_OLD", KEY)
    monkeypatch.setenv("GANYMEDE_JOURNAL_KEY", OTHER_KEY)
    assert "re-encrypted" in rekey(db) and "unset GANYMEDE_JOURNAL_KEY_OLD" in rekey(db)   # twice is harmless
    assert raw_text(db) != before and "top-secret-argument" not in raw_text(db)
    with Journal(db, KEY) as j:
        with pytest.raises(JournalKeyError, match="different key"):
            j.get_run(run_id)                                                     # the old key opens nothing

    monkeypatch.delenv("GANYMEDE_JOURNAL_KEY_OLD")
    with ganymede_flow.load(root, mock=MOCK, journal=db) as app:                  # replay hashes were rebuilt
        assert app.resume(run_id, approve=True).value() == "SECRET-ANSWER"


@needs_crypto
def test_rekey_with_the_wrong_old_key_changes_nothing(monkeypatch):
    monkeypatch.setenv("GANYMEDE_JOURNAL_KEY", KEY)
    root = project()
    db = root / "j.db"
    start(root, db)
    before = raw_text(db)
    monkeypatch.setenv("GANYMEDE_JOURNAL_KEY_OLD", "w" * MIN_KEY_LENGTH)
    monkeypatch.setenv("GANYMEDE_JOURNAL_KEY", OTHER_KEY)
    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        assert cli.main(["journal", "rekey", "--journal", str(db)]) == 1
    assert "nothing was changed" in err.getvalue()
    assert raw_text(db) == before


@needs_crypto
def test_rekey_refuses_the_same_key_twice(tmp_path):
    with Journal(tmp_path / "j.db", KEY) as j:
        with pytest.raises(JournalKeyError, match="same key"):
            j.rekey(KEY, "GANYMEDE_JOURNAL_KEY_OLD")


def test_rekey_needs_both_keys(tmp_path, monkeypatch):
    monkeypatch.setenv("GANYMEDE_JOURNAL_KEY", KEY)
    monkeypatch.delenv("GANYMEDE_JOURNAL_KEY_OLD", raising=False)
    with pytest.raises(SystemExit, match="GANYMEDE_JOURNAL_KEY_OLD"):
        cli.main(["journal", "rekey", "--journal", str(tmp_path / "j.db")])
