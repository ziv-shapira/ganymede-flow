# Python API

The `ganymede-flow` package can run projects from Python, with the same checks, budgets, journal and sandbox as
`gmd run`.

```python
import ganymede_flow

with ganymede_flow.load("my-app") as app:
    r = app.run("triage", "I was charged twice!")
    if r.suspended:                                  # waiting at human.approve
        print(r.awaiting["asking"])
        r = app.resume(r.run_id, approve=True)
    print(r.status, r.result)

    for event in app.stream("triage", "Where is my order?"):   # the same, as it happens
        if event["type"] == "text":
            print(event["text"], end="", flush=True)
```

## What is public

**The public API is exactly the names in `ganymede_flow.__all__`**, with the members listed on this page:

`load`, `run`, `Project`, `RunResult`, `TestResult`, `EvalResult`, `FlowTester`, `GanymedeError`,
`GanymedeCheckError`, `GanymedeUsageError`, `RunFailed`, `FlowFailed`, `MockError`, `ToolFailure`, `__version__`

Everything else is internal and can change in any release, including:
- every submodule (`ganymede_flow.parser`, `.checker`, `.journal`, `.runner`, ...)
- any name starting with `_`
- any attribute of `Project` not listed below
- the whole `ganymede_flow_cli` package

Use the documented `gmd` commands and the [HTTP API](http-api.md) instead of importing the CLI.

### Compatibility

- **Patch releases** (0.8.x) do not change the public API.
- **Before 1.0**, a minor release (0.9) may change it. Any such change is listed in the release notes, and a
  name being removed first keeps working for one minor release with a `DeprecationWarning`.
- **From 1.0**, public names and their parameters are only added to, never removed or changed incompatibly,
  until 2.0. New keyword parameters always have defaults.

## Functions

### `load(path=".", **options) -> Project`

Opens a project folder, or a single `.gmd` file, and its journal. Use it as a context manager, or call
`close()`. The options are those of `Project`.

### `run(path, flow, *args, auto_approve=False, file=None, **options_and_kwargs)`

Runs a flow once and returns its result. Raises `RunFailed` if the run does not finish, including when it
stops for a person and `auto_approve` is false.
- `api_key`, `provider`, `mock`, `journal`, `model` and `trace` are passed to `Project`.
- `thread` starts the run in a thread, as for `Project.run`.
- Any other keyword arguments are the flow's own arguments, by name.

## `Project(path=".", *, api_key=None, provider=None, mock=None, journal=None, model=None, trace=False)`

| Option | Meaning |
|---|---|
| `path` | A project folder (its `ganymede.toml` is found as `gmd` finds it) or a single `.gmd` file. |
| `api_key` | The Anthropic API key. Defaults to `ANTHROPIC_API_KEY`. Other providers in `ganymede.toml` `[providers]` read their own variables. |
| `mock` | Scripted model answers instead of a model: a dict, or the path of a JSON file, as for `gmd run --mock`. |
| `provider` | **Experimental.** An object that answers model calls in place of the built-in provider. Its interface is internal and may change in a minor release. |
| `journal` | The SQLite journal file, `":memory:"`, `tinydb:FILE`, or a `postgresql://` URL ([journal.md § Where the journal is kept](journal.md#where-the-journal-is-kept)). Defaults to `GANYMEDE_JOURNAL` if it is set, else the project's (`[run] journal`, else `.ganymede/journal.db`). It is encrypted when `GANYMEDE_JOURNAL_KEY` (or the variable `[run] journal_key_env` names) is set; see [journal.md § Encryption](journal.md#encryption). |
| `model` | A model alias or id that overrides every agent's, like `gmd run --model`. |
| `trace` | `True` prints progress to stderr; a file-like object receives it instead. Off by default: nothing is printed and nothing prompts. |

Model access is chosen in this order: `provider`, then `mock`, then `api_key`, then `ANTHROPIC_API_KEY`.
With `[providers]` in `ganymede.toml`, a model written `NAME:model` goes to that provider, and its key is read
from its `key_env` variable when it is first called; a missing key fails that call with a provider error and
leaves the run resumable. An OpenAI-compatible provider with a `base_url` and no `key_env`, such as a local
Ollama or vLLM server, is called without a key.

A custom `provider` has a `complete(*, model, system, messages, tools=None, max_tokens=4096, label="")` method.
It is passed `temperature`, `thinking` and `cache` only if it accepts them (by name or `**kwargs`), and
`arguments` (the agent's arguments, as JSON-shaped data) only if it names that parameter itself. An agent
that sets `temperature` or `thinking` fails with a provider error on a provider that does not.

| Member | Returns | Meaning |
|---|---|---|
| `run(flow, *args, file=None, auto_approve=False, thread=None, on_event=None, **kwargs)` | `RunResult` | Start a run and carry it as far as it goes: a result, a failure, or a pause for a person. Arguments go by position or by name, not both. `thread="..."` starts it in a thread, so agents with `memory N per thread` remember earlier runs of that thread; a flow that may call one needs it (`GanymedeUsageError` otherwise). `on_event=f` calls `f(event)` with each of the run's [events](streaming.md#events) as it happens, model text included; an `f` that raises is dropped, and the run goes on. |
| `stream(flow, *args, file=None, auto_approve=False, thread=None, **kwargs)` | iterator of `dict` | Start a run as `run` does, and yield its [events](streaming.md#events) as they happen, ending with `{"type": "finished", ...}`. A problem `run` would raise before the run starts is raised from the first `next()`. Leaving the loop early does not stop the run. |
| `resume(run_id, *, approve=None, rerun=False, by="python", reason=None, edit=..., answer=..., on_event=None)` | `RunResult` | Answer a pending approval or review (`approve=True` / `False`), or continue a run that errored or whose timed wait is over. `reason` explains a rejection: it is recorded, and a `human.review` hands it to the flow. `edit=value` approves a pending `human.review` with a changed value (JSON-shaped: dicts, lists, str, numbers, bool, None); the flow gets `edited(value)`. An edit that does not fit the reviewed value's type raises `GanymedeUsageError` and the run keeps waiting. `answer=value` answers a pending `human.ask` the same way: checked first, so an answer that does not fit raises `GanymedeUsageError` and the run keeps waiting. `rerun=True` re-runs an interrupted, non-idempotent tool call. `by` is recorded as who decided. A cancelled run is not resumed: the result has status `cancelled`. A run that another process is working on (queued or running there, its [lease](journal.md#who-is-working-on-a-run) not run out) is not resumed either: `GanymedeUsageError` says which process has it. `on_event` is as for `run`. |
| `signal(run_id, event, value=None)` | `RunResult` | Send `event` (declared `event NAME: Type` in the run's source) to a run, with a value that fits its type. A run waiting for it in `event.wait` continues now, and the result says how far it got; otherwise the event is kept until the run waits for it, and the result is its current state. `GanymedeUsageError` if the run has ended, does not declare the event, or the value does not fit (then nothing is kept). |
| `cancel(run_id)` | `RunResult` | Cancel a run for good: a waiting run at once, a running one at its next step (tool workers it runs in this process are stopped at once). `GanymedeUsageError` if it had already ended. |
| `get(run_id)` | `RunResult` | A run's current state, without running anything. |
| `runs(status=None, limit=50, thread=None)` | `list[dict]` | Recent runs, newest first (only one thread's, with `thread`). Each dict has `run_id`, `flow`, `status`, `trigger`, `created` (Unix time) and `thread` (or `None`). |
| `threads()` | `list[dict]` | Every thread with runs, memory or state, most recently used first: `thread`, `runs`, `exchanges`, `agents`, `state` (the names of the states it holds), `last` (Unix time). |
| `thread_memory(thread, agent=None)` | `list[dict]` | What a thread remembers, oldest first (one agent's part, with `agent`): `agent`, `run_id`, `question`, `answer`, `ts`. Each agent is shown only its own last `N`. |
| `thread_state(thread)` | `dict` | The [state](language.md#state) a thread holds, by name, as plain Python data. A state never written is not listed: it reads as its default. |
| `set_thread_state(thread, name, value)` | `None` | Set a thread's value of a state, replacing it whole. Checked against the type the project declares: `GanymedeUsageError` if no file declares it, the value does not fit, or the thread id is invalid. |
| `clear_thread(thread, agent=None, *, state=None)` | `int` | Forget what a thread remembers, memory and state (only agent `agent`'s memory and state `state`, when either is given); returns how many exchanges and state values were deleted. Its runs stay. |
| `expire_threads(idle=None, *, dry_run=False)` | `list[str]` | Forget every thread idle for longer than `idle` (a time like `"30d"`, or seconds; default: `[run] thread_ttl`, else `GanymedeUsageError`) and return their ids; `dry_run=True` only returns them. Memory and state are both forgotten. A thread is idle when nothing was added to it, no run of it started or changed since, and none of its runs is still waiting. Its runs stay. |
| `check()` | `dict[Path, list[Diagnostic]]` | Every file's diagnostics. Empty lists mean clean. |
| `flows()` | `list[str]` | Names of the flows in files that check cleanly. |
| `flow_schemas()` | `list[dict]` | What each of those flows takes and returns, for something that calls flows for others (`gmd mcp` uses it): `name`, `file`, `doc`, `budget`, `params` (each `{"name", "schema", "doc"}`, the schema being the JSON Schema an argument must fit, limits included) and `returns` (a JSON Schema). |
| `estimate(flow, *, file=None)` | `dict` | The flow's static worst case: `calls`, `input_tokens`, `output_tokens`, `cost_usd` (`None` without prices) and `seconds`. |
| `test(name=None, *, file=None)` | `list[TestResult]` | Run the project's [`test` declarations](language.md#tests): only those whose name contains `name` (any case), and only `file`'s, if given. Tests use only their own mocks, so they need no model access and journal nothing. A file that declares tests but does not check raises `GanymedeCheckError`. |
| `tester(mocks=None)` | `FlowTester` | Test flows from Python: run them with mocks written in Python (a dict of name to answer), as a `test` declaration does with its `mock`s. See [`FlowTester`](#flowtester). |
| `eval(flow, cases, *, score, file=None, budget=None, baseline=None, repeat=1, real=None)` | `EvalResult` | Run `flow` on every case and score each result with the flow named `score`, or with each flow of a list of names, as `gmd eval` does. If the scorers are in a file of their own that imports the flow, name that file with `file`. `repeat` runs each case that many times (1 to 100), each run scored by every scorer, to see how much a score varies. `cases` is the path of a JSONL file or a list of dicts. `budget` (USD, a number or `"$5"`) refuses to start if the worst case could cost more. `baseline` is the path of an earlier `EvalResult.save()`; cases are matched with it by their optional `"$id"` (text, not shared by two cases), or else by content. A case's `"$answers"` [scripts what people, events and tools answer](cli.md#flows-that-ask-a-person); `real` names the `idempotent` tools (one name or a list) that run for real in such cases. Nobody is ever asked. Every run is journaled and uses this project's model access. `GanymedeUsageError` if the eval cannot start. |
| `close()` | | Release the journal. Also called when a `with` block ends. |
| `root` | `Path` | The project folder. |

A `Diagnostic` from `check()` has these public fields:
- `code` (`"E031"`, see [the language reference](language.md#diagnostic-codes))
- `level` (`"error"` or `"warning"`) and `is_error`
- `message`, `help` and `notes`
- `pos.line` and `pos.col` (both 1-based)

## `RunResult`

| Field | Meaning |
|---|---|
| `run_id` | e.g. `"run_1a2b3c4d"`; works with `gmd show` and the HTTP API. |
| `status` | `done`, `suspended`, `failed`, `error`, `interrupted` or `cancelled`. |
| `result` | The flow's return value as plain Python data (dicts, lists, strings, numbers) when `done`, else `None`. |
| `message` | Why the run stopped, when it did not finish. |
| `awaiting` | While `suspended`, what the run waits for: `{"step", "kind", "asking"}`, plus `"until"` (Unix time) for a timed wait. `kind` is `approval` or `review` (`asking`: the value to decide on; answer with `resume(approve=...)`), `input` (`asking`: the `human.ask` question; answer with `resume(answer=...)`), `event` (`asking`: `{"event": name}`, with `"show"` when the wait shows a value; send it with `signal`) or `time` (`time.sleep`; `resume` once `until` has passed). |
| `replayed` | How many steps were answered from the journal instead of being run again. |
| `done`, `suspended` | Shortcuts for the two statuses you usually branch on. |
| `value()` | The result, or raises `RunFailed` if the run did not finish. |

## `TestResult`

| Field | Meaning |
|---|---|
| `name` | The test's name. |
| `file` | The file that declares it, relative to the project folder. |
| `line` | The line of its `test`. |
| `passed` | Whether it passed. |
| `status` | `passed` or `failed`. |
| `message` | Why it failed: the `expect` that was false and what each side was, the failure nothing caught, or the mock answer that did not fit. Empty when it passed. |
| `ms` | How long it took. |

## `FlowTester`

Made by `Project.tester(mocks)`. It runs flows the way a [`test` declaration](language.md#tests) does, but with
mocks written in Python, for pytest and other Python test runners. No model is called, no person is asked,
nothing is journaled, and tools run only when marked `real`.

```python
import ganymede_flow
import pytest

@pytest.fixture
def app():
    with ganymede_flow.load(".") as project:
        yield project

def test_urgent_tickets_are_approved_first(app):
    t = app.tester({
        "classify": lambda m: {"category": "billing", "urgency": "urgent", "summary": "Charged twice"},
        "draft_reply": lambda t, m: "Sorry: " + t["summary"],
        "human.approve": True,
    })
    assert t.run("triage", "I was charged twice!") == "Sorry: Charged twice"
    assert len(t.calls("human.approve")) == 1
```

| Member | Returns | Meaning |
|---|---|---|
| `mock(name, *answers)` | `FlowTester` | Answer every call of agent or tool `name`, or of `human.approve`, `human.review`, `human.ask` or `event.wait`. With one answer, a callable is called with the call's arguments (an agent's or tool's by parameter name, a person's or event's by position: the value, the question, the event's name) and returns the answer; anything else answers every call. With several answers, each call takes the next, and one call too many is a `MockError`. For a tool, an answer that is a `ToolFailure("...")`, or a callable that raises one, makes that call fail as a real tool that raised or timed out would: `try` sees `tool_error`. `mock("fetch", ToolFailure("429"), "ok")` fails the first call and answers the second. Replaces an earlier mock of `name`. |
| `real(*names)` | `FlowTester` | Run these tools for real, sandboxed as in a run, instead of mocking them. |
| `run(flow, *args, file=None, state=None, **kwargs)` | the result | Run `flow` with these arguments (by position or by name, as for `Project.run`) and return its result as plain Python data. `state={"profile": {...}}` gives [thread state](language.md#state) starting values (checked against their types); others start at their defaults. Raises `FlowFailed` if it fails, `MockError` if it calls something not mocked or a mock's answer does not fit, and `GanymedeUsageError` for an unknown flow or bad arguments. Budgets apply, each mocked agent call counting as one call that costs nothing. |
| `state` | `dict` | The thread state after the last `run`, by name, as plain Python data: its starting values and what the flow wrote. A state holding neither is not listed. |
| `calls(name)` | `list[dict]` | The arguments, by name and as plain Python data, of every call of `name` in the last `run`. `name` may be an agent, a tool (mocked or real), a flow (the one run included), `human.approve` and `human.review` (`value`), `human.ask` (`question`) or `event.wait` (`event`). |

**Answers** are plain Python data, checked against the call's declared type as a model's answer would be: a
dict for a record, a str for `Text` or for a variant without a payload (`"urgent"`), `None` for `none`, a dict
for a map, and `{"variant": "name", "value": ...}` for a variant with one, the form results come back in (see
[how unions are written in JSON](language.md#types)). For people and events:
- `human.approve`: `True` or `"approved"` approves. `False` rejects, and so does
  `{"variant": "rejected", "value": "why"}`, which also gives the reason.
- `human.review`: the same, plus `{"variant": "edited", "value": new_value}`.
- `human.ask`: the answer itself.
- `event.wait`: `{"variant": "received", "value": v}` or `"timed_out"`.

A rejection the flow does not handle fails the run, so `run` raises `FlowFailed` with `kind` `declined`.

## `EvalResult`

| Member | Meaning |
|---|---|
| `flow`, `scorers`, `repeat` | The flow evaluated, the names of the flows that scored it (in the order given), and the runs per case. |
| `cases` | One entry per case, in order: `index` (its line in the cases file, or its position in the list, from 1), `id` (its `"$id"`, or `None`), `input`, `runs`, and from those `status` (`failed` if any run failed), `score` (the mean over the runs of each run's mean over the scorers), `scores` (each scorer's mean over the runs), `spread` (the standard deviation of the runs' scores; 0.0 for one run), `result`, `run_id` and `message` (the first run's, or its first failure's) and `cost_usd`. Each of `runs` has `status`, `scores` (scorer to score), `score`, `result`, `message`, `run_id` and `cost_usd`. A run whose flow or one of whose scorers did not finish scores 0.0 with every scorer. |
| `mean` | The mean of the cases' scores. |
| `means` | Each scorer's mean over all cases: `{"exact": 0.67, "tone": 0.9}`. |
| `spread` | For each scorer, how much its score of a case varies between runs: the mean over the cases of the standard deviation of their runs' scores. All 0.0 when `repeat` is 1. |
| `failures` | How many runs did not finish (the flow or a scorer failed, or a run stopped to wait). |
| `cost_usd` | What the runs cost, or `None` if no call was priced. |
| `comparison` | With a `baseline` (else `None`), the two evals over the cases and scorers both have: `before` and `after` (the means), `means` (scorer to `(before, after)`), `cases` (`(case, before, after)` for each case) and `changed` (the cases whose content changed under the same id). What only one eval has: `added` and `removed` cases (a removed one is a dict with `index`, `id` and `input`), `added_scorers` and `removed_scorers`. |
| `changes()` | With a `baseline`: `(index, before, after)` for each case whose score changed; `index` is the case's in this eval. |
| `regressions(max_drop=0.0)` | What dropped by more than `max_drop` (0.0 to 1.0) since the baseline, as `gmd eval --max-drop` checks: `(scorer, before, after)` for each scorer, with `None` as the scorer for the overall mean. Empty if nothing did, so a test can say `assert not result.regressions(0.02)`. `GanymedeUsageError` without a baseline. |
| `to_json()` | What `save` writes: the fields above, each case with its runs. |
| `save(path)` | Write the results as JSON, to compare with later (`baseline=`, `gmd eval --baseline`). |

## Errors

Everything the library raises on purpose is a `GanymedeError`, so `except ganymede_flow.GanymedeError`
catches it all. Of its subclasses, these are public:

| Error | Raised when | Useful attributes |
|---|---|---|
| `GanymedeCheckError` | A `.gmd` file does not parse or check. `str()` shows the problems like `gmd check`. | `path`, `source`, `diagnostics` |
| `GanymedeUsageError` | The call itself is wrong: an unknown flow, wrong arguments, no model access, a missing price. | |
| `RunFailed` | `run()` or `RunResult.value()` on a run that did not finish. | `result` (the `RunResult`) |
| `FlowFailed` | `FlowTester.run()` on a flow that failed: a `fail` nothing caught, or a mocked rejection. | `message`, `kind` (`flow_failed`, `declined`, or `tool_error` for a mocked tool failure nothing caught) |
| `MockError` | `FlowTester.run()` on a flow that calls something not mocked, or gets an answer that does not fit; also a mock that names no agent or tool, or a flow, and a `ToolFailure` from the mock of anything but a tool. | |
| `ToolFailure` | Not by ganymede-flow: a `FlowTester` mock of a tool gives or raises it to make that call fail (`try` sees `tool_error`). | `message` |

Other subclasses can be raised, for example for an invalid `ganymede.toml` or a journal written by a newer
version. Their class names are internal, so catch them as `GanymedeError`. `load()` also raises
`FileNotFoundError` if `path` does not exist.

A run that fails is not an exception: `run()` and `resume()` return a `RunResult` with `status` `failed` or
`error`. Only the module-level `run()` and `value()` turn that into `RunFailed`.
