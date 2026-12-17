"""The statement and expression visitor: the bulk of type checking."""
from __future__ import annotations

import json
from typing import Optional

from .. import nodes as N
from ..budget import wait_seconds
from ..stdlib import HELPERS
from ..typeops import variants_to_json
from .core import BOOL, COUNTABLE, FLOAT, INT, LIST_BUILTINS, LOOSE, PARTIAL, PRIMITIVES, TEXT, Var, WAITS
from .format import fmt_caps, fmt_t, is_list, is_map, is_type_name, uncovered, uncovered_kind


class StmtExprMixin:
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
            self.handlers += 1
            try:
                self.block(s.on_exceed or [], env)
            finally:
                self.handlers -= 1
        elif isinstance(s, N.Expect):
            if self.in_test is None or self.in_mock is not None:
                self.err("E095", "`expect` can only be used in a test", s.pos, 6,
                         help="in a flow, check with `if` and `fail \"...\"`")
            t = self.expr(s.cond, env)
            if t is not None and t != BOOL:
                self.err("E095", f"`expect` needs a Bool, but this is {fmt_t(t)}", s.pos, 6,
                         help="compare it: `expect x == value`")
        elif isinstance(s, N.Fail) and self.tool_failure(s, env):
            pass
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
            elif t is not None and self.handlers and self.has_partial(self.ret) and not self.has_partial(t):
                self.warn("W009", f"this `on_exceed` returns a result of flow `{self.flow.name}` as if it were "
                                  f"complete, but a budget ran out", s.pos, 6,
                          help="return `partial(...)` here, so callers know the result was cut short")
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
            return self.call(e, env, expected)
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

    def tool_failure(self, s: N.Fail, env) -> bool:
        """`fail tool_error("...")`: in the mock of a tool, the tool fails as a real one that raised or timed out
        would (`try` sees `tool_error`); anywhere else it is E102. False: an ordinary `fail`."""
        c = s.message
        if not (isinstance(c, N.Call) and c.name == "tool_error" and c.name not in self.callables):
            return False
        m = self.in_mock
        if m is None or not isinstance(self.callables.get(m.name), N.ToolDecl):
            where = f"the mock of `{m.name}`, which is not a tool" if m is not None else "a flow or a test"
            self.err("E102", f"`fail tool_error(...)` is only for the mock of a tool, not {where}", s.pos, 4,
                     help='in a tool\'s mock, `fail tool_error("timed out")` makes the call fail; elsewhere, '
                          '`fail "..."`')
            return True
        if len(c.args) != 1:
            self.err("E102", "`tool_error` takes one Text message: `fail tool_error(\"429 rate limited\")`",
                     c.pos, len(c.name))
            return True
        t = self.expr(c.args[0], env, TEXT)
        if t is not None and not self.fits(t, TEXT):
            self.err("E012", f"`tool_error` takes a Text message, but this is {fmt_t(t)}", c.args[0].pos, 1)
        s.tool_error = True
        return True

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
            if isinstance(c, N.Call) and (c.name in self.builtins or c.name in self.payloads or c.name == PARTIAL):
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

    def call(self, c: N.Call, env, expected: Optional[frozenset] = None):
        d = self.callables.get(c.name)
        if d is None and c.name in self.payloads and c.name not in self.builtins:
            return self.variant_call(c, env)
        if d is None and c.name == PARTIAL and self.partial_built_in():
            return self.partial_call(c, env, expected)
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
        if c.name == "run.id":
            if c.args:
                self.err("E014", f"`run.id` takes 0 argument(s), got {len(c.args)}", c.pos, len(c.name))
            return frozenset({"Text"})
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
        """`human.ask(question)`, `event.wait("name", 48h)` (optionally with a value to show while it waits, as
        `event.wait("paid", 24h, url)`) and `time.sleep(24h)`: calls that suspend the run."""
        want = {"human.ask": (1,), "event.wait": (2, 3), "time.sleep": (1,)}[c.name]
        if len(c.args) not in want:
            self.err("E014", f"`{c.name}` takes {' or '.join(map(str, want))} argument(s), got {len(c.args)}",
                     c.pos, len(c.name))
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
        self.duration(c.args[0] if c.name == "time.sleep" else c.args[1])
        if c.name == "time.sleep":
            return None
        if len(c.args) == 3:                    # what to show while it waits: any value, sent as JSON
            self.expr(c.args[2], env)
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

    def has_partial(self, t: frozenset) -> bool:
        return self.partial_built_in() and any(self.base(x) == PARTIAL for x in t)

    def partial_call(self, c: N.Call, env, expected: Optional[frozenset]) -> Optional[frozenset]:
        """`partial(x)`: the built-in variant for a result cut short by a budget. Its payload type is the one the
        place it goes into declares (`-> Report | partial(Report)`), or else the type of `x`."""
        if len(c.args) != 1:
            self.err("E014", f"variant `partial` takes 1 payload, got {len(c.args)}", c.pos, len(c.name))
            return None
        want = [self.generic[x][1] for x in expected or () if self.base(x) == PARTIAL]
        pt = frozenset().union(*want) if want else None
        t = self.expr(c.args[0], env, pt)
        if t is None:
            return None
        if pt is not None and self.fits(t, pt):
            t = pt                                      # `partial(r)` going into `partial(Report | none)`
        c.payload_type = t
        return frozenset({self.gen(PARTIAL, t)})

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
