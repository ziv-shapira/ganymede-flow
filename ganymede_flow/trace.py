"""Human-readable execution trace (written to stderr so stdout stays clean for results), and the run's events.

Events (docs/streaming.md) go to every listener in `listeners`, whether or not the trace is shown: plain JSON
dicts, each with "type" and "run_id". In order of a run:

  {"type": "run", "flow", "resumed"}                         the run starts (or resumes)
  {"type": "flow", "flow"}                                   a flow is called (the top one, then sub-flows)
  {"type": "agent_start", "agent", "model"}                  an agent call begins (not for replayed calls)
  {"type": "text", "agent", "text"}                          a piece of the model's text, as it is generated
  {"type": "tool", "tool", "ok", "seconds"}                  a tool call finished (from a flow or an agent)
  {"type": "agent", "agent", "value", "input_tokens", "output_tokens", "seconds"}   an agent call finished
  {"type": "replayed", "kind", "name", "value"}              a step taken from the journal instead of run
  {"type": "finished", "status", "result", "message"}        the run stopped: done, suspended, failed, error...

A listener must be quick and must not raise; one that does is dropped (the run goes on).
"""
from __future__ import annotations

import sys
import threading
import time
from typing import Any, Callable, Optional

from .budget import fmt_cost
from .providers import Usage
from .values import short, to_jsonable


class Tracer:
    def __init__(self, stream=None, enabled: bool = True, prompts: bool = False,
                 listeners: Optional[list] = None):
        self.stream = stream or sys.stderr
        self.enabled = enabled
        self.listeners: list = list(listeners or [])   # callables taking one event dict (see the module doc)
        self.run_id: Optional[str] = None
        self.prompts = prompts             # also show each agent's prompt as sent (`gmd run --prompts`)
        self._tl = threading.local()       # indentation depth is per thread (parallel `par` branches)
        self._lock = threading.RLock()
        self.depth = 0
        self.total = Usage()
        self.agent_calls = 0
        self.tool_calls = 0
        self.replayed_count = 0
        self.cost_micro = None             # None until a priced model call happens
        self.t0 = time.monotonic()

    @property
    def depth(self) -> int:
        return getattr(self._tl, "depth", 0)

    @depth.setter
    def depth(self, value: int) -> None:
        self._tl.depth = value

    def _line(self, text: str, extra_indent: int = 0) -> None:
        if self.enabled:
            with self._lock:
                print("  " * (self.depth + 1 + extra_indent) + text, file=self.stream)

    # ---------------------------------------------------------------- events
    @property
    def streaming(self) -> bool:
        """Is anyone listening? Model text is streamed from the provider only then."""
        return bool(self.listeners)

    def emit(self, type_: str, **data: Any) -> None:
        if not self.listeners:
            return
        event = {"type": type_, "run_id": self.run_id, **data}
        with self._lock:
            for listener in list(self.listeners):
                try:
                    listener(event)
                except Exception:          # noqa: BLE001 - a broken listener must not break the run
                    self.listeners.remove(listener)

    def text_listener(self, agent: str) -> Optional[Callable[[str], None]]:
        """What a provider calls with each piece of an agent's text, or None when nobody listens."""
        if not self.listeners:
            return None
        return lambda piece: self.emit("text", agent=agent, text=piece)

    def run_started(self, run_id: str, flow: str, resumed: bool) -> None:
        self.run_id = run_id
        self.emit("run", flow=flow, resumed=resumed)

    def run_finished(self, status: str, result: Any, message: str) -> None:
        self.emit("finished", status=status, result=to_jsonable(result) if status == "done" else None,
                  message=message)

    def agent_start(self, name: str, model: str = "") -> None:
        self.emit("agent_start", agent=name, model=model)

    def add_usage(self, u: Usage) -> None:
        with self._lock:
            self.total.add(u)

    def add_cost(self, micro: int) -> None:
        with self._lock:
            self.cost_micro = (self.cost_micro or 0) + micro

    def header(self, text: str) -> None:
        if self.enabled:
            print(text, file=self.stream)

    def flow_start(self, name: str, args: dict) -> None:
        self.emit("flow", flow=name)
        if self.enabled:
            shown = ", ".join(f"{k}={short(v, 36)}" for k, v in args.items())
            print("  " * self.depth + f"▶ {name}({shown})", file=self.stream)
        self.depth += 1

    def flow_end(self) -> None:
        self.depth -= 1

    def agent(self, name: str, secs: float, usage: Usage, value, retries: int) -> None:
        with self._lock:
            self.agent_calls += 1
        self.emit("agent", agent=name, value=to_jsonable(value), input_tokens=usage.input_tokens,
                  output_tokens=usage.output_tokens, seconds=round(secs, 3))
        extra =f"  ({retries} retr{'y' if retries == 1 else 'ies'})" if retries else ""
        self._line(f"{name:<11} → {short(value, 56)}  {secs:.1f}s  "
                   f"{usage.input_tokens:,}→{usage.output_tokens:,} tok{extra}")

    def prompt(self, name: str, text: str) -> None:
        """An agent's prompt as it is sent, when asked for (`prompts=True`)."""
        if not (self.enabled and self.prompts):
            return
        with self._lock:
            self._line(f"{name} prompt:")
            for line in text.splitlines() or [""]:
                self._line(f"│ {line}", extra_indent=1)

    def replayed(self, kind: str, name: str, value) -> None:
        with self._lock:
            self.replayed_count += 1
        self.emit("replayed", kind=kind, name=name, value=to_jsonable(value))
        self._line(f"{name:<11} ↺ {short(value, 56)}  (replayed from journal)")

    def tool(self, name: str, ok: bool, detail: str, seconds: float = 0.0) -> None:
        with self._lock:
            self.tool_calls += 1
        self.emit("tool", tool=name, ok=ok, seconds=round(seconds, 3))
        self._line(f"{'·' if ok else '✗'} tool {name}: {detail}", extra_indent=1)

    def note(self, text: str) -> None:
        self._line(text)

    def summary(self, ok: bool = True, message: str = "done") -> None:
        if not self.enabled:
            return
        secs = time.monotonic() - self.t0
        mark = "✓" if ok else "✗"
        n = lambda k, w: f"{k} {w}" + ("" if k == 1 else "s")  # noqa: E731
        print(f"{mark} {message} · {secs:.1f}s · {n(self.agent_calls, 'agent call')} · "
              f"{n(self.tool_calls, 'tool call')} · {self.total.input_tokens:,} tok in / "
              f"{self.total.output_tokens:,} out"
              + (f" · {fmt_cost(self.cost_micro)}" if self.cost_micro is not None else "")
              + (f" · {self.replayed_count} replayed" if self.replayed_count else ""), file=self.stream)
