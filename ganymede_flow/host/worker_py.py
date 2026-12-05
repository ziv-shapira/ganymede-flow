"""ganymede-flow host worker for Python tools (protocol v1).

Runs as a separate process. The runtime sends one JSON object per line on stdin and reads one per line on
stdout; the worker's own stdout is the protocol channel, so everything a tool prints is redirected to stderr.

  worker -> runtime   {"v":1,"op":"hello","lang":"python",...}                         (once, at start)
  runtime -> worker   {"v":1,"id":N,"op":"init","paths":[...],"cwd":"..."}             -> {"id":N,"ok":true}
                      {"v":1,"id":N,"op":"probe","target":"module:function"}           -> {"id":N,"ok":true}
                      {"v":1,"id":N,"op":"call","target":"module:function","args":{...},"policy":{...}}
                                                                                       -> {"id":N,"ok":true,"result":...}
                                                                                       or {"id":N,"ok":false,"error":{...}}
                      {"v":1,"op":"shutdown"}

This file imports nothing from ganymede_flow, so it runs under any interpreter (a project venv, say).

SANDBOX. Each call carries a policy (see ganymede_flow/sandbox.py). While the tool function runs, a Python audit
hook checks file, network and subprocess operations against it and raises PermissionError for anything the
call was not granted. That is real enforcement of declared capabilities, and it catches tools that overreach
or mistakes in them. It is not a security boundary against deliberately malicious code (audit hooks can be
sidestepped by native extensions); run untrusted code in a container or VM.
"""
import asyncio
import fnmatch
import importlib
import inspect
import json
import os
import socket
import sys
import threading
import traceback

PROTOCOL = 1
_WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_TRUNC

_CODE_SUFFIXES = (".py", ".pyc", ".pyi", ".pyd", ".so", ".dll", ".pth", ".typed")
_state = {"policy": None, "cwd": os.getcwd(), "always_read": [], "code_roots": [],
          "resolved": set()}                 # addresses the call's allowed name lookups returned (see _remember)
_guard = threading.local()
_resolved_lock = threading.Lock()
_loaded = {}


# ---------------------------------------------------------------- path rules (pure)
def _norm(path):
    s = os.path.realpath(path).replace("\\", "/")
    return s.lower() if os.name == "nt" else s


def _resolve(path, cwd):
    p = os.fsdecode(os.fspath(path))
    if not os.path.isabs(p):
        p = os.path.join(cwd, p)
    return _norm(p)


def _fd_path(fd):
    """The folder an open directory descriptor names, or None when this system cannot say."""
    try:
        if sys.platform.startswith("linux"):
            return os.readlink(f"/proc/self/fd/{fd}")
        if sys.platform == "darwin":
            import fcntl
            return os.fsdecode(fcntl.fcntl(fd, fcntl.F_GETPATH, bytes(1024)).split(b"\0", 1)[0])
    except (OSError, ValueError, AttributeError):
        pass
    return None


def _scope_pattern(scope, cwd_norm):
    pat = scope.replace("\\", "/")
    if not os.path.isabs(scope):
        pat = cwd_norm.rstrip("/") + "/" + pat          # relative scopes live under the project folder
    return pat.lower() if os.name == "nt" else pat


def _within(spec, resolved, cwd_norm):
    if spec == "all":
        return True
    for scope in spec or ():
        pat = _scope_pattern(scope, cwd_norm)
        if fnmatch.fnmatchcase(resolved, pat):
            return True
        base = pat[:-3] if pat.endswith("/**") else pat[:-2] if pat.endswith("/*") else None
        if base is not None and resolved == base.rstrip("/"):      # the scope's own folder
            return True
    return False


def _describe(spec, kind):
    if spec is None:
        return f"no {kind} capability"
    return f"{kind} only within {list(spec)}"


def _is_code(resolved):
    return resolved.endswith(_CODE_SUFFIXES) or "/__pycache__/" in resolved


def _under(resolved, roots):
    return any(resolved == r or resolved.startswith(r.rstrip("/") + "/") for r in roots)


_NULL_DEVICES = {"/dev/null", "nul", os.devnull.lower()}


def _path_check(policy, kind, path, cwd, always_read, verb, code_roots=(), dir_fd=None, fd_path=_fd_path):
    """`dir_fd`: the directory descriptor a relative `path` is relative to (`os.remove(name, dir_fd=fd)`), which
    `fd_path` turns into the folder it names."""
    try:
        raw = os.fsdecode(os.fspath(path))
        if raw.lower() in _NULL_DEVICES:                # decided on the name, before resolving: on Windows "nul"
            return None                                 # is a device that resolves to an unrelated path
        base = cwd
        if (isinstance(dir_fd, int) and not isinstance(dir_fd, bool) and dir_fd >= 0    # events say -1 for none
                and not os.path.isabs(raw)):
            base = fd_path(dir_fd)
            if base is None:
                return (f"cannot {verb} {raw!r} relative to a directory descriptor: this system cannot tell which "
                        f"folder it is, so the call's scope cannot be checked")
        resolved = _resolve(path, base)
    except (TypeError, ValueError):
        return None
    if kind == "fs.read":
        if _under(resolved, always_read):
            return None                                 # the interpreter and its libraries (they read their own data)
        if _is_code(resolved) and _under(resolved, code_roots):
            return None                                 # the tool's own source, but not the data beside it
    spec = policy.get(kind)
    if spec is not None and _within(spec, resolved, _norm(cwd)):
        return None
    return f"cannot {verb} {os.fsdecode(os.fspath(path))!r}: this tool call holds {_describe(spec, kind)}"


def _is_write(mode, flags):
    if isinstance(flags, int):
        return bool(flags & _WRITE_FLAGS)
    return isinstance(mode, str) and any(c in mode for c in "wax+")


# Where an audit event carries a directory descriptor, by position (CPython's os module): a relative path in
# these events is relative to that folder, not to the working directory.
_DIR_FD_AT = {"os.remove": 1, "os.rmdir": 1, "os.mkdir": 2, "os.chmod": 2, "os.chown": 3, "os.utime": 3,
              "os.symlink": 2}


def check_event(policy, event, args, cwd, always_read=(), code_roots=(), resolved=(), open_dir_fd=None,
                fd_path=_fd_path):
    """None if the operation is allowed under `policy`, else a message saying what was refused and why.

    `always_read` are folders readable in full (the interpreter's libraries); under `code_roots` (the folders
    tool modules live in) only code files are readable, so a project's data is never exposed by accident.
    Both must already be normalized with `_norm` (the worker does this when it starts). `resolved` holds the
    addresses this call's allowed name lookups returned, which a scoped `net` grant may connect to.
    `open_dir_fd` is the directory descriptor of an `os.open(..., dir_fd=)` in progress, which the `open` audit
    event leaves out (the worker's wrapper around os.open records it); `fd_path` names the folder of one."""
    if policy is None:
        return None
    args = tuple(args)

    def at(i):
        return args[i] if len(args) > i else None

    def check(kind, path, verb, dir_fd=None, code=()):
        return _path_check(policy, kind, path, cwd, always_read, verb, code, dir_fd, fd_path)

    if event == "open":
        path = at(0)
        if path is None or isinstance(path, int):
            return None
        write = _is_write(at(1), at(2))
        return check("fs.write" if write else "fs.read", path, "write" if write else "read", open_dir_fd,
                     code_roots)
    if event in ("os.listdir", "os.scandir"):
        path = at(0)
        if isinstance(path, int):
            return None
        return check("fs.read", "." if path is None else path, "list", code=code_roots)
    fd = at(_DIR_FD_AT[event]) if event in _DIR_FD_AT else None
    if event in ("os.remove", "os.rmdir"):
        return check("fs.delete", args[0], "delete", fd) if args else None
    if event in ("os.mkdir", "os.chmod", "os.chown", "os.utime", "os.truncate"):
        if not args or isinstance(args[0], int):
            return None
        return check("fs.write", args[0], "modify", fd)
    if event == "os.rename" and len(args) >= 2:       # (src, dst, src_dir_fd, dst_dir_fd)
        return (check("fs.delete", args[0], "move away from", at(2))
                or check("fs.write", args[1], "move to", at(3)))
    if event == "os.symlink" and len(args) >= 2:      # (src, dst, dir_fd)
        return check("fs.write", args[1], "create", fd)
    if event == "os.link" and len(args) >= 2:         # (src, dst, src_dir_fd, dst_dir_fd)
        return check("fs.write", args[1], "create", at(3))
    if event == "os.chdir":
        # Relative paths are checked against the project folder, so moving away from it would let a scoped
        # grant reach files outside its scope; the folder would also stay changed for later calls.
        return "cannot change the working directory: tool calls run in the project folder"
    if event.startswith("socket."):
        return _net_check(policy, event, args, resolved)
    if event in _PROCESS_EVENTS:
        return _shell_check(policy.get("shell"), event, args, cwd)
    return None


# ---------------------------------------------------------------- processes
_PROCESS_EVENTS = ("subprocess.Popen", "os.system", "os.exec", "os.posix_spawn", "os.spawn", "os.fork", "os.forkpty",
                   "os.startfile")
_WINDOWS_PROGRAM_SUFFIXES = (".exe", ".cmd", ".bat", ".com")


def _system_shell():
    return os.environ.get("COMSPEC", "cmd.exe") if os.name == "nt" else "/bin/sh"


def _first_word(command):
    """The program a Windows command line starts: its first word, or the quoted text it begins with."""
    command = command.lstrip()
    if command.startswith('"'):
        return command[1:].split('"', 1)[0]
    return command.split(None, 1)[0] if command else ""


def _program(event, args):
    """The program an audited process event starts, or None when it starts none (fork) or cannot be told."""
    if event == "subprocess.Popen":                 # (executable, args, cwd, env); POSIX fills in executable
        executable, argv = (args[0] if args else None), (args[1] if len(args) > 1 else None)
        if executable is not None:
            return executable
        if isinstance(argv, (list, tuple)) and argv:
            return argv[0]
        return _first_word(os.fsdecode(argv)) if isinstance(argv, (str, bytes)) else None
    if event == "os.system":
        return _system_shell()                      # the command runs in the system shell, which can start anything
    if event in ("os.exec", "os.posix_spawn"):      # (path, argv, env)
        return args[0] if args else None
    if event == "os.spawn":                         # (mode, path, args, env)
        return args[1] if len(args) > 1 else None
    return None


def program_allowed(program, patterns, cwd, path_dirs=None) -> bool:
    """Does a `shell` scope allow starting `program`? A scope without a slash is a program name
    (`shell("git")`): it allows that name looked up on PATH, or a path to it in a folder on PATH, but not a copy
    somewhere else (`./git`). A scope with a slash is a path pattern (`shell("tools/*.sh")`), relative to the
    project folder. On Windows, names ignore case and .exe/.cmd/.bat/.com."""
    raw = os.fsdecode(os.fspath(program))
    windows = os.name == "nt"
    name, folder = os.path.basename(raw), os.path.dirname(raw)
    if windows:
        name = name.lower()
        if name.endswith(_WINDOWS_PROGRAM_SUFFIXES):
            name = name.rsplit(".", 1)[0]
    if path_dirs is None:
        path_dirs = os.environ.get("PATH", "").split(os.pathsep)
    for pattern in patterns:
        if "/" in pattern or "\\" in pattern:
            if fnmatch.fnmatchcase(_resolve(raw, cwd), _scope_pattern(pattern, _norm(cwd))):
                return True
        elif fnmatch.fnmatchcase(name, pattern.lower() if windows else pattern):
            if folder:
                if _norm(folder) in {_norm(d) for d in path_dirs if d}:
                    return True
            elif not (windows and _in_folder(name, cwd)):
                return True
    return False


def _in_folder(name, folder):
    """Windows looks for a bare program name in the current folder before PATH, so a program the tool could
    have put there would run instead of the one on PATH."""
    return any(os.path.isfile(os.path.join(folder, name + suffix)) for suffix in ("",) + _WINDOWS_PROGRAM_SUFFIXES)


def _shell_check(spec, event, args, cwd):
    if spec is None:
        return "cannot start a subprocess: this tool call holds no shell capability"
    if spec == "all" or event in ("os.fork", "os.forkpty"):
        return None                                 # a fork runs this same, still policed, interpreter
    program = _program(event, args)
    if program is None:                             # os.startfile: whatever program the file type opens with
        return f"cannot start a program for {args[0] if args else ''!r}: this tool call holds shell only for " \
               f"{list(spec)}, and which program would run cannot be told"
    try:
        if program_allowed(program, spec, cwd):
            return None
    except (TypeError, ValueError):
        pass
    return (f"cannot start {os.fsdecode(os.fspath(program))!r}: this tool call holds shell only for {list(spec)}"
            + (" (a command run through the system shell needs it in the scope too, since the shell can start "
               "anything)" if event == "os.system" else ""))


_NET_EVENTS = ("socket.getaddrinfo", "socket.gethostbyname", "socket.gethostbyname_ex", "socket.gethostbyaddr",
               "socket.getnameinfo", "socket.connect", "socket.sendto", "socket.sendmsg", "socket.bind")


def _net_check(policy, event, args, resolved=()):
    """A scoped `net` grant allows names that match its patterns, and connections to an address that matches
    them or that an allowed lookup returned. So `net("db.internal")` reaches db.internal by name, but not
    10.0.0.5 typed in directly, and not a local (Unix) socket. Accepting connections (binding to a port) needs
    unscoped `net`: a scoped grant cannot say which hosts may connect in."""
    if event not in _NET_EVENTS:
        return None
    address = args[1] if len(args) > 1 else None
    if event == "socket.sendmsg" and address is None:
        return None                          # a connected socket (its connect was checked) or a socketpair
    spec = policy.get("net")
    if spec is None:
        return "cannot use the network: this tool call holds no net capability"
    if spec == "all":
        return None
    if event == "socket.bind":                                    # args: (socket, address)
        sock = args[0] if args else None
        if (getattr(sock, "type", None) == socket.SOCK_DGRAM and isinstance(address, tuple)
                and len(address) > 1 and address[1] == 0):
            return None                      # a UDP client's own port, picked by the system
        return (f"cannot listen on {address!r}: this tool call holds net only for {list(spec)}, and accepting "
                f"connections needs unscoped net")
    if event in ("socket.connect", "socket.sendto", "socket.sendmsg"):    # args: (socket, address)
        if isinstance(address, tuple) and address and isinstance(address[0], str):
            return _address_check(address[0], spec, resolved)
        return f"cannot connect to {address!r}: this tool call holds net only for {list(spec)}"
    if event in ("socket.gethostbyaddr", "socket.getnameinfo"):          # reverse lookups name an address
        host = args[0] if args else None
        host = host[0] if isinstance(host, tuple) and host else host     # getnameinfo: ((host, port, ...),)
        return _address_check(host, spec, resolved) if isinstance(host, str) else None
    host = args[0] if args else None
    host = host.decode("idna", "ignore") if isinstance(host, bytes) else host
    if host is None:
        host = "localhost"                   # getaddrinfo(None, port) answers with this machine's addresses
    if isinstance(host, str) and not any(fnmatch.fnmatchcase(host, p) for p in spec):
        return f"cannot reach {host!r}: this tool call holds net only for {list(spec)}"
    return None


def _address_check(host, spec, resolved):
    if host in resolved or any(fnmatch.fnmatchcase(host, p) for p in spec):
        return None
    return (f"cannot reach {host!r}: this tool call holds net only for {list(spec)} (an address is allowed when "
            f"it matches, or when a lookup of an allowed name returned it)")


def _remember(fn, addresses):
    """Wrap a name lookup so that, under a policy, the addresses it returns (the lookup itself was allowed by
    the audit hook, or it would have raised) may be connected to for the rest of the call."""
    def lookup(*args, **kwargs):
        out = fn(*args, **kwargs)
        if _state["policy"] is not None:
            with _resolved_lock:
                _state["resolved"].update(addresses(out))
        return out
    lookup.__wrapped__ = fn
    return lookup


def _install_open():
    """The `open` audit event does not say which directory descriptor `os.open(name, flags, dir_fd=fd)` is
    relative to, so this wrapper tells the hook (shutil.rmtree works this way on Linux)."""
    original = os.open
    if original not in os.supports_dir_fd:
        return

    def open_(path, flags, mode=0o777, *, dir_fd=None):
        if dir_fd is None:
            return original(path, flags, mode)
        previous, _guard.open_dir_fd = getattr(_guard, "open_dir_fd", None), dir_fd
        try:
            return original(path, flags, mode, dir_fd=dir_fd)
        finally:
            _guard.open_dir_fd = previous

    open_.__wrapped__ = original
    os.open = open_
    os.supports_dir_fd.add(open_)        # code that asks (shutil does) still sees that os.open takes dir_fd


def _install_lookups():
    import socket
    socket.getaddrinfo = _remember(socket.getaddrinfo, lambda out: {ai[4][0] for ai in out})
    socket.gethostbyname = _remember(socket.gethostbyname, lambda out: {out})
    socket.gethostbyname_ex = _remember(socket.gethostbyname_ex, lambda out: set(out[2]))


# ---------------------------------------------------------------- the audit hook
def _hook(event, args):
    policy = _state["policy"]
    if policy is None or getattr(_guard, "busy", False):
        return
    _guard.busy = True                       # the checks themselves must not trigger checks
    try:
        message = check_event(policy, event, args, _state["cwd"], _state["always_read"], _state["code_roots"],
                              _state["resolved"], getattr(_guard, "open_dir_fd", None))
    finally:
        _guard.busy = False
    if message:
        raise PermissionError(message)


def _read_roots(paths):
    """(libraries readable in full, folders where only code is readable)."""
    libs = {sys.prefix, sys.base_prefix, sys.exec_prefix, sys.base_exec_prefix, os.path.dirname(os.__file__),
            os.path.dirname(os.path.abspath(__file__))}
    if os.name == "nt" and os.environ.get("SYSTEMROOT"):
        libs.add(os.environ["SYSTEMROOT"])
    try:
        import site
        libs.add(site.getusersitepackages())
    except Exception:  # noqa: BLE001
        pass
    code = {p for p in sys.path if p} | set(paths)
    return sorted({_norm(r) for r in libs if r}), sorted({_norm(r) for r in code if r})


# ---------------------------------------------------------------- operations
def _load(target):
    fn = _loaded.get(target)
    if fn is None:
        module, _, attr = target.partition(":")
        if not module or not attr:
            raise ValueError(f"target {target!r} must look like module:function")
        fn = getattr(importlib.import_module(module), attr)
        if not callable(fn):
            raise TypeError(f"{target} is not callable")
        _loaded[target] = fn
    return fn


def _op_init(msg):
    paths = [str(p) for p in msg.get("paths", [])]
    for p in reversed(paths):
        if p not in sys.path:
            sys.path.insert(0, p)
    if msg.get("cwd"):
        os.chdir(msg["cwd"])
    _state["cwd"] = os.getcwd()
    _state["always_read"], _state["code_roots"] = _read_roots(paths)
    return None


def _op_probe(msg):
    _load(msg["target"])
    return None


def _op_call(msg):
    fn = _load(msg["target"])                # import first, outside the policy: loading code is not the tool's act
    policy = msg.get("policy")
    result, error = None, None
    before = {t.ident for t in threading.enumerate()}
    _state["resolved"] = set()               # what earlier calls looked up is not this call's to reach
    _state["policy"] = policy
    try:
        result = fn(**(msg.get("args") or {}))
        if inspect.iscoroutine(result):
            result = asyncio.run(result)
    except BaseException as e:  # noqa: BLE001  (a tool may raise anything, including SystemExit)
        error = e
    finally:
        leftover = [t for t in threading.enumerate() if t.ident not in before and t.is_alive()]
        if leftover:
            # Threads the tool started are still running. The policy is process-wide, so clearing it would let
            # them act unchecked; keep it in force and retire this worker as soon as the reply is sent.
            _state["retire"] = True
        else:
            _state["policy"] = None          # before formatting anything: reading source files must not be policed
        if os.getcwd() != _state["cwd"]:     # a tool run without a policy (or a native call) may have moved
            _guard.busy = True               # exempts only this thread's own chdir; the policy stays in force
            try:
                os.chdir(_state["cwd"])
            finally:
                _guard.busy = False
    if error is not None:
        raise error
    return result


_OPS = {"init": _op_init, "probe": _op_probe, "call": _op_call}


def _error_payload(e):
    frames = [f"{os.path.basename(fr.f_code.co_filename)}:{ln} in {fr.f_code.co_name}"
              for fr, ln in traceback.walk_tb(e.__traceback__)] if e.__traceback__ else []
    return {"type": type(e).__name__, "message": str(e), "trace": frames[-6:]}


def main():
    proto = sys.stdout
    try:
        proto.reconfigure(encoding="utf-8", newline="\n")
        sys.stdin.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    sys.stdout = sys.stderr                  # anything a tool prints goes to stderr, never into the protocol
    sys.dont_write_bytecode = True
    _install_lookups()                       # before any tool module imports socket's functions by name
    _install_open()
    sys.addaudithook(_hook)

    def send(obj):
        obj["v"] = PROTOCOL
        proto.write(json.dumps(obj, ensure_ascii=False) + "\n")
        proto.flush()

    send({"op": "hello", "lang": "python", "python": sys.version.split()[0], "executable": sys.executable,
          "pid": os.getpid()})
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            send({"id": None, "ok": False, "error": {"type": "ProtocolError", "message": "not valid JSON", "trace": []}})
            continue
        if msg.get("op") == "shutdown":
            break
        mid = msg.get("id")
        handler = _OPS.get(msg.get("op"))
        if handler is None:
            send({"id": mid, "ok": False,
                  "error": {"type": "ProtocolError", "message": f"unknown op {msg.get('op')!r}", "trace": []}})
            continue
        try:
            result = handler(msg)
            try:
                json.dumps(result)
            except (TypeError, ValueError) as e:
                raise TypeError(f"result is not JSON-serializable: {e}") from None
            reply = {"id": mid, "ok": True, "result": result}
        except BaseException as e:  # noqa: BLE001
            reply = {"id": mid, "ok": False, "error": _error_payload(e)}
        if _state.get("retire"):
            reply["retire"] = True                      # the runtime starts a fresh worker for the next call
        send(reply)
        if _state.get("retire"):
            sys.stderr.write("worker retired: a tool left threads running after its call returned\n")
            sys.stderr.flush()
            os._exit(0)                                 # now: those threads must not outlive this call


if __name__ == "__main__":
    main()
