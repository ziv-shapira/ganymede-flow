"""Semantic checks for ganymede-flow: names, types, and declared capabilities.

Capability rules (all static, nothing is inferred):
  E031  tool  ⊆ agent : every tool an agent lists needs a capability *kind* the agent's `uses` covers
  E032  agent ⊆ flow  : every agent a flow calls must have `uses` within the flow's `grants`
  E033  flow  ⊆ caller: a sub-flow's `grants` must be within the caller's `grants`
  E034  tool  ⊆ flow  : a tool called directly from a flow needs a kind covered by `grants`
  E062  a tool's `needs` must not carry a scope
  E063  a scoped grant covers a tool that has no `path` parameter, so the scope cannot be enforced
  E064  a `within` budget value is malformed ($0.50, 5min, 20, 60k)
  E066  a flow calls itself, directly or through other flows (no bound is possible)
  E067  an agent written in host code (`= python "m:f"`): reserved, not part of language 1
  E068  a flow that returns a value can reach its end without `return` or `fail`
  E069  an `if` condition that is not a Bool
  E071  `try` on a call that cannot fail in a way `try` catches
  E072  an operand of `and`, `or` or `not` that is not a Bool
  E073  `<`, `<=`, `>` or `>=` on values that are not both Int or both Float
  E074  a record literal whose fields match no declared record type, or several with nothing to pick one
  E075  a record literal that gives the same field twice, or a map literal the same key
  E076  an arithmetic operator on values it does not take (`+` takes two Ints, two Floats or two Texts)
  E077  `break` outside a `loop` or `for`
  E078  a limit that does not fit its type (`Int max 5`, `Text in 1..5`, `Float in 0..1`, `in 5..1`, `min 5 max 1`)
  E079  a `matching` regex that is invalid, or outside the subset JSON Schema and Python read the same way
  E080  a literal value outside the limits of the type it goes into
  E086  an unknown or repeated key in an agent's `with { ... }`
  E087  a malformed or conflicting value in an agent's `with { ... }`
  E088  an agent's `system` text that interpolates `{name}`
  E089  `human.ask` where nothing says what type the answer is
  E090  a duration outside `time.sleep` / `event.wait`, or one that is not a positive time
  E091  `event.wait` on an event that is not declared, or not named by a text literal
  E092  a `mock` or `real` in a test that names nothing it can replace, or names it twice
  E093  a test that may reach an agent, a tool, a person or an event it does not mock (or mark `real`)
  E094  a mock that calls an agent, a tool, a flow, a person or a wait (mocks only compute their answer)
  E095  `expect` outside a test or on something that is not a Bool; `calls(...)` outside a test or on a
        name that is not called
  E096  a prompt template whose tags do not pair up: `{for}`/`{if}` never closed, `{else}`/`{end}` with nothing open
  E097  a prompt's `{for}` over something that is not a list, or `{if}` on something that is not a Bool
  E098  a prompt's `{if x == v}` (or `!=`) where `x` is not a variant value, or has no variant `v`
  E099  `thread.NAME` where no `state NAME` is declared, a write to one field of a state (it is written whole), or
        a state's default that is not a plain value (it calls something, or reads a state)
  E100  a union with both a map and a record in it, at any depth (both are JSON objects)
  E101  an `= mcp` tool whose target is not "server:tool", or names a server ganymede.toml does not declare
  W008  a tool on an MCP server, which runs outside the sandbox (reported once per server)
  W007  a `mock` or `real` that nothing the test runs can reach
  W006  a tool needs a made-up kind (`db.write`) that ganymede.toml [capabilities] does not map to fs/net/shell
        grants, so nothing limits the tool while it runs

Scopes belong on grants (`uses` / `grants`), never on tools. A tool declares only the kind of
authority it needs (`needs [fs.write]`); whoever calls it narrows that with a scope
(`uses [fs.write("src/api/**")]`). Scopes can only shrink as authority flows down
(caller -> flow -> agent), and at runtime the caller's scopes are enforced against the
tool's `path` argument.
"""
from __future__ import annotations

import difflib
import fnmatch
import json
import re
from dataclasses import dataclass
from typing import Optional

from . import media
from . import nodes as N
from . import prompts as templates
from .agentsettings import parse_settings
from .budget import parse_budget, wait_seconds
from .diagnostics import Diagnostic
from .sandbox import is_enforced_kind, mapped_grants, scope_is_a_path
from .stdlib import HELPERS
from .typeops import TypeEnv, regex_problem, variants_to_json

PRIMITIVES = {"Text", "Int", "Float", "Bool", "Unit"}
BOOL, INT, FLOAT = frozenset({"Bool"}), frozenset({"Int"}), frozenset({"Float"})
BUDGET_KEYS = {"cost", "time", "calls", "tokens"}
HOST_LANGS = {"python", "ts", "mcp"}
MCP_SERVER = re.compile(r"[A-Za-z0-9_-]+")       # a server's name in ganymede.toml ([mcp.NAME])
LIST_BUILTINS = {"list.len": 1, "list.append": 2, "list.contains": 2}     # name -> arity
WAITS = {"human.ask", "event.wait", "time.sleep"}       # suspend the run until an answer, an event or a time
BUILTINS = {"human.approve", "human.review", "text.of", *LIST_BUILTINS, *WAITS, *HELPERS}
TEXT = frozenset({"Text"})
# What a test can mock besides agents and tools: people and events, each with the one argument it is given
MOCKABLE = {"human.approve": "value", "human.review": "value", "human.ask": "question", "event.wait": "event"}
LOOSE = ("rejected", "edited", "received")  # variants with a payload a mock of a person or an event may give
COUNTABLE = {"human.approve", "human.review", *WAITS}   # what `calls(name)` counts besides tools, agents, flows
INTERP = re.compile(r"\{([A-Za-z_][\w.]*)\}")

ERROR_KINDS = ("invalid_answer", "tool_error", "declined", "flow_failed")   # `Error.kind`, see errors.failure_of
# `type Error = { kind: invalid_answer | tool_error | declined | flow_failed, message: Text }`, built in
ERROR_TYPE = N.TypeDecl("Error", None, {"kind": [N.Variant(k) for k in ERROR_KINDS], "message": [N.Variant("Text")]})


# ---------- capability algebra ----------
def covers_kind(grant: N.Cap, need: N.Cap) -> bool:
    """Same kind of authority, ignoring scopes. Names nest by prefix: `fs` covers `fs.read`."""
    return need.name == grant.name or need.name.startswith(grant.name + ".")


def covers(grant: N.Cap, need: N.Cap) -> bool:
    """Does `grant` authorise `need`, scopes included? Used when authority is handed down
    (caller -> flow -> agent), where scopes may only shrink.

    - names nest by prefix:   `fs` covers `fs.read`
    - an unscoped grant covers any scope; a scoped grant never covers an unscoped need
    - scopes are compared with glob matching (an approximation of containment)
    """
    if not covers_kind(grant, need):
        return False
    if grant.scope is None:
        return True
    if need.scope is None:
        return False
    return fnmatch.fnmatchcase(need.scope, grant.scope)


def uncovered(grants: list, needs: list) -> list:
    return [n for n in needs if not any(covers(g, n) for g in grants)]


def uncovered_kind(grants: list, needs: list) -> list:
    """Like `uncovered`, but only the kind of authority has to match (tool needs carry no scope)."""
    return [n for n in needs if not any(covers_kind(g, n) for g in grants)]


def fmt_cap(c: N.Cap) -> str:
    return c.name if c.scope is None else f'{c.name}("{c.scope}")'


def fmt_caps(caps: list) -> str:
    return "[" + ", ".join(fmt_cap(c) for c in caps) + "]"


def fmt_t(ts: frozenset) -> str:
    return " | ".join(sorted(ts))


def leaves(name: str) -> list:
    """The type names a (possibly list or map) type name is built from: "[low | [Step]]" -> ["low", "Step"],
    "[Text: Int | none]" -> ["Int", "none"]."""
    if is_list(name):
        return [x for p in N.list_parts(name) for x in leaves(p)]
    if is_map(name):
        return [x for p in N.map_parts(name) for x in leaves(p)]
    return [name]


is_list, is_map = N.is_list, N.is_map


def is_type_name(name: str) -> bool:
    """Types start with a capital letter (`Text`, `Ticket`); variants with a lowercase one (`urgent`). A type from
    an import with `as` is written `gh.Issue`: its last part decides."""
    return name.rsplit(".", 1)[-1][:1].isupper()


@dataclass
class Var:
    type: Optional[frozenset]          # None = unknown
    mutable: bool = False
    decl: Optional[list] = None        # the declared type as written (list[Variant]), with its limits, if any


class Checker:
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

    # ---------- symbol collection ----------
    def collect(self):
        self.types["Error"] = ERROR_TYPE
        self.known.add("Error")
        self.types[media.IMAGE], self.types[media.DOCUMENT] = media.IMAGE_TYPE, media.DOCUMENT_TYPE
        self.known.update(media.MEDIA)
        self.variants.update(ERROR_KINDS)
        self.variants.update(("approved", "timed_out", "not_a_number", "none"))
        self.known.add("none")
        self.variant_payload["none"] = None            # `T?` is `T | none`; `none` is JSON's null
        for d in self.program.decls:
            if isinstance(d, N.EventDecl):
                self._define(self.events, d, "event")
                continue
            if isinstance(d, N.StateDecl):
                self._define(self.states, d, "state")
                continue
            if isinstance(d, N.TestDecl):
                self._define(self.tests, d, "test")
                continue
            if isinstance(d, N.TypeDecl):
                if d.name == "Error":
                    self.err("E003", "`Error` is built in and cannot be declared", d.pos, len(d.name),
                             help="choose another name; `Error` is what `try` gives back when a call fails")
                    continue
                if d.name in PRIMITIVES or d.name in media.MEDIA:
                    self.err("E003", f"`{d.name}` is a built-in type and cannot be declared", d.pos, len(d.name),
                             help="choose another name")
                    continue
                if not is_type_name(d.name):
                    self.err("E083", f"type `{d.name}` must start with a capital letter", d.pos, len(d.name),
                             help=f"write `{d.name[:1].upper() + d.name[1:]}`; lowercase names are variants")
                self._define(self.types, d, "type")
                self.known.add(d.name)
                for v in d.variants or []:
                    self._add_variant(v, d.pos)
                for vs in (d.fields or {}).values():
                    for v in vs:
                        self._add_variant(v, d.pos)
            elif isinstance(d, N.CapsDecl):
                self._define(self.capsets, d, "capability set")
            elif isinstance(d, (N.ToolDecl, N.AgentDecl, N.FlowDecl)):
                if d.name in self.builtins:
                    self.err("E003", f"`{d.name}` is built in and cannot be declared", d.pos, len(d.name),
                             help="choose another name")
                    continue
                self._define(self.callables, d, "tool/agent/flow")
        # `name(x)` builds a variant with a payload, so it must not also call a tool, agent or flow
        for name, d in self.callables.items():
            if name in self.payloads:
                self.err("E003", f"`{name}` is both a variant with a payload and a tool/agent/flow, "
                                 f"so `{name}(...)` would be ambiguous", d.pos, len(name),
                         help="rename one of them")

    def _define(self, table, d, kind):
        if d.name in table:
            first = table[d.name].pos
            where = f"{first.file}, line {first.line}" if first.file and first.file != d.pos.file else f"line {first.line}"
            self.err("E003", f"duplicate {kind} `{d.name}`", d.pos, len(d.name),
                     notes=[f"first defined at {where}"])
        else:
            table[d.name] = d

    def _add_variant(self, v: N.Variant, pos: N.Pos = N.NOPOS):
        # A name starting with a capital letter is a type, never a new variant: `summary: Txet` is a typo of a
        # type (E002), not a variant called `Txet`. Declared types are known already (see `collect`).
        bare = [n for n in leaves(v.name) if not is_type_name(n)]
        self.known.update(bare)
        self.variants.update(bare)                     # `[low | high]` declares `low` and `high` too
        if is_list(v.name) or is_map(v.name) or is_type_name(v.name):
            return
        # one variant, one payload: `done(Text)` in one type and `done(Int)` or plain `done` in another would
        # make `done(x)` and a `match` arm's binding ambiguous
        payload = v.payload
        if v.name in ("none", "some") and (payload or v.name == "some"):
            self.err("E003", f"`{v.name}` is built in: `none` is the missing value of an optional type (`T?`), "
                             f"and `some(x)` is the `match` arm for any other value", pos, len(v.name),
                     help="choose another name")
            return
        if v.name in self.variant_payload and self.variant_payload[v.name] != payload:
            other = self.variant_payload[v.name]
            fmt = lambda p: f"`{v.name}({p})`" if p else f"`{v.name}` without a payload"
            self.err("E003", f"variant `{v.name}` is declared as {fmt(payload)} here and as {fmt(other)} elsewhere",
                     pos, len(v.name), help="use one payload type for a variant everywhere, or rename one")
            return
        self.variant_payload[v.name] = payload
        if payload:
            self.payloads[v.name] = payload

    # ---------- types ----------
    def expand(self, name: str, seen=()) -> set:
        """Resolve aliases and unions to the set of concrete variant names. A list type becomes one canonical
        name whose elements are expanded too, so `[Ticket]` and `[routine | urgent]` are the same type."""
        if is_list(name):
            return {self.list_of(frozenset().union(*(self.expand(p, seen) for p in N.list_parts(name))))}
        if is_map(name):
            return {self.map_of(frozenset().union(*(self.expand(p, seen) for p in N.map_parts(name))))}
        d = self.types.get(name)
        if d is not None and d.variants is not None and name not in seen:
            out = set()
            for v in d.variants:
                out |= self.expand(v.name, seen + (name,))
            return out
        return {name}

    def type_set(self, variants: list) -> frozenset:
        out = set()
        for v in variants:
            out |= self.expand(v.name)
        return frozenset(out)

    def list_of(self, elems: frozenset) -> str:
        name = "[" + fmt_t(elems) + "]"                 # `[]` is the empty list, which fits every list type
        self.list_elems[name] = elems
        return name

    def map_of(self, vals: frozenset) -> str:
        name = "[Text: " + fmt_t(vals) + "]" if vals else N.EMPTY_MAP      # `[:]` fits every map type
        self.map_vals[name] = vals
        return name

    def vals(self, t: frozenset) -> frozenset:
        """The value types of a map type (all of them, if it may be one of several map types)."""
        return frozenset().union(*(self.map_vals[n] for n in t if is_map(n)))

    def plain_record(self, t: frozenset) -> Optional[str]:
        """The record type in `t` whose values are untagged JSON objects (and plain dicts at run time): the one
        record when every other member is `none`, a Text, number, Bool, list or map (`Profile?`). Any other
        member, a variant or a second record, makes records in `t` tagged `{"variant": ..., "value": ...}`."""
        others = [n for n in t if n != "none" and n not in PRIMITIVES and not is_list(n) and not is_map(n)]
        if len(others) == 1 and others[0] in self.types and self.types[others[0]].fields is not None:
            return others[0]
        return None

    def gen(self, base: str, payload: frozenset) -> str:
        """The type-set member for a variant whose payload type is given here, e.g. `ok(Text)`."""
        name = f"{base}({fmt_t(payload)})"
        self.generic[name] = (base, payload)
        return name

    def base(self, member: str) -> str:
        """The variant name a `match` arm uses for a type-set member: `ok` for `ok(Text)`."""
        return self.generic[member][0] if member in self.generic else member

    def elems(self, t: frozenset) -> frozenset:
        """The element types of a list type (all of them, if it may be one of several list types)."""
        return frozenset().union(*(self.list_elems[n] for n in t if is_list(n)))

    def fits(self, t: frozenset, into: frozenset) -> bool:
        """Every variant `t` may be has a place in `into`. Lists fit by their elements: `[routine]` fits
        `[routine | urgent]`, which is safe because lists are never changed in place."""
        def one(x, y):
            return x == y or (is_list(x) and is_list(y) and self.fits(self.list_elems[x], self.list_elems[y])) \
                or (is_map(x) and is_map(y) and self.fits(self.map_vals[x], self.map_vals[y]))
        return all(any(one(x, y) for y in into) for x in t)

    def overlaps(self, a: frozenset, b: frozenset) -> bool:
        """Can a value of type `a` ever equal one of type `b`? (Any two list types can: both may be empty; so can
        any two map types.)"""
        return bool(a & b) or (any(map(is_list, a)) and any(map(is_list, b))) \
            or (any(map(is_map, a)) and any(map(is_map, b)))

    def check_type(self, variants, pos):
        for v in variants:
            # with a payload, `v.name` is a variant being declared, not a type (a capital there is reported apart)
            for n in (v.payload,) if v.payload is not None else (v.name,):
                for leaf in leaves(n) if n else []:
                    if leaf not in self.known:
                        lower = leaf[:1].lower() + leaf[1:]
                        self.err("E002", f"unknown type `{leaf}`", pos, len(leaf),
                                 help=self.dym(leaf, self.known) or (
                                     f"declare it with `type {leaf} = ...`, or for a variant write `{lower}`: "
                                     f"variants start with a lowercase letter" if is_type_name(leaf) else None))
        self.check_limits_decl(variants)
        if all(leaf in self.known for v in variants for leaf in leaves(v.name)):
            self.check_map_union(variants, pos)

    def check_map_union(self, variants, pos):
        """E100: a union with a map and a record in it (at any depth): both are JSON objects, so an answer or a
        value could be either."""
        def unions(t: frozenset, depth=0):
            yield t
            if depth < 12:
                for n in t:
                    inner = self.list_elems.get(n) if is_list(n) else self.map_vals.get(n) if is_map(n) else None
                    if inner:
                        yield from unions(inner, depth + 1)
        for t in unions(self.type_set(variants)):
            maps = sorted(n for n in t if is_map(n))
            recs = sorted(n for n in t if n in self.types and self.types[n].fields is not None)
            if maps and recs:
                self.err("E100", f"a value of {fmt_t(t)} could be the map {maps[0]} or the record {recs[0]}, "
                                 f"which look the same in JSON", pos, 1,
                         help=f"wrap one of them in a variant: `found({recs[0]})`, or a record field")
                return

    # ---------- limits ----------
    def check_limits_decl(self, variants):
        """E078 for a limit that does not fit its type, E079 for a regex outside the portable subset."""
        for v in variants:
            lims = v.limits
            if not lims:
                continue
            is_type = v.name in PRIMITIVES or is_list(v.name) or is_map(v.name) or v.name in self.types
            if v.payload is not None or not is_type:
                self.err("E078", f"limits go on a type, but `{v.name}` is a variant", lims.pos, 1,
                         help="put the limit on its payload type through an alias: "
                              "`type Reason = Text max 200`, then `rejected(Reason)`")
                continue
            base = self.tenv.base(v.name)
            for word, n in (("max", lims.max), ("min", lims.min)):
                if n is not None and base != "Text" and not is_list(base):
                    self.err("E078", f"`{word}` limits a Text or a list, not {base}", lims.pos, 3,
                             help="for a number, use a range: `Int in 0..10`" if base in ("Int", "Float") else None)
            if lims.min is not None and lims.max is not None and lims.min > lims.max:
                self.err("E078", f"`min {lims.min}` is above `max {lims.max}`, so no value fits", lims.pos, 3,
                         help=f"write `min {lims.max} max {lims.min}`")
            if lims.range is not None:
                lo, hi = lims.range
                if base not in ("Int", "Float"):
                    self.err("E078", f"`in` limits an Int or a Float, not {base}", lims.pos, 2,
                             help="for a Text or a list, use `max N`" if base == "Text" or is_list(base) else None)
                elif (base == "Int") != isinstance(lo, int):
                    self.err("E078", f"the range of {'an Int' if base == 'Int' else 'a Float'} needs "
                                     f"{'whole numbers' if base == 'Int' else 'decimal points'} at both ends",
                             lims.pos, 2,
                             help=f"write `in {int(lo)}..{int(hi)}`" if base == "Int" else
                             f"write `in {float(lo)}..{float(hi)}`")
                elif lo > hi:
                    self.err("E078", f"the range {lo}..{hi} is empty: its low end is above its high end",
                             lims.pos, 2, help=f"write `in {hi}..{lo}`")
            if lims.pattern is not None:
                if base != "Text":
                    self.err("E078", f"`matching` limits a Text, not {base}", lims.pos, 8)
                else:
                    problem = regex_problem(lims.pattern)
                    if problem:
                        self.err("E079", f"the pattern {json.dumps(lims.pattern)}: {problem}", lims.pos, 8,
                                 help="the model reads it as a JSON Schema pattern and ganymede-flow checks it "
                                      "with Python, so only what both read the same way is allowed")

    def limit_chain(self, variants: Optional[list]) -> list:
        """The limits that apply to a value of a single-alternative type, through aliases:
        `Short max 10`, with `type Short = Text max 20`, gives both."""
        out, seen = [], 0
        while variants and len(variants) == 1 and variants[0].payload is None and seen < 12:
            v = variants[0]
            if v.limits:
                out.append(v.limits)
            d = self.types.get(v.name)
            variants = d.variants if d is not None else None
            seen += 1
        return out

    def check_literal(self, e, variants: Optional[list], env) -> None:
        """E080: a literal (a number, text or list written in place) outside the limits it goes into."""
        if not variants:
            return
        value = self.literal_value(e)
        if value is not None:
            for lims in self.limit_chain(variants):
                try:
                    self.tenv.check_value(lims, value, "the value")
                except Exception as err:                  # ValidationError: "the value: <why>"
                    self.err("E080", f"outside the limit of the type it goes into: {str(err).split(': ', 1)[1]}",
                             e.pos, 1)
                    return
        if isinstance(e, N.ListLit) and len(variants) == 1 and is_list(self.tenv.base(variants[0].name)):
            parts = N.list_parts(self.tenv.base(variants[0].name))
            if len(parts) == 1:
                for x in e.items:
                    self.check_literal(x, [N.Variant(parts[0])], env)

    @staticmethod
    def literal_value(e):
        """The value of a literal the checker can see: `5`, `-1.5`, `"abc"`, or a list literal (its length
        is what a limit checks)."""
        if isinstance(e, N.Num):
            return e.value
        if isinstance(e, N.Neg) and isinstance(e.operand, N.Num):
            return -e.operand.value
        if isinstance(e, N.Str):
            return e.value
        if isinstance(e, N.ListLit):
            return list(e.items)
        return None

    def range_of(self, e, env) -> Optional[tuple]:
        """The range a value is declared to be in (`score: Float in 0.0..1.0`), if it has one."""
        variants = None
        if isinstance(e, N.Ident):
            root, *path = e.name.split(".")
            var = env.get(root)
            if var is None:
                return None
            variants = var.decl
            if path:
                variants = self.field_decl(var.type, path)
        elif isinstance(e, N.Field):
            variants = self.field_decl(self.expr_quiet(e.target, env), e.name.split("."))
        for lims in self.limit_chain(variants):
            if lims.range is not None:
                return lims.range
        return None

    def field_decl(self, t: Optional[frozenset], path: list) -> Optional[list]:
        """The declared type of `x.a.b`, as written, given the type of `x`."""
        variants = None
        for seg in path:
            if t is None or len(t) != 1:
                return None
            d = self.types.get(next(iter(t)))
            if d is None or d.fields is None or seg not in d.fields:
                return None
            variants = d.fields[seg]
            t = self.type_set(variants)
        return variants

    def expr_quiet(self, e, env):
        """The type of `e` without reporting anything (it has been checked already)."""
        saved = list(self.diags)
        try:
            return self.expr(e, env)
        finally:
            self.diags = saved

    def warn_impossible_range(self, op: str, left, right, env, pos) -> None:
        """W004 when a declared range makes a comparison with a literal impossible: `score > 1.5`."""
        for var, lit, flip in ((left, right, False), (right, left, True)):
            value = self.literal_value(lit)
            if isinstance(value, list) or isinstance(value, str) or value is None:
                continue
            rng = self.range_of(var, env)
            if rng is None:
                continue
            lo, hi = rng
            o = {"<": ">", ">": "<", "<=": ">=", ">=": "<="}.get(op, op) if flip else op
            never = {"<": value <= lo, "<=": value < lo, ">": value >= hi, ">=": value > hi,
                     "==": not lo <= value <= hi}.get(o, False)
            if never:
                self.warn("W004", f"comparison is never true: the value is declared in {lo}..{hi}", pos, 1,
                          help="check the limit on its type, or the number compared with")
            return

    def check_sig(self, d):
        seen = set()
        for p in d.params:
            if p.name in seen:
                self.err("E003", f"`{d.name}` has two parameters called `{p.name}`", p.pos, len(p.name),
                         help="rename one of them")
            seen.add(p.name)
            self.check_type(p.type, p.pos)
        self.check_type(d.ret, d.pos)

    def check_type_cycles(self) -> None:
        """E081: a type that contains itself, directly or through other types, has no finite JSON Schema and
        no value an agent could write out."""
        graph = {}
        for name, d in self.types.items():
            refs = set()
            for vs in [d.variants or []] + list((d.fields or {}).values()):
                for v in vs:
                    for n in (v.name, v.payload):
                        if n:
                            refs.update(x for x in leaves(n) if x in self.types)
            graph[name] = refs
        reported: set = set()
        for start in graph:
            stack, seen = [(start, (start,))], set()
            while stack:
                n, path = stack.pop()
                for m in sorted(graph.get(n, ())):
                    if m == start:
                        if not reported & set(path):
                            d = self.types[start]
                            self.err("E081", f"type `{start}` contains itself: {' -> '.join(path + (start,))}",
                                     d.pos, len(start),
                                     help="recursive types are not supported; use a list or an id field instead")
                            reported.update(path)
                    elif m not in seen:
                        seen.add(m)
                        stack.append((m, path + (m,)))

    # ---------- capabilities ----------
    def resolve(self, spec: Optional[N.CapSpec], seen=()) -> list:
        if spec is None:
            return []
        out = []
        if spec.set_ref:
            out += self._expand_set(spec.set_ref, spec.pos, seen)
        for c in spec.caps:
            if c.scope is None and c.name in self.capsets:
                out += self._expand_set(c.name, spec.pos, seen)
            else:
                out.append(c)
        return out

    def _expand_set(self, name, pos, seen):
        if name in seen:
            self.err("E005", f"capability set `{name}` refers to itself", pos, len(name))
            return []
        d = self.capsets.get(name)
        if d is None:
            self.err("E004", f"unknown capability set `{name}`", pos, len(name),
                     help=self.dym(name, self.capsets))
            return []
        return self.resolve(d.spec, seen + (name,))

    def check_budget(self, budget, pos):
        for k in budget or {}:
            if k not in BUDGET_KEYS:
                self.err("E060", f"unknown budget key `{k}`", pos, len(k),
                         help=f"valid keys: {', '.join(sorted(BUDGET_KEYS))}")
        for key, msg in parse_budget(budget)[1]:
            if key in BUDGET_KEYS:
                self.err("E064", msg, pos, len(key),
                         help="examples: cost: $0.50   time: 5min   calls: 20   tokens: 60k")

    # ---------- declarations ----------
    def check_tool(self, t: N.ToolDecl):
        self.check_sig(t)
        for need in self.resolve(t.needs):
            if need.scope is not None:
                self.err("E062",
                         f"tool `{t.name}` declares a scope on {fmt_cap(need)}; "
                         f"scopes belong on grants, not on tools",
                         t.pos, len(t.name),
                         help=f"write `needs [{need.name}]` and scope the caller instead, "
                              f"e.g. `uses [{fmt_cap(need)}]`")
            if (t.host_lang != "mcp" and not is_enforced_kind(need.name) and need.name not in self.unenforced
                    and mapped_grants(need.name, self.capabilities) is None):
                self.unenforced.add(need.name)
                self.warn("W006",
                          f"`{need.name}` is checked before the run, but nothing limits what tool `{t.name}` "
                          f"does with it while it runs",
                          t.pos, len(t.name),
                          help=f'say what it may touch in ganymede.toml: [capabilities] "{need.name}" = '
                               f"['net(\"host\")'] (fs, net or shell grants), or [] if it needs none")
        if t.host_lang not in HOST_LANGS:
            self.err("E061", f"unknown host language `{t.host_lang}`", t.pos, len(t.name),
                     help=f"use one of: {', '.join(sorted(HOST_LANGS))}")
        if t.host_lang == "mcp":
            self.check_mcp_tool(t)

    def check_mcp_tool(self, t: N.ToolDecl):
        """E101 for a target that is not `server:tool` or names a server ganymede.toml does not declare; W008, once
        per server, because ganymede-flow cannot sandbox an MCP server: `needs` are checked before the run only."""
        server, sep, name = t.host_target.partition(":")
        if not sep or not MCP_SERVER.fullmatch(server) or not name:
            self.err("E101", f'tool `{t.name}`: an MCP tool is written `= mcp "server:tool"`, not '
                             f'"{t.host_target}"', t.pos, len(t.name),
                     help='name a server declared in ganymede.toml ([mcp.github]) and one of its tools: '
                          '`= mcp "github:search_issues"`')
            return
        if self.mcp_servers is not None and server not in self.mcp_servers:
            self.err("E101", f"tool `{t.name}` runs on MCP server `{server}`, which ganymede.toml does not declare",
                     t.pos, len(t.name),
                     help=self.dym(server, self.mcp_servers) or
                     f'declare it: [mcp.{server}] with command = ["..."] (a local server) or url = "https://..."')
            return
        if server not in self.mcp_warned:
            self.mcp_warned.add(server)
            self.warn("W008", f"MCP server `{server}` runs outside ganymede-flow's sandbox: the `needs` of its tools are "
                              f"checked before the run, but not enforced while they run", t.pos, len(t.name),
                      help=f"give the server only the access it needs (its own settings, a token with narrow "
                           f"scopes); tool `{t.name}` and the others on `{server}` are trusted to stay within it")

    def check_agent(self, a: N.AgentDecl):
        self.check_sig(a)
        self.check_budget(a.budget, a.pos)
        if a.memory is not None and a.memory < 1:
            self.err("E085", f"agent `{a.name}` has `memory {a.memory}`; it must remember at least 1 exchange",
                     a.pos, len(a.name), help="write `memory 1` or more, or leave `memory` out")
        for code, s, msg, help_ in parse_settings(a.settings)[1]:
            self.err(code, msg, s.pos if s.pos.line else a.pos, len(s.key), help=help_)
        uses = self.resolve(a.uses)
        needs_all = []
        for tname in a.tools:
            t = self.callables.get(tname)
            if isinstance(t, (N.AgentDecl, N.FlowDecl)):
                # an agent or flow it may call: its authority is handed down, so it must be within `uses`,
                # scopes included, as for an agent or flow a flow calls (E032, E033)
                kind = "agent" if isinstance(t, N.AgentDecl) else "flow"
                need = self.resolve(t.uses if kind == "agent" else t.grants)
                needs_all += need
                missing = uncovered(uses, need)
                if missing:
                    self.err("E031",
                             f"{kind} `{tname}` needs {fmt_caps(missing)}, but agent `{a.name}` does not declare it",
                             a.pos, len(a.name),
                             notes=[f"`{a.name}` declares uses {fmt_caps(uses)}",
                                    f"`{tname}` requires {fmt_caps(need)} (declared at line {t.pos.line})"],
                             help=f"add {fmt_caps(missing)} to `uses`, or remove `{tname}` from `tools`")
                continue
            if not isinstance(t, N.ToolDecl):
                self.err("E001", f"unknown tool `{tname}`", a.pos, len(a.name),
                         help=self.dym(tname, [n for n, d in self.callables.items()
                                               if isinstance(d, (N.ToolDecl, N.AgentDecl, N.FlowDecl))]))
                continue
            needs = self.resolve(t.needs)
            needs_all += needs
            missing = uncovered_kind(uses, needs)
            self.check_scopable(uses, t, a.pos, len(a.name), f"agent `{a.name}`")
            if missing:
                self.err("E031",
                         f"tool `{tname}` needs {fmt_caps(missing)}, "
                         f"but agent `{a.name}` does not declare it",
                         a.pos, len(a.name),
                         notes=[f"`{a.name}` declares uses {fmt_caps(uses)}",
                                f"`{tname}` is declared at line {t.pos.line}"],
                         help=f"add {fmt_caps(missing)} to `uses`, "
                              f"or remove `{tname}` from `tools`")
        if any(media.media_kind(p.type) for p in a.params):
            needs_all.append(N.Cap("fs.read"))      # it reads the files of its Image and Document parameters
        for u in uses:
            if not any(covers_kind(u, n) for n in needs_all):
                self.warn("W001",
                          f"agent `{a.name}` declares {fmt_cap(u)} but none of its tools need it",
                          a.pos, len(a.name),
                          help="drop it from `uses` (least privilege)")
        if a.host is not None:
            self.err("E067", f"agent `{a.name}` is written in host code, which language 1 does not support",
                     a.pos, len(a.name),
                     help=f"give it a prompt `{{ \"...\" }}`, or declare host code as a `tool` and call that")
        if a.prompt is not None:
            self.check_prompt(a)

    def prompt_pos_at(self, a: N.AgentDecl, offset: int) -> N.Pos:
        """Where character `offset` of an agent's prompt is in its source (the .gmd file or the prompt file)."""
        pp = a.prompt_pos if a.prompt_pos.line else a.pos
        if a.prompt_at is None:              # "...": one line; +1 skips the quote (exact unless escapes come first)
            return N.Pos(pp.line, pp.col + 1 + offset, pp.file)
        line, col, indent = a.prompt_at
        before = a.prompt[:offset]
        nl = before.count("\n")
        file = a.prompt_key or pp.file
        if nl == 0:
            return N.Pos(line, col + offset, file)
        return N.Pos(line + nl, 1 + indent + len(before) - before.rfind("\n") - 1, file)

    def check_prompt(self, a: N.AgentDecl) -> None:
        """A prompt is a template (prompts.py): its tags are well formed (E096), it inserts only parameters and
        loop variables (E050) and their fields (E018), `{for}` goes over a list and `{if}` tests a Bool (E097),
        and `{if x == v}` compares a variant value with one of its variants (E098)."""
        nodes, errors = templates.parse(a.prompt)
        a.template = nodes
        for e in errors:
            self.err("E096", f"prompt of `{a.name}`: {e.message}", self.prompt_pos_at(a, e.at), e.length,
                     help=e.help or None)
        params = {p.name: self.type_set(p.type) for p in a.params}

        def path_type(path: str, at: N.Pos, length: int, scope: dict):
            root, *rest = path.split(".")
            if root in scope:
                t = scope[root]
            elif root in params:
                t = params[root]
            else:
                names = sorted(set(params) | set(scope))
                self.err("E050", f"prompt of `{a.name}` uses unknown variable `{path}`", at, length,
                         help=f"in scope here: {', '.join(names) or '(none)'}")
                return None
            for seg in rest:                     # `{ticket.titel}`: E018, as in a flow
                t = self.field_type(t, seg, N.Ident("{" + path + "}", at))
            return t

        def visit(n, scope):
            at = self.prompt_pos_at(a, n.at)
            if isinstance(n, templates.Insert):
                path_type(n.path, at, n.length, scope)
                return None
            if isinstance(n, templates.For):
                t = path_type(n.items, at, n.length, scope)
                if t is not None and (not t or not all(map(is_list, t))):
                    self.err("E097", f"prompt of `{a.name}`: `{{for}}` needs a list, but `{n.items}` is {fmt_t(t)}",
                             at, n.length, help="repeat over a list parameter or field")
                    return None
                return self.elems(t) if t is not None else None
            t = path_type(n.cond, at, n.length, scope)
            if n.variant is not None:
                if t is None:
                    return None
                test = n.tag[1:-1]
                if not t or not all(m in self.variants for m in t):
                    self.err("E098", f"prompt of `{a.name}`: `{{{test}}}` compares with a variant, but `{n.cond}` "
                                     f"is {fmt_t(t)}", at, n.length,
                             help="compare a value whose type is a set of variants, like `low | high`")
                elif n.variant not in t:
                    self.err("E098", f"prompt of `{a.name}`: `{{{test}}}` can never be true: {fmt_t(t)} has no "
                                     f"variant `{n.variant}`", at, n.length,
                             help=self.dym(n.variant, sorted(t)) or f"variants: {fmt_t(t)}")
                return None
            if t is not None and t != BOOL:
                self.err("E097", f"prompt of `{a.name}`: `{{if}}` needs a Bool, but `{n.cond}` is {fmt_t(t)}",
                         at, n.length, help="test a Bool parameter or field; compute one in the flow if needed")
            return None

        templates.walk(nodes, visit)

    def check_scopable(self, held: list, tool: N.ToolDecl, pos, length, holder: str):
        """A scope is enforced against the tool's `path` argument; no `path`, no enforcement."""
        if any(p.name == "path" for p in tool.params):
            return
        for need in self.resolve(tool.needs):
            if not scope_is_a_path(need.name):
                continue                     # net and shell scopes are checked by the workers as the tool runs
            rel = [g for g in held if covers_kind(g, need)]
            if rel and all(g.scope is not None for g in rel):
                self.err("E063",
                         f"{holder} scopes {need.name} to {fmt_caps(rel)}, but tool `{tool.name}` "
                         f"has no `path` parameter, so the scope cannot be enforced",
                         pos, length,
                         help="add a `path: Text` parameter to the tool, or grant it unscoped")
                return

    def check_flow(self, f: N.FlowDecl):
        self.check_sig(f)
        self.check_budget(f.budget, f.pos)
        self.flow = f
        self.grants = self.resolve(f.grants)
        self.ret = self.type_set(f.ret)
        env = {p.name: Var(self.type_set(p.type), decl=p.type) for p in f.params}
        self.loops = 0
        self.block(f.body, env)
        if self.ret != frozenset({"Unit"}) and not self.ends(f.body):
            self.err("E068", f"flow `{f.name}` can reach its end without `return` or `fail`",
                     f.pos, len(f.name),
                     notes=[f"`{f.name}` returns {fmt_t(self.ret)}, so every path must end in `return` or `fail`"],
                     help="add a `return` (or `fail \"...\"`) at the end, or to each branch that lacks one")

    # ---------- tests ----------
    def check_test(self, t: N.TestDecl) -> None:
        """A test's body is checked like a flow that returns nothing and may call anything (its flows still need
        their own grants); its mocks like small flows that only compute. Whatever it may reach that would call a
        model, a tool, a person or the outside must be mocked (tools may run for real instead)."""
        self.in_test = t
        try:
            mocked: dict = {}
            for m in t.mocks:
                self.check_mock(m, mocked)
            real: dict = {}
            for name, pos in t.real:
                d = self.callables.get(name)
                if not isinstance(d, N.ToolDecl):
                    what = ("a flow, which runs in a test anyway" if isinstance(d, N.FlowDecl) else
                            "an agent; mock it instead" if isinstance(d, N.AgentDecl) else "not a declared tool")
                    self.err("E092", f"`real {name}`: `{name}` is {what}", pos, len(name),
                             help=None if d is not None else self.dym(name, [n for n, x in self.callables.items()
                                                                            if isinstance(x, N.ToolDecl)]))
                elif name in real or name in mocked:
                    self.err("E092", f"`{name}` is {'mocked' if name in mocked else 'marked real'} already in this "
                                     f"test", pos, len(name), help="keep one")
                else:
                    real[name] = d
            t.flow = N.FlowDecl(f'test "{t.name}"', [], [N.Variant("Unit")], t.body, pos=t.pos)
            self.check_flow(t.flow)
            for name, via in self.unmocked(t.body, mocked, real):
                d = self.callables.get(name)
                kind = "agent" if isinstance(d, N.AgentDecl) else "tool" if isinstance(d, N.ToolDecl) else None
                how = (f"mock it (`mock {name}(...) = ...`)" + (f", or run it with `real {name}`" if kind == "tool"
                                                                else ""))
                what = f"{kind} `{name}`" if kind else f"`{name}`"
                self.err("E093", f"test \"{t.name}\" may call {what}{f' (through `{via}`)' if via else ''}, "
                                 f"but does not mock it", t.pos, len(t.name) + 2,
                         help=f"tests call no model, tool, person or outside system on their own: {how}")
        finally:
            self.in_test = None

    def check_mock(self, m: N.Mock, mocked: dict) -> None:
        d = self.callables.get(m.name)
        if m.name in mocked:
            self.err("E092", f"`{m.name}` is mocked twice in this test", m.pos, len(m.name),
                     help="one mock answers every call; use `if` or `match` on its arguments to vary the answer")
            return
        if m.name in MOCKABLE:
            params = [N.Param(MOCKABLE[m.name], [N.Variant("Text")] if m.name in ("human.ask", "event.wait")
                              else [N.Variant("Unit")], m.pos)]
            ret = None                     # what fits depends on the call: checked when the test runs
        elif isinstance(d, (N.AgentDecl, N.ToolDecl)):
            params, ret = d.params, d.ret
        else:
            what = ("a flow: flows run in a test; mock the agents and tools it calls" if isinstance(d, N.FlowDecl)
                    else "built in and cannot be mocked" if m.name in self.builtins else "not declared")
            self.err("E092", f"`mock {m.name}`: `{m.name}` is {what}", m.pos, len(m.name),
                     help=self.dym(m.name, [*self.callables, *MOCKABLE]) if d is None and m.name not in self.builtins
                     else None)
            return
        mocked[m.name] = m
        if m.params and len(m.params) != len(params):
            self.err("E014", f"`{m.name}` takes {len(params)} argument(s), but its mock names {len(m.params)}",
                     m.pos, len(m.name), help="name every argument, or none: `mock f() = ...`")
        names = m.params if len(m.params) == len(params) else []
        env = {}
        for n, p in zip(names, params):
            unknown = m.name in ("human.approve", "human.review")     # the value shown: any type
            env[n] = Var(None if unknown else self.type_set(p.type), decl=None if unknown else p.type)
        m.flow = N.FlowDecl(f"mock {m.name}", [N.Param(n, p.type, p.pos) for n, p in zip(names, params)],
                            ret if ret is not None else [N.Variant("Unit")], m.body, pos=m.pos)
        saved = (self.flow, self.grants, self.ret, self.loops)
        self.flow, self.grants, self.loops, self.in_mock = m.flow, [], 0, m
        self.ret = self.type_set(ret) if ret is not None else None
        try:
            self.block(m.body, env)
            if not self.ends(m.body):
                self.err("E068", f"the mock of `{m.name}` can reach its end without `return`", m.pos, len(m.name),
                         help="end every path with `return value` (or write `mock f(x) = value`)")
        finally:
            self.flow, self.grants, self.ret, self.loops = saved
            self.in_mock = None

    def unmocked(self, body, mocked: dict, real: dict) -> list:
        """(name, the flow it is called through or None) for each agent, tool, person or event wait a test's body
        may reach, through the flows it calls, that it neither mocks nor runs for real."""
        todo: list = []
        direct: set = set()
        self._calls_in(body, direct)
        todo = [(n, None) for n in sorted(direct)]
        seen, out = set(), []
        while todo:
            name, via = todo.pop(0)
            if name in seen:
                continue
            seen.add(name)
            if name in mocked:
                continue
            d = self.callables.get(name)
            if isinstance(d, N.FlowDecl):
                inner: set = set()
                self._calls_in(d.body, inner)
                todo += [(n, via or name) for n in sorted(inner)]
            elif isinstance(d, N.AgentDecl) or (isinstance(d, N.ToolDecl) and name not in real):
                out.append((name, via))
            elif d is None and name in MOCKABLE:
                out.append((name, via))
        for name, m in mocked.items():
            if name not in seen:
                self.warn("W007", f"the mock of `{name}` is never used: nothing this test runs calls `{name}`",
                          m.pos, len(name), help="remove it, or call what uses it")
        for name, pos in self.in_test.real if self.in_test else []:
            if name in real and name not in seen:
                self.warn("W007", f"`real {name}` is never used: nothing this test runs calls `{name}`", pos,
                          len(name), help="remove it")
        return out

    def ends(self, stmts) -> bool:
        """Does every path through these statements end in `return` or `fail`?"""
        return any(self._ends(s) for s in stmts)

    def _ends(self, s) -> bool:
        if isinstance(s, (N.Return, N.Fail)):
            return True
        if isinstance(s, N.Block):
            return self.ends(s.body)
        if isinstance(s, N.If):
            return bool(s.orelse) and self.ends(s.then) and self.ends(s.orelse)
        if isinstance(s, N.Match):                  # coverage itself is E013's job
            return bool(s.arms) and all(self._ends(a.body) for a in s.arms)
        if isinstance(s, N.Within):                 # a caught breach continues after the block
            return self.ends(s.body) and (s.on_exceed is None or self.ends(s.on_exceed))
        return False                                # `loop max N` may run out; `par` binds only

    # ---------- state (`state NAME: T per thread = ...`) ----------
    def check_state(self, d: N.StateDecl) -> None:
        """Its type exists, and its default is a plain value of that type (E099 if it calls or reads anything)."""
        self.check_type(d.type, d.pos)
        declared = self.type_set(d.type)
        effects: set = set()
        self._calls_in(d.default, effects)
        effects = {n for n in effects if n not in self.payloads}
        if effects:
            self.err("E099", f"the default of state `{d.name}` must be a plain value, but it uses "
                             f"{', '.join(f'`{n}`' for n in sorted(effects))}", d.pos, len(d.name),
                     help="write the value itself, like `{ name: \"\", visits: 0 }`; a flow can write the real one")
            return
        self.dest = d.type
        t = self.expr(d.default, {}, declared)
        self.check_literal(d.default, d.type, {})
        if t is not None and not self.fits(t, declared):
            self.err("E012", f"state `{d.name}` is declared {fmt_t(declared)}, but its default is {fmt_t(t)}",
                     d.pos, len(d.name))

    def state_decl(self, e) -> Optional[N.StateDecl]:
        """The `state` that `thread.NAME` (read or written) names, or None after reporting E099."""
        d = self.states.get(e.state)
        if d is None:
            names = sorted(self.states)
            self.err("E099", f"`thread.{e.state}`: no `state {e.state}` is declared", e.pos, len(e.name),
                     help=self.dym(e.state, names) or (f"declared states: {', '.join(names)}" if names else
                                                       f"declare it: `state {e.state}: Type per thread = value`"))
        if self.in_mock is not None:
            self.err("E094", f"mock of `{self.in_mock.name}` uses `thread.{e.state}`: mocks only compute their "
                             f"answer", e.pos, len(e.name), help="give the value the mock should answer directly")
        return d

    def state_write(self, s: N.StateWrite, env) -> None:
        d = self.state_decl(s)
        if s.path:
            self.err("E099", f"`{s.name} = ...` writes one field of state `{s.state}`, but a state is written "
                             f"whole", s.pos, len(s.name),
                     help=f"write `thread.{s.state} = {{ thread.{s.state} with {s.path[0]}: ... }}`")
        declared = self.type_set(d.type) if d is not None else None
        s.checked_type, s.checked_decl = declared, d.type if d is not None else None
        self.dest = s.checked_decl if not s.path else None
        t = self.expr(s.value, env, declared if not s.path else None)
        if d is None or s.path:
            return
        self.check_literal(s.value, d.type, env)
        if t is not None and not self.fits(t, declared):
            self.err("E012", f"state `{s.state}` is {fmt_t(declared)}, but is assigned {fmt_t(t)}",
                     s.pos, len(s.name))

    def state_in(self, node) -> Optional[str]:
        """A state that `node` may read or write, directly or through the flows it calls (and the flows agents
        may call as tools), or None. A run that may touch one needs a thread."""
        todo, seen = set(), set()
        self._calls_in(node, todo)
        while todo:
            name = todo.pop()
            if name in seen:
                continue
            seen.add(name)
            if name.startswith("thread."):
                return name[len("thread."):]
            d = self.callables.get(name)
            if isinstance(d, N.FlowDecl):
                self._calls_in(d.body, todo)
            elif isinstance(d, N.AgentDecl):
                todo.update(d.tools)
        return None

    # ---------- recursion ----------
    def _calls_in(self, node, out: set) -> None:
        """Names of everything called anywhere inside a statement or expression; a state read or written counts as
        `thread.NAME`."""
        if isinstance(node, (N.StateRead, N.StateWrite)):
            out.add(f"thread.{node.state}")
        if isinstance(node, list):
            for x in node:
                self._calls_in(x, out)
        elif isinstance(node, N.Call):
            out.add(node.name)
            self._calls_in(node.args, out)
        elif isinstance(node, (N.Eq, N.BoolOp, N.Compare, N.Arith)):
            self._calls_in([node.left, node.right], out)
        elif isinstance(node, (N.Not, N.Neg)):
            self._calls_in(node.operand, out)
        elif isinstance(node, N.Try):
            self._calls_in(node.call, out)
        elif isinstance(node, (N.Let, N.Assign)):
            self._calls_in(node.value, out)
        elif isinstance(node, N.Return):
            self._calls_in(node.value, out)
        elif isinstance(node, N.Fail):
            self._calls_in(node.message, out)
        elif isinstance(node, N.ExprStmt):
            self._calls_in(node.expr, out)
        elif isinstance(node, N.Expect):
            self._calls_in(node.cond, out)
        elif isinstance(node, N.If):
            self._calls_in([node.cond, node.then, node.orelse], out)
        elif isinstance(node, N.Match):
            self._calls_in([node.subject] + [a.body for a in node.arms], out)
        elif isinstance(node, (N.Loop, N.Block)):
            self._calls_in(node.body, out)
        elif isinstance(node, (N.For, N.ParFor)):
            self._calls_in([node.items, node.body], out)
        elif isinstance(node, (N.ListLit, N.MapLit)):
            self._calls_in(node.items, out)
        elif isinstance(node, N.Index):
            self._calls_in([node.target, node.index], out)
        elif isinstance(node, N.Field):
            self._calls_in(node.target, out)
        elif isinstance(node, N.RecordLit):
            self._calls_in([node.base] + [f.value for f in node.fields], out)
        elif isinstance(node, N.Par):
            self._calls_in(node.lets, out)
        elif isinstance(node, N.Within):
            self._calls_in([node.body, node.on_exceed or []], out)

    def memory_agent_in(self, node, per_thread: bool = False) -> Optional[str]:
        """A memory agent (with `per_thread`, a `memory N per thread` one) that `node` may call, directly or through
        the flows and agents it calls, or None."""
        todo, seen = set(), set()
        self._calls_in(node, todo)
        while todo:
            name = todo.pop()
            if name in seen:
                continue
            seen.add(name)
            d = self.callables.get(name)
            if isinstance(d, N.AgentDecl) and d.memory and (d.per_thread or not per_thread):
                return name
            if isinstance(d, N.FlowDecl):
                self._calls_in(d.body, todo)
            elif isinstance(d, N.AgentDecl):
                todo.update(d.tools)                  # agents and flows it may call as tools
        return None

    def check_parallel_memory(self, node, what: str, pos) -> None:
        """E084: parallel calls would race to add to one conversation, so what each saw would depend on timing."""
        name = self.memory_agent_in(node)
        if name is not None:
            self.err("E084", f"agent `{name}` has `memory`, so it cannot be called inside {what}", pos, 3,
                     help="call it before or after, or drop `memory` from it")

    def check_recursion(self) -> None:
        """E066: a flow or agent that can reach itself, through flows it calls and the agents and flows agents may
        call as tools. Only flows and agents that are part of such a cycle are reported."""
        nodes = {n: d for n, d in self.callables.items() if isinstance(d, (N.FlowDecl, N.AgentDecl))}
        graph = {}
        for n, d in nodes.items():
            called: set = set()
            if isinstance(d, N.FlowDecl):
                self._calls_in(d.body, called)
            else:
                called.update(d.tools)
            graph[n] = sorted(c for c in called if c in nodes)
        for start, d in nodes.items():
            seen, stack = set(), list(graph[start])
            while stack:
                n = stack.pop()
                if n == start:
                    what = "flow" if isinstance(d, N.FlowDecl) else "agent"
                    self.err("E066", f"{what} `{start}` calls itself, directly or through other flows and agents, "
                                     f"so nothing bounds how long it runs",
                             d.pos, len(start),
                             help="use `loop max N` for repetition instead of recursion" if what == "flow" else
                                  "an agent cannot reach itself through its `tools`; remove one of the calls")
                    break
                if n not in seen:
                    seen.add(n)
                    stack.extend(graph[n])

    # ---------- statements ----------
    def block(self, stmts, env):
        env = dict(env)
        for s in stmts:
            self.stmt(s, env)

    def stmt(self, s, env):
        if isinstance(s, N.Let):
            env[s.name] = Var(self.let_type(s, env), s.mut, s.type)
        elif isinstance(s, N.StateWrite):
            self.state_write(s, env)
        elif isinstance(s, N.Assign):
            v = env.get(s.name)
            s.checked_type = v.type if v is not None else None
            s.checked_decl = v.decl if v is not None else None
            self.dest = s.checked_decl
            t = self.expr(s.value, env, s.checked_type)
            self.check_literal(s.value, s.checked_decl, env)
            if v is None:
                self.err("E001", f"unknown variable `{s.name}`", s.pos, len(s.name),
                         help=self.dym(s.name, env))
            elif not v.mutable:
                self.err("E015", f"cannot assign to immutable binding `{s.name}`",
                         s.pos, len(s.name), help=f"declare it with `let mut {s.name} = ...`")
            elif v.type is not None and t is not None and not self.fits(t, v.type):
                self.err("E012", f"`{s.name}` has type {fmt_t(v.type)}, "
                                 f"but is assigned {fmt_t(t)}", s.pos, len(s.name))
        elif isinstance(s, N.If):
            t = self.expr(s.cond, env)
            if t is not None and t != frozenset({"Bool"}):
                self.err("E069", f"`if` needs a Bool, but this condition is {fmt_t(t)}", s.pos, 2,
                         help="compare it (`x == value`), or `match` on its variants")
            self.block(s.then, env)
            self.block(s.orelse, env)
        elif isinstance(s, N.Match):
            self.match(s, env)
        elif isinstance(s, N.Loop):
            self.loop_body(s.body, env)
        elif isinstance(s, N.Break):
            if self.loops == 0:
                self.err("E077", "`break` is not inside a `loop` or `for`", s.pos, 5,
                         help="to end the flow here, use `return` or `fail`")
        elif isinstance(s, N.For):
            t = self.expr(s.items, env)
            elem = None
            if t is not None:
                if not t or not all(map(is_list, t)):
                    self.err("E012", f"`for` needs a list, but this value may be {fmt_t(t)}", s.pos, 3)
                else:
                    elem = self.elems(t)
            self.loop_body(s.body, {**env, s.name: Var(elem)})
        elif isinstance(s, N.Par):
            names = set()
            for l in s.lets:
                if l.name in names:
                    self.err("E003", f"`par` binds `{l.name}` twice", l.pos, len(l.name),
                             help="the branches run at the same time, so give each its own name")
                names.add(l.name)
            self.check_parallel_memory([l.value for l in s.lets], "`par`", s.pos)
            new ={l.name: Var(self.let_type(l, env), l.mut, l.type) for l in s.lets}
            env.update(new)
        elif isinstance(s, N.Within):
            self.check_budget(s.budget, s.pos)
            self.block(s.body, env)
            self.block(s.on_exceed or [], env)
        elif isinstance(s, N.Expect):
            if self.in_test is None or self.in_mock is not None:
                self.err("E095", "`expect` can only be used in a test", s.pos, 6,
                         help="in a flow, check with `if` and `fail \"...\"`")
            t = self.expr(s.cond, env)
            if t is not None and t != BOOL:
                self.err("E095", f"`expect` needs a Bool, but this is {fmt_t(t)}", s.pos, 6,
                         help="compare it: `expect x == value`")
        elif isinstance(s, N.Fail):
            t = self.expr(s.message, env, TEXT)
            if t is not None and not self.fits(t, TEXT):
                self.err("E012", f"`fail` takes a Text message, but this is {fmt_t(t)}", s.pos, 4,
                         help='turn it into Text first, e.g. `fail "over the limit: " + text.of(n)`')
        elif isinstance(s, N.Return) and self.ret is None:       # a mock of a person or event: checked when run
            self.expr(s.value, env)
        elif isinstance(s, N.Return):
            self.dest = self.flow.ret
            t = self.expr(s.value, env, self.ret)
            self.check_literal(s.value, self.flow.ret, env)
            if t is not None and not self.fits(t, self.ret):
                self.err("E012",
                         f"flow `{self.flow.name}` returns {fmt_t(self.ret)}, "
                         f"but this value may be {fmt_t(t)}", s.pos, 6,
                         help=f"handle {', '.join(sorted(t - self.ret))} with a `match` first")
        elif isinstance(s, N.ExprStmt):
            self.expr(s.expr, env)
        elif isinstance(s, N.Block):
            self.block(s.body, env)

    def loop_body(self, stmts, env):
        self.loops += 1
        try:
            self.block(stmts, env)
        finally:
            self.loops -= 1

    def let_type(self, s: N.Let, env) -> Optional[frozenset]:
        """The binding's type: what `let x: T` declares (the value must fit it), or else the value's own."""
        if s.type is None:
            return self.expr(s.value, env)
        self.check_type(s.type, s.pos)
        declared = self.type_set(s.type)
        self.dest = s.type
        t = self.expr(s.value, env, declared)
        self.check_literal(s.value, s.type, env)
        if t is not None and not self.fits(t, declared):
            self.err("E012", f"`{s.name}` is declared {fmt_t(declared)}, but is given {fmt_t(t)}",
                     s.pos, len(s.name))
        return declared

    def match(self, m: N.Match, env):
        st = self.expr(m.subject, env)
        names = None if st is None else frozenset(self.base(x) for x in st)     # what arms are written as
        covered, wildcard = set(), False
        for arm in m.arms:
            inner = dict(env)
            if wildcard or arm.pattern in covered:
                self.warn("W005", f"this arm never runs: "
                                  f"{'`_` above matches everything' if wildcard else f'`{arm.pattern}` is matched above'}",
                          arm.pos, len(arm.pattern), help="remove it, or move it above the arm that takes its values")
            if arm.pattern == "_":
                wildcard = True
            elif arm.pattern == "some":                # every value but `none`, whatever its type
                if names is not None and "none" not in names:
                    self.err("E017", f"`some` matches the value of an optional type (`T?`), but {fmt_t(st)} "
                                     f"cannot be `none`", arm.pos, 4, help="use `_`, or name the variants")
                covered.add("some")
                covered.update(n for n in names or () if n != "none")
            else:
                covered.add(arm.pattern)
                if names is not None and arm.pattern not in names:
                    self.err("E017", f"`{arm.pattern}` is not a variant of {fmt_t(st)}",
                             arm.pos, len(arm.pattern), help=self.dym(arm.pattern, names))
            if arm.binding:
                pt = (st - {"none"} or None) if arm.pattern == "some" and st is not None else \
                    self.payload_type(arm.pattern, st)
                if pt is None and (arm.pattern == "_" or (
                        not is_type_name(arm.pattern) and (names is None or arm.pattern in names)
                        and arm.pattern in self.variants)):
                    what = "`_`" if arm.pattern == "_" else f"variant `{arm.pattern}`"
                    self.err("E082", f"{what} has no payload, so there is nothing to bind to `{arm.binding}`",
                             arm.pos, len(arm.pattern), help=f"write `{arm.pattern} =>`")
                inner[arm.binding] = Var(pt)
            self.stmt(arm.body, inner)
        if names is not None and not wildcard:
            missing = names - covered
            if missing:
                self.err("E013", f"non-exhaustive match: missing {', '.join(sorted(missing))}",
                         m.pos, 5, help="add an arm for each missing variant, or a `_` arm")

    def payload_type(self, pattern: str, st: Optional[frozenset]) -> Optional[frozenset]:
        """The type an arm's binding gets: from the subject itself for `ok(T)`-style variants, else from the
        declared variant."""
        from_subject = [self.generic[x][1] for x in st or () if x in self.generic and self.generic[x][0] == pattern]
        if from_subject:
            return frozenset().union(*from_subject)
        payload = self.payloads.get(pattern)
        if payload:
            return self.type_set([N.Variant(payload)])
        if pattern in PRIMITIVES and pattern in (st or ()):     # `Text(t)` in `match x` where x: Text | ...
            return frozenset({pattern})
        d = self.types.get(pattern)                   # `Diff(d)`: a record member of a union binds the record
        return frozenset({pattern}) if d is not None and d.fields is not None else None

    # ---------- expressions ----------
    def expr(self, e, env, expected: Optional[frozenset] = None) -> Optional[frozenset]:
        """The type of `e`. `expected` is the type the value is going into, when known (a declared `let`, a
        parameter, a `return`, a record field); record literals use it to pick between record types that have
        the same fields, and `human.ask` (with `self.dest`, the type as written) to know its answer's type."""
        dest, self.dest = self.dest, None
        if isinstance(e, N.Quantity):
            self.err("E090", f"a duration (`{e.text}`) can only be the length of a wait", e.pos, len(e.text),
                     help="use it in `time.sleep(...)` or as the second argument of `event.wait(...)`")
            return None
        if isinstance(e, N.Call) and (self.in_test is not None or e.name == "calls"):
            t = self.test_call(e, env)
            if t is not False:
                return t
        if isinstance(e, N.Call) and e.name in WAITS and e.name not in self.callables:
            return self.wait_call(e, env, dest, expected)
        if isinstance(e, N.Str):
            return frozenset({"Text"})
        if isinstance(e, N.Num):
            return frozenset({"Float" if e.is_float else "Int"})
        if isinstance(e, N.BoolLit):
            return frozenset({"Bool"})
        if isinstance(e, N.RecordLit):
            return self.record(e, env, expected)
        if isinstance(e, N.ListLit):
            inner = self.elems(expected) if expected and any(map(is_list, expected)) else None
            items = [self.expr(x, env, inner) for x in e.items]
            if any(t is None for t in items):
                return None
            return frozenset({self.list_of(frozenset().union(*items))})
        if isinstance(e, N.MapLit):
            return self.map_lit(e, env, expected)
        if isinstance(e, N.Index):
            return self.index(e, env)
        if isinstance(e, N.Field):
            t = self.expr(e.target, env)
            for seg in e.name.split("."):
                t = self.field_type(t, seg, e)
            return t
        if isinstance(e, N.Ident):
            return self.ident(e, env)
        if isinstance(e, N.Call):
            return self.call(e, env)
        if isinstance(e, N.Eq):
            return self.eq(e, env)
        if isinstance(e, N.BoolOp):
            for side, x in (("left", e.left), ("right", e.right)):
                self.need_bool(self.expr(x, env), f"`{e.op}`", f"its {side} side", e.pos)
            return BOOL
        if isinstance(e, N.Not):
            self.need_bool(self.expr(e.operand, env), "`not`", "its operand", e.pos)
            return BOOL
        if isinstance(e, N.Compare):
            return self.compare(e, env)
        if isinstance(e, N.Arith):
            return self.arith(e, env)
        if isinstance(e, N.Neg):
            t = self.expr(e.operand, env)
            if t is not None and t not in (INT, FLOAT):
                self.err("E076", f"`-` negates an Int or a Float, not {fmt_t(t)}", e.pos, 1)
                return None
            return t
        if isinstance(e, N.Try):
            return self.try_(e, env)
        if isinstance(e, N.ParFor):
            return self.par_for(e, env, expected)
        return None

    def test_call(self, c: N.Call, env):
        """Calls that mean something special in tests: `calls(name)`, the payload variants a mock of a person or an
        event gives, and what a mock may not call (E094). False: an ordinary call, checked as usual."""
        if c.name == "calls" and c.name not in self.callables:
            arg = c.args[0] if len(c.args) == 1 else None
            name = arg.name if isinstance(arg, N.Ident) else None
            if self.in_test is None:
                self.err("E095", "`calls(...)` can only be used in a test", c.pos, len(c.name))
            elif name is None or (name not in self.callables and name not in COUNTABLE):
                self.err("E095", "`calls(...)` takes the name of a tool, agent or flow, or of `human.approve`, "
                                 "`human.review`, `human.ask`, `event.wait` or `time.sleep`", c.pos, len(c.name),
                         help=self.dym(name, [*self.callables, *COUNTABLE]) if name else
                         "write the name itself: `calls(classify)`")
            else:
                c.calls_of = name
            return INT
        m = self.in_mock
        if m is None:
            return False
        if self.ret is None and c.name in LOOSE and c.name not in self.callables and len(c.args) == 1:
            c.loose = True                  # `edited(v)`, `rejected("why")`, `received(v)`: checked when run
            self.expr(c.args[0], env)
            return frozenset({c.name})
        if c.name in self.callables or c.name in COUNTABLE:
            d = self.callables.get(c.name)
            kind = ("agent" if isinstance(d, N.AgentDecl) else "tool" if isinstance(d, N.ToolDecl) else
                    "flow" if isinstance(d, N.FlowDecl) else "wait")
            self.err("E094", f"the mock of `{m.name}` calls {kind} `{c.name}`; a mock only computes its answer",
                     c.pos, len(c.name), help="compute the answer from the mock's arguments, with `if` or `match`")
            return None
        return False

    def par_for(self, e: N.ParFor, env, expected: Optional[frozenset]) -> Optional[frozenset]:
        """`par for x in xs max N { body }`: the list of what `body` gives for each item."""
        t = self.expr(e.items, env)
        elem = None
        if t is not None:
            if not t or not all(map(is_list, t)):
                self.err("E012", f"`par for` needs a list, but this value may be {fmt_t(t)}", e.pos, 3)
            else:
                elem = self.elems(t)
        inner = self.elems(expected) if expected and any(map(is_list, expected)) else None
        body = self.expr(e.body, {**env, e.name: Var(elem)}, inner)
        self.check_parallel_memory(e.body, "`par for`", e.pos)
        return None if body is None else frozenset({self.list_of(body)})

    def need_bool(self, t, what, which, pos):
        if t is not None and t != BOOL:
            self.err("E072", f"{what} needs Bool values, but {which} is {fmt_t(t)}", pos, 1,
                     help="compare it first (`x == value`, `n > 0`), or `match` on its variants")

    def compare(self, e: N.Compare, env):
        lt, rt = self.expr(e.left, env), self.expr(e.right, env)
        if lt is not None and rt is not None and not (lt == rt and lt in (INT, FLOAT)):
            self.err("E073", f"`{e.op}` compares two Ints or two Floats, not {fmt_t(lt)} and {fmt_t(rt)}",
                     e.pos, len(e.op),
                     help="write a Float literal with a decimal point (`0.8`) to compare with a Float"
                     if {lt, rt} == {INT, FLOAT} else None)
        else:
            self.warn_impossible_range(e.op, e.left, e.right, env, e.pos)
        return BOOL

    def arith(self, e: N.Arith, env) -> Optional[frozenset]:
        """`+ - * / %` on two Ints or two Floats, never mixed; `+` also joins two Texts."""
        lt, rt = self.expr(e.left, env), self.expr(e.right, env)
        if lt is None or rt is None:
            return None
        ok = (INT, FLOAT, TEXT) if e.op == "+" else (INT, FLOAT)
        if lt == rt and lt in ok:
            return lt
        takes = "two Ints, two Floats or two Texts" if e.op == "+" else "two Ints or two Floats"
        if {lt, rt} == {INT, FLOAT}:
            hint = "write a Float literal with a decimal point (`2.0`) to use it with a Float"
        elif TEXT in (lt, rt) and e.op == "+":
            hint = "turn the other side into Text first with `text.of(...)`"
        else:
            hint = None
        self.err("E076", f"`{e.op}` takes {takes}, not {fmt_t(lt)} and {fmt_t(rt)}", e.pos, 1, help=hint)
        return None

    def try_(self, e: N.Try, env):
        c = e.call
        catchable = isinstance(c, N.Call) and (c.name == "human.approve" or (
            c.name in self.callables and c.name not in self.builtins))
        t = self.expr(c, env)
        if not catchable:
            if isinstance(c, N.Call) and (c.name in self.builtins or c.name in self.payloads):
                what = f"`{c.name}`, which never fails" if c.name in self.builtins else \
                    f"building the variant `{c.name}`, which never fails"
                self.err("E071", f"`try` has nothing to catch in {what}",
                         e.pos, 3, help="`try` catches failures of agents, tools, flows and `human.approve`")
            return None                     # an unknown name is already E001
        if c.name == "human.approve":
            t = frozenset({"Unit"})
        if t is None:
            return None
        return frozenset({self.gen("ok", t), self.gen("failed", frozenset({"Error"}))})

    # ---------- records ----------
    def record(self, e: N.RecordLit, env, expected: Optional[frozenset]) -> Optional[frozenset]:
        """`{ a: x, b: y }` is the one declared record type with exactly those fields (if several have them,
        the type it goes into picks one); `{ r with a: x }` has the type of the record `r`."""
        seen = set()
        for f in e.fields:
            if f.name in seen:
                self.err("E075", f"field `{f.name}` is given twice", f.pos, len(f.name), help="keep one of them")
            seen.add(f.name)
        if e.base is not None:
            return self.record_with(e, env)
        records = {n: d for n, d in self.types.items() if d.fields is not None}
        found = sorted(n for n, d in records.items() if set(d.fields) == seen)
        if len(found) > 1 and expected:
            found = [n for n in found if n in expected] or found
        if len(found) == 1:
            return self.record_fields(e, env, found[0])
        for f in e.fields:
            self.expr(f.value, env)
        if found:
            self.err("E074", f"these fields match several record types: {', '.join(found)}", e.pos, 1,
                     help=f"say which one, e.g. `let x: {found[0]} = {{ ... }}`")
            return None
        closest = sorted(records, key=lambda n: (n not in (expected or ()),
                                                 -len(seen & set(records[n].fields)), n))
        notes = []
        if closest and seen & set(records[closest[0]].fields):
            fields = set(records[closest[0]].fields)
            missing, extra = sorted(fields - seen), sorted(seen - fields)
            notes.append(f"closest is `{closest[0]}`"
                         + (f", which also needs {', '.join(f'`{f}`' for f in missing)}" if missing else "")
                         + (f", and has no {', '.join(f'`{f}`' for f in extra)}" if extra else ""))
        self.err("E074", f"no record type has exactly the fields {', '.join(sorted(seen))}", e.pos, 1,
                 notes=notes, help="give every field of a declared record type, and no others; "
                                   "or declare the type with `type Name = { ... }`")
        return None

    def record_fields(self, e: N.RecordLit, env, name: str) -> frozenset:
        """Check each field's value against the record type `name`, and remember the type for run time."""
        d = self.types[name]
        e.type_name = name
        for f in e.fields:
            if f.name not in d.fields:
                self.err("E018", f"type `{name}` has no field `{f.name}`", f.pos, len(f.name),
                         help=f"fields: {', '.join(d.fields)}")
                self.expr(f.value, env)
                continue
            ft = self.type_set(d.fields[f.name])
            t = self.expr(f.value, env, ft)
            if t is not None and not self.fits(t, ft):
                self.err("E012", f"field `{f.name}` of `{name}` is {fmt_t(ft)}, but is given {fmt_t(t)}",
                         f.pos, len(f.name))
            self.check_literal(f.value, d.fields[f.name], env)
        return frozenset({name})

    def record_with(self, e: N.RecordLit, env) -> Optional[frozenset]:
        t = self.expr(e.base, env)
        if t is not None and len(t) == 1:
            (n,) = tuple(t)
            if n in self.types and self.types[n].fields is not None:
                return self.record_fields(e, env, n)
        for f in e.fields:
            self.expr(f.value, env)
        if t is not None:
            self.err("E012", f"`with` copies a record, but this value may be {fmt_t(t)}", e.pos, 1,
                     help="`match` it first to get the record out")
        return None

    def ident(self, e: N.Ident, env):
        if isinstance(e, N.StateRead):
            d = self.state_decl(e)
            if d is None:
                return None
            t = self.type_set(d.type)
            for seg in e.path:
                t = self.field_type(t, seg, e)
            return t
        root, *path = e.name.split(".")
        if root in env:
            t = env[root].type
            for seg in path:
                t = self.field_type(t, seg, e)
            return t
        if e.name in self.variants:
            return frozenset({e.name})
        self.err("E001", f"unknown name `{e.name}`", e.pos, len(e.name),
                 help=self.dym(root, list(env) + list(self.variants)))
        return None

    def map_lit(self, e: N.MapLit, env, expected: Optional[frozenset]) -> Optional[frozenset]:
        """`["a": 1, "b": 2]`: Text keys, each written once; the values' types together are the map's."""
        inner = self.vals(expected) if expected and any(map(is_map, expected)) else None
        seen, vals, known = set(), [], True
        for k, v in zip(e.keys, e.values):
            kt = self.expr(k, env)
            if kt is not None and kt != TEXT:
                self.err("E012", f"a map's keys are Text, but this one may be {fmt_t(kt)}", k.pos, 1,
                         help="turn it into Text with `text.of(...)`")
            if isinstance(k, N.Str):
                if k.value in seen:
                    self.err("E075", f"the key {json.dumps(k.value)} is given twice", k.pos, len(k.value) + 2,
                             help="keep one of them")
                seen.add(k.value)
            t = self.expr(v, env, inner)
            known = known and t is not None
            vals.append(t)
        return frozenset({self.map_of(frozenset().union(*vals))}) if known else None

    def index(self, e: N.Index, env) -> Optional[frozenset]:
        t, i = self.expr(e.target, env), self.expr(e.index, env)
        if t is not None and t and all(map(is_map, t)):
            self.err("E012", "a map is not indexed: a key may be missing", e.pos, 1,
                     help="use `map.get(m, key)`, which gives `none` for a missing key, or "
                          "`map.get_or(m, key, fallback)`")
            return None
        if i is not None and i != frozenset({"Int"}):
            self.err("E012", f"a list index must be an Int, but this one may be {fmt_t(i)}", e.pos, 1)
        if t is None:
            return None
        if not t or not all(map(is_list, t)):
            self.err("E012", f"only a list can be indexed, but this value may be {fmt_t(t)}", e.pos, 1)
            return None
        return self.elems(t)

    def field_type(self, t, seg, e):
        if t is None or len(t) != 1:
            return None
        (n,) = tuple(t)
        d = self.types.get(n)
        if d is not None and d.fields is not None:
            if seg not in d.fields:
                self.err("E018", f"type `{n}` has no field `{seg}`", e.pos, len(e.name),
                         help=f"fields: {', '.join(d.fields) or '(none)'}")
                return None
            return self.type_set(d.fields[seg])
        return None

    def eq(self, e: N.Eq, env):
        lt = self.expr(e.left, env)
        r = e.right
        if isinstance(r, N.Ident) and not isinstance(r, N.StateRead) and r.name.split(".")[0] not in env \
                and r.name not in self.variants:
            if lt is not None:
                self.warn("W004", f"comparison is never true: {fmt_t(lt)} has no variant `{r.name}`",
                          r.pos, len(r.name), help=f"variants: {fmt_t(lt)}")
            else:
                self.err("E001", f"unknown name `{r.name}`", r.pos, len(r.name),
                         help=self.dym(r.name, list(env) + list(self.variants)))
        else:
            rt = self.expr(r, env)
            if lt is not None and rt is not None and not self.overlaps(lt, rt):
                self.warn("W004", f"comparison is never true: {fmt_t(lt)} vs {fmt_t(rt)}",
                          e.pos, 1)
            elif not e.negate:
                self.warn_impossible_range("==", e.left, r, env, e.pos)
        return frozenset({"Bool"})

    def call(self, c: N.Call, env):
        d = self.callables.get(c.name)
        if d is None and c.name in self.payloads and c.name not in self.builtins:
            return self.variant_call(c, env)
        params = d.params if d is not None and len(d.params) == len(c.args) else None
        arg_types = []
        for i, a in enumerate(c.args):
            self.dest = params[i].type if params else None
            arg_types.append(self.expr(a, env, self.type_set(params[i].type) if params else None))
        if c.name in LIST_BUILTINS:
            return self.list_call(c, arg_types)
        if c.name == "human.review":
            if len(arg_types) != 1:
                self.err("E014", f"`human.review` takes 1 argument(s), got {len(arg_types)}", c.pos, len(c.name))
                return None
            t = arg_types[0]
            c.review_type = self.review_type(c.args[0], t, env)
            out = {"approved", self.gen("rejected", frozenset({"Text"}))}
            return frozenset(out | {self.gen("edited", t)}) if t is not None else None
        if c.name == "text.of":
            return self.text_of(c, arg_types)
        if c.name in HELPERS:
            return self.helper_call(c, arg_types)
        if c.name in self.builtins:
            return None
        if d is None:
            self.err("E001", f"unknown function `{c.name}`", c.pos, len(c.name),
                     help=self.dym(c.name, list(self.callables) + sorted(self.builtins)))
            return None
        if len(c.args) != len(d.params):
            self.err("E014", f"`{c.name}` takes {len(d.params)} argument(s), got {len(c.args)}",
                     c.pos, len(c.name))
            return self.type_set(d.ret)
        for p, a in zip(d.params, c.args):
            self.check_literal(a, p.type, env)
        for p, at in zip(d.params, arg_types):
            pt = self.type_set(p.type)
            if at is not None and not self.fits(at, pt):
                extra = sorted(at - pt)
                self.err("E012",
                         f"`{c.name}` expects {fmt_t(pt)} for `{p.name}`, "
                         f"but the argument may be {fmt_t(at)}",
                         c.pos, len(c.name),
                         help=f"handle {', '.join(extra)} with a `match` before this call")
        self.check_call_caps(c, d)
        return self.type_set(d.ret)

    def wait_call(self, c: N.Call, env, dest: Optional[list], expected: Optional[frozenset]) -> Optional[frozenset]:
        """`human.ask(question)`, `event.wait("name", 48h)` and `time.sleep(24h)`: calls that suspend the run."""
        want = {"human.ask": 1, "event.wait": 2, "time.sleep": 1}[c.name]
        if len(c.args) != want:
            self.err("E014", f"`{c.name}` takes {want} argument(s), got {len(c.args)}", c.pos, len(c.name))
            return None
        if c.name == "human.ask":
            t = self.expr(c.args[0], env)
            if t is not None and t != TEXT:
                self.err("E012", f"`human.ask` takes the question as Text, but this is {fmt_t(t)}", c.pos, len(c.name))
            if dest is None and expected and not any(x in self.generic for x in expected):
                dest = [N.Variant(n) for n in sorted(expected)]
            if not dest:
                self.err("E089", "`human.ask` needs to know what type its answer is", c.pos, len(c.name),
                         help="say where it goes: `let n: Int in 1..10 = human.ask(\"How many?\")`, or return it "
                              "from a flow, or pass it to a parameter")
                return None
            c.answer_type = variants_to_json(dest)
            return self.type_set(dest)
        self.duration(c.args[-1])
        if c.name == "time.sleep":
            return None
        name = c.args[0]
        decl = self.events.get(name.value) if isinstance(name, N.Str) else None
        if decl is None:
            known = sorted(self.events)
            if isinstance(name, N.Str):
                self.err("E091", f"no event called `{name.value}` is declared", c.pos, len(c.name),
                         help=self.dym(name.value, known) or f'declare it: `event {name.value}: Type`')
            else:
                self.err("E091", "`event.wait` names its event with a text literal, like "
                                 "`event.wait(\"payment_received\", 48h)`", c.pos, len(c.name))
            return frozenset({"timed_out"})
        return frozenset({self.gen("received", self.type_set(decl.type)), "timed_out"})

    def duration(self, arg) -> None:
        """E090 unless `arg` is a positive duration such as `30s`, `48h` or `7d`."""
        if not isinstance(arg, N.Quantity):
            self.err("E090", "a wait's length must be written as a duration, like 30s, 48h or 7d",
                     getattr(arg, "pos", N.NOPOS), 1)
            return
        try:
            wait_seconds(arg.text)
        except ValueError as e:
            self.err("E090", str(e), arg.pos, len(arg.text))

    def review_type(self, arg, t: Optional[frozenset], env) -> Optional[list]:
        """The type a reviewer's edit of `arg` must fit, as JSON for the journal (see typeops.variants_to_json):
        the declared type when `arg` names a typed binding or field, so its limits hold too; otherwise the
        value's type. None when it cannot be written down (unknown, or `ok(T)`-style variants)."""
        decl = None
        if isinstance(arg, N.Ident):
            root, *path = arg.name.split(".")
            v = env.get(root)
            if v is not None:
                decl = v.decl if not path else self.field_decl(v.type, path)
        if decl:
            return variants_to_json(decl)
        if t is None or not t or any(x in self.generic for x in t):
            return None
        return variants_to_json([N.Variant(n) for n in sorted(t)])

    def text_of(self, c: N.Call, arg_types: list) -> frozenset:
        """`text.of(x)`: an Int, Float, Bool or variant without a payload, as Text."""
        if len(arg_types) != 1:
            self.err("E014", f"`text.of` takes 1 argument(s), got {len(arg_types)}", c.pos, len(c.name))
            return TEXT
        t = arg_types[0]
        if t is None:
            return TEXT
        bad = sorted(x for x in t if x not in ("Int", "Float", "Bool") and (
            x not in self.variants or x in self.payloads or x in self.types or x in self.generic))
        if bad:
            self.err("E012", f"`text.of` takes an Int, Float, Bool or a variant without a payload, "
                             f"but the argument may be {fmt_t(t)}", c.pos, len(c.name),
                     help="Text needs no conversion" if t == TEXT else
                     "`match` it first, or pass a field: `text.of(x.count)`")
        return TEXT

    # ---------- pure helpers (`text.*`, `list.*`, `math.*`; see stdlib.py) ----------
    _ORDINAL = ("first", "second", "third")

    def helper_call(self, c: N.Call, ts: list) -> Optional[frozenset]:
        """The type of a helper call: E014 for the wrong number of arguments, E012 for one of the wrong type.
        An argument whose type is unknown (None) was reported already, and is not reported again."""
        name, arity = c.name, HELPERS[c.name]
        if len(ts) != arity:
            self.err("E014", f"`{name}` takes {arity} argument(s), got {len(ts)}", c.pos, len(name))
            return None
        ok = True

        def bad(i: int, wanted: str, hint: Optional[str] = None) -> None:
            nonlocal ok
            ok = False
            self.err("E012", f"`{name}` takes {wanted} as its {self._ORDINAL[i]} argument, but it may be "
                             f"{fmt_t(ts[i])}", c.pos, len(name), help=hint)

        def want(i: int, t: frozenset) -> None:
            if ts[i] is not None and not self.fits(ts[i], t):
                bad(i, fmt_t(t), "Text needs no conversion" if ts[i] == t else
                    "turn it into Text first with `text.of(...)`" if t == TEXT else
                    "convert it with `math.to_float(n)`" if (ts[i], t) == (INT, FLOAT) else
                    "round it with `math.round(x)`" if (ts[i], t) == (FLOAT, INT) else None)

        def number(i: int) -> Optional[frozenset]:
            if ts[i] is None:
                return None
            if ts[i] in (INT, FLOAT):
                return ts[i]
            bad(i, "an Int or a Float")
            return None

        def items(i: int) -> Optional[frozenset]:
            """The element type of a list argument (empty for `[]`), or None."""
            if ts[i] is None:
                return None
            if not ts[i] or not all(map(is_list, ts[i])):
                bad(i, "a list")
                return None
            return self.elems(ts[i])

        def ordered(i: int) -> Optional[frozenset]:
            """The element type of a list that can be ordered: all Ints, all Floats or all Texts."""
            e = items(i)
            if e is None or not e or e in (INT, FLOAT, TEXT):
                return e
            bad(i, "a list of Ints, of Floats or of Texts", "these can be compared with `<`; sort records by "
                "a field in a tool, or keep the list in the order it came")
            return None

        group = name.split(".")[0]
        if group in ("image", "document"):           # `image.file(p)`, `document.data(b64, "application/pdf")`
            for i in range(arity):
                want(i, TEXT)
            return frozenset({media.IMAGE if group == "image" else media.DOCUMENT})
        if group == "map":
            if ts[0] is not None and (not ts[0] or not all(map(is_map, ts[0]))):
                bad(0, "a map", "write one as `[\"key\": value]`, or `[:]` for an empty one")
            vs = self.vals(ts[0]) if ok and ts[0] is not None else None
            if arity > 1:
                want(1, TEXT)
            if name == "map.get":
                return None if vs is None else vs | {"none"}
            if name == "map.get_or":
                fallback = ts[2]
                if vs and fallback is not None and not self.fits(fallback, vs):
                    bad(2, f"{fmt_t(vs)} (what the map holds)", "it is the answer when the key is missing")
                return None if vs is None or fallback is None else vs | fallback
            if name == "map.set":
                return None if vs is None or ts[2] is None else frozenset({self.map_of(vs | ts[2])})
            if name == "map.remove":
                return ts[0] if ok else None
            if name == "map.has":
                return BOOL
            if name == "map.len":
                return INT
            if name == "map.keys":
                return frozenset({self.list_of(TEXT)})
            return None if vs is None else frozenset({self.list_of(vs)})      # map.values
        if group == "text":
            if name == "text.join":
                e = items(0)
                if e and not self.fits(e, TEXT):
                    bad(0, "a list of Text", "turn each item into Text with `par for x in xs max N { text.of(x) }`")
                want(1, TEXT)
                return TEXT
            want(0, TEXT)
            if name == "text.slice":
                want(1, INT)
                want(2, INT)
            else:
                for i in range(1, arity):
                    want(i, TEXT)
            if name == "text.len":
                return INT
            if name in ("text.contains", "text.starts_with", "text.ends_with"):
                return BOOL
            if name == "text.split":
                return frozenset({self.list_of(TEXT)})
            if name in ("text.to_int", "text.to_float"):
                return frozenset({self.gen("number", INT if name == "text.to_int" else FLOAT), "not_a_number"})
            return TEXT
        if group == "list":
            if name == "list.slice":
                items(0)
                want(1, INT)
                want(2, INT)
                return ts[0] if ok else None
            if name == "list.concat":
                a, b = items(0), items(1)
                return frozenset({self.list_of(a | b)}) if a is not None and b is not None else None
            if name in ("list.reverse", "list.unique"):
                items(0)
                return ts[0] if ok else None
            if name == "list.sort":
                ordered(0)
                return ts[0] if ok else None
            if name == "list.sum":
                e = items(0)
                if e is None:
                    return None
                if e and e not in (INT, FLOAT):
                    bad(0, "a list of Ints or of Floats")
                    return None
                c.as_float = e == FLOAT
                return e or INT
            e = ordered(0)                                      # list.min, list.max: the fallback is the answer
            fallback = ts[1]                                    # for an empty list, so it has the items' type
            if e and fallback is not None and not self.fits(fallback, e):
                bad(1, f"{fmt_t(e)} (what the list holds)", "it is the answer when the list is empty")
            if e is None or fallback is None:
                return e or fallback
            return e | fallback
        # math
        if name == "math.to_float":
            want(0, INT)
            return FLOAT
        a = number(0)
        if name in ("math.round", "math.floor", "math.ceil"):
            return INT
        if name == "math.abs":
            return a
        b = number(1)                                           # math.min, math.max
        if a is not None and b is not None and a != b:
            bad(1, fmt_t(a) + " like the first", "convert the Int with `math.to_float(n)`")
            return None
        return a or b

    def variant_call(self, c: N.Call, env) -> frozenset:
        """`rejected("too long")`: a declared variant with its payload."""
        pt = self.type_set([N.Variant(self.payloads[c.name])])
        arg_types = [self.expr(a, env, pt) for a in c.args]
        if len(arg_types) != 1:
            self.err("E014", f"variant `{c.name}` takes 1 payload, got {len(arg_types)}", c.pos, len(c.name))
        else:
            if arg_types[0] is not None and not self.fits(arg_types[0], pt):
                self.err("E012", f"variant `{c.name}` carries {fmt_t(pt)}, but is given {fmt_t(arg_types[0])}",
                         c.pos, len(c.name))
            self.check_literal(c.args[0], [N.Variant(self.payloads[c.name])], env)
        return frozenset({c.name})

    def list_call(self, c: N.Call, arg_types: list) -> Optional[frozenset]:
        """`list.len(xs)`, `list.append(xs, x)`, `list.contains(xs, x)`. (An item is `xs[i]`: see `index`.)"""
        arity = LIST_BUILTINS[c.name]
        if len(arg_types) != arity:
            self.err("E014", f"`{c.name}` takes {arity} argument(s), got {len(arg_types)}", c.pos, len(c.name))
            return None
        xs, other = arg_types[0], (arg_types[1] if arity == 2 else None)
        elem = None
        if xs is not None:
            if not xs or not all(map(is_list, xs)):
                self.err("E012", f"`{c.name}` expects a list first, but the argument may be {fmt_t(xs)}",
                         c.pos, len(c.name))
                xs = None
            else:
                elem = self.elems(xs)
        if c.name == "list.len":
            return frozenset({"Int"})
        if c.name == "list.contains":
            if elem and other is not None and not self.overlaps(other, elem):
                self.warn("W004", f"never true: a list of {fmt_t(elem)} cannot contain {fmt_t(other)}",
                          c.pos, len(c.name))
            return frozenset({"Bool"})
        # list.append: a new list with the item at the end
        if elem is None or other is None:
            return None
        return frozenset({self.list_of(elem | other)})

    def check_call_caps(self, c: N.Call, d):
        if self.in_test is not None:     # a test may call anything; the flows it calls are bound by their grants
            return
        f = self.flow.name
        if isinstance(d, N.AgentDecl):
            need, code, kind = self.resolve(d.uses), "E032", "agent"
            missing = uncovered(self.grants, need)
        elif isinstance(d, N.ToolDecl):
            need, code, kind = self.resolve(d.needs), "E034", "tool"
            missing = uncovered_kind(self.grants, need)
            self.check_scopable(self.grants, d, c.pos, len(c.name), f"flow `{f}`")
        else:
            need, code, kind = self.resolve(d.grants), "E033", "flow"
            missing = uncovered(self.grants, need)
        if missing:
            self.err(code,
                     f"{kind} `{d.name}` needs {fmt_caps(missing)}, "
                     f"but flow `{f}` does not grant it",
                     c.pos, len(c.name),
                     notes=[f"`{d.name}` requires {fmt_caps(need)} (declared at line {d.pos.line})",
                            f"`{f}` grants {fmt_caps(self.grants)}"],
                     help=f"add {fmt_caps(missing)} to `{f}`'s `grants`, "
                          f"or narrow what `{d.name}` needs")


def check(program: N.Program, capabilities: Optional[dict] = None, mcp_servers=None) -> list:
    return Checker(program, capabilities, mcp_servers).run()
