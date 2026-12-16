# Security model and review

What ganymede-flow protects, what it does not, and what the last review found. Read this before running
`gmd serve` anywhere other people can reach, or running tools you did not write.

## What is protected, and from what

| Threat | Protection | Strength |
|---|---|---|
| A tool doing more than it declared, through a bug or a model steering it with bad input | Python and Node workers enforce each call's capabilities (declared needs ∩ what the caller holds) | Good against honest code; **not** a boundary against malicious code (see below) |
| A flow granting more than it should | The checker proves, before anything runs, that authority only shrinks from flow to agent to tool (E031–E034) | Static and complete |
| Tools reading the user's secrets from the environment | Workers start with a clean environment; only `[host] env` variables pass through (and coverage.py's `COVERAGE_PROCESS_*`, which only a coverage run sets). Local MCP servers likewise get only their own `[mcp.NAME] env` | Good |
| An MCP server doing more than its tools declare | Nothing at run time: a server is another program, outside the sandbox. The checker still proves callers hold each MCP tool's `needs`, and warns once per server (W008) | **None** while it runs; give the server narrow access of its own (a scoped token, its own settings) |
| Strangers calling `gmd serve` | Bearer tokens (compared in constant time), separate admin and approver roles, loopback by default | Good, given TLS in front of anything exposed |
| Forged or replayed webhooks | HMAC-SHA256 over a timestamp and the raw body, checked before the body is parsed; a 5-minute window; the signature doubles as the idempotency key; hooks are never unsigned | Good. Hooks set to `signature = "body"` (GitHub-style) run each body once, with no time limit; see below. Hooks set to `signature = "stripe"` check Stripe's own header with the same 5-minute window, and send each Stripe event once by its `evt_` id |
| Web pages attacking a `--no-auth` server on localhost | Loopback `Host` header and `application/json` POSTs required | Good |
| Slow or silent clients holding server threads | 30-second socket timeout; bounded request bodies; bounded concurrent runs | Basic; no rate limiting |
| Prompt injection: instructions hidden in a ticket, page, document or tool result that steer a model | Nothing reads a model's mind. What limits the damage is outside the model: typed answers, the authority each agent holds, checks and approvals in flow code, and budgets. See [Prompt injection](#prompt-injection) | Only as good as the flow's structure; **none** inside one agent's own tools |

## Prompt injection

Any text a model reads can carry instructions: a customer's message, a web page a tool fetched, an issue body,
a document. ganymede-flow does not try to spot them. A prompt's `{name}` inserts a value as it is (`Text`
unchanged, anything else as JSON), with no marking of what came from outside, and a tool's result goes back
into the conversation the same way. Assume any agent that reads untrusted text can be talked into anything that
agent is able to do. The protections below limit what that is.

**What holds whatever the model was told.**

- **An agent can only call what its `tools` list names, within its `uses`.** The checker proves before the run
  that authority only narrows from flow to agent to tool (E031–E034), and the tool workers enforce it again on
  every call. An agent with no `tools` cannot call anything: all it can do is answer.
- **An answer must fit its type.** An agent that returns a record or a variant gives back data the flow
  checks, not actions. A planted instruction can change the answer only within the type's variants and limits
  (`Int in 0..50000`, `Text max 300`).
- **What the flow does with the answer is code.** `if`, `match`, `human.approve` and the tool calls a flow makes
  itself run whatever the model said. A model cannot skip an approval, raise a limit or call a tool the flow
  does not call.
- **Budgets cap the spend.** A hijacked agent cannot make more calls, or spend more, than the enclosing
  `within` allows, and a budget that [grows with the input](language.md#budgets) keeps that cap near what the
  input needs. Sending a longer list cannot raise it: a length counts at most the parameter's `max`.

**How to structure a flow that reads untrusted text.** Keep reading and writing apart, as the
[refund-batch example](../examples/refund-batch/) does (abridged):

```
agent assess(ticket: Ticket, order: Order) -> Decision     // reads the customer's text; no `tools`, so no writes
  { "..." }

flow settle(t: Ticket) -> Outcome
  grants [orders.read, payments.write]
{
  ...
  let d = assess(t, order)                                  // a typed Decision, not an action
  if d.amount_cents > order.total_cents { return for_a_person(t.id) }    // the flow checks, whatever it says
  if d.amount_cents > 10000 { await human.approve(...) }   // a person signs off on large amounts
  payments.refund(order.id, d.amount_cents)                 // the flow, not the model, moves money
}
```

- Give an agent that reads untrusted text no write tools, ideally no `tools` at all. Let it return a typed
  answer, and make the write a call in the flow.
- Check the answer against what the flow knows from a trusted source (the order's total, the account's owner),
  not against what the same text claims.
- Put `human.approve` in front of anything that is hard to undo, and do not let the value the person sees be
  only the model's own summary: show the facts the decision rests on.

**Where an instruction can lie in wait.** A payload does not have to act when it is read:

- **An agent with `tools`.** Within one call, the model reads tool results and picks the next tool, over
  several rounds. Text from a `http.get` in round 1 can steer a write in round 3. The checker limits *which*
  tools it may call, not *when*. This includes agents and flows listed in `tools`: the model chooses their
  arguments.
- **`memory N`.** The agent's later calls in the same run carry what it read earlier. A ticket read on the
  first call is still in the conversation when a later, routine call reaches a tool.
- **`memory N per thread`** carries it into later runs of the same thread, until `gmd threads clear` or
  `[run] thread_ttl`. A message that arrived last week can steer this week's run.
- **`state ... per thread`.** A model's answer that a flow writes to a thread's state is read by later runs.

So an agent with memory, or one that reads untrusted text, should not also hold write tools. If it needs them,
scope them (`uses [fs.write("drafts/**")]`, `net("api.example.com")`) and put an approval in the flow before
anything irreversible.

**What tests show.** `gmd test` mocks every agent, so it shows that the flow's gates hold *whatever* an agent
answers: write a mock that answers like a hijacked model (`refund` for the full amount, `approved` where it
should not be) and expect the flow to refuse. It says nothing about how a real model behaves. To test that,
replay untrusted inputs against a real model over several turns, with the memory and thread state a real
session would have, not one prompt at a time.

## Limits to know about

These are by design or not yet addressed. None is a bug in the sense of the code doing something other than
what it says. But each is a place where a stronger guarantee could be wrongly assumed.

1. **The Python sandbox is not a security boundary.** It uses Python audit hooks. It reliably stops honest
   code from overreaching, but code that is trying to escape can:
   - switch the worker's own policy off (it lives in the worker's `__main__` module)
   - call native code through `ctypes` or an extension module

   **Run code you do not trust in a container or VM.**
2. **Node's permission model is the boundary for TypeScript tools' files, processes and threads**, and it is
   stronger than Python's. It cannot name hosts, though: `--allow-net` switches the whole network on or off,
   and Node 22 does not have it. So the Node worker checks hosts itself, before every connection (TCP, TLS,
   HTTP, `fetch`, WebSocket, UDP) and every DNS lookup. That check is as strong as the Python sandbox, not
   more: it stops honest code, but code that sets out to escape can switch it off. On Node 22 it is the only
   network check.

   In both languages a scoped grant like `net("db.internal")` allows that name, and an address only when the
   scope matches it (`net("10.0.0.*")`) or a lookup of an allowed name returned it during the same call. A
   local socket (a Unix socket or Windows named pipe) needs unscoped `net`, and so does accepting connections
   (a server, or a UDP socket on a port of its own choosing), since a scope cannot say who may connect in.
3. **A process a tool starts is outside the sandbox.** Since 0.14.0, a scoped grant (`shell("git")`) says
   which programs a tool may start, and both workers check every process start against it. But the program
   then runs with the worker's full rights: `git` can read any file the user can. A grant that lets a tool
   run a shell (`sh`, `cmd`) lets it run anything. Unscoped `shell` allows any program. Like the network
   check, the program check stops honest code; code that sets out to escape can switch it off.
4. **A capability kind you invent is enforced only as what `[capabilities]` maps it to.** The sandbox
   polices files, hosts and processes, not tables or mailboxes. Say in `ganymede.toml` what a kind like
   `db.write` may touch:

   ```toml
   [capabilities]
   "db.write" = ['net("db.internal")']    # may reach db.internal, and no other host, file or process
   "pricing.override" = []                # pure computation: nothing at all
   ```

   A tool that declares the kind, called by someone who holds it, then runs with exactly those grants. A scope
   on the kind itself (`db.write("orders")`) is still checked only before the run. A kind with no entry is
   checked only before the run too, and `gmd check` says so (W006).
5. **Webhooks set to `signature = "body"` run each body only once.** That mode exists for senders like
   GitHub, which sign the body alone. The signature covers no timestamp, so since 0.14.0 it is the idempotency
   key with no time limit: a captured delivery resent later returns the run it started, whatever unsigned
   delivery id comes with it. The price is that two identical bodies are one run; a sender that means to send
   the same body twice should use the default `timestamped` mode. Someone who captures a delivery can still
   read it, so use this mode behind TLS.
6. **The journal holds everything a run handled**: arguments, results, model conversations and tool inputs,
   the answers people give to `human.ask`, the values of events sent to runs, and what `memory N per thread`
   agents remember across runs, which stays until it is cleared (`gmd threads clear`) or, with `[run]
   thread_ttl` set, until the thread has been idle that long. Unless you set a journal key, that is plain text, created with your default file
   permissions. With `GANYMEDE_JOURNAL_KEY` set it is encrypted ([journal.md § Encryption](journal.md#encryption)).
   Still readable: run ids, thread ids, flow, event and state names, statuses and times (when a waiting run wakes,
   too), step names and kinds (so tool and agent names), file paths, token counts and costs. The key protects a journal file that is copied or stolen, not one read by a
   process that has the key. Someone who can write the file but has no key can still delete runs, though no
   longer slip in values a resume would replay. Either way, treat `.ganymede/` as sensitive.
7. **The approver token sees the value it is asked to approve.** Since 0.14.0 that is all it sees: a run
   waiting for an approval shows its flow, status, times and that value, never its arguments, result or
   steps, and any other run is the same `404` as one that does not exist. A run waiting at `human.ask` is shown
   the same way, with its question, and the token may answer it; it cannot send events or cancel runs. The
   token cannot list runs. It can still approve or answer any waiting run whose id it learns, and run ids are
   32 random bits, so do not treat them as secrets.
8. **A generated admin token is kept in a file.** When `GANYMEDE_SERVE_TOKEN` is not set, `gmd serve` makes a
   token for that run and writes it to `.ganymede/admin-token`, never to its output (before 0.14.0 it was
   printed to stderr, which often ends up in logs). The file is removed on shutdown. On Linux and macOS only
   its owner can read it. On Windows it takes the project folder's permissions, as the journal does. Set the
   variable to choose your own token.
9. **There is no TLS, rate limiting or CORS.** Use a reverse proxy for anything exposed.
10. **Images and documents are read by the engine, not by a tool.** An agent given an `Image` or `Document`
    with a `path` reads that file itself, so the agent must hold `fs.read` for it (a scoped grant must cover the
    path, and a symbolic link that leads outside the scope is refused). The file's bytes then go to the model
    provider, as a prompt's text does. A `url` is passed to the provider, which fetches it: ganymede-flow does not
    check the host, since no request is made from your machine.
11. **The event stream shows what the model writes.** `GET /runs/{run_id}/stream` sends each agent's text as it
    is generated, before it is checked, so it needs the admin token; the approver token cannot open it.
    OpenTelemetry traces carry no prompts or answers, only names, counts and times, plus the first 500
    characters of a failed run's message ([observability.md](observability.md)).
12. **A PostgreSQL journal is as sensitive as the file.** Anyone with the database user's rights can read and
    change what the journal holds, and the same encryption key protects it the same way. Give that user rights
    only on the journal's schema, and keep its password out of the URL (`PGPASSWORD`, `~/.pgpass`).
13. **A TinyDB journal is as sensitive as the SQLite file, and easier to read.** It is plain JSON, so anyone who can
    open the file can read and change what it holds, and the same encryption key protects it the same way.
    Give the file the same permissions you would give the SQLite one.

## Review of 2026-12-03

Scope: what changed since the last review:
- the `[capabilities]` map (`sandbox.py`)
- the network checks in both workers
- journal encryption and `gmd journal rekey`

It also took a second look at the Python worker's audit hook. Each finding was reproduced against the real code
before being reported. Findings are numbered on from the last review. All were fixed in 0.14.0. Each fix has a
regression test in `tests/security/test_security_review_2026_12_03.py`, and the Unix-only ones run in CI on Linux.

| # | Finding | Severity | Status |
|---|---|---|---|
| 10 | The Python worker does not check `socket.sendmsg`, so a tool with **no** `net` capability can send UDP datagrams to any host (Linux and macOS; Windows has no `sendmsg`). `sendto` is checked; `sendmsg` raises a different audit event that the hook ignores. | Medium | **Fixed in 0.14.0**: `sendmsg` is checked like `sendto`. With no address, the socket is already connected (its `connect` was checked) or is a socketpair. |
| 11 | In the Python worker, `socket.getaddrinfo(None, port)` is not checked against a scoped grant, and the loopback addresses it returns are remembered as resolved. A tool holding `net("db.internal")` can then connect to `127.0.0.1`, reaching any service on the local machine. | Medium | **Fixed in 0.14.0**: looking up no name is checked as a lookup of `localhost`. |
| 12 | Python file operations relative to a directory descriptor (`dir_fd=`, as in `os.open`, `os.remove` and `os.mkdir`) are checked as if relative to the project folder. With a descriptor for a folder the tool may read (the interpreter's own folders always qualify), a scoped write or delete grant reaches files outside its scope. The same mismatch is expected to make an honest `shutil.rmtree` fail under a scoped `fs.delete` on Linux, where it works through descriptors; Windows has no `dir_fd`, so this was not tried. | Medium | **Fixed in 0.14.0**: a path relative to a descriptor is checked where it lands. The worker finds the descriptor's folder (through `/proc` on Linux, `F_GETPATH` on macOS) and refuses the operation where it cannot. A wrapper around `os.open` passes the descriptor to the hook, because the `open` audit event leaves it out. `shutil.rmtree` works under a scoped `fs.delete`. |
| 13 | The Python worker does not check `socket.getnameinfo`, so a tool with no `net` capability can make reverse DNS lookups. These are network traffic, and DNS queries can carry data out. | Low | **Fixed in 0.14.0**: `getnameinfo` and `gethostbyaddr` are checked against the address they look up. |
| 14 | An encrypted journal accepts plain values in place of sealed ones, and plain `sha256:` hashes in place of keyed ones. Someone who can write the journal file can replace a recorded tool result or step output, and a resume will replay the forgery as if it were genuine. The key protects what the journal holds from being read; it does not show whether the file was changed. | Low | **Fixed in 0.14.0**: with a key, a run is resumed or approved only when every value in it is sealed and every replay hash is keyed. Runs from before the key resume after `gmd journal encrypt`. |
| 15 | A scoped `net` grant lets a tool listen on any address and port, in both languages. A tool limited to `net("db.internal")` can accept connections from any host that can reach the machine. | Low | **Fixed in 0.14.0**: accepting connections needs unscoped `net` in both languages. A UDP socket may still take a port the system picks, which clients need in order to get replies. |
| 16 | Limit 6 lists what stays readable in an encrypted journal (run ids, flow names, statuses and times), but step names, tool and agent names, file paths, token counts and costs stay readable too. | Low | **Fixed in 0.14.0**: limit 6 lists everything that stays readable. |

Also in 0.14.0, four limits narrowed:
- **Limit 3.** `shell` can be scoped to named programs (`tests/security/test_shell_scope.py`).
- **Limit 5.** Body-signed webhooks now run each body once, whatever delivery id comes with it
  (`tests/cli/test_serve.py`).
- **Limit 7.** The approver token now sees only what it needs to decide on a run waiting for it
  (`tests/cli/test_serve.py`).
- **Limit 8.** A generated admin token goes to a file, not to stderr (`tests/security/test_security.py`).

Checked and found sound:
- A made-up kind adds only its mapped grants, and a broader `fs` or `net` held by the caller never widens them.
- Workers never receive `GANYMEDE_JOURNAL_KEY`, `GANYMEDE_SERVE_TOKEN` or hook secrets, unless a project lists them under `[host] env`.
- Sealed values are bound to their run, step and column: a value moved elsewhere fails to open.
- Errors name the key's variable, never the key.
- `gmd journal rekey` runs in one transaction, refuses a value that neither key opens, and refuses the same key twice.
- After `encrypt` and `rekey`, `VACUUM` leaves no plain text in the file's free pages.
- In the Node worker, a lookup of an IP literal is neither checked nor remembered, so it cannot widen a scope.
- In the Node worker, addresses resolved during one call are forgotten before the next.
- The approver token still cannot start, list or resume runs. Its edits to a `human.review` value are type-checked before the run continues.

## Review of 2026-11-30

Scope:
- `gmd serve`: token handling, roles, webhooks, request handling, `--no-auth`
- the tool sandbox: `sandbox.py`, the Python and Node workers, and how workers are started

Each suspected hole was tried against the real code before being reported. Each fixed one has a regression
test in `tests/security/test_security.py`.

| # | Finding | Severity | Status |
|---|---|---|---|
| 1 | A Python tool could `os.chdir()` away from the project folder. Relative paths were still checked against the project folder, so a tool scoped to the project could read any file outside it, e.g. `chdir("..")` then `open("secret.txt")`. | High | **Fixed**: `chdir` is refused during a call. |
| 2 | That `chdir` also persisted into every later call on the same worker. | Medium | **Fixed**: the worker restores its folder after every call. |
| 3 | A thread started by a Python tool kept running after the call returned, when no policy is in force, so it could write files the call was never granted. | High | **Fixed**: if a tool leaves threads running, the policy stays in force and the worker exits right after replying; the next call gets a fresh worker. |
| 4 | With `--no-auth`, any web page open in the user's browser could start and resume runs on the local server, using a plain `text/plain` POST, which needs no CORS preflight. | High | **Fixed**: without tokens, POSTs must be `application/json`. |
| 5 | With `--no-auth`, DNS rebinding let a web page read the API (runs, results), because the `Host` header was not checked. | High | **Fixed**: without tokens, the `Host` header must be loopback. |
| 6 | The server set no socket timeout, so a client that connected and sent nothing held a thread forever. Enough of them would exhaust the server. | Medium | **Fixed**: 30-second timeout. Fixing it exposed a crash in logging a request that timed out before its first line, which is fixed too. |
| 7 | Signed webhooks could be replayed: the signature covered the body only, and the redelivery headers that deduplicate runs are not signed. | Medium | **Fixed**: hooks now sign `"<timestamp>." + body` by default. Timestamps must be within 5 minutes, and the signature is the idempotency key. A GitHub-compatible `signature = "body"` mode remains (limit 5); since 0.14.0 it runs each body once. |
| 8 | Capability kinds beyond `fs`, `net`, `shell` not enforced at run time (limit 4). | Medium | **Fixed in 0.12.0**: `[capabilities]` in `ganymede.toml` maps each kind to the `fs`, `net` and `shell` grants it gets, enforced by the workers; an unmapped kind is warning W006. Tests in `tests/lang/test_capability_map.py`. |
| 9 | Node cannot scope the network (limit 2). | Medium | **Fixed in 0.13.0**: the Node worker checks every connection and DNS lookup against the call's `net` grant, also on Node 22. The same release closes a gap in the Python worker, which let a scoped grant connect to any IP address typed in directly. Tests in `tests/security/test_net_scope.py`. |

Added in 0.12.0, outside the review: journal encryption at rest (limit 6), tested in
`tests/journal/test_journal_encryption.py`.

Checked and found sound:
- tokens compared with `hmac.compare_digest`
- the approver role cannot start or resume runs
- signatures checked before the body is parsed
- `file` arguments confined to the project folder, with symlinks resolved
- worker environments are clean
- `500` responses never include tracebacks
- `--no-auth` is refused on non-loopback addresses
- request bodies are bounded and drained safely
