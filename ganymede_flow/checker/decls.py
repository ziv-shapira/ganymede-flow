"""Symbol collection and top-level declarations: tools, agents and flows (E001-E034, E061-E063, E067, E068, E101)."""
from __future__ import annotations

from .. import media
from .. import nodes as N
from ..agentsettings import parse_settings
from ..sandbox import is_enforced_kind, mapped_grants, scope_is_a_path
from .core import ERROR_KINDS, ERROR_TYPE, GENERIC, HOST_LANGS, MCP_SERVER, PARTIAL, PRIMITIVES, Var
from .format import covers_kind, fmt_cap, fmt_caps, fmt_t, is_list, is_map, is_type_name, leaves, uncovered, uncovered_kind


class DeclsMixin:
    # ---------- symbol collection ----------
    def collect(self):
        self.types["Error"] = ERROR_TYPE
        self.known.add("Error")
        self.types[media.IMAGE], self.types[media.DOCUMENT] = media.IMAGE_TYPE, media.DOCUMENT_TYPE
        self.known.update(media.MEDIA)
        self.variants.update(ERROR_KINDS)
        self.variants.update(("approved", "timed_out", "not_a_number", "none", PARTIAL))
        self.known.add("none")
        self.variant_payload["none"] = None            # `T?` is `T | none`; `none` is JSON's null
        for d in self.program.decls:
            if isinstance(d, N.EventDecl):
                self._define(self.events, d, "event")
                continue
            if isinstance(d, N.StateDecl):
                self._define(self.states, d, "state")
                continue
            if isinstance(d, N.TestDecl):
                self._define(self.tests, d, "test")
                continue
            if isinstance(d, N.TypeDecl):
                if d.name == "Error":
                    self.err("E003", "`Error` is built in and cannot be declared", d.pos, len(d.name),
                             help="choose another name; `Error` is what `try` gives back when a call fails")
                    continue
                if d.name in PRIMITIVES or d.name in media.MEDIA:
                    self.err("E003", f"`{d.name}` is a built-in type and cannot be declared", d.pos, len(d.name),
                             help="choose another name")
                    continue
                if not is_type_name(d.name):
                    self.err("E083", f"type `{d.name}` must start with a capital letter", d.pos, len(d.name),
                             help=f"write `{d.name[:1].upper() + d.name[1:]}`; lowercase names are variants")
                self._define(self.types, d, "type")
                self.known.add(d.name)
                for v in d.variants or []:
                    self._add_variant(v, d.pos)
                for vs in (d.fields or {}).values():
                    for v in vs:
                        self._add_variant(v, d.pos)
            elif isinstance(d, N.CapsDecl):
                self._define(self.capsets, d, "capability set")
            elif isinstance(d, (N.ToolDecl, N.AgentDecl, N.FlowDecl)):
                if d.name in self.builtins:
                    self.err("E003", f"`{d.name}` is built in and cannot be declared", d.pos, len(d.name),
                             help="choose another name")
                    continue
                self._define(self.callables, d, "tool/agent/flow")
        # `name(x)` builds a variant with a payload, so it must not also call a tool, agent or flow
        for name, d in self.callables.items():
            if name in self.payloads:
                self.err("E003", f"`{name}` is both a variant with a payload and a tool/agent/flow, "
                                 f"so `{name}(...)` would be ambiguous", d.pos, len(name),
                         help="rename one of them")

    def _define(self, table, d, kind):
        if d.name in table:
            first = table[d.name].pos
            where = f"{first.file}, line {first.line}" if first.file and first.file != d.pos.file else f"line {first.line}"
            self.err("E003", f"duplicate {kind} `{d.name}`", d.pos, len(d.name),
                     notes=[f"first defined at {where}"])
        else:
            table[d.name] = d

    def _add_variant(self, v: N.Variant, pos: N.Pos = N.NOPOS):
        # A name starting with a capital letter is a type, never a new variant: `summary: Txet` is a typo of a
        # type (E002), not a variant called `Txet`. Declared types are known already (see `collect`).
        bare = [n for n in leaves(v.name) if not is_type_name(n)]
        self.known.update(bare)
        self.variants.update(bare)                     # `[low | high]` declares `low` and `high` too
        if is_list(v.name) or is_map(v.name) or is_type_name(v.name):
            return
        # one variant, one payload: `done(Text)` in one type and `done(Int)` or plain `done` in another would
        # make `done(x)` and a `match` arm's binding ambiguous
        payload = v.payload
        if v.name in ("none", "some") and (payload or v.name == "some"):
            self.err("E003", f"`{v.name}` is built in: `none` is the missing value of an optional type (`T?`), "
                             f"and `some(x)` is the `match` arm for any other value", pos, len(v.name),
                     help="choose another name")
            return
        if v.name == PARTIAL and (payload is not None) != self.partial_built_in() and PARTIAL in self.variant_payload:
            self.err("E003", "variant `partial` is declared without a payload elsewhere, so it is not the built-in "
                             "`partial(T)` here" if payload is not None else
                             "`partial` is declared without a payload here, but used as the built-in `partial(T)` "
                             "elsewhere", pos, len(v.name),
                     help="rename your own variant, so `partial(T)` keeps its built-in meaning")
            return
        if v.name == PARTIAL and payload is not None:   # built in: its payload type is given wherever it is written
            self.variant_payload[PARTIAL] = GENERIC
            return
        if v.name in self.variant_payload and self.variant_payload[v.name] != payload:
            other = self.variant_payload[v.name]
            fmt = lambda p: f"`{v.name}({p})`" if p else f"`{v.name}` without a payload"
            self.err("E003", f"variant `{v.name}` is declared as {fmt(payload)} here and as {fmt(other)} elsewhere",
                     pos, len(v.name), help="use one payload type for a variant everywhere, or rename one")
            return
        self.variant_payload[v.name] = payload
        if payload:
            self.payloads[v.name] = payload

    # ---------- declarations ----------
    def check_tool(self, t: N.ToolDecl):
        self.check_sig(t)
        for need in self.resolve(t.needs):
            if need.scope is not None:
                self.err("E062",
                         f"tool `{t.name}` declares a scope on {fmt_cap(need)}; "
                         f"scopes belong on grants, not on tools",
                         t.pos, len(t.name),
                         help=f"write `needs [{need.name}]` and scope the caller instead, "
                              f"e.g. `uses [{fmt_cap(need)}]`")
            if (t.host_lang != "mcp" and not is_enforced_kind(need.name) and need.name not in self.unenforced
                    and mapped_grants(need.name, self.capabilities) is None):
                self.unenforced.add(need.name)
                self.warn("W006",
                          f"`{need.name}` is checked before the run, but nothing limits what tool `{t.name}` "
                          f"does with it while it runs",
                          t.pos, len(t.name),
                          help=f'say what it may touch in ganymede.toml: [capabilities] "{need.name}" = '
                               f"['net(\"host\")'] (fs, net or shell grants), or [] if it needs none")
        if t.host_lang not in HOST_LANGS:
            self.err("E061", f"unknown host language `{t.host_lang}`", t.pos, len(t.name),
                     help=f"use one of: {', '.join(sorted(HOST_LANGS))}")
        if t.host_lang == "mcp":
            self.check_mcp_tool(t)

    def check_mcp_tool(self, t: N.ToolDecl):
        """E101 for a target that is not `server:tool` or names a server ganymede.toml does not declare; W008, once
        per server, because ganymede-flow cannot sandbox an MCP server: `needs` are checked before the run only."""
        server, sep, name = t.host_target.partition(":")
        if not sep or not MCP_SERVER.fullmatch(server) or not name:
            self.err("E101", f'tool `{t.name}`: an MCP tool is written `= mcp "server:tool"`, not '
                             f'"{t.host_target}"', t.pos, len(t.name),
                     help='name a server declared in ganymede.toml ([mcp.github]) and one of its tools: '
                          '`= mcp "github:search_issues"`')
            return
        if self.mcp_servers is not None and server not in self.mcp_servers:
            self.err("E101", f"tool `{t.name}` runs on MCP server `{server}`, which ganymede.toml does not declare",
                     t.pos, len(t.name),
                     help=self.dym(server, self.mcp_servers) or
                     f'declare it: [mcp.{server}] with command = ["..."] (a local server) or url = "https://..."')
            return
        if server not in self.mcp_warned:
            self.mcp_warned.add(server)
            self.warn("W008", f"MCP server `{server}` runs outside ganymede-flow's sandbox: the `needs` of its tools are "
                              f"checked before the run, but not enforced while they run", t.pos, len(t.name),
                      help=f"give the server only the access it needs (its own settings, a token with narrow "
                           f"scopes); tool `{t.name}` and the others on `{server}` are trusted to stay within it")

    def check_agent(self, a: N.AgentDecl):
        self.check_sig(a)
        self.check_budget(a.budget, a.pos)
        if a.memory is not None and a.memory < 1:
            self.err("E085", f"agent `{a.name}` has `memory {a.memory}`; it must remember at least 1 exchange",
                     a.pos, len(a.name), help="write `memory 1` or more, or leave `memory` out")
        for code, s, msg, help_ in parse_settings(a.settings)[1]:
            self.err(code, msg, s.pos if s.pos.line else a.pos, len(s.key), help=help_)
        uses = self.resolve(a.uses)
        needs_all = []
        for tname in a.tools:
            t = self.callables.get(tname)
            if isinstance(t, (N.AgentDecl, N.FlowDecl)):
                # an agent or flow it may call: its authority is handed down, so it must be within `uses`,
                # scopes included, as for an agent or flow a flow calls (E032, E033)
                kind = "agent" if isinstance(t, N.AgentDecl) else "flow"
                need = self.resolve(t.uses if kind == "agent" else t.grants)
                needs_all += need
                missing = uncovered(uses, need)
                if missing:
                    self.err("E031",
                             f"{kind} `{tname}` needs {fmt_caps(missing)}, but agent `{a.name}` does not declare it",
                             a.pos, len(a.name),
                             notes=[f"`{a.name}` declares uses {fmt_caps(uses)}",
                                    f"`{tname}` requires {fmt_caps(need)} (declared at line {t.pos.line})"],
                             help=f"add {fmt_caps(missing)} to `uses`, or remove `{tname}` from `tools`")
                continue
            if not isinstance(t, N.ToolDecl):
                self.err("E001", f"unknown tool `{tname}`", a.pos, len(a.name),
                         help=self.dym(tname, [n for n, d in self.callables.items()
                                               if isinstance(d, (N.ToolDecl, N.AgentDecl, N.FlowDecl))]))
                continue
            needs = self.resolve(t.needs)
            needs_all += needs
            missing = uncovered_kind(uses, needs)
            self.check_scopable(uses, t, a.pos, len(a.name), f"agent `{a.name}`")
            if missing:
                self.err("E031",
                         f"tool `{tname}` needs {fmt_caps(missing)}, "
                         f"but agent `{a.name}` does not declare it",
                         a.pos, len(a.name),
                         notes=[f"`{a.name}` declares uses {fmt_caps(uses)}",
                                f"`{tname}` is declared at line {t.pos.line}"],
                         help=f"add {fmt_caps(missing)} to `uses`, "
                              f"or remove `{tname}` from `tools`")
        if any(media.media_kind(p.type) for p in a.params):
            needs_all.append(N.Cap("fs.read"))      # it reads the files of its Image and Document parameters
        for u in uses:
            if not any(covers_kind(u, n) for n in needs_all):
                self.warn("W001",
                          f"agent `{a.name}` declares {fmt_cap(u)} but none of its tools need it",
                          a.pos, len(a.name),
                          help="drop it from `uses` (least privilege)")
        if a.host is not None:
            self.err("E067", f"agent `{a.name}` is written in host code, which language 1 does not support",
                     a.pos, len(a.name),
                     help=f"give it a prompt `{{ \"...\" }}`, or declare host code as a `tool` and call that")
        if a.prompt is not None:
            self.check_prompt(a)

    def check_scopable(self, held: list, tool: N.ToolDecl, pos, length, holder: str):
        """A scope is enforced against the tool's `path` argument; no `path`, no enforcement."""
        if any(p.name == "path" for p in tool.params):
            return
        for need in self.resolve(tool.needs):
            if not scope_is_a_path(need.name):
                continue                     # net and shell scopes are checked by the workers as the tool runs
            rel = [g for g in held if covers_kind(g, need)]
            if rel and all(g.scope is not None for g in rel):
                self.err("E063",
                         f"{holder} scopes {need.name} to {fmt_caps(rel)}, but tool `{tool.name}` "
                         f"has no `path` parameter, so the scope cannot be enforced",
                         pos, length,
                         help="add a `path: Text` parameter to the tool, or grant it unscoped")
                return

    def check_flow(self, f: N.FlowDecl):
        self.check_sig(f)
        self.check_budget(f.budget, f.pos, f)
        self.flow = f
        self.grants = self.resolve(f.grants)
        self.ret = self.type_set(f.ret)
        env = {p.name: Var(self.type_set(p.type), decl=p.type) for p in f.params}
        self.loops = self.handlers = 0
        self.block(f.body, env)
        if self.ret != frozenset({"Unit"}) and not self.ends(f.body):
            self.err("E068", f"flow `{f.name}` can reach its end without `return` or `fail`",
                     f.pos, len(f.name),
                     notes=[f"`{f.name}` returns {fmt_t(self.ret)}, so every path must end in `return` or `fail`"],
                     help="add a `return` (or `fail \"...\"`) at the end, or to each branch that lacks one")
