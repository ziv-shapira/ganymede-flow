# Streaming a run's events

A run can report what it is doing while it runs: which agent it calls, the model's words as they are generated,
each tool call, and how it ended. These are the run's **events**. You can read them in three ways:

| Where | How |
|---|---|
| The command line | `gmd run FILE FLOW ARGS --stream` (and `gmd resume RUN_ID --stream`): one JSON object per line on stdout |
| `gmd serve` | `POST /runs` with `"stream": true`, or `GET /runs/{run_id}/stream`: [server-sent events](http-api.md#get-runsrun_idstream) |
| Python | `for event in app.stream(flow, ...)`, or `app.run(flow, ..., on_event=f)` ([python-api.md](python-api.md)) |

```console
$ gmd run src/main.gmd triage "I was charged twice!" --stream --yes
{"type": "run", "run_id": "run_1a2b3c4d", "flow": "triage", "resumed": false}
{"type": "flow", "run_id": "run_1a2b3c4d", "flow": "triage"}
{"type": "agent_start", "run_id": "run_1a2b3c4d", "agent": "classify", "model": "claude-sonnet-5-5"}
{"type": "text", "run_id": "run_1a2b3c4d", "agent": "classify", "text": "{\"category\": "}
{"type": "text", "run_id": "run_1a2b3c4d", "agent": "classify", "text": "\"billing\"}"}
{"type": "agent", "run_id": "run_1a2b3c4d", "agent": "classify", "value": {"category": "billing"}, ...}
{"type": "finished", "run_id": "run_1a2b3c4d", "status": "done", "result": {"category": "billing"}, "message": ""}
```

## Events

Every event is a JSON object with `type` and `run_id`. In the order a run makes them:

| `type` | Other fields | When |
|---|---|---|
| `run` | `flow`, `resumed` | The run starts, or a resumed run continues (`resumed: true`). |
| `flow` | `flow` | A flow is called: the run's own flow, then each flow it calls. |
| `agent_start` | `agent`, `model` | An agent call begins. Not sent for a call answered from the journal. |
| `text` | `agent`, `text` | A piece of the model's text, as the model writes it. Joined, an agent call's pieces are what the model wrote in that turn; an agent that calls tools writes several turns. |
| `tool` | `tool`, `ok`, `seconds` | A tool call finished, from a flow or from an agent. |
| `agent` | `agent`, `value`, `input_tokens`, `output_tokens`, `seconds` | An agent call finished; `value` is its checked result. |
| `replayed` | `kind`, `name`, `value` | A step answered from the journal instead of being run again (after a resume). |
| `finished` | `status`, `result`, `message` | The run stopped: `done` (with `result`), `suspended` (waiting for a person, an event or a time), `failed`, `error`, `cancelled` or `interrupted` (with `message`). Always the last event. |

- Values (`value`, `result`) are plain JSON, as in `gmd show --json`.
- `text` is sent only when someone is listening: the model's answer is then streamed from the provider. Each
  piece is part of the model's raw answer, before it is checked against the agent's return type; the checked
  value is in the `agent` event. A mock (`--mock`) sends its scripted answers in pieces too.
- Events from `par` branches arrive as they happen, so they interleave.
- New fields may be added to an event, and new event types may appear: skip what you do not know.

## What it does not change

- Events are not stored. The journal records the run as always, so `gmd show` and `GET /runs/{run_id}` tell
  you everything afterwards.
- Streaming does not change how a run behaves, what it costs or how it is resumed. A reader that stops reading
  (a closed connection, a loop left early) does not stop the run.
- A listener that raises (`on_event`) is dropped for the rest of the run; the run goes on.
- With `--stream`, the JSON lines are all that goes to stdout: the result is the `finished` event. The exit
  code is the same as without it (0 done, 10 suspended, and so on), and the progress trace still goes to stderr.
