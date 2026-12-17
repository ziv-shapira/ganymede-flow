"""Semantic checks for ganymede-flow: names, types, and declared capabilities.

Capability rules (all static, nothing is inferred):
  E031  tool  ⊆ agent : every tool an agent lists needs a capability *kind* the agent's `uses` covers
  E032  agent ⊆ flow  : every agent a flow calls must have `uses` within the flow's `grants`
  E033  flow  ⊆ caller: a sub-flow's `grants` must be within the caller's `grants`
  E034  tool  ⊆ flow  : a tool called directly from a flow needs a kind covered by `grants`
  E062  a tool's `needs` must not carry a scope
  E063  a scoped grant covers a tool that has no `path` parameter, so the scope cannot be enforced
  E064  a `within` budget value is malformed ($0.50, 5min, 20, 60k)
  E066  a flow calls itself, directly or through other flows (no bound is possible)
  E067  an agent written in host code (`= python "m:f"`): reserved, not part of language 1
  E068  a flow that returns a value can reach its end without `return` or `fail`
  E069  an `if` condition that is not a Bool
  E071  `try` on a call that cannot fail in a way `try` catches
  E072  an operand of `and`, `or` or `not` that is not a Bool
  E073  `<`, `<=`, `>` or `>=` on values that are not both Int or both Float
  E074  a record literal whose fields match no declared record type, or several with nothing to pick one
  E075  a record literal that gives the same field twice, or a map literal the same key
  E076  an arithmetic operator on values it does not take (`+` takes two Ints, two Floats or two Texts)
  E077  `break` outside a `loop` or `for`
  E078  a limit that does not fit its type (`Int max 5`, `Text in 1..5`, `Float in 0..1`, `in 5..1`, `min 5 max 1`)
  E079  a `matching` regex that is invalid, or outside the subset JSON Schema and Python read the same way
  E080  a literal value outside the limits of the type it goes into
  E086  an unknown or repeated key in an agent's `with { ... }`
  E087  a malformed or conflicting value in an agent's `with { ... }`
  E088  an agent's `system` text that interpolates `{name}`
  E089  `human.ask` where nothing says what type the answer is
  E090  a duration outside `time.sleep` / `event.wait`, or one that is not a positive time
  E091  `event.wait` on an event that is not declared, or not named by a text literal
  E092  a `mock` or `real` in a test that names nothing it can replace, or names it twice
  E093  a test that may reach an agent, a tool, a person or an event it does not mock (or mark `real`)
  E094  a mock that calls an agent, a tool, a flow, a person or a wait (mocks only compute their answer)
  E095  `expect` outside a test or on something that is not a Bool; `calls(...)` outside a test or on a
        name that is not called
  E096  a prompt template whose tags do not pair up: `{for}`/`{if}` never closed, `{else}`/`{end}` with nothing open
  E097  a prompt's `{for}` over something that is not a list, or `{if}` on something that is not a Bool
  E098  a prompt's `{if x == v}` (or `!=`) where `x` is not a variant value, or has no variant `v`
  E099  `thread.NAME` where no `state NAME` is declared, a write to one field of a state (it is written whole), or
        a state's default that is not a plain value (it calls something, or reads a state)
  E100  a union with both a map and a record in it, at any depth (both are JSON objects)
  E101  an `= mcp` tool whose target is not "server:tool", or names a server ganymede.toml does not declare
  E102  `fail tool_error(...)` outside the mock of a tool, or without one Text message
  W008  a tool on an MCP server, which runs outside the sandbox (reported once per server)
  W009  an `on_exceed` returns a plain result from a flow that declares `partial(T)`
  W007  a `mock` or `real` that nothing the test runs can reach
  W006  a tool needs a made-up kind (`db.write`) that ganymede.toml [capabilities] does not map to fs/net/shell
        grants, so nothing limits the tool while it runs

Scopes belong on grants (`uses` / `grants`), never on tools. A tool declares only the kind of
authority it needs (`needs [fs.write]`); whoever calls it narrows that with a scope
(`uses [fs.write("src/api/**")]`). Scopes can only shrink as authority flows down
(caller -> flow -> agent), and at runtime the caller's scopes are enforced against the
tool's `path` argument.

The checks are organised as mixins of one `Checker` class, assembled below, so every method
shares one `self` (symbol tables, diagnostics, the flow/test being checked) regardless of which
file defines it:
  core.py          shared state, `err`/`warn`, the `run()` driver, and the module's constants
  format.py        pure helpers with no `self`: the capability algebra, `fmt_*`, `leaves`
  types_.py        type sets, aliases, limits (E078/E079/E080), type cycles (E081)
  capabilities.py  capability sets and budgets (E004/E005/E060/E064)
  decls.py         symbol collection and top-level declarations (tools, agents, flows; E001-E034)
  prompts.py       an agent's prompt template (E096-E098)
  stmt_expr.py     the statement and expression visitor (the bulk of type checking)
  helpers.py       the pure `text.*`/`list.*`/`map.*`/`math.*` standard library calls
  state_memory.py  `state NAME ... per thread` (E099)
  tests_.py        `test`/`mock`/`real` (E092-E095, W007)
  recursion.py      what a node may call, memory-agent races (E084), recursive flows (E066)
"""
from .core import (
    BOOL,
    BUDGET_KEYS,
    BUILTINS,
    CheckerCore,
    COUNTABLE,
    ERROR_KINDS,
    ERROR_TYPE,
    FLOAT,
    HOST_LANGS,
    INT,
    INTERP,
    LIST_BUILTINS,
    LOOSE,
    MCP_SERVER,
    MOCKABLE,
    PRIMITIVES,
    TEXT,
    Var,
    WAITS,
)
from .format import (
    covers,
    covers_kind,
    fmt_cap,
    fmt_caps,
    fmt_t,
    is_list,
    is_map,
    is_type_name,
    leaves,
    uncovered,
    uncovered_kind,
)
from .types_ import TypesMixin
from .capabilities import CapabilitiesMixin
from .decls import DeclsMixin
from .prompts import PromptsMixin
from .stmt_expr import StmtExprMixin
from .helpers import HelpersMixin
from .state_memory import StateMemoryMixin
from .tests_ import TestsMixin
from .recursion import RecursionMixin


class Checker(CheckerCore, TypesMixin, CapabilitiesMixin, DeclsMixin, PromptsMixin,
              StmtExprMixin, HelpersMixin, StateMemoryMixin, TestsMixin, RecursionMixin):
    """Checks a parsed program; see the module docstring above for the diagnostic codes."""


def check(program, capabilities=None, mcp_servers=None) -> list:
    return Checker(program, capabilities, mcp_servers).run()
