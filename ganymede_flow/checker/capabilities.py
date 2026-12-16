"""Capability sets and budgets (E004/E005/E060/E064/E103)."""
from __future__ import annotations

from typing import Optional

from .. import nodes as N
from ..budget import FormulaError, formula_terms, is_formula, parse_budget
from .core import BUDGET_KEYS


class CapabilitiesMixin:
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

    def check_budget(self, budget, pos, flow: Optional[N.FlowDecl] = None):
        """`flow`: the flow whose own budget this is, the only place a value may grow with input size."""
        for k in budget or {}:
            if k not in BUDGET_KEYS:
                self.err("E060", f"unknown budget key `{k}`", pos, len(k),
                         help=f"valid keys: {', '.join(sorted(BUDGET_KEYS))}")
        formulas = {k for k, v in (budget or {}).items() if k in BUDGET_KEYS and is_formula(v)}
        for key in formulas:
            self.check_budget_formula(key, budget[key], pos, flow)
        for key, msg in parse_budget(budget)[1]:
            if key in BUDGET_KEYS and key not in formulas:
                self.err("E064", msg, pos, len(key),
                         help="examples: cost: $0.50   time: 5min   calls: 20   tokens: 60k")

    def check_budget_formula(self, key: str, text: str, pos, flow: Optional[N.FlowDecl]):
        """`calls: 2 + 3 * len(tickets)`: E064 for a malformed number in it, E103 for anything else wrong."""
        how = "write it like  calls: 2 + 3 * len(tickets)  or  cost: $0.01 + $0.02 * len(tickets)"
        try:
            terms = formula_terms(key, text)
        except FormulaError as e:
            self.err("E103", str(e), pos, len(key), help=how)
            return
        except ValueError as e:
            self.err("E064", str(e), pos, len(key), help=how)
            return
        sizes = sorted({n for mono in terms for n in mono})
        if not sizes:
            return                                       # `1 + 2`: a number, written oddly
        if flow is None:
            self.err("E103", f"`{key}` grows with input size (`len({sizes[0]})`), which only a flow's own budget "
                             f"may do, not an agent's or a `within` block's", pos, len(key),
                     help="give the budget that grows to the flow, or write a number here")
            return
        if key == "time":
            self.err("E103", "`time` cannot grow with input size: the estimate counts parallel items in rounds, "
                             "so a formula could not be checked", pos, len(key),
                     help="write `time` as a duration, like 5min")
        params = {p.name: p for p in flow.params}
        for name in sizes:
            p = params.get(name)
            if p is None:
                self.err("E103", f"`len({name})` in flow `{flow.name}`'s budget: `{name}` is not one of its "
                                 f"parameters", pos, len(key),
                         help=f"a budget may use the length of the flow's own list parameters ("
                              f"{', '.join(n for n in params) or 'it has none'})")
            elif not all(N.is_list(t) for t in self.type_set(p.type)):
                self.err("E103", f"`len({name})` in flow `{flow.name}`'s budget: `{name}` is not a list",
                         pos, len(key), help="a budget may use the length of a list parameter, like `[Ticket]`; "
                                             "an optional list (`[Ticket]?`) has no length when it is `none`")
            elif N.list_max(p.type) is None:
                # without a `max`, whoever calls the flow could raise its budget as far as they like
                self.err("E103", f"`len({name})` in flow `{flow.name}`'s budget: `{name}` has no `max`, so a "
                                 f"longer list would raise the budget without limit", pos, len(key),
                         help=f"say how long it may be on the parameter, like `{name}: "
                              f"{p.type[0].name} max 50`; the budget never counts more items than that")
