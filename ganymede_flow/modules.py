"""Imports: an entry .gmd file plus every file it imports, checked and run as one program.

    import "lib/tickets.gmd"

brings in everything `lib/tickets.gmd` declares, and everything it imports in turn. Paths are relative to the
importing file and end in `.gmd`. A file imported twice (directly or not) is read once, and cycles are fine.
Names share one namespace across the files, so a name declared in two of them is a duplicate (E003).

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
from .checker import Checker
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

    def visit(key: str, via: Optional[N.ImportDecl]):
        nonlocal broken
        if key in unit.sources:
            return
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
        for d in program.decls:
            if isinstance(d, N.ImportDecl):
                target = resolve(key, d.path)
                if key == main:
                    unit.imports.append((target, d))
                if target is None:
                    broken = True
                    unit.diagnostics.append(Diagnostic(
                        "error", "E070", f"cannot import \"{d.path}\": imports are relative paths to .gmd files",
                        d.pos, len(d.path) + 2, help='e.g. `import "lib/tickets.gmd"` or `import "../shared.gmd"`'))
                else:
                    visit(target, d)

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
    if not broken:
        unit.program = N.Program([d for k in unit.sources for d in programs[k].decls
                                  if not isinstance(d, N.ImportDecl)])
        caps, servers = _manifest_parts(path)
        unit.chk = Checker(unit.program, caps, servers)
        unit.diagnostics += unit.chk.run()
    order = {k: i for i, k in enumerate(unit.sources)}
    unit.diagnostics.sort(key=lambda d: (order.get(d.pos.file or main, 0), d.pos.line, d.pos.col))
    return unit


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
