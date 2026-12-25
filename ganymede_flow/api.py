"""Use ganymede-flow from Python, without the command line.

    import ganymede_flow

    with ganymede_flow.load("my-app") as app:                   # a project folder (or a single .gmd file)
        r = app.run("triage", "I was charged twice!")       # same checks, budgets, journal and sandbox as `gmd run`
        if r.suspended:                                     # waiting at human.approve
            print(r.awaiting["asking"])
            r = app.resume(r.run_id, approve=True)
        print(r.status, r.result)                           # result is plain Python data (dicts, lists, strings)

    reply = ganymede_flow.run("my-app", "triage", "I was charged twice!", auto_approve=True)   # one call, value or raise

    for event in app.stream("triage", "I was charged twice!"):      # the run's events as they happen
        if event["type"] == "text":
            print(event["text"], end="")                         # the model's text, as it is written

Nothing here prompts on the console or prints unless you pass `trace=True`; a run that needs a person comes
back `suspended` and you decide when to resume it. Runs are journaled exactly like CLI runs (in the project's
journal by default), so `gmd runs`, `gmd show` and `gmd serve` see them too.
"""
from __future__ import annotations

import copy
import difflib
import json
import os
import queue
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterator, Optional, Union

from . import nodes as N
from .checker import Checker
from .diagnostics import Diagnostic, render
from .doctor import flow_files
from .effects import NO_EDIT
from .errors import GanymedeError, InvalidEdit, RunBusy
from .estimate import EstimateConfig, Estimator, missing_prices
from .host import settings_for
from .journal import ThreadError, check_thread_id, loads
from .journal_backends import open_journal
from .journal_crypto import DEFAULT_KEY_ENV
from .modules import Unit, compile_file, compile_stored
from .parser import parse


def _parse(source: str):
    # looked up on each call, so tests can substitute `api.parse`
    return parse(source)
from .project import Manifest, discover, journal_location, tool_base_dirs
from .providers import MockProvider, build_provider
from .testing import FlowFailed, FlowTester, TestResult  # noqa: F401  (public: ganymede_flow.TestResult, ...)
from .errors import MockError, ToolFailure  # noqa: F401  (public: ganymede_flow.MockError, ganymede_flow.ToolFailure)
from .evals import EvalResult  # noqa: F401  (public: ganymede_flow.EvalResult)
from .runner import (RunOptions, StateError, awaiting, cancel_run, check_state_value, deliver_event, require_thread,
                     resume_run, start_run)
from .trace import Tracer
from .typeops import TypeEnv, ValidationError
from .values import to_jsonable

DEFAULT_JOURNAL = ".ganymede/journal.db"


class GanymedeCheckError(GanymedeError):
    """A .gmd file does not parse or check. `diagnostics` holds every problem; str() shows them like `gmd check`."""

    def __init__(self, path: Path, source: str, diagnostics: list, unit: Optional[Unit] = None):
        self.path, self.source, self.diagnostics = path, source, diagnostics
        errors = [d for d in diagnostics if d.is_error]
        show = unit.render if unit is not None else (lambda d: render(d, source, str(path)))
        super().__init__(f"{path} has {len(errors)} error(s):\n\n" + "\n\n".join(show(d) for d in errors))

    @classmethod
    def of(cls, unit: Unit) -> "GanymedeCheckError":
        return cls(unit.path, unit.source, unit.diagnostics, unit)


class GanymedeUsageError(GanymedeError):
    """The call itself is wrong: an unknown flow, bad arguments, no model configured, a missing price."""


class RunFailed(GanymedeError):
    """Raised by `ganymede_flow.run(...)` and `RunResult.value()` when a run did not finish with a result."""

    def __init__(self, result: "RunResult"):
        super().__init__(f"run {result.run_id} ended `{result.status}`: {result.message or 'no details'}")
        self.result = result


@dataclass
class RunResult:
    run_id: str
    status: str                       # done | suspended | failed | error | interrupted | cancelled
    result: Any = None                # plain Python data when status == "done"
    message: str = ""                 # why it stopped, when it did not finish
    awaiting: Optional[dict] = None   # {"step": "1", "kind": "approval", "asking": ...} when suspended
    replayed: int = 0                 # steps answered from the journal instead of being run again

    @property
    def done(self) -> bool:
        return self.status == "done"

    @property
    def suspended(self) -> bool:
        return self.status == "suspended"

    def value(self) -> Any:
        """The result, or RunFailed if the run did not finish (a suspended run did not finish either)."""
        if not self.done:
            raise RunFailed(self)
        return self.result


class Project:
    """A ganymede-flow project (a folder with .gmd files and usually a ganymede.toml) or a single .gmd file.

    Model access, in order: `provider` (any object with the provider interface), `mock` (a dict or the path of
    a JSON script, as for --mock), `api_key`, else the ANTHROPIC_API_KEY environment variable.

    Journal: `journal` (a SQLite file, ":memory:", or `tinydb:FILE`), else the GANYMEDE_JOURNAL environment variable,
    else `journal` in ganymede.toml, else .ganymede/journal.db.
    """

    def __init__(self, path: Union[str, os.PathLike] = ".", *, api_key: Optional[str] = None, provider=None,
                 mock: Union[None, str, os.PathLike, dict] = None, journal: Union[None, str, os.PathLike] = None,
                 model: Optional[str] = None, trace: Union[bool, Any] = False):
        target = Path(path).resolve()
        if not target.exists():
            raise FileNotFoundError(f"no such project or file: {target}")
        self.single_file = target if target.is_file() else None
        folder = target.parent if self.single_file else target
        self.manifest: Optional[Manifest] = discover(folder)
        self.root = self.manifest.root if self.manifest else folder
        self._api_key, self._provider, self._model = api_key, provider, model
        self._mock = self._load_mock(mock)
        self._trace = trace
        # journal=, else GANYMEDE_JOURNAL, else ganymede.toml, else the default; a tinydb: location stays a string
        jp = journal_location(journal, self.manifest, self.root / DEFAULT_JOURNAL)
        env = self.manifest.journal_key_env if self.manifest else DEFAULT_KEY_ENV
        self.journal = open_journal(jp, os.environ.get(env) or None, env)    # encrypted when that variable is set
        self._files: dict = {}

    # ---------------------------------------------------------------- lifecycle
    def close(self) -> None:
        self.journal.close()

    def __enter__(self) -> "Project":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # ---------------------------------------------------------------- loading
    @staticmethod
    def _load_mock(mock):
        if mock is None or isinstance(mock, dict):
            return mock
        with open(mock, encoding="utf-8") as f:
            return json.load(f)

    def _paths(self) -> list:
        return [self.single_file] if self.single_file else flow_files(self.root)

    def _file(self, path: Path) -> Unit:
        """The file with its imports, checked; recompiled only when it or something it imports changed."""
        cached = self._files.get(path)
        if cached is not None and cached.fresh():
            return cached
        unit = self._files[path] = compile_file(path, parse=_parse)
        return unit

    def check(self) -> dict:
        """Every .gmd file's diagnostics (errors and warnings), keyed by path. Empty lists mean clean. A file's
        diagnostics include problems in the files it imports (each diagnostic's `pos.file` says which)."""
        return {u.path: u.diagnostics for u in (self._file(p) for p in self._paths())}

    def flows(self) -> list:
        """Names of the flows in files that check cleanly (each flow once, in the file that declares it)."""
        out = []
        for p in self._paths():
            f = self._file(p)
            if f.ok:
                out += [d.name for d in f.program.decls if isinstance(d, N.FlowDecl) and f.owns(d)]
        return out

    def flow_schemas(self) -> list:
        """What each flow takes, for something that calls flows on behalf of others (an MCP server, say): one dict
        per flow in a file that checks cleanly, each flow once: `name`, `file` (relative to the project), `doc`
        (its description, or None), `budget` (its `within`, or None), `params` (a list of `{"name", "schema",
        "doc"}`, where `schema` is the JSON Schema an argument must fit, limits included) and `returns` (the JSON
        Schema of its result)."""
        out = []
        for p in self._paths():
            f = self._file(p)
            if not f.ok:
                continue
            tenv = TypeEnv(f.chk.types)
            for d in f.program.decls:
                if isinstance(d, N.FlowDecl) and f.owns(d):
                    out.append({"name": d.name, "file": self._shown(p), "doc": d.doc, "budget": to_jsonable(d.budget) if d.budget else None,
                                "params": [{"name": q.name, "schema": tenv.schema(q.type), "doc": q.doc} for q in d.params],
                                "returns": tenv.schema(d.ret)})
        return out

    def _find(self, name: str, file, imported: bool = False):
        """The file and declaration of flow `name`. With `imported`, a flow that `file` only imports is found there
        too, so what else that file declares can be used with it."""
        anywhere = imported and file is not None
        paths = self._paths()
        if file is not None:
            target = (self.root / file).resolve()
            paths = [p for p in paths if p.resolve() == target]
            if not paths:
                raise GanymedeUsageError(f"no .gmd file {file} in {self.root}")
        found, broken = [], []
        for p in paths:
            f = self._file(p)
            mine = [] if f.program is None else [d for d in f.program.decls
                                                 if isinstance(d, N.FlowDecl) and d.name == name and (anywhere or f.owns(d))]
            if f.program is None or not f.ok:
                if mine:
                    raise GanymedeCheckError.of(f)
                if f.program is None:
                    broken.append(f)
                continue
            found += [(f, d) for d in mine]
        if not found:
            if len(broken) == 1 and (self.single_file or file):
                raise GanymedeCheckError.of(broken[0])
            names = self.flows()
            near = difflib.get_close_matches(name, names, n=1)
            raise GanymedeUsageError(f"no flow named `{name}`" + (f"; did you mean `{near[0]}`?" if near else
                                 f"; flows here: {', '.join(names) or '(none)'}")
                                 + (f" ({len(broken)} file(s) did not parse; see check())" if broken else ""))
        if len(found) > 1:
            raise GanymedeUsageError(f"`{name}` is defined in more than one file "
                                 f"({', '.join(str(f.path) for f, _ in found)}); pass file=")
        return found[0]

    # ---------------------------------------------------------------- running
    def _args(self, flow: N.FlowDecl, chk: Checker, args: tuple, kwargs: dict) -> dict:
        names = [p.name for p in flow.params]
        if args and kwargs:
            raise GanymedeUsageError("pass the flow's arguments either by position or by name, not both")
        if kwargs:
            if set(kwargs) != set(names):
                raise GanymedeUsageError(f"flow `{flow.name}` takes {names}; got {sorted(kwargs)}")
            ordered = [kwargs[n] for n in names]
        else:
            if len(args) != len(names):
                raise GanymedeUsageError(f"flow `{flow.name}` takes {len(names)} argument(s) {names}, got {len(args)}")
            ordered = list(args)
        tenv, out = TypeEnv(chk.types), {}
        for p, v in zip(flow.params, ordered):
            if tenv.is_text(p.type) and not isinstance(v, str):
                raise GanymedeUsageError(f"argument `{p.name}` must be a str")
            try:
                out[p.name] = tenv.validate(p.type, v)
            except ValidationError as e:
                raise GanymedeUsageError(f"argument `{p.name}`: {e}") from None
        return out

    def _provider_now(self):
        if self._provider is not None:
            return self._provider
        if self._mock is not None:
            return MockProvider(copy.deepcopy(self._mock))       # a fresh script for every run
        provider = build_provider(self.manifest.providers if self.manifest else None, api_key=self._api_key)
        if provider is None:
            raise GanymedeUsageError("no model access: pass api_key=, provider= or mock=, or set ANTHROPIC_API_KEY")
        return provider

    def _tracer(self, on_event=None) -> Tracer:
        listeners = [on_event] if on_event is not None else []
        if self._trace is True:
            return Tracer(stream=sys.stderr, listeners=listeners)
        if self._trace:
            return Tracer(stream=self._trace, listeners=listeners)   # a file-like object to write the trace to
        return Tracer(enabled=False, listeners=listeners)

    def _opts(self, **extra) -> RunOptions:
        m = self.manifest
        return RunOptions(interactive=False, model=self._model, models=m.models if m else None,
                          prices=m.prices if m else None, host=settings_for(m, self.root),
                          language=m.language if m else "1", capabilities=m.capabilities if m else None,
                          thread_ttl=m.thread_ttl if m else None, **(m.run_limits if m else {}), **extra)

    def _result(self, outcome) -> RunResult:
        r = RunResult(outcome.run_id, outcome.status, to_jsonable(outcome.result) if outcome.status == "done" else None,
                      outcome.message, None, outcome.replayed)
        if outcome.status == "suspended":
            r.awaiting = self._awaiting(outcome.run_id)
        return r

    def _awaiting(self, run_id: str) -> Optional[dict]:
        a = awaiting(self.journal, run_id)
        return None if a is None else {k: to_jsonable(v) for k, v in a.items() if k != "type"}

    def stream(self, flow: str, *args, **kwargs) -> Iterator[dict]:
        """Start a run like `run()`, and yield its events as they happen (docs/streaming.md): plain dicts with a
        "type", ending with {"type": "finished", "status", "result", "message"}. Each agent's text arrives in
        pieces ({"type": "text", "agent", "text"}) as the model writes it. A problem `run()` would raise before
        the run starts is raised from the first `next()`. Stopping early does not stop the run: it goes on in
        the background, as it would after `run()`."""
        events: queue.Queue = queue.Queue()
        end = object()
        failure: list = []

        def work():
            try:
                self.run(flow, *args, on_event=events.put, **kwargs)
            except BaseException as e:          # noqa: BLE001 - handed to the caller below
                failure.append(e)
            finally:
                events.put(end)

        worker = threading.Thread(target=work, daemon=True, name=f"ganymede-run-{flow}")
        worker.start()
        while True:
            ev = events.get()
            if ev is end:
                break
            yield ev
        worker.join()
        if failure:
            raise failure[0]

    def run(self, flow: str, *args, file: Optional[str] = None, auto_approve: bool = False,
            thread: Optional[str] = None, on_event: Optional[Callable[[dict], None]] = None,
            **kwargs) -> RunResult:
        """Start a run and carry it as far as it goes: to a result, a failure, or a pause for a person.

        `thread="..."` starts it in a thread: agents with `memory N per thread` remember what they were asked and
        answered in earlier runs with the same thread id (a user or conversation id, say). A flow that may call
        such an agent needs one.

        `on_event=f` calls `f(event)` with each of the run's events as it happens, on the thread that made it
        (see `stream()` and docs/streaming.md); model text is then streamed from the provider."""
        entry, decl = self._find(flow, file)
        values = self._args(decl, entry.chk, args, kwargs)
        m = self.manifest
        absent = missing_prices(entry.chk, m.prices if m else {}, m.models if m else None, self._model)
        if absent:
            raise GanymedeUsageError("a budget limits `cost`, but no price is configured for: " + ", ".join(absent)
                                 + ' (add [prices."<model>"] with input and output to ganymede.toml)')
        try:
            require_thread(entry.chk, decl, thread)
        except ThreadError as e:
            raise GanymedeUsageError(str(e)) from None
        base = tool_base_dirs(m, entry.path, self.root)
        outcome = start_run(self.journal, entry.chk, decl, values, entry.stored, entry.path, base,
                            self._provider_now(), self._tracer(on_event),
                            self._opts(auto_yes=auto_approve, thread=thread))
        return self._result(outcome)

    def resume(self, run_id: str, *, approve: Optional[bool] = None, rerun: bool = False,
               by: str = "python", reason: Optional[str] = None, edit: Any = NO_EDIT,
               answer: Any = NO_EDIT, on_event: Optional[Callable[[dict], None]] = None) -> RunResult:
        """Continue a run: answer its pending approval (approve=True/False, with an optional `reason` for a
        rejection, which `human.review` hands to the flow), or retry one that errored.

        `edit=value` answers a pending `human.review` with a changed value (the flow gets `edited(value)`). The
        value is JSON-shaped (dicts, lists, str, int, float, bool, None) and must fit the reviewed value's type;
        if it does not, GanymedeUsageError is raised and the run keeps waiting. `answer=value` answers a pending
        `human.ask` the same way."""
        run = self.journal.get_run(run_id)
        if run is None:
            raise GanymedeUsageError(f"no run `{run_id}` in {self.journal.path}")
        if reason is not None and not isinstance(reason, str):
            raise GanymedeUsageError("reason must be a str")
        if edit is not NO_EDIT and approve is False:
            raise GanymedeUsageError("edit= approves the review with a changed value; it cannot go with approve=False")
        try:
            outcome = resume_run(self.journal, run_id, lambda source: self._stored(run), self._provider_now(),
                                 self._tracer(on_event),
                                 self._opts(decision=approve, decision_source=f"api:{by}", rerun=rerun, reason=reason,
                                            edit=to_jsonable(edit) if edit is not NO_EDIT else NO_EDIT,
                                            answer=to_jsonable(answer) if answer is not NO_EDIT else NO_EDIT))
        except (InvalidEdit, RunBusy) as e:     # RunBusy: another process is working on the run
            raise GanymedeUsageError(str(e)) from None
        return self._result(outcome)

    def _stored(self, run: dict) -> Checker:
        """The checked source a run started with (it replays that, whatever the files say now)."""
        unit = compile_stored(run["source"], run["file_path"] or None, parse=_parse)
        if unit.errors:
            raise GanymedeCheckError(Path(unit.path or "stored source"), unit.source, unit.errors, unit)
        return unit.chk

    def get(self, run_id: str) -> RunResult:
        """The current state of a run, without running anything."""
        run = self.journal.get_run(run_id)
        if run is None:
            raise GanymedeUsageError(f"no run `{run_id}` in {self.journal.path}")
        r = RunResult(run_id, run["status"], to_jsonable(loads(run["result"])) if run["result"] else None,
                      run["error"] or "")
        if run["status"] == "suspended":
            r.awaiting = self._awaiting(run_id)
        return r

    def signal(self, run_id: str, event: str, value: Any = None) -> RunResult:
        """Send `event` (declared `event NAME: Type` in the run's source) to a run, with a value that fits its type.
        If the run is waiting for it in `event.wait`, it continues now, and the result says how far it got;
        otherwise the event is kept until the run waits for it. GanymedeUsageError if the run has ended, does not
        declare the event, or the value does not fit."""
        run = self.journal.get_run(run_id)
        if run is None:
            raise GanymedeUsageError(f"no run `{run_id}` in {self.journal.path}")
        try:
            waiting = deliver_event(self.journal, run_id, self._stored(run), event, to_jsonable(value))
        except InvalidEdit as e:
            raise GanymedeUsageError(str(e)) from None
        if not waiting:
            return self.get(run_id)
        try:
            return self.resume(run_id)
        except GanymedeUsageError:
            if self.journal.run_owner(run_id)[0] in ("queued", "running"):
                return self.get(run_id)     # another process works on it, and takes the event when it waits
            raise

    def cancel(self, run_id: str) -> RunResult:
        """Cancel a run for good: it stops at its next step (tool workers it runs in this process are stopped at
        once) and can never be resumed. GanymedeUsageError if it had already ended."""
        if self.journal.get_run(run_id) is None:
            raise GanymedeUsageError(f"no run `{run_id}` in {self.journal.path}")
        if not cancel_run(self.journal, run_id):
            raise GanymedeUsageError(f"run `{run_id}` has already ended ({self.journal.get_run(run_id)['status']})")
        return self.get(run_id)

    def test(self, name: Optional[str] = None, *, file: Optional[str] = None) -> list:
        """Run the project's `test` declarations (only those whose name contains `name`, and only `file`'s, if
        given) and return a `TestResult` for each: `name`, `file`, `line`, `passed`, `status`, `message`, `ms`.
        Tests use only their mocks, so no model access is needed and nothing is journaled. A file that declares
        tests but does not check raises GanymedeCheckError."""
        from .testing import run_unit, tests_of
        paths = self._paths()
        if file is not None:
            target = (self.root / file).resolve()
            paths = [p for p in paths if p.resolve() == target]
            if not paths:
                raise GanymedeUsageError(f"no .gmd file {file} in {self.root}")
        out = []
        for p in paths:
            unit = self._file(p)
            if not unit.ok:
                if unit.program is None or tests_of(unit):
                    raise GanymedeCheckError.of(unit)
                continue
            out += run_unit(unit, name=name, file=self._shown(p), **self._test_options(unit))
        return out

    def tester(self, mocks: Optional[dict] = None) -> FlowTester:
        """A FlowTester: runs this project's flows with mocks written in Python (`{"classify": lambda message:
        ..., "human.approve": True}`), for pytest. Nothing is journaled and no model is called."""
        return FlowTester(self, mocks)

    def eval(self, flow: str, cases, *, score: Union[str, list], file: Optional[str] = None,
             budget: Union[None, float, str] = None, baseline: Union[None, str, os.PathLike] = None,
             repeat: int = 1, real: Union[None, str, list] = None) -> "EvalResult":
        """Run `flow` on every case and score each result with the flow `score`, or with each flow of a list of
        them (each returns Float in 0.0..1.0 and gets its parameters by name from the case, plus `result`).
        `cases` is the path of a JSONL file (one JSON object per line) or a list of dicts; each case's keys name
        the flow's parameters. `repeat` runs each case that many times, to see how much its score varies. Every
        run is journaled and uses this project's model access (mock= for a scripted one). `budget` (USD) refuses
        to start if the worst case of all the runs could cost more; `baseline` is an earlier result saved with
        `EvalResult.save`, to compare against (`changes()`). A case's `"$answers"` scripts what people, events and
        tools answer; `real` names the idempotent tools that run for real in such cases. GanymedeUsageError if the
        eval cannot start."""
        from .evals import EvalError
        try:
            return self._eval(flow, cases, score, file, budget, baseline, repeat, real)
        except EvalError as e:
            raise GanymedeUsageError(str(e)) from None

    def _eval(self, flow, cases, score, file, budget, baseline, repeat, real):
        from .evals import (EvalError, check_budget, check_repeat, check_scorers, load_baseline, load_cases,
                            parse_usd, run_eval)
        entry, decl = self._find(flow, file, imported=True)     # scorers may be in a file that imports the flow
        names = [score] if isinstance(score, str) else list(score) if isinstance(score, (list, tuple)) else None
        if names is None or not all(isinstance(n, str) for n in names):
            raise EvalError("score is the name of a scorer flow, or a list of them")
        scorers = []
        for name in names:
            scorer = entry.chk.callables.get(name)
            if not isinstance(scorer, N.FlowDecl):
                raise EvalError(f"no flow named `{name}` in {entry.path.name} to score with"
                                + ("" if file is not None else
                                   " (if another file has the scorers and imports the flow, name it with file=)"))
            scorers.append(scorer)
        check_scorers(scorers)
        check_repeat(repeat)
        if isinstance(cases, (str, os.PathLike)):
            rows = load_cases(cases)
        else:
            rows = list(enumerate(cases, 1))
            if not rows or not all(isinstance(c, dict) for _, c in rows):
                raise EvalError("cases is a JSONL path or a non-empty list of dicts")
        m = self.manifest
        cfg = EstimateConfig(**({**m.run_limits, **m.estimate} if m else {}))
        check_budget(Estimator(entry.chk, cfg, prices=m.prices if m else None, models=m.models if m else None,
                               model_override=self._model), decl, scorers, len(rows),
                     None if budget is None else parse_usd(budget), repeat)
        base = tool_base_dirs(m, entry.path, self.root)
        return run_eval(self.journal, entry.chk, decl, scorers, rows, source=entry.stored, file_path=entry.path,
                        base_dirs=base, provider=self._provider_now, opts=self._opts(), repeat=repeat,
                        real=[real] if isinstance(real, str) else real,
                        baseline=None if baseline is None else load_baseline(baseline))

    def _shown(self, path: Path) -> str:
        try:
            return path.resolve().relative_to(self.root).as_posix()
        except ValueError:
            return str(path)

    def _test_options(self, unit: Unit) -> dict:
        m = self.manifest
        return {"prices": m.prices if m else None, "host": settings_for(m, self.root),
                "base_dirs": tool_base_dirs(m, unit.path, self.root),
                "capabilities": m.capabilities if m else None,
                "max_parallel": (m.run_limits.get("max_parallel") if m else None)}

    def runs(self, status: Optional[str] = None, limit: int = 50, thread: Optional[str] = None) -> list:
        return [{k: r[k] for k in ("run_id", "flow", "status", "trigger", "created", "thread")}
                for r in self.journal.list_runs(status, limit, thread)]

    # ---------------------------------------------------------------- threads (`memory N per thread`, `state`)
    def threads(self) -> list:
        """Every thread in the journal: {thread, runs, exchanges, agents, state, last}, most recently used first
        (`state`: the names of the states it holds)."""
        return self.journal.list_threads()

    def thread_state(self, thread: str) -> dict:
        """The state a thread holds, by name, as plain Python data. A state never written is not listed: it reads
        as its declared default."""
        return {s["name"]: s["value"] for s in self.journal.thread_state(thread)}

    def set_thread_state(self, thread: str, name: str, value: Any) -> None:
        """Set a thread's value of `state name` (before its first run, say), checked against the type the
        project declares for it: GanymedeUsageError if no file declares it, the value does not fit, or the thread
        id is invalid. The value replaces the whole state, as a write in a flow does."""
        try:
            check_thread_id(thread)
            stored = check_state_value((f.chk for f in (self._file(p) for p in self._paths()) if f.ok), name, value)
        except (StateError, ThreadError) as e:
            raise GanymedeUsageError(str(e)) from None
        self.journal.set_state(thread, name, stored, source="python")

    def thread_memory(self, thread: str, agent: Optional[str] = None) -> list:
        """What a thread remembers, oldest first: {agent, run_id, question, answer, ts} (one agent's, with
        `agent`). Each agent is shown only its own last N."""
        return [{k: e[k] for k in ("agent", "run_id", "question", "answer", "ts")}
                for e in self.journal.thread_exchanges(thread, agent)]

    def clear_thread(self, thread: str, agent: Optional[str] = None, *, state: Optional[str] = None) -> int:
        """Forget what a thread remembers, memory and state (only agent `agent`'s memory and state `state`, when
        either is given); returns how many exchanges and state values were deleted. Its runs stay."""
        return sum(self.journal.clear_thread(thread, agent, state))

    def expire_threads(self, idle: Union[None, str, float] = None, *, dry_run: bool = False) -> list:
        """Forget what every thread idle for longer than `idle` remembers, memory and state (a time like "30d", or
        seconds; default:
        ganymede.toml run.thread_ttl) and return their ids; with dry_run=True, only return them. A thread is idle
        when nothing was added to it and no run of it started or changed since, and none of its runs is still
        waiting. Its runs stay."""
        from .budget import wait_seconds
        if idle is None:
            if not (self.manifest and self.manifest.thread_ttl):
                raise GanymedeUsageError('pass idle= ("30d"), or set thread_ttl under [run] in ganymede.toml')
            seconds = self.manifest.thread_ttl
        elif isinstance(idle, str):
            try:
                seconds = wait_seconds(idle)
            except ValueError as e:
                raise GanymedeUsageError(f"idle: {e}") from None
        elif isinstance(idle, (int, float)) and not isinstance(idle, bool) and idle > 0:
            seconds = float(idle)
        else:
            raise GanymedeUsageError("idle is a time like \"30d\", or a positive number of seconds")
        if dry_run:
            return self.journal.idle_threads(seconds)
        return sorted(self.journal.expire_threads(seconds))

    def estimate(self, flow: str, *, file: Optional[str] = None) -> dict:
        """The flow's static worst case (see `gmd estimate`): calls, tokens, cost in USD (None if a model has no
        price) and seconds."""
        entry, decl = self._find(flow, file)
        m = self.manifest
        cfg = EstimateConfig(**({**m.run_limits, **m.estimate} if m else {}))
        e = Estimator(entry.chk, cfg, prices=m.prices if m else None, models=m.models if m else None,
                      model_override=self._model).flow(decl, cap=False)
        return {"calls": e.calls, "input_tokens": e.tin, "output_tokens": e.tout,
                "cost_usd": None if e.cost is None else e.cost / 1_000_000, "seconds": e.ms / 1000}


def load(path: Union[str, os.PathLike] = ".", **kwargs) -> Project:
    """Open a project folder or a single .gmd file. See Project for the options."""
    return Project(path, **kwargs)


def run(path: Union[str, os.PathLike], flow: str, *args, auto_approve: bool = False, **kwargs):
    """Run a flow once and return its result. Raises RunFailed if it does not finish (including when it stops to
    wait for a person and auto_approve is False). Project options (mock=, api_key=, ...) go in kwargs."""
    options = {k: kwargs.pop(k) for k in list(kwargs) if k in ("api_key", "provider", "mock", "journal", "model", "trace")}
    file = kwargs.pop("file", None)
    with Project(path, **options) as project:
        return project.run(flow, *args, file=file, auto_approve=auto_approve, **kwargs).value()
