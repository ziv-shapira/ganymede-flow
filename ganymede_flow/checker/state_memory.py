"""`state NAME: T per thread = ...` (E099)."""
from __future__ import annotations

from typing import Optional

from .. import nodes as N
from .format import fmt_t


class StateMemoryMixin:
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
