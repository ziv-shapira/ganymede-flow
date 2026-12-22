# Contributing to ganymede-flow

Thanks for helping. ganymede-flow is a community project: bug reports, fixes, docs, new examples and proposals are
all welcome. Everyone taking part follows the [code of conduct](CODE_OF_CONDUCT.md).

## Asking a question

Ask in [GitHub Discussions](https://github.com/ziv-shapira/ganymede-flow/discussions): how to do something, whether
an idea makes sense, or to show what you built. Issues are for bugs and proposals.

## Reporting a problem

Open a bug report at <https://github.com/ziv-shapira/ganymede-flow/issues/new/choose> with:

- what you ran (the command, or the Python call) and the `.gmd` file, cut down as far as it still fails,
- what happened, including the full output,
- `gmd --version` and `gmd doctor`.

Never paste an API key or a webhook secret. For a security problem, follow [SECURITY.md](SECURITY.md): report it
privately (GitHub → Security → Report a vulnerability), never in a public issue.

## What to expect

- **A first reply within a week** to every issue, pull request and discussion. ganymede-flow has one maintainer
  for now, so a fix or a review may take longer than that; the first reply says what happens next.
- Issues labelled [good first issue](https://github.com/ziv-shapira/ganymede-flow/labels/good%20first%20issue)
  are small, well-described pieces of work that are a good way in. Say on the issue that you are taking one.
- A pull request that matches an open issue or an accepted proposal is much more likely to be merged quickly
  than one that arrives out of the blue. For anything beyond a small fix, ask first.

## Proposing a change

Bug fixes, docs and examples need no proposal: open a pull request. A change to what ganymede-flow does (the
language, the checker, the runtime, or a stable interface: the CLI, the Python API, the HTTP API or the journal
format) starts as a proposal, so it is agreed before anyone writes it:

1. **Open a proposal** with the Proposal issue template: the problem, what you propose, what it would cost, and
   the alternatives. Rough ideas can start in Discussions first.
2. **Discuss it on the issue.** The maintainer answers within a week, with questions, a "yes", or a "no" and the
   reason.
3. **An accepted proposal goes into the [PRD](prd/PRD.md)**: a `P-n` entry in §9 with a sketch of the design, then,
   once the open questions are settled, the decisions taken and new requirement IDs in §5. The PRD is the record
   of what ganymede-flow does and why, so anyone can see what was decided and on what grounds.
4. **Then build it**, in a pull request that links the proposal and updates the PRD row it implements.

Things that make a proposal likely to be accepted: a real workflow that needs it, nothing that breaks a valid
language 1 program or an existing journal, no new dependency for the engine, and a design small enough for one
maintainer to support.

## Development setup

You need Python 3.12 or newer. Node.js 22.6 or newer is optional: it is only used by the TypeScript tool
sandbox and its tests (they are skipped without it).

```sh
git clone https://github.com/ziv-shapira/ganymede-flow.git
cd ganymede-flow
python -m venv .venv
.venv\Scripts\activate            # Windows; on macOS/Linux: source .venv/bin/activate
pip install -e . -e cli pytest
gmd --version
```

`-e` installs both packages from your checkout, so `gmd` and `import ganymede_flow` run the code you are
editing.

## Running the tests

```sh
python -m pytest
```

The tests also run from a plain checkout without installing anything (`pyproject.toml` puts the source folders
on the path). CI runs them on Linux with Python 3.12, 3.13, 3.14 and 3.15, plus a Windows smoke job, so please
keep code portable: use `pathlib`, and never assume `/` in paths or a POSIX shell.

After every CI run, the **Test Results** workflow puts the results on the commit and its pull request: a
"Test Results" check with how many tests passed, failed and were skipped in every CI job, each failure marked on
its line, and the change since the last commit (on a pull request, also as a comment). The Python 3.14 job also
measures coverage: a "Coverage" check and the run's summary page show the total and a table by file, and the
full HTML report is attached to the run as `coverage-html`. Code that runs in tool workers and stdio MCP servers
counts too: each of those processes records its own coverage, and pytest-cov combines it all into one report. To
see it locally:

```sh
pip install pytest-cov
python -m pytest --cov --cov-report=term      # or --cov-report=html, then open htmlcov/index.html
```

## Repository layout

```
ganymede_flow/       the engine (PyPI: ganymede-flow): parser (ganymede.lark), checker, interpreter, runner,
                     journal, host (sandboxed tool workers), budgets, estimate, doctor, imports, Python API
cli/                 the command line (PyPI: ganymede-flow-cli): gmd, serve (HTTP API), lsp
prd/                 the product requirements document (source of truth for scope)
docs/                language reference, journal format, Python API, HTTP API, security model
docs/demo/           the README's terminal recordings; `python docs/demo/record.py` makes them again
tests/               every test, for both packages
examples/*/          the example projects (tests/meta/test_examples.py keeps them clean and passing)
examples/*.gmd       small .gmd programs used by the tests
demo/                a ready-made project
playground/          the browser playground; `python playground/build.py` builds it into playground/_site
                     (social.png, the picture a shared link shows, is drawn from social.html)
editors/vscode/      the VS Code extension (a client for `gmd lsp`)
.github/             CI, the release and playground workflows and their scripts
```

To try the playground locally, build it and serve the folder; it loads Pyodide from a CDN:

```sh
python playground/build.py
python -m http.server -d playground/_site 8000
```

When a change alters what `gmd check`, `estimate`, `test`, `run` or `resume` print for the refund-batch example,
run `python docs/demo/record.py batch-check batch-run` to record the README animations again. When it alters what
`gmd generate` prints, or the spec and script in `docs/demo/generate/`, run `python docs/demo/record.py generate`.
None of them needs an API key.

The engine never imports the CLI (`tests/meta/test_layering.py` enforces it), so `ganymede-flow` stays usable on its
own as a library.

## Making a change

- **Keep the PRD true.** [prd/PRD.md](prd/PRD.md) is the source of truth for what ganymede-flow does and does not
  do. A change that adds, removes or changes a requirement updates it in the same pull request.
- **Keep the docs and the code in step.** Several tests compare them: every diagnostic code and keyword must
  appear in [docs/language.md](docs/language.md), and the public Python and HTTP interfaces must match
  [docs/python-api.md](docs/python-api.md) and [docs/http-api.md](docs/http-api.md).
- **Language changes** follow the rules under "Versioning" in [docs/language.md](docs/language.md): within a
  version, programs that check clean must keep checking and keep their meaning. New syntax and new warnings are
  fine; anything that would reject valid code needs a new language version.
- **Journal changes** follow the rules in [docs/journal.md](docs/journal.md): any change to what is stored gets
  a new format number and a migration, with a test that upgrades a real old file.
- **Add tests** for what you fix or add, next to the existing ones for that area.
- **Add a line to [CHANGELOG.md](CHANGELOG.md)** under the `unreleased` section, written for people who use
  ganymede-flow.

## Pull requests

1. Fork the repository and create a branch from `main`.
2. Make your change, with tests and a CHANGELOG line.
3. Run `python -m pytest` and make sure it passes.
4. Open a pull request against `main` that describes what changed and why.

CI must be green before a pull request is merged. CI builds of a pull request are named by its run number and
branch (for example `ganymede_flow-18+my.branch-py3-none-any.whl`) and are kept as artifacts on the run, so
reviewers can install and try them.

By contributing, you agree that your contribution is licensed under the [Apache License 2.0](LICENSE).

## Releasing (maintainers)

The two Python packages and the VS Code extension share one version number and are released together.

1. In [CHANGELOG.md](CHANGELOG.md), replace `unreleased` in the top section with the date:
   `## 0.8.2 - 2026-12-15`.
2. In [prd/PRD.md](prd/PRD.md), mark every **Built** item in this release **Shipped 0.8.2**, set **Current
   release** to it, and add a line to the PRD's change log.
3. Push to `main` and wait for CI to pass.
4. Tag that commit and push the tag:

   ```sh
   git tag v0.8.2
   git push origin v0.8.2
   ```

The tag starts [`.github/workflows/release.yml`](.github/workflows/release.yml). It checks that the tag matches
every version in the repository and that the CHANGELOG section is dated, runs the tests, builds and
smoke-tests the wheels, publishes `ganymede-flow` and then `ganymede-flow-cli` to PyPI, and creates (or updates)
the GitHub release with the wheels, source archives and `.vsix` attached and the CHANGELOG section as its notes.
A version on PyPI can never be replaced: if something is wrong after publishing, release the next patch
version.

Right after a release, bump to the next version so builds of `main` sort after the release:

- set it in `pyproject.toml`, `cli/pyproject.toml` (both `version` and the `ganymede-flow==` pin),
  `ganymede_flow/__init__.py`, `cli/ganymede_flow_cli/__init__.py` and `editors/vscode/package.json`; CI refuses
  to build if they disagree;
- add a new `## X.Y.Z - unreleased` section at the top of the CHANGELOG.

### CI build numbers

Every CI build is numbered by its GitHub Actions run:

- **on `main`**, a development version of the coming release: `ganymede_flow-0.8.2.dev18-py3-none-any.whl`,
  `ganymede-vscode-0.8.2-18.vsix`, `gmd 0.8.2.dev18`. These sort below the release;
- **on any other branch**, the run and branch only: `ganymede_flow-18+feature.x-py3-none-any.whl`. PyPI refuses
  these, and they sort above releases, so never put them on a package index.

None of these are uploaded anywhere; only a `v*` tag publishes.

### One-time setup (already done for this repository)

- GitHub → Settings → Environments: `pypi` and `pypi-cli`, each limited to tags matching `v*`, optionally with
  required reviewers.
- PyPI → each project → Publishing: a trusted publisher for this repository and workflow `release.yml`, with
  environment `pypi` for `ganymede-flow` and `pypi-cli` for `ganymede-flow-cli`. No API token is stored.

The VS Code extension is attached to each GitHub release but not published to the Marketplace.
