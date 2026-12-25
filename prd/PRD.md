# ganymede-flow — Product Requirements Document

| | |
|---|---|
| **Status** | Living document — source of truth for *what* ganymede-flow is and *why* |
| **Current release** | 1.8.3 (2026-12-22) |
| **Packages** | `ganymede-flow` (engine, library), `ganymede-flow-cli` (`gmd`, HTTP server, language server), VS Code extension |
| **Last updated** | 2026-12-25 |

## How to use this document

This PRD is the single source of truth for ganymede-flow's product scope: the problem, the users, the
requirements, the guarantees and what is deliberately out of scope. Detailed *specifications* live in the
reference docs and are authoritative for their own detail:

| Topic | Authoritative spec |
|---|---|
| Language syntax, types, capabilities, budgets, diagnostic codes | [docs/language.md](../docs/language.md) |
| Run journal format and compatibility | [docs/journal.md](../docs/journal.md) |
| Python API | [docs/python-api.md](../docs/python-api.md) |
| HTTP API (`gmd serve`) | [docs/http-api.md](../docs/http-api.md) |
| Security model and known limits | [docs/security.md](../docs/security.md) |
| Development and release process | [CONTRIBUTING.md](../CONTRIBUTING.md) |
| What shipped when | [CHANGELOG.md](../CHANGELOG.md) |

**Rules for keeping it true**

1. A change that adds, removes or changes a requirement here updates this file in the same pull request.
2. If this PRD and a reference doc disagree about *scope or intent*, this PRD wins; about *detail*, the reference
   doc wins. Either way the disagreement is a bug: fix one of them.
3. Requirement IDs (`R-LANG-3`, …) are stable. Retire an ID by marking it **Removed** with the release; never
   reuse it.
4. Status values: **Shipped** (in a release), **Built** (on `main`, in the next release's `unreleased` CHANGELOG
   section), **Planned** (agreed, not built), **Proposed** (under discussion).

---

## 1. Problem

Teams building LLM-based automations hit the same wall when moving from a prototype to production:

- **Untyped outputs.** Model answers are free text; downstream code breaks on malformed or unexpected answers.
- **Uncontrolled authority.** An agent with tools can do anything its process can do; there is no way to prove,
  before running, what a workflow is allowed to touch.
- **Unbounded cost.** Loops and retries can spend arbitrary money and time, and nobody knows the worst case
  up front.
- **Fragile long-running work.** Workflows that need a person's sign-off may wait hours or days; a crash or
  restart loses progress or repeats side effects.
- **Opaque runs.** It is hard to see afterward what a run did, which model calls it made and why it stopped.

General-purpose code plus an agent framework can solve each of these, but only through discipline that is not
checked by any tool.

## 2. Product vision

**Know what your AI agent can spend and touch before it runs.**

ganymede-flow is a small, purpose-built language (`.gmd`) and runtime in which these properties are *checked by
the tool*, not left to discipline:

- agents have typed signatures and their answers are validated,
- control flow is ordinary, readable code,
- capabilities are declared and proven to only shrink before anything runs,
- budgets are hard limits with a known worst case,
- every run is journaled, so it can pause for a person and resume later — even after a crash — without
  redoing finished work.

## 3. Target users

| Persona | Needs |
|---|---|
| **Workflow author** (developer writing `.gmd` flows) | Fast feedback like a compiler, editor support, local runs without an API key, clear errors with stable codes. |
| **Tool author** (writes Python/TypeScript functions the flows call) | Plain functions, no framework; clear declaration of the authority a tool needs. |
| **Application developer** (embeds flows in a Python app) | A small, stable Python API with the same guarantees as the CLI. |
| **Operator** (runs `gmd serve` for a team or service) | HTTP API, webhooks, schedules, tokens with least privilege, durable journal, safe upgrades. |
| **Approver** (a person signing off on a step) | A way to approve or reject a paused run that grants no other power, to be told when one waits, and a page to do it on. |

## 4. Goals and non-goals

### Goals

- G1. Catch workflow mistakes (names, types, unhandled cases, unbounded loops, capability violations, missing
  returns) **before** a run starts.
- G2. Make the authority of every agent and tool explicit, statically checked, and enforced at run time where the
  platform allows.
- G3. Make cost, time, call and token limits **hard**, with the worst case visible before spending anything.
- G4. Make runs **durable**: suspend for humans, survive crashes, resume by replay.
- G5. Keep stable interfaces stable: language version, journal format, Python API, HTTP API.
- G6. Be easy to adopt: `pip install`, `gmd new`, a mock mode that needs no API key, `gmd doctor`.

### Non-goals

- NG1. A general-purpose programming language. Host logic belongs in tools written in Python or TypeScript.
- NG2. A visual/no-code workflow builder.
- NG3. A hardened sandbox for **malicious** code. The Python sandbox stops honest code from overreaching;
  untrusted code must run in a container or VM (see [security.md](../docs/security.md)).
- NG4. A hosted service, TLS termination, rate limiting or CORS in `gmd serve`; put a reverse proxy in front.
  A commercial hosted service, if one is ever offered, is a separate product: the open packages keep every
  feature they have and never depend on it (see [MONETIZATION.md](MONETIZATION.md)).
- NG5. Agents implemented in host code (`agent … = python "m:f"`) in language 1 (reserved, E067).

## 5. Requirements

### 5.1 Language (`.gmd`) — spec: [language.md](../docs/language.md)

| ID | Requirement | Status |
|---|---|---|
| R-LANG-1 | Declarations: `import`, `type`, `caps`, `tool`, `agent`, `flow`, in any order. | Shipped 0.8.0 |
| R-LANG-2 | Types: `Text`, `Int`, `Float`, `Bool`, `Unit`; unions with optional payloads; records; lists `[T]`; aliases. Types are checked as sets of variants. | Shipped 0.8.0 |
| R-LANG-3 | Statements: `let`/`let mut`/typed `let`, assignment, `if`/`else` (Bool only), exhaustive `match`, `loop max N`, `for x in xs max N`, `par`, `within … on_exceed`, `return`, `fail`, blocks. | Shipped 0.8.0 |
| R-LANG-4 | Every loop must be bounded (`max N` required). | Shipped 0.8.0 |
| R-LANG-5 | Built-ins: `human.approve(value)`; `list.len`, `list.append`, `list.contains`. Built-in names cannot be redeclared. | Shipped 0.8.0 |
| R-LANG-6 | `import "rel/path.gmd"` brings in everything from that file; diamonds and cycles allowed; errors reported against the right file. | Shipped 0.8.0 |
| R-LANG-7 | Agent prompts interpolate only parameters (`{name}`, `{name.field}`). | Shipped 0.8.0 |
| R-LANG-8 | Language versioning: a project declares `language = "1"`; within a version valid programs stay valid and keep their meaning; breaking changes need a new version; the previous version stays supported for ≥1 minor release after a new one ships. | Shipped 0.8.0 |
| R-LANG-9 | Source files are UTF-8; a UTF-8 BOM is accepted. | Shipped 0.8.2 |
| R-LANG-25 | `ganymede.toml` is UTF-8 and may start with a UTF-8 BOM, like source files (R-LANG-9); a manifest that is not UTF-8 is a manifest error, not a crash. | Shipped 0.15.0 |
| R-LANG-26 | Waits: `human.ask(question)` gives a person's answer, of the type where it goes (typed `let`, assigned variable, parameter, `return`), checked like a review edit (R-LANG-24): one that does not fit is refused and the run keeps waiting. `event NAME: Type "doc"?` declares an event; `event.wait("NAME", d)` gives `received(T) \| timed_out`; `time.sleep(d)` waits. A duration `d` is a number with `s`, `min`, `h` or `d`, more than zero, and only the length of a wait. A wait suspends the run in the journal; its end is fixed when first reached. `event` is a keyword. | Shipped 0.15.0 |
| R-LANG-27 | Tests: `test "name" { mock... real... stmt* }` declarations run their body like a flow returning `Unit` that may call any flow, with no model, network or journal. `mock NAME(params) = value` or `{ block }` answers every call of an agent or tool, or of `human.approve`, `human.review`, `human.ask` or `event.wait` (giving the values a person or event would); `real T1, T2` runs tools in the sandbox. `expect cond` fails the test when false, showing both sides of a comparison; `calls(name)` counts calls so far. A mock's answer is checked against the call's type (shape before the run, limits and people's answers when it runs). Budgets apply, each mocked agent call counting as one call with no tokens or cost; `time.sleep` takes no time. `test`, `mock`, `real` and `expect` are keywords. In a tool's mock, `fail tool_error(Text)` makes that call fail as a real tool error would (`try` sees `tool_error`); anywhere else, or without one `Text` message, it is E102. `FlowTester` mocks of a tool do the same by giving or raising the public `ToolFailure`. A mock may use `calls(NAME)` to answer by call number; in `NAME`'s own mock it counts the call being answered (1 for the first), across the whole test. | Shipped 0.15.0; failing tool mocks and `calls` in mocks Shipped 1.6.8 |
| R-LANG-28 | Prompt authoring: `"""..."""` text blocks span lines with no escapes, the line after the opening quotes and the closing quotes' own line dropped and common indentation removed, wherever a string goes. An agent's body may be `{ file "path" }`: a UTF-8 file relative to the declaring `.gmd` file (not a `.gmd`), read and checked like an inline prompt and stored with the run's source, so a resume uses the prompt it started with; `file` is not a keyword. Prompts are templates: `{name.field}` inserts, `{for x in list}...{end}` repeats, `{if flag}` / `{if not flag}` ... `{else}` ... `{end}` include on a `Bool`, `{{` is a literal `{`, and a tag alone on its line takes the line. | Shipped 0.15.0 |
| R-LANG-29 | Prompt templates match variants: `{if path == variant}` and `{if path != variant}` include a section when a value is (or is not) that variant, matched by name, payload or not; `{else if COND}` chains another condition (any `{if}` form) before an optional `{else}`, and one `{end}` closes the chain. | Shipped 0.15.0 |
| R-LANG-30 | `state NAME: T per thread = DEFAULT` declares typed state a thread keeps across runs (`state` is a keyword). `thread.NAME` reads the thread's value when it is read (live), or the default if none was written; `thread.NAME = e` replaces it whole. Reads and writes are journaled steps; only flows use state (agents get it as arguments). `test` declarations start every state at its default and keep writes for that test. | Shipped 0.15.0 |
| R-LANG-31 | Pure built-in helpers, not journaled or mockable, that never fail for well-typed arguments (except an `Int` result outside 64 bits): `text.len/lower/upper/trim/contains/starts_with/ends_with/replace/split/join/slice/to_int/to_float`, `list.concat/slice/reverse/unique/sort/sum/min/max`, `math.min/max/abs/round/floor/ceil/to_float`. `text.to_int`/`to_float` return `number(T) \| not_a_number`; `list.min`/`max` take a fallback for an empty list; slices clamp. | Shipped 0.15.0 |
| R-LANG-32 | `approval` on a tool declaration (`needs [...] approval`, with `idempotent` in either order; `approval` is a keyword) marks a tool whose calls by an agent's model wait for a person's approval. | Shipped 0.15.0 |
| R-LANG-33 | `T?` is an optional type, short for `T \| none`; `none` is a built-in variant (JSON `null`). `?` goes right after a type name (`Text? max 280`, `[Text?]`, `[Text]?`), not on a payload. `match` takes the value out with `some(x)` (every value but `none`, bound with the type less `none`) or with an arm naming the value's type (`Text(t)`, `Contact(c)`). | Shipped 0.15.0 |
| R-LANG-34 | `[Text: T]` is a map from `Text` keys to `T`, in the order keys were first added; literals `["a": 1]` and `[:]`. Helpers `map.get` (gives `T?`), `map.get_or` (with a fallback), `map.has`, `map.set`, `map.remove`, `map.keys`, `map.values` and `map.len` are pure, like R-LANG-31's; maps are values, never changed in place. | Shipped 0.15.0 |
| R-LANG-35 | `import "path.gmd" as NAME` imports a file under a prefix: its types, capability sets, tools, agents and flows, and those of files it imports without `as`, are written `NAME.x` (types `NAME.T`, in `uses`, `tools`, mocks, `gmd run`); inside the file they keep their short names. Variants, events and states keep their names. Prefixes chain (`gh.u.x`); a file imported several ways is one file. A plain import stays flat. `as` is a keyword; an alias that is not one word, is used twice in a file, or names built-in functions is E070. | Shipped 0.15.0 |
| R-LANG-36 | `Image` and `Document` are built-in records `{ path, url, data, media_type }` (all `Text?`), with exactly one of `path`, `url` or `data` (base64 with `media_type`); images are PNG, JPEG, GIF or WebP, documents PDF or plain text, at most 32 MB. Pure helpers `image.file/url/data` and `document.file/url/data` build them. Checked where a value enters the type, like limits. An agent parameter of these types (optional, or in a list) is sent as image or document blocks before the prompt's text, labelled with its name, and shown in the prompt as a placeholder; a `path` is read when the agent is called and needs `fs.read` covering it in the agent's `uses`. The journal keeps values as given. | Shipped 0.15.0 |
| R-LANG-37 | `fail` takes any `Text` expression as its message (`fail "late: " + ref`), not only a text literal; anything else is E012. Its calls count for budgets, estimates and what a test must mock. | Shipped 1.0.0 |
| R-LANG-38 | `run.id()` gives the id of the run as `Text`: the same in every sub-flow and after every resume, so a flow can hand it to a tool that passes it to an outside system (a payment's metadata, a job's labels) and an event hook (R-SRV-13) can send that system's callback to this run. No arguments (E014). In a `test` it is `"run_test"`. Not journaled: it cannot change within a run. | Shipped 1.6.7 |
| R-LANG-39 | `event.wait("name", timeout, shown)` takes an optional third argument of any type, a value the run shows while it waits (a BUY link, a job's page): `awaiting.asking` is `{"event": name, "show": value}` in the HTTP and Python APIs, and `gmd run` prints it. It is part of the wait step's input, and only when given, so waits without it are journaled as before. 4 arguments, or 1, are E014. Additive: HTTP API stays version 1, journal format 5. | Shipped 1.6.7 |
| R-LANG-40 | `partial(T)` is a built-in variant for a result cut short by a budget. A flow declares it in its return type (`-> Report \| partial(Report)`, or in a `type`) with no declaration of its own, and the payload type is the one written where it is used, so flows may differ (`partial(Report)`, `partial(Int)`). Built with `partial(x)`; callers must `match` it before using the result, and may pass it on. Written in JSON as `{"variant": "partial", "value": ...}`. A program that declares its own `partial` without a payload keeps that variant, and using it as `partial(T)` too is E003. An addition within language 1. P-15. | Shipped 1.8.0 |
| R-LANG-10 | `and`, `or`, `not` and `try` are keywords and `Error` is a built-in type, in language version 1 (a deliberate break while there are no users; see §9). | Shipped 0.9.0 |
| R-LANG-11 | `and`, `or`, `not` on `Bool`, with `and`/`or` evaluating their right side only when it decides the result; `<`, `<=`, `>`, `>=` on two `Int`s or two `Float`s; `( )` for grouping. | Shipped 0.9.0 |
| R-LANG-12 | `try` before a call to an agent, tool, flow or `human.approve` gives `ok(T) \| failed(Error)`. It catches invalid answers, tool errors, rejections and `fail` in called flows, and never budget breaches, provider/configuration errors or capability violations. `Error` is a built-in record `{ kind, message }`. | Shipped 0.9.0 |
| R-LANG-13 | `human.review(value)` returns `approved \| rejected(Text)`; a rejection, with the person's reason, is a value rather than a failure. | Shipped 0.9.0 |
| R-LANG-24 | `human.review(value: T)` returns `approved \| edited(T) \| rejected(Text)`: the reviewer may approve a changed value. The edit must fit `T`, limits included (the declared type of a typed binding or field); one that does not is refused before the run continues, which keeps waiting. Edits come from the console (`e`), `gmd resume --edit` / `--edit-file` (plain text for `Text`, JSON otherwise), `POST /runs/{id}/approve {"approved": true, "value": ...}` (400 `invalid_edit`) and `Project.resume(..., edit=...)`. Additive for the HTTP API and the journal format. | Shipped 0.11.0 |
| R-LANG-14 | Record literals `{ field: value, ... }` take the one declared record type with exactly those fields; when several have them, the destination (declared `let`, assigned variable, parameter, `return`, enclosing field) picks. `{ r with field: value }` copies a record with fields replaced. `with` is a keyword. | Shipped 0.10.0 |
| R-LANG-15 | `name(value)` builds a declared variant with a payload. | Shipped 0.10.0 |
| R-LANG-16 | A record going into a union with other members (`Diff \| Abort`) takes the union's tagged form at run time, whether it came from a literal or an agent, so a caller's `match` works on it. | Shipped 0.10.0 |
| R-LANG-17 | `+ - * / %` and unary `-` on two `Int`s or two `Float`s, never mixed. `Int / Int` rounds toward zero and `%` keeps the left side's sign. Dividing by zero, an `Int` outside signed 64 bits and a non-finite `Float` fail the run; `try` does not catch them. | Shipped 0.10.0 |
| R-LANG-18 | `+` joins two `Text`s; `text.of(x)` turns an `Int`, `Float`, `Bool` or variant without a payload into `Text`. No implicit conversion. | Shipped 0.10.0 |
| R-LANG-19 | `break` leaves the innermost `loop` or `for`. `break` is a keyword. | Shipped 0.10.0 |
| R-LANG-20 | Limits on types, anywhere a type is written: `Text max N`, `[T] max N`, `Text min N`, `[T] min N`, `Int in A..B`, `Float in A..B`, `Text matching "re"`, combinable; an alias's own limits also hold. `matching` and `min` are keywords. Regexes are limited to a subset JSON Schema and Python read the same way. | Shipped 0.10.0 |
| R-LANG-21 | A text after a type or a record field's type describes it; it is sent as the JSON Schema `description`. Not on single variants. | Shipped 0.10.0 |
| R-LANG-22 | Limits are checked at run time wherever a value enters a limited type: agent answers (invalid answer, retried), tool arguments and results (tool error), flow inputs (refused), and inside a flow at sub-flow arguments, `return`, typed `let`, assignment, record fields and payloads (the run fails; `try` does not catch it). Types without limits are not checked again. | Shipped 0.10.0 |
| R-LANG-23 | `par for x in xs max N { e }` evaluates the expression `e` once per item of a list, in parallel, and gives the list of results in the list's order. `max N` is required (E020); a longer list fails the run before any item starts. | Shipped 0.11.0 |
### 5.2 Checker — spec: [language.md § Diagnostic codes](../docs/language.md#diagnostic-codes)

| ID | Requirement | Status |
|---|---|---|
| R-CHK-1 | Report every problem with a **stable** code (E = error, W = warning, B = budget warning). Codes are never reused; message text may change. | Shipped 0.8.0 |
| R-CHK-2 | Detect unknown names/types/fields, type mismatches, wrong arity, non-exhaustive `match`, unbounded loops, self-recursive flows, missing `return`, non-Bool `if`. | Shipped 0.8.0 |
| R-CHK-3 | Prove capability narrowing: tool ⊆ agent `uses` ⊆ flow `grants` ⊆ caller `grants` (E031–E034); scopes only on grants (E062) and only where enforceable (E063). | Shipped 0.8.0 |
| R-CHK-4 | Warn on least-privilege violations (W001) and impossible comparisons (W004). | Shipped 0.8.0 |
| R-CHK-5 | Warn when a flow's worst case can exceed its budget (B001) or a cost budget lacks prices (B002). | Shipped 0.8.0 |
| R-CHK-6 | `match` on a `try` or `human.review` value must cover both outcomes (E013); `try` with nothing to catch is E071; non-Bool operands of `and`/`or`/`not` are E072; mismatched ordering comparisons are E073. | Shipped 0.9.0 |
| R-CHK-7 | A record literal matching no record type, or several with nothing to pick one, is E074; a field given twice is E075; a tool, agent or flow named like a payload variant is E003; `try` on building a variant is E071. | Shipped 0.10.0 |
| R-CHK-8 | Arithmetic on values the operator does not take is E076; `break` outside a loop is E077. | Shipped 0.10.0 |
| R-CHK-9 | A limit that does not fit its type is E078; a regex outside the portable subset is E079; a literal outside a limit is E080; a comparison a declared range makes impossible is W004. | Shipped 0.10.0 |
| R-CHK-10 | Names in `type` bodies are checked like other types: a capitalized name must be a declared or built-in type (E002), and only lowercase names declare variants. | Shipped 0.10.0 |
| R-CHK-11 | Names are declared once where they share a scope: a record field, a parameter, a `par` binding (E003); a variant has one payload type across the program (E003); built-in types cannot be declared again (E003); type names start with a capital letter (E083). `let` may shadow. | Shipped 0.10.0 |
| R-CHK-12 | A type that contains itself, directly or through other types, is E081. | Shipped 0.10.0 |
| R-CHK-13 | A `match` arm that binds a payload its variant lacks is E082; an arm after `_` or for a variant already matched is W005; `Record(r)` binds a record member of a union with its record type. | Shipped 0.10.0 |
| R-CHK-14 | A prompt's `{param.field}` is checked against the parameter's record type (E018). | Shipped 0.10.0 |
| R-CHK-15 | A tool needing a capability kind other than `fs`, `net` or `shell` that `ganymede.toml` `[capabilities]` does not map is W006, once per kind, with the line to add. | Shipped 0.12.0 |
| R-CHK-16 | An agent's `with { ... }`: an unknown or repeated key is E086; a value of the wrong kind, out of range or in conflict is E087; `{name}` in `system` is E088. | Shipped 0.15.0 |
| R-CHK-17 | `human.ask` with nothing saying its answer's type is E089; a duration anywhere but a wait's length, a wait's length that is not a duration, or a zero duration is E090; `event.wait` on an undeclared event, or one not named by a text literal, is E091. | Shipped 0.15.0 |
| R-CHK-18 | Tests: a `mock` or `real` of a flow, an undeclared name, a built-in, an agent marked `real`, or a name given twice is E092; anything a test may reach through the flows it calls that would call a model, tool, person or event, and is neither mocked nor `real`, is E093; a mock that calls anything is E094; `expect` outside a test or on a non-`Bool`, and `calls()` outside a test or on a name it cannot count, are E095; a mock or `real` nothing reaches is W007. A mock names all of the call's parameters or none (E014) and ends every path with `return` (E068). | Shipped 0.15.0 |
| R-CHK-19 | Prompt templates: unpaired `{for}` / `{if}` / `{else}` / `{end}` are E096; `{for}` over a non-list or `{if}` on a non-`Bool` is E097; names not in scope (parameters, loop variables) are E050 and unknown fields E018, positioned inside text blocks and prompt files; a prompt file that is missing, not UTF-8, a `.gmd` file or not a relative path is E070. | Shipped 0.15.0 |
| R-CHK-20 | A prompt's `{if x == v}` / `{if x != v}` where `x`'s type is not wholly variants, or has no variant `v`, is E098 (an error, where a flow's `==` with an impossible variant is only W004: a template has nothing else to go wrong). `{else if}` pairs up under E096 and its condition is checked like `{if}`'s. | Shipped 0.15.0 |
| R-CHK-21 | E099: `thread.NAME` with no `state NAME` declared, a write to one field of a state, or a default that calls something or reads a state. Defaults and writes are type-checked (E012), limits included; mocks cannot use state (E094); states share a namespace of their own (E003 for a duplicate). | Shipped 0.15.0 |
| R-CHK-22 | Helper calls are typed: E014 for the wrong number of arguments, E012 for an argument of the wrong type (with a hint: `text.of`, `math.to_float`, `math.round`); `list.sort`/`min`/`max` take lists of `Int`, `Float` or `Text` only, `list.sum` of `Int` or `Float`, `math.min`/`max` two of the same number type. Helper names are built-in (E003 to declare one; E071 for `try`). | Shipped 0.15.0 |
| R-CHK-23 | `T?` does not fit `T` (E012); `some(x)` on a value that cannot be `none` is E017, and `some` with `none` covers a `match` (E013, W005). A map literal's keys are `Text` (E012), a text key written twice is E075, a map is not indexed (E012), and map helpers are typed as R-CHK-22's are. A union with both a map and a record, at any depth, is E100. A variant called `some`, or `none` with a payload, is E003. | Shipped 0.15.0 |
| R-CHK-24 | E101: an `= mcp` target that is not `server:tool`, or a server `ganymede.toml` does not declare (checked when there is a manifest). W008, once per server: an MCP tool's `needs` are checked before the run but not enforced while it runs. W006 does not apply to MCP tools. | Shipped 0.15.0 |
| R-CHK-25 | `Image` and `Document` cannot be declared (E003); `image.*` and `document.*` helpers take `Text` (E012) and the right number of arguments (E014). A name from a file imported with s is unknown without its prefix, as any undeclared name is. | Shipped 0.15.0 |
| R-CHK-26 | W009: an `on_exceed` returns a plain result from a flow whose return type includes `partial(T)`, so a caller would be told the run finished when a budget ran out. P-15. | Shipped 1.8.0 |

### 5.3 Agents and models

| ID | Requirement | Status |
|---|---|---|
| R-AGT-1 | An agent's return type is sent to the model as JSON Schema; answers are validated and invalid answers retried up to `[run] max_retries`, then the run fails. An answer cut off at `max_tokens` is reported to the model and in the run's error as cut off, with the limit, not as a JSON error. | Shipped 0.8.0; cut-off reporting Shipped 1.6.3 |
| R-AGT-2 | Model selection by alias (`fast`, `large`, `default`, or `[models]` aliases) or by id. | Shipped 0.8.0 |
| R-AGT-3 | Agents may call declared tools (`tools [...]`) within their `uses` authority. | Shipped 0.8.0 |
| R-AGT-4 | Mock mode: replay a recorded model script (`--mock mock.json`) so flows run with no API key. | Shipped 0.8.0 |
| R-AGT-5 | `memory N` on an agent: every call of it in a run continues one conversation that holds its last N questions and final answers. Resume rebuilds it from replayed steps, with no journal format change. `memory` is a keyword; N ≥ 1 (E085); a memory agent cannot be called inside `par` or `par for` (E084). | Shipped 0.11.0 |
| R-AGT-6 | `with { max_tokens, rounds, retries, temperature, thinking, system }` on an agent sets how its model calls are made; a key left out takes the `[run]` value. Budgets' pre-call check and `gmd estimate` use the agent's own `max_tokens`, `rounds` and `retries`. `system` is sent before ganymede-flow's own instructions and cannot interpolate (E088). `thinking` needs `max_tokens` above it in the same `with` and excludes `temperature` (E087). A custom provider is passed `temperature`, `thinking` and `cache` only if its `complete()` accepts them; a setting it cannot take is a provider error. | Shipped 0.15.0 |
| R-AGT-7 | `[providers.NAME]` in `ganymede.toml` (`kind = "anthropic"` or `"openai"` for OpenAI-compatible chat completions, `key_env`, `base_url`) receives models written `NAME:model`; bare ids go to Anthropic. Keys come only from environment variables, read when a provider is first called; a missing one is a provider error, so the run stays resumable. `gmd doctor` reports each provider's key variable. | Shipped 0.15.0 |
| R-AGT-8 | Prompt caching: ganymede-flow asks the provider to cache the tools, system prompt and conversation so far, for models priced with both `cache_read` and `cache_write` in `[prices]` or with no price; a model priced with only `input` and `output` is not cached. Cached input is priced with the cache prices, else as input (never lower). The pre-call budget check and `gmd estimate` price every input token at the dearer of `input` and `cache_write`. | Shipped 0.15.0 |
| R-AGT-9 | An agent's `tools [...]` may list agents and flows. The model sees each as a tool (input: its parameters); arguments are checked against them, limits included (a misfit goes back to the model as `invalid_arguments`); the result goes back as text or JSON. A callee's `uses` / `grants` must be within the agent's `uses`, scopes included (E031); reaching itself through `tools` is E066; a memory agent reachable from `par` this way is E084. What `try` would catch goes back to the model as a tool error; breaches, provider errors and capability violations stop the run. Callee spend counts toward the agent's and enclosing budgets, and `gmd estimate` adds `tools_per_round` calls of the dearest callee per model call. A callee flow may suspend for a person; the agent continues from its checkpoint. Callee steps are journaled under the tool call (`step.sub.n`) and replay by structure; a replayed agent step re-counts its callees' spend. No journal format change. | Shipped 0.15.0 |
| R-AGT-10 | A text after a tool's, agent's or flow's return type, or after a parameter's type, describes it to a model that may call it (the tool's `description`, the parameter's JSON Schema `description`). | Shipped 0.15.0 |
| R-AGT-11 | `memory N per thread` keeps an agent's last N questions and answers across every run started with the same thread id (printable text, 1 to 200 characters). A flow that may call such an agent, through flows and `tools` too, is refused without a thread before a run is created. A run sees the thread as it stood when it started, plus its own calls, so a resume sees the same; runs of one thread may overlap. Memory is per agent name. `per` and `thread` are keywords; E084 and E085 apply. | Shipped 0.15.0 |
| R-AGT-12 | A mock script entry `{"when": {param: value, ...}, "answer": ...}` answers every call of that agent whose arguments match (a record matches on the fields `when` gives), first match first, and is not used up; calls nothing matches take the ordered entries, as before. A `when` answer cannot be tool calls. A resumed run skips only the ordered answers its replayed steps used. A custom provider is passed the agent's arguments (`arguments=`) only if its `complete()` names that parameter. | Shipped 0.15.0 |
| R-AGT-13 | An agent's call of an `approval` tool is a `human.approve` step under the agent's step, showing `{agent, tool, arguments}`: decided at the terminal, by `--yes`, or with the run suspended until `resume --approve/--reject`, `app.resume(approve=)` or `POST /runs/{id}/approve`. Approved, the call runs; rejected, it does not, and the model gets an error result with the reason (asked for at the terminal) and continues; the run does not fail. Resumes replay the decision and continue from the agent's checkpoint; a call approved but interrupted before its result is recorded needs `--rerun` (unless `idempotent`). Flows calling the tool directly are not asked. | Shipped 0.15.0 |
| R-AGT-14 | In the JSON a model sees and gives (and tools, flow inputs and results, edits), a union member is: `null` for `none`; its name for a variant without a payload; the value itself for a `Text`, number, `Bool`, list or map; the object itself for a record when no other member is a record or a variant besides `none`; `{"variant", "value"}` otherwise. The tagged form is accepted for any member. A record field that may be `none` may be left out (it is `none`) and is not `required` in the schema. | Shipped 0.15.0 |
| R-AGT-15 | Images and documents (R-LANG-36) go to Anthropic as image and document blocks (base64, URL or text source) and to OpenAI-compatible providers as content parts (a document by URL is a provider error there). Before a call, budgets count an image as 1,600 input tokens and a document by its size (10,000 by URL). | Shipped 0.15.0 |
| R-AGT-16 | When someone listens to a run's events (R-RUN-17), agents' model calls stream: Anthropic and OpenAI-compatible providers are called with streaming and each piece of text becomes a `text` event as it arrives; the answer is checked as before once complete. Retries happen only before a stream starts. A mock script sends its answers in pieces too. A custom provider is passed `on_text` only if its `complete()` accepts it. | Shipped 0.15.0 |
| R-AGT-17 | Local models work: a `[providers.NAME]` with `kind = "openai"` and a `base_url` may leave `key_env` out (Ollama, vLLM, llama.cpp, LM Studio need no key), and then no `Authorization` header is sent and `gmd doctor` reports "no key needed". Any other provider still needs `key_env`. Documented in language.md with a zero price for `cost` budgets, and shown by `examples/local-models`. | Shipped 1.3.1 |
| R-CLI-14 | `gmd mcp [PATH]` serves a project's flows as tools of an MCP server over stdio ([docs/mcp.md](../docs/mcp.md)): one tool per flow in a file that checks cleanly, its input schema generated from the parameters' types (limits included), and a read-only `ganymede_run_status`. A call runs the flow with the checks, budgets, sandbox and journaling of `gmd run`. A run that waits for a person returns `suspended` with its run id and what it awaits; **the server exposes no tool to approve, reject, answer, signal or cancel**, so an agent cannot approve its own run. Errors in a call are tool errors, not protocol errors. Options: `--mock`, `--thread`, `--journal`. `Project.flow_schemas()` gives the Python API the same view (R-PY-14). | Shipped 1.3.1 |
| R-PY-14 | `Project.flow_schemas()` returns each flow's name, file, description, budget, parameters (with JSON Schemas) and result schema. | Shipped 1.3.1 |

### 5.4 Tools and sandbox — spec: [security.md](../docs/security.md)

| ID | Requirement | Status |
|---|---|---|
| R-TOOL-1 | Tools are ordinary Python (`python "module:function"`) or TypeScript (`ts "file:function"`, Node ≥ 22.6) functions. | Shipped 0.8.0 |
| R-TOOL-2 | Each tool runs in its own worker process with a clean environment; only `[host] env` variables pass through (plus coverage.py's `COVERAGE_PROCESS_*`, set only while the test suite measures coverage). | Shipped 0.8.0 |
| R-TOOL-3 | At run time each call is limited to (declared needs ∩ caller's authority); `fs.*` scopes are checked against the actual `path` argument. Enforced kinds: `fs.*`, `net`, `shell`. | Shipped 0.8.0 |
| R-TOOL-4 | `idempotent` tools may be re-run on resume after an interrupted call; others require explicit `--rerun`. | Shipped 0.8.0 |
| R-TOOL-5 | `ganymede.toml` `[capabilities]` maps a capability kind a project makes up (`db.write`) to `fs`/`net`/`shell` grants, or `[]` for none. When a tool declares the kind and its caller holds it, the call gets exactly those grants, enforced like any other; the caller's other grants never widen them. Bad entries are manifest errors. | Shipped 0.12.0 |
| R-TOOL-6 | A scoped `net` grant holds in both languages: a tool reaches a host by a name the scope matches, and an address only when the scope matches it or a lookup of an allowed name returned it in the same call. A local socket needs unscoped `net`. The Node worker checks every connection (TCP, TLS, HTTP, `fetch`, WebSocket, UDP) and DNS lookup itself, since `--allow-net` is all or nothing and absent on Node 22. | Shipped 0.13.0 |
| R-TOOL-7 | Accepting connections (a server, or a UDP socket on a port of its own choosing) needs unscoped `net`, in both languages. The Python worker also checks `socket.sendmsg`, reverse lookups (`getnameinfo`, `gethostbyaddr`) and `getaddrinfo(None)` (a lookup of `localhost`), and checks a path relative to a directory descriptor (`dir_fd=`) where it lands, refusing it where the system cannot say. Security review of 2026-12-03, findings 10–13 and 15. | Shipped 0.14.0 |
| R-TOOL-8 | A scoped `shell` grant names the programs a tool may start, checked by both workers at every process start: a name (`shell("git")`) allows that program found on PATH, not a copy elsewhere; a pattern with a slash is a path in the project. A command run through a shell needs the shell in the scope. `net` and `shell` scopes need no `path` parameter (E063 and the run-time path check apply to `fs` and made-up kinds only). | Shipped 0.14.0 |
| R-TOOL-9 | `= mcp "server:tool"` declares a tool of an MCP server, typed like any tool. Servers are `[mcp.NAME]` in `ganymede.toml`: `command` (stdio; a clean environment plus the variables in `env`; `cwd`) or `url` (streamable HTTP; `headers` with `${VAR}` from the environment), and `timeout_seconds`. A server starts at a run's first call to it and stops when the run ends or suspends; a crashed one restarts at the next call. Arguments go by parameter name, an optional one that is `none` left out; a result is read as text for `Text`, as `structuredContent` or JSON text otherwise, then validated; `isError` and protocol errors are tool errors. Servers run outside the sandbox. `gmd doctor` compares each declaration with the server's listed tool (existence, parameter names and JSON types). | Shipped 0.15.0 |

### 5.5 Budgets

| ID | Requirement | Status |
|---|---|---|
| R-BUD-1 | `within { cost, time, calls, tokens }` on flows, agents and blocks. | Shipped 0.8.0 |
| R-BUD-2 | No model call starts if its worst case could breach any enclosing budget. Human wait time does not count toward `time`. | Shipped 0.8.0 |
| R-BUD-3 | A breach ends the run unless caught by `on_exceed` of that budget or an outer block that opened it. | Shipped 0.8.0 |
| R-BUD-4 | Costs use only prices configured in `ganymede.toml`; prices are never guessed. | Shipped 0.8.0 |
| R-BUD-5 | `gmd estimate` shows the worst case in calls, tokens, time and cost before running. | Shipped 0.8.0 |
| R-BUD-6 | For a flow whose `for` or `par for` walks one of its own list parameters (also through a flow it passes the list to), `gmd estimate` also shows calls, tokens and cost as polynomials in the lengths of those lists (`n = len(tickets) ≤ 20`), with the highest-order growth (`O(n·m)`). Each is an upper bound: a branch takes the larger coefficient of each term, and a budget inside the flow caps the formula (`min(n, 10)`). A list built in the flow, returned by a model or tool, or bound again by `let` keeps its `max`. Time stays the number at each `max`. A flow that does not grow prints as before; the totals and `Project.estimate()` do not change. Step 1 of P-14. | Shipped 1.6.9 |
| R-BUD-7 | A flow's own `within` may give `calls`, `tokens` and `cost` as a formula in the lengths of its list parameters: terms joined by `+`, each a number in the key's unit, `len(PARAM)` (or `list.len`), or a number times one or more `len(PARAM)` (`calls: 1 + 2 * len(tickets)`, `cost: $0.02 + $0.04 * len(tickets)`). When the flow starts, its arguments' lengths make each formula a number before any call, enforced as R-BUD-2. `gmd check` and `gmd estimate` compare the formula with R-BUD-6's worst case term by term: no larger coefficient means it fits for every input; otherwise lengths from 0 to each loop's `max` are tried and B001 names where the worst case is over (`when len(tickets) > 8`); a crossing only past the `max` is no warning, since a longer list fails the run first. A list in a formula must have a `max` on the parameter (`[Ticket] max 50`), and a length counts at most that at run time, so a caller cannot raise the budget by sending a longer list. `len` of anything but the flow's own (non-optional) list parameter with a `max`, another function, two numbers multiplied, `time` as a formula, or a formula in an agent's or block's budget is E103. An addition within language 1; budgets written as numbers do not change. A sub-flow's formula budget does not cap its caller's estimate. Step 2 of P-14. | Shipped 1.7.1 |

### 5.6 Durable runs and journal — spec: [journal.md](../docs/journal.md)

| ID | Requirement | Status |
|---|---|---|
| R-RUN-1 | Every model call, tool call and human decision is recorded in a journal behind one interface (R-RUN-16): SQLite (`.ganymede/journal.db`) by default, or PostgreSQL, TinyDB or memory. | Shipped 0.8.0 |
| R-RUN-2 | A run can suspend at `human.approve` and be resumed later (CLI, Python or HTTP) with the decision. | Shipped 0.8.0 |
| R-RUN-3 | Resume replays recorded steps instead of re-running them, using the exact source (all imported files) the run started with. | Shipped 0.8.0 |
| R-RUN-4 | Each run records its engine version and language version; resume refuses a language version it cannot run. | Shipped 0.8.0 |
| R-RUN-5 | Journal format is versioned; older formats are backed up and migrated forward atomically; newer formats are refused without modification. | Shipped 0.8.0 |
| R-RUN-6 | `par` is deterministic in outcome: with several failures, the lowest-numbered branch's error is reported. | Shipped 0.8.0 |
| R-RUN-8 | `par` branches and `par for` items run at most `[run] max_parallel` (default 8) at a time, starting in order. Once one fails, those not started are skipped; R-RUN-6 still holds. Each item's steps are journaled under the `par for`, so resume replays them. | Shipped 0.11.0 |
| R-RUN-7 | A failure caught by `try` is journaled as the step's outcome (`caught`) and replayed on resume, so the flow takes the same path. A rejection's reason is journaled with the decision. Neither changes the journal format. | Shipped 0.9.0 |
| R-RUN-9 | With a journal key in the environment (`GANYMEDE_JOURNAL_KEY`, or the variable `[run] journal_key_env` names), every content value the journal writes is encrypted with AES-256-GCM, bound to its run, step and column, and replay hashes are keyed. Run ids, flows, statuses and times stay readable. Runs written before stay readable; `gmd journal encrypt` encrypts them; `gmd journal keygen` makes a key. A missing, short or wrong key, or a missing `cryptography` package (`ganymede-flow[encrypt]`), is a clear error. No journal format change. | Shipped 0.12.0 |
| R-RUN-10 | `gmd journal rekey` re-encrypts a whole journal under the key in `GANYMEDE_JOURNAL_KEY`, opening it with the one in `GANYMEDE_JOURNAL_KEY_OLD` (the configured variable plus `_OLD`), and rebuilds the keyed replay hashes, in one transaction: a value neither key opens changes nothing. Plain runs are encrypted on the way; the same key twice is refused. `encrypt` and `rekey` then `VACUUM` the file so old contents do not stay in its free pages. | Shipped 0.13.0 |
| R-RUN-11 | With a journal key, a run is resumed (or approved) only when every content value in it is sealed and every replay hash keyed, so a value put into the file by someone without the key is never replayed; a run from before the key was set resumes after `gmd journal encrypt`. Security review of 2026-12-03, finding 14. | Shipped 0.14.0 |
| R-RUN-12 | Journal format 2 keeps thread memory (R-AGT-11): each run's `thread` and `thread_upto`, and a `thread_memory` table with one row per finished call of a `per thread` agent, added once per step (replay adds a row only if it is missing). With a key, questions and answers are sealed and bound to their thread, run and step; a plain row is refused rather than given to a model; `encrypt` and `rekey` cover the table. Clearing a thread deletes its rows and `VACUUM`s the file. Format 1 files migrate forward with their runs (tested on a real format 1 file). | Shipped 0.15.0 |
| R-RUN-13 | Journal format 3: an `events` table keeps events sent to a run until an `event.wait` takes them (the oldest not taken; taking is recorded with the step, so replay takes the same one), and each suspended run's `wake_at` (readable without the key) says when its earliest timed wait ends. Event values are sealed like other content. `cancelled` is a final status that nothing running the run can overwrite; a running run stops at its next step, and tool workers it runs in the same process are stopped at once. Format 2 files migrate forward (tested on a real format 2 file). | Shipped 0.15.0 |
| R-RUN-14 | `[run] thread_ttl` (a time in `s`, `min`, `h` or `d`) forgets what a thread remembers once it has been idle that long: no exchange added and no run of it created or changed since, and no run of it running, queued or suspended. Checked for a thread when a run starts in it (so the run starts fresh) and swept every 10 minutes by `gmd serve`; each delete re-checks idleness in the same statement and rebuilds the file (`VACUUM`). Runs stay. | Shipped 0.15.0 |
| R-RUN-15 | Journal format 4 adds `thread_state` (the latest value of each state of each thread, encrypted and bound to thread and name, covered by `encrypt`/`rekey`). A flow that may use state needs a thread (as R-RUN-12). A stored value that no longer fits the reading run's type stops the run as an error naming the state and how to clear it; it resumes once the value is cleared or set. Clearing and `thread_ttl` expiry forget state with memory, and a state write counts as activity. | Shipped 0.15.0 |
| R-RUN-16 | The journal is an interface (`JournalStore`) with four backends that behave the same and are checked by one shared set of tests: SQLite (the default), PostgreSQL 12 or newer (`pip install "ganymede-flow[postgres]"`, psycopg 3: a `postgresql://` URL, same tables created in the connection's schema, format number in `gmd_meta`, one advisory lock per write transaction so many processes can share it, no `VACUUM`, upgrades not copied first, a URL's password never in messages; shipped 0.15.0), TinyDB (`tinydb:FILE` given by `--journal`, `journal=`, the `GANYMEDE_JOURNAL` variable or `[run] journal`, first set wins; `pip install "ganymede-flow[tinydb]"`; plain JSON, one process at a time, written atomically, format number in `_meta`, no older format to upgrade) and an in-memory mock for tests. Same tables and columns, and encryption works the same. Without tinydb, a clear error says what to install. Without psycopg, a clear error says what to install. | Shipped 0.15.0; TinyDB and the interface in 1.1.0 |
| R-RUN-17 | Every run emits events as it goes, to whoever listens: `run`, `flow`, `agent_start`, `text` (the model's words as generated), `tool`, `agent`, `replayed` and `finished` (always last), each a JSON object with `type` and `run_id`. Events are not stored and do not change what a run does; a listener that raises is dropped. | Shipped 0.15.0 |
| R-RUN-18 | OpenTelemetry: with `OTEL_EXPORTER_OTLP_ENDPOINT` or `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT` set (and `OTEL_SDK_DISABLED` not `true`), each execution of a run is sent as one trace over OTLP/HTTP JSON with the standard library: a `run FLOW` or `resume FLOW` root, `agent NAME` spans (model, token counts) and `tool NAME` spans under the agent that called them. The trace id comes from the run id, so a resume continues it. `OTEL_EXPORTER_OTLP_HEADERS` and `OTEL_SERVICE_NAME` apply. Sent in the background when the execution stops; a collector that is down costs a warning once. No prompts, answers or arguments are sent. | Shipped 0.15.0 |
| R-RUN-19 | Journal format 5: a queued or running run has an `owner` (the process working on it) and a `lease_until`, renewed in the background while it works. Resuming claims a run with one compare-and-set, so one process at a time continues it (two approvals on two servers: one wins, the other gets `409 run_busy`). `gmd serve` marks interrupted (and, with `resume_interrupted`, resumes) only runs with no owner or an expired lease, at start and every lease period; shutting down marks only its own. A status update from a process that lost the run changes nothing, and that process stops at its next step. Format 4 files (SQLite, PostgreSQL, TinyDB) migrate forward; their live runs have no owner. | Shipped 1.5.0 |

### 5.7 Command line (`gmd`)

| ID | Requirement | Status |
|---|---|---|
| R-CLI-1 | Commands: `new`, `doctor`, `check`, `estimate`, `run`, `resume`, `runs`, `show`, `serve`, `lsp` (later also `journal`, `threads`, `signal`, `cancel`, `test` and `eval`; see below). | Shipped 0.8.0 |
| R-CLI-2 | `gmd doctor` reports what is set up, what is missing and how to fix it (Python, API key, models, journal, every `.gmd` file and its tools). | Shipped 0.8.0 |
| R-CLI-3 | `python -m ganymede_flow_cli` works as an alternative to `gmd`. | Shipped 0.8.0 |
| R-CLI-4 | `gmd journal keygen` prints a new journal key; `gmd journal encrypt` encrypts the runs a journal still holds in plain text (R-RUN-9). | Shipped 0.12.0 |
| R-CLI-5 | `gmd run --thread ID` starts a run in a thread; `gmd runs --thread ID` lists a thread's runs; `gmd threads` lists threads, `gmd threads show ID` shows what one remembers, `gmd threads clear ID [--agent NAME]` forgets it (R-AGT-11). | Shipped 0.15.0 |
| R-CLI-6 | `gmd resume RUN --answer VALUE` answers a `human.ask` (the text as typed for `Text`, JSON otherwise; refused if it does not fit). `gmd signal RUN NAME [VALUE \| --value-file F]` sends an event and continues the run if it waits for it. `gmd cancel RUN` cancels a run; resuming it exits with code 11. A suspended run's report says what it waits for and how to continue it. | Shipped 0.15.0 |
| R-CLI-7 | `gmd test [FILES] [-k NAME] [--quiet]` runs the `test` declarations of the project's `.gmd` files (or the files given), prints each result and why a failure failed, and exits 1 if a test fails or a file with tests does not check (0 when there are none). `gmd eval FILE FLOW --cases F.jsonl --score FLOW [--budget USD] [--baseline F] [--out F] [--mock F] [--model M]` runs the flow once per case (a JSON object whose keys name its parameters), journaled, scores each result with a flow returning `Float` that gets its parameters by name from the case plus `result`, and reports each case, the mean (a failed case scores 0.0), failures and cost. It refuses to start if the worst case of the flow and scorer times the cases exceeds `--budget`, or cannot be priced when a budget is given; a run that stops to wait is cancelled; `--out` saves the scores and `--baseline` compares per case, exiting 1 if the mean drops. | Shipped 0.15.0 |
| R-CLI-8 | `gmd run`, `resume` and `signal` take `--prompts` to print each agent's prompt as sent; `gmd show RUN --prompts` renders each agent step's prompt from the run's stored source and the step's input. | Shipped 0.15.0 |
| R-CLI-9 | `gmd threads expire [--idle TIME] [--dry-run]` forgets every thread idle longer than `--idle`, else `[run] thread_ttl` (refused with neither), and lists them; `--dry-run` only lists. | Shipped 0.15.0 |
| R-CLI-10 | `gmd eval` takes `--score` more than once, and every run is scored by each scorer (each refused before anything runs if it is not a flow returning `Float`, is given twice, or needs a key a case lacks); a run whose flow or one scorer does not finish scores 0.0 with all of them. `--repeat N` (1 to 100) runs each case N times. It reports per case the mean over runs and scorers, each scorer's mean and, with `--repeat`, the spread (standard deviation over the runs); overall the mean, each scorer's mean and its spread. `--budget` covers the flow and every scorer times cases times runs; `--baseline` also compares each scorer's mean, and still exits 1 only when the overall mean drops. Extends R-CLI-7. | Shipped 0.15.0 |
| R-CLI-11 | `gmd threads` lists each thread's states, `gmd threads show ID` shows their values with the run or source that wrote them, and `gmd threads clear ID` forgets memory and state (`--state NAME` one state, `--agent NAME` one agent's memory). | Shipped 0.15.0 |
| R-CLI-13 | `gmd generate SPEC [PATH]` (**experimental**; outside the stable interfaces of G5) builds a project from a TOML spec ([generate.md](../docs/generate.md)). Tools, the capability set each flow holds, `ganymede.toml` and tool stubs are rendered from the spec; a model, run by a generator project written in `.gmd`, drafts `src/main.gmd` and `mock.json` and cannot declare tools or capabilities. The plan is approved before anything is written (`--yes` skips the question; with no terminal and no `--yes` it stops). A draft is written only when it checks, every flow has the spec's signature and grants and a passing test, `mock.json` scripts exactly its agents, and `gmd estimate` fits the spec's budget; otherwise problems go back to the model at most `--max-attempts` times, then nothing is written. Writes only into an empty or new folder, or, with `--add`, into an existing project: the flows go into files named after the spec's project (`src/NAME.gmd`, `src/NAME_tools.gmd`, `NAME.mock.json`, `generate.NAME.lock.json`, tool stubs in `tools/`), checked beside the project's own `ganymede.toml`, and nothing that exists is changed or overwritten (a clash with an existing file or flow name is refused before any model call; shipped 1.4.0); `--mock` needs no API key.  `--brief` prints what the model is given (the spec as text, the fixed `tools.gmd`, the language guide and the shape of a `--mock` script) after the same pre-model checks, calls no model and writes nothing, so another model or a person can write the answers that `--mock ... --max-attempts 0` then verifies. | Shipped 1.2.0; `--add` Shipped 1.4.0; `--brief` Shipped 1.6.0 |
| R-CLI-16 | `gmd test` reports, after each file's tests, how many of the arms of the file's own `match` statements (in its flows and helpers, not its tests or the files it imports) the tests ran, and lists each arm none reached by file, line and name; with `--quiet` only when one is missed, and not at all with `-k`. The exit code is unchanged: it is advice, not a gate. The first rung of P-13. | Shipped 1.6.5 |
| R-CLI-17 | `gmd run` takes `"@FILE"` for an argument whose type is not `Text`, and reads that argument's JSON from the file (UTF-8, with or without a byte order mark), so a list or record can be passed from any shell, Windows PowerShell 5.1 included. A `Text` argument is taken as typed, `@` included. A file that cannot be read, or JSON that does not fit, is a clean error before the run starts. | Shipped 1.6.9 |
| R-CLI-18 | `gmd eval --baseline` matches cases by their optional `"$id"` (text; one two cases share is refused before anything runs), or else by content, identical ones in order; never by line. The means compared, and so the exit code, cover only the cases and scorers both evals have. Cases and scorers only one has are listed, as are cases changed under the same id. With no case or no scorer in common the eval is refused before anything runs. Baselines saved by earlier releases still load. `EvalResult.comparison` gives the same from Python, and each case has an `id`. Extends R-CLI-7, R-CLI-10, R-PY-8 and R-PY-11. | Built |
| R-CLI-19 | `gmd eval --max-drop X` (0.0 to 1.0; refused without `--baseline`) exits 1 when the overall mean or any scorer's mean drops by more than `X`, and marks each that did; with `--repeat`, each scorer's spread is printed beside its change. Without it, `--baseline` still exits 1 only on a drop of the overall mean. A baseline without scores per scorer is checked on the overall mean only, and the output says so. `EvalResult.regressions(max_drop=0.0)` applies the same rule from Python. Extends R-CLI-10 and R-PY-11. | Built |
| R-CLI-15 | `gmd runs --summary [--since TIME] [--flow NAME] [--thread ID]` prints per flow its runs, how many ended `done` and `failed` (a failed run or one stopped by an error), the share that failed, how many wait, and, averaged over the runs that ended, cost, tokens and time in steps (not waiting). A cost shows only when the journal recorded one (prices are never guessed). Reads only what the journal keeps in the clear, so it works with a journal key. `--since` and `--flow` without `--summary` are refused. | Shipped 1.4.0 |
| R-CLI-12 | `gmd run` and `gmd resume` take `--stream`: every event (R-RUN-17) as a JSON line on stdout, the result being the `finished` event; exit codes are unchanged. `--journal` and `GANYMEDE_JOURNAL` take a `postgresql://` URL or a `tinydb:FILE` location (R-RUN-16), and `gmd doctor` checks either without creating or changing anything (reachable, format, runs). | Shipped 0.15.0; TinyDB in 1.1.0 |

### 5.8 HTTP server (`gmd serve`) — spec: [http-api.md](../docs/http-api.md)

| ID | Requirement | Status |
|---|---|---|
| R-SRV-1 | Endpoints to list flows, start runs, list/show runs, approve and resume. | Shipped 0.8.0 |
| R-SRV-2 | Separate **admin** and **approver** bearer tokens; the approver can only approve/reject and read runs whose id it knows. | Shipped 0.8.0 |
| R-SRV-3 | Signed webhooks: HMAC-SHA256 over timestamp + body by default, 5-minute window, signature as idempotency key; optional GitHub-compatible body-only mode. | Shipped 0.8.0 |
| R-SRV-4 | Schedules that start runs. | Shipped 0.8.0 |
| R-SRV-5 | Loopback by default; `--no-auth` only on loopback, with loopback `Host` and JSON-only POSTs. | Shipped 0.8.0 |
| R-SRV-6 | Socket timeouts, bounded bodies, bounded concurrent runs; no tracebacks in 500s. | Shipped 0.8.0 |
| R-SRV-7 | `POST /runs/{id}/approve` takes an optional `reason`; a suspended run's `awaiting.kind` says `approval` or `review`. Additive: HTTP API stays version 1. `gmd resume RUN --reject "reason"` does the same from the CLI. | Shipped 0.9.0 |
| R-SRV-8 | The approver token sees a run only while it waits for an approval, and then only its id, flow, status, times and `awaiting` (never arguments, result, error, file or steps); to it any other run, in `GET` and `approve` alike, is the same `404 unknown_run` as one that does not exist. Narrows R-SRV-2. HTTP API stays version 1 (no users yet). | Shipped 0.14.0 |
| R-SRV-9 | A `signature = "body"` hook uses its signature as the idempotency key, with no time limit, so a body is run once whatever unsigned delivery id comes with it; senders that mean to send one body twice use `timestamped`. Replaces the delivery-id keys of R-SRV-3's body-only mode. | Shipped 0.14.0 |
| R-SRV-10 | When no admin token is set, `gmd serve` writes the one it generates to `.ganymede/admin-token` (0600 on POSIX), removed on shutdown, and never prints it. | Shipped 0.14.0 |
| R-SRV-11 | `POST /runs` takes an optional `thread` (`400 bad_thread` when it is invalid, or missing for a flow that needs one); run summaries and `GET /runs?thread=` carry it. Admin-only `GET /threads`, `GET /threads/{id}` and `DELETE /threads/{id}` (with `?agent=`) list, show and clear threads. `gmd serve` refuses to start with a hook or schedule on a flow that needs a thread. Additive: HTTP API stays version 1. | Shipped 0.15.0 |
| R-SRV-12 | `POST /runs/{id}/answer` (admin or approver; `400 invalid_answer`, `409 not_awaiting_answer`), `POST /runs/{id}/events/{name}` (admin; `400 bad_event`, `409 run_ended`; `delivered` says whether the run was waiting) and `POST /runs/{id}/cancel` (admin; `409 run_ended`). `awaiting.kind` adds `input` (with the answer's JSON Schema), `event` and `time` (with `until`); status adds `cancelled`. The approver token sees and answers runs waiting at `human.ask`, but not runs waiting for events or time. `gmd serve` wakes runs whose timed wait is over. Additive: HTTP API stays version 1. | Shipped 0.15.0 |
| R-SRV-13 | A `[[serve.hooks]]` entry with `event` and `run_field` (optionally `value_field`, and `flow` to limit it to runs of one flow) sends that event to the run its JSON body names instead of starting one: signed as R-SRV-3 and R-SRV-9, the signature its idempotency key (a resend answers `"duplicate": true` and sends nothing), the answer as `POST /runs/{id}/events/{name}` gives it. `400 bad_body` without a run id or value, `404 unknown_run` for a run that does not exist or is not of `flow`. `gmd serve` refuses to start when the event is not declared where its runs come from. A hook entry with an unknown key is refused. Additive: HTTP API stays version 1. | Shipped 0.15.0 |
| R-SRV-14 | `GET /threads` adds `state` (names) and `GET /threads/{id}` adds `state` (values with `run_id`, `source`, `at`). `PUT /threads/{id}/state/{name}` (admin) sets a value checked against the served files' declaration (`404 unknown_state`, `400 bad_state`); `DELETE /threads/{id}?state=` forgets one state, and without `agent` or `state` forgets memory and state. | Shipped 0.15.0 |
| R-SRV-15 | `GET /runs/{id}/stream` (admin) sends a run's events from then on as server-sent events (`event:` the type, `data:` the JSON), ending with `finished`, at once for a run nobody is working on, with a keep-alive comment every 15 seconds. `POST /runs` with `"stream": true` answers with the new run's events from the first (`400 bad_request` for a non-boolean). Closing the stream does not stop the run. Additive: HTTP API stays version 1. | Shipped 0.15.0 |
| R-SRV-16 | `[[serve.notify]]` (`name`, `url_env`, optional `format` `"json"` or `"slack"`, `on`, `flow`, `secret_env`, `include_value`) and `[serve] public_url` make `gmd serve` post a message when a run suspends: what it waits for (`approval`, `review`, `input`, `event` or `time`; by default only the first three, the waits a person ends), and a link to the approval page for those. The URL comes only from an environment variable. The value awaiting a decision is left out unless `include_value`. A `json` message is signed like a webhook when `secret_env` is set. Sent in the background, tried up to three times on a network error, `5xx` or `429`, and logged without the URL when it fails; a failed message never affects the run. `gmd serve` refuses to start when a URL variable is unset or not `http(s)`, or a `flow` is not served. | Shipped 1.4.0 |
| R-SRV-17 | `GET /approve` and `GET /approve/{run_id}` serve one fixed page that holds no run data and needs no token to load. It asks for the approver or admin token, keeps it only in the tab's `sessionStorage`, and decides or answers a run through `GET /runs/{id}`, `POST /runs/{id}/approve` and `POST /runs/{id}/answer`, so it can do only what the token can (R-SRV-8 holds). Its script and style are allowed by hash in a `Content-Security-Policy` that lets it connect only to its own origin, a run's content is shown as text and never as markup, and it cannot be framed. Additive: HTTP API stays version 1. | Shipped 1.4.0 |
| R-SRV-18 | `gmd serve` stops cleanly on SIGTERM as it does on Ctrl+C (the notifier is drained, the generated admin-token file removed, runs still working stay resumable), so `docker stop` and systemd behave. `deploy/` holds a Dockerfile, a Compose file and a systemd unit, and `docs/deployment.md` explains secrets from the environment, the journal on a volume or in PostgreSQL, TLS in front, and `public_url`. No change to the HTTP API, journal or language. | Shipped 1.4.0 |
| R-SRV-19 | A hook with `signature = "stripe"` checks Stripe's `Stripe-Signature: t=...,v1=...` header (HMAC-SHA256 of `"<t>." + body` with the endpoint's signing secret, any `v1` may match, a 5-minute window as R-SRV-3), so Stripe can call a hook directly. Its idempotency key is the signed body's Stripe event `id` (falling back to the signature), so a retried event, which Stripe signs anew, is sent or run once. The `X-Ganymede-*` headers do not open it. Additive: HTTP API stays version 1. | Shipped 1.6.7 |

### 5.9 Python API — spec: [python-api.md](../docs/python-api.md)

| ID | Requirement | Status |
|---|---|---|
| R-PY-1 | `ganymede_flow.load(path)` → `Project` with `run` / `resume`; `ganymede_flow.run(...)` one-shot. | Shipped 0.8.0 |
| R-PY-2 | Runs from Python use the same checks, budgets, journal and sandbox as `gmd run`. | Shipped 0.8.0 |
| R-PY-3 | The engine package depends only on `lark` and never imports the CLI (enforced by test). | Shipped 0.8.0 |
| R-PY-4 | The public API is exactly `ganymede_flow.__all__`; everything else is internal. | Shipped 0.8.0 |
| R-PY-5 | `Project.resume(..., reason=None)` passes a rejection's reason. | Shipped 0.9.0 |
| R-PY-6 | `Project.run(..., thread=None)` starts a run in a thread (`GanymedeUsageError` when it is invalid or missing but needed); `runs(thread=)`, `threads()`, `thread_memory(thread, agent=None)` and `clear_thread(thread, agent=None)` (R-AGT-11). | Shipped 0.15.0 |
| R-PY-7 | `Project.resume(..., answer=value)` answers a `human.ask` (`GanymedeUsageError` if it does not fit; the run keeps waiting); `signal(run_id, event, value=None)` sends an event and continues the run if it waits for it; `cancel(run_id)` cancels a run. `RunResult.awaiting` carries `kind` and, for timed waits, `until`; `status` may be `cancelled`. | Shipped 0.15.0 |
| R-PY-8 | `Project.test(name=None, *, file=None)` → `list[TestResult]` (`GanymedeCheckError` for a file with tests that does not check); `Project.eval(flow, cases, *, score, file=None, budget=None, baseline=None)` → `EvalResult` (`mean`, `failures`, `cost_usd`, `cases`, `changes()`, `save()`), as `gmd eval`; `GanymedeUsageError` when it cannot start. `TestResult` and `EvalResult` are public. | Shipped 0.15.0 |
| R-PY-9 | `Project.expire_threads(idle=None, *, dry_run=False)` → the thread ids forgotten (or that would be), `idle` a time like `"30d"` or seconds, default `[run] thread_ttl`; `GanymedeUsageError` with neither or a bad value. | Shipped 0.15.0 |
| R-PY-10 | `Project.tester(mocks)` → `FlowTester`: runs flows as a `test` declaration does (no model, person, network or journal; budgets apply; tools only when `real(...)`), with mocks as Python callables of the call's arguments, one answer for every call, or several taken in turn; `run()` returns the result as plain data, `calls(name)` the arguments of each call in the last run. Answers for people and events are `True` / `False`, a variant's name, or `{"variant", "value"}`. Raises `FlowFailed` (`kind`) and `MockError`, both public. A tool's mock may give or raise the public `ToolFailure`, which fails that call as a tool error. | Shipped 0.15.0; `ToolFailure` Shipped 1.6.8 |
| R-PY-11 | `Project.eval(..., score=NAME or [NAMES], repeat=1)`, as R-CLI-10. `EvalResult` has `scorers` (replacing `scorer`), `repeat`, `means`, `spread`, `to_json()`; each case `runs` (each with `status`, `scores`, `score`, `result`, `message`, `run_id`, `cost_usd`), `scores` and `spread`, its other fields taken from its runs; `failures` counts runs. Extends R-PY-8. | Shipped 0.15.0 |
| R-PY-12 | `Project.thread_state(thread) -> dict`, `set_thread_state(thread, name, value)` (checked against the project's declaration; `GanymedeUsageError` otherwise) and `clear_thread(thread, agent=None, *, state=None)` (memory and state; returns exchanges plus values). `threads()` adds `state`. `FlowTester.run(..., state={...})` sets starting values and `FlowTester.state` shows them after the run. | Shipped 0.15.0 |
| R-PY-13 | `Project.stream(flow, *args, **kwargs)` starts a run as `run()` does and yields its events (R-RUN-17) as they happen, ending with `finished`; a problem `run()` raises before the run starts is raised from the first `next()`. `run()` and `resume()` take `on_event=f`, called with each event. `Project(journal=...)` takes a `postgresql://` URL or a `tinydb:FILE` location, and without `journal` `GANYMEDE_JOURNAL` comes before `ganymede.toml`. | Shipped 0.15.0 |

### 5.10 Editor support

| ID | Requirement | Status |
|---|---|---|
| R-ED-1 | Language server (`gmd lsp`): diagnostics, hover, go-to-definition, completion. | Shipped 0.8.0 |
| R-ED-2 | VS Code extension (syntax highlighting + `gmd lsp` client), shipped as `.vsix` on each GitHub release. | Shipped 0.8.0 |

### 5.11 Trying it out

| ID | Requirement | Status |
|---|---|---|
| R-TRY-1 | An example gallery in `examples/*/`: complete projects, each with a README and `test` declarations, covering parallel work, scoped capabilities, approvals, reviews, thread memory and state, documents and event waits, a payment taken through a provider's webhook (`checkout`), a batch settled in parallel whose worst case grows with its input (`refund-batch`), a LangChain Deep Agent that can refund only through a flow served by `gmd mcp` (`deep-agent`; run with Deep Agents and a scripted model, not yet a live one, and the test suite covers its flow and tools but not `agent.py`), which also has that flow as a step of a LangGraph graph with approvals through `interrupt` (`graph.py`, explained in [langgraph.md](../docs/langgraph.md); its test runs where LangGraph is installed), and a proof a model writes under a contract it can only read (`rattle-prover`, a draft: its limits are tested with the real tools, but it has not been run against Rattle). The test suite fails if one does not check with no errors or warnings, or one of its tests fails. | Shipped 1.0.0; `checkout` Shipped 1.6.7; `refund-batch` Shipped 1.6.9; `rattle-prover` (draft) Shipped 1.8.2; `deep-agent` Shipped 1.8.3 |
| R-TRY-2 | A browser playground (`playground/`), published to GitHub Pages from `main`, runs the engine built from the same commit in Pyodide: check with clickable diagnostics, the worst case `gmd estimate` prints (its dollar total first), `test` declarations, and runs with a mock script, where approvals are approved and a run waiting for an answer, an event or time can be continued. Runs of unchanged files share an in-memory journal and one thread. Tools do not run in the browser. A first visit is guided: each example has a one-line description and opens with its actions (run it, where it can run; estimate it; break it, which makes a mistake chosen for the example or else misspells the first agent call in a flow, so the checker reports it; test it) and a reset, each result suggests the next step, and `#slug` in the URL opens an example directly; without one it opens the refund batch. A shared link carries the pitch, a description and a picture. Every example offered can be run (with a `mock.json`) or says why not (a flow that calls a tool itself), and has `test` declarations; runs and `par for` work without threads, as Pyodide has none. | Shipped 1.0.0; guided start and example links Shipped 1.6.2; estimates, the refund batch first and link previews Shipped 1.8.2 |
| R-TRY-3 | The README shows animated recordings of `gmd check`, `estimate`, `test`, `run` and `resume` on the refund-batch example (R-TRY-1), made from real output by `docs/demo/record.py`: one catches two mistakes and proves the worst case before a run, the other waits for a person and resumes without paying twice. The README is short and makes one pitch, what an agent can spend and touch before it runs: the pitch and the playground link, the recording of the checks, the one-minute start (a terminal, then the Claude Code plugin's recording, R-TRY-6), the recording of the approval and resume, what you get, and when to use something else, with a comparison matrix drawn from [comparison.md](../docs/comparison.md) by `docs/comparison/matrix.py` (a test fails if the image is stale or its check date differs from the page's). Reference material lives in `docs/`: every feature in [features.md](../docs/features.md), and commands, tests, evals and editor support in [cli.md](../docs/cli.md). | Shipped 1.0.0; README order Shipped 1.6.2; refund-batch recordings and comparison matrix Shipped 1.6.9; the short README Shipped 1.8.2; the comparison for people whose AI writes the workflow Shipped 1.8.3 |
| R-TRY-4 | [generate.md](../docs/generate.md) shows `gmd generate` (R-CLI-13) in an animated recording, made from real output with scripted model answers by `python docs/demo/record.py generate` from the spec and script in `docs/demo/generate/`: the plan, the written files, then `check`, `test` and `run` on the result. | Shipped 1.2.0; the recording moved to generate.md Shipped 1.8.2 |
| R-TRY-5 | Coding agents can write `.gmd`: an agent guide ([docs/writing-gmd.md](../docs/writing-gmd.md)) with a block to paste into `CLAUDE.md` or `AGENTS.md`, and `llms.txt` and `llms-full.txt` (the guide and the language reference) served with the playground. | Shipped 1.3.1 |
| R-TRY-6 | A Claude Code plugin in this repository (marketplace `.claude-plugin/marketplace.json`, plugin `plugins/ganymede-flow/`) with two skills, for people who do not know the language. `/ganymede-flow:new-project` asks a few plain questions, writes a `gmd generate` spec, shows a plain label for approval (what the workflow can cost, what it can reach, when it asks a person) with the steps, writes the draft itself from `gmd generate --brief`, and has `gmd generate --mock ... --max-attempts 0` verify and write it. It then writes the tools' code, tries the tools that only read on real data, tries one that sends, pays or changes something only after an explicit yes, never asks for a key in the chat, and shows `check`, `test`, a run with scripted answers and the label again, with the cost `gmd estimate` gives and which tools were tried. `/ganymede-flow:change` changes, explains or fixes an existing project: it asks before a change that widens the label, and shows what changed in it. Neither needs an API key for the model. The README shows it in a third animated recording of under a minute (`python docs/demo/record.py plugin`), from install to a run: the conversation is an illustration that follows the skill, its spec, draft and tool code are the files in `docs/demo/plugin/`, and every `gmd` line is real output, with a live read from a public GitHub repository. The test suite checks that the manifests parse, that every `gmd` command and option the skills use exists, and that the recording's spec and script still generate a project. | Shipped 1.6.0; the label, tool code and `change` Shipped 1.8.2 |
| R-TRY-7 | An install can be checked with no model downloaded: `examples/local-models/fake_ollama.py` (standard library only) serves OpenAI's chat completions API on Ollama's port with made-up answers: text for a `Text` agent, the simplest JSON that fits the JSON Schema sent for a typed one, one call of an agent's first tool before it answers, a stream of events when `stream` is asked for, and Ollama's "not found" error for a model it was not told to accept (`--models`). It is tested in the test suite; it says nothing about how good a real model's answers are. | Shipped 1.6.1 |
| R-TRY-8 | The project `gmd new` writes shows the guarantees with no API key: its flow has a `cost` budget its worst case fits, `gmd estimate` shows that worst case in dollars, `gmd test` passes its tests, and its README suggests mistakes that `gmd check` catches. Its manifest (also written by `gmd generate`) holds the provider's list prices for its models with the date they were read; they are configuration the author can change, never updated or looked up by ganymede-flow (R-BUD-4). `demo/` is the same project. | Shipped 1.8.2 |

## 6. Non-functional requirements

| ID | Requirement |
|---|---|
| NFR-1 | **Platforms**: Python 3.12–3.15; Linux, macOS and Windows. Code is path- and shell-portable. |
| NFR-2 | **Dependencies**: the engine depends only on `lark`. Node.js is optional (TypeScript tools only), and so are `cryptography` (journal encryption, the `encrypt` extra) `psycopg` (a PostgreSQL journal, the `postgres` extra) and `tinydb` (a TinyDB journal, the `tinydb` extra; MIT licence, no dependencies of its own). OpenTelemetry needs no package. |
| NFR-3 | **Compatibility**: language, journal, Python API and HTTP API are versioned stable interfaces; breaking changes follow the rules in their specs and are called out in the CHANGELOG. |
| NFR-4 | **Docs ↔ code parity**: tests fail if diagnostic codes, keywords or public API surfaces are missing from the docs. |
| NFR-5 | **Security**: least privilege by default; secrets never in worker environments; known limits documented in [security.md](../docs/security.md) and reviewed. |
| NFR-6 | **Releases**: one shared version for both packages and the extension; tag-driven release via trusted publishing; versions are never replaced on PyPI. |
| NFR-7 | **Licensing**: Apache License 2.0, with a NOTICE file shipped in every package (MIT up to and including 0.13.0). |

## 7. Success metrics

| Metric | Target / signal |
|---|---|
| Time to first run | A new user goes from `pip install` to a successful mock run in under 5 minutes. |
| Pre-run error catch rate | Workflow bugs reported by users are predominantly run-time model/tool issues, not things the checker could have caught. |
| Budget integrity | Zero reports of a run exceeding a declared hard limit. |
| Durability | Zero reports of a finished step being re-executed on resume (except non-idempotent tools explicitly re-run). |
| Compatibility | Zero valid language-1 programs broken by an upgrade; every journal upgrade tested from a real older file. |

## 8. Known limitations (accepted)

Summarised from [security.md § Limits](../docs/security.md#limits-to-know-about); that page is authoritative.

- The Python sandbox is not a boundary against malicious code.
- Network scopes for TypeScript tools are checked by the Node worker itself (as strong as the Python sandbox,
  not more); Node's own `--allow-net` is all or nothing, and absent on Node 22.
- A process a tool starts runs outside the sandbox; a `shell` scope limits which programs, not what they do.
- MCP servers run outside the sandbox: an MCP tool's `needs` are proved against its callers before the run
  (W008), but nothing limits the server while it runs.
- Capability kinds a project makes up are enforced only through what `[capabilities]` maps them to (files,
  hosts, processes); a finer scope like a table name is checked statically only, and an unmapped kind is
  static-only (W006).
- Body-only webhook signatures cover no timestamp, so such hooks run each body once: two identical bodies are
  one run.
- The approver token sees the value it is asked to approve (or the question it is asked to answer), and can
  approve or answer any waiting run whose id it learns.
- The journal is plain text unless a journal key is set; with one, run ids, flows, event and state names, statuses, times,
  step and tool names, file paths, token counts and costs still are. Changing the key (`gmd journal rekey`) needs everything using the journal stopped, and copies made
  before it still open with the old key.
- A notification (R-SRV-16) is best effort: it is retried a few times and then dropped. Its URL is often a secret
  (a chat incoming webhook), kept only in the environment; `include_value` puts what an approver is asked to
  decide into whatever receives the message.
- No TLS, rate limiting or CORS in `gmd serve`.

## 9. Roadmap and open questions

Items here are **Proposed** until agreed; move them into §5 with an ID when they are. Proposals with a
design sketch have a `P-n` ID, which is retired (never reused) when the item moves into §5 or is dropped.

| Item | Status | Notes |
|---|---|---|
| ~~P-1~~ Recoverable outcomes: `human.review` and `try` | Shipped 0.9.0 | Retired; see §5 and the decisions below. |
| ~~P-2~~ Boolean and ordering operators | Shipped 0.9.0 | Retired; see §5 and the decisions below. |
| ~~P-3~~ Record and payload-variant literals | Shipped 0.10.0 | Retired; see §5 (R-LANG-14 to R-LANG-16, R-CHK-7) and the decisions below. |
| ~~P-4~~ Arithmetic, text concatenation and `break` | Shipped 0.10.0 | Retired; see §5 (R-LANG-17 to R-LANG-19, R-CHK-8) and the decisions below. |
| ~~P-5~~ Limits and descriptions on types | Shipped 0.10.0 | Retired; see §5 (R-LANG-20 to R-LANG-22, R-CHK-9) and the decisions below. |
| ~~`par for` fan-out over a list~~ | Shipped 0.11.0 | Moved to §5 (R-LANG-23, R-RUN-8); see the decisions below. |
| ~~Multi-turn agent memory~~ | Shipped 0.11.0 | Moved to §5 (R-AGT-5); see the decisions below. |
| ~~Run-time enforcement for capability kinds beyond `fs`, `net`, `shell`~~ | Shipped 0.12.0 | Moved to §5 (R-TOOL-5, R-CHK-15); see the decisions below. Security review finding 8. |
| ~~Network scoping for TypeScript tools~~ | Shipped 0.13.0 | Moved to §5 (R-TOOL-6); see the decisions below. Security review finding 9. |
| ~~MCP tools~~ | Shipped 0.15.0 | Moved to §5 (R-TOOL-9, R-CHK-24); see the decisions below. |
| Publish the VS Code extension to the Marketplace | Proposed | Currently only attached to GitHub releases. |
| ~~`Option` and `Map` types~~ | Shipped 0.15.0 | Moved to §5 (R-LANG-33, R-LANG-34, R-CHK-23, R-AGT-14); see the decisions below. |
| ~~Approval of single tool calls inside an agent~~ | Shipped 0.15.0 | Moved to §5 (R-LANG-32, R-AGT-13); see the decisions below. |
| ~~A standard library of pure helpers~~ | Shipped 0.15.0 | Moved to §5 (R-LANG-31, R-CHK-22); see the decisions below. |
| Host-code agents (E067) | Proposed | Reserved in language 1; would need a design and likely a new language version. |
| ~~Journal encryption at rest~~ | Shipped 0.12.0 | Moved to §5 (R-RUN-9); see the decisions below. |
| ~~Journal key rotation~~ | Shipped 0.13.0 | Moved to §5 (R-RUN-10); see the decisions below. |
| ~~Fixes for the 2026-12-03 security review~~ | Shipped 0.14.0 | Moved to §5 (R-TOOL-7, R-RUN-11); finding 16 was a documentation fix. |
| ~~P-6~~ Per-agent model settings, providers and prompt caching | Shipped 0.15.0 | Retired; moved to §5 (R-AGT-6 to R-AGT-8, R-CHK-16); see the decisions below. |
| ~~P-7~~ Agents and flows as tools, and tool descriptions | Shipped 0.15.0 | Retired; moved to §5 (R-AGT-9, R-AGT-10); see the decisions below. |
| ~~P-8~~ Memory that lasts across runs (threads) | Shipped 0.15.0 | Retired; moved to §5 (R-AGT-11, R-RUN-12, R-CLI-5, R-SRV-11, R-PY-6); see the decisions below. Journal format 2. |
| ~~Forget idle threads after a time (`[run] thread_ttl`)~~ | Shipped 0.15.0 | Moved to §5 (R-RUN-14, R-CLI-9, R-PY-9); see the decisions below. |
| ~~P-12~~ Typed state per thread | Shipped 0.15.0 | Retired; moved to §5 (R-LANG-30, R-CHK-21, R-RUN-15, R-CLI-11, R-SRV-14, R-PY-12); see the decisions below. Journal format 4. |
| ~~P-9~~ Waiting for input, events and time; cancelling runs | Shipped 0.15.0 | Retired; moved to §5 (R-LANG-26, R-CHK-17, R-RUN-13, R-CLI-6, R-SRV-12, R-PY-7); see the decisions below. Journal format 3. |
| ~~Webhooks that send events to runs~~ | Shipped 0.15.0 | Moved to §5 (R-SRV-13); see the decisions below. |
| ~~P-10~~ Tests, input-matched mocks and evals | Shipped 0.15.0 | Retired; moved to §5 (R-LANG-27, R-CHK-18, R-AGT-12, R-CLI-7, R-PY-8); see the decisions below. |
| ~~A Python testing helper for pytest~~ | Shipped 0.15.0 | Moved to §5 (R-PY-10); see the decisions below. |
| ~~Scorers and judges beyond one flow~~ | Shipped 0.15.0 | Moved to §5 (R-CLI-10, R-PY-11); see the decisions below. |
| ~~P-11~~ Prompt authoring: multiline text, prompt files and templates | Shipped 0.15.0 | Retired; moved to §5 (R-LANG-28, R-CHK-19, R-CLI-8); see the decisions below. |
| ~~Matching on variants in prompt templates~~ | Shipped 0.15.0 | Moved to §5 (R-LANG-29, R-CHK-20); see the decisions below. |
| ~~Namespaced imports~~ | Shipped 0.15.0 | Moved to §5 (R-LANG-35, R-CHK-25); see the decisions below. |
| ~~Image and document inputs~~ | Shipped 0.15.0 | Moved to §5 (R-LANG-36, R-CHK-25, R-AGT-15); see the decisions below. |
| ~~Streaming a run's events and the model's text~~ | Shipped 0.15.0 | Moved to §5 (R-AGT-16, R-RUN-17, R-CLI-12, R-SRV-15, R-PY-13); see the decisions below. |
| ~~OpenTelemetry traces~~ | Shipped 0.15.0 | Moved to §5 (R-RUN-18); see the decisions below. |
| ~~A journal in PostgreSQL~~ | Shipped 0.15.0 | Moved to §5 (R-RUN-16, R-CLI-12, R-PY-13); see the decisions below. No journal format change. |
| P-13 Earning guarantees: a flow maturity score, quests and challenges | Proposed | See the sketch below. No language or journal change. |
| P-14 Worst case as a function of input size | Step 1 Shipped 1.6.9; step 2 Shipped 1.7.1 | Step 1 (the symbolic estimate) is R-BUD-6. Step 2 (budgets that scale with the input) is R-BUD-7. See the sketch below. No journal change. |
| ~~P-15~~ Partial results from `on_exceed` | Shipped 1.8.0 | Retired; moved to §5 (R-LANG-40, R-CHK-26); see the decisions below. No journal change. |
| P-16 Evals you can gate on: cases matched by identity, a gate per scorer, scripted answers | Steps 1 and 2 Built; step 3 Proposed | Step 1 (cases matched by identity) is R-CLI-18. Step 2 (a gate per scorer) is R-CLI-19. See the sketch below. No language or journal format change. |

### Proposal sketches

P-6 to P-11 came from asking what ganymede-flow lacks for an expert to write agentic flows in it rather than in
Python or LangGraph, and covered the patterns that could not be written. All six are built: see their decisions
below. P-12 followed P-8 and is built too, and so are the smaller gaps listed after them (namespaced imports,
image and document inputs, streaming, OpenTelemetry, a PostgreSQL journal). A new sketch keeps the existing guarantees: the checker still
proves capabilities only shrink, `gmd estimate` still shows a worst case, and a resumed run still replays rather
than re-runs. Diagnostic codes in a sketch are placeholders until it is built.

### P-13: Earning guarantees (sketch)

**Problem.** A new author gets a flow that checks and runs in minutes (R-TRY-2, R-TRY-6), but nothing shows them
how far it is from one they can put into production, or what to add next. The guarantees that set ganymede-flow
apart (typed answers, least authority, a proven budget, a person's sign-off, tests and evals) are each documented,
but an author only finds them by reading. The examples, like `examples/pr-review`, use most of them; a first
project usually uses few.

**Idea.** Make the guarantees the game. A flow "levels up" by becoming more provable, never by being run more.
Gamification that works for developers looks like a Lighthouse score or test coverage: the number measures
something real, and raising it makes the code better. Points, streaks and per-user levels do not, and are out.

**1. A maturity ladder for each flow.** A report (placeholder: `gmd score [FILES]`, also shown by the playground
and at the end of `/ganymede-flow:new-project`) lists each flow's rungs, computed only from what the checker,
`gmd estimate`, `gmd test`, `gmd eval` and the journal already know:

| Rung | Earned when | `examples/pr-review` today |
|---|---|---|
| Typed | every agent the flow reaches returns a type other than `Text`, or a `Text` with `max` | earned |
| Bounded | the types its agents return carry limits (`max`, `min`, `in a..b`) | earned |
| Least authority | every capability in `grants` is scoped (`shell("git")`, not `shell`) | earned |
| Budgeted | the flow has `within { }` and `gmd estimate` proves the worst case fits | earned |
| Signed off | every side-effecting tool and every returned verdict passes a `human.*` step or a tool `approval` | earned |
| Tested | `test` declarations reach every arm of every `match` on a `human.*` outcome or `try` | earned: its two tests reach `approved`, `edited` and `rejected` |
| Evaluated | a `gmd eval` case file and at least one scorer exist for the flow, with a saved baseline | not yet |
| Proven in use | the journal holds at least N finished runs of the flow, with a failure share under X (`gmd runs --summary`) | not yet |

A rung not earned names the one next step and a minimal example of it ("add a scorer: …"), in the same voice as
the playground's next-step hints (R-TRY-2). A partly earned rung shows its fraction. The report exits 0 whatever
the score: it is advice, never a gate (a team that wants a gate can script one). A badge for a README
(`ganymede-flow: 6/8`) is printed on request.

**2. Quests in the playground.** Each example gets a short series of quests with a win the checker decides, so
no grader or judge model is needed, and it all runs in Pyodide with no server. For pr-review: narrow `shell` to
`shell("git")`; make `gmd estimate` prove the run under 50 calls; reject a finding on line 0 by its type; write the
missing test for a `match` arm; and a last one, a flow that cannot post a comment without a person approving it.
Progress lives in the page's local storage and a quest has a link (`#quest/pr-review-3`).

**3. Challenges (outside the packages).** A recurring public challenge: a fixed spec and a hidden eval set,
ranked by eval score, then by worst-case cost from `gmd estimate`, then by the smallest authority granted. It
teaches the product's values (correct, cheap, least privilege) and gives promotion one use case at a time
([MONETIZATION.md](MONETIZATION.md)). It lives on the site or in GitHub Discussions, not in `gmd`.

**Guarantees kept.** Nothing here changes the language, the checker's diagnostics, budgets or the journal. The
score is computed locally from the project's files and journal; nothing is sent anywhere, and there is no
telemetry. Nothing rewards spending: a rung never asks for more runs, calls or models than its check needs.
Out of scope: a visual builder (NG2), accounts, and points or levels per user.

**Success signals** (to add to §7 when agreed): the share of new projects that earn Tested within a week of
`gmd new`; the median number of rungs a project has a week after `gmd new`; quests finished per playground visit.

**Open questions.**

1. A new command (`gmd score`) or a section of an existing one (`gmd check --report`)? A new command is easier
   to find, but adds to R-CLI-1.
2. Are rungs stable names covered by G5 (so a badge or a script can rely on them), or free to change until the
   ladder settles? If they become codes, they belong in [language.md](../docs/language.md).
3. ~~Is `match` arm coverage worth reporting in `gmd test` on its own first?~~ Yes: built as R-CLI-16. It counts
   every `match` in a file's flows, not only those on a `human.*` outcome or `try`; the Tested rung can narrow it.
4. What N and X make "Proven in use" mean something, and should a project set them in `ganymede.toml`?
5. Does "Signed off" need a way to say that a side effect is safe without a person (a read-only or idempotent
   tool), so the rung does not push people to add approvals that only slow a run down?

### P-14: Worst case as a function of input size (sketch)

**Problem.** `gmd estimate` gives one number per dimension, the worst case at every loop's `max`: "at most 62
calls, $0.37". That answers "what is the most this run can spend?" but not "how does it grow with my input?",
which is what someone sizing a batch asks (twice the tickets: twice the cost, or four times?). A reader used to
complexity analysis asked for exactly this. A flow's budget is a fixed number too, so a flow that is cheap per
item needs a budget sized for its largest input, and B001 can only say yes or no at the cap.

**Why a bound exists.** Every `loop`, `for` and `par for` has a literal `max` (E020) and nothing may call itself
(E066), so a flow's calls form a graph with no cycles and a capped count on every repeat. The worst case is
therefore a polynomial in the lengths of the flow's list inputs, never anything worse, and it can be computed
from the flow's structure alone.

**1. A symbolic estimate (no language change; built as R-BUD-6).** `gmd estimate` keeps the length of each list parameter that
a `for` or `par for` walks as a variable and reports the bound as a formula, below the totals at the cap (as
built):

```
  total                         62   ...   $0.3700   ...

  grows with input size (n = len(tickets) ≤ 20):
    calls   2 + 3·n
    tokens  16,192 + 24,288·n
    cost    $0.0040 + $0.0183·n
    growth  O(n)
```

- Nested walks over two inputs give `n*m`; a `loop max N` stays a constant `N`.
- A list a model or tool returns, or one built inside the flow, has no length known before the run: its `max` is
  used, as today.
- `par for` time is counted in rounds of `max_parallel`, as today: `ceil(n / max_parallel)` rounds.
- The estimator's operations stay sound on polynomials with non-negative coefficients: statements in sequence
  add, a loop multiplies, and the two arms of a branch take the larger coefficient of each term (an upper bound
  of both).
- The fixed numbers shown today stay, so scripts and `Project.estimate()` keep working; the formula is added
  beside them.

**2. Budgets that scale with the input (built as R-BUD-7).** A flow's `within` may use `len(PARAM)` of a list parameter:

```
flow triage_all(tickets: [Ticket] max 20) -> Report
  within { calls: 2 + 3 * len(tickets), cost: $0.01 + $0.02 * len(tickets) }
```

- `gmd check` compares the two formulas. When every coefficient of the estimate is at most the budget's, the flow
  fits for every input; otherwise B001 names where they cross: `flow triage_all can exceed its budget when
  len(tickets) > 12`.
- At run time the lengths are known when the flow starts, so the budget becomes a fixed number and is enforced
  as R-BUD-2 does now. Nothing changes for budgets written as numbers.
- Only a flow's own budget may use `len`, and only of its own list parameters, with `+` and `*` by a literal
  (placeholder errors for anything else, such as `len` of a local list or in an agent's or block's budget).

As built: the errors are E103; a term may multiply several lengths (`len(a) * len(b)`, for nested walks);
`time` stays a duration, since the estimate does not give time as a formula; B001 only reports a crossing
at lengths up to each loop's `max`, because a longer list fails the run before that loop starts; and a list in
a formula needs a `max` on its parameter, which caps the length counted, since otherwise whoever starts the run
could raise its budget by sending a longer list.

**Guarantees kept.** Every bound stays an upper bound computed before any call, and run-time enforcement does not
change. Nothing is sent anywhere, and the journal does not change.

**Out of scope.** Token growth with the length of text inputs (the per-call token assumptions in `[estimate]` stay
as they are), and `O(...)` in budgets: it hides the constants, and the constants are the dollars.

**Open questions.**

1. Show `growth O(...)` at all, or only the formula? The formula says more; the label is what a reader looks for.
2. Should `gmd estimate --at tickets=50` print the numbers for a given input size (refused above the `max`)?
3. ~~Does step 2 need a new language version, or is a budget that uses `len` an addition within language 1?~~
   An addition within language 1: every program that checked before means the same thing.
4. Do text inputs need a size variable too (`len(message)` in tokens), or is the fixed assumption good enough?

### P-16: Evals you can gate on (sketch)

**Problem.** `gmd eval` (R-CLI-7, R-CLI-10) is how a team learns that a new prompt or model made a flow worse, but
three things keep it from being a gate they can rely on:

- **A flow that asks a person cannot be evaluated unattended.** A run that stops to wait is cancelled and scores
  0.0; at a terminal, the eval stops to ask instead. So the flows this project is for, those with a sign-off, are
  the ones it cannot measure. `examples/pr-review` is one.
- **A drop can hide in the mean** (`--max-drop`, step 2, answers this). `--baseline` exits 1 only when the overall mean drops, so `tone` can rise and
  cover for `exact` falling. It also fails on any drop, however small, though a model's scores vary between runs.
- **A baseline knew a case by its line number** (fixed by step 1). Insert, remove or reorder a line and scores were compared
  between different cases, without a word.

The fixes are independent and are listed in the order to build them.

**1. Cases matched by what they are (built as R-CLI-18).** A baseline case and a case of this eval are the same if they have the same
`"$id"`, a new optional key, or else the same content. Names in `.gmd` cannot start with `$`, so the key cannot
clash with a parameter, and it is passed to neither the flow nor the scorers.

```json
{"$id": "double-charge", "m": "I was charged twice!", "expected": "billing"}
```

- Order and line numbers stop mattering. Identical cases without an id pair up in order; an id used twice is
  refused before anything runs.
- A case with an id whose content changed is still compared, and marked `changed`. Without an id it is one case
  removed and one added.
- The comparison covers only the cases and scorers both evals have, with both means computed over those. Added and
  removed cases and scorers are listed, so deleting a hard case cannot pass unseen. With no case or no scorer in
  common, the eval is refused before anything runs.
- Saved baselines keep working: they already hold each case's content.
- As built: a case given an id for the first time still finds its baseline by content, so adding ids loses nothing.

**2. A gate for each scorer, with a tolerance (built as R-CLI-19).** `--max-drop X` (0.0 to 1.0, needs `--baseline`) exits 1 when the
overall mean **or any scorer's mean** drops by more than `X`. Without it, `--baseline` gates as it does today.

```console
$ gmd eval src/main.gmd triage --cases cases.jsonl --score exact --score tone --baseline main.json --max-drop 0.02
mean score 0.880 over 40 cases · 0 failures
baseline 0.875 (+0.005)
  exact            0.950 → 0.900 (-0.050)  dropped more than 0.02
  tone             0.800 → 0.860 (+0.060)
```

- The tolerance is a number the team chooses, not one worked out from the runs: a few repeats estimate the noise
  too poorly to decide a build. With `--repeat`, the spread is printed beside each drop to help choose it.
- `EvalResult` gets `regressions(max_drop=0.0)`, the scorers (and the overall mean) that dropped by more, so pytest
  can apply the same rule.

**3. Scripted answers for people, events and tools.** A case may have a `"$answers"` key that says what the outside
world answers in that case, as `mock` does in a `test`. Agents are never scripted there: the model is what an eval
measures.

```json
{"$id": "sent-back-once", "base": "main",
 "$answers": {
   "git.changed_files": ["src/app.py"],
   "git.diff": "+ result = eval(user_input)",
   "repo.read": "result = eval(user_input)",
   "human.review": {"script": [{"variant": "rejected", "value": "Name the safer function."}, "approved"]}}}
```

- **What can be answered**: `human.approve`, `human.review`, `human.ask`, `event.wait` and any tool, written as
  R-AGT-14 writes JSON. A plain value answers every call. `{"script": [...]}` holds the entries of a `--mock`
  script: used in order, the last one repeating, or matched with `when` (R-AGT-12); an answer that is
  itself a record with a `script` field goes inside one. `human.approve` also answers the approval of an agent's
  tool call (R-AGT-13). `time.sleep` takes no time in a case with `"$answers"`.
- **A scripted approval must not cause a real effect.** Today a refund flow's eval stops at its approval, so
  nothing is paid. Once the approval is scripted, the call after it would run. So in a case with `"$answers"`,
  every tool the flow may reach must be answered there or named with `--real TOOL` (repeatable), as E093 asks of
  tests. This is checked for every case before anything runs. There is no `--yes`.
- **Nobody is ever asked.** An eval no longer prompts at a terminal. A wait with no scripted answer fails the run,
  as it does today without a terminal, and the message names the missing answer.
- **Answers are checked** against the call's type when the call happens. One that does not fit fails the run and
  says why.
- **The journal tells them apart.** Scripted steps are journaled with the source `eval script`, and an eval's runs
  get the trigger `eval`, so they are not mistaken for a person's decisions or for production runs. An eval's run
  cannot be resumed, since a resume would call the real tools.

**First use.** `examples/pr-review` gets a cases file, a scorer and a saved baseline, which earns it P-13's
"Evaluated" rung and gives the docs an eval to point at.

**Guarantees kept.** No language change and no new journal format. An eval still refuses to start when its worst
case is over `--budget`; scripted answers never raise that bound. Capabilities are checked as before. Cases without the new keys run
as before, except for the terminal prompt. The Python API is only added to: `Project.eval` gets `real=`, and `cases`
given as a list may use both keys.

**Out of scope.** Turning production runs into cases (it needs a person to check them for private data), weights
per scorer (left out in R-CLI-10 for the same reasons), statistical tests, and scripting agents in a case
(`--mock` does that).

**When built**, it extends R-CLI-7, R-CLI-10, R-PY-8 and R-PY-11, and changes two earlier decisions: baselines
comparing by line (P-10), and one number to gate on (several scorers).

**Open questions.**

1. Should `--baseline` alone gate each scorer too? That is the safer default, but it would fail builds that pass
   today. The sketch keeps it opt-in.
2. Should `human.review` accept `edited(...)` in a case? The scorer would then partly score the text the case's
   author wrote, not the model's. Leaning no: `approved` and `rejected` cover what an eval measures.
3. Should `--real` be refused for a tool that is not `idempotent`, or is naming it enough? An eval repeats calls by
   design.
4. Should `gmd runs --summary` leave out runs with the trigger `eval`? They count today, which would also inflate
   P-13's "Proven in use".

### Decisions taken for P-15 (retired; now R-LANG-40, R-CHK-26)

P-15 came from the worst-case analysis on 2026-12-16, which asked whether a fallback that returns partial results
marks them as partial for the caller. It did not: an `on_exceed` that returned what it had so far gave a value
of the flow's normal type, and nothing told the caller that the budget had run out.

- **Marked, not automatic**: the run does not return partial results on its own. It cannot know what "what you
  have so far" means for a flow, and a breach without `on_exceed` must still end the run. The author writes the
  fallback; `partial(...)` makes its result visible.
- **Generic, like `ok(T)`**: the payload type is written where `partial` is used, so it needs no `type`
  declaration and flows need not agree on one payload type (the rule that a variant has one payload type everywhere would have made a
  built-in `partial` useless in a project with two kinds of result).
- **Callers handle it through types**: no new rule was needed, since a union cannot be used as one of its
  members without a `match`, and a `match` must be exhaustive (E013).
- **Allowed anywhere, warned where silent**: the sketch kept `partial(...)` for `on_exceed` alone (placeholder
  E104). That was dropped: a caller passing on a sub-flow's `partial(r)` is the normal case. W009 instead flags
  an `on_exceed` that hides a breach behind a plain result.
- **Compatible**: a program that declares its own `partial` without a payload keeps it, and W009 does not apply
  there. One that declared `partial(T)` in a `type` gets the built-in, which means the same thing. Using a plain
  and a payload `partial` together was already E003.
- **No journal or API change**: the breach is already journaled as the outcome of the step that tripped it, and
  the trace already names the budget and says `on_exceed` ran. The result reaches the CLI, HTTP API, MCP server
  and Python API as any variant does, and `flow_schemas()` shows it in the result schema.
- **Left out**: a built-in such as `exceeded()` for the flow to read which budget broke, and passing `partial`
  through callers automatically. Either can be added later without breaking programs.

### Decisions taken for imports, media, streaming, traces and PostgreSQL (now R-LANG-35, R-LANG-36, R-CHK-25, R-AGT-15, R-AGT-16, R-RUN-16 to R-RUN-18, R-CLI-12, R-SRV-15, R-PY-13)

Settled with the owner (2026-12-04):

- **Imports: an optional `as`.** `import "lib/github.gmd" as gh` prefixes that file's names; a plain import
  stays flat, so no existing program changes. Requiring a prefix on every import, or selective imports
  (`import { search } from ...`), were the alternatives.
- **Media: built-in `Image` and `Document` records.** Values come as `{"path"}`, `{"url"}` or
  `{"data", "media_type"}` and go to the model as image or document blocks. A single `Media` type, or files
  attached only by tools, were the alternatives.
- **Streaming: events plus the model's text**, on `gmd run --stream` (JSON lines), server-sent events in
  `gmd serve`, and a Python iterator. Events alone, without text, was the alternative.
- **PostgreSQL: an optional psycopg extra** (`ganymede-flow[postgres]`), named by a URL in `[run] journal` or
  an environment variable; its tests run only when `GMD_TEST_POSTGRES_URL` is set, and CI starts a server.

Taken while building:

- **Imports are resolved by renaming** before the files are merged, so the checker, runner, journal and tests
  see ordinary names with dots in them, and nothing after the import step changed. Variants, events and states
  stay global because models, callers and the whole program write them.
- **Reading a media `path` is the engine's, checked against the agent's `uses`**, not a tool's: the agent is
  what the content is shown to, so it is what must hold `fs.read`. The journal keeps the path, not the bytes.
- **Events are listeners on the run's tracer**, not a stored log: streaming changes nothing in the journal,
  and a reader that goes away cannot slow or stop a run. Text is streamed from the provider only when someone
  listens.
- **OpenTelemetry without the SDK**: a small OTLP/HTTP JSON exporter on the standard library, configured by
  the standard `OTEL_*` variables, keeps the engine's one dependency (`lark`). Spans are built from the same
  events, carry no content, and share a trace id derived from the run id so a resume joins its first part.
- **PostgreSQL behind sqlite3's shape**: an adapter gives the journal the part of `sqlite3` it uses, so one
  `Journal` class serves both. The SQL was changed to the subset both understand (`ON CONFLICT DO NOTHING`, a
  delete before an insert), and one advisory lock per write transaction keeps SQLite's one-writer assumptions
  true across processes. `GANYMEDE_JOURNAL` was added so a URL need not be written in `ganymede.toml`.

### Decisions taken for MCP tools (now R-TOOL-9, R-CHK-24)

Settled with the owner (2026-12-04):

- **Typed declarations, one per tool**: `tool search(q: Text) -> [Issue] needs [net] = mcp "github:search"`,
  so the checker, limits, descriptions, `idempotent`, `approval`, journaling and tests work as for Python
  tools, and nothing is learned from a server only at run time. `gmd doctor` compares each declaration with
  the server. Giving an agent a whole server (`tools [github.*]`) was the alternative.
- **Declared in `ganymede.toml`, checked statically**: servers are other programs the sandbox cannot police,
  so an MCP tool's `needs` are proved against its callers before the run, the checker says once per server
  that nothing limits it while it runs (W008), and the server is trusted with the access it is given.
  Requiring `shell` to start a server was the alternative.
- **stdio and streamable HTTP, one server per run**: a local server starts at a run's first call to it and
  stops when the run ends or suspends, so no state is shared between runs.

Taken while building:

- **No new dependency**: a small JSON-RPC client on the standard library (subprocess pipes, `urllib`, a short
  server-sent-events reader) rather than the MCP SDK, so `lark` stays the only requirement.
- **Secrets stay in the environment**: a local server gets a clean environment plus the variables its `env`
  lists; a remote one's `headers` refer to variables as `${VAR}`, and an unset one stops the call with its
  name rather than sending an empty token.
- **Results follow the declared type**: text for `Text`, `structuredContent` (or the text read as JSON) for
  anything else, then validated as any tool result. An `isError` result is a tool error, so `try` catches it.
- **`none` arguments are left out**, since MCP servers mark optional parameters by leaving them out of
  `required`, and many refuse `null`.
- **Requests from a server** are answered: `ping` with an empty result, anything else (sampling, roots) with
  "method not found", since a flow's tool call has no model or folders to offer.
- **E101 needs the manifest**: the server name is checked when a `ganymede.toml` is found; a lone `.gmd` file is
  checked without it, and an unknown server then fails the call.

### Decisions taken for `Option` and `Map` types (now R-LANG-33, R-LANG-34, R-CHK-23, R-AGT-14)

Settled with the owner (2026-12-04):

- **`T?` is `T | none`**, reusing unions rather than a separate `Option(T)` with `some(...)` values: a present
  value is just the value (`let x: Text? = "a"`), and `none` is JSON's `null`. `match` takes it out with
  `some(x)` or by naming the type.
- **Optional fields may be left out in JSON only**: an agent's answer, a tool result, a flow input or an edit
  may omit an optional field or send `null`; a record literal in a flow still gives every field
  (`phone: none`), so a forgotten field is still an error.
- **Maps are `[Text: T]`**, written like lists (`["a": 1]`, `[:]`), with `Text` keys only, and used through
  `map.` helpers.

Taken while building:

- **Plain values in unions**: a `Text`, number, `Bool`, list or map in a union is the value itself, in JSON and
  at run time, so `Text?` is `"a"` or `null` and `x == "a"` works. This replaced `{"variant": "Text", "value":
  ...}`, which no one could type by hand, and fixed `match` on a union value a flow built itself. A record is
  the object itself when nothing else in the union is an object (`Contact?`); otherwise it stays tagged. The
  tagged form is still read, for any member.
- **`none` is a reserved variant**, not a keyword: a program that declared `type M = Text | none` keeps
  working, now with `none` as `null`. A variant called `some`, or `none(T)`, is E003.
- **No `m[k]`**: a key may be missing, so a lookup is `map.get` (giving `T?`) or `map.get_or` with a fallback,
  as `list.min`/`max` take one; indexing a map is E012.
- **A map and a record in one union is E100**: both are JSON objects, so neither the model's answer nor a
  value at run time would say which it is.
- **No new keywords**: `none`, `some` and the `map.` names are names, so existing programs that use them as
  variables still parse.

### Decisions taken for approving single tool calls (now R-LANG-32, R-AGT-13)

Settled with the owner (2026-12-04):

- **Marked on the tool**: `needs [net] approval`, like `idempotent`, so every agent that may call a risky tool
  asks, and the tool's declaration says so where its authority is declared.
- **A rejection goes back to the model**: the call does not run, and the agent gets an error result saying a
  person declined it (with the reason, if given), so it can try another way or answer without it. Failing the
  run was the alternative; `human.approve` in the flow still does that.
- **Agents only**: a flow's direct call is written in the code, where `human.approve` can go before it; the
  risk this answers is a model choosing a call and its arguments. Tests are unaffected, since they mock agents
  whole.

Taken while building:

- **A `human.approve` step under the call** (step `AGENT.CALL.0`), so waiting, `resume --approve/--reject`, the
  approver token, `gmd serve` and replay all work as for any approval, with no new HTTP or Python surface. The
  value shown is `{agent, tool, arguments}`.
- **The capability check comes first**: a call its agent may not make is refused without asking anyone.
- **Crash safety as before**: a call waiting for its decision, or refused, never ran, so a resume enters it
  again freely; one approved but interrupted before its result was recorded needs `--rerun` unless the tool is
  `idempotent`.

### Decisions taken for pure helpers (now R-LANG-31, R-CHK-22)

- **Three namespaces of plain calls**: `text.`, `list.` and `math.`, beside the existing `text.of` and
  `list.len/append/contains`. No methods (`t.lower()`) and no higher-order `map`/`filter`: `par for` and `for`
  already transform lists, and functions as values would be a language change.
- **Total, so `try` stays meaningful**: no helper fails for arguments of the right type. Slices clamp, `""`
  as a `text.split` separator splits on white space, an empty `text.replace` pattern changes nothing, and
  `list.sum([])` is 0. The only failure is an `Int` result outside 64 bits, as for arithmetic.
- **Parsing returns a variant** (settled with the owner, 2026-12-04): `text.to_int(t)` is
  `number(Int) | not_a_number`, so the flow must handle bad input, with no `Option` type needed.
- **`list.min`/`list.max` take a fallback** (settled with the owner, 2026-12-04) returned for an empty list,
  rather than failing or needing a match.
- **Numbers stay unmixed**: `math.to_float` and `math.round`/`floor`/`ceil` are the explicit conversions,
  matching arithmetic's rule (E076). `math.round` rounds halves away from zero, as people expect, not to even.
- **Ordering only where `<` exists**: `list.sort`, `min` and `max` take lists of `Int`, `Float` or `Text`;
  sorting records by a field was left out.
- **Not journaled**: helpers are recomputed on replay, which gives the same result because they are pure.

### Decisions taken for P-12 (retired; now R-LANG-30, R-CHK-21, R-RUN-15, R-CLI-11, R-SRV-14, R-PY-12)

- **A declaration with a type and a default**: `state profile: Profile per thread = { ... }`, read as
  `thread.profile` and written as `thread.profile = e`. `state` became a keyword, as `per` and `thread` did
  in P-8. Facts a thread keeps sit beside the conversation memory of R-AGT-11, not inside it.
- **Reads are live and journaled**: a read returns what the thread holds when it is read, not a snapshot from
  when the run started, since a run resumed after an approval should act on today's facts. Each read is a step
  whose value a replay gets back, so a resumed run takes the same path.
- **Writes replace the whole value**: a write to one field is E099 (`{ thread.x with f: v }` instead). The
  last write wins between runs of one thread; compare-and-set was left out.
- **Defaults are plain values**: they cannot call anything or read a state (E099), so the checker can type
  them and any process can evaluate them.
- **A value that no longer fits stops the run**, as an error rather than a failure, naming the state and how to
  clear or set it; the run resumes after. Nothing is dropped or migrated silently.
- **Set from outside, checked**: `PUT /threads/{id}/state/{name}` and `set_thread_state()` check the value
  against the type declared in the project. A value written by a run records the run and step; one set from
  outside records its source.
- **Flows only**: agents get state as arguments, so prompts stay checkable (R-LANG-7); mocks cannot use it.
- **One clear for both**: `clear_thread` and `gmd threads clear` forget memory and state unless told which
  (`agent`, `state`); `thread_ttl` forgets both, and a state write counts as activity. Per-user state that
  outlives threads stays out of scope: a thread id can be a user id.

### Decisions taken for several scorers and repeated runs (now R-CLI-10, R-PY-11)

- **Scores are named by their scorer**: each `--score FLOW` is one named score, so a case's scores are
  `{"exact": 1.0, "tone": 0.5}`. A scorer returning a record of several scores was the alternative, but it would
  need a new rule for which fields are scores; several flows need none, and a judge agent can still be shared.
- **One number to gate on** (since R-CLI-19, `--max-drop` gates on each scorer too): the overall mean, the mean of each run's mean over the scorers, is what
  `--baseline` exits 1 on, as before. Weights per scorer were left out: repeating a scorer is refused, and
  `means` is there for a caller who wants its own rule.
- **Variance as a spread per case**: with `--repeat N`, each case's score is its mean over the runs, and its
  spread the population standard deviation of those runs' scores. The eval's spread per scorer is the mean of
  the cases' spreads: how much one case's score moves between runs, not how cases differ from each other.
- **A failed run fails every score**: as a failed case scored 0.0 before. A scorer that fails is a bug to fix,
  not a low score, so it is reported as a failure, never averaged in silently.
- **Old baselines still load**: a saved eval without per-scorer means compares on the overall mean and per case.

### Decisions taken for the Python testing helper (now R-PY-10)

- **A method, not a module**: `app.tester()` rather than `ganymede_flow.testing`, which stays internal like every
  submodule. It finds flows, checks arguments and runs real tools exactly as the project does.
- **The same engine as `test`**: a `FlowTester` run is a `test` declaration's run with Python answering the
  mocks, so budgets, `real` tools and answer checking behave the same in both.
- **Checked when called, not before**: a `test` declaration must mock all it may reach (E093). From Python, a
  call that is not mocked is a `MockError` when it happens, so a test mocks only the path it takes.
- **Plain data in and out**: arguments reach mocks, and results and `calls()` come back, as JSON-shaped Python
  data (as R-AGT-14 writes JSON), the shape `RunResult.result` has.
- **Flows are not mocked**: flows run as they are, as in `test`; mock what they call.

### Decisions taken for matching on variants in templates (now R-LANG-29, R-CHK-20)

- **`{if x == v}` and `{else if}`, not `{match}`**: the comparison reads like a flow's `==`, and `{else if}`
  covers the several-variant case a `{match}` would have. A template stays one construct for choosing and one
  for repeating. No payload binding: a template that needs the payload inserts the field it is in.
- **Only variants**: `{if lang == "en"}` on a `Text` or comparisons of numbers are not templates' business; a
  flow computes a `Bool` or a variant for them.
- **An error, not a warning**: E098 for a variant the value cannot be. In a flow such a comparison is W004
  because the code around it may still mean something; in a prompt it can only be a typo.
- **No keyword change**: `else if` and `==` inside a tag are template syntax, read only inside prompts.

### Decisions taken for webhooks that send events (now R-SRV-13)

- **One hook table, two kinds**: `[[serve.hooks]]` keeps one shape. `event` turns a hook from starting a run
  into sending an event, so signing, secrets and idempotency stay one mechanism.
- **The body names the run**: `run_field` is a dotted path into the JSON body, since senders echo back
  metadata given to them (a payment's metadata, a job's labels) and rarely let the URL be chosen per call. No
  header or query option: none was needed yet.
- **`flow` narrows who can be reached**: without it, anyone holding the hook's secret can send the event to any
  run whose source declares it. With it, other runs answer `404 unknown_run`, so the secret of one integration
  cannot wake runs of another flow.
- **Idempotent like starting**: the signature is the key, stored in the same `triggers` table against the run,
  so a provider's retry does not leave two events for two waits. No journal format change.
- **Checked at start**: the event must be declared in the flow's file, or in some served file without `flow`,
  so a typo is found when `gmd serve` starts, not on the first delivery.

### Decisions taken for thread expiry (now R-RUN-14, R-CLI-9, R-PY-9)

- **Idle, not old**: a whole thread is forgotten once nothing has happened in it for `thread_ttl`, rather than
  each exchange expiring on its own age. A conversation in use keeps all of its last N exchanges, and one that
  stopped goes entirely, which is what a retention rule usually asks for.
- **A waiting run keeps its thread**: a run that is running, queued or suspended was started with the thread's
  memory as it stood (R-AGT-11), so the thread is not idle until it ends, however long it waits. A run that
  errored or was interrupted does not hold it: it can still be resumed, but what it sees of the thread is
  then whatever is left.
- **When**: when a run starts in the thread, so it never sees memory past the limit, even without `gmd serve`;
  every 10 minutes in `gmd serve`; and on demand (`gmd threads expire`, `expire_threads()`). There is no
  background process otherwise. The delete repeats the idle test in the same SQL statement, so a run another
  process starts meanwhile keeps its memory.
- **Off by default**, as before: without `thread_ttl`, threads stay until cleared. No journal format change, and
  nothing new over HTTP: `gmd serve` applies the setting itself.

### Decisions taken for P-11 (retired; now R-LANG-28, R-CHK-19, R-CLI-8)

- **`"""` text blocks** have no escapes at all, so a prompt can hold `"`, `\` and JSON as written; they cannot
  hold `"""`. As in Swift and Kotlin, the line break after an opening `"""` and the closing `"""`'s own line are
  not part of the text, so a block ends without a trailing newline. Only the lines after the opening `"""` are
  dedented. They work wherever a string does.
- **`file` is not a keyword**: `{ file "path" }` is read as a name followed by a string, and any other name there
  is a syntax error. `file` is a common parameter name, so reserving it would have broken more programs than
  it served. Prompt files may have any extension but `.gmd`, follow `import`'s path rules (E070), must be UTF-8,
  and are stored in the run's source bundle (`"prompts"`), with no journal format change.
- **Templates**: `{for x in path}`, `{if path}`, `{if not path}`, `{else}`, `{end}`, where a path is a parameter
  or a loop variable and its fields. Loops nest. `{if}` takes only a `Bool`, answering the sketch's open
  question; matching on variants in templates is left as a proposal (§9). `{{` is a literal `{`, the other open
  question; any other `{` that does not start a tag or a name stays text, so JSON examples need no escaping.
- **`end` is not a keyword** either: `{end}` is a template tag, so a parameter named `end` cannot be inserted,
  which is the only change to what a name means.
- **A tag alone on its line takes the line**, so templates can be laid out one tag per line.
- **Checked like the rest**: unpaired tags are E096; `{for}` over a non-list and `{if}` on a non-`Bool` are E097;
  unknown names are still E050 and unknown fields E018. Diagnostics point at the right line and column inside a
  text block or a prompt file.
- **Seeing prompts**: `gmd run --prompts` (and `resume`, `signal`) prints each prompt as sent, in the trace;
  `gmd show RUN --prompts` renders each agent step's prompt again from the run's stored source and the step's
  input. The sketch's `--trace` does not exist; the trace is on unless `--quiet`.
- **Variants still go in as JSON** (`"high"`), as before; `text.of` in the flow gives the bare word.

### Decisions taken for P-10 (retired; now R-LANG-27, R-CHK-18, R-AGT-12, R-CLI-7, R-PY-8)

- **Tests are in the language**, as the sketch proposed, answering its open question: workflow authors stay
  in one language, and the checker types every mock against what it stands for. A Python helper is left as a
  proposal (§9).
- **People and events are mocked like agents**, instead of the sketch's `approve all`, `reject`, `edit` and
  `answer`: `mock human.approve(v) = approved | rejected("why")`, `mock human.review(v) = approved |
  edited(x) | rejected("why")`, `mock human.ask(q) = value` and `mock event.wait(name) = received(v) |
  timed_out`. One form covers every outside answer and can branch on what was asked. Their answers' types
  depend on the call, so they are checked when the test runs, and a misfit fails the test.
- **Each mock body is a small flow**, checked and run as one, with its parameters typed by the declaration it
  mocks. It may only compute (E094), so mocks cannot hide calls. A mock names all of the call's parameters or
  none.
- **Reachability is checked**: a test must mock, or mark `real`, everything it may reach through the flows it
  calls (E093), so `gmd test` never calls a model or the network by accident. Flows always run; agents can be
  mocked but not made `real`.
- **Budgets apply** with each mocked agent call counting as one call that costs nothing, so `calls` budgets
  are testable and `cost` and `tokens` budgets are not. `time.sleep` takes no time.
- **`expect` shows both sides** of a failed comparison, so most tests need no message.
- **`when` in mock scripts** matches a subset of the agent's arguments, records by the fields given, and is not
  used up; ordered entries still work. Providers receive the arguments only when they name an `arguments`
  parameter, so the Anthropic, OpenAI and routing providers are unchanged.
- **Evals take a flow file and two flows**: `gmd eval FILE FLOW --cases --score`. A case's keys name the
  flow's parameters, and its other keys (an expected answer) reach the scorer by name with `result`. The
  scorer is a flow, not an agent: a flow can call a judge agent in one line, and its runs are journaled and
  priced like the flow's. A case that does not finish scores 0.0 and counts as a failure, so the mean never
  hides failures; a run that stops to wait is cancelled. Before starting, the estimate of the flow plus the
  scorer, times the cases, must fit `--budget`, and without prices a budget refuses rather than guesses.
  Baselines compared per case by its line in the cases file (since R-CLI-18, by its id or content); `--baseline` exits 1 when the mean drops, for CI.
- **No journal or HTTP change**: tests write nothing; evals journal their runs like any other.

### Decisions taken for P-9 (retired; now R-LANG-26, R-CHK-17, R-RUN-13, R-CLI-6, R-SRV-12, R-PY-7)

- **Events are declared**: `event payment_received: Payment "doc"`. That answers the sketch's open question.
  The checker knows every event's type, so `event.wait` gives `received(Payment) | timed_out` without needing a
  destination, a value sent to a run is checked against the run's own declaration before it is kept, and a
  typo is E091. It cost a keyword (`event`, a v1 break, noted in the CHANGELOG). The name in `event.wait` is a
  text literal, so the checker can find the declaration.
- **`human.ask` takes its type from where the answer goes**, as the sketch said, and with nowhere to take it
  from it is E089. The type, limits included, is kept with the step, so an answer is checked before the run
  continues, in every interface, and refused answers leave the run waiting. At a terminal, `gmd run` asks
  there and asks again until the answer fits.
- **Durations are their own token** with units `s`, `min`, `h` and `d` (not the budget's `k`), allowed only as
  a wait's length (E090). Each wait's end is stored with its pending step the first time the run reaches it,
  so a resume does not restart the clock, and replay does not depend on the clock at all.
- **Journal format 3, not "no format change"**: events that arrive before the run waits need a table, and
  `gmd serve` needs to find runs to wake without reading (or decrypting) their contents, hence `runs.wake_at`.
  A wait takes the oldest event of its name not yet taken and records its step in that row, in the same
  transaction, so replaying it takes the same event and never a second. An event for a run that has ended is
  refused.
- **Cancel is cooperative, plus a kill.** `cancelled` is final, and `set_status` never overwrites it, so code
  still running a run cannot undo a cancel. A running run checks for a cancel before each step and at each
  checkpoint, and stops there. Tool workers of a run executing in the same process are killed at once; a tool
  call killed this way ends the run as cancelled, not as an error `try` could catch. A run executing in another
  process (`gmd serve`) stops at its next step. Resuming a cancelled run reports `cancelled` (`gmd` exits
  with 11).
- **Who may do what over HTTP**: the approver token may answer a `human.ask`, as it may approve; sending events
  and cancelling are admin-only. To the approver, runs waiting for events or time are the same 404 as runs it
  cannot see.
- **No webhook-to-event mapping yet.** Events come from `POST /runs/{id}/events/{name}`, `gmd signal` and
  `signal()`. Mapping a signed webhook to an event is left as a proposal (§9).
- **`try` catches nothing new**: a timeout is a value, and a cancel always stops the run.
- **Waiting time does not count toward `time` budgets**, as for people today (R-BUD-2).

### Decisions taken for P-8 (retired; now R-AGT-11, R-RUN-12, R-CLI-5, R-SRV-11, R-PY-6)

- **`memory N per thread`, as sketched.** `per thread` is a clause on `memory`, so `memory N` keeps its meaning.
  Both `per` and `thread` became keywords (a v1 break, noted in the CHANGELOG), which keeps the grammar plain.
  A thread id is printable text of 1 to 200 characters chosen by the caller.
- **A thread is needed before a run exists.** The checker's reachability (the one E084 uses, through flows and
  agents' `tools`) says whether a flow may call a `per thread` agent; if so, a run with no thread is refused
  before it is created: a usage error in Python, `400 bad_thread` over HTTP, and `gmd serve` will not start
  with a hook or schedule on such a flow, since those carry no thread.
- **No locking; a run sees a snapshot.** The sketch had a second run wait for the first (`409 thread_busy`).
  Instead, a run records the thread's last sequence number when it starts (`thread_upto`) and is shown only
  exchanges up to it, plus its own calls, which are rebuilt from its steps on resume. That settles the open
  question: a suspended run does not hold the thread, a person can keep talking while an approval waits, and
  a resumed run still sees exactly what it saw. The cost, as the sketch said, is that a resumed run's later
  exchanges land after newer ones in the thread. Overlapping runs each add their exchanges as calls finish.
- **Stored per step, once.** Each finished call of a `per thread` agent adds a row keyed by (run, step), in one
  statement that takes the next sequence number, so two processes cannot collide and a replay adds nothing
  (or adds the row an earlier session stopped before writing). All rows are kept, not just the last N: an
  agent's N may differ between source versions, and pruning would change what a waiting run is shown.
- **Encrypted like the rest of the journal**, bound to thread, run and step, so a row moved to another thread
  fails to open. With a key, a plain row is refused rather than shown to a model, in line with R-RUN-11.
- **Clearing is explicit.** `gmd threads clear`, `clear_thread()` and `DELETE /threads/{id}` delete a thread's
  memory (or one agent's) and `VACUUM` the file; the runs stay. `[run] thread_ttl` was left for later (§9).
- **Memory is per agent name**, across the flows of a project: two flows calling one agent in a thread share it.
- **Nothing changes for estimates**: `gmd estimate` already counts N exchanges per call.

### Decisions taken for P-7 (retired; now R-AGT-9, R-AGT-10)

- **A callee sees only its typed arguments**, not the caller's conversation (no "handoff"), which keeps prompts
  checkable (R-LANG-7) and answered the sketch's open question.
- **Capabilities reuse E031** (rather than a new code), now also covering agents and flows in `tools`, and are
  checked with scopes, as authority handed down from a flow is (E032, E033), not by kind only as for tools.
- **Recursion reuses E066**, now over flows and agents together; every member of a cycle is reported.
- **Arguments a model gets wrong go back to it** as `invalid_arguments`, rather than failing the run: a model
  can fix its call, as it does with a tool error.
- **The journal needed no format change.** The callee's steps take ids under the agent's tool call
  (`step.sub.n`), which the existing structural ids and replay already handle; such runs cannot be resumed by a
  `gmd` that cannot check their source. Building it showed two things the sketch missed: a whole agent step
  replayed from the journal must also re-count its callees' spend toward budgets (their steps are not visited
  again), and the caller's tool-round time must leave out the callees' time, which they record themselves, or
  `time` budgets would count it twice.
- **Re-entering an interrupted callee is safe** without `--rerun`, unlike a non-idempotent tool: its own steps
  replay from the journal.
- **The estimate** adds `[estimate] tools_per_round` calls of the dearest callee per model call of the agent: an
  upper bound under the same assumption tools already use.
- **Descriptions** reuse R-LANG-21's rule (a text after the type) for tools, agents, flows and parameters.

### Decisions taken for P-6 (retired; now R-AGT-6 to R-AGT-8, R-CHK-16)

- **`with { ... }` on an agent**, reusing a keyword, so no valid program breaks. Settings are numbers,
  token quantities and texts, written like budget values; codes E086 to E088 report them.
- **`max_tokens` includes `thinking`**, as the Anthropic API counts it, so the budget reservation per call
  stays `max_tokens`. `thinking` must therefore come with a `max_tokens` above it in the same `with`, rather
  than raising the output allowance silently; and it excludes `temperature`, which thinking models refuse.
- **`system` cannot interpolate** (E088), so it is the same on every call and can be cached. It goes before
  ganymede-flow's own instructions.
- **Caching only where its cost is known exactly.** A cache write costs more than plain input, so pricing it as
  input (the sketch's idea) would undercount, against R-BUD-4. Instead a model is cached only when it has both
  cache prices, or no price at all (cost then is not tracked); one priced with only `input` and `output` is not
  cached. The sketch's "preflight assumes no cache hit" was not enough for the same reason: the pre-call check
  and the estimate price every input token at the dearer of `input` and `cache_write`.
- **Cache points** go after the system prompt (with the tools before it) and after the last message, the two
  that pay off across rounds of one call and calls of a `memory` agent. OpenAI-compatible APIs cache on their
  own; cached input they report is priced with `cache_read`, or as input.
- **No journal format change.** Token counts already include cached input; the cost column holds the actual cost.
- **Providers are `anthropic` and `openai` (OpenAI-compatible chat completions)**, over `urllib`, keeping NFR-2.
  A Python plug-in kind was left out: `Project(provider=...)` already covers custom providers from Python.
- **Bare model ids still go to Anthropic**, and `NAME:` routes only when `NAME` is a configured provider (or
  `anthropic`), so ids that contain a colon keep working.
- **Keys are read when a provider is first called**, not before a run, so a project can configure providers it
  does not use on every machine; a missing key is a provider error, which leaves the run resumable.
- **Settings a provider cannot take are refused, not ignored**: the OpenAI-compatible provider refuses
  `thinking`, and a custom provider whose `complete()` lacks a keyword refuses an agent that sets it. `cache` is
  only offered, never required.

### Decisions taken for P-3 (retired; now R-LANG-14 to R-LANG-16, R-CHK-7)

- **A literal takes a declared record type, inferred from its fields.** Record types match by name in the
  checker, so a literal is the one record type with exactly its fields. When several have them, the place the
  value goes picks one; otherwise E074. Rejected: always writing the type (`Ticket { ... }`).
- **A variant with a payload cannot share its name with a tool, agent or flow (E003)**, so `name(x)` is
  never ambiguous. This, and making `with` a keyword, could reject a program that checked clean before. As
  in 0.9.0, the break is taken in language version 1 because ganymede-flow has no users yet, and is noted in the
  CHANGELOG.
- **The copy form `{ r with field: value }` ships with literals**, rather than later.
- **Records conform to the type they go into at run time.** Building literals showed that a record value
  (a plain object) returned into a union like `Diff | Abort` was never tagged, so a caller's `match` failed.
  This also affected agent answers. It is fixed for both (R-LANG-16), with no journal format change.

### Decisions taken for P-4 (retired; now R-LANG-17 to R-LANG-19, R-CHK-8)

- **`+` joins text**, rather than a separate `++`. Both sides must be `Text`; numbers go through
  `text.of(x)`, so there is no implicit conversion.
- **`Int` is signed 64-bit; a result outside fails the run**, rather than unbounded integers, so values stay
  exact when they reach TypeScript tools and other JSON readers. Int literals are now parsed exactly (they
  went through a `Float` before, which rounded above 2^53).
- **`break` ships with P-4**, rather than later. Making it a keyword could reject a program that used `break`
  as a name; as for `with`, the break is taken in language version 1 and noted in the CHANGELOG.
- `Int / Int` rounds toward zero and `%` keeps the left side's sign, as in most languages. Arithmetic errors
  are run-time errors that `try` does not catch, like an index out of range.
- Text literals in flows did **not** gain `{name}` interpolation: `"{x}"` already means those characters,
  so interpolation would change the meaning of valid programs.

### Decisions taken for agent memory (now R-AGT-5)

- **Memory belongs to an agent within one run**, declared with `memory N`, rather than a conversation value
  passed between calls (that needs calls returning two values) or memory reset per flow call. Sub-flows share
  it.
- **The last N exchanges are kept**, and N is required, so `gmd estimate` can bound the extra input
  (N × (input_tokens + max_tokens) per model call).
- **Only the question and the final answer are remembered**, not tool calls or retried answers. Both come
  from the step's journaled input and output, so a resumed run rebuilds memory from replayed steps and the
  journal format is unchanged. A failed call, caught by `try` or not, adds nothing.
- **A memory agent inside `par` or `par for` is E084**, even through a called flow, because parallel calls
  would make what each saw depend on timing.
- `memory` became a keyword; as before, the break is taken in language version 1 and noted in the CHANGELOG.

### Decisions taken for `par for` (now R-LANG-23, R-RUN-8)

- **The body is one expression**, and `par for` is an expression giving a list, rather than a block with
  `return` or a statement without a result. For several steps, call a flow. Branches cannot assign to
  shared variables, so items cannot interfere, as in `par`.
- **`[run] max_parallel` in `ganymede.toml` (default 8)** limits how many items run at once, rather than a
  number in the syntax or no limit. It applies to `par` too, which used to start every branch at once.
  Results and the journal do not depend on it.
- **A failure behaves as in `par`**: items start in order; after a failure, items not started are skipped,
  started ones finish, and the lowest-numbered failure is raised, so the outcome never depends on timing.
  `try` in the body keeps each item's failure as a value. A suspended item does not stop the others.
- The two deferral reasons turned out small: the estimate counts `max N` items (time in rounds of
  `max_parallel`), and replay reuses `par`'s structural step ids, one branch per item.

### Decisions taken for P-5 (retired; now R-LANG-20 to R-LANG-22, R-CHK-9)

- **Regexes are a portable subset**, checked by `gmd check` (E079): no inline flags, named groups,
  lookbehind, atomic groups or possessive quantifiers, no `{,n}` or `[]`, and only escapes both dialects
  share. Python matches with `\d`/`\w` as ASCII and `$` as the end of the text, as JSON Schema does.
- **Descriptions go on record fields and whole types**, not on single variants: a JSON enum has no per-value
  descriptions, so that would change the schema's shape.
- **Limits are checked at every typed boundary at run time**, including values built inside a flow, so a
  declared limit always holds. Only types with limits are checked, so programs without them behave as before.
- **`min N` was added** for `Text` and lists (`minLength`, `minItems`), so a field can say it is never empty;
  `min` became a keyword like `matching`. A `min` above its `max` is E078.
- **`for` still needs its own `max`** over a limited list. Relaxing that later would not break anything.
- Limits go on a type name. To limit a list's items or a variant's payload, name a limited type first
  (`type Tag = Text max 20`, then `[Tag]`). `matching` became a keyword; as for `with` and `break`, the break is
  taken in language version 1 and noted in the CHANGELOG.
- Building this showed that record-literal fields (P-3) lost their file position in multi-file projects, so
  errors inside them pointed at the wrong file. That is fixed.


### Decisions taken for P-1 and P-2 (retired; now R-LANG-10 to R-LANG-13, R-CHK-6, R-RUN-7, R-SRV-7, R-PY-5)

- **Added to language version 1, not a new version.** `and`, `or`, `not` and `try` become keywords, which
  could reject a program using them as names. That would normally need a new version (R-LANG-8), but ganymede-flow
  has no users yet, so the break is taken now and noted in the CHANGELOG instead.
- **Word operators** (`and`, `or`, `not`), not `&&`, `||`, `!`, as first proposed; plus `( )` for grouping,
  which the operators need.
- **`try` takes one call**, not a block. `Error` is `{ kind: invalid_answer | tool_error | declined | flow_failed,
  message: Text }`; the kind names avoid clashing with the `rejected` and `failed` variants. It carries no step
  id (`gmd show` marks caught steps instead).
- **`ok` and `failed` carry their payload type per use**, so `try a(x)` and `try b(x)` can return different
  types and a user's own `ok` variant does not interfere.
- **Caught failures are a journaled step outcome** (`caught`), replayed on resume, without a journal format
  change (a `gmd` older than 0.9.0 cannot parse `try`, so it never resumes such a run).
- **`human.review` asks for a reason at the console** on rejection; `human.approve` does not, so its
  console behaviour is unchanged.
- ~~Still open: should `human.review` allow an edited value back (`approved(T)`)?~~ Answered in 0.11.0; see the
  decisions for review edits below (R-LANG-24).

### Decisions taken for review edits (now R-LANG-24)

- **A third variant, `edited(T)`**, rather than `approved(T)` on every approval or a separate built-in. A
  `match` must handle it (E013), so an edit is never silently dropped; matches without `_` had to add the arm,
  a break taken in language version 1 and noted in the CHANGELOG.
- **A `Text` edit is the text itself; anything else is JSON**, on the CLI and at the console. The HTTP API
  and Python take the value as JSON / a Python value.
- **The console offers approve / edit / reject**, and asks again when an edit does not fit.
- **A bad edit is refused and the run keeps waiting** (CLI error, HTTP 400 `invalid_edit`,
  `GanymedeUsageError`), rather than failing the run. To check it before the run continues, the review step's
  journaled input keeps the type an edit must fit; an edit applies only to the review step it was checked
  against.

### Decisions taken for made-up capability kinds (now R-TOOL-5, R-CHK-15)

- **A made-up kind is enforced as the `fs`/`net`/`shell` grants `ganymede.toml` maps it to**, e.g.
  `"db.write" = ['net("db.internal")']`, rather than handing the tool its capabilities to check itself, which
  would protect only cooperative tools. The worker sandboxes already enforce those grants.
- **The mapped grants stand on their own**: a caller holding unscoped `net` or `fs` does not widen them, and
  a tool that does not declare the kind gets none of them. An entry covers narrower kinds (`db` covers
  `db.write`); every covering entry applies.
- **An unmapped kind is W006, a warning**, so projects using made-up kinds still run. Mapping it to `[]` says
  it needs no file, network or process access, and silences the warning.
- Entries map to `fs`, `net` and `shell` only, never to another made-up kind, and a `net` scope is a host
  pattern without a port (ports are not checked).

### Decisions taken for journal encryption (now R-RUN-9)

- **The key comes from an environment variable**, like the serve tokens and hook secrets, rather than a key
  file next to the journal or the OS keychain (awkward on servers). It works the same for `gmd`, `gmd serve`
  and the Python API.
- **Contents are encrypted, metadata is not**, rather than the whole file with SQLCipher (a native build that
  is hard to install on Windows). `gmd runs` lists runs without the key.
- **`cryptography` is an optional extra**, `ganymede-flow[encrypt]`, so plain installs stay light; the
  standard library has no authenticated cipher. CI installs it so the tests run.
- **On whenever a key is set, for new writes; old runs are not rewritten** until `gmd journal encrypt`.
  Each value says whether it is encrypted, so a journal can hold both and needs no format change.
- A value is bound to its place (run, step, sub-step, column) as associated data, and replay hashes become
  HMACs, so neither copying values around nor guessing short inputs works without the key.

### Decisions taken for key rotation (now R-RUN-10)

- **The old key comes from the same variable plus `_OLD`** (`GANYMEDE_JOURNAL_KEY_OLD`), like the key itself,
  rather than a command-line argument, which would end up in shell history.
- **No backup copy is made**: it would still open with the old key, which may be the one that leaked. The
  rewrite is one transaction instead, so it completes or changes nothing.
- **Replay hashes are rebuilt from the decrypted values**, since a hash keyed under the old key cannot be
  converted; resuming a run after a rekey is tested.
- **`encrypt` and `rekey` finish with `VACUUM`.** Building rotation showed that SQLite kept rewritten values
  in the file's free pages, so `gmd journal encrypt` in 0.12 could leave plain text behind; both commands now
  rebuild the file.

### Decisions taken for network scoping (now R-TOOL-6)

- **The Node worker checks hosts itself**, before every connection and DNS lookup, because Node's
  `--allow-net` cannot name hosts. Rejected: a local proxy, which only HTTP clients that honour the proxy
  variables would use, so raw sockets would go around it for no stronger guarantee. The check is as strong as
  the Python sandbox: it stops honest code, not code that sets out to escape.
- **The same check runs on Node 22**, where it is the only network check, rather than refusing network tools
  on Node 22.
- **An address typed in directly is refused unless the scope matches it**, or a lookup of an allowed name
  returned it in the same call. Names are checked before they are looked up.
- **The Python worker follows the same rule**, closing its gap: it used to let a scoped grant connect to any
  address. It now remembers the addresses its allowed lookups return, per call.
- A local socket (Unix socket, Windows named pipe) needs unscoped `net`, since it could lead to any local
  service.

## 10. Change log of this document

| Date | Change |
|---|---|
| 2026-12-02 | Initial PRD, reflecting release 0.8.2. |
| 2026-12-02 | Added proposals P-1 (recoverable outcomes) and P-2 (boolean and ordering operators); listed the matching gaps in §8. |
| 2026-12-02 | Released 0.9.0 with P-1 and P-2 added to language version 1 (no users yet, so no new version): new requirements in §5, marked Shipped; §8 updated; P-1/P-2 retired with the decisions taken; current release updated. |
| 2026-12-03 | Added proposals P-3 (record and payload-variant literals), P-4 (arithmetic and text concatenation) and P-5 (limits and descriptions on types), with sketches in §9; `break` split into its own row. |
| 2026-12-03 | Built P-3: R-LANG-14 to R-LANG-16 and R-CHK-7 added as Built; P-3 retired with the decisions taken. |
| 2026-12-03 | Built P-4 with `break`: R-LANG-17 to R-LANG-19 and R-CHK-8 added as Built; P-4 and the `break` row retired with the decisions taken; §8's "no arithmetic" limit removed. |
| 2026-12-03 | Built P-5: R-LANG-20 to R-LANG-22 and R-CHK-9 added as Built; P-5 retired with the decisions taken. |
| 2026-12-03 | Added the `min N` limit to R-LANG-20. |
| 2026-12-03 | Added R-CHK-10: capitalized names in `type` bodies are types, so typos are E002 instead of new variants (a break taken in language version 1 while there are no users). |
| 2026-12-03 | Review of the spec against the code and tests: added R-CHK-11 to R-CHK-14 (duplicates, recursive types, `match` bindings and unreachable arms, prompt fields), all Built. |
| 2026-12-03 | Built `par for`: R-LANG-23 and R-RUN-8 added as Built, the §9 row retired with the decisions taken. |
| 2026-12-03 | Built agent memory: R-AGT-5 added as Built, the §9 row retired with the decisions taken. |
| 2026-12-03 | Built review edits: R-LANG-24 added as Built, answering the question left open for P-1, with the decisions taken. |
| 2026-12-03 | Built run-time enforcement for made-up capability kinds (security finding 8): R-TOOL-5 and R-CHK-15 added as Built, the §9 row retired with the decisions taken, §8 updated. |
| 2026-12-03 | Built journal encryption: R-RUN-9 added as Built, the §9 row retired with the decisions taken, key rotation added as Proposed, §8 updated. |
| 2026-12-03 | Built network scoping for TypeScript tools (security finding 9), with the same address rule for Python: R-TOOL-6 added as Built, the §9 row retired with the decisions taken, §8 updated; NFR-2 mentions the optional `cryptography` extra. |
| 2026-12-03 | Brought release status up to date (it still showed 0.9.0): current release 0.12.1; items released in 0.10.0, 0.11.0 and 0.12.0 marked Shipped with their release, from CHANGELOG.md. Only R-TOOL-6 (0.13.0, unreleased) stays Built. |
| 2026-12-03 | Built journal key rotation: R-RUN-10 added as Built, the §9 row retired with the decisions taken, §8 updated. |
| 2026-12-03 | Released 0.13.0: R-TOOL-6 and R-RUN-10, and their §9 rows, marked Shipped 0.13.0; current release updated. |
| 2026-12-03 | Security review of 2026-12-03: its fixes (findings 10–16) added to §9 as Proposed. |
| 2026-12-03 | Built the review's fixes: R-TOOL-7 and R-RUN-11 added as Built, the §9 row retired. |
| 2026-12-03 | Narrowed security limits 5 and 7: R-SRV-8 (approver view) and R-SRV-9 (body-signed hooks run a body once) added as Built; §8 updated. |
| 2026-12-03 | Narrowed security limits 3 and 8: R-TOOL-8 (scoped `shell`; E063 no longer applies to `net` and `shell`) and R-SRV-10 (generated admin token in a file) added as Built; §8 updated. |
| 2026-12-03 | Released 0.14.0: R-TOOL-7, R-TOOL-8, R-RUN-11 and R-SRV-8 to R-SRV-10, and the §9 row for the review's fixes, marked Shipped 0.14.0; current release updated. |
| 2026-12-03 | NFR-7: the license changes from MIT to Apache 2.0, starting with 0.14.0. |
| 2026-12-04 | Added proposals P-6 to P-11 (per-agent model settings and providers, agents and flows as tools, thread memory, waiting for input/events/time and cancelling, tests and evals, prompt authoring), with sketches in §9, from a review of what agentic flows need beyond Python or LangGraph. |
| 2026-12-04 | Built P-6: R-AGT-6 to R-AGT-8 and R-CHK-16 added as Built, the P-6 sketch replaced by the decisions taken. |
| 2026-12-04 | Added R-LANG-25 (a `ganymede.toml` with a UTF-8 BOM loads), Built. |
| 2026-12-04 | Built P-7: R-AGT-9 and R-AGT-10 added as Built, the P-7 sketch replaced by the decisions taken. |
| 2026-12-04 | Built P-8: R-AGT-11, R-RUN-12, R-CLI-5, R-SRV-11 and R-PY-6 added as Built, the P-8 sketch replaced by the decisions taken (no thread locking: runs see a snapshot). Thread expiry and per-thread state added to §9 as proposals. |
| 2026-12-04 | Built P-9: R-LANG-26, R-CHK-17, R-RUN-13, R-CLI-6, R-SRV-12 and R-PY-7 added as Built, the P-9 sketch replaced by the decisions taken (events are declared; journal format 3; cooperative cancel). Webhooks that send events added to §9 as a proposal; §8 updated. |
| 2026-12-04 | Built P-10: R-LANG-27, R-CHK-18, R-AGT-12, R-CLI-7 and R-PY-8 added as Built, R-CLI-1 updated, the P-10 sketch replaced by the decisions taken (people and events mocked with `mock`; reachability checked; scorers are flows). A Python testing helper and richer scorers added to §9 as proposals. |
| 2026-12-04 | Built P-11: R-LANG-28, R-CHK-19 and R-CLI-8 added as Built, the P-11 sketch replaced by the decisions taken (`file` and `end` are not keywords; `{if}` takes only a `Bool`; `{{` escapes). Matching on variants in templates added to §9 as a proposal. The proposal-sketch introduction now says P-6 to P-11 are all built. |
| 2026-12-04 | Built thread expiry: R-RUN-14, R-CLI-9 and R-PY-9 added as Built, the §9 row retired with the decisions taken (whole threads go when idle; waiting runs keep them). |
| 2026-12-04 | Built webhooks that send events: R-SRV-13 added as Built, the §9 row retired with the decisions taken (`event` on a hook; the body names the run; `flow` narrows it). |
| 2026-12-04 | Built matching on variants in prompt templates: R-LANG-29 and R-CHK-20 added as Built, the §9 row retired with the decisions taken (`{if x == v}` and `{else if}` rather than `{match}`; E098 is an error). |
| 2026-12-04 | Built the Python testing helper: R-PY-10 added as Built, the §9 row retired with the decisions taken (`app.tester()`; mocks checked when called). |
| 2026-12-04 | Built several scorers and repeated runs for evals: R-CLI-10 and R-PY-11 added as Built, the §9 row retired with the decisions taken (scores named by scorer; spread per case; old baselines load). |
| 2026-12-04 | Added the P-12 sketch (typed state per thread), replacing the §9 row for typed key-value state per thread. Four open questions. |
| 2026-12-04 | Built P-12: R-LANG-30, R-CHK-21, R-RUN-15, R-CLI-11, R-SRV-14 and R-PY-12 added as Built, the P-12 sketch replaced by the decisions taken (live journaled reads; whole-value writes; a value that no longer fits stops the run; set from outside, checked; journal format 4). |
| 2026-12-04 | Built a standard library of pure helpers: R-LANG-31 and R-CHK-22 added as Built, the §9 gap retired with the decisions taken (parsing returns `number(T) \| not_a_number`; `list.min`/`max` take a fallback; helpers are total). |
| 2026-12-04 | Built approval of single tool calls: R-LANG-32 and R-AGT-13 added as Built, the §9 gap retired with the decisions taken (`approval` on the tool; a rejection goes back to the model; agents only). |
| 2026-12-04 | Built `Option` and `Map` types: R-LANG-33, R-LANG-34, R-CHK-23 and R-AGT-14 added as Built, the §9 gap retired with the decisions taken (`T?` is `T | none`; optional fields may be left out in JSON only; `[Text: T]` maps; plain values in unions). |
| 2026-12-04 | Built MCP tools: R-TOOL-9 and R-CHK-24 added as Built, the §9 gap retired with the decisions taken (typed declarations; servers declared and checked statically, W008; stdio and HTTP, one server per run); §8 updated. |
| 2026-12-04 | Built the smaller gaps of §9: namespaced imports (R-LANG-35), image and document inputs (R-LANG-36, R-CHK-25, R-AGT-15), streaming (R-AGT-16, R-RUN-17, R-CLI-12, R-SRV-15, R-PY-13), OpenTelemetry traces (R-RUN-18) and a PostgreSQL journal (R-RUN-16), added as Built, with the decisions taken (an optional `as`; built-in `Image` and `Document`; events plus model text on the CLI, SSE and Python; a standard-library OTLP exporter; an optional psycopg extra); R-RUN-1 and NFR-2 updated. |
| 2026-12-04 | Released 0.15.0: every Built item in §5 and §9 marked Shipped 0.15.0; current release updated. The rows added for the smaller gaps of §9 got their missing status column. |
| 2026-12-05 | Added R-LANG-37 (`fail` takes any Text), Built. `gmd run --no-journal` now reports a run that has to wait as failed instead of leaving it suspended in a journal that is gone. |
| 2026-12-05 | Added §5.11 Trying it out: the example gallery (R-TRY-1), the browser playground (R-TRY-2) and the README recording (R-TRY-3), Built, toward G6. |
| 2026-12-05 | Released 1.0.0: R-LANG-37 and R-TRY-1 to R-TRY-3 marked Shipped 1.0.0; current release updated. From 1.0 the Python API only grows until 2.0 (NFR-3, python-api.md). |
| 2026-12-05 | Released 1.0.1, a maintenance release with no requirement changes: current release updated. |
| 2026-12-06 | Released 1.0.2, a maintenance release with no requirement changes: current release updated. |
| 2026-12-08 | Built `gmd generate` (experimental): R-CLI-13 added as Built, with the decisions taken (a TOML spec; authority and tools rendered, never generated; the generator is itself a `.gmd` project; the plan is approved first; a bounded repair loop on stable diagnostic codes; nothing written unless verified; empty folders only; no new diagnostic codes or keywords). Regenerating into an existing project, tool bodies and a saved plan to re-render without a model are not built. |
| 2026-12-08 | Released 1.2.0: R-CLI-13 and R-TRY-4 marked Shipped 1.2.0; current release updated. 1.1.0 (2026-12-07), whose PRD update had been missed, is recorded now: the TinyDB journal and the journal interface in R-RUN-16 and R-CLI-12 are marked Shipped 1.1.0. |
| 2026-12-08 | Added R-TRY-4 as Built: the README's second recording, of `gmd generate`; `docs/demo/record.py` now makes either (`demo`, `generate`). |
| 2026-12-07 | The journal became an interface (`JournalStore`) with SQLite, PostgreSQL, TinyDB and in-memory backends (R-RUN-1, R-RUN-16, R-CLI-12, R-PY-13, NFR-2). Nothing was removed; the tool-code folder scan no longer reaches above the project (see CHANGELOG). |
| 2026-12-09 | Added R-TRY-5 (an agent guide, `llms.txt` and `llms-full.txt`), Built. |
| 2026-12-09 | Added R-AGT-17 (local models: `key_env` may be left out for an OpenAI-compatible provider with a `base_url`), Built. R-AGT-7 is unchanged for every other provider. |
| 2026-12-09 | Added R-CLI-14 (`gmd mcp`) and R-PY-14 (`Project.flow_schemas()`), Built, with the decisions taken (a separate command rather than a `serve` flag; stdio only; no approval tools for the client; calls are synchronous and a run that waits comes back suspended). Serving over HTTP and streaming to the client are not built. |
| 2026-12-09 | Released 1.3.1: R-TRY-5, R-AGT-17, R-CLI-14 and R-PY-14 marked Shipped 1.3.1; current release updated. (1.3.0 was never tagged; its changes went out in 1.3.1.) |
| 2026-12-10 | Added R-SRV-16 (notifications), R-SRV-17 (approval page), R-CLI-15 (`gmd runs --summary`) and R-SRV-18 (SIGTERM and deployment files), Built in 1.4.0. |
| 2026-12-10 | Extended R-CLI-13 with `gmd generate --add` (flows added to an existing project in files of their own, never overwriting), Built in 1.4.0; the "empty folders only" limit of 2026-12-08 is lifted for it. |
| 2026-12-10 | Released 1.4.0: R-SRV-16, R-SRV-17, R-SRV-18 and R-CLI-15 marked Shipped 1.4.0, and `--add` of R-CLI-13; current release updated. |
| 2026-12-10 | Added R-RUN-19 (run ownership and leases, journal format 5), Built: several servers on one journal could each resume the same run, and one starting or stopping marked the others' runs interrupted. |
| 2026-12-10 | Released 1.5.0: R-RUN-19 marked Shipped 1.5.0 (journal format 5); current release updated. The packages are now classified Beta rather than Production/Stable. |
| 2026-12-11 | Added R-TRY-6 (a Claude Code plugin with a guided `new-project` skill), Built, toward onboarding a community of users and contributors; extended R-CLI-13 with `gmd generate --brief`, Built, which the skill needs to write the draft itself. The README's "a project in a minute" section shows the plugin in a recording (`docs/demo/record.py plugin`). |
| 2026-12-11 | Released 1.6.0: R-TRY-6 (the Claude Code plugin) and `--brief` of R-CLI-13 marked Shipped 1.6.0; current release updated. |
| 2026-12-11 | Added R-TRY-7 (a fake Ollama server for checking an install without a model), Built. |
| 2026-12-11 | Released 1.6.1: R-TRY-7 (the fake Ollama server) marked Shipped 1.6.1; current release updated. |
| 2026-12-11 | Changed R-TRY-2 (the playground guides a first visit: run it, break it, test it, and `#slug` links to an example) and R-TRY-3 (the README leads with the one-minute start and the three recordings, then the reference), both Built; runs in the playground, broken since 1.5.0 by the lease heartbeat's thread, work again. |
| 2026-12-11 | Released 1.6.2: the guided playground and example links of R-TRY-2 and the README order of R-TRY-3 marked Shipped 1.6.2; current release updated. |
| 2026-12-11 | Changed R-AGT-1: an answer cut off at `max_tokens` is reported as cut off (to the model and in the run's error), found by testing the retry path with a real model. Built. |
| 2026-12-11 | Released 1.6.3: the cut-off reporting of R-AGT-1 marked Shipped 1.6.3; current release updated. |
| 2026-12-13 | Changed NG4: a commercial hosted service, if one is ever offered, is a separate product that the open packages never depend on; added [MONETIZATION.md](MONETIZATION.md) as a proposed strategy. |
| 2026-12-13 | Released 1.6.4: no requirement changes; current release updated. |
| 2026-12-14 | Added the P-13 sketch (earning guarantees: a flow maturity score, playground quests and public challenges) to §9 as Proposed. Five open questions. |
| 2026-12-14 | Built `match` arm coverage in `gmd test` (P-13 open question 3): R-CLI-16 added as Built. |
| 2026-12-14 | Released 1.6.5: R-CLI-16 (`match` arm coverage in `gmd test`) marked Shipped 1.6.5; current release updated. |
| 2026-12-14 | Released 1.6.6: no requirement changes; current release updated. |
| 2026-12-14 | Built `run.id()` so a run can be found again by an outside system's callback (the first step towards taking payments in a flow): R-LANG-38 added as Built. |
| 2026-12-14 | Built Stripe-signed webhooks, so a checkout's callback reaches its run with no relay: R-SRV-19 added as Built. |

| 2026-12-14 | Built shown values on event waits, so a run can hand out its BUY link while it waits for the payment: R-LANG-39 added as Built. |
| 2026-12-14 | Added the `checkout` example (a Stripe BUY link using R-LANG-38, R-LANG-39 and R-SRV-19) to R-TRY-1's gallery. |
| 2026-12-15 | Released 1.6.7: R-LANG-38 (`run.id()`), R-LANG-39 (a value shown while waiting for an event), R-SRV-19 (Stripe-signed hooks) and the `checkout` example in R-TRY-1 marked Shipped 1.6.7; current release updated. |
| 2026-12-15 | Built failing tool mocks (`fail tool_error(...)` in a tool's mock, `ToolFailure` for `FlowTester`), so tests can cover timeouts and rate limits, and documented `calls(NAME)` in a mock for answers by call number (fail, then succeed on retry): R-LANG-27 and R-PY-10 extended, E102 added. Recording and replaying real tool responses stays out of scope: it can be done outside ganymede-flow. |
| 2026-12-15 | Released 1.6.8: failing tool mocks (`fail tool_error(...)`, `ToolFailure`) and `calls(NAME)` in mocks, in R-LANG-27 and R-PY-10, marked Shipped 1.6.8; current release updated. |
| 2026-12-16 | Added the P-14 sketch (the worst case as a function of input size, and budgets that scale with the input) to §9 as Proposed. Four open questions. |
| 2026-12-16 | Built step 1 of P-14 (the worst case as a formula in input sizes in `gmd estimate`): R-BUD-6 added as Built. Time is left as a number at each `max`. |
| 2026-12-16 | Released 1.6.9: R-BUD-6 (the worst case as a formula in input sizes) marked Shipped 1.6.9; current release updated. |
| 2026-12-16 | Added to 1.6.9 before its tag: R-CLI-17 (`gmd run "@FILE"` arguments) and the `refund-batch` example in R-TRY-1, both Shipped 1.6.9. |
| 2026-12-16 | Changed R-TRY-3: the README's why section ends with a comparison matrix drawn from comparison.md; Shipped 1.6.9 with the rest of that release. |
| 2026-12-16 | Changed R-TRY-3: the README's recordings of check, estimate, run and resume now show the refund-batch example in two clips, replacing the single-ticket demo; Shipped 1.6.9. |
| 2026-12-16 | Built step 2 of P-14 (budgets that grow with the input, `within { calls: 1 + 2 * len(tickets) }`): R-BUD-7 added as Built, E103 added, open question 3 answered (an addition within language 1). |
| 2026-12-16 | Changed R-BUD-7 before release: a list in a budget formula needs a `max` on its parameter (E103), and a length counts at most that at run time, so a caller cannot raise a flow's budget with a longer list. |
| 2026-12-16 | Released 1.7.0: R-BUD-7 (budgets that grow with the input) marked Shipped 1.7.0, and P-14 step 2 with it; current release updated. |
| 2026-12-16 | Released 1.7.1: 1.7.0 was tagged but never published, so R-BUD-7 and P-14 step 2 are marked Shipped 1.7.1; current release updated. |
| 2026-12-16 | Released 1.7.2: the same code as 1.7.1, released from `main` (1.7.1 was published from a branch); current release updated. No requirement changes. |
| 2026-12-17 | Built P-15 (partial results from `on_exceed`): R-LANG-40 and R-CHK-26 added as Built, W009 added, the §9 row retired with the decisions taken. |
| 2026-12-17 | Released 1.8.0: R-LANG-40 and R-CHK-26 (`partial(T)` and W009) marked Shipped 1.8.0, and P-15 with them; current release updated. |
| 2026-12-20 | Released 1.8.1: a new use-case page on the site (`chat-satisfaction.html`); current release updated. No requirement changes. |
| 2026-12-22 | Added R-TRY-8 (the starter project shows a dollar worst case, passing tests and mistakes to catch; new manifests come with dated list prices), Built. |
| 2026-12-22 | Changed the product's one-line pitch (§2), R-TRY-3 (a short README with one pitch; the feature list and command reference move to `docs/features.md` and `docs/cli.md`) and R-TRY-4 (the `gmd generate` recording moves to generate.md), Built. |
| 2026-12-22 | Changed R-TRY-2: the playground estimates a flow, opens on the refund batch with a mistake about authority to make, and its links have a preview, Built. |
| 2026-12-22 | Changed R-TRY-6: the plugin asks for approval of a plain label instead of a spec, writes and tries the tools' code, and has a second skill, `change`, Built; its recording shows that. A mock of a tool that returns `Unit` may be an empty block (E068 no longer applies to it), Built. |
| 2026-12-22 | Added the `rattle-prover` example to R-TRY-1, Built as a draft: Rattle stays a separate program that a flow drives through a tool, with no new host language, because a Rattle library called from another language has to be built without proofs and Rattle runs only on x86-64 Linux. |
| 2026-12-22 | Released 1.8.2: R-TRY-8, the new parts of R-TRY-2, R-TRY-3, R-TRY-4 and R-TRY-6, and the draft `rattle-prover` example in R-TRY-1 marked Shipped 1.8.2; current release updated. |
| 2026-12-22 | Changed R-TRY-3: the README's comparison first covers the choice when an AI writes the workflow (a script, the Claude Agent SDK, n8n or ganymede-flow), and the matrix and comparison.md were checked again, Built. |
| 2026-12-22 | Added the `deep-agent` example to R-TRY-1, Built: Deep Agents connect through `gmd mcp` and LangChain's MCP support. A `langchain-ganymede` package waits until people use the example. |
| 2026-12-22 | Added LangGraph to the `deep-agent` example (R-TRY-1) and `docs/langgraph.md`, Built: the run is started in one step and the person asked in the next, because LangGraph reruns a step from its top after an interrupt; one step would start a second run. No engine change needed. |
| 2026-12-22 | Fixed R-LANG-22: a flow's own `Text` parameters skipped their limits at every entry point (Python API, `gmd run`, HTTP API, evals); they are now refused before the run starts, as the requirement says. |
| 2026-12-22 | Released 1.8.3: the new part of R-TRY-3 and the `deep-agent` example in R-TRY-1 marked Shipped 1.8.3, with the R-LANG-22 fix; current release updated. |
| 2026-12-25 | Added the P-16 sketch (evals you can gate on: cases matched by identity instead of line, a gate per scorer with a tolerance, scripted answers for people, events and tools) to §9 as Proposed. Four open questions. |
| 2026-12-25 | Built step 1 of P-16 (eval cases matched with a baseline by id or content, not by line): R-CLI-18 added as Built. |
| 2026-12-25 | Built step 2 of P-16 (`gmd eval --max-drop`, a gate per scorer with a tolerance): R-CLI-19 added as Built. It stays opt-in; open question 1 is left open. |
