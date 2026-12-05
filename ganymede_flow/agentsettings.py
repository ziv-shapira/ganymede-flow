"""An agent's `with { ... }`: how its model calls are made.

    agent classify(message: Text) -> Ticket
      with { max_tokens: 800, rounds: 2, temperature: 0.0, system: "You triage support tickets." }
      { "..." }

Every key is optional; a key left out takes the project's `[run]` value (or the built-in default). Parsing never
raises, so the checker can report every problem (E086 unknown or repeated key, E087 bad value, E088 a `system`
text that interpolates).
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

KEYS = ("max_tokens", "rounds", "retries", "temperature", "thinking", "system")
_COUNT = re.compile(r"^\d+$")
_TOKENS = re.compile(r"^(\d+(?:\.\d+)?)([km]?)$")
_FLOAT = re.compile(r"^\d+(?:\.\d+)?$")


@dataclass(frozen=True)
class AgentSettings:
    max_tokens: Optional[int] = None    # output allowance per model call, thinking included
    rounds: Optional[int] = None        # model calls one call of this agent may make
    retries: Optional[int] = None       # invalid answers retried before the call fails
    temperature: Optional[float] = None
    thinking: Optional[int] = None      # tokens of extended thinking per model call, within max_tokens
    system: Optional[str] = None        # a fixed system prompt, before ganymede-flow's own instructions


def _tokens(text: str) -> int:
    m = _TOKENS.match(text)
    if not m:
        raise ValueError
    return int(float(m.group(1)) * {"": 1, "k": 1_000, "m": 1_000_000}[m.group(2)])


def parse_settings(settings: list) -> tuple:
    """[nodes.Setting] -> (AgentSettings, [(code, Setting, message, help)])."""
    from .checker import INTERP

    values, problems, seen = {}, [], set()

    def bad(s, msg, help_=None):
        problems.append(("E087", s, msg, help_))

    for s in settings or []:
        if s.key not in KEYS:
            problems.append(("E086", s, f"unknown agent setting `{s.key}`", f"valid keys: {', '.join(KEYS)}"))
            continue
        if s.key in seen:
            problems.append(("E086", s, f"agent setting `{s.key}` is given twice", None))
            continue
        seen.add(s.key)
        text = s.text                   # a text exactly as written; numbers are single tokens, with no spaces
        if s.key == "system":
            if s.kind != "text":
                bad(s, "`system` must be a text in quotes", 'system: "You are ..."')
                continue
            m = INTERP.search(text)
            if m:
                problems.append(("E088", s, f"`system` cannot insert `{{{m.group(1)}}}`: a system prompt is the "
                                            f"same on every call", "put values that change in the prompt body"))
                continue
            values["system"] = text
        elif s.kind == "text":
            bad(s, f"`{s.key}` takes a number, not a text")
        elif s.key in ("rounds", "retries"):
            lowest = 1 if s.key == "rounds" else 0
            if not _COUNT.match(text) or int(text) < lowest:
                bad(s, f"`{s.key}` must be a whole number of at least {lowest}, got `{text}`")
                continue
            values[s.key] = int(text)
        elif s.key in ("max_tokens", "thinking"):
            try:
                n = _tokens(text)
            except ValueError:
                bad(s, f"`{s.key}` must be a number of tokens, optionally with k (8k), got `{text}`")
                continue
            if n < 1:
                bad(s, f"`{s.key}` must be at least 1 token")
                continue
            values[s.key] = n
        else:                                                         # temperature
            if not _FLOAT.match(text) or not 0.0 <= float(text) <= 1.0:
                bad(s, f"`temperature` must be a number from 0.0 to 1.0, got `{text}`")
                continue
            values["temperature"] = float(text)

    by_key = {s.key: s for s in settings or []}
    if "thinking" in values:
        if "temperature" in values:
            bad(by_key["temperature"], "`temperature` cannot be combined with `thinking`",
                "models that think choose their own sampling; drop one of the two")
            values.pop("temperature")
        if "max_tokens" not in values:
            if "max_tokens" not in by_key:
                bad(by_key["thinking"], "`thinking` needs `max_tokens` in the same `with`, above it",
                    f"e.g. with {{ thinking: {by_key['thinking'].text}, max_tokens: "
                    f"{values['thinking'] + 2000} }}")
            values.pop("thinking")
        elif values["thinking"] >= values["max_tokens"]:
            bad(by_key["thinking"], f"`thinking` ({values['thinking']:,}) must be below `max_tokens` "
                                    f"({values['max_tokens']:,}), which includes it",
                "raise `max_tokens` to leave room for the answer")
            values.pop("thinking")
    return AgentSettings(**values), problems


def settings_of(agent) -> AgentSettings:
    """The agent's valid settings (the checker has already reported any invalid ones)."""
    return parse_settings(getattr(agent, "settings", None) or [])[0]
