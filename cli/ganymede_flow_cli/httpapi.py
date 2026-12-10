"""The HTTP face of `gmd serve` (standard library only).

    GET  /health                    no auth   {"status": "ok", "api": "1", "version": "<gmd version>"}
    GET  /approve[/{id}]            no auth   the approval page (static HTML; it asks for a token and uses the
                                              endpoints below, so it can do nothing a token cannot)
    GET  /flows                     admin
    GET  /runs?status=&limit=&thread=   admin
    POST /runs                      admin     {"flow": "triage", "args": [...] | {...}, "file": "src/x.gmd"?,
                                               "thread": "user-42"?, "stream": true?}
                                              header Idempotency-Key: dedupes client retries
                                              with "stream": true, the answer is the run's events (as below)
    GET  /runs/{id}/stream          admin     the run's events from now on, as server-sent events, ending with
                                              `finished` (at once, for a run that is not being worked on)
    GET  /threads                   admin     threads and what they hold
    GET  /threads/{id}?agent=       admin     what a thread remembers: memory and state
    DELETE /threads/{id}?agent=&state=   admin   forget it, or one agent's memory or one state (its runs stay)
    PUT  /threads/{id}/state/{name} admin     {"value": <the state's new value>}
    GET  /runs/{id}                 admin or approver   (admin: with the journal's steps; approver: see approver_view)
    POST /runs/{id}/approve         admin or approver   {"approved": true | false, "reason": "..." (optional),
                                                         "value": <a changed value for a human.review> (optional)}
    POST /runs/{id}/resume          admin               {"rerun": false}
    POST /runs/{id}/answer          admin or approver   {"value": <the answer to a human.ask>}
    POST /runs/{id}/events/{name}   admin               {"value": <the event's value>}
    POST /runs/{id}/cancel          admin
    POST /hooks/{name}              HMAC signature, no token: X-Ganymede-Timestamp: <unix seconds> and
                                              X-Ganymede-Signature: sha256=<hex of HMAC("<timestamp>." + body)>
                                              (or the body alone, for hooks with signature = "body")

Two bearer tokens, two roles. The approver token sees a run waiting for an approval (only what it needs to
decide: Service.approver_view) and answers it, and nothing else: it cannot start, list or resume runs, and to
it any other run is the same 404 as one that does not exist. There is no CORS and no TLS here; bind to loopback and put a
reverse proxy in front of anything you expose.

This is a public contract, documented in docs/http-api.md; tests/test_public_api.py keeps the two in step.
"""
from __future__ import annotations

import hmac
import json
import queue
import re
import sys
import traceback
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Optional
from urllib.parse import parse_qs, unquote, urlparse

from ganymede_flow.effects import NO_EDIT
from ganymede_flow.journal_crypto import JournalKeyError

from . import __version__, approve_page
from .serve import Service, ServiceError

API_VERSION = "1"            # the HTTP contract in docs/http-api.md; GET /health reports it
ADMIN, APPROVER = "admin", "approver"
DRAIN_EXTRA = 64 * 1024     # an oversized body up to max_body + this is still read and discarded before replying
REQUEST_TIMEOUT = 30        # seconds a connection may sit idle or trickle a request before it is dropped
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "[::1]", "::1"}


def _host_name(header: Optional[str]) -> str:
    """The host part of a Host header, lower-cased: "localhost:8787" -> "localhost", "[::1]:80" -> "[::1]"."""
    h = (header or "").strip().lower()
    if h.startswith("["):
        return h[: h.find("]") + 1] if "]" in h else h
    return h.rsplit(":", 1)[0] if h.count(":") == 1 else h


@dataclass
class Auth:
    admin: Optional[str] = None
    approver: Optional[str] = None
    open: bool = False                       # --no-auth (loopback only)

    def role(self, header: Optional[str]) -> Optional[str]:
        if self.open:
            return ADMIN
        if not header or not header.lower().startswith("bearer "):
            return None
        presented = header[7:].strip().encode("utf-8")
        for role, token in ((ADMIN, self.admin), (APPROVER, self.approver)):
            if token and hmac.compare_digest(presented, token.encode("utf-8")):
                return role
        return None


KEEPALIVE = 15             # seconds between keep-alive comments on a quiet event stream


@dataclass
class _Stream:
    """What a handler returns to answer with a run's events instead of one JSON body."""
    run_id: str
    events: queue.Queue


@dataclass
class _Page:
    """A fixed HTML page (the approval page), as opposed to a JSON answer."""
    html: str


_RUN_ID = r"(run_[0-9a-f]{8})"
ROUTES = [
    ("GET", re.compile(r"^/health$"), None),
    ("GET", re.compile(r"^/approve$"), None),
    ("GET", re.compile(rf"^/approve/{_RUN_ID}$"), None),
    ("GET", re.compile(r"^/flows$"), {ADMIN}),
    ("GET", re.compile(r"^/runs$"), {ADMIN}),
    ("POST", re.compile(r"^/runs$"), {ADMIN}),
    ("GET", re.compile(rf"^/runs/{_RUN_ID}$"), {ADMIN, APPROVER}),
    ("GET", re.compile(rf"^/runs/{_RUN_ID}/stream$"), {ADMIN}),
    ("POST", re.compile(rf"^/runs/{_RUN_ID}/approve$"), {ADMIN, APPROVER}),
    ("POST", re.compile(rf"^/runs/{_RUN_ID}/resume$"), {ADMIN}),
    ("POST", re.compile(rf"^/runs/{_RUN_ID}/answer$"), {ADMIN, APPROVER}),
    ("POST", re.compile(rf"^/runs/{_RUN_ID}/events/([A-Za-z_][A-Za-z0-9_]*)$"), {ADMIN}),
    ("POST", re.compile(rf"^/runs/{_RUN_ID}/cancel$"), {ADMIN}),
    ("GET", re.compile(r"^/threads$"), {ADMIN}),
    ("GET", re.compile(r"^/threads/([^/]+)$"), {ADMIN}),
    ("DELETE", re.compile(r"^/threads/([^/]+)$"), {ADMIN}),
    ("PUT", re.compile(r"^/threads/([^/]+)/state/([A-Za-z_][A-Za-z0-9_]*)$"), {ADMIN}),
    ("POST", re.compile(r"^/hooks/([A-Za-z0-9_-]+)$"), "hook"),
]


CLIENT_GONE = (ConnectionResetError, ConnectionAbortedError, BrokenPipeError, TimeoutError)


class _Server(ThreadingHTTPServer):
    """A client that hangs up (resets the connection while the server waits for its next request on a kept-alive
    connection, say) is ordinary, not an error: no traceback for it on stderr. Anything else is reported as usual."""

    def handle_error(self, request, client_address):
        if isinstance(sys.exc_info()[1], CLIENT_GONE):
            return
        super().handle_error(request, client_address)


def make_server(service: Service, auth: Auth, host: str, port: int, max_body: int = 1_000_000,
                request_timeout: float = REQUEST_TIMEOUT) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        server_version = "ganymede"
        sys_version = ""
        protocol_version = "HTTP/1.1"
        timeout = request_timeout                # without it, a silent client holds a server thread forever

        # ---------------------------------------------------------------- plumbing
        def log_message(self, fmt, *args):                           # one quiet line per request
            if not hasattr(self, "command"):                         # dropped before a request line arrived
                service.log(f"{self.address_string()} " + (fmt % args if args else fmt))
                return
            service.log(f"{self.address_string()} {self.command} {self.path.split('?')[0]} -> "
                        f"{args[1] if len(args) > 1 else ''}")

        def _drain(self) -> bool:
            """Read and discard a request body nobody consumed (say, a POST rejected with 401 or 403).

            Closing a socket with unread data makes the OS reset the connection instead of closing it, and a
            reset can destroy the response before the client reads it (WinError 10053 on Windows). Reading the
            body first gives a clean close, and the connection can even be reused. Returns False when the body
            cannot be drained safely (chunked, malformed, or far too large): the connection must then close."""
            if getattr(self, "_body_read", False) or self.command not in ("POST", "PUT"):
                return True
            if "chunked" in self.headers.get("Transfer-Encoding", "").lower():
                return False
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                return False
            if length < 0 or length > max_body + DRAIN_EXTRA:
                return False
            remaining = length
            try:
                while remaining > 0:
                    chunk = self.rfile.read(min(remaining, 65536))
                    if not chunk:
                        return False
                    remaining -= len(chunk)
            except OSError:
                return False
            self._body_read = True
            return True

        def _send(self, status: int, obj) -> None:
            drained = self._drain()
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            if status == 401:
                self.send_header("WWW-Authenticate", 'Bearer realm="ganymede"')
            if not drained:
                self.close_connection = True                     # an unread body would corrupt the next request
                self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)

        def _send_page(self, page: "_Page") -> None:
            """The approval page: the same for everyone and holding no run data, so it needs no token to load.
            Its script and style are allowed by hash and it may connect only back here."""
            self._drain()
            body = page.html.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Security-Policy", approve_page.CSP)
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def _error(self, status: int, code: str, message: str) -> None:
            self._send(status, {"error": {"code": code, "message": message}})

        def _send_stream(self, stream: "_Stream") -> None:
            """Server-sent events: `event: <type>` and `data: <the event as JSON>` per event, until the run's
            `finished` event; a comment every KEEPALIVE seconds keeps proxies from closing a quiet stream. The
            connection closes after it (no Content-Length)."""
            self._drain()
            self.close_connection = True
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Accel-Buffering", "no")         # nginx: pass each event on at once
            self.send_header("Connection", "close")
            self.end_headers()
            try:
                while True:
                    try:
                        event = stream.events.get(timeout=KEEPALIVE)
                    except queue.Empty:
                        self.wfile.write(b": keep-alive\n\n")
                        self.wfile.flush()
                        continue
                    data = json.dumps(event, ensure_ascii=False)
                    self.wfile.write(f"event: {event.get('type')}\ndata: {data}\n\n".encode("utf-8"))
                    self.wfile.flush()
                    if event.get("type") == "finished":
                        return
            except OSError:                                      # the client went away; the run goes on
                return
            finally:
                service.unwatch(stream.run_id, stream.events)

        def _read_body(self) -> bytes:
            if "chunked" in self.headers.get("Transfer-Encoding", "").lower():
                raise ServiceError(411, "length_required", "chunked bodies are not supported; send Content-Length")
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                raise ServiceError(400, "bad_length", "invalid Content-Length") from None
            if length < 0:
                raise ServiceError(400, "bad_length", "invalid Content-Length")
            if length > max_body:
                raise ServiceError(413, "too_large", f"the body is larger than {max_body:,} bytes")
            data = self.rfile.read(length) if length else b""
            self._body_read = True
            return data

        def _json_body(self) -> dict:
            raw = self._read_body()
            if not raw:
                return {}
            try:
                body = json.loads(raw.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                raise ServiceError(400, "bad_json", "the body is not valid JSON") from None
            if not isinstance(body, dict):
                raise ServiceError(400, "bad_json", "the body must be a JSON object")
            return body

        # ---------------------------------------------------------------- dispatch
        def _dispatch(self, method: str) -> None:
            url = urlparse(self.path)
            self._body_read = False
            for m, pattern, roles in ROUTES:
                match = pattern.match(url.path)
                if match is None or m != method:
                    continue
                try:
                    role = None
                    if roles not in (None, "hook"):
                        if auth.open:
                            self._guard_open_mode(method)
                        role = auth.role(self.headers.get("Authorization"))
                        if role is None:
                            raise ServiceError(401, "unauthorized", "a valid bearer token is required")
                        if role not in roles:
                            raise ServiceError(403, "forbidden", f"the `{role}` token cannot do this")
                    status, payload = self._handle(method, url, match, role)
                    if isinstance(payload, _Stream):
                        self._send_stream(payload)
                    elif isinstance(payload, _Page):
                        self._send_page(payload)
                    else:
                        self._send(status, payload)
                except ServiceError as e:
                    self._error(e.status, e.code, e.message)
                except JournalKeyError as e:            # names the variable to set, never the key
                    self._error(500, "journal_key", str(e))
                except Exception:  # noqa: BLE001
                    service.log("internal error:\n" + traceback.format_exc())
                    self._error(500, "internal_error", "something went wrong on the server")
                return
            allowed = sorted({m for m, p, _ in ROUTES if p.match(url.path)})
            if allowed:
                self._error(405, "method_not_allowed", f"{method} is not allowed here (allowed: {', '.join(allowed)})")
            else:
                self._error(404, "not_found", f"no such endpoint: {url.path}")

        def _guard_open_mode(self, method: str) -> None:
            """--no-auth trusts whoever can reach the port, and a web page in the user's browser can reach it too.
            Two checks keep such pages out, while scripts and curl on this machine keep working:
              * the Host header must name loopback, which defeats DNS rebinding (evil.example -> 127.0.0.1);
              * POSTs must be application/json, which a page cannot send cross-site without a CORS preflight,
                and this server answers no preflight."""
            if _host_name(self.headers.get("Host")) not in LOOPBACK_HOSTS:
                raise ServiceError(403, "bad_host", "without tokens (--no-auth), requests must address the server "
                                                    "as localhost or 127.0.0.1")
            ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if method in ("POST", "PUT") and ctype != "application/json":
                raise ServiceError(415, "unsupported_media_type", f"without tokens (--no-auth), {method} requests "
                                                                  f"must send Content-Type: application/json")

        def _handle(self, method, url, match, role):
            path = url.path
            if path == "/health":
                return 200, {"status": "ok", "api": API_VERSION, "version": __version__}
            if path == "/approve" or path.startswith("/approve/"):
                return 200, _Page(approve_page.PAGE)
            if path == "/flows":
                return 200, service.flows()
            if path == "/runs" and method == "GET":
                q = parse_qs(url.query)
                try:
                    limit = int(q.get("limit", ["50"])[0])
                except ValueError:
                    raise ServiceError(400, "bad_query", "`limit` must be a whole number") from None
                return 200, {"runs": service.list_runs(q.get("status", [None])[0], limit,
                                                       q.get("thread", [None])[0])}
            if path == "/runs":
                body = self._json_body()
                name = body.get("flow")
                if not isinstance(name, str):
                    raise ServiceError(400, "bad_request", "`flow` (the flow's name) is required")
                file, thread = body.get("file"), body.get("thread")
                if file is not None and not isinstance(file, str):
                    raise ServiceError(400, "bad_request", "`file` must be a string")
                if thread is not None and not isinstance(thread, str):
                    raise ServiceError(400, "bad_thread", "`thread` must be a string")
                stream = body.get("stream", False)
                if not isinstance(stream, bool):
                    raise ServiceError(400, "bad_request", "`stream` must be true or false")
                events = queue.Queue() if stream else None
                run = service.start(name, body.get("args", []), file=file, trigger="api",
                                    idempotency_key=self.headers.get("Idempotency-Key"), thread=thread,
                                    events=events)
                if stream:                                 # answer with the run's events, from its first one
                    return 200, _Stream(run["run_id"], events)
                return (200 if run.get("duplicate") else 202), run
            if path == "/threads":
                return 200, {"threads": service.threads()}
            if path.startswith("/threads/"):
                thread = unquote(match.group(1))
                if method == "PUT":
                    body = self._json_body()
                    if "value" not in body:
                        raise ServiceError(400, "bad_request", '`value` (the new value) is required, e.g. '
                                                               '{"value": {"plan": "pro"}}')
                    return 200, service.set_thread_state(thread, match.group(2), body["value"])
                q = parse_qs(url.query)
                agent = q.get("agent", [None])[0]
                if method == "DELETE":
                    return 200, service.clear_thread(thread, agent, q.get("state", [None])[0])
                return 200, service.thread(thread, agent)
            if path.startswith("/hooks/"):
                return 202, service.trigger_hook(match.group(1), self._read_body(),
                                                 {k.lower(): v for k, v in self.headers.items()})
            run_id = match.group(1)
            if path.endswith("/approve"):
                body = self._json_body()
                if not isinstance(body.get("approved"), bool):
                    raise ServiceError(400, "bad_request", '`approved` must be true or false, e.g. {"approved": true}')
                reason = body.get("reason")
                if reason is not None and not isinstance(reason, str):
                    raise ServiceError(400, "bad_request", '`reason` must be a string, e.g. {"approved": false, '
                                                           '"reason": "cite the policy"}')
                edit = body.get("value", NO_EDIT)          # `human.review`: approve with a changed value
                if edit is not NO_EDIT and not body["approved"]:
                    raise ServiceError(400, "bad_request", '`value` approves a review with a changed value, so it '
                                                           'needs "approved": true')
                if role != ADMIN:
                    service.approver_view(run_id)          # a run not waiting is a 404, saying nothing of its status
                run = service.approve(run_id, body["approved"], role, reason or None, edit)
                return 202, run if role == ADMIN else service.approver_view(run_id, waiting=False)
            if path.endswith("/resume"):
                body = self._json_body()
                return 202, service.resume(run_id, role, bool(body.get("rerun", False)))
            if path.endswith("/answer"):
                body = self._json_body()
                if "value" not in body:
                    raise ServiceError(400, "bad_request", '`value` (the answer) is required, e.g. {"value": 3}')
                if role != ADMIN:
                    service.approver_view(run_id)          # a run not waiting for a person is a 404
                run = service.answer(run_id, body["value"], role)
                return 202, run if role == ADMIN else service.approver_view(run_id, waiting=False)
            if "/events/" in path:
                body = self._json_body()
                return 202, service.send_event(run_id, match.group(2), body.get("value"))
            if path.endswith("/cancel"):
                self._json_body()
                return 200, service.cancel(run_id)
            if path.endswith("/stream"):
                return 200, _Stream(run_id, service.watch(run_id))
            if role != ADMIN:                              # the approver sees only what it is asked to approve
                return 200, service.approver_view(run_id)
            return 200, service.get_run(run_id)

        def do_GET(self):
            self._dispatch("GET")

        def do_POST(self):
            self._dispatch("POST")

        def do_PUT(self):
            self._dispatch("PUT")

        def do_DELETE(self):
            self._dispatch("DELETE")

    server = _Server((host, port), Handler)
    server.daemon_threads = True
    return server
