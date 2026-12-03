"""What may a tool call touch? The runtime computes a policy for every call; the worker enforces it.

    effective authority  =  what the tool DECLARES it needs   ∩   what the CALLER actually holds

A tool that declares `needs [fs.read]` cannot write even if the agent holds `fs.write`, and an agent that
holds `fs.write("src/**")` still cannot make a tool that never declared `fs.write` write anything. A tool
that declares no needs gets a fully locked-down policy: pure computation only.

The policy is a plain dict, one entry per kind of authority, each being
    None      not allowed at all
    "all"     allowed without restriction
    [scopes]  allowed only within these scopes (paths for fs.*, host patterns for net, programs for shell)

Only `fs`, `net` and `shell` are things a worker can police. A kind a project makes up (`db.write`,
`email.send`) is enforced through ganymede.toml [capabilities], which says what it may touch:

    [capabilities]
    "db.write" = ['net("db.internal")']     # a tool needing db.write may reach db.internal, and nothing else
    "pricing.override" = []                 # needs no file, network or process access at all

When the caller holds such a kind and the tool declares it, the mapped grants join the call's policy. A made-up
kind with no entry is checked before the run only (W006).
"""
from __future__ import annotations

from typing import Optional

FS_KINDS = ("fs.read", "fs.write", "fs.delete")
FAMILIES = ("net", "shell")
ENFORCED_ROOTS = ("fs", "net", "shell")


def is_enforced_kind(name: str) -> bool:
    """`fs.read`, `net.get`, `shell`: kinds the worker sandboxes police themselves."""
    return name.split(".")[0] in ENFORCED_ROOTS


def scope_is_a_path(name: str) -> bool:
    """Is a scope on this kind checked against the tool's `path` argument (E063)? Not for `net` (host patterns)
    or `shell` (program names): the workers check those against what the tool actually reaches or starts."""
    return not any(_in_family(name, fam) for fam in FAMILIES)


def mapped_grants(name: str, capabilities: Optional[dict]) -> Optional[list]:
    """What ganymede.toml [capabilities] lets a made-up kind touch: the grants of every entry that covers it
    (`db` covers `db.write`), or None when no entry does."""
    found = [k for k in (capabilities or {}) if _covers(k, name)]
    if not found:
        return None
    return [g for k in found for g in capabilities[k]]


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


def compute_policy(needs: list, held: list, capabilities: Optional[dict] = None) -> dict:
    """`needs`: what the tool declares; `held`: what its caller holds; `capabilities`: ganymede.toml's map from
    made-up kinds to fs/net/shell grants."""
    policy: dict = {}
    for kind in FS_KINDS:
        declared = any(_covers(n.name, kind) for n in needs)
        policy[kind] = _grant([h for h in held if _covers(h.name, kind)]) if declared else None
    for fam in FAMILIES:
        declared = any(_in_family(n.name, fam) for n in needs)
        policy[fam] = _grant([h for h in held if _in_family(h.name, fam)]) if declared else None
    # A made-up kind the tool declares and the caller holds adds exactly what it maps to: the mapped grants
    # stand on their own, so a caller's broader `fs` or `net` never widens them.
    extra = []
    for n in needs:
        grants = None if is_enforced_kind(n.name) else mapped_grants(n.name, capabilities)
        if grants and any(_covers(h.name, n.name) for h in held):
            extra += grants
    for kind in FS_KINDS:
        policy[kind] = _merge(policy[kind], _grant([g for g in extra if _covers(g.name, kind)]))
    for fam in FAMILIES:
        policy[fam] = _merge(policy[fam], _grant([g for g in extra if _in_family(g.name, fam)]))
    return policy


def _merge(a, b):
    if a is None or b is None:
        return b if a is None else a
    if "all" in (a, b):
        return "all"
    return sorted(set(a) | set(b))
