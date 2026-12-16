"""Budgets: parsing `within { ... }`, model prices, and the meter that enforces them.

Units
  cost    "$0.50"            -> stored as integer micro-dollars (1 USD/Mtok == 1 micro-USD per token,
                                so a price in USD per million tokens multiplies tokens straight into micro-USD)
  time    "30s" "5min" "2h"  -> milliseconds of *active* execution (model and tool time; never time spent
                                waiting for a human)
  calls   "20"               -> model calls
  tokens  "50000" "60k"      -> input + output tokens

Enforcement rule: no new model call is started if it *could* push an active scope past a limit, using the
worst case for that call (estimated input + the full output allowance). After each call the real usage is
recorded and checked again, so a bad input estimate is caught at the next boundary.
"""
from __future__ import annotations

import math
import re
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal
from typing import Optional

from .errors import BudgetConfigError, BudgetExceeded

KEYS = ("cost", "time", "calls", "tokens")
_UNITS_MS = {"ms": 1, "s": 1000, "min": 60_000, "h": 3_600_000}
_COST = re.compile(r"^\$(\d+(?:\.\d+)?)$")
_TIME = re.compile(r"^(\d+(?:\.\d+)?)(ms|s|min|h)$")
_COUNT = re.compile(r"^\d+$")
_TOKENS = re.compile(r"^(\d+(?:\.\d+)?)([km]?)$")
_WAIT = re.compile(r"^(\d+(?:\.\d+)?)(s|min|h|d)$")
_WAIT_UNITS_S = {"s": 1, "min": 60, "h": 3600, "d": 86400}


def wait_seconds(text: str) -> float:
    """A wait's length (`time.sleep(24h)`, `event.wait(name, 2d)`) in seconds; ValueError if it is not one."""
    m = _WAIT.match(str(text).strip())
    if not m:
        raise ValueError(f"a wait needs a number and a unit (s, min, h or d), like 30s, 48h or 7d, not `{text}`")
    seconds = float(m.group(1)) * _WAIT_UNITS_S[m.group(2)]
    if seconds <= 0:
        raise ValueError(f"a wait must be longer than zero, not `{text}`")
    return seconds


@dataclass(frozen=True)
class Limits:
    calls: Optional[int] = None
    tokens: Optional[int] = None
    cost: Optional[int] = None          # micro-USD
    time_ms: Optional[int] = None

    @property
    def empty(self) -> bool:
        return self.calls is None and self.tokens is None and self.cost is None and self.time_ms is None


@dataclass(frozen=True)
class Price:
    """USD per million tokens. `cache_read` and `cache_write` price input read from or written to a provider's
    prompt cache; ganymede-flow asks a provider to cache only for models that have both (or no price at all)."""
    input: Decimal
    output: Decimal
    cache_read: Optional[Decimal] = None
    cache_write: Optional[Decimal] = None

    @property
    def caches(self) -> bool:
        return self.cache_read is not None and self.cache_write is not None

    @property
    def worst_input(self) -> Decimal:
        """The most one input token can cost: writing it to the cache may cost more than plain input."""
        return max(self.input, self.cache_write) if self.cache_write is not None else self.input


def cost_micro(price: Price, tokens_in: int, tokens_out: int, cache_read: int = 0, cache_write: int = 0) -> int:
    """`tokens_in` is all input, cached or not; `cache_read` and `cache_write` are the parts of it that were read
    from or written to the cache. Without a cache price, those tokens cost what plain input does (never less)."""
    plain = max(0, tokens_in - cache_read - cache_write)
    total = (Decimal(plain) * price.input + Decimal(tokens_out) * price.output
             + Decimal(cache_read) * (price.cache_read if price.cache_read is not None else price.input)
             + Decimal(cache_write) * (price.cache_write if price.cache_write is not None else price.input))
    return int(math.ceil(total))


def worst_cost_micro(price: Price, tokens_in: int, tokens_out: int) -> int:
    """An upper bound for a call not made yet: every input token at its most expensive (see Price.worst_input)."""
    return int(math.ceil(Decimal(tokens_in) * price.worst_input + Decimal(tokens_out) * price.output))


# ---------------------------------------------------------------- formatting
def fmt_cost(micro: Optional[int]) -> str:
    return "n/a" if micro is None else f"${micro / 1_000_000:.4f}"


def fmt_time(ms: int) -> str:
    s = ms / 1000
    if s < 1:
        return f"{int(ms)}ms"
    if s < 60:
        return f"{s:.0f}s" if s >= 10 or s == int(s) else f"{s:.1f}s"
    m, sec = divmod(int(round(s)), 60)
    if m < 60:
        return f"{m}m{sec:02d}s" if sec else f"{m}m"
    h, m = divmod(m, 60)
    return f"{h}h{m:02d}m" if m else f"{h}h"


def fmt_value(dim: str, v: int) -> str:
    return fmt_cost(v) if dim == "cost" else fmt_time(v) if dim == "time" else f"{v:,}"


# ---------------------------------------------------------------- parsing
def _parse_one(key: str, text: str):
    text = str(text).strip()
    if key == "cost":
        m = _COST.match(text)
        if not m:
            raise ValueError(f"`cost` must be a dollar amount like $0.50, got `{text}`")
        return int(Decimal(m.group(1)) * 1_000_000)
    if key == "time":
        m = _TIME.match(text)
        if not m:
            raise ValueError(f"`time` needs a unit (ms, s, min, h), like 30s or 5min, got `{text}`")
        return int(round(float(m.group(1)) * _UNITS_MS[m.group(2)]))
    if key == "calls":
        if not _COUNT.match(text):
            raise ValueError(f"`calls` must be a whole number, got `{text}`")
        return int(text)
    if key == "tokens":
        m = _TOKENS.match(text)
        if not m:
            raise ValueError(f"`tokens` must be a number, optionally with k or m (60k), got `{text}`")
        return int(float(m.group(1)) * {"": 1, "k": 1_000, "m": 1_000_000}[m.group(2)])
    raise ValueError(f"unknown budget key `{key}`")


class FormulaError(ValueError):
    """A budget formula of the wrong shape (E103), as opposed to a malformed number in it (E064)."""


_CALL = re.compile(r"^([A-Za-z_][A-Za-z0-9_.]*)\(([A-Za-z_][A-Za-z0-9_]*)\)$")
LEN_NAMES = ("len", "list.len")


def is_formula(text) -> bool:
    """A value written with `+`, `*` or `len(...)` (`2 + 3 * len(tickets)`) rather than one number."""
    return any(c in str(text) for c in "+*(")


def formula_terms(key: str, text: str) -> dict:
    """`2 + 3 * len(tickets)` -> {(): 2, ("tickets",): 3}: each term is at most one number times any number of
    `len(PARAM)`, the number in the key's unit (1 if left out, which `cost` and `time` do not allow). A term
    is keyed by its parameters, sorted, as `estimate.Poly` keys a monomial."""
    out: dict = {}
    for term in str(text).split("+"):
        number, sizes = None, []
        for factor in (f.strip() for f in term.split("*")):
            m = _CALL.match(factor)
            if m:
                if m.group(1) not in LEN_NAMES:
                    raise FormulaError(f"a budget can only use `len(PARAM)` of a list parameter, not `{m.group(1)}(…)`")
                sizes.append(m.group(2))
            elif number is not None:
                raise FormulaError(f"`{term.strip()}` multiplies two numbers: write each term as one number times "
                                   f"`len(PARAM)`, like `3 * len(tickets)`")
            else:
                number = factor
        mono = tuple(sorted(sizes))
        out[mono] = out.get(mono, 0) + _parse_one(key, "1" if number is None else number)
    return out


def formula_at(terms: dict, sizes: dict) -> int:
    total = 0
    for mono, c in terms.items():
        for name in mono:
            c *= sizes[name]
        total += c
    return total


def formula_sizes(budget: Optional[dict]) -> dict:
    """The keys of a budget written as a formula that uses `len`: key -> {monomial: coefficient}. Malformed
    ones are left out (the checker reports them)."""
    out = {}
    for key, text in (budget or {}).items():
        if is_formula(text):
            try:
                terms = formula_terms(key, text)
            except ValueError:
                continue
            if any(terms):
                out[key] = terms
    return out


def parse_budget(budget: Optional[dict], sizes: Optional[dict] = None):
    """-> (Limits, [(key, message), ...]); never raises, so the checker can report every problem.

    A value that grows with input size (`2 + 3 * len(tickets)`) has a number only once the lengths of the
    flow's list arguments are known: pass them as `sizes` (parameter -> length). Without them such a key is
    left out of the Limits, which is an upper bound for an estimate (no cap) but never enough to run with
    (see strict_limits)."""
    values, errors = {}, []
    for key, text in (budget or {}).items():
        try:
            if not is_formula(text):
                values[key] = _parse_one(key, text)
                continue
            terms = formula_terms(key, text)
            if not any(terms):
                values[key] = terms.get((), 0)
            elif sizes is not None:
                missing = sorted({n for mono in terms for n in mono if n not in sizes})
                if missing:
                    raise ValueError(f"`{key}` uses len({missing[0]}), but `{missing[0]}` is not a list argument "
                                     f"of the flow")
                values[key] = formula_at(terms, sizes)
        except ValueError as e:
            errors.append((key, str(e)))
    return Limits(values.get("calls"), values.get("tokens"), values.get("cost"), values.get("time")), errors


def strict_limits(budget: Optional[dict], sizes: Optional[dict] = None) -> Limits:
    limits, errors = parse_budget(budget, sizes)
    if errors:
        raise BudgetConfigError(errors[0][1])
    if sizes is None and formula_sizes(budget):
        key = next(iter(formula_sizes(budget)))
        raise BudgetConfigError(f"`{key}` grows with input size, which only a flow's own budget may do")
    return limits


# ---------------------------------------------------------------- the meter
class Scope:
    def __init__(self, label: str, limits: Limits, depth: int):
        self.label, self.limits, self.depth = label, limits, depth
        self.calls = self.tokens = self.cost = self.time_ms = 0


class BudgetMeter:
    """Tracks spend, and enforces every active `within` scope.

    The scope stack is per thread; a `par` branch adopts a snapshot of its parent's stack, so branches
    spend from the same shared scopes.
    """

    def __init__(self, prices: Optional[dict] = None, max_tokens: int = 4096):
        self.prices = prices or {}
        self.max_tokens = max_tokens
        self._lock = threading.RLock()
        self._tl = threading.local()
        self.calls = self.tokens = self.cost = self.time_ms = 0

    @property
    def cost_tracked(self) -> bool:
        return bool(self.prices)

    # ---- scopes
    def _stack(self) -> list:
        st = getattr(self._tl, "stack", None)
        if st is None:
            st = self._tl.stack = []
        return st

    def snapshot(self) -> list:
        return list(self._stack())

    def adopt(self, snap: list) -> None:
        self._tl.stack = list(snap)

    @contextmanager
    def scope(self, label: str, limits: Limits):
        st = self._stack()
        sc = Scope(label, limits, len(st))
        st.append(sc)
        try:
            yield sc
        finally:
            if sc in st:
                st.remove(sc)

    # ---- accounting
    def _add(self, calls: int, tokens: int, cost: int, ms: int) -> None:
        with self._lock:
            for target in [self, *self._stack()]:
                target.calls += calls
                target.tokens += tokens
                target.cost += cost
                target.time_ms += ms

    def caching_allowed(self, model: str) -> bool:
        """Cache only where its cost is known exactly: a model priced with cache prices, or not priced at all
        (then cost is not tracked). A model with only input and output prices is never cached, so a cache write,
        dearer than plain input, can never cost more than was accounted for."""
        price = self.prices.get(model)
        return price is None or price.caches

    def record(self, model: str, tokens_in: int, tokens_out: int, ms: int = 0,
               cache_read: int = 0, cache_write: int = 0) -> Optional[int]:
        """Record one model call. Returns its cost in micro-USD, or None if this model has no configured price."""
        price = self.prices.get(model)
        cost = cost_micro(price, tokens_in, tokens_out, cache_read, cache_write) if price else 0
        self._add(1, tokens_in + tokens_out, cost, ms)
        return cost if price else None

    def add_time(self, ms: int) -> None:
        self._add(0, 0, 0, ms)

    def replay(self, calls: int, tokens: int, cost: int, ms: int) -> None:
        """Count spend recorded by an earlier session (no checks: it already happened)."""
        self._add(calls, tokens, cost, ms)

    # ---- enforcement
    def _breach(self, sc: Scope, dim: str, used: int, limit: int, extra: Optional[int] = None) -> BudgetExceeded:
        if extra is None:
            msg = f"{sc.label} exceeded its {dim} budget: {fmt_value(dim, used)} used of {fmt_value(dim, limit)}"
        else:
            msg = (f"{sc.label}: the next model call could exceed the {dim} budget "
                   f"({fmt_value(dim, used)} used + up to {fmt_value(dim, extra)} more > {fmt_value(dim, limit)})")
        return BudgetExceeded(sc.label, sc.depth, dim, msg)

    def preflight(self, model: str, input_tokens_est: int, max_out: int) -> None:
        """Refuse to start a model call that could push any active scope past a limit."""
        price = self.prices.get(model)
        for sc in list(self._stack()):                   # outermost first: an outer breach wins
            lim = sc.limits
            if lim.calls is not None and sc.calls + 1 > lim.calls:
                raise self._breach(sc, "calls", sc.calls, lim.calls, extra=1)
            if lim.tokens is not None and sc.tokens + input_tokens_est + max_out > lim.tokens:
                raise self._breach(sc, "tokens", sc.tokens, lim.tokens, extra=input_tokens_est + max_out)
            if lim.cost is not None:
                if price is None:
                    raise BudgetConfigError(f"{sc.label} has a cost budget but no price is configured for model "
                                            f"`{model}` (add [prices.\"{model}\"] to ganymede.toml)")
                worst = worst_cost_micro(price, input_tokens_est, max_out)
                if sc.cost + worst > lim.cost:
                    raise self._breach(sc, "cost", sc.cost, lim.cost, extra=worst)
            if lim.time_ms is not None and sc.time_ms >= lim.time_ms:
                raise self._breach(sc, "time", sc.time_ms, lim.time_ms)

    def check_after(self) -> None:
        """After real usage is recorded: is any active scope now over a limit?"""
        for sc in list(self._stack()):
            lim = sc.limits
            for dim, used, limit in (("calls", sc.calls, lim.calls), ("tokens", sc.tokens, lim.tokens),
                                     ("cost", sc.cost, lim.cost), ("time", sc.time_ms, lim.time_ms)):
                if limit is not None and used > limit:
                    raise self._breach(sc, dim, used, limit)


def estimate_input_tokens(system: str, messages: list) -> int:
    """A deliberately pessimistic token count (characters / 3) used only for the pre-call worst case. Images and
    documents count as media.tokens_of says, not by the length of their base64."""
    import json

    from .media import is_media_block, tokens_of
    extra, plain = 0, []
    for m in messages:
        content = m.get("content") if isinstance(m, dict) else None
        if isinstance(content, list) and any(map(is_media_block, content)):
            extra += sum(tokens_of(b) for b in content if is_media_block(b))
            m = {**m, "content": [b for b in content if not is_media_block(b)]}
        plain.append(m)
    return extra + int(math.ceil((len(system) + len(json.dumps(plain, ensure_ascii=False))) / 3))
