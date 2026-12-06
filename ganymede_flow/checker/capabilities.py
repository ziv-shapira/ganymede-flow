"""Capability sets and budgets (E004/E005/E060/E064)."""
from __future__ import annotations

from typing import Optional

from .. import nodes as N
from ..budget import parse_budget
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

    def check_budget(self, budget, pos):
        for k in budget or {}:
            if k not in BUDGET_KEYS:
                self.err("E060", f"unknown budget key `{k}`", pos, len(k),
                         help=f"valid keys: {', '.join(sorted(BUDGET_KEYS))}")
        for key, msg in parse_budget(budget)[1]:
            if key in BUDGET_KEYS:
                self.err("E064", msg, pos, len(key),
                         help="examples: cost: $0.50   time: 5min   calls: 20   tokens: 60k")
