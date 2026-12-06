"""What a node may call, memory-agent races (E084), and recursive flows and agents (E066)."""
from __future__ import annotations

from typing import Optional

from .. import nodes as N


class RecursionMixin:
    # ---------- recursion ----------
    def _calls_in(self, node, out: set) -> None:
        """Names of everything called anywhere inside a statement or expression; a state read or written counts as
        `thread.NAME`."""
        if isinstance(node, (N.StateRead, N.StateWrite)):
            out.add(f"thread.{node.state}")
        if isinstance(node, list):
            for x in node:
                self._calls_in(x, out)
        elif isinstance(node, N.Call):
            out.add(node.name)
            self._calls_in(node.args, out)
        elif isinstance(node, (N.Eq, N.BoolOp, N.Compare, N.Arith)):
            self._calls_in([node.left, node.right], out)
        elif isinstance(node, (N.Not, N.Neg)):
            self._calls_in(node.operand, out)
        elif isinstance(node, N.Try):
            self._calls_in(node.call, out)
        elif isinstance(node, (N.Let, N.Assign)):
            self._calls_in(node.value, out)
        elif isinstance(node, N.Return):
            self._calls_in(node.value, out)
        elif isinstance(node, N.Fail):
            self._calls_in(node.message, out)
        elif isinstance(node, N.ExprStmt):
            self._calls_in(node.expr, out)
        elif isinstance(node, N.Expect):
            self._calls_in(node.cond, out)
        elif isinstance(node, N.If):
            self._calls_in([node.cond, node.then, node.orelse], out)
        elif isinstance(node, N.Match):
            self._calls_in([node.subject] + [a.body for a in node.arms], out)
        elif isinstance(node, (N.Loop, N.Block)):
            self._calls_in(node.body, out)
        elif isinstance(node, (N.For, N.ParFor)):
            self._calls_in([node.items, node.body], out)
        elif isinstance(node, (N.ListLit, N.MapLit)):
            self._calls_in(node.items, out)
        elif isinstance(node, N.Index):
            self._calls_in([node.target, node.index], out)
        elif isinstance(node, N.Field):
            self._calls_in(node.target, out)
        elif isinstance(node, N.RecordLit):
            self._calls_in([node.base] + [f.value for f in node.fields], out)
        elif isinstance(node, N.Par):
            self._calls_in(node.lets, out)
        elif isinstance(node, N.Within):
            self._calls_in([node.body, node.on_exceed or []], out)

    def memory_agent_in(self, node, per_thread: bool = False) -> Optional[str]:
        """A memory agent (with `per_thread`, a `memory N per thread` one) that `node` may call, directly or through
        the flows and agents it calls, or None."""
        todo, seen = set(), set()
        self._calls_in(node, todo)
        while todo:
            name = todo.pop()
            if name in seen:
                continue
            seen.add(name)
            d = self.callables.get(name)
            if isinstance(d, N.AgentDecl) and d.memory and (d.per_thread or not per_thread):
                return name
            if isinstance(d, N.FlowDecl):
                self._calls_in(d.body, todo)
            elif isinstance(d, N.AgentDecl):
                todo.update(d.tools)                  # agents and flows it may call as tools
        return None

    def check_parallel_memory(self, node, what: str, pos) -> None:
        """E084: parallel calls would race to add to one conversation, so what each saw would depend on timing."""
        name = self.memory_agent_in(node)
        if name is not None:
            self.err("E084", f"agent `{name}` has `memory`, so it cannot be called inside {what}", pos, 3,
                     help="call it before or after, or drop `memory` from it")

    def check_recursion(self) -> None:
        """E066: a flow or agent that can reach itself, through flows it calls and the agents and flows agents may
        call as tools. Only flows and agents that are part of such a cycle are reported."""
        nodes = {n: d for n, d in self.callables.items() if isinstance(d, (N.FlowDecl, N.AgentDecl))}
        graph = {}
        for n, d in nodes.items():
            called: set = set()
            if isinstance(d, N.FlowDecl):
                self._calls_in(d.body, called)
            else:
                called.update(d.tools)
            graph[n] = sorted(c for c in called if c in nodes)
        for start, d in nodes.items():
            seen, stack = set(), list(graph[start])
            while stack:
                n = stack.pop()
                if n == start:
                    what = "flow" if isinstance(d, N.FlowDecl) else "agent"
                    self.err("E066", f"{what} `{start}` calls itself, directly or through other flows and agents, "
                                     f"so nothing bounds how long it runs",
                             d.pos, len(start),
                             help="use `loop max N` for repetition instead of recursion" if what == "flow" else
                                  "an agent cannot reach itself through its `tools`; remove one of the calls")
                    break
                if n not in seen:
                    seen.add(n)
                    stack.extend(graph[n])
