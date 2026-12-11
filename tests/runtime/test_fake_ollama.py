"""examples/local-models/fake_ollama.py stands in for Ollama when checking an install: ganymede-flow runs against it
as against a real server, for plain text, typed answers, streaming and tool calls."""
import importlib.util
import shutil
import sys
import threading
import urllib.request
from contextlib import contextmanager
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import ganymede_flow  # noqa: E402
from ganymede_flow.errors import ProviderError  # noqa: E402
from ganymede_flow.providers import OpenAIProvider  # noqa: E402

EXAMPLE = ROOT / "examples" / "local-models"
_spec = importlib.util.spec_from_file_location("fake_ollama", EXAMPLE / "fake_ollama.py")
fake = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fake)


@contextmanager
def running(**kw):
    server = fake.make_server(port=0, quiet=True, **kw)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/v1"
    finally:
        server.shutdown()
        server.server_close()


def project(tmp_path, url, gmd):
    (tmp_path / "ganymede.toml").write_text(
        f'[project]\nname = "fake"\nlanguage = "1"\n\n[models]\ndefault = "ollama:llama3.1"\n\n'
        f'[providers.ollama]\nkind = "openai"\nbase_url = "{url}"\n\n'
        f'[prices."ollama:llama3.1"]\ninput = 0.0\noutput = 0.0\n', encoding="utf-8")
    (tmp_path / "main.gmd").write_text(gmd, encoding="utf-8")
    return tmp_path


def test_a_text_flow_runs_against_it(tmp_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with running() as url:
        project(tmp_path, url, 'agent greet(name: Text) -> Text\n  { "Say hello to {name}." }\n\n'
                               'flow hello(name: Text) -> Text\n  within { cost: $0.01 }\n{\n  return greet(name)\n}\n')
        with ganymede_flow.load(tmp_path, journal=":memory:") as app:
            result = app.run("hello", "Ada")
    assert result.result.startswith("[fake llama] you said: Say hello to Ada.")


def test_the_local_models_example_gets_a_typed_ticket(tmp_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    shutil.copytree(EXAMPLE, tmp_path / "ex", ignore=shutil.ignore_patterns(".ganymede", "__pycache__"))
    toml = tmp_path / "ex" / "ganymede.toml"
    with running(models=["llama3.1"]) as url:
        toml.write_text(toml.read_text(encoding="utf-8").replace("http://localhost:11434/v1", url), encoding="utf-8")
        with ganymede_flow.load(tmp_path / "ex", journal=":memory:") as app:
            result = app.run("triage", "I was charged twice!")
    ticket = result.result
    assert ticket["category"] == "billing" and ticket["urgency"] == "routine"
    assert 0 < len(ticket["summary"]) <= 120


@pytest.mark.parametrize("schema, ok", [
    ({"type": "string", "maxLength": 3}, lambda v: v == "fak"),
    ({"type": "string", "minLength": 20}, lambda v: len(v) == 20),
    ({"type": "string", "pattern": "^(a+)+$"}, lambda v: v == "fake answer"),   # never run: it came in a request
    ({"type": "integer", "minimum": 3, "maximum": 9}, lambda v: v == 3),
    ({"type": "array", "items": {"type": "boolean"}, "minItems": 2}, lambda v: v == [False, False]),
    ({"type": "array", "items": {"type": "integer"}, "maxItems": 0}, lambda v: v == []),
    ({"anyOf": [{"type": "null"}, {"type": "object", "properties": {"variant": {"const": "Done"}},
                                   "required": ["variant"]}]}, lambda v: v == {"variant": "Done"}),
    ({"type": "object", "additionalProperties": {"type": "integer"}}, lambda v: v == {}),
])
def test_made_up_values_fit_their_schema(schema, ok):
    assert ok(fake.sample(schema))


def test_it_streams_when_asked():
    pieces = []
    with running() as url:
        turn = OpenAIProvider(None, url).complete(model="llama3.1", system="", on_text=pieces.append,
                                                  messages=[{"role": "user", "content": "one two three"}])
    assert len(pieces) > 1 and "".join(pieces) == turn.text == "[fake llama] you said: one two three"
    assert turn.usage.output_tokens == 5


@pytest.mark.parametrize("stream", [False, True])
def test_it_calls_the_first_tool_once_then_answers(stream):
    tools = [{"name": "lookup", "description": "", "input_schema": {
        "type": "object", "properties": {"id": {"type": "integer", "minimum": 7}}, "required": ["id"]}}]
    on_text = (lambda _t: None) if stream else None
    with running() as url:
        provider = OpenAIProvider(None, url)
        messages = [{"role": "user", "content": "find order 7"}]
        first = provider.complete(model="llama3.1", system="", messages=messages, tools=tools, on_text=on_text)
        [call] = first.tool_calls
        assert (call.name, call.input, first.stop_reason) == ("lookup", {"id": 7}, "tool_use")
        messages += [{"role": "assistant", "content": first.raw_content},
                     {"role": "user", "content": [{"type": "tool_result", "tool_use_id": call.id, "content": "ok"}]}]
        second = provider.complete(model="llama3.1", system="", messages=messages, tools=tools, on_text=on_text)
    assert second.tool_calls == [] and second.text.startswith("[fake llama]")


def test_a_model_it_was_not_told_about_is_not_found_as_in_ollama():
    with running(models=["llama3.1"]) as url:
        with pytest.raises(ProviderError, match='model "mistral" not found'):
            OpenAIProvider(None, url, retries=1).complete(model="mistral", system="", messages=[])
        tags = urllib.request.urlopen(url.removesuffix("/v1") + "/api/tags").read().decode()
    assert "llama3.1" in tags
