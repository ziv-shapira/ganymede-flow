"""Imports: an entry .gmd file plus every file it imports, checked and run as one program.

    import "lib/tickets.gmd"

brings in everything `lib/tickets.gmd` declares, and everything it imports in turn. Paths are relative to the
importing file and end in `.gmd`. A file imported twice (directly or not) is read once, and cycles are fine.
Names share one namespace across the files, so a name declared in two of them is a duplicate (E003).

    import "lib/github.gmd" as gh

does the same, but the types, capability sets, tools, agents and flows of that file are written `gh.search`,
`gh.Issue` (see _namespace): they are renamed so in the merged program, and the rest of the runtime only sees
longer names.

Every position in the merged program carries its file's key: the path relative to the entry file's folder, in
`/` form (the entry file's key is its own name). Diagnostics use it to point at the right file.

An agent may read its prompt from a file, `{ file "prompts/classify.md" }`, also relative to the file that
declares it (any extension). Prompt files are part of the program like imported files.

A run stores its whole program (`Unit.stored`): the entry file's text when it imports nothing and reads no prompt
file, otherwise a JSON bundle of every file. Resuming reads that back, so a run always continues with exactly the code it began with,
even if an imported file changed since.
"""
from __future__ import annotations

import copy
import dataclasses
import json
import os
import posixpath
import re
from pathlib import Path
from typing import Callable, Optional

from . import nodes as N
from .checker import BUILTINS, Checker, is_type_name
from .diagnostics import Diagnostic, render

BUNDLE_MARK = '{"ganymede_bundle"'
_DRIVE = re.compile(r"^[A-Za-z]:")


def resolve(from_key: str, written: str, suffix: Optional[str] = ".gmd") -> Optional[str]:
    """The key an `import` names, or None if it is not a relative path to a .gmd file (to any file, with
    `suffix=None`, as for prompt files)."""
    if (suffix and not written.endswith(suffix)) or written.startswith("/") or "\\" in written \
            or _DRIVE.match(written) or not written.strip():
        return None
    key = posixpath.normpath(posixpath.join(posixpath.dirname(from_key), written))
    return None if key in (".", "") else key


def _stamp(node, file: str, seen=None):
    """Set `file` on every position inside a freshly parsed program."""
    seen = set() if seen is None else seen
    if id(node) in seen:
        return
    seen.add(id(node))
    if isinstance(node, list):
        for x in node:
            _stamp(x, file, seen)
    elif isinstance(node, dict):
        for x in node.values():
            _stamp(x, file, seen)
    elif dataclasses.is_dataclass(node) and not isinstance(node, (type, N.Pos)):
        for f in dataclasses.fields(node):
            v = getattr(node, f.name)
            if isinstance(v, N.Pos):
                setattr(node, f.name, dataclasses.replace(v, file=file))
            else:
                _stamp(v, file, seen)


def _with_file(d: Diagnostic, file: str) -> Diagnostic:
    return dataclasses.replace(d, pos=dataclasses.replace(d.pos, file=file))


class Unit:
    """One entry file and its imports: the merged program, its checker and every diagnostic."""

    def __init__(self, main: str, path: Optional[Path]):
        self.main, self.path = main, path
        self.sources: dict = {}                  # key -> text, the entry file first
        self.program: Optional[N.Program] = None  # None if a file did not parse or an import is missing
        self.chk: Optional[Checker] = None
        self.diagnostics: list = []
        self.imports: list = []                  # the entry file's own imports: (key, ImportDecl)
        self.prompts: dict = {}                  # prompt file key -> text (`{ file "..." }`)

    # ---------------------------------------------------------------- results
    @property
    def errors(self) -> list:
        return [d for d in self.diagnostics if d.is_error]

    @property
    def ok(self) -> bool:
        return self.program is not None and not self.errors

    @property
    def source(self) -> str:
        """The entry file's own text."""
        return self.sources.get(self.main, "")

    @property
    def stored(self) -> str:
        """What a run keeps in the journal: the entry file's text, or a bundle of every file."""
        if len(self.sources) <= 1 and not self.prompts:
            return self.source
        bundle = {"ganymede_bundle": 1, "main": self.main, "files": self.sources}
        if self.prompts:
            bundle["prompts"] = self.prompts
        return json.dumps(bundle, ensure_ascii=False)

    def owns(self, decl) -> bool:
        """Declared in the entry file itself (not imported)?"""
        return getattr(decl, "pos", N.NOPOS).file in ("", self.main)

    def display(self, key: str) -> str:
        if self.path is None:
            return key
        if key in ("", self.main):
            return str(self.path)
        return os.path.normpath(str(self.path.parent / key))

    def render(self, d: Diagnostic) -> str:
        key = d.pos.file or self.main
        return render(d, self.sources.get(key, self.prompts.get(key, "")), self.display(key))

    def fresh(self) -> bool:
        """For a unit read from disk: does every file still have the text it was compiled from?"""
        if self.path is None:
            return False
        for key, text in [*self.sources.items(), *self.prompts.items()]:
            p = self.path if key == self.main else self.path.parent / key
            try:
                if _read(p) != text:
                    return False
            except OSError:
                return False
        return True



def _compile(main: str, path: Optional[Path], read: Callable, parse: Optional[Callable],
             read_prompt: Optional[Callable] = None) -> Unit:
    from .parser import GanymedeSyntaxError, parse as default_parse
    parse = parse or default_parse
    unit = Unit(main, path)
    programs, broken = {}, False

    prefixes: dict = {}          # file key -> the prefix of its names in the merged program ("" or "gh.")
    imported: dict = {}          # file key -> [(target key, alias or None)]

    def visit(key: str, via: Optional[N.ImportDecl], prefix: str = ""):
        nonlocal broken
        if key in unit.sources:
            return
        prefixes[key] = prefix
        text = read(key)
        if text is None:
            if via is None:
                raise FileNotFoundError(unit.display(key))
            broken = True
            unit.diagnostics.append(Diagnostic(
                "error", "E070", f"cannot import \"{via.path}\": {unit.display(key)} does not exist", via.pos,
                len(via.path) + 2, help="the path is relative to the file that imports it"))
            return
        unit.sources[key] = text
        try:
            program = copy.deepcopy(parse(text))    # positions get stamped: never share nodes with another unit
        except GanymedeSyntaxError as e:
            broken = True
            unit.diagnostics.append(_with_file(e.diag, key))
            return
        _stamp(program, key)
        programs[key] = program
        for d in program.decls:
            if isinstance(d, N.AgentDecl) and d.prompt_file is not None and not load_prompt(key, d):
                broken = True
        aliases: set = set()
        imported[key] = []
        for d in program.decls:
            if isinstance(d, N.ImportDecl):
                target = resolve(key, d.path)
                if key == main:
                    unit.imports.append((target, d))
                if d.alias is not None and not alias_ok(d, aliases):
                    broken = True
                if target is None:
                    broken = True
                    unit.diagnostics.append(Diagnostic(
                        "error", "E070", f"cannot import \"{d.path}\": imports are relative paths to .gmd files",
                        d.pos, len(d.path) + 2, help='e.g. `import "lib/tickets.gmd"` or `import "../shared.gmd"`'))
                else:
                    imported[key].append((target, d.alias))
                    visit(target, d, prefix + (d.alias + "." if d.alias else ""))

    def alias_ok(d: N.ImportDecl, seen: set) -> bool:
        why = None
        if "." in d.alias:
            why = "a name to import as is one word, without dots"
        elif d.alias in RESERVED_ALIASES:
            why = f"`{d.alias}.` already names built-in functions"
        elif d.alias in seen:
            why = f"this file already imports another file as `{d.alias}`"
        seen.add(d.alias)
        if why is not None:
            unit.diagnostics.append(Diagnostic(
                "error", "E070", f"cannot import \"{d.path}\" as `{d.alias}`: {why}", d.alias_pos, len(d.alias),
                help="choose another name, e.g. the file's name"))
        return why is None

    def load_prompt(from_key: str, a: N.AgentDecl) -> bool:
        target = resolve(from_key, a.prompt_file, suffix=None)
        why = None
        if target is None or target.endswith(".gmd"):
            why = "prompt files are relative paths to a text file that is not a .gmd file"
        else:
            try:
                text = unit.prompts[target] if target in unit.prompts else (read_prompt or read)(target)
            except (OSError, UnicodeDecodeError):
                text, why = None, f"{unit.display(target)} is not UTF-8 text"
            if text is None and why is None:
                why = f"{unit.display(target)} does not exist"
        if why is not None:
            unit.diagnostics.append(Diagnostic(
                "error", "E070", f"cannot read the prompt file \"{a.prompt_file}\": {why}", a.prompt_pos,
                len(a.prompt_file) + 2, help="the path is relative to the file that declares the agent"))
            return False
        unit.prompts[target] = text
        a.prompt, a.prompt_key, a.prompt_at = text.replace("\r\n", "\n"), target, (1, 1, 0)
        return True

    visit(main, None)
    if not broken and any(alias for targets in imported.values() for _, alias in targets):
        _namespace(programs, prefixes, imported)
    if not broken:
        unit.program = N.Program([d for k in unit.sources for d in programs[k].decls
                                  if not isinstance(d, N.ImportDecl)])
        caps, servers = _manifest_parts(path)
        unit.chk = Checker(unit.program, caps, servers)
        unit.diagnostics += unit.chk.run()
    order = {k: i for i, k in enumerate(unit.sources)}
    unit.diagnostics.sort(key=lambda d: (order.get(d.pos.file or main, 0), d.pos.line, d.pos.col))
    return unit


RESERVED_ALIASES = {n.split(".")[0] for n in BUILTINS} | {"thread", "fs", "net", "shell", "calls"}
_NAMED = (N.TypeDecl, N.CapsDecl, N.ToolDecl, N.AgentDecl, N.FlowDecl)   # what `import ... as` puts a prefix on


def _namespace(programs: dict, prefixes: dict, imported: dict) -> None:
    """`import "x.gmd" as gh`: give the types, capability sets, tools, agents and flows of each file its prefix
    (the entry file's is "", a file imported `as gh` from it "gh.", one that file imports `as h` "gh.h."), and
    rewrite each file's references by what it sees: its own names and those of files it imports without `as`
    as written, those of a file imported `as a` as `a.name`. A file imported twice keeps the prefix of the first
    import that reached it; every spelling of a name then means the same declaration. Variants, events, `state`s
    and tests keep their names: a variant is a value (a model or a caller writes it), events and states are
    shared by the whole program."""
    own = {k: {d.name: prefixes[k] + d.name for d in p.decls if isinstance(d, _NAMED)} for k, p in programs.items()}
    exports = {k: dict(v) for k, v in own.items()}     # what importing the file without `as` brings in
    changed = True
    while changed:                                     # cycles of imports are fine: grow to a fixpoint
        changed = False
        for k in programs:
            for target, alias in imported.get(k, ()):
                if alias is None and target in exports:
                    for n, full in exports[target].items():
                        if n not in exports[k]:
                            exports[k][n] = full
                            changed = True
    for k, program in programs.items():
        view = dict(exports[k])
        for target, alias in imported.get(k, ()):
            if alias is not None and target in exports:
                view.update({f"{alias}.{n}": full for n, full in exports[target].items()})
        if any(view_n != full for view_n, full in view.items()):
            _rename(program, view)


def _rename_type(name: str, view: dict) -> str:
    if N.is_map(name):
        return name if name == N.EMPTY_MAP else \
            "[Text: " + " | ".join(_rename_type(p, view) for p in N.map_parts(name)) + "]"
    if N.is_list(name):
        return "[" + " | ".join(_rename_type(p, view) for p in N.list_parts(name)) + "]"
    return view.get(name, name) if is_type_name(name) else name     # never a variant


def _rename(node, view: dict, seen=None) -> None:
    """Rewrite one file's names by its view (see _namespace), in place."""
    seen = set() if seen is None else seen
    if id(node) in seen:
        return
    seen.add(id(node))
    if isinstance(node, list):
        for x in node:
            _rename(x, view, seen)
        return
    if isinstance(node, dict):
        for x in node.values():
            _rename(x, view, seen)
        return
    if not dataclasses.is_dataclass(node) or isinstance(node, (type, N.Pos)):
        return
    if isinstance(node, _NAMED):
        node.name = view.get(node.name, node.name)
    if isinstance(node, N.Variant):
        node.name = _rename_type(node.name, view)
        if node.payload is not None:
            node.payload = _rename_type(node.payload, view)
    elif isinstance(node, N.CapSpec) and node.set_ref is not None:
        node.set_ref = view.get(node.set_ref, node.set_ref)
    elif isinstance(node, N.Call):
        node.name = view.get(node.name, node.name)
        if node.name == "calls":                       # `calls(classify)` in a test names a callable
            for a in node.args:
                if type(a) is N.Ident:
                    a.name = view.get(a.name, a.name)
    elif isinstance(node, N.Arm):                      # `Issue(i) => ...` matches a record type
        node.pattern = _rename_type(node.pattern, view)
    elif isinstance(node, N.Mock):
        node.name = view.get(node.name, node.name)
    elif isinstance(node, N.AgentDecl):
        node.tools = [view.get(t, t) for t in node.tools]
    elif isinstance(node, N.TestDecl):
        node.real = [(view.get(n, n), p) for n, p in node.real]
    for f in dataclasses.fields(node):
        _rename(getattr(node, f.name), view, seen)


def _manifest_parts(path: Optional[Path]) -> tuple:
    """ganymede.toml [capabilities] (for W006) and the names of its [mcp.NAME] servers (for E101) for the project
    the entry file is in, or (None, None). A manifest that does not load is reported by whatever loads it to run;
    checking goes on without it."""
    from .project import ManifestError, discover
    if path is None:
        return None, None
    try:
        m = discover(Path(path).parent)
    except (ManifestError, OSError):
        return None, None
    return (m.capabilities, set(m.mcp)) if m else (None, None)


def _read(p: Path) -> Optional[str]:
    """A .gmd file's text. `utf-8-sig` drops the byte-order mark some Windows editors (and PowerShell 5.1)
    write at the start of UTF-8 files, which would otherwise be a syntax error on line 1."""
    return p.read_text(encoding="utf-8-sig") if p.is_file() else None



def compile_file(path, parse: Optional[Callable] = None) -> Unit:
    """Read, parse and check a .gmd file and everything it imports, from disk."""
    path = Path(path)
    folder = path.parent

    def read(key):
        return _read(path if key == path.name else folder / key)

    return _compile(path.name, path, read, parse)


def compile_text(text: str, path=None, parse: Optional[Callable] = None) -> Unit:
    """Like compile_file, for an entry file whose text is in memory (an open editor buffer); imports come from
    disk next to `path`."""
    path = Path(path) if path else None
    main = path.name if path else "<input>"

    def read(key):
        if key == main:
            return text
        return _read((path.parent / key) if path else Path(key))

    return _compile(main, path, read, parse)


def compile_stored(stored: str, path=None, parse: Optional[Callable] = None) -> Unit:
    """Rebuild the program a run started with, from what the journal stored (see Unit.stored)."""
    path = Path(path) if path else None
    if stored.startswith(BUNDLE_MARK):
        data = json.loads(stored)
        files, main, prompts = data["files"], data["main"], data.get("prompts", {})
    else:
        main = path.name if path else "<input>"
        files, prompts = {main: stored}, {}
    return _compile(main, path, files.get, parse, prompts.get)
