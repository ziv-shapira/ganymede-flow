# What ganymede-flow does

Every feature on one page, with links to the detail. For the short version, see the [README](../README.md); for
the exact rules, the [language reference](language.md).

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
  no API key (see [local-models](../examples/local-models)).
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
  ([security model](security.md)).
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
