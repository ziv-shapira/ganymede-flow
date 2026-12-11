---
name: new-project
description: Guide someone from an idea to a working ganymede-flow project. Ask a few plain questions, write the spec, then write the flows and tests yourself and have `gmd generate` check, test and budget-check them before anything is written. Finish with `gmd check`, `gmd test` and a run that needs no API key. Use when the user wants to start, try, scaffold or generate a ganymede-flow project or workflow, or asks how to get started with ganymede-flow or `gmd`.
---

# New ganymede-flow project, guided

The user should only have to say what they want. You choose everything else: the spec format, the language and the
commands. Show them two things before anything is written: the spec (what each flow may reach) and the plan.
Those two show what ganymede-flow is about, and their approval is what lets you write files.

You act as the model behind `gmd generate`. You write its answers (a plan and a draft) into a `--mock` script, and
`gmd generate` checks them exactly as it checks a model's answers. You don't need an API key, and nothing is
written unless the draft checks, its tests pass and it fits the budget.

Keep your messages short and plain. Never paste an API key into a file or a message.

## 1. Find `gmd`

Run `gmd --version`. If that fails, try `python -m ganymede_flow_cli --version`, and use whichever works as `GMD`
from now on. If neither works, ask before installing anything, then run `pip install ganymede-flow-cli`
(Python 3.12 or newer).

Then run `GMD generate --help` and check that it lists `--brief`. If it doesn't, the installed version is older
than 1.6.0, the first with `--brief`. Offer `pip install -U ganymede-flow-cli`. If the upgrade still has no `--brief`, stop and say that this skill
needs a newer ganymede-flow than the one released.

## 2. Ask, briefly

Ask what they want to build, unless they already said. Then ask only what you can't reasonably infer, in one
round if you can, using the AskUserQuestion tool where it is available, and offer a sensible default with each
question:

1. **What it does.** Get one or two sentences. Offer two or three examples if they have no idea, such as
   "triage support emails", "review a pull request" or "summarize a document and ask me before sending".
2. **What goes in and what comes out.** For example, a message in and a reply out.
3. **What outside systems it touches**, if any (an API, files, a program). Each becomes a tool, and the flow is
   granted only what it needs: a host for the network, a path pattern for files, a program name for a shell.
   "Nothing" is a good answer for a first project, because the flow then runs end to end with no code of yours.
4. **When a person should step in**, for example "before anything risky is sent". This becomes a
   `human.approve` step.
5. **A budget**, which is optional. Default to `calls = 10` and `time = "10min"`.

Don't ask about types, agents, tests or the language. Those are your job.

If the current folder has a `ganymede.toml`, ask whether to add the flows to that project (`--add`) or make a new
folder.

## 3. Write the spec, and show it

Write `<name>.toml` in the current folder. The format is in the `gmd generate` documentation
(docs/generate.md in the ganymede-flow repository). In short:

```toml
[project]
name = "review-bot"                      # letters, digits, spaces and . _ -
purpose = "One or two sentences."

[budget]                                 # optional; every flow must fit it
calls = 10
time = "10min"

[[tool]]                                 # one per outside system; leave out if there are none
name = "gh.pr_diff"                      # dotted names are fine
params = "repo: Text, pr: Int"           # built-in types only: Text Int Float Bool Unit, [T], T?, [K: V]
returns = "Text"
needs = ["net"]                          # kinds only, no scopes: fs.read, fs.write, net, shell, ...
idempotent = true                        # optional: safe to call twice
description = "Fetches a pull request's diff."

[[flow]]                                 # name, returns and steps are required
name = "review"                          # one word
params = "repo: Text, pr: Int"
returns = "Text"
steps = "Fetch the diff, rate its risk, and have a person approve a high risk; return the review."
authority = ['net("api.github.com")']    # what this flow may hand out, scoped as tightly as you can
```

Make at least one flow that calls no tool (a "pure" flow, for example one that takes the text directly), so step
7 can run it end to end. A flow that uses tools can call the pure one.

Show the spec, and say in a sentence or two what each flow may reach and that the model can't widen it. Ask
them to confirm or change it. If they ask for changes, edit the spec and show it again.

## 4. Get the brief

Run this, where `PATH` is the folder for the new project (default: the project name with spaces as `-`; with
`--add`, the project folder):

```
GMD generate SPEC PATH --brief          # add --add when adding to a project
```

It checks the spec and its tools and authority, then prints three things: the spec as the model sees it, the
fixed `tools.gmd`, and the language guide. Read all of it. Write `.gmd` only as the guide shows it. If the command
reports problems with the spec, fix the spec, tell the user what you changed, and run it again.

## 5. Plan, and get approval

Write a plan: one sentence of summary, then one item per type, agent, flow and test (a `note` for anything you
had to decide that the spec left open). Show it as a short list and ask "Write this project?". Don't go on
without a yes. If they want changes, change the plan, or the spec and go back to step 4.

## 6. Write the draft, and let `gmd generate` check it

Write two files in a temporary folder of your own. Don't put them in `PATH`, which must stay empty, and don't put
them in the user's project:

- `main.gmd`: the types, agents, flows and tests. Every flow in the spec must have exactly the spec's signature
  and, when it has authority, `grants <flow>_authority`. Every flow needs at least one `test`, and each test
  mocks every agent, tool and `human.*` call it can reach. Don't write `import`, `tool` or `caps`.
- `mock.json`: an object mapping each agent to a list of answers that fit its return type, so the project runs
  with `--mock mock.json`. Script exactly the agents in `main.gmd`.

Then build the script with Python, so the escaping is right. Use the same Python that runs `gmd`:

```
python -c "import json,pathlib,sys; d=pathlib.Path(sys.argv[1]); plan=json.loads((d/'plan.json').read_text(encoding='utf-8')); draft={'source':(d/'main.gmd').read_text(encoding='utf-8'),'mock_json':(d/'mock.json').read_text(encoding='utf-8')}; (d/'script.json').write_text(json.dumps({'plan_project':[plan],'write_draft':[draft]}),encoding='utf-8')" TMPDIR
```

Here `plan.json` holds the approved plan as `{"summary": ..., "items": [{"kind", "name", "summary"}, ...]}`. Then
run:

```
GMD generate SPEC PATH --mock TMPDIR/script.json --yes --max-attempts 0
```

`--yes` is right here only because the user already approved the plan in step 5. `--max-attempts 0` means a
draft with problems is not sent back for repair: the command lists every problem (diagnostic codes included) and
writes nothing. Fix exactly what the problems say in `main.gmd` or `mock.json`, rebuild the script, and run it
again. Don't bother the user with these rounds unless you are still stuck after five. In that case, show the
remaining problems and ask how to go on.

Delete the temporary folder once the project is written.

## 7. Show it working

In the new project folder, run each command and show its key lines:

```
GMD check
GMD test
GMD run src/main.gmd FLOW "an example input" --mock mock.json --yes
```

Pick a pure flow for the run, with an input that matches what the user described. Tools in `tools/` are stubs
that raise `NotImplementedError`, so a flow that calls one fails until its body is written. Say so rather than
running it. When adding with `--add`, the source file is `src/<name>.gmd` and the mock is `<name>.mock.json`.

## 8. Wrap up

In a few lines, say:

- what was made, and where (the folder, `src/main.gmd`, `mock.json`, tool stubs in `tools/`),
- what to write next: the bodies of the tool stubs, if any,
- how to run it with a real model: set `ANTHROPIC_API_KEY` and drop `--mock mock.json`,
- that `gmd generate` is experimental, so they should read `src/main.gmd` before relying on it. The project is
  theirs to edit, and `gmd check` and `gmd test` keep it honest.

Offer one next step that fits what they built: write a tool body, add a flow, or `GMD estimate src/main.gmd FLOW`
to see its worst case.
