# Use a flow in LangGraph

If your app is already a [LangGraph](https://docs.langchain.com/oss/python/langgraph/overview) graph, a flow can be one
of its steps. The graph stays as it is, and the risky step, such as a refund or a costly batch, gets what a flow has: a
worst-case cost before it runs, tools held to what you granted, and rules with tests. When the flow needs a person, your
app asks through LangGraph's own `interrupt`.

It covers that step only. The flow's budget does not count what the rest of the graph spends. If a flow could do the
whole job, use just the flow: together they are two places that save progress.

## Two steps, not one

LangGraph runs a step again from its top after an `interrupt`
([its docs](https://docs.langchain.com/oss/python/langgraph/interrupts)). So start the run in one step and ask in the
next:

```python
import ganymede_flow
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

app = ganymede_flow.load("my-app")

def after(run):
    return {"run_id": run.run_id, "waiting": run.suspended, "outcome": None if run.suspended else run.value()}

def refund(state):                          # starts the run
    return after(app.run("refund", state["ticket"]))

def ask_person(state):                      # asks, then continues the same run
    approved = interrupt(app.get(state["run_id"]).awaiting["asking"])
    return after(app.resume(state["run_id"], approve=approved))

def next_step(state):
    return "ask_person" if state["waiting"] else END

graph = StateGraph(State)                   # State: a TypedDict with ticket, run_id, waiting and outcome
graph.add_node("refund", refund)
graph.add_node("ask_person", ask_person)
graph.add_edge(START, "refund")
graph.add_conditional_edges("refund", next_step, ["ask_person", END])
graph.add_conditional_edges("ask_person", next_step, ["ask_person", END])   # it may ask more than once
```

Compile the graph with a checkpointer. `graph.invoke({"ticket": "T-102"}, config)` stops at the question, and
`graph.invoke(Command(resume=True), config)` with the same `thread_id` answers it. `False` rejects.

**Do not do both in one step.** It looks right and pays once, but the step starts a second run when it is resumed. The
first run is left waiting, and anyone who approves it later sets off the action again.

## Good to know

- **Keep both records.** The graph's checkpointer and the flow's [journal](journal.md) must both survive a restart, so
  use a stored checkpointer, not `InMemorySaver`.
- **A crash can still start a second run,** if it comes after the flow stops and before LangGraph saves the step. A tool
  that pays or sends should refuse to do it twice, for example with your payment provider's idempotency key.
- **`interrupt` returns whatever your app sends,** so your app decides who may answer.
- **Other waits.** `awaiting["kind"]` says what the run waits for. Answer `human.ask` with `resume(run_id, answer=...)`,
  and an event with `signal(run_id, event, value)`: see the [Python API](python-api.md#runresult).
- **A failed run raises** `RunFailed` from `value()`, so the graph's step fails too.

## A complete example

[`examples/deep-agent/graph.py`](../examples/deep-agent/graph.py) settles a support ticket this way and keeps its
progress in SQLite, so an approval can be given after a restart. It was run with LangGraph 1.3.5 on 2026-12-22, with the
flow's model answers scripted.

To let a LangChain agent choose when to call a flow, give it the flow as a tool instead: see [`gmd mcp`](mcp.md). There
the approval happens outside the agent's app.
