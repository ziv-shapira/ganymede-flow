"""What may a tool call touch? The runtime computes a policy for every call; the worker enforces it.

    effective authority  =  what the tool DECLARES it needs   ∩   what the CALLER actually holds

A tool that declares `needs [fs.read]` cannot write even if the agent holds `fs.write`, and an agent that
holds `fs.write("src/**")` still cannot make a tool that never declared `fs.write` write anything. A tool
that declares no needs gets a fully locked-down policy: pure computation only.

The policy is a plain dict, one entry per kind of authority, each being
    None      not allowed at all
    "all"     allowed without restriction
    [scopes]  allowed only within these scopes (paths for fs.*, host patterns for net)
"""
from __future__ import annotations

from typing import Optional

FS_KINDS = ("fs.read", "fs.write", "fs.delete")
FAMILIES = ("net", "shell")


def _covers(name: str, kind: str) -> bool:
    """Does a capability called `name` cover `kind`? `fs` covers `fs.read`; `fs.read` does not cover `fs.write`."""
    return name == kind or kind.startswith(name + ".")


def _in_family(name: str, family: str) -> bool:
    return name == family or name.startswith(family + ".")


def _grant(caps) -> Optional[object]:
    """Fold the caller's matching capabilities into None / "all" / [scopes]."""
    if not caps:
        return None
    if any(c.scope is None for c in caps):
        return "all"
    return sorted({c.scope for c in caps})


def compute_policy(needs: list, held: list) -> dict:
    policy: dict = {}
    for kind in FS_KINDS:
        declared = any(_covers(n.name, kind) for n in needs)
        policy[kind] = _grant([h for h in held if _covers(h.name, kind)]) if declared else None
    for fam in FAMILIES:
        declared = any(_in_family(n.name, fam) for n in needs)
        policy[fam] = _grant([h for h in held if _in_family(h.name, fam)]) if declared else None
    return policy
