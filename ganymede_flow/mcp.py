"""MCP tools: `tool search(q: Text) -> Text needs [net] = mcp "github:search_issues"`.

A minimal client for the Model Context Protocol (JSON-RPC 2.0), using only the standard library:

    StdioClient   a local server ([mcp.NAME] command = [...]): started as a process with a clean environment (the
                  variables in `env` only, beside PATH and the like), spoken to in JSON lines on stdin/stdout
    HttpClient    a remote server ([mcp.NAME] url = "..."): the streamable HTTP transport, one POST per message,
                  answered with JSON or a short event stream; `Mcp-Session-Id` is kept and sent back

McpHub starts a server at its first call in a run and stops every server when the run ends or suspends, so no
state is shared between runs. ganymede-flow cannot sandbox a server: the checker proves a tool's `needs` against its
callers before the run (and warns, W008), and the server is trusted with whatever access it has.

Results: an `isError` result, or a JSON-RPC error, is a tool error (`try` catches it as `tool_error`). Otherwise,
for a `Text` return type the text blocks joined by newlines; for `Unit` nothing; for anything else the result's
`structuredContent`, or else its text read as JSON. The runtime then validates that against the declared type.
"""
from __future__ import annotations

import itertools
import json
import os
import queue
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from typing import Any, Optional

from .errors import HostError

PROTOCOL_VERSION = "2025-06-18"
CLIENT_INFO = {"name": "ganymede-flow", "version": "1"}


def _env_value(text: str, server: str) -> str:
    """A header value with each `${VAR}` replaced from the environment; a variable that is not set is an error
    (sending an empty token would fail later and less clearly)."""
    from .project import _ENV_REF

    def sub(m):
        v = os.environ.get(m.group(1))
        if v is None:
            raise HostError("startup", f"MCP server `{server}`: the environment variable {m.group(1)} is not set "
                                       f"(its headers in ganymede.toml use ${{{m.group(1)}}})")
        return v
    return _ENV_REF.sub(sub, text)


class McpClient:
    """What both transports share: the handshake, listing tools, calling one."""

    def __init__(self, cfg, timeout: float, max_bytes: int):
        self.cfg, self.timeout, self.max_bytes = cfg, cfg.timeout or timeout, max_bytes
        self._ids = itertools.count(1)
        self.lock = threading.Lock()                 # one request at a time per server
        self.server_info: dict = {}
        self._tools: Optional[list] = None

    # transports implement these
    def _send(self, msg: dict, timeout: float) -> Optional[dict]:          # the reply to a request, None for a note
        raise NotImplementedError

    def start(self) -> None:
        init = self.request("initialize", {"protocolVersion": PROTOCOL_VERSION, "capabilities": {},
                                           "clientInfo": CLIENT_INFO})
        self.server_info = init.get("serverInfo") or {}
        self.notify("notifications/initialized")

    def request(self, method: str, params: Optional[dict] = None, timeout: Optional[float] = None) -> dict:
        msg = {"jsonrpc": "2.0", "id": next(self._ids), "method": method}
        if params is not None:
            msg["params"] = params
        with self.lock:
            reply = self._send(msg, timeout or self.timeout)
        if reply is None:
            raise HostError("protocol", f"MCP server `{self.cfg.name}` sent no answer to `{method}`")
        if "error" in reply:
            err = reply["error"] or {}
            raise HostError("tool", f"MCP server `{self.cfg.name}`: {err.get('message', 'error')} "
                                    f"(code {err.get('code')})", "McpError")
        result = reply.get("result")
        return result if isinstance(result, dict) else {}

    def notify(self, method: str, params: Optional[dict] = None) -> None:
        msg = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        with self.lock:
            self._send(msg, self.timeout)

    def tools(self) -> list:
        """Every tool the server lists (following `nextCursor`), cached for the life of the connection."""
        if self._tools is None:
            out, cursor = [], None
            for _ in range(100):
                page = self.request("tools/list", {"cursor": cursor} if cursor else {})
                out += [t for t in page.get("tools") or [] if isinstance(t, dict)]
                cursor = page.get("nextCursor")
                if not cursor:
                    break
            self._tools = out
        return self._tools

    def call(self, tool: str, arguments: dict) -> dict:
        return self.request("tools/call", {"name": tool, "arguments": arguments})

    def answer_server(self, msg: dict) -> Optional[dict]:
        """A request the server sends us (`ping`, or something this client does not offer, like sampling)."""
        if "id" not in msg or "method" not in msg:
            return None                                         # a notification: nothing to say
        if msg["method"] == "ping":
            return {"jsonrpc": "2.0", "id": msg["id"], "result": {}}
        return {"jsonrpc": "2.0", "id": msg["id"],
                "error": {"code": -32601, "message": f"ganymede-flow does not offer `{msg['method']}`"}}

    def close(self) -> None:
        pass

    def kill(self) -> None:
        self.close()


class StdioClient(McpClient):
    def __init__(self, cfg, timeout: float, max_bytes: int, startup_timeout: float = 30.0):
        super().__init__(cfg, timeout, max_bytes)
        self.startup_timeout = max(startup_timeout, self.timeout)
        self.proc: Optional[subprocess.Popen] = None
        self.q: "queue.Queue" = queue.Queue()
        self.err: deque = deque(maxlen=40)

    def tail(self) -> str:
        return " | ".join(list(self.err)[-6:]) or "(no output)"

    def start(self) -> None:
        from .host import worker_env
        cmd = list(self.cfg.command)
        exe = shutil.which(cmd[0], path=os.environ.get("PATH")) or cmd[0]    # npx.cmd on Windows, too
        env = worker_env(self.cfg.env)
        env.pop("PYTHONIOENCODING", None)
        try:
            self.proc = subprocess.Popen([exe, *cmd[1:]], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                         stderr=subprocess.PIPE, env=env,
                                         cwd=str(self.cfg.cwd) if self.cfg.cwd else None)
        except OSError as e:
            raise HostError("startup", f"could not start MCP server `{self.cfg.name}` ({cmd[0]}): {e}") from None
        threading.Thread(target=self._pump_out, daemon=True).start()
        threading.Thread(target=self._pump_err, daemon=True).start()
        timeout, self.timeout = self.timeout, self.startup_timeout          # `npx -y` may download first
        try:
            super().start()
        except HostError:
            self.kill()
            raise
        finally:
            self.timeout = timeout

    def _pump_out(self) -> None:
        try:
            for line in self.proc.stdout:
                self.q.put(line)
        finally:
            self.q.put(None)

    def _pump_err(self) -> None:
        for line in self.proc.stderr:
            self.err.append(line.decode("utf-8", "replace").rstrip())

    def _write(self, msg: dict) -> None:
        try:
            self.proc.stdin.write((json.dumps(msg, ensure_ascii=False) + "\n").encode("utf-8"))
            self.proc.stdin.flush()
        except (BrokenPipeError, OSError, ValueError):
            raise HostError("crash", f"MCP server `{self.cfg.name}` is not running; last output: "
                                     f"{self.tail()}") from None

    def _send(self, msg: dict, timeout: float) -> Optional[dict]:
        if self.proc is None or self.proc.poll() is not None:
            raise HostError("crash", f"MCP server `{self.cfg.name}` is not running; last output: {self.tail()}")
        self._write(msg)
        if "id" not in msg:
            return None
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self.kill()
                raise HostError("timeout", f"MCP server `{self.cfg.name}` did not answer `{msg['method']}` within "
                                           f"{timeout:g}s and was stopped (set timeout_seconds under "
                                           f"[mcp.{self.cfg.name}] if that is expected)")
            try:
                line = self.q.get(timeout=remaining)
            except queue.Empty:
                continue
            if line is None:
                code = self.proc.poll()
                raise HostError("crash", f"MCP server `{self.cfg.name}` exited"
                                         f"{'' if code is None else f' (exit code {code})'}; last output: "
                                         f"{self.tail()}")
            if len(line) > self.max_bytes:
                raise HostError("tool", f"MCP server `{self.cfg.name}` sent {len(line):,} bytes, more than the "
                                        f"limit of {self.max_bytes:,}")
            try:
                reply = json.loads(line)
            except ValueError:
                self.err.append(f"[not JSON-RPC] {line[:200].decode('utf-8', 'replace').strip()}")
                continue
            if not isinstance(reply, dict):
                continue
            if "method" in reply:                               # the server asks or tells us something
                answer = self.answer_server(reply)
                if answer is not None:
                    self._write(answer)
                continue
            if reply.get("id") == msg["id"]:
                return reply

    def close(self) -> None:
        if self.proc is None:
            return
        try:
            self.proc.stdin.close()                             # the spec's way to ask a stdio server to stop
            self.proc.wait(timeout=2)
        except (OSError, subprocess.TimeoutExpired, ValueError):
            pass
        self.kill()

    def kill(self) -> None:
        if self.proc is not None:
            if self.proc.poll() is None:
                self.proc.kill()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
            for stream in (self.proc.stdin, self.proc.stdout, self.proc.stderr):
                try:
                    stream.close()
                except (OSError, ValueError):
                    pass


class HttpClient(McpClient):
    def __init__(self, cfg, timeout: float, max_bytes: int):
        super().__init__(cfg, timeout, max_bytes)
        self.session: Optional[str] = None
        self.protocol: Optional[str] = None

    def start(self) -> None:
        self.headers = {k: _env_value(v, self.cfg.name) for k, v in self.cfg.headers.items()}
        super().start()

    def _post(self, body: bytes, timeout: float, method: str = "POST"):
        headers = {**self.headers, "Content-Type": "application/json",
                   "Accept": "application/json, text/event-stream"}
        if self.session:
            headers["Mcp-Session-Id"] = self.session
        if self.protocol:
            headers["MCP-Protocol-Version"] = self.protocol
        req = urllib.request.Request(self.cfg.url, data=body if method == "POST" else None, headers=headers,
                                     method=method)
        return urllib.request.urlopen(req, timeout=timeout)     # noqa: S310  (an http(s) URL from ganymede.toml)

    def _send(self, msg: dict, timeout: float) -> Optional[dict]:
        name = self.cfg.name
        try:
            resp = self._post(json.dumps(msg, ensure_ascii=False).encode("utf-8"), timeout)
        except urllib.error.HTTPError as e:
            detail = e.read(500).decode("utf-8", "replace").strip()
            kind = "startup" if e.code in (401, 403) else "tool"
            raise HostError(kind, f"MCP server `{name}` answered HTTP {e.code}"
                                  f"{': ' + detail if detail else ''}") from None
        except (urllib.error.URLError, OSError) as e:
            reason = getattr(e, "reason", e)
            kind = "timeout" if "timed out" in str(reason) else "crash"
            raise HostError(kind, f"could not reach MCP server `{name}` at {self.cfg.url}: {reason}") from None
        with resp:
            sid = resp.headers.get("Mcp-Session-Id")
            if sid:
                self.session = sid
            if "id" not in msg:
                return None
            ctype = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if ctype == "text/event-stream":
                return self._from_stream(resp, msg["id"])
            raw = resp.read(self.max_bytes + 1)
        if len(raw) > self.max_bytes:
            raise HostError("tool", f"MCP server `{name}` sent more than {self.max_bytes:,} bytes")
        try:
            reply = json.loads(raw.decode("utf-8"))
        except ValueError:
            raise HostError("protocol", f"MCP server `{name}` did not answer with JSON") from None
        if isinstance(reply, list):                             # a batch: find our answer
            reply = next((r for r in reply if isinstance(r, dict) and r.get("id") == msg["id"]), None)
        if msg.get("method") == "initialize" and isinstance(reply, dict):
            self.protocol = (reply.get("result") or {}).get("protocolVersion") or PROTOCOL_VERSION
        return reply

    def _from_stream(self, resp, mid) -> Optional[dict]:
        """Server-sent events: each `data:` holds a JSON-RPC message; ours ends the stream for us."""
        data, total = [], 0
        for raw in resp:
            total += len(raw)
            if total > self.max_bytes:
                raise HostError("tool", f"MCP server `{self.cfg.name}` sent more than {self.max_bytes:,} bytes")
            line = raw.decode("utf-8", "replace").rstrip("\r\n")
            if line.startswith("data:"):
                data.append(line[5:].lstrip())
                continue
            if line or not data:
                continue
            try:
                msg = json.loads("\n".join(data))
            except ValueError:
                msg = None
            data = []
            if isinstance(msg, dict) and msg.get("id") == mid and "method" not in msg:
                return msg
            if isinstance(msg, dict) and "method" in msg and "id" in msg:
                answer = self.answer_server(msg)                # e.g. a ping, answered with a POST of its own
                if answer is not None:
                    try:
                        self._post(json.dumps(answer).encode("utf-8"), self.timeout).close()
                    except (urllib.error.URLError, OSError):
                        pass
        return None

    def close(self) -> None:
        if self.session:
            try:
                self._post(b"", 5, method="DELETE").close()    # end the session; a server may refuse (405)
            except (urllib.error.URLError, OSError):
                pass
            self.session = None


# ---------------------------------------------------------------- results and schemas
def tool_result(result: dict, server: str, tool: str, ret_text: bool) -> Any:
    """A `tools/call` result as the plain value the declared return type is validated against."""
    texts = [b.get("text", "") for b in result.get("content") or []
             if isinstance(b, dict) and b.get("type") == "text"]
    if result.get("isError"):
        message = "\n".join(texts).strip() or "the tool reported an error"
        raise HostError("tool", f"{server}:{tool}: {message}", "McpToolError")
    structured = result.get("structuredContent")
    if ret_text:
        if texts:
            return "\n".join(texts)
        return json.dumps(structured, ensure_ascii=False) if structured is not None else ""
    if structured is not None:
        return structured
    text = "\n".join(texts).strip()
    try:
        return json.loads(text)
    except ValueError:
        raise HostError("tool", f"{server}:{tool} returned text that is not JSON, but its declared return type "
                                f"is not Text: {text[:200]!r}", "McpResultError") from None


_JSON_TYPES = {"string", "integer", "number", "boolean", "array", "object", "null"}


def _types_of(schema: Any) -> set:
    """The JSON types a schema allows (empty if it does not say)."""
    if not isinstance(schema, dict):
        return set()
    t = schema.get("type")
    if isinstance(t, str):
        out = {t}
    elif isinstance(t, list):
        out = {x for x in t if isinstance(x, str)}
    else:
        out = set()
        for key in ("anyOf", "oneOf"):
            for s in schema.get(key) or []:
                more = _types_of(s)
                if not more:
                    return set()                                # an alternative that allows anything
                out |= more
    return out & _JSON_TYPES


def compare_schema(decl, listed: dict, tenv) -> list:
    """Where a `= mcp` declaration disagrees with the tool the server lists: parameters it does not take, ones it
    requires that are not declared, and parameter types it would refuse."""
    problems = []
    schema = listed.get("inputSchema") or {}
    props = schema.get("properties") or {}
    required = set(schema.get("required") or [])
    declared = {p.name: p for p in decl.params}
    for name in sorted(required - set(declared)):
        problems.append(f"the server requires a parameter `{name}`, which is not declared")
    for name, p in declared.items():
        if props and name not in props:
            problems.append(f"the server's tool has no parameter `{name}` "
                            f"(it takes: {', '.join(sorted(props)) or 'none'})")
            continue
        ours = _types_of(tenv.schema(p.type))
        if "null" in ours and name in required:
            problems.append(f"parameter `{name}` may be `none`, which is not sent, but the server requires it")
        ours.discard("null")                                    # `x: T?` is sent only when it has a value
        theirs = _types_of(props.get(name))
        allowed = theirs | ({"integer"} if "number" in theirs else set())   # an Int is a JSON number too
        if theirs and ours and not ours <= allowed:
            problems.append(f"parameter `{name}` is declared as JSON {'/'.join(sorted(ours))}, but the server "
                            f"takes {'/'.join(sorted(theirs))}")
    return problems


class McpHub:
    """The MCP servers of one run: each started at its first call, all stopped by close()."""

    def __init__(self, servers: dict, timeout: float = 60.0, max_bytes: int = 1_000_000):
        self.servers, self.timeout, self.max_bytes = servers, timeout, max_bytes
        self.clients: dict = {}
        self._lock = threading.Lock()

    def client(self, name: str) -> McpClient:
        with self._lock:
            c = self.clients.get(name)
            if c is not None:
                return c
            cfg = self.servers.get(name)
            if cfg is None:
                known = ", ".join(sorted(self.servers)) or "none"
                raise HostError("startup", f"MCP server `{name}` is not declared in ganymede.toml "
                                           f"(declared: {known})")
            c = (StdioClient if cfg.command else HttpClient)(cfg, self.timeout, self.max_bytes)
            c.start()
            self.clients[name] = c
            return c

    @staticmethod
    def target(tool) -> tuple:
        server, _, name = tool.host_target.partition(":")
        return server, name

    def call(self, tool, args: dict, ret_text: bool = False) -> Any:
        server, name = self.target(tool)
        arguments = {k: v for k, v in args.items() if v is not None}     # an optional left empty is not sent
        try:
            result = self.client(server).call(name, arguments)
        except HostError as e:
            if e.kind == "crash":                               # start it again at the next call
                self.drop(server)
            raise
        return tool_result(result, server, name, ret_text)

    def probe(self, tool, tenv=None) -> Optional[str]:
        """None if the server starts, lists the tool, and agrees with its declaration; else what is wrong."""
        server, name = self.target(tool)
        try:
            listed = {t.get("name"): t for t in self.client(server).tools()}
        except HostError as e:
            return str(e)
        if name not in listed:
            return (f"MCP server `{server}` has no tool `{name}` (it lists: "
                    f"{', '.join(sorted(n for n in listed if n)) or 'none'})")
        if tenv is not None:
            problems = compare_schema(tool, listed[name], tenv)
            if problems:
                return f"`{server}:{name}`: " + "; ".join(problems)
        return None

    def drop(self, name: str) -> None:
        with self._lock:
            c = self.clients.pop(name, None)
        if c is not None:
            c.kill()

    def close(self) -> None:
        with self._lock:
            clients, self.clients = list(self.clients.values()), {}
        for c in clients:
            c.close()

    def kill(self) -> None:
        with self._lock:
            clients = list(self.clients.values())
        for c in clients:
            c.kill()
