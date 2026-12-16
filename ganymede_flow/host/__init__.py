"""Host bridges: how a flow's `tool` declarations actually run.

    SubprocessBridge   (the default for the CLI) tools run in long-lived worker processes speaking the
                       JSON-lines protocol in worker_py.py / worker_node.mjs. A tool crash, hang or overreach
                       cannot take the runtime down; workers get a clean environment (your API key is not in
                       it) and an enforced capability policy:
                         Python  one worker; an audit hook checks every call against that call's policy
                         Node    Node's permission model is fixed per process, so each distinct policy gets
                                 its own worker started with exactly those grants (see node_sandbox_flags)
    InProcessBridge    imports and calls the function directly: no isolation, no policy. For tests and for
                       debugging a tool with a debugger (`[host] mode = "inprocess"`).

Both return plain JSON values and raise HostError on failure, so the rest of the runtime does not care which
one is in use.
"""
from __future__ import annotations

import importlib
import itertools
from collections import OrderedDict
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from ..errors import HostError

PROTOCOL = 1
WORKER_PY = Path(__file__).with_name("worker_py.py")
WORKER_NODE = Path(__file__).with_name("worker_node.mjs")

# What a worker inherits from the parent's environment. Nothing else (notably no API keys) unless the project
# lists it under [host] env.
_BASE_ENV = ("PATH", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP", "TMPDIR",
             "HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "LANG", "LC_ALL", "LC_CTYPE", "TZ")


@dataclass
class HostSettings:
    mode: str = "inprocess"                 # "subprocess" | "inprocess"
    python: Optional[str] = None            # interpreter for Python tools (default: the one running flow)
    node: Optional[str] = None              # Node executable for TypeScript tools (default: `node` on PATH)
    timeout: float = 60.0                   # seconds one tool call may take before its worker is killed
    env: tuple = ()                         # extra environment variables to pass through to workers
    cwd: Optional[Path] = None              # the tools' working directory (the project folder)
    startup_timeout: float = 20.0
    max_result_bytes: int = 1_000_000
    mcp: dict = field(default_factory=dict)   # ganymede.toml [mcp.NAME] -> McpServerConfig


# Set only while the test suite measures coverage (coverage.py's `patch = ["subprocess"]`): passed through so a
# worker's code is measured too. Neither holds a secret, and outside coverage neither is set.
_COVERAGE_ENV = ("COVERAGE_PROCESS_CONFIG", "COVERAGE_PROCESS_START")


def worker_env(allow=()) -> dict:
    env = {k: os.environ[k] for k in (*_BASE_ENV, *_COVERAGE_ENV, *allow) if k in os.environ}
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def node_flags(version: tuple) -> list:
    """Flags a given Node needs to load .ts files. Type stripping is on by default from 22.18 and 23.6."""
    flags = ["--no-warnings"]
    needs_flag = (22, 6) <= version < (22, 18) or (23, 0) <= version < (23, 6)
    return (["--experimental-strip-types"] if needs_flag else []) + flags


# ---------------------------------------------------------------- the Node sandbox
NODE_CODE_SUFFIXES = (".ts", ".mts", ".cts", ".js", ".mjs", ".cjs")
_SKIP_DIRS = {".git", ".ganymede", "__pycache__", ".venv", "venv", ".hg", ".svn"}
MAX_NODE_CODE_GRANTS = 400              # each grant is a command-line flag; Windows caps a command line at 32k chars
MAX_POLICY_WORKERS = 4                  # Node workers kept alive per bridge, one per distinct policy


def node_permission_flag(version: tuple) -> Optional[str]:
    """`--permission` from Node 22.13 / 23.5, `--experimental-permission` before that (from 20.0)."""
    if version >= (23, 5) or (22, 13) <= version < (23, 0):
        return "--permission"
    if version >= (20, 0):
        return "--experimental-permission"
    return None


_NET_SUPPORT: dict = {}


def node_supports_net_permission(node: str) -> bool:
    """Newer Node versions can gate the network with --allow-net; Node 22 cannot (the network stays open)."""
    if node not in _NET_SUPPORT:
        try:
            out = subprocess.run([node, "--help"], capture_output=True, text=True, timeout=15).stdout
        except (OSError, subprocess.SubprocessError):
            out = ""
        _NET_SUPPORT[node] = "--allow-net" in out
    return _NET_SUPPORT[node]


def node_code_grants(bases) -> list:
    """Paths a Node tool worker may read so that tool code can be imported: every JS/TS source file and
    package.json under the host folders (one grant each, so data files beside the code stay unreadable), plus
    whole node_modules folders (dependencies are code). Mirrors the Python sandbox's "code, never data" rule."""
    files, folders, seen = [], [], set()
    for base in bases:
        base = Path(base)
        if not base.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(base):
            if "node_modules" in dirnames:
                folders.append(str(Path(dirpath, "node_modules").resolve()))
            dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS and d != "node_modules"]
            for name in filenames:
                if name.endswith(NODE_CODE_SUFFIXES) or name == "package.json":
                    path = str(Path(dirpath, name).resolve())
                    if path not in seen:
                        seen.add(path)
                        files.append(path)
    grants = sorted(set(folders)) + sorted(files)
    if len(grants) > MAX_NODE_CODE_GRANTS:
        raise HostError("startup", f"found {len(grants)} JavaScript/TypeScript files under the tool folders; the "
                                   f"sandbox grants each one separately and allows at most {MAX_NODE_CODE_GRANTS}. "
                                   f"Put your TypeScript tools in their own folder and list only it under "
                                   f"[host] paths in ganymede.toml.")
    return grants


def _node_scope_paths(scope: str, cwd: Path) -> list:
    """A capability scope as paths Node can grant: `out/**` and `out/*` become the folder, `out/a.txt` the file.
    Node has no other patterns, so anything else is refused rather than widened."""
    s = scope.replace("\\", "/")
    for suffix in ("/**", "/*"):
        if s.endswith(suffix):
            s = s[: -len(suffix)]
            break
    if not s or any(ch in s for ch in "*?["):
        raise HostError("policy", f"the scope {scope!r} cannot be enforced for TypeScript tools: Node can only grant "
                                  f"a folder (like \"out/**\") or a single file (like \"out/report.txt\")")
    base = Path(s) if Path(s).is_absolute() else Path(cwd) / s
    plain = os.path.abspath(base)
    real = str(Path(plain).resolve())
    return [plain] if real == plain else [plain, real]


def node_sandbox_flags(policy: dict, *, version: tuple, cwd: Path, code: list, worker_file: Path,
                       net_supported: bool) -> list:
    """The Node command-line flags that enforce one call policy (see ganymede_flow/sandbox.py for its shape).

    Node cannot tell deleting from writing, so fs.delete scopes are granted as write access and a tool holding
    fs.write may also delete inside its write scope. --allow-net (absent on Node 22) can only switch the whole
    network on or off; which hosts a call may reach is checked by worker_node.mjs, which gets the `net` grant
    in its init message."""
    flag = node_permission_flag(version)
    if flag is None:
        raise HostError("startup", f"Node {'.'.join(map(str, version))} has no permission model, so TypeScript "
                                   f"tools cannot be sandboxed; use Node 22.6 or newer")
    reads = [str(Path(worker_file).resolve()), *code]
    writes: list = []

    def grant(spec, out):
        if spec == "all":
            out.append("*")
        elif spec:
            for scope in spec:
                out.extend(_node_scope_paths(scope, cwd))

    grant(policy.get("fs.read"), reads)
    grant(policy.get("fs.write"), writes)
    grant(policy.get("fs.delete"), writes)
    flags = [flag]
    flags += [f"--allow-fs-read={r}" for r in dict.fromkeys(reads)]       # one flag per path: Node ignores commas
    flags += [f"--allow-fs-write={w}" for w in dict.fromkeys(writes)]
    if policy.get("shell") is not None:
        flags.append("--allow-child-process")
    if policy.get("net") is not None and net_supported:
        flags.append("--allow-net")
    return flags


def _node_version(node: str) -> tuple:
    try:
        out = subprocess.run([node, "--version"], capture_output=True, text=True, timeout=15).stdout.strip()
    except (OSError, subprocess.SubprocessError) as e:
        raise HostError("startup", f"could not start Node.js ({node}): {e}. Install Node 22.6 or newer, or set "
                                   f"[host] node = \"path\" in ganymede.toml.") from None
    m = re.match(r"v(\d+)\.(\d+)\.(\d+)", out)
    if not m:
        raise HostError("startup", f"could not read the Node version from {out!r}")
    return tuple(int(x) for x in m.groups())


# ---------------------------------------------------------------- in-process (tests, debugging)
class InProcessBridge:
    sandboxed = False

    def __init__(self, paths=()):
        for d in paths:
            if str(d) not in sys.path:
                sys.path.insert(0, str(d))

    def _load(self, tool):
        if tool.host_lang != "python":
            raise HostError("startup", f"`{tool.host_lang}` tools need subprocess mode (set [host] mode = "
                                       f"\"subprocess\" in ganymede.toml)")
        module, _, attr = tool.host_target.partition(":")
        try:
            return getattr(importlib.import_module(module), attr)
        except (ImportError, AttributeError) as e:
            raise HostError("tool", f"cannot load host tool {tool.host_target!r}: {e}", type(e).__name__) from None

    def call(self, tool, args: dict, policy: Optional[dict] = None) -> Any:
        return self._load(tool)(**args)

    def probe(self, tool) -> Optional[str]:
        try:
            self._load(tool)
        except HostError as e:
            return str(e)
        return None

    def close(self) -> None:
        pass


# ---------------------------------------------------------------- subprocess workers
class _Worker:
    def __init__(self, lang: str, settings: HostSettings, paths: list, policy: Optional[dict] = None):
        self.lang, self.s, self.paths, self.policy = lang, settings, paths, policy
        self.proc: Optional[subprocess.Popen] = None
        self.q: "queue.Queue" = queue.Queue()
        self.err: deque = deque(maxlen=40)           # the worker's last lines of stderr, for crash reports
        self.lock = threading.Lock()                 # one request at a time per worker
        self.dead = False                            # set once the process is known to be gone
        self._ids = itertools.count(1)
        self.info: dict = {}

    def command(self) -> list:
        if self.lang == "python":
            return [self.s.python or sys.executable, "-u", "-X", "utf8", "-B", str(WORKER_PY)]
        if self.lang in ("ts", "js"):
            node = self.s.node or shutil.which("node")
            if not node:
                raise HostError("startup", "Node.js was not found, and this project has a `ts` tool. Install Node "
                                           "22.6 or newer, or set [host] node = \"path\" in ganymede.toml.")
            version = _node_version(node)
            sandbox = []
            if self.policy is not None:
                cwd = Path(self.s.cwd or os.getcwd())
                sandbox = node_sandbox_flags(self.policy, version=version, cwd=cwd,
                                             code=node_code_grants([cwd, *self.paths]), worker_file=WORKER_NODE,
                                             net_supported=node_supports_net_permission(node))
            return [node, *node_flags(version), *sandbox, str(WORKER_NODE)]
        raise HostError("startup", f"unknown host language `{self.lang}` (expected python or ts)")

    def start(self) -> None:
        cmd = self.command()
        try:
            self.proc = subprocess.Popen(
                cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                encoding="utf-8", errors="replace", bufsize=1, env=worker_env(self.s.env),
                cwd=str(self.s.cwd) if self.s.cwd else None)
        except OSError as e:
            raise HostError("startup", f"could not start the {self.lang} worker ({cmd[0]}): {e}") from None
        threading.Thread(target=self._pump_out, daemon=True).start()
        threading.Thread(target=self._pump_err, daemon=True).start()
        hello = self._read(time.monotonic() + self.s.startup_timeout, expect_id=None)
        if hello.get("v") != PROTOCOL:
            self.kill()
            raise HostError("protocol", f"the {self.lang} worker speaks protocol v{hello.get('v')}, but this "
                                        f"runtime speaks v{PROTOCOL}: the worker and runtime are out of sync")
        self.info = hello
        init = {"op": "init", "paths": self.paths, "cwd": str(self.s.cwd) if self.s.cwd else None}
        if self.policy is not None:
            # Node's --allow-net and --allow-child-process are all or nothing (and Node 22 lacks the first): the
            # worker checks hosts and programs itself
            init["net"] = self.policy.get("net")
            init["shell"] = self.policy.get("shell")
        reply = self.request(init, self.s.startup_timeout)
        if not reply.get("ok"):
            self.kill()
            raise HostError("startup", f"the {self.lang} worker failed to initialise: {reply.get('error')}")

    def _pump_out(self) -> None:
        try:
            for line in self.proc.stdout:
                self.q.put(line)
        finally:
            self.q.put(None)

    def _pump_err(self) -> None:
        for line in self.proc.stderr:
            self.err.append(line.rstrip())

    def alive(self) -> bool:
        return not self.dead and self.proc is not None and self.proc.poll() is None

    def tail(self) -> str:
        return " | ".join(list(self.err)[-6:]) or "(no output)"

    def _read(self, deadline: float, expect_id: Optional[int]) -> dict:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self.kill()
                raise HostError("timeout", f"the {self.lang} worker did not answer in time and was stopped")
            try:
                line = self.q.get(timeout=remaining)
            except queue.Empty:
                continue
            if line is None:
                # End of output means the process is gone (or going). Reap it now so we know its exit code and
                # so the bridge never hands this worker another request.
                self.dead = True
                try:
                    code = self.proc.wait(timeout=3) if self.proc else None
                except subprocess.TimeoutExpired:
                    self.proc.kill()
                    code = self.proc.wait(timeout=3)
                raise HostError("crash", f"the {self.lang} tool process exited unexpectedly"
                                         f"{'' if code is None else f' (exit code {code})'}; "
                                         f"last output: {self.tail()}")
            if len(line) > self.s.max_result_bytes:
                raise HostError("tool", f"tool result is too large ({len(line):,} bytes; the limit is "
                                        f"{self.s.max_result_bytes:,})")
            try:
                msg = json.loads(line)
            except ValueError:
                self.err.append(f"[non-protocol output] {line.strip()[:200]}")
                continue
            if expect_id is None or msg.get("id") == expect_id:
                return msg

    def request(self, msg: dict, timeout: float) -> dict:
        with self.lock:
            if self.dead:
                raise HostError("crash", f"the {self.lang} tool process is not running; last output: {self.tail()}")
            mid = next(self._ids)
            msg = {**msg, "id": mid, "v": PROTOCOL}
            try:
                self.proc.stdin.write(json.dumps(msg, ensure_ascii=False) + "\n")
                self.proc.stdin.flush()
            except (BrokenPipeError, OSError):
                raise HostError("crash", f"the {self.lang} tool process is not running; "
                                         f"last output: {self.tail()}") from None
            try:
                return self._read(time.monotonic() + timeout, expect_id=mid)
            except HostError as e:
                if e.kind == "timeout":
                    e = HostError("timeout", f"the {self.lang} tool did not finish within {timeout:g}s and was "
                                             f"stopped (raise [host] timeout_seconds in ganymede.toml if that is "
                                             f"expected)")
                raise e

    def call(self, target: str, args: dict, policy: Optional[dict]) -> Any:
        reply = self.request({"op": "call", "target": target, "args": args, "policy": policy}, self.s.timeout)
        if reply.get("retire"):
            self.kill()                     # the tool left threads running; the worker exits, never to be reused
        if reply.get("ok"):
            return reply.get("result")
        err = reply.get("error") or {}
        raise HostError("tool", f"{err.get('type', 'Error')}: {err.get('message', '')}",
                        err.get("type", "Error"), err.get("trace"))

    def probe(self, target: str) -> Optional[str]:
        reply = self.request({"op": "probe", "target": target}, self.s.timeout)
        if reply.get("ok"):
            return None
        err = reply.get("error") or {}
        return f"{err.get('type', 'Error')}: {err.get('message', '')}"

    def kill(self) -> None:
        self.dead = True
        if self.proc is not None and self.proc.poll() is None:
            self.proc.kill()
        self._reap()

    def _reap(self) -> None:
        if self.proc is not None:
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
            for stream in (self.proc.stdin, self.proc.stdout, self.proc.stderr):
                try:
                    stream.close()
                except (OSError, ValueError):
                    pass

    def close(self) -> None:
        if self.alive():
            try:
                self.proc.stdin.write(json.dumps({"op": "shutdown", "v": PROTOCOL}) + "\n")
                self.proc.stdin.flush()
                self.proc.wait(timeout=2)
            except (OSError, subprocess.TimeoutExpired):
                self.proc.kill()
        self._reap()


class SubprocessBridge:
    sandboxed = True

    def __init__(self, settings: HostSettings, paths=()):
        self.s = settings
        self.paths = [str(p) for p in paths]
        self._workers: OrderedDict = OrderedDict()
        self._lock = threading.Lock()

    def _worker(self, lang: str, policy: Optional[dict] = None) -> _Worker:
        """Python: one worker (it enforces each call's policy itself). Node: one worker per distinct policy,
        because Node fixes its permissions when the process starts; the least recently used is retired."""
        lang = "ts" if lang == "js" else lang
        key = lang if lang == "python" or policy is None else (lang, json.dumps(policy, sort_keys=True))
        stale = None
        with self._lock:
            w = self._workers.get(key)
            if w is None or not w.alive():          # first use, or the previous worker crashed or was killed
                w = _Worker(lang, self.s, self.paths, None if lang == "python" else policy)
                w.start()
                self._workers[key] = w
            self._workers.move_to_end(key)
            policy_keys = [k for k in self._workers if isinstance(k, tuple)]
            if len(policy_keys) > MAX_POLICY_WORKERS:
                stale = self._workers.pop(policy_keys[0])
        if stale is not None:
            stale.close()
        return w

    def call(self, tool, args: dict, policy: Optional[dict] = None) -> Any:
        if tool.host_lang in ("ts", "js"):
            # enforced by the worker's own process permissions; the message carries no policy
            return self._worker(tool.host_lang, policy).call(tool.host_target, args, None)
        return self._worker(tool.host_lang).call(tool.host_target, args, policy)

    def probe(self, tool) -> Optional[str]:
        """None if the tool can be loaded in its worker, else why not (starting the worker is part of the test)."""
        try:
            return self._worker(tool.host_lang).probe(tool.host_target)
        except HostError as e:
            return str(e)

    def handshake(self, lang: str, policy: Optional[dict] = None) -> dict:
        """Start (or reuse) the worker for `lang` and return what it reported about itself."""
        return self._worker(lang, policy).info

    def worker_count(self) -> int:
        with self._lock:
            return sum(1 for w in self._workers.values() if w.alive())

    def close(self) -> None:
        with self._lock:
            workers, self._workers = list(self._workers.values()), OrderedDict()
        for w in workers:
            w.close()

    def kill(self) -> None:
        """Kill every worker now, mid-call too (a cancelled run): a call in progress fails as a crash."""
        with self._lock:
            workers = list(self._workers.values())
        for w in workers:
            w.kill()


def settings_for(manifest, fallback_cwd) -> HostSettings:
    """How a project's tools run: in sandboxed worker processes unless ganymede.toml says otherwise, working in the
    project folder (the manifest's, else `fallback_cwd`). Shared by the CLI, `gmd serve` and the Python API."""
    root = manifest.root if manifest else Path(fallback_cwd)

    def exe(v):                      # "python3" stays a command; ".venv/bin/python" is relative to ganymede.toml
        return str(root / v) if v and ("/" in v or "\\" in v) and not Path(v).is_absolute() else v

    return HostSettings(
        mode=(manifest.host_mode if manifest and manifest.host_mode else "subprocess"),
        python=exe(manifest.host_python) if manifest else None, node=exe(manifest.host_node) if manifest else None,
        timeout=(manifest.host_timeout if manifest and manifest.host_timeout else 60.0),
        env=tuple(manifest.host_env) if manifest else (), cwd=root, mcp=dict(manifest.mcp) if manifest else {})


class McpBridge:
    """A bridge for Python and TypeScript tools, plus the run's MCP servers (see ganymede_flow/mcp.py) for
    `= mcp "server:tool"` tools. Closing it stops the servers, as it stops the workers."""

    def __init__(self, inner, hub):
        self.inner, self.hub = inner, hub
        self.sandboxed = inner.sandboxed

    def call(self, tool, args: dict, policy: Optional[dict] = None) -> Any:
        if tool.host_lang == "mcp":
            return self.call_mcp(tool, args, False)
        return self.inner.call(tool, args, policy)

    def call_mcp(self, tool, args: dict, ret_text: bool) -> Any:
        return self.hub.call(tool, args, ret_text)

    def probe(self, tool, tenv=None) -> Optional[str]:
        if tool.host_lang == "mcp":
            return self.hub.probe(tool, tenv)
        return self.inner.probe(tool)

    def __getattr__(self, name):                 # handshake, worker_count, ... of the inner bridge
        return getattr(self.inner, name)

    def close(self) -> None:
        try:
            self.hub.close()
        finally:
            self.inner.close()

    def kill(self) -> None:
        self.hub.kill()
        kill = getattr(self.inner, "kill", None)
        if kill is not None:
            kill()


def make_bridge(settings: Optional[HostSettings], paths=()):
    from ..mcp import McpHub
    if settings is None or settings.mode == "inprocess":
        inner = InProcessBridge(paths)
    else:
        inner = SubprocessBridge(settings, paths)
    s = settings or HostSettings()
    return McpBridge(inner, McpHub(s.mcp, s.timeout, s.max_result_bytes))
