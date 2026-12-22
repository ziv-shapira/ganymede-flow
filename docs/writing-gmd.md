# Writing ganymede-flow (`.gmd`) with a coding agent

A short guide for AI coding agents (Claude Code, Cursor, Copilot and the like) that write `.gmd` files, and for the
people who work with them. `.gmd` is not in any model's training data in depth, so do not write it from habit:
write a little, run the checker, and fix what it reports. The full reference is
[language.md](language.md); this page is the part an agent needs on every task.

**To use it:** copy the block under [Drop-in instructions](#drop-in-instructions) into your project's `CLAUDE.md`
or `AGENTS.md`, or point your agent at <https://ziv-shapira.github.io/ganymede-flow/llms.txt>.

## Drop-in instructions

```markdown
## ganymede-flow (.gmd files)

This project's workflows are written in ganymede-flow, a typed language for LLM agent workflows. Do not guess
its syntax. It is not Python, TypeScript or YAML.

- Reference: https://github.com/ziv-shapira/ganymede-flow/blob/main/docs/language.md (agent guide:
  docs/writing-gmd.md, same repository). Look a construct up there before inventing one.
- After every change to a `.gmd` file, run `gmd check`. Fix every error it reports, one at a time, and run it
  again until it reports "0 errors". Match on the diagnostic code (E012, E013, ...), not on the message text.
- Then run `gmd test` (tests are `test "..." { ... }` blocks in the same files; they need no API key).
- Before anything that calls a real model, run `gmd estimate` and read the worst case. Do not raise a `within`
  budget to make a warning go away without asking.
- Never loosen a capability (`uses`, `grants`, `needs`) to silence E031..E034. Narrow what the caller passes, or
  ask.
- Put logic that does not belong in the language into a `tool` written in Python or TypeScript.
```

## The loop to follow

1. **Look at an example first.** [`examples/`](../examples) has complete projects (a PR reviewer, a research
   brief, a refund desk with approvals, invoice intake that waits for payment, a Stripe checkout). Copy their shape.
2. **Write the types and agents, then the flow.** Declare `type`s, then `agent`s with an output type, then the
   `flow` that calls them.
3. **`gmd check`.** It is the compiler. Every problem has a stable code, a location and a hint. Fix the first
   error, run it again: later errors are often the same mistake.
4. **`gmd test`.** Write at least one `test` per flow, mocking every agent, tool and person it can reach (E093
   lists what is missing).
5. **`gmd estimate`** shows the worst case in calls, tokens, time and cost, and, for a flow that loops over a list
   parameter, how it grows with that list's length (`calls 1 + 2·n`, `O(n)`). `gmd check` also warns (B001)
   when a flow's worst case can exceed its own `within`. A flow that walks a list can say its budget the same
   way, `within { calls: 1 + 2 * len(tickets) }` with `tickets: [Ticket] max 50`, so it does not need the
   budget of its largest input.
6. **`gmd run FILE FLOW ARGS --mock mock.json --yes`** replays a recorded model script with no API key.

Check one file with `gmd check src/main.gmd`, or the whole project with `gmd check`. The exit code is 1 if there is
any error and 0 otherwise (warnings do not fail it), so it is safe to loop on. If `gmd` is not found,
`python -m ganymede_flow_cli check` is the same command.

## The shape of a program

```
type Category = billing | bug | feature | other               // a union of variants (an enum)
type Ticket = { category: Category, urgency: routine | urgent, summary: Text max 280 }

tool fs.read(path: Text) -> Text
  needs [fs.read] idempotent = python "tools.fs:read"         // host code; `needs` names kinds, never scopes

agent classify(message: Text) -> Ticket
  model fast
  within { calls: 3 }
  { "Classify this customer message.\n\n{message}" }          // the prompt; {name} inserts a parameter

agent draft_reply(ticket: Ticket, message: Text) -> Text
  { "Write a short, friendly reply.\n\nTicket: {ticket}\n\nMessage:\n{message}" }

flow triage(message: Text) -> Text
  within { calls: 10, time: 5min }                            // hard limits: the run stops rather than exceed them
{
  let ticket = classify(message)
  if ticket.urgency == urgent {
    await human.approve(ticket)                               // suspends the run until a person decides
  }
  return draft_reply(ticket, message)
}

test "urgent tickets wait for approval" {
  mock classify(m) = { category: billing, urgency: urgent, summary: "Charged twice" }
  mock draft_reply(t, m) = "Sorry about that"
  mock human.approve(v) = approved
  expect triage("I was charged twice!") == "Sorry about that"
  expect calls(human.approve) == 1
}
```

A project is a folder with a `ganymede.toml` (`gmd new my-app` makes one with a working example) and `.gmd` files
under it. `gmd run src/main.gmd triage "text"` runs a flow.

## Things coding agents get wrong

Each of these is reported by the checker. The code is what to look up in the
[diagnostic table](language.md#diagnostic-codes).

| Mistake | What `gmd check` says | Do this instead |
|---|---|---|
| A `loop`, `for` or `par for` with no bound | E020 | Always write `max N`: `for t in tickets max 20 { ... }` |
| `match` that leaves a variant out | E013 | Cover every variant, or add `_ => ...` |
| `else if` in a flow (only prompts have it) | E000 | `else { if ... }`, or better a `match` |
| An `if` on something that is not a `Bool` | E069 | Compare first (`x == a`); use `match` to branch on variants |
| Mixing `Int` and `Float` (`x * 2` with a `Float x`) | E076, E073 | Write `2.0` beside a `Float`; convert with `math.to_float(n)` |
| `"count: " + n` | E076 | `+` joins only two `Text`s: `"count: " + text.of(n)` |
| Using a `Text?` where a `Text` goes | E012 | `match` it: `some(p) => ...`, `none => ...` |
| Lowercase type name (`type ticket = ...`), or a capitalised variant | E083, E002 | Types start with a capital, variants with a lowercase letter |
| A flow path that can end without `return` | E068 | End every path with `return` or `fail`; a loop never counts as ending |
| Reassigning a `let` | E015 | Declare it `let mut x = ...` |
| `let mut xs = []` and later appending a `Text` | E012 | Give the type: `let mut xs: [Text] = []` |
| An agent using a tool the agent has no authority for | E031 | Add the kind to the agent's `uses [...]`, or drop the tool |
| A flow calling an agent whose `uses` exceeds the flow's `grants` | E032 | Narrow the agent's `uses`, or widen `grants` only if you are meant to |
| A scope on a tool's `needs` (`needs [fs.write("src/**")]`) | E062 | Scopes go on the caller: `uses [fs.write("src/**")]` |
| A `{name}` in a prompt that is not a parameter | E050 | Add the parameter, or fix the spelling |
| A flow or agent that can call itself, even through `tools` | E066 | No recursion; restructure |
| A record literal that matches no declared type | E074 | Give exactly the fields of one record type; add `let x: T` if two match |
| `human.ask("...")` with no type for the answer | E089 | `let n: Int in 1..9 = human.ask("How many?")` |
| A budget formula on an agent or block, over a local list or one with no `max`, or for `time` (`within { calls: 2 * len(xs) }`) | E103 | Only a flow's own `calls`, `tokens` and `cost` may use `len(PARAM)` of its list parameters, declared `xs: [T] max N`; write a number elsewhere |
| A duration (`5min`) anywhere but a wait or a `within` | E090 | Durations are only for `time.sleep` and `event.wait`; budgets take `time: 5min` |
| Calling an agent or tool in a test without a `mock` | E093 | Mock every agent, tool, `human.*` and `event.wait` the test can reach |

Other points that are easy to miss:

- **Comments are `//` only.** Strings are one line; use `"""..."""` for a multi-line prompt, or
  `{ file "prompts/x.md" }`.
- **There are no `while` loops, no `else if` on `if` statements, no classes, no exceptions.** Use `loop max N`,
  nested `if` or `match`, `type`, and `try` (which gives `ok(v) | failed(Error)`).
- **Calls take exactly the declared arguments** (E014), all positional. A variant with a payload is written
  `rejected("why")`.
- **`import` brings in everything a file declares.** There is no selective import; use `import "x.gmd" as x`
  to prefix.
- **An agent's answer is validated against its return type** and retried when it does not fit. Give fields limits
  (`Text max 280`, `Int in 1..5`) and descriptions (`Text "One sentence"`) rather than asking for the format in
  the prompt.
- **A `memory N per thread` agent, or a `state ... per thread`, needs a thread** (`gmd run --thread ID`). A run
  started without one is refused.
- **Budgets do not stop at a lucky run.** `gmd estimate` counts every iteration up to `max N` and every retry.

## Quick reference

| To do this | Write this |
|---|---|
| Bind a name | `let x = e`, `let mut x = e`, `let x: T = e` |
| Branch on a `Bool` / a variant | `if e { ... } else { ... }` / `match e { a => ..., b(x) => ..., _ => ... }` |
| Repeat with a bound | `loop max N { ... }`, `for x in xs max N { ... }` |
| Run in parallel | `par { let a = f(x)  let b = g(x) }`, `par for x in xs max N { f(x) }` |
| Limit spend | `within { cost: $0.50, time: 5min, calls: 20, tokens: 60k }` on an agent, flow or block; `on_exceed { ... }` on a block, returning `partial(...)` from a flow declared `-> T | partial(T)` |
| Limit spend per item | `within { calls: 1 + 2 * len(tickets), cost: $0.02 + $0.04 * len(tickets) }` on a flow, over its own list parameters, each with a `max` (`tickets: [Ticket] max 50`) |
| Ask a person | `await human.approve(v)`, `await human.review(v)`, `human.ask("q")` |
| Wait for something | `event.wait("name", 48h)` (declare `event name: T`), `time.sleep(1h)` |
| Recover from a failure | `match try f(x) { ok(v) => ..., failed(e) => ... }` |
| Give an agent tools | `uses [fs.read] tools [fs.read, researcher]` |
| Remember across calls | `memory 10`, or `memory 10 per thread` |
| Fail the run | `fail "message"` |
| Helpers | `text.`, `list.`, `map.`, `math.` (see [Built-in helpers](language.md#built-in-helpers)) |

Keywords, which cannot be used as names:
`import as type caps tool agent flow needs idempotent approval uses tools model within grants let mut if else match
loop for in max par on_exceed return fail break await effect true false and or not try with matching min memory per
thread event state test mock real expect`.

## Diagnostic codes you will see most

`E` is an error (the program will not run), `W` a warning, `B` a budget warning. The meaning of every code is in
the [language reference](language.md#diagnostic-codes).

| Code | Usually means |
|---|---|
| E000 | Syntax error: look at the line it points to for unbalanced braces, an `else if`, or a keyword used as a name |
| E001 / E002 | Unknown name / unknown type (the message offers a "did you mean") |
| E012 | A value does not fit the type it is going into (argument, assignment, `return`) |
| E013 | A `match` does not cover every variant |
| E014 | Wrong number of arguments |
| E020 | Loop without `max N` |
| E031 to E034 | A capability is used that the caller was not granted |
| E068 | A flow can finish without `return` or `fail` |
| E093 | A test reaches something it does not mock |
| E103 | A budget formula (`2 * len(xs)`) of the wrong shape or in the wrong place |
| W001 | An agent's `uses` holds something none of its tools need (least privilege) |
| B001 | A flow's worst case can exceed its budget; for a formula budget, it names the list lengths where it can |

## For people setting this up

- Put the drop-in block in the file your agent reads (`CLAUDE.md`, `AGENTS.md`, `.cursor/rules`, and so on).
- Install the VS Code extension (see the [`gmd` command page](cli.md#editor-support)) so the agent's edits show
  diagnostics as you read them.
- Let the agent run `gmd check` and `gmd test` itself; they need no API key and change nothing. Keep `gmd run`
  without `--mock`, which calls a real model and spends money, for a person to start.
