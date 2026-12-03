"""Run lifecycle: start a run, execute it against the journal, resume it later.

Resuming re-parses the source the run was *started with* (stored in the journal), so editing
the .gmd file mid-run can never corrupt a replay.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Callable, Optional

from .budget import BudgetMeter
from .effects import LiveEffects
from .host import HostSettings, make_bridge
from .errors import (AmbiguousEffect, BudgetConfigError, BudgetExceeded, GanymedeError, FlowFail, ProviderError,
                     ReplayMismatch, Suspended, ValidationFailure)
from .interp import Interpreter
from .journal import Journal, loads, new_run_id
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
    models: Optional[dict] = None       # model aliases from ganymede.toml
    prices: Optional[dict] = None       # model id -> Price, from ganymede.toml [prices]
    max_tokens: Optional[int] = None    # from ganymede.toml [run]; None = built-in default
    max_rounds: Optional[int] = None
    max_retries: Optional[int] = None
    max_parallel: Optional[int] = None  # `par` branches / `par for` items at once; None = built-in default (8)
    host: Optional[HostSettings] = None  # how tools run; None = in this process (tests, debugging)
    language: str = LANGUAGE_DEFAULT    # the source's language version (ganymede.toml [project] language)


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
    run_id = new_run_id()
    journal.create_run(run_id, flow.name, args, source, str(file_path) if file_path else None, base_dirs,
                       language=opts.language)
    tracer.header(f"▷ {run_id}")
    return execute_run(journal, run_id, chk, flow, args, provider, tracer, base_dirs, opts)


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
    chk = loader(run["source"])
    tracer.header(f"▷ {run_id} (resuming)")
    flow = chk.callables[run["flow"]]
    args = loads(run["args"])
    if hasattr(provider, "skip"):           # scripted providers: replayed steps already used their responses
        for row in journal.steps(run_id):                       # includes partially-finished agent calls
            if row["sub"] == 0 and row["kind"] == "agent":
                provider.skip(row["name"], row["rounds"] or 0)
    return execute_run(journal, run_id, chk, flow, args, provider, tracer, json.loads(run["base_dirs"]), opts)


def execute_run(journal, run_id, chk, flow, args, provider, tracer, base_dirs, opts) -> Outcome:
    """Run (or replay) a run that already has a row in the journal. Used by the CLI and by `gmd serve`."""
    from .journaled import JournaledEffects

    meter = BudgetMeter(opts.prices)
    limits = {k: v for k, v in (("max_tokens", opts.max_tokens), ("max_rounds", opts.max_rounds),
                                ("max_retries", opts.max_retries)) if v is not None}
    inner = LiveEffects(chk, provider, tracer, auto_yes=opts.auto_yes, base_dirs=base_dirs,
                        model=opts.model, interactive=opts.interactive, input_fn=opts.input_fn,
                        models=opts.models, meter=meter, host=make_bridge(opts.host, base_dirs), **limits)
    fx = JournaledEffects(inner, journal, run_id, tracer, rerun=opts.rerun, decision=opts.decision,
                          decision_source=opts.decision_source or "resume flag", reason=opts.reason)
    interp = Interpreter(chk, fx, tracer, **({"max_parallel": opts.max_parallel} if opts.max_parallel else {}))
    fx.interp = interp
    journal.set_status(run_id, "running")

    def out(status, code, **kw):
        return Outcome(run_id, status, code, replayed=fx.replayed, **kw)

    try:
        try:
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

