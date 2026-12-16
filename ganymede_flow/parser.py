"""Parse ganymede-flow source into AST nodes using Lark.

Lark gives us a generic Tree; the functions below convert it into the dataclasses
in nodes.py so the checker never depends on Lark.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

try:
    from lark import Lark, Token, Tree
    from lark.exceptions import UnexpectedInput
except ImportError:                      # keep the rest of the CLI (e.g. `doctor`) usable without Lark
    Lark = Token = Tree = UnexpectedInput = None

from . import nodes as N
from .diagnostics import Diagnostic
from .prompts import dedent_block
from .syntaxhelp import brace_depth, describe_expected

_GRAMMAR = Path(__file__).with_name("ganymede.lark")
_parser = None


class MissingDependency(Exception):
    """The parser library is not installed."""


class GanymedeSyntaxError(Exception):
    def __init__(self, diag: Diagnostic):
        super().__init__(diag.message)
        self.diag = diag


def _get_parser():
    global _parser
    if Lark is None:
        raise MissingDependency("the `lark` package is not installed. Run:  pip install lark")
    if _parser is None:
        _parser = Lark(
            _GRAMMAR.read_text(encoding="utf-8"),
            start="start",
            parser="earley",
            lexer="basic",
            propagate_positions=True,
            maybe_placeholders=False,
        )
    return _parser


# ---------- helpers ----------
def _pos(n) -> N.Pos:
    if isinstance(n, Token):
        return N.Pos(n.line or 0, n.column or 0)
    meta = n.meta
    if not getattr(meta, "empty", True):
        return N.Pos(meta.line, meta.column)
    for c in n.children:
        p = _pos(c)
        if p.line:
            return p
    return N.NOPOS


def _unquote(tok) -> str:
    s = str(tok)
    if s.startswith('"""') and len(s) >= 6:
        return dedent_block(s[3:-3])[0]
    try:
        return json.loads(s)
    except ValueError:
        return s[1:-1]


_TYPE_REFS = ("tname", "tlist", "tmap", "topt")


def _tref(t: Tree) -> str:
    """A type as a name: "Text", "[Step]", "[Text: Int]"; `T?` inside a list or map is "T | none"."""
    if t.data == "tname":
        return str(t.children[0])
    if t.data == "topt":
        inner = _tref(t.children[0])
        return inner if inner == "none" or inner.endswith(" | none") else inner + " | none"
    if t.data == "tmap":
        key = t.children[0]
        if str(key) != "Text":
            raise GanymedeSyntaxError(Diagnostic("error", "E000", f"a map's keys are Text, not `{key}`",
                                                 _pos(key), len(str(key)),
                                                 help="write `[Text: ...]`; to look things up by a number, "
                                                      "use `text.of(n)` as the key"))
        return "[Text: " + " | ".join(_tref(c) for c in t.children[1:]) + "]"
    return "[" + " | ".join(_tref(c) for c in t.children) + "]"


def _variant(t: Tree) -> list:
    """One alternative as written; `T?` gives two: `T` and `none`."""
    refs = [c for c in t.children if isinstance(c, Tree) and c.data in _TYPE_REFS]
    lims = [c for c in t.children if isinstance(c, Tree) and c.data.startswith("lim_")]
    payload = None
    if len(refs) > 1:
        if refs[1].data == "topt":
            raise GanymedeSyntaxError(Diagnostic("error", "E000", "a payload cannot be optional", _pos(refs[1]), 1,
                                                 help="name it first: `type MaybeText = Text?`, then "
                                                      "`found(MaybeText)`"))
        payload = _tref(refs[1])
    first, optional = refs[0], False
    while first.data == "topt":
        first, optional = first.children[0], True
    v = N.Variant(_tref(first), payload, _limits(lims) if lims else None)
    return [v, N.Variant("none")] if optional and v.name != "none" else [v]


def _limits(trees: list) -> N.Limits:
    """`min N`, `max N`, `in A..B` and `matching "re"`, in any order. Giving one twice is a syntax error (E000)."""
    out = N.Limits(pos=_pos(trees[0]))
    for t in trees:
        key = {"lim_max": "max", "lim_min": "min", "lim_range": "range", "lim_matching": "pattern"}[str(t.data)]
        if getattr(out, key) is not None:
            raise GanymedeSyntaxError(Diagnostic("error", "E000", f"`{_LIMIT_WORD[key]}` is given twice",
                                                 _pos(t), len(_LIMIT_WORD[key])))
        if key in ("max", "min"):
            setattr(out, key, int(float(str(t.children[0]))))
        elif key == "range":
            lo, hi = (("-" if b.data == "neg_bound" else "") + str(b.children[0]) for b in t.children)
            num = float if "." in lo or "." in hi else int
            out.range = (num(lo), num(hi))
        else:
            out.pattern = _unquote(t.children[0])
    return out


_LIMIT_WORD = {"max": "max", "min": "min", "range": "in", "pattern": "matching"}


def _union(t: Tree) -> list:
    out = []
    for v in t.children:
        out += [x for x in _variant(v) if not (x.name == "none" and any(y.name == "none" for y in out))]
    return out


def _params(t: Tree) -> list:
    return [N.Param(str(p.children[0]), _union(p.children[1]), _pos(p.children[0]),
                    _unquote(p.children[2]) if len(p.children) > 2 else None)
            for p in t.children]


def _split_doc(children: list) -> tuple:
    """A declaration's children after its return type: (its description or None, the rest)."""
    if children and isinstance(children[0], Token) and children[0].type == "ESCAPED_STRING":
        return _unquote(children[0]), children[1:]
    return None, children


def _budget(t: Tree) -> dict:
    """Each value stays text: `"$0.50"`, or a formula in its own spelling, `"2 + 3 * len(tickets)"`."""
    def factor(f: Tree) -> str:
        toks = [str(x) for x in f.children]
        return toks[0] if len(toks) == 1 else f"{toks[0]}({toks[1]})"
    return {str(i.children[0]): " + ".join(" * ".join(factor(f) for f in term.children)
                                           for term in i.children[1].children)
            for i in t.children}


def _cap(t: Tree) -> N.Cap:
    scope = _unquote(t.children[1]) if len(t.children) > 1 else None
    return N.Cap(str(t.children[0]), scope)


def _capspec(t: Tree) -> N.CapSpec:
    if t.data == "cap_set_ref":
        return N.CapSpec([], str(t.children[0]), _pos(t.children[0]))
    # `caps x = [...]` hands us a bare cap_list; `uses [...]` wraps it in cap_spec
    lst = t if t.data == "cap_list" else t.children[0]
    return N.CapSpec([_cap(c) for c in lst.children], None, _pos(t))


# ---------- declarations ----------
def _decl(t: Tree):
    k, c = str(t.data), t.children
    if k == "type_decl":
        body, doc = c[1], (_unquote(c[2]) if len(c) > 2 else None)
        if body.data == "record_type":
            fields, docs, dups = {}, {}, []
            for f in body.children:
                name = str(f.children[0])
                if name in fields:
                    dups.append(N.RecordField(name, None, _pos(f.children[0])))
                    continue
                fields[name] = _union(f.children[1])
                if len(f.children) > 2:
                    docs[name] = _unquote(f.children[2])
            return N.TypeDecl(str(c[0]), None, fields, _pos(c[0]), doc, docs, dups)
        return N.TypeDecl(str(c[0]), _union(body), None, _pos(c[0]), doc)
    if k == "import_decl":
        if len(c) > 1:
            return N.ImportDecl(_unquote(c[0]), _pos(c[0]), str(c[1]), _pos(c[1]))
        return N.ImportDecl(_unquote(c[0]), _pos(c[0]))
    if k == "caps_decl":
        return N.CapsDecl(str(c[0]), _capspec(c[1]), _pos(c[0]))
    if k == "state_decl":
        return N.StateDecl(str(c[0]), _union(c[1]), _expr(c[2]), _pos(c[0]))
    if k == "event_decl":
        return N.EventDecl(str(c[0]), _union(c[1]), _pos(c[0]), _unquote(c[2]) if len(c) > 2 else None)
    if k == "tool_decl":
        doc, rest = _split_doc(c[3:])
        host = rest[-1]
        flags = [x.type for x in rest[1:-1] if isinstance(x, Token)]
        if len(set(flags)) < len(flags):
            word = next(f for f in flags if flags.count(f) > 1).lower()
            raise GanymedeSyntaxError(Diagnostic("error", "E000", f"`{word}` is written twice on tool `{c[0]}`",
                                                 _pos(c[0]), len(str(c[0]))))
        return N.ToolDecl(str(c[0]), _params(c[1]), _union(c[2]), _capspec(rest[0]),
                          str(host.children[0]), _unquote(host.children[1]), _pos(c[0]),
                          idempotent="IDEMPOTENT" in flags, approval="APPROVAL" in flags, doc=doc)
    if k == "agent_decl":
        doc, rest = _split_doc(c[3:])
        a = N.AgentDecl(str(c[0]), _params(c[1]), _union(c[2]), pos=_pos(c[0]), doc=doc)
        for x in rest:
            d = str(x.data)
            if d == "uses_clause":
                a.uses = _capspec(x.children[0])
            elif d == "tools_clause":
                a.tools = [str(n) for n in x.children]
            elif d == "model_clause":
                a.model = str(x.children[0])
            elif d == "memory_clause":
                a.memory = int(float(str(x.children[0])))
                a.per_thread = len(x.children) > 1
            elif d == "within_clause":
                a.budget = _budget(x.children[0])
            elif d == "settings_clause":
                for s in x.children:
                    key, val = s.children
                    kind = {"ESCAPED_STRING": "text", "QUANTITY": "quantity"}.get(val.type, "number")
                    a.settings.append(N.Setting(str(key), _unquote(val) if kind == "text" else str(val), kind,
                                                _pos(key)))
            elif d == "prompt_body":
                tok = x.children[0]
                a.prompt, a.prompt_pos = _unquote(tok), _pos(tok)
                if str(tok).startswith('"""'):           # where the text's first character is, for diagnostics
                    _, dropped, indent = dedent_block(str(tok)[3:-3])
                    a.prompt_at = (tok.line + 1, 1 + indent, indent) if dropped else \
                        (tok.line, tok.column + 3, indent)
            elif d == "prompt_file":
                word, path = x.children
                if str(word) != "file":
                    raise GanymedeSyntaxError(Diagnostic(
                        "error", "E000", f"unexpected `{word}`: an agent's body is a prompt `{{ \"...\" }}` or "
                                         f"`{{ file \"path\" }}`", _pos(word), len(str(word))))
                a.prompt_file, a.prompt_pos = _unquote(path), _pos(path)
            elif d == "agent_body":                      # `= lang "module:function"`, reserved (E067)
                ref = x.children[0]
                a.host = (str(ref.children[0]), _unquote(ref.children[1]))
        return a
    if k == "flow_decl":
        doc, rest = _split_doc(c[3:])
        f = N.FlowDecl(str(c[0]), _params(c[1]), _union(c[2]), [], pos=_pos(c[0]), doc=doc)
        for x in rest[:-1]:
            d = str(x.data)
            if d == "grants_clause":
                f.grants = _capspec(x.children[0])
            elif d == "within_clause":
                f.budget = _budget(x.children[0])
        f.body = _block(c[-1])
        return f
    if k == "test_decl":
        mocks, real, body = [], [], []
        for x in c[1:]:
            d = str(x.data)
            if d == "mock_clause":
                *names, last = x.children
                if last.data == "block":
                    stmts = _block(last)
                else:
                    stmts = [N.Return(_expr(last), _pos(last))]
                mocks.append(N.Mock(str(names[0]), [str(n) for n in names[1:]], stmts, _pos(names[0])))
            elif d == "real_clause":
                real += [(str(n), _pos(n)) for n in x.children]
            else:
                body.append(_stmt(x))
        return N.TestDecl(_unquote(c[0]), mocks, real, body, _pos(c[0]))
    raise ValueError(f"unexpected declaration node: {k}")


# ---------- statements ----------
def _block(t: Tree) -> list:
    return [_stmt(s) for s in t.children]


def _stmt(t: Tree):
    k, c, p = str(t.data), t.children, _pos(t)
    if k == "let_stmt":
        mut = isinstance(c[0], Token) and c[0].type == "MUT"
        rest = c[1:] if mut else c
        typ = None
        if isinstance(rest[1], Tree) and rest[1].data == "let_type":
            typ, rest = _union(rest[1].children[0]), [rest[0], rest[2]]
        return N.Let(str(rest[0]), mut, _expr(rest[1]), p, type=typ)
    if k == "assign_stmt":
        name = str(c[0])
        if name.startswith("thread."):
            _, state, *path = name.split(".")
            return N.StateWrite(name, _expr(c[1]), p, state=state, path=path)
        return N.Assign(name, _expr(c[1]), p)
    if k == "if_stmt":
        return N.If(_expr(c[0]), _block(c[1]), _block(c[2]) if len(c) > 2 else [], p)
    if k == "match_stmt":
        return N.Match(_expr(c[0]), [_arm(a) for a in c[1:]], p)
    if k == "loop_stmt":
        return N.Loop(int(float(str(c[0]))), _block(c[1]), p)
    if k == "for_stmt":
        return N.For(str(c[0]), _expr(c[1]), int(float(str(c[2]))), _block(c[3]), p)
    if k == "par_stmt":
        return N.Par([_stmt(x) for x in c], p)
    if k == "within_stmt":
        return N.Within(_budget(c[0]), _block(c[1]), _block(c[2]) if len(c) > 2 else None, p)
    if k == "return_stmt":
        return N.Return(_expr(c[0]), p)
    if k == "fail_stmt":
        return N.Fail(_expr(c[0]), p)
    if k == "break_stmt":
        return N.Break(p)
    if k == "block":
        return N.Block(_block(t), p)
    if k == "expr_stmt":
        return N.ExprStmt(_expr(c[0]), p)
    if k == "expect_stmt":
        return N.Expect(_expr(c[0]), p)
    raise ValueError(f"unexpected statement node: {k}")


def _arm(t: Tree) -> N.Arm:
    pat = t.children[0]
    binding = str(pat.children[1]) if len(pat.children) > 1 else None
    return N.Arm(str(pat.children[0]), binding, _stmt(t.children[1]), _pos(t))


# ---------- expressions ----------
def _expr(t: Tree):
    k, c, p = str(t.data), t.children, _pos(t)
    if k == "ident":
        name = str(c[0])
        if name.startswith("thread."):
            _, state, *path = name.split(".")
            return N.StateRead(name, _pos(c[0]), state=state, path=path)
        return N.Ident(name, _pos(c[0]))
    if k == "string":
        return N.Str(_unquote(c[0]), p)
    if k == "number":
        text = str(c[0])                       # an Int literal stays exact: float() would round above 2**53
        return N.Num(float(text) if "." in text else int(text), p, is_float="." in text)
    if k == "quantity":
        return N.Quantity(str(c[0]), p)
    if k in ("true", "false"):
        return N.BoolLit(k == "true", p)
    if k == "list_lit":
        return N.ListLit([_expr(x) for x in c], p)
    if k == "map_lit":
        return N.MapLit([_expr(x.children[0]) for x in c], [_expr(x.children[1]) for x in c], p)
    if k == "empty_map":
        return N.MapLit([], [], p)
    if k == "index":
        return N.Index(_expr(c[0]), _expr(c[1]), p)
    if k == "field":
        return N.Field(_expr(c[0]), str(c[1]), _pos(c[1]))
    if k == "call":
        return N.Call(str(c[0]), [_expr(x) for x in c[1:]], False, _pos(c[0]))
    if k == "await_call":
        call = _expr(c[0])
        call.awaited = True
        return call
    if k in ("eq", "neq"):
        return N.Eq(_expr(c[0]), _expr(c[1]), k == "neq", p)
    if k in ("and_", "or_"):
        return N.BoolOp(k[:-1], _expr(c[0]), _expr(c[1]), p)
    if k == "not_":
        return N.Not(_expr(c[0]), p)
    if k in _COMPARE:
        return N.Compare(_COMPARE[k], _expr(c[0]), _expr(c[1]), p)
    if k in _ARITH:
        return N.Arith(_ARITH[k], _expr(c[0]), _expr(c[1]), p)
    if k == "neg":
        return N.Neg(_expr(c[0]), p)
    if k == "try_call":
        return N.Try(_expr(c[0]), p)
    if k == "par_for":
        return N.ParFor(str(c[0]), _expr(c[1]), int(float(str(c[2]))), _expr(c[3]), p)
    if k == "record_lit":
        return N.RecordLit([_record_field(x) for x in c], None, p)
    if k == "record_with":
        return N.RecordLit([_record_field(x) for x in c[1:]], _expr(c[0]), p)
    raise ValueError(f"unexpected expression node: {k}")


def _record_field(t: Tree) -> N.RecordField:
    name, value = t.children
    return N.RecordField(str(name), _expr(value), _pos(name))


_COMPARE = {"lt": "<", "le": "<=", "gt": ">", "ge": ">="}
_ARITH = {"add": "+", "sub": "-", "mul": "*", "div": "/", "mod": "%"}


# ---------- entry point ----------
def parse(source: str) -> N.Program:
    """Parse ganymede-flow `source` into a Program."""
    parser = _get_parser()
    try:
        tree = parser.parse(source)
    except UnexpectedInput as e:
        raise GanymedeSyntaxError(_syntax_diag(e, source)) from None
    return N.Program([_decl(d) for d in tree.children])


def _terminal_texts() -> dict:
    """terminal name -> literal text, e.g. {"__ANON_0": "->"}; empty if Lark's internals differ."""
    try:
        return {t.name: t.pattern.value for t in _get_parser().terminals
                if type(t.pattern).__name__ == "PatternStr"}
    except Exception:  # noqa: BLE001
        return {}


def _syntax_diag(e: UnexpectedInput, source: str) -> Diagnostic:
    lines = source.splitlines() or [""]
    line = getattr(e, "line", -1)
    col = getattr(e, "column", -1)
    if line is None or line < 1:                        # unexpected end of file
        line, col = len(lines), len(lines[-1]) + 1
    text = lines[line - 1] if line <= len(lines) else ""
    tok = getattr(e, "token", None) or getattr(e, "char", None)
    what = f"unexpected `{tok}`" if tok not in (None, "") else "unexpected end of input"
    if re.match(r"\s*loop\b", text) and not re.match(r"\s*loop\s+max\b", text):
        return Diagnostic("error", "E020", "`loop` requires an explicit bound",
                          N.Pos(line, text.index("loop") + 1), 4,
                          help="write `loop max N { ... }`")
    m = re.search(r"\bpar\s+for\b", text)
    if m and not re.search(r"\bmax\s+[0-9]", text[m.start():]):
        return Diagnostic("error", "E020", "`par for` requires an explicit bound",
                          N.Pos(line, m.start() + 1), 7,
                          help="write `par for item in items max N { ... }`; a longer list fails the run")
    if re.match(r"\s*for\b", text) and not re.search(r"\bmax\s+[0-9]", text):
        return Diagnostic("error", "E020", "`for` requires an explicit bound",
                          N.Pos(line, text.index("for") + 1), 3,
                          help="write `for item in items max N { ... }`; a longer list fails the run")
    expected = getattr(e, "expected", None) or getattr(e, "allowed", None)
    wanted = describe_expected(expected, _terminal_texts()) if expected else ""
    depth = brace_depth(source)
    at_end = tok in (None, "")
    help_ = None
    if depth > 0 and (at_end or line >= len(lines)):
        help_ = f"{depth} `{{` {'was' if depth == 1 else 'were'} never closed"
    elif depth < 0:
        help_ = f"{-depth} more `}}` than `{{` in this file"
    return Diagnostic("error", "E000", f"syntax error: {what}" + (f"; expected {wanted}" if wanted else ""),
                      N.Pos(line, col), max(len(str(tok)) if tok else 1, 1), help=help_)
