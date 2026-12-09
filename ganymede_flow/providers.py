"""Model providers.

`complete()` is the single method the runtime needs. AnthropicProvider talks to the Messages API and
OpenAIProvider to any OpenAI-compatible chat completions API, both over plain urllib (no SDK dependency).
RoutingProvider sends `NAME:model` to `[providers.NAME]` from ganymede.toml. MockProvider replays a script so
flows can be run and tested without a key or a network.

The runtime always speaks the Messages API's shapes (content blocks, `tool_use`, `tool_result`); a provider for
another API translates on the way in and out.

Optional keywords of `complete()`, passed only when an agent sets them, so a provider written for an older
version keeps working: `temperature`, `thinking` (tokens of extended thinking) and `cache` (mark the stable
prefix of the request for the provider's prompt cache), and `on_text` (called with each piece of the reply's
text as it is generated: the request is then streamed; only passed when someone listens to the run's events).
"""
from __future__ import annotations

import copy
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any

from .errors import ProviderError

RETRY_STATUS = (429, 500, 502, 503, 529)


@dataclass
class Usage:
    input_tokens: int = 0               # all input, cached or not
    output_tokens: int = 0
    cache_read: int = 0                 # the part of input_tokens read from the provider's prompt cache
    cache_write: int = 0                # the part of input_tokens written to it

    def add(self, other: "Usage") -> None:
        self.input_tokens += other.input_tokens
        self.output_tokens += other.output_tokens
        self.cache_read += other.cache_read
        self.cache_write += other.cache_write


@dataclass
class ToolCall:
    id: str
    name: str            # provider-safe name (dots replaced by "__")
    input: dict


@dataclass
class ModelTurn:
    text: str = ""
    tool_calls: list = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    raw_content: list = field(default_factory=list)   # assistant blocks, replayed on the next request
    stop_reason: str = "end_turn"


def _post(url: str, body: dict, headers: dict, timeout: float, retries: int, what: str) -> dict:
    data = json.dumps(body).encode("utf-8")
    for attempt in range(retries):
        req = urllib.request.Request(url, data=data, headers={"content-type": "application/json", **headers},
                                     method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.load(resp)
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")
            if e.code in RETRY_STATUS and attempt < retries - 1:
                time.sleep(2 ** attempt)
                continue
            raise ProviderError(f"{what} {e.code}: {_api_message(detail)}") from None
        except urllib.error.URLError as e:
            if attempt < retries - 1:
                time.sleep(2 ** attempt)
                continue
            raise ProviderError(f"network error: {e.reason}") from None
    raise ProviderError("no response from provider")


def _open(url: str, body: dict, headers: dict, timeout: float, retries: int, what: str):
    """POST and return the open response, retrying as _post does: a streamed request is retried only until it is
    answered, never once its stream has begun."""
    data = json.dumps(body).encode("utf-8")
    for attempt in range(retries):
        req = urllib.request.Request(url, data=data, method="POST",
                                     headers={"content-type": "application/json", "accept": "text/event-stream",
                                              **headers})
        try:
            return urllib.request.urlopen(req, timeout=timeout)
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")
            if e.code in RETRY_STATUS and attempt < retries - 1:
                time.sleep(2 ** attempt)
                continue
            raise ProviderError(f"{what} {e.code}: {_api_message(detail)}") from None
        except urllib.error.URLError as e:
            if attempt < retries - 1:
                time.sleep(2 ** attempt)
                continue
            raise ProviderError(f"network error: {e.reason}") from None
    raise ProviderError("no response from provider")


def sse_events(lines):
    """The `data:` payloads of a server-sent-events stream, each read as JSON (a "[DONE]" ends it)."""
    data: list = []
    for raw in lines:
        line = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw
        line = line.rstrip("\r\n")
        if line.startswith("data:"):
            data.append(line[5:].removeprefix(" "))
        elif line == "" and data:
            text, data = "\n".join(data), []
            if text.strip() == "[DONE]":
                return
            try:
                yield json.loads(text)
            except ValueError:
                continue
    if data and "\n".join(data).strip() != "[DONE]":
        try:
            yield json.loads("\n".join(data))
        except ValueError:
            pass


def _stream(url, body, headers, timeout, retries, what):
    resp = _open(url, body, headers, timeout, retries, what)
    try:
        yield from sse_events(resp)
    except (OSError, urllib.error.URLError) as e:
        raise ProviderError(f"network error while streaming: {getattr(e, 'reason', e)}") from None
    finally:
        resp.close()


def collect_anthropic(events, on_text) -> dict:
    """A streamed Messages API reply put back together as the payload a plain request returns."""
    blocks: dict = {}
    usage: dict = {}
    stop = "end_turn"
    for ev in events:
        t = ev.get("type")
        if t == "message_start":
            usage.update((ev.get("message") or {}).get("usage") or {})
        elif t == "content_block_start":
            b = dict(ev.get("content_block") or {})
            if b.get("type") == "tool_use":
                b["_json"] = ""
            blocks[ev.get("index", len(blocks))] = b
        elif t == "content_block_delta":
            b, d = blocks.setdefault(ev.get("index", 0), {"type": "text", "text": ""}), ev.get("delta") or {}
            dt = d.get("type")
            if dt == "text_delta":
                b["text"] = b.get("text", "") + d.get("text", "")
                if on_text is not None and d.get("text"):
                    on_text(d["text"])
            elif dt == "input_json_delta":
                b["_json"] = b.get("_json", "") + d.get("partial_json", "")
            elif dt == "thinking_delta":
                b["thinking"] = b.get("thinking", "") + d.get("thinking", "")
            elif dt == "signature_delta":
                b["signature"] = b.get("signature", "") + d.get("signature", "")
        elif t == "message_delta":
            stop = (ev.get("delta") or {}).get("stop_reason") or stop
            usage.update({k: v for k, v in (ev.get("usage") or {}).items() if v is not None})
        elif t == "error":
            err = ev.get("error") or {}
            raise ProviderError(f"Anthropic API stream error: {err.get('message') or err}")
    content = []
    for _, b in sorted(blocks.items()):
        if b.get("type") == "tool_use":
            raw = b.pop("_json", "")
            try:
                b["input"] = json.loads(raw) if raw else (b.get("input") or {})
            except ValueError:
                b["input"] = {}
        content.append(b)
    return {"content": content, "usage": usage, "stop_reason": stop}


def collect_openai(events, on_text) -> dict:
    """A streamed chat completions reply put back together as the payload a plain request returns."""
    text, calls, finish, usage, seen = [], {}, None, None, False
    for ev in events:
        if ev.get("usage"):
            usage = ev["usage"]
        for ch in ev.get("choices") or []:
            seen = True
            d = ch.get("delta") or {}
            if d.get("content"):
                text.append(d["content"])
                if on_text is not None:
                    on_text(d["content"])
            for tc in d.get("tool_calls") or []:
                c = calls.setdefault(tc.get("index", 0), {"id": "", "type": "function",
                                                          "function": {"name": "", "arguments": ""}})
                c["id"] = tc.get("id") or c["id"]
                fn = tc.get("function") or {}
                c["function"]["name"] += fn.get("name") or ""
                c["function"]["arguments"] += fn.get("arguments") or ""
            finish = ch.get("finish_reason") or finish
    if not seen:
        return {"choices": [], "usage": usage}
    msg = {"content": "".join(text) or None}
    if calls:
        msg["tool_calls"] = [c for _, c in sorted(calls.items())]
    return {"choices": [{"message": msg, "finish_reason": finish}], "usage": usage or {}}


def _api_message(detail: str) -> str:
    try:
        err = json.loads(detail)["error"]
        return err["message"] if isinstance(err, dict) else str(err)
    except (ValueError, KeyError, TypeError):
        return detail[:300]


# ---------------------------------------------------------------- Anthropic
class AnthropicProvider:
    def __init__(self, api_key: str, url: str = "https://api.anthropic.com/v1/messages",
                 timeout: float = 120.0, retries: int = 3):
        self.api_key, self.url, self.timeout, self.retries = api_key, url, timeout, retries

    def complete(self, *, model, system, messages, tools=None, max_tokens=4096, label="",
                 temperature=None, thinking=None, cache=False, on_text=None) -> ModelTurn:
        model = model.removeprefix("anthropic:")
        body = {"model": model, "max_tokens": max_tokens, "messages": messages,
                "system": [{"type": "text", "text": system}] if cache else system}
        if tools:
            body["tools"] = tools
        if temperature is not None:
            body["temperature"] = temperature
        if thinking:
            body["thinking"] = {"type": "enabled", "budget_tokens": thinking}
        if cache:
            _mark_cache(body)
        headers = {"x-api-key": self.api_key, "anthropic-version": "2023-06-01"}
        if on_text is not None:                  # someone watches the run: stream the reply as it is written
            body["stream"] = True
            events = _stream(self.url, body, headers, self.timeout, self.retries, "Anthropic API")
            return _parse(collect_anthropic(events, on_text))
        return _parse(_post(self.url, body, headers, self.timeout, self.retries, "Anthropic API"))


def _mark_cache(body: dict) -> None:
    """Cache points: after the system prompt (with the tools before it, the same on every call of an agent), and
    after the last message, so the next round of the same call, or a `memory` agent's next call, reads the
    conversation so far from the cache. The caller's messages are copied, never changed."""
    body["system"][-1]["cache_control"] = {"type": "ephemeral"}
    if not body["messages"]:
        return
    msgs = body["messages"] = list(body["messages"])
    last = dict(msgs[-1])
    content = last["content"]
    blocks = [{"type": "text", "text": content}] if isinstance(content, str) else [dict(b) for b in content]
    if blocks:
        blocks[-1]["cache_control"] = {"type": "ephemeral"}
        last["content"] = blocks
        msgs[-1] = last


def _parse(payload: dict) -> ModelTurn:
    raw, text, calls = [], [], []
    for b in payload.get("content", []):
        t = b.get("type")
        if t == "text":
            text.append(b["text"])
            raw.append({"type": "text", "text": b["text"]})
        elif t == "tool_use":
            calls.append(ToolCall(b["id"], b["name"], b.get("input") or {}))
            raw.append({"type": "tool_use", "id": b["id"], "name": b["name"], "input": b.get("input") or {}})
        elif t in ("thinking", "redacted_thinking"):
            raw.append(dict(b))      # sent back unchanged: the API needs it to continue a turn with tool calls
    u = payload.get("usage", {})
    read, write = u.get("cache_read_input_tokens") or 0, u.get("cache_creation_input_tokens") or 0
    usage = Usage(u.get("input_tokens", 0) + read + write, u.get("output_tokens", 0), read, write)
    return ModelTurn("".join(text), calls, usage, raw, payload.get("stop_reason", "end_turn"))


# ---------------------------------------------------------------- OpenAI-compatible
class OpenAIProvider:
    """Any API compatible with OpenAI's chat completions (`POST {base_url}/chat/completions`). Such APIs cache
    on their own; cached input they report is priced with `cache_read`, or as plain input without it."""

    def __init__(self, api_key: str | None, base_url: str = "https://api.openai.com/v1", timeout: float = 120.0,
                 retries: int = 3):
        self.api_key, self.url, self.timeout, self.retries = api_key, base_url.rstrip("/") + "/chat/completions", \
            timeout, retries

    def complete(self, *, model, system, messages, tools=None, max_tokens=4096, label="",
                 temperature=None, thinking=None, cache=False, on_text=None) -> ModelTurn:
        if thinking:
            raise ProviderError(f"agent `{label}` sets `thinking`, which the OpenAI-compatible provider does not "
                                f"support; remove it or use an Anthropic model")
        body = {"model": model, "max_completion_tokens": max_tokens, "messages": to_openai_messages(system, messages)}
        if tools:
            body["tools"] = [{"type": "function", "function": {"name": t["name"], "description": t.get("description", ""),
                                                               "parameters": t["input_schema"]}} for t in tools]
        if temperature is not None:
            body["temperature"] = temperature
        headers = {"authorization": f"Bearer {self.api_key}"} if self.api_key else {}   # a local server needs none
        if on_text is not None:
            body["stream"], body["stream_options"] = True, {"include_usage": True}
            events = _stream(self.url, body, headers, self.timeout, self.retries, "OpenAI-compatible API")
            return parse_openai(collect_openai(events, on_text))
        payload = _post(self.url, body, headers, self.timeout, self.retries, "OpenAI-compatible API")
        return parse_openai(payload)


def to_openai_messages(system: str, messages: list) -> list:
    """The runtime's Messages-API conversation in chat completions form."""
    out = [{"role": "system", "content": system}] if system else []
    for m in messages:
        content = m["content"]
        if isinstance(content, str):
            out.append({"role": m["role"], "content": content})
            continue
        if m["role"] == "assistant":
            text = "".join(b.get("text", "") for b in content if b.get("type") == "text")
            calls = [{"id": b["id"], "type": "function",
                      "function": {"name": b["name"], "arguments": json.dumps(b.get("input") or {})}}
                     for b in content if b.get("type") == "tool_use"]
            msg = {"role": "assistant", "content": text or None}
            if calls:
                msg["tool_calls"] = calls
            out.append(msg)
            continue
        texts, parts = [], []
        for b in content:
            if b.get("type") == "tool_result":
                c = b.get("content", "")
                out.append({"role": "tool", "tool_call_id": b["tool_use_id"],
                            "content": c if isinstance(c, str) else json.dumps(c)})
            elif b.get("type") == "text":
                texts.append(b["text"])
                parts.append({"type": "text", "text": b["text"]})
            elif b.get("type") in ("image", "document"):
                parts.append(_openai_part(b))
        if len(parts) > len(texts):                     # images or documents: content parts, in order
            out.append({"role": "user", "content": parts})
        elif texts:
            out.append({"role": "user", "content": "".join(texts)})
    return out


def _openai_part(b: dict) -> dict:
    """An image or document block (media.py) as a chat completions content part."""
    src = b.get("source") or {}
    if src.get("type") == "text":
        return {"type": "text", "text": src.get("data", "")}
    if b["type"] == "image":
        url = src["url"] if src.get("type") == "url" else f"data:{src['media_type']};base64,{src['data']}"
        return {"type": "image_url", "image_url": {"url": url}}
    if src.get("type") == "url":
        raise ProviderError("the OpenAI-compatible provider cannot take a document by `url`; pass its `path` or "
                            "`data` instead")
    return {"type": "file", "file": {"filename": "document.pdf",
                                     "file_data": f"data:{src['media_type']};base64,{src['data']}"}}


def parse_openai(payload: dict) -> ModelTurn:
    choices = payload.get("choices") or []
    if not choices:
        raise ProviderError(f"OpenAI-compatible API returned no choices: {str(payload)[:300]}")
    msg = choices[0].get("message") or {}
    text = msg.get("content") or ""
    raw = [{"type": "text", "text": text}] if text else []
    calls = []
    for tc in msg.get("tool_calls") or []:
        fn = tc.get("function") or {}
        try:
            args = json.loads(fn.get("arguments") or "{}")
        except ValueError:
            args = {}
        if not isinstance(args, dict):
            args = {}
        calls.append(ToolCall(tc["id"], fn.get("name", ""), args))
        raw.append({"type": "tool_use", "id": tc["id"], "name": fn.get("name", ""), "input": args})
    u = payload.get("usage") or {}
    cached = ((u.get("prompt_tokens_details") or {}).get("cached_tokens")) or 0
    usage = Usage(u.get("prompt_tokens", 0), u.get("completion_tokens", 0), cached, 0)
    stop = "tool_use" if calls else {"length": "max_tokens"}.get(choices[0].get("finish_reason"), "end_turn")
    return ModelTurn(text, calls, usage, raw, stop)


# ---------------------------------------------------------------- routing
class RoutingProvider:
    """Sends `NAME:model` to the provider configured as `[providers.NAME]`, `anthropic:model` and anything else
    to Anthropic (so a model id that happens to contain `:` but names no provider is passed through whole). Each provider's key is
    read when it is first used: a missing one is a provider error, which leaves the run resumable."""

    def __init__(self, configs: dict, env=None, anthropic_key=None):
        self.configs = dict(configs)
        self.env = os.environ if env is None else env
        self.anthropic_key = anthropic_key
        self._made: dict = {}
        self._lock = threading.Lock()

    def route(self, model: str) -> tuple:
        name, sep, rest = model.partition(":")
        if sep and (name in self.configs or name == "anthropic"):
            return name, rest
        return "anthropic", model

    def _provider(self, name: str):
        with self._lock:
            if name not in self._made:
                cfg = self.configs.get(name)
                kind = cfg.kind if cfg else "anthropic"
                key_env = cfg.key_env if cfg else "ANTHROPIC_API_KEY"
                key = (self.anthropic_key if name == "anthropic" and self.anthropic_key else None) \
                    or (self.env.get(key_env) if key_env else None)
                if not key and key_env:
                    raise ProviderError(f"{key_env} is not set, so models of provider `{name}` cannot be called")
                if kind == "openai":
                    self._made[name] = OpenAIProvider(key, cfg.base_url or "https://api.openai.com/v1")
                elif cfg is not None and cfg.base_url:
                    self._made[name] = AnthropicProvider(key, cfg.base_url + "/v1/messages")
                else:
                    self._made[name] = AnthropicProvider(key)
            return self._made[name]

    def complete(self, *, model, **kw) -> ModelTurn:
        name, model_id = self.route(model)
        return self._provider(name).complete(model=model_id, **kw)


def build_provider(providers: dict | None = None, env=None, api_key: str | None = None):
    """The provider for real model calls. Without `[providers]`, Anthropic with `api_key` or ANTHROPIC_API_KEY,
    or None when neither is set (the caller says how to fix it). With `[providers]`, a RoutingProvider, which
    checks each key when that provider is first used."""
    env = os.environ if env is None else env
    if providers:
        return RoutingProvider(providers, env, api_key)
    key = api_key or env.get("ANTHROPIC_API_KEY")
    return AnthropicProvider(key) if key else None


# ---------------------------------------------------------------- mock
def _matches(when: Any, value: Any) -> bool:
    """Does a call's argument match a `when` pattern? An object matches if each key it gives matches (keys it
    leaves out match anything); anything else must be equal."""
    if isinstance(when, dict) and isinstance(value, dict):
        return all(k in value and _matches(v, value[k]) for k, v in when.items())
    return when == value


class MockProvider:
    """Replays scripted responses per agent name.

    script = {"planner": [<json or str>, ...], "coder": [{"tool_calls": [{"name": "fs.write", "input": {...}}]}, {...}]}
    Responses are consumed in order; the last one repeats once the list is exhausted.

    An entry `{"when": {"message": "..."}, "answer": <json or str>}` answers instead every call whose arguments match
    (`when` names some of the agent's parameters; a record matches on the fields it gives). The first matching
    entry answers, as often as it matches, and is not consumed; calls no `when` matches take the ordered entries.
    """

    def __init__(self, script: dict):
        self.script, self.matched = {}, {}
        for label, items in script.items():
            items = items if isinstance(items, list) else [items]
            when = [i for i in items if isinstance(i, dict) and "when" in i]
            for i in when:
                if set(i) != {"when", "answer"} or not isinstance(i["when"], dict):
                    raise ValueError(f"mock script for `{label}`: an entry with \"when\" is "
                                     f"{{\"when\": {{argument: value, ...}}, \"answer\": ...}}")
                if isinstance(i["answer"], dict) and set(i["answer"]) == {"tool_calls"}:
                    raise ValueError(f"mock script for `{label}`: a \"when\" entry gives a final answer; script tool "
                                     f"calls with ordered entries")
            self.matched[label] = when
            self.script[label] = [i for i in items if not (isinstance(i, dict) and "when" in i)]
        self.calls: list = []
        self._used: dict = {}            # responses consumed per agent (including skipped ones): makes tool-call
        self._lock = threading.Lock()    # ids unique and stable across resumed sessions, as real API ids are

    @classmethod
    def from_file(cls, path) -> "MockProvider":
        with open(path, encoding="utf-8") as f:
            return cls(json.load(f))

    def skip(self, label: str, n: int, arguments: Any = None) -> None:
        """Consume `n` scripted responses (used on resume: replayed steps already used theirs). A call whose
        `arguments` a `when` entry matches used no ordered response."""
        queue = self.script.get(label, [])
        hit = arguments is not None and any(_matches(e["when"], arguments) for e in self.matched.get(label, ()))
        for _ in range(n):
            self._used[label] = self._used.get(label, 0) + 1
            if len(queue) > 1 and not hit:
                queue.pop(0)

    def complete(self, *, model, system, messages, tools=None, max_tokens=4096, label="", arguments=None,
                 on_text=None, **options) -> ModelTurn:
        turn = self._complete(model, system, messages, tools, max_tokens, label, arguments, options)
        if on_text is not None and turn.text:        # streamed a word at a time, as a real model would
            for piece in re.findall(r"\S+\s*|\s+", turn.text):
                on_text(piece)
        return turn

    def _complete(self, model, system, messages, tools, max_tokens, label, arguments, options) -> ModelTurn:
        with self._lock:
            self.calls.append({"label": label, "model": model, "system": system, "tools": tools,
                               "max_tokens": max_tokens, "options": dict(options), "arguments": arguments,
                               "messages": copy.deepcopy(messages)})
            hit = next((e for e in self.matched.get(label, ()) if arguments is not None
                        and _matches(e["when"], arguments)), None)
            queue = self.script.get(label)
            if hit is not None:
                item = hit["answer"]
            elif not queue:
                shown = f" matching its arguments {json.dumps(arguments, ensure_ascii=False)[:200]}" \
                    if self.matched.get(label) else ""
                raise ProviderError(f"mock script has no response for agent `{label}`{shown}")
            else:
                item = queue.pop(0) if len(queue) > 1 else queue[0]
            index = self._used.get(label, 0)
            self._used[label] = index + 1
        tokens_in = len(json.dumps(messages)) // 4
        if isinstance(item, dict) and set(item) == {"tool_calls"}:
            calls, raw = [], []
            for k, tc in enumerate(item["tool_calls"]):
                call = ToolCall(f"toolu_{label}_{index}_{k}", tc["name"].replace(".", "__"), tc.get("input", {}))
                calls.append(call)
                raw.append({"type": "tool_use", "id": call.id, "name": call.name, "input": call.input})
            return ModelTurn("", calls, Usage(tokens_in, 20), raw, "tool_use")
        text = item if isinstance(item, str) else json.dumps(item)
        return ModelTurn(text, [], Usage(tokens_in, len(text) // 4), [{"type": "text", "text": text}])
