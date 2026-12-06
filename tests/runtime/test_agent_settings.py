"""P-6: an agent's `with { ... }` settings, model providers and prompt caching."""
import json
import sys
import tempfile
from decimal import Decimal
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import ganymede_flow  # noqa: E402
from ganymede_flow import doctor, providers  # noqa: E402
from ganymede_flow.agentsettings import AgentSettings, settings_of  # noqa: E402
from ganymede_flow.budget import BudgetMeter, Limits, Price, cost_micro, worst_cost_micro  # noqa: E402
from ganymede_flow.checker import Checker, check  # noqa: E402
from ganymede_flow.errors import BudgetExceeded, ProviderError  # noqa: E402
from ganymede_flow.estimate import EstimateConfig, Estimator  # noqa: E402
from ganymede_flow.parser import parse  # noqa: E402
from ganymede_flow.project import ManifestError, load_manifest  # noqa: E402
from ganymede_flow.providers import (AnthropicProvider, MockProvider, ModelTurn, OpenAIProvider,  # noqa: E402
                                     RoutingProvider, Usage, build_provider, parse_openai, to_openai_messages)

TICKET = "type Ticket = { summary: Text, urgent: Bool }\n"


def codes(src: str) -> list:
    return sorted(d.code for d in check(parse(src)))


def agent(src: str, name: str = "a"):
    chk = Checker(parse(src))
    chk.run()
    return chk, chk.callables[name]


def project(source: str, toml: str = "") -> str:
    d = tempfile.mkdtemp()
    (Path(d) / "ganymede.toml").write_text('[project]\nname = "t"\n' + toml, encoding="utf-8")
    (Path(d) / "main.gmd").write_text(source, encoding="utf-8")
    return d


def manifest(toml: str):
    d = Path(tempfile.mkdtemp())
    (d / "ganymede.toml").write_text('[project]\nname = "t"\n' + toml, encoding="utf-8")
    return load_manifest(d / "ganymede.toml")


# ---------------------------------------------------------------- syntax and checking
def test_settings_parse_in_any_clause_order():
    src = TICKET + ('agent a(m: Text) -> Ticket\n  model fast\n'
                    '  with { max_tokens: 800, rounds: 2, retries: 0, temperature: 0.2, system: "Be brief." }\n'
                    '  within { calls: 3 }\n  { "{m}" }')
    assert codes(src) == []
    assert settings_of(agent(src)[1]) == AgentSettings(800, 2, 0, 0.2, None, "Be brief.")


def test_thinking_takes_a_token_quantity_below_max_tokens():
    s = settings_of(agent('agent a(m: Text) -> Text with { thinking: 4k, max_tokens: 8k } { "{m}" }')[1])
    assert (s.thinking, s.max_tokens) == (4000, 8000)


def test_with_stays_a_record_copy_inside_flows():
    src = TICKET + ('agent a(m: Text) -> Ticket with { rounds: 1 } { "{m}" }\n'
                    'flow f(m: Text) -> Ticket {\n  let t = a(m)\n  return { t with urgent: true }\n}')
    assert codes(src) == []


@pytest.mark.parametrize("setting", ["colour: 1", "rounds: 1, rounds: 2"])
def test_unknown_or_repeated_keys_are_e086(setting):
    assert codes('agent a(m: Text) -> Text with { ' + setting + ' } { "{m}" }') == ["E086"]


@pytest.mark.parametrize("setting", [
    "rounds: 0", "rounds: 1.5", "retries: 2k", "max_tokens: 0", "max_tokens: \"big\"", "temperature: 1.5",
    "temperature: 5min", "system: 3", "thinking: 2k",                      # thinking needs max_tokens with it
    "thinking: 8k, max_tokens: 8k", "thinking: 2k, max_tokens: 8k, temperature: 0.5",
    "max_tokens: 5min", "max_tokens: $5", "thinking: 2h, max_tokens: 8k",    # quantities that are not tokens
    'rounds: "3"', 'temperature: "0.5"'])                                      # a number written as a text
def test_bad_values_are_e087(setting):
    assert codes('agent a(m: Text) -> Text with { ' + setting + ' } { "{m}" }') == ["E087"]


@pytest.mark.parametrize("value, tokens", [("1", 1), ("1.5k", 1_500), ("1m", 1_000_000), ("2.5m", 2_500_000)])
def test_token_quantities(value, tokens):
    src = 'agent a(m: Text) -> Text with { max_tokens: ' + value + ' } { "{m}" }'
    assert codes(src) == []                                                    # 1 token is the least allowed
    assert settings_of(agent(src)[1]).max_tokens == tokens


def test_thinking_without_max_tokens_suggests_room_for_the_answer():
    [d] = check(parse('agent a(m: Text) -> Text with { thinking: 2k } { "{m}" }'))
    assert d.code == "E087" and "max_tokens: 4000" in d.help


def test_a_system_prompt_is_kept_exactly_as_written():
    s = settings_of(agent('agent a(m: Text) -> Text with { system: "  Be brief.\\n" } { "{m}" }')[1])
    assert s.system == "  Be brief.\n"


def test_a_system_prompt_cannot_interpolate():
    assert codes('agent a(m: Text) -> Text with { system: "About {m}" } { "{m}" }') == ["E088"]
    assert codes('agent a(m: Text) -> Text with { system: "Reply like {\\"a\\": 1}" } { "{m}" }') == []


def test_errors_point_at_the_setting():
    [d] = check(parse('agent a(m: Text) -> Text\n  with { colour: 1 }\n  { "{m}" }'))
    assert (d.code, d.pos.line) == ("E086", 2)


# ---------------------------------------------------------------- running
RUN = TICKET + """
agent a(m: Text) -> Ticket
  with { max_tokens: 800, rounds: 2, retries: 0, temperature: 0.0, system: "You triage tickets." }
  { "Ticket: {m}" }
agent plain(m: Text) -> Text { "{m}" }
flow f(m: Text) -> Text {
  let t = a(m)
  return plain(t.summary)
}
flow careful(m: Text) -> Bool {
  match try a(m) {
    ok(t) => return t.urgent
    failed(e) => return false
  }
}
"""


def load(root: str, script: dict, **kw):
    app = ganymede_flow.load(root, provider=MockProvider(script), journal=":memory:", **kw)
    return app, app._provider


def test_calls_use_the_agents_own_settings_and_the_rest_keep_the_defaults():
    app, mock = load(project(RUN), {"a": [{"summary": "s", "urgent": True}], "plain": ["done"]})
    with app:
        assert app.run("f", "x").value() == "done"
    a_call, plain_call = mock.calls
    assert a_call["max_tokens"] == 800 and a_call["options"]["temperature"] == 0.0
    assert a_call["system"].startswith("You triage tickets.\n\nYou are `a`")
    assert plain_call["max_tokens"] == 4096 and "temperature" not in plain_call["options"]
    assert plain_call["system"].startswith("You are `plain`")


def test_retries_0_fails_on_the_first_invalid_answer():
    app, mock = load(project(RUN), {"a": ["not json", {"summary": "s", "urgent": True}]})
    with app:
        assert app.run("careful", "x").value() is False
    assert len(mock.calls) == 1


def test_rounds_limits_the_agents_model_calls():
    src = RUN.replace("retries: 0", "retries: 5")
    src += "flow direct(m: Text) -> Bool {\n  return a(m).urgent\n}\n"
    app, mock = load(project(src), {"a": ["bad", "bad", "bad", {"summary": "s", "urgent": True}]})
    with app:
        r = app.run("direct", "x")
    assert len(mock.calls) == 2 and "2 model rounds" in r.message


def test_the_estimate_uses_the_agents_own_limits():
    chk, a = agent(RUN)
    cfg = EstimateConfig()
    est = Estimator(chk, cfg)
    e = est.agent(a)
    assert e.calls == 1 and e.tout == 800                      # retries 0: one call of at most 800 tokens
    assert est.agent(chk.callables["plain"]).tout == cfg.max_tokens


# ---------------------------------------------------------------- caching and prices
def test_caching_is_asked_for_only_where_its_cost_is_known():
    priced = '[prices."claude-sonnet-5-5"]\ninput = 3.0\noutput = 15.0\n'
    cached = priced + "cache_read = 0.3\ncache_write = 3.75\n"
    for toml, expected in (("", True), (priced, False), (cached, True)):
        app, mock = load(project(RUN, toml), {"a": [{"summary": "s", "urgent": True}], "plain": ["d"]})
        with app:
            app.run("f", "x")
        assert mock.calls[0]["options"].get("cache", False) is expected, toml


def test_cache_tokens_are_priced_with_cache_prices_or_as_input():
    p = Price(Decimal("3"), Decimal("15"), Decimal("0.3"), Decimal("3.75"))
    # 1000 input of which 600 read and 100 written; 10 output
    assert cost_micro(p, 1000, 10, cache_read=600, cache_write=100) == 300 * 3 + 600 * 0.3 + 100 * 3.75 + 10 * 15
    plain = Price(Decimal("3"), Decimal("15"))
    assert cost_micro(plain, 1000, 10, cache_read=600) == 1000 * 3 + 10 * 15      # never priced lower
    assert worst_cost_micro(p, 1000, 10) == 1000 * 3.75 + 10 * 15             # a write costs more than input


def test_a_budget_assumes_every_input_token_may_be_written_to_the_cache():
    p = Price(Decimal("1"), Decimal("1"), Decimal("0.1"), Decimal("2"))
    meter = BudgetMeter({"m": p})
    with meter.scope("flow", Limits(cost=15_000)):
        meter.preflight("m", 6000, 1000)                       # 6000 * 2 + 1000 = 13,000 fits
        with pytest.raises(BudgetExceeded):
            meter.preflight("m", 7500, 1000)                   # 16,000 does not; at the input price it would


def test_cache_prices_come_both_or_neither():
    m = manifest('[prices."x"]\ninput = 1\noutput = 2\ncache_read = 0.1\ncache_write = 1.25\n')
    assert m.prices["x"].caches
    with pytest.raises(ManifestError, match="both"):
        manifest('[prices."x"]\ninput = 1\noutput = 2\ncache_read = 0.1\n')
    with pytest.raises(ManifestError):
        manifest('[prices."x"]\ninput = 1\noutput = 2\nspeed = 3\n')


# ---------------------------------------------------------------- providers in ganymede.toml
def test_providers_are_read_from_the_manifest():
    m = manifest('[providers.openai]\n[providers.local]\nkind = "openai"\nkey_env = "LOCAL_KEY"\n'
                 'base_url = "http://localhost:8000/v1/"\n')
    assert (m.providers["openai"].kind, m.providers["openai"].key_env) == ("openai", "OPENAI_API_KEY")
    assert m.providers["local"].base_url == "http://localhost:8000/v1"
    assert m.warnings == []


@pytest.mark.parametrize("toml", [
    '[providers.x]\nkey_env = "K"\n',                         # no kind, and the name is not one
    '[providers.x]\nkind = "gemini"\nkey_env = "K"\n',
    '[providers.local]\nkind = "openai"\n',                    # no key_env, and not the provider's own name
    '[providers.x]\nkind = "openai"\nkey_env = "K"\nbase_url = "ftp://x"\n',
    '[providers.x]\nkind = "openai"\nkey_env = "K"\napi_key = "sk-..."\n',
    '[providers.Big]\nkind = "openai"\nkey_env = "K"\n'])
def test_bad_provider_entries_are_manifest_errors(toml):
    with pytest.raises(ManifestError):
        manifest(toml)


class Recorder:
    def __init__(self, name):
        self.name, self.seen = name, []

    def complete(self, *, model, **kw):
        self.seen.append(model)
        return ModelTurn("ok")


def test_routing_sends_a_named_provider_its_models_and_the_rest_to_anthropic():
    from ganymede_flow.project import ProviderConfig
    r = RoutingProvider({"openai": ProviderConfig("openai", "openai", "OPENAI_API_KEY")}, env={})
    assert r.route("openai:gpt-x") == ("openai", "gpt-x")
    assert r.route("anthropic:claude-x") == ("anthropic", "claude-x")
    assert r.route("claude-sonnet-5-5") == ("anthropic", "claude-sonnet-5-5")
    assert r.route("vendor.model:0") == ("anthropic", "vendor.model:0")     # not a provider: passed through whole
    with pytest.raises(ProviderError, match="OPENAI_API_KEY is not set"):
        r.complete(model="openai:gpt-x", system="", messages=[])


def test_build_provider_without_providers_needs_the_anthropic_key():
    assert build_provider(None, env={}) is None
    assert isinstance(build_provider(None, env={"ANTHROPIC_API_KEY": "k"}), AnthropicProvider)
    assert isinstance(build_provider({"x": object()}, env={}), RoutingProvider)


def test_doctor_reports_provider_keys_without_showing_them():
    m = manifest('[providers.openai]\n')
    [ok] = doctor.check_providers(m, {"OPENAI_API_KEY": "sk-secret"})
    [missing] = doctor.check_providers(m, {})
    assert ok.status == "ok" and "sk-secret" not in ok.text
    assert missing.status == "warn" and "OPENAI_API_KEY" in missing.text


# ---------------------------------------------------------------- what is sent over the wire
def captured(monkeypatch, response: dict) -> list:
    sent = []

    def fake_post(url, body, headers, timeout, retries, what):
        sent.append((url, json.loads(json.dumps(body)), headers))
        return response

    monkeypatch.setattr(providers, "_post", fake_post)
    return sent


ANTHROPIC_REPLY = {"content": [{"type": "thinking", "thinking": "hmm", "signature": "s"},
                               {"type": "text", "text": "hi"}],
                   "usage": {"input_tokens": 10, "output_tokens": 5, "cache_read_input_tokens": 100,
                             "cache_creation_input_tokens": 20}}


def test_anthropic_marks_cache_points_without_changing_the_conversation(monkeypatch):
    sent = captured(monkeypatch, ANTHROPIC_REPLY)
    messages = [{"role": "user", "content": "q"}]
    turn = AnthropicProvider("k").complete(model="anthropic:m", system="sys", messages=messages, cache=True,
                                           temperature=0.5, thinking=None)
    _, body, _ = sent[0]
    assert body["model"] == "m" and body["temperature"] == 0.5 and "thinking" not in body
    assert body["system"] == [{"type": "text", "text": "sys", "cache_control": {"type": "ephemeral"}}]
    assert body["messages"][-1]["content"][-1]["cache_control"] == {"type": "ephemeral"}
    assert messages == [{"role": "user", "content": "q"}]                    # the runtime's copy is untouched
    assert turn.usage == Usage(130, 5, 100, 20)                                 # input counts cached tokens too
    assert turn.raw_content[0]["type"] == "thinking"                           # sent back on the next round


def test_anthropic_without_cache_or_thinking_sends_what_it_always_did(monkeypatch):
    sent = captured(monkeypatch, ANTHROPIC_REPLY)
    AnthropicProvider("k").complete(model="m", system="sys", messages=[{"role": "user", "content": "q"}])
    _, body, _ = sent[0]
    assert body == {"model": "m", "max_tokens": 4096, "system": "sys", "messages": [{"role": "user", "content": "q"}]}
    AnthropicProvider("k").complete(model="m", system="s", messages=[], thinking=2000)
    assert sent[1][1]["thinking"] == {"type": "enabled", "budget_tokens": 2000}


def test_openai_conversations_are_translated_both_ways(monkeypatch):
    reply = {"choices": [{"message": {"content": None, "tool_calls": [
        {"id": "c1", "type": "function", "function": {"name": "fs__read", "arguments": '{"path": "a"}'}}]},
        "finish_reason": "tool_calls"}],
        "usage": {"prompt_tokens": 50, "completion_tokens": 7, "prompt_tokens_details": {"cached_tokens": 30}}}
    sent = captured(monkeypatch, reply)
    messages = [{"role": "user", "content": "q"},
                {"role": "assistant", "content": [{"type": "text", "text": "looking"},
                                                  {"type": "tool_use", "id": "c0", "name": "fs__read",
                                                   "input": {"path": "b"}}]},
                {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "c0", "content": "B"}]}]
    tools = [{"name": "fs__read", "description": "d", "input_schema": {"type": "object"}}]
    turn = OpenAIProvider("k", "http://h/v1/").complete(model="gpt", system="sys", messages=messages,
                                                       tools=tools, max_tokens=99, temperature=0.1, cache=True)
    url, body, headers = sent[0]
    assert url == "http://h/v1/chat/completions" and headers == {"authorization": "Bearer k"}
    assert body["max_completion_tokens"] == 99 and body["temperature"] == 0.1
    assert body["tools"][0]["function"] == {"name": "fs__read", "description": "d", "parameters": {"type": "object"}}
    assert [m["role"] for m in body["messages"]] == ["system", "user", "assistant", "tool"]
    assert body["messages"][2]["tool_calls"][0]["function"]["arguments"] == '{"path": "b"}'
    assert body["messages"][3] == {"role": "tool", "tool_call_id": "c0", "content": "B"}
    assert turn.tool_calls[0].input == {"path": "a"} and turn.stop_reason == "tool_use"
    assert turn.raw_content == [{"type": "tool_use", "id": "c1", "name": "fs__read", "input": {"path": "a"}}]
    assert turn.usage == Usage(50, 7, 30, 0)


def test_openai_refuses_thinking():
    with pytest.raises(ProviderError, match="thinking"):
        OpenAIProvider("k").complete(model="m", system="", messages=[], thinking=1000, label="a")


def test_openai_text_answers_and_empty_replies():
    turn = parse_openai({"choices": [{"message": {"content": "hi"}, "finish_reason": "length"}]})
    assert (turn.text, turn.stop_reason) == ("hi", "max_tokens")
    with pytest.raises(ProviderError):
        parse_openai({"choices": []})
    assert to_openai_messages("", [{"role": "user", "content": "q"}]) == [{"role": "user", "content": "q"}]


# ---------------------------------------------------------------- providers written before settings existed
class OldProvider:
    """A custom provider (Project(provider=...)) whose complete() predates the optional keywords."""

    def __init__(self):
        self.calls = 0

    def complete(self, *, model, system, messages, tools=None, max_tokens=4096, label=""):
        self.calls += 1
        return ModelTurn('{"summary": "s", "urgent": false}' if label == "a" else "done",
                         usage=Usage(10, 10))


def test_an_older_provider_still_works_and_refuses_settings_it_cannot_take():
    src = RUN.replace("temperature: 0.0, ", "")
    old = OldProvider()
    with ganymede_flow.load(project(src), provider=old, journal=":memory:") as app:
        assert app.run("f", "x").value() == "done"           # no `cache` keyword sent to it
    with ganymede_flow.load(project(RUN), provider=OldProvider(), journal=":memory:") as app:
        r = app.run("f", "x")
    assert r.status == "error" and "temperature" in r.message
