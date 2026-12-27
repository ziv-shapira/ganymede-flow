"""`gmd run` and `gmd resume`."""
import difflib
import json
import sys
from pathlib import Path

from .. import cli
from ganymede_flow import nodes as N
from ganymede_flow.errors import InvalidEdit, RunBusy
from ganymede_flow.estimate import budget_diagnostics, missing_prices
from ganymede_flow.journal import ThreadError
from ganymede_flow.modules import compile_file, compile_stored
from ganymede_flow.project import tool_base_dirs
from ganymede_flow.runner import require_thread, resume_run, start_run
from ganymede_flow.trace import Tracer
from ganymede_flow.typeops import TypeEnv, ValidationError


def _coerce_args(flow: N.FlowDecl, raw: list, tenv: TypeEnv) -> dict:
    if len(raw) != len(flow.params):
        sig = ", ".join(p.name for p in flow.params) or "no arguments"
        raise SystemExit(f"flow `{flow.name}` takes {cli._plural(len(flow.params), 'argument')} ({sig}), got {len(raw)}")
    out = {}
    for p, s in zip(flow.params, raw):
        if tenv.is_text(p.type):
            try:
                out[p.name] = tenv.validate(p.type, s)          # the text as typed, within the type's limits
            except ValidationError as e:
                raise SystemExit(f"argument `{p.name}`: {e}")
            continue
        if s.startswith("@"):                     # `@tickets.json`: the JSON is in a file (JSON never starts with @)
            try:
                s = Path(s[1:]).read_text(encoding="utf-8-sig")
            except OSError as e:
                raise SystemExit(f"argument `{p.name}`: cannot read {s[1:]}: {e.strerror or e}")
        try:
            out[p.name] = tenv.validate(p.type, json.loads(s))
        except (ValueError, ValidationError) as e:
            raise SystemExit(f"argument `{p.name}` must be JSON matching its type: {e}")
    return out


def _cli_tracer(args) -> Tracer:
    """The trace on stderr; with --stream, also every event as a JSON line on stdout."""
    tracer = Tracer(enabled=not args.quiet, prompts=args.prompts)
    if getattr(args, "stream", False):
        def line(event: dict) -> None:
            sys.stdout.write(json.dumps(event, ensure_ascii=False) + "\n")
            sys.stdout.flush()
        tracer.listeners.append(line)
    return tracer


def cmd_run(args) -> int:
    path = Path(args.file)
    manifest = cli._manifest(path.resolve().parent)
    unit = cli._load(path, out=sys.stderr)
    if unit is None:
        return 1
    program, chk, diags = unit.program, unit.chk, unit.diagnostics
    if not any(d.is_error for d in diags):
        diags = diags + [d for d in budget_diagnostics(chk, cli._estimator(chk, manifest, args.model))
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
    provider = cli._provider(args, manifest)

    journal = cli._open_journal(args, manifest)
    tracer = _cli_tracer(args)
    base_dirs = tool_base_dirs(manifest, path, manifest.root if manifest else Path.cwd())
    opts = cli._run_options(args, manifest, path.resolve().parent, thread=args.thread)
    outcome = start_run(journal, chk, flow, values, unit.stored, path, base_dirs, provider, tracer, opts)
    return cli._report(outcome, tracer, journaled=not args.no_journal, streamed=args.stream,
                       again=cli._same_options(args))


def cmd_resume(args) -> int:
    manifest = cli._manifest(Path.cwd())
    journal = cli._open_journal(args, manifest, must_exist=True)
    run = journal.get_run(args.run_id)
    if run is None:
        known = [r["run_id"] for r in journal.list_runs()]
        near = difflib.get_close_matches(args.run_id, known, n=1)
        raise SystemExit(f"no run `{args.run_id}` in {journal.path}" + (f". Did you mean `{near[0]}`?" if near else ""))

    if run["file_path"] and Path(run["file_path"]).is_file():
        try:
            changed = compile_file(Path(run["file_path"]), parse=cli._parse).stored != run["source"]
        except OSError:
            changed = True
        if changed:
            print(f"note: {run['file_path']} (or a file it imports) changed since this run started; "
                  f"resuming with the version the run began with", file=sys.stderr)

    def loader(source: str):
        unit = compile_stored(source, run["file_path"], parse=cli._parse)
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
    opts = cli._run_options(args, manifest, Path.cwd(), rerun=args.rerun, decision=decision, reason=reason, **edit)
    tracer = _cli_tracer(args)
    try:
        outcome = resume_run(journal, args.run_id, loader, cli._provider(args, manifest), tracer, opts)
    except InvalidEdit as e:
        what = "answer" if args.answer is not None else "edit"
        raise SystemExit(f"{what} refused, the run is still waiting: {e}")
    except RunBusy as e:
        raise SystemExit(f"not resumed: {e}")
    return cli._report(outcome, tracer, journaled=True, streamed=args.stream, again=cli._same_options(args))
