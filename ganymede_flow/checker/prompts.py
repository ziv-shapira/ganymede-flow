"""An agent's prompt template (E050, E096-E098)."""
from __future__ import annotations

from .. import nodes as N
from .. import prompts as templates
from .core import BOOL
from .format import fmt_t, is_list


class PromptsMixin:
    def prompt_pos_at(self, a: N.AgentDecl, offset: int) -> N.Pos:
        """Where character `offset` of an agent's prompt is in its source (the .gmd file or the prompt file)."""
        pp = a.prompt_pos if a.prompt_pos.line else a.pos
        if a.prompt_at is None:              # "...": one line; +1 skips the quote (exact unless escapes come first)
            return N.Pos(pp.line, pp.col + 1 + offset, pp.file)
        line, col, indent = a.prompt_at
        before = a.prompt[:offset]
        nl = before.count("\n")
        file = a.prompt_key or pp.file
        if nl == 0:
            return N.Pos(line, col + offset, file)
        return N.Pos(line + nl, 1 + indent + len(before) - before.rfind("\n") - 1, file)

    def check_prompt(self, a: N.AgentDecl) -> None:
        """A prompt is a template (prompts.py): its tags are well formed (E096), it inserts only parameters and
        loop variables (E050) and their fields (E018), `{for}` goes over a list and `{if}` tests a Bool (E097),
        and `{if x == v}` compares a variant value with one of its variants (E098)."""
        nodes, errors = templates.parse(a.prompt)
        a.template = nodes
        for e in errors:
            self.err("E096", f"prompt of `{a.name}`: {e.message}", self.prompt_pos_at(a, e.at), e.length,
                     help=e.help or None)
        params = {p.name: self.type_set(p.type) for p in a.params}

        def path_type(path: str, at: N.Pos, length: int, scope: dict):
            root, *rest = path.split(".")
            if root in scope:
                t = scope[root]
            elif root in params:
                t = params[root]
            else:
                names = sorted(set(params) | set(scope))
                self.err("E050", f"prompt of `{a.name}` uses unknown variable `{path}`", at, length,
                         help=f"in scope here: {', '.join(names) or '(none)'}")
                return None
            for seg in rest:                     # `{ticket.titel}`: E018, as in a flow
                t = self.field_type(t, seg, N.Ident("{" + path + "}", at))
            return t

        def visit(n, scope):
            at = self.prompt_pos_at(a, n.at)
            if isinstance(n, templates.Insert):
                path_type(n.path, at, n.length, scope)
                return None
            if isinstance(n, templates.For):
                t = path_type(n.items, at, n.length, scope)
                if t is not None and (not t or not all(map(is_list, t))):
                    self.err("E097", f"prompt of `{a.name}`: `{{for}}` needs a list, but `{n.items}` is {fmt_t(t)}",
                             at, n.length, help="repeat over a list parameter or field")
                    return None
                return self.elems(t) if t is not None else None
            t = path_type(n.cond, at, n.length, scope)
            if n.variant is not None:
                if t is None:
                    return None
                test = n.tag[1:-1]
                if not t or not all(m in self.variants for m in t):
                    self.err("E098", f"prompt of `{a.name}`: `{{{test}}}` compares with a variant, but `{n.cond}` "
                                     f"is {fmt_t(t)}", at, n.length,
                             help="compare a value whose type is a set of variants, like `low | high`")
                elif n.variant not in t:
                    self.err("E098", f"prompt of `{a.name}`: `{{{test}}}` can never be true: {fmt_t(t)} has no "
                                     f"variant `{n.variant}`", at, n.length,
                             help=self.dym(n.variant, sorted(t)) or f"variants: {fmt_t(t)}")
                return None
            if t is not None and t != BOOL:
                self.err("E097", f"prompt of `{a.name}`: `{{if}}` needs a Bool, but `{n.cond}` is {fmt_t(t)}",
                         at, n.length, help="test a Bool parameter or field; compute one in the flow if needed")
            return None

        templates.walk(nodes, visit)
