"""Compiler-style diagnostics with source snippets."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from .nodes import Pos


@dataclass
class Diagnostic:
    level: str                         # "error" | "warning"
    code: str                          # "E031", "W004", ...
    message: str
    pos: Pos
    length: int = 1
    help: Optional[str] = None
    notes: list = field(default_factory=list)

    @property
    def is_error(self) -> bool:
        return self.level == "error"


def render(d: Diagnostic, source: str, filename: str = "<input>") -> str:
    out = [f"{d.level}[{d.code}]: {d.message}",
           f"  --> {filename}:{d.pos.line}:{d.pos.col}"]
    lines = source.splitlines()
    if 1 <= d.pos.line <= len(lines):
        text = lines[d.pos.line - 1].expandtabs(4)
        gutter = str(d.pos.line)
        pad = " " * len(gutter)
        caret = " " * max(d.pos.col - 1, 0) + "^" * max(d.length, 1)
        out += [f"{pad} |", f"{gutter} | {text}", f"{pad} | {caret}"]
    for n in d.notes:
        out.append(f"  = note: {n}")
    if d.help:
        out.append(f"  = help: {d.help}")
    return "\n".join(out)
