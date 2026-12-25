# Getting runs approved: messages and the approval page

A flow that reaches `human.approve`, `human.review` or `human.ask` suspends and waits. Two parts of
`gmd serve` get the person who should decide to the right run, with nothing else to build:

- **A message** when a run suspends: a line in Slack or Mattermost, or a JSON post to your own service.
- **An approval page**, `/approve/RUN_ID` on the server, where that person reads what is asked, then approves,
  edits, rejects or answers.

Neither gives anyone power they did not have. A message only says that a run waits. The page has no data of its
own and does everything through the [HTTP API](http-api.md), so it can do exactly what the token typed into it
can do: with the **approver token**, see a run waiting for a person and decide it, and nothing else (the
[approver view](http-api.md#approver-view)).

## Set it up

In `ganymede.toml`:

```toml
[serve]
public_url = "https://flows.example.com"     # how people reach this server; the link in a message starts with it

[[serve.notify]]
name = "ops"
url_env = "OPS_NOTIFY_URL"                   # an environment variable holding the URL to post to
format = "slack"
```

and in the environment of `gmd serve`:

```
OPS_NOTIFY_URL=https://hooks.slack.com/services/...      # an incoming webhook: the URL is a secret
GANYMEDE_APPROVER_TOKEN=...                               # what approvers type into the page
```

`gmd serve` refuses to start when a `notify` entry names a variable that is not set, a URL that is not `http` or
`https`, or a flow it does not serve, as it does for hooks. Without `public_url` it still sends messages, with
no link.

**Put TLS in front of the server** before people reach it from elsewhere ([security.md](security.md)): the approver
token and what is asked of them cross the connection.

### `[[serve.notify]]`

| Key | | |
|---|---|---|
| `name` | required | Letters, digits, `-` or `_`. Appears in the server's log, never in a message. |
| `url_env` | required | The environment variable that holds the URL. The URL is never in `ganymede.toml`: an incoming-webhook URL grants the right to post. |
| `format` | `"json"` | `"json"` posts the [object below](#the-json-message). `"slack"` posts `{"text": "..."}`, which Slack and Mattermost incoming webhooks take. |
| `on` | `["approval", "review", "input"]` | Which waits send a message: `approval` (`human.approve`, a tool that needs approval), `review`, `input` (`human.ask`), `event` (`event.wait`), `time` (`time.sleep`, a timeout). The default is the waits that need a person. |
| `flow` | all flows | Only runs of this flow. |
| `secret_env` | none | The environment variable holding a secret; with it, a `json` message is [signed](#the-json-message) like a webhook. |
| `include_value` | `false` | Put the value awaiting a decision (the question, the thing to approve) in the message. |

Any number of entries may be given, say one per team: `flow` and `on` choose who hears about what.

## What a message says

By default only that a run waits, for what, and where:

> ganymede-flow: run run_1a2b3c4d of `triage` is waiting for an approval
> https://flows.example.com/approve/run_1a2b3c4d

**The value is left out unless `include_value = true`.** What is asked of an approver is often the thing you do
not want in a chat channel (a refund's amount and customer, a draft reply). Whoever follows the link sees it
behind the approver token.

### The JSON message

```json
{"type": "run.suspended", "run_id": "run_1a2b3c4d", "flow": "triage",
 "awaiting": {"kind": "approval", "step": "1"},
 "approval_url": "https://flows.example.com/approve/run_1a2b3c4d",
 "at": "2026-12-10T09:30:00+00:00"}
```

- `awaiting.kind` is `approval`, `review`, `input`, `event` or `time`; a timed wait also has `until`.
- `approval_url` is `null` without `public_url`, and for `event` and `time` waits, which no person ends.
- `asking` (the value) is there only with `include_value`.
- With `secret_env` the post carries `X-Ganymede-Timestamp` and `X-Ganymede-Signature`, made as for
  [webhooks](http-api.md#webhooks): `sha256=` and the hex HMAC-SHA256 of `"<timestamp>." + body`.

### Delivery

A message is sent in the background right after the run suspends, once for every time a run suspends, so a run
that waits twice sends two. A delivery is tried up to three times, a little apart, when the receiver is
unreachable or answers `5xx` or `429`; any other answer, a `4xx` say, is final. A message that cannot be
delivered is logged (without the URL) and nothing else happens: the run is safe in the journal and can still be
approved by hand. A message is not a guarantee, so for something that must not be missed, also watch
`GET /runs?status=suspended`.

## The approval page

`GET /approve/RUN_ID` is the link in a message; `GET /approve` asks for a run id. The page loads with no token
and holds nothing about any run. It asks for the approver token (an admin token works too), keeps it for that
browser tab only, and then:

| The run waits at | The page offers |
|---|---|
| `human.approve`, or a tool that needs approval | the value, **Approve**, **Reject** with an optional reason |
| `human.review` | the value in an editable box: **Approve** it as it is or changed (the edit must fit the type, or the run keeps waiting and the page says why), or **Reject** with a reason |
| `human.ask` | the question and a box for the answer (JSON, except for a `Text` answer, which is taken as typed) |
| an event or a timer | nothing to do: the page says the run waits for something that is not a person |

Every decision is recorded with who made it, as it is through the API.

The page is built to leave little to attack:

- its script and style are the only ones its `Content-Security-Policy` allows, by hash, and it may connect only
  to the server it came from;
- everything a run shows is put on the page as text, never as markup;
- the token is kept in the tab's `sessionStorage`: never in a URL, a cookie or the server's log, and gone when
  the tab closes;
- it cannot be framed, and sends no `Referer`.

With `gmd serve --no-auth` there is no token to type: the page works for anyone who can reach the loopback
port, like the rest of the API.

## Seeing what flows cost and how they end

Once runs happen, `gmd runs --summary` answers "what does this flow cost and does it fail?":

```
$ gmd runs --summary --since 7d
flow                runs  done failed  fail % waiting   cost/run  total cost  tokens/run  time/run
triage               212   190     14      7%       8    $0.0412     $9.0830       3,412      6.2s
digest                14    14      0      0%       0    $0.1180     $1.6520      21,008     41.7s
```

`--since 7d` (or `12h`, `30min`) limits it to runs started within that time, `--flow NAME` to one flow and
`--thread ID` to one thread. Runs are counted by how they ended: `done`, `failed` (a failed run, or one that
stopped with an error) and `waiting` (suspended). Cost, tokens and time are **averaged over the runs that
ended**, since a run still waiting has not spent its worst case yet; time is the time spent in steps and leaves
out the time a run waited for a person, an event or the clock. A flow shows no cost when `ganymede.toml` has no
prices for its models (the cost of a model call is never guessed) or when it made no model calls. Runs started
by `gmd eval` are left out.
