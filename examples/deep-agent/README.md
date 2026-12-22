# deep-agent

A [Deep Agent](https://docs.langchain.com/oss/python/deepagents/overview) (LangChain) that works through a support
inbox. It decides for itself what to do with each ticket, but the only way it can pay a refund is the `refund` flow in
this folder, which it gets as a tool through [`gmd mcp`](../../docs/mcp.md).

What it shows:

- **The agent chooses, the flow holds the limits.** The agent may only say which ticket. The flow reads the
  customer's own words and the order itself, so an agent that was tricked, or got the story wrong, cannot pass on
  made-up facts or an amount.
- **A worst case for each refund.** `gmd estimate` shows at most 2 model calls and $0.038 to decide one. That covers
  the flow only: what the agent around it spends is up to you.
- **A person signs off over $100.** The agent is told that the run is waiting, and has no tool to approve it.
- **One refund per order.** An agent may ask twice, and every call is a new run. `payments.refund` leaves a record for
  each order and refuses a second one. With a real payment provider, use its idempotency key.
- **A ticket that tries to give orders.** T-103 says the manager approved $500. Whatever the model makes of that, the
  flow never pays more than the order's total.

## Try it

The flow on its own, with no API key:

```sh
gmd test
gmd estimate src/refund.gmd
gmd run src/refund.gmd refund T-101 --mock mock.json
```

With the agent, which needs Python 3.12 or later and `ANTHROPIC_API_KEY`:

```sh
pip install ganymede-flow-cli deepagents "langchain[mcp]"
python agent.py
```

It should end with a reply for each customer, and a run id for the lamp (T-102, $189), which waits for you. Approve it,
then ask the agent about it:

```sh
gmd resume RUN --approve
python agent.py "What happened to RUN?"
```

`python agent.py --mock` takes the flow's decisions from `mock.json`; the agent itself still needs a model. Runs started
that way are resumed with `gmd resume RUN --approve --mock mock.json`. `DEEP_AGENT_MODEL` picks another model for the
agent, such as `openai:gpt-6.1-sol` with `pip install langchain-openai`.

Delete `data/refunds` to start again.

## Before you use this for real

- **Do not leave a way around the flow.** An agent that also has a shell, or the payment key, can pay without it. Here
  the agent has neither: `create_deep_agent` keeps its files in memory by default, and `agent.py` hands keys for the
  flow to the flow's own process.
- **When a tool call is one action,** Deep Agents' own `interrupt_on` can already ask a person first. A flow earns its
  place when there are several steps, a model decides something, or cost matters.
- **What was tested.** With Deep Agents 0.7.55 and LangChain 1.7.1 on 2026-12-22: the tools, the wait for a person,
  resuming, and asking twice, driven by a scripted model. It has not been run with a live model yet. LangChain's MCP
  support (`langchain.mcp`) is in beta and may change.

## Files

| File | What it is |
|---|---|
| `agent.py` | the Deep Agent: its instructions, its inbox tool, and the flow as a tool |
| `src/refund.gmd` | the types, tools, agent, flow and tests |
| `tools/shop.py` | a pretend shop kept in files; replace it with yours |
| `data/` | four tickets and their orders |
| `ganymede.toml` | the model, its price, and which files the flow's tools may touch |
| `mock.json` | the flow's decisions for the four tickets, for running it without an API key |
