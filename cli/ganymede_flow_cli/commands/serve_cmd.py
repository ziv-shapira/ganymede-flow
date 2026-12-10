"""`gmd serve`."""
import os
import secrets
import signal
import sys
import threading
from pathlib import Path

from .. import cli
from ..httpapi import Auth, make_server
from ..serve import Scheduler, Service
from ganymede_flow.project import ServeConfig
from ganymede_flow.providers import MockProvider, build_provider

ADMIN_TOKEN_FILE = Path(".ganymede") / "admin-token"


def _write_admin_token(root: Path, token: str) -> Path:
    """Put a generated admin token where only its owner can read it, rather than on stderr, which often ends up
    in logs (security limit 8). On POSIX the file is created 0600; on Windows it takes the folder's permissions,
    like the journal beside it."""
    path = root / ADMIN_TOKEN_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)                    # a fresh file, so an old one's permissions are not inherited
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
        f.write(token + "\n")
    return path


def _stop_on_sigterm():
    """Make SIGTERM (what `docker stop`, systemd and most process managers send) stop the server the way Ctrl+C
    does, so the notifier is drained and the token file removed. Returns what to restore, or None when signals
    cannot be set here (not the main thread)."""
    def handler(signum, frame):
        raise KeyboardInterrupt
    try:
        return signal.signal(signal.SIGTERM, handler)
    except ValueError:
        return None


def _restore_sigterm(previous) -> None:
    if previous is not None:
        try:
            signal.signal(signal.SIGTERM, previous)
        except ValueError:
            pass


def cmd_serve(args) -> int:
    root = Path(args.path).resolve()
    manifest = cli._manifest(root)
    cfg = manifest.serve if manifest else ServeConfig()
    host = args.host or cfg.host
    port = cfg.port if args.port is None else args.port
    loopback = host in ("127.0.0.1", "localhost", "::1")

    generated = None
    if args.no_auth:
        if not loopback:
            raise SystemExit("error: --no-auth is only allowed when binding to a loopback address (127.0.0.1)")
        auth = Auth(open=True)
    else:
        admin = os.environ.get(cfg.token_env) or None
        if admin is None:
            admin = generated = secrets.token_urlsafe(24)       # written to a file once the server is up
        auth = Auth(admin, os.environ.get(cfg.approver_token_env) or None)

    if args.mock:
        mock_path = args.mock
        factory = lambda: MockProvider.from_file(mock_path)           # noqa: E731  (fresh script per run)
    else:
        providers = manifest.providers if manifest else None
        if build_provider(providers) is None:
            raise SystemExit("ANTHROPIC_API_KEY is not set (or pass --mock FILE to replay a script). "
                             f"`{cli._prog()} doctor` shows what is missing.")
        factory = lambda: build_provider(providers)                   # noqa: E731

    journal = cli._open_journal(args, manifest)
    service = Service(root, journal, manifest, provider_factory=factory, host_settings=cli._host_settings(manifest, root),
                      config=cfg, parse_fn=cli._parse)
    problems = service.validate()
    if problems:
        print("not starting:\n  " + "\n  ".join(problems), file=sys.stderr)
        return 1
    recovered = service.recover()

    server = make_server(service, auth, host, port, cfg.max_body_bytes)
    bound = server.server_address[1]
    stop = threading.Event()
    if cfg.schedules:
        scheduler = Scheduler(service, cfg.schedules)
        threading.Thread(target=scheduler.run_forever, args=(stop,), daemon=True, name="flow-scheduler").start()
    threading.Thread(target=service.wake_forever, args=(stop,), daemon=True, name="run-waker").start()

    n_flows = len(service.flows()["flows"])
    print(f"gmd serve: http://{host}:{bound}  ({cli._plural(n_flows, 'flow')}, {cli._plural(len(cfg.hooks), 'hook')}, "
          f"{cli._plural(len(cfg.schedules), 'schedule')}, up to {cfg.max_concurrent_runs} runs at once)", file=sys.stderr)
    if recovered:
        print(f"{cli._plural(len(recovered), 'run')} left in progress by a previous process "
              f"{'resumed' if cfg.resume_interrupted else 'marked interrupted'}: {', '.join(recovered)}", file=sys.stderr)
    if not loopback:
        print("warning: this address is not loopback and there is no TLS here; put a reverse proxy in front",
              file=sys.stderr)
    token_file = None
    if generated is not None:
        token_file = _write_admin_token(root, generated)
        print(f"admin token generated for this run, in {token_file} (removed on shutdown; set {cfg.token_env} to "
              f"choose your own)", file=sys.stderr)
    previous = _stop_on_sigterm()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nshutting down (running runs stay resumable)...", file=sys.stderr)
    finally:
        _restore_sigterm(previous)
        stop.set()
        server.server_close()
        if token_file is not None:
            token_file.unlink(missing_ok=True)
        service.shutdown()
    return 0
