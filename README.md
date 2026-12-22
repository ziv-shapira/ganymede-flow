<h1><img src="https://raw.githubusercontent.com/ziv-shapira/ganymede-flow/main/docs/logo/logo.svg" alt="ganymede-flow" width="300"></h1>

[![PyPI](https://img.shields.io/pypi/v/ganymede-flow-cli.svg)](https://pypi.org/project/ganymede-flow-cli/)
[![Python versions](https://img.shields.io/pypi/pyversions/ganymede-flow.svg)](https://pypi.org/project/ganymede-flow/)
[![CI](https://github.com/ziv-shapira/ganymede-flow/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/ziv-shapira/ganymede-flow/actions/workflows/ci.yml)
[![License: Apache 2.0](https://img.shields.io/badge/license-Apache%202.0-blue.svg)](https://github.com/ziv-shapira/ganymede-flow/blob/main/LICENSE)

<a href="https://lounge.ai/@ziv-shapira"><img src="https://lounge.ai/api/badge/ziv-shapira" alt="Ziv Shapira on AI Lounge" height="28"></a>

**Typed agent workflows you can put into production.**

Write an LLM workflow in a small, checked language, and know before it runs what each agent returns, what the run
can cost at worst, what its tools may touch and where a person signs off. Then run it durably: it waits days for
an approval, survives a crash and never pays twice for work it already did.

**[▶ Try it in your browser](https://ziv-shapira.github.io/ganymede-flow/)**, nothing to install and no API key
&nbsp;·&nbsp; **[Build a project in a minute](#get-a-working-project-in-a-minute)**
&nbsp;·&nbsp; **[Install](#installation)**

## Get a working project in a minute

In [Claude Code](https://claude.com/claude-code), answer a few questions and end up with a project that checks,
passes its tests and runs, without an API key:

![In Claude Code, the ganymede-flow plugin is installed and /ganymede-flow:new-project asks what to build; it shows the spec and the plan, then gmd generate writes the project, and gmd check, test and run pass on it](https://raw.githubusercontent.com/ziv-shapira/ganymede-flow/main/docs/demo/plugin.svg)

```
/plugin install ganymede-flow --marketplace ziv-shapira/ganymede-flow
/ganymede-flow:new-project
```

Claude asks what the project should do, what it may reach and when a person should step in. You approve the spec
and a plan, Claude writes the flows and tests, and `gmd generate` checks them, runs the tests and checks the
budget before it writes a single file. Claude stands in for the model `gmd generate` would otherwise call, so you
need no `ANTHROPIC_API_KEY`. In the recording the conversation is shortened from a real session; every `gmd` line
is real output, made by `python docs/demo/record.py plugin`.

Not using Claude Code? The same minute in a terminal, with a ready-made project and a recorded model:

```sh
pip install ganymede-flow-cli
gmd new my-app
cd my-app
gmd run src/main.gmd triage "I was charged twice!" --mock mock.json --yes
```

## Know what a batch can do before it runs

A night's refund requests go through one flow, the [refund-batch example](examples/refund-batch): look up each
order, let a model assess it, pay small refunds, have a person sign off on anything over $100, and report.

![gmd check finds two mistakes: a verdict the flow never handles, and a sub-flow that can pay although the batch was only allowed to read orders; after the fix, gmd check is clean, gmd estimate shows the worst case growing as 1 + 2n calls, within a budget that grows the same way, and gmd test passes seven tests that reach every match arm](https://raw.githubusercontent.com/ziv-shapira/ganymede-flow/main/docs/demo/batch-check.svg)

`gmd check` catches a model verdict that nothing handles and a flow that could move money it was never allowed to
touch. `gmd estimate` gives the worst case as a formula in the number of tickets, `1 + 2·n` calls and
`$0.0180 + $0.0380·n`, and proves it fits the batch's budget, itself a formula (`calls: 1 + 2 * len(tickets)`),
for any number of tickets. `gmd test` runs seven bad nights (a payment outage, an unknown order, a person saying
no) with no model and no money, and shows every `match` arm was reached.

## Watch it wait for a person, then pick up where it left off

![gmd run settles twelve tickets in parallel and stops with two refunds over $100 waiting for approval; gmd resume --approve replays every finished step from the journal, pays only the two approved refunds, and reports $670.00 refunded](https://raw.githubusercontent.com/ziv-shapira/ganymede-flow/main/docs/demo/batch-run.svg)

The batch settles twelve tickets in parallel and stops with two large refunds waiting for a person, for days if
need be, holding no process. `gmd resume --approve` replays the refunds already paid from the journal instead of
paying them again, pays the two that were approved, and reports the night. The part that does the paying:

```
if d.amount_cents < 1 or d.amount_cents > order.total_cents or order.status != delivered {
  return for_a_person(t.id)                      // the model proposes; the flow checks
}
if d.amount_cents > 10000 {
  match try human.approve({ ticket: t.id, order: order.id, cents: d.amount_cents, reason: d.reason }) {
    failed(e) => return not_refunded(t.id)       // a person said no
    ok(yes)   => {}
  }
}
match try payments.refund(order.id, d.amount_cents) {
  failed(e)   => return refund_failed(t.id)      // one outage fails one refund, not the batch
  ok(receipt) => return refund_paid({ ticket: t.id, order: order.id, cents: d.amount_cents })
}
```

Both recordings are real output with a recorded model, made by `python docs/demo/record.py batch-check batch-run`.

## Or describe it, and let `gmd generate` write it

![gmd generate reads a spec, shows the plan, and writes a project; gmd check and gmd test then pass on it, and gmd run runs its flow until the approval step](https://raw.githubusercontent.com/ziv-shapira/ganymede-flow/main/docs/demo/generate.svg)

A short TOML spec names the tools, the authority each flow holds and the budget. A model writes the agents, flows
and tests, and nothing is written until they check, pass and fit the budget. This part is experimental; see
[how it works](#generating-a-project-from-a-spec-experimental).

## Play with the examples in your browser

The [playground](https://ziv-shapira.github.io/ganymede-flow/) runs the real engine in your browser. Each example
opens with three things to try: run it, break it and watch the checker catch the mistake, and run its tests.

| Open it | What it does |
|---|---|
| [Support triage](https://ziv-shapira.github.io/ganymede-flow/#support-triage) | Sorts a customer message into a typed ticket; urgent ones wait for a person. |
| [Refund batch](https://ziv-shapira.github.io/ganymede-flow/#refund-batch) | Settles a night's refund tickets in parallel; refunds over $100 wait for a person. |
| [Refund desk](https://ziv-shapira.github.io/ganymede-flow/#refund-desk) | A support assistant that may refund orders, with a person approving each refund. |
| [Invoice intake](https://ziv-shapira.github.io/ganymede-flow/#invoice-intake) | Reads an invoice, checks its sums, then waits up to a week for the payment. |
| [Research brief](https://ziv-shapira.github.io/ganymede-flow/#research-brief) | Plans the questions, researches each in parallel, and writes a one-page brief. |
| [PR review](https://ziv-shapira.github.io/ganymede-flow/#pr-review) | Reviews a branch file by file and drafts one review comment for a person to edit. |

The same projects, with their tests and a walkthrough in comments, are in
[examples](https://github.com/ziv-shapira/ganymede-flow/tree/main/examples).

## Why ganymede-flow

An LLM agent that works in a demo tends to break in production. It returns an answer your code can't parse. A
retry loop runs all night and leaves a bill nobody expected. A tool changes something nobody approved. A crash
halfway through means starting over, and the customer gets the same email twice. An agent framework lets you
guard against each of these, but only if you remember to, in every workflow.

ganymede-flow is a small language (`.gmd` files) and a runtime where those guards are part of the language and
are checked by the tool:

- **Typed answers.** Every agent declares its output type; an answer that doesn't fit is rejected and retried.
- **Hard budgets.** `within { cost: $0.50 }` is a limit the run cannot pass, and `gmd estimate` shows the worst
  case before you spend anything.
- **Least authority.** Tools declare the files, hosts and programs they may touch, and the checker proves a flow
  never hands out more than it was granted. While it runs, each tool's worker process refuses anything outside
  that authority: a guard against bugs and a model steering a tool, not a sandbox for code you don't trust.
- **People in the loop.** `await human.approve(ticket)` pauses a run for minutes or days until someone signs off.
- **Durable runs.** Every step is journaled, so a run survives a crash and resumes without redoing finished work.

It is for developers taking LLM automations from prototype to production, such as support triage, review bots,
and research or reporting pipelines, where a wrong answer, a runaway bill or an unapproved action costs
something real.

![How ganymede-flow compares with Pydantic AI, LangGraph, Temporal, DBOS, Restate, Inngest and plain Python: it checks typed answers, handled outcomes, tool authority and the worst-case cost before a run; the others enforce some of these while it runs or leave them to your code, and they let you run any Python in a step, which ganymede-flow does not](https://raw.githubusercontent.com/ziv-shapira/ganymede-flow/main/docs/comparison/matrix.svg)

Other tools enforce some of these while a run is going, or leave them to your code. ganymede-flow also proves
them before it starts. The last row is the trade: no arbitrary Python inside a flow, and a small ecosystem. The
[comparison](https://github.com/ziv-shapira/ganymede-flow/blob/main/docs/comparison.md) has the sources and the
detail behind every cell.

---

The rest of this page is the detail: what the language can do, how it compares, installing, the commands,
testing and evals, generating projects, using it from Python, and where the docs are.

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
  where the cost is known. That includes models on your own machine: Ollama, vLLM, llama.cpp and LM Studio need
  no API key (see [local-models](https://github.com/ziv-shapira/ganymede-flow/tree/main/examples/local-models)).
- **Prompts you can maintain.** Write a long prompt as a `"""` block or keep it in its own file
  (`{ file "prompts/classify.md" }`), and shape it with `{for t in tickets}...{end}` and `{if strict}...{end}`.
  Templates are checked against the agent's parameters, and a run keeps the prompt it started with.
- **Fan out in parallel.** `par for t in tickets max 20 { summarize(t) }` runs an agent over a list in parallel
  and keeps the results in order, with `[run] max_parallel` to stay within rate limits.
- **A small, real language.** Records and variants built in flows (`{ t with summary: s }`), arithmetic, text
  joining, `for`, `break`, `match` and imports, so flows rarely need a tool just to shuffle data.
- **Checked before it runs.** Unknown names, type mismatches, unhandled `match` arms, unbounded loops, missing
  `return`s and capability violations are reported with stable error codes, like a compiler.
- **Capabilities, checked and guarded.** Tools are ordinary Python or TypeScript functions. Each runs in its own
  worker process with a clean environment, limited to the authority its caller was granted: the files it may touch
  (`fs.write("src/**")`), the hosts it may reach (`net("api.example.com")`) and the programs it may start
  (`shell("git")`). Kinds you make up, like `db.write`, are enforced as whatever `ganymede.toml` maps them to.
  The worker's checks stop honest code from overreaching, not code written to escape them, and MCP servers run
  outside them: run tools you don't trust in a container
  ([security model](https://github.com/ziv-shapira/ganymede-flow/blob/main/docs/security.md)).
- **Budgets.** `within { cost: $0.50, time: 5min, calls: 20, tokens: 60k }` on a flow, an agent or a block, with
  an optional `on_exceed` fallback. `gmd estimate` shows the worst case before you spend anything.
- **Failures and feedback as values.** `try` turns a failed agent, tool or sub-flow into
  `ok(value) | failed(Error)`, and `human.review` hands a person's rejection reason back to the flow, so it can
  revise instead of stopping, or lets them approve their own edited version. `match` makes sure every outcome is handled.
- **Durable runs.** Every model call, tool call and human decision is recorded in SQLite, so a run can wait days
  for approval, survive a crash, and resume by replaying finished steps instead of re-running them. A flow can
  ask a person a typed question (`human.ask`), wait for an outside event with a timeout (`event.wait`, showing
  a value such as a payment link meanwhile) or sleep
  (`time.sleep`), and any run can be cancelled. With a key
  set, what the journal holds is encrypted (AES-256-GCM), and a run whose journal was tampered with is not
  resumed.
- **Serve it.** `gmd serve` exposes an HTTP API to start runs, approve or reject paused ones (with an approver
  token that sees only what it is asked to decide), answer their questions, send them events and cancel them,
  plus signed webhooks (Stripe's among them) and schedules. It wakes runs whose wait is over.
- **Editor support.** A language server (`gmd lsp`) with diagnostics, hover, go-to-definition and completion,
  and a VS Code extension.

## Why a new language?

A new language has a real cost: new syntax, a new editor extension, and no answers on Stack Overflow yet. It
pays off when you want the guarantees above **checked by a tool** rather than kept by discipline. Here is how
ganymede-flow compares with what you might use instead, and when the alternative is the better choice.

- **Plain Python, with Pydantic or Instructor.** It is the most flexible option and there is nothing new to learn.
  Typed answers are easy, but budgets, limits on what a tool may touch, pausing for a person and resuming after a
  crash are code you write and maintain yourself. Choose it for a short script, or when the workflow is mostly
  ordinary code with a model call or two.
- **LangGraph.** A Python library for agent graphs, with checkpointing, human-in-the-loop interrupts and a large
  ecosystem of integrations. Because each step is arbitrary Python, nothing checks before a run what a step may
  touch or what the whole run may cost. Choose it when you need those integrations or arbitrary Python in every
  step.
- **Temporal, or another durable-execution engine.** Proven durable workflows in general-purpose languages, with
  a Temporal service to run. It is not built around models: typed answers, prompts, and token and cost budgets
  are yours to add. Choose it when the workflow is mostly business process with a few model calls, or you
  already run Temporal.
- **Pydantic AI, with DBOS, Restate, Inngest or Temporal for durability.** Typed answers, usage and dollar limits
  that stop a run while it goes, tool approvals, and runs that survive a crash, in plain Python. Nothing checks
  before a run what a tool may touch, and there is no worst-case estimate. Choose it when you want no new language
  and are happy to keep permissions in your own code; for most teams today it is the strongest alternative.
- **BAML.** A language for typed LLM functions (prompts with schemas) that you call from your own code. The
  workflow around those calls, meaning control flow, approvals, budgets and durability, stays in your
  application. ganymede-flow's agents cover similar ground, and the flow around them is written and checked in
  the same language.

Choose ganymede-flow when a workflow is mostly model calls, tools and decisions, and you want to know before it
runs what it may touch, what it can cost at worst, and that every outcome is handled. It is deliberately not a
general-purpose language: logic that belongs in a program goes in tools written in Python or TypeScript.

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
gmd test                                    # the example's tests, with the model mocked
gmd estimate src/main.gmd                   # the worst case in calls, tokens, time and cost
gmd run src/main.gmd triage "I was charged twice!" --mock mock.json --yes
```

None of these needs an API key: the last one replays a recorded model script. To call the model for real, set
`ANTHROPIC_API_KEY` and drop `--mock mock.json --yes`:

```sh
gmd run src/main.gmd triage "I was charged twice!"
```

If the run stops at `human.approve`, answer at the console, or later with `gmd resume RUN_ID --approve`.

The journal is a SQLite file by default; for several servers, put it in [PostgreSQL](https://github.com/ziv-shapira/ganymede-flow/blob/main/docs/journal.md#a-journal-in-postgresql)
(`pip install "ganymede-flow[postgres]"`), or for a small one you can read as plain JSON, in [TinyDB](https://github.com/ziv-shapira/ganymede-flow/blob/main/docs/journal.md#where-the-journal-is-kept)
(`pip install "ganymede-flow[tinydb]"`). To see runs in Jaeger, Tempo or another OpenTelemetry tool, set
`OTEL_EXPORTER_OTLP_ENDPOINT` ([observability.md](https://github.com/ziv-shapira/ganymede-flow/blob/main/docs/observability.md)).

Rather answer a few questions than write anything? See [a project in a minute with Claude Code](#get-a-working-project-in-a-minute).

### Commands

| Command | What it does |
|---|---|
| `gmd new` | Create a project with an example flow, its tests, a dollar budget and model prices. |
| `gmd generate` | (Experimental) Build a project from a TOML spec: types, agents, flows and tests written by a model, then checked, tested and budget-checked before anything is written; `--add` puts the flows into a project you already have. See [generate.md](https://github.com/ziv-shapira/ganymede-flow/blob/main/docs/generate.md). |
| `gmd doctor` | Check Python, the API key, models, the journal, and every `.gmd` file and its tools. |
| `gmd check` | Type- and capability-check `.gmd` files, like a compiler. |
| `gmd estimate` | Show a flow's worst case before running it. |
| `gmd test` | Run the `test` declarations of `.gmd` files, with mocked agents, tools and people (`-k NAME` picks some). |
| `gmd eval` | Run a flow over a JSONL file of cases, score each result with one or more scorer flows (optionally over repeated runs), and compare with an earlier eval. |
| `gmd run` / `gmd resume` | Start a run (an argument that isn't `Text` is JSON, or `"@FILE"` to read the JSON from a file); continue one that paused or stopped (`--approve`, `--answer VALUE`, ...). `--stream` prints the run's [events](https://github.com/ziv-shapira/ganymede-flow/blob/main/docs/streaming.md), the model's text included, as JSON lines. |
| `gmd signal` / `gmd cancel` | Send an event to a run waiting in `event.wait`; cancel a run for good. |
| `gmd runs` / `gmd show` | List runs; show one step by step. `gmd runs --summary` shows per flow how many runs failed and what they cost on average. |
| `gmd threads` | List threads; show what one remembers (`show ID`); forget it (`clear ID`). |
| `gmd journal keygen` / `encrypt` / `rekey` | Make a key for encrypting the journal (`GANYMEDE_JOURNAL_KEY`); encrypt runs written before it was set; change the key. |
| `gmd serve` | Serve a project over HTTP, with [server-sent events](https://github.com/ziv-shapira/ganymede-flow/blob/main/docs/http-api.md#get-runsrun_idstream) for following a run, an [approval page](https://github.com/ziv-shapira/ganymede-flow/blob/main/docs/approvals.md) for approvers, and messages to Slack or your own service when a run needs someone. |
| `gmd mcp` | Serve a project's flows as tools to Claude, Cursor or any [MCP](https://github.com/ziv-shapira/ganymede-flow/blob/main/docs/mcp.md) client. A flow that needs approval comes back suspended; only a person can approve it. |
| `gmd lsp` | Run the language server (used by editors). |

### Testing and evals

Tests live next to the flows they check, and answer every model, tool and person themselves (see
[Tests](https://github.com/ziv-shapira/ganymede-flow/blob/main/docs/language.md#tests)):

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

A `--mock` script gives each agent a list of answers, used in order (the last one repeats). An entry
`{"when": {...}, "answer": ...}` answers instead every call whose arguments match: `when` names some of the
agent's parameters, and a record matches on the fields it gives. It is not used up, so one script can serve
many cases:

```json
{"classify": [{"when": {"m": "The app crashes"}, "answer": {"category": "bug", "urgency": "routine", "summary": "Crash"}},
              {"category": "billing", "urgency": "routine", "summary": "Money"}]}
```

### Generating a project from a spec (experimental)

Describe what you want in a short TOML spec, and `gmd generate` writes the project. A model drafts the agents,
flows, tests and mock script; the tools and the authority each flow holds come straight from your spec, so the
model cannot widen them. You approve the plan first, and nothing is written unless the draft checks, its tests
pass, every flow has a test and its worst case fits your budget.

```toml
[project]
name = "review-bot"
purpose = "Review a GitHub pull request: rate its risk, and have a person approve the risky ones."

[budget]
calls = 12

[[tool]]
name = "gh.pr_diff"
params = "repo: Text, pr: Int"
returns = "Text"
needs = ["net"]

[[flow]]
name = "review"
params = "repo: Text, pr: Int"
returns = "Text"
steps = "Fetch the pull request's diff, review it with review_diff, and return the review."
authority = ['net("api.github.com")']       # the only thing this flow may reach
```

The [recording](#or-describe-it-and-let-gmd-generate-write-it) uses scripted model answers; with `ANTHROPIC_API_KEY` set, drop `--mock` and a
real model writes the draft. It is experimental: read what it wrote before you rely on it. See
[generate.md](https://github.com/ziv-shapira/ganymede-flow/blob/main/docs/generate.md) and the [example specs](https://github.com/ziv-shapira/ganymede-flow/tree/main/examples/specs).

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

- [Playground](https://ziv-shapira.github.io/ganymede-flow/): check, test and run the examples in your browser
- [Examples](https://github.com/ziv-shapira/ganymede-flow/tree/main/examples): complete projects with tests (a PR
  reviewer, a research brief, a refund desk with approvals, invoice intake that waits for payment, a Stripe
  checkout with a BUY link)
- [Why a language, not a library](https://github.com/ziv-shapira/ganymede-flow/blob/main/docs/why-a-language.md):
  what a checker can prove that a framework cannot, what a new language costs, and when to use something else
- [Comparison](https://github.com/ziv-shapira/ganymede-flow/blob/main/docs/comparison.md): ganymede-flow next to
  plain Python, Pydantic AI, LangGraph, Temporal, DBOS, Restate, Inngest and BAML
- [Language reference](https://github.com/ziv-shapira/ganymede-flow/blob/main/docs/language.md): syntax, types,
  capabilities, budgets, imports, and every diagnostic code
- [Writing `.gmd` with a coding agent](https://github.com/ziv-shapira/ganymede-flow/blob/main/docs/writing-gmd.md):
  a block to paste into `CLAUDE.md` or `AGENTS.md`, and the mistakes agents make most. Agents should run
  `gmd check` after every edit and fix what it reports by code, the way they loop on a compiler. The docs site also
  serves [`llms.txt`](https://ziv-shapira.github.io/ganymede-flow/llms.txt) and
  [`llms-full.txt`](https://ziv-shapira.github.io/ganymede-flow/llms-full.txt)
- [Python API](https://github.com/ziv-shapira/ganymede-flow/blob/main/docs/python-api.md)
- [HTTP API](https://github.com/ziv-shapira/ganymede-flow/blob/main/docs/http-api.md) for `gmd serve`
- [MCP](https://github.com/ziv-shapira/ganymede-flow/blob/main/docs/mcp.md): `gmd mcp` offers your flows as tools to
  MCP clients, with budgets and human approval kept
- [Approvals](https://github.com/ziv-shapira/ganymede-flow/blob/main/docs/approvals.md): messages when a run
  needs a person, the approval page, and `gmd runs --summary`
- [Deployment](https://github.com/ziv-shapira/ganymede-flow/blob/main/docs/deployment.md): `gmd serve` in Docker or
  under systemd, with the journal kept, secrets from the environment and TLS in front
- [Security model](https://github.com/ziv-shapira/ganymede-flow/blob/main/docs/security.md): read it before
  exposing `gmd serve` or running tools you did not write
- [Run journal](https://github.com/ziv-shapira/ganymede-flow/blob/main/docs/journal.md): its format, how it
  stays compatible across upgrades, encryption, and the SQLite, PostgreSQL, TinyDB and in-memory backends
- [Streaming](https://github.com/ziv-shapira/ganymede-flow/blob/main/docs/streaming.md): a run's events and the model's text as they happen
- [Traces](https://github.com/ziv-shapira/ganymede-flow/blob/main/docs/observability.md): sending runs to an OpenTelemetry collector
- [Changelog](https://github.com/ziv-shapira/ganymede-flow/blob/main/CHANGELOG.md)
- [Product requirements (PRD)](https://github.com/ziv-shapira/ganymede-flow/blob/main/prd/PRD.md): the source
  of truth for scope, requirements and non-goals

The stable interfaces are the language (versioned in `ganymede.toml`), the Python API, the HTTP API and the
journal format; everything else is internal. ganymede-flow is young (its first release was on 1 December 2026) and
maintained by one person, so expect the stable interfaces to keep growing, and the rough edges that come with
few users so far; [issues](https://github.com/ziv-shapira/ganymede-flow/issues) are very welcome.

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

ganymede-flow is a community project, and contributions are welcome: bug reports, fixes, documentation, examples
and proposals. See [CONTRIBUTING.md](https://github.com/ziv-shapira/ganymede-flow/blob/main/CONTRIBUTING.md) for how
to set up a development environment, run the tests, propose a change and open a pull request. Ask questions in
[GitHub Discussions](https://github.com/ziv-shapira/ganymede-flow/discussions), report bugs in
[GitHub Issues](https://github.com/ziv-shapira/ganymede-flow/issues), and report security problems privately as
[SECURITY.md](https://github.com/ziv-shapira/ganymede-flow/blob/main/SECURITY.md) explains. Everyone taking part
follows the [code of conduct](https://github.com/ziv-shapira/ganymede-flow/blob/main/CODE_OF_CONDUCT.md).

## License

ganymede-flow is released under the
[Apache License 2.0](https://github.com/ziv-shapira/ganymede-flow/blob/main/LICENSE); see also
[NOTICE](https://github.com/ziv-shapira/ganymede-flow/blob/main/NOTICE). Releases up to and including 0.13.0 were
published under the MIT License.
