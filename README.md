# Ganymede

Typed agent workflows you can put into production. You write workflows in Ganymede's own small language (`.gmd` files), where
agents have typed signatures, control flow is ordinary code, capabilities are declared and checked, budgets
are hard limits, and every run is journaled so it can pause for a human and resume later without redoing
finished work.

This repo holds two Python packages that are versioned and released together:

| folder | PyPI | import | what it is |
|---|---|---|---|
| `.` (root) | `ganymede-flow` | `ganymede_flow` | the engine and Python API; depends only on `lark` |
| `cli/` | `ganymede-flow-cli` | `ganymede_flow_cli` | the `gmd` command, HTTP server and language server |

## Install from a checkout

    pip install -e . -e cli

## Try it

    gmd new my-app && cd my-app
    gmd doctor
    gmd run src/main.gmd triage "I was charged twice!" --mock mock.json --yes

`demo/` is a ready-made project; see its README. The language reference, including every diagnostic code and
how language versions work, is [docs/language.md](docs/language.md). How run journals stay readable across
upgrades is in [docs/journal.md](docs/journal.md). The stable interfaces are the
[Python API](docs/python-api.md) and the [HTTP API](docs/http-api.md); everything else is internal.
Read [docs/security.md](docs/security.md) before exposing `gmd serve` or running tools you did not write.

## Commands

`new`, `doctor`, `check`, `estimate`, `run`, `resume`, `runs`, `show`, `serve`, `lsp`.
Without the script installed, use `python -m ganymede_flow_cli <command>`.

- `gmd estimate` shows a flow's worst case (calls, tokens, time, cost) before you spend anything.
- `gmd serve` runs an HTTP API for a project: start runs, approve or reject paused ones (with a separate
  approver token that can do nothing else), signed webhooks and schedules.
- `gmd lsp` is a language server; `editors/vscode` has a VS Code extension for it.

## From Python (engine only)

    import ganymede_flow
    with ganymede_flow.load("my-app") as app:          # a project folder (or a single .gmd file)
        r = app.run("triage", "I was charged twice!")
        if r.suspended:
            r = app.resume(r.run_id, approve=True)
        print(r.result)

## What the engine does

- **Typed agents.** Each agent declares its inputs and output type; answers are validated and retried.
- **Static checks** before anything runs: capability violations, unhandled match arms, unknown variants,
  unbounded loops (`loop max N` is required).
- **Capabilities, enforced.** Tools run in separate worker processes (Python and TypeScript) with a clean
  environment, sandboxed to what they declare and the calling agent holds.
- **Budgets.** `within { cost: $0.50, time: 5min, calls: 20, tokens: 60k }` on a flow, an agent or a block,
  with an optional `on_exceed` fallback.
- **Journaled runs.** Every model call, tool call and human decision is recorded (SQLite), so a run can wait
  for approval, survive a crash, and resume by replaying finished steps instead of re-running them.

## Layout

    ganymede_flow/       engine: parser (ganymede.lark), checker, interpreter, runner, journal, host (sandboxed
                         tool workers), budgets, estimate, doctor, project manifests, scaffold, Python API
    cli/                 the ganymede-flow-cli package: gmd command line, serve (HTTP), lsp
    docs/                language reference, journal compatibility, Python API, HTTP API, security
    tests/               all tests: python -m pytest   (works from a checkout, no install needed)
    examples/            example .gmd programs used by the tests
    demo/                a ready-made project
    editors/vscode/      VS Code extension (talks to `gmd lsp`)

The engine never imports the CLI (`tests/test_layering.py` checks this), so `ganymede-flow` stays usable on
its own. If the two ever need separate repos, `cli/` can move out with its history.

## Releasing

Bump the version in `pyproject.toml`, `cli/pyproject.toml` (and its pin on `ganymede-flow`), both `__init__.py` files
and `editors/vscode/package.json`, then build each: `python -m build` at the root and in `cli/`. CI refuses to build
if these disagree.

CI builds are numbered by the run and branch instead (e.g. `ganymede_flow-18+main-py3-none-any.whl`,
`ganymede-vscode-18-main.vsix`, and `gmd 18+main` from `gmd --version`). They are for testing only: run numbers sort
above release versions, so never publish them or put them on the same package index as releases.
