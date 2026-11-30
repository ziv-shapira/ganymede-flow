"""AST for Ganymede. Plain dataclasses, no dependency on the parser library."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional


@dataclass(frozen=True)
class Pos:
    line: int = 0
    col: int = 0


NOPOS = Pos()


# ---------- types ----------
@dataclass
class Variant:
    """One alternative of a union type. `name` may be a list type like "[Step]"."""
    name: str
    payload: Optional[str] = None


@dataclass
class TypeDecl:
    name: str
    variants: Optional[list] = None   # union or alias: list[Variant]
    fields: Optional[dict] = None     # record: field name -> list[Variant]
    pos: Pos = NOPOS


# ---------- capabilities ----------
@dataclass
class Cap:
    name: str                          # e.g. "fs.write"
    scope: Optional[str] = None        # e.g. "/src/**"


@dataclass
class CapSpec:
    caps: list = field(default_factory=list)
    set_ref: Optional[str] = None      # `uses readonly` (a named capability set)
    pos: Pos = NOPOS


@dataclass
class CapsDecl:
    name: str
    spec: CapSpec
    pos: Pos = NOPOS


# ---------- declarations ----------
@dataclass
class Param:
    name: str
    type: list                         # list[Variant]
    pos: Pos = NOPOS


@dataclass
class ToolDecl:
    name: str
    params: list
    ret: list
    needs: CapSpec
    host_lang: str = "python"
    host_target: str = ""
    pos: Pos = NOPOS
    idempotent: bool = False           # safe to re-run if interrupted mid-call (reads, pure lookups)


@dataclass
class AgentDecl:
    name: str
    params: list
    ret: list
    uses: Optional[CapSpec] = None
    tools: list = field(default_factory=list)
    model: Optional[str] = None
    budget: Optional[dict] = None
    prompt: Optional[str] = None
    prompt_pos: Pos = NOPOS
    host: Optional[tuple] = None
    pos: Pos = NOPOS


@dataclass
class FlowDecl:
    name: str
    params: list
    ret: list
    body: list
    grants: Optional[CapSpec] = None
    budget: Optional[dict] = None
    pos: Pos = NOPOS


@dataclass
class Program:
    decls: list = field(default_factory=list)


# ---------- expressions ----------
@dataclass
class Ident:
    name: str                          # may be dotted: "plan.risk"
    pos: Pos = NOPOS


@dataclass
class Str:
    value: str
    pos: Pos = NOPOS


@dataclass
class Num:
    value: float
    pos: Pos = NOPOS


@dataclass
class Call:
    name: str
    args: list = field(default_factory=list)
    awaited: bool = False
    pos: Pos = NOPOS


@dataclass
class Eq:
    left: object
    right: object
    negate: bool = False
    pos: Pos = NOPOS


# ---------- statements ----------
@dataclass
class Let:
    name: str
    mut: bool
    value: object
    pos: Pos = NOPOS


@dataclass
class Assign:
    name: str
    value: object
    pos: Pos = NOPOS


@dataclass
class If:
    cond: object
    then: list
    orelse: list = field(default_factory=list)
    pos: Pos = NOPOS


@dataclass
class Arm:
    pattern: str                       # variant name, or "_"
    binding: Optional[str]
    body: object                       # a single statement (possibly a Block)
    pos: Pos = NOPOS


@dataclass
class Match:
    subject: object
    arms: list
    pos: Pos = NOPOS


@dataclass
class Loop:
    max: int
    body: list
    pos: Pos = NOPOS


@dataclass
class Par:
    lets: list
    pos: Pos = NOPOS


@dataclass
class Within:
    budget: dict
    body: list
    on_exceed: Optional[list] = None      # None: no handler, a breach propagates
    pos: Pos = NOPOS


@dataclass
class Return:
    value: object
    pos: Pos = NOPOS


@dataclass
class Fail:
    message: str
    pos: Pos = NOPOS


@dataclass
class ExprStmt:
    expr: object
    pos: Pos = NOPOS


@dataclass
class Block:
    body: list
    pos: Pos = NOPOS
