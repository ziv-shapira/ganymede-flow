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

1. Set the version in `pyproject.toml`, `cli/pyproject.toml` (and its pin on `ganymede-flow`), both `__init__.py`
   files and `editors/vscode/package.json`. CI refuses to build if these disagree.
2. In [CHANGELOG.md](CHANGELOG.md), date that version's section: `## 0.8.0 - 2026-12-01`.
3. Merge to `main`, wait for CI to pass, then tag that commit and push the tag:
   `git tag v0.8.0 && git push origin v0.8.0`.

The tag starts `.github/workflows/release.yml`. It checks the tag against every version and the CHANGELOG, runs the
tests, builds and smoke-tests the wheels, publishes both packages to PyPI, and creates a GitHub release with the
wheels, source archives and `.vsix` attached and the CHANGELOG section as its notes. A PyPI upload cannot be
replaced: if something is wrong after publishing, fix it and release the next patch version.

One-time setup, before the first release:

- On GitHub, create two environments (Settings → Environments): `pypi` and `pypi-cli`. Add yourself as a
  required reviewer on both if every release should wait for your approval before publishing.
- On PyPI, add a trusted publisher for each project (for a project that does not exist yet, a "pending
  publisher" under your account's Publishing settings), both with this repository and workflow `release.yml`:
  `ganymede-flow` with environment `pypi`, and `ganymede-flow-cli` with environment `pypi-cli`. (PyPI allows
  only one pending publisher per repository, workflow and environment, hence two environments.) No API token is
  needed or stored.

The VS Code extension is attached to the GitHub release but not published to the Marketplace, which needs a
publisher account and a token; install it with `code --install-extension ganymede-vscode-0.8.0.vsix`.

CI builds are numbered by the GitHub Actions run:

- **On `main`**, a standard development version of the coming release: `ganymede_flow-0.8.0.dev18-py3-none-any.whl`,
  `ganymede-vscode-0.8.0-18.vsix`, `gmd 0.8.0.dev18`. These sort below the 0.8.0 release.
- **On any other branch**, the run and the branch only: `ganymede_flow-18+feature.x-py3-none-any.whl`,
  `ganymede-vscode-18-feature.x.vsix`, `gmd 18+feature.x`. These are for testing only: PyPI refuses them, and run
  numbers sort above release versions, so never put them on a package index.

Neither kind is uploaded anywhere; they are kept as GitHub Actions artifacts. Only a `v*` tag publishes.
