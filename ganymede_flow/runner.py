"""Run lifecycle: start a run, execute it against the journal, resume it later.

Resuming re-parses the source the run was *started with* (stored in the journal), so editing
the .gmd file mid-run can never corrupt a replay.
"""
from __future__ import annotations

import dataclasses
import difflib
import json
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Optional

from . import leases, telemetry
from .budget import BudgetMeter
from .effects import NO_EDIT, LiveEffects
from .host import HostSettings, make_bridge
from .errors import (AmbiguousEffect, BudgetConfigError, BudgetExceeded, Cancelled, GanymedeError, FlowFail,
                     InvalidEdit, LeaseLost, ProviderError, ReplayMismatch, RunBusy, Suspended, ValidationFailure)
from .typeops import EditType, ValidationError, variants_to_json
from .interp import Interpreter
from .journal import FINAL, LIVE, ThreadError, check_thread_id, loads, new_run_id
from .journal_store import JournalStore
from .project import LANGUAGE_DEFAULT, LANGUAGE_VERSIONS
from .trace import Tracer
from .values import to_jsonable

EXIT_OK, EXIT_FAIL, EXIT_INVALID, EXIT_PROVIDER, EXIT_RUNTIME, EXIT_REPLAY, EXIT_BUDGET, EXIT_SUSPENDED = (
    0, 2, 3, 4, 5, 6, 7, 10)
EXIT_CANCELLED = 11

# Runs executing in this process: run id -> their LiveEffects, so a cancel can stop their tool workers.
_RUNNING: dict = {}
_RUNNING_LOCK = threading.Lock()


@dataclass
class RunOptions:
    auto_yes: bool = False
    model: Optional[str] = None
    interactive: Optional[bool] = None
    input_fn: Callable = input
    rerun: bool = False                 # re-execute steps interrupted mid-effect
    decision: Optional[bool] = None     # resume --approve (True) / --reject (False)
    decision_source: Optional[str] = None   # who made that decision, recorded in the journal
    reason: Optional[str] = None        # why, for a rejection: `human.review` hands it to the flow
    edit: Any = NO_EDIT                 # a reviewer's changed value for a pending `human.review` (approves it)
    edit_is_text: bool = False          # `edit` is text as typed (`gmd resume --edit`): plain for Text, else JSON
    edit_step: Optional[str] = None     # the review step the edit was checked against (set by resume_run)
    models: Optional[dict] = None       # model aliases from ganymede.toml
    prices: Optional[dict] = None       # model id -> Price, from ganymede.toml [prices]
    max_tokens: Optional[int] = None    # from ganymede.toml [run]; None = built-in default
    max_rounds: Optional[int] = None
    max_retries: Optional[int] = None
    max_parallel: Optional[int] = None  # `par` branches / `par for` items at once; None = built-in default (8)
    host: Optional[HostSettings] = None  # how tools run; None = in this process (tests, debugging)
    capabilities: Optional[dict] = None  # ganymede.toml [capabilities]: made-up kind -> the fs/net/shell grants it gets
    language: str = LANGUAGE_DEFAULT    # the source's language version (ganymede.toml [project] language)
    thread: Optional[str] = None        # start the run in this thread (`memory N per thread`); ignored on resume
    answer: Any = NO_EDIT               # an answer for a pending `human.ask`
    answer_is_text: bool = False        # `answer` is text as typed (`gmd resume --answer`): plain for Text, else JSON
    answer_step: Optional[str] = None   # the step the answer was checked against (set by resume_run)
    thread_ttl: Optional[float] = None  # [run] thread_ttl in seconds: a run starting in a thread idle longer forgets it
    trigger: str = "cli"                # what started the run, as the journal records it
    script: Any = None                  # an eval case's scripted answers (evalscript.Script)


@dataclass
class Outcome:
    run_id: str
    status: str                         # done | suspended | failed | error | interrupted
    exit_code: int
    result: Any = None
    message: str = ""
    replayed: int = 0
    step: Optional[str] = None          # for suspended runs: the step it waits at
    value: Any = None                   # ... what it is asking about
    kind: Optional[str] = None          # ... approval | review | input | event | time
    until: Optional[float] = None       # ... when its earliest timed wait ends (Unix time), if it has one


def start_run(journal: JournalStore, chk, flow, args: dict, source: str, file_path, base_dirs,
              provider, tracer: Tracer, opts: RunOptions) -> Outcome:
    require_thread(chk, flow, opts.thread)
    if opts.thread is not None and opts.thread_ttl:     # an idle thread is forgotten before a new run sees it
        journal.expire_threads(opts.thread_ttl, thread=opts.thread)
    run_id = new_run_id()
    journal.create_run(run_id, flow.name, args, source, str(file_path) if file_path else None, base_dirs,
                       trigger=opts.trigger, language=opts.language, thread=opts.thread)
    tracer.header(f"▷ {run_id}")
    return execute_run(journal, run_id, chk, flow, args, provider, tracer, base_dirs, opts)


def require_thread(chk, flow, thread: Optional[str]) -> None:
    """Refuse, before a run is created, a thread id that cannot be used, or a missing one when the flow may call
    a `memory N per thread` agent or use a `state ... per thread`: without a thread there is nowhere to keep, or
    find, what it remembers."""
    check_thread_id(thread)
    if thread is None:
        how = (f"pass --thread ID (Python: thread=, HTTP: \"thread\"), the same id for every run that should share "
               f"what it remembers")
        agent = chk.memory_agent_in(flow.body, per_thread=True)
        if agent is not None:
            raise ThreadError(f"flow `{flow.name}` may call agent `{agent}`, which has `memory ... per thread`, so "
                              f"it needs a thread: {how}")
        state = chk.state_in(flow.body)
        if state is not None:
            raise ThreadError(f"flow `{flow.name}` may use `thread.{state}`, a state kept per thread, so it needs "
                              f"a thread: {how}")


class StateError(GanymedeError):
    """A thread state value set from outside was refused: `code` is unknown_state (no such `state` is declared)
    or bad_state (the value does not fit its type)."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


def check_state_value(checkers, name: str, value: Any) -> Any:
    """A value for state `name` set from outside (`set_thread_state`, `PUT /threads/{id}/state/{name}`), checked
    against every declaration of it in `checkers` (the project's checked files), as plain JSON data to store."""
    checkers = list(checkers)
    decls = [(chk, chk.states[name]) for chk in checkers if name in chk.states]
    if not decls:
        names = sorted({n for chk in checkers for n in chk.states})
        near = difflib.get_close_matches(name, names, n=1)
        raise StateError("unknown_state", f"no `state {name}` is declared"
                         + (f"; did you mean `{near[0]}`?" if near else f"; states: {', '.join(names) or '(none)'}"))
    out, seen = None, set()
    for chk, decl in decls:
        if id(decl) in seen:
            continue
        seen.add(id(decl))
        try:
            out = to_jsonable(EditType(chk.tenv, variants_to_json(decl.type)).check(value))
        except ValidationError as e:
            raise StateError("bad_state", f"state `{name}`: {e}") from None
    return out


def resume_run(journal: JournalStore, run_id: str, loader: Callable, provider, tracer: Tracer,
               opts: RunOptions) -> Outcome:
    """`loader(source) -> checker` re-parses and checks the pinned source."""
    run = journal.get_run(run_id)
    if run is None:
        return Outcome(run_id, "error", EXIT_RUNTIME, message=f"no such run `{run_id}`")
    status = run["status"]
    if status == "done":
        return Outcome(run_id, "done", EXIT_OK, loads(run["result"]), "already finished")
    if status == "failed":
        return Outcome(run_id, "failed", EXIT_FAIL,
                       message=f"run failed on a `fail` statement or a human rejection ({run['error']}); "
                               f"start a new run instead")
    if status == "cancelled":
        return Outcome(run_id, "cancelled", EXIT_CANCELLED, message="run was cancelled; start a new run instead")
    if run["trigger"] == "eval":            # its scripted answers are gone: resumed, it would call the real tools
        return Outcome(run_id, "error", EXIT_RUNTIME,
                       message=f"run `{run_id}` was started by an eval, so it cannot be resumed; run the eval again")
    language = run["language"]
    if language not in LANGUAGE_VERSIONS:
        return Outcome(run_id, "error", EXIT_RUNTIME,
                       message=f"run `{run_id}` was started by ganymede-flow {run['engine_version']} on language version "
                               f"{language}, which this version cannot run (it supports "
                               f"{', '.join(LANGUAGE_VERSIONS)}). Resume it with a ganymede-flow that supports "
                               f"language version {language}.")
    journal.refuse_unsealed(run_id)          # with a key: nothing plain is replayed (security finding 14)
    chk = loader(run["source"])
    if opts.edit is not NO_EDIT:            # refused here, before anything runs, so the run keeps waiting
        edit, step = check_edit(journal, run_id, chk, opts.edit, opts.edit_is_text)
        opts = dataclasses.replace(opts, edit=edit, edit_is_text=False, edit_step=step, decision=True)
    if opts.answer is not NO_EDIT:
        answer, step = check_answer(journal, run_id, chk, opts.answer, opts.answer_is_text)
        opts = dataclasses.replace(opts, answer=answer, answer_is_text=False, answer_step=step)
    claim_for_resume(journal, run_id)       # last: a run refused above keeps waiting, untouched
    tracer.header(f"▷ {run_id} (resuming)")
    flow = chk.callables[run["flow"]]
    args = loads(run["args"])
    if hasattr(provider, "skip"):           # scripted providers: replayed steps already used their responses
        for row in journal.steps(run_id):                       # includes partially-finished agent calls
            if row["sub"] == 0 and row["kind"] == "agent":
                provider.skip(row["name"], row["rounds"] or 0,
                              *([loads(row["input"])] if row.get("input") else []))
    return execute_run(journal, run_id, chk, flow, args, provider, tracer, json.loads(run["base_dirs"]), opts)


RESUMABLE = ("suspended", "error", "interrupted", "queued", "running")


def claim_for_resume(journal: JournalStore, run_id: str) -> None:
    """Make the run this process's to work on, in one step no other process can interleave with, or raise
    RunBusy. A queued or running run can be taken only when no one alive owns it (no owner, or a lease that ran
    out), or when it is a run `gmd serve` in this process queued. So two processes resuming the same run (two
    approvals reaching two servers, two timers waking it) cannot both continue it."""
    if journal.claim_run(run_id, RESUMABLE, "running"):
        return
    status, owner, lease_until = journal.run_owner(run_id)
    if status in LIVE:
        left = max(0, int((lease_until or 0) - time.time()) + 1)
        who = "this process" if owner == journal.owner else (owner or "another process")
        raise RunBusy(f"run `{run_id}` is `{status}` and being worked on by {who}; if that process has stopped, "
                      f"it can be resumed once its lease runs out (in about {left}s)")
    raise RunBusy(f"run `{run_id}` is `{status}` and cannot be resumed")


def check_edit(journal: JournalStore, run_id: str, chk, edit: Any, as_text: bool = False) -> tuple:
    """A reviewer's edit for the `human.review` a suspended run is waiting on, as JSON (or as typed, with
    `as_text`): (the edit as JSON, the review step) if it fits the reviewed value's type, limits included. Otherwise
    InvalidEdit, and nothing about the run changes."""
    run = journal.get_run(run_id)
    # `gmd serve` marks the run "queued" between accepting the answer and resuming it
    pending = journal.pending_step(run_id) if run is not None and run["status"] in ("suspended", "queued") else None
    if pending is None:
        raise InvalidEdit(f"run `{run_id}` is not waiting for a review, so there is nothing to edit")
    if pending["name"] != "human.review":
        raise InvalidEdit(f"run `{run_id}` is waiting on `{pending['name']}`, which takes yes or no; only "
                          f"`human.review` accepts an edited value")
    spec = (loads(pending["input"]) or {}).get("type")
    if not spec:
        raise InvalidEdit("the value under review cannot be edited: its type is not known before run time "
                          "(review a value with a declared type, e.g. `let d: Draft = ...`)")
    et = EditType(chk.tenv, spec)
    try:
        raw = et.from_text(edit) if as_text else edit
        et.check(raw)
    except ValidationError as e:
        raise InvalidEdit(f"the edit does not fit the reviewed value's type: {e}") from None
    return raw, pending["step"]


def check_answer(journal: JournalStore, run_id: str, chk, answer: Any, as_text: bool = False) -> tuple:
    """An answer for the `human.ask` a suspended run waits at: (the answer as JSON, its step) if it fits the
    question's type, limits included. Otherwise InvalidEdit, and nothing about the run changes."""
    run = journal.get_run(run_id)
    asks = [s for s in journal.pending_steps(run_id) if s["name"] == "human.ask"] \
        if run is not None and run["status"] in ("suspended", "queued") else []
    if not asks:
        raise InvalidEdit(f"run `{run_id}` is not waiting for an answer (`human.ask`)")
    pending = asks[0]
    et = EditType(chk.tenv, (loads(pending["input"]) or {}).get("type"))
    try:
        raw = et.from_text(answer) if as_text else answer
        et.check(raw)
    except ValidationError as e:
        raise InvalidEdit(f"the answer does not fit the question's type: {e}") from None
    return raw, pending["step"]


WAIT_KINDS = {"human.approve": "approval", "human.review": "review", "human.ask": "input",
              "event.wait": "event", "time.sleep": "time"}


def awaiting(journal: JournalStore, run_id: str) -> Optional[dict]:
    """What a suspended run waits for, from its first waiting step: {"step", "kind", "asking"}, plus "until"
    (Unix time) for a timed wait and "type" (the answer's type, as JSON) for `human.ask`. None if nothing."""
    steps = journal.pending_steps(run_id)
    if not steps:
        return None
    s = steps[0]
    kind = WAIT_KINDS.get(s["name"], "approval")
    data = loads(s["input"]) or {}
    out = {"step": s["step"], "kind": kind,
           "asking": data.get("question") if kind == "input"
           else {"event": data.get("event"), **({"show": data["show"]} if "show" in data else {})} if kind == "event"
           else None if kind == "time" else data.get("value")}
    if kind in ("event", "time"):
        out["until"] = (loads(s["output"]) or {}).get("until")
    if kind == "input":
        out["type"] = data.get("type")
    return out


def waiting_for(journal: JournalStore, run_id: str, kind: str, name: Optional[str] = None) -> bool:
    """Is the run suspended at a step of `kind` (an `event.wait` for event `name`, with kind "event")?"""
    for s in journal.pending_steps(run_id):
        if s["kind"] == kind and (name is None or (loads(s["input"]) or {}).get("event") == name):
            return True
    return False


def deliver_event(journal: JournalStore, run_id: str, chk, name: str, value: Any) -> bool:
    """Send event `name` to a run whose source is checked as `chk`. The value must fit the event's declared type
    (else InvalidEdit, nothing kept). Kept until an `event.wait` takes it; returns whether the run is waiting
    for it now, in which case the caller resumes it."""
    run = journal.get_run(run_id)
    if run is None:
        raise InvalidEdit(f"no run `{run_id}`")
    if run["status"] in FINAL:
        raise InvalidEdit(f"run `{run_id}` is `{run['status']}`, so it takes no more events")
    decl = chk.events.get(name)
    if decl is None:
        known = ", ".join(sorted(chk.events)) or "none"
        raise InvalidEdit(f"run `{run_id}`'s flow declares no event `{name}` (it declares: {known})")
    try:
        EditType(chk.tenv, variants_to_json(decl.type)).check(value)
    except ValidationError as e:
        raise InvalidEdit(f"the value does not fit event `{name}`'s type: {e}") from None
    journal.add_event(run_id, name, value)
    return run["status"] == "suspended" and waiting_for(journal, run_id, "event", name)


def cancel_run(journal: JournalStore, run_id: str) -> bool:
    """Cancel a run for good. One running in this process stops at its next step, and its tool workers are
    stopped now; one running in another process (`gmd serve`) stops at its next step. False if it had ended."""
    if not journal.cancel(run_id):
        return False
    with _RUNNING_LOCK:
        inner = _RUNNING.get(run_id)
    if inner is not None:
        inner.stop_tools()
    return True


def execute_run(journal, run_id, chk, flow, args, provider, tracer, base_dirs, opts) -> Outcome:
    """Run (or replay) a run that already has a row in the journal. Used by the CLI and by `gmd serve`."""
    from .journaled import JournaledEffects

    meter = BudgetMeter(opts.prices)
    limits = {k: v for k, v in (("max_tokens", opts.max_tokens), ("max_rounds", opts.max_rounds),
                                ("max_retries", opts.max_retries)) if v is not None}
    inner = LiveEffects(chk, provider, tracer, auto_yes=opts.auto_yes, base_dirs=base_dirs,
                        model=opts.model, interactive=opts.interactive, input_fn=opts.input_fn,
                        models=opts.models, meter=meter, host=make_bridge(opts.host, base_dirs),
                        capabilities=opts.capabilities, **limits)
    inner.script = opts.script
    fx = JournaledEffects(inner, journal, run_id, tracer, rerun=opts.rerun, decision=opts.decision,
                          decision_source=opts.decision_source or "resume flag", reason=opts.reason,
                          edit=opts.edit, edit_step=opts.edit_step, answer=opts.answer, answer_step=opts.answer_step)
    interp = Interpreter(chk, fx, tracer, **({"max_parallel": opts.max_parallel} if opts.max_parallel else {}))
    fx.interp = interp
    inner.interp = interp                   # runs flows an agent calls as tools
    run = journal.get_run(run_id) or {}
    fx.thread = run.get("thread")
    resumed = bool(journal.steps(run_id))
    journal.set_status(run_id, "running")       # the run is ours: created or claimed by this journal object
    spans = telemetry.attach(tracer)            # OpenTelemetry spans from the run's events, when configured
    tracer.run_started(run_id, flow.name, resumed)
    with _RUNNING_LOCK:
        _RUNNING[run_id] = inner
    try:
        try:
            with leases.kept(journal):          # other processes see the run as taken while it runs here
                outcome = _execute(journal, run_id, interp, inner, fx, run, flow, args)
        finally:
            with _RUNNING_LOCK:
                _RUNNING.pop(run_id, None)
        if outcome.status != "cancelled" and journal.is_cancelled(run_id):     # cancelled while it ran
            outcome = Outcome(run_id, "cancelled", EXIT_CANCELLED, message="run was cancelled", replayed=fx.replayed)
        tracer.run_finished(outcome.status, outcome.result, outcome.message)
    finally:
        if spans is not None:
            spans.detach()
    return outcome


def _execute(journal, run_id, interp, inner, fx, run, flow, args) -> Outcome:
    def out(status, code, **kw):
        return Outcome(run_id, status, code, replayed=fx.replayed, **kw)

    try:
        try:
            fx.check_cancelled()
            if fx.thread is not None:       # what earlier runs of the thread left, as it was when this one started
                inner.load_thread(journal, fx.thread, run.get("thread_upto"))
            result = interp.run_flow(flow, args)
        finally:
            inner.close()                   # tool workers never outlive the run
    except Suspended as s:
        until = journal.next_wake(run_id)
        journal.set_status(run_id, "suspended", error=str(s), wake_at=until)
        return out("suspended", EXIT_SUSPENDED, message=str(s), step=s.step, value=s.value, kind=s.kind, until=until)
    except LeaseLost as e:              # another process has the run now: write nothing, just stop
        return out("interrupted", EXIT_RUNTIME, message=str(e))
    except Cancelled:
        return out("cancelled", EXIT_CANCELLED, message="run was cancelled")
    except FlowFail as e:
        journal.set_status(run_id, "failed", error=e.message)
        return out("failed", EXIT_FAIL, message=e.message)
    except BudgetExceeded as e:         # deterministic (journaled), so the run is over rather than resumable
        journal.set_status(run_id, "failed", error=e.message)
        return out("failed", EXIT_BUDGET, message=f"budget exceeded: {e.message}")
    except BudgetConfigError as e:      # fixable by editing ganymede.toml, so the run stays resumable
        journal.set_status(run_id, "error", error=str(e))
        return out("error", EXIT_RUNTIME, message=f"budget cannot be enforced: {e}")
    except ValidationFailure as e:
        journal.set_status(run_id, "error", error=str(e))
        return out("error", EXIT_INVALID, message=f"{e}\nlast output: {e.output[:400]}")
    except ProviderError as e:
        journal.set_status(run_id, "error", error=str(e))
        return out("error", EXIT_PROVIDER, message=f"provider error: {e}")
    except (AmbiguousEffect, ReplayMismatch) as e:
        journal.set_status(run_id, "error", error=str(e))
        return out("error", EXIT_REPLAY, message=str(e))
    except GanymedeError as e:
        journal.set_status(run_id, "error", error=str(e))
        return out("error", EXIT_RUNTIME, message=f"runtime error: {e}")
    except KeyboardInterrupt:
        journal.set_status(run_id, "interrupted", error="interrupted by user")
        return out("interrupted", 130, message="interrupted")
    journal.set_status(run_id, "done", result=result)
    return out("done", EXIT_OK, result=result)

