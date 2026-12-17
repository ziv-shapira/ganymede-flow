"""AST for ganymede-flow. Plain dataclasses, no dependency on the parser library."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional


@dataclass(frozen=True)
class Pos:
    line: int = 0
    col: int = 0
    file: str = ""                     # which file of a program with imports (see modules.py); "" before that is known


NOPOS = Pos()


# ---------- types ----------
def list_parts(name: str) -> list:
    """The item types of a list type name: "[Step]" -> ["Step"], "[ok | [Text]]" -> ["ok", "[Text]"]."""
    inner, parts, depth, start = name[1:-1], [], 0, 0
    for i, ch in enumerate(inner):
        depth += (ch == "[") - (ch == "]")
        if ch == "|" and depth == 0:
            parts.append(inner[start:i].strip())
            start = i + 1
    parts.append(inner[start:].strip())
    return [p for p in parts if p]


EMPTY_MAP = "[:]"                      # the type of `[:]`, which fits every map type


def is_map(name: str) -> bool:
    """A map type name: "[Text: Int]", "[Text: low | high]", or "[:]" (the empty map)."""
    return name == EMPTY_MAP or (name.startswith("[Text:") and name.endswith("]"))


def is_list(name: str) -> bool:
    return name.startswith("[") and name.endswith("]") and not is_map(name)


def list_max(variants: list) -> Optional[int]:
    """The most items a parameter written `[T] max N` may hold, or None if its declared type does not say (it is
    not a list written with `max` right there, or may also be something else, such as `none`)."""
    if not variants or not all(is_list(v.name) and v.limits is not None and v.limits.max is not None
                               for v in variants):
        return None
    return max(v.limits.max for v in variants)


def map_parts(name: str) -> list:
    """The value types of a map type name: "[Text: Int | none]" -> ["Int", "none"]."""
    return [] if name == EMPTY_MAP else list_parts("[" + name[len("[Text:"):-1] + "]")


@dataclass
class Limits:
    """What values a type takes, beyond its shape: `Text max 280`, `Int in 1..5`, `Text matching "..."`."""
    max: Optional[int] = None          # Text: characters; a list: items
    range: Optional[tuple] = None      # (low, high), both included; ints for Int, floats for Float
    pattern: Optional[str] = None      # Text: a regex the value must contain a match of (JSON Schema `pattern`)
    pos: Pos = NOPOS
    min: Optional[int] = None          # Text: characters; a list: items

    def __bool__(self) -> bool:
        return any(x is not None for x in (self.max, self.min, self.range, self.pattern))


@dataclass
class Variant:
    """One alternative of a union type. `name` may be a list type like "[Step]" or "[low | high]"."""
    name: str
    payload: Optional[str] = None
    limits: Optional[Limits] = None    # only on a type name: `Text max 280`, `[Step] max 5`


@dataclass
class TypeDecl:
    name: str
    variants: Optional[list] = None   # union or alias: list[Variant]
    fields: Optional[dict] = None     # record: field name -> list[Variant]
    pos: Pos = NOPOS
    doc: Optional[str] = None         # `type T = ... "description"`
    field_docs: dict = field(default_factory=dict)    # field name -> its description
    duplicate_fields: list = field(default_factory=list)   # [RecordField] declared a second time (E003)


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
    doc: Optional[str] = None          # `path: Text "A path in the project"`: told to a model that calls it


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
    approval: bool = False             # an agent's call waits for a person's approval before it runs
    doc: Optional[str] = None          # the text after its return type: what a model is told it does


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
    memory: Optional[int] = None       # `memory N`: earlier questions and answers in this run it sees, at most N
    settings: list = field(default_factory=list)   # [Setting] from `with { ... }`, in the order written
    doc: Optional[str] = None          # what a model that may call this agent (`tools [...]`) is told it does
    per_thread: bool = False           # `memory N per thread`: the N are kept across the runs of one thread
    prompt_at: Optional[tuple] = None  # a `"""` prompt: (line, column) of its first character and the indent removed
    prompt_file: Optional[str] = None  # `{ file "prompts/x.md" }`, as written; `prompt` is its text once read
    prompt_key: Optional[str] = None   # that file's key (relative to the entry file's folder), once read
    template: Any = None               # the prompt as a template (prompts.parse), set by the checker


@dataclass
class Setting:
    """One `key: value` of an agent's `with { ... }`. `kind` is "number", "quantity" (`8k`) or "text"."""
    key: str
    text: str                          # the value as written; a text value is already unquoted
    kind: str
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
    doc: Optional[str] = None          # what a model that may call this flow (`tools [...]`) is told it does


@dataclass
class ImportDecl:
    path: str                          # as written: relative to the importing file, ending in .gmd
    pos: Pos = NOPOS
    alias: Optional[str] = None        # `import "lib/github.gmd" as gh`: its names are written `gh.search`
    alias_pos: Pos = NOPOS


@dataclass
class EventDecl:
    """`event payment_received: Payment`: what may be sent to a run waiting in `event.wait("payment_received", ...)`."""
    name: str
    type: list                         # list[Variant]
    pos: Pos = NOPOS
    doc: Optional[str] = None


@dataclass
class StateDecl:
    """`state profile: Profile per thread = {...}`: a value each thread keeps across its runs, read as
    `thread.profile` and written with `thread.profile = value` (P-12)."""
    name: str
    type: list                         # list[Variant]
    default: object                    # an expression: the value before anything is written
    pos: Pos = NOPOS


@dataclass
class Mock:
    """`mock classify(m) = value` or `mock classify(m) { ... return value }` in a test: what a call of an agent, a
    tool, a person (`human.approve`, `human.review`, `human.ask`) or `event.wait` gives instead of running."""
    name: str
    params: list                       # list[str]: names for the call's arguments, typed by the mocked declaration
    body: list                         # statements; `= value` is `return value`
    pos: Pos = NOPOS
    flow: Optional["FlowDecl"] = None  # the body as a flow, built by the checker so it is checked and run as one


@dataclass
class TestDecl:
    """`test "name" { mock ...  real ...  statements and expect ... }`: run by `gmd test`, never by `gmd run`."""
    name: str
    mocks: list                        # list[Mock]
    real: list                         # list[(tool name, Pos)]: tools that run for real, in the sandbox
    body: list
    pos: Pos = NOPOS
    flow: Optional["FlowDecl"] = None  # the body as a flow returning Unit, built by the checker


@dataclass
class Expect:
    """`expect cond` in a test: the test fails here unless `cond` is true."""
    cond: object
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
class StateRead(Ident):
    """`thread.profile` (or `thread.profile.plan`): the thread's value of a declared `state`. `name` is the whole
    dotted name as written; `state` is the state's name and `path` the fields after it."""
    state: str = ""
    path: list = field(default_factory=list)


@dataclass
class Str:
    value: str
    pos: Pos = NOPOS


@dataclass
class Num:
    value: float
    pos: Pos = NOPOS
    is_float: bool = False             # written with a decimal point (`1.5`, `2.0`): Float; otherwise Int


@dataclass
class BoolLit:
    value: bool
    pos: Pos = NOPOS


@dataclass
class ListLit:
    items: list
    pos: Pos = NOPOS


@dataclass
class MapLit:
    """`["a": 1, "b": 2]`, or `[:]` with no entries."""
    keys: list                         # Text expressions, in the order written
    values: list
    pos: Pos = NOPOS

    @property
    def items(self) -> list:           # every expression in it, keys first
        return self.keys + self.values


@dataclass
class Index:
    target: object                     # a list
    index: object                      # an Int, counting from 0
    pos: Pos = NOPOS


@dataclass
class Field:
    target: object                     # a record, e.g. `xs[0].name` (plain `x.name` is a dotted Ident)
    name: str
    pos: Pos = NOPOS


@dataclass
class Call:
    name: str
    args: list = field(default_factory=list)
    awaited: bool = False
    pos: Pos = NOPOS
    review_type: Optional[list] = None  # `human.review(x)`: the type an edit must fit, as JSON (set by the checker)
    answer_type: Optional[list] = None  # `human.ask(q)`: the type the answer must fit, as JSON (set by the checker)
    calls_of: Optional[str] = None      # `calls(name)` in a test: how often `name` was called (set by the checker)
    loose: bool = False                 # `edited(v)` / `rejected(r)` / `received(v)` in a mock of a person or event
    as_float: bool = False              # `list.sum(xs)` of a list of Floats (set by the checker)
    payload_type: Optional[frozenset] = None  # `partial(x)`: the type its payload goes into (set by the checker)


@dataclass
class Quantity:
    """A duration such as `48h`: only as the argument of `time.sleep` or `event.wait` (else E090)."""
    text: str
    pos: Pos = NOPOS


@dataclass
class Eq:
    left: object
    right: object
    negate: bool = False
    pos: Pos = NOPOS


# ---- boolean operators, ordering comparisons, try ----
@dataclass
class BoolOp:
    op: str                            # "and" | "or"; the right side runs only when it decides the result
    left: object
    right: object
    pos: Pos = NOPOS


@dataclass
class Not:
    operand: object
    pos: Pos = NOPOS


@dataclass
class Compare:
    op: str                            # "<" | "<=" | ">" | ">="
    left: object
    right: object
    pos: Pos = NOPOS


@dataclass
class Arith:
    op: str                            # "+" | "-" | "*" | "/" | "%"; "+" also joins two Texts
    left: object
    right: object
    pos: Pos = NOPOS


@dataclass
class Neg:
    operand: object                    # an Int or a Float
    pos: Pos = NOPOS


@dataclass
class RecordField:
    name: str
    value: object
    pos: Pos = NOPOS


@dataclass
class RecordLit:
    """`{ a: e, b: e }`, or `{ base with a: e }` (a copy of the record `base` with those fields replaced)."""
    fields: list                       # list[RecordField], in the order written
    base: object = None                # the `with` form's record, or None
    pos: Pos = NOPOS
    type_name: Optional[str] = None    # the record type the checker found for it (set by the checker)


@dataclass
class ParFor:
    """`par for x in items max N { body }`: `body` once per item, in parallel, giving the list of results in the
    items' order."""
    name: str                          # bound to the item, inside `body` only
    items: object                      # an expression of list type
    max: int                           # a longer list fails the run before any item starts
    body: object                       # one expression
    pos: Pos = NOPOS


@dataclass
class Try:
    call: object                       # the Call whose failure becomes a value: ok(T) | failed(Error)
    pos: Pos = NOPOS


# ---------- statements ----------
@dataclass
class Let:
    name: str
    mut: bool
    value: object
    pos: Pos = NOPOS
    type: Optional[list] = None        # `let x: T = ...`: list[Variant], or None to take the value's type


@dataclass
class Assign:
    name: str
    value: object
    pos: Pos = NOPOS
    checked_type: Optional[frozenset] = None   # the binding's type, set by the checker for run time
    checked_decl: Optional[list] = None        # the binding's declared type as written (with limits), likewise


@dataclass
class StateWrite(Assign):
    """`thread.profile = value`: replaces the thread's value of a declared `state`. `path` is non-empty only for
    `thread.profile.plan = ...`, which the checker refuses (a state is written whole)."""
    state: str = ""
    path: list = field(default_factory=list)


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
class For:
    name: str                          # bound to each item in turn, inside the body only
    items: object                      # an expression of list type
    max: int                           # a longer list fails the run before the first iteration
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
    message: Any                       # an expression giving Text
    pos: Pos = NOPOS
    tool_error: bool = False           # `fail tool_error("...")` in a tool's mock (set by the checker): the tool failed


@dataclass
class Break:
    pos: Pos = NOPOS                   # leaves the innermost `loop` or `for`


@dataclass
class ExprStmt:
    expr: object
    pos: Pos = NOPOS


@dataclass
class Block:
    body: list
    pos: Pos = NOPOS
