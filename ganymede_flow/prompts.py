"""Agent prompts as templates.

    {name}  {name.field}                   insert a parameter (Text as it is, anything else as JSON)
    {for t in tickets} ... {end}           repeat a section for each item of a list
    {if strict} ... {else} ... {end}       include a section when a Bool is true (`{if not strict}` too)
    {if t.urgency == high} ... {end}       ... or when a value is that variant (`!=`: when it is not)
    {if a} ... {else if b} ... {end}       try conditions in turn; one `{end}` closes them all
    {{                                     a literal `{`

A tag alone on its line (`{for ...}`, `{if ...}`, `{else}`, `{end}`) takes the whole line, so templates can be
laid out one tag per line without leaving blank lines behind. Anything else in braces is text, as before.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from .values import Variant

PATH = r"[A-Za-z_][\w]*(?:\.[A-Za-z_][\w]*)*"


def _cond(p: str) -> str:
    """`not PATH`, `PATH`, or `PATH == variant` / `PATH != variant`; group names prefixed with `p`."""
    return (rf"(?:not\s+(?P<{p}not>{PATH})|(?P<{p}cond>{PATH})"
            rf"(?:\s*(?P<{p}op>==|!=)\s*(?P<{p}val>[A-Za-z_]\w*))?)")


TAG = re.compile(r"\{\{|\{(?:for\s+(?P<var>[A-Za-z_]\w*)\s+in\s+(?P<items>" + PATH + r")"
                 r"|if\s+" + _cond("") + r"|else\s+if\s+" + _cond("e") +
                 r"|(?P<kw>else|end)|(?P<path>" + PATH + r"))\}")


@dataclass
class Text:
    text: str


@dataclass
class Insert:
    path: str
    at: int                           # offset of `{` in the prompt
    length: int


@dataclass
class For:
    var: str
    items: str
    at: int
    length: int
    body: list = field(default_factory=list)


@dataclass
class If:
    cond: str
    negate: bool
    at: int
    length: int
    then: list = field(default_factory=list)
    orelse: Optional[list] = None
    variant: Optional[str] = None     # `{if cond == variant}` (negate: `!=`); None: `cond` is a Bool
    chained: bool = False             # an `{else if ...}`: closed by its first `{if}`'s `{end}`

    @property
    def tag(self) -> str:
        test = (f"{self.cond} {'!=' if self.negate else '=='} {self.variant}" if self.variant is not None
                else f"{'not ' if self.negate else ''}{self.cond}")
        return f"{{{'else if' if self.chained else 'if'} {test}}}"


def _if(m, p: str, length: int, chained: bool = False) -> If:
    if m.group(p + "not") is not None:
        return If(m.group(p + "not"), True, m.start(), length, chained=chained)
    op = m.group(p + "op")
    return If(m.group(p + "cond"), op == "!=", m.start(), length, variant=m.group(p + "val"), chained=chained)


@dataclass
class TemplateError:
    at: int
    length: int
    message: str
    help: str = ""


def parse(text: str) -> tuple:
    """(the template's nodes, its structure errors). With errors, the nodes are what could be made of it."""
    root: list = []
    stack: list = []                  # open For / If nodes, innermost last
    errors: list = []
    out = root
    pos = 0

    def emit(s: str) -> None:
        if s:
            if out and isinstance(out[-1], Text):
                out[-1].text += s
            else:
                out.append(Text(s))

    for m in TAG.finditer(text):
        if m.start() < pos:
            continue
        if m.group(0) == "{{":
            emit(text[pos:m.start()] + "{")
            pos = m.end()
            continue
        block = m.group("path") is None
        start, end = m.start(), m.end()
        if block:                     # alone on its line: take the line, indentation and newline included
            line_start = text.rfind("\n", 0, start) + 1
            nl = text.find("\n", end)
            line_end = len(text) if nl == -1 else nl + 1
            if line_start >= pos and not text[line_start:start].strip() and not text[end:line_end].strip():
                start, end = line_start, line_end
        emit(text[pos:start])
        pos = end
        length = m.end() - m.start()
        if m.group("path") is not None:
            out.append(Insert(m.group("path"), m.start(), length))
        elif m.group("var") is not None:
            node = For(m.group("var"), m.group("items"), m.start(), length)
            out.append(node)
            stack.append(node)
            out = node.body
        elif m.group("cond") is not None or m.group("not") is not None:
            node = _if(m, "", length)
            out.append(node)
            stack.append(node)
            out = node.then
        elif m.group("kw") == "else" or m.group("econd") is not None or m.group("enot") is not None:
            word = "else" if m.group("kw") == "else" else "else if"
            if not stack or not isinstance(stack[-1], If) or stack[-1].orelse is not None:
                errors.append(TemplateError(m.start(), length, f"`{m.group(0)}` without an `{{if ...}}` to belong to",
                                            "write `{if a}...{else if b}...{else}...{end}`"))
                continue
            if word == "else":
                stack[-1].orelse = []
                out = stack[-1].orelse
            else:
                node = _if(m, "e", length, chained=True)
                stack[-1].orelse = [node]
                stack.append(node)
                out = node.then
        else:                         # end
            if not stack:
                errors.append(TemplateError(m.start(), length, "`{end}` without a `{for ...}` or `{if ...}` to end",
                                            "remove it, or write `{{end}` for the text itself"))
                continue
            node = stack.pop()
            while isinstance(node, If) and node.chained:      # an `{else if}` always has its `{if}` below it
                node = stack.pop()
            out = _open_list(stack, root)
    emit(text[pos:])
    for node in stack:
        if isinstance(node, If) and node.chained:
            continue                  # reported with the `{if}` it belongs to
        what = f"{{for {node.var} in {node.items}}}" if isinstance(node, For) else node.tag
        errors.append(TemplateError(node.at, node.length, f"`{what}` is never closed with `{{end}}`",
                                    "end the section with `{end}`"))
    return root, errors


def _open_list(stack: list, root: list) -> list:
    if not stack:
        return root
    top = stack[-1]
    if isinstance(top, For):
        return top.body
    return top.orelse if top.orelse is not None else top.then


def walk(nodes: list, visit: Callable, scope: Optional[dict] = None) -> None:
    """Call `visit(node, scope)` for every Insert, For and If, in order; a For's body is visited with
    `scope[var] = For` (so names can be looked up as the loop variable)."""
    scope = dict(scope or {})
    for n in nodes:
        if isinstance(n, Text):
            continue
        inner = visit(n, scope)
        if isinstance(n, For):
            walk(n.body, visit, {**scope, n.var: inner})
        elif isinstance(n, If):
            walk(n.then, visit, scope)
            walk(n.orelse or [], visit, scope)


class RenderError(Exception):
    pass


def render(nodes: list, scope: dict, show: Callable[[Any], str]) -> str:
    """The prompt for these values. `show` turns an inserted value into text."""
    parts: list = []

    def get(path: str) -> Any:
        root, *rest = path.split(".")
        if root not in scope:
            raise RenderError(f"unknown variable `{path}`")
        v = scope[root]
        for seg in rest:
            if not isinstance(v, dict) or seg not in v:
                raise RenderError(f"`{path}` has no field `{seg}`")
            v = v[seg]
        return v

    for n in nodes:
        if isinstance(n, Text):
            parts.append(n.text)
        elif isinstance(n, Insert):
            parts.append(show(get(n.path)))
        elif isinstance(n, For):
            items = get(n.items)
            if not isinstance(items, list):
                raise RenderError(f"`{{for}}` over `{n.items}`, which is not a list")
            for item in items:
                parts.append(render(n.body, {**scope, n.var: item}, show))
        else:
            v = get(n.cond)
            if n.variant is not None:
                if not isinstance(v, Variant):
                    raise RenderError(f"`{n.tag}` on `{n.cond}`, which is not a variant")
                v = v.name == n.variant
            elif not isinstance(v, bool):
                raise RenderError(f"`{n.tag}` on `{n.cond}`, which is not a Bool")
            parts.append(render(n.then if v != n.negate else (n.orelse or []), scope, show))
    return "".join(parts)


def dedent_block(raw: str) -> tuple:
    """A `\"\"\"` text's value, from what is between the quotes: (text, lines dropped at the start, indent removed).
    If the opening quotes end their line, that line break is dropped; so is the line the closing quotes start on,
    if it holds only spaces. The indentation every non-blank line after the opening quotes shares is removed
    (text on the opening line itself stays as it is). There are no escapes."""
    lines = raw.replace("\r\n", "\n").split("\n")
    dropped = 0
    if len(lines) > 1 and not lines[0].strip():
        lines, dropped = lines[1:], 1
    if len(lines) > 1 and not lines[-1].strip():
        lines = lines[:-1]
    rest = lines if dropped else lines[1:]
    indent = min((len(ln) - len(ln.lstrip(" \t")) for ln in rest if ln.strip()), default=0)
    out = [ln[indent:] if ln.strip() else "" for ln in rest]
    if not dropped:
        out = [lines[0]] + out
    return "\n".join(out), dropped, indent
