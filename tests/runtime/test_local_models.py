"""A local model server (Ollama, vLLM, llama.cpp) speaks OpenAI's chat completions API and needs no key: an
OpenAI-compatible provider with a base_url may leave key_env out, and then sends no Authorization header."""
import json
import sys
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import ganymede_flow  # noqa: E402
from ganymede_flow import doctor  # noqa: E402
from ganymede_flow.errors import ProviderError  # noqa: E402
from ganymede_flow.project import ManifestError, load_manifest  # noqa: E402
from ganymede_flow.providers import OpenAIProvider, RoutingProvider  # noqa: E402

LOCAL = '[providers.local]\nkind = "openai"\nbase_url = "http://localhost:11434/v1"\n'


def manifest(tmp_path, toml):
    (tmp_path / "ganymede.toml").write_text('[project]\nname = "t"\n' + toml, encoding="utf-8")
    return load_manifest(tmp_path / "ganymede.toml")


@contextmanager
def local_server(answer):
    """A stand-in for Ollama: answers every chat completion with `answer` and records what it was sent."""
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            seen.append({"path": self.path, "headers": dict(self.headers.items()),
                         "body": json.loads(self.rfile.read(int(self.headers["Content-Length"])))})
            payload = json.dumps({"choices": [{"message": {"role": "assistant", "content": answer},
                                               "finish_reason": "stop"}],
                                  "usage": {"prompt_tokens": 7, "completion_tokens": 3}}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/v1", seen
    finally:
        server.shutdown()
        server.server_close()


def test_a_provider_with_a_base_url_may_leave_key_env_out(tmp_path):
    m = manifest(tmp_path, LOCAL)
    assert m.providers["local"].key_env is None
    assert m.providers["local"].base_url == "http://localhost:11434/v1"


@pytest.mark.parametrize("toml", [
    '[providers.local]\nkind = "openai"\n',                                         # no base_url: that is OpenAI itself
    '[providers.local]\nkind = "anthropic"\nbase_url = "http://localhost:1"\n',     # only OpenAI-compatible servers
    '[providers.local]\nkind = "openai"\nkey_env = ""\nbase_url = "http://localhost:1"\n'])
def test_a_key_may_not_be_left_out_anywhere_else(tmp_path, toml):
    with pytest.raises(ManifestError, match="key_env"):
        manifest(tmp_path, toml)


def test_doctor_says_a_local_provider_needs_no_key(tmp_path):
    [check] = doctor.check_providers(manifest(tmp_path, LOCAL), {})
    assert check.status == "ok" and "no key needed" in check.text


def test_routing_builds_a_keyless_provider_without_asking_the_environment(tmp_path):
    r = RoutingProvider(manifest(tmp_path, LOCAL).providers, env={})
    assert isinstance(r._provider("local"), OpenAIProvider) and r._provider("local").api_key is None


def test_a_provider_with_a_named_key_still_fails_when_the_key_is_missing(tmp_path):
    toml = LOCAL + 'key_env = "LOCAL_KEY"\n'
    r = RoutingProvider(manifest(tmp_path, toml).providers, env={})
    with pytest.raises(ProviderError, match="LOCAL_KEY is not set"):
        r.complete(model="local:llama3.1", system="", messages=[])


def test_a_flow_runs_against_a_local_server_with_no_key_and_sends_no_authorization(tmp_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with local_server("Hello from the local model") as (url, seen):
        (tmp_path / "ganymede.toml").write_text(
            f'[project]\nname = "local"\nlanguage = "1"\n\n[models]\nlocal = "ollama:llama3.1"\n\n'
            f'[providers.ollama]\nkind = "openai"\nbase_url = "{url}"\n\n'
            f'[prices."ollama:llama3.1"]\ninput = 0.0\noutput = 0.0\n', encoding="utf-8")
        (tmp_path / "main.gmd").write_text(
            'agent greet(name: Text) -> Text\n  model local\n  { "Say hello to {name}." }\n\n'
            'flow hello(name: Text) -> Text\n  within { cost: $0.01 }\n{\n  return greet(name)\n}\n', encoding="utf-8")
        with ganymede_flow.load(tmp_path, journal=":memory:") as app:
            result = app.run("hello", "Ada")
    assert result.result == "Hello from the local model"
    [request] = seen
    assert request["path"] == "/v1/chat/completions"
    assert request["body"]["model"] == "llama3.1"
    assert "Authorization" not in request["headers"] and "authorization" not in request["headers"]
