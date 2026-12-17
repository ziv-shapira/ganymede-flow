"""Shared state, `err`/`warn`, the `run()` driver, and the module's constants."""
from __future__ import annotations

import difflib
import re
from dataclasses import dataclass
from typing import Optional

from .. import nodes as N
from ..diagnostics import Diagnostic
from ..stdlib import HELPERS
from ..typeops import TypeEnv
from .format import is_type_name

PRIMITIVES = {"Text", "Int", "Float", "Bool", "Unit"}
BOOL, INT, FLOAT = frozenset({"Bool"}), frozenset({"Int"}), frozenset({"Float"})
BUDGET_KEYS = {"cost", "time", "calls", "tokens"}
HOST_LANGS = {"python", "ts", "mcp"}
MCP_SERVER = re.compile(r"[A-Za-z0-9_-]+")       # a server's name in ganymede.toml ([mcp.NAME])
LIST_BUILTINS = {"list.len": 1, "list.append": 2, "list.contains": 2}     # name -> arity
WAITS = {"human.ask", "event.wait", "time.sleep"}       # suspend the run until an answer, an event or a time
BUILTINS = {"human.approve", "human.review", "text.of", "run.id", *LIST_BUILTINS, *WAITS, *HELPERS}
TEXT = frozenset({"Text"})
# What a test can mock besides agents and tools: people and events, each with the one argument it is given
MOCKABLE = {"human.approve": "value", "human.review": "value", "human.ask": "question", "event.wait": "event"}
LOOSE = ("rejected", "edited", "received")  # variants with a payload a mock of a person or an event may give
COUNTABLE = {"human.approve", "human.review", *WAITS}   # what `calls(name)` counts besides tools, agents, flows
INTERP = re.compile(r"\{([A-Za-z_][\w.]*)\}")

ERROR_KINDS = ("invalid_answer", "tool_error", "declined", "flow_failed")   # `Error.kind`, see errors.failure_of
# `partial(T)`: built in, with its payload type given wherever it is written (`-> Report | partial(Report)`),
# like `ok(T)` from `try`. A program that declares a plain `partial` keeps it as its own variant.
PARTIAL = "partial"
GENERIC = object()     # `variant_payload[PARTIAL]` when `partial` is the built-in one
# `type Error = { kind: invalid_answer | tool_error | declined | flow_failed, message: Text }`, built in
ERROR_TYPE = N.TypeDecl("Error", None, {"kind": [N.Variant(k) for k in ERROR_KINDS], "message": [N.Variant("Text")]})


@dataclass
class Var:
    type: Optional[frozenset]          # None = unknown
    mutable: bool = False
    decl: Optional[list] = None        # the declared type as written (list[Variant]), with its limits, if any


class CheckerCore:
    def __init__(self, program: N.Program, capabilities: Optional[dict] = None, mcp_servers=None):
        self.program = program
        self.capabilities = capabilities or {}   # ganymede.toml [capabilities]: made-up kinds enforced at run time
        # ganymede.toml [mcp.NAME] server names, or None when there is no manifest to check `= mcp` targets against
        self.mcp_servers = None if mcp_servers is None else set(mcp_servers)
        self.mcp_warned: set = set()             # MCP servers W008 has been reported for
        self.unenforced: set = set()             # made-up kinds already reported by W006
        self.builtins = BUILTINS
        # Variants whose payload type depends on where they come from, like `ok(Text)` from `try f(x)`:
        # the type-set member "ok(Text)" -> ("ok", {"Text"}). A `match` arm names them by the base name.
        self.generic: dict = {}
        self.diags: list = []
        self.types: dict = {}
        self.tenv = TypeEnv(self.types)  # limits and aliases, shared with run-time validation
        self.capsets: dict = {}
        self.callables: dict = {}      # tools, agents and flows share one namespace
        self.variants: set = set()
        self.payloads: dict = {}
        self.variant_payload: dict = {}  # variant declared in a `type` -> its payload type, or None (E003)
        self.known: set = set(PRIMITIVES)
        self.flow: Optional[N.FlowDecl] = None
        self.grants: list = []
        self.ret: frozenset = frozenset()
        self.list_elems: dict = {}     # canonical list type name, e.g. "[routine | urgent]" -> its element set
        self.map_vals: dict = {N.EMPTY_MAP: frozenset()}   # canonical map type name, e.g. "[Text: Int]" -> values
        self.loops = 0                 # how many `loop`/`for` bodies enclose the statement being checked
        self.handlers = 0              # how many `on_exceed` handlers enclose the statement being checked
        self.events: dict = {}         # event name -> EventDecl
        self.states: dict = {}         # state name -> StateDecl (`state profile: Profile per thread = ...`)
        # The declared type (list[Variant], limits kept) of where the expression being checked goes, if it is
        # written down: a typed `let`, an assignment, a `return`, a parameter. Read once by `expr` and cleared,
        # so only the outermost expression sees it; `human.ask` takes its answer type from it.
        self.dest: Optional[list] = None
        self.tests: dict = {}          # test name -> TestDecl
        self.in_test: Optional[N.TestDecl] = None   # the test being checked (its body or one of its mocks)
        self.in_mock: Optional[N.Mock] = None       # the mock being checked

    # ---------- reporting ----------
    @staticmethod
    def dym(name: str, candidates) -> Optional[str]:
        """'did you mean `x`?' for a mistyped name, or None when nothing is close."""
        close = difflib.get_close_matches(name, sorted(set(candidates)), n=1, cutoff=0.6)
        return f"did you mean `{close[0]}`?" if close else None

    def partial_built_in(self) -> bool:
        """`partial` is the built-in variant, not one the program declares without a payload."""
        return self.variant_payload.get(PARTIAL, GENERIC) is GENERIC

    def err(self, code, msg, pos, length=1, help=None, notes=None):
        self.diags.append(Diagnostic("error", code, msg, pos, length, help, notes or []))

    def warn(self, code, msg, pos, length=1, help=None, notes=None):
        self.diags.append(Diagnostic("warning", code, msg, pos, length, help, notes or []))

    # ---------- driver ----------
    def run(self) -> list:
        self.collect()
        for d in self.program.decls:
            if isinstance(d, N.TypeDecl):                  # names (E002) and limits (E078, E079) in its body
                for f in d.duplicate_fields:
                    self.err("E003", f"type `{d.name}` declares the field `{f.name}` twice", f.pos, len(f.name),
                             help="remove one, or rename it")
                for vs in [d.variants or []] + list((d.fields or {}).values()):
                    self.check_type(vs, d.pos)
                    for v in vs:
                        if v.payload is not None and is_type_name(v.name):
                            self.err("E002", f"`{v.name}` starts with a capital letter, so it names a type, "
                                             f"but a variant with a payload is declared here", d.pos, len(d.name),
                                     help=f"variants start with a lowercase letter: "
                                          f"`{v.name[:1].lower() + v.name[1:]}({v.payload})`")
            if isinstance(d, N.EventDecl):
                self.check_type(d.type, d.pos)
            if isinstance(d, N.StateDecl):
                self.check_state(d)
            if isinstance(d, N.CapsDecl):
                self.resolve(d.spec, seen=(d.name,))
            elif isinstance(d, N.ToolDecl):
                self.check_tool(d)
            elif isinstance(d, N.AgentDecl):
                self.check_agent(d)
        for d in self.program.decls:
            if isinstance(d, N.FlowDecl):
                self.check_flow(d)
        for d in self.program.decls:
            if isinstance(d, N.TestDecl):
                self.check_test(d)
        self.check_recursion()
        self.check_type_cycles()
        seen, out = set(), []
        for d in sorted(self.diags, key=lambda d: (d.pos.file, d.pos.line, d.pos.col, d.code)):
            key = (d.code, d.pos, d.message)
            if key not in seen:
                seen.add(key)
                out.append(d)
        return out
