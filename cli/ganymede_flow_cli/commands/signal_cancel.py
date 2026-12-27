"""`gmd signal` and `gmd cancel`."""
import difflib
import sys
from pathlib import Path

from .. import cli
from ganymede_flow.errors import InvalidEdit, RunBusy
from ganymede_flow.runner import cancel_run, deliver_event, resume_run
from ganymede_flow.trace import Tracer
from ganymede_flow.typeops import EditType, ValidationError, variants_to_json


def _known_run(journal, run_id):
    run = journal.get_run(run_id)
    if run is None:
        known = [r["run_id"] for r in journal.list_runs()]
        near = difflib.get_close_matches(run_id, known, n=1)
        raise SystemExit(f"no run `{run_id}` in {journal.path}" + (f". Did you mean `{near[0]}`?" if near else ""))
    return run


def cmd_signal(args) -> int:
    manifest = cli._manifest(Path.cwd())
    journal = cli._open_journal(args, manifest, must_exist=True)
    run = _known_run(journal, args.run_id)
    chk = cli._stored_loader(run)(run["source"])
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
    opts = cli._run_options(args, manifest, Path.cwd(), decision_source="cli:signal")
    tracer = Tracer(enabled=not args.quiet, prompts=args.prompts)
    try:
        outcome = resume_run(journal, args.run_id, cli._stored_loader(run), cli._provider(args, manifest), tracer, opts)
    except RunBusy as e:                            # the event is kept: whoever works on the run takes it
        print(f"event `{args.event}` kept for run {args.run_id}; {e}", file=sys.stderr)
        return 0
    return cli._report(outcome, tracer, journaled=True, again=cli._same_options(args))


def cmd_cancel(args) -> int:
    journal = cli._open_journal(args, cli._manifest(Path.cwd()), must_exist=True)
    run = _known_run(journal, args.run_id)
    if not cancel_run(journal, args.run_id):
        raise SystemExit(f"run {args.run_id} has already ended ({run['status']})")
    print(f"cancelled run {args.run_id}" + ("; it stops at its next step" if run["status"] == "running" else ""))
    return 0
