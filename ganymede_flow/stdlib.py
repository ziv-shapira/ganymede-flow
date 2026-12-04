"""Pure helpers: the `text.`, `list.`, `math.` and `map.` built-ins that only compute (docs/language.md, "Built-in
helpers"). A map is a dict with Text keys, in the order they were first added.

Nothing here is journaled, calls out or can be mocked: a helper gives the same answer for the same arguments, so
a replay recomputes it. The checker types each call (checker.Checker.helper_call); this module runs them. They
never fail for a value of the right type, except that an Int result must fit in 64 bits (as for arithmetic), and
`image.data` / `document.data` need base64 and a media type an image or document can have (media.py).
`text.of`, `list.len`, `list.append` and `list.contains` came first and live with the checker and interpreter.
"""
from __future__ import annotations

import math
import re
from typing import Any

from . import media
from .values import Variant

INT_MIN, INT_MAX = -(2 ** 63), 2 ** 63 - 1

# name -> number of arguments
HELPERS = {
    "text.len": 1, "text.lower": 1, "text.upper": 1, "text.trim": 1,
    "text.contains": 2, "text.starts_with": 2, "text.ends_with": 2,
    "text.replace": 3, "text.split": 2, "text.join": 2, "text.slice": 3,
    "text.to_int": 1, "text.to_float": 1,
    "list.slice": 3, "list.concat": 2, "list.reverse": 1, "list.sort": 1, "list.unique": 1,
    "list.sum": 1, "list.min": 2, "list.max": 2,
    "math.min": 2, "math.max": 2, "math.abs": 1, "math.round": 1, "math.floor": 1, "math.ceil": 1,
    "math.to_float": 1,
    "map.get": 2, "map.get_or": 3, "map.has": 2, "map.set": 3, "map.remove": 2,
    "map.keys": 1, "map.values": 1, "map.len": 1,
    **media.HELPERS,                 # `image.file(p)`, `document.url(u)`, ...: build an Image or a Document
}

_INT = re.compile(r"[+-]?[0-9]+")
_FLOAT = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")


def _int(v: int) -> int:
    if not INT_MIN <= v <= INT_MAX:
        raise ValueError(f"the result is too large for an Int (it must be between {INT_MIN} and {INT_MAX})")
    return v


def _to_int(t: str) -> Variant:
    s = t.strip()
    if _INT.fullmatch(s) and INT_MIN <= int(s) <= INT_MAX:
        return Variant("number", int(s))
    return Variant("not_a_number")


def _to_float(t: str) -> Variant:
    s = t.strip()
    if _FLOAT.fullmatch(s):
        f = float(s)
        if math.isfinite(f):
            return Variant("number", f)
    return Variant("not_a_number")


def _split(t: str, sep: str) -> list:
    return t.split() if sep == "" else t.split(sep)          # "" splits on runs of whitespace


def _replace(t: str, old: str, new: str) -> str:
    return t if old == "" else t.replace(old, new)


def _unique(xs: list) -> list:
    out: list = []
    for x in xs:                                             # items may be records, which do not hash
        if x not in out:
            out.append(x)
    return out


def _round(x) -> int:
    """Halves go away from zero (2.5 -> 3, -2.5 -> -3), as people round, not to even as Python does."""
    if isinstance(x, int):
        return x
    return _int(int(math.floor(x + 0.5)) if x >= 0 else -int(math.floor(-x + 0.5)))


def _sum(xs: list, as_float: bool):
    if not xs:
        return 0.0 if as_float else 0
    if as_float:
        total = math.fsum(xs)
        if not math.isfinite(total):
            raise ValueError("the result is too large for a Float")
        return total
    return _int(sum(xs))


_IMPL = {
    "text.len": len,
    "text.lower": str.lower,
    "text.upper": str.upper,
    "text.trim": str.strip,
    "text.contains": lambda t, part: part in t,
    "text.starts_with": lambda t, part: t.startswith(part),
    "text.ends_with": lambda t, part: t.endswith(part),
    "text.replace": _replace,
    "text.split": _split,
    "text.join": lambda xs, sep: sep.join(xs),
    "text.slice": lambda t, start, end: t[start:end],
    "text.to_int": _to_int,
    "text.to_float": _to_float,
    "list.slice": lambda xs, start, end: xs[start:end],
    "list.concat": lambda xs, ys: xs + ys,
    "list.reverse": lambda xs: xs[::-1],
    "list.sort": sorted,
    "list.unique": _unique,
    "list.min": lambda xs, fallback: min(xs) if xs else fallback,
    "list.max": lambda xs, fallback: max(xs) if xs else fallback,
    "math.min": min,
    "math.max": max,
    "math.abs": lambda x: _int(abs(x)) if isinstance(x, int) else abs(x),
    "math.round": _round,
    "math.floor": lambda x: x if isinstance(x, int) else _int(math.floor(x)),
    "math.ceil": lambda x: x if isinstance(x, int) else _int(math.ceil(x)),
    "math.to_float": float,
    "map.get": lambda m, key: m[key] if key in m else Variant("none"),
    "map.get_or": lambda m, key, fallback: m[key] if key in m else fallback,
    "map.has": lambda m, key: key in m,
    "map.set": lambda m, key, value: {**m, key: value},         # a new map; an existing key keeps its place
    "map.remove": lambda m, key: {k: v for k, v in m.items() if k != key},
    "map.keys": lambda m: list(m),
    "map.values": lambda m: list(m.values()),
    "map.len": len,
}


def call(name: str, args: list, *, as_float: bool = False) -> Any:
    """Run helper `name`. `as_float`: `list.sum` of a list of Floats (so an empty one gives 0.0, not 0).
    ValueError only for an Int result outside 64 bits."""
    if name == "list.sum":
        return _sum(args[0], as_float)
    if name in media.HELPERS:
        return media.run_helper(name, args)
    return _IMPL[name](*args)
