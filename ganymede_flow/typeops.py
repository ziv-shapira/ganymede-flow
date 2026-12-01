"""Turn declared Ganymede types into JSON Schemas and validate model output against them.

Encoding of union types in JSON:
  * enum-like unions (every alternative is a bare name, e.g. `low | medium | high`)
        -> a plain string: "low"
  * everything else (e.g. `approved | rejected(Text)`, `Diff | Abort`)
        -> {"variant": "<name>", "value": <payload>}   ("value" omitted for bare alternatives)
"""
from __future__ import annotations

from typing import Any

from . import nodes as N
from .values import Variant, short

PRIMS = {"Text", "Int", "Float", "Bool", "Unit"}
MAX_DEPTH = 12


class ValidationError(Exception):
    pass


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

    # ---------- schema ----------
    def schema(self, tx: list, depth: int = 0) -> dict:
        if depth > MAX_DEPTH:
            raise ValidationError("type nesting too deep (recursive types are not supported)")
        if self.is_enum(tx):
            return {"type": "string", "enum": [v.name for v in tx]}
        if len(tx) == 1 and tx[0].payload is None:
            return self.schema_name(tx[0].name, depth)
        options = []
        for v in tx:
            props, req = {"variant": {"const": v.name}}, ["variant"]
            inner = self._inner(v)
            if inner:
                props["value"] = self.schema_name(inner, depth + 1)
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
            return {"type": "object",
                    "properties": {f: self.schema(tx, depth + 1) for f, tx in d.fields.items()},
                    "required": list(d.fields)}
        return self.schema(d.variants, depth + 1)

    # ---------- validation ----------
    def validate(self, tx: list, raw: Any, path: str = "$", depth: int = 0) -> Any:
        if depth > MAX_DEPTH:
            raise ValidationError(f"{path}: type nesting too deep")
        names = [v.name for v in tx]
        if self.is_enum(tx):
            if isinstance(raw, str) and raw in names:
                return Variant(raw)
            raise ValidationError(f"{path}: expected one of {names}, got {short(raw)}")
        if len(tx) == 1 and tx[0].payload is None:
            return self.validate_name(tx[0].name, raw, path, depth)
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
        return Variant(tag, self.validate_name(inner, raw["value"], f"{path}.value", depth + 1))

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
