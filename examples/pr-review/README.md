# pr-review

Reviews the changes on a branch before a maintainer sees them. Each changed file gets its own reviewer, all
running in parallel. Their findings become one review comment, which the maintainer approves, edits, or sends
back with a note for a rewrite.

What it shows:

- **Typed findings with limits**: `line: Int in 1..1000000`, `note: Text max 400`. An answer that does not fit
  is retried.
- **Least authority**: the flow may start `git` and nothing else (`shell("git")`). The reviewers may read files
  for context, but cannot write files or run programs.
- **Parallel work**: `par for f in files max 15 { review_file(f, git.diff(base, f)) }`.
- **Feedback as a value**: `human.review` gives `approved`, `edited(better)` or `rejected(note)`, and a rejected
  draft is rewritten with the note, up to three times.
- **A budget** of 70 model calls and 15 minutes, which `gmd check` proves the worst case fits.

## Try it

```sh
gmd test                                  # the tests in src/review.gmd: no API key, no git needed
gmd estimate src/review.gmd               # the worst case before you spend anything
```

To review a real branch, run it from inside a git repository with `ANTHROPIC_API_KEY` set. The flow compares
`HEAD` with the base branch you name:

```sh
gmd run src/review.gmd review main
```

The run stops to show you the draft comment. Approve it, edit it, or reject it with a note at the prompt.

## Measure it

`evals/` holds ten small changes with the right answer beside each: seven with a planted problem (an SQL injection, a
page that is skipped, cents taken for dollars, ...) and three that are fine and should be approved. Two scorers read
the final comment: `verdict` checks that it asks for changes only when it should, and `names_problem` that it says what
is wrong.

Try it with a scripted model first, from this folder. It needs no API key and no git, and scores 1.000:

```sh
gmd eval evals/score.gmd review --cases evals/cases.jsonl --score verdict --score names_problem --mock evals/mock.json
```

This needs ganymede-flow 1.8.4 or newer. **Older versions ignore the cases' `"$answers"`** and run the real tools on
the folder you are in.

Leave out `--mock` to measure a real model, which costs money: the first line printed gives the worst case, and
`--budget '$5'` refuses to start if that is more. Save a baseline with `--out`, then compare a new prompt or model with
it using `--baseline` and `--max-drop` (see [Testing and evals](../../docs/cli.md#testing-and-evals)).

Every case scripts what `git`, the files and the maintainer answer, so nothing outside the model is touched. In
`sent-back-once` the maintainer rejects the first draft, and the rewrite has to follow the note.

`names_problem` looks for words, not meaning: a good comment in unexpected words scores 0, so read a case before you
blame the model.

## Files

| File | What it is |
|---|---|
| `src/review.gmd` | the types, tools, agents, flow and tests |
| `evals/score.gmd` | the two scorers |
| `evals/cases.jsonl` | the ten cases, one per line |
| `evals/mock.json` | a scripted model that gets every case right |
| `tools/repo.py` | the tools: `git diff` and reading a file |
| `ganymede.toml` | project settings |
