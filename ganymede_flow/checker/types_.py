"""Type sets, aliases, limits (E078/E079/E080), and type cycles (E081)."""
from __future__ import annotations

import json
from typing import Optional

from .. import nodes as N
from ..typeops import regex_problem
from .core import PARTIAL, PRIMITIVES
from .format import fmt_t, is_list, is_map, is_type_name, leaves


class TypesMixin:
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
                out |= self.member(v, seen + (name,))
            return out
        return {name}

    def member(self, v: N.Variant, seen=()) -> set:
        """What one alternative of a union stands for: `partial(Report)`, the built-in variant, carries the
        payload type written here; anything else is expanded by its name."""
        if v.name == PARTIAL and v.payload is not None and self.partial_built_in():
            return {self.gen(PARTIAL, self.type_set([N.Variant(v.payload)]))}
        return self.expand(v.name, seen)

    def type_set(self, variants: list) -> frozenset:
        out = set()
        for v in variants:
            out |= self.member(v)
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
            if v.name == PARTIAL and v.payload is not None and not self.partial_built_in():
                self.err("E003", "variant `partial` is declared without a payload elsewhere, so it is not the "
                                 "built-in `partial(T)` here", pos, len(v.name),     # same text as in _add_variant
                         help="rename your own variant, so `partial(T)` keeps its built-in meaning")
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
