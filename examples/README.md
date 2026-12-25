# Examples

Each folder is a complete ganymede-flow project with its own tests. Open one, run `gmd test` (no API key
needed), then read its `src/*.gmd` file, which is commented as a walkthrough.

| Example | What it does | What it shows |
|---|---|---|
| [pr-review](pr-review/) | Reviews a branch's changes file by file and drafts one review comment | `par for`, scoped `shell("git")`, `human.review` with a rewrite loop, typed findings, an eval with scripted answers |
| [research-brief](research-brief/) | Researches a topic on Wikipedia and writes a one-page brief | `net` scoped to one host, `try` for partial failure, a model per job, prompt templates |
| [refund-batch](refund-batch/) | Settles a night's refund tickets in parallel; refunds over $100 wait for a person | `par for` over 12 tickets, the worst case as a formula (`1 + 2·n`), the flow checking the model's decision, `try` turning every failure into an outcome, a non-idempotent payment tool |
| [refund-desk](refund-desk/) | A support assistant that can refund orders, with a person approving each refund | tool `approval`, per-customer memory and `state`, capabilities you define, `human.ask` |
| [invoice-intake](invoice-intake/) | Reads an invoice, checks its sums, waits a week for payment | `Document` input, `fs.read` scoped to a folder, `human.review` edits, `event.wait` |
| [checkout](checkout/) | Sells a product with a Stripe BUY link and finishes when the payment's webhook arrives | `run.id()`, `event.wait` showing the link while it waits, a `signature = "stripe"` webhook, prices kept in code |
| [local-models](local-models/) | Sorts a support message into a typed ticket with a model on your own machine | a keyless OpenAI-compatible provider (Ollama, vLLM), a zero price, retries for small models |
| [deep-agent](deep-agent/) | A LangChain Deep Agent works through a support inbox, and can refund only through a flow; the same flow as a step of a LangGraph graph | `gmd mcp` as the agent's tool, approvals through LangGraph's `interrupt`, a flow that takes only a ticket id and reads the facts itself, one refund per order however often the agent asks |
| [rattle-prover](rattle-prover/) | Writes the proof that a small [Rattle](https://github.com/anthropics/rattle) function is right (a draft: not yet run against Rattle) | `fs.write` for the proofs and only `fs.read` for the contract, a loop that ends when a build passes, checking that what was approved did not change |

The [demo](../demo/) project is a smaller support-triage flow.

The `.gmd` files directly in this folder (`build_ok.gmd` and the others) are small programs used by
ganymede-flow's own tests.
