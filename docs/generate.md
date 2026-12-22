# `gmd generate` (experimental)

`gmd generate SPEC [PATH]` builds a ganymede-flow project from a spec: a short TOML file that says what the
project is for, which flows it has, and which tools those flows may use. The project it writes already passes
`gmd check` and `gmd test`, and its flows fit the budget the spec gives.

**It is experimental.** The spec format, the plan and the prompts may change in any minor release, and the
compatibility promises in [language.md](language.md#versioning) and [python-api.md](python-api.md) do not cover
them. The projects it writes are ordinary ganymede-flow projects: once written, they are yours.

```sh
gmd generate review-bot.toml                 # writes ./review-bot, after you approve the plan
gmd generate review-bot.toml out --yes       # approve without asking
gmd generate review-bot.toml out --mock script.json --yes     # no API key: scripted model answers
gmd generate review-bot.toml --add           # add its flows to the project in this folder
gmd generate review-bot.toml --brief         # print what the model is given, and stop
```

In Claude Code, the `ganymede-flow` plugin does all of this for you: `/ganymede-flow:new-project` asks what you
want, writes the spec, and writes the draft itself (see [Writing the answers yourself](#writing-the-answers-yourself)).
Instead of the spec, you approve a short label: what the workflow can cost, what it can reach and when it asks you. Claude
then writes the tools' code and tries the ones that only read. `/ganymede-flow:change` changes a project you have, and
shows how its label changed.
Install it with `/plugin install ganymede-flow --marketplace ziv-shapira/ganymede-flow`.

![gmd generate reads a spec, shows the plan, and writes a project; gmd check and gmd test then pass on it, and gmd run runs its flow until the approval step](demo/generate.svg)

This recording uses scripted model answers; every `gmd` line is real output, made by
`python docs/demo/record.py generate`.

## The spec

```toml
[project]
name = "review-bot"
purpose = "Review a pull request's diff, rate its risk, and ask a person to approve the risky ones."

[budget]                       # optional: every flow must fit it, by `gmd estimate`
calls = 10
time = "5min"
cost = "$0.50"                 # checked when the project's models have prices; a new project's do

[[tool]]
name = "gh.comment"
params = "pr: Int, body: Text"
returns = "Unit"
needs = ["net"]                # the kinds of authority the tool uses; required, kinds only
idempotent = false
description = "Posts a comment on a pull request."

[[flow]]
name = "review"
params = "diff: Text"
returns = "Text"
steps = "Rate the diff's risk; a high risk waits for approval; return a short review."
authority = ["fs.read", 'net("api.github.com")']     # what the flow may hand out, scopes included
```

- `[project]` needs `name` (letters, digits, spaces and `. _ -`) and `purpose`.
- A `[[flow]]` needs `name` (one word), `returns` and `steps`; `params` is the parameter list as written in a
  `.gmd` file. The generated flow has exactly this signature. `authority` lists the capabilities the flow holds.
- A `[[tool]]` needs `name`, `returns` and `needs`. In this version a tool's types are limited to the built-in
  ones (`Text`, `Int`, `Float`, `Bool`, `Unit`, lists, optionals and maps of them).
- Every problem in a spec is reported at once, and unknown sections and keys are errors.

## What is written, and by whom

| Written by `gmd generate`, the same every time | Written by the model |
|---|---|
| `ganymede.toml` | the types, agents and flows in `src/main.gmd` |
| `src/tools.gmd`: every `tool` and a `caps` set per flow with `authority` | the `test` declarations in `src/main.gmd` |
| `tools/<tool>.py`: a stub that raises `NotImplementedError` | `mock.json`, the scripted answers for `gmd run --mock` |
| `README.md`, `.gitignore`, `generate.lock.json` | |

The model never writes authority. It cannot declare a `tool` or a `caps` set, so a flow can hold only what the
spec gave it: a draft that declares its own is sent back. The tool bodies are yours to write; they are stubs.

## How a draft is accepted

1. The spec's tools and authority must check on their own, before any model is asked anything.
2. The model proposes a plan (types, agents, flows, tests). It is shown to you, and nothing is written unless you
   approve it (`--yes` approves without asking; with no terminal and no `--yes` the command stops).
3. The model writes a draft. The draft is then verified:
   - the project checks with no errors,
   - every flow in the spec is declared with the spec's signature, and `grants` its authority set,
   - there is at least one `test`, every test passes, and every flow is called by some test,
   - `mock.json` is a JSON object that scripts exactly the agents the draft declares,
   - the worst case from `gmd estimate` fits the spec's `[budget]`.
4. A draft with problems goes back to the model with each problem as plain text, diagnostic codes included, up
   to `--max-attempts` times (default 4). If it still has problems, the command prints them and writes nothing.
5. Only a verified project is written, into a folder that does not exist or is empty (or, with `--add`, into an
   existing project: see below). Existing files are never overwritten.

`generate.lock.json` records the `ganymede-flow` version, the language version, a hash of the spec and the
approved plan.

## Adding to an existing project

`gmd generate SPEC [PATH] --add` adds the spec's flows to the project in `PATH` (the current folder if you leave it
out) instead of making a new one. Nothing that is already there is changed. The new files are named after the
spec's project name (`review-bot` becomes `review_bot`):

| File | Holds |
|---|---|
| `src/review_bot.gmd` | the flows, types, agents and tests the model wrote |
| `src/review_bot_tools.gmd` | the tools and the authority each flow holds (only if the spec has any) |
| `review_bot.mock.json` | scripted answers for `gmd run --mock review_bot.mock.json` |
| `tools/<tool>.py` | the tool stubs (and an empty `tools/__init__.py`, unless the project has one) |
| `generate.review_bot.lock.json` | what `generate.lock.json` records for a new project |

There is no new `ganymede.toml`, `.gitignore` or `README.md`: the project keeps its own. The draft is checked and
tested beside the project's own `ganymede.toml`, so its model aliases and prices apply. Before any model is asked,
the command stops if `PATH` has no `ganymede.toml`, if a file it would write is already there, or if the project
already has a flow with a name from the spec (so that `gmd run NAME` stays unambiguous). Rename the flow in the
spec, or the project name, and try again.

The new file is checked on its own: the model does not see the project's other files, so it cannot reuse their types
or call their flows. Import them yourself afterwards if you want that.

## The model

The generator is itself a small ganymede-flow project (agents with typed answers and call and time budgets);
`gmd generate` runs it with the same model access as `gmd run`: `ANTHROPIC_API_KEY`, or `--mock FILE`. A mock
script for it gives answers for the agents `plan_project`, `write_draft` and `repair_draft`; one script serves
the whole generation, so successive repairs take successive answers. It uses the default model of
`ganymede.toml`'s template (`claude-sonnet-5-5`), not the one of the project it writes.

## Writing the answers yourself

The model does not have to be the one `gmd generate` calls. Another model, such as Claude in Claude Code, or a
person, can write its answers, and `gmd generate` still checks them in exactly the same way:

1. `gmd generate SPEC PATH --brief` runs every check made before a model is asked (the spec, its tools and
   authority, and the target folder). It then prints what the model would be given: the spec as text, the fixed
   `tools.gmd` and the language guide, along with the shape of a `--mock` script. It calls no model and writes
   nothing.
2. Write a script with one `plan_project` answer (`{"summary", "items": [{"kind", "name", "summary"}]}`) and one
   `write_draft` answer (`{"source": <all of src/main.gmd>, "mock_json": <all of mock.json, as text>}`).
3. `gmd generate SPEC PATH --mock script.json --yes --max-attempts 0`. With no repairs allowed, a draft with
   problems is not sent back: every problem is printed, diagnostic codes included, and nothing is written. Fix
   them and run it again.

## Limits

- The same spec can give different projects. Keep the approved plan and `generate.lock.json` with the result.
- Tools are stubs, and the model does not write host code. (The Claude Code plugin does: once the project has passed
  its checks, Claude writes the tools' Python, which `gmd` runs in the sandbox but does not review.)
- There is no regeneration: it will not touch a file that already exists. `--add` puts new flows beside what is
  there; it does not change them.
- `mock.json` is checked for shape, not run, so its answers may not fit what a flow needs; `gmd run --mock`
  tells you.
