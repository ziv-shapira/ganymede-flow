"""Tree-walking interpreter for checked ganymede-flow programs.

It only does control flow and data. Anything with side effects or nondeterminism
(agents, tools, human approval) is delegated to an `Effects` object.
"""
from __future__ import annotations

import json
import math
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Optional

from . import nodes as N
from . import stdlib
import operator

from .budget import wait_seconds
from .checker import WAITS
from .stdlib import HELPERS
from .effects import NO_EVENT
from .errors import BudgetExceeded, ExpectFailed, FlowFail, RuntimeFlowError, Suspended, ToolFailure, failure_of
from .trace import Tracer
from .typeops import EditType, ValidationError, variants_to_json
from .values import Variant, short, to_jsonable

_COMPARE = {"<": operator.lt, "<=": operator.le, ">": operator.gt, ">=": operator.ge}


class _Return(Exception):
    def __init__(self, value):
        self.value = value


class _Break(Exception):
    """`break`: caught by the innermost `loop` or `for` (the checker, E077, makes sure there is one)."""


def _show(v) -> str:
    """A value as a failed `expect` shows it: JSON-like, variants by name, cut short."""
    from .values import to_jsonable
    text = json.dumps(to_jsonable(v), ensure_ascii=False)
    return text if len(text) <= 200 else text[:197] + "..."


INT_MIN, INT_MAX =-(2 ** 63), 2 ** 63 - 1          # Int is signed 64-bit; a result outside fails the run


class Scope:
    def __init__(self, parent: Optional["Scope"] = None):
        self.vars: dict = {}
        self.parent = parent

    def lookup(self, name: str):
        s = self
        while s is not None:
            if name in s.vars:
                return s
            s = s.parent
        return None

    def get(self, name: str):
        s = self.lookup(name)
        if s is None:
            raise KeyError(name)
        return s.vars[name]

    def define(self, name: str, value) -> None:
        self.vars[name] = value

    def assign(self, name: str, value) -> None:
        s = self.lookup(name)
        if s is None:
            raise RuntimeFlowError(f"assignment to undefined variable `{name}`")
        s.vars[name] = value


class Interpreter:
    def __init__(self, checker, effects, tracer: Tracer, max_parallel: int = 8):
        self.chk = checker                     # a Checker that has already run()
        self.fx = effects
        self.tracer = tracer
        self.max_parallel = max_parallel       # `par` branches and `par for` items running at once ([run])
        self.variants = checker.variants
        self._has_limits: dict = {}            # id(declared type) -> whether it has limits to check
        self._payload_types: dict = {}         # variant name -> its payload type, kept so its id stays stable
        self._tl = threading.local()           # the flow stack is per thread (parallel `par` branches)

    @property
    def flow_stack(self) -> list:
        """Flows being executed on this thread, innermost last: its `grants` bound tool calls."""
        st = getattr(self._tl, "stack", None)
        if st is None:
            st = self._tl.stack = []
        return st

    # ---------- entry ----------
    def run_flow(self, flow: N.FlowDecl, args: dict) -> Any:
        self.tracer.flow_start(flow.name, args)
        self.flow_stack.append(flow)
        scope = Scope()
        for k, v in args.items():
            scope.define(k, v)
        result = None
        try:
            # a budget that grows with input size (`2 + 3 * len(tickets)`) becomes a number here, before any call.
            # A length counts at most the parameter's `max` (E103 requires one), however long the list it was
            # given: the caller of a flow can never raise its budget past what `gmd check` compared.
            sizes = {}
            for p in flow.params:
                most, v = N.list_max(p.type), args.get(p.name)
                if most is not None and isinstance(v, (list, tuple)):
                    sizes[p.name] = min(len(v), most)
            with self.fx.budget_scope(f"flow `{flow.name}`", flow.budget, sizes=sizes):
                self.exec_block(flow.body, scope)
        except _Return as r:
            result = r.value
        finally:
            self.flow_stack.pop()
            self.tracer.flow_end()
        return result

    # ---------- statements ----------
    def exec_block(self, stmts: list, parent: Scope) -> None:
        scope = Scope(parent)
        for s in stmts:
            self.exec_stmt(s, scope)

    def exec_stmt(self, s, scope: Scope) -> None:
        if isinstance(s, N.Let):
            v = self.eval(s.value, scope)
            if s.type:
                v = self.conform(v, self.chk.type_set(s.type))
                self.check_limits(s.type, v, f"`{s.name}`", s.pos)
            scope.define(s.name, v)
        elif isinstance(s, N.StateWrite):
            v = self.conform(self.eval(s.value, scope), s.checked_type)
            self.check_limits(s.checked_decl, v, f"`{s.name}`", s.pos)
            self.fx.state_write(s.state, to_jsonable(v))
        elif isinstance(s, N.Assign):
            v = self.conform(self.eval(s.value, scope), s.checked_type)
            self.check_limits(s.checked_decl, v, f"`{s.name}`", s.pos)
            scope.assign(s.name, v)
        elif isinstance(s, N.If):
            cond = self.eval(s.cond, scope)
            if not isinstance(cond, bool):             # the checker (E069) makes this unreachable
                raise RuntimeFlowError(f"`if` condition is not a Bool: {cond!r}")
            branch = s.then if cond else s.orelse
            self.exec_block(branch, scope)
        elif isinstance(s, N.Match):
            self.exec_match(s, scope)
        elif isinstance(s, N.Loop):
            for i in range(s.max):
                self.tracer.note(f"↻ loop {i + 1}/{s.max}")
                try:
                    self.exec_block(s.body, scope)
                except _Break:
                    break
        elif isinstance(s, N.For):
            items = self.eval(s.items, scope)
            if not isinstance(items, list):
                raise RuntimeFlowError(f"`for` at line {s.pos.line} needs a list, got {type(items).__name__}")
            if len(items) > s.max:                    # checked up front, so no item is half-processed
                raise RuntimeFlowError(f"`for {s.name} in ... max {s.max}` at line {s.pos.line}: the list has "
                                       f"{len(items)} items, more than {s.max}")
            for i, item in enumerate(items):
                self.tracer.note(f"↻ {s.name} {i + 1}/{len(items)}")
                inner = Scope(scope)
                inner.define(s.name, item)
                try:
                    self.exec_block(s.body, inner)
                except _Break:
                    break
        elif isinstance(s, N.Par):
            self.exec_par(s, scope)
        elif isinstance(s, N.Within):
            self.exec_within(s, scope)
        elif isinstance(s, N.Return):
            flow = self.flow_stack[-1]
            v = self.conform(self.eval(s.value, scope), self.chk.type_set(flow.ret))
            self.check_limits(flow.ret, v, f"the value `{flow.name}` returns", s.pos)
            raise _Return(v)
        elif isinstance(s, N.Fail) and s.tool_error:     # in a tool's mock: the tool failed
            raise ToolFailure(self.eval(s.message.args[0], scope))
        elif isinstance(s, N.Fail):
            raise FlowFail(self.eval(s.message, scope))
        elif isinstance(s, N.Break):
            raise _Break()
        elif isinstance(s, N.ExprStmt):
            self.eval(s.expr, scope)
        elif isinstance(s, N.Block):
            self.exec_block(s.body, scope)
        elif isinstance(s, N.Expect):
            self.exec_expect(s, scope)
        else:
            raise RuntimeFlowError(f"unsupported statement {type(s).__name__}")

    def exec_expect(self, s: N.Expect, scope: Scope) -> None:
        """`expect cond` (tests only): ExpectFailed unless it holds. For `==`, `!=` and orderings, the failure shows
        both sides' values, each evaluated once."""
        c = s.cond
        sides = None
        if isinstance(c, (N.Eq, N.Compare)):
            left, right = self.eval(c.left, scope), self.eval(c.right, scope)
            sides = (left, right)
            if isinstance(c, N.Eq):
                ok = (left == right) != c.negate
            else:
                if isinstance(left, bool) or isinstance(right, bool) or not isinstance(left, (int, float)) \
                        or not isinstance(right, (int, float)):
                    raise RuntimeFlowError(f"line {c.pos.line}: `{c.op}` needs numbers, got {left!r} and {right!r}")
                ok = _COMPARE[c.op](left, right)
        else:
            ok = self.eval(c, scope) is True
        if ok:
            return
        detail = ""
        if sides is not None:
            op = ("!=" if c.negate else "==") if isinstance(c, N.Eq) else c.op
            detail = f": the left side is {_show(sides[0])}, the right side {_show(sides[1])} (expected `{op}`)"
        raise ExpectFailed(f"expect failed at line {s.pos.line}{detail}", s.pos.line)

    def exec_within(self, s: N.Within, scope: Scope) -> None:
        """`within { ... } { body } on_exceed { fallback }`.

        The handler catches a breach of this block's own budget or of any budget opened inside it (say,
        by a sub-flow), but never of an enclosing one: degrading cannot rescue a budget that is already
        spent. Without `on_exceed` the breach propagates and ends the run.
        """
        caught = None
        with self.fx.budget_scope(f"`within` block at line {s.pos.line}", s.budget) as sc:
            try:
                self.exec_block(s.body, scope)
            except BudgetExceeded as e:
                if s.on_exceed is None or sc is None or e.depth < sc.depth:
                    raise
                caught = e
        if caught is not None:
            self.tracer.note(f"⚠ {caught.message}; running `on_exceed`")
            self.exec_block(s.on_exceed, scope)

    def exec_par(self, s: N.Par, scope: Scope) -> None:
        """Run the bindings concurrently (see `run_parallel`), then bind each one's result."""
        results = self.run_parallel(len(s.lets), lambda i: self.eval(s.lets[i].value, scope))
        for let, v in zip(s.lets, results):
            scope.define(let.name, v)

    def eval_par_for(self, e: N.ParFor, scope: Scope) -> list:
        """`par for x in xs max N { body }`: `body` once per item, in parallel, as the branches of a `par`."""
        items = self.eval(e.items, scope)
        if not isinstance(items, list):
            raise RuntimeFlowError(f"`par for` at line {e.pos.line} needs a list, got {type(items).__name__}")
        if len(items) > e.max:                         # checked up front, so no item is half-processed
            raise RuntimeFlowError(f"`par for {e.name} in ... max {e.max}` at line {e.pos.line}: the list has "
                                   f"{len(items)} items, more than {e.max}")
        self.tracer.note(f"⇉ par for {e.name}: {len(items)} item(s), up to {self.max_parallel} at a time")

        def item(i: int):
            inner = Scope(scope)
            inner.define(e.name, items[i])
            return self.eval(e.body, inner)
        return self.run_parallel(len(items), item)

    def run_parallel(self, n: int, fn) -> list:
        """Run `fn(0) .. fn(n-1)` as the branches of a `par`, at most `max_parallel` at a time, and return the
        results in order.

        Every branch reads the enclosing scope and only its own result is kept, so branches cannot interfere.
        Effects inside branch i get structural step ids under this node's slot, which keeps the journal
        replayable whatever order the branches finish in. Branches start in order; once one fails, the ones not
        started yet are skipped (a branch waiting for a person does not count as failing), and the started ones
        run until they finish or stop. Then the failure of the lowest-numbered branch is raised. Every branch
        before a failed one has started, so which failure that is never depends on timing.
        """
        if n == 0:
            return []
        token = self.fx.par_begin(n)
        depth, stack, catching = self.tracer.depth, list(self.flow_stack), self.catching
        stop = threading.Event()
        skipped = object()

        def work(i: int):
            if stop.is_set():
                return skipped
            self._tl.stack = list(stack)
            self._tl.catching = catching               # a `par` inside `try`: its branches' failures are caught
            self.tracer.depth = depth
            try:
                with self.fx.branch(token, i):
                    return fn(i)
            except Suspended:
                raise
            except BaseException:
                stop.set()
                raise

        results, errors = [None] * n, [None] * n
        futures = None
        if n > 1:
            futures = []
            try:
                with ThreadPoolExecutor(max_workers=min(n, self.max_parallel)) as pool:   # runs them in order
                    for i in range(n):
                        futures.append(pool.submit(work, i))
            except RuntimeError:
                if futures:                 # some started: a real failure, not a place without threads
                    raise
                futures = None              # no thread can start (Pyodide, in the browser playground)
        if futures is None:                 # one item, or no threads: one after another, in order
            for i in range(n):
                try:
                    results[i] = work(i)
                except BaseException as e:  # noqa: BLE001
                    errors[i] = e
        else:
            for i, f in enumerate(futures):
                try:
                    results[i] = f.result()
                except BaseException as e:  # noqa: BLE001
                    errors[i] = e
        first = next((e for e in errors if e is not None), None)
        if first is not None:
            raise first
        return results

    def exec_match(self, m: N.Match, scope: Scope) -> None:
        """A variant matches the arm of its name; a plain value (a Text, Int, Float, Bool, list, map or record in
        a union such as `Text | none`) the arm of its type, if one names it; anything but `none` matches `some`."""
        subject = self.eval(m.subject, scope)
        if isinstance(subject, Variant):
            name, payload = subject.name, subject.payload
        else:
            name, payload = self.type_name_of(subject, m), subject
        for arm in m.arms:
            if arm.pattern in ("_", name) or (arm.pattern == "some" and name != "none"):
                self.arm_taken(arm)
                inner = Scope(scope)
                if arm.binding:
                    inner.define(arm.binding, subject if arm.pattern == "some" else payload)
                self.exec_stmt(arm.body, inner)
                return
        raise RuntimeFlowError(f"no match arm for `{name or short(subject)}`")

    def arm_taken(self, arm: N.Arm) -> None:
        """Called with each `match` arm about to run; `gmd test` overrides it to see which arms its tests reach."""

    def type_name_of(self, v: Any, m: N.Match) -> Optional[str]:
        """The arm name a plain value goes to: its primitive type, or for a record the record type an arm names
        (a union holds at most one record type that is not tagged; see `conform`). None: only `some` or `_`."""
        if isinstance(v, bool):
            return "Bool"
        if isinstance(v, int):
            return "Int"
        if isinstance(v, float):
            return "Float"
        if isinstance(v, str):
            return "Text"
        if v is None:
            return "Unit"
        if isinstance(v, dict):
            return next((a.pattern for a in m.arms if a.pattern in self.chk.types
                         and self.chk.types[a.pattern].fields is not None), None)
        return None

    # ---------- expressions ----------
    def eval(self, e, scope: Scope) -> Any:
        if isinstance(e, N.Str):
            return e.value
        if isinstance(e, N.Num):
            return float(e.value) if e.is_float else self._number(int(e.value), e)
        if isinstance(e, N.BoolLit):
            return e.value
        if isinstance(e, N.ListLit):
            return [self.eval(x, scope) for x in e.items]
        if isinstance(e, N.MapLit):
            out = {}
            for k, x in zip(e.keys, e.values):         # in the order written: a key, then its value
                key = self.eval(k, scope)
                out[key] = self.eval(x, scope)
            return out
        if isinstance(e, N.RecordLit):
            return self.eval_record(e, scope)
        if isinstance(e, N.Index):
            xs, i = self.eval(e.target, scope), self.eval(e.index, scope)
            if not isinstance(xs, list):
                raise RuntimeFlowError(f"line {e.pos.line}: only a list can be indexed, got {type(xs).__name__}")
            if isinstance(i, bool) or not isinstance(i, int) or not 0 <= i < len(xs):
                raise RuntimeFlowError(f"line {e.pos.line}: index {i!r} is out of range for a list of "
                                       f"{len(xs)} item(s) (indexes start at 0)")
            return xs[i]
        if isinstance(e, N.Field):
            v = self.eval(e.target, scope)
            for seg in e.name.split("."):
                if not isinstance(v, dict) or seg not in v:
                    raise RuntimeFlowError(f"line {e.pos.line}: no field `{seg}`")
                v = v[seg]
            return v
        if isinstance(e, N.StateRead):
            return self.eval_state(e)
        if isinstance(e, N.Ident):
            return self.eval_ident(e, scope)
        if isinstance(e, N.Call):
            return self.eval_call(e, scope)
        if isinstance(e, N.Eq):
            same = self.eval(e.left, scope) == self.eval(e.right, scope)
            return (not same) if e.negate else same
        if isinstance(e, N.BoolOp):                    # the right side runs only when it decides the result
            left = self._bool(self.eval(e.left, scope), e)
            if left == (e.op == "or"):
                return left
            return self._bool(self.eval(e.right, scope), e)
        if isinstance(e, N.Not):
            return not self._bool(self.eval(e.operand, scope), e)
        if isinstance(e, N.Compare):
            a, b = self.eval(e.left, scope), self.eval(e.right, scope)
            if isinstance(a, bool) or isinstance(b, bool) or not isinstance(a, (int, float)) \
                    or not isinstance(b, (int, float)):
                raise RuntimeFlowError(f"line {e.pos.line}: `{e.op}` needs numbers, got {a!r} and {b!r}")
            return _COMPARE[e.op](a, b)
        if isinstance(e, N.Try):
            return self.eval_try(e, scope)
        if isinstance(e, N.ParFor):
            return self.eval_par_for(e, scope)
        if isinstance(e, N.Arith):
            return self.eval_arith(e, self.eval(e.left, scope), self.eval(e.right, scope))
        if isinstance(e, N.Neg):
            v = self.eval(e.operand, scope)
            return self._number(-v, e) if self._is_number(v) else self._bad("-", v, v, e)
        raise RuntimeFlowError(f"unsupported expression {type(e).__name__}")

    # ---------- arithmetic ----------
    @staticmethod
    def _is_number(v) -> bool:
        return isinstance(v, (int, float)) and not isinstance(v, bool)

    @staticmethod
    def _bad(op, a, b, e):                         # the checker (E076) makes this unreachable
        raise RuntimeFlowError(f"line {e.pos.line}: `{op}` cannot take {a!r} and {b!r}")

    @staticmethod
    def _number(v, e):
        """A result must be an Int within signed 64 bits, or a finite Float (JSON has no infinity)."""
        if isinstance(v, int) and not INT_MIN <= v <= INT_MAX:
            raise RuntimeFlowError(f"line {e.pos.line}: the result is too large for an Int "
                                   f"(it must be between {INT_MIN} and {INT_MAX})")
        if isinstance(v, float) and not math.isfinite(v):
            raise RuntimeFlowError(f"line {e.pos.line}: the result is too large for a Float")
        return v

    def eval_arith(self, e: N.Arith, a, b):
        if e.op == "+" and isinstance(a, str) and isinstance(b, str):
            return a + b
        if not (self._is_number(a) and self._is_number(b) and type(a) is type(b)):
            self._bad(e.op, a, b, e)
        if e.op in ("/", "%") and b == 0:
            raise RuntimeFlowError(f"line {e.pos.line}: division by zero")
        if e.op == "+":
            return self._number(a + b, e)
        if e.op == "-":
            return self._number(a - b, e)
        if e.op == "*":
            return self._number(a * b, e)
        if isinstance(a, float):
            return self._number(a / b if e.op == "/" else math.fmod(a, b), e)
        q = abs(a) // abs(b) * (1 if (a < 0) == (b < 0) else -1)     # Int / Int rounds toward zero
        return self._number(q if e.op == "/" else a - b * q, e)    # and % keeps the sign of `a`

    # ---------- records and variants ----------
    def eval_record(self, e: N.RecordLit, scope: Scope) -> dict:
        """A new record: the literal's fields in the order its type declares them, or a copy of `base` with
        some fields replaced. Field values are evaluated in the order they are written."""
        out = {}
        if e.base is not None:
            base = self.eval(e.base, scope)
            if not isinstance(base, dict):             # the checker (E012) makes this unreachable
                raise RuntimeFlowError(f"line {e.pos.line}: `with` needs a record, got {base!r}")
            out = dict(base)
            if e.type_name is None:     # the base's type is known only at run time, as for the value a
                for f in e.fields:      # `human.review` mock is given: its answer is checked against it after
                    if f.name not in out:
                        raise RuntimeFlowError(f"line {e.pos.line}: the record has no field `{f.name}`")
                    out[f.name] = self.eval(f.value, scope)
                return out
        fields = self.chk.types[e.type_name].fields
        for f in e.fields:
            out[f.name] = self.conform(self.eval(f.value, scope), self.chk.type_set(fields[f.name]))
            self.check_limits(fields[f.name], out[f.name], f"field `{f.name}`", f.pos)
        return {f: out[f] for f in fields}

    def check_limits(self, variants: Optional[list], value: Any, what: str, pos: N.Pos) -> None:
        """Fail the run if `value` breaks a limit of its declared type (`Text max 280`, `Int in 1..5`). Only
        types with limits somewhere inside them are looked at, so other programs pay nothing for this."""
        if not variants:
            return
        key = id(variants)
        has = self._has_limits.get(key)
        if has is None:
            has = self._has_limits[key] = self.chk.tenv.has_limits(variants)
        if not has:
            return
        try:
            self.chk.tenv.check_limits(variants, value)
        except ValidationError as e:
            where = str(e).split(": ", 1)
            inside = "" if where[0] == "$" else f" (at {where[0].replace('$', 'it', 1)})"
            raise RuntimeFlowError(f"line {pos.line}: {what} is outside the limits of its type{inside}: "
                                   f"{where[-1]}") from None

    def conform(self, v: Any, t: Optional[frozenset]) -> Any:
        """Give a value the run-time form of the type it goes into. A record on its own is a plain dict, but
        inside a union with other members (`Diff | Abort`) it is tagged with its type's name, as an agent's
        answer of that union would be; except when the union's only other members are `none`, Texts, numbers,
        Bools, lists and maps (`Profile?`), which no JSON object can be mistaken for. Lists, maps, record fields
        and payloads are conformed in turn."""
        if not t:
            return v
        types = self.chk.types
        if isinstance(v, dict):
            recs = [n for n in sorted(t) if n in types and types[n].fields is not None]
            match = [n for n in recs if set(types[n].fields) == set(v)]
            if not match:
                if any(map(N.is_map, t)):
                    vals = self.chk.vals(t)
                    return {k: self.conform(x, vals) for k, x in v.items()}
                return v
            inner = {k: self.conform(x, self.chk.type_set(types[match[0]].fields[k])) for k, x in v.items()}
            return inner if len(t) == 1 or self.chk.plain_record(t) == match[0] else Variant(match[0], inner)
        if isinstance(v, Variant) and v.payload is not None:
            d = types.get(v.name)
            if d is not None and d.fields is not None and v.name in t and (
                    len(t) == 1 or self.chk.plain_record(t) == v.name):
                return self.conform(v.payload, t)              # a tagged record going where it is plain
            if v.name in self.chk.payloads:
                return Variant(v.name, self.conform(v.payload,
                                                    self.chk.type_set([N.Variant(self.chk.payloads[v.name])])))
            return v
        if isinstance(v, list) and any(map(N.is_list, t)):
            elems = self.chk.elems(t)
            return [self.conform(x, elems) for x in v]
        return v

    @staticmethod
    def _bool(v, e) -> bool:
        if not isinstance(v, bool):                    # the checker (E072) makes this unreachable
            raise RuntimeFlowError(f"line {e.pos.line}: expected a Bool, got {v!r}")
        return v

    # ---------- try ----------
    @property
    def catching(self) -> int:
        """How many `try` expressions are being evaluated on this thread. While it is above 0, a step that fails
        in a way `try` catches is journaled as that outcome ("caught"), so a resume replays the failure."""
        return getattr(self._tl, "catching", 0)

    def eval_try(self, e: N.Try, scope: Scope) -> Variant:
        self._tl.catching = self.catching + 1
        try:
            value = self.eval(e.call, scope)
        except Exception as err:  # noqa: BLE001  (failure_of decides; everything else is re-raised)
            caught = failure_of(err)
            if caught is None:
                raise
            kind, message = caught
            self.tracer.note(f"↳ try caught {kind}: {message[:120]}")
            return Variant("failed", {"kind": Variant(kind), "message": message})
        finally:
            self._tl.catching -= 1
        return Variant("ok", value)

    @staticmethod
    def list_call(c: N.Call, args: list) -> Any:
        """The list built-ins. Pure: nothing is journaled, and lists are never changed in place."""
        xs = args[0] if args else None
        if not isinstance(xs, list):
            raise RuntimeFlowError(f"`{c.name}` at line {c.pos.line} needs a list, got {type(xs).__name__}")
        if c.name == "list.len":
            return len(xs)
        if c.name == "list.append":
            return xs + [args[1]]
        if c.name == "list.contains":
            return args[1] in xs
        raise RuntimeFlowError(f"unknown built-in `{c.name}`")

    def eval_wait(self, c: N.Call, scope: Scope) -> Any:
        """`human.ask`, `event.wait` and `time.sleep`: each suspends the run until it can go on (see journaled.py)."""
        if c.name == "human.ask":
            return self.fx.human_ask(self.eval(c.args[0], scope), EditType(self.chk.tenv, c.answer_type))
        if c.name == "time.sleep":
            self.fx.time_sleep(wait_seconds(c.args[0].text))
            return None
        seconds = wait_seconds(c.args[1].text)
        name = c.args[0].value
        decl = self.chk.events[name]
        show = to_jsonable(self.eval(c.args[2], scope)) if len(c.args) == 3 else None
        got = self.fx.event_wait(name, seconds, EditType(self.chk.tenv, variants_to_json(decl.type)), show=show)
        return Variant("timed_out") if got is NO_EVENT else Variant("received", got)

    @staticmethod
    def text_of(v) -> str:
        """`text.of`: `true`/`false` as ganymede-flow writes them, numbers as JSON does (`2`, `1.5`), a variant by name."""
        if isinstance(v, bool):
            return "true" if v else "false"
        if isinstance(v, Variant):
            return v.name
        return json.dumps(to_jsonable(v))

    def state_default(self, decl: N.StateDecl) -> Any:
        """A state's declared default (pure, so it can be evaluated anywhere), in its type's run-time form."""
        v = self.conform(self.eval(decl.default, Scope()), self.chk.type_set(decl.type))
        self.check_limits(decl.type, v, f"the default of state `{decl.name}`", decl.pos)
        return v

    def eval_state(self, e: N.StateRead) -> Any:
        """`thread.NAME` (and `thread.NAME.field`): the thread's value now, or the default if none was written."""
        decl = self.chk.states[e.state]
        found, v = self.fx.state_read(e.state, EditType(self.chk.tenv, variants_to_json(decl.type)))
        if not found:
            v = self.state_default(decl)
        for seg in e.path:
            if isinstance(v, Variant) and isinstance(v.payload, dict):
                v = v.payload
            if not isinstance(v, dict) or seg not in v:
                raise RuntimeFlowError(f"`{e.name}`: no field `{seg}`")
            v = v[seg]
        return v

    def eval_ident(self, e: N.Ident, scope: Scope) -> Any:
        root, *path = e.name.split(".")
        if scope.lookup(root) is not None:
            v = scope.get(root)
            for seg in path:
                if not isinstance(v, dict) or seg not in v:
                    raise RuntimeFlowError(f"`{e.name}`: no field `{seg}`")
                v = v[seg]
            return v
        if e.name in self.variants:
            return Variant(e.name)
        raise RuntimeFlowError(f"undefined name `{e.name}`")

    def eval_call(self, c: N.Call, scope: Scope) -> Any:
        if c.calls_of is not None:                     # `calls(name)` in a test
            return self.fx.count(c.calls_of)
        if c.loose:                                    # `edited(v)` and the like, in a mock of a person or event
            return Variant(c.name, self.eval(c.args[0], scope))
        if c.name in WAITS and c.name not in self.chk.callables:
            return self.eval_wait(c, scope)
        args = [self.eval(a, scope) for a in c.args]
        if c.name == "human.approve":
            self.fx.human_approve(args[0] if args else None)
            return None
        if c.name == "human.review":
            edit = EditType(self.chk.tenv, c.review_type) if c.review_type else None
            verdict, payload = self.fx.human_review(args[0] if args else None, edit)
            if verdict == "approved":
                return Variant("approved")
            return Variant("edited", payload) if verdict == "edited" else Variant("rejected", payload or "")
        if c.name in HELPERS:
            try:
                return stdlib.call(c.name, args, as_float=c.as_float)
            except ValueError as e:                    # an Int result outside 64 bits, as for arithmetic
                raise RuntimeFlowError(f"line {c.pos.line}: `{c.name}`: {e}") from None
        if c.name.startswith("list."):
            return self.list_call(c, args)
        if c.name == "text.of":
            return self.text_of(args[0])
        if c.name == "run.id":
            return self.fx.this_run_id()
        decl = self.chk.callables.get(c.name)
        if decl is None and c.name in self.chk.payloads:       # `rejected("reason")`: a variant, not a call
            payload = self._payload_types.setdefault(c.name, [N.Variant(self.chk.payloads[c.name])])
            self.check_limits(payload, args[0], f"the payload of `{c.name}`", c.pos)
            return self.conform(Variant(c.name, args[0]), frozenset({c.name}))
        if decl is None and c.name == "partial" and self.chk.partial_built_in():   # a result cut short by a budget
            return Variant(c.name, self.conform(args[0], c.payload_type))
        if decl is None:
            raise RuntimeFlowError(f"unknown function `{c.name}`")
        named = {}
        for p, v in zip(decl.params, args):
            named[p.name] = self.conform(v, self.chk.type_set(p.type))
            self.check_limits(p.type, named[p.name], f"argument `{p.name}` of `{c.name}`", c.pos)
        if isinstance(decl, N.AgentDecl):
            return self.fx.call_agent(decl, named)
        if isinstance(decl, N.ToolDecl):
            flow = self.flow_stack[-1]
            return self.fx.call_tool(decl, named, self.chk.resolve(flow.grants), f"flow `{flow.name}`")
        return self.run_flow(decl, named)
