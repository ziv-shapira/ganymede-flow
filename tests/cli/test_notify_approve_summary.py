"""Messages when a run suspends (`[[serve.notify]]`), the approval page, and `gmd runs --summary`."""
import base64
import hashlib
import http.client
import json
import os
import re
import tempfile
import threading
import time
from html.parser import HTMLParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from ganymede_flow.journal import Journal
from ganymede_flow.project import ManifestError, NotifyConfig, ServeConfig, load_manifest
from ganymede_flow_cli import approve_page
from ganymede_flow_cli.commands.runs_show_threads import summarize_runs
from ganymede_flow_cli.httpapi import Auth, make_server
from ganymede_flow_cli.notify import build_payload, slack_text
from ganymede_flow_cli.serve import Service
from tests.cli.test_serve import ROUTINE, SECRET, Env, Fixture, poll
from tests.runtime.test_project import call_main, chdir, raises, write_manifest

URL_ENV = "TEST_NOTIFY_URL"


class _QuietServer(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):       # a client closing its end is not news
        pass


class Receiver:
    """A local HTTP server that records what is posted to it, and answers with the statuses it is given."""

    def __init__(self, statuses=(200,)):
        self.posts, self.statuses = [], list(statuses)
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                status = outer.statuses.pop(0) if len(outer.statuses) > 1 else outer.statuses[0]
                outer.posts.append({"path": self.path, "headers": {k.lower(): v for k, v in self.headers.items()},
                                    "body": body, "status": status})
                self.send_response(status)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *a):
                pass

        self.server = _QuietServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/secret-path-token"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def json(self, i=0):
        return json.loads(self.posts[i]["body"])

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def notifying(receiver, *, notify=None, public_url="https://flows.example.com", **kw):
    cfg = ServeConfig(notify=[notify or NotifyConfig("ops", URL_ENV, **kw)], public_url=public_url)
    fx = Fixture(config=cfg)
    fx.service.notifier._sleep = lambda s: None            # no waiting between attempts
    return fx


def start_and_wait(fx, message="charged twice"):
    run_id = fx.service.start("triage", [message])["run_id"]
    fx.wait()
    fx.service.notifier.wait()
    return run_id


# ====================================================================== configuration
def test_notify_section_of_the_manifest():
    with tempfile.TemporaryDirectory() as d:
        m = load_manifest(write_manifest(d, '[serve]\npublic_url = "https://flows.example.com/"\n'
                                            '[[serve.notify]]\nname = "ops"\nurl_env = "OPS_URL"\n'
                                            '[[serve.notify]]\nname = "bots"\nurl_env = "B"\nsecret_env = "S"\n'
                                            'flow = "triage"\non = ["approval", "time"]\nformat = "slack"\n'
                                            'include_value = true\n'))
        assert m.warnings == [] and m.serve.public_url == "https://flows.example.com"        # no trailing slash
        ops, bots = m.serve.notify
        assert (ops.on, ops.format, ops.include_value, ops.flow) == (("approval", "review", "input"), "json", False, None)
        assert (bots.on, bots.format, bots.include_value, bots.secret_env, bots.flow) == (
            ("approval", "time"), "slack", True, "S", "triage")
        for bad in ('[[serve.notify]]\nname = "x"\n',                                         # no url_env
                    '[[serve.notify]]\nurl_env = "U"\n',                                      # no name
                    '[[serve.notify]]\nname = "x"\nurl_env = "U"\nurl = "http://a"\n',         # the URL is never in the file
                    '[[serve.notify]]\nname = "x"\nurl_env = "U"\non = ["done"]\n',
                    '[[serve.notify]]\nname = "x"\nurl_env = "U"\non = []\n',
                    '[[serve.notify]]\nname = "x"\nurl_env = "U"\nformat = "xml"\n',
                    '[[serve.notify]]\nname = "x"\nurl_env = "U"\ninclude_value = "yes"\n',
                    '[[serve.notify]]\nname = "x"\nurl_env = "U"\n[[serve.notify]]\nname = "x"\nurl_env = "V"\n',
                    '[serve]\npublic_url = "flows.example.com"\n',
                    '[serve]\npublic_url = "ftp://flows.example.com"\n'):
            raises(ManifestError, lambda: load_manifest(write_manifest(d, bad)))


def test_validate_stops_the_server_when_a_notification_could_never_be_sent():
    with Fixture(config=ServeConfig(notify=[NotifyConfig("a", "NOTIFY_A_URL", "NOTIFY_A_SECRET", flow="nope")])) as fx:
        problems = fx.service.validate()
        assert any("NOTIFY_A_URL" in p and "not set" in p for p in problems)
        assert any("NOTIFY_A_SECRET" in p for p in problems)
        assert any("`nope`" in p for p in problems)
        with Env(NOTIFY_A_URL="ftp://example.com/x", NOTIFY_A_SECRET="s"):
            assert any("not an http or https URL" in p for p in fx.service.validate())
        with Env(NOTIFY_A_URL="http://127.0.0.1:9/x", NOTIFY_A_SECRET="s"):
            assert [p for p in fx.service.validate() if "`a`" in p and "nope" not in p] == []


# ====================================================================== messages
def test_a_suspended_run_sends_one_message_with_what_it_waits_for_and_where_to_answer():
    r = Receiver()
    try:
        with Env(**{URL_ENV: r.url}), notifying(r) as fx:
            run_id = start_and_wait(fx)
            assert len(r.posts) == 1 and r.posts[0]["path"] == "/secret-path-token"
            msg = r.json()
            assert msg["type"] == "run.suspended" and msg["run_id"] == run_id and msg["flow"] == "triage"
            assert msg["awaiting"] == {"kind": "approval", "step": "1"}
            assert msg["approval_url"] == f"https://flows.example.com/approve/{run_id}"
            assert "asking" not in msg                                  # the value stays out unless asked for
            assert "charged twice" not in r.posts[0]["body"].decode()
    finally:
        r.close()


def test_the_value_is_sent_only_when_include_value_says_so():
    r = Receiver()
    try:
        with Env(**{URL_ENV: r.url}), notifying(r, include_value=True) as fx:
            start_and_wait(fx)
            assert r.json()["asking"]["urgency"] == "urgent"
    finally:
        r.close()


def test_a_run_that_finishes_without_waiting_sends_nothing():
    r = Receiver()
    try:
        cfg = ServeConfig(notify=[NotifyConfig("ops", URL_ENV)])
        with Env(**{URL_ENV: r.url}), Fixture(script=ROUTINE, config=cfg) as fx:
            fx.service.start("triage", ["a"])
            fx.wait()
            fx.service.notifier.wait()
            assert r.posts == []
    finally:
        r.close()


def test_a_message_goes_only_to_those_who_asked_for_that_flow_and_that_kind_of_wait():
    r = Receiver()
    try:
        with Env(**{URL_ENV: r.url}):
            for kw in ({"flow": "other"}, {"on": ("event", "time")}):
                with notifying(r, **kw) as fx:
                    start_and_wait(fx)
                    assert r.posts == [], kw
            with notifying(r, flow="triage", on=("approval",)) as fx:
                start_and_wait(fx)
                assert len(r.posts) == 1
    finally:
        r.close()


def test_without_a_public_url_the_message_has_no_link():
    r = Receiver()
    try:
        with Env(**{URL_ENV: r.url}), notifying(r, public_url=None) as fx:
            start_and_wait(fx)
            assert r.json()["approval_url"] is None
    finally:
        r.close()


def test_the_slack_format_is_a_text_message():
    r = Receiver()
    try:
        with Env(**{URL_ENV: r.url}), notifying(r, format="slack", include_value=True) as fx:
            run_id = start_and_wait(fx)
            msg = r.json()
            assert list(msg) == ["text"]
            assert run_id in msg["text"] and "waiting for an approval" in msg["text"]
            assert f"https://flows.example.com/approve/{run_id}" in msg["text"] and "urgent" in msg["text"]
    finally:
        r.close()


def test_a_message_is_signed_like_a_webhook_when_a_secret_is_set():
    from ganymede_flow_cli.serve import SIGNATURE_TOLERANCE
    r = Receiver()
    try:
        with Env(**{URL_ENV: r.url, "TEST_NOTIFY_SECRET": SECRET}), notifying(r, secret_env="TEST_NOTIFY_SECRET") as fx:
            start_and_wait(fx)
            h, body = r.posts[0]["headers"], r.posts[0]["body"]
            stamp = int(h["x-ganymede-timestamp"])
            assert abs(time.time() - stamp) < SIGNATURE_TOLERANCE
            assert h["x-ganymede-signature"] == Service.sign(SECRET, body, stamp)
    finally:
        r.close()


def test_a_failed_delivery_is_tried_again_and_never_touches_the_run():
    r = Receiver(statuses=(500, 503, 200))
    try:
        with Env(**{URL_ENV: r.url}), notifying(r) as fx:
            run_id = start_and_wait(fx)
            assert [p["status"] for p in r.posts] == [500, 503, 200]
            assert fx.service.summary(run_id)["status"] == "suspended"
    finally:
        r.close()


def test_a_refusal_is_not_retried_and_a_dead_receiver_is_logged_without_the_url():
    r = Receiver(statuses=(404,))
    logged = []
    try:
        with Env(**{URL_ENV: r.url}), notifying(r) as fx:
            fx.service.notifier.log = logged.append
            run_id = start_and_wait(fx)
            assert len(r.posts) == 1 and fx.service.summary(run_id)["status"] == "suspended"
    finally:
        r.close()
    assert logged and "HTTP 404" in logged[0] and "secret-path-token" not in logged[0]
    with Env(**{URL_ENV: r.url}), notifying(r) as fx:                       # the receiver is gone now
        fx.service.notifier.log = logged.append
        run_id = start_and_wait(fx)
        assert fx.service.summary(run_id)["status"] == "suspended"
    assert len(logged) == 2 and "secret-path-token" not in logged[1]


def test_payload_and_text_for_a_timed_wait_carry_no_approval_link():
    cfg = NotifyConfig("t", "U", on=("time",))
    summary = {"run_id": "run_00000001", "flow": "f", "awaiting": {"kind": "time", "step": "2", "asking": 5,
                                                                    "until": "2026-12-11T09:00:00+00:00"}}
    payload = build_payload(cfg, summary, "https://x/approve/run_00000001")
    assert payload["approval_url"] is None and payload["awaiting"]["until"] == "2026-12-11T09:00:00+00:00"
    assert "waiting for a timer until 2026-12-11" in slack_text(payload) and "https://x" not in slack_text(payload)


# ====================================================================== the approval page
def serve_http(fx, auth):
    server = make_server(fx.service, auth, "127.0.0.1", 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def fetch(server, path, method="GET", headers=None):
    c = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=20)
    c.request(method, path, headers=headers or {})
    resp = c.getresponse()
    body = resp.read()
    c.close()
    return resp.status, resp, body


def test_the_approval_page_loads_without_a_token_and_holds_nothing_about_any_run():
    with Fixture() as fx:
        server = serve_http(fx, Auth("admin-tok", "appr-tok"))
        try:
            run_id = fx.service.start("triage", ["charged twice"])["run_id"]
            fx.wait()
            for path in ("/approve", f"/approve/{run_id}"):
                status, resp, body = fetch(server, path)
                page = body.decode("utf-8")
                assert status == 200 and resp.getheader("Content-Type").startswith("text/html")
                assert page == approve_page.PAGE                       # the same page for every run
                assert "charged twice" not in page and run_id not in page
                assert resp.getheader("Cache-Control") == "no-store"
                assert resp.getheader("Referrer-Policy") == "no-referrer"
                assert resp.getheader("X-Frame-Options") == "DENY"
            status, _, _ = fetch(server, "/approve", method="POST")
            assert status == 405
            status, _, _ = fetch(server, "/approve/not-a-run")
            assert status == 404
        finally:
            server.shutdown()
            server.server_close()


class _RawElementParser(HTMLParser):
    """Collects the exact text of every <script> and <style> element, whatever the tag's case."""

    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.elements = []
        self._open = None

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self._open = tag
            self.elements.append((tag, ""))

    def handle_endtag(self, tag):
        if tag == self._open:
            self._open = None

    def handle_data(self, data):
        if self._open:
            tag, text = self.elements[-1]
            self.elements[-1] = (tag, text + data)


def _raw_elements(page):
    parser = _RawElementParser()
    parser.feed(page)
    parser.close()
    return parser.elements


def test_the_pages_policy_allows_exactly_its_own_script_and_style_and_no_markup_from_a_run():
    status_ok = None
    with Fixture() as fx:
        server = serve_http(fx, Auth("admin-tok"))
        try:
            status_ok, resp, body = fetch(server, "/approve")
            csp = resp.getheader("Content-Security-Policy")
        finally:
            server.shutdown()
            server.server_close()
    page = body.decode("utf-8")
    elements = _raw_elements(page)
    assert sorted(tag for tag, _ in elements) == ["script", "style"]   # one of each, in any letter case
    script = next(text for tag, text in elements if tag == "script")
    style = next(text for tag, text in elements if tag == "style")

    def digest(text):
        return "'sha256-" + base64.b64encode(hashlib.sha256(text.encode()).digest()).decode() + "'"

    assert status_ok == 200
    assert f"script-src {digest(script)};" in csp and f"style-src {digest(style)};" in csp
    assert "default-src 'none'" in csp and "connect-src 'self'" in csp and "frame-ancestors 'none'" in csp
    assert "unsafe-inline" not in csp and "unsafe-eval" not in csp
    assert page.lower().count("<script") == 1 and "src=" not in page and "onclick" not in page
    for sink in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "location.href ="):
        assert sink not in script                       # what a run shows goes in as text, never as markup
    assert 'sessionStorage.setItem(KEY' in script and "localStorage" not in script and "document.cookie" not in script


def test_what_the_page_does_goes_through_the_endpoints_the_approver_token_already_has():
    with Fixture() as fx:
        server = serve_http(fx, Auth("admin-tok", "appr-tok"))
        try:
            run_id = fx.service.start("triage", ["charged twice"])["run_id"]
            fx.wait()
            appr = {"Authorization": "Bearer appr-tok"}
            status, _, body = fetch(server, f"/runs/{run_id}", headers=appr)
            seen = json.loads(body)
            assert status == 200 and seen["awaiting"]["kind"] == "approval" and "args" not in seen
            assert fetch(server, f"/runs/{run_id}")[0] == 401                  # the page's first answer: sign in
            c = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=20)
            c.request("POST", f"/runs/{run_id}/approve", json.dumps({"approved": True}),
                      {**appr, "Content-Type": "application/json"})
            resp = c.getresponse()
            resp.read()
            c.close()
            assert resp.status == 202
            fx.wait()
            assert fx.service.summary(run_id)["status"] == "done"
        finally:
            server.shutdown()
            server.server_close()


# ====================================================================== gmd runs --summary
def add_run(journal, run_id, flow, status, *, cost=0, tokens=(0, 0), ms=0, created=None):
    journal.create_run(run_id, flow, {}, "", "main.gmd", [])
    if created is not None:
        journal._exec("UPDATE runs SET created=? WHERE run_id=?", (created, run_id))
    journal.begin(run_id, "1", "agent", "classify", flow, "h", {})
    journal.finish(run_id, "1", "x", 1, tokens[0], tokens[1], ms, cost)
    journal.set_status(run_id, status)


@pytest.fixture
def journal(tmp_path):
    j = Journal(tmp_path / "journal.db")
    yield j
    j.close()


def test_the_summary_counts_how_runs_ended_and_averages_what_the_finished_ones_cost(journal):
    add_run(journal, "run_00000001", "triage", "done", cost=40_000, tokens=(1000, 200), ms=2000)
    add_run(journal, "run_00000002", "triage", "done", cost=20_000, tokens=(500, 100), ms=1000)
    add_run(journal, "run_00000003", "triage", "failed", cost=60_000, tokens=(1500, 300), ms=3000)
    add_run(journal, "run_00000004", "triage", "suspended", cost=99_000, ms=9000)       # not finished: not averaged
    add_run(journal, "run_00000005", "digest", "error", cost=0)
    rows = {r["flow"]: r for r in summarize_runs(journal)}
    t = rows["triage"]
    assert (t["runs"], t["done"], t["failed"], t["waiting"], t["other"]) == (4, 2, 1, 1, 0)
    assert t["cost_micro"] == 120_000 and t["tokens"] == 3600 and t["seconds"] == 6.0
    assert rows["digest"]["failed"] == 1 and rows["digest"]["cost_micro"] == 0
    assert [r["flow"] for r in summarize_runs(journal)] == ["triage", "digest"]           # busiest first


def test_the_summary_can_look_at_one_flow_or_a_recent_stretch(journal):
    now = time.time()
    add_run(journal, "run_00000001", "triage", "done", created=now - 10 * 86400)
    add_run(journal, "run_00000002", "triage", "done", created=now - 3600)
    add_run(journal, "run_00000003", "digest", "done", created=now - 3600)
    assert [(r["flow"], r["runs"]) for r in summarize_runs(journal, since=now - 86400)] == [("digest", 1), ("triage", 1)]
    assert [(r["flow"], r["runs"]) for r in summarize_runs(journal, flow="triage")] == [("triage", 2)]
    assert summarize_runs(journal, flow="triage", since=now) == []


def test_gmd_runs_summary_prints_a_table(tmp_path):
    db = tmp_path / "j.db"
    j = Journal(db)
    add_run(j, "run_00000001", "triage", "done", cost=40_000, tokens=(1000, 200), ms=2000)
    add_run(j, "run_00000002", "triage", "failed", cost=60_000, tokens=(1000, 200), ms=4000)
    add_run(j, "run_00000003", "triage", "suspended")
    j.close()
    with chdir(tmp_path):
        code, out, err = call_main("runs", "--summary", "--journal", str(db))
        assert code == 0, err
        assert re.search(r"triage\s+3\s+1\s+1\s+50%\s+1\s+\$0\.0500\s+\$0\.1000\s+1,200\s+3\.0s", out), out
        assert "averaged over the runs that ended" in out
        code, out, _ = call_main("runs", "--summary", "--since", "1h", "--journal", str(db))
        assert code == 0 and "started in the last 1h" in out
        code, out, _ = call_main("runs", "--summary", "--flow", "triag", "--journal", str(db))
        assert code == 0 and "no runs of flow `triag`" in out and "Did you mean `triage`" in out
        code, _, _ = call_main("runs", "--summary", "--since", "soon", "--journal", str(db))
        assert isinstance(code, str) and "--since" in code and "soon" in code             # a message, exit code 1
        code, _, _ = call_main("runs", "--since", "7d", "--journal", str(db))
        assert isinstance(code, str) and "--summary" in code
        code, out, _ = call_main("runs", "--journal", str(db))                     # without --summary: the list, as before
        assert code == 0 and "run_00000001" in out
