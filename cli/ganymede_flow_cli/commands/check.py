"""`gmd check`."""
import sys
from pathlib import Path

from .. import cli
from ganymede_flow import nodes as N
from ganymede_flow.doctor import flow_files
from ganymede_flow.estimate import budget_diagnostics

CAP_CODES = {"E031", "E032", "E033", "E034", "E063"}


def _check_file(path: Path) -> int:
    unit = cli._load(path)
    if unit is None:
        return 1
    program, chk, diags = unit.program, unit.chk, unit.diagnostics
    if not any(d.is_error for d in diags):                   # estimates only make sense for a valid program
        diags = diags + budget_diagnostics(chk, cli._estimator(chk, cli._manifest(path.resolve().parent)))
    for d in diags:
        print(unit.render(d))
        print()
    count = lambda t: sum(isinstance(x, t) and unit.owns(x) for x in program.decls)  # noqa: E731
    errors = sum(d.is_error for d in diags)
    imported = len(unit.sources) - 1
    print("  " + ", ".join([cli._plural(count(N.TypeDecl), "type"), cli._plural(count(N.ToolDecl), "tool"),
                            cli._plural(count(N.AgentDecl), "agent"), cli._plural(count(N.FlowDecl), "flow")])
          + (f" (and {cli._plural(imported, 'imported file')})" if imported else ""))
    if not any(d.code in CAP_CODES for d in diags):
        print("  ✓ capabilities: ok")
    print(f"  {cli._plural(errors, 'error')}, {cli._plural(len(diags) - errors, 'warning')}")
    return 1 if errors else 0


def cmd_check(args) -> int:
    files = [Path(f) for f in args.files]
    if not files:
        manifest = cli._manifest(Path.cwd())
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
