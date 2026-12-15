"""`gmd test`: run a program's `test` declarations.

A test runs its body like a flow, with no model, no network and no journal: every agent, tool, person and event
wait it can reach is answered by the test's own `mock`s (the checker makes sure of that, E093), except tools it
marks `real`, which run in the sandbox as usual. `expect` checks what happened; `calls(name)` counts calls.
Thread state (`state ... per thread`) starts at its defaults and is kept for the test only.
Budgets apply, each mocked agent call counting as one call that costs nothing.
"""
from __future__ import annotations

import threading
import time
from collections import Counter
from dataclasses import dataclass, fields, is_dataclass
from types import SimpleNamespace
from typing import Any, Callable, Optional

from . import nodes as N
from .budget import BudgetMeter
from .checker import MOCKABLE
from .effects import NO_EVENT, LiveEffects, declined_message
from .host import HostSettings, make_bridge
from .errors import BudgetExceeded, ExpectFailed, FlowFail, GanymedeError, MockError, ToolFailure
from .interp import Interpreter
from .trace import Tracer
from .typeops import EditType, ValidationError, variants_to_json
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


TEST_RUN_ID = "run_test"                   # what `run.id()` gives in a test, so `expect` can name it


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
        self.state: dict = {}              # thread state written so far (plain JSON data); unset means the default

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

    def event_wait(self, name: str, seconds: float, payload, show: Any = None) -> Any:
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

    def this_run_id(self) -> str:
        return TEST_RUN_ID

    # ---------------------------------------------------------------- thread state, kept for this test only
    def state_read(self, name: str, check) -> tuple:
        with self._count_lock:
            found, raw = name in self.state, self.state.get(name)
        if not found:
            return False, None
        try:
            return True, check.check(raw)
        except ValidationError as e:
            raise MockError(f"the starting value of state `{name}` does not fit its type: {e}") from None

    def state_write(self, name: str, value: Any) -> None:
        with self._count_lock:
            self.state[name] = value


class TestInterpreter(Interpreter):
    """Counts the flows a test calls, for `calls(flow)`, and adds each `match` arm it runs to `reached` (a set
    shared by the tests of a file, for `arm_coverage`), if it is given one."""
    __test__ = False
    reached: Optional[set] = None

    def run_flow(self, flow, args: dict) -> Any:
        if self.chk.callables.get(flow.name) is flow:
            self.fx.hit(flow.name)
        return super().run_flow(flow, args)

    def arm_taken(self, arm: N.Arm) -> None:
        if self.reached is not None:
            with self.fx._count_lock:              # `par` branches run at the same time
                self.reached.add(id(arm))


def run_test(chk, test: N.TestDecl, *, file: str = "", tracer: Optional[Tracer] = None,
             prices: Optional[dict] = None, host: Optional[HostSettings] = None, base_dirs=(),
             capabilities: Optional[dict] = None, max_parallel: Optional[int] = None,
             reached: Optional[set] = None) -> TestResult:
    """Run one test of a checked program. Never raises for what the test or the flows do: that is its result.
    `host` says how `real` tools run (None: in this process); `base_dirs` is where their code is found.
    `reached`, if given, gets the `match` arms the test runs (see `arm_coverage`)."""
    tracer = tracer or Tracer(enabled=False)
    fx = TestEffects(chk, test, tracer, prices=prices, host=make_bridge(host, base_dirs), base_dirs=base_dirs,
                     capabilities=capabilities)
    interp = TestInterpreter(chk, fx, tracer, **({"max_parallel": max_parallel} if max_parallel else {}))
    interp.reached = reached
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


# ====================================================================== testing flows from Python (pytest)
class FlowFailed(GanymedeError):
    """`FlowTester.run` ran a flow that failed: a `fail "..."` nothing caught, or a person's mocked `rejected`.
    `kind` is `flow_failed` or `declined`, as `try` would report it."""

    def __init__(self, message: str, kind: str = "flow_failed"):
        super().__init__(message)
        self.message, self.kind = message, kind


_PEOPLE = ("human.approve", "human.review", "human.ask", "event.wait")


def _as_variant(got: Any, name: str) -> Any:
    """A Python mock's answer for a person or an event as the variant the language expects: `True` is
    `approved`, `False` is `rejected("")`, and a variant may be written as its name (`"timed_out"`) or as
    `{"variant": "received", "value": 4}`, the form results come back in."""
    if isinstance(got, Variant):
        return got
    if got is True and name in ("human.approve", "human.review"):
        return Variant("approved")
    if got is False and name in ("human.approve", "human.review"):
        return Variant("rejected", "")
    if isinstance(got, str) and name != "human.ask":
        return Variant(got)
    if isinstance(got, dict) and set(got) == {"variant", "value"} and isinstance(got["variant"], str):
        return Variant(got["variant"], got["value"])
    return got


class _PyMockEffects(TestEffects):
    """TestEffects whose mocks are Python callables or values, and which records every call's arguments."""
    __test__ = False

    def __init__(self, chk, tester: "FlowTester", tracer: Tracer, **kw):
        shell = SimpleNamespace(mocks=[], real=[], flow=SimpleNamespace(name="<python>"))
        super().__init__(chk, shell, tracer, **kw)
        self.tester = tester
        self.real = set(tester._real)

    def _record(self, name: str, args: dict) -> None:
        with self._count_lock:
            self.tester._calls.setdefault(name, []).append({k: to_jsonable(v) for k, v in args.items()})

    def _mock(self, name: str, args: list) -> Any:
        if name in _PEOPLE:
            named = {MOCKABLE[name]: args[0]}
        else:
            named = dict(zip([p.name for p in self.chk.callables[name].params], args))
        self._record(name, named)
        is_tool = isinstance(self.chk.callables.get(name), N.ToolDecl)
        try:
            got = self.tester._answer(name, named)
        except ToolFailure:
            if is_tool:
                raise
            raise MockError(f"the mock of `{name}` raised ToolFailure, which only a tool's mock may") from None
        if isinstance(got, ToolFailure):
            if not is_tool:
                raise MockError(f"the mock of `{name}` gave ToolFailure, which only a tool's mock may")
            raise got
        return _as_variant(got, name) if name in _PEOPLE else got

    def call_tool(self, tool, args: dict, held=None, holder: str = "flow") -> Any:
        if tool.name in self.real:
            self._record(tool.name, args)
        return super().call_tool(tool, args, held, holder)


class _PyInterpreter(TestInterpreter):
    __test__ = False

    def run_flow(self, flow, args: dict) -> Any:
        if self.chk.callables.get(flow.name) is flow:
            self.fx._record(flow.name, args)
        return super().run_flow(flow, args)


class FlowTester:
    """Run a project's flows with mocks written in Python, for pytest and other Python test runners. Made by
    `Project.tester()`. No model, network, journal or person is used; tools run only when marked `real`.

        t = app.tester({"classify": lambda message: {"category": "billing", "urgency": "urgent", "summary": "s"},
                        "draft_reply": "Hi", "human.approve": True})
        assert t.run("triage", "I was charged twice") == "Hi"
        assert t.calls("classify") == [{"message": "I was charged twice"}]
    """
    __test__ = False

    def __init__(self, project, mocks: Optional[dict] = None):
        self._project = project
        self._mocks: dict = {}                # name -> (answers, several)
        self._used: Counter = Counter()        # answers taken in the current run
        self._real: set = set()
        self._calls: dict = {}
        self._project_chk = None
        self._state: dict = {}
        self._lock = threading.Lock()           # `par` branches may call mocks at the same time
        for name, answer in (mocks or {}).items():
            self.mock(name, answer)

    def mock(self, name: str, *answers) -> "FlowTester":
        """Answer every call of agent or tool `name` (or `human.approve`, `human.review`, `human.ask`,
        `event.wait`). One answer: a callable is called with the call's arguments by name (a person's or an
        event's by position) and returns the answer; anything else is the answer to every call. Several answers:
        each call takes the next, and a call after the last is a MockError. Replaces an earlier mock of `name`."""
        if not answers:
            raise TypeError(f"mock({name!r}) needs an answer")
        self._real.discard(name)
        self._mocks[name] = (list(answers), len(answers) > 1)
        return self

    def real(self, *names: str) -> "FlowTester":
        """Run these tools for real, in their sandbox, instead of mocking them."""
        for name in names:
            self._mocks.pop(name, None)
            self._real.add(name)
        return self

    def calls(self, name: str) -> list:
        """The arguments (plain Python data, by name) of every call of `name` in the last `run`: an agent, a tool,
        a flow (the one run included), or `human.approve` (`value`), `human.review` (`value`), `human.ask`
        (`question`), `event.wait` (`event`)."""
        return [dict(c) for c in self._calls.get(name, [])]

    @property
    def state(self) -> dict:
        """The thread state after the last `run`, by name, as plain Python data: the starting values it was given
        and what the flow wrote. A state that holds neither is not listed (it reads as its default)."""
        return dict(self._state)

    @staticmethod
    def _start_state(chk, state: Optional[dict]) -> dict:
        out = {}
        for name, value in (state or {}).items():
            decl = chk.states.get(name)
            if decl is None:
                raise MockError(f"state={{{name!r}: ...}}: no `state {name}` is declared")
            try:
                EditType(chk.tenv, variants_to_json(decl.type)).check(to_jsonable(value))
            except ValidationError as e:
                raise MockError(f"state={{{name!r}: ...}} does not fit its type: {e}") from None
            out[name] = to_jsonable(value)
        return out

    def _answer(self, name: str, args: dict) -> Any:
        entry = self._mocks.get(name)
        if entry is None:
            raise MockError(f"`{name}` was called, but it is not mocked: tester.mock({name!r}, ...)"
                            + (f" or tester.real({name!r})" if isinstance(self._project_chk.callables.get(name),
                                                                         N.ToolDecl) else ""))
        answers, several = entry
        with self._lock:
            used = self._used[name]
            self._used[name] += 1
        if several:
            if used >= len(answers):
                raise MockError(f"`{name}` was called {used + 1} times, but its mock has {len(answers)} answers")
            return answers[used]
        if callable(answers[0]):
            return answers[0](*args.values()) if name in _PEOPLE else answers[0](**args)
        return answers[0]

    def _check(self, chk) -> None:
        for name in self._mocks:
            d = chk.callables.get(name)
            if name in MOCKABLE or isinstance(d, (N.AgentDecl, N.ToolDecl)):
                continue
            raise MockError(f"cannot mock `{name}`: " + ("flows run as they are; mock what they call"
                                                          if isinstance(d, N.FlowDecl) else "no agent or tool has that name"))
        for name in self._real:
            if not isinstance(chk.callables.get(name), N.ToolDecl):
                raise MockError(f"real({name!r}): `{name}` is not a tool")

    def run(self, flow: str, *args, file: Optional[str] = None, state: Optional[dict] = None, **kwargs) -> Any:
        """Run `flow` with these arguments (as for `Project.run`) and return its result as plain Python data.
        `state` gives thread state its starting values by name (others start at their defaults). FlowFailed if
        it fails, MockError if it calls something not mocked or a mock's answer does not fit, GanymedeUsageError
        for bad arguments. `calls()` then says what it called, and `state` what the thread holds."""
        app = self._project
        entry, decl = app._find(flow, file)
        values = app._args(decl, entry.chk, args, kwargs)
        self._check(entry.chk)
        start = self._start_state(entry.chk, state)
        self._project_chk = entry.chk
        self._calls, self._used = {}, Counter()
        opts = app._test_options(entry)
        max_parallel = opts.pop("max_parallel")
        tracer = app._tracer()
        fx = _PyMockEffects(entry.chk, self, tracer, prices=opts["prices"],
                            host=make_bridge(opts["host"], opts["base_dirs"]), base_dirs=opts["base_dirs"],
                            capabilities=opts["capabilities"])
        fx.state = self._state = start
        interp = _PyInterpreter(entry.chk, fx, tracer, **({"max_parallel": max_parallel} if max_parallel else {}))
        fx.interp = interp
        try:
            return to_jsonable(interp.run_flow(decl, values))
        except FlowFail as e:
            raise FlowFailed(e.message, e.kind) from None
        finally:
            fx.close()


def tests_of(unit, name: Optional[str] = None) -> list:
    """The tests a compiled file declares itself (not those of files it imports), in order; with `name`, only
    those whose name contains it."""
    return [d for d in unit.program.decls if isinstance(d, N.TestDecl) and unit.owns(d)
            and (name is None or name.lower() in d.name.lower())]


@dataclass
class MissedArm:
    file: str                         # as `unit.display` shows it
    line: int
    pattern: str                      # the arm's variant or type name, or `_`


@dataclass
class ArmCoverage:
    """How many of the `match` arms a file declares (in its flows and helpers, not in its tests or in the files it
    imports) its tests ran, and which they did not."""
    total: int
    missed: list                      # list[MissedArm], in the file's order

    @property
    def reached(self) -> int:
        return self.total - len(self.missed)


def _arms(node, seen: set):
    """Every `match` arm under an AST node, in source order."""
    if id(node) in seen:
        return
    seen.add(id(node))
    if isinstance(node, (list, tuple)):
        for x in node:
            yield from _arms(x, seen)
    elif is_dataclass(node) and not isinstance(node, type):
        if isinstance(node, N.Match):
            for arm in node.arms:
                yield arm
                yield from _arms(arm.body, seen)
            yield from _arms(node.subject, seen)
            return
        for f in fields(node):
            yield from _arms(getattr(node, f.name), seen)


def arm_coverage(unit, reached: set) -> ArmCoverage:
    """The arms of the file's own `match` statements that `reached` (filled by `run_unit(..., reached=...)`) does
    not hold. A `match` in a `test` or a mock is the test's own code and is not counted."""
    seen: set = set()
    arms = [a for d in unit.program.decls if unit.owns(d) and not isinstance(d, N.TestDecl)
            for a in _arms(d, seen)]
    missed = [MissedArm(unit.display(a.pos.file), a.pos.line, a.pattern) for a in arms if id(a) not in reached]
    return ArmCoverage(len(arms), missed)


def run_unit(unit, *, name: Optional[str] = None, file: str = "", on_result: Optional[Callable] = None,
             **options) -> list:
    """Run every test a checked file declares (see `tests_of`); `on_result(result)` is called after each.
    `reached=set()` collects the `match` arms the tests run, for `arm_coverage`."""
    out = []
    for t in tests_of(unit, name):
        r = run_test(unit.chk, t, file=file, **options)
        out.append(r)
        if on_result is not None:
            on_result(r)
    return out
