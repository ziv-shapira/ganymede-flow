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
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Optional

from . import nodes as N
from .agentsettings import settings_of
from .budget import Limits, Price, fmt_cost, fmt_time, parse_budget, worst_cost_micro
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


@dataclass(frozen=True)
class Est:
    calls: int = 0
    tin: int = 0
    tout: int = 0
    cost: Optional[int] = 0           # micro-USD; None = unknown (a model has no configured price)
    ms: int = 0

    @property
    def tokens(self) -> int:
        return self.tin + self.tout

    def __add__(self, o: "Est") -> "Est":
        return Est(self.calls + o.calls, self.tin + o.tin, self.tout + o.tout, _sum(self.cost, o.cost), self.ms + o.ms)

    def alt(self, o: "Est") -> "Est":
        return Est(max(self.calls, o.calls), max(self.tin, o.tin), max(self.tout, o.tout),
                   None if self.cost is None or o.cost is None else max(self.cost, o.cost), max(self.ms, o.ms))

    def times(self, n: int) -> "Est":
        return Est(self.calls * n, self.tin * n, self.tout * n, None if self.cost is None else self.cost * n,
                   self.ms * n)

    def par(self, o: "Est") -> "Est":
        return Est(self.calls + o.calls, self.tin + o.tin, self.tout + o.tout, _sum(self.cost, o.cost),
                   max(self.ms, o.ms))

    def capped(self, lim: Limits) -> "Est":
        """A budget is a hard cap, so nothing inside it can cost more than the budget allows."""
        e = self
        if lim.calls is not None:
            e = replace(e, calls=min(e.calls, lim.calls))
        if lim.tokens is not None and e.tokens > lim.tokens:
            tin = lim.tokens * e.tin // e.tokens
            e = replace(e, tin=tin, tout=lim.tokens - tin)
        if lim.cost is not None:
            e = replace(e, cost=lim.cost if e.cost is None else min(e.cost, lim.cost))
        if lim.time_ms is not None:
            e = replace(e, ms=min(e.ms, lim.time_ms))
        return e


def _sum(a, b):
    return None if a is None or b is None else a + b


ZERO = Est()


class Estimator:
    def __init__(self, chk: Checker, cfg: Optional[EstimateConfig] = None, prices: Optional[dict] = None,
                 models: Optional[dict] = None, model_override: Optional[str] = None):
        self.chk, self.cfg = chk, cfg or EstimateConfig()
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
                callees = callees.alt(self.flow(d, cap=True, _stack=_stack + (a.name,)))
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
    def flow(self, f: N.FlowDecl, cap: bool = True, lines: Optional[list] = None, _stack: tuple = ()) -> Est:
        if f.name in _stack:                      # the checker rejects recursion (E066); never loop here
            return ZERO
        est = self.block(f.body, lines, 0, _stack + (f.name,))
        if cap and f.budget:
            est = est.capped(parse_budget(f.budget)[0])
        return est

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
            return self.expr(s.items, stack) + sub(s.body).times(s.max)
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
            return self.expr(e.items, stack) + self.waves(body.times(e.max), e.max, body.ms)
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
            return total + self.flow(decl, cap=True, _stack=stack)
        return total                                  # human.approve and unknown names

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
    if f.budget:
        lim, errors = parse_budget(f.budget)
        declared = ", ".join(f"{k}: {v}" for k, v in f.budget.items())
        out.append(f"\n  declared: within {{ {declared} }}")
        for dim, got, limit, fmt in (("calls", total.calls, lim.calls, str), ("tokens", total.tokens, lim.tokens, "{:,}".format),
                                     ("cost", total.cost, lim.cost, fmt_cost), ("time", total.ms, lim.time_ms, fmt_time)):
            if limit is None:
                continue
            if got is None:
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
