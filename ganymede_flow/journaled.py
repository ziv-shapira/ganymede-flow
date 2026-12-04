"""JournaledEffects: wraps LiveEffects so every effect is recorded, and replayed on resume.

The only source of nondeterminism in a Ganymede program is an effect (agent call, tool call,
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

from .effects import NO_EDIT, Effects, LiveEffects, NoOneThere, declined_message, review_verdict
from .errors import (AmbiguousEffect, BudgetExceeded, FlowFail, RecordedFailure, ReplayMismatch, RuntimeFlowError,
                     Suspended, failure_of)
from .journal import Journal, digest, loads
from .trace import Tracer


class JournaledEffects(Effects):
    def __init__(self, inner: LiveEffects, journal: Journal, run_id: str, tracer: Tracer, *,
                 rerun: bool = False, decision: Optional[bool] = None, decision_source: str = "resume flag",
                 reason: Optional[str] = None, edit: Any = NO_EDIT, edit_step: Optional[str] = None):
        self.inner, self.j, self.run_id, self.tracer = inner, journal, run_id, tracer
        self.rerun = rerun                  # allow re-executing tool calls that may have run already
        self.decision = decision            # True/False from `resume --approve/--reject`, else None
        self.decision_source = decision_source   # who decided, recorded with the decision (audit)
        self.reason = reason                # why, for a rejection (recorded; `human.review` returns it)
        self.edit = edit                    # a reviewer's changed value (JSON) from resume, already checked...
        self.edit_step = edit_step          # ...for this pending review step (other pending steps just get `decision`)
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

    def budget_scope(self, label: str, budget):
        return self.inner.budget_scope(label, budget)

    # ------------------------------------------------------------------ helpers
    def _flow(self) -> str:
        stack = getattr(self.interp, "flow_stack", None)
        return stack[-1].name if stack else ""

    def _prepare(self, kind: str, name: str, input_value: Any) -> dict:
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

    def _decide(self, name: str, value: Any, edit=None) -> tuple:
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
        if inner.auto_yes:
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
                        answer = inner.ask_person(value, ask_reason=review, edit=edit if review else None)
                    except NoOneThere:      # stdin claimed a console but gave no answer (e.g. NUL on Windows)
                        inner.interactive = False
            if answer is None:              # nobody to ask: wait for a decision from resume / the API
                self.j.pend(self.run_id, p["step"], "human", name, self._flow(), p["hash"], p["input"])
                raise Suspended(self.run_id, p["step"], value)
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

    def lookup_tool(self, call_id: str) -> Optional[dict]:
        """A tool call this agent step already made (found by the model's tool-call id)."""
        row = self.j.find_sub(self.run_id, self._cur(), call_id)
        if row is None:
            return None
        import json
        return {"status": row["status"], "block": json.loads(row["result"]) if row.get("result") else None}

    def tool_started(self, name: str, call_id: str, args: dict) -> int:
        existing = self.j.find_sub(self.run_id, self._cur(), call_id)
        sub = existing["sub"] if existing else self.j.next_sub(self.run_id, self._cur())
        self.j.add_sub(self.run_id, self._cur(), sub, name, call_id, args)
        return sub

    def tool_finished(self, sub: int, ok: bool, block: dict, ms: int) -> None:
        self.j.finish_sub(self.run_id, self._cur(), sub, ok, block, ms)
