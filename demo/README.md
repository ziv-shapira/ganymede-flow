# demo

A ganymede-flow project. Agents have typed signatures, control flow is ordinary code, and every run is journaled
so it can pause for a human and resume later.

## Try it

    gmd doctor                                   # check your setup
    gmd check                                    # type-check every .gmd file here

    # with no API key: replay the scripted answers in mock.json (--yes auto-approves the human step)
    gmd run src/main.gmd triage "I was charged twice!" --mock mock.json --yes

    # for real
    export ANTHROPIC_API_KEY=...                  # Windows (cmd): set ANTHROPIC_API_KEY=...
    gmd run src/main.gmd triage "I was charged twice!"

To drive it over HTTP instead: `gmd serve --mock mock.json` prints an admin token, then
`POST /runs {"flow": "triage", "args": ["..."]}` starts a run and `POST /runs/RUN_ID/approve {"approved": true}`
answers the approval. Webhooks and schedules are configured under [serve] in ganymede.toml.

`gmd estimate src/main.gmd` prints the worst case (calls, tokens, time, and cost once you add prices to
ganymede.toml) before you spend anything. The flow carries a `within { calls: 10 }` budget that the runtime
enforces; try `within { cost: $0.05 }` after adding prices.

The reply is only drafted after a person approves an urgent ticket. Run without `--yes` and the run
suspends instead of waiting:

    gmd runs                                     # list runs
    gmd show RUN_ID                              # what happened, step by step
    gmd resume RUN_ID --approve                  # (or --reject); finished steps are replayed, not re-run

(`gmd` is `python -m ganymede_flow_cli` if you have not installed the package.)

## Layout

    ganymede.toml        project settings: journal location, model aliases, host tool paths
    src/main.gmd    your flows
    mock.json        scripted agent answers for --mock
    .ganymede/           run journal (SQLite); gitignored
