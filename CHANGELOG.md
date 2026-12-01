# Changelog

Every release of `ganymede-flow`, `ganymede-flow-cli` and the VS Code extension, which share one version number.
The newest is first. A release's section becomes its GitHub release notes, so write for people who use Ganymede.

Each section says when one of the stable interfaces changes:

- the **language version** (`[project] language` in `ganymede.toml`, [docs/language.md](docs/language.md)),
- the **journal format** ([docs/journal.md](docs/journal.md)): an upgraded journal cannot be opened by an older `gmd`,
- the **Python API** ([docs/python-api.md](docs/python-api.md)) and the **HTTP API** ([docs/http-api.md](docs/http-api.md)).

To release, replace `unreleased` with the date (`## 0.8.2 - 2026-12-15`), then follow "Releasing" in
[CONTRIBUTING.md](CONTRIBUTING.md). Right after a release, bump every version to the next one and add a new
`unreleased` section here, so builds of `main` (`X.Y.Z.devN`) sort after the release that just went out.

## 0.8.2 - 2026-12-01

- **Windows**: a `.gmd` file saved with a UTF-8 byte-order mark (as older Notepad and PowerShell 5.1 do) no
  longer fails with a syntax error on line 1.
- **Docs**: a standard README (install, quick start, features, documentation, contributing, license), which is
  also the PyPI page for `ganymede-flow`, and a CONTRIBUTING guide with the development setup, how to run the
  tests and open a pull request, and the release process.
- **PyPI**: the `ganymede-flow-cli` page has its own short description with working links (it linked to a
  file that does not exist on PyPI).

## 0.8.1 - 2026-12-01

- **Releases**: the release workflow updates a GitHub release that already exists for the tag (for example
  one drafted by hand) instead of failing, and is safe to re-run.

## 0.8.0 - 2026-12-01

The first release.

Stable interfaces: language version 1, journal format 1, HTTP API 1, and the Python API exported by
`ganymede_flow` (`__all__`).

- **The Ganymede language** (`.gmd` files): typed agents, tools and flows, capabilities checked before anything
  runs, budgets (`within { cost, time, calls, tokens }`) with `on_exceed` fallbacks, `match`, bounded
  `loop max N`, `par`, and `human.approve` for a person's decision.
- **The checker** reports every problem with a stable code (E, W and B), including a flow that can reach its
  end without `return` or `fail` (E068) and an `if` whose condition is not a `Bool` (E069). Literals:
  `"text"`, `12` (`Int`), `1.5` (`Float`), `true` / `false` (`Bool`), `[a, b]` (lists).
- **Lists**: literals, `[low | high]` item unions, `xs[i]` and `xs[i].field`, `for x in xs max N` (a longer
  list fails the run up front), `let x: T = ...` for a declared type, and `list.len`, `list.append` and
  `list.contains`.
- **Imports**: `import "lib/tickets.gmd"` brings in everything that file declares. Errors point at the right
  file, and a run keeps all of its files in the journal so it resumes with the code it started with.
- **Journaled runs** in SQLite: a run can wait for approval, survive a crash and resume by replaying finished
  steps. Each run records the engine and language versions that started it.
- **Sandboxed tools** in Python and TypeScript, each run in a separate worker process with a clean environment,
  limited to the capabilities its caller holds.
- **`gmd`**: `new`, `doctor`, `check`, `estimate`, `run`, `resume`, `runs`, `show`, `serve` and `lsp`.
- **`gmd serve`**, an HTTP API with separate admin and approver tokens, signed and timestamped webhooks
  (GitHub-compatible signatures available per hook) and schedules.
- **A VS Code extension** for `.gmd` files, using `gmd lsp`.
- Python 3.12 or newer. TypeScript tools need Node.js 22.6 or newer.
