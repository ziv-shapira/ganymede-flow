"""`gmd estimate`, `gmd test` and `gmd eval`: checking a flow before, or instead of, running it for real."""
import difflib
import sys
from pathlib import Path

from .. import cli
from ganymede_flow import nodes as N
from ganymede_flow.budget import fmt_cost
from ganymede_flow.doctor import flow_files
from ganymede_flow.estimate import format_estimate
from ganymede_flow.providers import MockProvider


def cmd_estimate(args) -> int:
    path = Path(args.file)
    manifest = cli._manifest(path.resolve().parent)
    unit = cli._load(path)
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
    est = cli._estimator(chk, manifest, args.model)
    for i, f in enumerate(flows):
        if i:
            print()
        print(format_estimate(chk, est, f))
    return 0


def _test_options(manifest, path: Path) -> dict:
    here = path.resolve().parent
    return {"prices": manifest.prices if manifest else None, "host": cli._host_settings(manifest, here),
            "base_dirs": (manifest.host_dirs() if manifest else []) + [here, here.parent, Path.cwd()],
            "capabilities": manifest.capabilities if manifest else None,
            "max_parallel": manifest.run_limits.get("max_parallel") if manifest else None}


def _show_arms(cov, quiet: bool) -> None:
    """Which `match` arms of the file its tests never ran. Advice only: it does not change the exit code."""
    if not cov.total or (quiet and not cov.missed):
        return
    if not cov.missed:
        print(f"  match arms: all {cov.total} reached")
        return
    print(f"  match arms: {cov.reached} of {cov.total} reached; no test reaches")
    for m in cov.missed:
        print(f"      {m.file}:{m.line}  {m.pattern}")


def cmd_test(args) -> int:
    from ganymede_flow.testing import arm_coverage, run_unit, tests_of
    named = bool(args.files)
    files = [Path(f) for f in args.files]
    if not files:
        manifest = cli._manifest(Path.cwd())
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
        unit = cli._load(path, out=sys.stderr)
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
        reached: set = set()
        for r in run_unit(unit, name=args.k, file=str(path), on_result=show, reached=reached,
                          **_test_options(cli._manifest(path.resolve().parent), path)):
            passed, failed = passed + r.passed, failed + (not r.passed)
        if not args.k:                                  # some of the tests would say little about the arms
            _show_arms(arm_coverage(unit, reached), args.quiet)
    if passed + failed == 0 and not broken:
        print("no tests found" + (f" matching `{args.k}`" if args.k else ""))
        return 0
    print(f"\n{cli._plural(passed, 'test')} passed, {failed} failed"
          + (f", {cli._plural(broken, 'file')} not checked" if broken else ""))
    return 1 if failed or broken else 0


def _case_name(index: int, case_id) -> str:
    return f"line {index}" + (f" ({case_id})" if case_id else "")


def _listed(names: list, most: int = 10) -> str:
    return ", ".join(names[:most]) + (f" and {len(names) - most} more" if len(names) > most else "")


def _print_comparison(result, max_drop=None) -> bool:
    """Print an eval against its baseline; True if it got worse: the overall mean dropped or, with `max_drop`, the
    overall mean or any scorer's dropped by more than that."""
    cmp = result.comparison
    dropped = {s for s, _, _ in result.regressions(max_drop)} if max_drop is not None else set()

    def mark(scorer) -> str:
        return f"  dropped more than {max_drop:g}" if scorer in dropped else ""

    delta = cmp.after - cmp.before
    if cmp.added or cmp.removed or cmp.added_scorers or cmp.removed_scorers:      # not the mean printed above
        print(f"baseline {cmp.before:.3f} → {cmp.after:.3f} ({delta:+.3f}) over what both evals have: "
              f"{cli._plural(len(cmp.cases), 'case')}" + (f", scored by {', '.join(cmp.means)}" if cmp.means else "")
              + mark(None))
    else:
        print(f"baseline {cmp.before:.3f} ({delta:+.3f}){mark(None)}")
    if len(result.scorers) > 1:
        for s, (before, after) in cmp.means.items():
            print(f"  {s:<16} {before:.3f} → {after:.3f} ({after - before:+.3f})"
                  + (f"  spread ±{result.spread[s]:.3f}" if result.repeat > 1 else "") + mark(s))
    if max_drop is not None and not cmp.means:
        print("  the baseline has no scores per scorer, so only the overall mean was checked: save a new one")
    for c, before, after in cmp.cases:
        if abs(before - after) > 1e-9:
            print(f"  {_case_name(c.index, c.id)}: {before:.2f} → {after:.2f}")
    for what, names in (("changed since the baseline (same id)", [_case_name(c.index, c.id) for c in cmp.changed]),
                        ("not in the baseline", [_case_name(c.index, c.id) for c in cmp.added]),
                        ("only in the baseline", [_case_name(c["index"], c["id"]) for c in cmp.removed]),
                        ("scorers not in the baseline", cmp.added_scorers),
                        ("scorers only in the baseline", cmp.removed_scorers)):
        if names:
            print(f"  {what}: {_listed(names)}")
    return delta < -1e-9 if max_drop is None else bool(dropped)


def cmd_eval(args) -> int:
    from ganymede_flow.evals import (EvalError, check_budget, check_max_drop, check_repeat, check_scorers,
                                     load_baseline, load_cases, parse_usd, run_eval)
    path = Path(args.file)
    manifest = cli._manifest(path.resolve().parent)
    unit = cli._load(path, out=sys.stderr)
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
        if args.max_drop is not None:
            check_max_drop(args.max_drop)
            if not args.baseline:
                raise EvalError("--max-drop needs a --baseline to have dropped from")
        cases = load_cases(args.cases)
        worst = check_budget(cli._estimator(chk, manifest, args.model), flow, scorers, len(cases),
                             None if args.budget is None else parse_usd(args.budget), args.repeat)
        baseline = load_baseline(args.baseline) if args.baseline else None
    except EvalError as e:
        raise SystemExit(f"error: {e}")
    provider = cli._provider(args, manifest)                 # refuses early without model access
    mock = args.mock
    fresh = (lambda: MockProvider.from_file(mock)) if mock else (lambda: provider)   # noqa: E731
    journal = cli._open_journal(args, manifest)
    here = path.resolve().parent
    base_dirs = (manifest.host_dirs() if manifest else []) + [here, here.parent, Path.cwd()]
    several, repeat = len(scorers) > 1, args.repeat
    print(f"eval {args.flow} × {cli._plural(len(cases), 'case')}"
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
                          base_dirs=base_dirs, provider=fresh, opts=cli._run_options(args, manifest, here),
                          baseline=baseline, repeat=repeat, on_case=show, real=args.real)
    except EvalError as e:
        raise SystemExit(f"error: {e}")
    cost = f" · {fmt_cost(int(result.cost_usd * 1_000_000))}" if result.cost_usd is not None else ""
    runs = f" ({repeat} runs each)" if repeat > 1 else ""
    print(f"\nmean score {result.mean:.3f} over {cli._plural(len(result.cases), 'case')}{runs} · "
          f"{cli._plural(result.failures, 'failure')}{cost}")
    if several or repeat > 1:
        for s in result.scorers:
            print(f"  {s:<16} {result.means[s]:.3f}" + (f"  spread ±{result.spread[s]:.3f}" if repeat > 1 else ""))
    worse = False
    if baseline is not None:
        worse = _print_comparison(result, args.max_drop)
    if args.out:
        result.save(args.out)
        print(f"saved to {args.out}", file=sys.stderr)
    return 1 if worse else 0
