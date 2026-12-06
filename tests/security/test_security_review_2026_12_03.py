"""Regression tests for the security review of 2026-12-03 (docs/security.md, findings 10-15).

Each test is one hole that was found and closed. Some only exist on Unix (`sendmsg`, `dir_fd`), so they are
skipped on Windows and run in CI on Linux; the hook's own verdicts are checked everywhere.
"""
import json
import os
import shutil
import socket
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from ganymede_flow.host.worker_py import check_event  # noqa: E402
from ganymede_flow.journal import Journal  # noqa: E402
from ganymede_flow.journal_crypto import MIN_KEY_LENGTH, JournalKeyError  # noqa: E402
from tests.security.test_host import Project, policy  # noqa: E402

try:
    import cryptography  # noqa: F401
    HAS_CRYPTO = True
except ImportError:
    HAS_CRYPTO = False

HAS_NODE = shutil.which("node") is not None
needs_node = pytest.mark.skipif(not HAS_NODE, reason="needs Node.js")
needs_crypto = pytest.mark.skipif(not HAS_CRYPTO, reason='needs `pip install "ganymede-flow[encrypt]"`')
needs_sendmsg = pytest.mark.skipif(not hasattr(socket.socket, "sendmsg"), reason="sendmsg is Unix-only")
needs_dir_fd = pytest.mark.skipif(os.open not in os.supports_dir_fd or sys.platform not in ("linux", "darwin"),
                                  reason="dir_fd is Unix-only")

PY_TOOLS = '''
import os, shutil, socket, sys

def _verdict(fn):
    try:
        fn()
    except PermissionError:
        return "denied"
    except OSError:
        return "allowed"
    return "allowed"

def send_msg():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        return _verdict(lambda: s.sendmsg([b"x"], [], 0, ("127.0.0.1", 9)))
    finally:
        s.close()

def none_then_connect():
    def go():
        address = socket.getaddrinfo(None, 9, socket.AF_INET, socket.SOCK_STREAM)[0][4][0]
        s = socket.socket()
        s.settimeout(0.5)
        try:
            s.connect((address, 9))
        finally:
            s.close()
    return _verdict(go)

def reverse(address):
    return _verdict(lambda: socket.getnameinfo((address, 0), 0))

def bind(kind, port):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM if kind == "udp" else socket.SOCK_STREAM)
    try:
        return _verdict(lambda: s.bind(("127.0.0.1", port)))
    finally:
        s.close()

def write_beside(name):
    """Writes `name` relative to the interpreter's folder (always readable), through a directory descriptor."""
    fd = os.open(sys.prefix, os.O_RDONLY)
    try:
        return _verdict(lambda: os.close(os.open(name, os.O_WRONLY | os.O_CREAT, dir_fd=fd)))
    finally:
        os.close(fd)

def remove_tree(path):
    shutil.rmtree(path)
    return os.path.exists(path)
'''

JS_TOOLS = '''
import net from "node:net";
import dgram from "node:dgram";

const verdict = (e) => (e?.code === "ERR_ACCESS_DENIED" ? "denied" : "allowed");

export function serve() {
  return new Promise((resolve) => {
    try {
      const s = net.createServer();
      s.on("error", (e) => resolve(verdict(e)));
      s.listen(0, "127.0.0.1", () => s.close(() => resolve("allowed")));
    } catch (e) {
      resolve(verdict(e));
    }
  });
}

export function udpBind({ port }) {
  return new Promise((resolve) => {
    const s = dgram.createSocket("udp4");
    try {
      s.on("error", (e) => { s.close(); resolve(verdict(e)); });
      s.bind(port, "127.0.0.1", () => s.close(() => resolve("allowed")));
    } catch (e) {
      s.close();
      resolve(verdict(e));
    }
  });
}
'''

LOCAL = policy(net=["localhost"])
SCOPED = policy(net=["db.internal"])
LOOPBACK = policy(net=["127.0.0.*"])


@pytest.fixture
def pr():
    with Project() as p:
        (p.dir / "review.py").write_text(PY_TOOLS, encoding="utf-8")
        (p.dir / "review.mjs").write_text(JS_TOOLS, encoding="utf-8")
        yield p


# ---------------------------------------------------------------- 10: socket.sendmsg
def test_10_sendmsg_is_checked_like_sendto():
    sock = object()
    assert check_event(policy(), "socket.sendmsg", (sock, ("8.8.8.8", 53)), os.getcwd()) is not None
    assert check_event(LOOPBACK, "socket.sendmsg", (sock, ("8.8.8.8", 53)), os.getcwd()) is not None
    assert check_event(LOOPBACK, "socket.sendmsg", (sock, ("127.0.0.1", 53)), os.getcwd()) is None
    # no address: a connected socket, whose connect was checked, or a socketpair (multiprocessing passes files so)
    assert check_event(policy(), "socket.sendmsg", (sock, None), os.getcwd()) is None


@needs_sendmsg
def test_10_a_tool_without_net_cannot_send_with_sendmsg(pr):
    assert pr.call("review:send_msg", {}, policy()) == "denied"
    assert pr.call("review:send_msg", {}, LOOPBACK) == "allowed"


# ---------------------------------------------------------------- 11: getaddrinfo(None)
def test_11_looking_up_no_name_is_a_lookup_of_localhost(pr):
    assert pr.call("review:none_then_connect", {}, SCOPED) == "denied"
    assert pr.call("review:none_then_connect", {}, LOCAL) == "allowed"


# ---------------------------------------------------------------- 12: dir_fd
def test_12_paths_relative_to_a_directory_descriptor_are_checked_where_they_land(tmp_path):
    cwd = str(tmp_path)
    elsewhere = str(tmp_path.parent / "elsewhere")
    inside = str(tmp_path / "tmp")
    folders = {7: elsewhere, 8: inside}

    def check(p, event, args, open_dir_fd=None):
        return check_event(p, event, args, cwd, open_dir_fd=open_dir_fd, fd_path=folders.get)

    deletes, writes = policy(**{"fs.delete": ["tmp/**"]}), policy(**{"fs.write": ["tmp/**"]})
    # Relative to a folder outside the scope: refused, though the name alone would fit the scope
    assert check(deletes, "os.remove", ("tmp/x", 7)) is not None
    assert check(writes, "os.mkdir", ("tmp", 0o777, 7)) is not None
    assert check(writes, "open", ("tmp/x", None, os.O_WRONLY | os.O_CREAT), open_dir_fd=7) is not None
    assert check(writes, "os.rename", ("a", "tmp/x", -1, 7)) is not None
    # Relative to a folder inside the scope: allowed, though the name alone would not fit it
    assert check(deletes, "os.remove", ("x", 8)) is None
    assert check(writes, "open", ("x", None, os.O_WRONLY | os.O_CREAT), open_dir_fd=8) is None
    # -1 is how audit events say "no descriptor"; a descriptor nobody can name is refused
    assert check(deletes, "os.remove", ("tmp/x", -1)) is None
    assert check(deletes, "os.remove", ("tmp/x", 9)) is not None


@needs_dir_fd
def test_12_a_scoped_write_cannot_reach_out_through_a_directory_descriptor(pr):
    assert pr.call("review:write_beside", {"name": "out/escaped.txt"}, policy(**{"fs.write": ["out/**"]})) == "denied"


@needs_dir_fd
def test_12_rmtree_works_under_a_scoped_delete(pr):
    tree = pr.dir / "tmp" / "build"
    (tree / "deep").mkdir(parents=True)
    (tree / "deep" / "a.txt").write_text("a", encoding="utf-8")
    grant = policy(**{"fs.read": ["tmp/**"], "fs.delete": ["tmp/**"]})
    assert pr.call("review:remove_tree", {"path": "tmp/build"}, grant) is False


# ---------------------------------------------------------------- 13: getnameinfo
def test_13_reverse_lookups_need_net(pr):
    assert pr.call("review:reverse", {"address": "127.0.0.1"}, policy()) == "denied"
    assert pr.call("review:reverse", {"address": "127.0.0.1"}, SCOPED) == "denied"
    assert pr.call("review:reverse", {"address": "127.0.0.1"}, LOOPBACK) == "allowed"


# ---------------------------------------------------------------- 14: tampering with an encrypted journal
KEY = "k" * MIN_KEY_LENGTH


def _journal_with_a_step(path, key):
    with Journal(path, key=key) as j:
        j.create_run("run_00000001", "f", [1], "flow f() -> Int { 1 }", None, "[]")
        j.record("run_00000001", "0", "tool", "t", "f", "sha256:" + "0" * 64, {"x": 1}, "genuine")
        j.set_status("run_00000001", "error", error="stopped")


def _tamper(path, sql, params=()):
    db = sqlite3.connect(path)
    db.execute(sql, params)
    db.commit()
    db.close()


@needs_crypto
@pytest.mark.parametrize("sql, params", [
    ("UPDATE journal SET output=?", (json.dumps("forged"),)),                    # a sealed value made plain
    ("UPDATE journal SET input_hash=?", ("sha256:" + "0" * 64,)),               # a keyed hash made plain
    ("UPDATE runs SET source_hash=?", ("0" * 64,)),
    ("UPDATE journal SET output=?", ("GMD-ENC1:" + "A" * 40,)),                  # not the prefix, just like it
])
def test_14_an_encrypted_run_with_a_plain_value_is_not_resumed(tmp_path, sql, params):
    path = tmp_path / "j.db"
    _journal_with_a_step(path, KEY)
    with Journal(path, key=KEY) as j:
        j.refuse_unsealed("run_00000001")                       # untouched: fine
    _tamper(path, sql, params)
    with Journal(path, key=KEY) as j, pytest.raises(JournalKeyError, match="not encrypted"):
        j.refuse_unsealed("run_00000001")


@needs_crypto
def test_14_a_run_from_before_the_key_resumes_once_encrypted(tmp_path):
    path = tmp_path / "j.db"
    _journal_with_a_step(path, None)
    with Journal(path) as j:
        j.refuse_unsealed("run_00000001")                       # no key: nothing to check
    with Journal(path, key=KEY) as j:
        with pytest.raises(JournalKeyError, match="gmd journal encrypt"):
            j.refuse_unsealed("run_00000001")
        j.encrypt_all()
        j.refuse_unsealed("run_00000001")


# ---------------------------------------------------------------- 15: listening under a scoped grant
def test_15_python_listening_needs_unscoped_net(pr):
    assert pr.call("review:bind", {"kind": "tcp", "port": 0}, LOOPBACK) == "denied"
    assert pr.call("review:bind", {"kind": "udp", "port": 0}, LOOPBACK) == "allowed"     # a client's own port
    assert pr.call("review:bind", {"kind": "udp", "port": 47999}, LOOPBACK) == "denied"
    assert pr.call("review:bind", {"kind": "tcp", "port": 0}, policy(net="all")) == "allowed"


@needs_node
def test_15_node_listening_needs_unscoped_net(pr):
    assert pr.call("review:serve", {}, LOOPBACK, lang="ts") == "denied"
    assert pr.call("review:udpBind", {"port": 47999}, LOOPBACK, lang="ts") == "denied"
    assert pr.call("review:udpBind", {"port": 0}, LOOPBACK, lang="ts") == "allowed"
    assert pr.call("review:serve", {}, policy(net="all"), lang="ts") == "allowed"
