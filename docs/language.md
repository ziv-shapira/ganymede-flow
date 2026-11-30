# The Ganymede language, version 1

This is the reference for `.gmd` files: what you can write, what the checker enforces, what happens at run
time, and every diagnostic code. The grammar itself is
[`ganymede_flow/ganymede.lark`](../ganymede_flow/ganymede.lark); where this page and the code disagree, that
is a bug in one of them, so please report it.

- [Versioning](#versioning)
- [Files and lexical structure](#files-and-lexical-structure)
- [Declarations](#declarations): `type`, `caps`, `tool`, `agent`, `flow`
- [Statements](#statements)
- [Expressions](#expressions)
- [Types](#types)
- [Capabilities](#capabilities)
- [Budgets](#budgets)
- [Run-time behaviour](#run-time-behaviour)
- [Diagnostic codes](#diagnostic-codes)
- [Known gaps](#known-gaps)

## Versioning

A project states the language version it is written in, in `ganymede.toml`:

```toml
[project]
name = "my-app"
language = "1"
```

- The version is a whole number written as a string. This page describes version `1`, the only one so far.
  `gmd new` writes it for you.
- A project without `language`, or a single `.gmd` file run with no `ganymede.toml`, is version `1`.
- `gmd` refuses to load a project whose version is newer than it supports, with a message that says which
  version it needs. It never guesses at syntax it does not know.

What a version promises:

- **Within a version, valid programs stay valid.** A later `gmd` may add warnings, new syntax, new budget
  keys or new built-ins, but a program that checks clean under version 1 keeps checking (warnings aside) and
  keeps meaning the same thing.
- **Anything that would break a valid program needs a new version.** Removing or renaming syntax, changing a
  type rule so that accepted code is rejected, or changing what a construct does at run time. A `gmd` that
  supports version 2 keeps supporting version 1 projects for at least one minor release after version 2
  ships, so projects can move when they choose.
- **Diagnostic codes are stable.** A code keeps its meaning; a retired code is never reused. Message text and
  `help` wording may improve at any time, so match on codes, not text.
- **Journals are out of scope here.** Whether a run started on one `gmd` resumes on another is a property of
  the journal format, which is versioned separately.

## Files and lexical structure

- Source files end in `.gmd` and are UTF-8. A project is every `.gmd` file under the folder that holds
  `ganymede.toml` (skipping `.ganymede/`, `.git/`, `node_modules/` and `__pycache__/`). Each file is checked
  on its own: declarations are not shared between files.
- Whitespace is insignificant. `// comments` run to the end of the line. There are no block comments.
- **Names** are letters, digits and `_`, not starting with a digit, and may be dotted: `plan`, `fs.read`,
  `human.approve`, `ticket.urgency`. A dot inside a name is either part of a declared name (`tool fs.read`) or
  field access on a variable (`plan.risk`); see [Expressions](#expressions).
- **Strings** are double-quoted with JSON escapes (`\n`, `\"`, `\\`, `é`).
- **Numbers** are `12` or `1.5`. **Quantities**, used only in budgets, are `$0.50` or a number with a unit
  (`30s`, `5min`, `60k`).
- **Keywords**: `type caps tool agent flow needs idempotent uses tools model within grants let mut if else
  match loop max par on_exceed return fail await effect`. Keywords cannot be used as names.

## Declarations

A file is a sequence of declarations, in any order. Tools, agents and flows share one namespace; types and
capability sets each have their own.

### `type`

```
type Category = billing | bug | feature | other          // a union of bare variants (an enum)
type Verdict  = approved | rejected(Text)                 // a variant may carry one payload type
type Ticket   = { category: Category, urgency: routine | urgent, summary: Text }   // a record
type Path     = Text                                      // an alias
type Steps    = [Text]                                    // a list
```

- A **union** is `A | B | ...`. Each alternative is a variant name, optionally with a payload `name(Type)`, or
  another type, whose variants are included (`type Outcome = Verdict | timeout`).
- A **record** is `{ field: Type, ... }`; a field's type may itself be an inline union.
- `[T]` is a list of `T`. There are no list literals yet; lists come from agents and tools.
- Variant names are global within a file: `urgent` means the same variant wherever it appears.

### `caps`

```
caps readonly = [fs.read]
caps editor   = [fs.read, fs.write("src/**")]
caps team     = editor                                    // a set may name another set
```

A named, reusable list of capabilities. See [Capabilities](#capabilities).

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
- `= python "module:function"` or `= ts "module:function"` names the host code. Python modules are found on the
  `[host] paths` from `ganymede.toml`; TypeScript needs Node 22.6 or newer.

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

- The body is a prompt string. `{name}` and `{name.field}` interpolate parameters; any other `{...}` that
  looks like a name is an error (E050).
- Optional clauses, in any order:
  - `uses CAPS`: the authority the agent holds.
  - `tools [a, b]`: the tools the model may call.
  - `model NAME`: a model alias (`fast`, `large`, `default`, or any alias in `[models]`) or a model id.
  - `within { ... }`: a budget.
- The grammar also accepts `= python "module:function"` in place of the prompt, for an agent written in host
  code. It is reserved: such an agent checks, but calling it fails at run time (see [Known gaps](#known-gaps)).
- The model's answer must match the return type. Invalid answers are retried (`[run] max_retries`) and then
  fail the run.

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
- `within { ... }` is a budget for the whole flow, including sub-flows.
- A flow may call agents, tools and other flows, but not itself, directly or indirectly (E066).

## Statements

| Statement | Meaning |
|---|---|
| `let x = e` / `let mut x = e` | Bind a name. Only `mut` bindings can be reassigned. |
| `x = e` | Reassign a `mut` binding; the new value must fit its type (E012, E015). |
| `if e { ... } else { ... }` | `else` is optional. |
| `match e { variant => stmt, variant(x) => stmt, _ => stmt }` | Must cover every variant, or have `_` (E013). `variant(x)` binds the payload. An arm body is one statement, often a block `{ ... }`. |
| `loop max N { ... }` | Runs the body at most `N` times. `max N` is required (E020). Leave early with `return` or `fail`. |
| `par { let a = e1  let b = e2 }` | Runs the bindings concurrently. |
| `within { budget } { ... } on_exceed { ... }` | A budget for a block, with an optional fallback. |
| `return e` | Ends the flow with a value that must fit its return type (E012). |
| `fail "message"` | Ends the run as failed. |
| `{ ... }` | A nested block, with its own scope. |
| `e` | An expression for its effect, e.g. `await human.approve(ticket)`. |

Bindings are block-scoped: a `let` inside `if`, `loop` or `match` is gone after it. Assignment changes the
binding where it was declared.

## Expressions

| Expression | Type |
|---|---|
| `"text"` | `Text` |
| `12`, `1.5` | `Int` (see [Known gaps](#known-gaps)) |
| `x`, `x.field.field` | the binding's type, then each field's |
| `urgent` (a bare variant name) | that variant |
| `f(a, b)` | the return type of the tool, agent or flow `f` |
| `await f(...)`, `effect f(...)` | the same as `f(...)` |
| `a == b`, `a != b` | `Bool` |

- Calls take exactly the declared number of arguments (E014), each of which must fit its parameter type
  (E012).
- `human.approve(value)` is the one built-in. It shows `value` to a person and continues if they approve; a
  rejection fails the run. Without a person available (`gmd serve`, or `gmd run` without a terminal), the run
  **suspends** and is resumed later with the decision.
- `await` and `effect` are optional markers that make a pause or side effect easy to spot. They do not change
  what the call does.
- Comparing values that can never be equal is a warning (W004), e.g. `ticket.urgency == urgnet`.

## Types

Ganymede checks types as **sets of possible variants**. A value of type `routine | urgent` is one of those two;
`Text` is the set `{Text}`.

- **Primitives**: `Text`, `Int`, `Float`, `Bool`, `Unit`.
- **Fitting**: a value fits a type when every variant it may have is in the type. `routine` fits
  `routine | urgent`; `routine | urgent` does not fit `urgent`. This is the rule behind E012 for arguments,
  assignments and `return`.
- **Narrowing** is done with `match`: inside `rejected(why) => ...`, `why` has the payload type. To pass on a
  value that may be one of several variants, `match` it first.
- **Aliases and nested unions** are expanded: with `type Verdict = approved | rejected(Text)` and
  `type Outcome = Verdict | timeout`, `Outcome` is `approved | rejected | timeout`.
- **Fields**: `x.f` is allowed when `x` has exactly one record type. An unknown field is E018.
- **Unknown names** in a type are E002, with a "did you mean" hint.
- **At run time**, agent answers and tool results are validated against the declared type, which is also sent
  to the model as a JSON Schema. Bare-variant unions are encoded as strings (`"urgent"`); unions with payloads
  as `{"variant": "rejected", "value": "..."}`.

## Capabilities

A capability is a dotted name with an optional scope: `fs`, `fs.write`, `fs.write("src/**")`, `net`.

- **Names nest by prefix**: `fs` covers `fs.read` and `fs.write`.
- **Scopes** are glob patterns on the tool's `path` argument. An unscoped grant covers any scope. A scoped
  grant covers only scopes that match its pattern, and never an unscoped need.
- **Scopes belong on grants, not on tools.** A tool says `needs [fs.write]`; its caller narrows it with
  `uses [fs.write("src/**")]` (E062).
- **A scope needs something to check against**: granting a scoped capability to a tool with no `path`
  parameter is an error, because the scope could never be enforced (E063).

Authority only shrinks as it is handed down. The checker proves, before anything runs, that:

| Rule | Code |
|---|---|
| Every tool an agent lists needs only kinds the agent's `uses` covers. | E031 |
| Every agent a flow calls has `uses` within the flow's `grants`. | E032 |
| Every sub-flow's `grants` are within the calling flow's `grants`. | E033 |
| Every tool a flow calls directly needs only kinds its `grants` cover. | E034 |

An agent that declares a capability none of its tools use gets a least-privilege warning (W001).

At run time, each tool runs in a separate worker process with a clean environment, limited to the
capabilities its caller holds, with scopes checked against the actual `path` argument.

## Budgets

`within { key: value, ... }` may appear on an agent, a flow, or a block.

| Key | Value | Meaning |
|---|---|---|
| `cost` | `$0.50` | US dollars of model usage. Needs `[prices]` for each model in `ganymede.toml` (B002); prices are never guessed. |
| `time` | `500ms`, `30s`, `5min`, `2h` | Active time in model and tool calls. Time spent waiting for a person does not count. |
| `calls` | `20` | Model calls. |
| `tokens` | `60000`, `60k`, `1.5m` | Input plus output tokens. |

- An unknown key is E060; a malformed value is E064.
- **Enforcement**: no model call starts if its worst case (estimated input plus the full output allowance)
  could push an enclosing budget past a limit. Actual usage is recorded after each call.
- **Breaches**: without `on_exceed`, a breach ends the run. A block's `on_exceed` catches a breach of its own
  budget or of any budget opened inside it, never of an enclosing one.
- `gmd check` warns when a flow's worst case can exceed its budget (B001). `gmd estimate` shows the full
  breakdown.

## Run-time behaviour

- **A flow's result** is the value of the `return` it reaches. `fail`, a rejected `human.approve`, an invalid
  agent answer after retries, a tool error or a budget breach fail the run.
- **`loop max N`** runs its body up to `N` times. Falling out of the loop continues with the next statement.
- **`par`** runs every binding to completion, or until it suspends or fails, before continuing. If several
  fail, the lowest-numbered branch's error is the one reported, so the outcome never depends on timing.
  Branches read the enclosing scope and cannot see each other's results.
- **Journaling**: every model call, tool call and human decision is recorded. On resume, recorded steps are
  replayed rather than re-run, so a flow must not depend on anything outside those steps.

## Diagnostic codes

`E` codes are errors (the program will not run), `W` codes are warnings, and `B` codes are budget warnings
from `gmd check`. Codes are stable; see [Versioning](#versioning).

| Code | Meaning |
|---|---|
| E000 | Syntax error. |
| E001 | Unknown name: variable, function, tool or variant. |
| E002 | Unknown type. |
| E003 | Duplicate declaration (type, capability set, or tool/agent/flow). |
| E004 | Unknown capability set. |
| E005 | A capability set refers to itself. |
| E012 | Type mismatch in an argument, assignment or `return`. |
| E013 | `match` does not cover every variant, and has no `_` arm. |
| E014 | Wrong number of arguments. |
| E015 | Assignment to a binding not declared `mut`. |
| E017 | A `match` arm names a variant the value can never be. |
| E018 | Unknown record field. |
| E020 | `loop` without `max N`. |
| E031 | A tool needs a capability its agent's `uses` does not cover. |
| E032 | An agent needs a capability the flow does not grant. |
| E033 | A sub-flow needs a capability the calling flow does not grant. |
| E034 | A tool called from a flow needs a capability the flow does not grant. |
| E050 | A prompt interpolates a name that is not a parameter. |
| E060 | Unknown budget key. |
| E061 | Unknown host language (use `python` or `ts`). |
| E062 | A tool's `needs` carries a scope. |
| E063 | A scoped grant covers a tool with no `path` parameter. |
| E064 | Malformed budget value. |
| E066 | A flow calls itself, directly or through other flows. |
| W001 | An agent declares a capability none of its tools need. |
| W004 | A comparison that can never be true. |
| B001 | A flow's worst case can exceed its budget. |
| B002 | A `cost` budget is declared but a model has no price. |

## Known gaps

These are things version 1 accepts but does not check yet. Closing one may add a warning, or, if it would
reject programs that are valid today, wait for a new version.

- **Falling off the end of a flow.** A flow that ends without `return` produces no value, whatever its
  declared return type. Add a `return` or `fail` on every path, as in the examples.
- **Number literals are typed `Int`**, including `1.5`. There is no way to write a `Float` literal.
- **There are no `true` / `false` literals.** `Bool` values come from `==` and `!=`, agents and tools.
- **`if` does not require a `Bool`.** Any value is accepted as a condition.
- **No list literals or list operations.** Lists can be passed along but not built or indexed.
- **Host agents are not implemented.** `agent x(...) -> T = python "m:f"` parses and checks, but calling it
  fails at run time.
- **Files are checked one at a time.** There are no imports, so each file declares what it uses.
