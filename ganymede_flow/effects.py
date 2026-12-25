"""Effects: every nondeterministic or side-effecting operation goes through here.

The interpreter never calls a model, runs a tool, or asks a human directly. It calls
an `Effects` object. That is the seam where the journal (replay/durability) and the
budget meter will plug in later: wrap an Effects instance and you see every effect.
"""
from __future__ import annotations

import fnmatch
import inspect
from pathlib import Path
import json
import os
import re
import sys
import threading
import time
from contextlib import contextmanager, nullcontext
from typing import Any, Optional

from . import media
from . import nodes as N
from .agentsettings import settings_of
from .budget import BudgetMeter, estimate_input_tokens, strict_limits
from . import prompts
from .checker import covers_kind
from .errors import (AmbiguousEffect, BudgetExceeded, FlowFail, HostError, ProviderError, RuntimeFlowError,
                     ValidationFailure, failure_of)
from .host import make_bridge
from .sandbox import compute_policy, scope_is_a_path
from .providers import ToolCall, Usage
from .trace import Tracer
from .typeops import TypeEnv, ValidationError
from .values import render, short, to_jsonable

MODEL_ALIASES = {"fast": "claude-haiku-5-5", "default": "claude-sonnet-5-5", "large": "claude-opus-5-5"}


class _BadArguments(Exception):
    """A model called an agent or flow with arguments that do not fit its parameters."""


def render_prompt(agent, args: dict) -> str:
    """An agent's prompt for these arguments: its template (prompts.py) with parameters inserted. An image or
    document parameter is not written in: the text says it is attached (see media_blocks)."""
    nodes = agent.template
    if nodes is None:                    # not checked (a hand-built program): parse it now
        nodes = agent.template = prompts.parse(agent.prompt)[0]
    kinds = {p.name: media.media_kind(p.type) for p in agent.params}
    if any(kinds.values()):
        args = {k: media.placeholder(k, kinds[k]) if kinds.get(k) else v for k, v in args.items()}
    try:
        return prompts.render(nodes, args, render)
    except prompts.RenderError as e:
        raise RuntimeFlowError(f"prompt of `{agent.name}`: {e}") from None


def _alias(name: str) -> str:
    """Provider-safe tool name (API names can't contain dots)."""
    return name.replace(".", "__")


def resolve_model(agent, models: dict, override: str | None = None) -> str:
    """The model an agent runs on: --model, else GANYMEDE_MODEL_<ALIAS>, else ganymede.toml [models], else built-in."""
    if override:
        return override
    name = agent.model or "default"
    return os.environ.get(f"GANYMEDE_MODEL_{name.upper()}") or models.get(name, name)


def _resolve_in(root: Path, p: Any) -> Optional[str]:
    """The real location of path `p` relative to `root`, written like a scope ("out/a.txt"), after following
    symbolic links. An absolute path stays absolute; a path that ends up outside `root` comes back absolute so
    that it cannot match a relative scope."""
    raw = str(p)
    real = Path(os.path.realpath(raw if os.path.isabs(raw) else os.path.join(root, raw)))
    root_real = Path(os.path.realpath(root))
    if os.path.isabs(raw):
        return real.as_posix()
    try:
        return real.relative_to(root_real).as_posix()
    except ValueError:
        return real.as_posix()


def _norm_path(p: Any) -> str:
    s = str(p).replace("\\", "/")
    while s.startswith("./"):
        s = s[2:]
    return s


class Effects:
    """Interface. Subclass or wrap to add journaling, budgets, sandboxing..."""

    def call_agent(self, agent, args: dict) -> Any:
        raise NotImplementedError

    def call_tool(self, tool, args: dict, held=None, holder: str = "flow") -> Any:
        """`held` = the caller's capabilities (scopes are enforced against them); None skips the check."""
        raise NotImplementedError

    def human_approve(self, value: Any) -> None:
        raise NotImplementedError

    def human_review(self, value: Any, edit=None) -> tuple:
        """A person's decision as a value: ("approved", None), ("edited", new value) or ("rejected", reason).
        A rejection does not fail the run. `edit` is the typeops.EditType an edit must fit, or None if the
        value cannot be edited."""
        raise NotImplementedError

    def human_ask(self, question: str, answer) -> Any:
        """A person's answer to `question`, a value that fits `answer` (a typeops.EditType)."""
        raise NotImplementedError

    def event_wait(self, name: str, seconds: float, payload, show: Any = None) -> Any:
        """The value of event `name` (checked against `payload`, an EditType), or NO_EVENT once `seconds` pass.
        `show` (plain JSON data, or None) is what the run shows while it waits: `awaiting.asking.show`."""
        raise NotImplementedError

    def time_sleep(self, seconds: float) -> None:
        raise NotImplementedError

    def this_run_id(self) -> str:
        """The id of the run this is part of (`run.id()`): the same for the whole run, its sub-flows and its resumes."""
        raise NotImplementedError

    def state_read(self, name: str, check) -> tuple:
        """The run's thread's value of state `name`: (True, value checked against `check`, an EditType), or
        (False, None) if nothing was written yet (the caller then uses the declared default)."""
        raise NotImplementedError

    def state_write(self, name: str, value: Any) -> None:
        """Replace the thread's value of state `name` with `value` (plain JSON data, already checked)."""
        raise NotImplementedError

    # `par` support: wrappers that need structural step ids (the journal) override these.
    def par_begin(self, n: int) -> Any:
        return None

    def branch(self, token: Any, index: int):
        return nullcontext()

    def budget_scope(self, label: str, budget, sizes: Optional[dict] = None):
        """`sizes`: the lengths of a flow's list arguments, for a budget that grows with them. Context manager enforcing a `within` budget; yields the scope (or None if nothing is enforced)."""
        return nullcontext(None)


class LiveEffects(Effects):
    def __init__(self, checker, provider, tracer: Tracer, *, auto_yes: bool = False,
                 base_dirs=(), model: str | None = None, max_retries: int = 2,
                 max_rounds: int = 8, max_tokens: int = 4096, input_fn=input, interactive=None,
                 models: dict | None = None, meter: BudgetMeter | None = None, host=None,
                 capabilities: dict | None = None):
        self.chk = checker
        self.capabilities = capabilities or {}             # ganymede.toml [capabilities]: made-up kind -> grants
        self.host = host or make_bridge(None, base_dirs)    # how `tool` declarations actually run
        # the folder relative paths are resolved against when checking scopes (the tools' working directory)
        self.root = Path(getattr(getattr(self.host, "s", None), "cwd", None) or os.getcwd())
        self.meter = meter
        self.types = TypeEnv(checker.types)
        self.provider, self.tracer = provider, tracer
        self.auto_yes, self.model_override = auto_yes, model
        self.models = {**MODEL_ALIASES, **(models or {})}      # ganymede.toml [models] overrides the defaults
        self.max_retries, self.max_rounds, self.max_tokens = max_retries, max_rounds, max_tokens
        self.input_fn = input_fn
        self.recorder = None            # set by JournaledEffects: checkpoints + tool-call records
        self._tl = threading.local()    # per-thread last_call (parallel `par` branches)
        self.interactive = sys.stdin.isatty() if interactive is None else interactive
        self.script = None              # an eval case's scripted answers (evalscript.Script), set by the runner
        # what a model may name in a tool call: tools, and agents and flows (when its agent lists them)
        self.tool_alias = {_alias(n): d for n, d in checker.callables.items()
                           if isinstance(d, (N.ToolDecl, N.AgentDecl, N.FlowDecl))}
        self.outer: Effects = self      # what the interpreter calls (JournaledEffects wraps this one)
        self.interp = None              # set by the runner: runs flows an agent calls as tools
        self.memory: dict = {}          # agent name -> its last `memory N` (question, answer) pairs in this run

    # ------------------------------------------------------------------ memory
    def history(self, agent) -> list:
        """The messages an agent with `memory N` sees before its question: earlier questions and answers."""
        out = []
        for question, answer in self.memory.get(agent.name, []):
            out += [{"role": "user", "content": question}, {"role": "assistant", "content": answer}]
        return out

    def exchange(self, agent, args: dict, value: Any) -> tuple:
        """A finished call as it is remembered: (the question as sent, the answer as text)."""
        answer = "(done)" if value is None else value if isinstance(value, str) else render(value)
        return self._render_prompt(agent, args), answer

    def remember(self, agent, args: dict, value: Any) -> None:
        """Keep a finished call's question and answer. Called for live calls and for calls replayed from the
        journal alike, so a resumed run rebuilds the same memory. Both are derived from the step's input and
        output, which is why the journal needs nothing more within a run. (`memory N per thread`: what earlier
        runs of the thread left is loaded first, by `load_thread`.)"""
        if not getattr(agent, "memory", None):
            return
        pairs = self.memory.setdefault(agent.name, [])
        pairs.append(self.exchange(agent, args, value))
        del pairs[:-agent.memory]

    def load_thread(self, journal, thread: str, upto: Optional[int]) -> None:
        """Start every `memory N per thread` agent from its last N exchanges in `thread`, as they stood when the
        run started (`upto`), so a resumed run sees the same."""
        for d in self.chk.callables.values():
            if isinstance(d, N.AgentDecl) and d.memory and d.per_thread:
                self.memory[d.name] = journal.thread_history(thread, d.name, upto, d.memory)

    # ------------------------------------------------------------------ budgets
    def budget_scope(self, label: str, budget, sizes: Optional[dict] = None):
        if self.meter is None or not budget:
            return nullcontext(None)
        return self.meter.scope(label, strict_limits(budget, sizes))

    def par_begin(self, n: int):
        return self.meter.snapshot() if self.meter else None

    @contextmanager
    def branch(self, token, index: int):
        """A `par` branch spends from the same budget scopes as the code that forked it."""
        if self.meter is None or token is None:
            yield
            return
        prev = self.meter.snapshot()
        self.meter.adopt(token)
        try:
            yield
        finally:
            self.meter.adopt(prev)

    # ------------------------------------------------------------------ agents
    @property
    def last_call(self) -> dict:
        """Facts about the most recent agent call on this thread: rounds, usage, cost, time. Set even when the
        call failed, so the journal can record what a breached or failed call had already spent."""
        return getattr(self._tl, "last_call", {})

    def call_agent(self, agent, args: dict) -> Any:
        with self.budget_scope(f"agent `{agent.name}`", agent.budget):
            return self._call_agent(agent, args)

    def _call_agent(self, agent, args: dict) -> Any:
        if agent.prompt is None:
            raise RuntimeFlowError(f"agent `{agent.name}` is a host agent; host agents are not supported yet")
        t0 = time.monotonic()
        text_mode = self.types.is_text(agent.ret)
        unit_mode = self.types.is_unit(agent.ret)
        cfg = settings_of(agent)                 # `with { ... }`; what it leaves out comes from [run]
        max_tokens = cfg.max_tokens or self.max_tokens
        max_rounds = cfg.rounds or self.max_rounds
        max_retries = self.max_retries if cfg.retries is None else cfg.retries
        system = self._system(agent, text_mode or unit_mode, cfg.system)
        tools = self._tool_specs(agent)
        rec, meter = self.recorder, self.meter
        saved = rec.load_checkpoint() if rec else None
        if saved:                        # an interrupted call: continue the conversation where it stopped
            messages, rounds = saved["messages"], saved["rounds"]
            sp = saved.get("spent") or {}
        else:
            question = self._render_prompt(agent, args)
            self.tracer.prompt(agent.name, question)
            attached = self.media_blocks(agent, args)
            content = attached + [{"type": "text", "text": question}] if attached else question
            messages = self.history(agent) + [{"role": "user", "content": content}]
            rounds, sp = 0, {}
        model, retries = self._model(agent), 0
        options = {}                             # passed only when set, so older custom providers keep working
        if cfg.temperature is not None:
            options["temperature"] = cfg.temperature
        if cfg.thinking:
            options["thinking"] = cfg.thinking
        for key in options:
            if not self._provider_takes(key):
                raise ProviderError(f"agent `{agent.name}` sets `{key}`, but the model provider in use does not "
                                    f"accept it (its complete() has no `{key}` parameter)")
        if (meter is None or meter.caching_allowed(model)) and self._provider_takes("cache"):
            options["cache"] = True
        if self._provider_takes("arguments") and "arguments" in self._takes:    # named, not just **kwargs
            options["arguments"] = to_jsonable(args)     # the call's arguments: a mock script matches on them
        on_text = self.tracer.text_listener(agent.name)  # someone streams the run: ask for the text as it comes
        if on_text is not None and self._provider_takes("on_text"):
            options["on_text"] = on_text
        self.tracer.agent_start(agent.name, model)
        usage = Usage(sp.get("in", 0), sp.get("out", 0))
        cost_acc, ms_acc = sp.get("cost", 0), sp.get("ms", 0)
        if saved and meter:              # what the interrupted attempt already spent still counts
            meter.replay(rounds, usage.input_tokens + usage.output_tokens, cost_acc, ms_acc)

        def spent() -> dict:
            return {"in": usage.input_tokens, "out": usage.output_tokens, "cost": cost_acc, "ms": ms_acc}

        # A checkpoint can end with the model's tool-call message whose tools never (fully) ran:
        # execute those calls first instead of asking the model again.
        pending = None
        if saved:
            last = messages[-1]
            if last.get("role") == "assistant" and isinstance(last.get("content"), list):
                pending = [ToolCall(b["id"], b["name"], b.get("input") or {})
                           for b in last["content"] if b.get("type") == "tool_use"] or None

        try:
            while True:
                if pending is not None:
                    calls, pending = pending, None
                else:
                    rounds += 1
                    if rounds > max_rounds:
                        raise RuntimeFlowError(f"agent `{agent.name}` exceeded {max_rounds} model rounds")
                    if meter:
                        meter.preflight(model, estimate_input_tokens(system, messages), max_tokens)
                    t_call = time.monotonic()
                    turn = self.provider.complete(model=model, system=system, messages=messages,
                                                  tools=tools or None, max_tokens=max_tokens, label=agent.name,
                                                  **options)
                    dt = int((time.monotonic() - t_call) * 1000)
                    usage.add(turn.usage)
                    self.tracer.add_usage(turn.usage)
                    ms_acc += dt
                    if meter:
                        u = turn.usage
                        c = meter.record(model, u.input_tokens, u.output_tokens, dt,
                                         getattr(u, "cache_read", 0), getattr(u, "cache_write", 0))
                        if c is not None:
                            cost_acc += c
                            self.tracer.add_cost(c)
                        meter.check_after()
                    calls = turn.tool_calls
                    if calls:
                        messages.append({"role": "assistant", "content": turn.raw_content})
                        if rec:          # BEFORE any tool runs: a crash then never loses the model's decision
                            rec.save_checkpoint(messages, rounds, spent())

                if calls:
                    t_tools, nested_before = time.monotonic(), self._nested_ms()
                    results = [self._tool_result_for_model(agent, tc) for tc in calls]
                    # agents and flows called as tools record their own time: count only the rest here
                    dt = max(0, int((time.monotonic() - t_tools) * 1000) - (self._nested_ms() - nested_before))
                    ms_acc += dt
                    messages.append({"role": "user", "content": results})
                    if rec:
                        rec.save_checkpoint(messages, rounds, spent())
                    if meter:
                        meter.add_time(dt)
                        meter.check_after()
                    continue

                if unit_mode:
                    value = None
                    break
                if text_mode:
                    value = turn.text.strip()
                    break
                try:
                    value = self.types.validate(agent.ret, _extract_json(turn.text))
                    break
                except (ValidationError, ValueError) as e:
                    problem = str(e)
                    if getattr(turn, "stop_reason", None) == "max_tokens":   # what failed is that it never ended
                        problem = (f"it was cut off at max_tokens ({max_tokens}) before it ended; "
                                   f"give a shorter answer")
                    retries += 1
                    if retries > max_retries:
                        raise ValidationFailure(agent.name, problem, turn.text) from None
                    messages.append({"role": "assistant", "content": turn.text or "(empty)"})
                    messages.append({"role": "user", "content":
                                     f"That reply was invalid: {problem}. Reply again with ONLY a JSON value "
                                     f"matching the schema, with no prose and no code fences."})
                    if rec:
                        rec.save_checkpoint(messages, rounds, spent())
        finally:
            self._tl.last_call = {"rounds": rounds, "retries": retries, "usage": usage,
                                  "cost": cost_acc, "ms": ms_acc}

        self.tracer.agent(agent.name, time.monotonic() - t0, usage, value, retries)
        self.remember(agent, args, value)
        return value

    def media_blocks(self, agent, args: dict) -> list:
        """The images and documents an agent's arguments hold, as content blocks sent before its prompt, each
        labelled with its parameter's name. A `path` is read here, and only within the agent's `fs.read`."""
        out = []
        for p in agent.params:
            kind = media.media_kind(p.type)
            if kind is None or p.name not in args:
                continue

            def read(path: str, name=p.name) -> bytes:
                self._may_read(agent, path, name)
                try:
                    return (self.root / path).read_bytes()
                except OSError as e:
                    raise ValueError(f"cannot read {path!r}: {e.strerror or e}") from None

            try:
                out += media.blocks_for(p.name, args[p.name], read, kind)
            except ValueError as e:
                raise RuntimeFlowError(f"agent `{agent.name}`, parameter `{p.name}`: {e}") from None
        return out

    def _may_read(self, agent, path: str, param: str) -> None:
        """An agent is given a file to look at: it needs `fs.read` in its `uses`, and a scoped one must cover the
        file (after following symbolic links), as for a tool's `path`."""
        need = N.Cap("fs.read")
        rel = [g for g in (self.chk.resolve(agent.uses) if agent.uses else []) if covers_kind(g, need)]
        where = f"agent `{agent.name}` was given the file {path!r} in `{param}`"
        if not rel:
            raise RuntimeFlowError(f"{where}, but has no `fs.read` capability: add it to its `uses` (scoped to "
                                   f"where such files are, e.g. `uses [fs.read(\"photos/**\")]`), or pass a `url` "
                                   f"or `data`")
        if any(g.scope is None for g in rel):
            return
        scopes, p = [g.scope for g in rel], _norm_path(path)
        if ".." in p.split("/") or not any(fnmatch.fnmatchcase(p, sc) for sc in scopes):
            raise RuntimeFlowError(f"{where}, which is outside its `fs.read` scope {scopes}")
        real = _resolve_in(self.root, path)
        if real is not None and not any(fnmatch.fnmatchcase(real, sc) for sc in scopes):
            raise RuntimeFlowError(f"{where}, which resolves to {real!r} (through a symbolic link), outside its "
                                   f"`fs.read` scope {scopes}")

    def _provider_takes(self, key: str) -> bool:
        """Does the provider's complete() accept this optional keyword (by name or through **kwargs)?"""
        takes = getattr(self, "_takes", None)
        if takes is None:
            try:
                params = inspect.signature(self.provider.complete).parameters.values()
                takes = self._takes = ({"*"} if any(p.kind is p.VAR_KEYWORD for p in params) else set()) | \
                    {p.name for p in params}
            except (TypeError, ValueError):
                takes = self._takes = set()
        return "*" in takes or key in takes

    def _model(self, agent) -> str:
        return resolve_model(agent, self.models, self.model_override)

    def _render_prompt(self, agent, args: dict) -> str:
        return render_prompt(agent, args)

    def _system(self, agent, plain: bool, own: Optional[str] = None) -> str:
        parts = [own] if own else []             # the agent's `system`, first: the same on every call
        parts.append(f"You are `{agent.name}`, one step in an automated workflow. "
                     f"Do the task described in the user message.")
        if agent.tools:
            parts.append("Use the provided tools when you need to read or change things. "
                         "Never claim to have done something you have not done.")
        if not plain:
            schema = json.dumps(self.types.schema(agent.ret), indent=1)
            parts.append("Your final reply must be ONLY one JSON value (no prose, no markdown fences) "
                         "conforming to this JSON Schema:\n" + schema)
        return "\n\n".join(parts)

    # ------------------------------------------------------------------ tools
    def _tool_specs(self, agent) -> list:
        """What the model is told it may call: tools, and the agents and flows in `tools [...]`, each described by
        the text after its return type (and its parameters by the text after theirs)."""
        specs = []
        for tn in agent.tools:
            t = self.chk.callables.get(tn)
            if not isinstance(t, (N.ToolDecl, N.AgentDecl, N.FlowDecl)):
                continue
            default = (f"Host tool `{t.name}` ({t.host_lang})." if isinstance(t, N.ToolDecl) else
                       f"Ask agent `{t.name}` to do this part of the work; it answers with its result."
                       if isinstance(t, N.AgentDecl) else f"Run the workflow `{t.name}`; it returns its result.")
            props = {}
            for p in t.params:
                s = dict(self.types.schema(p.type))
                if p.doc:
                    s["description"] = p.doc
                props[p.name] = s
            specs.append({
                "name": _alias(t.name),
                "description": t.doc or default,
                "input_schema": {"type": "object", "properties": props, "required": [p.name for p in t.params]},
            })
        return specs

    def _nested_ms(self) -> int:
        """Milliseconds this thread has spent inside agents and flows called as tools (they meter their own)."""
        return getattr(self._tl, "nested_ms", 0)

    def _callee_args(self, decl, raw: dict) -> dict:
        """The arguments a model gave an agent or flow it called, checked against its parameters, limits
        included, as a flow's arguments would be."""
        args = {}
        for p in decl.params:
            if p.name not in raw:
                raise ValidationError(f"missing argument `{p.name}`")
            v = self.types.validate(p.type, raw[p.name])
            args[p.name] = self.interp.conform(v, self.chk.type_set(p.type)) if self.interp else v
        return args

    def _call_callee(self, agent, decl, args: dict) -> Any:
        """An agent or flow the model called as a tool, called as a flow would call it; its steps are journaled
        under this tool call."""
        if isinstance(decl, N.AgentDecl):
            return self.outer.call_agent(decl, args)
        if self.interp is None:
            raise RuntimeFlowError(f"agent `{agent.name}` can call flow `{decl.name}` only inside a run")
        return self.interp.run_flow(decl, args)

    def _tool_result_for_model(self, agent, tc) -> dict:
        tool = self.tool_alias.get(tc.name)
        name = tool.name if tool else tc.name.replace("__", ".")
        callee = isinstance(tool, (N.AgentDecl, N.FlowDecl))
        rec = self.recorder
        asks = isinstance(tool, N.ToolDecl) and tool.approval and tool.name in agent.tools
        if rec:
            prior = rec.lookup_tool(tc.id)
            if prior is not None and prior["block"] is not None:
                return prior["block"]              # already ran before the interruption: never run twice
            # started, but we never saw it finish. A call still waiting for (or refused) its approval never ran.
            if prior is not None and not callee and (not asks or rec.call_approved(prior["sub"])):
                rec.confirm_rerun(name)            # raises unless idempotent or --rerun
            # (an agent or flow called as a tool is safe to enter again: its own steps replay from the journal)
        sub = rec.tool_started(name, tc.id, tc.input) if rec else None
        t0 = time.monotonic()
        ms = lambda: int((time.monotonic() - t0) * 1000)  # noqa: E731
        if callee and tool.name in agent.tools:
            try:
                try:
                    args = self._callee_args(tool, tc.input or {})
                except ValidationError as e:
                    raise _BadArguments(str(e)) from None
                t_callee, base = time.monotonic(), self._nested_ms()
                try:
                    with rec.nested(sub) if rec else nullcontext():
                        result = self._call_callee(agent, tool, args)
                finally:            # set, not added: callees of the callee are inside this time already
                    self._tl.nested_ms = base + int((time.monotonic() - t_callee) * 1000)
            except Exception as e:  # noqa: BLE001  (what `try` would catch goes back to the model; the rest stops)
                caught = ("invalid_arguments", str(e)) if isinstance(e, _BadArguments) else failure_of(e)
                if caught is None:
                    raise
                self.tracer.tool(name, False, caught[1], ms() / 1000)
                block = {"type": "tool_result", "tool_use_id": tc.id, "content": f"Error ({caught[0]}): {caught[1]}",
                         "is_error": True}
                if rec:
                    rec.tool_finished(sub, False, block, ms())
                return block
            content = (result if isinstance(result, str) else render(result)) or "(ok)"
            self.tracer.tool(name, True, short(tc.input, 48), ms() / 1000)
            block = {"type": "tool_result", "tool_use_id": tc.id, "content": content}
            if rec:
                rec.tool_finished(sub, True, block, ms())
            return block
        try:
            if tool is None or tool.name not in agent.tools or callee:
                raise PermissionError(f"tool `{tc.name}` is not available to `{agent.name}`")
            self._enforce(self.chk.resolve(agent.uses), f"agent `{agent.name}`", tool, tc.input)
            if asks:
                approved, reason = self._approve_call(agent, tool, tc.input, sub)
                if not approved:
                    why = f"a person declined this call{': ' + reason if reason else ''}. It did not run."
                    self.tracer.tool(name, False, why, ms() / 1000)
                    block = {"type": "tool_result", "tool_use_id": tc.id, "content": f"Error (declined): {why}",
                             "is_error": True}
                    if rec:
                        rec.tool_finished(sub, False, block, ms())
                    return block
            result = self._exec(tool, tc.input, self.chk.resolve(agent.uses))
            content = render(result) or "(ok)"
            self.tracer.tool(name, True, short(tc.input, 48), ms() / 1000)
            block = {"type": "tool_result", "tool_use_id": tc.id, "content": content}
            if rec:
                rec.tool_finished(sub, True, block, ms())
            return block
        except (PermissionError, RuntimeFlowError, ValidationError, ValueError, TypeError, OSError, KeyError) as e:
            self.tracer.tool(name, False, str(e), ms() / 1000)
            block = {"type": "tool_result", "tool_use_id": tc.id, "content": f"Error: {e}", "is_error": True}
            if rec:
                rec.tool_finished(sub, False, block, ms())
            return block

    def _approve_call(self, agent, tool, args: dict, sub) -> tuple:
        """A person's decision on an agent's call of a tool marked `approval`: (approved, reason). With the
        journal it is a `human.approve` step under the call, so the run waits for it like any approval and a
        resume replays it. Without one, it is asked at the console (or approved by --yes)."""
        value = {"agent": agent.name, "tool": tool.name, "arguments": to_jsonable(args)}
        if self.recorder:
            with self.recorder.nested(sub):
                approved, reason, _ = self.recorder.decide_call(value)
            return approved, reason
        if self.auto_yes:
            self.tracer.note(f"{tool.name} → auto-approved (--yes)")
            return True, None
        if not self.interactive:
            raise FlowFail(f"agent `{agent.name}` called `{tool.name}`, which needs a person's approval, but stdin is "
                           f"not interactive (rerun with --yes, or with the journal on so the run can wait)",
                           catchable=False)
        approved, reason, _ = self._ask_or_fail(value, True, "approval")
        return approved, reason

    def _enforce(self, held: list, holder: str, tool, args: dict) -> None:
        """Runtime capability check (defence in depth on top of the static checker).

        The tool declares only the kind of authority it needs; the *caller's* grants decide
        how far it may reach. If every relevant grant is scoped, the tool's `path` argument
        must match at least one scope.
        """
        for need in self.chk.resolve(tool.needs):
            rel = [g for g in held if covers_kind(g, need)]
            if not rel:
                raise PermissionError(f"{holder} has no `{need.name}` capability for `{tool.name}`")
            if any(g.scope is None for g in rel) or not scope_is_a_path(need.name):
                continue                     # net and shell scopes: the workers check what the tool reaches or starts
            scopes = [g.scope for g in rel]
            if "path" not in args:
                raise PermissionError(f"{holder} is scoped to {scopes} but `{tool.name}` got no `path` argument")
            p = _norm_path(args["path"])
            if ".." in p.split("/"):
                raise PermissionError(f"path {p!r} contains `..`")
            if not any(fnmatch.fnmatchcase(p, sc) for sc in scopes):
                raise PermissionError(f"path {p!r} is outside the scope {scopes} granted to {holder}")
            # The text matched; now make sure the file it really names does too. A symlink inside a scope
            # (out/link -> ../secret) must not lead outside it; Node's own sandbox would follow such a link.
            real = _resolve_in(self.root, args["path"])
            if real is not None and not any(fnmatch.fnmatchcase(real, sc) for sc in scopes):
                raise PermissionError(f"path {p!r} resolves to {real!r} (through a symbolic link), which is outside "
                                      f"the scope {scopes} granted to {holder}")

    def _exec(self, tool, args: dict, held=None) -> Any:
        """Run one tool call through the host bridge.

        Arguments are type-checked here and travel as plain JSON. If the bridge can enforce capabilities (a
        worker process), it is given the call's policy: what the tool declares AND the caller holds.
        """
        kwargs = {}
        for p in tool.params:
            if p.name not in args:
                raise ValueError(f"missing argument `{p.name}`")
            # run-time values (`none`, variants) are written as JSON first, as the tool will receive them
            kwargs[p.name] = to_jsonable(self.types.validate(p.type, to_jsonable(args[p.name]), path=p.name))
        policy = None
        if self.script is not None and tool.name not in self.script.real:
            result = self.script.tool(tool.name, kwargs)   # every tool call passes here, so none runs by accident
        elif tool.host_lang == "mcp":                    # outside the sandbox: `needs` were proved before the run
            call_mcp = getattr(self.host, "call_mcp", None)
            if call_mcp is None:
                raise HostError("startup", f"tool `{tool.name}` is an MCP tool, but this run has no MCP servers")
            result = call_mcp(tool, kwargs, self.types.is_text(tool.ret))
        else:
            if held is not None and getattr(self.host, "sandboxed", False):
                policy = compute_policy(self.chk.resolve(tool.needs), held, self.capabilities)
            result = self.host.call(tool, kwargs, policy)
        if self.types.is_unit(tool.ret):
            return None
        return self.types.validate(tool.ret, result, path=f"{tool.name} result")

    def close(self) -> None:
        """Stop any tool worker processes."""
        self.host.close()

    def stop_tools(self) -> None:
        """Kill tool workers now, even mid-call (the run was cancelled). May be called from another thread."""
        kill = getattr(self.host, "kill", None)
        if kill is not None:
            kill()

    def call_tool(self, tool, args: dict, held=None, holder: str = "flow") -> Any:
        if held is not None:
            try:
                self._enforce(held, holder, tool, args)
            except PermissionError as e:
                raise RuntimeFlowError(str(e)) from None
        t0 = time.monotonic()
        result = self._exec(tool, args, held)
        self.tracer.tool(tool.name, True, short(args, 48), time.monotonic() - t0)
        if self.meter:
            self.meter.add_time(int((time.monotonic() - t0) * 1000))
            self.meter.check_after()
        return result

    # ------------------------------------------------------------------ humans
    def human_approve(self, value: Any) -> None:
        if self.auto_yes:
            self.tracer.note("human.approve → auto-approved (--yes)")
            return
        if not self.interactive:
            raise FlowFail("human approval required but stdin is not interactive (rerun with --yes)",
                           catchable=False)
        approved, _, _ = self._ask_or_fail(value, False, "approval")
        if not approved:
            raise FlowFail("human declined", kind="declined")
        self.tracer.note("human.approve → approved")

    def human_review(self, value: Any, edit=None) -> tuple:
        if self.auto_yes:
            self.tracer.note("human.review → auto-approved (--yes)")
            return "approved", None
        if not self.interactive:
            raise FlowFail("human review required but stdin is not interactive (rerun with --yes)", catchable=False)
        approved, reason, edited = self._ask_or_fail(value, True, "review", edit)
        verdict = review_verdict(approved, reason, edited)
        self.tracer.note(f"human.review → {verdict[0]}" + (f": {reason or '(no reason)'}" if not approved else ""))
        return verdict

    def human_ask(self, question: str, answer) -> Any:
        if not self.interactive:
            raise FlowFail("`human.ask` needs an answer but stdin is not interactive (keep the journal on so the "
                           "run can wait for one)", catchable=False)
        try:
            return self.ask_value(question, answer)
        except NoOneThere:
            self.interactive = False
            raise FlowFail("`human.ask` needs an answer but nobody answered at the console (stdin ended)",
                           catchable=False) from None

    def ask_value(self, question: str, answer) -> Any:
        """Ask at the console until the answer fits its type. NoOneThere if stdin ends instead."""
        print(f"\nQuestion: {question}", file=sys.stderr)
        form = "" if answer.plain else " (as JSON)"
        try:
            while True:
                try:
                    return answer.check(answer.from_text(self.input_fn(f"Answer{form}: ")))
                except ValidationError as e:
                    print(f"That answer does not fit: {e}", file=sys.stderr)
        except EOFError:
            print(file=sys.stderr)
            raise NoOneThere() from None

    def event_wait(self, name: str, seconds: float, payload, show: Any = None) -> Any:
        raise FlowFail(f"`event.wait(\"{name}\", ...)` needs the journal, so the run can wait", catchable=False)

    def time_sleep(self, seconds: float) -> None:
        raise FlowFail("`time.sleep` needs the journal, so the run can wait", catchable=False)

    def state_read(self, name: str, check) -> tuple:
        raise FlowFail(f"`thread.{name}` needs the journal, where a thread's state is kept", catchable=False)

    def state_write(self, name: str, value: Any) -> None:
        raise FlowFail(f"`thread.{name}` needs the journal, where a thread's state is kept", catchable=False)

    def _ask_or_fail(self, value: Any, ask_reason: bool, what: str, edit=None) -> tuple:
        """Without a journal a run cannot wait, so nobody answering ends it (and no `try` may hide that)."""
        try:
            return self.ask_person(value, ask_reason, edit)
        except NoOneThere:
            self.interactive = False
            raise FlowFail(f"human {what} required but nobody answered at the console (stdin ended); "
                           f"rerun with --yes, or with the journal on so the run can wait", catchable=False) from None

    def ask_person(self, value: Any, ask_reason: bool, edit=None) -> tuple:
        """Ask at the console: (approved, reason, edited). For `human.review`, a rejection is asked why (may be
        empty), and if `edit` is given the person may send back a changed value instead (`edited` is then that
        value, checked against `edit`; otherwise NO_EDIT). An edit that does not fit is asked for again.

        Raises NoOneThere if stdin ends instead of answering. That happens when stdin only claims to be a console:
        on Windows, stdin redirected from NUL (Task Scheduler, services, CI) reports isatty() == True."""
        print("\nApproval requested:\n" + render(value)[:800], file=sys.stderr)
        try:
            question = "Approve, edit or reject? [y/e/N] " if edit is not None else "Approve? [y/N] "
            answer = self.input_fn(question).strip().lower()
            if edit is not None and answer in ("e", "edit"):
                form = "the new text" if edit.plain else "the new value as JSON"
                while True:
                    try:
                        return True, None, edit.check(edit.from_text(self.input_fn(f"Edit ({form}): ")))
                    except ValidationError as e:
                        print(f"That edit does not fit: {e}", file=sys.stderr)
            approved = answer in ("y", "yes")
            if approved or not ask_reason:
                return approved, None, NO_EDIT
            return False, self.input_fn("Why not? (the flow sees this; optional) ").strip() or None, NO_EDIT
        except EOFError:
            print(file=sys.stderr)          # end the unanswered prompt's line
            raise NoOneThere() from None


NO_EDIT = object()                          # "no edit was given" (an edit may be any value, even null)
NO_EVENT = object()                         # `event.wait` timed out (an event's value may be anything, even null)


def review_verdict(approved: bool, reason: Optional[str], edited: Any) -> tuple:
    """What `human.review` gives the flow: ("approved", None), ("edited", value) or ("rejected", reason)."""
    if not approved:
        return "rejected", reason
    return ("approved", None) if edited is NO_EDIT else ("edited", edited)


class NoOneThere(Exception):
    """The console gave no answer (end of input): treat the run as having nobody to ask."""


def declined_message(reason: Optional[str]) -> str:
    return "human declined" + (f": {reason}" if reason else "")


_FENCE = re.compile(r"^```[a-zA-Z]*\s*|\s*```$")


def _extract_json(text: str) -> Any:
    s = _FENCE.sub("", text.strip()).strip()
    try:
        return json.loads(s)
    except ValueError:
        starts = [i for i in (s.find("{"), s.find("[")) if i != -1]
        if not starts:
            raise
        i = min(starts)
        j = max(s.rfind("}"), s.rfind("]"))
        return json.loads(s[i:j + 1])
