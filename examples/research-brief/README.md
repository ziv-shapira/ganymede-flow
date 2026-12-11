# research-brief

Researches a topic and writes a one-page brief. It splits the topic into questions and researches them in
parallel from English Wikipedia. When a question fails, the brief is still written from the others, and the
failed question is listed as an open question.

What it shows:

- **Network access scoped to one site**: the `web.fetch` tool could reach any host, but the researcher is
  granted only `net("en.wikipedia.org")`, and the tool's worker process enforces that while it runs. If the
  model asks for another site, the fetch fails.
- **Failures as values**: `try research(question)` turns a failed question into `unanswered(question)` instead
  of ending the run.
- **Parallel work within rate limits**: `par for q in questions max 6`, with `max_parallel = 3` in
  `ganymede.toml`.
- **A model per job**: `model fast` plans the questions, the default model researches them, and `model large`
  writes the brief.
- **Prompt templates**: `{for n in notes}...{end}` lays out the findings for the writer.

## Try it

```sh
gmd test                                  # no API key needed
gmd estimate src/brief.gmd                # the worst case in calls, tokens and time
gmd run src/brief.gmd brief "the history of the metric system" --mock mock.json    # a recorded run, no key
gmd run src/brief.gmd brief "the history of the metric system"
```

The last command needs `ANTHROPIC_API_KEY` and network access to en.wikipedia.org. With `--mock mock.json` the
agents answer from a recorded script instead, so nothing is fetched.

## Files

| File | What it is |
|---|---|
| `src/brief.gmd` | the types, tool, agents, flows and test |
| `mock.json` | recorded answers for each agent, for a run with no API key |
| `tools/web.py` | `web.fetch`: downloads a page and returns its text |
| `ganymede.toml` | models, parallelism and project settings |
