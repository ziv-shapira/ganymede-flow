"""OpenTelemetry traces of runs, sent as OTLP over HTTP (JSON), with the standard library only.

Configured by the standard OpenTelemetry environment variables, so it works with any collector:

  OTEL_EXPORTER_OTLP_TRACES_ENDPOINT   the full URL to POST to (e.g. http://localhost:4318/v1/traces), or
  OTEL_EXPORTER_OTLP_ENDPOINT          the collector's base URL; "/v1/traces" is added
  OTEL_EXPORTER_OTLP_HEADERS           headers to send, "key=value,key2=value2" (an API key, say)
  OTEL_SERVICE_NAME                    the service name (default "ganymede")
  OTEL_SDK_DISABLED=true               turns it off

Nothing is sent when no endpoint is set. Spans are built from the run's events (trace.py), so they cost nothing
when off:

  run FLOW / resume FLOW   one per execution of a run, the root; ganymede.run_id, ganymede.flow, ganymede.status
  agent NAME               an agent call: gen_ai.request.model, gen_ai.usage.input_tokens / output_tokens
  tool NAME                a tool call, under the agent that made it (or the run)

The trace id is derived from the run id, so a run resumed later (in another process, even) continues the same
trace. Spans are sent in one request when the execution ends, from a background thread; a collector that is down
costs the run nothing but a warning on stderr. Prompts, answers and arguments are never sent: only names, counts,
times and statuses.
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import sys
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Optional

from . import __version__

_PENDING: list = []                    # export threads still running (flush() waits for them)
_PENDING_LOCK = threading.Lock()
_WARNED: set = set()


def endpoint(env=None) -> Optional[str]:
    env = os.environ if env is None else env
    if (env.get("OTEL_SDK_DISABLED") or "").strip().lower() == "true":
        return None
    full = (env.get("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT") or "").strip()
    if full:
        return full
    base = (env.get("OTEL_EXPORTER_OTLP_ENDPOINT") or "").strip()
    return base.rstrip("/") + "/v1/traces" if base else None


def headers(env=None) -> dict:
    """OTEL_EXPORTER_OTLP_HEADERS: comma-separated key=value pairs, values URL-encoded as the spec says."""
    from urllib.parse import unquote
    env = os.environ if env is None else env
    out = {}
    for part in (env.get("OTEL_EXPORTER_OTLP_HEADERS") or "").split(","):
        key, sep, value = part.partition("=")
        if sep and key.strip():
            out[key.strip()] = unquote(value.strip())
    return out


def trace_id_of(run_id: str) -> str:
    return hashlib.sha256(f"ganymede-run:{run_id}".encode("utf-8")).hexdigest()[:32]


def _attr(key: str, value: Any) -> dict:
    if isinstance(value, bool):
        v = {"boolValue": value}
    elif isinstance(value, int):
        v = {"intValue": str(value)}
    elif isinstance(value, float):
        v = {"doubleValue": value}
    else:
        v = {"stringValue": str(value)}
    return {"key": key, "value": v}


class _Span:
    def __init__(self, name: str, parent: Optional["_Span"], trace_id: str, start: Optional[int] = None,
                 attributes: Optional[dict] = None):
        self.name, self.trace_id = name, trace_id
        self.span_id = secrets.token_hex(8)
        self.parent_id = parent.span_id if parent is not None else None
        self.start = start if start is not None else time.time_ns()
        self.end: Optional[int] = None
        self.attributes = dict(attributes or {})
        self.error: Optional[str] = None

    def close(self, error: Optional[str] = None, end: Optional[int] = None) -> None:
        if self.end is None:
            self.end = end if end is not None else time.time_ns()
            self.error = error

    def otlp(self) -> dict:
        out = {"traceId": self.trace_id, "spanId": self.span_id, "name": self.name, "kind": 1,
               "startTimeUnixNano": str(self.start), "endTimeUnixNano": str(self.end or time.time_ns()),
               "attributes": [_attr(k, v) for k, v in self.attributes.items()],
               "status": {"code": 2, "message": self.error} if self.error else {"code": 1}}
        if self.parent_id:
            out["parentSpanId"] = self.parent_id
        return out


class RunSpans:
    """Turns one execution's events into spans, and sends them when it finishes. A listener (see trace.py):
    events arrive on the thread that made them, so each thread keeps its own stack of open agent spans, and a
    tool call or agent call goes under the agent open on its thread (`par` branches run on other threads and
    hang off the run)."""

    def __init__(self, tracer, url: str, extra_headers: dict, service: str):
        self.tracer, self.url, self.headers, self.service = tracer, url, extra_headers, service
        self.root: Optional[_Span] = None
        self.spans: list = []
        self.stacks: dict = {}           # thread id -> open agent spans
        self.lock = threading.Lock()

    def detach(self) -> None:
        if self in self.tracer.listeners:
            self.tracer.listeners.remove(self)

    def _top(self) -> Optional[_Span]:
        stack = self.stacks.get(threading.get_ident())
        return stack[-1] if stack else self.root

    def __call__(self, ev: dict) -> None:
        t = ev.get("type")
        with self.lock:
            if t == "run":
                verb = "resume" if ev.get("resumed") else "run"
                self.root = _Span(f"{verb} {ev.get('flow')}", None, trace_id_of(ev.get("run_id") or ""),
                                  attributes={"ganymede.run_id": ev.get("run_id") or "",
                                              "ganymede.flow": ev.get("flow") or "",
                                              "ganymede.resumed": bool(ev.get("resumed"))})
                self.spans.append(self.root)
            elif self.root is None:
                return
            elif t == "agent_start":
                s = _Span(f"agent {ev.get('agent')}", self._top(), self.root.trace_id,
                          attributes={"ganymede.agent": ev.get("agent") or "",
                                      "gen_ai.operation.name": "chat",
                                      "gen_ai.request.model": ev.get("model") or ""})
                self.spans.append(s)
                self.stacks.setdefault(threading.get_ident(), []).append(s)
            elif t == "agent":
                stack = self.stacks.get(threading.get_ident()) or []
                s = next((x for x in reversed(stack) if x.attributes.get("ganymede.agent") == ev.get("agent")), None)
                if s is not None:
                    stack.remove(s)
                    s.attributes.update({"gen_ai.usage.input_tokens": int(ev.get("input_tokens") or 0),
                                         "gen_ai.usage.output_tokens": int(ev.get("output_tokens") or 0)})
                    s.close()
            elif t == "tool":
                end = time.time_ns()
                s = _Span(f"tool {ev.get('tool')}", self._top(), self.root.trace_id,
                          start=end - int(float(ev.get("seconds") or 0) * 1e9),
                          attributes={"ganymede.tool": ev.get("tool") or ""})
                s.close(None if ev.get("ok") else "the tool call failed", end)
                self.spans.append(s)
            elif t == "finished":
                status = ev.get("status") or ""
                failed = status not in ("done", "suspended")
                for stack in self.stacks.values():          # agent calls the run stopped in the middle of
                    for s in stack:
                        s.close("the run stopped during this call")
                self.stacks.clear()
                self.root.attributes["ganymede.status"] = status
                self.root.close((ev.get("message") or status)[:500] if failed else None)
                spans, self.spans = [s for s in self.spans if s.end is not None], []
                self._send(spans)

    def payload(self, spans: list) -> dict:
        return {"resourceSpans": [{
            "resource": {"attributes": [_attr("service.name", self.service),
                                        _attr("service.version", __version__),
                                        _attr("telemetry.sdk.name", "ganymede-flow")]},
            "scopeSpans": [{"scope": {"name": "ganymede-flow", "version": __version__},
                            "spans": [s.otlp() for s in spans]}]}]}

    def _send(self, spans: list) -> None:
        if not spans:
            return
        body = json.dumps(self.payload(spans)).encode("utf-8")
        th = threading.Thread(target=_post, args=(self.url, body, self.headers), daemon=True,
                              name="ganymede-otlp")
        with _PENDING_LOCK:
            _PENDING.append(th)
        th.start()


def _post(url: str, body: bytes, extra: dict) -> None:
    try:
        req = urllib.request.Request(url, data=body, method="POST",
                                     headers={"content-type": "application/json", **extra})
        with urllib.request.urlopen(req, timeout=10) as resp:
            resp.read()
    except (urllib.error.URLError, OSError, ValueError) as e:
        if url not in _WARNED:                 # once per endpoint, not once per run
            _WARNED.add(url)
            print(f"warning: could not send OpenTelemetry traces to {url}: {getattr(e, 'reason', e)}",
                  file=sys.stderr)
    finally:
        with _PENDING_LOCK:
            if threading.current_thread() in _PENDING:
                _PENDING.remove(threading.current_thread())


def attach(tracer, env=None) -> Optional[RunSpans]:
    """Start turning a run's events into spans, if an OTLP endpoint is configured; None if not."""
    url = endpoint(env)
    if url is None:
        return None
    env = os.environ if env is None else env
    spans = RunSpans(tracer, url, headers(env), (env.get("OTEL_SERVICE_NAME") or "").strip() or "ganymede")
    tracer.listeners.append(spans)
    return spans


def flush(timeout: float = 10.0) -> None:
    """Wait for traces still being sent (at the end of `gmd run`, so a short-lived process does not drop them)."""
    deadline = time.monotonic() + timeout
    while True:
        with _PENDING_LOCK:
            pending = list(_PENDING)
        if not pending or time.monotonic() > deadline:
            return
        pending[0].join(max(0.0, deadline - time.monotonic()))
