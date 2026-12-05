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

## Files

| File | What it is |
|---|---|
| `src/review.gmd` | the types, tools, agents, flow and tests |
| `tools/repo.py` | the tools: `git diff` and reading a file |
| `ganymede.toml` | project settings |
