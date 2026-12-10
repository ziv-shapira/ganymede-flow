# Security policy

## Reporting a vulnerability

Report it privately through GitHub: on the repository, open **Security → Report a vulnerability**
(<https://github.com/ziv-shapira/ganymede-flow/security/advisories/new>). Do not open a public issue or discussion
for it. Never include a real API key, token or webhook secret in a report.

Please include:

- what an attacker can do, and what they need first (a tool they wrote, network access to `gmd serve`, write
  access to the journal, ...),
- the smallest `.gmd` file, tool or request that shows it,
- `gmd --version` and the platform you tried it on.

You will get a first answer within a week. Once a fix is released, the advisory is published and, if you agree,
credits you.

## What counts as a vulnerability

Read the [security model](docs/security.md) first. It lists what ganymede-flow protects and the limits it already
documents. Some of those limits are by design, and reports of them are not vulnerabilities:

- The Python tool sandbox stops honest code from overreaching; it is **not** a boundary against code written to
  escape it (switching its checks off, or calling native code).
- MCP servers, and programs a tool starts, run outside the sandbox.
- A capability kind a project makes up is enforced only through what `[capabilities]` maps it to.

A way around a check that is meant to hold (the checker's proof that authority only narrows, a scoped grant that
lets honest code reach more than its scope, the approver token seeing more than its run, an unsigned or replayed
webhook being accepted, a journal value replayed without its key, a run continued twice) is a vulnerability, and
very welcome.

## Supported versions

Fixes go into the latest release. There are no backports to older minor versions while the project has one
maintainer; upgrade to the latest release to get a fix.
