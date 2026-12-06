"""Regression tests for the security review in docs/security.md. Each test is one hole that was found and closed."""
import os
import socket
import sys
import threading
import time
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from ganymede_flow.errors import HostError  # noqa: E402
from ganymede_flow_cli.httpapi import Auth, _host_name, make_server  # noqa: E402
from tests.security.test_host import Project, policy  # noqa: E402
from tests.cli.test_serve import ADMIN, ROUTINE, Api, Fixture  # noqa: E402

TOOLS = '''
import os, threading, time
def chdir_read(path):
    os.chdir("..")
    with open(path, encoding="utf-8") as f:
        return f.read()
def where():
    return os.getcwd()
def pid():
    return os.getpid()
def late_write(path):
    def later():
        time.sleep(0.4)
        with open(path, "w") as f:
            f.write("written after the call returned")
    threading.Thread(target=later).start()
    return "started"
'''


def sandbox():
    p = Project()
    (p.dir / "sectools.py").write_text(TOOLS, encoding="utf-8")
    return p


# ---------------------------------------------------------------- the Python tool sandbox
def test_a_tool_cannot_chdir_out_of_its_path_scope():
    with sandbox() as p:
        outside = p.dir.parent / f"outside-{os.getpid()}.txt"
        outside.write_text("secret", encoding="utf-8")
        try:
            try:
                p.call("sectools:chdir_read", {"path": outside.name}, policy(**{"fs.read": ["**"]}))
            except HostError as e:
                assert "working directory" in str(e)
            else:
                raise AssertionError("a scoped tool read a file outside its scope after chdir")
            assert Path(p.call("sectools:where", {}, policy())).resolve() == p.dir    # and the next call is home
        finally:
            outside.unlink()


def test_threads_a_tool_leaves_behind_never_run_unpoliced():
    with sandbox() as p:
        target = p.dir.parent / f"late-{os.getpid()}.txt"
        first = p.call("sectools:pid", {}, policy())
        assert p.call("sectools:pid", {}, policy()) == first                  # normal calls reuse the worker
        assert p.call("sectools:late_write", {"path": str(target)}, policy()) == "started"
        time.sleep(1.0)
        assert not target.exists(), "a thread wrote a file the call was never granted, after the call returned"
        assert p.call("sectools:pid", {}, policy()) != first                  # that worker was retired


# ---------------------------------------------------------------- gmd serve --no-auth
def raw_status(port, request: bytes) -> int:
    s = socket.create_connection(("127.0.0.1", port), timeout=10)
    try:
        s.sendall(request)
        return int(s.recv(4096).split(b" ", 2)[1])
    finally:
        s.close()


def test_without_tokens_a_web_page_cannot_start_runs_or_read_them():
    body = b'{"flow": "triage", "args": ["x"]}'
    with Api(script=ROUTINE, auth=Auth(open=True)) as api:
        simple_post = (b"POST /runs HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Type: text/plain\r\n"
                       b"Origin: https://evil.example\r\nContent-Length: %d\r\nConnection: close\r\n\r\n"
                       % len(body)) + body
        assert raw_status(api.port, simple_post) == 415                       # a cross-site form or fetch()
        no_body = b"POST /runs/run_0123abcd/resume HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n"
        assert raw_status(api.port, no_body) == 415
        rebound = b"GET /runs HTTP/1.1\r\nHost: evil.example:8787\r\nConnection: close\r\n\r\n"
        assert raw_status(api.port, rebound) == 403                           # DNS rebinding
        status, run, _ = api.request("POST", "/runs", {"flow": "triage", "args": ["x"]})   # a local script
        assert status == 202, run
        assert api.request("GET", "/health")[0] == 200


def test_with_tokens_the_host_header_does_not_matter():
    with Api(script=ROUTINE) as api:
        assert api.request("GET", "/runs", token=ADMIN, headers={"Host": "proxy.example.com"})[0] == 200


def test_host_header_parsing():
    assert _host_name("localhost:8787") == "localhost" and _host_name("127.0.0.1") == "127.0.0.1"
    assert _host_name("[::1]:80") == "[::1]" and _host_name("EVIL.example") == "evil.example"
    assert _host_name(None) == ""


# ---------------------------------------------------------------- slow or silent clients
def test_an_idle_connection_is_dropped():
    fx = Fixture(script=ROUTINE)
    server = make_server(fx.service, Auth(ADMIN), "127.0.0.1", 0, request_timeout=1)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        s = socket.create_connection(("127.0.0.1", server.server_address[1]))
        s.settimeout(10)
        t0 = time.time()
        assert s.recv(1) == b""                                               # closed by the server
        assert time.time() - t0 < 8
        s.close()
    finally:
        server.shutdown()
        server.server_close()
        fx.close()


# ---------------------------------------------------------------- limit 8: the generated admin token
def test_a_generated_admin_token_goes_to_a_file_only_its_owner_can_read(tmp_path):
    from ganymede_flow_cli.cli import ADMIN_TOKEN_FILE, _write_admin_token
    stale = tmp_path / ADMIN_TOKEN_FILE
    stale.parent.mkdir(parents=True)
    stale.write_text("old token\n", encoding="utf-8")
    if os.name != "nt":
        stale.chmod(0o644)                         # an old, readable file is replaced, not reused
    path = _write_admin_token(tmp_path, "s3cret-token")
    assert path == stale and path.read_text(encoding="utf-8") == "s3cret-token\n"
    if os.name != "nt":
        assert path.stat().st_mode & 0o777 == 0o600