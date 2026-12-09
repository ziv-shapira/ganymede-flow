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

For vLLM, change `base_url` to its server, for example `http://localhost:8000/v1`, and the model to the name it
serves. `thinking` is not available with an OpenAI-compatible provider.

## Files

- `ganymede.toml`: the provider, the model alias and the zero price
- `src/triage.gmd`: the type, the agent, the flow and its test
