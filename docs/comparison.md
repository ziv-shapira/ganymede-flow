# ganymede-flow compared with the alternatives

This page puts ganymede-flow next to the tools you are most likely to be weighing it against: plain Python with a
validation library, Pydantic AI, LangGraph, Temporal, and the durable-execution engines that now target agents (DBOS,
Restate and Inngest). If an AI would write the workflow for you, start with
[If an AI writes it for you](#if-an-ai-writes-it-for-you).

This page is written by the author of ganymede-flow, so read it with that in mind. I have tried to say what each tool
does well, and to claim only what I could check. Where I have not checked, the page says so.

The short version: the others give you a way to run a workflow. ganymede-flow gives you a checker that reads the
workflow before it runs. The difference matters when the questions you care about are "what can this touch", "what
can it cost at worst" and "did I handle every outcome", and it matters little when they are not.

## At a glance

![The comparison matrix: what each tool does for you, checked up front, built in, partly, or not built in](comparison/matrix.svg)

The picture is drawn from this page by [comparison/matrix.py](comparison/matrix.py); the tables below have the
detail and the sources.

| You want to... | ganymede-flow | Plain Python (Pydantic, Instructor) | Pydantic AI | LangGraph | Temporal |
| --- | --- | --- | --- | --- | --- |
| Get typed answers from a model | Declared in the flow's types; a bad answer is retried, then fails the step | Yes, validated when the code runs | `output_type`; a failed validation goes back to the model and is retried (once by default) | LangChain's `create_agent` validates structured output and retries it; a graph's own state is typed in code | Depends on the SDK language you write in |
| Know before a run that every outcome is handled | `gmd check` rejects a `match` that leaves a variant out (E013) | Only if your type checker catches it | Only if your type checker catches it | Not checked by the framework | Not checked by the framework |
| Bound what a sub-agent may do | Capabilities only narrow, and a widening is a check error (E031-E034) | Your code | Its Harness has allow, deny and read-only patterns for its file tools, an allow or deny list for its shell tool (its docs: "best-effort, not a security boundary") and sandboxes to run in; your own tools are your code | Deep Agents has allow and deny rules by path for its built-in file tools, and sandboxes; its docs say custom and MCP tools are not covered | Your code |
| Limit spend | `within { cost, time, calls, tokens }`; no call starts if its worst case could pass a limit | Your code | `UsageLimits`: requests, tool calls, tokens, and `cost_limit` in USD, priced from a maintained price list; exceeding one raises during the run. The Harness adds `SpendLimits` per day, month or tenant, which refuse the next request once spent | LangChain middleware caps the number of model and tool calls; LangSmith's LLM Gateway (beta) caps dollars per hour, day, week or month | Not built around models |
| Know the worst-case cost before a run | `gmd estimate`, and `gmd check` warns when a budget can be exceeded (B001) | Your code | No pre-run estimate that I found in its docs | No pre-run estimate that I found in its docs | Not built around models |
| Pause for a person | `await human.approve(...)`, the run holds no process | You build it | A tool with `requires_approval` ends the run with the pending calls; you store the messages and continue in a new run. Or a handler keeps the run waiting, for days with a durable engine | `interrupt()`, which needs a checkpointer | Signals and waiting; built for long waits |
| Survive a crash | Journal replay; a half-finished tool call is refused unless declared `idempotent` | You build it | With a durable engine (ten are listed, Temporal, DBOS, Prefect and Restate among them) running model requests and tool calls as steps | Checkpointing and durable execution | Durable execution is its core feature |
| Run arbitrary Python in every step | No, on purpose; logic lives in tools | Yes | Yes | Yes | Yes |
| Use a large ecosystem of integrations | No | Whatever you import | Many model providers, MCP, and the engines above | Yes | Yes, for general services |

### Durable-execution engines with agent support

DBOS, Restate and Inngest make ordinary code durable: each completed step is checkpointed, and after a crash the code
runs again with finished steps answered from the checkpoints. All three now market themselves for agents and plug into
agent libraries. They answer "will this finish, once, after a crash or a long wait" very well, and leave "what may it
touch" and "what may it cost" to your code.

| | DBOS | Restate | Inngest |
| --- | --- | --- | --- |
| What it is | A library that runs in your process; state in SQLite (the Python default) or Postgres | A server (one Rust binary, or their cloud) in front of your services, with SDKs | A platform that calls functions in your app over HTTP; their cloud, or self-hosted (one binary, SQLite or Postgres) |
| Languages | Python, TypeScript, Go, Java, Rust | TypeScript, Java, Kotlin, Python, Go, Rust, Ruby | TypeScript, Python, Go |
| After a crash | Resumes from the last completed step; the workflow code must be deterministic | Replays completed steps from its journal and continues | Re-runs the function; completed `step.run`s return their saved results |
| A step cut off midway | Run again (at least once); retries are opt-in | Run again; the docs advise idempotent side effects | Run again; the docs advise an idempotency key for outside writes |
| Waiting for a person or event | `DBOS.recv` and a durable `DBOS.sleep`; the waiting workflow holds a thread unless it is suspended, which needs the paid Enterprise Extensions | Awakeables, signals and durable promises; a waiting handler is suspended and on serverless costs nothing | `step.waitForEvent` and `step.sleep`, with no compute running while waiting; a run's length is capped by the cloud plan (30 days on the free plan) |
| Agent support | Integrations for Pydantic AI, LlamaIndex, the OpenAI Agents SDK, Google ADK and the Vercel AI SDK | Integrations for the Vercel AI SDK, OpenAI Agents SDK, Google ADK, Pydantic AI, LangChain and LiteLLM; its agent harness checks the final answer against a schema, and guardrails can refuse a tool call or ask a person | `step.ai.infer` (TypeScript, Python), `step.ai.wrap` and AgentKit (TypeScript) |
| Spend limits | Queue concurrency and rate limits; no token or cost budget in its docs | Its harness caps steps, tool calls and the length of a reply, and reports token usage; no spend cap in its docs | Concurrency, throttling and rate limits; token budgets shown as code you write |
| Limits on what a tool may touch | Not in its docs | Guardrails you write can refuse a call; sandboxes come from a provider you connect | Not in its docs; sandboxes run generated code in an isolated microVM |
| Licence | The library is MIT; the control plane (Conductor) and Enterprise Extensions have their own licence | Not checked | Not checked |

**Sources and dates.** I checked the Pydantic AI and LangGraph columns, and the spend and permission rows of the
table above, against each project's own documentation on 2026-12-22 (Restate's from its documentation's source on
GitHub). The rest of the table above is from 2026-12-10. The pages:
[Pydantic AI usage limits](https://pydantic.dev/docs/ai/api/usage/),
[spend limits](https://pydantic.dev/docs/ai/harness/spend/), [file tools](https://pydantic.dev/docs/ai/harness/filesystem/),
[shell tool](https://pydantic.dev/docs/ai/harness/shell/),
[output](https://pydantic.dev/docs/ai/core-concepts/output/),
[deferred tools](https://pydantic.dev/docs/ai/tools-toolsets/deferred-tools/) and
[durable execution](https://pydantic.dev/docs/ai/capabilities/durable_execution/overview/);
LangGraph [interrupts](https://docs.langchain.com/oss/python/langgraph/interrupts), LangChain
[structured output](https://docs.langchain.com/oss/python/langchain/structured-output) and
[middleware](https://docs.langchain.com/oss/python/langchain/middleware/built-in), Deep Agents
[permissions](https://docs.langchain.com/oss/python/deepagents/permissions) and LangSmith
[spend policies](https://docs.langchain.com/langsmith/llm-gateway-spend-policies);
DBOS [workflows](https://docs.dbos.dev/python/tutorials/workflow-tutorial),
[queues](https://docs.dbos.dev/python/tutorials/queue-tutorial) and
[Enterprise Extensions](https://docs.dbos.dev/enterprise-extensions);
Restate [durable execution](https://docs.restate.dev/concepts/durable_execution),
[agents](https://docs.restate.dev/ai) and [guardrails](https://docs.restate.dev/harness/guardrails.md);
Inngest [durable agents](https://www.inngest.com/docs/learn/durable-agents),
[AI inference](https://www.inngest.com/docs/features/inngest-functions/steps-workflows/step-ai-orchestration),
[waiting for events](https://www.inngest.com/docs/features/inngest-functions/steps-workflows/wait-for-event) and
[self-hosting](https://www.inngest.com/docs/self-hosting). These projects move fast, so a cell may be out of date by
the time you read it. "Not in its docs" means I did not find it, not that it cannot be done.

The plain Python and Temporal columns are my description of how each tool is normally used, and a cell that says "your
code" means "I would write that myself", not "it cannot be done". If I have a cell wrong, please open an issue and I will fix it.

## If an AI writes it for you

If Claude or another coding agent writes the workflow, the question is less which library you like to code in and more
what you have to take on trust afterwards. An AI writing it is not what sets ganymede-flow apart: Claude writes plain
Python just as fast, and n8n builds workflows from a description too.

| | Best when | What limits it | What you check yourself |
| --- | --- | --- | --- |
| A Python script Claude writes | The job is small, or mostly ordinary code | Whatever the script does | The code, limits included |
| [Claude Agent SDK](https://code.claude.com/docs/en/agent-sdk/overview) | The task is open-ended and the agent should pick its own steps | [A spend cap](https://code.claude.com/docs/en/agent-sdk/agent-loop) on Claude's estimated cost, [permission rules](https://code.claude.com/docs/en/agent-sdk/permissions) per tool, and a [sandbox](https://code.claude.com/docs/en/agent-sdk/python) for shell commands | The rules you set, and what the agent did |
| [n8n](https://docs.n8n.io/build/ways-of-building-workflows/ai-workflow-builder) | You want a visual editor and ready-made connections | [Approvals before tool calls](https://docs.n8n.io/build/integrate-ai/ai-examples/human-in-the-loop-for-tools), and [budgets per session and month, and guardrails,](https://docs.n8n.io/build/build-and-manage-agents/guardrails-and-approvals) for its agents (in preview) | The workflow on the canvas |
| ganymede-flow, with its Claude Code plugin | The steps are known, and a wrong payment, message or bill would hurt | The worst case is worked out before a run, and tools are held to the files, hosts and programs you approved | A short label: what it can cost, what it can reach, when it asks you |

When you change a workflow later, `/ganymede-flow:change` shows how that label changed, so a new host or a higher cost
does not slip in unnoticed.

What the label does not tell you: whether the tools' code does the right thing *within* its limits. Claude writes that
code and `gmd` does not review it. The limits stop mistakes and a misled model, not code written to escape them (see the
[security model](security.md)). And if something breaks in a way Claude cannot fix, you are debugging a language you may
not know.

I read the linked pages on 2026-12-22, and have not built the same workflow in each.

## Against plain Python with Pydantic or Instructor

For a short script, or a workflow that is mostly ordinary code with one model call, plain Python is the better
choice. Typed answers are easy there, the tools are familiar, and nothing new needs learning.

What you give up is everything around the answer. A retry cap, a spend limit, an approval in front of a dangerous
tool and a way to resume after a crash are each code you write and remember in every workflow. The case for
ganymede-flow is that these are written once, in the language, and a tool tells you when one is missing. If you have
two workflows, that is not much of a case. If you have twenty, or an agent is writing them, it is a better one.
See [why a language](why-a-language.md).

## Against Pydantic AI

Pydantic AI is the closest library to what ganymede-flow does, and it covers more of the same ground than the others
here. Its agents declare an output type and retry an answer that does not validate. `UsageLimits` caps requests, tool
calls, tokens and, with `cost_limit`, dollars, priced from a list it keeps up to date, which is more than
ganymede-flow's `[prices]` table, which you maintain by hand. Its Harness adds budgets per day, month or tenant, which
ganymede-flow does not have: its budgets cover one run. A tool can require a person's approval, and with one of
several durable engines a run survives a crash.

Differences worth weighing:

- **Before the run, or during it.** Pydantic AI's limits stop a run when it passes them; ganymede-flow refuses a
  model call whose worst case could pass a limit before it starts, shows the worst case of a whole flow before you
  run it (`gmd estimate`), and has the checker prove that authority only narrows and that every outcome is handled.
- **What a permission covers.** The Harness limits its own file and shell tools with patterns, and can run them in a
  sandbox, which is stronger isolation than ganymede-flow gives Python tools. ganymede-flow's grants cover every Python
  and TypeScript tool, your own included, and are checked across the whole workflow, from flow to agent to tool.
- **One piece, or several.** Durability in Pydantic AI comes from an engine you add and run (Temporal, DBOS,
  Restate and others). ganymede-flow journals every run itself, in SQLite or PostgreSQL.
- **Reach.** Pydantic AI is ordinary Python with many model providers and a company (Pydantic) behind it.
  ganymede-flow is a small language with a handful of integrations and one maintainer.

Choose Pydantic AI when you want agents in Python with sensible limits and no new language, and you do not need the
whole workflow checked before it runs.

## Against DBOS, Restate and Inngest

These are mature durable-execution engines, used in production, in several languages, and better than ganymede-flow
at the thing they do: making code finish once after a crash, a deploy or a wait of days, at scale. Inngest, and
Restate on serverless, also suspend a waiting run without holding compute, as ganymede-flow does; DBOS holds a thread
unless you use its paid extensions.

What they do not do is read the workflow before it runs. Typed answers, token and cost budgets, and limits on what a
tool may touch are your code, or come from an agent library you put on top (often Pydantic AI). ganymede-flow puts
those into the language, at the price of a language.

They also combine: an engine like these, with Pydantic AI on top, is the strongest alternative to ganymede-flow for
most teams today. Choose that pair when durability at scale and an existing language matter more to you than checks
before the run.

## Against LangGraph

LangGraph is a mature library with real strengths, and its pause-and-resume support is genuine. According to its
documentation, an `interrupt()` pauses a run until a person responds, a checkpointer stores the state, and on resume
the node restarts from the beginning, so code before the `interrupt()` runs again. Its docs recommend making such
code deterministic and idempotent.

Differences worth weighing:

- **Where the guarantee lives.** In LangGraph, limits are things your Python code does, or that you add from LangChain
  (caps on calls) and Deep Agents (path rules for its file tools), and they act while the graph runs. In
  ganymede-flow they are declarations the checker reads before the run. A step that tried to use a tool its caller
  lacked would be a check error here, not a surprise in production.
- **Resuming.** ganymede-flow replays finished steps from a journal instead of re-running them. The one case it
  cannot know is a tool call cut off midway, which is refused unless the tool is declared `idempotent`.
- **Reach.** LangGraph runs arbitrary Python in any step and has a wide integration ecosystem. ganymede-flow does
  not, and has a handful of integrations of its own.

Choose LangGraph when you need that reach, or when your team already knows it. You can also use both: a flow can be
[one step of a graph](langgraph.md).

## Against Temporal

Temporal is a general workflow engine whose core idea is durable execution. It is a good fit when the workflow is
mostly business process, when you need a service running at scale, or when you already operate it. It is not built
around model calls, though it has integrations for several agent SDKs, so budgets in tokens and a checker that
understands model outputs would be yours to build on top.

ganymede-flow does less. It is a language and a runtime for workflows that are mostly model calls, tools and
decisions, and it runs from a single `pip install`. The two are not exclusive: a ganymede-flow run can be one step
inside a larger process.

## Against BAML

BAML targets typed LLM functions that you call from your own application, so the workflow around the calls stays
in your code. ganymede-flow covers the workflow too. I have not compared the two feature by feature, so I make no
claim here beyond that difference in scope.

## What would make me pick something else

- Most of the workflow is ordinary code with one model call: use plain Python.
- You want agents in Python with typed answers, spend limits and approvals, and no new language: use Pydantic AI,
  with DBOS, Restate, Inngest or Temporal for durability.
- Durability at scale, in the language you already use, is the main need: use DBOS, Restate or Inngest.
- You need a specific integration, or arbitrary Python in each step: use LangGraph.
- The workflow is a business process that happens to call a model: use Temporal.
- You need an ecosystem and a community today: ganymede-flow is young and one person's project.

## Try it

The playground runs the checker and the examples in your browser, with nothing to install:
<https://ziv-shapira.github.io/ganymede-flow/>. To see the difference rather than read about it, take a workflow you
already have and try to write the same budget and the same approval step in each tool.
