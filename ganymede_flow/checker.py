"""Semantic checks for Ganymede: names, types, and declared capabilities.

Capability rules (all static, nothing is inferred):
  E031  tool  ⊆ agent : every tool an agent lists needs a capability *kind* the agent's `uses` covers
  E032  agent ⊆ flow  : every agent a flow calls must have `uses` within the flow's `grants`
  E033  flow  ⊆ caller: a sub-flow's `grants` must be within the caller's `grants`
  E034  tool  ⊆ flow  : a tool called directly from a flow needs a kind covered by `grants`
  E062  a tool's `needs` must not carry a scope
  E063  a scoped grant covers a tool that has no `path` parameter, so the scope cannot be enforced
  E064  a `within` budget value is malformed ($0.50, 5min, 20, 60k)
  E066  a flow calls itself, directly or through other flows (no bound is possible)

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

from . import nodes as N
from .budget import parse_budget
from .diagnostics import Diagnostic

PRIMITIVES = {"Text", "Int", "Float", "Bool", "Unit"}
BUDGET_KEYS = {"cost", "time", "calls", "tokens"}
HOST_LANGS = {"python", "ts"}
BUILTINS = {"human.approve"}
INTERP = re.compile(r"\{([A-Za-z_][\w.]*)\}")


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


def base(name: str) -> str:
    return name.strip("[]")


@dataclass
class Var:
    type: Optional[frozenset]          # None = unknown
    mutable: bool = False


class Checker:
    def __init__(self, program: N.Program):
        self.program = program
        self.diags: list = []
        self.types: dict = {}
        self.capsets: dict = {}
        self.callables: dict = {}      # tools, agents and flows share one namespace
        self.variants: set = set()
        self.payloads: dict = {}
        self.known: set = set(PRIMITIVES)
        self.flow: Optional[N.FlowDecl] = None
        self.grants: list = []
        self.ret: frozenset = frozenset()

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
            if isinstance(d, N.CapsDecl):
                self.resolve(d.spec, seen=(d.name,))
            elif isinstance(d, N.ToolDecl):
                self.check_tool(d)
            elif isinstance(d, N.AgentDecl):
                self.check_agent(d)
        for d in self.program.decls:
            if isinstance(d, N.FlowDecl):
                self.check_flow(d)
        self.check_recursion()
        seen, out = set(), []
        for d in sorted(self.diags, key=lambda d: (d.pos.line, d.pos.col, d.code)):
            key = (d.code, d.pos, d.message)
            if key not in seen:
                seen.add(key)
                out.append(d)
        return out

    # ---------- symbol collection ----------
    def collect(self):
        for d in self.program.decls:
            if isinstance(d, N.TypeDecl):
                self._define(self.types, d, "type")
                self.known.add(d.name)
                for v in d.variants or []:
                    self._add_variant(v)
                for vs in (d.fields or {}).values():
                    for v in vs:
                        self._add_variant(v)
            elif isinstance(d, N.CapsDecl):
                self._define(self.capsets, d, "capability set")
            elif isinstance(d, (N.ToolDecl, N.AgentDecl, N.FlowDecl)):
                self._define(self.callables, d, "tool/agent/flow")

    def _define(self, table, d, kind):
        if d.name in table:
            self.err("E003", f"duplicate {kind} `{d.name}`", d.pos, len(d.name),
                     notes=[f"first defined at line {table[d.name].pos.line}"])
        else:
            table[d.name] = d

    def _add_variant(self, v: N.Variant):
        self.known.add(base(v.name))
        if not v.name.startswith("["):
            self.variants.add(v.name)
        if v.payload:
            self.payloads[v.name] = v.payload

    # ---------- types ----------
    def expand(self, name: str, seen=()) -> set:
        """Resolve aliases and unions to the set of concrete variant names."""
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

    def check_type(self, variants, pos):
        for v in variants:
            for n in (v.name, v.payload):
                if n and base(n) not in self.known:
                    self.err("E002", f"unknown type `{base(n)}`", pos, len(base(n)),
                             help=self.dym(base(n), self.known))

    def check_sig(self, d):
        for p in d.params:
            self.check_type(p.type, p.pos)
        self.check_type(d.ret, d.pos)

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
        if t.host_lang not in HOST_LANGS:
            self.err("E061", f"unknown host language `{t.host_lang}`", t.pos, len(t.name),
                     help=f"use one of: {', '.join(sorted(HOST_LANGS))}")

    def check_agent(self, a: N.AgentDecl):
        self.check_sig(a)
        self.check_budget(a.budget, a.pos)
        uses = self.resolve(a.uses)
        needs_all = []
        for tname in a.tools:
            t = self.callables.get(tname)
            if not isinstance(t, N.ToolDecl):
                self.err("E001", f"unknown tool `{tname}`", a.pos, len(a.name),
                         help=self.dym(tname, [n for n, d in self.callables.items() if isinstance(d, N.ToolDecl)]))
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
        for u in uses:
            if not any(covers_kind(u, n) for n in needs_all):
                self.warn("W001",
                          f"agent `{a.name}` declares {fmt_cap(u)} but none of its tools need it",
                          a.pos, len(a.name),
                          help="drop it from `uses` (least privilege)")
        if a.prompt is not None:
            params = {p.name for p in a.params}
            for m in INTERP.finditer(a.prompt):
                if m.group(1).split(".")[0] not in params:
                    pp = a.prompt_pos if a.prompt_pos.line else a.pos
                    # +1 skips the opening quote; exact unless the prompt has escapes before the match
                    at = N.Pos(pp.line, pp.col + 1 + m.start())
                    self.err("E050",
                             f"prompt of `{a.name}` uses unknown variable `{m.group(1)}`",
                             at, len(m.group(0)),
                             help=f"parameters in scope: {', '.join(sorted(params)) or '(none)'}")

    def check_scopable(self, held: list, tool: N.ToolDecl, pos, length, holder: str):
        """A scope is enforced against the tool's `path` argument; no `path`, no enforcement."""
        if any(p.name == "path" for p in tool.params):
            return
        for need in self.resolve(tool.needs):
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
        env = {p.name: Var(self.type_set(p.type)) for p in f.params}
        self.block(f.body, env)

    # ---------- recursion ----------
    def _calls_in(self, node, out: set) -> None:
        """Names of everything called anywhere inside a statement or expression."""
        if isinstance(node, list):
            for x in node:
                self._calls_in(x, out)
        elif isinstance(node, N.Call):
            out.add(node.name)
            self._calls_in(node.args, out)
        elif isinstance(node, N.Eq):
            self._calls_in([node.left, node.right], out)
        elif isinstance(node, (N.Let, N.Assign)):
            self._calls_in(node.value, out)
        elif isinstance(node, N.Return):
            self._calls_in(node.value, out)
        elif isinstance(node, N.ExprStmt):
            self._calls_in(node.expr, out)
        elif isinstance(node, N.If):
            self._calls_in([node.cond, node.then, node.orelse], out)
        elif isinstance(node, N.Match):
            self._calls_in([node.subject] + [a.body for a in node.arms], out)
        elif isinstance(node, (N.Loop, N.Block)):
            self._calls_in(node.body, out)
        elif isinstance(node, N.Par):
            self._calls_in(node.lets, out)
        elif isinstance(node, N.Within):
            self._calls_in([node.body, node.on_exceed or []], out)

    def check_recursion(self) -> None:
        flows = {n: d for n, d in self.callables.items() if isinstance(d, N.FlowDecl)}
        graph = {}
        for n, d in flows.items():
            called: set = set()
            self._calls_in(d.body, called)
            graph[n] = sorted(c for c in called if c in flows)
        for start, d in flows.items():
            seen, stack = set(), list(graph[start])
            while stack:
                n = stack.pop()
                if n == start:
                    self.err("E066", f"flow `{start}` calls itself, directly or through other flows, "
                                     f"so nothing bounds how long it runs",
                             d.pos, len(start), help="use `loop max N` for repetition instead of recursion")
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
            env[s.name] = Var(self.expr(s.value, env), s.mut)
        elif isinstance(s, N.Assign):
            t = self.expr(s.value, env)
            v = env.get(s.name)
            if v is None:
                self.err("E001", f"unknown variable `{s.name}`", s.pos, len(s.name),
                         help=self.dym(s.name, env))
            elif not v.mutable:
                self.err("E015", f"cannot assign to immutable binding `{s.name}`",
                         s.pos, len(s.name), help=f"declare it with `let mut {s.name} = ...`")
            elif v.type is not None and t is not None and not t <= v.type:
                self.err("E012", f"`{s.name}` has type {fmt_t(v.type)}, "
                                 f"but is assigned {fmt_t(t)}", s.pos, len(s.name))
        elif isinstance(s, N.If):
            self.expr(s.cond, env)
            self.block(s.then, env)
            self.block(s.orelse, env)
        elif isinstance(s, N.Match):
            self.match(s, env)
        elif isinstance(s, N.Loop):
            self.block(s.body, env)
        elif isinstance(s, N.Par):
            new = {l.name: Var(self.expr(l.value, env), l.mut) for l in s.lets}
            env.update(new)
        elif isinstance(s, N.Within):
            self.check_budget(s.budget, s.pos)
            self.block(s.body, env)
            self.block(s.on_exceed or [], env)
        elif isinstance(s, N.Return):
            t = self.expr(s.value, env)
            if t is not None and not t <= self.ret:
                self.err("E012",
                         f"flow `{self.flow.name}` returns {fmt_t(self.ret)}, "
                         f"but this value may be {fmt_t(t)}", s.pos, 6,
                         help=f"handle {', '.join(sorted(t - self.ret))} with a `match` first")
        elif isinstance(s, N.ExprStmt):
            self.expr(s.expr, env)
        elif isinstance(s, N.Block):
            self.block(s.body, env)

    def match(self, m: N.Match, env):
        st = self.expr(m.subject, env)
        covered, wildcard = set(), False
        for arm in m.arms:
            inner = dict(env)
            if arm.pattern == "_":
                wildcard = True
            else:
                covered.add(arm.pattern)
                if st is not None and arm.pattern not in st:
                    self.err("E017", f"`{arm.pattern}` is not a variant of {fmt_t(st)}",
                             arm.pos, len(arm.pattern), help=self.dym(arm.pattern, st))
            if arm.binding:
                payload = self.payloads.get(arm.pattern)
                inner[arm.binding] = Var(self.type_set([N.Variant(payload)]) if payload else None)
            self.stmt(arm.body, inner)
        if st is not None and not wildcard:
            missing = st - covered
            if missing:
                self.err("E013", f"non-exhaustive match: missing {', '.join(sorted(missing))}",
                         m.pos, 5, help="add an arm for each missing variant, or a `_` arm")

    # ---------- expressions ----------
    def expr(self, e, env) -> Optional[frozenset]:
        if isinstance(e, N.Str):
            return frozenset({"Text"})
        if isinstance(e, N.Num):
            return frozenset({"Int"})
        if isinstance(e, N.Ident):
            return self.ident(e, env)
        if isinstance(e, N.Call):
            return self.call(e, env)
        if isinstance(e, N.Eq):
            return self.eq(e, env)
        return None

    def ident(self, e: N.Ident, env):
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
        if isinstance(r, N.Ident) and r.name.split(".")[0] not in env and r.name not in self.variants:
            if lt is not None:
                self.warn("W004", f"comparison is never true: {fmt_t(lt)} has no variant `{r.name}`",
                          r.pos, len(r.name), help=f"variants: {fmt_t(lt)}")
            else:
                self.err("E001", f"unknown name `{r.name}`", r.pos, len(r.name),
                         help=self.dym(r.name, list(env) + list(self.variants)))
        else:
            rt = self.expr(r, env)
            if lt is not None and rt is not None and not (lt & rt):
                self.warn("W004", f"comparison is never true: {fmt_t(lt)} vs {fmt_t(rt)}",
                          e.pos, 1)
        return frozenset({"Bool"})

    def call(self, c: N.Call, env):
        arg_types = [self.expr(a, env) for a in c.args]
        if c.name in BUILTINS:
            return None
        d = self.callables.get(c.name)
        if d is None:
            self.err("E001", f"unknown function `{c.name}`", c.pos, len(c.name),
                     help=self.dym(c.name, list(self.callables) + sorted(BUILTINS)))
            return None
        if len(c.args) != len(d.params):
            self.err("E014", f"`{c.name}` takes {len(d.params)} argument(s), got {len(c.args)}",
                     c.pos, len(c.name))
            return self.type_set(d.ret)
        for p, at in zip(d.params, arg_types):
            pt = self.type_set(p.type)
            if at is not None and not at <= pt:
                extra = sorted(at - pt)
                self.err("E012",
                         f"`{c.name}` expects {fmt_t(pt)} for `{p.name}`, "
                         f"but the argument may be {fmt_t(at)}",
                         c.pos, len(c.name),
                         help=f"handle {', '.join(extra)} with a `match` before this call")
        self.check_call_caps(c, d)
        return self.type_set(d.ret)

    def check_call_caps(self, c: N.Call, d):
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


def check(program: N.Program) -> list:
    return Checker(program).run()
