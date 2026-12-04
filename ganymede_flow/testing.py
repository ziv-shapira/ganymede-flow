"""`gmd test`: run a program's `test` declarations.

A test runs its body like a flow, with no model, no network and no journal: every agent, tool, person and event
wait it can reach is answered by the test's own `mock`s (the checker makes sure of that, E093), except tools it
marks `real`, which run in the sandbox as usual. `expect` checks what happened; `calls(name)` counts calls.
Budgets apply, each mocked agent call counting as one call that costs nothing.
"""
from __future__ import annotations

import threading
import time
from collections import Counter
from dataclasses import dataclass
from typing import Any, Callable, Optional

from . import nodes as N
from .budget import BudgetMeter
from .effects import NO_EVENT, LiveEffects, declined_message
from .host import HostSettings, make_bridge
from .errors import BudgetExceeded, ExpectFailed, FlowFail, GanymedeError, MockError
from .interp import Interpreter
from .trace import Tracer
from .typeops import ValidationError
from .values import Variant, to_jsonable


@dataclass
class TestResult:
    __test__ = False                  # not a pytest test class
    name: str
    file: str                         # the file that declares the test, as the caller names it
    line: int
    passed: bool
    message: str = ""                 # why it failed
    ms: int = 0

    @property
    def status(self) -> str:
        return "passed" if self.passed else "failed"


class TestEffects(LiveEffects):
    """What a test's calls do: its mocks answer, `real` tools run, and every call is counted."""
    __test__ = False

    def __init__(self, chk, test: N.TestDecl, tracer: Tracer, *, prices: Optional[dict] = None, **kw):
        super().__init__(chk, None, tracer, interactive=False, meter=BudgetMeter(prices), **kw)
        self.test = test
        self.mocks = {m.name: m for m in test.mocks}
        self.real = {name for name, _ in test.real}
        self.counts: Counter = Counter()
        self._count_lock = threading.Lock()

    # ---------------------------------------------------------------- counting (`calls(name)`)
    def count(self, name: str) -> int:
        with self._count_lock:
            return self.counts[name]

    def hit(self, name: str) -> None:
        with self._count_lock:
            self.counts[name] += 1

    # ---------------------------------------------------------------- mocks
    def _mock(self, name: str, args: list) -> Any:
        m = self.mocks.get(name)
        if m is None:                      # the checker (E093) rules this out
            raise MockError(f"`{name}` was called, but this test does not mock it")
        return self.interp.run_flow(m.flow, dict(zip(m.params, args)) if m.params else {})

    def _fit(self, tx: list, value: Any, what: str) -> Any:
        """A mock's answer as the call's declared type has it, limits included (the checker saw only its shape)."""
        if self.types.is_unit(tx):
            return None
        try:
            return self.types.validate(tx, to_jsonable(value), path=what)
        except ValidationError as e:
            raise MockError(f"the mock of `{what}` gave a value that does not fit: {e}") from None

    def call_agent(self, agent, args: dict) -> Any:
        self.hit(agent.name)
        with self.budget_scope(f"agent `{agent.name}`", agent.budget):
            self.meter.replay(1, 0, 0, 0)          # one call, no tokens, no cost
            self.meter.check_after()
            value = self._mock(agent.name, [args[p.name] for p in agent.params])
            self.tracer.note(f"mock {agent.name} → {str(to_jsonable(value))[:60]}")
            return self._fit(agent.ret, value, agent.name)

    def call_tool(self, tool, args: dict, held=None, holder: str = "flow") -> Any:
        self.hit(tool.name)
        if tool.name in self.real:
            if holder == f"flow `{self.test.flow.name}`":     # called by the test itself: what the tool needs
                held = self.chk.resolve(tool.needs)
            return super().call_tool(tool, args, held, holder)
        value = self._mock(tool.name, [args[p.name] for p in tool.params])
        self.tracer.note(f"mock {tool.name} → {str(to_jsonable(value))[:60]}")
        return self._fit(tool.ret, value, tool.name)

    # ---------------------------------------------------------------- people, events, time
    def human_approve(self, value: Any) -> None:
        self.hit("human.approve")
        got = self._mock("human.approve", [value])
        if isinstance(got, Variant) and got.name == "approved" and got.payload is None:
            return
        if isinstance(got, Variant) and got.name == "rejected" and isinstance(got.payload, str):
            raise FlowFail(declined_message(got.payload or None), kind="declined")
        raise MockError(f"the mock of `human.approve` must give `approved` or `rejected(\"why\")`, not "
                        f"{to_jsonable(got)!r}")

    def human_review(self, value: Any, edit=None) -> tuple:
        self.hit("human.review")
        got = self._mock("human.review", [value])
        if isinstance(got, Variant) and got.name == "approved" and got.payload is None:
            return "approved", None
        if isinstance(got, Variant) and got.name == "rejected" and isinstance(got.payload, str):
            return "rejected", got.payload
        if isinstance(got, Variant) and got.name == "edited":
            if edit is None:
                raise MockError("the mock of `human.review` gave `edited(...)`, but the value under review cannot "
                                "be edited: its type is not known before run time")
            try:
                return "edited", edit.check(to_jsonable(got.payload))
            except ValidationError as e:
                raise MockError(f"the mock of `human.review` gave an edit that does not fit: {e}") from None
        raise MockError(f"the mock of `human.review` must give `approved`, `edited(value)` or `rejected(\"why\")`, "
                        f"not {to_jsonable(got)!r}")

    def human_ask(self, question: str, answer) -> Any:
        self.hit("human.ask")
        got = self._mock("human.ask", [question])
        try:
            return answer.check(to_jsonable(got))
        except ValidationError as e:
            raise MockError(f"the mock of `human.ask` gave an answer that does not fit: {e}") from None

    def event_wait(self, name: str, seconds: float, payload) -> Any:
        self.hit("event.wait")
        got = self._mock("event.wait", [name])
        if isinstance(got, Variant) and got.name == "timed_out" and got.payload is None:
            return NO_EVENT
        if isinstance(got, Variant) and got.name == "received":
            try:
                return payload.check(to_jsonable(got.payload))
            except ValidationError as e:
                raise MockError(f"the mock of `event.wait` gave a value that does not fit event `{name}`: {e}") \
                    from None
        raise MockError(f"the mock of `event.wait` must give `received(value)` or `timed_out`, not "
                        f"{to_jsonable(got)!r}")

    def time_sleep(self, seconds: float) -> None:
        self.hit("time.sleep")                     # a test never waits


class TestInterpreter(Interpreter):
    """Counts the flows a test calls, for `calls(flow)`."""
    __test__ = False

    def run_flow(self, flow, args: dict) -> Any:
        if self.chk.callables.get(flow.name) is flow:
            self.fx.hit(flow.name)
        return super().run_flow(flow, args)


def run_test(chk, test: N.TestDecl, *, file: str = "", tracer: Optional[Tracer] = None,
             prices: Optional[dict] = None, host: Optional[HostSettings] = None, base_dirs=(),
             capabilities: Optional[dict] = None, max_parallel: Optional[int] = None) -> TestResult:
    """Run one test of a checked program. Never raises for what the test or the flows do: that is its result.
    `host` says how `real` tools run (None: in this process); `base_dirs` is where their code is found."""
    tracer = tracer or Tracer(enabled=False)
    fx = TestEffects(chk, test, tracer, prices=prices, host=make_bridge(host, base_dirs), base_dirs=base_dirs,
                     capabilities=capabilities)
    interp = TestInterpreter(chk, fx, tracer, **({"max_parallel": max_parallel} if max_parallel else {}))
    fx.interp = interp
    t0 = time.monotonic()

    def done(passed: bool, message: str = "") -> TestResult:
        return TestResult(test.name, file, test.pos.line, passed, message, int((time.monotonic() - t0) * 1000))

    try:
        interp.run_flow(test.flow, {})
    except ExpectFailed as e:
        return done(False, str(e))
    except FlowFail as e:
        return done(False, f"a flow failed and nothing caught it: {e.message}")
    except BudgetExceeded as e:
        return done(False, f"budget exceeded: {e.message}")
    except GanymedeError as e:
        return done(False, str(e))
    except Exception as e:  # noqa: BLE001  (a test run reports, it does not crash the runner)
        return done(False, f"{type(e).__name__}: {e}")
    finally:
        fx.close()
    return done(True)


def tests_of(unit, name: Optional[str] = None) -> list:
    """The tests a compiled file declares itself (not those of files it imports), in order; with `name`, only
    those whose name contains it."""
    return [d for d in unit.program.decls if isinstance(d, N.TestDecl) and unit.owns(d)
            and (name is None or name.lower() in d.name.lower())]


def run_unit(unit, *, name: Optional[str] = None, file: str = "", on_result: Optional[Callable] = None,
             **options) -> list:
    """Run every test a checked file declares (see `tests_of`); `on_result(result)` is called after each."""
    out = []
    for t in tests_of(unit, name):
        r = run_test(unit.chk, t, file=file, **options)
        out.append(r)
        if on_result is not None:
            on_result(r)
    return out
