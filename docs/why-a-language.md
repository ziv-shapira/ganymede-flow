# Why a language for agent workflows, and not a library

An LLM agent that works in a demo tends to break in production, and it breaks in a few predictable ways. The answer
comes back in a shape your code cannot parse. A retry loop runs all night and leaves a bill nobody expected. A tool
changes something nobody approved. The process dies halfway through, so a rerun starts over, and a customer gets the
same email twice.

None of these is hard to fix once you have seen it. You validate the answer. You cap the retries. You put an approval
in front of the dangerous tool. You journal the steps. The trouble is that each fix is something you must remember, in
every workflow, forever, and nothing tells you when you forgot. I wanted the fixes to be part of the thing you write,
and checked by a tool, the way a compiler checks that you handled every case. That is why ganymede-flow is a small
language, `.gmd` files and a runtime, and not a Python library.

This post is about what a language buys that a library does not, what it costs, and when you should use a library
anyway.

## What a checker can know that a framework cannot

A Python agent framework runs arbitrary code in every step. That is its strength, and it is also why nothing can say,
before the run, what a step may touch or what the whole run may cost: the answer depends on code the framework has
not read. A small language with no arbitrary code in it can be read in full, so a tool can prove things about it.

Here is a flow that gives a reviewer agent a web tool, but grants the agent only the right to read files:

```
tool http.get(url: Text) -> Text needs [net] = python "tools.http:get"

agent reviewer(diff: Text) -> Text
  uses [fs.read]
  tools [http.get]
  { "Review this diff: {diff}" }
```

`gmd check` refuses it before anything runs:

```
error[E031]: tool `http.get` needs [net], but agent `reviewer` does not declare it
  = note: `reviewer` declares uses [fs.read]
  = note: `http.get` is declared at line 2
  = help: add [net] to `uses`, or remove `http.get` from `tools`
```

That check is the whole idea in small. Authority only shrinks as it is handed down: a flow grants some authority to
the agents it calls, an agent holds some of it and passes some to its tools, and the checker proves, for the entire
program, that no step gets more than the step above it was given. Capabilities can carry scopes (`fs.write("src/**")`,
`net("api.example.com")`), and the same rule applies to scopes. A reviewer that is only meant to read a repository
cannot be handed a tool that writes to it by a careless edit three files away.

The same goes for budgets. A flow can say what it is allowed to spend:

```
flow triage(message: Text) -> Text
  within { calls: 10, time: 5min, cost: $0.50 }
```

and `gmd estimate` computes the worst case from the structure of the flow: every loop is bounded (`loop max N` is
required, an unbounded loop is a compile error), so the number of model calls has a ceiling, and with a price for
each model the cost has one too. When the worst case could exceed the budget, `gmd check` says so before the first
call:

```
warning[B001]: flow `triage` can exceed its budget in the worst case: time 2m30s > 2m
```

Two honest limits. The estimate is a worst case under assumptions you can read and change (so many input tokens per
call, so many output tokens, so many retries), not a promise about what a run will cost. And the budget is not only
a prediction: at run time, no model call starts if its worst case could push an enclosing budget past a limit, so a
limit is one the run cannot pass, whatever the estimate said.

## The checker is also for the agent that writes the flow

More and more workflows are written by coding agents. A new language is a bad fit for a model that has never seen it,
and I expected this to be the weak point. It turns out that a checker with stable error codes is what such an agent
needs: it writes a little, runs `gmd check`, reads `E013` (a `match` that leaves a variant out) or `E020` (a loop with
no bound), and fixes it, the way it loops on a compiler. The repository ships a short
[guide](https://github.com/ziv-shapira/ganymede-flow/blob/main/docs/writing-gmd.md) to paste into `CLAUDE.md` or
`AGENTS.md` for exactly this. It is not as good as a language the model was trained on. It is better than no
feedback at all, and a Python framework gives an agent no equivalent of "you forgot to handle the rejected case".

## Durable runs and people in the loop

Two more things are easier as part of the language than as code you write around it.

**Waiting for a person.** `await human.approve(ticket)` pauses a run, and the run holds no process while it waits, so
a wait can last days. Approval is a value in the flow's types: `human.review` returns `approved`, `edited(value)` or
`rejected(reason)`, and the checker makes you handle every one of them.

**Surviving a crash.** Every model call, tool call and human decision is recorded in a journal. A run that dies resumes
by replaying finished steps instead of repeating them, so the customer is not emailed twice. The one case the journal
cannot know is a tool call that was cut off midway: it may or may not have happened. A tool declared `idempotent` is
re-run; any other is refused until you look at the run and decide. That is a rule the tool declaration carries, not
something to remember at 2 a.m.

## What it costs

A new language has real costs, and I would rather list them than have you find them.

- **New syntax, and no answers on Stack Overflow.** You will read the reference more than you want to. Coding agents
  need the guide above.
- **It is not general-purpose, on purpose.** There are no classes, no `while`, no exceptions, and no arbitrary code in
  a flow. Logic that belongs in a program goes in tools written in Python or TypeScript. If most of your workflow is
  ordinary code with a model call or two, you do not want this.
- **The guarantees have edges.** Tools run in separate worker processes limited to the authority their caller was
  granted, but a capability kind you invent (`db.write`) is only as enforced as the mapping you write for it, and a
  tool that runs on an MCP server runs outside the sandbox. The checker reports both, once each, so you know. Read the
  [security model](https://github.com/ziv-shapira/ganymede-flow/blob/main/docs/security.md) before you run tools you did
  not write.
- **It is young, and one person's project.** The language is versioned and the stable interfaces are documented, but
  there is no ecosystem of integrations.

## When to use something else

- **Plain Python with Pydantic or Instructor** for a short script, or a workflow that is mostly ordinary code. Typed
  answers are easy there; the rest is yours to write.
- **LangGraph** when you need its integrations or arbitrary Python in every step. You give up checking before the run
  what a step may touch or what the whole run may cost.
- **Temporal** when the workflow is mostly business process, or you already run it. It is not built around models.
- **Pydantic AI**, with a durable engine such as DBOS, Restate, Inngest or Temporal, when you want typed answers,
  spend limits, approvals and crash recovery in plain Python, and can keep what a tool may touch in your own code.
- **BAML** for typed LLM functions that you call from your own code. The workflow around those calls stays in your
  application.

I would reach for ganymede-flow when a workflow is mostly model calls, tools and decisions, and when what it may touch,
what it can cost at worst, and that every outcome is handled are things I want to know before it runs.

## Try it

The playground runs the checker and the examples in your browser, with nothing to install and no API key:
<https://ziv-shapira.github.io/ganymede-flow/>. To use it for real:

```sh
pip install ganymede-flow-cli
gmd new my-app
cd my-app
gmd check
gmd run src/main.gmd triage "I was charged twice!" --mock mock.json --yes
```

It also works with models on your own machine (Ollama, vLLM, llama.cpp), and `gmd mcp` offers a project's flows to
Claude, Cursor or any MCP client as tools, with the budgets kept and the approvals left to people. The source is at
<https://github.com/ziv-shapira/ganymede-flow>. If you think a language is the wrong answer to these problems, I would
like to hear which of the costs above decides it for you.
