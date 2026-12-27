"""`gmd doctor`: what is set up, what is missing, and exactly how to fix it."""
from __future__ import annotations

import shutil
import sqlite3
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from . import journal_pg, journal_tinydb
from . import nodes as N
from .effects import MODEL_ALIASES
from .estimate import missing_prices
from .host import HostSettings, SubprocessBridge
from .journal import JOURNAL_FORMAT, file_format
from .journal_store import backend_path, is_backend_url
from .project import Manifest, ManifestError, discover

OK, WARN, FAIL = "ok", "warn", "fail"
SYMBOL = {OK: "✓", WARN: "⚠", FAIL: "✗"}


@dataclass
class Check:
    status: str
    text: str
    hint: str = ""


def check_python() -> Check:
    v = sys.version_info
    label = f"Python {v.major}.{v.minor}.{v.micro}"
    if v < (3, 12):                  # matches requires-python in pyproject.toml
        return Check(FAIL, label, "ganymede-flow needs Python 3.12 or newer")
    return Check(OK, label)


def check_lark() -> Check:
    try:
        import lark
    except ImportError:
        return Check(FAIL, "lark is not installed (the parser needs it)", "pip install lark")
    return Check(OK, f"lark {getattr(lark, '__version__', '')}".strip())



def check_manifest(start: Path):
    """Returns (Check list, Manifest | None)."""
    try:
        m = discover(start)
    except ManifestError as e:
        return [Check(FAIL, str(e), "fix ganymede.toml, or delete it and run `gmd new` in a scratch folder to compare")], None
    if m is None:
        return [Check(WARN, "no ganymede.toml found here or in any parent folder",
                      "run `gmd new my-app` to scaffold a project (everything still works without one)")], None
    out = [Check(OK, f"project {m.name or '(unnamed)'} (language {m.language}): {m.path}")]
    out += [Check(WARN, f"ganymede.toml: {w}") for w in m.warnings]
    return out, m


def check_api_key(env) -> Check:
    if (env.get("ANTHROPIC_API_KEY") or "").strip():
        return Check(OK, "ANTHROPIC_API_KEY is set")
    return Check(WARN, "ANTHROPIC_API_KEY is not set: only --mock runs will work",
                 "set it, e.g.  export ANTHROPIC_API_KEY=...   "
                 '(PowerShell: $env:ANTHROPIC_API_KEY = "...";  Windows cmd: set ANTHROPIC_API_KEY=...)')


def check_providers(manifest: Optional[Manifest], env) -> list:
    """One line per `[providers.NAME]`: is the variable holding its key set? (The key is never shown.)"""
    out = []
    for name, p in sorted((manifest.providers if manifest else {}).items()):
        where = f" at {p.base_url}" if p.base_url else ""
        if p.key_env is None:
            out.append(Check(OK, f"provider {name} ({p.kind}{where}): no key needed"))
        elif (env.get(p.key_env) or "").strip():
            out.append(Check(OK, f"provider {name} ({p.kind}{where}): {p.key_env} is set"))
        else:
            out.append(Check(WARN, f"provider {name} ({p.kind}{where}): {p.key_env} is not set, so its models "
                                   f"cannot be called", f"set {p.key_env} to its API key"))
    return out


def check_models(manifest: Optional[Manifest], env) -> Check:
    models = {**MODEL_ALIASES, **(manifest.models if manifest else {})}
    shown = []
    for alias in sorted(models):
        override = env.get(f"GANYMEDE_MODEL_{alias.upper()}")
        shown.append(f"{alias}={override or models[alias]}" + (" (env)" if override else ""))
    return Check(OK, "models: " + ", ".join(shown),
                 "if a model id is rejected by the API, change it in [models] or set GANYMEDE_MODEL_<ALIAS>")


def check_postgres_journal(url: str) -> Check:
    """A postgresql:// journal: reachable, its format, its runs. Read only: nothing is created."""
    shown = journal_pg.redact(url)
    try:
        fmt, rows = journal_pg.summary(url)
    except journal_pg.JournalDatabaseError as e:
        return Check(FAIL, str(e), 'pip install "ganymede-flow[postgres]", and check the URL, the server and the '
                                   'password (PGPASSWORD or ~/.pgpass keep it out of the URL)')
    except Exception as e:                              # psycopg's errors: a missing permission, say
        return Check(FAIL, f"journal {shown} is unreadable: {str(e).strip().splitlines()[0] if str(e).strip() else e!r}",
                     "check the database user's permissions on the journal's schema")
    if fmt > JOURNAL_FORMAT:
        return Check(FAIL, f"journal {shown} uses format {fmt}, newer than this version reads ({JOURNAL_FORMAT})",
                     "upgrade ganymede-flow and ganymede-flow-cli, or use another --journal")
    if fmt == 0:
        return Check(OK, f"journal {shown}: no journal there yet (its tables are created on your first run)")
    total = sum(n for _, n in rows)
    detail = ", ".join(f"{n} {s}" for s, n in rows)
    waiting = dict(rows).get("suspended", 0)
    return Check(WARN if waiting else OK, f"journal {shown} (PostgreSQL, format {fmt}): {total} run(s)"
                 + (f" ({detail})" if detail else ""), f"{waiting} run(s) waiting for approval: `gmd runs`" if waiting else "")


def check_tinydb_journal(location: str) -> Check:
    """A `tinydb:` journal: its format and its runs. Read only: nothing is created, and tinydb need not be installed."""
    path = Path(backend_path(location))
    if not path.exists():
        return Check(OK, f"journal {path} (TinyDB): not created yet (it appears on your first run; needs "
                         f'pip install "ganymede-flow[tinydb]")')
    fmt = journal_tinydb.read_format(path)
    if fmt is None:
        return Check(FAIL, f"journal {path} is not a TinyDB journal, or is unreadable",
                     "move it aside; a new one is created on the next run")
    if fmt > JOURNAL_FORMAT:
        return Check(FAIL, f"journal {path} uses format {fmt}, newer than this version reads ({JOURNAL_FORMAT})",
                     "upgrade ganymede-flow and ganymede-flow-cli, or use another --journal")
    rows = journal_tinydb.summary(path)[1]
    total = sum(n for _, n in rows)
    detail = ", ".join(f"{n} {s}" for s, n in rows)
    waiting = dict(rows).get("suspended", 0)
    return Check(WARN if waiting else OK, f"journal {path} (TinyDB, format {fmt}): {total} run(s)"
                 + (f" ({detail})" if detail else ""), f"{waiting} run(s) waiting for approval: `gmd runs`" if waiting else "")


def check_journal(path) -> Check:
    if journal_pg.is_database_url(path):
        return check_postgres_journal(path)
    if is_backend_url(str(path)):
        return check_tinydb_journal(str(path))
    path = Path(path)
    if not path.exists():
        return Check(OK, f"journal {path}: not created yet (it appears on your first run)")
    fmt = file_format(path)
    if fmt is not None and fmt > JOURNAL_FORMAT:
        return Check(FAIL, f"journal {path} uses format {fmt}, newer than this version reads ({JOURNAL_FORMAT})",
                     "upgrade ganymede-flow and ganymede-flow-cli, or use another --journal")
    try:
        db = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
        try:
            has_tables = db.execute("SELECT 1 FROM sqlite_master WHERE type='table'").fetchone() is not None
            if fmt == 0 and has_tables:                 # what Journal() refuses to open, so say so here first
                return Check(FAIL, f"{path} has no journal format number: it is not a ganymede-flow journal, or "
                                   f"comes from a build before the first release",
                             "move it aside or delete it; a new one is created on the next run")
            if not has_tables:
                return Check(OK, f"journal {path}: empty")
            rows = db.execute("SELECT status, COUNT(*) FROM runs GROUP BY status ORDER BY 2 DESC").fetchall()
        finally:
            db.close()
    except sqlite3.DatabaseError as e:
        return Check(FAIL, f"journal {path} is unreadable: {e}", "move it aside; a new one is created on the next run")
    total = sum(n for _, n in rows)
    detail = ", ".join(f"{n} {s}" for s, n in rows)
    waiting = dict(rows).get("suspended", 0)
    hint = f"{waiting} run(s) waiting for approval: `gmd runs`" if waiting else ""
    if fmt is not None and fmt < JOURNAL_FORMAT:
        hint = "; ".join(x for x in (hint, f"format {fmt} is upgraded to {JOURNAL_FORMAT} the next time it is "
                                           f"opened (a .bak copy is kept)") if x)
    status = WARN if waiting or (fmt is not None and fmt < JOURNAL_FORMAT) else OK
    return Check(status, f"journal {path} (format {fmt}): {total} run(s)" + (f" ({detail})" if detail else ""), hint)


def check_host_mode(settings: HostSettings) -> Check:
    if settings.mode == "inprocess":
        return Check(WARN, "tools run inside the flow process (host mode \"inprocess\"): no isolation, no sandbox",
                     'remove `mode = "inprocess"` from [host] in ganymede.toml unless you are debugging a tool')
    return Check(OK, f"tools run in separate worker processes (timeout {settings.timeout:g}s, clean environment"
                     + (f", passing through {', '.join(settings.env)}" if settings.env else "") + ")")


def check_host_tools(program: N.Program, base_dirs, label: str, settings: Optional[HostSettings] = None,
                     tenv=None) -> list:
    """Can every `tool` actually be loaded, by the same kind of worker that will run it? An MCP tool: does its
    server start, list it, and agree with its declaration (parameter names and JSON types)?"""
    from .mcp import McpHub
    tools = [t for t in program.decls if isinstance(t, N.ToolDecl)]
    if not tools:
        return []
    settings = settings or HostSettings(mode="subprocess")
    bridge = SubprocessBridge(settings, base_dirs)
    hub = McpHub(settings.mcp, settings.timeout, settings.max_result_bytes)
    out = []
    try:
        for t in tools:
            if t.host_lang == "mcp":
                problem = hub.probe(t, tenv)
                if problem is None:
                    out.append(Check(OK, f"{label}: tool `{t.name}` -> MCP {t.host_target}"))
                else:
                    out.append(Check(FAIL, f"{label}: tool `{t.name}` -> MCP {t.host_target}: {problem}",
                                     "check [mcp] in ganymede.toml and the tool's declaration against what the "
                                     "server lists"))
                continue
            if t.host_lang in ("ts", "js") and not (settings.node or shutil.which("node")):
                out.append(Check(FAIL, f"{label}: tool `{t.name}` is a `{t.host_lang}` tool but Node.js was not found",
                                 'install Node 22.6 or newer, or set `node = "path"` under [host] in ganymede.toml'))
                continue
            problem = bridge.probe(t)
            if problem is None:
                out.append(Check(OK, f"{label}: tool `{t.name}` -> {t.host_target}"))
            else:
                out.append(Check(FAIL, f"{label}: tool `{t.name}` -> {t.host_target} cannot be loaded: {problem}",
                                 "check the module path and that its folder is listed under [host] paths in "
                                 "ganymede.toml (Python tools run in their own worker; set `python` there to use a venv)"))
    finally:
        hub.close()
        bridge.close()
    return out


def check_flow_file(path: Path, parse_fn, root: Path, base_dirs, manifest: Optional[Manifest] = None,
                    settings: Optional[HostSettings] = None) -> list:
    """Parse and check one .gmd file (with its imports), then verify its host tools can be imported."""
    from .modules import compile_file
    try:
        label = str(path.resolve().relative_to(root.resolve()))
    except ValueError:
        label = str(path)
    unit = compile_file(path, parse=parse_fn)
    if unit.program is None:
        d = unit.errors[0]
        where = f"line {d.pos.line}" if d.pos.file in ("", unit.main) else f"{d.pos.file}, line {d.pos.line}"
        return [Check(FAIL, f"{label}: {d.message} ({where})", f"see `gmd check {label}`")]
    program, chk, diags = unit.program, unit.chk, unit.diagnostics
    errors = sum(d.is_error for d in diags)
    warnings = len(diags) - errors
    if errors:
        out = [Check(FAIL, f"{label}: {errors} error(s), {warnings} warning(s)", f"see `gmd check {label}`")]
    elif warnings:
        out = [Check(WARN, f"{label}: {warnings} warning(s)", f"see `gmd check {label}`")]
    else:
        out = [Check(OK, f"{label}: ok")]
    absent = missing_prices(chk, manifest.prices if manifest else {}, manifest.models if manifest else None)
    if absent:
        out.append(Check(WARN, f"{label}: a cost budget needs a price for {', '.join(absent)}",
                         f'add [prices."{absent[0]}"] with input and output (USD per million tokens) to ganymede.toml; '
                         f"until then `run` refuses to start"))
    own = N.Program([d for d in program.decls if unit.owns(d)])      # imported tools are checked in their own file
    return out + check_host_tools(own, base_dirs, label, settings, chk.tenv if chk is not None else None)


def flow_files(root: Path) -> list:
    return sorted(p for p in root.rglob("*.gmd")
                  if not any(part in (".ganymede", "node_modules", ".git", "__pycache__") for part in p.parts))


def format_checks(checks: list) -> str:
    lines = []
    for c in checks:
        lines.append(f"{SYMBOL[c.status]} {c.text}")
        if c.hint and c.status != OK:
            lines.append(f"    {c.hint}")
    return "\n".join(lines)
