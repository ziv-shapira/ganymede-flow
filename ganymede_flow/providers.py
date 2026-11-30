"""Model providers.

`complete()` is the single method the runtime needs. AnthropicProvider talks to the
Messages API over plain urllib (no SDK dependency); MockProvider replays a script so
flows can be run and tested without a key or a network.
"""
from __future__ import annotations

import copy
import json
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field

from .errors import ProviderError


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0

    def add(self, other: "Usage") -> None:
        self.input_tokens += other.input_tokens
        self.output_tokens += other.output_tokens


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


class AnthropicProvider:
    def __init__(self, api_key: str, url: str = "https://api.anthropic.com/v1/messages",
                 timeout: float = 120.0, retries: int = 3):
        self.api_key, self.url, self.timeout, self.retries = api_key, url, timeout, retries

    def complete(self, *, model, system, messages, tools=None, max_tokens=4096, label="") -> ModelTurn:
        body = {"model": model, "max_tokens": max_tokens, "system": system, "messages": messages}
        if tools:
            body["tools"] = tools
        data = json.dumps(body).encode("utf-8")
        headers = {"content-type": "application/json", "x-api-key": self.api_key,
                   "anthropic-version": "2023-06-01"}
        payload = None
        for attempt in range(self.retries):
            req = urllib.request.Request(self.url, data=data, headers=headers, method="POST")
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    payload = json.load(resp)
                break
            except urllib.error.HTTPError as e:
                detail = e.read().decode("utf-8", "replace")
                if e.code in (429, 500, 502, 503, 529) and attempt < self.retries - 1:
                    time.sleep(2 ** attempt)
                    continue
                raise ProviderError(f"Anthropic API {e.code}: {_api_message(detail)}") from None
            except urllib.error.URLError as e:
                if attempt < self.retries - 1:
                    time.sleep(2 ** attempt)
                    continue
                raise ProviderError(f"network error: {e.reason}") from None
        if payload is None:
            raise ProviderError("no response from provider")
        return _parse(payload)


def _api_message(detail: str) -> str:
    try:
        return json.loads(detail)["error"]["message"]
    except (ValueError, KeyError, TypeError):
        return detail[:300]


def _parse(payload: dict) -> ModelTurn:
    raw, text, calls = [], [], []
    for b in payload.get("content", []):
        if b.get("type") == "text":
            text.append(b["text"])
            raw.append({"type": "text", "text": b["text"]})
        elif b.get("type") == "tool_use":
            calls.append(ToolCall(b["id"], b["name"], b.get("input") or {}))
            raw.append({"type": "tool_use", "id": b["id"], "name": b["name"], "input": b.get("input") or {}})
    u = payload.get("usage", {})
    return ModelTurn("".join(text), calls, Usage(u.get("input_tokens", 0), u.get("output_tokens", 0)),
                     raw, payload.get("stop_reason", "end_turn"))


class MockProvider:
    """Replays scripted responses per agent name.

    script = {"planner": [<json or str>, ...], "coder": [{"tool_calls": [{"name": "fs.write", "input": {...}}]}, {...}]}
    Responses are consumed in order; the last one repeats once the list is exhausted.
    """

    def __init__(self, script: dict):
        self.script = {k: list(v) for k, v in script.items()}
        self.calls: list = []
        self._used: dict = {}            # responses consumed per agent (including skipped ones): makes tool-call
        self._lock = threading.Lock()    # ids unique and stable across resumed sessions, as real API ids are

    @classmethod
    def from_file(cls, path) -> "MockProvider":
        with open(path, encoding="utf-8") as f:
            return cls(json.load(f))

    def skip(self, label: str, n: int) -> None:
        """Consume `n` scripted responses (used on resume: replayed steps already used theirs)."""
        queue = self.script.get(label, [])
        for _ in range(n):
            self._used[label] = self._used.get(label, 0) + 1
            if len(queue) > 1:
                queue.pop(0)

    def complete(self, *, model, system, messages, tools=None, max_tokens=4096, label="") -> ModelTurn:
        with self._lock:
            self.calls.append({"label": label, "model": model, "system": system, "tools": tools,
                               "messages": copy.deepcopy(messages)})
            queue = self.script.get(label)
            if not queue:
                raise ProviderError(f"mock script has no response for agent `{label}`")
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
