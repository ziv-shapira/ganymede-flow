"""`test`/`mock`/`real` (E013, E014, E068, E092-E095, W007)."""
from __future__ import annotations

from .. import nodes as N
from .core import MOCKABLE, Var


class TestsMixin:
    # ---------- tests ----------
    def check_test(self, t: N.TestDecl) -> None:
        """A test's body is checked like a flow that returns nothing and may call anything (its flows still need
        their own grants); its mocks like small flows that only compute. Whatever it may reach that would call a
        model, a tool, a person or the outside must be mocked (tools may run for real instead)."""
        self.in_test = t
        try:
            mocked: dict = {}
            for m in t.mocks:
                self.check_mock(m, mocked)
            real: dict = {}
            for name, pos in t.real:
                d = self.callables.get(name)
                if not isinstance(d, N.ToolDecl):
                    what = ("a flow, which runs in a test anyway" if isinstance(d, N.FlowDecl) else
                            "an agent; mock it instead" if isinstance(d, N.AgentDecl) else "not a declared tool")
                    self.err("E092", f"`real {name}`: `{name}` is {what}", pos, len(name),
                             help=None if d is not None else self.dym(name, [n for n, x in self.callables.items()
                                                                            if isinstance(x, N.ToolDecl)]))
                elif name in real or name in mocked:
                    self.err("E092", f"`{name}` is {'mocked' if name in mocked else 'marked real'} already in this "
                                     f"test", pos, len(name), help="keep one")
                else:
                    real[name] = d
            t.flow = N.FlowDecl(f'test "{t.name}"', [], [N.Variant("Unit")], t.body, pos=t.pos)
            self.check_flow(t.flow)
            for name, via in self.unmocked(t.body, mocked, real):
                d = self.callables.get(name)
                kind = "agent" if isinstance(d, N.AgentDecl) else "tool" if isinstance(d, N.ToolDecl) else None
                how = (f"mock it (`mock {name}(...) = ...`)" + (f", or run it with `real {name}`" if kind == "tool"
                                                                else ""))
                what = f"{kind} `{name}`" if kind else f"`{name}`"
                self.err("E093", f"test \"{t.name}\" may call {what}{f' (through `{via}`)' if via else ''}, "
                                 f"but does not mock it", t.pos, len(t.name) + 2,
                         help=f"tests call no model, tool, person or outside system on their own: {how}")
        finally:
            self.in_test = None

    def check_mock(self, m: N.Mock, mocked: dict) -> None:
        d = self.callables.get(m.name)
        if m.name in mocked:
            self.err("E092", f"`{m.name}` is mocked twice in this test", m.pos, len(m.name),
                     help="one mock answers every call; use `if` or `match` on its arguments to vary the answer")
            return
        if m.name in MOCKABLE:
            params = [N.Param(MOCKABLE[m.name], [N.Variant("Text")] if m.name in ("human.ask", "event.wait")
                              else [N.Variant("Unit")], m.pos)]
            ret = None                     # what fits depends on the call: checked when the test runs
        elif isinstance(d, (N.AgentDecl, N.ToolDecl)):
            params, ret = d.params, d.ret
        else:
            what = ("a flow: flows run in a test; mock the agents and tools it calls" if isinstance(d, N.FlowDecl)
                    else "built in and cannot be mocked" if m.name in self.builtins else "not declared")
            self.err("E092", f"`mock {m.name}`: `{m.name}` is {what}", m.pos, len(m.name),
                     help=self.dym(m.name, [*self.callables, *MOCKABLE]) if d is None and m.name not in self.builtins
                     else None)
            return
        mocked[m.name] = m
        if m.params and len(m.params) != len(params):
            self.err("E014", f"`{m.name}` takes {len(params)} argument(s), but its mock names {len(m.params)}",
                     m.pos, len(m.name), help="name every argument, or none: `mock f() = ...`")
        names = m.params if len(m.params) == len(params) else []
        env = {}
        for n, p in zip(names, params):
            unknown = m.name in ("human.approve", "human.review")     # the value shown: any type
            env[n] = Var(None if unknown else self.type_set(p.type), decl=None if unknown else p.type)
        m.flow = N.FlowDecl(f"mock {m.name}", [N.Param(n, p.type, p.pos) for n, p in zip(names, params)],
                            ret if ret is not None else [N.Variant("Unit")], m.body, pos=m.pos)
        saved = (self.flow, self.grants, self.ret, self.loops)
        self.flow, self.grants, self.loops, self.in_mock = m.flow, [], 0, m
        self.ret = self.type_set(ret) if ret is not None else None
        try:
            self.block(m.body, env)
            if self.ret != frozenset({"Unit"}) and not self.ends(m.body):      # as for a flow: Unit needs no `return`
                self.err("E068", f"the mock of `{m.name}` can reach its end without `return`", m.pos, len(m.name),
                         help="end every path with `return value` (or write `mock f(x) = value`)")
        finally:
            self.flow, self.grants, self.ret, self.loops = saved
            self.in_mock = None

    def unmocked(self, body, mocked: dict, real: dict) -> list:
        """(name, the flow it is called through or None) for each agent, tool, person or event wait a test's body
        may reach, through the flows it calls, that it neither mocks nor runs for real."""
        todo: list = []
        direct: set = set()
        self._calls_in(body, direct)
        todo = [(n, None) for n in sorted(direct)]
        seen, out = set(), []
        while todo:
            name, via = todo.pop(0)
            if name in seen:
                continue
            seen.add(name)
            if name in mocked:
                continue
            d = self.callables.get(name)
            if isinstance(d, N.FlowDecl):
                inner: set = set()
                self._calls_in(d.body, inner)
                todo += [(n, via or name) for n in sorted(inner)]
            elif isinstance(d, N.AgentDecl) or (isinstance(d, N.ToolDecl) and name not in real):
                out.append((name, via))
            elif d is None and name in MOCKABLE:
                out.append((name, via))
        for name, m in mocked.items():
            if name not in seen:
                self.warn("W007", f"the mock of `{name}` is never used: nothing this test runs calls `{name}`",
                          m.pos, len(name), help="remove it, or call what uses it")
        for name, pos in self.in_test.real if self.in_test else []:
            if name in real and name not in seen:
                self.warn("W007", f"`real {name}` is never used: nothing this test runs calls `{name}`", pos,
                          len(name), help="remove it")
        return out

    def ends(self, stmts) -> bool:
        """Does every path through these statements end in `return` or `fail`?"""
        return any(self._ends(s) for s in stmts)

    def _ends(self, s) -> bool:
        if isinstance(s, (N.Return, N.Fail)):
            return True
        if isinstance(s, N.Block):
            return self.ends(s.body)
        if isinstance(s, N.If):
            return bool(s.orelse) and self.ends(s.then) and self.ends(s.orelse)
        if isinstance(s, N.Match):                  # coverage itself is E013's job
            return bool(s.arms) and all(self._ends(a.body) for a in s.arms)
        if isinstance(s, N.Within):                 # a caught breach continues after the block
            return self.ends(s.body) and (s.on_exceed is None or self.ends(s.on_exceed))
        return False                                # `loop max N` may run out; `par` binds only
