"""The pure `text.*`/`list.*`/`map.*`/`math.*` standard library calls (`stdlib.HELPERS`)."""
from __future__ import annotations

from typing import Optional

from .. import media
from ..stdlib import HELPERS
from .core import BOOL, FLOAT, INT, TEXT
from .format import fmt_t, is_list, is_map


class HelpersMixin:
    # ---------- pure helpers (`text.*`, `list.*`, `math.*`; see stdlib.py) ----------
    _ORDINAL = ("first", "second", "third")

    def helper_call(self, c, ts: list) -> Optional[frozenset]:
        """The type of a helper call: E014 for the wrong number of arguments, E012 for one of the wrong type.
        An argument whose type is unknown (None) was reported already, and is not reported again."""
        name, arity = c.name, HELPERS[c.name]
        if len(ts) != arity:
            self.err("E014", f"`{name}` takes {arity} argument(s), got {len(ts)}", c.pos, len(name))
            return None
        ok = True

        def bad(i: int, wanted: str, hint: Optional[str] = None) -> None:
            nonlocal ok
            ok = False
            self.err("E012", f"`{name}` takes {wanted} as its {self._ORDINAL[i]} argument, but it may be "
                             f"{fmt_t(ts[i])}", c.pos, len(name), help=hint)

        def want(i: int, t: frozenset) -> None:
            if ts[i] is not None and not self.fits(ts[i], t):
                bad(i, fmt_t(t), "Text needs no conversion" if ts[i] == t else
                    "turn it into Text first with `text.of(...)`" if t == TEXT else
                    "convert it with `math.to_float(n)`" if (ts[i], t) == (INT, FLOAT) else
                    "round it with `math.round(x)`" if (ts[i], t) == (FLOAT, INT) else None)

        def number(i: int) -> Optional[frozenset]:
            if ts[i] is None:
                return None
            if ts[i] in (INT, FLOAT):
                return ts[i]
            bad(i, "an Int or a Float")
            return None

        def items(i: int) -> Optional[frozenset]:
            """The element type of a list argument (empty for `[]`), or None."""
            if ts[i] is None:
                return None
            if not ts[i] or not all(map(is_list, ts[i])):
                bad(i, "a list")
                return None
            return self.elems(ts[i])

        def ordered(i: int) -> Optional[frozenset]:
            """The element type of a list that can be ordered: all Ints, all Floats or all Texts."""
            e = items(i)
            if e is None or not e or e in (INT, FLOAT, TEXT):
                return e
            bad(i, "a list of Ints, of Floats or of Texts", "these can be compared with `<`; sort records by "
                "a field in a tool, or keep the list in the order it came")
            return None

        group = name.split(".")[0]
        if group in ("image", "document"):           # `image.file(p)`, `document.data(b64, "application/pdf")`
            for i in range(arity):
                want(i, TEXT)
            return frozenset({media.IMAGE if group == "image" else media.DOCUMENT})
        if group == "map":
            if ts[0] is not None and (not ts[0] or not all(map(is_map, ts[0]))):
                bad(0, "a map", "write one as `[\"key\": value]`, or `[:]` for an empty one")
            vs = self.vals(ts[0]) if ok and ts[0] is not None else None
            if arity > 1:
                want(1, TEXT)
            if name == "map.get":
                return None if vs is None else vs | {"none"}
            if name == "map.get_or":
                fallback = ts[2]
                if vs and fallback is not None and not self.fits(fallback, vs):
                    bad(2, f"{fmt_t(vs)} (what the map holds)", "it is the answer when the key is missing")
                return None if vs is None or fallback is None else vs | fallback
            if name == "map.set":
                return None if vs is None or ts[2] is None else frozenset({self.map_of(vs | ts[2])})
            if name == "map.remove":
                return ts[0] if ok else None
            if name == "map.has":
                return BOOL
            if name == "map.len":
                return INT
            if name == "map.keys":
                return frozenset({self.list_of(TEXT)})
            return None if vs is None else frozenset({self.list_of(vs)})      # map.values
        if group == "text":
            if name == "text.join":
                e = items(0)
                if e and not self.fits(e, TEXT):
                    bad(0, "a list of Text", "turn each item into Text with `par for x in xs max N { text.of(x) }`")
                want(1, TEXT)
                return TEXT
            want(0, TEXT)
            if name == "text.slice":
                want(1, INT)
                want(2, INT)
            else:
                for i in range(1, arity):
                    want(i, TEXT)
            if name == "text.len":
                return INT
            if name in ("text.contains", "text.starts_with", "text.ends_with"):
                return BOOL
            if name == "text.split":
                return frozenset({self.list_of(TEXT)})
            if name in ("text.to_int", "text.to_float"):
                return frozenset({self.gen("number", INT if name == "text.to_int" else FLOAT), "not_a_number"})
            return TEXT
        if group == "list":
            if name == "list.slice":
                items(0)
                want(1, INT)
                want(2, INT)
                return ts[0] if ok else None
            if name == "list.concat":
                a, b = items(0), items(1)
                return frozenset({self.list_of(a | b)}) if a is not None and b is not None else None
            if name in ("list.reverse", "list.unique"):
                items(0)
                return ts[0] if ok else None
            if name == "list.sort":
                ordered(0)
                return ts[0] if ok else None
            if name == "list.sum":
                e = items(0)
                if e is None:
                    return None
                if e and e not in (INT, FLOAT):
                    bad(0, "a list of Ints or of Floats")
                    return None
                c.as_float = e == FLOAT
                return e or INT
            e = ordered(0)                                      # list.min, list.max: the fallback is the answer
            fallback = ts[1]                                    # for an empty list, so it has the items' type
            if e and fallback is not None and not self.fits(fallback, e):
                bad(1, f"{fmt_t(e)} (what the list holds)", "it is the answer when the list is empty")
            if e is None or fallback is None:
                return e or fallback
            return e | fallback
        # math
        if name == "math.to_float":
            want(0, INT)
            return FLOAT
        a = number(0)
        if name in ("math.round", "math.floor", "math.ceil"):
            return INT
        if name == "math.abs":
            return a
        b = number(1)                                           # math.min, math.max
        if a is not None and b is not None and a != b:
            bad(1, fmt_t(a) + " like the first", "convert the Int with `math.to_float(n)`")
            return None
        return a or b
