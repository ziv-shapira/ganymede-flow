"""The `gmd` command line: new, doctor, check, estimate, run, resume, runs, show, journal, serve, lsp."""
from __future__ import annotations

import argparse
import difflib
import json
import os
import secrets
import sys
import threading
from datetime import datetime
from pathlib import Path

from . import __version__
from ganymede_flow import __version__ as ENGINE_VERSION
from ganymede_flow import nodes as N
from ganymede_flow import telemetry
from ganymede_flow.budget import fmt_cost
from ganymede_flow.errors import InvalidEdit
from ganymede_flow.doctor import (FAIL, Check, check_api_key, check_flow_file, check_host_mode, check_journal, check_lark, check_manifest,
                     check_models, check_providers, check_python, flow_files, format_checks)
from ganymede_flow.host import HostSettings, settings_for
from .httpapi import Auth, make_server
from ganymede_flow.estimate import EstimateConfig, Estimator, budget_diagnostics, format_estimate, missing_prices
from ganymede_flow.journal import Journal, JournalFormatError, ThreadError, loads
from ganymede_flow.journal_crypto import DEFAULT_KEY_ENV, JournalKeyError, new_key
from ganymede_flow.modules import compile_file, compile_stored
from ganymede_flow.parser import MissingDependency, parse
from ganymede_flow.journal_pg import JournalDatabaseError, is_database_url
from ganymede_flow.project import LANGUAGE_DEFAULT, Manifest, ManifestError, ServeConfig, discover, journal_location
from ganymede_flow.providers import MockProvider, build_provider
from ganymede_flow.runner import (EXIT_FAIL, RunOptions, cancel_run, deliver_event, require_thread, resume_run,
                                  start_run)
from ganymede_flow.scaffold import ScaffoldError, create_project
from .serve import Scheduler, Service
from ganymede_flow.trace import Tracer
from ganymede_flow.typeops import EditType, TypeEnv, ValidationError, variants_to_json
from ganymede_flow.values import short, to_jsonable

CAP_CODES = {"E031", "E032", "E033", "E034", "E063"}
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
    """--journal, else GANYMEDE_JOURNAL, else ganymede.toml, else the default: a Path, or a postgresql:// URL."""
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
            if must_exist and not is_database_url(path) and not Path(path).exists():
                raise SystemExit(f"no journal at {path} (use --journal PATH, or run from your project folder)")
            journal = Journal(path, key, env)
    except (JournalFormatError, JournalKeyError, JournalDatabaseError) as e:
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


# ---------------------------------------------------------------- new
def cmd_new(args) -> int:
    target = Path(args.path)
    try:
        created = create_project(target, args.name)
    except ScaffoldError as e:
        raise SystemExit(f"error: {e}")
    print(f"created {target}{os.sep}")
    for rel in created:
        print(f"  {rel}")
    p = _prog()
    print(f"\nNext:\n  cd {target}\n  {p} doctor\n"
          f'  {p} run src/main.gmd triage "I was charged twice!" --mock mock.json --yes\n'
          f"\n(no API key needed for that last one; see README.md for the real thing)")
    return 0


# ---------------------------------------------------------------- doctor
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


def cmd_doctor(args) -> int:
    start = Path(args.path)
    checks = [check_python(), check_lark()]
    manifest_checks, manifest = check_manifest(start)
    checks += manifest_checks
    checks.append(check_api_key(os.environ))
    checks += check_providers(manifest, os.environ)
    checks.append(check_models(manifest, os.environ))
    checks.append(check_host_mode(_host_settings(manifest, start.resolve())))
    root = manifest.root if manifest else start.resolve()
    checks.append(check_journal(journal_location(None, manifest, start.resolve() / DEFAULT_JOURNAL)))

    files = flow_files(root)
    lark_ok = next(c for c in checks if c.text.startswith("lark")).status != FAIL
    if not files:
        checks.append(Check("warn", f"no .gmd files found under {root}", "create one, or run `gmd new`"))
    elif not lark_ok:
        checks.append(Check("warn", f"{_plural(len(files), '.gmd file')} found but not checked (needs lark)"))
    else:
        for f in files:
            checks += _doctor_file_checks(f, root)

    print(f"{VERSION_LINE}\n")
    print(format_checks(checks))
    failed = sum(c.status == FAIL for c in checks)
    warned = sum(c.status == "warn" for c in checks)
    print(f"\n{_plural(failed, 'problem')}, {_plural(warned, 'warning')}")
    return 1 if failed else 0


# ---------------------------------------------------------------- check
def _check_file(path: Path) -> int:
    unit = _load(path)
    if unit is None:
        return 1
    program, chk, diags = unit.program, unit.chk, unit.diagnostics
    if not any(d.is_error for d in diags):                   # estimates only make sense for a valid program
        diags = diags + budget_diagnostics(chk, _estimator(chk, _manifest(path.resolve().parent)))
    for d in diags:
        print(unit.render(d))
        print()
    count = lambda t: sum(isinstance(x, t) and unit.owns(x) for x in program.decls)  # noqa: E731
    errors = sum(d.is_error for d in diags)
    imported = len(unit.sources) - 1
    print("  " + ", ".join([_plural(count(N.TypeDecl), "type"), _plural(count(N.ToolDecl), "tool"),
                            _plural(count(N.AgentDecl), "agent"), _plural(count(N.FlowDecl), "flow")])
          + (f" (and {_plural(imported, 'imported file')})" if imported else ""))
    if not any(d.code in CAP_CODES for d in diags):
        print("  ✓ capabilities: ok")
    print(f"  {_plural(errors, 'error')}, {_plural(len(diags) - errors, 'warning')}")
    return 1 if errors else 0


def cmd_check(args) -> int:
    files = [Path(f) for f in args.files]
    if not files:
        manifest = _manifest(Path.cwd())
        root = manifest.root if manifest else Path.cwd()
        files = flow_files(root)
        if not files:
            print(f"no .gmd files found under {root}", file=sys.stderr)
            return 1
    code = 0
    for i, path in enumerate(files):
        if len(files) > 1:
            print(f"── {path}")
        code |= _check_file(path)
        if len(files) > 1 and i < len(files) - 1:
            print()
    return code


# ---------------------------------------------------------------- shared run helpers
def _coerce_args(flow: N.FlowDecl, raw: list, tenv: TypeEnv) -> dict:
    if len(raw) != len(flow.params):
        sig = ", ".join(p.name for p in flow.params) or "no arguments"
        raise SystemExit(f"flow `{flow.name}` takes {_plural(len(flow.params), 'argument')} ({sig}), got {len(raw)}")
    out = {}
    for p, s in zip(flow.params, raw):
        if tenv.is_text(p.type):
            out[p.name] = s
            continue
        try:
            out[p.name] = tenv.validate(p.type, json.loads(s))
        except (ValueError, ValidationError) as e:
            raise SystemExit(f"argument `{p.name}` must be JSON matching its type: {e}")
    return out


def _provider(args, manifest=None):
    if getattr(args, "mock", None):
        return MockProvider.from_file(args.mock)
    provider = build_provider(manifest.providers if manifest else None)
    if provider is None:
        raise SystemExit("ANTHROPIC_API_KEY is not set (or pass --mock FILE to replay a script). "
                         f"`{_prog()} doctor` shows what is missing.")
    return provider


def _report(outcome, tracer: Tracer, journaled: bool, streamed: bool = False) -> int:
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
            print(f"  answer with:  {p} resume {o.run_id} --answer VALUE    (the text itself for Text, else JSON)",
                  file=sys.stderr)
        elif o.kind == "event":
            print(f"  waiting for event `{(o.value or {}).get('event')}`{until}; send it with: "
                  f"{p} signal {o.run_id} {(o.value or {}).get('event')} VALUE", file=sys.stderr)
        elif o.kind == "time":
            print(f"  waiting{until}; `{p} serve` wakes it then, or run {p} resume {o.run_id} after that",
                  file=sys.stderr)
        else:
            print(f"  resume with:  {p} resume {o.run_id} --approve    (or --reject \"reason\"; "
                  f"a human.review also takes --edit VALUE)", file=sys.stderr)
        if journaled and o.kind not in ("event", "time") and o.until:
            print(f"  (it also has a timed wait ending{until})", file=sys.stderr)
    else:
        first, _, rest = o.message.partition("\n")
        tracer.summary(False, first or o.status)
        if rest:
            print(rest, file=sys.stderr)
        if journaled and o.status in ("error", "interrupted"):
            print(f"  run {o.run_id} is saved; fix the cause and run: {p} resume {o.run_id}", file=sys.stderr)
    return o.exit_code


# ---------------------------------------------------------------- run
def cmd_run(args) -> int:
    path = Path(args.file)
    manifest = _manifest(path.resolve().parent)
    unit = _load(path, out=sys.stderr)
    if unit is None:
        return 1
    program, chk, diags = unit.program, unit.chk, unit.diagnostics
    if not any(d.is_error for d in diags):
        diags = diags + [d for d in budget_diagnostics(chk, _estimator(chk, manifest, args.model))
                         if d.code == "B001"]
    for d in diags:
        print(unit.render(d), file=sys.stderr)
        print(file=sys.stderr)
    if any(d.is_error for d in diags):
        print("not running: fix the errors above first (see `check`)", file=sys.stderr)
        return 1
    absent = missing_prices(chk, manifest.prices if manifest else {}, manifest.models if manifest else None,
                            args.model)
    if absent:
        print("not running: a budget limits `cost`, but no price is configured for: " + ", ".join(absent) +
              "\nAdd it to ganymede.toml (USD per million tokens, from your provider's pricing page):\n",
              file=sys.stderr)
        for m in absent:
            print(f'[prices."{m}"]\ninput = <price>\noutput = <price>\n', file=sys.stderr)
        return 1

    flows = [d.name for d in program.decls if isinstance(d, N.FlowDecl)]
    flow = next((d for d in program.decls if isinstance(d, N.FlowDecl) and d.name == args.flow), None)
    if flow is None:
        near = difflib.get_close_matches(args.flow, flows, n=1)
        hint = f" Did you mean `{near[0]}`?" if near else ""
        raise SystemExit(f"no flow named `{args.flow}`.{hint} Flows in this file: {', '.join(flows) or '(none)'}")
    values = _coerce_args(flow, args.args, TypeEnv(chk.types))
    try:
        require_thread(chk, flow, args.thread)
    except ThreadError as e:
        raise SystemExit(f"not running: {e}")
    provider = _provider(args, manifest)

    journal = _open_journal(args, manifest)
    tracer = _cli_tracer(args)
    base_dirs = (manifest.host_dirs() if manifest else []) + [path.resolve().parent, path.resolve().parent.parent,
                                                              Path.cwd()]
    opts = _run_options(args, manifest, path.resolve().parent, thread=args.thread)
    outcome = start_run(journal, chk, flow, values, unit.stored, path, base_dirs, provider, tracer, opts)
    return _report(outcome, tracer, journaled=not args.no_journal, streamed=args.stream)


def _cli_tracer(args) -> Tracer:
    """The trace on stderr; with --stream, also every event as a JSON line on stdout."""
    tracer = Tracer(enabled=not args.quiet, prompts=args.prompts)
    if getattr(args, "stream", False):
        def line(event: dict) -> None:
            sys.stdout.write(json.dumps(event, ensure_ascii=False) + "\n")
            sys.stdout.flush()
        tracer.listeners.append(line)
    return tracer


# ---------------------------------------------------------------- resume
def cmd_resume(args) -> int:
    manifest = _manifest(Path.cwd())
    journal = _open_journal(args, manifest, must_exist=True)
    run = journal.get_run(args.run_id)
    if run is None:
        known = [r["run_id"] for r in journal.list_runs()]
        near = difflib.get_close_matches(args.run_id, known, n=1)
        raise SystemExit(f"no run `{args.run_id}` in {journal.path}" + (f". Did you mean `{near[0]}`?" if near else ""))

    if run["file_path"] and Path(run["file_path"]).is_file():
        try:
            changed = compile_file(Path(run["file_path"]), parse=_parse).stored != run["source"]
        except OSError:
            changed = True
        if changed:
            print(f"note: {run['file_path']} (or a file it imports) changed since this run started; "
                  f"resuming with the version the run began with", file=sys.stderr)

    def loader(source: str):
        unit = compile_stored(source, run["file_path"], parse=_parse)
        if unit.errors:
            raise SystemExit("the stored source has errors; this run cannot be resumed:\n\n"
                             + "\n\n".join(unit.render(d) for d in unit.errors))
        return unit.chk

    decision = True if args.approve else False if args.reject is not None else None
    reason = args.reject or None                    # `--reject "why"`; `human.review` hands it to the flow
    edit = {}                                       # `--edit` / `--edit-file`: a reviewer's changed value
    if args.edit is not None:
        edit = {"edit": args.edit, "edit_is_text": True}
    elif args.edit_file is not None:
        try:
            edit = {"edit": Path(args.edit_file).read_text(encoding="utf-8-sig").rstrip("\r\n"), "edit_is_text": True}
        except OSError as e:
            raise SystemExit(f"cannot read {args.edit_file}: {e}")
    if args.answer is not None:                     # `--answer VALUE`: for a pending human.ask
        edit.update(answer=args.answer, answer_is_text=True)
    opts = _run_options(args, manifest, Path.cwd(), rerun=args.rerun, decision=decision, reason=reason, **edit)
    tracer = _cli_tracer(args)
    try:
        outcome = resume_run(journal, args.run_id, loader, _provider(args, manifest), tracer, opts)
    except InvalidEdit as e:
        what = "answer" if args.answer is not None else "edit"
        raise SystemExit(f"{what} refused, the run is still waiting: {e}")
    return _report(outcome, tracer, journaled=True, streamed=args.stream)


def _stored_loader(run):
    def loader(source: str):
        unit = compile_stored(source, run["file_path"], parse=_parse)
        if unit.errors:
            raise SystemExit("the stored source has errors:\n\n" + "\n\n".join(unit.render(d) for d in unit.errors))
        return unit.chk
    return loader


def _known_run(journal, run_id):
    run = journal.get_run(run_id)
    if run is None:
        known = [r["run_id"] for r in journal.list_runs()]
        near = difflib.get_close_matches(run_id, known, n=1)
        raise SystemExit(f"no run `{run_id}` in {journal.path}" + (f". Did you mean `{near[0]}`?" if near else ""))
    return run


# ---------------------------------------------------------------- signal / cancel
def cmd_signal(args) -> int:
    manifest = _manifest(Path.cwd())
    journal = _open_journal(args, manifest, must_exist=True)
    run = _known_run(journal, args.run_id)
    chk = _stored_loader(run)(run["source"])
    decl = chk.events.get(args.event)
    text = args.value
    if args.value_file is not None:
        try:
            text = Path(args.value_file).read_text(encoding="utf-8-sig").rstrip("\r\n")
        except OSError as e:
            raise SystemExit(f"cannot read {args.value_file}: {e}")
    value = None
    if decl is not None and text is not None:
        try:
            value = EditType(chk.tenv, variants_to_json(decl.type)).from_text(text)
        except ValidationError as e:
            raise SystemExit(f"event not sent: {e}")
    try:
        waiting = deliver_event(journal, args.run_id, chk, args.event, value)
    except InvalidEdit as e:
        raise SystemExit(f"event not sent: {e}")
    if not waiting:
        print(f"event `{args.event}` kept for run {args.run_id}; it takes it when it waits for it", file=sys.stderr)
        return 0
    opts = _run_options(args, manifest, Path.cwd(), decision_source="cli:signal")
    tracer = Tracer(enabled=not args.quiet, prompts=args.prompts)
    outcome = resume_run(journal, args.run_id, _stored_loader(run), _provider(args, manifest), tracer, opts)
    return _report(outcome, tracer, journaled=True)


def cmd_cancel(args) -> int:
    journal = _open_journal(args, _manifest(Path.cwd()), must_exist=True)
    run = _known_run(journal, args.run_id)
    if not cancel_run(journal, args.run_id):
        raise SystemExit(f"run {args.run_id} has already ended ({run['status']})")
    print(f"cancelled run {args.run_id}" + ("; it stops at its next step" if run["status"] == "running" else ""))
    return 0


# ---------------------------------------------------------------- runs / show
def _when(ts: float) -> str:
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")


def cmd_runs(args) -> int:
    journal = _open_journal(args, _manifest(Path.cwd()), must_exist=True)
    rows = journal.list_runs(thread=args.thread)
    if not rows:
        print(f"no runs in thread `{args.thread}`" if args.thread else "no runs yet")
    for r in rows:
        thread = f"  thread={r['thread']}" if r["thread"] else ""
        print(f"{r['run_id']}  {r['status']:<11} {r['flow']:<16} {_when(r['created'])}  {r['file_path'] or ''}{thread}")
    return 0


# ---------------------------------------------------------------- threads
def cmd_threads(args) -> int:
    manifest = _manifest(Path.cwd())
    journal = _open_journal(args, manifest, must_exist=True)
    if args.action == "expire":
        return _expire_threads(args, manifest, journal)
    if args.action == "list":
        rows = journal.list_threads()
        if not rows:
            print("no threads yet (start a run with --thread ID)")
        for t in rows:
            held = ", ".join(t["agents"] + [f"thread.{s}" for s in t["state"]])
            print(f"{t['thread']:<24} {_plural(t['runs'], 'run'):<8} {_plural(t['exchanges'], 'exchange'):<14} "
                  f"{_when(t['last']) if t['last'] else '':<20} {held}")
        return 0
    if not args.thread:
        raise SystemExit(f"`{_prog()} threads {args.action}` needs a thread id")
    if args.action == "show":
        rows = [] if args.state and not args.agent else journal.thread_exchanges(args.thread, args.agent)
        states = [] if args.agent and not args.state else \
            [s for s in journal.thread_state(args.thread) if not args.state or s["name"] == args.state]
        if not rows and not states:
            print(f"thread `{args.thread}` remembers nothing" + (f" for agent `{args.agent}`" if args.agent else "")
                  + (f" in state `{args.state}`" if args.state else ""))
        for s in states:
            by = f"{s['run_id']} step {s['step']}" if s["run_id"] else s["source"]
            print(f"{_when(s['ts'])}  thread.{s['name']}  ({by})")
            print(f"  = {short(s['value'], 200)}")
        for e in rows:
            print(f"{_when(e['ts'])}  {e['agent']}  ({e['run_id']} step {e['step']})")
            print(f"  asked:    {short(e['question'], 200)}")
            print(f"  answered: {short(e['answer'], 200)}")
        return 0
    exchanges, values = journal.clear_thread(args.thread, args.agent, args.state)       # clear
    parts = [f"agent `{args.agent}`"] if args.agent else []
    parts += [f"state `{args.state}`"] if args.state else []
    what = f"{' and '.join(parts)} in thread `{args.thread}`" if parts else f"thread `{args.thread}`"
    print(f"forgot {_plural(exchanges, 'exchange')} and {_plural(values, 'state value')} of {what}; its runs stay "
          f"in the journal")
    return 0


def _expire_threads(args, manifest, journal) -> int:
    from ganymede_flow.budget import wait_seconds
    if args.idle:
        try:
            idle, said = wait_seconds(args.idle), args.idle
        except ValueError as e:
            raise SystemExit(f"error: --idle: {e}")
    elif manifest is not None and manifest.thread_ttl:
        idle, said = manifest.thread_ttl, "run.thread_ttl"
    else:
        raise SystemExit('error: say how long a thread may be idle: --idle 30d, or thread_ttl = "30d" under [run] '
                         "in ganymede.toml")
    if args.dry_run:
        idle_now = journal.idle_threads(idle)
        for t in idle_now:
            print(t)
        print(f"{_plural(len(idle_now), 'thread')} idle for longer than {said} would be forgotten")
        return 0
    gone = journal.expire_threads(idle)
    for t, n in gone.items():
        print(f"{t}  ({_plural(n, 'thing')} remembered)")
    print(f"forgot {_plural(len(gone), 'thread')} idle for longer than {said}; their runs stay in the journal")
    return 0


def _show_prompt(chk, row: dict) -> None:
    """An agent step's prompt, rendered again from the run's stored source and the step's input."""
    from ganymede_flow.effects import render_prompt
    text, why = None, "the run's stored source does not check"
    if chk is not None:
        agent = chk.callables.get(row["name"])
        why = "not an agent with a prompt in the run's source"
        try:
            if agent is not None and agent.prompt is not None and row["input"]:
                text = render_prompt(agent, loads(row["input"]))
        except Exception as e:  # noqa: BLE001  (showing a run never fails on one step)
            why = str(e)
    if text is None:
        print(f"        (prompt not shown: {why})")
        return
    for line in text.splitlines() or [""]:
        print(f"        │ {line}")


def cmd_show(args) -> int:
    journal = _open_journal(args, _manifest(Path.cwd()), must_exist=True)
    run = journal.get_run(args.run_id)
    if run is None:
        known = [r["run_id"] for r in journal.list_runs()]
        near = difflib.get_close_matches(args.run_id, known, n=1)
        raise SystemExit(f"no run `{args.run_id}` in {journal.path}" + (f". Did you mean `{near[0]}`?" if near else ""))
    print(f"{run['run_id']}  flow={run['flow']}  status={run['status']}  started={_when(run['created'])}")
    print(f"args:   {short(loads(run['args']), 100)}")
    print(f"engine: ganymede-flow {run['engine_version']}, language {run['language']}")
    if run.get("thread"):
        print(f"thread: {run['thread']}")
    if run["error"]:
        print(f"note:   {run['error']}")
    if run["result"]:
        print(f"result: {short(loads(run['result']), 100)}")
    stored = None
    if args.prompts:
        unit = compile_stored(run["source"], run["file_path"] or None, parse=_parse)
        stored = None if unit.errors else unit.chk
    print(f"\n{'step':>7}  {'kind':<6} {'name':<16} {'status':<8} {'tokens':>12} {'cost':>9} {'ms':>7}")
    for r in journal.steps(args.run_id):
        tokens = f"{r['tokens_in']:,}→{r['tokens_out']:,}" if r["sub"] == 0 and r["kind"] == "agent" else ""
        if r["sub"] == 0:
            cost = fmt_cost(r["cost"]) if r.get("cost") else ""
            print(f"{r['step']:>7}  {r['kind']:<6} {r['name']:<16} {r['status']:<8} {tokens:>12} {cost:>9} "
                  f"{r['duration_ms'] or 0:>7}")
        else:
            print(f"         └ tool {r['name']:<12} {r['status']:<8} {short(loads(r['input']), 40)}")
        if r["status"] in ("error", "breach", "caught") and r["error"]:
            text = r["error"]
            if r["status"] in ("breach", "caught"):
                try:
                    rec = json.loads(text)
                    text = (f"caught by try ({rec['kind']}): " if r["status"] == "caught" else "") + rec["message"]
                except (ValueError, KeyError, TypeError):
                    pass
            print(f"        ! {text[:110]}")
        if args.prompts and r["sub"] == 0 and r["kind"] == "agent":
            _show_prompt(stored, r)
        if r["sub"] == 0 and r["kind"] == "human" and r["status"] == "ok":
            decision = loads(r["output"]) or {}
            if decision.get("reason"):
                print(f"        reason: {short(decision['reason'], 100)}")
    return 0


# ---------------------------------------------------------------- journal
def cmd_journal(args) -> int:
    manifest = _manifest(Path.cwd())
    _, env = _journal_key(manifest)
    if args.action == "keygen":
        print(new_key())
        print(f"Keep it somewhere safe, apart from the journal, and set it as {env}. Runs encrypted with it cannot "
              f"be read or resumed without it.", file=sys.stderr)
        return 0
    if not os.environ.get(env):
        raise SystemExit(f"error: set {env} to the journal key first (make one with `{_prog()} journal keygen`)")
    if args.action == "rekey":
        old_env = f"{env}_OLD"
        old = os.environ.get(old_env)
        if not old:
            raise SystemExit(f"error: set {old_env} to the key the journal is encrypted with now, and {env} to the "
                             f"new one (make it with `{_prog()} journal keygen`)")
        journal = _open_journal(args, manifest, must_exist=True)
        n = journal.rekey(old, old_env)
        print(f"re-encrypted {_plural(n, 'value')} in {journal.path} with the key in {env}; the old key no longer "
              f"opens it, so unset {old_env}")
        return 0
    journal = _open_journal(args, manifest, must_exist=True)
    n = journal.encrypt_all()
    print(f"encrypted {_plural(n, 'value')} in {journal.path}; "
          f"{_plural(journal.encrypted_runs(), 'run')} now need {env} to be read")
    return 0


# ---------------------------------------------------------------- estimate
def cmd_estimate(args) -> int:
    path = Path(args.file)
    manifest = _manifest(path.resolve().parent)
    unit = _load(path)
    if unit is None:
        return 1
    program, chk = unit.program, unit.chk
    errors = unit.errors
    for d in errors:
        print(unit.render(d))
        print()
    if errors:
        print("fix the errors above first (see `check`)", file=sys.stderr)
        return 1
    flows = [d for d in program.decls if isinstance(d, N.FlowDecl) and (args.flow or unit.owns(d))]
    if args.flow:
        names = [f.name for f in flows]
        flows = [f for f in flows if f.name == args.flow]
        if not flows:
            near = difflib.get_close_matches(args.flow, names, n=1)
            raise SystemExit(f"no flow named `{args.flow}`." + (f" Did you mean `{near[0]}`?" if near else "")
                             + f" Flows in this file: {', '.join(names) or '(none)'}")
    if not flows:
        print("no flows in this file")
        return 0
    est = _estimator(chk, manifest, args.model)
    for i, f in enumerate(flows):
        if i:
            print()
        print(format_estimate(chk, est, f))
    return 0


# ---------------------------------------------------------------- test
def _test_options(manifest, path: Path) -> dict:
    here = path.resolve().parent
    return {"prices": manifest.prices if manifest else None, "host": _host_settings(manifest, here),
            "base_dirs": (manifest.host_dirs() if manifest else []) + [here, here.parent, Path.cwd()],
            "capabilities": manifest.capabilities if manifest else None,
            "max_parallel": manifest.run_limits.get("max_parallel") if manifest else None}


def cmd_test(args) -> int:
    from ganymede_flow.testing import run_unit, tests_of
    named = bool(args.files)
    files = [Path(f) for f in args.files]
    if not files:
        manifest = _manifest(Path.cwd())
        files = flow_files(manifest.root if manifest else Path.cwd())
    passed = failed = broken = 0

    def show(r) -> None:
        if r.passed:
            if not args.quiet:
                print(f"  ✓ {r.name}  ({r.ms} ms)")
        else:
            print(f"  ✗ {r.name}  ({r.file}:{r.line})")
            for line in r.message.splitlines() or ["(no message)"]:
                print(f"      {line}")

    for path in files:
        unit = _load(path, out=sys.stderr)
        if unit is None:
            broken += 1
            continue
        if unit.errors:
            if named or tests_of(unit):                 # a file without tests may be broken: not this command's
                for d in unit.errors:
                    print(unit.render(d) + "\n", file=sys.stderr)
                print(f"not testing {path}: fix the errors above first (see `check`)", file=sys.stderr)
                broken += 1
            continue
        if not tests_of(unit, args.k):
            continue
        print(f"── {path}")
        for r in run_unit(unit, name=args.k, file=str(path), on_result=show,
                          **_test_options(_manifest(path.resolve().parent), path)):
            passed, failed = passed + r.passed, failed + (not r.passed)
    if passed + failed == 0 and not broken:
        print("no tests found" + (f" matching `{args.k}`" if args.k else ""))
        return 0
    print(f"\n{_plural(passed, 'test')} passed, {failed} failed"
          + (f", {_plural(broken, 'file')} not checked" if broken else ""))
    return 1 if failed or broken else 0


# ---------------------------------------------------------------- eval
def cmd_eval(args) -> int:
    from ganymede_flow.evals import (EvalError, check_budget, check_repeat, check_scorers, load_baseline,
                                     load_cases, parse_usd, run_eval)
    path = Path(args.file)
    manifest = _manifest(path.resolve().parent)
    unit = _load(path, out=sys.stderr)
    if unit is None:
        return 1
    if unit.errors:
        for d in unit.errors:
            print(unit.render(d) + "\n", file=sys.stderr)
        print("not running: fix the errors above first (see `check`)", file=sys.stderr)
        return 1
    chk = unit.chk
    flow, scorers = chk.callables.get(args.flow), [chk.callables.get(s) for s in args.score]
    for name, decl, what in ((args.flow, flow, "flow"), *((s, d, "scorer") for s, d in zip(args.score, scorers))):
        if not isinstance(decl, N.FlowDecl):
            names = [d.name for d in unit.program.decls if isinstance(d, N.FlowDecl)]
            near = difflib.get_close_matches(name, names, n=1)
            raise SystemExit(f"no flow named `{name}` (the {what})." + (f" Did you mean `{near[0]}`?" if near else "")
                             + f" Flows in this file: {', '.join(names) or '(none)'}")
    try:
        check_scorers(scorers)
        check_repeat(args.repeat)
        cases = load_cases(args.cases)
        worst = check_budget(_estimator(chk, manifest, args.model), flow, scorers, len(cases),
                             None if args.budget is None else parse_usd(args.budget), args.repeat)
        baseline = load_baseline(args.baseline) if args.baseline else None
    except EvalError as e:
        raise SystemExit(f"error: {e}")
    provider = _provider(args, manifest)                 # refuses early without model access
    mock = args.mock
    fresh = (lambda: MockProvider.from_file(mock)) if mock else (lambda: provider)   # noqa: E731
    journal = _open_journal(args, manifest)
    here = path.resolve().parent
    base_dirs = (manifest.host_dirs() if manifest else []) + [here, here.parent, Path.cwd()]
    several, repeat = len(scorers) > 1, args.repeat
    print(f"eval {args.flow} × {_plural(len(cases), 'case')}"
          + (f" × {repeat} runs" if repeat > 1 else "") + f", scored by {', '.join(args.score)}"
          + (f" (worst case {fmt_cost(int(worst * 1_000_000))})" if worst is not None else ""), file=sys.stderr)

    def show(c) -> None:
        if args.quiet and c.status == "done":
            return
        mark = "✓" if c.status == "done" else "✗"
        detail = "  " + " · ".join(f"{s} {v:.2f}" for s, v in c.scores.items()) if several else ""
        spread = f" ±{c.spread:.2f}" if repeat > 1 else ""
        print(f"  {mark} line {c.index:<4} {c.score:.2f}{spread}{detail}" + (f"  {c.message}" if c.message else ""))

    try:
        result = run_eval(journal, chk, flow, scorers, cases, source=unit.stored, file_path=path,
                          base_dirs=base_dirs, provider=fresh, opts=_run_options(args, manifest, here),
                          baseline=baseline, repeat=repeat, on_case=show)
    except EvalError as e:
        raise SystemExit(f"error: {e}")
    cost = f" · {fmt_cost(int(result.cost_usd * 1_000_000))}" if result.cost_usd is not None else ""
    runs = f" ({repeat} runs each)" if repeat > 1 else ""
    print(f"\nmean score {result.mean:.3f} over {_plural(len(result.cases), 'case')}{runs} · "
          f"{_plural(result.failures, 'failure')}{cost}")
    if several or repeat > 1:
        for s in result.scorers:
            print(f"  {s:<16} {result.means[s]:.3f}" + (f"  spread ±{result.spread[s]:.3f}" if repeat > 1 else ""))
    worse = False
    if baseline is not None:
        delta = result.mean - baseline["mean"]
        worse = delta < -1e-9
        print(f"baseline {baseline['mean']:.3f} ({delta:+.3f})")
        for s, before in baseline["means"].items():
            if several and s in result.means:
                print(f"  {s:<16} {before:.3f} → {result.means[s]:.3f} ({result.means[s] - before:+.3f})")
        for index, before, after in result.changes():
            print(f"  line {index}: {before:.2f} → {after:.2f}")
    if args.out:
        result.save(args.out)
        print(f"saved to {args.out}", file=sys.stderr)
    return 1 if worse else 0


# ---------------------------------------------------------------- serve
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


def cmd_serve(args) -> int:
    root = Path(args.path).resolve()
    manifest = _manifest(root)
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
                             f"`{_prog()} doctor` shows what is missing.")
        factory = lambda: build_provider(providers)                   # noqa: E731

    journal = _open_journal(args, manifest)
    service = Service(root, journal, manifest, provider_factory=factory, host_settings=_host_settings(manifest, root),
                      config=cfg, parse_fn=_parse)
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
    print(f"gmd serve: http://{host}:{bound}  ({_plural(n_flows, 'flow')}, {_plural(len(cfg.hooks), 'hook')}, "
          f"{_plural(len(cfg.schedules), 'schedule')}, up to {cfg.max_concurrent_runs} runs at once)", file=sys.stderr)
    if recovered:
        print(f"{_plural(len(recovered), 'run')} left in progress by a previous process "
              f"{'resumed' if cfg.resume_interrupted else 'marked interrupted'}: {', '.join(recovered)}", file=sys.stderr)
    if not loopback:
        print("warning: this address is not loopback and there is no TLS here; put a reverse proxy in front",
              file=sys.stderr)
    token_file = None
    if generated is not None:
        token_file = _write_admin_token(root, generated)
        print(f"admin token generated for this run, in {token_file} (removed on shutdown; set {cfg.token_env} to "
              f"choose your own)", file=sys.stderr)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nshutting down (running runs stay resumable)...", file=sys.stderr)
    finally:
        stop.set()
        server.server_close()
        if token_file is not None:
            token_file.unlink(missing_ok=True)
        service.shutdown()
    return 0


# ---------------------------------------------------------------- lsp
def cmd_lsp(args) -> int:
    from .lsp import main as lsp_main
    return lsp_main()


# ---------------------------------------------------------------- main
def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="gmd", description="ganymede-flow: typed agent workflows that can pause and resume.")
    ap.add_argument("--version", action="version", version=VERSION_LINE)
    sub = ap.add_subparsers(dest="cmd", required=True, metavar="command")

    def journal_opt(p):
        p.add_argument("--journal", help=f"journal: a file, or a postgresql:// URL (default: GANYMEDE_JOURNAL, else ganymede.toml, else {DEFAULT_JOURNAL})")

    n = sub.add_parser("new", help="create a project that runs with just an API key (or --mock)")
    n.add_argument("path")
    n.add_argument("--name", help="project name (default: the folder name)")
    n.set_defaults(fn=cmd_new)

    d = sub.add_parser("doctor", help="check your setup and say how to fix what is missing")
    d.add_argument("path", nargs="?", default=".", help="project folder (default: current)")
    d.set_defaults(fn=cmd_doctor)

    c = sub.add_parser("check", help="statically check .gmd files (default: every one in the project)")
    c.add_argument("files", nargs="*")
    c.set_defaults(fn=cmd_check)

    ts = sub.add_parser("test", help="run the `test` declarations of .gmd files (default: every one in the project)")
    ts.add_argument("files", nargs="*")
    ts.add_argument("-k", metavar="NAME", help="only the tests whose name contains NAME")
    ts.add_argument("--quiet", action="store_true", help="show only the tests that fail")
    ts.set_defaults(fn=cmd_test)

    ev = sub.add_parser("eval", help="run a flow over a JSONL file of cases and score each result")
    ev.add_argument("file")
    ev.add_argument("flow", help="the flow to evaluate")
    ev.add_argument("--cases", required=True, metavar="FILE",
                    help="JSONL: one JSON object per line, its keys naming the flow's parameters")
    ev.add_argument("--score", required=True, metavar="FLOW", action="append",
                    help="a flow returning Float in 0.0..1.0; it gets the case's fields and `result` by name "
                         "(repeat --score to score with several)")
    ev.add_argument("--repeat", type=int, default=1, metavar="N",
                    help="run each case N times, to see how much its score varies (default 1)")
    ev.add_argument("--budget", metavar="USD", help="do not start if the worst case could cost more (e.g. $5)")
    ev.add_argument("--baseline", metavar="FILE", help="an earlier --out to compare with (exit 1 if the mean drops)")
    ev.add_argument("--out", metavar="FILE", help="save the scores (JSON), to compare later with --baseline")
    ev.add_argument("--mock", metavar="FILE", help="scripted agent responses instead of calling a model")
    ev.add_argument("--model", help="override the model for every agent")
    ev.add_argument("--quiet", action="store_true", help="show only the cases that fail")
    journal_opt(ev)
    ev.set_defaults(fn=cmd_eval)

    ls = sub.add_parser("lsp", help="language server for editors (speaks LSP on stdin/stdout)")
    ls.set_defaults(fn=cmd_lsp)

    sv = sub.add_parser("serve", help="run an HTTP API, webhooks and schedules for this project")
    sv.add_argument("path", nargs="?", default=".", help="project folder (default: current)")
    sv.add_argument("--host", help="address to bind (default: from ganymede.toml, else 127.0.0.1)")
    sv.add_argument("--port", type=int, help="port (default: from ganymede.toml, else 8787; 0 picks a free one)")
    sv.add_argument("--mock", metavar="FILE", help="scripted agent responses instead of calling a model")
    sv.add_argument("--no-auth", action="store_true", help="no bearer token (loopback only; for local experiments)")
    journal_opt(sv)
    sv.set_defaults(fn=cmd_serve)

    e = sub.add_parser("estimate", help="worst-case calls, tokens, cost and time of a flow (static, no API calls)")
    e.add_argument("file")
    e.add_argument("flow", nargs="?", help="flow name (default: every flow in the file)")
    e.add_argument("--model", help="price every agent as if it used this model")
    e.set_defaults(fn=cmd_estimate)

    r = sub.add_parser("run", help="execute a flow (journaled, so it can be resumed)")
    r.add_argument("file")
    r.add_argument("flow", help="name of the flow to run")
    r.add_argument("args", nargs="*", help="flow arguments in order (Text as-is, other types as JSON)")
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
    r.set_defaults(fn=cmd_run)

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
    s.set_defaults(fn=cmd_resume)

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
    sg.set_defaults(fn=cmd_signal)

    cn = sub.add_parser("cancel", help="cancel a run for good (it stops at its next step)")
    cn.add_argument("run_id")
    journal_opt(cn)
    cn.set_defaults(fn=cmd_cancel)

    l = sub.add_parser("runs", help="list runs")
    l.add_argument("--thread", metavar="ID", help="only the runs of this thread")
    journal_opt(l)
    l.set_defaults(fn=cmd_runs)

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
    t.set_defaults(fn=cmd_threads)

    w = sub.add_parser("show", help="show one run and its journal")
    w.add_argument("run_id")
    w.add_argument("--prompts", action="store_true", help="also show the prompt each agent step was sent")
    journal_opt(w)
    w.set_defaults(fn=cmd_show)

    j = sub.add_parser("journal", help="journal encryption: make a key, encrypt older runs, or change the key")
    j.add_argument("action", choices=["keygen", "encrypt", "rekey"],
                   help="keygen: print a new random key; encrypt: encrypt every run still stored in plain text; "
                        "rekey: re-encrypt everything with the key in GANYMEDE_JOURNAL_KEY, opening it with the "
                        "one in GANYMEDE_JOURNAL_KEY_OLD")
    journal_opt(j)
    j.set_defaults(fn=cmd_journal)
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
