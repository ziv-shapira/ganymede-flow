"""Each `gmd` subcommand's implementation, one module per group of related commands.

These modules reach back into `..cli` for the shared helpers (`_manifest`, `_load`, `_open_journal`, ...) and
for `cli.parse` / `cli.Journal`, which tests substitute for the real parser and journal class. Always go through
the `cli` module object (`cli.parse(...)`), never `from ..cli import parse`, so that substitution still works.
"""
