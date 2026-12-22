# The ganymede-flow language, version 1

This is the reference for `.gmd` files: what you can write, what the checker enforces, what happens at run
time, and every diagnostic code. The grammar itself is
[`ganymede_flow/ganymede.lark`](../ganymede_flow/ganymede.lark); where this page and the code disagree, that
is a bug in one of them, so please report it.

- [Versioning](#versioning)
- [Files and lexical structure](#files-and-lexical-structure)
- [Declarations](#declarations): `import`, `type`, `caps`, `tool`, `agent`, `flow`
- [Statements](#statements)
- [Expressions](#expressions)
- [Types](#types)
- [Recoverable failures and reviews](#recoverable-failures-and-reviews)
- [Capabilities](#capabilities)
- [Budgets](#budgets)
- [Run-time behaviour](#run-time-behaviour)
- [Diagnostic codes](#diagnostic-codes)

## Versioning

A project states the language version it is written in, in `ganymede.toml`:

```toml
[project]
name = "my-app"
language = "1"
```

- The version is a whole number written as a string. There is one so far, `1`, which `gmd new` writes.
- A project without `language`, or a single `.gmd` file run with no `ganymede.toml`, is version `1`.
- `gmd` refuses to load a project whose version is newer than it supports, with a message that says which
  version it needs. It never guesses at syntax it does not know.

What a version promises:

- **Within a version, valid programs stay valid.** A later `gmd` may add warnings, new syntax, new budget
  keys or new built-ins, but a program that checks clean under version 1 keeps checking (warnings aside) and
  keeps meaning the same thing.
- **Anything that would break a valid program needs a new version.** Removing or renaming syntax, changing a
  type rule so that accepted code is rejected, or changing what a construct does at run time. When version 2
  ships, a `gmd` that supports it keeps supporting version 1 projects for at least one minor release, so
  projects can move when they choose.
- **Diagnostic codes are stable.** A code keeps its meaning; a retired code is never reused. Message text and
  `help` wording may improve at any time, so match on codes, not text.
- **Journals are versioned separately.** Whether a run started on one `gmd` resumes on another depends on the
  journal format; see [journal.md](journal.md).

## Files and lexical structure

- Source files end in `.gmd` and are UTF-8. A project is every `.gmd` file under the folder that holds
  `ganymede.toml` (skipping `.ganymede/`, `.git/`, `node_modules/` and `__pycache__/`). Each file is checked
  together with what it imports (see [`import`](#import)); otherwise declarations are not shared between
  files.
- Whitespace is insignificant. `// comments` run to the end of the line. There are no block comments.
- **Names** are letters, digits and `_`, not starting with a digit, and may be dotted: `plan`, `fs.read`,
  `human.approve`, `ticket.urgency`. A dot inside a name is either part of a declared name (`tool fs.read`) or
  field access on a variable (`plan.risk`); see [Expressions](#expressions).
- **Strings** are double-quoted with JSON escapes (`\n`, `\"`, `\\`, `é`), on one line. **Text blocks**,
  `"""..."""`, may span lines and contain `"` (but not `"""`), and have no escapes. If the opening `"""` ends
  its line, that line break is not part of the text, and neither is the line the closing `"""` starts on when
  it holds only spaces. The indentation that every non-blank line after the opening `"""` shares is removed.
  A text block works wherever a string does. See [Prompts](#prompts) for an example.
- **Numbers** are `12` or `1.5`. **Quantities**, used in budgets, are `$0.50` or a number with a unit
  (`30s`, `5min`, `60k`). A **duration** (`30s`, `5min`, `2h`, `7d`) is also the length of a wait; see
  [Waiting](#waiting-for-people-events-and-time).
- **Keywords**: `import as type caps tool agent flow needs idempotent approval uses tools model within grants let mut if else
  match loop for in max par on_exceed return fail break await effect true false and or not try with
  matching min memory per thread event state test mock real expect`. Keywords cannot be used as names.

## Declarations

A file is a sequence of declarations, in any order. Tools, agents and flows share one namespace; types,
capability sets, events and states each have their own.

### `import`

```
import "lib/tickets.gmd"
import "../shared/tools.gmd"
import "lib/github.gmd" as gh
```

- Brings in **everything** the named file declares, and everything that file imports in turn, as if it were
  written here. There is no selective import: an imported `classify` is called as `classify`.
- With `as NAME`, the file's types, capability sets, tools, agents and flows (and those of the files it imports
  without `as`) are written with a prefix: `gh.search(q)`, `gh.Issue`, `[gh.Issue]`, `uses gh.reading`,
  `tools [gh.search]`, `mock gh.search(q) = ...`. Inside the file itself they keep their short names. Two files
  imported with different names may declare the same names.
  - Variants, events and `state`s keep their names: a variant is a value that a model or a caller writes, and
    events and states belong to the whole program. A variant declared in two files is still one variant.
  - Prefixes chain: in a file imported `as gh`, a file it imports `as u` is `gh.u.` from outside. A file
    imported both ways is still one file with one set of declarations, so every spelling names the same one.
  - The name is one word, used once per file, and not one that already names built-in functions (`list`,
    `text`, `map`, `human`, `event`, `time`, `fs`, `net`, `shell`, `calls`); otherwise E070.
  - Agents and flows keep the prefix in the journal, in traces, in `gmd run file.gmd gh.triage` and in mocks
    (`{"gh.summarize": ...}`). A model calling the tool sees `gh__search`.
- The path is relative to the importing file, uses `/`, and ends in `.gmd`. A missing file, an absolute path
  or another extension is E070.
- A file imported more than once (directly or through other files) is read once, so diamonds and cycles are
  fine. A name declared in two of the files is a duplicate (E003), and the note says which file has the first.
- Errors in an imported file are reported against that file, and stop the importing file from running.
- A run keeps every file it was started with in the journal, so resuming it later runs exactly that code even
  if an imported file has changed since.
- `gmd run file.gmd FLOW` can run a flow from an imported file. In a project, though, each flow is listed and
  served once, by the file that declares it.

### `type`

```
type Category = billing | bug | feature | other          // a union of bare variants (an enum)
type Verdict  = approved | rejected(Text)                 // a variant may carry one payload type
type Ticket   = { category: Category, urgency: routine | urgent, summary: Text }   // a record
type Path     = Text                                      // an alias
type Steps    = [Text]                                    // a list
type Levels   = [low | high]                              // a list whose items are either
type Contact  = { name: Text, phone: Text? }              // an optional field: a Text or `none`
type Stock    = [Text: Int]                               // a map from Text keys to Ints
```

- A **union** is `A | B | ...`. Each alternative is a variant name, optionally with a payload `name(Type)`, or
  another type, whose variants are included (`type Outcome = Verdict | timeout`).
- A **record** is `{ field: Type, ... }`; a field's type may itself be an inline union.
- `[T]` is a list of `T`. Lists are written as literals (`[a, b]`, `[]`; see [Expressions](#expressions)),
  or come from agents, tools and the list built-ins.
- `T?` is an **optional** `T`: short for `T | none`. `none` is a built-in variant, the missing value, written
  as `null` in JSON. A limit goes after the `?` (`Text? max 280`); `[Text?]` is a list whose items may be
  `none`, and `[Text]?` a list or `none`. A payload cannot be optional (`found(Text?)` is a syntax error):
  name the type first, `type MaybeText = Text?`. See [Optional values](#optional-values).
- `[Text: T]` is a **map** from `Text` keys to `T` values; the keys are always `Text` (anything else is a
  syntax error). Maps are written as literals (`["a": 1, "b": 2]`, `[:]` for an empty one) and used with the
  `map.` [helpers](#built-in-helpers). See [Maps](#maps).
- Variant names are global within a program: `urgent` means the same variant wherever it appears, including
  inside a list type (`[low | high]` declares `low` and `high`). So a variant has one payload type everywhere:
  `done(Text)` in one type and `done(Int)` or a plain `done` in another is E003.
- **Types start with a capital letter, variants with a lowercase one.** A type's own name must start with a
  capital letter (E083). In a `type` body, a lowercase name that is not a type declares a variant
  (`urgency: routine | urgent`), and a capitalized name must be a declared or built-in type, so a typo like
  `summary: Txet` is E002 rather than a new variant called `Txet`.
- A record declares each field once (E003). The built-in types `Text`, `Int`, `Float`, `Bool`, `Unit` and
  `Error` cannot be declared again (E003), and neither can a variant called `some`, or `none` with a payload.
- A union cannot hold both a map and a record, at any depth (`[Text: Int] | Profile`, `[[Text: Int] | Profile]`):
  both are JSON objects, so a value could be either (E100). Wrap one in a variant: `found(Profile)`.
- A type cannot contain itself, directly or through other types (`type Node = { next: [Node] }`): E081.
- A text after the type, or after a record field's type, **describes** it. Descriptions go to the model in
  the JSON Schema and help it answer: `type Ticket = { summary: Text "One sentence" } "A support ticket"`.
  Single variants cannot have one. See [Limits and descriptions](#limits-and-descriptions).

### `caps`

```
caps readonly = [fs.read]
caps editor   = [fs.read, fs.write("src/**")]
caps team     = editor                                    // a set may name another set
```

A named, reusable list of capabilities. See [Capabilities](#capabilities).

### `event`

```
event payment_received: Payment "The payment provider confirmed a payment."
event go_ahead: Unit
```

Something from outside that a run can wait for with `event.wait("payment_received", 48h)`, and the type of the
value it brings. The type is checked like any other (E002), and a value sent to a run must fit it, limits
included, or it is refused. The text after the type describes it. See
[Waiting](#waiting-for-people-events-and-time).

### `state`

```
type Profile = { name: Text, plan: free | pro, escalations: Int in 0..100 }

state profile: Profile per thread = { name: "", plan: free, escalations: 0 }

flow support(message: Text) -> Text {
  let p = thread.profile                       // what the thread holds now, or the default
  if p.escalations >= 3 { return handoff(message, p) }
  thread.profile = { p with escalations: p.escalations + 1 }
  return answer(message, p)
}
```

Facts a thread keeps across its runs, such as a customer's plan or how often they escalated, where
[`memory N per thread`](#agent) keeps a conversation. A state has a name, a type and a default.

- **Reading.** `thread.NAME` is the value the run's thread holds when it is read, or the default if nothing was
  written yet; `thread.NAME.field` reads one field. Reads are live: a run resumed after a wait sees what the
  thread holds then, not what it held when the run started.
- **Writing.** `thread.NAME = e` replaces the whole value, which must fit the type, limits included (E012). One
  field cannot be written alone (E099): write `{ thread.NAME with field: e }`. When runs of one thread write
  the same state at the same time, the last write wins.
- **Journaled.** Each read and write is a step, so a resumed run gets the value it read before and does not
  write again.
- **The default** is a plain value of the type: it cannot call anything or read a state (E099). An unknown
  `thread.NAME` is E099 too.
- **A thread is required.** A flow that may read or write a state, directly or through the flows and agents'
  `tools` it calls, is refused a run without a thread, as for `memory N per thread`. With `--no-journal` the
  journal is kept in memory for that one run, so it reads the defaults and what it writes is forgotten when it
  ends; thread memory starts empty the same way.
- **Flows only.** Agents see state only when a flow passes it as an argument, and mocks cannot use it (E094).
- **A stored value that no longer fits.** If the type changed since a value was written, a read fails the run
  with an error naming the state. Clear it (`gmd threads clear ID --state NAME`) or set a new value, then
  resume the run.
- **From outside.** `gmd threads show ID` lists a thread's state with its memory, `gmd threads clear ID`
  forgets both (`--state NAME` only one state). Python has `thread_state()`, `set_thread_state()` and
  `clear_thread(..., state=)`, and HTTP has `GET` and `DELETE /threads/{id}` and
  `PUT /threads/{id}/state/{name}`. A value set from outside is checked against the declared type.
  Idle threads forget their state with their memory (`thread_ttl`), and a write counts as activity.
- **In tests**, every state starts at its default and writes are kept for that test only, so `expect` can read
  them: `expect thread.profile.escalations == 1`. `FlowTester.run(..., state={...})` sets starting values.

### `tool`

```
tool fs.read(path: Text) -> Text
  needs [fs.read] idempotent = python "tools.fs:read"

tool http.get(url: Text) -> Text
  needs [net] = ts "tools/http.ts:get"
```

- `needs` lists the **kinds** of authority the tool uses, never scopes (scopes belong to whoever calls it).
- `idempotent` says the tool is safe to run twice. If a crash interrupts a tool call, so nobody knows whether
  it ran, resuming re-runs it only if the tool is `idempotent`; otherwise `resume` refuses until you inspect the
  run and pass `--rerun`.
- `approval` makes an **agent's call wait for a person**: see [Approving an agent's tool calls](#approving-an-agents-tool-calls).
  `idempotent` and `approval` may both be given, in either order.
- `= python "module:function"` or `= ts "module:function"` names the host code. Python modules are found on the
  `[host] paths` from `ganymede.toml`; TypeScript needs Node 22.6 or newer.
- `= mcp "server:tool"` calls a tool of an **MCP server**. See [MCP tools](#mcp-tools).
- **Descriptions.** A text after a tool's, agent's or flow's return type says what it does, and a text after a
  parameter's type says what that parameter is. They are what a model is told when it may call it (an agent's
  `tools`); without one, the model gets a generic line.

  ```
  tool fs.read(path: Text "A path inside the project") -> Text "Reads a UTF-8 text file."
    needs [fs.read] idempotent = python "tools.fs:read"
  ```

#### MCP tools

A tool may run on a [Model Context Protocol](https://modelcontextprotocol.io) server. Declare the server in
`ganymede.toml`, and each tool you use from it in a `.gmd` file, with ganymede-flow types:

```toml
[mcp.github]                                # a local server, spoken to over stdio
command = ["npx", "-y", "@modelcontextprotocol/server-github"]
env = ["GITHUB_PERSONAL_ACCESS_TOKEN"]      # passed through from the environment; it gets no others

[mcp.search]                                # a remote server, over streamable HTTP
url = "https://search.example.com/mcp"
headers = { Authorization = "Bearer ${SEARCH_TOKEN}" }   # ${VAR} is read from the environment
timeout_seconds = 30                        # per call; the default is [host] timeout_seconds
```

```
type Issue = { number: Int, title: Text, state: open | closed }

tool search_issues(query: Text, repo: Text?) -> [Issue] "Searches GitHub issues."
  needs [net] idempotent = mcp "github:search_issues"
```

- The target is `"server:tool"`: a server declared as `[mcp.NAME]` and the name of one of its tools. A target of
  another form, or a server `ganymede.toml` does not declare, is E101.
- Each parameter is sent under its own name in the call's `arguments`; an optional one (`T?`) that is `none` is
  left out. The result is read by the declared return type: for `Text`, the result's text joined by new lines;
  for `Unit`, nothing; for anything else, its `structuredContent`, or else its text read as JSON. Then it is
  checked against the type, limits included, as any tool's result is. An error result (`isError`) or a
  protocol error is a tool error: `try` catches it as `tool_error`.
- Everything else works as for other tools: capability checks for callers, agents' `tools`, `idempotent`,
  `approval`, journaling and replay, `mock` and `real` in tests.
- **A server runs outside the sandbox.** ganymede-flow cannot see inside another program, so a tool's `needs` are
  checked before the run (callers must hold them) but not enforced while it runs; the checker says so once per
  server (W008). The server has whatever access its process, token or settings give it: keep those narrow. A
  local server starts with a clean environment (the variables in `env`, beside `PATH` and the like), in the
  project folder unless `cwd` says otherwise.
- **One server per run.** A server is started at a run's first call to it and stopped when the run ends or
  suspends, so nothing is shared between runs. A local server that crashes is started again at the next call.
- `gmd doctor` starts each server and compares every declaration with the tool the server lists: whether it
  exists, and the names and JSON types of its parameters.

### `agent`

```
agent classify(message: Text) -> Ticket
  model fast
  within { calls: 3 }
  { "Read this customer message and classify it.\n\nMessage:\n{message}" }

agent coder(plan: Plan) -> Diff
  uses editor tools [fs.read, fs.write]
  { "Implement this plan: {plan}" }
```

- The body is the prompt: a string, a text block, or `file "path"` (see [Prompts](#prompts)). `{name}` and
  `{name.field}` insert parameters; a name that is not a parameter is E050, and a field the parameter's
  record type does not have is E018.
- A tool, agent or flow names each parameter once (E003).
- Optional clauses, in any order:
  - `uses CAPS`: the authority the agent holds.
  - `tools [a, b]`: what the model may call: tools, and also agents and flows (see
    [Agents and flows as tools](#agents-and-flows-as-tools)).
  - `model NAME`: a model alias (`fast`, `large`, `default`, or any alias in `[models]`) or a model id.
  - `memory N`: the agent remembers its last `N` questions and answers in this run; `memory N per thread`, in
    every run of the same thread (see below).
  - `within { ... }`: a budget.
  - `with { ... }`: how its model calls are made (see [Agent settings](#agent-settings)).
- `= python "module:function"` in place of the prompt is reserved for agents written in host code, which
  language 1 does not have (E067). Put host code in a `tool` and call that instead.
- The model's answer must match the return type. Invalid answers are retried (`[run] max_retries`) and then
  fail the run. Each retry tells the model what was wrong. An answer cut off at `max_tokens` before it ended is
  reported as cut off, with the limit, rather than as broken JSON: raise `max_tokens` or ask for less.
- **Memory.** Without `memory`, every call starts a new conversation. With `memory N`, every call of the agent
  in the same run, from any flow, continues one conversation: the model sees the agent's last `N` questions
  (its prompt, filled in) and answers before the new question. Only finished calls are remembered, as the
  question and the final answer (a structured answer as JSON). Tool calls, tool results and invalid answers
  that were retried are not. `N` must be at least 1 (E085). Each run starts with empty memory, and a resumed
  run rebuilds it from the calls it replays. Calls running at the same time would race to add to one
  conversation, so a memory agent cannot be called inside `par` or `par for`, even through a flow (E084).

  ```
  agent tutor(question: Text) -> Text
    memory 10
    { "Answer the student's question: {question}" }
  ```

- **Memory across runs.** `memory N per thread` keeps the same memory across runs: every run started with the
  same thread id (`gmd run --thread ID`, `run(..., thread="ID")` in Python, `"thread"` over HTTP) continues the
  agent's conversation where the last run of that thread left it, still showing only the last `N` exchanges. A
  thread id is any printable text up to 200 characters that you choose, such as a user or conversation id.
  Runs of different threads, and runs without one, share nothing.

  ```
  agent assistant(message: Text) -> Text
    memory 30 per thread
    { "You are a support assistant. Reply to: {message}" }
  ```

  - A flow that may call such an agent, directly or through flows and agents' `tools`, needs a thread: a run
    started without one is refused before it begins, and `gmd serve` will not start with a hook or schedule on
    such a flow, since those start runs without one.
  - A run sees the thread as it stood when the run started. Exchanges that other runs of the thread add while
    it runs, or while it waits for a person, are not shown to it, so a resumed run sees what it saw before.
    Its own exchanges join the thread as each call finishes.
  - Runs of one thread may run at the same time; each adds its exchanges in the order they finish.
  - What a thread remembers is kept in the journal, encrypted with it when a key is set, and stays until it is
    cleared: `gmd threads` lists threads, `gmd threads show ID` shows what one remembers, and
    `gmd threads clear ID` (optionally `--agent NAME` or `--state NAME`) forgets it, state included. The runs themselves stay. Python and HTTP
    have the same (see their docs).
  - **Forgetting idle threads.** With `thread_ttl = "30d"` under `[run]` in `ganymede.toml` (a time in `s`,
    `min`, `h` or `d`), a thread is forgotten once it has been idle that long: nothing added to it, no run of it
    started or changed, and no run of it still waiting (running, queued or suspended, since a waiting run
    expects its memory to be there when it goes on). It happens when a run starts in the thread, so that run
    starts fresh, and every 10 minutes while `gmd serve` runs. `gmd threads expire` (or `--idle 30d` without
    the setting, and `--dry-run` to list them) and `expire_threads()` in Python do it at once. Its runs stay.
  - Memory is kept per agent name. Two flows that call the same agent in one thread share its memory.

#### Prompts

A prompt is a template. It is filled in with the call's arguments each time the agent is called.

```
agent summarize(tickets: [Ticket], strict: Bool) -> Summary
  { """
    Summarize these tickets for the on-call engineer.

    {for t in tickets}
    - {t.summary} (since {t.opened})
    {end}
    {if strict}
    Mention only tickets that block a customer.
    {else}
    Mention every ticket, most urgent first.
    {end}
    """ }

agent classify(message: Text) -> Ticket
  { file "prompts/classify.md" }
```

- **`{name}`, `{name.field}`** insert a parameter, or a loop variable inside its `{for}`. `Text` goes in as it
  is; anything else as JSON (a variant as `"high"`; use `text.of` in the flow for the bare word).
- **`{for x in list}...{end}`** repeats a section for each item of a list parameter or field (E097 if it is not
  a list). Inside, `{x}` and `{x.field}` are the item. Loops may nest.
- **`{if flag}...{end}`**, with an optional `{else}...` before `{end}`, includes a section when a `Bool`
  parameter or field is true (E097 if it is not a `Bool`); `{if not flag}` when it is false.
- **`{if t.urgency == high}...{end}`** includes a section when a value is that variant, and
  **`{if t.urgency != low}`** when it is not. The value's type must be a set of variants that has this one
  (E098: `{if t.summary == high}` on a `Text`, or a misspelled `{if t.urgency == hihg}`). A variant with a
  payload matches by name.
- **`{else if ...}`** tries another condition when the ones before it were false, and one `{end}` closes the
  whole chain:

  ```
  {if t.urgency == high}
  Page the on-call engineer.
  {else if t.urgency == normal}
  Reply today.
  {else}
  Reply this week.
  {end}
  ```
- **Tags pair up**: a `{for}` or `{if}` without its `{end}`, or an `{end}`, `{else}` or `{else if}` with nothing
  to close, is E096.
- **A tag alone on its line** (`{for ...}`, `{if ...}`, `{else if ...}`, `{else}`, `{end}`) takes the whole line with it, so a
  template laid out one tag per line leaves no blank lines behind.
- **`{{`** is a literal `{`. Any other `{` that does not start a tag or a name, as in JSON examples, is text.
- **`file "path"`** reads the prompt from a UTF-8 file, relative to the `.gmd` file that declares the agent and
  in any format but `.gmd`. It is checked like an inline prompt, with diagnostics pointing into the file. A path
  that is not relative, or a file that does not exist or is not UTF-8, is E070. `file` is not a keyword.
- **A run keeps its prompts**: prompt files are stored in the journal with the run's source, so a resumed run
  uses the prompts it started with even if the files have changed since.
- **Seeing a prompt**: `gmd run --prompts` (and `gmd resume` and `gmd signal`) shows each agent's prompt as it
  is sent, and `gmd show RUN --prompts` shows the prompt of each agent step of a run.

#### Agents and flows as tools

```
agent researcher(question: Text "What to find out") -> Findings "Searches the web; returns cited facts."
  uses [net] tools [http.get]
  { "..." }

flow deep_dive(topic: Text) -> Report "A full report. Slow and expensive: only when asked."
  grants [net]
{ ... }

agent lead(task: Text) -> Plan
  uses [net]
  tools [researcher, deep_dive, fs.read]
  with { rounds: 6 }
  { "Plan this task. Delegate research instead of guessing.\n\n{task}" }
```

An agent's `tools` may name agents and flows as well as tools, so the model decides when to hand part of the
work to them.

- The model sees each one as a tool whose input is its parameters, described by its description (see
  [`tool`](#tool)). What it returns goes back to the model: a `Text` as it is, anything else as JSON.
- **Arguments are checked** against the parameters, limits included. Arguments that do not fit go back to the
  model as a tool error (`invalid_arguments`), and nothing is called.
- **Authority only shrinks**: a listed agent's `uses`, or a listed flow's `grants`, must be within the calling
  agent's `uses`, scopes included (E031). Its tools run with its own authority, as when a flow calls it.
- **No recursion**: an agent that can reach itself through `tools`, directly or through flows and other agents,
  is E066.
- **Failures go back to the model**: what `try` would catch (an answer still invalid after its retries, a tool
  error, a rejected `human.approve`, a `fail`) becomes a tool error the model can react to. A budget breach, a
  provider error and a capability violation stop the run, as they always do.
- **Budgets**: what a callee spends counts toward the calling agent's `within` and every budget around it.
  `gmd estimate` counts up to `[estimate] tools_per_round` calls of the dearest callee in each of the agent's
  model calls, so a deep delegation shows its worst case before anything runs.
- **People**: a flow called this way may wait for a person (`human.approve`). The run suspends; once it is
  answered, the agent continues its conversation where it stopped.
- **Journal**: the callee's steps are recorded under the tool call, so a resumed run replays them instead of
  running them again.
- **Memory**: tool calls in one model turn run one after another, so a `memory` agent may be listed. A `memory`
  agent reachable this way from inside `par` or `par for` is E084, as for any call.

#### Agent settings

```
agent classify(message: Text) -> Ticket
  model fast
  with { max_tokens: 800, rounds: 2, temperature: 0.0,
         system: "You triage support tickets for Acme. Be strict about urgency." }
  { "Classify this message:\n{message}" }
```

`with { key: value, ... }` sets how this agent's model calls are made. Every key is optional; one left out
takes the value under `[run]` in `ganymede.toml`, or the built-in default.

| Key | Value | Default | Meaning |
|---|---|---|---|
| `max_tokens` | tokens, `800` or `8k` | `[run] max_tokens` (4096) | Output allowed per model call, thinking included. Budgets reserve this much before each call, so a small value keeps a small agent cheap to admit. |
| `rounds` | a whole number ≥ 1 | `[run] max_rounds` (8) | Model calls one call of the agent may make, tool rounds and retries included. |
| `retries` | a whole number ≥ 0 | `[run] max_retries` (2) | Invalid answers retried before the call fails. |
| `temperature` | `0.0` to `1.0` | the provider's | Sampling temperature. |
| `thinking` | tokens, `8k` | off | Extended thinking per model call, on models that support it. Needs `max_tokens` in the same `with`, above it, and cannot be combined with `temperature`. |
| `system` | text | none | A system prompt, sent before ganymede-flow's own instructions (the answer's JSON Schema). It cannot insert `{name}` (E088): it is the same on every call, which is what lets it be cached. |

- An unknown key, or a key given twice, is E086. A value of the wrong kind, out of range, or in conflict with
  another (`thinking` without `max_tokens` above it, or with `temperature`) is E087.
- `gmd estimate` and budget checks use the agent's own `max_tokens`, `rounds` and `retries`.
- A provider that does not take a setting fails the call with a provider error, which `try` does not catch and
  which leaves the run resumable (the OpenAI-compatible provider does not take `thinking`).
- **Prompt caching.** ganymede-flow asks the provider to cache the stable start of each request: the tools and
  system prompt, and the conversation so far, which later rounds of a call and later calls of a `memory` agent
  reuse. It does so for a model priced with `cache_read` and `cache_write` in `[prices]`, or with no price at all.
  A model priced with only `input` and `output` is not cached, so a cache write, which costs more than plain
  input, is never charged at a lower price than it costs. Budgets assume the dearer of `input` and
  `cache_write` for every input token before a call, so a cache never lets a call past a limit.
- **Providers.** A model written `NAME:model` (usually in `[models]`) goes to `[providers.NAME]` in
  `ganymede.toml`: Anthropic, or any API compatible with OpenAI's chat completions. A bare model id goes to
  Anthropic. Prices are looked up by the model as written, `[prices."openai:some-model"]`.

  ```toml
  [models]
  cheap = "openai:some-model"

  [providers.openai]
  kind = "openai"                 # "anthropic" or "openai"
  key_env = "OPENAI_API_KEY"      # the variable holding the key; the key never goes in this file
  base_url = "https://api.openai.com/v1"
  ```

  **Local models.** A server of your own that speaks the same API (Ollama, vLLM, llama.cpp, LM Studio) needs no
  key: for `kind = "openai"` with a `base_url`, leave `key_env` out and no `Authorization` header is sent. A
  `cost` budget still needs a price for the model, so give it a zero price. Local models vary in how well they
  follow a JSON Schema, so expect more invalid answers (`[run] max_retries`, or `retries` in an agent's `with`)
  than from a hosted model, and `thinking` is not available.

  ```toml
  [models]
  local = "ollama:llama3.1"

  [providers.ollama]
  kind = "openai"
  base_url = "http://localhost:11434/v1"      # no key_env: nothing is sent

  [prices."ollama:llama3.1"]
  input = 0.0
  output = 0.0
  ```

### `flow`

```
flow triage(message: Text) -> Text
  grants [net]
  within { calls: 10 }
{
  let ticket = classify(message)
  ...
  return reply
}
```

- `grants CAPS` is the authority the flow hands to what it calls. With no `grants`, the flow holds none.
- `within { ... }` is a budget for the whole flow, including sub-flows. Its `calls`, `tokens` and `cost` may
  grow with the flow's list parameters: `within { calls: 1 + 2 * len(tickets) }` (see [Budgets](#budgets)).
- A flow may call agents, tools and other flows, but not itself, directly or indirectly, also through an
  agent's `tools` (E066).
- A text after the return type describes the flow to a model that may call it (see [`tool`](#tool)).

## Statements

| Statement | Meaning |
|---|---|
| `let x = e` / `let mut x = e` | Bind a name. Only `mut` bindings can be reassigned. |
| `let x: T = e` | Bind with a declared type, which `e` must fit (E012). Needed when the value is narrower than what will be assigned later, e.g. `let mut done: [Text] = []`. |
| `x = e` | Reassign a `mut` binding; the new value must fit its type (E012, E015). |
| `thread.NAME = e` | Replace the run's thread's value of a [`state`](#state); it must fit the state's type (E012). |
| `if e { ... } else { ... }` | `e` must be a `Bool` (E069). `else` is optional. To branch on variants, use `match`. |
| `match e { variant => stmt  variant(x) => stmt  _ => stmt }` | Must cover every variant, or have `_` (E013). `variant(x)` binds the payload (E082 if the variant has none), `Record(r)` binds a record member of the union, and `Text(t)` (or `Int(n)`, `Float(x)`, `Bool(b)`) a value of that type. On an optional value, `some(x)` matches everything but `none` and binds it (E017 if the value cannot be `none`). An arm after `_`, or for a variant matched above, never runs (W005). An arm body is one statement, often a block `{ ... }`. |
| `loop max N { ... }` | Runs the body `N` times. `max N` is required (E020). Leave early with `break`, `return` or `fail`. |
| `for x in xs max N { ... }` | Runs the body once per item of the list `xs`, with `x` bound to it. `max N` is required (E020); a list longer than `N` fails the run before the first item. |
| `par { let a = e1  let b = e2 }` | Runs the bindings concurrently. Each binds its own name (E003). |
| `within { budget } { ... } on_exceed { ... }` | A budget for a block, with an optional fallback. |
| `return e` | Ends the flow with a value that must fit its return type (E012). |
| `fail e` | Ends the run as failed, with the `Text` `e` as its message (E012 otherwise): `fail "late"`, or `fail "invoice " + inv.number + " was not paid"`. A `try` around the flow gets it as the error's `message`. |
| `break` | Leaves the innermost `loop` or `for`, also from inside an `if`, `match` or `within` there. Anywhere else it is E077. A loop that may `break` still needs a `return` after it in a flow that returns a value (E068). |
| `{ ... }` | A nested block, with its own scope. |
| `f(...)` | A call for its effect, e.g. `await human.approve(ticket)`. Only a call can stand alone as a statement. |

Bindings are block-scoped: a `let` inside `if`, `loop` or `match` is gone after it. Assignment changes the
binding where it was declared. A `let` may reuse a name, in the same block or an inner one; the new binding
hides the old one from there on (shadowing).

## Expressions

| Expression | Type |
|---|---|
| `"text"` | `Text` |
| `12` | `Int` |
| `1.5`, `2.0` (with a decimal point) | `Float` |
| `true`, `false` | `Bool` |
| `[a, b]`, `[]` | a list of whatever its items are, e.g. `[routine \| urgent]`; `[]` fits any list type |
| `["a": 1, "b": x]`, `[:]` | a map of whatever its values are, e.g. `[Text: Int]`; `[:]` fits any map type. Keys are `Text` (E012), each written once (E075). See [Maps](#maps). |
| `none` | the missing value of an optional type (`T?`) |
| `{ summary: s, urgency: urgent }` | the declared record type with exactly these fields. See [Records and variants](#building-records-and-variants). |
| `{ t with summary: s }` | the type of the record `t`: a copy of it with these fields replaced |
| `rejected("too long")` | a declared variant with its payload, here `rejected` from `approved \| rejected(Text)` |
| `x`, `x.field.field` | the binding's type, then each field's |
| `xs[i]` | the item type of the list `xs`. `i` must be an `Int` (E012); it counts from 0, and an index out of range fails the run. A map is not indexed (E012): use `map.get`. |
| `e.field` | a field of any record-typed expression, e.g. `xs[0].name` or `classify(m).urgency` |
| `urgent` (a bare variant name) | that variant |
| `f(a, b)` | the return type of the tool, agent or flow `f` |
| `await f(...)`, `effect f(...)` | the same as `f(...)` |
| `a == b`, `a != b` | `Bool` |
| `a and b`, `a or b`, `not a` | `Bool`. Each operand must be a `Bool` (E072). `and` and `or` evaluate `b` only when it decides the result, so an agent call there may not run. |
| `a < b`, `a <= b`, `a > b`, `a >= b` | `Bool`. Both sides `Int`, or both `Float` (E073); write `0.8`, not `1`, to compare with a `Float`. |
| `a + b`, `a - b`, `a * b`, `a / b`, `a % b`, `-a` | `Int` for two `Int`s, `Float` for two `Float`s, never mixed (E076). See [Arithmetic](#arithmetic). |
| `a + b` on two `Text`s | `Text`: the two joined. A number must be turned into `Text` first, with `text.of(n)` (E076). |
| `text.of(x)` | `Text`. `x` is an `Int`, `Float`, `Bool` or a variant without a payload (E012). |
| `text.lower(t)`, `list.sort(xs)`, `math.round(x)`, ... | see [Built-in helpers](#built-in-helpers) |
| `( e )` | the type of `e`. For grouping: `(a or b) and c`. |
| `try f(...)` | `ok(T) \| failed(Error)`, where `T` is what `f` returns. See [below](#recoverable-failures-and-reviews). |
| `par for x in xs max N { e }` | a list of the type of `e`: `e` once per item of the list `xs`, in parallel, in the list's order. `max N` is required (E020). See [Run-time behaviour](#run-time-behaviour). |
| `human.review(value)` | `approved \| edited(T) \| rejected(Text)`, where `T` is the type of `value` |
| `human.ask("question")` | the type of where the answer goes: `let n: Int in 1..9 = human.ask("How many?")` |
| `event.wait("name", 48h)`, `event.wait("name", 48h, shown)` | `received(T) \| timed_out`, where `T` is the declared type of event `name` |
| `time.sleep(1h)` | `Unit` |
| `run.id()` | `Text`: the id of this run. See [Waiting](#waiting-for-people-events-and-time). |

**Precedence**, loosest first: `or`, then `and`, then `not`, then the comparisons (`==` `!=` `<`
`<=` `>` `>=`), then `+` `-`, then `*` `/` `%`, then unary `-`, then field access and indexing. Operators
of the same level group left to right. So `not x < 3 and ok` means `(not (x < 3)) and ok`, and
`1 + 2 * n < 10` means `(1 + (2 * n)) < 10`. Use `( )` when in doubt.

- <a id="arithmetic"></a>**Arithmetic.** Both sides must be `Int`, or both `Float`: write `2.0`, not `2`,
  next to a `Float`. `Int / Int` rounds toward zero (`-7 / 2` is `-3`), and `%` is the remainder that goes
  with it, with the sign of the left side (`-7 % 2` is `-1`). An `Int` is a signed 64-bit number. These fail
  the run: dividing by zero (`/` or `%`), an `Int` result outside the 64-bit range (an `Int` literal too),
  and a `Float` result too large to represent. `try` does not catch them, because `try` only takes a call.
- **`text.of(x)`** writes numbers as JSON does (`3`, `1.5`), `Bool`s as `true` or `false`, and a variant as
  its name (`urgent`). `+` never converts: `"n = " + text.of(n)`.

- Calls take exactly the declared number of arguments (E014), each of which must fit its parameter type
  (E012).
- `human.approve(value)` shows `value` to a person and continues if they approve; a rejection fails the run.
  (`human.review` is the same, except that a rejection is a value; see
  [Recoverable failures and reviews](#recoverable-failures-and-reviews).) Without a person available (`gmd serve`, or `gmd run` without a terminal), the run
  **suspends** and is resumed later with the decision.
- **List built-ins** `list.len`, `list.append` and `list.contains`, and the other helpers for text, lists and
  numbers, are listed under [Built-in helpers](#built-in-helpers). An item is `xs[i]` (above).
- <a id="building-records-and-variants"></a>**Records and variants.** A flow can build the values it passes on
  and returns:

  ```
  type Verdict = approved | rejected(Text)
  type Ticket  = { summary: Text, tags: [Text], verdict: Verdict }

  let t = { summary: s, tags: [], verdict: rejected("needs a refund reference") }
  let u = { t with verdict: approved }
  ```

  - A record literal `{ field: value, ... }` gets the one declared record type that has exactly those fields,
    in any order (E074 if none does). Each value must fit its field's type (E012), and a field may be given
    only once (E075). The built-in `Error` is a record too: `{ kind: tool_error, message: m }`.
  - If several record types have exactly those fields, the place the value goes picks one: a declared
    `let x: T`, the variable being assigned, a parameter, a `return`, or an enclosing record's field.
    Otherwise it is E074.
  - `{ r with field: value, ... }` copies the record `r`, which must have one record type (E012), replacing
    the fields given. Each must be a field of that type (E018).
  - `name(value)` builds a declared variant with a payload; the value must fit the payload type (E012), and
    there is exactly one (E014). A bare variant name (`approved`) is written as before. Because the two look
    alike, a variant with a payload cannot share its name with a tool, agent or flow (E003).
  - Values are never changed in place: `with` makes a new record, and the old one keeps its fields.
- `await` and `effect` are optional markers that make a pause or side effect easy to spot. They do not change
  what the call does.
- Comparing values that can never be equal is a warning (W004), e.g. `ticket.urgency == urgnet`.

## Types

ganymede-flow checks types as **sets of possible variants**. A value of type `routine | urgent` is one of those two;
`Text` is the set `{Text}`.

- **Primitives**: `Text`, `Int`, `Float`, `Bool`, `Unit`. `Int` and `Float` are separate: write `2.0` where a
  `Float` is expected.
- **Built-in records**: `Error` (what `try` gives), and `Image` and `Document` (see
  [Images and documents](#images-and-documents)).
- **Fitting**: a value fits a type when every variant it may have is in the type. `routine` fits
  `routine | urgent`; `routine | urgent` does not fit `urgent`. This is the rule behind E012 for arguments,
  assignments and `return`.
- **Lists** (`[T]`) fit by their items: `[routine]` fits `[routine | urgent]`, and the empty list `[]` fits
  every list type. The item type may be a union written in place, `[low | high]`, but its alternatives are
  type or variant names: a variant with a payload must be declared in a `type` first. `[Level]` and
  `[low | high]` are the same type when `Level = low | high`. **Maps** (`[Text: T]`) fit by their values the
  same way, and `[:]` fits every map type.
- **Optional** values: `Text` fits `Text?`, and so does `none`; `Text?` does not fit `Text`. Take the value out
  with `match` (see [Optional values](#optional-values)).
- **Narrowing** is done with `match`: inside `rejected(why) => ...`, `why` has the payload type. To pass on a
  value that may be one of several variants, `match` it first.
- **Aliases and nested unions** are expanded: with `type Verdict = approved | rejected(Text)` and
  `type Outcome = Verdict | timeout`, `Outcome` is `approved | rejected | timeout`.
- **Fields**: `x.f` is allowed when `x` has exactly one record type. An unknown field is E018.
- **Unknown names** in a type are E002, with a "did you mean" hint.
- **At run time**, agent answers and tool results are validated against the declared type, which is also sent
  to the model as a JSON Schema. In JSON, a member of a union is written as:
  - `none`: `null`;
  - a variant without a payload: its name, `"urgent"`;
  - a `Text`, number, `Bool`, list or map: the value itself, so a `Text?` is `"abc"` or `null`, and a
    `Text | Int` is `"abc"` or `3`;
  - a record: the object itself, when no other member is a record or a variant (other than `none`), as in
    `Contact?` or `Contact | Text`; otherwise, like a variant with a payload, `{"variant": "Contact", "value":
    {...}}`;
  - a variant with a payload: `{"variant": "rejected", "value": "..."}`.

  The tagged form `{"variant": ..., "value": ...}` is also accepted for any member. A `Text` beside variants
  without a payload (`Text | pending`) reads `"pending"` as the variant. A record field whose type may be
  `none` may be left out of the JSON, which means `none`; every other field is required.

### Optional values

`T?` is `T | none`: a value that may be missing. A present value is written as itself, and `none` as itself:

```
type Contact = { name: Text, phone: Text? "Leave it out if the customer gave none." }

flow call_back(c: Contact) -> Text? {
  match c.phone {
    none => return none
    some(p) => return "Calling " + p
  }
}
```

- `match` takes the value out: `some(x)` matches any value but `none` and binds it, with the type less `none`
  (`Text` here). An arm may also name the type, `Text(p)`, or for a record `Contact(c)`. `x == none` tests for
  it without taking anything out.
- `Text?` does not fit where a `Text` goes (E012): there is no way to use the value without saying what happens
  when it is missing.
- A record literal in a flow gives every field, an optional one too (`{ name: n, phone: none }`), so a field
  cannot be forgotten. JSON is looser: an agent's answer, a tool result, a flow input or an edit may leave out
  an optional field, or give `null`; both are `none`. The model is told which fields it may leave out.

### Maps

`[Text: T]` maps `Text` keys to values of type `T`. Keys are unique and keep the order they were first added
in; JSON writes a map as an object (`{"a": 1, "b": 2}`).

```
flow tally(words: [Text]) -> [Text: Int] {
  let mut counts: [Text: Int] = [:]
  for w in words max 1000 {
    counts = map.set(counts, w, map.get_or(counts, w, 0) + 1)
  }
  return counts
}
```

- A literal is `["key": value, ...]`; each key is a `Text` expression (E012), and a key written twice as the
  same text literal is E075. `[:]` is the empty map. The values' types together are the map's:
  `["a": 1, "b": none]` is `[Text: Int | none]`.
- A map is a value like a list: `map.set` and `map.remove` give a new map. Look a key up with `map.get`, which
  gives `T?` (`none` for a missing key), or `map.get_or` with a fallback; `m[k]` is E012. The `map.`
  helpers are under [Built-in helpers](#built-in-helpers). Loop over `map.keys(m)` or `map.values(m)`.
- `==` compares two maps by their keys and values; order does not matter.

### Images and documents

`Image` and `Document` are built-in record types an agent can look at:

```
type Image    = { path: Text?, url: Text?, data: Text?, media_type: Text? }     // built in
type Document = { path: Text?, url: Text?, data: Text?, media_type: Text? }     // built in

agent describe(photo: Image, notes: [Document]) -> Text uses [fs.read("photos/**")] {
  "Describe {photo}, using {notes}."
}
flow caption(p: Text) -> Text grants [fs.read] {
  return describe(image.file(p), [document.url("https://example.com/style.pdf")])
}
```

- A value gives **exactly one** of `path` (a file), `url` (the provider fetches it) or `data` (base64, with
  `media_type`). Build one with the [helpers](#built-in-helpers) `image.file`, `image.url`, `image.data` and
  the same for `document.`, or pass the JSON object as input (`{"path": "photos/cat.png"}`). A value with none
  or several, `data` without `media_type`, or a media type the type cannot have is refused where it enters the
  type, like any invalid value.
- An image is PNG, JPEG, GIF or WebP; a document is PDF or plain text. Without `media_type`, a `path`'s
  extension says which (`.png .jpg .jpeg .gif .webp .pdf .txt .md .csv`). A file or `data` may be at most
  32 MB.
- **What the model is sent**: a parameter of type `Image` or `Document`, optional (`Image?`) or a list of them
  (`[Image]`, `[Image | Document]`) is not written into the prompt. `{photo}` in the prompt becomes
  "(image `photo`, attached)", and the content goes before the prompt's text as an image or document block,
  labelled with the parameter's name. A `none` or an empty list sends nothing.
- **Reading files needs `fs.read`**: a `path` is read when the agent is called, relative to the run's working
  folder, and the agent's own `uses` must hold `fs.read` covering it (a scope is matched as for a tool's
  `path`, after following symbolic links). Otherwise the call fails the run. A `url` or `data` needs nothing.
- The run's journal keeps the values as given (a path, not the file), and the conversation an interrupted agent
  continues from, which does hold the content sent.
- For budgets, an image counts as 1,600 input tokens before the call, a document by its size (10,000 for a
  URL); the provider then reports what it really used. `memory` keeps only the prompt's text.
- OpenAI-compatible providers get images and PDFs as content parts; they cannot fetch a document by URL.

### Limits and descriptions

A type can also say **which values** it takes, and describe itself to the model:

```
type Tag    = Text max 20
type Ticket = {
  summary:  Text max 280             "One sentence, no customer names.",
  priority: Int in 1..5              "1 is the most urgent.",
  score:    Float in 0.0..1.0,
  ref:      Text matching "^[A-Z]{3}-[0-9]+$",
  tags:     [Tag] max 5
} "A customer support ticket"
```

| Limit | On | Means | JSON Schema |
|---|---|---|---|
| `max N` | `Text` | at most `N` characters | `maxLength` |
| `min N` | `Text` | at least `N` characters; `Text min 1` is never empty | `minLength` |
| `max N` | a list | at most `N` items | `maxItems` |
| `min N` | a list | at least `N` items | `minItems` |
| `in A..B` | `Int`, `Float` | between `A` and `B`, both included. An `Int` range has whole-number ends, a `Float` range ends with decimal points (`0.0..1.0`). | `minimum`, `maximum` |
| `matching "re"` | `Text` | contains a match of the regex; use `^` and `$` to match the whole text | `pattern` |

- A limit goes right after a type name, anywhere a type is written: a field, a parameter, a return type, a
  `let x: T`, a `type` alias. Several limits can be combined (`Text min 1 max 12 matching "^[A-Z]"`), each
  at most once. A limit that does not fit its type, a `min` above its `max`, or a limit on a variant rather
  than a type, is E078.
- To limit the items of a list or a variant's payload, name the limited type first:
  `type Tag = Text max 20`, then `[Tag]` or `rejected(Tag)`. An alias with a limit of its own keeps both:
  with `type Tiny = Tag max 5`, both limits hold.
- **Regexes** are a subset that JSON Schema and Python read the same way, because the model sees the pattern
  and ganymede-flow checks answers with Python. Not allowed (E079): inline flags like `(?i)`, named groups,
  lookbehind, atomic groups and possessive quantifiers, `{,n}` (write `{0,n}`), `[]`, and escapes only one
  side knows, such as `\A`, `\Z` or `\p{L}`. As in JSON Schema, `\d` and `\w` are ASCII and `$` is the very end
  of the text.
- **Checked before it runs**: a literal outside the limit of the type it goes into is E080 (`let p: Priority =
  9`), and a comparison a range makes impossible is W004 (`ticket.priority > 5`). A value with no limit may go
  into a limited one (`let s: Tag = ticket.summary`): it is checked at run time instead.
- **At run time**, every limit is checked where a value enters its type:
  - An agent answer outside a limit is an invalid answer: it is retried, then fails the call
    (`try` catches it as `invalid_answer`).
  - A tool argument or result outside one is a tool error.
  - A flow input from `gmd run`, Python or HTTP outside one is refused before the run starts.
  - Inside a flow, a sub-flow argument, a `return`, a typed `let`, an assignment, a record field or a payload
    outside one fails the run. `try` does not catch that.
  - Types with no limits are not checked again.
- A description is a text after a type (`type T = ... "text"`) or after a field's type. It is sent as the
  JSON Schema `description`. Single variants cannot have one, because a JSON enum has no per-value
  descriptions.

## Built-in helpers

Helpers that only compute: they call nothing, are not journaled (a resumed run computes them again, with the
same result), cannot be mocked, and never fail for arguments of the right type, so `try` has nothing to catch
in them (E071). The one exception is an `Int` result outside 64 bits, which fails the run as arithmetic does.
Each takes exactly the arguments shown (E014), of the types shown (E012). Lists, maps and texts are values: a
helper returns a new one and never changes its argument. Built-in names cannot be declared again (E003).

**Text**

| Call | Type | Meaning |
|---|---|---|
| `text.of(x)` | `Text` | An `Int`, `Float`, `Bool` or variant without a payload as text (see [Expressions](#expressions)). |
| `text.len(t)` | `Int` | The number of characters (Unicode code points). |
| `text.lower(t)`, `text.upper(t)` | `Text` | In lower or upper case. |
| `text.trim(t)` | `Text` | Without white space at either end. |
| `text.contains(t, part)` | `Bool` | Whether `part` occurs in `t`. Every text contains `""`. |
| `text.starts_with(t, part)`, `text.ends_with(t, part)` | `Bool` | Whether `t` begins or ends with `part`. |
| `text.replace(t, old, new)` | `Text` | Every `old` in `t` replaced by `new`. An empty `old` changes nothing. |
| `text.split(t, sep)` | `[Text]` | The pieces of `t` between each `sep`, empty pieces included (`text.split("a,,b", ",")` is `["a", "", "b"]`). With `sep` `""`, the words of `t`: it splits on runs of white space and gives no empty pieces. |
| `text.join(xs, sep)` | `Text` | The texts of the list `xs` with `sep` between them. `xs` must be a list of `Text`. |
| `text.slice(t, start, end)` | `Text` | The characters from `start` up to, not including, `end`. A negative position counts from the end (`-1` is the last character), and positions past either end are clamped, so it never fails: `text.slice(t, 0, 280)` is at most 280 characters. |
| `text.to_int(t)` | `number(Int) \| not_a_number` | `t` read as a whole number: digits with an optional sign, white space around allowed. Anything else, or a number outside 64 bits, is `not_a_number`. |
| `text.to_float(t)` | `number(Float) \| not_a_number` | `t` read as a decimal number (`1.5`, `-2`, `.5`, `1e3`). |

A `text.to_int` or `text.to_float` result is `match`ed like any union:

```
match text.to_int(answer) {
  number(n) => return n
  not_a_number => fail "not a number: " + answer
}
```

**Lists**

| Call | Type | Meaning |
|---|---|---|
| `list.len(xs)` | `Int` | The number of items. |
| `list.append(xs, x)` | a list of both | `xs` with `x` at the end. |
| `list.contains(xs, x)` | `Bool` | Whether any item equals `x`. |
| `list.concat(xs, ys)` | a list of both | The items of `xs`, then those of `ys`. |
| `list.slice(xs, start, end)` | the type of `xs` | The items from `start` up to, not including, `end`; negative positions and positions past the ends work as for `text.slice`. |
| `list.reverse(xs)` | the type of `xs` | The items in reverse order. |
| `list.unique(xs)` | the type of `xs` | Each item once, where it first appears. |
| `list.sort(xs)` | the type of `xs` | The items from smallest to largest. `xs` must be a list of `Int`s, of `Float`s or of `Text`s (texts sort by code point, so `"B"` comes before `"a"`). |
| `list.sum(xs)` | `Int` or `Float` | The sum of a list of `Int`s, or of `Float`s. `0` (or `0.0`) for an empty list. |
| `list.min(xs, fallback)`, `list.max(xs, fallback)` | the item type | The smallest or largest item of a list of `Int`s, `Float`s or `Text`s, or `fallback` when the list is empty. `fallback` must have the items' type. |

**Numbers**

| Call | Type | Meaning |
|---|---|---|
| `math.min(a, b)`, `math.max(a, b)` | the type of `a` | The smaller or larger of two `Int`s or two `Float`s (never mixed). |
| `math.abs(x)` | the type of `x` | The absolute value of an `Int` or `Float`. |
| `math.round(x)` | `Int` | The nearest whole number, halves away from zero (`2.5` is `3`, `-2.5` is `-3`). An `Int` stays as it is. |
| `math.floor(x)`, `math.ceil(x)` | `Int` | The whole number below or above `x`. |
| `math.to_float(n)` | `Float` | An `Int` as a `Float`, to do arithmetic with one: `math.to_float(list.len(xs))`. |

**Maps** (`m` is a `[Text: T]`, `key` a `Text`)

| Call | Type | Meaning |
|---|---|---|
| `map.get(m, key)` | `T?` | The value for `key`, or `none` if `m` has no such key. |
| `map.get_or(m, key, fallback)` | `T` | The value for `key`, or `fallback` if there is none. `fallback` must have the values' type. |
| `map.has(m, key)` | `Bool` | Whether `m` has the key. |
| `map.set(m, key, value)` | a map of both | `m` with `key` set to `value`: replaced in its place if `m` has it, added at the end if not. |
| `map.remove(m, key)` | the type of `m` | `m` without `key` (the same map if it has none). |
| `map.keys(m)` | `[Text]` | The keys, in the order they were added. |
| `map.values(m)` | `[T]` | The values, in the same order. |
| `map.len(m)` | `Int` | The number of keys. |

**Images and documents** (see [Images and documents](#images-and-documents))

| Call | Type | Meaning |
|---|---|---|
| `image.file(path)`, `document.file(path)` | `Image`, `Document` | A file, read when an agent is given it. |
| `image.url(url)`, `document.url(url)` | `Image`, `Document` | A file the model provider fetches. |
| `image.data(base64, media_type)`, `document.data(base64, media_type)` | `Image`, `Document` | The content itself. Fails the run if it is not base64 or the media type is not one the type can have. |

## Recoverable failures and reviews

By default a setback ends the run: a person's rejection at `human.approve`, an agent answer that is still
invalid after its retries, a tool that fails, a `fail` in a called flow. `human.review` and `try` let a flow
handle these as values instead, and `match` makes sure it handles every case.

### `human.review`

```
match await human.review(draft) {           // approved | edited(Text) | rejected(Text)
  approved       => return draft
  edited(better) => return better            // the person changed it and approved their version
  rejected(note) => feedback = note          // the person's reason, or "" if they gave none
}
```

- Shows `value` to a person, like `human.approve`, and suspends the same way when nobody is at a console.
- A rejection does **not** fail the run: the flow gets `rejected(reason)`. A reason is given with
  `gmd resume RUN --reject "reason"`, `POST /runs/RUN/approve {"approved": false, "reason": "..."}`,
  `Project.resume(run, approve=False, reason="...")`, or typed at the console prompt.
- The person may instead **approve a changed value**: the flow gets `edited(value)`, where `value` has the
  type of the value under review, so a `match` must handle it (E013). An edit is given with
  `gmd resume RUN --edit VALUE` (or `--edit-file FILE`), `POST /runs/RUN/approve {"approved": true, "value": ...}`,
  `Project.resume(run, edit=...)`, or by answering `e` at the console prompt. For a `Text` value the edit is the
  text itself; for anything else it is JSON, as an agent would answer.
- An edit must fit the reviewed value's type, including its limits: the declared type when the value is a
  typed binding or field (`let d: Draft = ...`), else the value's own type. An edit that does not fit is refused
  before the run continues, and the run keeps waiting; the console asks again. Only `human.review` takes an
  edit.
- `human.approve` keeps its meaning: a rejection fails the run (or, inside `try`, is caught as `declined`).

### `try`

```
match try fetch_page(url) {                 // ok(Text) | failed(Error)
  ok(page)    => ...
  failed(err) => { if err.kind == tool_error { ... } else { fail err.message } }
}
```

- `try` goes in front of a call to an agent, tool or flow, or `human.approve` (anything else is E071). Its value
  is `ok(v)` when the call returns `v`, and `failed(e)` when the call fails in one of these ways:

  | `e.kind` | When |
  |---|---|
  | `invalid_answer` | An agent's answer was still invalid after its retries. |
  | `tool_error` | A tool raised, timed out, crashed, or returned a value that does not fit its declared type. |
  | `declined` | A person rejected a `human.approve`. |
  | `flow_failed` | A called flow ran `fail "..."`. |

  This includes failures anywhere inside a called flow, and inside a `par` in it.
- `Error` is a built-in record type: `{ kind: invalid_answer | tool_error | declined | flow_failed, message: Text }`.
  It cannot be declared again (E003).
- **Not caught**, so they always stop the run:
  - a budget breach (that is what `on_exceed` is for; `try` can never be a way around a hard limit),
  - a model provider error (network, authentication) and configuration problems (a missing price, a worker that
    cannot start); the run stays resumable once you fix the cause,
  - a capability violation, and a replay error.
- Match `try`'s value directly or bind it with `let`. Its `ok` and `failed` variants carry their payload type
  with them, so `ok(x)` binds `x` with the call's return type, whatever other `ok` variants your own types
  declare.
- A caught failure is recorded in the journal as the step's outcome, so resuming a run takes the same path even
  if the agent or tool would behave differently now.

## Waiting for people, events and time

A run can stop and wait: for a person's answer, for something to happen outside, or for time to pass. While it
waits it is **suspended** in the journal and holds no process, so a wait can last days. Each wait is a step:
once it is over, a resumed run replays its outcome.

```
type Payment = { amount: Int, ref: Text }
event payment_received: Payment

flow order(item: Text) -> Text {
  let qty: Int in 1..100 = await human.ask("How many?")
  match await event.wait("payment_received", 48h) {
    received(p) => return p.ref + " x" + text.of(qty)
    timed_out   => fail "no payment within two days"
  }
}
```

- **`human.ask(question)`** asks a person and gives their answer. The question is `Text` (E012). The answer's
  type is the type of where it goes: a typed `let`, a variable being assigned, a parameter, or a flow's
  `return`. If nothing says, it is E089. An answer that does not fit, limits included, is refused and the run
  keeps waiting. At a terminal, `gmd run` asks there; otherwise the run suspends, and the answer comes from
  `gmd resume RUN --answer VALUE`, `app.resume(run_id, answer=...)` or `POST /runs/RUN/answer`.
- **`event.wait("name", timeout)`** waits until event `name` is sent to this run, or until `timeout` has passed.
  It gives `received(value)` or `timed_out`, and both must be handled like any variants. The event must be
  declared with [`event`](#event) and named by a text literal (E091). Events are sent with
  `gmd signal RUN name VALUE`, `app.signal(run_id, "name", value)`, `POST /runs/RUN/events/name`, or a webhook
  with `event` (see [the HTTP API](http-api.md#hooks-that-send-an-event)). An event
  sent before the run reaches its wait is kept, and the wait takes it at once. Each wait takes one event: the
  oldest one not taken yet.
- **`event.wait("name", timeout, shown)`** also shows a value while the run waits: a BUY link, a job's page,
  anything whoever started the run must hand on before the event can come. `shown` may be of any type. A
  waiting run gives it as `awaiting.asking.show` (`{"event": "paid", "show": "https://..."}`) in
  `GET /runs/RUN` and `app.get(run_id)`, and `gmd run` prints it. It is worked out once, when
  the run reaches the wait, and again the same way when it resumes.

  ```
  let url = checkout_link(item, run.id())
  match await event.wait("paid", 24h, url) {
    received(p) => return "paid " + text.of(p.amount_total)
    timed_out   => fail "not paid within a day"
  }
  ```
- **`run.id()`** is the id of this run as `Text`, the same in every sub-flow and after every resume. Pass it to
  the tool that starts something outside (a checkout, a job), so the outside system can send it back and an
  event hook can find the run with `run_field`: for a Stripe checkout, as `client_reference_id`. It takes no
  arguments (E014). In a `test` it is `"run_test"`, so `expect` can name it.
- **`time.sleep(duration)`** waits for that long.
- **Durations** are a whole or decimal number with a unit, `s`, `min`, `h` or `d` (`90s`, `1.5h`, `7d`). They
  must be more than zero, and may only be written as the length of a wait (E090). The end of a wait is fixed
  when the run first reaches it, so resuming early does not restart the clock.
- **Waking up.** `gmd serve` resumes a run when its timed wait ends, and as soon as a waited-for event or an
  answer arrives. Without `gmd serve`, `gmd resume RUN` after the time is up continues it; before that, the run
  stays suspended.
- With `--no-journal` the journal lasts only as long as the command, so a run cannot wait: `gmd run` reports a
  run that reaches `event.wait` or `time.sleep` as failed (exit 2), and so too a `human.approve`, `human.review`
  or `human.ask` that nobody answers at the terminal (`--yes` approves). `Project(journal=":memory:")` in
  Python keeps its journal until the project is closed, so its runs can wait and be resumed until then.
- <a id="approving-an-agents-tool-calls"></a>**Approving an agent's tool calls.** A tool marked `approval`
  runs, when an agent's model calls it, only once a person approves that call:

  ```
  tool refund(order: Text, amount: Int) -> Text "Refunds an order."
    needs [net] approval = python "billing:refund"

  agent support(message: Text) -> Text
    tools [lookup_order, refund]
    { "Help the customer: {message}" }
  ```

  The person sees the agent, the tool and the arguments the model chose
  (`{"agent": "support", "tool": "refund", "arguments": {"order": "A-17", "amount": 40}}`) and decides as for
  `human.approve`: at a terminal, or with the run suspended until `gmd resume RUN --approve` / `--reject`,
  `app.resume(run_id, approve=...)` or `POST /runs/RUN/approve`. It is a `human.approve` step under the
  agent's step, so a resumed run replays the decision and the agent's conversation continues from its
  checkpoint; the model is not asked again. An approved call runs as usual. A **rejected call does not run**:
  the model gets an error result saying a person declined it, with the reason if one was given (`--reject "why"`,
  the HTTP API's `reason`, or what was typed at the terminal), and the agent goes on: it may try another way or
  answer without it. The run does not fail. Each call is asked about on its own, including a second call with
  the same arguments. `--yes` approves them all. Without a journal the call is asked at the terminal, and
  with nobody there the run fails. A flow calling the tool directly is not asked: put `human.approve` before
  the call in the flow if it needs one. Tests mock agents whole, so their tool calls are never made.
- **Cancelling.** `gmd cancel RUN`, `app.cancel(run_id)` or `POST /runs/RUN/cancel` ends a run for good,
  whether it is waiting or running. A running run stops at its next step, and the tool workers it runs in the
  same process are stopped at once. A cancelled run cannot be resumed, and `try` cannot catch a cancel.

## Tests

A `test` declaration checks what flows do, with every model, tool, person and event wait answered by the
test itself. `gmd test` runs the tests of every `.gmd` file in the project (or of the files it is given);
`gmd run` and `gmd serve` ignore them. To test flows from Python instead, with mocks written as Python
functions (for pytest), see [`FlowTester`](python-api.md#flowtester).

```
test "urgent tickets wait for approval" {
  mock classify(m) = { category: billing, urgency: urgent, summary: "Charged twice" }
  mock draft_reply(t, m) {
    if t.urgency == urgent { return "Sorry: " + t.summary }
    return "Hi"
  }
  mock human.approve(v) = approved
  expect triage("I was charged twice!") == "Sorry: Charged twice"
  expect calls(human.approve) == 1
}
```

- **A test** has a name (a string), then its `mock` and `real` lines, then statements. Its body runs like a flow
  that returns nothing and may call any flow; the flows it calls run as they would in a run, grants and
  budgets included. Nothing is journaled, and no model or network is used.
- **`mock NAME(params) = value`** or **`mock NAME(params) { statements }`** answers every call of agent or tool
  `NAME` in this test. The parameters get the call's arguments, with the types the declaration gives them; name
  all of them or none (E014). A block must end every path with `return` (E068), unless what it mocks
  returns `Unit`: `mock save(path, text) {}` answers a tool that gives nothing back. The answer must fit the
  declared return type: its shape is checked before the test runs (E012), its limits when it runs. A mock
  only computes: it cannot call an agent, tool, flow or person (E094). One mock answers every call: to vary
  the answer, use `if` or `match` on the arguments, or on `calls(NAME)` to answer by call number. In `NAME`'s
  own mock, `calls(NAME)` counts the call being answered, so it is `1` on the first call, and it counts
  across the whole test.
- **A tool's mock can make the call fail** with `fail tool_error("...")`, as a real tool that raised, crashed
  or timed out would: `try` sees `failed` with kind `tool_error` and that message, and nothing catching it
  fails the test. Use it to test a flow's handling of timeouts, rate limits and errors without a network:

  ```
  test "rate limited, then answers the retry" {
    mock fetch(url) {
      if url == "slow" { fail tool_error("timed out") }
      if calls(fetch) == 1 { fail tool_error("429 rate limited") }
      return "200 OK"
    }
    expect get_with_retry("a") == "200 OK"
    expect calls(fetch) == 2
  }
  ```

  A plain `fail "..."` in a mock is a flow failure (`flow_failed`), as anywhere else. `fail tool_error(...)`
  anywhere but the mock of a tool is E102.
- **People and events are mocked the same way.** `mock human.approve(v)` gives `approved` or
  `rejected("why")` (a rejection fails the run as it would for real, so `try` can catch it).
  `mock human.review(v)` gives `approved`, `edited(value)` or `rejected("why")`. `mock human.ask(q)` gives the
  answer. `mock event.wait(name)` gives `received(value)` or `timed_out`. These answers are checked against
  the call's types when the test runs. `time.sleep` takes no time in a test.
- **`real T1, T2`** runs those tools for real, in the sandbox, with the grants of whatever calls them (a tool
  the test calls itself gets what it `needs`).
- **Everything a test may reach must be mocked** (E093): every agent, tool, `human.*` call and `event.wait`
  that its body or any flow it calls may call, except tools marked `real`. Flows always run.
- **`expect condition`** checks a `Bool` (E095 if it is not, or if it is outside a test). If it is false, the
  test fails there and says what each side of a comparison was.
- **`calls(name)`** is how many times the test has called `name` so far: an agent, tool, flow, `human.approve`,
  `human.review`, `human.ask`, `event.wait` or `time.sleep`. It may be used in a mock too; in `name`'s own
  mock it includes the call being answered. Outside a test it is E095.
- **State** (`state ... per thread`) starts at its default in each test, and what the test writes is kept for
  that test only. `expect thread.NAME == ...` reads it.
- **Budgets apply**: each mocked agent call counts as one call that costs nothing and takes no tokens, so a
  `within { calls: N }` is tested, and `cost` and `tokens` budgets are not.
- **A test fails** when an `expect` is false, when a failure nothing catches ends it (a `fail`, a rejection, a
  budget breach), or when a mock's answer does not fit. Otherwise it passes.
- **Match arm coverage.** After a file's tests, `gmd test` says how many arms of the file's own `match`
  statements the tests ran (`match arms: 3 of 5 reached`) and lists each one none of them reached, by file,
  line and name. A `match` in a test or a mock, or in an imported file, is not counted. It is advice: the exit
  code does not change. `--quiet` shows it only when an arm is missed, and `-k` hides it, since only some tests
  ran.
- A mock or `real` line the test never reaches is W007. A bad target is E092: a flow (flows run), something
  not declared, a built-in like `text.of`, an agent marked `real`, or a name mocked or marked twice.

## Capabilities

A capability is a dotted name with an optional scope: `fs`, `fs.write`, `fs.write("src/**")`, `net`.

- **Names nest by prefix**: `fs` covers `fs.read` and `fs.write`.
- **Scopes** are glob patterns on the tool's `path` argument. An unscoped grant covers any scope. A scoped
  grant covers only scopes that match its pattern, and never an unscoped need.
- **`net` scopes are host patterns**, checked while the tool runs: `net("*.example.com")` reaches those
  names, and an address only when the pattern matches it (`net("10.0.0.*")`) or a lookup of an allowed name
  returned it. A local socket needs unscoped `net`, and so does accepting connections (a server, or a UDP
  socket on a port of its choosing): a scope names hosts to reach, not hosts that may connect in.
- **`shell` scopes are programs**, checked as the tool starts them. `shell("git")` allows `git`, found on PATH,
  but not a copy somewhere else (`./git`). A pattern with a slash is a path in the project
  (`shell("tools/*.sh")`). A command run through a shell (`os.system`, `shell=True`, `exec`) starts the shell,
  so `sh` (or `cmd` on Windows) must be in the scope too, and then any program can run. On Windows, names
  ignore case and `.exe`/`.cmd`/`.bat`/`.com`.
- **Scopes belong on grants, not on tools.** A tool says `needs [fs.write]`; its caller narrows it with
  `uses [fs.write("src/**")]` (E062).
- **A scope needs something to check against.** A scope on `fs` or on a kind you make up is checked against
  the tool's `path` argument, so granting one to a tool with no `path` parameter is an error, since the scope
  could never be enforced (E063). `net` and `shell` scopes need no `path`: the workers check the hosts the
  tool reaches and the programs it starts.

Authority only shrinks as it is handed down. The checker proves, before anything runs, that:

| Rule | Code |
|---|---|
| Every tool an agent lists needs only kinds the agent's `uses` covers; every agent or flow it lists has `uses` or `grants` within it, scopes included. | E031 |
| Every agent a flow calls has `uses` within the flow's `grants`. | E032 |
| Every sub-flow's `grants` are within the calling flow's `grants`. | E033 |
| Every tool a flow calls directly needs only kinds its `grants` cover. | E034 |

An agent that declares a capability none of its tools use gets a least-privilege warning (W001). An agent with
an `Image` or `Document` parameter uses `fs.read` itself, to read the files it is given.

At run time, each tool runs in a separate worker process with a clean environment, limited to the
capabilities its caller holds, with scopes checked against the actual `path` argument.

The workers police files (`fs.read`, `fs.write`, `fs.delete`), the network (`net`) and processes
(`shell`). Any other name, like `db.write` or `email.send`, is yours to make up. Say in `ganymede.toml`
what it may touch, as grants of those three kinds:

```toml
[capabilities]
"db.write" = ['net("db.internal")']    # a tool needing db.write may reach db.internal, nothing else
"pricing.override" = []                # needs no file, network or process access
```

When a tool declares such a kind and its caller holds it, the call gets exactly the mapped grants. They are
not widened by anything else the caller holds, and an entry covers narrower names (`db` covers `db.write`).
A made-up kind with no entry is checked only before the run (W006).

## Budgets

`within { key: value, ... }` may appear on an agent, a flow, or a block.

| Key | Value | Meaning |
|---|---|---|
| `cost` | `$0.50` | US dollars of model usage. Needs `[prices]` for each model in `ganymede.toml` (B002); prices are never guessed. |
| `time` | `500ms`, `30s`, `5min`, `2h` | Active time in model and tool calls. Time spent waiting for a person does not count. |
| `calls` | `20` | Model calls. |
| `tokens` | `60000`, `60k`, `1.5m` | Input plus output tokens. |

- An unknown key is E060; a malformed value is E064.
- **Budgets that grow with the input.** A flow's own `calls`, `tokens` and `cost` may be a formula in the
  lengths of its list parameters, so a batch flow need not be given the budget of its largest batch:

  ```
  flow settle_all(tickets: [Ticket] max 50) -> Report
    within { calls: 1 + 2 * len(tickets), cost: $0.02 + $0.04 * len(tickets) }
  ```

  Each term is a number, `len(PARAM)`, or a number times one or more `len(PARAM)`, joined by `+`
  (`list.len(PARAM)` works too). The number is in the key's unit, and `cost` writes its dollars on every term.
  When the run starts, the lengths of the arguments turn the formula into a number, before any call, and that
  number is enforced like any other limit. A list in a formula must say how long it may be on the parameter
  (`[Ticket] max 50`), and a length never counts more than that, however long the list a caller sends: the
  input cannot raise the budget past what `gmd check` compared. Anything else is E103: `len` of something that
  is not one of the flow's own list parameters (an optional list `[T]?` has no length), a list parameter with no
  `max`, any other function, two numbers multiplied, `time` as a formula, or a formula in an agent's or a
  `within` block's budget. A malformed number
  in a formula is E064. This is an addition to language 1: budgets written as numbers mean what they did.
- **Enforcement**: no model call starts if its worst case (estimated input plus the full output allowance)
  could push an enclosing budget past a limit. Actual usage is recorded after each call.
- **Breaches**: without `on_exceed`, a breach ends the run. A block's `on_exceed` catches a breach of its own
  budget or of any budget opened inside it, never of an enclosing one.
- **Partial results.** When `on_exceed` returns what was done so far, mark it with the built-in variant
  `partial(...)`, so callers cannot take it for a finished result:

  ```
  flow summarize_all(tickets: [Ticket] max 50) -> Report | partial(Report) {
    let mut done: [Summary] = []
    within { cost: $1.00 } {
      for t in tickets max 50 { done = list.append(done, summarize(t)) }
    } on_exceed {
      return partial({ summaries: done })
    }
    return { summaries: done }
  }
  ```

  `partial(T)` needs no `type` declaration, and its payload type is the one written where it is used, as for
  `try`'s `ok(T)`: one flow may return `partial(Report)` and another `partial(Int)`. It can also be part of a
  `type` (`type Weekly = Report | partial(Report)`). A caller must `match` it (`partial(r) => ...`) before it
  can use the result as a `Report`, and may pass it on with `return partial(r)`. In JSON it is written
  `{"variant": "partial", "value": ...}`, like any variant with a payload. A flow that declares `partial` and
  whose `on_exceed` returns a plain result is W009. A program that declares its own `partial` without a payload
  (`type Status = done | partial`) keeps that variant; using it as `partial(T)` too is then E003.
- `gmd check` warns when a flow's worst case can exceed its budget (B001). `gmd estimate` shows the full
  breakdown. For a budget that grows with the input, the worst case's formula (see below) is compared with
  the budget's term by term: when no coefficient of the worst case is larger than the budget's, the flow fits
  for every input. Otherwise B001 names where they cross, for example `calls 1 + 2·len(tickets) > 9 +
  len(tickets) when len(tickets) > 8`. Lengths are tried from 0 up to the `max` of the loop that walks the
  list, since a longer list fails the run before that loop starts: a budget that only falls behind past the
  `max` is no warning. Where the parameter's `max` is below the loop's, the budget stops growing there, and B001
  says so.
- **Growth with input size**: when a flow's `for` or `par for` walks one of its own list parameters (directly,
  or in a flow it passes the list to), `gmd estimate` also shows calls, tokens and cost as a formula in the
  list's length, and the growth: `calls 1 + 4·n + n·m` and `O(n·m)` with `n = len(tickets) ≤ 20, m =
  len(owners) ≤ 5`. The numbers above it are this formula at each loop's `max`, or less where a budget inside
  the flow caps them (`min(n, 10)`). A list the flow builds or gets from a model, or a parameter a `let`
  binds again, keeps its `max`. Time is shown only at the `max`, since parallel items run in rounds.

## Run-time behaviour

- **A flow's result** is the value of the `return` it reaches. Every path through a flow must end in `return`
  or `fail` (E068), unless it returns `Unit`. A path ends when it reaches `return` or `fail`, an `if` whose
  both branches end, a `match` whose every arm ends, or a `within` whose body (and `on_exceed`, if any) ends.
  A `loop` or `for` never counts, since it may run out (or the list may be empty). `fail`, a rejected `human.approve`, an invalid
  agent answer after retries, a tool error or a budget breach fail the run, unless a `try`
  catches it.
- **`loop max N`** runs its body up to `N` times. Falling out of the loop continues with the next statement.
- **`for x in xs max N`** checks the list's length first: more than `N` items fails the run before any item is
  processed. `gmd estimate` and budget checks count `N` iterations, so `max` is what bounds cost.
- **`par`** runs its bindings at the same time, at most `[run] max_parallel` (default 8) at once, starting
  them in order. Once a branch fails, branches not started yet are skipped; the others run until they finish,
  suspend or fail. Then the lowest-numbered branch's error is the one reported: every branch before it has
  run, so the outcome never depends on timing. A branch waiting for a person does not stop the others.
  Branches read the enclosing scope and cannot see each other's results.
- **`par for x in xs max N { e }`** checks the list's length first, like `for`. Then it evaluates `e` once per
  item, as the branches of a `par`, and gives the list of results in the list's order. `e` is one expression;
  for several steps, call a flow. To keep going when an item fails, write `try` in it:
  `par for t in tickets max 20 { try summarize(t) }` gives a list of `ok(Summary) | failed(Error)`. Each item's
  steps are journaled under the `par for`, so a resumed run replays them whatever order they finished in.
  `gmd estimate` counts `N` items, and time in rounds of `max_parallel`.
- **Journaling**: every model call, tool call and human decision is recorded. On resume, recorded steps are
  replayed rather than re-run, so a flow must not depend on anything outside those steps.

## Diagnostic codes

`E` codes are errors (the program will not run), `W` codes are warnings, and `B` codes are budget warnings
from `gmd check`. Codes are stable; see [Versioning](#versioning).

| Code | Meaning |
|---|---|
| E000 | Syntax error. |
| E001 | Unknown name: variable, function, tool or variant. |
| E002 | Unknown type, including a capitalized name in a `type` body that is not a declared type, and a variant with a payload whose name starts with a capital letter. |
| E003 | Duplicate declaration (type, capability set, or tool/agent/flow), a declaration of a built-in name (`human.approve`, `human.review`, `list.len`, `text.of`, `math.round`, …, and the types `Text`, `Int`, `Float`, `Bool`, `Unit` and `Error`), a tool, agent or flow with the same name as a variant that has a payload, a record field or parameter declared twice, a name bound twice in one `par`, or a variant declared with different payloads. |
| E004 | Unknown capability set. |
| E005 | A capability set refers to itself. |
| E012 | Type mismatch in an argument, assignment or `return`. |
| E013 | `match` does not cover every variant, and has no `_` arm. |
| E014 | Wrong number of arguments. |
| E015 | Assignment to a binding not declared `mut`. |
| E017 | A `match` arm names a variant the value can never be. |
| E018 | Unknown record field, in a flow or in a prompt's `{name.field}`. |
| E020 | `loop`, `for` or `par for` without `max N`. |
| E031 | A tool needs a capability its agent's `uses` does not cover, or an agent or flow in an agent's `tools` holds authority its `uses` does not cover. |
| E032 | An agent needs a capability the flow does not grant. |
| E033 | A sub-flow needs a capability the calling flow does not grant. |
| E034 | A tool called from a flow needs a capability the flow does not grant. |
| E050 | A prompt inserts, or a `{for}` or `{if}` uses, a name that is neither a parameter nor a loop variable in scope. |
| E060 | Unknown budget key. |
| E061 | Unknown host language (use `python`, `ts` or `mcp`). |
| E062 | A tool's `needs` carries a scope. |
| E063 | A scoped grant covers a tool with no `path` parameter (not for `net` or `shell`, whose scopes the workers check). |
| E064 | Malformed budget value. |
| E066 | A flow or agent calls itself, directly or through other flows and agents, including through an agent's `tools`. |
| E067 | An agent written in host code (`= python "m:f"`); reserved, not part of language 1. |
| E068 | A flow that returns a value can reach its end without `return` or `fail`. |
| E069 | An `if` condition is not a `Bool`. |
| E070 | An `import` names a file that does not exist, or is not a relative path to a `.gmd` file, or imports `as` a name that has dots, names built-in functions or is used by another import of the same file; or an agent's `file "path"` names a prompt file that does not exist, is not UTF-8, is a `.gmd` file, or is not a relative path. |
| E071 | `try` in front of something it has nothing to catch in, such as `list.len`, `human.review` or building a variant (`rejected("x")`). |
| E072 | An operand of `and`, `or` or `not` is not a `Bool`. |
| E073 | `<`, `<=`, `>` or `>=` on values that are not both `Int` or both `Float`. |
| E074 | A record literal whose fields are not exactly those of any declared record type, or are those of several with nothing to pick one. |
| E075 | A record literal gives the same field twice, or a map literal the same key. |
| E076 | An arithmetic operator on values it does not take: `+ - * / %` and unary `-` need two `Int`s or two `Float`s (one for `-x`), and `+` may also join two `Text`s. |
| E077 | `break` outside a `loop` or `for`. |
| E078 | A limit that does not fit its type: `max` or `min` on something other than a `Text` or a list, a `min` above its `max`, `in` on something other than an `Int` or a `Float` (or with the wrong kind of numbers, or an empty range), `matching` on something other than a `Text`, or any limit on a variant. |
| E079 | A `matching` regex that is not valid, or uses something JSON Schema and Python read differently. |
| E080 | A literal outside the limits of the type it goes into. |
| E081 | A type that contains itself, directly or through other types. |
| E082 | A `match` arm binds a payload (`low(x)`, `_(x)`) that the variant does not have. |
| E083 | A type name that does not start with a capital letter. |
| E084 | An agent with `memory` called inside `par` or `par for`, directly or through a flow or another agent's `tools`. |
| E085 | `memory 0` (or `memory 0 per thread`): an agent must remember at least 1 exchange. |
| E086 | An agent's `with { ... }` has a key that is not a setting, or gives a key twice. |
| E087 | An agent setting with a value of the wrong kind or out of range, or settings that conflict: `thinking` without `max_tokens` above it in the same `with`, or `thinking` with `temperature`. |
| E088 | An agent's `system` text inserts `{name}`; a system prompt is the same on every call. |
| E089 | `human.ask` where nothing says what type the answer is: write `let x: T = human.ask(...)`, assign it to a typed variable, pass it to a parameter or return it from a flow. |
| E090 | A duration (`30s`, `48h`) anywhere but as the length of `time.sleep` or `event.wait`; a wait whose length is not a duration; or a duration that is zero or has an unknown unit. |
| E091 | `event.wait` on an event that is not declared with `event NAME: Type`, or whose name is not a text literal. |
| E092 | A `mock` or `real` line names what it cannot: a flow, something not declared, a built-in such as `text.of`, an agent marked `real`, or a name mocked or marked twice in one test. |
| E093 | A test may call an agent, tool, `human.*` or `event.wait`, directly or through the flows it calls, that it neither mocks nor marks `real`. |
| E094 | A mock calls an agent, tool, flow or person, or uses `thread.NAME`; a mock only computes its answer. |
| E095 | `expect` outside a test, or on something that is not a `Bool`; `calls(name)` outside a test, or on something that is not an agent, tool, flow or mockable built-in. |
| E096 | A prompt's template tags do not pair up: a `{for}` or `{if}` never closed with `{end}`, or an `{end}` or `{else}` with nothing open (or a second `{else}`). |
| E097 | A prompt's `{for}` over something that is not a list, or `{if}` on something that is not a `Bool`. |
| E098 | A prompt's `{if x == v}` or `{if x != v}` where `x` is not a variant value, or its type has no variant `v`. |
| E099 | `thread.NAME` where no `state NAME` is declared; a write to one field of a state (it is written whole); or a state's default that calls something or reads a state. |
| E100 | A union that holds both a map and a record, at any depth: both are JSON objects. |
| E101 | An `= mcp` tool whose target is not `"server:tool"`, or names a server `ganymede.toml` does not declare (`[mcp.NAME]`). |
| E102 | `fail tool_error(...)` outside the mock of a tool (in a flow, a test's body, or the mock of an agent, person or event), or with other than one `Text` message. |
| E103 | A budget written as a formula of the wrong shape: `len` of something other than the flow's own list parameter, of a list parameter with no `max` (`[Ticket] max 50`), a function other than `len`, two numbers multiplied in one term, `time` as a formula, or a formula in an agent's or a `within` block's budget (see [Budgets](#budgets)). |
| W001 | An agent declares a capability none of its tools need. |
| W004 | A comparison that can never be true, because of the types or a declared range (`priority > 5` with `priority: Int in 1..5`). |
| W005 | A `match` arm that never runs: it comes after `_`, or names a variant an earlier arm matches. |
| W006 | A tool needs a capability kind other than `fs`, `net` or `shell` (`db.write`) that `ganymede.toml` `[capabilities]` does not map, so it is checked before the run but not limited while the tool runs. Map it to the grants it needs, or to `[]`. Reported once per kind; not for MCP tools, which get W008. |
| W007 | A test mocks something, or marks a tool `real`, that nothing it runs calls. |
| W008 | A tool runs on an MCP server, which runs outside the sandbox: its `needs` are checked before the run but not enforced while it runs. Reported once per server. |
| W009 | An `on_exceed` returns a plain result from a flow that declares `partial(T)`, so its caller is told the run finished when a budget ran out. Return `partial(...)` instead. |
| B001 | A flow's worst case can exceed its budget. |
| B002 | A `cost` budget is declared but a model has no price. |
