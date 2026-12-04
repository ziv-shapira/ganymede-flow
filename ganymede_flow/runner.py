"""Run lifecycle: start a run, execute it against the journal, resume it later.

Resuming re-parses the source the run was *started with* (stored in the journal), so editing
the .gmd file mid-run can never corrupt a replay.
"""
from __future__ import annotations

import dataclasses
import json
from dataclasses import dataclass
from typing import Any, Callable, Optional

from .budget import BudgetMeter
from .effects import NO_EDIT, LiveEffects
from .host import HostSettings, make_bridge
from .errors import (AmbiguousEffect, BudgetConfigError, BudgetExceeded, GanymedeError, FlowFail, InvalidEdit,
                     ProviderError, ReplayMismatch, Suspended, ValidationFailure)
from .typeops import EditType, ValidationError
from .interp import Interpreter
from .journal import Journal, ThreadError, check_thread_id, loads, new_run_id
from .project import LANGUAGE_DEFAULT, LANGUAGE_VERSIONS
from .trace import Tracer

EXIT_OK, EXIT_FAIL, EXIT_INVALID, EXIT_PROVIDER, EXIT_RUNTIME, EXIT_REPLAY, EXIT_BUDGET, EXIT_SUSPENDED = (
    0, 2, 3, 4, 5, 6, 7, 10)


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


@dataclass
class Outcome:
    run_id: str
    status: str                         # done | suspended | failed | error | interrupted
    exit_code: int
    result: Any = None
    message: str = ""
    replayed: int = 0
    step: Optional[str] = None          # for suspended runs: the step awaiting a human
    value: Any = None                   # ... and what it is asking about


def start_run(journal: Journal, chk, flow, args: dict, source: str, file_path, base_dirs,
              provider, tracer: Tracer, opts: RunOptions) -> Outcome:
    require_thread(chk, flow, opts.thread)
    run_id = new_run_id()
    journal.create_run(run_id, flow.name, args, source, str(file_path) if file_path else None, base_dirs,
                       language=opts.language, thread=opts.thread)
    tracer.header(f"▷ {run_id}")
    return execute_run(journal, run_id, chk, flow, args, provider, tracer, base_dirs, opts)


def require_thread(chk, flow, thread: Optional[str]) -> None:
    """Refuse, before a run is created, a thread id that cannot be used, or a missing one when the flow may call
    a `memory N per thread` agent: without a thread there is nowhere to keep, or find, what it remembers."""
    check_thread_id(thread)
    if thread is None:
        agent = chk.memory_agent_in(flow.body, per_thread=True)
        if agent is not None:
            raise ThreadError(f"flow `{flow.name}` may call agent `{agent}`, which has `memory ... per thread`, so "
                              f"it needs a thread: pass --thread ID (Python: thread=, HTTP: \"thread\"), the same "
                              f"id for every run that should share what it remembers")


def resume_run(journal: Journal, run_id: str, loader: Callable, provider, tracer: Tracer,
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
    tracer.header(f"▷ {run_id} (resuming)")
    flow = chk.callables[run["flow"]]
    args = loads(run["args"])
    if hasattr(provider, "skip"):           # scripted providers: replayed steps already used their responses
        for row in journal.steps(run_id):                       # includes partially-finished agent calls
            if row["sub"] == 0 and row["kind"] == "agent":
                provider.skip(row["name"], row["rounds"] or 0)
    return execute_run(journal, run_id, chk, flow, args, provider, tracer, json.loads(run["base_dirs"]), opts)


def check_edit(journal: Journal, run_id: str, chk, edit: Any, as_text: bool = False) -> tuple:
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
    fx = JournaledEffects(inner, journal, run_id, tracer, rerun=opts.rerun, decision=opts.decision,
                          decision_source=opts.decision_source or "resume flag", reason=opts.reason,
                          edit=opts.edit, edit_step=opts.edit_step)
    interp = Interpreter(chk, fx, tracer, **({"max_parallel": opts.max_parallel} if opts.max_parallel else {}))
    fx.interp = interp
    inner.interp = interp                   # runs flows an agent calls as tools
    run = journal.get_run(run_id) or {}
    fx.thread = run.get("thread")
    journal.set_status(run_id, "running")

    def out(status, code, **kw):
        return Outcome(run_id, status, code, replayed=fx.replayed, **kw)

    try:
        try:
            if fx.thread is not None:       # what earlier runs of the thread left, as it was when this one started
                inner.load_thread(journal, fx.thread, run.get("thread_upto"))
            result = interp.run_flow(flow, args)
        finally:
            inner.close()                   # tool workers never outlive the run
    except Suspended as s:
        journal.set_status(run_id, "suspended", error=str(s))
        return out("suspended", EXIT_SUSPENDED, message=str(s), step=s.step, value=s.value)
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

