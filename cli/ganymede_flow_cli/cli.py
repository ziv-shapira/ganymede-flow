"""The `gmd` command line: new, generate, doctor, check, estimate, run, resume, runs, show, journal, serve, mcp, lsp.

The subcommands themselves live in `commands/`, one module per group (`commands/run_resume.py`, `commands/
serve_cmd.py`, ...). This module keeps the state and helpers several of them share, the handful of private
helpers tests call directly (`_run_options`, `_doctor_file_checks`), and `parse` / `Journal`, which tests
substitute for the real parser and journal class. A command module reaches back here with `cli._name(...)`
(importing this module, not the name) so that substitution keeps working regardless of which file calls it.
"""
from __future__ import annotations

import argparse
import difflib
import json
import os
import sys
from pathlib import Path

from . import __version__
from ganymede_flow import __version__ as ENGINE_VERSION
from ganymede_flow import telemetry
from ganymede_flow.doctor import FAIL, Check, check_flow_file
from ganymede_flow.host import HostSettings, settings_for
from ganymede_flow.estimate import EstimateConfig, Estimator
from ganymede_flow.journal import Journal, JournalFormatError
from ganymede_flow.journal_crypto import DEFAULT_KEY_ENV, JournalKeyError
from ganymede_flow.modules import compile_file
from ganymede_flow.parser import MissingDependency, parse
from ganymede_flow.journal_backends import journal_exists, open_journal
from ganymede_flow.journal_store import JournalBackendError, is_backend_url
from ganymede_flow.project import LANGUAGE_DEFAULT, ManifestError, discover, journal_location
from ganymede_flow.providers import MockProvider, build_provider
from ganymede_flow.runner import EXIT_FAIL, RunOptions
from ganymede_flow.values import short, to_jsonable

DEFAULT_JOURNAL = ".ganymede/journal.db"
VERSION_LINE = f"gmd {__version__} (ganymede-flow {ENGINE_VERSION})"


def _prog() -> str:
    """How to invoke ourselves in hints: `gmd` if installed as a script, else `python -m ganymede_flow_cli`."""
    stem = Path(sys.argv[0]).stem if sys.argv and sys.argv[0] else ""
    return "gmd" if stem == "gmd" else "python -m ganymede_flow_cli"


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" + ("" if n == 1 else "s")


def _manifest(start: Path):
    try:
        return discover(start)
    except ManifestError as e:
        raise SystemExit(f"error: {e}")


def _journal_path(args, manifest):
    """--journal, else GANYMEDE_JOURNAL, else ganymede.toml, else the default: a Path, or a tinydb: / postgresql:// location."""
    return journal_location(getattr(args, "journal", None), manifest, Path(DEFAULT_JOURNAL))


_OPEN_JOURNALS: list = []        # every journal a command opens; main() closes them all, even on errors


def _journal_key(manifest) -> tuple:
    """(the journal key or None, the environment variable it comes from)."""
    env = manifest.journal_key_env if manifest else DEFAULT_KEY_ENV
    return os.environ.get(env) or None, env


def _open_journal(args, manifest, must_exist: bool = False) -> Journal:
    key, env = _journal_key(manifest)
    try:
        if getattr(args, "no_journal", False):
            journal = Journal(":memory:", key, env)
        else:
            path = _journal_path(args, manifest)
            if must_exist and not journal_exists(path):
                raise SystemExit(f"no journal at {path} (use --journal PATH, or run from your project folder)")
            # SQLite is opened through `Journal` (tests substitute it); another backend is chosen by its location
            journal = open_journal(path, key, env) if is_backend_url(str(path)) else Journal(path, key, env)
    except (JournalFormatError, JournalKeyError, JournalBackendError) as e:
        raise SystemExit(f"error: {e}") from None
    _OPEN_JOURNALS.append(journal)
    return journal


def _close_journals() -> None:
    while _OPEN_JOURNALS:
        _OPEN_JOURNALS.pop().close()


def _missing_file_hint(path: Path) -> str:
    """` Did you mean ...?` for a path that is not a file: same name as .gmd, else a close .gmd name nearby."""
    if path.suffix != ".gmd" and path.with_suffix(".gmd").is_file():
        return f" Did you mean `{path.with_suffix('.gmd')}`?"
    folder = path.parent if path.parent.is_dir() else None
    if folder is None:
        return ""
    near = difflib.get_close_matches(path.with_suffix(".gmd").name, [p.name for p in folder.glob("*.gmd")], n=1)
    return f" Did you mean `{folder / near[0]}`?" if near else ""


def _parse(source: str):
    # looked up on each call, so tests can substitute `cli.parse`
    return parse(source)


def _load(path: Path, out=None):
    """Parse and check a file and its imports. Returns the Unit, or None (after printing why) when some file does
    not parse or an import is missing."""
    if not path.is_file():
        what = "is a folder, not a .gmd file" if path.is_dir() else "does not exist"
        raise SystemExit(f"error: {path} {what}.{_missing_file_hint(path)}")
    unit = compile_file(path, parse=_parse)
    if unit.program is None:
        for d in unit.diagnostics:
            print(unit.render(d) + "\n", file=out or sys.stdout)
        return None
    return unit


def _estimator(chk, manifest, override=None) -> Estimator:
    cfg = EstimateConfig(**({**manifest.run_limits, **manifest.estimate} if manifest else {}))
    return Estimator(chk, cfg, prices=manifest.prices if manifest else None,
                     models=manifest.models if manifest else None, model_override=override)


def _host_settings(manifest, fallback_cwd) -> HostSettings:
    return settings_for(manifest, fallback_cwd)


def _run_options(args, manifest, fallback_cwd=None, **extra) -> RunOptions:
    return RunOptions(auto_yes=getattr(args, "yes", False), model=getattr(args, "model", None),
                      models=manifest.models if manifest else None, prices=manifest.prices if manifest else None,
                      host=_host_settings(manifest, fallback_cwd or Path.cwd()),
                      language=manifest.language if manifest else LANGUAGE_DEFAULT,
                      capabilities=manifest.capabilities if manifest else None,
                      thread_ttl=manifest.thread_ttl if manifest else None,
                      **(manifest.run_limits if manifest else {}), **extra)


def _provider(args, manifest=None):
    if getattr(args, "mock", None):
        return MockProvider.from_file(args.mock)
    provider = build_provider(manifest.providers if manifest else None)
    if provider is None:
        raise SystemExit("ANTHROPIC_API_KEY is not set (or pass --mock FILE to replay a script). "
                         f"`{_prog()} doctor` shows what is missing.")
    return provider


def _same_options(args) -> str:
    """The options that continuing this run needs again, as typed: without them `resume` would call a real model, or
    look in another journal. A journal URL is left out, since it may hold a password."""
    out = ""
    for name in ("mock", "journal"):
        value = getattr(args, name, None)
        if value and "://" not in value:
            out += f' --{name} "{value}"' if any(c.isspace() for c in value) else f" --{name} {value}"
    return out


def _report(outcome, tracer, journaled: bool, streamed: bool = False, again: str = "") -> int:
    """Print how a run ended; `again` is `_same_options`, for the commands it suggests."""
    o, p = outcome, _prog()
    telemetry.flush()                               # traces still being sent, before this process ends
    if o.status == "suspended" and not journaled:
        # The journal was in memory only, so a run that stops to wait can never be continued: it has failed.
        tracer.summary(False, "failed")
        print(f"✗ the run had to wait, which it cannot do with --no-journal: {o.message}", file=sys.stderr)
        if o.kind in ("approval", "review", None):
            print("  run it at a terminal to answer, pass --yes to approve, or run it without --no-journal",
                  file=sys.stderr)
        elif o.kind == "input":
            print("  run it at a terminal to answer, or run it without --no-journal", file=sys.stderr)
        else:
            print("  run it without --no-journal, so it can wait", file=sys.stderr)
        return EXIT_FAIL
    if o.status == "done":
        tracer.summary(True, "done")
        out = to_jsonable(o.result)
        if not streamed:                            # with --stream, the `finished` event holds it
            print(out if isinstance(out, str) else json.dumps(out, indent=2, ensure_ascii=False))
    elif o.status == "suspended":
        print(f"\n⏸ suspended: {o.message}", file=sys.stderr)
        until = f" until {_when(o.until)}" if o.until else ""
        if o.kind == "input":
            print(f"  question:     {short(o.value, 100)}", file=sys.stderr)
        elif o.kind in ("approval", "review", None):
            print(f"  asking about: {short(o.value, 100)}", file=sys.stderr)
        if o.kind == "input":
            print(f"  answer with:  {p} resume {o.run_id} --answer VALUE{again}    (the text itself for Text, else JSON)",
                  file=sys.stderr)
        elif o.kind == "event":
            if "show" in (o.value or {}):
                print(f"  showing:      {short(o.value['show'], 100)}", file=sys.stderr)
            print(f"  waiting for event `{(o.value or {}).get('event')}`{until}; send it with: "
                  f"{p} signal {o.run_id} {(o.value or {}).get('event')} VALUE{again}", file=sys.stderr)
        elif o.kind == "time":
            print(f"  waiting{until}; `{p} serve` wakes it then, or run {p} resume {o.run_id}{again} after that",
                  file=sys.stderr)
        else:
            print(f"  resume with:  {p} resume {o.run_id} --approve{again}    (or --reject \"reason\"; "
                  f"a human.review also takes --edit VALUE)", file=sys.stderr)
        if journaled and o.kind not in ("event", "time") and o.until:
            print(f"  (it also has a timed wait ending{until})", file=sys.stderr)
    else:
        first, _, rest = o.message.partition("\n")
        tracer.summary(False, first or o.status)
        if rest:
            print(rest, file=sys.stderr)
        if journaled and o.status in ("error", "interrupted"):
            print(f"  run {o.run_id} is saved; fix the cause and run: {p} resume {o.run_id}{again}", file=sys.stderr)
    return o.exit_code


def _when(ts: float) -> str:
    from datetime import datetime
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")


def _doctor_file_checks(f: Path, root: Path) -> list:
    """Check one .gmd file exactly as `run` would see it: the manifest nearest to the file (not just the one
    above the folder doctor was started in) and the same host-tool search path."""
    here = f.resolve().parent
    try:
        manifest = discover(here)
    except ManifestError as e:
        return [Check(FAIL, f"{f}: {e}", "fix the ganymede.toml nearest to this file")]
    base = (manifest.host_dirs() if manifest else []) + [here, here.parent, Path.cwd()]
    return check_flow_file(f, parse, root, base, manifest, _host_settings(manifest, here))


def _stored_loader(run):
    from ganymede_flow.modules import compile_stored

    def loader(source: str):
        unit = compile_stored(source, run["file_path"], parse=_parse)
        if unit.errors:
            raise SystemExit("the stored source has errors:\n\n" + "\n\n".join(unit.render(d) for d in unit.errors))
        return unit.chk
    return loader


def cmd_lsp(args) -> int:
    from .lsp import main as lsp_main
    return lsp_main()


from .commands import (check, estimate_test_eval, generate_cmd, journal_admin, mcp_cmd, new_doctor,  # noqa: E402
                       run_resume, runs_show_threads, serve_cmd, signal_cancel)
# Kept here for anything that imported them from `cli` before the `commands` split.
ADMIN_TOKEN_FILE, _write_admin_token = serve_cmd.ADMIN_TOKEN_FILE, serve_cmd._write_admin_token


# ---------------------------------------------------------------- main
class _PrintVersion(argparse.Action):
    """`--version`: print VERSION_LINE exactly. argparse's own version action wraps it to the terminal width (80
    columns when there is none), which splits a branch build's long version over two lines."""

    def __init__(self, option_strings, dest=argparse.SUPPRESS, default=argparse.SUPPRESS,
                 help="show program's version number and exit"):
        super().__init__(option_strings, dest=dest, default=default, nargs=0, help=help)

    def __call__(self, parser, namespace, values, option_string=None):
        print(VERSION_LINE)
        parser.exit()


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="gmd", description="ganymede-flow: typed agent workflows that can pause and resume.")
    ap.add_argument("--version", action=_PrintVersion)
    sub = ap.add_subparsers(dest="cmd", required=True, metavar="command")

    def journal_opt(p):
        p.add_argument("--journal", help=f"journal: a SQLite file, tinydb:FILE, or a postgresql:// URL (default: GANYMEDE_JOURNAL, else ganymede.toml, else {DEFAULT_JOURNAL})")

    n = sub.add_parser("new", help="create a project that runs with just an API key (or --mock)")
    n.add_argument("path")
    n.add_argument("--name", help="project name (default: the folder name)")
    n.set_defaults(fn=new_doctor.cmd_new)

    gn = sub.add_parser("generate", help="(experimental) build a project from a spec: checked, tested, then written")
    gn.add_argument("spec", help="the spec, a TOML file (see docs/generate.md)")
    gn.add_argument("path", nargs="?", help="where to write the project (default: the spec's project name)")
    gn.add_argument("--add", action="store_true",
                    help="add the spec's flows to the existing project at PATH (default: the current folder), in "
                         "files of their own; nothing already there is changed")
    gn.add_argument("--mock", metavar="FILE", help="scripted model answers instead of calling a model")
    gn.add_argument("--yes", action="store_true", help="approve the plan without asking")
    gn.add_argument("--max-attempts", type=int, default=4, metavar="N",
                    help="how many times the model may repair a draft that does not check (default 4)")
    gn.add_argument("--quiet", action="store_true", help="do not print progress")
    gn.add_argument("--brief", action="store_true",
                    help="print what the model would be given (the spec, tools.gmd, the language guide and the "
                         "shape of a --mock script) and stop; calls no model and writes nothing")
    gn.set_defaults(fn=generate_cmd.cmd_generate)

    d = sub.add_parser("doctor", help="check your setup and say how to fix what is missing")
    d.add_argument("path", nargs="?", default=".", help="project folder (default: current)")
    d.set_defaults(fn=new_doctor.cmd_doctor)

    c = sub.add_parser("check", help="statically check .gmd files (default: every one in the project)")
    c.add_argument("files", nargs="*")
    c.set_defaults(fn=check.cmd_check)

    ts = sub.add_parser("test", help="run the `test` declarations of .gmd files (default: every one in the project)")
    ts.add_argument("files", nargs="*")
    ts.add_argument("-k", metavar="NAME", help="only the tests whose name contains NAME")
    ts.add_argument("--quiet", action="store_true", help="show only the tests that fail")
    ts.set_defaults(fn=estimate_test_eval.cmd_test)

    ev = sub.add_parser("eval", help="run a flow over a JSONL file of cases and score each result")
    ev.add_argument("file")
    ev.add_argument("flow", help="the flow to evaluate")
    ev.add_argument("--cases", required=True, metavar="FILE",
                    help="JSONL: one JSON object per line, its keys naming the flow's parameters "
                         '(and optionally "$id", the case\'s name when comparing with --baseline, and "$answers", what people, '
                         'events and tools answer)')
    ev.add_argument("--score", required=True, metavar="FLOW", action="append",
                    help="a flow returning Float in 0.0..1.0; it gets the case's fields and `result` by name "
                         "(repeat --score to score with several)")
    ev.add_argument("--repeat", type=int, default=1, metavar="N",
                    help="run each case N times, to see how much its score varies (default 1)")
    ev.add_argument("--budget", metavar="USD", help="do not start if the worst case could cost more (e.g. $5)")
    ev.add_argument("--baseline", metavar="FILE", help="an earlier --out to compare with (exit 1 if the mean drops)")
    ev.add_argument("--max-drop", type=float, metavar="X",
                    help="with --baseline: exit 1 if the overall mean or any scorer's mean drops by more than X "
                         "(0.0 to 1.0), instead of on any drop of the overall mean")
    ev.add_argument("--out", metavar="FILE", help="save the scores (JSON), to compare later with --baseline")
    ev.add_argument("--real", metavar="TOOL", action="append", default=[],
                    help='in cases with "$answers", run this idempotent tool for real instead of answering it '
                         "(repeatable)")
    ev.add_argument("--mock", metavar="FILE", help="scripted agent responses instead of calling a model")
    ev.add_argument("--model", help="override the model for every agent")
    ev.add_argument("--quiet", action="store_true", help="show only the cases that fail")
    journal_opt(ev)
    ev.set_defaults(fn=estimate_test_eval.cmd_eval)

    ls = sub.add_parser("lsp", help="language server for editors (speaks LSP on stdin/stdout)")
    ls.set_defaults(fn=cmd_lsp)

    sv = sub.add_parser("serve", help="run an HTTP API, webhooks and schedules for this project")
    sv.add_argument("path", nargs="?", default=".", help="project folder (default: current)")
    sv.add_argument("--host", help="address to bind (default: from ganymede.toml, else 127.0.0.1)")
    sv.add_argument("--port", type=int, help="port (default: from ganymede.toml, else 8787; 0 picks a free one)")
    sv.add_argument("--mock", metavar="FILE", help="scripted agent responses instead of calling a model")
    sv.add_argument("--no-auth", action="store_true", help="no bearer token (loopback only; for local experiments)")
    journal_opt(sv)
    sv.set_defaults(fn=serve_cmd.cmd_serve)

    mc = sub.add_parser("mcp", help="serve this project's flows as MCP tools on stdin/stdout (for Claude, Cursor, ...)")
    mc.add_argument("path", nargs="?", default=".", help="project folder or .gmd file (default: current)")
    mc.add_argument("--mock", metavar="FILE", help="scripted agent responses instead of calling a model")
    mc.add_argument("--thread", metavar="ID", help="run every flow in this thread (for flows that need one)")
    journal_opt(mc)
    mc.set_defaults(fn=mcp_cmd.cmd_mcp)

    e = sub.add_parser("estimate", help="worst-case calls, tokens, cost and time of a flow (static, no API calls)")
    e.add_argument("file")
    e.add_argument("flow", nargs="?", help="flow name (default: every flow in the file)")
    e.add_argument("--model", help="price every agent as if it used this model")
    e.set_defaults(fn=estimate_test_eval.cmd_estimate)

    r = sub.add_parser("run", help="execute a flow (journaled, so it can be resumed)")
    r.add_argument("file")
    r.add_argument("flow", help="name of the flow to run")
    r.add_argument("args", nargs="*", help="flow arguments in order (Text as-is, other types as JSON, or @FILE to read the JSON from a file)")
    r.add_argument("--mock", metavar="FILE", help="replay scripted agent responses instead of calling a model")
    r.add_argument("--yes", action="store_true", help="auto-approve human.approve steps")
    r.add_argument("--quiet", action="store_true", help="suppress the execution trace")
    r.add_argument("--prompts", action="store_true", help="show each agent's prompt as it is sent")
    r.add_argument("--model", help="override the model for every agent")
    r.add_argument("--no-journal", action="store_true", help="do not persist this run (cannot be resumed)")
    r.add_argument("--thread", metavar="ID",
                   help="run in this thread: agents with `memory N per thread` remember its earlier runs")
    r.add_argument("--stream", action="store_true",
                   help="write the run's events to stdout as JSON lines as they happen (model text included), "
                        "ending with a `finished` event that holds the result")
    journal_opt(r)
    r.set_defaults(fn=run_resume.cmd_run)

    s = sub.add_parser("resume", help="continue a suspended, failed or interrupted run")
    s.add_argument("run_id")
    g = s.add_mutually_exclusive_group()
    g.add_argument("--approve", action="store_true", help="answer a pending human.approve / human.review with yes")
    g.add_argument("--reject", nargs="?", const="", default=None, metavar="REASON",
                   help="answer it with no, optionally saying why (human.review hands the reason to the flow)")
    g.add_argument("--edit", metavar="VALUE",
                   help="answer a pending human.review with a changed value: the text itself for a Text value, "
                        "JSON for anything else (the flow gets `edited(value)`)")
    g.add_argument("--edit-file", metavar="FILE", help="like --edit, with the value read from FILE")
    g.add_argument("--answer", metavar="VALUE",
                   help="answer a pending human.ask: the text itself for a Text answer, JSON for anything else")
    s.add_argument("--rerun", action="store_true",
                   help="re-execute a tool call that may already have run (its side effects may repeat)")
    s.add_argument("--mock", metavar="FILE", help="scripted responses (replayed steps are skipped automatically)")
    s.add_argument("--yes", action="store_true")
    s.add_argument("--quiet", action="store_true")
    s.add_argument("--prompts", action="store_true", help="show each agent's prompt as it is sent")
    s.add_argument("--model")
    s.add_argument("--stream", action="store_true", help="write the run's events to stdout as JSON lines (as for run)")
    journal_opt(s)
    s.set_defaults(fn=run_resume.cmd_resume)

    sg = sub.add_parser("signal", help="send an event to a run (for `event.wait`); it continues if it waits for it")
    sg.add_argument("run_id")
    sg.add_argument("event", help="the event's name, as declared with `event NAME: Type`")
    sg.add_argument("value", nargs="?", help="its value: the text itself for a Text event, JSON for anything else")
    sg.add_argument("--value-file", metavar="FILE", help="read the value from FILE instead")
    sg.add_argument("--mock", metavar="FILE", help="scripted responses for the rest of the run")
    sg.add_argument("--quiet", action="store_true")
    sg.add_argument("--prompts", action="store_true", help="show each agent's prompt as it is sent")
    sg.add_argument("--model")
    journal_opt(sg)
    sg.set_defaults(fn=signal_cancel.cmd_signal)

    cn = sub.add_parser("cancel", help="cancel a run for good (it stops at its next step)")
    cn.add_argument("run_id")
    journal_opt(cn)
    cn.set_defaults(fn=signal_cancel.cmd_cancel)

    l = sub.add_parser("runs", help="list runs")
    l.add_argument("--thread", metavar="ID", help="only the runs of this thread")
    l.add_argument("--summary", action="store_true",
                   help="instead of listing runs, show per flow how many ran, how many failed, and what they cost")
    l.add_argument("--since", metavar="TIME", help="with --summary: only runs started within this long, like 7d or 12h")
    l.add_argument("--flow", metavar="NAME", help="with --summary: only this flow")
    journal_opt(l)
    l.set_defaults(fn=runs_show_threads.cmd_runs)

    t = sub.add_parser("threads", help="list threads, show what one remembers, or make it forget")
    t.add_argument("action", nargs="?", default="list", choices=["list", "show", "clear", "expire"],
                   help="list: every thread; show ID: what it remembers; clear ID: forget it (its runs stay); "
                        "expire: forget every thread idle longer than run.thread_ttl (or --idle)")
    t.add_argument("thread", nargs="?", metavar="ID")
    t.add_argument("--agent", help="only this agent's memory in the thread")
    t.add_argument("--state", metavar="NAME", help="only this state (`state NAME: T per thread`) of the thread")
    t.add_argument("--idle", metavar="TIME", help="for expire: how long a thread may be idle (30d, 12h, ...)")
    t.add_argument("--dry-run", action="store_true", help="for expire: list the threads it would forget")
    journal_opt(t)
    t.set_defaults(fn=runs_show_threads.cmd_threads)

    w = sub.add_parser("show", help="show one run and its journal")
    w.add_argument("run_id")
    w.add_argument("--prompts", action="store_true", help="also show the prompt each agent step was sent")
    journal_opt(w)
    w.set_defaults(fn=runs_show_threads.cmd_show)

    j = sub.add_parser("journal", help="journal encryption: make a key, encrypt older runs, or change the key")
    j.add_argument("action", choices=["keygen", "encrypt", "rekey"],
                   help="keygen: print a new random key; encrypt: encrypt every run still stored in plain text; "
                        "rekey: re-encrypt everything with the key in GANYMEDE_JOURNAL_KEY, opening it with the "
                        "one in GANYMEDE_JOURNAL_KEY_OLD")
    journal_opt(j)
    j.set_defaults(fn=journal_admin.cmd_journal)
    return ap


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    args = build_parser().parse_args(argv)
    try:
        return args.fn(args)
    except (MissingDependency, JournalKeyError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    finally:
        _close_journals()


if __name__ == "__main__":
    sys.exit(main())
