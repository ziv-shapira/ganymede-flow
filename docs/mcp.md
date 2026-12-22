# Flows as MCP tools: `gmd mcp`

`gmd mcp` serves a project's flows to any [Model Context Protocol](https://modelcontextprotocol.io) client, such as
Claude, Cursor or another agent, over stdio. Each flow is a tool whose input is the flow's parameters. The agent
that calls it gets what a plain tool cannot give it: a hard budget, typed inputs, and a person who must approve
before the flow goes further.

(Going the other way, a flow calling a tool on an MCP server, is [`= mcp "server:tool"`](language.md#mcp-tools).)

## Connecting a client

```json
{
  "mcpServers": {
    "support": {
      "command": "gmd",
      "args": ["mcp", "/path/to/my-app"]
    }
  }
}
```

That is the format of Claude Desktop's `claude_desktop_config.json`, Cursor's `mcp.json` and most other clients.
For Claude Code: `claude mcp add support -- gmd mcp /path/to/my-app`. If `gmd` is not on the client's `PATH`, use
`python -m ganymede_flow_cli` as the command, or the full path to it.

For a LangChain agent or a [Deep Agent](https://docs.langchain.com/oss/python/deepagents/overview), load the flows with
LangChain's MCP support (in beta; `pip install "langchain[mcp]"`):

```python
async with MCPAdapter({"mcpServers": {"support": {"command": "gmd", "args": ["mcp", "/path/to/my-app"]}}}) as flows:
    agent = create_deep_agent(model="anthropic:claude-sonnet-5-5", tools=await flows.list_tools())
```

The [deep-agent example](../examples/deep-agent/) is a complete one. If your app is a LangGraph graph, a flow can also be
one of its steps, with the approval inside your app: see [Use a flow in LangGraph](langgraph.md).

| Option | What it does |
|---|---|
| `PATH` | The project folder, or a single `.gmd` file (default: the current folder). |
| `--mock FILE` | Scripted agent answers instead of a model, to try a client without an API key. |
| `--thread ID` | Run every flow in this [thread](language.md#agent), for flows that need one. |
| `--journal LOCATION` | The journal, as for `gmd run`. |

The server needs the same model access as `gmd run` (`ANTHROPIC_API_KEY`, a `[providers]` entry, or
[a local model](language.md#agent-settings)), which the client's config can pass in its `env`.

## What a client sees

- **One tool per flow**, named like the flow (a dot becomes `__`). Its description is the flow's description, its
  budget, and a note that it may pause. Its input schema is generated from the parameters' types: variants become
  enums, and limits such as `Int in 1..5` or `Text max 280` are in the schema and are checked again when it runs.
  Only flows in files that check cleanly are offered.
- **`ganymede_run_status`**, a read-only tool: `run_id` in, the run's current state out.

A call runs the flow in the project's own journal, with the same checks, budgets, tool sandbox and journaling as
`gmd run`. The call answers when the run stops:

| Status | The call returns |
|---|---|
| `done` | The result (text as it is, anything else as JSON), and `structuredContent` with `status`, `run_id` and `result`. |
| `suspended` | Not an error. `run_id` and what the run waits for (`awaiting`: its kind and what it asks). The run is journaled and holds nothing open. |
| `failed`, `error`, `cancelled` | A tool error with the reason, so the client sees it as a failure. |

A problem with the call itself (a missing or unknown argument, a value outside a type's limits, a missing model key,
a budget that needs a price) is also a tool error, never a protocol error, so the client can read it and correct
itself.

## Approvals stay with people

A flow that reaches `human.approve`, `human.review`, `human.ask` or `event.wait` suspends. **The server offers the
client no tool to approve, reject, answer, signal or cancel a run**, on purpose: if the agent that triggered a run
could also approve it, the approval would be worth nothing. The server's instructions tell the client to report the
waiting run to its user and not to retry.

A person continues the run outside the client, with any of:

```sh
gmd resume RUN_ID --approve               # or --reject "why", --answer VALUE, --edit VALUE
gmd serve                                 # the HTTP API, with an approver token that sees only what it must decide
```

and the client can poll `ganymede_run_status` until the run is `done`. Use the same journal for both (the default
is the project's `[run] journal`).

## Limits to know about

- **Every call is a new run.** The journal keeps one run from repeating a payment, not a client from calling twice. A
  flow that pays or sends something should have a tool that refuses to do it again, for example with your payment
  provider's idempotency key.
- **One call at a time.** The server handles requests one after another, so a long flow holds up the client's other
  calls to this server until it finishes or suspends. Give a flow a `time` budget, or run several servers.
- **stdio only.** There is no HTTP transport yet; for a remote service use [`gmd serve`](http-api.md).
- **The client chooses the arguments**, so anything a flow does with them is open to whatever the client was told
  or tricked into sending. That is what the flow's types, limits, capabilities and approvals are for: write them
  as if the caller were untrusted. See the [security model](security.md).
- Streaming of a run's events and of model text to the client is not offered; a call returns when the run stops.
