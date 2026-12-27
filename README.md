<h1><img src="https://raw.githubusercontent.com/ziv-shapira/ganymede-flow/main/docs/logo/logo.svg" alt="ganymede-flow" width="300"></h1>

[![PyPI](https://img.shields.io/pypi/v/ganymede-flow-cli.svg)](https://pypi.org/project/ganymede-flow-cli/)
[![Python versions](https://img.shields.io/pypi/pyversions/ganymede-flow.svg)](https://pypi.org/project/ganymede-flow/)
[![CI](https://github.com/ziv-shapira/ganymede-flow/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/ziv-shapira/ganymede-flow/actions/workflows/ci.yml)
[![License: Apache 2.0](https://img.shields.io/badge/license-Apache%202.0-blue.svg)](https://github.com/ziv-shapira/ganymede-flow/blob/main/LICENSE)

<a href="https://lounge.ai/@ziv-shapira"><img src="https://lounge.ai/api/badge/ziv-shapira" alt="Ziv Shapira on AI Lounge" height="28"></a>

**Know what your AI agent can spend and touch before it runs.**

Write an LLM workflow in a small, checked language. Before it runs, `gmd` tells you the most it can cost, what its
tools may reach, and which outcomes you forgot to handle. Then it runs durably: it waits days for a person's
approval, survives a crash, and doesn't repeat work it already finished.

**[▶ Try it in your browser](https://ziv-shapira.github.io/ganymede-flow/#refund-batch)**, nothing to install and no API key

**[Build your own by describing it](#get-a-working-project-in-a-minute)** in Claude Code, with no need to learn the language

## Catch the expensive mistake before it runs

One flow settles a night's refund requests: look up each order, let a model assess it, pay small refunds, and have
a person sign off on anything over $100.

![gmd check finds two mistakes: a verdict the flow never handles, and a sub-flow that can pay although the batch was only allowed to read orders; after the fix, gmd check is clean, gmd estimate shows the worst case growing as 1 + 2n calls, within a budget that grows the same way, and gmd test passes seven tests that reach every match arm](https://raw.githubusercontent.com/ziv-shapira/ganymede-flow/main/docs/demo/batch-check.svg)

- **`gmd check`** finds a model verdict that nothing handles, and a flow that could move money it was never allowed
  to touch.
- **`gmd estimate`** gives the worst case as a formula, `$0.0180 + $0.0380·n` for `n` tickets, and shows it fits the
  budget for any number of them.
- **`gmd test`** runs seven bad nights, such as a payment outage or a person saying no, with no model and no money.

## Get a working project in a minute

**In [Claude Code](https://claude.com/claude-code)?** Say what you want and Claude builds it, tool code
included. You see what it can cost, what it can reach and when it asks you, with no need to know the language:

```
/plugin install ganymede-flow --marketplace ziv-shapira/ganymede-flow
/ganymede-flow:new-project
```

![In Claude Code, the ganymede-flow plugin is installed and /ganymede-flow:new-project asks what to build; it shows what the workflow can cost, what it can reach and when it asks you, then gmd generate writes the project, a tool reads real GitHub issues, and the run stops for approval before saving](https://raw.githubusercontent.com/ziv-shapira/ganymede-flow/main/docs/demo/plugin.svg)

The conversation in this recording is an illustration; every `gmd` line is real output. To change a project later, use
`/ganymede-flow:change`: it shows what changed in those limits.

**On the command line?** Start from a small example, and edit its `.gmd` file yourself:

```sh
pip install ganymede-flow-cli
gmd new my-app
cd my-app
gmd test                          # two tests, with the model mocked
gmd estimate src/main.gmd         # the most a run can cost
gmd run src/main.gmd triage "I was charged twice!" --mock mock.json --yes
```

None of this needs an API key. To call a real model, set `ANTHROPIC_API_KEY` (in PowerShell,
`$env:ANTHROPIC_API_KEY = "..."`) and drop `--mock mock.json --yes`. Any OpenAI-compatible API works
too, including [models on your own machine](https://github.com/ziv-shapira/ganymede-flow/tree/main/examples/local-models).

## It waits for a person, then picks up where it left off

![gmd run settles twelve tickets in parallel and stops with two refunds over $100 waiting for approval; gmd resume --approve replays every finished step from the journal, pays only the two approved refunds, and reports $670.00 refunded](https://raw.githubusercontent.com/ziv-shapira/ganymede-flow/main/docs/demo/batch-run.svg)

The batch stops with two large refunds waiting, for days if need be, holding no process. `gmd resume --approve`
replays the refunds already paid from the journal instead of paying them again. The part that does the paying:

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

The [whole example](https://github.com/ziv-shapira/ganymede-flow/tree/main/examples/refund-batch) has its tests and a walkthrough. All the recordings here are
real `gmd` output with a recorded model.

## What you get

- **Hard budgets.** `within { cost: $0.50 }` stops a run before a model call that could pass the limit, using the
  prices you set.
- **Least authority.** Tools declare the files, hosts and programs they may touch, and the checker proves a flow never
  hands out more than it was granted. At run time this guards against bugs and a misled model; it is
  [not a sandbox for code you don't trust](https://github.com/ziv-shapira/ganymede-flow/blob/main/docs/security.md).
- **Typed answers.** An answer that doesn't fit its declared type is rejected and retried.
- **People in the loop.** `await human.approve(ticket)` pauses a run until someone signs off.
- **Durable runs.** Every step is journaled, so a run resumes after a crash without redoing finished work.

Tools are ordinary Python or TypeScript functions. There is more: parallel work, memory, evals, an HTTP server, MCP and
an editor extension, all in [the feature list](https://github.com/ziv-shapira/ganymede-flow/blob/main/docs/features.md).

## How it compares

**If an AI is writing it for you.** Claude can write you a Python script just as fast. The difference is what you have
to take on trust. Here, `gmd` works out the most a run can cost and holds its tools to the files, sites and programs you
approved, so you check a short label instead of all the code. You still rely on Claude for what the tools do within
those limits. If the task is open-ended and the agent should pick its own steps, use the Claude Agent SDK. If you want a
visual editor, use n8n. [More on that choice](https://github.com/ziv-shapira/ganymede-flow/blob/main/docs/comparison.md#if-an-ai-writes-it-for-you).

**If you are choosing a framework to code in:**

![How ganymede-flow compares with Pydantic AI, LangGraph, Temporal, DBOS, Restate, Inngest and plain Python: it checks typed answers, handled outcomes, tool authority and the worst-case cost before a run; the others enforce some of these while it runs, for some tools, or leave them to your code, and they let you run any Python in a step, which ganymede-flow does not](https://raw.githubusercontent.com/ziv-shapira/ganymede-flow/main/docs/comparison/matrix.svg)

A new language has a real cost: few ready-made integrations, no arbitrary Python inside a flow, and new syntax. Claude
can write it for you, but you may still have to debug a language you don't know. It pays off when a workflow is mostly
model calls, tools and decisions, and a wrong answer, a runaway bill or an unapproved action costs something real.
Otherwise:

- **A short script, or mostly ordinary code:** plain Python with Pydantic or Instructor.
- **Agents in Python, no new language:** Pydantic AI, with DBOS, Restate, Inngest or Temporal for durability. For most
  teams today this is the strongest alternative.
- **Many integrations:** LangGraph.
- **Mostly business process, few model calls:** Temporal.

See the [full comparison, with sources](https://github.com/ziv-shapira/ganymede-flow/blob/main/docs/comparison.md) and [why this is a language and not a library](https://github.com/ziv-shapira/ganymede-flow/blob/main/docs/why-a-language.md).

## Installation

`pip install ganymede-flow-cli` needs Python 3.12 or newer; tools written in TypeScript also need Node.js 22.6 or newer.
For the library alone, install `ganymede-flow`. If `gmd` is not found, use `python -m ganymede_flow_cli`. More, including
the VS Code extension, is in [the `gmd` command](https://github.com/ziv-shapira/ganymede-flow/blob/main/docs/cli.md).

## Documentation

- **Start:** [examples](https://github.com/ziv-shapira/ganymede-flow/tree/main/examples) · [the `gmd` command](https://github.com/ziv-shapira/ganymede-flow/blob/main/docs/cli.md) · [language reference](https://github.com/ziv-shapira/ganymede-flow/blob/main/docs/language.md) ·
  [writing `.gmd` with a coding agent](https://github.com/ziv-shapira/ganymede-flow/blob/main/docs/writing-gmd.md) · [generating a project from a spec](https://github.com/ziv-shapira/ganymede-flow/blob/main/docs/generate.md) (experimental)
- **Use it in your app:** [Python API](https://github.com/ziv-shapira/ganymede-flow/blob/main/docs/python-api.md) · [HTTP API](https://github.com/ziv-shapira/ganymede-flow/blob/main/docs/http-api.md) · [MCP](https://github.com/ziv-shapira/ganymede-flow/blob/main/docs/mcp.md) ·
  [streaming](https://github.com/ziv-shapira/ganymede-flow/blob/main/docs/streaming.md)
- **Run it for real:** [security model](https://github.com/ziv-shapira/ganymede-flow/blob/main/docs/security.md) · [deployment](https://github.com/ziv-shapira/ganymede-flow/blob/main/docs/deployment.md) · [approvals](https://github.com/ziv-shapira/ganymede-flow/blob/main/docs/approvals.md) ·
  [run journal](https://github.com/ziv-shapira/ganymede-flow/blob/main/docs/journal.md) · [traces](https://github.com/ziv-shapira/ganymede-flow/blob/main/docs/observability.md)
- **Project:** [changelog](https://github.com/ziv-shapira/ganymede-flow/blob/main/CHANGELOG.md) · [product requirements](https://github.com/ziv-shapira/ganymede-flow/blob/main/prd/PRD.md)

## Status and contributing

ganymede-flow is young (first released on 1 December 2026) and maintained by one person. The language, Python API, HTTP
API and journal format are versioned and documented as stable; expect rough edges elsewhere.

If you try it, I'd like to hear what got in your way: open an [issue](https://github.com/ziv-shapira/ganymede-flow/issues) or a
[discussion](https://github.com/ziv-shapira/ganymede-flow/discussions). To contribute, see [CONTRIBUTING.md](https://github.com/ziv-shapira/ganymede-flow/blob/main/CONTRIBUTING.md) and the
[code of conduct](https://github.com/ziv-shapira/ganymede-flow/blob/main/CODE_OF_CONDUCT.md). Report security problems privately, as
[SECURITY.md](https://github.com/ziv-shapira/ganymede-flow/blob/main/SECURITY.md) explains.

## License

[Apache License 2.0](https://github.com/ziv-shapira/ganymede-flow/blob/main/LICENSE); see also [NOTICE](https://github.com/ziv-shapira/ganymede-flow/blob/main/NOTICE). Releases up to and including
0.13.0 were published under the MIT License.
