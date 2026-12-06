"""Pure helpers with no `self`: the capability algebra, and formatting types and capabilities for messages."""
from __future__ import annotations

import fnmatch

from .. import nodes as N


# ---------- capability algebra ----------
def covers_kind(grant: N.Cap, need: N.Cap) -> bool:
    """Same kind of authority, ignoring scopes. Names nest by prefix: `fs` covers `fs.read`."""
    return need.name == grant.name or need.name.startswith(grant.name + ".")


def covers(grant: N.Cap, need: N.Cap) -> bool:
    """Does `grant` authorise `need`, scopes included? Used when authority is handed down
    (caller -> flow -> agent), where scopes may only shrink.

    - names nest by prefix:   `fs` covers `fs.read`
    - an unscoped grant covers any scope; a scoped grant never covers an unscoped need
    - scopes are compared with glob matching (an approximation of containment)
    """
    if not covers_kind(grant, need):
        return False
    if grant.scope is None:
        return True
    if need.scope is None:
        return False
    return fnmatch.fnmatchcase(need.scope, grant.scope)


def uncovered(grants: list, needs: list) -> list:
    return [n for n in needs if not any(covers(g, n) for g in grants)]


def uncovered_kind(grants: list, needs: list) -> list:
    """Like `uncovered`, but only the kind of authority has to match (tool needs carry no scope)."""
    return [n for n in needs if not any(covers_kind(g, n) for g in grants)]


def fmt_cap(c: N.Cap) -> str:
    return c.name if c.scope is None else f'{c.name}("{c.scope}")'


def fmt_caps(caps: list) -> str:
    return "[" + ", ".join(fmt_cap(c) for c in caps) + "]"


def fmt_t(ts: frozenset) -> str:
    return " | ".join(sorted(ts))


def leaves(name: str) -> list:
    """The type names a (possibly list or map) type name is built from: "[low | [Step]]" -> ["low", "Step"],
    "[Text: Int | none]" -> ["Int", "none"]."""
    if is_list(name):
        return [x for p in N.list_parts(name) for x in leaves(p)]
    if is_map(name):
        return [x for p in N.map_parts(name) for x in leaves(p)]
    return [name]


is_list, is_map = N.is_list, N.is_map


def is_type_name(name: str) -> bool:
    """Types start with a capital letter (`Text`, `Ticket`); variants with a lowercase one (`urgent`). A type from
    an import with `as` is written `gh.Issue`: its last part decides."""
    return name.rsplit(".", 1)[-1][:1].isupper()
