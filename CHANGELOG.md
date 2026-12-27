# Changelog

Every release of `ganymede-flow`, `ganymede-flow-cli` and the VS Code extension, which share one version number.
The newest is first. A release's section becomes its GitHub release notes, so write for people who use ganymede-flow.

Each section says when one of the stable interfaces changes:

- the **language version** (`[project] language` in `ganymede.toml`, [docs/language.md](docs/language.md)),
- the **journal format** ([docs/journal.md](docs/journal.md)): an upgraded journal cannot be opened by an older `gmd`,
- the **Python API** ([docs/python-api.md](docs/python-api.md)) and the **HTTP API** ([docs/http-api.md](docs/http-api.md)).

To release, replace `unreleased` with the date (`## 0.8.2 - 2026-12-15`), then follow "Releasing" in
[CONTRIBUTING.md](CONTRIBUTING.md). Right after a release, bump every version to the next one and add a new
`unreleased` section here, so builds of `main` (`X.Y.Z.devN`) sort after the release that just went out.

## 1.8.5 - 2026-12-27

Still language version 1 and journal format 5. The Python and HTTP APIs are unchanged.

- **The command a waiting run suggests now works as printed.** After `gmd run --mock mock.json` stopped for a person, the
  suggested `gmd resume RUN --approve` left out `--mock` and failed without an API key. The commands suggested by
  `gmd run`, `gmd resume` and `gmd signal` now repeat the `--mock` and `--journal` you used. A journal URL is left out,
  because it may hold a password.
- **How to set your API key in PowerShell.** `gmd doctor` and the README of a new project covered only `export` and
  Windows cmd, and neither works in PowerShell.
- **The README starts with describing what you want** to Claude Code, and the command line comes second.

## 1.8.4 - 2026-12-25

Still language version 1 and journal format 5. The HTTP API is unchanged, except that a run's `trigger` can
now be `eval`; the Python API only gains `EvalResult.comparison`, `EvalResult.regressions()`, an `id` on each of the
result's cases, and `real=` on `Project.eval`.

- **Add, remove and reorder eval cases without spoiling the baseline.** `gmd eval --baseline` used to compare cases by
  line number, so inserting a line compared different cases with each other. It now finds each case by its content, or
  by an optional `"$id"` that lets you edit a case and still compare it. The means compared, and the exit code, cover
  only the cases and scorers both evals have, and the rest are listed. If they have nothing in common, the eval
  stops before it runs anything. Baselines you have saved keep working. See
  [docs/cli.md](docs/cli.md#testing-and-evals).
- **Fail CI when any one scorer gets worse.** `gmd eval --baseline FILE --max-drop 0.02` exits 1 when the overall mean
  or any single scorer's mean drops by more than 0.02, so a better tone no longer hides worse answers, and a tiny drop
  no longer fails a build. Without `--max-drop` nothing changes. From Python, use `result.regressions(0.02)`.
- **Evaluate flows that ask a person.** A case can now say what people, events and tools answer, under `"$answers"`, so
  `gmd eval` can measure a flow with an approval in it with nobody there. No tool runs for real in such a case, so a
  scripted approval cannot pay or send anything: a tool left without an answer stops the eval before it starts. Name
  an `idempotent` tool with `--real TOOL` to run it anyway. See
  [docs/cli.md](docs/cli.md#flows-that-ask-a-person).
- **`Project.eval` finds a flow that the scorers' file imports**, as `gmd eval` does: name that file with `file=`. Before,
  Python could only evaluate a flow with scorers in the flow's own file.
- **An eval to copy.** The [pr-review example](examples/pr-review/) now has ten cases, two scorers and a scripted model,
  so you can run a complete eval without an API key.
- **Evals no longer stop to ask you at a terminal.** A run that needs a person and has no scripted answer now fails its
  case there too, as it already did in CI, and says which answer is missing.
- **Eval runs are kept apart from real ones.** `gmd runs --summary` leaves them out of its failure rates and costs, and
  they can no longer be resumed. Evals run before this release still count.

## 1.8.3 - 2026-12-22

Still language version 1 and journal format 5. The Python and HTTP APIs are unchanged, except that they now refuse text
arguments outside a flow's limits (see the fix below).

- **The comparison is up to date, and answers a new question.** The README and
  [docs/comparison.md](docs/comparison.md) now also cover the choice you face when an AI writes the workflow for you: a
  Python script, the Claude Agent SDK, n8n or ganymede-flow. The other tools were checked again. Pydantic AI and
  LangChain's Deep Agents have file permissions of their own, which the old table said they lacked.
- **Give a LangChain Deep Agent one safe tool.** The new [deep-agent example](examples/deep-agent/) works through a
  support inbox and can pay a refund only through a flow, which reads the facts itself, asks a person over $100 and
  refunds an order once. [docs/mcp.md](docs/mcp.md) shows how to load flows into LangChain, and warns that every call
  is a new run. Not yet run with a live model.
- **Use a flow as a step in LangGraph.** [docs/langgraph.md](docs/langgraph.md) shows how to do it with approvals
  through LangGraph's own `interrupt`, and the mistake that starts a run twice. The deep-agent example has a complete
  one, `graph.py`, whose approvals survive a restart.
- **Fixed: limits on a flow's own text parameters are checked when the flow is called.** With
  `flow refund(ticket: Text matching "^T-[0-9]+$")`, any text got in and the run started, although the docs said it
  would be refused. `gmd run`, `gmd mcp`, the HTTP API, webhooks, schedules, evals and `Project.run` now refuse it
  before a run starts, as they already did for other types. If you call a flow with text outside its own limits, that
  call now fails.

## 1.8.2 - 2026-12-22

Still language version 1 and journal format 5. The Python and HTTP APIs are unchanged.

- **A new project shows what ganymede-flow is for from the first minute.** `gmd new` now writes a flow with a
  dollar budget (`within { calls: 4, cost: $0.25 }`) and two tests, so `gmd estimate` shows a worst case in dollars
  instead of `n/a` and `gmd test` has something to run, all without an API key. The project's README suggests two
  mistakes to make on purpose and see `gmd check` catch.
- **New projects come with prices.** The `ganymede.toml` that `gmd new` and `gmd generate` write has Anthropic's
  list prices for its three models, with the date they were read. Check them against the pricing page: they are
  never updated for you. If you switch a new project to another model, add its price, because a flow with a `cost`
  budget does not start without one. Projects you already have are not changed.
- The starter's comment on its call budget was wrong by one: `calls: 10` allows ten model calls and stops the
  eleventh.
- **A shorter README with one message**: know what your AI agent can spend and touch before it runs. The full
  feature list is now [docs/features.md](docs/features.md), and the commands, tests, evals, mock scripts and editor
  support are in [docs/cli.md](docs/cli.md).
- **The [playground](https://ziv-shapira.github.io/ganymede-flow/) shows what a flow can spend and touch.** A new
  Estimate button gives a flow's worst case, dollars first, without running it. The playground now opens on the
  refund batch, where "Break it" takes away the batch's permission to pay and the checker finds the step that still
  could. A button pressed while Python is loading starts by itself when it is ready, and a shared link has a
  description and a picture.
- **The Claude Code plugin builds a workflow that does its job, without you reading any code.** Before,
  `/ganymede-flow:new-project` had you approve a spec file and left the tools as stubs. Now you approve a short label:
  what the workflow can cost, what it can reach and when it asks you. Claude then writes the tools' code too, and tries
  the ones that only read on real data. It asks before it tries one that sends, pays or changes something, and never
  asks for a key in the chat. At the end you see the label again with the worst-case cost from `gmd estimate`.
- **New: `/ganymede-flow:change`** changes, explains or fixes a project you already have. Claude asks before a change
  that would reach somewhere new, drop an approval or cost more, and shows what changed in the label. Update the plugin
  to get both.
- A test can mock a tool that returns `Unit` with an empty block: `mock save(path, text) {}`. Until now no mock of such a
  tool passed `gmd check`, so a flow that called one could not be tested without running the tool.
- **New example, a draft: [rattle-prover](examples/rattle-prover/).** An AI writes the proof that a small function in
  [Rattle](https://github.com/anthropics/rattle), Anthropic's verified language, is right. The flow may write the proof
  and can only read the contract, so the model cannot make its own task easier. Its tests run with scripted answers; it
  has not been run against Rattle itself yet.
- The refund-desk, invoice-intake, research-brief and pr-review examples have model prices, so `gmd estimate` shows
  their worst case in dollars.

## 1.8.1 - 2026-12-20

Still language version 1 and journal format 5. The Python and HTTP APIs are unchanged.

- The site has a new use-case page, `chat-satisfaction.html`: rating how satisfied an AI assistant's users
  were, chat by chat and answer by answer, from its Langfuse traces, with the flow's cost label and guarantees.

## 1.8.0 - 2026-12-17

Still language version 1 (a new built-in variant; every program that checked before still checks and means the
same) and journal format 5. The Python and HTTP APIs are unchanged.

- **A flow can say its result was cut short.** Until now, an `on_exceed` that returned what it had so far gave
  back a value that looked like a finished one, so a caller could not tell that a budget had run out. Declare
  the flow `-> Report | partial(Report)` and return `partial({ summaries: done })` from `on_exceed`:

  ```
  within { cost: $1.00 } {
    for t in tickets max 50 { done = list.append(done, summarize(t)) }
  } on_exceed {
    return partial({ summaries: done })
  }
  ```

  `partial` is built in: it needs no `type` declaration, and each flow gives it its own payload type
  (`partial(Report)` in one, `partial(Int)` in another). A caller must `match` it (`partial(r) => ...`) before
  using the result, and can pass it on with `return partial(r)`. Over the HTTP API, the MCP server and
  `gmd run`, an over-budget result is `{"variant": "partial", "value": ...}`, and the flow's result schema shows
  it. See [Budgets](docs/language.md#budgets).
- **New warning W009**: an `on_exceed` returns a plain result from a flow that declares `partial(T)`, so its
  caller would be told the run finished. A project that already declared `partial(...)` in its own types now
  gets the built-in, which means the same thing, and may see this warning. A project that declares a plain
  `partial` variant (`type Status = done | partial`) keeps it, and nothing changes for it.

## 1.7.2 - 2026-12-16

Still language version 1 and journal format 5. The Python and HTTP APIs are unchanged.

- **No changes from 1.7.1.** 1.7.1 was published from a branch before it reached `main`; 1.7.2 is the same code,
  released from `main`. Either one gives you everything listed under 1.7.1.

## 1.7.1 - 2026-12-16

Still language version 1 (a new form of budget; every program that checked before means the same) and journal
format 5. The Python and HTTP APIs are unchanged.

- **A flow's budget can grow with its input.** Write `within { calls: 1 + 2 * len(tickets), cost: $0.02 + $0.04 *
  len(tickets) }` on a flow that walks a list, instead of a budget sized for the largest batch. The run works out
  the limit from the list's length before its first call. The list needs a `max` (`tickets: [Ticket] max 50`),
  and the budget never counts more items than that, so whoever starts the run cannot raise it by sending a
  longer list. `gmd check` compares the budget with the worst case's formula and, when they can cross, says
  where: `calls 1 + 2·len(tickets) > 9 + len(tickets) when len(tickets) > 8` (B001). A formula anywhere else,
  or of the wrong shape, is the new error E103.
- **The refund-batch example uses it.** Its budget is now `calls: 1 + 2 * len(tickets)`, `cost: $0.02 + $0.04 *
  len(tickets)`, so a night of 12 tickets may spend at most 25 calls and $0.50 rather than the 50-ticket limit.
  The README recording shows `gmd estimate` proving the worst case fits it for any number of tickets.
- **Prompt injection, written down.** [docs/security.md](docs/security.md#prompt-injection) now says what holds
  when a model reads hidden instructions (typed answers, each agent's authority, checks and approvals in flow
  code, budgets), how to keep the agent that reads untrusted text apart from the writes, and where an instruction
  can wait for a later turn: an agent's tool rounds, `memory`, `memory per thread` and thread state.

1.7.0 was tagged but never published (the release check refused its undated notes), so these changes
reach PyPI as 1.7.1.

## 1.7.0 - 2026-12-16

Tagged but never published; its changes are in 1.7.1.

## 1.6.9 - 2026-12-16

Still language version 1 and journal format 5. The Python and HTTP APIs are unchanged.

- **`gmd estimate` shows how the worst case grows with your input.** When a flow loops over one of its list
  parameters, the estimate now also gives calls, tokens and cost as a formula in the list's length, and the
  growth, for example `calls 1 + 4·n + n·m` and `O(n·m)` with `n = len(tickets) ≤ 20, m = len(owners) ≤ 5`.
  The totals are unchanged: they are the formula at each loop's `max`. Flows that don't loop over a parameter
  print exactly what they did before.
- **`gmd run` reads an argument's JSON from a file.** Write `"@tickets.json"` for any argument that isn't
  `Text`. This works in every shell, including Windows PowerShell 5.1, which can't pass JSON as an argument.
  A `Text` argument is still taken as typed, so `"@alice"` stays `@alice`.
- **A new example, [refund-batch](examples/refund-batch/).** A night's refund tickets settled in parallel, with
  refunds over $100 waiting for a person, every failure turned into an outcome, and a worst case of
  `1 + 2·n` calls. Also in the [playground](https://ziv-shapira.github.io/ganymede-flow/#refund-batch).
- **New README recordings.** Two clips of the refund-batch example replace the single-ticket one: `gmd check`
  catching an unhandled verdict and a flow that could pay without permission, the worst case as a formula, and
  seven tests; then a batch that waits for a person on two large refunds and resumes without paying anything twice.
- **A comparison at a glance.** The README now shows what ganymede-flow, Pydantic AI, LangGraph, Temporal,
  DBOS, Restate, Inngest and plain Python each do for you, drawn from [docs/comparison.md](docs/comparison.md),
  which has the sources.

## 1.6.8 - 2026-12-15

Still language version 1 and journal format 5. The Python API adds `ToolFailure`; the HTTP API is unchanged.

- **Tests can make a mocked tool fail.** In a tool's mock, `fail tool_error("429 rate limited")` makes the
  call fail as a real tool that raised or timed out would, so `try` sees `tool_error` and you can test how a
  flow handles timeouts, rate limits and outages without a network. With `FlowTester`, give or raise
  `ganymede_flow.ToolFailure("...")` from a tool's mock: `tester.mock("fetch", ToolFailure("429"), "ok")`
  fails the first call and answers the retry. A plain `fail "..."` in a mock still fails the flow as before.
  `fail tool_error(...)` anywhere but a tool's mock, or without one `Text` message, is the new check error E102.
- **A mock can answer by call number.** `calls(fetch)` in `fetch`'s own mock is the number of the call being
  answered, so `if calls(fetch) == 1 { fail tool_error("429") }` fails the first call and lets the retry
  through. It counts across the whole test.

## 1.6.7 - 2026-12-15

Still language version 1 and journal format 5. The Python API and the HTTP API are unchanged.

- **`run.id()` gives a flow its run's id.** Pass it to the tool that starts a checkout or a job, and the
  outside system can send it back: an event hook with `run_field` then wakes that run. For a Stripe checkout,
  set it as `client_reference_id` and point the hook at `data.object.client_reference_id`. It is the same in
  sub-flows and after a resume, and `"run_test"` in a `gmd test`.
- **Hooks take Stripe's webhooks directly.** Set `signature = "stripe"` on a `[[serve.hooks]]` entry and
  point a Stripe webhook endpoint at it, with its `whsec_...` signing secret in `secret_env`. The hook checks
  Stripe's `Stripe-Signature` header and sends each Stripe event once, even when Stripe retries it. With
  `run.id()` as the checkout's `client_reference_id`, a paid checkout wakes the run that made it. See
  [the HTTP API](https://github.com/ziv-shapira/ganymede-flow/blob/main/docs/http-api.md#webhooks).
- **A run can show a value while it waits for an event.** `event.wait("paid", 24h, url)` keeps waiting as
  before, and meanwhile gives `url` as `awaiting.asking.show` in `GET /runs/RUN` and the Python API;
  `gmd run` prints it. Use it for a BUY link: the page that started the run reads the link
  and sends the buyer there, and the run goes on when the payment's webhook arrives. Waits without a third
  argument are unchanged.
- **A new example, [checkout](https://github.com/ziv-shapira/ganymede-flow/tree/main/examples/checkout).** It
  sells a product with a Stripe BUY link: the link carries `run.id()`, the waiting run shows it, and a
  `signature = "stripe"` hook wakes the run when the payment arrives. Prices stay in code and the amount paid
  is checked before the buyer is thanked. `gmd test` runs it with no keys; with a Stripe test key it makes real
  Checkout Sessions.

## 1.6.6 - 2026-12-14

Still language version 1 and journal format 5. The Python API and the HTTP API are unchanged.

- **The playground escapes quotes in the links it shows.** A file name with a `"` in it could break out of the
  link to its line in a `gmd check` or `gmd test` result and add markup of its own; it now shows as plain text.
- **`gmd --version` prints its version on one line, however long.** It used to wrap at the terminal's width (80
  columns when piped), which split the long version of a build from a branch over two lines and broke scripts
  that look for it.

## 1.6.5 - 2026-12-14

Still language version 1 and journal format 5. The Python API and the HTTP API are unchanged.

- **`gmd test` shows which `match` arms your tests never reach.** After each file's tests it prints
  `match arms: 3 of 5 reached` and lists each arm no test ran, by file, line and name: a `rejected` review or a
  `timed_out` wait you never tried. It is advice only, so the exit code does not change; `--quiet` shows it only
  when an arm is missed, and `-k` hides it. The `invoice-intake` example, where it found two such arms, now
  tests a person accepting an invoice that does not add up and turning one down.
- **A proposal for showing how close a flow is to production.** The roadmap now sketches a score for each flow
  that counts the guarantees it has earned (typed answers, scoped authority, a proven budget, sign-off, tests,
  evals), with quests in the playground and public challenges. Only its first piece, the `match` arm report
  above, is built; comments are welcome. See
  [P-13 in the PRD](https://github.com/ziv-shapira/ganymede-flow/blob/main/prd/PRD.md#p-13-earning-guarantees-sketch).

## 1.6.4 - 2026-12-13

Still language version 1 and journal format 5. The Python API and the HTTP API are unchanged.

- **The roadmap now says how paid work will relate to the open project.** If paid flow packs, team features
  or a hosted service are offered, they will be separate products: nothing free today moves behind a paywall,
  and the open packages never depend on them. See [prd/MONETIZATION.md](prd/MONETIZATION.md).

## 1.6.3 - 2026-12-11

Still language version 1 and journal format 5. The Python API and the HTTP API are unchanged.

- **An answer cut off at `max_tokens` now says so.** When a model ran out of output tokens before finishing a
  typed answer, the retry told it, and then the run's error told you, only "Expecting value: line 1 column 1
  (char 0)". Both now say the answer was cut off at `max_tokens` and give the limit, so the model can answer
  more briefly and you know to raise `max_tokens` (or ask for less) in the agent's `with`.

## 1.6.2 - 2026-12-11

Still language version 1 and journal format 5. The Python API and the HTTP API are unchanged.

- **Running a flow in the playground works again.** Since 1.5.0, *Run with mock* failed in the browser with
  "can't start new thread", and `par for` would have too: the browser has no threads. A run now goes ahead
  without the lease heartbeat where no thread can start, and `par for` runs its items one after another there.
  Nothing changes anywhere threads work.
- **A playground that shows you around.** Each example in the [playground](https://ziv-shapira.github.io/ganymede-flow/)
  now opens with three things to try: run it, break it (the checker catches a misspelled agent before anything
  runs) and test it, with a reset and a hint for what to do next. A link such as
  `https://ziv-shapira.github.io/ganymede-flow/#refund-desk` opens one example directly.
- **A README that gets you started first.** The README now opens with a project in a minute (in Claude Code or a
  terminal), the three recordings and links to each example in the playground. The reference material follows.
- **Every playground example can be tried.** The research-brief example has a `mock.json`, so it runs with
  `--mock` and no API key or network, in the playground and with `gmd run`. The PR-review example, which calls
  `git` itself, says why it runs only on your machine. The support-triage demo has tests.

## 1.6.1 - 2026-12-11

Still language version 1 and journal format 5. The Python API and the HTTP API are unchanged.

- **Check an install with no model downloaded.** `examples/local-models/fake_ollama.py` stands in for Ollama on
  its usual port and makes up answers: text, typed values that fit the agent's type, a tool call, and streamed
  replies. Run `python fake_ollama.py`, then `gmd run` the example as with Ollama. It needs only Python, and it
  checks your setup, not how well a model answers ([local-models](examples/local-models/README.md)).

## 1.6.0 - 2026-12-11

Still language version 1 and journal format 5. The Python API and the HTTP API are unchanged. `gmd generate` and
its new `--brief` option are experimental, so they are outside the compatibility promises.

- **Start a project in about a minute in Claude Code.** Install the plugin and start the guide:

  ```
  /plugin install ganymede-flow --marketplace ziv-shapira/ganymede-flow
  /ganymede-flow:new-project
  ```

  Claude asks what the project should do, what it may reach and when a person should step in. It shows you the
  spec and a plan, and writes nothing until you approve both. Then it writes the flows and tests, and
  `gmd generate` checks them, runs their tests and checks the budget before any file is written. You end with a
  project that passes `gmd check` and `gmd test` and runs with `--mock mock.json`. You don't need an API key to
  build it, because Claude writes the answers the model would otherwise give. The README shows the whole thing,
  from install to a run, in a recording of under a minute.
- **`gmd generate --brief`** (experimental) prints what the model is given for a spec: the spec as text, the
  fixed `tools.gmd`, the language guide and the shape of a `--mock` script. It runs the same checks as
  `gmd generate` first, calls no model and writes nothing. Use it to write the draft yourself, or with another
  model, then check it with `gmd generate SPEC --mock script.json --yes --max-attempts 0`. With no repairs
  allowed, a draft with problems lists every problem and writes nothing
  ([generate.md](docs/generate.md#writing-the-answers-yourself)).

## 1.5.0 - 2026-12-10

Still language version 1. **Journal format 5**: a journal is upgraded when this version first opens it (SQLite keeps
a `.bak` copy as before; take a `pg_dump` of a PostgreSQL journal first), after which older versions cannot open it.
Stop every `gmd` using the journal before upgrading any of them. The Python API and the HTTP API are unchanged,
except that each can now refuse a run another process is working on, as below.

- **Several servers on one journal no longer run the same run twice.** Before this release, `gmd serve` on
  several machines sharing a PostgreSQL journal (or `gmd serve` and `gmd resume` on one SQLite file) could step
  on each other. A server that started or stopped marked *every* run in progress as interrupted, including runs
  another server was in the middle of, and with `resume_interrupted = true` it then ran them again. Two approvals
  of the same run reaching two servers, or two servers noticing the same timer, could both continue it. Now each
  queued or running run has an owner and a lease that the owner keeps renewing, and resuming a run claims it in
  one step. The losing server answers `409 run_busy`, `gmd resume` says which process has the run, and the
  Python API raises `GanymedeUsageError`. A server marks only runs whose owner has stopped (the lease ran out,
  about 30 seconds) or its own. A process that lost a run stops at its next step without writing more. See
  [who is working on a run](docs/journal.md#who-is-working-on-a-run).
- **Runs left behind by a crash are picked up later.** Because of the lease, `gmd serve` now picks such runs up
  up to about 30 seconds after the process that had them stopped, and it keeps checking every 30 seconds while
  it runs, not only when it starts. A run that an older version left queued or running has no owner and is
  picked up at once, as before.
- **Fixed:** in an encrypted journal, a run left behind by a crash could not be resumed, because the message
  saying so was written in plain text and the run was then refused as tampered with.
- **Fixed:** `gmd serve` printed a full traceback to its output whenever a client dropped a kept-alive connection
  (`ConnectionResetError`), which browsers and proxies do all the time. A client hanging up is now ordinary and
  prints nothing; other errors are reported as before.
- **A fuller comparison.** [docs/comparison.md](docs/comparison.md) now covers Pydantic AI and the durable-execution
  engines aimed at agents (DBOS, Restate and Inngest), checked against their own documentation. It says where they
  do better than ganymede-flow: Pydantic AI has a dollar limit priced from a list it maintains, and the engines are
  mature and run at scale in several languages.
- **Easier to take part.** ganymede-flow is a community project: questions now go to
  [GitHub Discussions](https://github.com/ziv-shapira/ganymede-flow/discussions), there is a
  [code of conduct](CODE_OF_CONDUCT.md), a [security policy](SECURITY.md), issue templates for bugs and proposals,
  and [CONTRIBUTING.md](CONTRIBUTING.md) says how a change is proposed and decided and when to expect a reply.
- **Marked Beta on PyPI.** The packages were labelled "Production/Stable". ganymede-flow is young and has few users
  so far, so they now say Beta. Nothing about the stability promises in the CHANGELOG and the docs changes. The README
  also says more plainly what the tool sandbox is: a guard against bugs and a model steering a tool, not a boundary
  for code you don't trust ([security model](docs/security.md)).

## 1.4.0 - 2026-12-10

Still language version 1 and journal format 4. The Python API is unchanged. The HTTP API only grows: one new
page, `GET /approve`, and nothing existing changes.

- **Get told when a run needs a person:** `[[serve.notify]]` in `ganymede.toml` makes `gmd serve` post a message
  when a run suspends at `human.approve`, `human.review` or `human.ask`. Choose a Slack or Mattermost incoming
  webhook (`format = "slack"`) or a JSON post to your own service, signed like a webhook if you give it a secret;
  pick which flows and which kinds of wait speak (`flow`, `on`). The message says what the run waits for and links
  to the approval page. The URL stays in an environment variable, the value awaiting a decision stays out of the
  message unless you set `include_value = true`, and a message that cannot be delivered is retried and then only
  logged: the run is safe and can still be approved by hand. `gmd serve` refuses to start if a notification could
  never be sent. See [approvals.md](docs/approvals.md).
- **An approval page:** `/approve/RUN_ID` on `gmd serve` is a page where an approver reads what is asked and
  approves, edits (for a review), rejects with a reason, or answers a question. It asks for the approver token,
  keeps it only in that browser tab, and does through the HTTP API exactly what the token could already do. Set
  `[serve] public_url` so messages carry the link.
- **What flows cost and how they end:** `gmd runs --summary` shows per flow how many runs there were, how many
  failed, and the average cost, tokens and time of those that ended; `--since 7d`, `--flow NAME` and `--thread ID`
  narrow it. See [approvals.md](docs/approvals.md#seeing-what-flows-cost-and-how-they-end).
- **Add generated flows to a project you already have:** `gmd generate SPEC --add` adds the spec's flows to the
  project in the current folder (or `PATH`), in files named after the spec's project, checked and tested beside your
  own `ganymede.toml`. It never changes or overwrites a file, and stops before asking the model if a file or a flow
  name would clash. Experimental, like the rest of `gmd generate`. See [generate.md](docs/generate.md#adding-to-an-existing-project).
- **Run it on a server:** the new [`deploy/`](deploy) folder has a Dockerfile, a Docker Compose file and a systemd
  unit for `gmd serve`, and [docs/deployment.md](docs/deployment.md) covers secrets, keeping the journal, TLS and
  `public_url`. `gmd serve` now also stops cleanly when it is sent SIGTERM (what `docker stop` and systemd send),
  not only on Ctrl+C: pending notifications are delivered first and the generated admin-token file is removed.

## 1.3.1 - 2026-12-09

- **Help for coding agents:** [Writing `.gmd` with a coding agent](docs/writing-gmd.md) is a short guide, with a
  block to paste into `CLAUDE.md` or `AGENTS.md`, that has Claude Code, Cursor, Copilot and the like write a
  little, run `gmd check` and fix what it reports by code. The playground site also serves `/llms.txt` and
  `/llms-full.txt` (the guide and the language reference in one file).
- **`gmd mcp`: your flows as tools for Claude, Cursor and other MCP clients.** Each flow becomes a tool with a
  typed input, run with its budget and tool sandbox as always. A flow that needs a person to approve comes back
  `suspended` with its run id, and the client has no tool to approve it: a person does that with `gmd resume` or
  `gmd serve`. Works over stdio, and with `--mock` needs no API key to try. See [docs/mcp.md](docs/mcp.md).
  The Python API gains `Project.flow_schemas()`.
- New essay, [Why a language, not a library](docs/why-a-language.md): what the checker can prove before a run,
  what a new language costs, and when to use LangGraph, Temporal, BAML or plain Python instead.
- New [comparison page](docs/comparison.md): ganymede-flow next to plain Python, LangGraph, Temporal and BAML,
  with what each does well and where to choose it instead.
- **Local models need no API key:** a provider with `kind = "openai"` and a `base_url` may leave `key_env` out, so
  Ollama, vLLM, llama.cpp and LM Studio work as they are: ganymede-flow sends no `Authorization` header, and
  `gmd doctor` says no key is needed. A provider that names a `key_env` still fails when that variable is unset.
  See [the local-models example](examples/local-models/README.md) and
  [language.md](docs/language.md#agent-settings).

## 1.2.0 - 2026-12-08

Still language version 1 and journal format 4. The Python API and the HTTP API are unchanged.

- **`gmd generate` (experimental):** write a short TOML spec of what a project is for, its flows and its tools,
  and `gmd generate spec.toml` builds the project. A model drafts the types, agents, flows, tests and mock
  script; the tools and the authority each flow holds come straight from your spec, and the model cannot widen
  them. A draft is written only when it checks, its tests pass, every flow has a test and its worst case fits
  your budget; problems go back to the model a bounded number of times, and you approve the plan before any
  file is written. Works with `--mock`, so it needs no API key to try. The README now shows it in a recording.
  See [generate.md](docs/generate.md).
- New tests for `gmd estimate` and the budget warnings (B001, B002), closing gaps a mutation-testing pass found:
  a limit is exceeded only above it and never at it (calls and time), a malformed budget gets no warning of its own,
  a cost budget nested anywhere in a flow still needs a price, and the estimate table's indentation and width.
  Nothing changes in how ganymede-flow behaves.

## 1.1.0 - 2026-12-07

Still language version 1 and journal format 4. The Python API and the HTTP API only grow; journals in SQLite and
PostgreSQL are read and written as before.

- **A journal in TinyDB:** `journal = "tinydb:.ganymede/journal.json"` (also `--journal`, `GANYMEDE_JOURNAL` and
  `Project(journal=...)`), after `pip install "ganymede-flow[tinydb]"`. It is plain JSON you can read and back up,
  written so a crash never leaves half a file, for one process at a time. See [the journal](docs/journal.md#where-the-journal-is-kept).
- `MemoryJournal`, a journal in memory for tests of your own code, with no file and no dependency.
- **Safer, faster tool sandbox:** a flow file at the top of a project no longer makes the folder that holds the project searched for tool code (and its JavaScript readable by TypeScript tools). Tools next to the project, or in its src/ layout, are found as before; tools one level above the project now need to be listed under `[host] paths`.
- Internal: the journal is now an interface (`JournalStore`) with one shared set of tests that every backend passes.

## 1.0.2 - 2026-12-06

A maintenance release: nothing changes in how ganymede-flow behaves, so there is no need to hurry to upgrade.
Still language version 1 and journal format 4; the Python API and the HTTP API are unchanged.

- New tests closing gaps a mutation-testing pass found: budget enforcement at the exact cost limit, a breach
  caught after a tool call that no pre-call estimate could predict, `wait_seconds`'s unit conversion and its
  zero-length guard, and the `gmd doctor` checks for Node.js and the Postgres journal's waiting-run count.
- Internal reorganization only, with no change to any documented behavior: the engine's checker and the `gmd`
  CLI were each split from one large file into a package of smaller modules, and the test suite into themed
  folders.

## 1.0.1 - 2026-12-05

A maintenance release: nothing changes in how ganymede-flow behaves, so there is no need to hurry to upgrade.
Still language version 1 and journal format 4; the Python API and the HTTP API are unchanged.

- New tests for two journal behaviours nothing checked before: `gmd journal encrypt` counting a run whose
  agent memory is encrypted (it says how many runs now need the key), and a step stopped by a budget keeping
  the rounds, tokens, time and cost it had already spent in the journal.

## 1.0.0 - 2026-12-05

ganymede-flow 1.0. From this release on, the public Python API only grows: names and their parameters are added
to, never removed or changed incompatibly, until 2.0 ([python-api.md](docs/python-api.md#compatibility)). The
language keeps the promise it already made: a program that checks clean under language version 1 keeps checking
and keeps meaning the same thing ([language.md](docs/language.md#versioning)). Journals are upgraded on first
open as before ([journal.md](docs/journal.md)).

This release also brings a playground in the browser, four example projects, and `fail` messages built from
values.

### Before you upgrade

Still language version 1 and journal format 4. The Python API and the HTTP API are unchanged. One behaviour
changed:

- **`gmd run --no-journal` and waiting**: a run that has to wait now ends with exit code 2 (failed) instead of
  10 (suspended). A script that treated 10 as "waiting" after `--no-journal` should run without `--no-journal`,
  since such a run could never be continued anyway.

### What's new

- The product is now called ganymede-flow everywhere: in `gmd` messages and diagnostics, `gmd init` scaffolds,
  the docs, the VS Code extension's name and the PyPI package descriptions. Package names, the `gmd` command,
  `.gmd` files and the `X-Ganymede-*` HTTP headers are unchanged.
- The README now opens with the problems ganymede-flow solves and who it is for, and a new "Why a new
  language?" section compares it with plain Python, LangGraph, Temporal and BAML, including when each of those
  is the better choice.
- **A playground in your browser**: check, test and run the example flows with nothing installed and no API
  key, at <https://ziv-shapira.github.io/ganymede-flow/>. Runs use the example's mock answers, approvals are
  approved for you, and a run waiting for an answer or an event can be continued from the page.
- **Four example projects** in [examples/](examples/), each with a README and tests: a pull-request reviewer, a
  research brief from one trusted site, a refund desk where a person approves every refund, and invoice intake
  that waits a week for payment.
- The README now opens with a short recording of `gmd check`, `estimate`, `run` and `resume`.
- **`fail` takes any `Text`**, not only a text literal, so a failure can say what went wrong:
  `fail "invoice " + inv.number + " was not paid within 7 days"`. A message that is not `Text` is E012.
- `gmd run --no-journal` now reports a run that has to wait (for an approval nobody gives at the terminal, a
  question, an event or a timer) as failed, with exit code 2 and a hint. Before, it said the run was suspended,
  though with no journal it could never be continued.
- Fixed: a `human.review` mock that answers with a changed copy of the value it was given
  (`mock human.review(v) = edited({ v with total: 7 })`) crashed the test with `KeyError: None`. It now works,
  and the edit is still checked against the reviewed value's type.
- Fixed: an agent with an `Image` or `Document` parameter got a least-privilege warning (W001) for the `fs.read`
  it needs to read those files.

## 0.15.0 - 2026-12-04

Ganymede's biggest release so far: memory and state that last across runs, flows that wait for answers, events
and time, tests and evals, agents that use other agents, MCP tools, images and documents, streaming,
OpenTelemetry traces and a journal in PostgreSQL.

### Before you upgrade

Still language version 1, and a program that checked clean before still means the same, with these exceptions:

- **New keywords**: `per`, `thread`, `event`, `state`, `approval`, `test`, `mock`, `real`, `expect` and `as`.
  A `.gmd` file that uses one of them as a name must rename it.
- **New built-in names**: `none`, `some`, `Image`, `Document`, and the `text.`, `list.`, `math.`, `map.`,
  `image.` and `document.` helpers. A tool, agent or flow you declared with one of these names must be renamed.
- **Prompts are templates now**: a prompt that contains `{{` or a template tag (`{end}`, `{else}`,
  `{for x in y}`, `{if x}`) as plain text reads it differently. Write `{{` for the `{` of those.
- **Simpler JSON for unions.** A `Text`, number, `Bool` or list in a union is now written as itself,
  not as `{"variant": "Text", "value": ...}`, and so is a record when nothing else in the union is a record or
  a variant (as in `Contact?`). `none` is `null`. The old tagged form is still accepted as input. `none`,
  `some` and the `map.` helpers are new built-in names.
- **The journal format is now 4**: an older journal is upgraded the first time this version opens it, after a
  copy is saved as `journal.db.format<N>.bak`, and an older `gmd` cannot open it afterwards. Runs started
  before resume as they were.
- **HTTP API**: still version 1. Its additions are optional, and a run's `status` may now also be `cancelled`.
- **Python API**: a custom `provider=` keeps working; it is offered new optional keywords only if its
  `complete()` accepts them. New: `Project.test()`, `Project.eval()`, `Project.tester()`, `Project.stream()`,
  `on_event=` on `run()` and `resume()`, and the public `TestResult`, `EvalResult`, `FlowTester`,
  `FlowFailed` and `MockError`. `EvalResult.scorer` is now `scorers` (see evals below).

### Threads, waiting and memory

- **Memory that lasts across runs**: `memory 30 per thread` on an agent keeps its last 30 questions and answers
  across every run started with the same thread id: `gmd run --thread ID`, `app.run(..., thread="ID")` in
  Python, or `"thread"` in `POST /runs`. Use a user or conversation id, and a chat assistant picks up where the
  last run left off. A flow that may call such an agent needs a thread, and a run sees the thread as it was when
  it started, so a resumed run remembers the same things. The memory is kept in the journal (encrypted with it)
  until you clear it: `gmd threads`, `gmd threads show ID` and `gmd threads clear ID`, with the same in Python
  (`threads()`, `thread_memory()`, `clear_thread()`) and over HTTP (`GET /threads`, `GET` and `DELETE
  /threads/{id}`). `gmd runs --thread ID` lists a thread's runs.
- **State per thread**: declare facts a conversation keeps across runs, with a type and a default
  (`state profile: Profile per thread = { plan: free, visits: 0 }`), read them with `thread.profile` and
  replace them with `thread.profile = ...`. Reads see the thread's current value and are journaled, so a resumed
  run replays what it read; writes are checked against the type, limits included. If you change the type and a
  stored value no longer fits, the run stops with an error saying how to clear or set it. See a thread's state
  with `gmd threads show ID`, `thread_state()` or `GET /threads/{id}`; set it with `set_thread_state()` or
  `PUT /threads/{id}/state/{name}`; forget it with `gmd threads clear ID [--state NAME]`, `clear_thread()` or
  `DELETE /threads/{id}`, which now forget state as well as memory. In tests, state starts at its defaults and
  `expect thread.profile.visits == 1` works; `FlowTester.run(..., state={...})` sets starting values. This is
  journal format 4.
- **Idle threads are forgotten**: `thread_ttl = "30d"` under `[run]` in `ganymede.toml` forgets what a thread
  remembers once it has been idle that long (nothing added, no run started or changed, and no run of it still
  waiting). A run that starts in such a thread starts fresh, and `gmd serve` sweeps every 10 minutes.
  `gmd threads expire` does it at once (`--idle 30d` without the setting, `--dry-run` to list them), and so does
  `app.expire_threads()` in Python. The runs themselves stay in the journal.
- **Flows can wait for answers, events and time**, for as long as it takes, without holding a process:
  - `let qty: Int in 1..100 = await human.ask("How many?")` asks a person for a typed value. An answer that does
    not fit is refused and the run keeps waiting. Answer at the terminal, or later with
    `gmd resume RUN --answer 3`, `app.resume(run_id, answer=3)` or `POST /runs/{id}/answer` (the approver token
    may answer too).
  - `event payment_received: Payment` declares something from outside, and
    `match await event.wait("payment_received", 48h) { received(p) => ... timed_out => ... }` waits for it. Send
    it with `gmd signal RUN payment_received --value-file payment.json`, `app.signal(...)` or
    `POST /runs/{id}/events/payment_received`; a value that does not fit is refused, and an event sent early is
    kept until the run asks for it.
  - `await time.sleep(24h)` waits. `gmd serve` wakes such runs on time, and times out `event.wait`s; without it,
    `gmd resume RUN` continues a run whose time is up.
  - Durations are written `30s`, `5min`, `2h` or `7d`. New checks: E089 (`human.ask` with nothing saying what
    type its answer is), E090 (a duration out of place, or zero) and E091 (an event that is not declared).
- **Cancel a run**: `gmd cancel RUN`, `app.cancel(run_id)` or `POST /runs/{id}/cancel` ends a run for good,
  whether it is waiting or working. A working run stops at its next step, and its tool workers are stopped at
  once when it runs in the same process. A cancelled run cannot be resumed; `gmd resume` on one exits with
  code 11.

### Language

- **Optional values and maps**: `Text?` is a `Text` or `none` (`null` in JSON), so a record can have fields an
  agent may leave out (`phone: Text?`), and `match x { none => ...  some(p) => ... }` takes the value out.
  `[Text: Int]` is a map, written `["a": 1]` or `[:]`, used with `map.get`, `map.get_or`, `map.set`,
  `map.remove`, `map.has`, `map.keys`, `map.values` and `map.len`.
- **Built-in helpers for text, lists and numbers**, so everyday computing no longer needs a tool:
  `text.lower`, `text.trim`, `text.split`, `text.join`, `text.replace`, `text.slice`, `text.contains` and more;
  `list.sort`, `list.unique`, `list.concat`, `list.slice`, `list.sum`, `list.max(xs, fallback)`;
  `math.round`, `math.min`, `math.abs`, `math.to_float`. `text.to_int(t)` returns `number(n)` or
  `not_a_number` for you to `match`. They are checked like any call and never fail on valid input. A tool,
  agent or flow you declared with one of these names must be renamed. See "Built-in helpers" in the language
  reference.
- **Import a file under a name**: `import "lib/github.gmd" as gh` keeps that file's names apart from yours:
  you write `gh.search(q)`, `gh.Issue`, `tools [gh.search]`, so two libraries can both have a `search`. A plain
  `import` works as before.
- **Prompts that read like prompts**: a `"""` text block runs over several lines, keeps `"` as it is and drops
  its common indentation, so a long prompt no longer needs `\n` escapes. `{ file "prompts/classify.md" }` reads
  an agent's prompt from a file next to the `.gmd` file; it is checked like an inline prompt and stored with the
  run, so a resumed run uses the prompt it started with. Prompts are now templates: `{for t in tickets}...{end}`
  repeats a section for each item of a list, `{if strict}...{else}...{end}` includes one when a `Bool` is true,
  and `{{` is a literal `{`. New checks: E096 (tags that do not pair up) and E097 (`{for}` over something that is
  not a list, `{if}` on something that is not a `Bool`); E070 also covers prompt files. `gmd run --prompts` shows
  each prompt as it is sent, and `gmd show RUN --prompts` shows a finished run's. This changes the meaning of
  prompts that contained `{{`, `{end}`, `{else}`, `{for ... in ...}` or `{if ...}` as text: write `{{` for the
  `{` of those.
- **Prompt templates match variants**: `{if t.urgency == high}...{end}` includes a section when a value is
  that variant, and `{if t.urgency != low}` when it is not. `{else if ...}` chains conditions, closed by one
  `{end}`. A comparison with a variant the value cannot be, or with a value that is not a variant, is the
  new check E098. Before, a flow had to turn the variant into a `Bool` for the prompt.

### Agents and models

- **Show agents images and documents**: give an agent a parameter of the new built-in type `Image` or
  `Document` (or a list of them) and the model sees the picture or the PDF, not a file name. Make one with
  `image.file("photos/cat.png")`, `image.url(...)`, `document.file(...)` and so on, or pass
  `{"path": "..."}` as input. Reading a file needs `fs.read` in the agent's `uses`. `Image`, `Document`,
  `image.` and `document.` are new built-in names.
- **Settings for each agent**: `with { max_tokens: 800, rounds: 2, retries: 0, temperature: 0.0, thinking: 8k,
  system: "..." }` on an agent sets how its model calls are made. Before, every agent shared `[run] max_tokens`
  and `max_rounds`, so a one-word classifier reserved as much of a budget as a long writer. Keys left out keep
  the `[run]` values. `gmd estimate` and budgets use each agent's own limits. `system` is a fixed system prompt,
  sent before Ganymede's own instructions; it cannot insert `{name}`. New checks: E086 (an unknown or repeated
  setting), E087 (a bad value, or `thinking` without `max_tokens` above it, or with `temperature`) and E088
  (`{name}` in `system`). See "Agent settings" in [docs/language.md](docs/language.md#agent-settings).
- **Models from other providers**: `[providers.NAME]` in `ganymede.toml` adds an Anthropic endpoint or any API
  compatible with OpenAI's chat completions (`kind = "openai"`, `key_env`, `base_url`). Write such a model as
  `NAME:model`, usually in `[models]`: `cheap = "openai:some-model"`. Bare model ids still go to Anthropic.
  Keys stay in environment variables; `gmd doctor` says which are missing.
- **Prompt caching**: Ganymede now asks Anthropic to cache each agent's tools and system prompt and the
  conversation so far, so tool rounds, retries and `memory` agents pay less for input they already sent. It
  does so for models priced with the new optional `cache_read` and `cache_write` in `[prices]`, and for models
  with no price. A model priced with only `input` and `output` is not cached, so its cost stays exact; add the
  two cache prices to turn caching on. Budgets still never let a call start that could go past a limit.
- **Thinking**: with an Anthropic model, `thinking` turns on extended thinking, and the model's thinking is kept
  through tool rounds as the API requires.
- **Agents can delegate to agents and flows**: an agent's `tools [...]` may now list agents and flows as well as
  tools, so the model decides when to hand part of its work to a specialist. Their arguments are checked against
  their parameters, their answers go back to the model, and what they spend counts toward the caller's budgets;
  `gmd estimate` includes it. A flow called this way may wait for a person, and the agent picks up where it
  stopped once that is answered. Their steps are journaled under the tool call, so a resumed run replays them.
  A listed agent's `uses`, or a flow's `grants`, must be within the calling agent's `uses` (E031 now says so too),
  and an agent that can reach itself through `tools` is E066.
- **Descriptions for what a model may call**: a text after a tool's, agent's or flow's return type, or after a
  parameter's type, is what the model is told it does:
  `tool fs.read(path: Text "A path in the project") -> Text "Reads a text file." needs [...] = ...`. Before,
  every tool was described to the model only as "Host tool `name`".
- **Approve an agent's risky tool calls**: mark a tool `approval` (`needs [net] approval = python
  "billing:refund"`) and each call an agent's model makes to it waits for a person, who sees the agent, the
  tool and the arguments, and approves or rejects as for `human.approve` (at the terminal, `gmd resume
  --approve/--reject`, Python or `POST /runs/{id}/approve`). A rejected call does not run: the agent is told,
  with your reason, and carries on. Flows that call the tool directly are not asked.
- **MCP tools**: declare a server in `ganymede.toml` (`[mcp.github]` with `command = [...]` for a local one, or
  `url` and `headers` for a remote one) and use its tools like any other: `tool search(q: Text) -> [Issue]
  needs [net] = mcp "github:search_issues"`. Agents and flows call them with the usual capability checks,
  journaling, `idempotent`, `approval` and tests. A server starts with the run and stops when it ends. MCP
  servers run outside Ganymede's sandbox, so `gmd check` warns about each one (W008); `gmd doctor` starts them
  and compares your declarations with what they list.

### Testing and evals

- **Tests in the language**: a `test "name" { ... }` declaration runs flows with every agent, tool, person and
  event wait answered by its own `mock`s (`mock classify(m) = billing`, `mock human.approve(v) = approved`,
  `mock event.wait(name) = received(4)`), or tools marked `real`, then checks the outcome with `expect` and
  `calls(name)`. `gmd test` runs them with no API key and exits 1 if one fails, and so does `app.test()` in
  Python. The checker makes sure a test mocks everything it may reach (E093), so a test never calls a model by
  accident. New checks: E092 to E095 and W007. See "Tests" in [docs/language.md](docs/language.md#tests).
- **Testing flows from Python**: `app.tester({...})` runs a project's flows with mocks written in Python, so
  they can be tested with pytest: `{"classify": lambda m: {...}, "draft_reply": "Hi", "human.approve": True}`.
  A mock is a function of the call's arguments, an answer for every call, or several answers taken in
  turn. `.real("tool")` runs a tool for real, `.run(flow, ...)` returns the result as plain Python data, and
  `.calls(name)` lists the arguments of every call. Nothing is journaled and no model is called. New public
  names: `FlowTester`, `FlowFailed` and `MockError`. See [docs/python-api.md](docs/python-api.md#flowtester).
- **Evals**: `gmd eval FILE FLOW --cases cases.jsonl --score SCORER` runs a flow over every case with the real
  model, scores each result with a flow that returns a score from 0.0 to 1.0, and reports the mean, the
  failures and the cost. `--budget '$2'` refuses to start if the worst case could cost more, `--out` saves the
  scores, and `--baseline` compares with an earlier run and exits 1 if the mean drops. In Python: `app.eval()`.
- **Evals with several scores and repeated runs**: `gmd eval ... --score exact --score tone` scores every
  result with each scorer flow and reports each one's mean as well as the overall mean (`score=["exact",
  "tone"]` in Python). `--repeat 5` runs each case five times and reports how much each score varies between
  runs (the spread), since a model does not answer the same way twice. `--budget` counts every scorer and run,
  and `--baseline` compares each scorer's mean too. `EvalResult` now has `scorers` (it had `scorer`),
  `repeat`, `means`, `spread` and each case's `runs` and `scores`, and `failures` counts runs. Files saved
  with `--out` before this still work as a baseline.
- **Mock scripts can answer by input**: an entry `{"when": {"m": "The app crashes"}, "answer": ...}` in a
  `--mock` script answers every call whose arguments match, as often as it matches, so one script can serve many
  eval cases. Entries without `when` are used in order, as before.

### Running and operating

- **Watch a run as it happens**: `gmd run ... --stream` prints the run's events as JSON lines (each agent call,
  the model's words as it writes them, each tool call, and how the run ended). `gmd serve` streams them as
  server-sent events from `GET /runs/{id}/stream`, or from `POST /runs` with `"stream": true`, and Python has
  `for event in app.stream(flow, ...)`. See [docs/streaming.md](docs/streaming.md).
- **OpenTelemetry traces**: set `OTEL_EXPORTER_OTLP_ENDPOINT` and every run is sent to your collector (Jaeger,
  Tempo, Honeycomb, ...) as a trace with a span per agent and tool call, token counts included. Nothing to
  install, and no prompts or answers are sent. See [docs/observability.md](docs/observability.md).
- **Keep the journal in PostgreSQL**: `pip install "ganymede-flow[postgres]"`, then set
  `GANYMEDE_JOURNAL=postgresql://...` (or `journal = "postgresql://..."` in `ganymede.toml`, or `--journal`).
  Several `gmd serve` processes, on several machines, can share it. Everything works as with the SQLite file,
  encryption included; `gmd doctor` checks the connection. A password in the URL is never shown. See
  [docs/journal.md](docs/journal.md#a-journal-in-postgresql).
- `GANYMEDE_JOURNAL` names the journal (a file or a URL) ahead of `ganymede.toml`.
- **Webhooks can send events**: a `[[serve.hooks]]` entry with `event = "paid"` and `run_field =
  "metadata.run_id"` sends event `paid` to the run its JSON body names, so a payment provider or CI system
  can wake the run waiting for it with `event.wait`, with nothing in between. `value_field` picks the event's
  value out of the body (the whole body without it), and `flow` limits it to runs of one flow. It is signed
  like any hook, and a resent delivery is sent once. A `[[serve.hooks]]` entry with a key Ganymede does not
  know is now refused instead of ignored. See [docs/http-api.md](docs/http-api.md#hooks-that-send-an-event).

### Fixed

- With `--yes`, the trace line of an auto-approved tool call that needs approval showed garbled characters
  instead of an arrow.
- A tool argument holding a variant (such as an enum value) or `none` is now sent to the tool correctly.
- **Windows**: a `ganymede.toml` saved with a UTF-8 byte-order mark (as PowerShell 5.1's
  `Set-Content -Encoding utf8` and older Notepad write it) no longer fails with "invalid TOML" on line 1. A
  manifest that is not UTF-8 at all now gets a clear message instead of a Python error.

## 0.14.0 - 2026-12-03

Security fixes. The language version (1), the journal format (1) and the Python API are unchanged. The HTTP
API keeps version 1 but shows the approver token less, and changes how body-signed webhooks are deduplicated
(both below).

- **The license is now the Apache License 2.0**, instead of MIT, for both packages and the VS Code extension.
  It is as permissive as MIT, and it adds an explicit patent grant. A `NOTICE` file now comes with each package,
  and Apache 2.0 asks that you keep it when you redistribute Ganymede. Releases up to and including 0.13.0 stay
  under MIT.
- **A new security review** is in [docs/security.md](docs/security.md#review-of-2026-12-03). It covers the
  capability map, the network checks and journal encryption. It found seven issues, all fixed in this release:
- **The Python sandbox closes four network and file gaps.**
  - A tool with no `net` capability could send UDP through `socket.sendmsg`.
  - `socket.getaddrinfo(None, port)` let a scoped grant reach services on the local machine.
  - Reverse DNS lookups (`socket.getnameinfo`) went unchecked.
  - A file path relative to a directory descriptor (`dir_fd=`) was checked as if it were relative to the
    project folder. A scoped write could reach outside its scope, and `shutil.rmtree` failed under a scoped
    `fs.delete` on Linux. Now such paths are checked where they land, and `rmtree` works.
- **Accepting connections needs unscoped `net`**, in Python and TypeScript. A tool limited to
  `net("db.internal")` can no longer run a server or bind a UDP port of its own choosing. UDP clients still
  work. A tool that serves connections needs plain `net`.
- **With a journal key set, a run is resumed only when everything in it is encrypted.** A value put into the
  journal file by someone without the key is no longer replayed. If you started runs before setting the key,
  run `gmd journal encrypt` before resuming or approving them. Until then, `gmd resume` and `gmd serve` refuse
  those runs with a message saying so.
- **The approver token sees only what it needs in order to decide.** `GET /runs/{id}` shows it a run only
  while the run waits for an approval. It then gets the run's flow, status, times and the value to approve,
  but no arguments, result or steps. The answer to `approve` is trimmed the same way. To the approver, any
  other run, waiting or not, is the same `404 unknown_run` as one that does not exist. If an approver client
  read more than `awaiting` from a run, it needs the admin token for that now.
- **A webhook with `signature = "body"` runs each body once.** Before, a captured delivery could be resent
  with a new delivery id to start another run. Now the signature is the deduplication key, and a resend
  returns the first run with `"duplicate": true`, however long after and whatever delivery id it carries.
  GitHub redeliveries behave as before. A sender that sends the same body twice on purpose and wants two runs
  should switch to the default `timestamped` signature.
- **`shell` can be limited to named programs.** `uses [shell("git")]` lets a tool start `git`, found on PATH,
  and nothing else, in Python and TypeScript. A pattern with a slash is a path in the project
  (`shell("tools/*.sh")`). A command run through a shell (`os.system`, `shell=True`, `exec`) needs the shell in
  the scope too, since the shell can start anything. The program itself still runs outside the sandbox.
- **Fix**: scoped `net` grants (and now `shell` grants) no longer need the tool to take a `path` parameter.
  Before, `uses [net("api.example.com")]` on a tool without one was error E063, and at run time the host was
  checked against the `path` argument. The workers check hosts and programs themselves.
- **`gmd serve` no longer prints a generated admin token.** When `GANYMEDE_SERVE_TOKEN` is not set, the token
  it makes goes to `.ganymede/admin-token`, readable only by you on Linux and macOS, and is removed on
  shutdown. Read it from there, or set the variable.

## 0.13.0 - 2026-12-03

Security work. The language version (1), the journal format (1), the Python API and the HTTP API are unchanged.
`gmd` gains `gmd journal rekey`.

- **TypeScript tools are held to their network scopes.** A tool granted `net("api.example.com")` can now reach
  only that host. Before, Node let any `net` grant reach every host, and on Node 22 the network was not
  restricted at all. The Node worker now checks every connection (`fetch`, HTTP, TLS, WebSocket, raw TCP and
  UDP) and every DNS lookup against the call's grant, including on Node 22. This fixes finding 9 of the
  security review ([docs/security.md](docs/security.md)).
- **A scoped `net` grant no longer lets a tool connect to an IP address typed in directly**, in Python or
  TypeScript. An address is allowed when the scope matches it (`net("10.0.0.*")`) or when a lookup of an
  allowed name returned it. A tool that connects to a fixed IP under a name-only scope now gets a
  `PermissionError`: add the address to the scope. Connecting to a local socket (a Unix socket or Windows
  named pipe) now needs unscoped `net`.
- **Change the journal key with `gmd journal rekey`.** Stop `gmd serve`, make a new key with
  `gmd journal keygen`, put the current key in `GANYMEDE_JOURNAL_KEY_OLD` and the new one in
  `GANYMEDE_JOURNAL_KEY`, and run it. Every run is re-encrypted in one go; if anything fails, nothing changes.
  Afterwards the old key opens nothing.
- **Fix**: `gmd journal encrypt` could leave the plain text it replaced in the journal file's free space, where
  a tool reading the raw file could find it. It now rebuilds the file when it finishes. If you ran it on 0.12,
  run it again to clean the file up.

## 0.12.1 - 2026-12-03

Nothing changes for people using Ganymede: the language, the journal format, the Python API, the HTTP API and the
CLI are the same as in 0.12.0.

- Fixed a test of webhook signature checks that depended on timing and could fail the build now and then. The
  checks themselves were always correct.

## 0.12.0 - 2026-12-03

Security work. The language version (1), the journal format (1) and the Python API are unchanged. The HTTP API
(1) gains one error code, `journal_key`. `gmd` gains `gmd journal keygen` and `gmd journal encrypt`.

- **Capability kinds you make up are enforced while tools run.** A new `[capabilities]` table in
  `ganymede.toml` says what a kind like `db.write` may touch, as `fs`, `net` and `shell` grants:
  `"db.write" = ['net("db.internal")']`. A tool that declares `needs [db.write]` then runs with exactly that:
  it can reach `db.internal` and no other host, file or process. Map a kind to `[]` when it needs none of
  them. This fixes finding 8 of the security review ([docs/security.md](docs/security.md)).
- **New warning W006** when a tool needs a made-up kind that `[capabilities]` does not map: such a kind is
  checked before the run but nothing limits the tool while it runs. The warning shows the line to add.
  Existing projects keep running.
- **The journal can be encrypted.** Install `pip install "ganymede-flow[encrypt]"`, make a key with
  `gmd journal keygen` and set it as `GANYMEDE_JOURNAL_KEY` (or the variable `[run] journal_key_env` names).
  Every run from then on keeps its arguments, results, model conversations and tool inputs encrypted;
  `gmd runs` still lists runs without the key. Runs written before stay readable, and `gmd journal encrypt`
  encrypts them. Keep a copy of the key: without it, encrypted runs cannot be read or resumed. The journal
  format is unchanged, but a `gmd` older than 0.12.0 cannot read encrypted runs.

## 0.11.0 - 2026-12-03

New language features, added to language version 1. `memory` is now a keyword, so a `.gmd` file that uses it as
a name must rename it, and a `match` on `human.review(...)` without a `_` arm must add an `edited(x)` arm (E013).
The journal format (1) and the HTTP API (1) are unchanged; their additions are optional. The Python API gains
an optional `edit=` on `resume`.

- **Reviewers can edit**: `human.review(draft)` now returns `approved | edited(T) | rejected(Text)`, so a
  person can approve their own changed version and the flow gets `edited(value)`. Edit at the console (`e`),
  with `gmd resume RUN --edit "new text"` (JSON for non-`Text` values, or `--edit-file FILE`),
  `{"approved": true, "value": ...}` on `POST /runs/RUN/approve`, or `resume(..., edit=value)`. The edit must
  fit the reviewed value's type and limits; one that does not is refused and the run keeps waiting (HTTP 400
  `invalid_edit`).

- **Agents that remember**: `agent tutor(q: Text) -> Text memory 10 { "..." }` makes every call of `tutor` in
  a run continue one conversation, so the model sees its last 10 questions and answers. Only finished calls
  are remembered, as the question and the final answer; tool calls and retried answers are not. A resumed run
  rebuilds the memory from the journal. A memory agent cannot be called inside `par` or `par for` (E084), and
  `memory 0` is E085. `gmd estimate` counts the extra input.

- **`par for`**: `let summaries = par for t in tickets max 20 { summarize(t) }` runs the body once per item of a
  list, in parallel, and gives back the list of results in the list's order. The body is one expression; for
  more steps, call a flow. As with `for`, `max N` is required (E020) and a longer list fails the run before
  any item starts. If an item fails, items not started yet are skipped and the run fails with the first
  failing item's error; write `try` in the body (`{ try summarize(t) }`) to keep each item's failure as a
  value instead. A resumed run replays each item's steps, whatever order they finished in.
- **`[run] max_parallel`** in `ganymede.toml` (default 8) limits how many `par` branches and `par for` items
  run at the same time, to stay within provider rate limits. `par` used to start every branch at once.
  `gmd estimate` takes it into account for time.

## 0.10.0 - 2026-12-03

New language features, added to language version 1. `with`, `break`, `matching` and `min` are now keywords, `text.of`
is a built-in name, and a tool, agent or flow can no longer have the same name as a variant that carries a payload
(E003), so a `.gmd` file that does any of these must rename it. Variant names in a `type` declaration must
now start with a lowercase letter (see the last fix below). The journal format (1), the HTTP API (1) and
the Python API are unchanged.

- **Arithmetic**: `+ - * / %` and unary `-` on two `Int`s or two `Float`s (never mixed; E076). `Int / Int`
  rounds toward zero. Dividing by zero, or an `Int` outside the signed 64-bit range, fails the run. See
  "Arithmetic" in [docs/language.md](docs/language.md).
- **Joining text**: `"Hi " + name`, with `text.of(n)` to turn a number, `Bool` or variant into `Text`.
- **`break`** leaves the innermost `loop` or `for` (E077 anywhere else).
- **Limits on types**: `Text max 280`, `Text min 1` (never empty), `Int in 1..5`, `Float in 0.0..1.0`, `Text matching "^[A-Z]+$"` and
  `[T] min 1 max 5`, anywhere a type is written. They go to the model in the JSON Schema. An agent answer outside a
  limit is retried like any invalid answer. Tool arguments and results, flow inputs, and values passed inside
  a flow are checked too. New checks: E078 (a limit that does not fit its type), E079 (a regex JSON Schema
  and Python would read differently) and E080 (a literal outside a limit). W004 now also warns about
  comparisons a range makes impossible. See "Limits and descriptions" in [docs/language.md](docs/language.md).
- **Descriptions**: a text after a type or a record field's type (`summary: Text "One sentence"`) is sent to
  the model as the field's description.
- **Fix**: in a project with imports, an error inside a record literal's field now points at the right file.
- **Fix**: a misspelled type in a `type` declaration, such as `summary: Txet`, was silently taken as a new
  variant called `Txet`. Capitalized names there are now always types, so it is E002 with "did you mean
  `Text`?". Write variants in lowercase (`yes | no`, `done(Text)`).
- **Fix**: large `Int` literals (above 2^53) are now exact; they were rounded.
- **Fix**: a union that includes another union with a payload variant, such as
  `type Outcome = Verdict | timeout` with `Verdict = approved | rejected(Text)`, rejected every agent answer.
- **Fix**: a list type's variants, as in `type Levels = [low | high]`, can now be used in a flow (they were E001).
- **Fix**: `Diff(d)` in a `match` gives `d` the record type, so `d.patch` is checked.
- **Stricter checks**, which may make a file that passed before fail: a record field, parameter or `par` name
  declared twice, a variant declared with different payloads, or a type named `Text`, `Int`, `Float`, `Bool`
  or `Unit` (E003); a type that contains itself (E081); a `match` arm that binds a payload its variant lacks
  (E082); a type name starting with a lowercase letter (E083); an unknown field in a prompt's `{t.field}`
  (E018). A `match` arm that can never run is now a warning (W005).

- **Build records and variants in a flow**: `{ summary: s, verdict: approved }` makes a record of the declared
  type with exactly those fields, `{ t with summary: s }` copies one with some fields replaced, and
  `rejected("reason")` makes a variant with its payload. New checks: E074 (the fields match no record type,
  or several) and E075 (a field given twice). See "Records and variants" in
  [docs/language.md](docs/language.md).
- **Fix**: a record returned into a union, such as an agent's `Diff` answer returned from a flow declared
  `-> Diff | Abort`, could not be matched by the caller. It now can.
- The README now calls the project ganymede-flow, the name it is installed under, instead of only Ganymede, and its VS Code install command no longer names an old extension version.

## 0.9.0 - 2026-12-02

New language features, added to language version 1. `and`, `or`, `not` and `try` are now keywords and `Error`
is a built-in type, so a `.gmd` file that uses any of them as a name must rename it. The journal format (1),
the HTTP API (1) and the Python API stay compatible; their additions are optional.

- **Failures you can handle**: `try f(x)` turns an agent answer that stays invalid, a failing tool,
  a rejected `human.approve` or a `fail` in a called flow into `ok(value) | failed(Error)`, which `match` makes
  you handle. Budget breaches, provider errors and capability violations are never caught. A caught failure
  is journaled, so a resumed run takes the same path.
- **Reviews with feedback**: `human.review(value)` returns `approved | rejected(Text)`, so a flow
  can act on a person's reason (for example, revise a draft) instead of stopping. Give the reason with
  `gmd resume RUN --reject "reason"`, `{"approved": false, "reason": "..."}` on `POST /runs/RUN/approve`, or
  `resume(..., approve=False, reason="...")`.
- **Conditions**: `and`, `or`, `not`, `<`, `<=`, `>`, `>=` and `( )`, so a flow can write
  `if review.score >= 0.8 and not draft.empty`.
- New checker codes: E071 (`try` with nothing to catch), E072 (`and`/`or`/`not` on a non-Bool) and E073
  (ordering two values that are not both Int or both Float).
- `gmd show` prints the reason given with a rejection, and marks steps whose failure a `try` caught.
- **Windows**: `gmd run` with stdin redirected from `NUL` (Task Scheduler, services, CI) no longer crashes with
  `EOFError` at `human.approve`. Windows reports `NUL` as a console, so `gmd` asked and got no answer; now the
  run suspends, to be answered with `gmd resume`. With `--no-journal` it fails with a clear message instead.

## 0.8.2 - 2026-12-01

- **Windows**: a `.gmd` file saved with a UTF-8 byte-order mark (as older Notepad and PowerShell 5.1 do) no
  longer fails with a syntax error on line 1.
- **Docs**: a standard README (install, quick start, features, documentation, contributing, license), which is
  also the PyPI page for `ganymede-flow`, and a CONTRIBUTING guide with the development setup, how to run the
  tests and open a pull request, and the release process.
- **PyPI**: the `ganymede-flow-cli` page has its own short description with working links (it linked to a
  file that does not exist on PyPI).

## 0.8.1 - 2026-12-01

- **Releases**: the release workflow updates a GitHub release that already exists for the tag (for example
  one drafted by hand) instead of failing, and is safe to re-run.

## 0.8.0 - 2026-12-01

The first release.

Stable interfaces: language version 1, journal format 1, HTTP API 1, and the Python API exported by
`ganymede_flow` (`__all__`).

- **The Ganymede language** (`.gmd` files): typed agents, tools and flows, capabilities checked before anything
  runs, budgets (`within { cost, time, calls, tokens }`) with `on_exceed` fallbacks, `match`, bounded
  `loop max N`, `par`, and `human.approve` for a person's decision.
- **The checker** reports every problem with a stable code (E, W and B), including a flow that can reach its
  end without `return` or `fail` (E068) and an `if` whose condition is not a `Bool` (E069). Literals:
  `"text"`, `12` (`Int`), `1.5` (`Float`), `true` / `false` (`Bool`), `[a, b]` (lists).
- **Lists**: literals, `[low | high]` item unions, `xs[i]` and `xs[i].field`, `for x in xs max N` (a longer
  list fails the run up front), `let x: T = ...` for a declared type, and `list.len`, `list.append` and
  `list.contains`.
- **Imports**: `import "lib/tickets.gmd"` brings in everything that file declares. Errors point at the right
  file, and a run keeps all of its files in the journal so it resumes with the code it started with.
- **Journaled runs** in SQLite: a run can wait for approval, survive a crash and resume by replaying finished
  steps. Each run records the engine and language versions that started it.
- **Sandboxed tools** in Python and TypeScript, each run in a separate worker process with a clean environment,
  limited to the capabilities its caller holds.
- **`gmd`**: `new`, `doctor`, `check`, `estimate`, `run`, `resume`, `runs`, `show`, `serve` and `lsp`.
- **`gmd serve`**, an HTTP API with separate admin and approver tokens, signed and timestamped webhooks
  (GitHub-compatible signatures available per hook) and schedules.
- **A VS Code extension** for `.gmd` files, using `gmd lsp`.
- Python 3.12 or newer. TypeScript tools need Node.js 22.6 or newer.
