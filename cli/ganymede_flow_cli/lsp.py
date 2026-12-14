"""`gmd lsp`: a Language Server Protocol server over stdio (standard library only).

Any LSP-capable editor can use it (VS Code through editors/vscode, Neovim, Helix, Zed, Emacs, ...).

  diagnostics      syntax errors, type and capability errors, warnings, and budget warnings (B001/B002),
                   re-checked on every edit; budget warnings use the ganymede.toml nearest to the file
  hover            the signature of an agent, tool, flow, type or capability set, and which type a variant
                   belongs to
  go to definition for agents, tools, flows, types, capability sets and variants
  outline          the file's declarations (document symbols)
  completion       keywords, declared names, variants and built-ins

The core is `Server.handle(message) -> [outgoing messages]`, so it is testable without pipes.
"""
from __future__ import annotations

import json
import re
import sys
import threading
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import unquote, urlparse

from . import __version__
from ganymede_flow import nodes as N
from ganymede_flow.checker import Checker
from ganymede_flow.diagnostics import Diagnostic
from ganymede_flow.modules import compile_text
from ganymede_flow.stdlib import HELPERS
from ganymede_flow.parser import GanymedeSyntaxError, MissingDependency  # noqa: F401  (re-exported for tests)

KEYWORDS = ["import", "as", "type", "caps", "tool", "agent", "flow", "needs", "uses", "tools", "model", "within", "grants",
            "idempotent", "let", "mut", "if", "else", "match", "loop", "for", "in", "max", "par", "on_exceed",
            "return", "fail", "await", "effect", "true", "false", "python", "ts", "mcp",
            "and", "or", "not", "try", "with", "break", "matching", "min", "memory", "per", "thread", "event", "state", "approval",
            "test", "mock", "real", "expect"]
BUILTINS = ["human.approve", "human.review", "human.ask", "event.wait", "time.sleep",
            "list.len", "list.append", "list.contains", "text.of", "run.id", "calls", *sorted(HELPERS)]
BUILTIN_DOCS = {
    "human.approve": "```flow\nhuman.approve(value)\n```\nPauses the run until a person approves or rejects. "
                     "With nobody at a console the run suspends; answer with `gmd resume RUN --approve` or "
                     "`POST /runs/RUN/approve`.",
    "human.review": "```flow\nhuman.review(value: T) -> approved | edited(T) | rejected(Text)\n```\nLike "
                    "`human.approve`, but a rejection does not fail the run: the flow gets `rejected(reason)` and "
                    "can act on it, and the reviewer may approve a changed value instead: `edited(value)`. Answer "
                    "with `gmd resume RUN --reject \"reason\"` or `--edit VALUE`, or "
                    "`POST /runs/RUN/approve {\"approved\": false, \"reason\": \"...\"}` "
                    "(`{\"approved\": true, \"value\": ...}` to edit).",
    "human.ask": "```flow\nlet n: T = await human.ask(question: Text)\n```\nPauses the run until a person answers; "
                 "the answer must be a `T`, the type of where it goes. Answer with `gmd resume RUN --answer VALUE` "
                 "or `POST /runs/RUN/answer {\"value\": ...}`.",
    "event.wait": "```flow\nawait event.wait(\"name\", 48h) -> received(T) | timed_out\n```\nPauses the run until "
                  "the declared event `event name: T` arrives, or the time runs out. Send it with "
                  "`gmd signal RUN name VALUE` or `POST /runs/RUN/events/name`. A third argument, "
                  "`event.wait(\"paid\", 24h, url)`, is shown while it waits, as `awaiting.asking.show`.",
    "time.sleep": "```flow\nawait time.sleep(30min)\n```\nPauses the run for a while (units s, min, h, d). "
                  "`gmd serve` wakes it; elsewhere, `gmd resume RUN` once the time is up.",
    "run.id": "```flow\nrun.id() -> Text\n```\nThe id of this run, the same across its sub-flows and resumes. Pass it "
              "to a tool that hands it to an outside system (a payment's metadata, a job's labels), so a webhook "
              "can send an event back to this run. In a `test` it is `\"run_test\"`.",
    "calls": "```flow\ncalls(name) -> Int\n```\nIn a `test` only: how many times the test has called `name` so far "
             "(an agent, tool, flow, `human.approve`, `human.review`, `human.ask`, `event.wait` or `time.sleep`). "
             "`expect calls(refund) == 0`.",
}
BUDGET_KEYS = ["cost", "time", "calls", "tokens"]

# LSP enums
SEV = {"error": 1, "warning": 2}
SYM_FUNCTION, SYM_STRUCT, SYM_CONSTANT, SYM_ENUM, SYM_VARIABLE = 12, 23, 14, 10, 13
CK_KEYWORD, CK_FUNCTION, CK_STRUCT, CK_ENUM_MEMBER, CK_CONSTANT, CK_MODULE, CK_VARIABLE = 14, 3, 22, 20, 21, 9, 6

_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*")


# ---------------------------------------------------------------- wire format
def encode(msg: dict) -> bytes:
    body = json.dumps(msg, ensure_ascii=False).encode("utf-8")
    return b"Content-Length: " + str(len(body)).encode("ascii") + b"\r\n\r\n" + body


def read_message(stream) -> Optional[dict]:
    """Read one framed message from a binary stream; None at end of input."""
    length = None
    while True:
        line = stream.readline()
        if not line:
            return None
        line = line.strip()
        if not line:
            break
        name, _, value = line.decode("ascii", "replace").partition(":")
        if name.strip().lower() == "content-length":
            length = int(value.strip())
    if length is None:
        return None
    body = stream.read(length)
    return json.loads(body.decode("utf-8")) if body else None


# ---------------------------------------------------------------- positions (LSP counts UTF-16 code units)
def _utf16_len(s: str) -> int:
    return sum(2 if ord(ch) > 0xFFFF else 1 for ch in s)


def _char_to_utf16(line: str, index: int) -> int:
    return _utf16_len(line[:index])


def _utf16_to_char(line: str, units: int) -> int:
    count = 0
    for i, ch in enumerate(line):
        if count >= units:
            return i
        count += 2 if ord(ch) > 0xFFFF else 1
    return len(line)


def uri_to_path(uri: str) -> Optional[Path]:
    parsed = urlparse(uri)
    if parsed.scheme != "file":
        return None
    path = unquote(parsed.path)
    if re.match(r"^/[A-Za-z]:", path):                    # file:///C:/x on Windows
        path = path[1:]
    return Path(path)


# ---------------------------------------------------------------- the analysed document
class Document:
    def __init__(self, uri: str, text: str, version: int = 0):
        self.uri, self.text, self.version = uri, text, version
        self.lines = text.split("\n")
        self.program: Optional[N.Program] = None
        self.chk: Optional[Checker] = None

    def range(self, line: int, col: int, length: int) -> dict:
        """1-based (line, col) from the AST/diagnostics -> an LSP range."""
        if line < 1:
            return {"start": {"line": 0, "character": 0}, "end": {"line": 0, "character": 0}}
        text = self.lines[line - 1] if line - 1 < len(self.lines) else ""
        start = max(col - 1, 0)
        end = min(start + max(length, 1), len(text)) if text else start + max(length, 1)
        return {"start": {"line": line - 1, "character": _char_to_utf16(text, start)},
                "end": {"line": line - 1, "character": _char_to_utf16(text, max(end, start))}}

    def word_at(self, line: int, character: int) -> Optional[str]:
        if not 0 <= line < len(self.lines):
            return None
        text = self.lines[line]
        idx = _utf16_to_char(text, character)
        for m in _WORD.finditer(text):
            if m.start() <= idx <= m.end():
                # on a dotted name, the part up to the cursor's segment end ("fs.read" stays whole)
                return m.group(0)
        return None


def _fmt_type(variants) -> str:
    out = []
    for v in variants or []:
        out.append(f"{v.name}({v.payload})" if v.payload else v.name)
    return " | ".join(out)


def _fmt_params(params) -> str:
    return ", ".join(f"{p.name}: {_fmt_type(p.type)}" for p in params)


def _fmt_caps(spec) -> str:
    if spec is None:
        return "[]"
    if spec.set_ref:
        return spec.set_ref
    return "[" + ", ".join(c.name if c.scope is None else f'{c.name}("{c.scope}")' for c in spec.caps) + "]"


def _fmt_budget(budget) -> str:
    return "within { " + ", ".join(f"{k}: {v}" for k, v in budget.items()) + " }" if budget else ""


def describe(decl) -> str:
    """Markdown for a hover."""
    if isinstance(decl, N.AgentDecl):
        sig = f"agent {decl.name}({_fmt_params(decl.params)}) -> {_fmt_type(decl.ret)}"
        extra = [f"uses {_fmt_caps(decl.uses)}" if decl.uses else "",
                 f"tools [{', '.join(decl.tools)}]" if decl.tools else "",
                 f"model {decl.model}" if decl.model else "", _fmt_budget(decl.budget)]
    elif isinstance(decl, N.FlowDecl):
        sig = f"flow {decl.name}({_fmt_params(decl.params)}) -> {_fmt_type(decl.ret)}"
        extra = [f"grants {_fmt_caps(decl.grants)}" if decl.grants else "grants nothing", _fmt_budget(decl.budget)]
    elif isinstance(decl, N.ToolDecl):
        sig = f"tool {decl.name}({_fmt_params(decl.params)}) -> {_fmt_type(decl.ret)}"
        extra = [f"needs {_fmt_caps(decl.needs)}" + (" idempotent" if decl.idempotent else "") + (" approval" if decl.approval else ""),
                 f'= {decl.host_lang} "{decl.host_target}"']
    elif isinstance(decl, N.TypeDecl):
        if decl.fields is not None:
            body = "{ " + ", ".join(f"{k}: {_fmt_type(v)}" for k, v in decl.fields.items()) + " }"
        else:
            body = _fmt_type(decl.variants)
        sig, extra = f"type {decl.name} = {body}", []
    elif isinstance(decl, N.CapsDecl):
        sig, extra = f"caps {decl.name} = {_fmt_caps(decl.spec)}", []
    elif isinstance(decl, N.EventDecl):
        sig, extra = f"event {decl.name}: {_fmt_type(decl.type)}", []
    elif isinstance(decl, N.StateDecl):
        sig, extra = f"state {decl.name}: {_fmt_type(decl.type)} per thread", [f"read and written as thread.{decl.name}"]
    else:
        return ""
    lines = [sig] + [e for e in extra if e]
    return "```flow\n" + "\n  ".join(lines) + "\n```"


class Server:
    def __init__(self, parse_fn: Optional[Callable] = None, diagnostics_extra: Optional[Callable] = None):
        if parse_fn is None:
            from ganymede_flow.parser import parse as parse_fn
        self.parse = parse_fn
        self.extra = diagnostics_extra if diagnostics_extra is not None else _budget_warnings
        self.docs: dict = {}
        self.shutting_down = False
        self.exit_code: Optional[int] = None

    # ---------------------------------------------------------------- analysis
    def analyse(self, doc: Document) -> list:
        diags: list = []
        doc.program, doc.chk, doc.unit = None, None, None
        try:
            unit = doc.unit = compile_text(doc.text, uri_to_path(doc.uri), parse=self.parse)
        except MissingDependency as e:
            diags.append(Diagnostic("error", "E999", str(e), N.NOPOS))
        else:
            doc.program, doc.chk = unit.program, unit.chk
            diags += self._own_diagnostics(unit)
            if doc.program is not None and not any(d.is_error for d in diags):
                try:
                    diags += self.extra(doc)
                except Exception:  # noqa: BLE001  (an optional extra must never break the core diagnostics)
                    pass
        return [self.to_lsp(doc, d) for d in diags]

    @staticmethod
    def _own_diagnostics(unit) -> list:
        """This file's diagnostics, plus one per imported file that has errors, shown on the `import` line that
        brings it in (the editor shows that file's own problems when it is open)."""
        own = [d for d in unit.diagnostics if d.pos.file in ("", unit.main)]
        imports = unit.imports                     # (key, ImportDecl) for the entry file's own imports
        broken: dict = {}
        for d in unit.diagnostics:
            if d.is_error and d.pos.file not in ("", unit.main):
                broken.setdefault(d.pos.file, []).append(d)
        for file, errs in broken.items():
            via = next((imp for key, imp in imports if key == file), imports[0][1] if imports else None)
            first = errs[0]
            own.append(Diagnostic("error", first.code,
                                  f"{file} has {len(errs)} error(s); first, at line {first.pos.line}: {first.message}",
                                  via.pos if via else N.NOPOS, len(via.path) + 2 if via else 1))
        return own

    @staticmethod
    def to_lsp(doc: Document, d: Diagnostic) -> dict:
        message = d.message
        if d.notes:
            message += "\n" + "\n".join(f"note: {n}" for n in d.notes)
        if d.help:
            message += f"\nhelp: {d.help}"
        return {"range": doc.range(d.pos.line, d.pos.col, d.length), "severity": SEV.get(d.level, 3),
                "code": d.code, "source": "ganymede", "message": message}

    def _publish(self, doc: Document) -> dict:
        return {"jsonrpc": "2.0", "method": "textDocument/publishDiagnostics",
                "params": {"uri": doc.uri, "version": doc.version, "diagnostics": self.analyse(doc)}}

    # ---------------------------------------------------------------- symbol lookup
    @staticmethod
    def _decls(doc: Document) -> list:
        return list(doc.program.decls) if doc.program else []

    def _lookup(self, doc: Document, name: str):
        """(declaration, note) for a name: a declaration directly, or the type a variant belongs to."""
        if name.startswith("thread."):                     # `thread.profile.plan` -> state `profile`
            state = name.split(".")[1]
            for d in self._decls(doc):
                if isinstance(d, N.StateDecl) and d.name == state:
                    return d, None
        for d in self._decls(doc):
            if getattr(d, "name", None) == name:
                return d, None
        for d in self._decls(doc):
            if isinstance(d, N.TypeDecl):
                pools = [d.variants or []] + [v for v in (d.fields or {}).values()]
                for pool in pools:
                    if any(v.name == name for v in pool):
                        return d, f"`{name}` is a variant of `{d.name}`"
        return None, None

    # ---------------------------------------------------------------- requests
    def hover(self, doc: Document, pos: dict) -> Optional[dict]:
        word = doc.word_at(pos["line"], pos["character"])
        if word is None:
            return None
        if word in BUILTIN_DOCS:
            return {"contents": {"kind": "markdown", "value": BUILTIN_DOCS[word]}}
        decl, note = self._lookup(doc, word)
        if decl is None and "." in word:                       # `plan.risk`: describe the variable's root later
            decl, note = self._lookup(doc, word.split(".")[0])
        if decl is None:
            return None
        text = describe(decl)
        if note:
            text = note + "\n\n" + text
        return {"contents": {"kind": "markdown", "value": text}}

    def definition(self, doc: Document, pos: dict) -> Optional[dict]:
        word = doc.word_at(pos["line"], pos["character"])
        if word is None:
            return None
        decl, _ = self._lookup(doc, word)
        if decl is None or not decl.pos.line:
            return None
        unit = getattr(doc, "unit", None)
        if unit is not None and not unit.owns(decl) and unit.path is not None:       # declared in an imported file
            other = Document(Path(unit.display(decl.pos.file)).as_uri(), unit.sources.get(decl.pos.file, ""))
            return {"uri": other.uri, "range": other.range(decl.pos.line, decl.pos.col, len(decl.name))}
        return {"uri": doc.uri, "range": doc.range(decl.pos.line, decl.pos.col, len(decl.name))}

    def symbols(self, doc: Document) -> list:
        kinds = {N.AgentDecl: (SYM_FUNCTION, "agent"), N.FlowDecl: (SYM_FUNCTION, "flow"),
                 N.ToolDecl: (SYM_FUNCTION, "tool"), N.TypeDecl: (SYM_STRUCT, "type"),
                 N.CapsDecl: (SYM_CONSTANT, "caps"), N.EventDecl: (SYM_CONSTANT, "event"),
                 N.StateDecl: (SYM_VARIABLE, "state")}
        out = []
        unit = getattr(doc, "unit", None)
        for d in self._decls(doc):
            kind, label = kinds.get(type(d), (None, None))
            if isinstance(d, N.TestDecl):
                kind, label = SYM_FUNCTION, "test"
            if kind is None or not d.pos.line or (unit is not None and not unit.owns(d)):
                continue
            r = doc.range(d.pos.line, d.pos.col, len("test") if label == "test" else len(d.name))
            out.append({"name": d.name, "detail": label, "kind": kind, "range": r, "selectionRange": r})
        return out

    def completion(self, doc: Document, pos: dict) -> list:
        items = [{"label": k, "kind": CK_KEYWORD} for k in KEYWORDS + BUDGET_KEYS]
        items += [{"label": b, "kind": CK_FUNCTION, "detail": "built-in"} for b in BUILTINS]
        kinds = {N.AgentDecl: CK_FUNCTION, N.FlowDecl: CK_FUNCTION, N.ToolDecl: CK_FUNCTION,
                 N.TypeDecl: CK_STRUCT, N.CapsDecl: CK_CONSTANT, N.EventDecl: CK_CONSTANT}
        seen = set()
        for d in self._decls(doc):
            if isinstance(d, N.StateDecl) and f"thread.{d.name}" not in seen:
                seen.add(f"thread.{d.name}")
                items.append({"label": f"thread.{d.name}", "kind": CK_VARIABLE, "detail": describe(d).split("\n")[1]})
            if type(d) in kinds and d.name not in seen:
                seen.add(d.name)
                items.append({"label": d.name, "kind": kinds[type(d)], "detail": describe(d).split("\n")[1]})
            if isinstance(d, N.TypeDecl):
                for pool in [d.variants or []] + list((d.fields or {}).values()):
                    for v in pool:
                        if v.payload is None and v.name not in seen and v.name[:1].islower():
                            seen.add(v.name)
                            items.append({"label": v.name, "kind": CK_ENUM_MEMBER, "detail": f"variant of {d.name}"})
        return items

    # ---------------------------------------------------------------- dispatch
    def handle(self, msg: dict) -> list:
        method, mid, params = msg.get("method"), msg.get("id"), msg.get("params") or {}

        def reply(result):
            return [{"jsonrpc": "2.0", "id": mid, "result": result}]

        def error(code, message):
            return [{"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message}}]

        if method == "initialize":
            return reply({"capabilities": {"textDocumentSync": {"openClose": True, "change": 1, "save": False},
                                           "hoverProvider": True, "definitionProvider": True,
                                           "documentSymbolProvider": True,
                                           "completionProvider": {"triggerCharacters": ["."]}},
                          "serverInfo": {"name": "ganymede", "version": __version__}})
        if method in ("initialized", "$/cancelRequest", "$/setTrace", "workspace/didChangeConfiguration",
                      "workspace/didChangeWatchedFiles", "textDocument/didSave"):
            return []
        if method == "shutdown":
            self.shutting_down = True
            return reply(None)
        if method == "exit":
            self.exit_code = 0 if self.shutting_down else 1
            return []

        if method == "textDocument/didOpen":
            td = params["textDocument"]
            doc = Document(td["uri"], td.get("text", ""), td.get("version", 0))
            self.docs[doc.uri] = doc
            return [self._publish(doc)]
        if method == "textDocument/didChange":
            td = params["textDocument"]
            doc = self.docs.get(td["uri"])
            changes = params.get("contentChanges") or []
            if doc is None or not changes:
                return []
            doc = Document(td["uri"], changes[-1]["text"], td.get("version", doc.version))   # full sync
            self.docs[doc.uri] = doc
            return [self._publish(doc)]
        if method == "textDocument/didClose":
            uri = params["textDocument"]["uri"]
            self.docs.pop(uri, None)
            return [{"jsonrpc": "2.0", "method": "textDocument/publishDiagnostics",
                     "params": {"uri": uri, "diagnostics": []}}]

        if method in ("textDocument/hover", "textDocument/definition", "textDocument/documentSymbol",
                      "textDocument/completion") and mid is not None:
            doc = self.docs.get(params.get("textDocument", {}).get("uri"))
            if doc is None:
                return reply(None)
            if method == "textDocument/hover":
                return reply(self.hover(doc, params["position"]))
            if method == "textDocument/definition":
                return reply(self.definition(doc, params["position"]))
            if method == "textDocument/documentSymbol":
                return reply(self.symbols(doc))
            if method == "textDocument/completion":
                return reply(self.completion(doc, params["position"]))

        if mid is not None:                                   # an unknown request must still be answered
            return error(-32601, f"method not supported: {method}")
        return []                                             # unknown notifications are ignored

    # ---------------------------------------------------------------- stdio loop
    def serve(self, stdin, stdout) -> int:
        lock = threading.Lock()

        def send(m):
            with lock:
                stdout.write(encode(m))
                stdout.flush()

        while self.exit_code is None:
            try:
                msg = read_message(stdin)
            except (ValueError, json.JSONDecodeError):
                send({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}})
                continue
            if msg is None:
                return 0 if self.shutting_down else 1
            try:
                out = self.handle(msg)
            except Exception as e:  # noqa: BLE001  (one bad request must not kill the editor's server)
                out = ([{"jsonrpc": "2.0", "id": msg["id"],
                         "error": {"code": -32603, "message": f"{type(e).__name__}: {e}"}}]
                       if msg.get("id") is not None else [])
            for m in out:
                send(m)
        return self.exit_code


def _budget_warnings(doc: Document) -> list:
    """B001/B002 using the ganymede.toml nearest to the file, exactly as `gmd check` would."""
    from ganymede_flow.estimate import EstimateConfig, Estimator, budget_diagnostics
    from ganymede_flow.project import ManifestError, discover
    path = uri_to_path(doc.uri)
    manifest = None
    if path is not None:
        try:
            manifest = discover(path.parent)
        except ManifestError:
            manifest = None
    cfg = EstimateConfig(**({**manifest.run_limits, **manifest.estimate} if manifest else {}))
    est = Estimator(doc.chk, cfg, prices=manifest.prices if manifest else None,
                    models=manifest.models if manifest else None)
    return budget_diagnostics(doc.chk, est)


def main() -> int:
    return Server().serve(sys.stdin.buffer, sys.stdout.buffer)
