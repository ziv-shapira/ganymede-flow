# ganymede-flow compared with the alternatives

This page puts ganymede-flow next to the tools you are most likely to be weighing it against: plain Python with a
validation library, LangGraph, and Temporal. It is written by the author of ganymede-flow, so read it with that in
mind. I have tried to say what each tool does well, and to claim only what I could check. Where I have not checked,
the page says so.

The short version: the others give you a way to run a workflow. ganymede-flow gives you a checker that reads the
workflow before it runs. The difference matters when the questions you care about are "what can this touch", "what
can it cost at worst" and "did I handle every outcome", and it matters little when they are not.

## At a glance

| You want to... | ganymede-flow | Plain Python (Pydantic, Instructor) | LangGraph | Temporal |
| --- | --- | --- | --- | --- |
| Get typed answers from a model | Declared in the flow's types; a bad answer is retried, then fails the step | Yes, validated when the code runs | State is typed in code; validation happens when the graph runs | Depends on the SDK language you write in |
| Know before a run that every outcome is handled | `gmd check` rejects a `match` that leaves a variant out (E013) | Only if your type checker catches it | Not checked by the framework | Not checked by the framework |
| Bound what a sub-agent may do | Capabilities only narrow, and a widening is a check error (E031-E034) | Your code | Your code | Your code |
| Know the worst-case cost before a run | `within { cost, time, calls, tokens }`, and `gmd estimate` | Your code | I know of no pre-run estimate in its docs | Not built around models |
| Pause for a person | `await human.approve(...)`, the run holds no process | You build it | `interrupt()`, which needs a checkpointer | Signals and waiting; built for long waits |
| Survive a crash | Journal replay; a half-finished tool call is refused unless declared `idempotent` | You build it | Checkpointing and durable execution | Durable execution is its core feature |
| Run arbitrary Python in every step | No, on purpose; logic lives in tools | Yes | Yes | Yes |
| Use a large ecosystem of integrations | No | Whatever you import | Yes | Yes, for general services |

I verified the LangGraph row for pausing and resuming against its documentation on 2026-12-09. The other columns are
my description of how each tool is normally used, and a cell that says "your code" means "I would write that
myself", not "it cannot be done". If I have a cell wrong, please open an issue and I will fix it.

## Against plain Python with Pydantic or Instructor

For a short script, or a workflow that is mostly ordinary code with one model call, plain Python is the better
choice. Typed answers are easy there, the tools are familiar, and nothing new needs learning.

What you give up is everything around the answer. A retry cap, a spend limit, an approval in front of a dangerous
tool and a way to resume after a crash are each code you write and remember in every workflow. The case for
ganymede-flow is that these are written once, in the language, and a tool tells you when one is missing. If you have
two workflows, that is not much of a case. If you have twenty, or an agent is writing them, it is a better one.
See [why a language](why-a-language.md).

## Against LangGraph

LangGraph is a mature library with real strengths, and its pause-and-resume support is genuine. According to its
documentation, an `interrupt()` pauses a run until a person responds, a checkpointer stores the state, and on resume
the node restarts from the beginning, so code before the `interrupt()` runs again. Its docs recommend making such
code deterministic and idempotent.

Differences worth weighing:

- **Where the guarantee lives.** In LangGraph, limits and permissions are things your Python code does. In
  ganymede-flow they are declarations the checker reads before the run. A step that tried to use a tool its caller
  lacked would be a check error here, not a surprise in production.
- **Resuming.** ganymede-flow replays finished steps from a journal instead of re-running them. The one case it
  cannot know is a tool call cut off midway, which is refused unless the tool is declared `idempotent`.
- **Reach.** LangGraph runs arbitrary Python in any step and has a wide integration ecosystem. ganymede-flow does
  not, and has a handful of integrations of its own.

Choose LangGraph when you need that reach, or when your team already knows it.

## Against Temporal

Temporal is a general workflow engine whose core idea is durable execution. It is a good fit when the workflow is
mostly business process, when you need a service running at scale, or when you already operate it. It is not built
around model calls, so budgets in tokens and a checker that understands model outputs would be yours to build on top.

ganymede-flow does less. It is a language and a runtime for workflows that are mostly model calls, tools and
decisions, and it runs from a single `pip install`. The two are not exclusive: a ganymede-flow run can be one step
inside a larger process.

## Against BAML

BAML targets typed LLM functions that you call from your own application, so the workflow around the calls stays
in your code. ganymede-flow covers the workflow too. I have not compared the two feature by feature, so I make no
claim here beyond that difference in scope.

## What would make me pick something else

- Most of the workflow is ordinary code with one model call: use plain Python.
- You need a specific integration, or arbitrary Python in each step: use LangGraph.
- The workflow is a business process that happens to call a model: use Temporal.
- You need an ecosystem and a community today: ganymede-flow is young and one person's project.

## Try it

The playground runs the checker and the examples in your browser, with nothing to install:
<https://ziv-shapira.github.io/ganymede-flow/>. To see the difference rather than read about it, take a workflow you
already have and try to write the same budget and the same approval step in each tool.
