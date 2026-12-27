# demo

A ganymede-flow project. Agents have typed signatures, control flow is ordinary code, and every run is journaled
so it can pause for a human and resume later.

## Try it

    gmd doctor                                   # check your setup
    gmd check                                    # type-check every .gmd file here
    gmd test                                     # run the flow's tests, with no model and no API key
    gmd estimate src/main.gmd                    # the most a run can cost, before you run it

    # with no API key: replay the scripted answers in mock.json (--yes auto-approves the human step)
    gmd run src/main.gmd triage "I was charged twice!" --mock mock.json --yes

    # for real: set your key the way your shell does it, then run without --mock
    #   macOS, Linux:         export ANTHROPIC_API_KEY=...
    #   Windows PowerShell:   $env:ANTHROPIC_API_KEY = "..."
    #   Windows cmd:          set ANTHROPIC_API_KEY=...
    gmd run src/main.gmd triage "I was charged twice!"

To drive it over HTTP instead: `gmd serve --mock mock.json` prints an admin token, then
`POST /runs {"flow": "triage", "args": ["..."]}` starts a run and `POST /runs/RUN_ID/approve {"approved": true}`
answers the approval. Webhooks and schedules are configured under [serve] in ganymede.toml.

## Break it on purpose

The flow carries a budget, `within { calls: 4, cost: $0.25 }`, that the runtime enforces. Make either of these
changes in `src/main.gmd`, then run `gmd check`: nothing has to run for it to notice.

- Misspell `urgency` in `if ticket.urgency == urgent`: an error, because a ticket has no such field.
- Lower the budget to `cost: $0.10`: a warning, because the worst case costs more than that.

Costs use the prices in `ganymede.toml`. Check them against your provider's pricing page, and add one for any
other model you use: a flow with a `cost` budget does not start without a price for its models.

## Approvals

The reply is only drafted after a person approves an urgent ticket. Run without `--yes` and the run
suspends instead of waiting:

    gmd runs                                     # list runs
    gmd show RUN_ID                              # what happened, step by step
    gmd resume RUN_ID --approve                  # (or --reject); finished steps are replayed, not re-run

If the run used `--mock mock.json`, add it to `gmd resume` too: the hint `gmd run` prints already does.

(`gmd` is `python -m ganymede_flow_cli` if you have not installed the package.)

## Layout

    ganymede.toml        project settings: journal location, model aliases, host tool paths
    src/main.gmd    your flows
    mock.json        scripted agent answers for --mock
    .ganymede/           run journal (SQLite); gitignored
