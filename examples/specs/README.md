# Specs for `gmd generate`

Inputs to the experimental [`gmd generate`](../../docs/generate.md) command. A spec is not a project, so it does
not run on its own and is not one of the example projects in the folders next to it.

| Spec | What it generates |
|---|---|
| [`review-bot.toml`](review-bot.toml) | A GitHub pull-request review bot: a pure `review_diff` flow (no network), and a `review` flow that fetches the diff, reviews it and posts the comment, holding only `net("api.github.com")`. A high-risk change waits for a person. |

```sh
gmd generate examples/specs/review-bot.toml review-bot                 # needs ANTHROPIC_API_KEY
gmd generate examples/specs/review-bot.toml review-bot --mock script.json --yes   # scripted model answers
```

Then, in the new folder, `gmd check` and `gmd test` pass, and `gmd run src/main.gmd review_diff "..." --mock mock.json --yes`
runs without a key. The tools in `tools/` are stubs: write `gh.pr_diff` and `gh.post_comment` before running
`review` for real.
