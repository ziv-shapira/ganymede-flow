"""`gmd runs`, `gmd threads` and `gmd show`: inspecting the journal."""
import difflib
import json
from pathlib import Path

from .. import cli
from ganymede_flow.budget import fmt_cost
from ganymede_flow.journal import loads
from ganymede_flow.modules import compile_stored
from ganymede_flow.values import short


def cmd_runs(args) -> int:
    journal = cli._open_journal(args, cli._manifest(Path.cwd()), must_exist=True)
    rows = journal.list_runs(thread=args.thread)
    if not rows:
        print(f"no runs in thread `{args.thread}`" if args.thread else "no runs yet")
    for r in rows:
        thread = f"  thread={r['thread']}" if r["thread"] else ""
        print(f"{r['run_id']}  {r['status']:<11} {r['flow']:<16} {cli._when(r['created'])}  {r['file_path'] or ''}{thread}")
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
        print(f"{cli._plural(len(idle_now), 'thread')} idle for longer than {said} would be forgotten")
        return 0
    gone = journal.expire_threads(idle)
    for t, n in gone.items():
        print(f"{t}  ({cli._plural(n, 'thing')} remembered)")
    print(f"forgot {cli._plural(len(gone), 'thread')} idle for longer than {said}; their runs stay in the journal")
    return 0


def cmd_threads(args) -> int:
    manifest = cli._manifest(Path.cwd())
    journal = cli._open_journal(args, manifest, must_exist=True)
    if args.action == "expire":
        return _expire_threads(args, manifest, journal)
    if args.action == "list":
        rows = journal.list_threads()
        if not rows:
            print("no threads yet (start a run with --thread ID)")
        for t in rows:
            held = ", ".join(t["agents"] + [f"thread.{s}" for s in t["state"]])
            print(f"{t['thread']:<24} {cli._plural(t['runs'], 'run'):<8} {cli._plural(t['exchanges'], 'exchange'):<14} "
                  f"{cli._when(t['last']) if t['last'] else '':<20} {held}")
        return 0
    if not args.thread:
        raise SystemExit(f"`{cli._prog()} threads {args.action}` needs a thread id")
    if args.action == "show":
        rows = [] if args.state and not args.agent else journal.thread_exchanges(args.thread, args.agent)
        states = [] if args.agent and not args.state else \
            [s for s in journal.thread_state(args.thread) if not args.state or s["name"] == args.state]
        if not rows and not states:
            print(f"thread `{args.thread}` remembers nothing" + (f" for agent `{args.agent}`" if args.agent else "")
                  + (f" in state `{args.state}`" if args.state else ""))
        for s in states:
            by = f"{s['run_id']} step {s['step']}" if s["run_id"] else s["source"]
            print(f"{cli._when(s['ts'])}  thread.{s['name']}  ({by})")
            print(f"  = {short(s['value'], 200)}")
        for e in rows:
            print(f"{cli._when(e['ts'])}  {e['agent']}  ({e['run_id']} step {e['step']})")
            print(f"  asked:    {short(e['question'], 200)}")
            print(f"  answered: {short(e['answer'], 200)}")
        return 0
    exchanges, values = journal.clear_thread(args.thread, args.agent, args.state)       # clear
    parts = [f"agent `{args.agent}`"] if args.agent else []
    parts += [f"state `{args.state}`"] if args.state else []
    what = f"{' and '.join(parts)} in thread `{args.thread}`" if parts else f"thread `{args.thread}`"
    print(f"forgot {cli._plural(exchanges, 'exchange')} and {cli._plural(values, 'state value')} of {what}; its runs stay "
          f"in the journal")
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
    journal = cli._open_journal(args, cli._manifest(Path.cwd()), must_exist=True)
    run = journal.get_run(args.run_id)
    if run is None:
        known = [r["run_id"] for r in journal.list_runs()]
        near = difflib.get_close_matches(args.run_id, known, n=1)
        raise SystemExit(f"no run `{args.run_id}` in {journal.path}" + (f". Did you mean `{near[0]}`?" if near else ""))
    print(f"{run['run_id']}  flow={run['flow']}  status={run['status']}  started={cli._when(run['created'])}")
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
        unit = compile_stored(run["source"], run["file_path"] or None, parse=cli._parse)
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
