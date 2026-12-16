"""Static worst-case estimates: how much can a flow spend before it finishes?

This is an *upper bound under stated assumptions*, not a prediction. A model call's input size depends on
data the compiler cannot see, so the estimator assumes a fixed amount of fresh context per call
(`[estimate] input_tokens`) plus the conversation growing by one full output per round. Everything it assumes
is printed with the result and can be changed in ganymede.toml. Enforcement at run time (budget.py) is what
actually guarantees a limit; the estimate tells you in advance when a limit is likely to bite.

How statements combine
    sequence          add
    if / match        the most expensive branch
    loop max N        N x the body
    par               calls, tokens and cost add up; time is the slowest branch, once per `max_parallel` branches
    par for ... max N N x the body for calls, tokens and cost; time as for `par` with N branches
    within { ... }    the body is capped by its own budget (a hard cap), then the on_exceed handler is added
    sub-flow          its body, capped by its own budget if it has one
    human.approve     free (and waiting for a person is not counted as running time)
    memory N          each model call of that agent also carries N earlier questions and answers as input
    with { ... }      an agent's own max_tokens, rounds and retries replace those of [run]
    agent tools       an agent that may call agents or flows (`tools [...]`) may call the dearest of them
                      `tools_per_round` times in each of its model calls

Growth with input size
    With `symbolic=True`, a `for` or `par for` that walks one of the flow's own list parameters counts its
    length (`n = len(tickets)`) instead of its `max`, so calls, tokens and cost come out as polynomials in the
    input sizes (`Poly`). Every operation above keeps an upper bound on polynomials with non-negative
    coefficients: a branch takes the larger coefficient of each term, and a budget caps the polynomial
    (`min(2 + 3·n, 10)`). A cap that cannot be carried through a multiplication by a size is dropped, which
    keeps the bound sound but looser. No recursion (E066) and a `max` on every loop (E020) are why the
    worst case is always such a polynomial.

Budgets that grow with input size
    A flow's own budget may be a formula in the same sizes (`calls: 2 + 3 * len(tickets)`). It is checked
    against the symbolic worst case term by term: when no coefficient of the estimate is above the budget's,
    the flow fits for every input. Otherwise every size up to its loop's `max` is tried (a longer list fails
    the run before its loop starts), with the budget counting no more items than the parameter's own `max`,
    as the run does, and B001 names the sizes where the worst case is over the budget. A
    sub-flow's formula budget does not cap the caller's estimate, which stays an upper bound.
"""
from __future__ import annotations

import itertools
from dataclasses import dataclass, field, replace
from typing import Optional

from . import nodes as N
from .agentsettings import settings_of
from .budget import Limits, Price, fmt_cost, fmt_time, formula_sizes, parse_budget, worst_cost_micro
from .checker import Checker
from .diagnostics import Diagnostic
from .effects import MODEL_ALIASES, resolve_model
from .typeops import TypeEnv


@dataclass
class EstimateConfig:
    # these three are real runtime settings ([run] in ganymede.toml), shared with the runtime
    max_tokens: int = 4096
    max_rounds: int = 8
    max_retries: int = 2
    max_parallel: int = 8             # `par` branches / `par for` items at once: only affects time
    # these are assumptions about your data and tools ([estimate] in ganymede.toml)
    input_tokens: int = 4000          # fresh context per model call (prompt + interpolated values)
    tool_result_tokens: int = 1000    # what one tool result adds to the conversation
    tools_per_round: int = 4          # tool calls a model may make in one turn
    model_seconds: int = 30           # wall time of one model call
    tool_seconds: int = 5             # wall time of one tool call

    def assumptions(self) -> str:
        return (f"up to {self.input_tokens:,} fresh input tokens per model call (plus conversation growth), "
                f"{self.max_tokens:,} output tokens per call, {self.max_rounds} rounds and "
                f"{self.max_retries} validation retries per agent (unless its `with` sets its own), "
                f"{self.tools_per_round} tool calls of "
                f"~{self.tool_result_tokens:,} tokens per round, {self.model_seconds}s per model call, "
                f"{self.tool_seconds}s per tool call")


class Poly:
    """A worst case that grows with input sizes: a polynomial with non-negative integer coefficients in the
    lengths of a flow's list parameters, at most `cap` when a budget caps it. A constant is kept as a plain
    int (see `_norm`), so a Poly always has a size in it."""
    __slots__ = ("terms", "cap")

    def __init__(self, terms: dict, cap: Optional[int] = None):
        self.terms = {k: v for k, v in terms.items() if v}      # (size, size, ...) sorted -> coefficient
        self.cap = cap

    @staticmethod
    def size(name: str) -> "Poly":
        return Poly({(name,): 1})

    def at(self, values: dict) -> int:
        total = 0
        for mono, c in self.terms.items():
            term = c
            for v in mono:
                term *= values[v]
            total += term
        return total if self.cap is None else min(total, self.cap)

    def degree(self) -> int:
        return max(len(m) for m in self.terms)

    def __eq__(self, o):
        return isinstance(o, Poly) and self.terms == o.terms and self.cap == o.cap

    def __hash__(self):
        return hash((tuple(sorted(self.terms.items())), self.cap))

    def __repr__(self):
        return f"Poly({self.terms!r}, cap={self.cap!r})"

    __add__ = __radd__ = lambda self, o: _add(self, o)
    __mul__ = __rmul__ = lambda self, o: _mul(self, o)


def _terms(x) -> dict:
    return x.terms if isinstance(x, Poly) else {(): x}


def _cap(x) -> Optional[int]:
    """The most `x` can be whatever the sizes: an int is its own cap; a Poly has one only if a budget capped it."""
    return x if not isinstance(x, Poly) else x.cap


def _norm(terms: dict, cap: Optional[int] = None):
    terms = {k: v for k, v in terms.items() if v}
    if all(k == () for k in terms):
        c = terms.get((), 0)
        return c if cap is None else min(c, cap)
    return Poly(terms, cap)


def _add(a, b):
    if not isinstance(a, Poly) and not isinstance(b, Poly):
        return a + b
    ta, tb = _terms(a), _terms(b)
    ca, cb = _cap(a), _cap(b)
    return _norm({k: ta.get(k, 0) + tb.get(k, 0) for k in {*ta, *tb}},
                 None if ca is None or cb is None else ca + cb)


def _max(a, b):
    """An upper bound of both: the larger coefficient of each term (the same as `max` on plain numbers)."""
    if not isinstance(a, Poly) and not isinstance(b, Poly):
        return max(a, b)
    ta, tb = _terms(a), _terms(b)
    ca, cb = _cap(a), _cap(b)
    return _norm({k: max(ta.get(k, 0), tb.get(k, 0)) for k in {*ta, *tb}},
                 None if ca is None or cb is None else max(ca, cb))


def _mul(a, b):
    if not isinstance(a, Poly) and not isinstance(b, Poly):
        return a * b
    if not isinstance(b, Poly):
        a, b = b, a                                   # now `b` is a Poly
    if not isinstance(a, Poly) and b.cap is not None:
        return _norm({k: v * a for k, v in b.terms.items()}, b.cap * a)
    out: dict = {}
    for ma, va in _terms(a).items():
        for mb, vb in b.terms.items():
            mono = tuple(sorted(ma + mb))
            out[mono] = out.get(mono, 0) + va * vb
    return _norm(out)                                 # min(a, A) * n <= a * n: dropping the cap stays an upper bound


def _min(a, limit: int):
    if not isinstance(a, Poly):
        return min(a, limit)
    return _norm(a.terms, limit if a.cap is None else min(a.cap, limit))


@dataclass(frozen=True)
class Est:
    # each is an int, or a Poly when the estimate is symbolic in input sizes (see `Estimator(symbolic=True)`)
    calls: int = 0
    tin: int = 0
    tout: int = 0
    cost: Optional[int] = 0           # micro-USD; None = unknown (a model has no configured price)
    ms: int = 0

    @property
    def tokens(self) -> int:
        return _add(self.tin, self.tout)

    def __add__(self, o: "Est") -> "Est":
        return Est(_add(self.calls, o.calls), _add(self.tin, o.tin), _add(self.tout, o.tout),
                   _sum(self.cost, o.cost), _add(self.ms, o.ms))

    def alt(self, o: "Est") -> "Est":
        return Est(_max(self.calls, o.calls), _max(self.tin, o.tin), _max(self.tout, o.tout),
                   None if self.cost is None or o.cost is None else _max(self.cost, o.cost), _max(self.ms, o.ms))

    def times(self, n) -> "Est":
        return Est(_mul(self.calls, n), _mul(self.tin, n), _mul(self.tout, n),
                   None if self.cost is None else _mul(self.cost, n), _mul(self.ms, n))

    def par(self, o: "Est") -> "Est":
        return Est(_add(self.calls, o.calls), _add(self.tin, o.tin), _add(self.tout, o.tout),
                   _sum(self.cost, o.cost), _max(self.ms, o.ms))

    def capped(self, lim: Limits) -> "Est":
        """A budget is a hard cap, so nothing inside it can cost more than the budget allows."""
        e = self
        if lim.calls is not None:
            e = replace(e, calls=_min(e.calls, lim.calls))
        if lim.tokens is not None:
            if isinstance(e.tin, Poly) or isinstance(e.tout, Poly):
                e = replace(e, tin=_min(e.tin, lim.tokens), tout=_min(e.tout, lim.tokens))
            elif e.tokens > lim.tokens:
                tin = lim.tokens * e.tin // e.tokens
                e = replace(e, tin=tin, tout=lim.tokens - tin)
        if lim.cost is not None:
            e = replace(e, cost=lim.cost if e.cost is None else _min(e.cost, lim.cost))
        if lim.time_ms is not None:
            e = replace(e, ms=_min(e.ms, lim.time_ms))
        return e


def _sum(a, b):
    return None if a is None or b is None else _add(a, b)


ZERO = Est()


class Estimator:
    def __init__(self, chk: Checker, cfg: Optional[EstimateConfig] = None, prices: Optional[dict] = None,
                 models: Optional[dict] = None, model_override: Optional[str] = None, symbolic: bool = False):
        self.chk, self.cfg = chk, cfg or EstimateConfig()
        self.symbolic = symbolic
        self._sizes: dict = {}                    # symbolic: a list parameter in scope -> the size it stands for
        self.size_max: dict = {}                  # symbolic: a size -> the largest `max` of a loop walking it
        self.prices = prices or {}
        self.models = {**MODEL_ALIASES, **(models or {})}
        self.override = model_override
        self.tenv = TypeEnv(chk.types)
        self.missing_prices: set = set()

    # ---------------------------------------------------------------- leaves
    def model_of(self, agent: N.AgentDecl) -> str:
        return resolve_model(agent, self.models, self.override)

    def agent(self, a: N.AgentDecl, _stack: tuple = ()) -> Est:
        if a.name in _stack:                      # the checker rejects such cycles (E066); never loop here
            return ZERO
        est = self._agent_alone(a)
        # agents and flows it may call as tools: up to `tools_per_round` calls of the dearest, every round
        callees = ZERO
        for name in a.tools:
            d = self.chk.callables.get(name)
            if isinstance(d, N.AgentDecl):
                callees = callees.alt(self.agent(d, _stack + (a.name,)))
            elif isinstance(d, N.FlowDecl):
                callees = callees.alt(self.flow(d, cap=True, _stack=_stack + (a.name,), sizes={}))
        if callees != ZERO:
            est = est + callees.times(est.calls * self.cfg.tools_per_round)
        return est.capped(parse_budget(a.budget)[0]) if a.budget else est

    def _agent_alone(self, a: N.AgentDecl) -> Est:
        """The agent's own model calls, without the agents and flows it may call."""
        c, s = self.cfg, settings_of(a)          # the agent's `with { ... }` wins over [run]
        max_tokens = s.max_tokens or c.max_tokens
        max_rounds = s.rounds or c.max_rounds
        max_retries = c.max_retries if s.retries is None else s.retries
        plain = self.tenv.is_text(a.ret) or self.tenv.is_unit(a.ret)
        if a.tools:
            calls = max_rounds
        elif plain:
            calls = 1
        else:
            calls = min(max_rounds, 1 + max_retries)
        growth = max_tokens + (c.tool_result_tokens * c.tools_per_round if a.tools else 0)
        remembered = (a.memory or 0) * (c.input_tokens + max_tokens)     # `memory N`: N earlier exchanges
        tin = sum(c.input_tokens + remembered + k * growth for k in range(calls))
        tout = calls * max_tokens
        ms = calls * c.model_seconds * 1000 + (calls * c.tools_per_round * c.tool_seconds * 1000 if a.tools else 0)
        model = self.model_of(a)
        price: Optional[Price] = self.prices.get(model)
        if price is None:
            self.missing_prices.add(model)
        # worst case: every input token at its dearest, written to the cache when that costs more than input
        return Est(calls, tin, tout, worst_cost_micro(price, tin, tout) if price else None, ms)

    # ---------------------------------------------------------------- flows and statements
    def flow(self, f: N.FlowDecl, cap: bool = True, lines: Optional[list] = None, _stack: tuple = (),
             sizes: Optional[dict] = None) -> Est:
        """`sizes` (symbolic only): which of the flow's parameters stand for which size. The flow being
        estimated gets one size per parameter; a sub-flow gets those of the arguments it is called with."""
        if f.name in _stack:                      # the checker rejects recursion (E066); never loop here
            return ZERO
        outer = self._sizes
        if self.symbolic:
            if sizes is None:
                sizes = {p.name: p.name for p in f.params}
            rebound = _rebound(f.body)            # a `let` that reuses the name no longer means the parameter
            self._sizes = {k: v for k, v in sizes.items() if k not in rebound}
        try:
            est = self.block(f.body, lines, 0, _stack + (f.name,))
        finally:
            self._sizes = outer
        if cap and f.budget:
            est = est.capped(parse_budget(f.budget)[0])
        return est

    def count(self, items, most: int):
        """How many times a loop over `items` runs: its `max`, or (symbolic) the size of a list parameter."""
        if self.symbolic and type(items) is N.Ident and items.name in self._sizes:
            size = self._sizes[items.name]
            self.size_max[size] = max(self.size_max.get(size, 0), most)
            return Poly.size(size)
        return most

    def block(self, stmts, lines, depth, stack) -> Est:
        total = ZERO
        for s in stmts or []:
            total = total + self.stmt(s, lines, depth, stack)
        return total

    def stmt(self, s, lines, depth, stack) -> Est:
        slot = None
        if lines is not None:
            slot = len(lines)
            lines.append(None)
        est = self._stmt(s, lines, depth, stack)
        if lines is not None:
            lines[slot] = (depth, self.label(s), est) if est != ZERO else None
        return est

    def _stmt(self, s, lines, depth, stack) -> Est:
        sub = (lambda stmts: self.block(stmts, lines, depth + 1, stack))
        if isinstance(s, (N.Let, N.Assign)):
            return self.expr(s.value, stack)
        if isinstance(s, N.Return):
            return self.expr(s.value, stack)
        if isinstance(s, N.Fail):
            return self.expr(s.message, stack)
        if isinstance(s, N.ExprStmt):
            return self.expr(s.expr, stack)
        if isinstance(s, N.If):
            return self.expr(s.cond, stack) + sub(s.then).alt(sub(s.orelse))
        if isinstance(s, N.Match):
            arms = ZERO
            for arm in s.arms:
                arms = arms.alt(self.stmt(arm.body, lines, depth + 1, stack))
            return self.expr(s.subject, stack) + arms
        if isinstance(s, N.Loop):
            return sub(s.body).times(s.max)
        if isinstance(s, N.For):                      # at most `max` items, or the run fails before any
            return self.expr(s.items, stack) + sub(s.body).times(self.count(s.items, s.max))
        if isinstance(s, N.Par):
            total = ZERO
            for let in s.lets:
                total = total.par(self.expr(let.value, stack))
            return self.waves(total, len(s.lets))
        if isinstance(s, N.Within):
            body = sub(s.body).capped(parse_budget(s.budget)[0])
            return body + (sub(s.on_exceed) if s.on_exceed else ZERO)
        if isinstance(s, N.Block):
            return sub(s.body)
        return ZERO                                   # Fail

    def expr(self, e, stack) -> Est:
        if isinstance(e, (N.Eq, N.BoolOp, N.Compare, N.Arith)):     # worst case: `and`/`or` run both sides
            return self.expr(e.left, stack) + self.expr(e.right, stack)
        if isinstance(e, (N.Not, N.Neg)):
            return self.expr(e.operand, stack)
        if isinstance(e, N.Try):                            # catching a failure never adds calls
            return self.expr(e.call, stack)
        if isinstance(e, N.ParFor):                         # at most `max` items, or the run fails before any
            body = self.expr(e.body, stack)
            n = self.count(e.items, e.max)
            return self.expr(e.items, stack) + self.waves(body.times(n), e.max, body.ms)
        if isinstance(e, (N.ListLit, N.MapLit, N.Index, N.Field, N.RecordLit)):
            parts = (e.items if isinstance(e, (N.ListLit, N.MapLit)) else
                     [e.target, e.index] if isinstance(e, N.Index) else
                     [f.value for f in e.fields] + ([e.base] if e.base is not None else [])
                     if isinstance(e, N.RecordLit) else [e.target])
            total = ZERO
            for x in parts:
                total = total + self.expr(x, stack)
            return total
        if not isinstance(e, N.Call):
            return ZERO
        total = ZERO
        for a in e.args:
            total = total + self.expr(a, stack)
        decl = self.chk.callables.get(e.name)
        if isinstance(decl, N.AgentDecl):
            return total + self.agent(decl, stack)
        if isinstance(decl, N.ToolDecl):
            return total + Est(ms=self.cfg.tool_seconds * 1000)
        if isinstance(decl, N.FlowDecl):
            passed = None
            if self.symbolic:                         # a list parameter passed on keeps its size
                passed = {p.name: self._sizes[a.name] for p, a in zip(decl.params, e.args)
                          if type(a) is N.Ident and a.name in self._sizes}
            return total + self.flow(decl, cap=True, _stack=stack, sizes=passed)
        return total                                  # human.approve and unknown names

    def in_sizes(self, f: N.FlowDecl) -> "Growth":
        """The flow's worst case (not capped by its own budget) in its list parameters' sizes."""
        sym = Estimator(self.chk, self.cfg, self.prices, self.models, self.override, symbolic=True)
        e = sym.flow(f, cap=False)
        order = [p.name for p in f.params]
        return Growth(e, {k: sym.size_max[k] for k in sorted(sym.size_max, key=order.index)})

    def growth(self, f: N.FlowDecl) -> Optional["Growth"]:
        """The flow's worst case as a function of its list parameters' sizes, or None if it does not grow
        with them."""
        g = self.in_sizes(f)
        if not any(isinstance(x, Poly) for x in (g.est.calls, g.est.tin, g.est.tout, g.est.cost)):
            return None
        return g

    def waves(self, total: Est, n: int, slowest: Optional[int] = None) -> Est:
        """`n` branches run `max_parallel` at a time: the time is that many rounds of the slowest branch."""
        slowest = total.ms if slowest is None else slowest
        rounds = -(-n // max(1, self.cfg.max_parallel))
        return replace(total, ms=slowest * max(1, rounds))

    @staticmethod
    def label(s) -> str:
        def what(e):
            if isinstance(e, N.Try):
                return "try " + what(e.call)
            if isinstance(e, N.Call):
                return f"{e.name}(…)"
            if isinstance(e, N.ParFor):
                return f"par for {e.name} in … max {e.max} {{ {what(e.body)} }}"
            return getattr(e, "name", "…") if isinstance(e, N.Ident) else "…"
        if isinstance(s, N.Let):
            return f"let {'mut ' if s.mut else ''}{s.name} = {what(s.value)}"
        if isinstance(s, N.Assign):
            return f"{s.name} = {what(s.value)}"
        if isinstance(s, N.Return):
            return f"return {what(s.value)}"
        if isinstance(s, N.ExprStmt):
            return what(s.expr)
        if isinstance(s, N.If):
            return "if …"
        if isinstance(s, N.Match):
            return "match …"
        if isinstance(s, N.Loop):
            return f"loop max {s.max}   (lines below: one iteration)"
        if isinstance(s, N.For):
            return f"for {s.name} in … max {s.max}   (lines below: one item)"
        if isinstance(s, N.Par):
            return "par   (branches run together)"
        if isinstance(s, N.Within):
            return "within {…}   (capped by its budget)"
        return type(s).__name__.lower()


def _rebound(body) -> set:
    """Names a flow's body binds again (`let`, assignment, a loop's item, a `match` arm's binding)."""
    out: set = set()

    def walk(x):
        if isinstance(x, list):
            for y in x:
                walk(y)
            return
        if not hasattr(x, "__dataclass_fields__"):
            return
        if isinstance(x, (N.Let, N.Assign, N.For, N.ParFor)):
            out.add(x.name)
        elif isinstance(x, N.Arm) and x.binding:
            out.add(x.binding)
        for name in x.__dataclass_fields__:
            walk(getattr(x, name))
    walk(body)
    return out


SIZE_LETTERS = "nmkpqrs"
SUPERSCRIPT = str.maketrans("0123456789", "⁰¹²³⁴⁵⁶⁷⁸⁹")


@dataclass
class Growth:
    """A flow's worst case as polynomials in the sizes of its list parameters (calls, tokens, cost; time is
    left as the number at each loop's `max`, since parallel rounds do not grow smoothly)."""
    est: Est
    size_max: dict                    # parameter -> the largest `max` of a loop walking it, in parameter order
    spelled: bool = False             # write `len(tickets)` rather than `n` (where no legend is shown)

    @property
    def letters(self) -> dict:
        return {name: (SIZE_LETTERS[i] if i < len(SIZE_LETTERS) and not self.spelled else f"len({name})")
                for i, name in enumerate(self.size_max)}

    def mono(self, m: tuple) -> str:
        parts = []
        for name in sorted(set(m), key=list(self.size_max).index):
            k = m.count(name)
            parts.append(self.letters[name] + (str(k).translate(SUPERSCRIPT) if k > 1 else ""))
        return "·".join(parts)

    def formula(self, x, fmt=str) -> str:
        if x is None:
            return "n/a"
        if not isinstance(x, Poly):
            return fmt(x)
        order = sorted(x.terms, key=lambda m: (len(m), m))
        text = " + ".join(fmt(c) if not m else (self.mono(m) if c == 1 and fmt is str else f"{fmt(c)}·{self.mono(m)}")
                          for m, c in ((m, x.terms[m]) for m in order))
        if x.cap is not None and Poly(x.terms).at(self.size_max) > x.cap:
            text = f"min({text}, {fmt(x.cap)})"
        return text

    def big_o(self) -> str:
        top = [m for m in self.est.calls.terms if len(m) == self.est.calls.degree()] \
            if isinstance(self.est.calls, Poly) else []
        return "O(" + (" + ".join(sorted(self.mono(m) for m in top)) or "1") + ")"

    def legend(self) -> str:
        return ", ".join(f"{self.letters[name]} = len({name}) ≤ {most}" for name, most in self.size_max.items())


# ---------------------------------------------------------------- budgets that grow with input size
FIT_SEARCH_LIMIT = 100_000            # sizes tried at most; past it a budget is judged by its terms alone


def _fits_by_terms(x, terms: dict) -> bool:
    """Every coefficient of the estimate is at most the budget's: then it fits for every size, since both have
    non-negative coefficients. A cap on the estimate (a budget inside the flow) at most the budget's constant
    term fits too."""
    if all(c <= terms.get(m, 0) for m, c in _terms(x).items()):
        return True
    return _cap(x) is not None and _cap(x) <= terms.get((), 0)


@dataclass
class BudgetFit:
    """How a worst case compares with a budget formula: `where` is None when it fits."""
    shown: "Growth"                   # spells both formulas
    got: str
    limit: str
    where: Optional[str] = None       # the sizes where the worst case is over the budget
    every_size: bool = True           # fits term by term, so for any size; else only up to each loop's `max`


def budget_fit(f: N.FlowDecl, g: "Growth", x, terms: dict, fmt=str, spelled: bool = True) -> BudgetFit:
    """Compare one dimension of the symbolic worst case `x` (an int or a Poly) with a budget formula `terms`
    ({monomial: coefficient}). A size the estimate does not grow with is tried at 0, where the budget is
    smallest; one it grows with is tried from 0 up to its loop's `max`. `spelled=False`: write the sizes with
    the letters of `g`'s legend (`n`) where it has them all."""
    order = [p.name for p in f.params]
    names = sorted({n for m in [*_terms(x), *terms] for n in m}, key=lambda n: order.index(n) if n in order else 0)
    if not spelled and g.size_max and set(names) <= set(g.size_max):
        shown = Growth(g.est, g.size_max)
    else:
        shown = Growth(g.est, {n: g.size_max.get(n, 0) for n in names}, spelled=True)
    fit = BudgetFit(shown, shown.formula(x, fmt), shown.formula(Poly(terms) if any(terms) else terms.get((), 0), fmt))
    typed = {p.name: N.list_max(p.type) for p in f.params}       # the run counts at most this many (interp)
    clipped = any(typed.get(n) is not None and typed[n] < g.size_max.get(n, 0) for m in terms for n in m)
    if not clipped and _fits_by_terms(x, terms):     # a `max` below the loop's would hold the budget back
        return fit
    fit.every_size = False
    walked = [n for n in names if n in g.size_max]
    most = {n: g.size_max[n] for n in walked}
    count = 1
    for n in walked:
        count *= most[n] + 1
    if count > FIT_SEARCH_LIMIT:
        fit.where = "for large inputs"
        return fit
    over = []
    for point in itertools.product(*(range(most[n] + 1) for n in walked)):
        at = {n: 0 for n in names}
        at.update(zip(walked, point))
        got = x.at(at) if isinstance(x, Poly) else x
        counted = {n: v if typed.get(n) is None else min(v, typed[n]) for n, v in at.items()}
        if got > sum(c * _prod(counted[v] for v in m) for m, c in terms.items()):
            over.append(point)
    if not over:
        return fit                    # over the budget only past the `max`, where the run fails first
    if len(walked) == 1:
        name, top, ns = walked[0], most[walked[0]], [p[0] for p in over]
        if ns == list(range(ns[0], top + 1)):
            fit.where = f"when len({name}) > {ns[0] - 1}" if ns[0] else f"whatever len({name}) is"
        elif ns == list(range(0, ns[-1] + 1)):
            fit.where = f"when len({name}) < {ns[-1] + 1}"
        else:
            fit.where = f"when len({name}) = {ns[0]}"
    elif walked:
        first = min(over, key=lambda p: (sum(p), p))
        fit.where = "when " + " and ".join(f"len({n}) = {v}" for n, v in zip(walked, first))
    else:
        fit.where = "when the lists are empty" if len(names) > 1 else f"when {names[0]} is empty"
    return fit


def _prod(xs) -> int:
    out = 1
    for x in xs:
        out *= x
    return out


def formula_fits(est: "Estimator", f: N.FlowDecl, spelled: bool = True) -> list:
    """(dimension, BudgetFit) for each key of the flow's budget written as a formula in input sizes."""
    scaled = formula_sizes(f.budget)
    if not scaled:
        return []
    g = est.in_sizes(f)
    out = []
    for dim, x, fmt in (("calls", g.est.calls, str), ("tokens", g.est.tokens, "{:,}".format),
                        ("cost", g.est.cost, fmt_cost)):
        if dim in scaled and x is not None:
            out.append((dim, budget_fit(f, g, x, scaled[dim], fmt, spelled)))
    return out


# ---------------------------------------------------------------- budgets present / prices missing
def _all_budgets(chk: Checker):
    """Every declared budget: (what, dict)."""
    def walk(stmts):
        for s in stmts or []:
            if isinstance(s, N.Within):
                yield (f"`within` block at line {s.pos.line}", s.budget)
                yield from walk(s.body)
                yield from walk(s.on_exceed)
            elif isinstance(s, N.If):
                yield from walk(s.then)
                yield from walk(s.orelse)
            elif isinstance(s, N.Match):
                yield from walk([a.body for a in s.arms])
            elif isinstance(s, (N.Loop, N.For, N.Block)):
                yield from walk(s.body)
    for d in chk.program.decls:
        if isinstance(d, N.AgentDecl) and d.budget:
            yield (f"agent `{d.name}`", d.budget)
        elif isinstance(d, N.FlowDecl):
            if d.budget:
                yield (f"flow `{d.name}`", d.budget)
            yield from walk(d.body)


def missing_prices(chk: Checker, prices: dict, models: Optional[dict] = None, override: Optional[str] = None) -> list:
    """Models that need a price because some budget limits cost, but have none configured."""
    if not any("cost" in b for _, b in _all_budgets(chk)):
        return []
    table = {**MODEL_ALIASES, **(models or {})}
    used = {resolve_model(d, table, override) for d in chk.program.decls if isinstance(d, N.AgentDecl)}
    return sorted(m for m in used if m not in (prices or {}))


# ---------------------------------------------------------------- diagnostics
def budget_diagnostics(chk: Checker, est: Estimator) -> list:
    """Warnings for budgets a flow can hit in the worst case, and for cost budgets with no price to enforce."""
    out = []
    for d in chk.program.decls:
        if not (isinstance(d, N.FlowDecl) and d.budget):
            continue
        lim, errors = parse_budget(d.budget)
        if errors:
            continue
        lines: list = []
        e = est.flow(d, cap=False, lines=lines)
        problems = []
        if lim.calls is not None and e.calls > lim.calls:
            problems.append(f"calls {e.calls:,} > {lim.calls:,}")
        if lim.tokens is not None and e.tokens > lim.tokens:
            problems.append(f"tokens {e.tokens:,} > {lim.tokens:,}")
        if lim.cost is not None and e.cost is not None and e.cost > lim.cost:
            problems.append(f"cost {fmt_cost(e.cost)} > {fmt_cost(lim.cost)}")
        if lim.time_ms is not None and e.ms > lim.time_ms:
            problems.append(f"time {fmt_time(e.ms)} > {fmt_time(lim.time_ms)}")
        for dim, fit in formula_fits(est, d):
            if fit.where:
                problems.append(f"{dim} {fit.got} > {fit.limit} {fit.where}")
        if problems:
            top = [f"{'  ' * dep}{lab}: {x.calls} call(s), {fmt_cost(x.cost)}"
                   for dep, lab, x in (ln for ln in lines if ln is not None and ln[0] == 0)][:6]
            out.append(Diagnostic(
                "warning", "B001",
                f"flow `{d.name}` can exceed its budget in the worst case: " + "; ".join(problems),
                d.pos, len(d.name),
                notes=["the run is stopped (or `on_exceed` runs) if a limit is reached", *top,
                       "assumes " + est.cfg.assumptions()],
                help="lower a `loop max`, use a cheaper `model`, add `on_exceed`, or raise the budget; "
                     "`gmd estimate` shows the full breakdown"))
    absent = missing_prices(chk, est.prices, {k: v for k, v in est.models.items()}, est.override)
    if absent:
        first = next((d for d in chk.program.decls if isinstance(d, (N.FlowDecl, N.AgentDecl)) and d.budget
                      and "cost" in d.budget), None)
        out.append(Diagnostic(
            "warning", "B002",
            f"a cost budget is declared but no price is configured for: {', '.join(absent)}",
            first.pos if first else N.NOPOS, len(first.name) if first else 1,
            help="the run will refuse to start. Add to ganymede.toml:  [prices.\"" + absent[0] + "\"]  input = <USD per "
                 "million input tokens>  output = <USD per million output tokens>"))
    return out


# ---------------------------------------------------------------- display
def _row(label: str, e: Est, width: int) -> str:
    return (f"{label:<{width}} {e.calls:>6} {e.tin:>10,} {e.tout:>9,} {fmt_cost(e.cost):>10} {fmt_time(e.ms):>8}")


def format_estimate(chk: Checker, est: Estimator, f: N.FlowDecl) -> str:
    lines: list = []
    total = est.flow(f, cap=False, lines=lines)
    shown = [ln for ln in lines if ln is not None]
    width = max([34] + [len(lab) + 2 * dep + 2 for dep, lab, _ in shown])
    out = [f"flow {f.name}: worst case under the assumptions below", "",
           f"  {'statement':<{width}} {'calls':>6} {'tokens in':>10} {'out':>9} {'cost':>10} {'time':>8}"]
    for dep, lab, e in shown:
        out.append("  " + _row("  " * dep + lab, e, width))
    out.append("  " + "─" * (width + 47))
    out.append("  " + _row("total", total, width))
    grows = est.growth(f)
    if grows is not None:
        g = grows.est
        out.append(f"\n  grows with input size ({grows.legend()}):")
        out.append(f"    calls   {grows.formula(g.calls)}")
        out.append(f"    tokens  {grows.formula(g.tokens, '{:,}'.format)}")
        out.append(f"    cost    {grows.formula(g.cost, fmt_cost)}")
        out.append(f"    growth  {grows.big_o()}")
    if f.budget:
        lim, errors = parse_budget(f.budget)
        declared = ", ".join(f"{k}: {v}" for k, v in f.budget.items())
        out.append(f"\n  declared: within {{ {declared} }}")
        fits = dict(formula_fits(est, f, spelled=grows is None))     # the legend above names the letters
        for dim, got, limit, fmt in (("calls", total.calls, lim.calls, str), ("tokens", total.tokens, lim.tokens, "{:,}".format),
                                     ("cost", total.cost, lim.cost, fmt_cost), ("time", total.ms, lim.time_ms, fmt_time)):
            fit = fits.get(dim)
            if fit is not None:
                if fit.where:
                    out.append(f"    ⚠ {dim}: worst case {fit.got} exceeds the limit {fit.limit} {fit.where}")
                else:
                    out.append(f"    ✓ {dim}: worst case {fit.got} is within the limit {fit.limit} "
                               + ("for every input" if fit.every_size else "for every input up to each loop's `max`"))
                continue
            if limit is None and dim not in formula_sizes(f.budget):
                continue
            if got is None:                         # also a formula `cost` with no price to compare
                out.append(f"    ? {dim}: unknown (no price configured for the model)")
            elif got > limit:
                out.append(f"    ⚠ {dim}: worst case {fmt(got) if dim != 'calls' else got} exceeds the limit "
                           f"{fmt(limit) if dim != 'calls' else limit}")
            else:
                out.append(f"    ✓ {dim}: worst case {fmt(got) if dim != 'calls' else got} is within the limit "
                           f"{fmt(limit) if dim != 'calls' else limit}")
    if est.missing_prices:
        out.append(f"\n  cost shows n/a: no price configured for {', '.join(sorted(est.missing_prices))}"
                   f"\n  (add [prices.\"<model>\"] with input/output USD per million tokens to ganymede.toml)")
    out.append("\n  assumes " + est.cfg.assumptions() + "\n  (change these under [run] and [estimate] in ganymede.toml)")
    return "\n".join(out)
