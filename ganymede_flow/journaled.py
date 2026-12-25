"""JournaledEffects: wraps LiveEffects so every effect is recorded, and replayed on resume.

The only source of nondeterminism in a ganymede-flow program is an effect (agent call, tool call,
human decision). The interpreter is deterministic, so re-running a flow from the top and
answering each effect from the journal reproduces the exact same state: that is how a run
resumes after a crash, a restart, or days of waiting for a human.

Step ids are *structural paths* ("0", "1", "2.0.0", "2.1.0"), not arrival order, so parallel
`par` branches replay correctly no matter which one finished first.

Recovery rules for an effect that did not finish:
  * agent call      continue from its last conversation checkpoint (nothing is repeated: tools run
                    only after the model's decision has been checkpointed, and each tool result is
                    recorded under the model's tool-call id)
  * tool call       if it started but never recorded a result we cannot know whether it ran:
                    re-run silently if the tool is declared `idempotent`, otherwise refuse unless
                    the user passes --rerun
  * human approval  still pending: wait for a decision
  * budget breach   recorded as the step's outcome ("breach") and re-raised on replay, with the spend it
                    had already caused, so a run never depends on timing to decide where a limit trips
  * caught failure  a step that failed inside `try` is recorded as "caught" with the failure the
                    flow saw, and that failure is raised again on replay, so the flow takes the same path
"""
from __future__ import annotations

import json
import threading
import time
from contextlib import ExitStack, contextmanager
from typing import Any, Optional

from .effects import NO_EDIT, NO_EVENT, Effects, LiveEffects, NoOneThere, declined_message, review_verdict
from .errors import (AmbiguousEffect, BudgetExceeded, Cancelled, FlowFail, LeaseLost, MockError, RecordedFailure,
                     ReplayMismatch, RuntimeFlowError, StateMismatch, Suspended, failure_of)
from .evalscript import MISSING, SOURCE
from .journal import LIVE, digest, loads
from .journal_store import JournalStore
from .trace import Tracer
from .typeops import ValidationError
from .values import short, to_jsonable


def _now() -> float:
    """The clock timed waits are measured against (tests replace it)."""
    return time.time()


class JournaledEffects(Effects):
    def __init__(self, inner: LiveEffects, journal: JournalStore, run_id: str, tracer: Tracer, *,
                 rerun: bool = False, decision: Optional[bool] = None, decision_source: str = "resume flag",
                 reason: Optional[str] = None, edit: Any = NO_EDIT, edit_step: Optional[str] = None,
                 answer: Any = NO_EDIT, answer_step: Optional[str] = None):
        self.inner, self.j, self.run_id, self.tracer = inner, journal, run_id, tracer
        self.rerun = rerun                  # allow re-executing tool calls that may have run already
        self.decision = decision            # True/False from `resume --approve/--reject`, else None
        self.decision_source = decision_source   # who decided, recorded with the decision (audit)
        self.reason = reason                # why, for a rejection (recorded; `human.review` returns it)
        self.edit = edit                    # a reviewer's changed value (JSON) from resume, already checked...
        self.edit_step = edit_step          # ...for this pending review step (other pending steps just get `decision`)
        self.answer = answer                # an answer (JSON) for the `human.ask` at `answer_step`, already checked
        self.answer_step = answer_step
        self.interp = None                  # set by the runner; used to label steps with their flow
        self.thread: Optional[str] = None   # set by the runner for a run started in a thread
        self.replayed = 0
        self._tl = threading.local()        # per-thread step counter and current step (par branches)
        self._lock = threading.RLock()
        self._prompt_lock = threading.Lock()
        inner.recorder = self
        inner.outer = self                  # an agent or flow an agent calls as a tool is journaled too

    # ------------------------------------------------------------------ step ids
    def _ctx(self) -> list:
        c = getattr(self._tl, "ctx", None)
        if c is None:
            c = self._tl.ctx = [(), 0]      # [path prefix, next index]
        return c

    def _next_id(self) -> str:
        c = self._ctx()
        n, c[1] = c[1], c[1] + 1
        return ".".join(str(x) for x in c[0] + (n,))

    def par_begin(self, n: int):
        """Reserve one slot for a `par` node; its branches get ids under this slot."""
        c = self._ctx()
        slot, c[1] = c[1], c[1] + 1
        return (c[0] + (slot,), self.inner.par_begin(n))

    @contextmanager
    def branch(self, token, index: int):
        path, inner_token = token
        old = getattr(self._tl, "ctx", None)
        self._tl.ctx = [tuple(path) + (index,), 0]
        try:
            with self.inner.branch(inner_token, index):      # same budget scopes as the parent
                yield
        finally:
            self._tl.ctx = old

    @contextmanager
    def nested(self, sub: int):
        """An agent or flow that the agent at the current step calls as a tool (its `sub`-th tool call): its steps
        get ids under that call ("3.2.0", "3.2.1", ...), so they replay by structure as `par` branches do. The
        agent's own step is current again afterwards, for the rest of its tool calls and checkpoints."""
        old_ctx, old_cur = getattr(self._tl, "ctx", None), getattr(self._tl, "cur", None)
        self._tl.ctx = [tuple(int(x) for x in str(old_cur).split(".")) + (sub,), 0]
        try:
            yield
        finally:
            self._tl.ctx, self._tl.cur = old_ctx, old_cur

    def budget_scope(self, label: str, budget, sizes=None):
        return self.inner.budget_scope(label, budget, sizes)

    # ------------------------------------------------------------------ helpers
    def _flow(self) -> str:
        stack = getattr(self.interp, "flow_stack", None)
        return stack[-1].name if stack else ""

    def check_cancelled(self) -> None:
        """Stop at the next step once the run is cancelled, from this process or another (`gmd cancel`), or once it
        is no longer this process's to work on (its lease ran out and another process took it over)."""
        status, owner, _ = self.j.run_owner(self.run_id)
        if status == "cancelled":
            raise Cancelled(f"run `{self.run_id}` was cancelled")
        if status not in LIVE or owner != self.j.owner:
            raise LeaseLost(f"run `{self.run_id}` is no longer this process's to work on: its lease ran out and "
                            f"it is now `{status}`" + (f", owned by {owner}" if owner else ""))

    def _prepare(self, kind: str, name: str, input_value: Any) -> dict:
        self.check_cancelled()
        step = self._next_id()
        h = digest({"kind": kind, "name": name, "input": input_value})
        row = self.j.get_step(self.run_id, step)
        done = row is not None and row["status"] == "ok"
        breach = row is not None and row["status"] == "breach"
        caught = row is not None and row["status"] == "caught"
        if (done or breach or caught) and ((row["kind"], row["name"]) != (kind, name)
                                           or not self.j.same_input(row["input_hash"], h)):
            raise ReplayMismatch(
                f"step {step}: the journal recorded {row['kind']} `{row['name']}` with different input than "
                f"this run now produces for {kind} `{name}`. The flow or a host tool behaved "
                f"non-deterministically; this run cannot be resumed safely.")
        return {"step": step, "hash": h, "row": row, "done": done, "breach": breach, "caught": caught,
                "input": input_value, "kind": kind, "name": name}

    def _account(self, row: dict) -> None:
        """Spend recorded by an earlier session counts toward budgets again when its step is replayed. An agent's
        step replayed whole also brings back what the agents and flows it called as tools spent: their steps,
        under it, are not visited again."""
        meter = self.inner.meter
        if meter is None:
            return
        rows = [row]
        if row["kind"] == "agent":
            prefix = f"{row['step']}."
            rows += [r for r in self.j.steps(self.run_id) if r["sub"] == 0 and r["step"].startswith(prefix)]
        for r in rows:
            meter.replay(r["rounds"] or 0, (r["tokens_in"] or 0) + (r["tokens_out"] or 0),
                         r["cost"] or 0, r["duration_ms"] or 0)

    def _raise_breach(self, p: dict):
        self._account(p["row"])
        raise BudgetExceeded.from_record(json.loads(p["row"]["error"]))

    def _raise_caught(self, p: dict):
        """A failure a `try` caught last time: the same failure again, so the flow takes the same path."""
        with self._lock:
            self.replayed += 1
        self._account(p["row"])
        rec = json.loads(p["row"]["error"])
        self.tracer.replayed(p["kind"], p["name"], f"failed ({rec['kind']})")
        raise RecordedFailure(rec["kind"], rec["message"])

    def _catching(self) -> bool:
        return getattr(self.interp, "catching", 0) > 0

    def _replay(self, p: dict, shown: Any = None) -> Any:
        with self._lock:
            self.replayed += 1
        self._account(p["row"])
        value = loads(p["row"]["output"])
        self.tracer.replayed(p["kind"], p["name"], value if shown is None else shown)
        return value

    def _is_idempotent(self, tool_name: str) -> bool:
        return bool(getattr(self.inner.chk.callables.get(tool_name), "idempotent", False))

    def confirm_rerun(self, tool_name: str) -> None:
        """A tool call started but never recorded a result: may it safely run again?"""
        if self.rerun or self._is_idempotent(tool_name):
            return
        raise AmbiguousEffect(
            f"tool `{tool_name}` started but never recorded a result, so it may or may not have run. "
            f"Inspect with `show {self.run_id}`, mark the tool `idempotent` if repeating it is safe, "
            f"or resume with --rerun to execute it again.")

    def _run(self, p: dict, fn) -> Any:
        step, row = p["step"], p["row"]
        if p["kind"] == "tool" and row is not None and row["status"] == "started":
            self.confirm_rerun(p["name"])
        if p["kind"] == "agent" and row is not None and row.get("convo"):
            self.j.set_started(self.run_id, step)         # keep checkpoint and tool records
        else:
            self.j.begin(self.run_id, step, p["kind"], p["name"], self._flow(), p["hash"], p["input"])
        self._tl.cur = step
        t0 = time.monotonic()

        def spent() -> tuple:
            info = self.inner.last_call if p["kind"] == "agent" else {}
            usage = info.get("usage")
            return (info.get("rounds", 0), usage.input_tokens if usage else 0, usage.output_tokens if usage else 0,
                    info.get("ms", int((time.monotonic() - t0) * 1000)), info.get("cost", 0))

        try:
            value = fn()
        except BudgetExceeded as e:         # the breach itself is the step's recorded outcome
            self.j.mark_breach(self.run_id, step, e.to_record(), *spent())
            raise
        except BaseException as e:          # includes KeyboardInterrupt: the step is then "error" and resumable
            if not isinstance(e, Cancelled) and self.j.is_cancelled(self.run_id):
                # stopped by a cancel (its tool worker killed, say): what it did is unknown, and no `try` hides it
                self.j.mark_error(self.run_id, step, "cancelled while it ran: it may or may not have finished")
                raise Cancelled(f"run `{self.run_id}` was cancelled") from None
            caught = failure_of(e) if self._catching() and isinstance(e, Exception) else None
            if caught is not None:          # a `try` will turn this into a value: that is the step's outcome
                self.j.mark_caught(self.run_id, step, {"kind": caught[0], "message": caught[1]}, *spent())
            else:
                self.j.mark_error(self.run_id, step, f"{type(e).__name__}: {e}")
            raise
        self.j.finish(self.run_id, step, value, *spent())
        return value

    # ------------------------------------------------------------------ Effects interface
    def call_agent(self, agent, args: dict) -> Any:
        p = self._prepare("agent", agent.name, args)
        if p["breach"]:
            self._raise_breach(p)
        if p["caught"]:
            self._raise_caught(p)
        if p["done"]:
            value = self._replay(p)
            self.inner.remember(agent, args, value)      # `memory N`: rebuilt exactly as the live call kept it
        else:
            value = self._run(p, lambda: self.inner.call_agent(agent, args))
        if self.thread is not None and agent.per_thread and agent.memory:
            # kept for the thread's later runs; a replayed step adds it only if an earlier session did not
            question, answer = self.inner.exchange(agent, args, value)
            self.j.add_exchange(self.thread, agent.name, self.run_id, p["step"], question, answer)
        return value

    def call_tool(self, tool, args: dict, held=None, holder: str = "flow") -> Any:
        p = self._prepare("tool", tool.name, args)
        if p["breach"]:
            self._raise_breach(p)
        if p["caught"]:
            self._raise_caught(p)
        if p["done"]:
            return self._replay(p)
        return self._run(p, lambda: self.inner.call_tool(tool, args, held, holder))

    def human_approve(self, value: Any) -> None:
        approved, reason, _ = self._decide("human.approve", value)
        if not approved:
            raise FlowFail(declined_message(reason), kind="declined")

    def human_review(self, value: Any, edit=None) -> tuple:
        return review_verdict(*self._decide("human.review", value, edit))

    # ------------------------------------------------------------------ waiting for an answer, an event, a time
    def _finish_wait(self, p: dict, out: dict) -> None:
        self.j.record(self.run_id, p["step"], p["kind"], p["name"], self._flow(), p["hash"], p["input"], out)

    def _scripted(self, what: str, check, raw: Any) -> Any:
        """An eval case's answer as the call's type has it. One that does not fit is the case's fault, not the
        flow's, so no `try` catches it."""
        try:
            return check.check(raw)
        except ValidationError as e:
            raise MockError(f"the case's answer for `{what}` does not fit: {e}") from None

    def human_ask(self, question: str, answer) -> Any:
        """A person's answer, checked against its type: replayed, given to resume (`answer`), asked at the console,
        or waited for. The step's input keeps the type, so an answer can be checked before the run continues."""
        p = self._prepare("human", "human.ask", {"question": question, "type": answer.spec})
        if p["done"]:
            out = loads(p["row"]["output"])
            self._replay(p, shown=out["value"])
            return answer.check(out["value"])
        row, inner = p["row"], self.inner
        scripted = inner.script.ask(question) if inner.script is not None else MISSING
        if scripted is not MISSING:
            value = self._scripted("human.ask", answer, scripted)
            self._finish_wait(p, {"value": scripted, "source": SOURCE})
            self.tracer.note(f"human.ask → {short(scripted, 60)} · {SOURCE}")
            return value
        if row is not None and row["status"] == "pending" and self.answer is not NO_EDIT \
                and p["step"] == self.answer_step:
            raw, source = self.answer, self.decision_source
        else:
            raw = None
            if inner.interactive:
                with self._prompt_lock:
                    try:
                        raw = to_jsonable(inner.ask_value(question, answer))
                    except NoOneThere:
                        inner.interactive = False
            if raw is None:
                self.j.pend(self.run_id, p["step"], "human", "human.ask", self._flow(), p["hash"], p["input"])
                raise Suspended(self.run_id, p["step"], question, kind="input")
            source = "prompt"
        value = answer.check(raw)
        self._finish_wait(p, {"value": raw, "source": source})
        self.tracer.note(f"human.ask → {short(raw, 60)} · {source}")
        return value

    def _until(self, p: dict, seconds: float) -> float:
        """When a timed wait ends: kept with the waiting step the first time, so it never moves."""
        row = p["row"]
        if row is not None and row["status"] == "pending" and row.get("output"):
            until = (loads(row["output"]) or {}).get("until")
            if until is not None:
                return until
        return _now() + seconds

    def event_wait(self, name: str, seconds: float, payload, show: Any = None) -> Any:
        """An event's value, or NO_EVENT when the time is up. An event sent before the run got here waits for it.
        `show` goes into the step's input only when given, so a wait without it is recorded as before."""
        p = self._prepare("event", "event.wait", {"event": name, "seconds": seconds,
                                                  **({"show": show} if show is not None else {})})
        if p["done"]:
            out = loads(p["row"]["output"])
            self._replay(p, shown="received" if out.get("received") else "timed out")
            return payload.check(out["value"]) if out.get("received") else NO_EVENT
        script = self.inner.script
        scripted = script.event(name) if script is not None else MISSING
        if scripted is not MISSING:
            received, raw = scripted
            value = self._scripted("event.wait", payload, raw) if received else NO_EVENT
            self._finish_wait(p, {"received": True, "value": raw, "source": SOURCE} if received else
                              {"timed_out": True, "until": _now(), "source": SOURCE})
            self.tracer.note(f"event `{name}` {'received' if received else 'timed out'} · {SOURCE}")
            return value
        until = self._until(p, seconds)
        found, raw = self.j.take_event(self.run_id, name, p["step"])
        if found:
            value = payload.check(raw)
            self._finish_wait(p, {"received": True, "value": raw})
            self.tracer.note(f"event `{name}` received")
            return value
        if _now() >= until:
            self._finish_wait(p, {"timed_out": True, "until": until})
            self.tracer.note(f"event `{name}`: timed out")
            return NO_EVENT
        self.j.pend(self.run_id, p["step"], "event", "event.wait", self._flow(), p["hash"], p["input"],
                    {"until": until})
        raise Suspended(self.run_id, p["step"], {"event": name, **({"show": show} if show is not None else {})},
                        kind="event", until=until)

    def this_run_id(self) -> str:
        return self.run_id

    def time_sleep(self, seconds: float) -> None:
        p = self._prepare("time", "time.sleep", {"seconds": seconds})
        if p["done"]:
            self._replay(p, shown="slept")
            return
        until = self._until(p, seconds) if self.inner.script is None else _now()    # no time in a scripted case
        if _now() >= until:
            self._finish_wait(p, {"until": until})
            self.tracer.note("time.sleep → done")
            return
        self.j.pend(self.run_id, p["step"], "time", "time.sleep", self._flow(), p["hash"], p["input"],
                    {"until": until})
        raise Suspended(self.run_id, p["step"], None, kind="time", until=until)

    # ------------------------------------------------------------------ thread state
    def _state_thread(self, name: str) -> str:
        if self.thread is None:             # require_thread refuses this before the run is created
            raise FlowFail(f"`thread.{name}` needs a thread: start the run with one", catchable=False)
        return self.thread

    def state_read(self, name: str, check) -> tuple:
        """Live: what the thread holds now, journaled so a replay sees the same value. A stored value that no longer
        fits the declared type fails the run (nothing is recorded, so it can be resumed once the value is fixed)."""
        p = self._prepare("state", f"thread.{name}", {"read": name})
        if p["done"]:
            out = loads(p["row"]["output"])
            self._replay(p, shown=out["value"] if out["found"] else "(default)")
            return (True, self._fits(name, check, out["value"])) if out["found"] else (False, None)
        thread = self._state_thread(name)
        found, raw = self.j.get_state(thread, name)
        value = self._fits(name, check, raw) if found else None
        self._finish_wait(p, {"found": found, "value": raw})
        self.tracer.note(f"thread.{name} → {short(raw, 60) if found else '(default)'}")
        return found, value

    def _fits(self, name: str, check, raw) -> Any:
        try:
            return check.check(raw)
        except ValidationError as e:
            t = self.thread
            raise StateMismatch(
                f"thread `{t}` holds a value of state `{name}` that no longer fits its type ({e}). Clear it with "
                f"`gmd threads clear {t} --state {name}` or set a new one (`PUT /threads/{t}/state/{name}`, "
                f"`set_thread_state`), then resume the run") from None

    def state_write(self, name: str, value: Any) -> None:
        p = self._prepare("state", f"thread.{name}", {"write": value})
        if p["done"]:
            self._replay(p, shown="written")
            return
        thread = self._state_thread(name)
        self.j.set_state(thread, name, value, run_id=self.run_id, step=p["step"])
        self._finish_wait(p, {"written": True})
        self.tracer.note(f"thread.{name} = {short(value, 60)}")

    def decide_call(self, value: Any) -> tuple:
        """An agent's call of a tool marked `approval`, decided by a person: a `human.approve` step (the current
        step ids are under the call; see `nested`) whose rejection goes back to the model rather than failing
        the run. A person rejecting at the console is asked why."""
        return self._decide("human.approve", value, ask_reason=True)

    def call_approved(self, sub: int) -> bool:
        """Was the current agent step's tool call `sub` approved (so it may have started running)?"""
        row = self.j.get_step(self.run_id, f"{self._cur()}.{sub}.0")
        return row is not None and row["status"] == "ok" and bool((loads(row["output"]) or {}).get("approved"))

    def _decide(self, name: str, value: Any, edit=None, ask_reason: bool = False) -> tuple:
        """A person's decision on `value`: (approved, reason, edited), journaled, replayed, or waited for.
        `edited` is NO_EDIT unless a `human.review` reviewer sent back a changed value (checked against
        `edit`). The step's input keeps the type an edit must fit, so `gmd resume --edit` and the APIs can
        check an edit before the run continues (see `check_edit`)."""
        review = name == "human.review"
        p = self._prepare("human", name, {"value": value, "type": edit.spec if edit else None} if review
                          else {"value": value})
        if p["done"]:
            out = loads(p["row"]["output"])
            edited = out["value"] if out.get("edited") else NO_EDIT
            self._replay(p, shown="edited" if edited is not NO_EDIT else "approved" if out["approved"] else "rejected")
            return bool(out["approved"]), out.get("reason"), edited

        inner, row = self.inner, p["row"]
        reason, edited = None, NO_EDIT
        scripted = inner.script.decide(name, value) if inner.script is not None else MISSING
        if scripted is not MISSING:
            (approved, reason), source = scripted, SOURCE
        elif inner.auto_yes:
            approved, source = True, "auto (--yes)"
        elif row is not None and row["status"] == "pending" and self.decision is not None:
            approved, source = self.decision, self.decision_source
            reason = None if approved else self.reason
            if approved and review and self.edit is not NO_EDIT and p["step"] == self.edit_step:
                if edit is None:            # check_edit refuses this before the run continues
                    raise RuntimeFlowError("this value cannot be edited")
                edited = edit.check(self.edit)
        else:
            answer = None
            if inner.interactive:
                with self._prompt_lock:     # one question at a time, even from parallel branches
                    try:
                        answer = inner.ask_person(value, ask_reason=review or ask_reason,
                                                  edit=edit if review else None)
                    except NoOneThere:      # stdin claimed a console but gave no answer (e.g. NUL on Windows)
                        inner.interactive = False
            if answer is None:              # nobody to ask: wait for a decision from resume / the API
                self.j.pend(self.run_id, p["step"], "human", name, self._flow(), p["hash"], p["input"])
                raise Suspended(self.run_id, p["step"], value, kind="review" if review else "approval")
            (approved, reason, edited), source = answer, "prompt"

        out = {"approved": approved, "source": source}
        if reason:
            out["reason"] = reason
        if edited is not NO_EDIT:
            out["edited"], out["value"] = True, edited
        self.j.record(self.run_id, p["step"], "human", name, self._flow(), p["hash"], p["input"], out)
        what = "edited" if edited is not NO_EDIT else "approved" if approved else "rejected"
        self.tracer.note(f"{name} → {what} · {source}" + (f" · {reason}" if reason else ""))
        return approved, reason, edited

    # ------------------------------------------------------------------ recorder (used by LiveEffects)
    def _cur(self) -> str:
        return self._tl.cur

    def load_checkpoint(self) -> Optional[dict]:
        return self.j.load_checkpoint(self.run_id, self._cur())

    def save_checkpoint(self, messages: list, rounds: int, spent: Optional[dict] = None) -> None:
        self.j.save_checkpoint(self.run_id, self._cur(), messages, rounds, spent)
        self.check_cancelled()              # a cancel stops an agent between its model turns

    def lookup_tool(self, call_id: str) -> Optional[dict]:
        """A tool call this agent step already made (found by the model's tool-call id)."""
        row = self.j.find_sub(self.run_id, self._cur(), call_id)
        if row is None:
            return None
        import json
        return {"status": row["status"], "sub": row["sub"],
                "block": json.loads(row["result"]) if row.get("result") else None}

    def tool_started(self, name: str, call_id: str, args: dict) -> int:
        existing = self.j.find_sub(self.run_id, self._cur(), call_id)
        sub = existing["sub"] if existing else self.j.next_sub(self.run_id, self._cur())
        self.j.add_sub(self.run_id, self._cur(), sub, name, call_id, args)
        return sub

    def tool_finished(self, sub: int, ok: bool, block: dict, ms: int) -> None:
        self.j.finish_sub(self.run_id, self._cur(), sub, ok, block, ms)
