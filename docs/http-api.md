# HTTP API, version 1

`gmd serve` runs a project's flows behind a small JSON-over-HTTP API, with webhooks and schedules. This page
is the contract: what is listed here is kept stable within API version 1, and anything not listed (response
headers other than those below, log output, the order of keys) may change in any release.

`GET /health` reports the API version, so a client can check it before relying on anything else.

## Versioning

- **Within version 1, changes are additive only.** Releases may add endpoints, optional request fields,
  response fields and error codes. Clients must ignore response fields they do not know, and must treat an
  unknown error `code` like any other error with the same HTTP status.
- **Anything else is a new version.** Removing or renaming an endpoint or field, changing a field's type or
  meaning, making an optional field required, or changing which token may call an endpoint. A new version is
  served under a `/v2/` prefix, while the unprefixed version 1 paths keep working for at least one minor
  release after version 2 ships.
- **Error `message` text is for people.** It can improve in any release; match on `code`.

## Authentication

Every endpoint except `/health`, `/hooks/{name}` and the approval page (`/approve`, which holds no data) needs
`Authorization: Bearer <token>`. There are two
tokens, set in the environment of the `gmd serve` process:

| Role | Token from | Can |
|---|---|---|
| admin | `GANYMEDE_SERVE_TOKEN` (or `[serve] token_env`) | everything below |
| approver | `GANYMEDE_APPROVER_TOKEN` (or `[serve] approver_token_env`) | see a run that is waiting for an approval, only as far as needed to decide ([approver view](#approver-view)), and answer it; nothing else |

If `GANYMEDE_SERVE_TOKEN` is not set, `gmd serve` makes an admin token for that run and writes it to
`.ganymede/admin-token` in the project. On Linux and macOS only you can read that file. It is removed when the
server stops, and the token is never printed.

A missing or wrong token is `401 unauthorized`; a valid token for the wrong role is `403 forbidden`. Webhooks
authenticate with a signature instead (see [Webhooks](#webhooks)).

The server speaks plain HTTP with no CORS headers. It binds to `127.0.0.1` by default; put a reverse proxy
with TLS in front of anything you expose. A connection that sends nothing for 30 seconds is closed.

**Without tokens** (`gmd serve --no-auth`, allowed only on a loopback address), anyone who can reach the port
is admin, and that includes web pages open in your browser. Two extra rules keep those pages out, while
scripts and `curl` on the same machine are unaffected. They apply to every endpoint that normally needs a
token:

- the `Host` header must be `localhost`, `127.0.0.1` or `[::1]` (otherwise `403 bad_host`), which defeats DNS
  rebinding;
- `POST` requests must send `Content-Type: application/json`, even with an empty body (otherwise
  `415 unsupported_media_type`). A page cannot send that cross-site without a CORS preflight, and the server
  answers none.

## Endpoints

| Method and path | Role | Success |
|---|---|---|
| `GET /health` | none | `200` |
| `GET /approve` | none | `200`, [the approval page](#the-approval-page) (HTML) |
| `GET /approve/{run_id}` | none | `200`, the same page |
| `GET /flows` | admin | `200` |
| `GET /runs` | admin | `200` |
| `POST /runs` | admin | `202`, or `200` for a repeated `Idempotency-Key` or with `"stream": true` |
| `GET /runs/{run_id}` | admin, approver | `200` |
| `GET /runs/{run_id}/stream` | admin | `200`, [server-sent events](#get-runsrun_idstream) |
| `POST /runs/{run_id}/approve` | admin, approver | `202` |
| `POST /runs/{run_id}/resume` | admin | `202` |
| `POST /runs/{run_id}/answer` | admin, approver | `202` |
| `POST /runs/{run_id}/events/{name}` | admin | `202` |
| `POST /runs/{run_id}/cancel` | admin | `200` |
| `GET /threads` | admin | `200` |
| `GET /threads/{thread}` | admin | `200` |
| `DELETE /threads/{thread}` | admin | `200` |
| `PUT /threads/{thread}/state/{name}` | admin | `200` |
| `POST /hooks/{name}` | [signature](#webhooks) | `202` (a repeated delivery also gets `202`, with `"duplicate": true`) |

`{run_id}` looks like `run_` followed by 8 hex digits. Request bodies are JSON objects with
`Content-Length` (chunked bodies are refused with `411`), at most `[serve] max_body_bytes` (default 1 MB).

### The approval page

`GET /approve` and `GET /approve/{run_id}` answer with one fixed HTML page, the same for every run and holding
no run data, so a message can link to it without a token. The page asks for a token (the approver's, or admin's)
and then uses `GET /runs/{run_id}`, `POST /runs/{run_id}/approve` and `POST /runs/{run_id}/answer` like any
client, so it can do only what that token can. It is not JSON and its markup is not part of the contract; the
endpoints it uses are. See [approvals.md](approvals.md) for what it shows, how messages that link to it are
sent, and what is done to keep it safe.

### `GET /health`

```json
{"status": "ok", "api": "1", "version": "0.8.0"}
```

`api` is this contract's version; `version` is the `gmd` release.

### `GET /flows`

The flows in files that check cleanly, and the files that do not.

```json
{
  "flows": [
    {"name": "triage", "file": "src/main.gmd",
     "params": [{"name": "message", "type": "Text"}],
     "budget": {"calls": "10"}}
  ],
  "files_with_errors": [{"file": "src/broken.gmd", "errors": ["unknown type `Tiket`"]}]
}
```

- `file` is relative to the project folder, with the server's path separator.
- `type` is the parameter's type as written, with union alternatives joined by ` | `.
- `budget` is `null` when the flow has none. Its values are the budget's text as written in the source.
- `errors` holds the message of each error (run `gmd check` for codes and locations).

### `GET /runs?status=&limit=&thread=`

Most recent first. `status` filters by run status, `thread` by [thread](#threads); `limit` defaults to 50 and
is clamped to 1–500.

```json
{"runs": [{"run_id": "run_1a2b3c4d", "flow": "triage", "status": "done", "trigger": "api",
           "created": "2026-11-30T21:28:49+00:00", "updated": "2026-11-30T21:28:50+00:00", "thread": null}]}
```

### `POST /runs`

```json
{"flow": "triage", "args": ["I was charged twice!"], "file": "src/main.gmd", "thread": "customer-1093"}
```

- `flow` is required. `args` is a list in parameter order or an object keyed by parameter name, and
  defaults to `[]`. `file` is needed only when two files define a flow with the same name.
- `thread` starts the run in a [thread](#threads). It is required when the flow may call an agent with
  `memory N per thread`; without it, or with one that is not printable text of 1 to 200 characters, the
  answer is `400 bad_thread` and no run starts.
- An `Idempotency-Key` header makes retries safe: a key already used returns that run with `200` and
  `"duplicate": true` instead of starting another.
- The response is a [run summary](#run-summary) with status `queued`. The run continues in the background;
  poll `GET /runs/{run_id}` to follow it.
- With `"stream": true`, the response is instead the run's [events](#get-runsrun_idstream) as they happen,
  from the first, ending with `finished`. A repeated `Idempotency-Key` streams the run it started. Anything
  but `true` or `false` is `400 bad_request`.

### `GET /runs/{run_id}`

For the admin, a [run summary](#run-summary) plus its steps (for the approver, see [Approver view](#approver-view)):

```json
{"steps": [{"step": "0", "sub": 0, "kind": "agent", "name": "classify", "status": "ok",
            "tokens_in": 53, "tokens_out": 27, "cost_micro_usd": 0, "duration_ms": 412, "error": null}]}
```

`step` is a path like `"0"` or `"3.1.0"` (inside a `par`); `sub` > 0 marks a tool call an agent made during
that step. `error` is set only for steps with status `error`, `breach` or `caught` (a failure a `try` turned
into a value).

### `GET /runs/{run_id}/stream`

The run's events from now on, as [server-sent events](https://html.spec.whatwg.org/multipage/server-sent-events.html)
(`Content-Type: text/event-stream`). Each event is one `event:` line naming its type and one `data:` line holding
it as JSON:

```text
event: agent_start
data: {"type": "agent_start", "run_id": "run_1a2b3c4d", "agent": "classify", "model": "claude-sonnet-5-5"}

event: text
data: {"type": "text", "run_id": "run_1a2b3c4d", "agent": "classify", "text": "Billing"}

event: finished
data: {"type": "finished", "run_id": "run_1a2b3c4d", "status": "done", "result": "billing", "message": ""}
```

- The event types and their fields are listed in [streaming.md](streaming.md#events). `text` carries the
  model's words as they are generated.
- The stream ends after `finished`, whose `status` is the run's: `done`, `suspended`, `failed`, `error`,
  `cancelled` and so on. A run that is not being worked on when the stream is opened (finished, or waiting for
  an approval) gets its `finished` event at once. A resumed run is a new stream.
- A comment line (`: keep-alive`) is sent every 15 seconds when nothing else is, so proxies do not close a quiet
  stream. Proxies that buffer (nginx) are told not to with `X-Accel-Buffering: no`.
- Events are not stored: open the stream before the part you want to see, or start the run with
  `POST /runs` and `"stream": true` to miss nothing. Closing the connection does not stop the run.
### `POST /runs/{run_id}/approve`

```json
{"approved": false, "reason": "cite the refund policy"}
```

Answers the approval or review a `suspended` run is waiting for, and continues it in the background.
`approved` must be a boolean. `reason` is optional and must be a string; it is recorded with a rejection, and a
`human.review` hands it to the flow. Who answered (admin or approver) is recorded in the journal.

To approve a review with a changed value, send it as `value` (JSON, any type) with `"approved": true`:

```json
{"approved": true, "value": {"title": "Refund policy, v2", "words": 180}}
```

The flow gets `edited(value)`. The value is checked against the reviewed value's type, limits included,
before the run continues: if it does not fit, or the run is waiting on `human.approve` (which takes no edit),
the answer is `400 invalid_edit` and the run keeps waiting. `value` with `"approved": false` is `400
bad_request`.

### `POST /runs/{run_id}/resume`

```json
{"rerun": false}
```

Continues a run whose status is `error` or `interrupted`. Finished steps are replayed, not re-run.
`rerun: true` also re-runs a tool call that was interrupted midway and is not marked `idempotent`. The body is
optional. Use `approve`, not `resume`, for a `suspended` run.

### `POST /runs/{run_id}/answer`

```json
{"value": 3}
```

Answers the `human.ask` a `suspended` run is waiting at, and continues it in the background. `value` is the
answer as JSON, and must fit the type the flow expects, limits included; the run's `awaiting.schema` gives it
as a JSON Schema. An answer that does not fit is `400 invalid_answer`, a missing `value` is `400 bad_request`,
and a run not waiting for an answer is `409 not_awaiting_answer`; in each case the run keeps waiting. The
approver token may answer too (see the [approver view](#approver-view)).

### `POST /runs/{run_id}/events/{name}`

```json
{"value": {"amount": 4200, "ref": "PAY-881"}}
```

Sends the event `name` (declared `event name: Type` in the run's source) to a run. `value` must fit the
event's type; for a `Unit` event it may be left out. If the run is waiting for that event in `event.wait`, it
continues in the background and the answer has `"delivered": true`. Otherwise the event is kept for the run
until it waits for it, and the answer has `"delivered": false`. An event the run does not declare, or a value
that does not fit, is `400 bad_event` and nothing is kept; a run that has ended is `409 run_ended`.

### `POST /runs/{run_id}/cancel`

Cancels a run for good, whatever it is doing; the body is optional. A waiting or queued run is `cancelled` at
once. A running one stops at its next step, and tool workers it started are stopped. A cancelled run cannot be
resumed and takes no events or answers. A run that has already ended is `409 run_ended`.

### Run summary

The body of `POST /runs`, `approve`, `resume`, hooks, and the top of `GET /runs/{run_id}`:

```json
{
  "run_id": "run_1a2b3c4d", "flow": "triage", "status": "suspended", "trigger": "api",
  "file": "/srv/app/src/main.gmd",
  "created": "2026-11-30T21:28:49+00:00", "updated": "2026-11-30T21:28:50+00:00",
  "args": {"message": "I was charged twice!"},
  "result": null, "error": null, "thread": null,
  "awaiting": {"step": "1", "kind": "approval", "asking": {"category": "billing", "urgency": "urgent"}}
}
```

- `status` is one of `queued`, `running`, `suspended`, `done`, `failed`, `error`, `interrupted`, `cancelled`.
  `done`, `failed` and `cancelled` are final; `error` and `interrupted` can be resumed; `suspended` waits for
  what `awaiting` says.
- `trigger` says what started it: `api`, `hook:<name>`, `schedule:<name>`, `cli`, `recovery`, or `eval` (a run of
  `gmd eval`, which cannot be resumed).
- `file` is the absolute path of the `.gmd` file on the server.
- `result` is the flow's return value once `done`. `error` explains a run that stopped without one.
- `thread` is the [thread](#threads) the run was started in, or `null`.
- `awaiting` is present only while `suspended`, and says what the run waits for. Its `kind` is one of:

  | `kind` | Waiting at | `asking` | Continue it with |
  |---|---|---|---|
  | `approval` | `human.approve` | the value to approve | `approve` |
  | `review` | `human.review` | the value to review | `approve` |
  | `input` | `human.ask` | the question | `answer`; `schema` is the JSON Schema of the answer |
  | `event` | `event.wait` | `{"event": "<name>"}`, with `"show"` when the wait shows a value (`event.wait("paid", 24h, url)`) | `events/<name>`, or the time running out |
  | `time` | `time.sleep` | `null` | nothing: the server wakes it |

  For `event` and `time`, `until` is when the wait ends (ISO 8601). The server resumes such a run by itself
  then; for `event.wait` the flow gets `timed_out`.
- Times are ISO 8601 in UTC, to the second.

### Threads

Agents declared with `memory N per thread` remember their questions and answers across every run started
with the same `thread` (see the [language reference](language.md#agent)), and a thread keeps the value of each
[`state`](language.md#state) its runs write. These endpoints show, set and clear what threads hold. In the path, the thread id is URL-encoded (`customer%201093`).

`GET /threads` lists every thread that has runs, memory or state, most recently used first (`state`: the
names of the states it holds):

```json
{"threads": [{"thread": "customer-1093", "runs": 4, "exchanges": 7, "agents": ["assistant"],
              "state": ["profile"], "last": "2026-12-04T09:12:03+00:00"}]}
```

`GET /threads/{thread}?agent=` shows what the thread remembers: its memory, oldest first (only one agent's
part, with `agent`), and its state by name. Each agent is shown only its own last `N` exchanges. A state's
`run_id` is the run that wrote it, or `null` when it was set from outside (`source` then says how). A thread
with no runs, no memory and no state is `404 unknown_thread`.

```json
{"thread": "customer-1093",
 "memory": [{"agent": "assistant", "run_id": "run_1a2b3c4d", "question": "You are a support assistant...",
             "answer": "Sorry about that! ...", "at": "2026-12-04T09:12:03+00:00"}],
 "state": [{"name": "profile", "value": {"name": "Dana", "plan": "pro", "escalations": 1},
            "run_id": "run_1a2b3c4d", "source": "run", "at": "2026-12-04T09:12:03+00:00"}]}
```

`PUT /threads/{thread}/state/{name}` sets the thread's value of a state, for example a CRM id before its first
run. The body is `{"value": ...}`; the value replaces the whole state and must fit the type the served files
declare for it (`404 unknown_state` if none does, `400 bad_state` if it does not fit). The answer is
`{"thread": ..., "name": ..., "value": ...}`.

`DELETE /threads/{thread}?agent=&state=` forgets what the thread remembers, memory and state, or only one
agent's memory (`agent`) and one state (`state`), and says how much it forgot:
`{"thread": "customer-1093", "forgotten": 8}`. Its runs and their steps stay. Later runs of the thread start
from nothing, and read each state's default.

### Approver view

The approver token sees only what it needs in order to decide. `GET /runs/{run_id}` and its answer to
`approve` or `answer` give the run's id, flow, status, times and `awaiting`:

```json
{"run_id": "run_1a2b3c4d", "flow": "triage", "status": "suspended",
 "created": "2026-11-30T21:28:49+00:00", "updated": "2026-11-30T21:28:50+00:00",
 "awaiting": {"step": "1", "kind": "approval", "asking": {"category": "billing", "urgency": "urgent"}}}
```

They never include the run's arguments, result, error, file or steps. For the approver, a run that is not
waiting for a person (an approval, a review or a `human.ask` answer) is `404 unknown_run`, just like a run that
does not exist, so the token learns nothing about runs it is not asked to decide. That includes `approve` and
`answer` on such a run, and runs waiting for an event or for time. The answer to `approve` or `answer` shows
the status `queued`, without `awaiting`.

## Webhooks

`[[serve.hooks]]` in `ganymede.toml` defines `POST /hooks/{name}`, which starts that hook's flow, or sends
an event to a run (see [Hooks that send an event](#hooks-that-send-an-event)).

Hooks are never unsigned. Each hook signs one of three ways, set by `signature` in its `[[serve.hooks]]` entry.

**`signature = "timestamped"` (the default).** Send two headers:

```
X-Ganymede-Timestamp: 1796074129
X-Ganymede-Signature: sha256=<hex of HMAC-SHA256(secret, "<timestamp>." + raw body)>
```

- The timestamp is Unix seconds, and it must be within 5 minutes of the server's clock either way.
- The signature covers the timestamp, so a captured delivery cannot be replayed after that window.
- The signature also serves as the idempotency key, so resending the same delivery within the window returns
  the run it already started, with `"duplicate": true`, instead of starting another. Changing an unsigned
  header such as `X-Delivery-Id` does not get around this.
- A missing, malformed or out-of-window timestamp is `401 bad_timestamp`; a wrong signature is
  `401 bad_signature`.
- Two deliveries with the same body signed in the same second count as one.

Signing from a shell:

```sh
ts=$(date +%s)
sig=$(printf '%s.%s' "$ts" "$BODY" | openssl dgst -sha256 -hmac "$SECRET" | sed 's/^.* //')
curl -X POST http://127.0.0.1:8787/hooks/ticket -H "X-Ganymede-Timestamp: $ts" \
     -H "X-Ganymede-Signature: sha256=$sig" --data-binary "$BODY"
```

**`signature = "body"`** is for senders that sign the body alone and cannot add a timestamp, such as GitHub.
- Send `X-Ganymede-Signature` or `X-Hub-Signature-256` as `sha256=<hex of HMAC-SHA256(secret, raw body)>`.
- **A body is run once.** The signature is the idempotency key, kept with no time limit, so a resend of the
  same body returns the run it already started, with `"duplicate": true`. This holds whatever delivery id
  comes with the resend, since delivery headers (`X-GitHub-Delivery`, `X-Delivery-Id` and the like) are not
  signed and are ignored. It covers GitHub's redeliveries and someone replaying a captured delivery alike.
- A sender that may send the same body twice on purpose, and wants two runs, should use `timestamped`.
- Nothing signed says when the delivery was sent, so someone who captures one can read it. Use this mode
  behind TLS.

**`signature = "stripe"`** takes Stripe's webhooks as Stripe signs them, so Stripe can call the hook directly.
- Set `secret_env` to the variable holding the endpoint's signing secret, `whsec_...` as Stripe shows it.
- Stripe sends `Stripe-Signature: t=<timestamp>,v1=<hex of HMAC-SHA256(secret, "<t>." + raw body)>`. Any `v1`
  in the header may match: while you roll the secret, Stripe signs with both. `v0` is ignored.
- The timestamp must be within 5 minutes of the server's clock, as for `timestamped`.
- **An event is sent once.** Stripe signs each retry anew, so the idempotency key is the Stripe event's `id`
  (`evt_...`) from the signed body, not the signature: a retried delivery answers `"duplicate": true`. A body
  without an `id` falls back to the signature.
- A wrong or missing header is `401 bad_signature`, an old timestamp `401 bad_timestamp`. The `X-Ganymede-*`
  headers do not open a Stripe hook.

A checkout that wakes the run that made it: the flow passes
[`run.id()`](language.md#waiting-for-people-events-and-time) to the tool that creates the Checkout Session, as
its `client_reference_id`, and waits for `paid`. In Stripe, send only `checkout.session.completed` to this
endpoint.

```toml
[[serve.hooks]]
name = "stripe-paid"
event = "paid"
flow = "buy"
signature = "stripe"
run_field = "data.object.client_reference_id"
value_field = "data.object"
secret_env = "STRIPE_WEBHOOK_SECRET"
```

**Body.** If the flow takes a single `Text` parameter, the whole body is that argument. Otherwise the body
must be a JSON object keyed by parameter name.

### Hooks that send an event

A hook with `event` instead of only `flow` sends that event to a waiting run, the way
[`POST /runs/{run_id}/events/{name}`](#post-runsrun_ideventsname) does, instead of starting one. This is for a
payment provider, a CI system or a signing service that calls back about something a run started:

```toml
[[serve.hooks]]
name = "paid"
event = "paid"                    # declared in the flow's file as `event paid: Payment`
run_field = "metadata.run_id"     # where in the JSON body the run id is
value_field = "data"              # the event's value; leave it out to send the whole body
flow = "checkout"                 # optional: only runs of this flow take it
secret_env = "PAYMENT_HOOK_SECRET"
```

- The body must be JSON. `run_field` and `value_field` are dotted paths into it; a number picks an item of a
  list (`items.0.id`). The flow puts the run id into the payment or job when it starts it, by passing
  [`run.id()`](language.md#waiting-for-people-events-and-time) to the tool that does, so the sender returns it.
- It is signed and checked exactly like any hook, and its signature is its idempotency key too: a resent
  delivery sends nothing again and answers with the run and `"duplicate": true`.
- The answer is the run's summary with `"delivered"`, as for `POST /runs/{run_id}/events/{name}`: `true` when
  the run was waiting for the event and continues now, `false` when it is kept until the run waits for it.
- No run id at `run_field`, or nothing at `value_field`, is `400 bad_body`. A run that does not exist (or, with
  `flow`, is not a run of that flow) is `404 unknown_run`. A value that does not fit the event's type is
  `400 bad_event`, and a run that has ended is `409 run_ended`. In all of these nothing is kept.
- `gmd serve` refuses to start when no served file declares the event (or, with `flow`, when that flow's file
  does not).

## Errors

Every error is JSON with a stable `code`:

```json
{"error": {"code": "unknown_flow", "message": "no served flow named `triag`. Did you mean `triage`?"}}
```

| Status | Code | Meaning |
|---|---|---|
| 400 | `bad_request` | A required field is missing or has the wrong type. |
| 400 | `invalid_answer` | `answer` with a `value` that does not fit the question's type. The run keeps waiting. |
| 400 | `bad_event` | An event the run's source does not declare, or a value that does not fit its type (sent directly or by an event hook). Nothing is kept. |
| 400 | `invalid_edit` | `approve` with a `value` that does not fit the reviewed value's type, or for a run waiting on `human.approve`. The run keeps waiting. |
| 400 | `bad_json` | The body is not a JSON object. |
| 400 | `bad_length` | `Content-Length` is missing or invalid. |
| 400 | `bad_query` | A query parameter is malformed (e.g. `limit`). |
| 400 | `bad_args` | The flow's arguments do not match its parameters or types. |
| 400 | `bad_thread` | `thread` is not a string of 1 to 200 printable characters, or is missing for a flow that may call a `memory N per thread` agent or use a `state`. |
| 400 | `bad_state` | `PUT /threads/{thread}/state/{name}` with a value that does not fit the state's type. Nothing is kept. |
| 400 | `bad_file` | `file` is outside the project folder. |
| 400 | `bad_body` | A webhook body is not UTF-8, or not the JSON object the flow needs, or an event hook's body has no run id at `run_field` or nothing at `value_field`. |
| 401 | `unauthorized` | No valid bearer token. |
| 401 | `bad_signature` | A webhook's signature is missing or wrong. |
| 401 | `bad_timestamp` | A timestamped webhook's `X-Ganymede-Timestamp` is missing, malformed, or more than 5 minutes off. |
| 403 | `forbidden` | The token's role cannot call this endpoint. |
| 403 | `bad_host` | Without tokens, the request did not address the server as loopback. |
| 404 | `not_found` | No such endpoint. |
| 404 | `unknown_flow` | No served flow has that name. |
| 404 | `unknown_run` | No run has that id. |
| 404 | `unknown_hook` | No hook has that name. |
| 404 | `unknown_thread` | No run, memory or state has that thread id. |
| 404 | `unknown_state` | No served file declares a `state` with that name. |
| 405 | `method_not_allowed` | The path exists, but not with this method. |
| 409 | `ambiguous_flow` | Several files define that flow; pass `file`. |
| 409 | `run_busy` | The run is being worked on right now, by this server or [another one sharing the journal](journal.md#who-is-working-on-a-run) (two approvals of one run reaching two servers: one wins, the other gets this); retry shortly. |
| 409 | `not_awaiting_approval` | `approve` on a run that is not waiting for one. |
| 409 | `not_awaiting_answer` | `answer` on a run that is not waiting at a `human.ask`. |
| 409 | `run_ended` | An event sent to, or `cancel` of, a run that is `done`, `failed` or `cancelled`. |
| 409 | `not_resumable` | `resume` on a run that is not `error` or `interrupted`. |
| 411 | `length_required` | The body was sent chunked; send `Content-Length`. |
| 413 | `too_large` | The body is larger than `max_body_bytes`. |
| 415 | `unsupported_media_type` | Without tokens, a `POST` did not send `Content-Type: application/json`. |
| 422 | `missing_prices` | A flow has a `cost` budget, but a model it uses has no price configured. |
| 500 | `hook_misconfigured` | The server does not have the hook's secret. |
| 500 | `journal_key` | The run is encrypted, and the server has no journal key or a different one. The message names the environment variable to set. Also returned by `approve` and `resume` when the server has a key and the run holds values that are not encrypted (started before the key was set, or changed in the file): run `gmd journal encrypt`, then try again. |
| 500 | `internal_error` | A bug. Details go to the server log, never to the client. |
