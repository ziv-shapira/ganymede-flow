"""Runtime values.

Text -> str, Int -> int, Float -> float, Bool -> bool, Unit -> None, [T] -> list, [Text: T] -> dict,
record -> dict, variant -> Variant (`none` is Variant("none"), JSON's null).

In a union, a Text, number, Bool, list or map is the value itself; so is a record when no other member of the union
is a record or a variant besides `none` (`Profile?`). Other records in a union are tagged: Variant("Diff", {...}).
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Variant:
    name: str
    payload: Any = None

    def __repr__(self) -> str:
        return self.name if self.payload is None else f"{self.name}({short(self.payload, 40)})"


def to_jsonable(v: Any) -> Any:
    if isinstance(v, Variant):
        if v.payload is None:
            return None if v.name == "none" else v.name
        return {"variant": v.name, "value": to_jsonable(v.payload)}
    if isinstance(v, dict):
        return {k: to_jsonable(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [to_jsonable(x) for x in v]
    return v


def render(v: Any) -> str:
    """Text as-is, everything else as JSON. Used for prompt interpolation."""
    if isinstance(v, str):
        return v
    return json.dumps(to_jsonable(v), ensure_ascii=False)


def short(v: Any, n: int = 60) -> str:
    s = json.dumps(to_jsonable(v), ensure_ascii=False) if not isinstance(v, str) else json.dumps(v, ensure_ascii=False)
    s = s.replace("\n", " ")
    return s if len(s) <= n else s[: n - 1] + "…"


def encode(v: Any) -> Any:
    """Lossless JSON form used by the journal (Variants are tagged so they survive a round trip)."""
    if isinstance(v, Variant):
        return {"$variant": v.name, "payload": encode(v.payload)}
    if isinstance(v, dict):
        return {k: encode(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [encode(x) for x in v]
    return v


def decode(v: Any) -> Any:
    if isinstance(v, dict):
        if "$variant" in v:
            return Variant(v["$variant"], decode(v.get("payload")))
        return {k: decode(x) for k, x in v.items()}
    if isinstance(v, list):
        return [decode(x) for x in v]
    return v
