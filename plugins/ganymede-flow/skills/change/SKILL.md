---
name: change
description: Change, extend, explain or fix an existing ganymede-flow project (a folder with ganymede.toml and .gmd files), with no need to know the language. Make the change, have `gmd` check and test it, and show in plain words what changed in what the workflow can cost, reach and do without asking. Use when the user wants a flow to do something different, asks what a flow does or may do, or says that a run failed, stopped or gave a wrong result.
---

# Change a ganymede-flow project

The user says what should be different. You change the code, and `gmd` checks it. They never need to read `.gmd`. What they
do need to see is how the **label** changes: what the workflow can cost, what it can reach, and when it asks them.
Permissions tend to grow unnoticed; here they never do.

Keep your messages short and plain. Never paste an API key into a file or a message.

## 1. Find `gmd`

Run `gmd --version`. If that fails, try `python -m ganymede_flow_cli --version`, and use whichever works as `GMD`
from now on. If neither works, ask before installing anything, then run `pip install ganymede-flow-cli`
(Python 3.12 or newer).

Then run `GMD generate --help` and check that it lists `--brief`. If it doesn't, the installed version is older
than 1.6.0, the first with `--brief`. Offer `pip install -U ganymede-flow-cli`. If the upgrade still has no `--brief`, stop and say that this skill
needs a newer ganymede-flow than the one released.

## 2. Know where you start

Find the project: the nearest folder with a `ganymede.toml`. If there is none, offer the `new-project` skill instead. Read
`ganymede.toml`, the `.gmd` files and the tools they use. Then run, in the project folder:

```
GMD check
GMD test
GMD estimate FILE FLOW
```

Write down the label of each flow the change may touch:

```
issue-digest: summarizes a repository's newest issues and saves the digest
  Costs at most   $0.02 a run (worst case, from gmd estimate)
  Can reach       api.github.com; may write files in out/
  Asks you        before saving the digest
  Tried for real  reading issues: yes. Saving the digest: not yet
```

- **Costs at most** is the `total` cost `GMD estimate` printed, never a number of your own.
- **Can reach** is everything the flow `grants`, with each `caps` set written out, in plain words. These are limits:
  each tool call is held to them while it runs, so a tool that reaches for anything else fails. `GMD check` proves only that
  no agent or flow passes on more than it holds: it does not read the tool code, so read there which hosts, files and
  programs each tool uses, and compare. Say so on the label where the limit is weaker: a program a tool starts, and an
  MCP server (W008), can do whatever they like, and a made-up kind with no `[capabilities]` entry (W006) is not enforced.
- **Asks you** is every `human.*` step and every tool marked `approval`, and what comes after it.

If check or test already fails, say so before you change anything.

**If they only asked what it does**, show the label, describe the steps in plain words, and stop here.

## 3. If a run went wrong

```
GMD runs
GMD show RUN_ID
```

Find the step that failed and why, and say it in a sentence before you fix anything. Runs hold real data, such as customers'
messages: quote only what you need. Then fix the cause:

- **A tool failed**: fix its code in `tools/`.
- **"this tool call holds net only for ..."**, or the like: the limit did its job. Fix the code, or ask for a wider label.
- **A budget was reached**: find out what used it up. Raising the budget changes the label.
- **An answer did not fit its type**: make the prompt clearer or the type fit what is really needed.

Don't resume, approve, answer or cancel a run unless the user asks for it. If a step may or may not have happened, `gmd` refuses
to repeat it without `--rerun`: ask the user to check the outside system first, and let them decide.

## 4. Say what will change

In a few lines, say what you will do. **Ask for a clear yes first if the change would**:

- reach a new host, folder or program, or more of one,
- remove an approval, or do something risky before it,
- raise the most a run can cost, or its budget,
- send data somewhere it did not go before,
- add a package, or a key the tools can see.

Name each one plainly, as in "This lets it also reach slack.com". If none applies, say "The limits stay the same" and go on.

## 5. Make the change

Learn the language from the project's own files and from the guide: <https://ziv-shapira.github.io/ganymede-flow/llms-full.txt>.
It is not Python: don't write it from habit. Run `GMD check` after every edit, and fix what it reports by its code.

- **Never widen `caps`, `grants`, `uses` or a budget to make an error go away.** The error is the point. Fix the code, or go
  back to step 4.
- Scope what you add tightly: `net("slack.com")`, never a bare `net`.
- Add or change a `test` for the new behaviour. Don't weaken a test to make it pass. A tool
  that returns `Unit` is mocked with an empty block: `mock slack.post(text) {}`. (If that is E068, `gmd` is older than
  1.8.2: offer to upgrade it.)
- For a whole new flow with its own tools, use the `new-project` skill, which adds it with `gmd generate --add`.

For tool code: use the standard library if it will do, give every network call a timeout, and let errors raise.

**Keys.** Read a key from the environment (`os.environ`), never from a file in the project, and never ask the user to
paste one into the chat. A tool sees only the variables that `ganymede.toml` names, so add them:

```toml
[host]
env = ["GITHUB_TOKEN"]
```

Tell the user which variable to set and where to get the key, and suggest one with the least access that works
(read-only if the tool only reads). They set it themselves and restart Claude Code so that it is seen. To check, print
only whether it is set, never its value.

The model is not needed to try a tool. Write a temporary file `src/try_tool.gmd` that calls it with the same authority
its flow has, and that returns what the tool returns:

```
import "tools.gmd"
flow try_tool() -> [Text] grants digest_authority { return github.issues("pallets/click", 3) }
```

```
GMD run src/try_tool.gmd try_tool --no-journal --mock mock.json
```

(`--mock` is there only so that no API key is asked for.) Delete `src/try_tool.gmd` afterwards.

- **A tool that only reads**: try it once, on a small real input the user gave or agreed to.
- **A tool that sends, pays, writes, changes or deletes**: don't try it on your own. Say exactly what the call would do
  and to what, and call it only after a clear yes. Without one, leave it untried and say so on the label.
- **"this tool call holds net only for ..."** (or the like for files and programs) means the code reached for something
  the flow was not granted. Fix the code. If the tool really needs it, that is a wider label: ask the user first.

(Import the project's own tools file, and use the authority the tool's flow has.)

## 6. Check it, and show what changed

```
GMD check
GMD test
GMD estimate FILE FLOW
```

All three must be clean. A new tool can pass them and still lack a host it needs, because hosts are checked when the tool
runs: compare its code with what the flow is granted. Then compare the new label with the one from step 2, and show it with every difference marked:

```
issue-digest: summarizes a repository's newest issues, saves the digest and posts it to Slack
  Costs at most   $0.02 a run (no change)
  Can reach       api.github.com; may write files in out/
                  + slack.com   NEW
  Asks you        before saving the digest and before posting it   CHANGED
  Tried for real  reading issues: yes. Posting to Slack: not yet
```

If something changed that you did not ask about in step 4, stop: ask now, or undo it. Then say in a line or two which files
changed and what is left to do, such as a key to set. If `GMD runs` lists runs that are waiting, add that they finish with the flow they started with, not
the changed one. (They do use the new Python code of a tool.) Don't commit unless they ask.
