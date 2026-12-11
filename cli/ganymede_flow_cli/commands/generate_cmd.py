"""`gmd generate` (experimental): build a project from a spec."""
import os
import re
import sys
from pathlib import Path

from .. import cli
from ganymede_flow.generate import GenerateError, brief, generate, load_spec


def _show_plan(plan: dict) -> None:
    print(f"\nPlan: {plan.get('summary', '')}")
    for item in plan.get("items", []):
        print(f"  {item.get('kind', ''):6} {item.get('name', '')}: {item.get('summary', '')}")
    print()


def _approver(yes: bool):
    def approve(plan: dict) -> bool:
        _show_plan(plan)
        if yes:
            return True
        if not sys.stdin.isatty():
            raise SystemExit("error: the plan needs your approval; run at a terminal, or pass --yes")
        try:
            return input("Write this project? [y/N] ").strip().lower() in ("y", "yes")
        except EOFError:
            raise SystemExit("error: the plan needs your approval; run at a terminal, or pass --yes") from None
    return approve


def cmd_generate(args) -> int:
    try:
        spec = load_spec(args.spec)
        if args.add:
            target = Path(args.path or ".")
        else:
            target = Path(args.path) if args.path else Path(re.sub(r"[ ]+", "-", spec.name))
        if args.brief:
            print(brief(spec, target, add=args.add), end="")
            return 0
        say = (lambda s: None) if args.quiet else (lambda s: print(f"… {s}", file=sys.stderr))
        done = generate(spec, target, approve=_approver(args.yes), mock=args.mock, attempts=args.max_attempts, say=say,
                        add=args.add)
    except GenerateError as e:
        raise SystemExit(f"error: {e}")
    p = cli._prog()
    print(f"{'added to' if args.add else 'generated'} {done.target}{os.sep}"
          + (f" after {done.repairs} repair{'' if done.repairs == 1 else 's'}" if done.repairs else ""))
    for rel in done.files:
        print(f"  {rel}")
    print(f"\nNext:\n  cd {done.target}\n  {p} check\n  {p} test\n"
          f"\n`gmd generate` is experimental: read {done.main} before you rely on it.")
    return 0
