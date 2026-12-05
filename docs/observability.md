# Traces with OpenTelemetry

ganymede-flow can send a trace of every run to an [OpenTelemetry](https://opentelemetry.io/) collector, so runs show
up next to the rest of your system in Jaeger, Grafana Tempo, Honeycomb, Datadog or any other tool that accepts
OTLP. Nothing needs installing: the traces are sent as OTLP over HTTP (JSON) with Python's standard library.

It is off until you name a collector, with the standard OpenTelemetry environment variables:

| Variable | Meaning |
|---|---|
| `OTEL_EXPORTER_OTLP_ENDPOINT` | The collector's base URL, e.g. `http://localhost:4318`. Traces go to `/v1/traces` under it. |
| `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT` | The full URL to send traces to, used as it is. Wins over the one above. |
| `OTEL_EXPORTER_OTLP_HEADERS` | Headers to send, as `key=value,key2=value2` (values URL-encoded). For a vendor's API key, say. |
| `OTEL_SERVICE_NAME` | The `service.name` of the traces. Default: `ganymede`. |
| `OTEL_SDK_DISABLED` | `true` turns sending off, whatever else is set. |

```console
$ export OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4318
$ gmd run src/main.gmd triage "I was charged twice!"
```

It works the same for `gmd run`, `gmd resume`, `gmd serve` and the Python API.

## What a trace holds

One trace per run. Its spans:

| Span | Parent | Attributes |
|---|---|---|
| `run FLOW`, or `resume FLOW` | none: the root | `ganymede.run_id`, `ganymede.flow`, `ganymede.resumed`, `ganymede.status` |
| `agent NAME` | the agent that called it, else the run | `ganymede.agent`, `gen_ai.operation.name` (`chat`), `gen_ai.request.model`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens` |
| `tool NAME` | the agent that called it, else the run | `ganymede.tool` |

- A span's status is an error when the run failed (`failed`, `error`, `cancelled`, `interrupted`), when a tool
  call failed, or when the run stopped in the middle of an agent call. A run that is `suspended`, waiting for a
  person, is not an error.
- The trace id comes from the run id. When a suspended run is resumed, later and in another process even, its
  `resume FLOW` span joins the same trace as the first part.
- Calls in `par` branches hang off the run, not off each other.

**No content is sent.** Prompts, model answers, arguments, results and error messages of tools stay in the
journal. A trace holds names, models, token counts, times and statuses, plus the message of a failed run (the
first 500 characters), which can quote a value; turn sending off for flows whose failure messages must not
leave the machine.

## When the collector is down

The spans of a run are sent in one request when the run stops (done, suspended or failed), from a background
thread, so a slow collector does not slow a run. If it cannot be reached, a warning is printed on stderr once
per endpoint and the run carries on as if nothing were configured. `gmd run` waits up to 10 seconds for the
request before it exits, so a short-lived process does not drop its trace.
