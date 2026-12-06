"""`gmd journal`: keygen, encrypt, rekey."""
import os
import sys
from pathlib import Path

from .. import cli
from ganymede_flow.journal_crypto import new_key


def cmd_journal(args) -> int:
    manifest = cli._manifest(Path.cwd())
    _, env = cli._journal_key(manifest)
    if args.action == "keygen":
        print(new_key())
        print(f"Keep it somewhere safe, apart from the journal, and set it as {env}. Runs encrypted with it cannot "
              f"be read or resumed without it.", file=sys.stderr)
        return 0
    if not os.environ.get(env):
        raise SystemExit(f"error: set {env} to the journal key first (make one with `{cli._prog()} journal keygen`)")
    if args.action == "rekey":
        old_env = f"{env}_OLD"
        old = os.environ.get(old_env)
        if not old:
            raise SystemExit(f"error: set {old_env} to the key the journal is encrypted with now, and {env} to the "
                             f"new one (make it with `{cli._prog()} journal keygen`)")
        journal = cli._open_journal(args, manifest, must_exist=True)
        n = journal.rekey(old, old_env)
        print(f"re-encrypted {cli._plural(n, 'value')} in {journal.path} with the key in {env}; the old key no longer "
              f"opens it, so unset {old_env}")
        return 0
    journal = cli._open_journal(args, manifest, must_exist=True)
    n = journal.encrypt_all()
    print(f"encrypted {cli._plural(n, 'value')} in {journal.path}; "
          f"{cli._plural(journal.encrypted_runs(), 'run')} now need {env} to be read")
    return 0
