"""Scripted answers for an eval's case: what people, events and tools answer, from the case's `"$answers"` key.

    {"m": "...", "$answers": {"human.approve": "approved", "orders.find": {"script": [{...}, {...}]}}}

Agents are never answered here: the model is what an eval measures. A run with scripted answers runs no tool for
real except those named with `gmd eval --real`, so an approval given by a script cannot cause a real effect. That
is checked for every case before anything runs (`check_answers`), and again at each call (`Script.tool`).
"""
from __future__ import annotations

import difflib
import threading
from typing import Any, Iterable

from . import nodes as N
from .checker import MOCKABLE
from .errors import GanymedeError, MockError
from .providers import _matches
from .typeops import TypeEnv, ValidationError
from .values import to_jsonable

ANSWERS = "$answers"                  # the case's key; `$` cannot start a parameter's name
SOURCE = "eval script"                # who decided, as the journal records it
MISSING = object()                    # no scripted answer for this call


class ScriptError(GanymedeError):
    """A case's `"$answers"` that cannot be used."""


def _entries(name: str, given: Any) -> tuple:
    """(entries with `when`, answers in order) of what a case gives for `name`."""
    if not (isinstance(given, dict) and set(given) == {"script"}):
        return [], [given]                               # one plain value answers every call
    items = given["script"]
    if not isinstance(items, list) or not items:
        raise ScriptError(f'the "script" of `{name}` must be a list with at least one answer')
    when = [i for i in items if isinstance(i, dict) and "when" in i]
    for i in when:
        if set(i) != {"when", "answer"} or not isinstance(i["when"], dict):
            raise ScriptError(f'in the "script" of `{name}`, an entry with "when" is '
                              f'{{"when": {{argument: value, ...}}, "answer": ...}}')
    return when, [i for i in items if not (isinstance(i, dict) and "when" in i)]


def _tagged(answer: Any) -> tuple:
    """(variant, payload) of an answer as R-AGT-14 writes variants: a name, or {"variant", "value"}."""
    if isinstance(answer, str):
        return answer, MISSING
    if isinstance(answer, dict) and "variant" in answer and set(answer) <= {"variant", "value"}:
        return answer["variant"], answer.get("value", MISSING)
    return None, MISSING


def _check_answer(chk, name: str, answer: Any) -> None:
    """Refuse an answer that can be seen not to fit without running anything. What `human.ask` and an event's value
    must fit depends on the call, so those are checked when it happens."""
    variant, payload = _tagged(answer)
    if name in ("human.approve", "human.review"):
        if variant == "edited":
            raise ScriptError(f"`{name}` cannot be answered with `edited`: the scorers would score the text in the "
                              f"case, not the model's. Use `approved` or `rejected`")
        if not (variant == "approved" and payload is MISSING or variant == "rejected" and isinstance(payload, str)):
            raise ScriptError(f'`{name}` is answered with "approved" or {{"variant": "rejected", "value": "why"}}, '
                              f'not {answer!r}')
    elif name == "event.wait":
        if not (variant == "timed_out" and payload is MISSING or variant == "received" and payload is not MISSING):
            raise ScriptError(f'`event.wait` is answered with "timed_out" or {{"variant": "received", "value": ...}}, '
                              f'not {answer!r}')
    elif name != "human.ask":
        types, ret = TypeEnv(chk.types), chk.callables[name].ret
        if types.is_unit(ret):
            if answer is not None:
                raise ScriptError(f"tool `{name}` returns nothing, so its answer is null, not {answer!r}")
            return
        try:
            types.validate(ret, answer, path=name)
        except ValidationError as e:
            raise ScriptError(f"the answer of tool `{name}` does not fit what it returns: {e}") from None


class Script:
    """The scripted answers of one run. Entries with `when` answer every call they match; the others are used in
    order, the last one repeating, as in a `--mock` script."""

    def __init__(self, answers: dict, real: Iterable = ()):
        self.real = frozenset(real)
        self._entries = {name: _entries(name, given) for name, given in answers.items()}
        self._lock = threading.Lock()                    # `par` branches ask at the same time

    def _take(self, name: str, arguments: dict) -> Any:
        when, queue = self._entries.get(name, ((), ()))
        for e in when:
            if _matches(e["when"], arguments):
                return e["answer"]
        with self._lock:
            return MISSING if not queue else queue.pop(0) if len(queue) > 1 else queue[0]

    def decide(self, name: str, value: Any) -> Any:
        """(approved, reason) for `human.approve` or `human.review`, or MISSING."""
        answer = self._take(name, {MOCKABLE[name]: to_jsonable(value)})
        if answer is MISSING:
            return MISSING
        variant, payload = _tagged(answer)
        return variant == "approved", None if payload is MISSING else payload or None

    def ask(self, question: str) -> Any:
        return self._take("human.ask", {MOCKABLE["human.ask"]: question})

    def event(self, name: str) -> Any:
        """(received, value) for `event.wait`, or MISSING."""
        answer = self._take("event.wait", {MOCKABLE["event.wait"]: name})
        if answer is MISSING:
            return MISSING
        variant, payload = _tagged(answer)
        return variant == "received", payload

    def tool(self, name: str, arguments: dict) -> Any:
        """The answer of a tool that is not in `real`. One without an answer never runs instead."""
        answer = self._take(name, arguments)
        if answer is MISSING:
            raise MockError(f'the case\'s "{ANSWERS}" has no answer for this call of tool `{name}`, so it was not run')
        return answer


def tools_reached(chk, flow) -> list:
    """The tools `flow` may call: directly, through the flows it calls, and through what their agents may use."""
    todo, seen, out = set(), set(), []
    chk._calls_in(flow.body, todo)
    while todo:
        name = todo.pop()
        if name in seen:
            continue
        seen.add(name)
        d = chk.callables.get(name)
        if isinstance(d, N.ToolDecl):
            out.append(name)
        elif isinstance(d, N.FlowDecl):
            chk._calls_in(d.body, todo)
        elif isinstance(d, N.AgentDecl):
            todo.update(d.tools)
    return sorted(out)


def _near(name: str, names) -> str:
    near = difflib.get_close_matches(name, sorted(names), n=1)
    return f"; did you mean `{near[0]}`?" if near else ""


def check_real(chk, real: list) -> None:
    for name in real:
        d = chk.callables.get(name)
        if not isinstance(d, N.ToolDecl):
            tools = [n for n, x in chk.callables.items() if isinstance(x, N.ToolDecl)]
            raise ScriptError(f"`{name}` is not a tool, so it cannot run for real{_near(name, tools)}")
        if not d.idempotent:
            raise ScriptError(f"tool `{name}` is not `idempotent`, so an eval, which repeats calls, does not run it for "
                              f'real: answer it in each case\'s "{ANSWERS}"')


def check_answers(chk, flow, answers: Any, real: list) -> None:
    """Refuse, before anything runs, a case's `"$answers"` that names something it cannot answer, gives an answer
    that does not fit, or leaves a tool the flow may call neither answered nor in `real`."""
    if not isinstance(answers, dict):
        raise ScriptError(f'"{ANSWERS}" must be an object whose keys name what it answers, not {answers!r}')
    for name, given in answers.items():
        d = chk.callables.get(name)
        if isinstance(d, N.AgentDecl):
            raise ScriptError(f"`{name}` is an agent, and its answers are what an eval measures; to script a model "
                              f"use --mock")
        if name not in MOCKABLE and not isinstance(d, N.ToolDecl):
            tools = [n for n, x in chk.callables.items() if isinstance(x, N.ToolDecl)]
            raise ScriptError(f"`{name}` cannot be answered: it is not a tool, {', '.join(MOCKABLE)}"
                              + _near(name, [*tools, *MOCKABLE]))
        if name in real:
            raise ScriptError(f"tool `{name}` is both answered and run for real; keep one")
        when, ordered = _entries(name, given)
        known = [MOCKABLE[name]] if name in MOCKABLE else [p.name for p in d.params]
        for e in when:
            for arg in e["when"]:
                if arg not in known:
                    raise ScriptError(f"`{name}` has no argument `{arg}` for \"when\" to match (it has: "
                                      f"{', '.join(known) or 'none'})")
        for answer in [e["answer"] for e in when] + ordered:
            _check_answer(chk, name, answer)
    left = [n for n in tools_reached(chk, flow) if n not in answers and n not in real]
    if left:
        raise ScriptError(f"flow `{flow.name}` may call {', '.join(f'`{n}`' for n in left)}, which "
                          f'"{ANSWERS}" does not answer: answer each one, or run an idempotent tool for real with '
                          f"--real (real= in Python)")
