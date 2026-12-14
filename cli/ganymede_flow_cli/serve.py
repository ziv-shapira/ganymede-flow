"""The service behind `gmd serve`: start runs, answer approvals, receive webhooks, fire schedules.

HTTP is a thin layer on top (httpapi.py); everything with a rule lives here so it can be tested directly.

What a caller can and cannot do
  * start a flow with arguments            -> same type checking, price checks and budgets as the CLI
  * approve / reject a pending human step  -> ONLY a yes/no recorded against that one step. It cannot change
    arguments, prompts, tools or capabilities: replay re-checks every step's input hash, so a resumed run
    can only continue the program that was started. Every decision records who made it.
  * resume a run that errored or was interrupted
Nothing here ever prompts on the console: a server has no one at the keyboard.

Several servers can share one journal (PostgreSQL). A run is taken to work on with the journal's `claim_run`, a
compare-and-set, so an approval, an answer, an event or a timer reaching two servers continues the run once; the
loser answers 409 run_busy (or, for timers and events, leaves it to the winner). While a run is queued or running
here, its lease is renewed (ganymede_flow/leases.py); a server whose runs' leases ran out has died, and any server
marks those runs interrupted (and resumes them, with resume_interrupted) in `adopt_orphans`.
"""
from __future__ import annotations

import difflib
import hashlib
import hmac
import json
import os
import queue
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from ganymede_flow import leases
from ganymede_flow import nodes as N
from ganymede_flow.checker import Checker
from ganymede_flow.doctor import flow_files
from ganymede_flow.effects import NO_EDIT
from ganymede_flow.errors import InvalidEdit
from ganymede_flow.estimate import missing_prices
from ganymede_flow.journal import ThreadError, check_thread_id, loads, new_run_id
from ganymede_flow.journal_store import JournalStore
from ganymede_flow.modules import Unit, compile_file, compile_stored
from ganymede_flow.project import Manifest, ServeConfig, tool_base_dirs
from ganymede_flow.runner import (RunOptions, StateError, awaiting, cancel_run, check_answer, check_edit,
                                  check_state_value, deliver_event, execute_run, require_thread, resume_run)
from ganymede_flow.trace import Tracer
from ganymede_flow.typeops import TypeEnv, ValidationError, variants_from_json
from ganymede_flow.values import to_jsonable

from .notify import Notifier, check_url

ACTIVE_STATUSES = ("queued", "running", "suspended")
THREAD_SWEEP_SECONDS = 600     # how often `gmd serve` forgets threads idle past [run] thread_ttl
SIGNATURE_TOLERANCE = 300     # seconds a timestamped webhook may be off from the server's clock, either way


class ServiceError(Exception):
    """An error with an HTTP-shaped status, a stable machine-readable code, and a message for humans."""

    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


@dataclass
class _Entry:
    path: Path
    unit: Unit                                        # the file with its imports, checked

    @property
    def program(self) -> Optional[N.Program]:
        return self.unit.program

    @property
    def chk(self) -> Optional[Checker]:
        return self.unit.chk

    @property
    def errors(self) -> list:                         # error messages; a file with any is not served
        return [d.message if d.pos.file in ("", self.unit.main) else f"{d.pos.file}: {d.message}"
                for d in self.unit.errors]


_MISSING = object()


def _field(value, path: str):
    """`a.b.0.c` in a JSON value (a number indexes a list), or _MISSING."""
    for part in path.split("."):
        if isinstance(value, dict) and part in value:
            value = value[part]
        elif isinstance(value, list) and part.isdigit() and int(part) < len(value):
            value = value[int(part)]
        else:
            return _MISSING
    return value


def _iso(ts: Optional[float]) -> Optional[str]:
    return None if ts is None else datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="seconds")


class Service:
    def __init__(self, root: Path, journal: JournalStore, manifest: Optional[Manifest], *,
                 provider_factory: Callable, parse_fn: Optional[Callable] = None, host_settings=None,
                 config: Optional[ServeConfig] = None, clock: Callable = time.time, log: Optional[Callable] = None):
        self.root = Path(root).resolve()
        self.journal, self.manifest = journal, manifest
        self.cfg = config or (manifest.serve if manifest else ServeConfig())
        self.provider_factory, self.host_settings, self.clock = provider_factory, host_settings, clock
        self._parse = parse_fn
        self.log = log or (lambda msg: print(msg, file=sys.stderr, flush=True))
        self._catalog: dict = {}
        self._lock = threading.RLock()
        self._active: set = set()
        self._idle = threading.Condition(self._lock)
        self._pool = ThreadPoolExecutor(max_workers=self.cfg.max_concurrent_runs, thread_name_prefix="flow-run")
        self._hooks = {h.name: h for h in self.cfg.hooks}
        self._watchers: dict = {}           # run id -> queues of clients streaming its events (GET /runs/{id}/stream)
        self.notifier = Notifier(self.cfg.notify, self.cfg.public_url, self.log) if self.cfg.notify else None

    # ---------------------------------------------------------------- streaming a run's events
    def watch(self, run_id: str, events: Optional[queue.Queue] = None) -> queue.Queue:
        """A queue that gets the run's events from now on (see ganymede_flow/trace.py), ending with its
        `finished` event. A run that is not being worked on gets one `finished` event at once, from the journal."""
        events = events if events is not None else queue.Queue()
        with self._lock:
            run = self.journal.get_run(run_id)
            if run is None:
                raise ServiceError(404, "unknown_run", f"no run `{run_id}`")
            if run_id in self._active or run["status"] in ("queued", "running"):
                self._watchers.setdefault(run_id, []).append(events)
                return events
        events.put(self._finished_event(run_id))
        return events

    def unwatch(self, run_id: str, events: queue.Queue) -> None:
        with self._lock:
            qs = self._watchers.get(run_id, [])
            if events in qs:
                qs.remove(events)
            if not qs:
                self._watchers.pop(run_id, None)

    def _finished_event(self, run_id: str) -> dict:
        s = self.summary(run_id)
        return {"type": "finished", "run_id": run_id, "status": s["status"], "result": s["result"],
                "message": s["error"] or ""}

    def _publish(self, run_id: str, event: dict) -> None:
        with self._lock:
            qs = list(self._watchers.get(run_id, ()))
            if event.get("type") == "finished":
                self._watchers.pop(run_id, None)       # the stream ends here; a resumed run is a new stream
        for q in qs:
            q.put(event)

    def _tracer(self, run_id: str) -> Tracer:
        return Tracer(enabled=False, listeners=[lambda event: self._publish(run_id, event)])

    # ---------------------------------------------------------------- the flows we serve
    def _scan(self) -> dict:
        """(Re)load every .gmd file under the project root whose content, or an import's, changed; files with
        errors are kept but not served."""
        with self._lock:
            seen = {}
            for path in flow_files(self.root):
                old = self._catalog.get(path)
                if old is not None and old.unit.fresh():
                    seen[path] = old
                    continue
                seen[path] = _Entry(path, compile_file(path, parse=self._parse))
            self._catalog = seen
            return seen

    def _flows(self) -> list:
        out = []
        for entry in self._scan().values():
            if entry.errors:
                continue
            for d in entry.program.decls:
                if isinstance(d, N.FlowDecl) and entry.unit.owns(d):
                    out.append((entry, d))
        return out

    def flows(self) -> dict:
        listed, broken = [], []
        for entry in self._scan().values():
            rel = str(entry.path.relative_to(self.root))
            if entry.errors:
                broken.append({"file": rel, "errors": entry.errors})
                continue
            for d in entry.program.decls:
                if isinstance(d, N.FlowDecl) and entry.unit.owns(d):
                    listed.append({"name": d.name, "file": rel,
                                   "params": [{"name": p.name, "type": " | ".join(v.name for v in p.type)}
                                              for p in d.params],
                                   "budget": d.budget or None})
        return {"flows": listed, "files_with_errors": broken}

    def _find(self, name: str, file: Optional[str] = None):
        candidates = [(e, f) for e, f in self._flows() if f.name == name]
        if file:
            target = (self.root / file).resolve()
            if self.root not in target.parents:
                raise ServiceError(400, "bad_file", "`file` must be inside the project folder")
            candidates = [(e, f) for e, f in candidates if e.path.resolve() == target]
        if not candidates:
            names = sorted({f.name for _, f in self._flows()})
            near = difflib.get_close_matches(name, names, n=1)
            raise ServiceError(404, "unknown_flow", f"no served flow named `{name}`"
                               + (f". Did you mean `{near[0]}`?" if near else f". Served flows: {', '.join(names) or '(none)'}"))
        if len(candidates) > 1:
            raise ServiceError(409, "ambiguous_flow", f"`{name}` is defined in more than one file "
                               f"({', '.join(str(e.path.relative_to(self.root)) for e, _ in candidates)}); "
                               f"say which with `file`")
        return candidates[0]

    # ---------------------------------------------------------------- arguments
    @staticmethod
    def coerce_args(flow: N.FlowDecl, chk: Checker, args) -> dict:
        tenv = TypeEnv(chk.types)
        names = [p.name for p in flow.params]
        if isinstance(args, dict):
            if set(args) != set(names):
                raise ServiceError(400, "bad_args", f"flow `{flow.name}` takes arguments {names}; got {sorted(args)}")
            ordered = [args[n] for n in names]
        elif isinstance(args, list):
            if len(args) != len(names):
                raise ServiceError(400, "bad_args", f"flow `{flow.name}` takes {len(names)} argument(s) {names}, "
                                                    f"got {len(args)}")
            ordered = args
        else:
            raise ServiceError(400, "bad_args", "`args` must be a list (in order) or an object (by name)")
        out = {}
        for p, v in zip(flow.params, ordered):
            if tenv.is_text(p.type):
                if not isinstance(v, str):
                    raise ServiceError(400, "bad_args", f"argument `{p.name}` must be a string")
                out[p.name] = v
                continue
            try:
                out[p.name] = tenv.validate(p.type, v)
            except ValidationError as e:
                raise ServiceError(400, "bad_args", f"argument `{p.name}`: {e}") from None
        return out

    # ---------------------------------------------------------------- starting runs
    def start(self, flow_name: str, args, *, file: Optional[str] = None, trigger: str = "api",
              idempotency_key: Optional[str] = None, thread: Optional[str] = None,
              events: Optional[queue.Queue] = None) -> dict:
        """Queue a run of a flow. With `events`, that queue gets the run's events from its very first one (it is
        watching before the run can start)."""
        entry, flow = self._find(flow_name, file)
        values = self.coerce_args(flow, entry.chk, args)
        try:
            require_thread(entry.chk, flow, thread)
        except ThreadError as e:
            raise ServiceError(400, "bad_thread", str(e)) from None
        m = self.manifest
        absent = missing_prices(entry.chk, m.prices if m else {}, m.models if m else None)
        if absent:
            raise ServiceError(422, "missing_prices", "a budget limits `cost`, but no price is configured for: "
                               + ", ".join(absent) + ' (add [prices."<model>"] with input and output to ganymede.toml)')
        with self._lock:
            if idempotency_key:
                existing = self.journal.get_key(idempotency_key)
                if existing:
                    if events is not None:
                        self.watch(existing, events)
                    return {**self.summary(existing), "duplicate": True}
            run_id = new_run_id()
            base = tool_base_dirs(m, entry.path, self.root)
            if thread is not None and m is not None and m.thread_ttl:    # forgotten before a new run sees it
                self.journal.expire_threads(m.thread_ttl, thread=thread)
            self.journal.create_run(run_id, flow.name, values, entry.unit.stored, str(entry.path), base, trigger=trigger,
                                    language=m.language if m else "1", thread=thread)
            self.journal.set_status(run_id, "queued")
            if idempotency_key:
                self.journal.claim_key(idempotency_key, run_id)
            if events is not None:
                self._watchers.setdefault(run_id, []).append(events)
            self._submit(run_id, lambda: self._run_new(run_id, entry, flow, values, base))
        return self.summary(run_id)

    def _opts(self, **extra) -> RunOptions:
        m = self.manifest
        return RunOptions(interactive=False, models=m.models if m else None, prices=m.prices if m else None,
                          host=self.host_settings, capabilities=m.capabilities if m else None,
                          **(m.run_limits if m else {}), **extra)

    def _run_new(self, run_id, entry, flow, values, base) -> None:
        execute_run(self.journal, run_id, entry.chk, flow, values, self.provider_factory(), self._tracer(run_id),
                    base, self._opts())

    def _loader(self, source: str) -> Checker:
        unit = compile_stored(source, parse=self._parse)
        if unit.errors:
            raise RuntimeError("the stored source has errors; this run cannot be resumed: "
                               + "; ".join(d.message for d in unit.errors))
        return unit.chk

    def _run_resume(self, run_id, decision, who, rerun, reason=None, edit=NO_EDIT, answer=NO_EDIT) -> None:
        resume_run(self.journal, run_id, self._loader, self.provider_factory(),
                   self._tracer(run_id),
                   self._opts(decision=decision, decision_source=who, rerun=rerun, reason=reason, edit=edit,
                              answer=answer))

    def _claim(self, run_id: str, from_statuses: tuple) -> None:
        """Queue the run here, unless another server got to it first (409 run_busy)."""
        if not self.journal.claim_run(run_id, from_statuses, "queued"):
            status = self.journal.run_owner(run_id)[0]
            raise ServiceError(409, "run_busy", f"run `{run_id}` is `{status}`: another server is working on it, "
                                                f"or has just answered it; try again in a moment")

    def _submit(self, run_id: str, fn: Callable) -> None:
        held = leases.kept(self.journal)            # the run is queued here: keep it ours until it is done
        held.__enter__()
        with self._lock:
            self._active.add(run_id)

        def job():
            try:
                fn()
            except BaseException as e:  # noqa: BLE001  (a worker thread must never die silently)
                self.log(f"run {run_id} failed unexpectedly: {type(e).__name__}: {e}")
                try:
                    self.journal.set_status(run_id, "error", error=f"{type(e).__name__}: {e}")
                except Exception:  # noqa: BLE001
                    pass
            finally:
                held.__exit__(None, None, None)
                self._announce(run_id)                       # while the run is still ours, so a quick answer waits
                with self._idle:
                    self._active.discard(run_id)
                    self._idle.notify_all()
                    left = run_id in self._watchers          # it stopped without its `finished` event
                if left:
                    try:
                        self._publish(run_id, self._finished_event(run_id))
                    except Exception:  # noqa: BLE001
                        self._publish(run_id, {"type": "finished", "run_id": run_id, "status": "error",
                                               "result": None, "message": "the run stopped unexpectedly"})
        try:
            self._pool.submit(job)
        except BaseException:               # shutting down: the run stays queued, and resumable once its lease ends
            held.__exit__(None, None, None)
            with self._idle:
                self._active.discard(run_id)
                self._idle.notify_all()
            raise

    def _announce(self, run_id: str) -> None:
        """Tell the `[[serve.notify]]` destinations that a run which has just stopped is waiting. Never raises:
        a message is a courtesy, and the run is already safely in the journal."""
        if self.notifier is None:
            return
        try:
            s = self.summary(run_id)
            if s["status"] == "suspended" and s.get("awaiting"):
                self.notifier.suspended(s)
        except Exception as e:  # noqa: BLE001
            self.log(f"notifying about run {run_id} failed: {type(e).__name__}")

    # ---------------------------------------------------------------- reading runs
    def summary(self, run_id: str) -> dict:
        run = self.journal.get_run(run_id)
        if run is None:
            raise ServiceError(404, "unknown_run", f"no run `{run_id}`")
        out = {"run_id": run_id, "flow": run["flow"], "status": run["status"], "trigger": run.get("trigger"),
               "file": run["file_path"], "created": _iso(run["created"]), "updated": _iso(run["updated"]),
               "args": to_jsonable(loads(run["args"])),
               "result": to_jsonable(loads(run["result"])) if run["result"] else None,
               "error": run["error"], "thread": run.get("thread")}
        if run["status"] == "suspended":
            a = awaiting(self.journal, run_id)
            if a:
                out["awaiting"] = self._awaiting_json(a, run)
        return out

    def _awaiting_json(self, a: dict, run: dict) -> dict:
        """`awaiting` as the HTTP API gives it: a timed wait's end as ISO time, and a question's answer type as
        the JSON Schema an answer must fit."""
        out = {"step": a["step"], "kind": a["kind"], "asking": to_jsonable(a["asking"])}
        if a.get("until") is not None:
            out["until"] = _iso(a["until"])
        if a["kind"] == "input" and a.get("type"):
            try:                            # the run's own types: an answer may be a record it declares
                out["schema"] = self._loader(run["source"]).tenv.schema(variants_from_json(a["type"]))
            except (ValidationError, KeyError, RuntimeError):
                pass
        return out

    def approver_view(self, run_id: str, *, waiting: bool = True) -> dict:
        """What the approver token may see of a run: its flow, status and times, and the value it is waiting on,
        but not its arguments, result, error or steps. With `waiting`, only a run waiting for a person (an
        approval, a review or a `human.ask` answer) is shown at all, and any other run, existing or not, is the
        same 404."""
        run = self.journal.get_run(run_id)
        if run is None:
            raise ServiceError(404, "unknown_run", f"no run `{run_id}` is waiting for an approval")
        full = self.summary(run_id)
        out = {k: full[k] for k in ("run_id", "flow", "status", "created", "updated")}
        if full.get("awaiting", {}).get("kind") in ("approval", "review", "input"):    # a person's decision
            out["awaiting"] = full["awaiting"]
        elif waiting:
            raise ServiceError(404, "unknown_run", f"no run `{run_id}` is waiting for an approval")
        return out

    def get_run(self, run_id: str) -> dict:
        out = self.summary(run_id)
        out["steps"] = [{"step": r["step"], "kind": r["kind"], "name": r["name"], "status": r["status"],
                         "tokens_in": r["tokens_in"], "tokens_out": r["tokens_out"], "cost_micro_usd": r["cost"],
                         "duration_ms": r["duration_ms"], "sub": r["sub"],
                         "error": r["error"] if r["status"] in ("error", "breach", "caught") else None}
                        for r in self.journal.steps(run_id)]
        return out

    def list_runs(self, status: Optional[str] = None, limit: int = 50, thread: Optional[str] = None) -> list:
        return [{"run_id": r["run_id"], "flow": r["flow"], "status": r["status"], "trigger": r["trigger"],
                 "created": _iso(r["created"]), "updated": _iso(r["updated"]), "thread": r["thread"]}
                for r in self.journal.list_runs(status, max(1, min(int(limit), 500)), thread)]

    # ---------------------------------------------------------------- threads (`memory N per thread`, `state`)
    def threads(self) -> list:
        return [{**t, "last": _iso(t["last"]) if t["last"] else None} for t in self.journal.list_threads()]

    def thread(self, thread: str, agent: Optional[str] = None) -> dict:
        rows = self.journal.thread_exchanges(thread, agent)
        states = self.journal.thread_state(thread)
        if not rows and not states and not self.journal.list_runs(limit=1, thread=thread):
            raise ServiceError(404, "unknown_thread", f"no thread `{thread}`")
        return {"thread": thread,
                "memory": [{"agent": e["agent"], "run_id": e["run_id"], "question": e["question"],
                            "answer": e["answer"], "at": _iso(e["ts"])} for e in rows],
                "state": [{"name": s["name"], "value": s["value"], "run_id": s["run_id"], "source": s["source"],
                           "at": _iso(s["ts"])} for s in states]}

    def set_thread_state(self, thread: str, name: str, value, who: str = "http:admin") -> dict:
        """Set a thread's value of a `state`, checked against the type the served files declare for it."""
        try:
            check_thread_id(thread)
        except ThreadError as e:
            raise ServiceError(400, "bad_thread", str(e)) from None
        try:
            stored = check_state_value((e.chk for e in self._scan().values() if not e.errors), name, value)
        except StateError as e:
            if e.code == "unknown_state":
                raise ServiceError(404, "unknown_state", e.message) from None
            raise ServiceError(400, "bad_state", e.message) from None
        self.journal.set_state(thread, name, stored, source=who)
        return {"thread": thread, "name": name, "value": stored}

    def clear_thread(self, thread: str, agent: Optional[str] = None, state: Optional[str] = None) -> dict:
        return {"thread": thread, "forgotten": sum(self.journal.clear_thread(thread, agent, state))}

    # ---------------------------------------------------------------- approvals and resumes
    def approve(self, run_id: str, approved: bool, who: str, reason: Optional[str] = None, edit=NO_EDIT) -> dict:
        if self.journal.get_run(run_id) is None:
            raise ServiceError(404, "unknown_run", f"no run `{run_id}`")
        with self._lock:
            if run_id in self._active:
                raise ServiceError(409, "run_busy", "this run is being worked on right now; try again in a moment")
            run = self.journal.get_run(run_id)
            if run["status"] != "suspended" or not any(
                    s["name"] in ("human.approve", "human.review") for s in self.journal.pending_steps(run_id)):
                raise ServiceError(409, "not_awaiting_approval",
                                   f"run `{run_id}` is `{run['status']}`, not waiting for an approval")
            self.journal.refuse_unsealed(run_id)     # now, so a refused run keeps waiting (500 journal_key)
            if edit is not NO_EDIT:         # checked now, so a bad edit is a 400 and the run keeps waiting
                try:
                    check_edit(self.journal, run_id, self._loader(run["source"]), edit)
                except InvalidEdit as e:
                    raise ServiceError(400, "invalid_edit", str(e)) from None
            self._claim(run_id, ("suspended",))
            self._submit(run_id, lambda: self._run_resume(run_id, bool(approved), f"http:{who}", False,
                                                          None if approved else reason, edit))
        return self.summary(run_id)

    def resume(self, run_id: str, who: str, rerun: bool = False) -> dict:
        if self.journal.get_run(run_id) is None:
            raise ServiceError(404, "unknown_run", f"no run `{run_id}`")
        with self._lock:
            if run_id in self._active:
                raise ServiceError(409, "run_busy", "this run is being worked on right now")
            status = self.journal.get_run(run_id)["status"]
            if status not in ("error", "interrupted"):
                raise ServiceError(409, "not_resumable", f"run `{run_id}` is `{status}`; only `error` and "
                                   f"`interrupted` runs can be resumed (use approve for `suspended`)")
            self.journal.refuse_unsealed(run_id)
            self._claim(run_id, ("error", "interrupted"))
            self._submit(run_id, lambda: self._run_resume(run_id, None, f"http:{who}", rerun))
        return self.summary(run_id)

    def answer(self, run_id: str, value, who: str) -> dict:
        """Answer the `human.ask` a run waits at; checked first, so a bad answer is a 400 and the run keeps waiting."""
        if self.journal.get_run(run_id) is None:
            raise ServiceError(404, "unknown_run", f"no run `{run_id}`")
        with self._lock:
            if run_id in self._active:
                raise ServiceError(409, "run_busy", "this run is being worked on right now; try again in a moment")
            run = self.journal.get_run(run_id)
            if run["status"] != "suspended":
                raise ServiceError(409, "not_awaiting_answer", f"run `{run_id}` is `{run['status']}`, not waiting "
                                                               f"for an answer")
            self.journal.refuse_unsealed(run_id)
            try:
                check_answer(self.journal, run_id, self._loader(run["source"]), value)
            except InvalidEdit as e:
                if "not waiting" in str(e):
                    raise ServiceError(409, "not_awaiting_answer", str(e)) from None
                raise ServiceError(400, "invalid_answer", str(e)) from None
            self._claim(run_id, ("suspended",))
            self._submit(run_id, lambda: self._run_resume(run_id, None, f"http:{who}", False, answer=value))
        return self.summary(run_id)

    def send_event(self, run_id: str, name: str, value, *, idempotency_key: Optional[str] = None,
                   flow: Optional[str] = None, who: str = "http:event") -> dict:
        """Send an event to a run; if it waits for it, it continues in the background. With `idempotency_key`, a
        key already used sends nothing again (`duplicate`); with `flow`, only a run of that flow takes it."""
        run = self.journal.get_run(run_id)
        if run is None or (flow is not None and run["flow"] != flow):
            raise ServiceError(404, "unknown_run", f"no run `{run_id}`" + (f" of flow `{flow}`" if flow else ""))
        with self._lock:
            if idempotency_key:
                done = self.journal.get_key(idempotency_key)
                if done:
                    return {**self.summary(done), "delivered": False, "duplicate": True}
            run = self.journal.get_run(run_id)
            if run["status"] in ("done", "failed", "cancelled"):
                raise ServiceError(409, "run_ended", f"run `{run_id}` is `{run['status']}`, so it takes no events")
            try:
                waiting = deliver_event(self.journal, run_id, self._loader(run["source"]), name, value)
            except InvalidEdit as e:
                raise ServiceError(400, "bad_event", str(e)) from None
            if idempotency_key:
                self.journal.claim_key(idempotency_key, run_id)
            if waiting and run_id not in self._active and self.journal.claim_run(run_id, ("suspended",), "queued"):
                self._submit(run_id, lambda: self._run_resume(run_id, None, who, False))
        return {**self.summary(run_id), "delivered": waiting}

    def cancel(self, run_id: str) -> dict:
        if self.journal.get_run(run_id) is None:
            raise ServiceError(404, "unknown_run", f"no run `{run_id}`")
        if not cancel_run(self.journal, run_id):
            raise ServiceError(409, "run_ended", f"run `{run_id}` has already ended")
        return self.summary(run_id)

    def wake_due(self, now: Optional[float] = None) -> list:
        """Resume suspended runs whose timed wait has ended (`time.sleep`, an `event.wait` timeout)."""
        woken = []
        for run_id in self.journal.due_runs(time.time() if now is None else now):
            with self._lock:
                if run_id in self._active or not self.journal.claim_run(run_id, ("suspended",), "queued"):
                    continue                    # being worked on, here or by another server that woke it first
                self._submit(run_id, lambda rid=run_id: self._run_resume(rid, None, "timer", False))
                woken.append(run_id)
        return woken

    def expire_threads(self) -> dict:
        """Forget every thread idle for longer than [run] thread_ttl ({} without one): {thread: exchanges and
        state values forgotten}."""
        m = self.manifest
        if m is None or not m.thread_ttl:
            return {}
        gone = self.journal.expire_threads(m.thread_ttl)
        if gone:
            self.log(f"forgot {len(gone)} idle thread(s) (run.thread_ttl)")
        return gone

    def wake_forever(self, stop: threading.Event, interval: float = 1.0,
                     expire_every: float = THREAD_SWEEP_SECONDS) -> None:
        last_sweep = 0.0
        last_adopt = time.monotonic()
        while not stop.wait(interval):
            try:
                self.wake_due()
            except Exception as e:  # noqa: BLE001  (the waker must keep going)
                self.log(f"waking runs failed: {type(e).__name__}: {e}")
            if time.monotonic() - last_adopt >= self.journal.lease_seconds:
                last_adopt = time.monotonic()
                try:
                    adopted = self.adopt_orphans()
                    if adopted:
                        self.log(f"{len(adopted)} run(s) whose process stopped "
                                 f"{'resumed' if self.cfg.resume_interrupted else 'marked interrupted'}: "
                                 f"{', '.join(adopted)}")
                except Exception as e:  # noqa: BLE001
                    self.log(f"looking for runs whose process stopped failed: {type(e).__name__}: {e}")
            if time.monotonic() - last_sweep >= expire_every:
                last_sweep = time.monotonic()
                try:
                    self.expire_threads()
                except Exception as e:  # noqa: BLE001
                    self.log(f"forgetting idle threads failed: {type(e).__name__}: {e}")

    # ---------------------------------------------------------------- webhooks
    @staticmethod
    def sign(secret: str, body: bytes, timestamp: Optional[int] = None) -> str:
        """`sha256=<hex>`: HMAC-SHA256 of `"<timestamp>." + body`, or of the body alone when timestamp is None."""
        message = body if timestamp is None else f"{int(timestamp)}.".encode("ascii") + body
        return "sha256=" + hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest()

    def _verify_hook(self, hook, secret: str, body: bytes, headers: dict) -> Optional[str]:
        """Authenticate a delivery; returns the idempotency key to run it under (None: none available).

        timestamped (default): the signature covers the timestamp and the body, so a captured delivery cannot be
            replayed later (the timestamp must be within SIGNATURE_TOLERANCE) and cannot be replayed now either:
            the signature itself is the idempotency key, so a resend returns the run it already started.
        body: GitHub-style, the body alone is signed, so nothing signed says when it was sent. The signature is
            the idempotency key here too, for good: a body is run once, however often it is resent and whatever
            delivery id comes with it (those headers are not signed). Senders that send the same body twice on
            purpose should sign with the timestamp instead.
        stripe: Stripe's `Stripe-Signature: t=<timestamp>,v1=<hex>[,v1=<hex>...]`, an HMAC-SHA256 of
            `"<t>." + body` with the endpoint's signing secret (`whsec_...`, used as it is). Any `v1` may match:
            while a secret is rolled Stripe signs with both. The timestamp is checked as for `timestamped`. Stripe
            signs each retry of an event anew, so the key is the event's id (`evt_...`, inside the signed body):
            a retried event is sent once."""
        if hook.signature == "stripe":
            return self._verify_stripe(hook, secret, body, headers)
        if hook.signature == "body":
            given = headers.get("x-ganymede-signature") or headers.get("x-hub-signature-256") or ""
            expected = self.sign(secret, body)
            if not hmac.compare_digest(given.encode("utf-8"), expected.encode("utf-8")):
                raise ServiceError(401, "bad_signature", "missing or invalid signature")
            return f"hook:{hook.name}:body:{expected[7:]}"
        stamp = (headers.get("x-ganymede-timestamp") or "").strip()
        if not stamp.isdigit() or len(stamp) > 12:
            raise ServiceError(401, "bad_timestamp", "send X-Ganymede-Timestamp (Unix seconds) and sign "
                                                     "\"<timestamp>.<body>\"; see docs/http-api.md")
        given = headers.get("x-ganymede-signature") or ""
        expected = self.sign(secret, body, int(stamp))
        if not hmac.compare_digest(given.encode("utf-8"), expected.encode("utf-8")):
            raise ServiceError(401, "bad_signature", "missing or invalid signature")
        if abs(self.clock() - int(stamp)) > SIGNATURE_TOLERANCE:        # checked after the signature: only the
            raise ServiceError(401, "bad_timestamp",                     # secret's holder learns about the clock
                               f"the timestamp is more than {SIGNATURE_TOLERANCE}s from the server's clock; "
                               f"a delivery must be signed when it is sent")
        return f"hook:{hook.name}:sig:{expected[7:]}"

    def _verify_stripe(self, hook, secret: str, body: bytes, headers: dict) -> str:
        parts = [p.split("=", 1) for p in (headers.get("stripe-signature") or "").split(",") if "=" in p]
        stamps = [v.strip() for k, v in parts if k.strip() == "t"]
        given = [v.strip() for k, v in parts if k.strip() == "v1"]
        if len(stamps) != 1 or not stamps[0].isdigit() or len(stamps[0]) > 12 or not given:
            raise ServiceError(401, "bad_signature", "send Stripe-Signature as Stripe does: t=<timestamp>,v1=<signature>")
        expected = self.sign(secret, body, int(stamps[0]))[7:]
        if not any(hmac.compare_digest(g.encode("utf-8"), expected.encode("utf-8")) for g in given):
            raise ServiceError(401, "bad_signature", "missing or invalid signature")
        if abs(self.clock() - int(stamps[0])) > SIGNATURE_TOLERANCE:
            raise ServiceError(401, "bad_timestamp",
                               f"the timestamp is more than {SIGNATURE_TOLERANCE}s from the server's clock; "
                               f"a delivery must be signed when it is sent")
        try:
            event_id = json.loads(body.decode("utf-8")).get("id")
        except (ValueError, UnicodeDecodeError, AttributeError):
            event_id = None
        if isinstance(event_id, str) and event_id:
            return f"hook:{hook.name}:stripe:{event_id}"
        return f"hook:{hook.name}:sig:{expected}"

    def trigger_hook(self, name: str, body: bytes, headers: dict) -> dict:
        """`headers` has lower-cased names. The body is authenticated before anything is parsed."""
        hook = self._hooks.get(name)
        if hook is None:
            raise ServiceError(404, "unknown_hook", f"no hook named `{name}`")
        secret = os.environ.get(hook.secret_env, "")
        if not secret:
            raise ServiceError(500, "hook_misconfigured", f"the secret for hook `{name}` is not set on the server")
        idempotency_key = self._verify_hook(hook, secret, body, headers)
        try:
            text = body.decode("utf-8")
        except UnicodeDecodeError:
            raise ServiceError(400, "bad_body", "the body must be UTF-8") from None
        if hook.event is not None:
            return self._hook_event(hook, text, idempotency_key)
        entry, flow = self._find(hook.flow, hook.file)
        tenv = TypeEnv(entry.chk.types)
        if len(flow.params) == 1 and tenv.is_text(flow.params[0].type):
            args: Any = [text]                           # the whole body is the single Text argument
        else:
            try:
                args = json.loads(text)
            except ValueError:
                raise ServiceError(400, "bad_body", f"flow `{flow.name}` takes {len(flow.params)} arguments, so "
                                   f"the body must be a JSON object keyed by parameter name") from None
        return self.start(hook.flow, args, file=hook.file, trigger=f"hook:{name}", idempotency_key=idempotency_key)

    def _hook_event(self, hook, text: str, idempotency_key: Optional[str]) -> dict:
        """A hook with `event`: the JSON body names the run (`run_field`) and holds the value (`value_field`)."""
        try:
            body = json.loads(text)
        except ValueError:
            raise ServiceError(400, "bad_body", f"hook `{hook.name}` sends an event, so the body must be "
                                                f"JSON") from None
        run_id = _field(body, hook.run_field)
        if not isinstance(run_id, str) or not run_id:
            raise ServiceError(400, "bad_body", f"the body has no run id (a string) at `{hook.run_field}`")
        value = body if hook.value_field is None else _field(body, hook.value_field)
        if value is _MISSING:
            raise ServiceError(400, "bad_body", f"the body has nothing at `{hook.value_field}`")
        return self.send_event(run_id, hook.event, value, idempotency_key=idempotency_key, flow=hook.flow,
                               who=f"hook:{hook.name}")

    # ---------------------------------------------------------------- lifecycle
    def validate(self) -> list:
        """Problems that should stop the server from starting."""
        problems = []
        for h in self.cfg.hooks:
            if not os.environ.get(h.secret_env):
                problems.append(f"hook `{h.name}`: environment variable {h.secret_env} (its signing secret) is not set")
            if h.event is not None:
                problems += self._check_event_hook(h)
                continue
            try:
                entry, flow = self._find(h.flow, h.file)
                require_thread(entry.chk, flow, None)
            except ServiceError as e:
                problems.append(f"hook `{h.name}`: {e.message}")
            except ThreadError as e:
                problems.append(f"hook `{h.name}`: hooks start runs without a thread; {e}")
        for n in self.cfg.notify:
            value = os.environ.get(n.url_env, "")
            if not value:
                problems.append(f"notify `{n.name}`: environment variable {n.url_env} (the URL to post to) is not set")
            elif (why := check_url(value)) is not None:
                problems.append(f"notify `{n.name}`: the URL in {n.url_env} {why}")
            if n.secret_env and not os.environ.get(n.secret_env):
                problems.append(f"notify `{n.name}`: environment variable {n.secret_env} (its signing secret) is not set")
            if n.flow is not None:
                try:
                    self._find(n.flow)
                except ServiceError as e:
                    problems.append(f"notify `{n.name}`: {e.message}")
            if not self.cfg.public_url and any(k in n.on for k in ("approval", "review", "input")):
                self.log(f"notify `{n.name}`: no `public_url` under [serve], so messages carry no approval link")
        for sc in self.cfg.schedules:
            try:
                entry, flow = self._find(sc.flow, sc.file)
                self.coerce_args(flow, entry.chk, sc.args)
                require_thread(entry.chk, flow, None)
            except ServiceError as e:
                problems.append(f"schedule `{sc.name}`: {e.message}")
            except ThreadError as e:
                problems.append(f"schedule `{sc.name}`: schedules start runs without a thread; {e}")
        return problems

    def _check_event_hook(self, h) -> list:
        """An event hook's event must be declared where its runs could come from: its flow's file, or any served
        file when it names no flow."""
        if h.flow is not None:
            try:
                entries = [self._find(h.flow, h.file)[0]]
            except ServiceError as e:
                return [f"hook `{h.name}`: {e.message}"]
        else:
            entries = [e for e in self._scan().values() if not e.errors]
        if not any(h.event in e.chk.events for e in entries):
            if h.flow is None:
                return [f"hook `{h.name}`: no served file declares event `{h.event}`"]
            return [f"hook `{h.name}`: flow `{h.flow}`'s file does not declare event `{h.event}`"]
        return []

    def recover(self) -> list:
        """At start: runs a crash left queued or running become `interrupted`; optionally resume them. Runs another
        server is still working on (its lease has not run out) are left alone; `adopt_orphans` takes them later if
        that server has died."""
        return self.adopt_orphans(own=True)

    def adopt_orphans(self, own: bool = False) -> list:
        """Mark queued or running runs whose owner's lease has run out `interrupted`, and resume them here with
        resume_interrupted. Each is claimed first, so of several servers doing this at once, one resumes it."""
        ids = self.journal.mark_orphans(own=own)
        if ids and self.cfg.resume_interrupted:
            for run_id in ids:
                with self._lock:
                    if run_id in self._active or not self.journal.claim_run(run_id, ("interrupted",), "queued"):
                        continue
                    self._submit(run_id, lambda rid=run_id: self._run_resume(rid, None, "recovery", False))
        return ids

    def wait_idle(self, timeout: float = 30.0) -> bool:
        deadline = time.monotonic() + timeout
        with self._idle:
            while self._active:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._idle.wait(remaining)
        return True

    def shutdown(self, grace: float = 10.0) -> None:
        """Stop accepting work, give running runs `grace` seconds, then mark what is left `interrupted`."""
        self._pool.shutdown(wait=False, cancel_futures=True)
        if not self.wait_idle(grace):
            self.log(f"{len(self._active)} run(s) still working after {grace:g}s; they stay resumable")
        if self.notifier is not None:
            self.notifier.wait(5.0)               # a message about a run that just suspended should get out
            self.notifier.shutdown()
        self.journal.mark_orphans()           # ours (and any whose owner died): resumable, and ours no more


# ====================================================================== schedules
class Scheduler:
    """Fires `[[serve.schedules]]`. No catch-up: if the server was down at the scheduled time, that firing is
    simply skipped (a restart must never trigger a burst of paid runs). A schedule whose previous run is still
    queued, running or waiting for approval is skipped rather than piled on."""

    def __init__(self, service: Service, schedules: list, clock: Callable = time.time):
        self.service, self.schedules, self.clock = service, list(schedules), clock
        self.next_due: dict = {sc.name: self._next(sc, clock()) for sc in self.schedules}
        self.last_run: dict = {}
        self.skipped: list = []
        self.errors: list = []

    @staticmethod
    def _next(sc, now: float) -> float:
        if sc.every_ms is not None:
            return now + sc.every_ms / 1000
        hour, minute = (int(x) for x in sc.at.split(":"))
        local = datetime.fromtimestamp(now).replace(hour=hour, minute=minute, second=0, microsecond=0)
        if local.timestamp() <= now:
            local += timedelta(days=1)
        return local.timestamp()

    def tick(self, now: Optional[float] = None) -> list:
        now = self.clock() if now is None else now
        fired = []
        for sc in self.schedules:
            if now < self.next_due[sc.name]:
                continue
            self.next_due[sc.name] = self._next(sc, now)         # always move on, even if this firing is skipped
            prev = self.last_run.get(sc.name)
            if prev and self.service.journal.get_run(prev)["status"] in ACTIVE_STATUSES:
                self.skipped.append((sc.name, now, "previous run still active"))
                continue
            try:
                self.last_run[sc.name] = self.service.start(sc.flow, sc.args, file=sc.file,
                                                            trigger=f"schedule:{sc.name}")["run_id"]
                fired.append(sc.name)
            except ServiceError as e:
                self.errors.append((sc.name, now, e.message))
                self.service.log(f"schedule `{sc.name}` could not start: {e.message}")
        return fired

    def run_forever(self, stop: threading.Event) -> None:
        while not stop.wait(1.0):
            self.tick()
