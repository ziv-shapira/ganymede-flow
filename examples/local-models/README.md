# local-models

Sorts a support message into a typed ticket with a model running on your own machine, through
[Ollama](https://ollama.com), [vLLM](https://docs.vllm.ai), llama.cpp or LM Studio. Nothing leaves the machine and
no API key is involved.

What it shows:

- **A provider with no key**: `[providers.ollama]` is `kind = "openai"` with a `base_url` and no `key_env`, so
  ganymede-flow sends no `Authorization` header. Models are written `ollama:llama3.1`.
- **Typed answers from a small model**: the ticket's type is sent as a JSON Schema and checked. A local model gets
  more retries (`retries: 4`, `[run] max_retries`), because small models break the schema more often.
- **A zero price**: a `cost` budget needs a price for every model, so `[prices]` says a local model costs `0.0`.
  The budgets that bound a local run are `calls` and `time`.

## Try it

```sh
gmd test                                  # no model needed
ollama pull llama3.1                      # once; needs Ollama running
gmd run src/triage.gmd triage "I was charged twice!"
```

## Check your install without a model

`fake_ollama.py` stands in for Ollama, so you can check that ganymede-flow is installed and set up right before
downloading a model. It needs only Python. Stop Ollama first if it is running, because both use port 11434.

```sh
python fake_ollama.py                     # in one terminal: a fake Ollama on http://127.0.0.1:11434
gmd run src/triage.gmd triage "I was charged twice!"     # in another
```

The run ends with a ticket, and the fake server prints each request it got, including whether an
`Authorization` header was sent (it should not be). The answers are made up:

- an agent that returns `Text` gets `[fake llama] you said: ...`;
- an agent that returns a typed value gets the simplest JSON that fits its type: the first choice of each union,
  the lowest number allowed, one item in each list. A `Text matching "..."` gets `fake answer` too, because the
  server never runs a pattern sent to it, so the run fails there unless that text matches, as with a weak model;
- an agent with tools is asked to call its first tool once, then answers;
- a watched run (`gmd serve`, events) gets its answer as a stream, as from Ollama.

`--models llama3.1` makes it refuse other models with Ollama's "not found" error, `--port` picks another port
(change `base_url` to match), and `--no-tools` turns tool calls off. It shows your setup works, not how well a
model answers: for that, use Ollama with a real model.

## Other servers

For vLLM, change `base_url` to its server, for example `http://localhost:8000/v1`, and the model to the name it
serves. `thinking` is not available with an OpenAI-compatible provider.

## Files

- `ganymede.toml`: the provider, the model alias and the zero price
- `src/triage.gmd`: the type, the agent, the flow and its test
- `fake_ollama.py`: a fake Ollama server, for checking an install without a model
