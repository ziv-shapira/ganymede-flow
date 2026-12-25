# The `gmd` command

Installing it, every command, tests and evals, mock scripts, where runs are kept, and editor support.

## Installing

ganymede-flow needs Python 3.12 or newer. `pip install ganymede-flow-cli` installs the `gmd` command and the engine.
To use ganymede-flow only as a library from Python, without the command line, install `ganymede-flow` instead.

| Package | Import | What it is |
|---|---|---|
| [`ganymede-flow`](https://pypi.org/project/ganymede-flow/) | `ganymede_flow` | the engine and Python API; depends only on `lark` |
| [`ganymede-flow-cli`](https://pypi.org/project/ganymede-flow-cli/) | `ganymede_flow_cli` | the `gmd` command, HTTP server and language server |

To encrypt the run journal, add the optional `cryptography` dependency:

```sh
pip install "ganymede-flow[encrypt]" ganymede-flow-cli
```

Tools written in TypeScript also need Node.js 22.6 or newer. If `gmd` is not found after installing, the
folder pip puts scripts in is not on your `PATH`; `python -m ganymede_flow_cli` works the same way.

## Commands

| Command | What it does |
|---|---|
| `gmd new` | Create a project with an example flow, its tests, a dollar budget and model prices. |
| `gmd generate` | (Experimental) Build a project from a TOML spec: types, agents, flows and tests written by a model, then checked, tested and budget-checked before anything is written; `--add` puts the flows into a project you already have. See [generate.md](generate.md). |
| `gmd doctor` | Check Python, the API key, models, the journal, and every `.gmd` file and its tools. |
| `gmd check` | Type- and capability-check `.gmd` files, like a compiler. |
| `gmd estimate` | Show a flow's worst case before running it. |
| `gmd test` | Run the `test` declarations of `.gmd` files, with mocked agents, tools and people (`-k NAME` picks some). |
| `gmd eval` | Run a flow over a JSONL file of cases, score each result with one or more scorer flows (optionally over repeated runs), and compare with an earlier eval. |
| `gmd run` / `gmd resume` | Start a run (an argument that isn't `Text` is JSON, or `"@FILE"` to read the JSON from a file); continue one that paused or stopped (`--approve`, `--answer VALUE`, ...). `--stream` prints the run's [events](streaming.md), the model's text included, as JSON lines. |
| `gmd signal` / `gmd cancel` | Send an event to a run waiting in `event.wait`; cancel a run for good. |
| `gmd runs` / `gmd show` | List runs; show one step by step. `gmd runs --summary` shows per flow how many runs failed and what they cost on average. |
| `gmd threads` | List threads; show what one remembers (`show ID`); forget it (`clear ID`). |
| `gmd journal keygen` / `encrypt` / `rekey` | Make a key for encrypting the journal (`GANYMEDE_JOURNAL_KEY`); encrypt runs written before it was set; change the key. |
| `gmd serve` | Serve a project over HTTP, with [server-sent events](http-api.md#get-runsrun_idstream) for following a run, an [approval page](approvals.md) for approvers, and messages to Slack or your own service when a run needs someone. |
| `gmd mcp` | Serve a project's flows as tools to Claude, Cursor or any [MCP](mcp.md) client. A flow that needs approval comes back suspended; only a person can approve it. |
| `gmd lsp` | Run the language server (used by editors). |

If a run stops at `human.approve`, answer at the console, or later with `gmd resume RUN_ID --approve`.

## Testing and evals

Tests live next to the flows they check, and answer every model, tool and person themselves (see
[Tests](language.md#tests)):

```
test "urgent tickets wait for approval" {
  mock classify(m) = { category: billing, urgency: urgent, summary: "Charged twice" }
  mock draft_reply(t, m) = "Sorry about that"
  mock human.approve(v) = approved
  expect triage("I was charged twice!") == "Sorry about that"
  expect calls(human.approve) == 1
}
```

`gmd test` runs them all, with no API key, and exits 1 if one fails. It also lists any `match` arm no test
reaches, such as a `rejected` review nobody tried.

An eval measures how well a flow does with the real model. Each line of the cases file is a JSON object whose
keys name the flow's parameters; the scorer is a flow returning `Float` in 0.0..1.0 that gets the case's
fields and `result` by name:

```sh
gmd eval src/main.gmd triage --cases cases.jsonl --score exact --budget '$2' --out today.json
gmd eval src/main.gmd triage --cases cases.jsonl --score exact --baseline today.json   # exit 1 if the mean drops
gmd eval src/main.gmd triage --cases cases.jsonl --score exact --score tone --repeat 5  # several scores, 5 runs each
```

It refuses to start if the worst case could cost more than `--budget`, journals every run, and reports the
mean score, the failures and the cost.

`--baseline` compares each case with the same case of the earlier eval, wherever it now stands in the file. Two
cases are the same if they have the same `"$id"`, or else the same content. The id is optional, and neither the flow
nor the scorers see it. Give a case one if you may edit it later and still want it compared:

```json
{"$id": "double-charge", "m": "I was charged twice!", "expected": "billing"}
```

The comparison, and the exit code, cover only the cases and scorers that both evals have. Cases and scorers that only
one of them has are listed, and so are cases whose content changed under the same id. If the two evals have no case or
no scorer in common, nothing runs.

On its own, `--baseline` exits 1 on any drop of the overall mean, where one scorer's rise can hide another's fall. Add
`--max-drop X` to exit 1 when the overall mean **or any scorer's mean** drops by more than `X` (0.0 to 1.0):

```sh
gmd eval src/main.gmd triage --cases cases.jsonl --score exact --score tone --baseline main.json --max-drop 0.02
```

A model's scores vary from run to run, so choose an `X` above that noise: `--repeat 5` prints each scorer's spread
beside its change.

### Flows that ask a person

An eval asks nobody, so a run that reaches a `human.*` step or a wait is cancelled and scores 0.0, unless its case
says what the outside world answers, under the optional key `"$answers"`:

```json
{"$id": "sent-back-once", "base": "main", "expected": "request_changes",
 "$answers": {
   "git.changed_files": ["src/app.py"],
   "git.diff": "+ result = eval(user_input)",
   "repo.read": "result = eval(user_input)",
   "human.review": {"script": [{"variant": "rejected", "value": "Name the safer function."}, "approved"]}}}
```

(In the cases file, a case is one line.)

| Key | Answers |
|---|---|
| `human.approve`, `human.review` | `"approved"` or `{"variant": "rejected", "value": "why"}`. `human.approve` also decides an agent's calls of `approval` tools. `edited` is refused: the scorers would score the case's text, not the model's. |
| `human.ask` | The answer. |
| `event.wait` | `"timed_out"` or `{"variant": "received", "value": ...}`. |
| a tool's name | What the tool returns (`null` if it returns nothing). |

A plain value answers every call. `{"script": [...]}` gives entries as in a [mock script](#mock-scripts): used in
order, the last one repeating, or picked with `when`, which is the one to use for calls made in parallel. `when` matches
a tool's parameters by name, `value` for `human.approve` and `human.review`, `question` for `human.ask` and `event` for
`event.wait`. `time.sleep` takes no time. Agents cannot be answered here, since the model is what an eval measures.

**No tool runs for real in such a case**, so a scripted approval cannot pay or send anything. Every tool the flow may
call must be answered, or the eval refuses to start. To run one for real, name it with `--real TOOL`. Only `idempotent`
tools are accepted, because an eval repeats calls. `idempotent` means safe to repeat, not free of effects: a tool that
sends something once still sends it. Cases without `"$answers"` run every tool for real, as `gmd run` does, and so
do the scorers.

The [pr-review example](../examples/pr-review/#measure-it) has a complete eval to copy: cases, two scorers and a mock
model to try it with.

An eval's runs are journaled, but `gmd runs --summary` leaves them out and they cannot be resumed.

## Mock scripts

A `--mock` script gives each agent a list of answers, used in order (the last one repeats). An entry
`{"when": {...}, "answer": ...}` answers instead every call whose arguments match: `when` names some of the
agent's parameters, and a record matches on the fields it gives. It is not used up, so one script can serve
many cases:

```json
{"classify": [{"when": {"m": "The app crashes"}, "answer": {"category": "bug", "urgency": "routine", "summary": "Crash"}},
              {"category": "billing", "urgency": "routine", "summary": "Money"}]}
```

## Where runs are kept, and traces

The journal is a SQLite file by default; for several servers, put it in [PostgreSQL](journal.md#a-journal-in-postgresql)
(`pip install "ganymede-flow[postgres]"`), or for a small one you can read as plain JSON, in [TinyDB](journal.md#where-the-journal-is-kept)
(`pip install "ganymede-flow[tinydb]"`). To see runs in Jaeger, Tempo or another OpenTelemetry tool, set
`OTEL_EXPORTER_OTLP_ENDPOINT` ([observability.md](observability.md)).

## Editor support

The VS Code extension is attached to each
[GitHub release](https://github.com/ziv-shapira/ganymede-flow/releases) as a `.vsix` file. Download it, then
install it with the file's name (`ganymede-vscode-VERSION.vsix`):

```sh
code --install-extension ganymede-vscode-VERSION.vsix
```

It uses `gmd lsp`, so `gmd` must be installed. Any editor with a language-server client can use `gmd lsp`
directly.
