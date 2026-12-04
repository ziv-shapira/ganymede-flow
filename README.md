# ganymede-flow

[![PyPI](https://img.shields.io/pypi/v/ganymede-flow-cli.svg)](https://pypi.org/project/ganymede-flow-cli/)
[![Python versions](https://img.shields.io/pypi/pyversions/ganymede-flow.svg)](https://pypi.org/project/ganymede-flow/)
[![CI](https://github.com/ziv-shapira/ganymede-flow/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/ziv-shapira/ganymede-flow/actions/workflows/ci.yml)
[![License: Apache 2.0](https://img.shields.io/badge/license-Apache%202.0-blue.svg)](https://github.com/ziv-shapira/ganymede-flow/blob/main/LICENSE)

**Typed agent workflows you can put into production.**

You write workflows in ganymede-flow's own small language (`.gmd` files). Agents have typed signatures, control
flow is ordinary code, capabilities are declared and checked before anything runs, budgets are hard limits, and
every run is journaled, so it can pause for a person and resume later (even after a crash) without redoing
finished work.

```
type Ticket = { category: billing | bug | feature | other, urgency: routine | urgent, summary: Text }

agent classify(message: Text) -> Ticket
  { "Read this customer message, pick its category, say whether it is urgent, and summarize it.\n\n{message}" }

agent draft_reply(ticket: Ticket, message: Text) -> Text
  { "Write a short, friendly reply to the customer.\n\nTicket: {ticket}\n\nTheir message:\n{message}" }

flow triage(message: Text) -> Text
  within { calls: 10, time: 5min }     // hard limits: the run stops rather than exceed them
{
  let ticket = classify(message)
  if ticket.urgency == urgent {
    await human.approve(ticket)        // the run waits here until a person signs off
  }
  return draft_reply(ticket, message)
}
```

## Features

- **Typed agents.** Each agent declares its inputs and its output type. Answers are validated against that type
  (and the type is sent to the model as a JSON Schema); invalid answers are retried.
- **Precise types.** Limits such as `Text max 280`, `Int in 1..5` or `Text matching "^[A-Z]+$"`, and
  descriptions on fields, go to the model with the schema and are checked at run time.
- **Agents that remember.** `memory 10` lets an agent see its last 10 questions and answers in a run;
  `memory 30 per thread` keeps them across every run of a conversation (`--thread ID`). Without it, every call
  starts fresh.
- **Agents that delegate.** `tools [researcher, deep_dive]` lets a model hand work to other agents and flows,
  with their authority checked to be narrower, their spend inside the caller's budget, and their steps journaled.
- **Tuned per agent, any provider.** `with { max_tokens: 800, temperature: 0.0, system: "..." }` sets how each
  agent calls its model. Models can come from Anthropic or any OpenAI-compatible API, and prompts are cached
  where the cost is known.
- **Prompts you can maintain.** Write a long prompt as a `"""` block or keep it in its own file
  (`{ file "prompts/classify.md" }`), and shape it with `{for t in tickets}...{end}` and `{if strict}...{end}`.
  Templates are checked against the agent's parameters, and a run keeps the prompt it started with.
- **Fan out in parallel.** `par for t in tickets max 20 { summarize(t) }` runs an agent over a list in parallel
  and keeps the results in order, with `[run] max_parallel` to stay within rate limits.
- **A small, real language.** Records and variants built in flows (`{ t with summary: s }`), arithmetic, text
  joining, `for`, `break`, `match` and imports, so flows rarely need a tool just to shuffle data.
- **Checked before it runs.** Unknown names, type mismatches, unhandled `match` arms, unbounded loops, missing
  `return`s and capability violations are reported with stable error codes, like a compiler.
- **Capabilities, enforced.** Tools are ordinary Python or TypeScript functions. Each runs in its own worker
  process with a clean environment, limited to the authority its caller was granted: the files it may touch
  (`fs.write("src/**")`), the hosts it may reach (`net("api.example.com")`) and the programs it may start
  (`shell("git")`). Kinds you make up, like `db.write`, are enforced as whatever `ganymede.toml` maps them to.
- **Budgets.** `within { cost: $0.50, time: 5min, calls: 20, tokens: 60k }` on a flow, an agent or a block, with
  an optional `on_exceed` fallback. `gmd estimate` shows the worst case before you spend anything.
- **Failures and feedback as values.** `try` turns a failed agent, tool or sub-flow into
  `ok(value) | failed(Error)`, and `human.review` hands a person's rejection reason back to the flow, so it can
  revise instead of stopping, or lets them approve their own edited version. `match` makes sure every outcome is handled.
- **Durable runs.** Every model call, tool call and human decision is recorded in SQLite, so a run can wait days
  for approval, survive a crash, and resume by replaying finished steps instead of re-running them. A flow can
  ask a person a typed question (`human.ask`), wait for an outside event with a timeout (`event.wait`) or sleep
  (`time.sleep`), and any run can be cancelled. With a key
  set, what the journal holds is encrypted (AES-256-GCM), and a run whose journal was tampered with is not
  resumed.
- **Serve it.** `gmd serve` exposes an HTTP API to start runs, approve or reject paused ones (with an approver
  token that sees only what it is asked to decide), answer their questions, send them events and cancel them,
  plus signed webhooks and schedules. It wakes runs whose wait is over.
- **Editor support.** A language server (`gmd lsp`) with diagnostics, hover, go-to-definition and completion,
  and a VS Code extension.

## Installation

ganymede-flow needs Python 3.12 or newer.

```sh
pip install ganymede-flow-cli
```

This installs the `gmd` command and the engine. To use ganymede-flow only as a library from Python, without the
command line, install `ganymede-flow` instead.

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

## Quick start

```sh
gmd new my-app
cd my-app
gmd doctor                                  # what is set up, what is missing, and how to fix it
gmd run src/main.gmd triage "I was charged twice!" --mock mock.json --yes
```

That last command replays a recorded model script, so it needs no API key. To call the model for real, set
`ANTHROPIC_API_KEY` and drop `--mock mock.json --yes`:

```sh
gmd estimate src/main.gmd                   # the worst case in calls, tokens, time and cost
gmd run src/main.gmd triage "I was charged twice!"
```

If the run stops at `human.approve`, answer at the console, or later with `gmd resume RUN_ID --approve`.

The journal is a SQLite file by default; for several servers, put it in [PostgreSQL](https://github.com/ziv-shapira/ganymede-flow/blob/main/docs/journal.md#a-journal-in-postgresql)
(`pip install "ganymede-flow[postgres]"`). To see runs in Jaeger, Tempo or another OpenTelemetry tool, set
`OTEL_EXPORTER_OTLP_ENDPOINT` ([observability.md](https://github.com/ziv-shapira/ganymede-flow/blob/main/docs/observability.md)).

### Commands

| Command | What it does |
|---|---|
| `gmd new` | Create a project with an example flow. |
| `gmd doctor` | Check Python, the API key, models, the journal, and every `.gmd` file and its tools. |
| `gmd check` | Type- and capability-check `.gmd` files, like a compiler. |
| `gmd estimate` | Show a flow's worst case before running it. |
| `gmd test` | Run the `test` declarations of `.gmd` files, with mocked agents, tools and people (`-k NAME` picks some). |
| `gmd eval` | Run a flow over a JSONL file of cases, score each result with one or more scorer flows (optionally over repeated runs), and compare with an earlier eval. |
| `gmd run` / `gmd resume` | Start a run; continue one that paused or stopped (`--approve`, `--answer VALUE`, ...). `--stream` prints the run's [events](https://github.com/ziv-shapira/ganymede-flow/blob/main/docs/streaming.md), the model's text included, as JSON lines. |
| `gmd signal` / `gmd cancel` | Send an event to a run waiting in `event.wait`; cancel a run for good. |
| `gmd runs` / `gmd show` | List runs; show one step by step. |
| `gmd threads` | List threads; show what one remembers (`show ID`); forget it (`clear ID`). |
| `gmd journal keygen` / `encrypt` / `rekey` | Make a key for encrypting the journal (`GANYMEDE_JOURNAL_KEY`); encrypt runs written before it was set; change the key. |
| `gmd serve` | Serve a project over HTTP, with [server-sent events](https://github.com/ziv-shapira/ganymede-flow/blob/main/docs/http-api.md#get-runsrun_idstream) for following a run. |
| `gmd lsp` | Run the language server (used by editors). |

### Testing and evals

Tests live next to the flows they check, and answer every model, tool and person themselves (see
[Tests](docs/language.md#tests)):

```
test "urgent tickets wait for approval" {
  mock classify(m) = { category: billing, urgency: urgent, summary: "Charged twice" }
  mock draft_reply(t, m) = "Sorry about that"
  mock human.approve(v) = approved
  expect triage("I was charged twice!") == "Sorry about that"
  expect calls(human.approve) == 1
}
```

`gmd test` runs them all, with no API key, and exits 1 if one fails.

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

A `--mock` script gives each agent a list of answers, used in order (the last one repeats). An entry
`{"when": {...}, "answer": ...}` answers instead every call whose arguments match: `when` names some of the
agent's parameters, and a record matches on the fields it gives. It is not used up, so one script can serve
many cases:

```json
{"classify": [{"when": {"m": "The app crashes"}, "answer": {"category": "bug", "urgency": "routine", "summary": "Crash"}},
              {"category": "billing", "urgency": "routine", "summary": "Money"}]}
```

## Using ganymede-flow from Python

```python
import ganymede_flow

with ganymede_flow.load("my-app") as app:            # a project folder, or a single .gmd file
    r = app.run("triage", "I was charged twice!")
    if r.suspended:                                  # waiting at human.approve
        r = app.resume(r.run_id, approve=True)
    print(r.result)
```

Runs started from Python use the same checks, budgets, journal and sandbox as `gmd run`.

## Documentation

- [Language reference](https://github.com/ziv-shapira/ganymede-flow/blob/main/docs/language.md): syntax, types,
  capabilities, budgets, imports, and every diagnostic code
- [Python API](https://github.com/ziv-shapira/ganymede-flow/blob/main/docs/python-api.md)
- [HTTP API](https://github.com/ziv-shapira/ganymede-flow/blob/main/docs/http-api.md) for `gmd serve`
- [Security model](https://github.com/ziv-shapira/ganymede-flow/blob/main/docs/security.md): read it before
  exposing `gmd serve` or running tools you did not write
- [Run journal](https://github.com/ziv-shapira/ganymede-flow/blob/main/docs/journal.md): its format, how it
  stays compatible across upgrades, encryption, and keeping it in PostgreSQL
- [Streaming](https://github.com/ziv-shapira/ganymede-flow/blob/main/docs/streaming.md): a run's events and the model's text as they happen
- [Traces](https://github.com/ziv-shapira/ganymede-flow/blob/main/docs/observability.md): sending runs to an OpenTelemetry collector
- [Changelog](https://github.com/ziv-shapira/ganymede-flow/blob/main/CHANGELOG.md)
- [Product requirements (PRD)](https://github.com/ziv-shapira/ganymede-flow/blob/main/prd/PRD.md): the source
  of truth for scope, requirements and non-goals

The stable interfaces are the language (versioned in `ganymede.toml`), the Python API, the HTTP API and the
journal format; everything else is internal.

## Editor support

The VS Code extension is attached to each
[GitHub release](https://github.com/ziv-shapira/ganymede-flow/releases) as a `.vsix` file. Download it, then
install it with the file's name (`ganymede-vscode-VERSION.vsix`):

```sh
code --install-extension ganymede-vscode-VERSION.vsix
```

It uses `gmd lsp`, so `gmd` must be installed. Any editor with a language-server client can use `gmd lsp`
directly.

## Contributing

Contributions are welcome: bug reports, fixes, documentation and examples. See
[CONTRIBUTING.md](https://github.com/ziv-shapira/ganymede-flow/blob/main/CONTRIBUTING.md) for how to set up a
development environment, run the tests and open a pull request. Report bugs and ask questions in
[GitHub Issues](https://github.com/ziv-shapira/ganymede-flow/issues).

## License

ganymede-flow is released under the
[Apache License 2.0](https://github.com/ziv-shapira/ganymede-flow/blob/main/LICENSE); see also
[NOTICE](https://github.com/ziv-shapira/ganymede-flow/blob/main/NOTICE). Releases up to and including 0.13.0 were
published under the MIT License.
