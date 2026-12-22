"""`gmd new` and `gmd doctor`."""
import os
from pathlib import Path

from .. import cli
from ganymede_flow.doctor import (FAIL, Check, check_api_key, check_host_mode, check_journal, check_lark,
                                   check_manifest, check_models, check_providers, check_python, flow_files,
                                   format_checks)
from ganymede_flow.project import journal_location
from ganymede_flow.scaffold import ScaffoldError, create_project


def cmd_new(args) -> int:
    target = Path(args.path)
    try:
        created = create_project(target, args.name)
    except ScaffoldError as e:
        raise SystemExit(f"error: {e}")
    print(f"created {target}{os.sep}")
    for rel in created:
        print(f"  {rel}")
    p = cli._prog()
    print(f"\nNext (none of these needs an API key):\n  cd {target}\n"
          f"  {p} test                          # two tests, with the model mocked\n"
          f"  {p} estimate src/main.gmd         # the most a run can cost, before you run it\n"
          f'  {p} run src/main.gmd triage "I was charged twice!" --mock mock.json --yes\n'
          f"\nThen see README.md to break it on purpose, and to run it with a real model.")
    return 0


def cmd_doctor(args) -> int:
    start = Path(args.path)
    checks = [check_python(), check_lark()]
    manifest_checks, manifest = check_manifest(start)
    checks += manifest_checks
    checks.append(check_api_key(os.environ))
    checks += check_providers(manifest, os.environ)
    checks.append(check_models(manifest, os.environ))
    checks.append(check_host_mode(cli._host_settings(manifest, start.resolve())))
    root = manifest.root if manifest else start.resolve()
    checks.append(check_journal(journal_location(None, manifest, start.resolve() / cli.DEFAULT_JOURNAL)))

    files = flow_files(root)
    lark_ok = next(c for c in checks if c.text.startswith("lark")).status != FAIL
    if not files:
        checks.append(Check("warn", f"no .gmd files found under {root}", "create one, or run `gmd new`"))
    elif not lark_ok:
        checks.append(Check("warn", f"{cli._plural(len(files), '.gmd file')} found but not checked (needs lark)"))
    else:
        for f in files:
            checks += cli._doctor_file_checks(f, root)

    print(f"{cli.VERSION_LINE}\n")
    print(format_checks(checks))
    failed = sum(c.status == FAIL for c in checks)
    warned = sum(c.status == "warn" for c in checks)
    print(f"\n{cli._plural(failed, 'problem')}, {cli._plural(warned, 'warning')}")
    return 1 if failed else 0
