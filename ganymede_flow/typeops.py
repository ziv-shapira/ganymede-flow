"""Turn declared Ganymede types into JSON Schemas and validate model output against them.

Encoding of union types in JSON:
  * enum-like unions (every alternative is a bare name, e.g. `low | medium | high`)
        -> a plain string: "low"
  * everything else (e.g. `approved | rejected(Text)`, `Diff | Abort`)
        -> {"variant": "<name>", "value": <payload>}   ("value" omitted for bare alternatives)
"""
from __future__ import annotations

import functools
import json
import re
from typing import Any, Optional

from . import nodes as N
from .values import Variant, short

PRIMS = {"Text", "Int", "Float", "Bool", "Unit"}
MAX_DEPTH = 12


class ValidationError(Exception):
    pass


# ---------- `matching "regex"`: a subset of regex that JSON Schema (ECMA-262) and Python read the same way ----------
_ESCAPES_OK = set("dDwWsSbBnrtfv0123456789xu") | set(r"\.^$|?*+()[]{}/-")


def regex_problem(pattern: str) -> Optional[str]:
    """Why `pattern` is not in the portable subset, or None if it is. The model sees the pattern in a JSON
    Schema (ECMA-262 regex) and Ganymede checks answers with Python's `re`, so only syntax both read the same
    way is allowed: no inline flags, named groups, lookbehind, atomic or possessive groups, `\\A`/`\\Z`, or
    other escapes only one side knows."""
    i, in_class = 0, False
    while i < len(pattern):
        ch = pattern[i]
        if ch == "\\":
            nxt = pattern[i + 1] if i + 1 < len(pattern) else ""
            if nxt not in _ESCAPES_OK:
                return f"`\\{nxt}` is not read the same way by JSON Schema and Python" if nxt else \
                    "the pattern ends with a lone `\\`"
            i += 2
            continue
        if in_class:
            in_class = ch != "]"
        elif ch == "[":
            in_class = True
            if pattern.startswith("[]", i) or pattern.startswith("[^]", i):
                return "`[]` and `[^]` are read differently by JSON Schema and Python; escape the `]`"
        elif ch == "(" and pattern.startswith("(?", i) and pattern[i + 2:i + 3] not in (":", "=", "!"):
            return f"`{pattern[i:i + 3]}` is not read the same way by JSON Schema and Python; " \
                   f"only `(?:`, `(?=` and `(?!` are"
        elif ch in "*+?}" and pattern[i + 1:i + 2] == "+":
            return "possessive quantifiers (`*+`, `++`, `?+`) are not part of JSON Schema patterns"
        elif ch == "{" and pattern.startswith("{,", i):
            return "`{,n}` means a repeat in Python but literal text in JSON Schema; write `{0,n}`"
        i += 1
    try:
        re.compile(pattern)
    except re.error as e:
        return f"not a valid regex: {e}"
    return None


@functools.lru_cache(maxsize=256)
def compile_pattern(pattern: str):
    """A portable pattern compiled for Python so it matches as JSON Schema does: `\\d` and `\\w` are ASCII, and
    `$` (outside a class) means the very end of the text, not also before a final newline."""
    out, i, in_class = [], 0, False
    while i < len(pattern):
        ch = pattern[i]
        if ch == "\\":
            out.append(pattern[i:i + 2])
            i += 2
            continue
        if in_class:
            in_class = ch != "]"
        elif ch == "[":
            in_class = True
        elif ch == "$":
            ch = r"\Z"
        out.append(ch)
        i += 1
    return re.compile("".join(out), re.ASCII)


class TypeEnv:
    def __init__(self, types: dict):
        self.types = types

    # ---------- classification ----------
    @staticmethod
    def _is_list(name: str) -> bool:
        return name.startswith("[") and name.endswith("]")

    def _is_typename(self, name: str) -> bool:
        return name in PRIMS or name in self.types or self._is_list(name)

    def is_enum(self, tx: list) -> bool:
        return bool(tx) and all(v.payload is None and not self._is_typename(v.name) for v in tx)

    def base_name(self, tx: list):
        """Follow single-name aliases (`type Path = Text`); None if tx is a real union/record."""
        seen = 0
        while len(tx) == 1 and tx[0].payload is None and seen < MAX_DEPTH:
            d = self.types.get(tx[0].name)
            if d is not None and d.variants is not None and len(d.variants) == 1:
                tx, seen = d.variants, seen + 1
            else:
                return tx[0].name
        return None

    def is_text(self, tx: list) -> bool:
        return self.base_name(tx) == "Text"

    def is_unit(self, tx: list) -> bool:
        return self.base_name(tx) == "Unit"

    @staticmethod
    def _items(name: str) -> list:
        """A list type's item type, as a union: "[low | high]" -> [Variant(low), Variant(high)]."""
        return [N.Variant(p) for p in N.list_parts(name)]

    def _inner(self, v: N.Variant):
        return v.payload or (v.name if self._is_typename(v.name) else None)

    def flatten(self, tx: list, depth: int = 0) -> list:
        """A union whose alternatives include other unions, with those expanded in place, as the checker sees
        it: with `type Verdict = approved | rejected(Text)`, `Verdict | timeout` is
        `approved | rejected(Text) | timeout`. Records and single-type aliases stay as they are."""
        if len(tx) < 2 or depth > MAX_DEPTH:
            return tx
        out = []
        for v in tx:
            d = self.types.get(v.name) if v.payload is None and not v.limits else None
            if d is not None and d.variants is not None and (len(d.variants) > 1 or d.variants[0].payload):
                out += self.flatten(d.variants, depth + 1)
            else:
                out.append(v)
        return out

    # ---------- limits ----------
    def base(self, name: str) -> str:
        """What a type name finally is, through aliases: `Text`, a list type, a record or union name."""
        seen = 0
        while name in self.types and seen < MAX_DEPTH:
            d = self.types[name]
            if d.variants is None or len(d.variants) != 1 or d.variants[0].payload is not None:
                return name
            name, seen = d.variants[0].name, seen + 1
        return name

    def limit_schema(self, name: str, lims: Optional[N.Limits]) -> dict:
        """The JSON Schema keywords for `lims` on the type `name`."""
        out = {}
        if not lims:
            return out
        is_list = self._is_list(self.base(name))
        if lims.min is not None:
            out["minItems" if is_list else "minLength"] = lims.min
        if lims.max is not None:
            out["maxItems" if is_list else "maxLength"] = lims.max
        if lims.range is not None:
            out["minimum"], out["maximum"] = lims.range
        if lims.pattern is not None:
            out["pattern"] = lims.pattern
        return out

    def _limited(self, name: str, lims: Optional[N.Limits], depth: int) -> dict:
        s = self.schema_name(name, depth)
        extra = self.limit_schema(name, lims)
        if not extra:
            return s
        if any(k in s for k in extra):                 # an alias with limits of its own: both must hold
            return {"allOf": [s, extra]}
        return {**s, **extra}

    @staticmethod
    def check_value(lims: Optional[N.Limits], value: Any, path: str) -> None:
        """Raise ValidationError if `value` is outside `lims`. Only the limits that fit the value's kind apply."""
        if not lims:
            return
        if isinstance(value, (str, list)):
            what = "characters" if isinstance(value, str) else "items"
            if lims.max is not None and len(value) > lims.max:
                raise ValidationError(f"{path}: has {len(value)} {what}, more than the limit of {lims.max}")
            if lims.min is not None and len(value) < lims.min:
                raise ValidationError(f"{path}: has {len(value)} {what}, fewer than the minimum of {lims.min}")
        if lims.range is not None and isinstance(value, (int, float)) and not isinstance(value, bool):
            lo, hi = lims.range
            if not lo <= value <= hi:
                raise ValidationError(f"{path}: {value} is outside {lo}..{hi}")
        if lims.pattern is not None and isinstance(value, str) and not compile_pattern(lims.pattern).search(value):
            raise ValidationError(f"{path}: {short(value)} does not match the pattern {short(lims.pattern)}")

    def has_limits(self, tx: list) -> bool:
        """Does a value of this type have any limit to check, anywhere inside it?"""
        return any(self._variant_has_limits(v) for v in tx)

    def _variant_has_limits(self, v: N.Variant, seen: frozenset = frozenset()) -> bool:
        if v.limits:
            return True
        return any(self._name_has_limits(n, seen) for n in (v.name, v.payload) if n)

    def _name_has_limits(self, name: str, seen: frozenset) -> bool:
        if name in seen or len(seen) > MAX_DEPTH:
            return False
        seen = seen | {name}
        if self._is_list(name):
            return any(self._name_has_limits(p, seen) for p in N.list_parts(name))
        d = self.types.get(name)
        if d is None:
            return False
        parts = [v for vs in d.fields.values() for v in vs] if d.fields is not None else d.variants or []
        return any(self._variant_has_limits(v, seen) for v in parts)

    def check_limits(self, tx: list, value: Any, path: str = "$", depth: int = 0) -> None:
        """Check the limits in `tx` on a run-time value (not JSON): records are dicts, union members
        Variants. Only limits are checked; the checker has already proved the shape."""
        if depth > MAX_DEPTH:
            return
        tx = self.flatten(tx)
        if len(tx) == 1 and tx[0].payload is None:
            self.check_value(tx[0].limits, value, path)
            self._check_name(tx[0].name, value, path, depth)
            return
        if isinstance(value, Variant):
            for v in tx:
                if v.name == value.name:
                    inner = self._inner(v)
                    if inner and value.payload is not None:
                        self.check_value(v.limits, value.payload, f"{path}.value")
                        self._check_name(inner, value.payload, f"{path}.value", depth + 1)
                    return
            for v in tx:                                   # a member of a nested union: `Verdict | timeout`
                d = self.types.get(v.name)
                if d is not None and d.variants is not None:
                    self.check_limits(d.variants, value, path, depth + 1)
            return
        prim = "Text" if isinstance(value, str) else "Bool" if isinstance(value, bool) else \
            "Int" if isinstance(value, int) else "Float" if isinstance(value, float) else None
        for v in tx:                                       # a plain value in a union: `Text max 5 | none`
            if prim and self.base(v.name) == prim:
                self.check_value(v.limits, value, path)
                self._check_name(v.name, value, path, depth + 1)

    def _check_name(self, name: str, value: Any, path: str, depth: int) -> None:
        if self._is_list(name):
            if isinstance(value, list):
                items = self._items(name)
                for i, x in enumerate(value):
                    self.check_limits(items, x, f"{path}[{i}]", depth + 1)
            return
        d = self.types.get(name)
        if d is None:
            return
        if d.fields is not None:
            if isinstance(value, Variant):
                value = value.payload
            if isinstance(value, dict):
                for f, tx in d.fields.items():
                    if f in value:
                        self.check_limits(tx, value[f], f"{path}.{f}", depth + 1)
            return
        self.check_limits(d.variants, value, path, depth + 1)

    # ---------- schema ----------
    def schema(self, tx: list, depth: int = 0) -> dict:
        if depth > MAX_DEPTH:
            raise ValidationError("type nesting too deep (recursive types are not supported)")
        tx = self.flatten(tx)
        if self.is_enum(tx):
            return {"type": "string", "enum": [v.name for v in tx]}
        if len(tx) == 1 and tx[0].payload is None:
            return self._limited(tx[0].name, tx[0].limits, depth)
        options = []
        for v in tx:
            props, req = {"variant": {"const": v.name}}, ["variant"]
            inner = self._inner(v)
            if inner:
                props["value"] = self._limited(inner, v.limits if v.payload is None else None, depth + 1)
                req.append("value")
            options.append({"type": "object", "properties": props, "required": req})
        return {"anyOf": options}

    def schema_name(self, name: str, depth: int = 0) -> dict:
        if depth > MAX_DEPTH:
            raise ValidationError("type nesting too deep (recursive types are not supported)")
        simple = {"Text": {"type": "string"}, "Int": {"type": "integer"},
                  "Float": {"type": "number"}, "Bool": {"type": "boolean"}, "Unit": {"type": "null"}}
        if name in simple:
            return dict(simple[name])
        if self._is_list(name):
            return {"type": "array", "items": self.schema(self._items(name), depth + 1)}
        d = self.types.get(name)
        if d is None:
            raise ValidationError(f"unknown type `{name}`")
        if d.fields is not None:
            props = {}
            for f, tx in d.fields.items():
                props[f] = self.schema(tx, depth + 1)
                if d.field_docs.get(f):
                    props[f] = {**props[f], "description": d.field_docs[f]}
            out = {"type": "object", "properties": props, "required": list(d.fields)}
        else:
            out = self.schema(d.variants, depth + 1)
        return {**out, "description": d.doc} if d.doc else out

    # ---------- validation ----------
    def validate(self, tx: list, raw: Any, path: str = "$", depth: int = 0) -> Any:
        if depth > MAX_DEPTH:
            raise ValidationError(f"{path}: type nesting too deep")
        tx = self.flatten(tx)
        names = [v.name for v in tx]
        if self.is_enum(tx):
            if isinstance(raw, str) and raw in names:
                return Variant(raw)
            raise ValidationError(f"{path}: expected one of {names}, got {short(raw)}")
        if len(tx) == 1 and tx[0].payload is None:
            value = self.validate_name(tx[0].name, raw, path, depth)
            self.check_value(tx[0].limits, value, path)
            return value
        if not (isinstance(raw, dict) and "variant" in raw):
            raise ValidationError(f'{path}: expected an object like {{"variant": <one of {names}>, ...}}, '
                                  f"got {short(raw)}")
        tag = raw["variant"]
        v = next((x for x in tx if x.name == tag), None)
        if v is None:
            raise ValidationError(f"{path}.variant: {short(tag)} is not one of {names}")
        inner = self._inner(v)
        if inner is None:
            return Variant(tag)
        if "value" not in raw:
            raise ValidationError(f'{path}: variant `{tag}` needs a "value"')
        value = self.validate_name(inner, raw["value"], f"{path}.value", depth + 1)
        if v.payload is None:
            self.check_value(v.limits, value, f"{path}.value")
        return Variant(tag, value)

    def validate_name(self, name: str, raw: Any, path: str = "$", depth: int = 0) -> Any:
        if depth > MAX_DEPTH:
            raise ValidationError(f"{path}: type nesting too deep")
        if name == "Text":
            if isinstance(raw, str):
                return raw
            raise ValidationError(f"{path}: expected Text, got {short(raw)}")
        if name == "Int":
            if isinstance(raw, bool) or not isinstance(raw, (int, float)) or (isinstance(raw, float) and not raw.is_integer()):
                raise ValidationError(f"{path}: expected Int, got {short(raw)}")
            return int(raw)
        if name == "Float":
            if isinstance(raw, bool) or not isinstance(raw, (int, float)):
                raise ValidationError(f"{path}: expected Float, got {short(raw)}")
            return float(raw)
        if name == "Bool":
            if isinstance(raw, bool):
                return raw
            raise ValidationError(f"{path}: expected Bool, got {short(raw)}")
        if name == "Unit":
            if raw is None:
                return None
            raise ValidationError(f"{path}: expected null, got {short(raw)}")
        if self._is_list(name):
            if not isinstance(raw, list):
                raise ValidationError(f"{path}: expected a list, got {short(raw)}")
            items = self._items(name)
            return [self.validate(items, x, f"{path}[{i}]", depth + 1) for i, x in enumerate(raw)]
        d = self.types.get(name)
        if d is None:
            raise ValidationError(f"{path}: unknown type `{name}`")
        if d.fields is not None:
            if not isinstance(raw, dict):
                raise ValidationError(f"{path}: expected an object for {name}, got {short(raw)}")
            out = {}
            for f, tx in d.fields.items():
                if f not in raw:
                    raise ValidationError(f"{path}: missing field `{f}` of {name}")
                out[f] = self.validate(tx, raw[f], f"{path}.{f}", depth + 1)
            return out
        return self.validate(d.variants, raw, path, depth + 1)


# ---------- a reviewer's edit (`human.review`) ----------
def variants_to_json(tx: list) -> list:
    """A declared type (list[Variant], with limits) as plain JSON, so the journal can keep the type a
    `human.review` edit must fit, for checking it before the run continues."""
    out = []
    for v in tx:
        d = {"name": v.name}
        if v.payload:
            d["payload"] = v.payload
        lim = v.limits
        if lim:
            d["limits"] = {k: (list(x) if isinstance(x, tuple) else x)
                           for k, x in (("max", lim.max), ("min", lim.min), ("range", lim.range),
                                        ("pattern", lim.pattern)) if x is not None}
        out.append(d)
    return out


def variants_from_json(data: list) -> list:
    out = []
    for d in data:
        lim = d.get("limits")
        limits = None
        if lim:
            limits = N.Limits(max=lim.get("max"), min=lim.get("min"), pattern=lim.get("pattern"),
                              range=tuple(lim["range"]) if lim.get("range") is not None else None)
        out.append(N.Variant(d["name"], d.get("payload"), limits))
    return out


class EditType:
    """What a reviewer may send back in place of the value they reviewed: a value of the same type."""

    def __init__(self, tenv: TypeEnv, spec: list):
        self.tenv, self.spec, self.tx = tenv, spec, variants_from_json(spec)
        self.plain = tenv.is_text(self.tx)          # a Text edit may be written as the text itself

    def from_text(self, text: str) -> Any:
        """An edit typed at the console or given to `gmd resume --edit`: the text itself for a Text value,
        JSON for anything else."""
        if self.plain:
            return text
        try:
            return json.loads(text)
        except ValueError as e:
            raise ValidationError(f"not valid JSON ({e}); give the new value as JSON") from None

    def check(self, raw: Any) -> Any:
        """The edit as a run-time value, or ValidationError if it does not fit the type (limits included)."""
        return self.tenv.validate(self.tx, raw)
