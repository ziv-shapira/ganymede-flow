"""`gmd generate` (experimental): build a ganymede-flow project from a spec.

The spec (TOML) names the project, its flows and its tools. Everything that must not be guessed is rendered
here, deterministically: `ganymede.toml`, the tool and capability declarations (`src/tools.gmd`), the Python
stubs behind the tools, `.gitignore` and the README. A model, run by a small generator project written in
ganymede-flow itself, writes only what needs judgement: the types, agents, flows and tests in `src/main.gmd`
and the scripted answers in `mock.json`. The result is checked, tested and estimated before anything is written,
and a failure goes back to the model as stable diagnostic codes, a bounded number of times.

Nothing here is part of the public Python API (`ganymede_flow.__all__`); the command is `gmd generate`.
"""
from __future__ import annotations

import hashlib
import json
import re
import tempfile
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from . import __version__
from .errors import GanymedeError
from .scaffold import GITIGNORE, MANIFEST

DEFAULT_ATTEMPTS = 4
MAX_ATTEMPTS = 10
LOCK_FILE = "generate.lock.json"

NAME = r"[A-Za-z_][A-Za-z0-9_]*"
DOTTED = rf"{NAME}(?:\.{NAME})*"
AUTHORITY = re.compile(rf'^[a-z_][a-z0-9_]*(?:\.[a-z_][a-z0-9_]*)*(?:\("[^"\\\n]*"\))?$')
KIND = re.compile(r"^[a-z_][a-z0-9_]*(?:\.[a-z_][a-z0-9_]*)*$")
PROJECT_NAME = re.compile(r"[A-Za-z0-9._ -]+")


@dataclass(frozen=True)
class Layout:
    """Where the generated files go. A new project uses the usual names; added to an existing project, every file
    gets a name of its own (from the spec's project name) so that nothing already there is touched."""
    main: str = "src/main.gmd"
    tools: str = "src/tools.gmd"
    mock: str = "mock.json"
    lock: str = LOCK_FILE
    new_project: bool = True

    @property
    def tools_import(self) -> str:
        return self.tools.rsplit("/", 1)[-1]           # the tools file sits beside the main one: imported by name


NEW_PROJECT = Layout()


def layout_for_adding(spec) -> Layout:
    slug = re.sub(r"[^a-z0-9]+", "_", spec.name.lower()).strip("_") or "generated"
    return Layout(main=f"src/{slug}.gmd", tools=f"src/{slug}_tools.gmd", mock=f"{slug}.mock.json",
                  lock=f"generate.{slug}.lock.json", new_project=False)


class GenerateError(GanymedeError):
    """Generation stopped; nothing was written."""


class SpecError(GenerateError):
    """The spec is not usable. `str()` lists every problem."""


# ---------------------------------------------------------------- the spec
@dataclass
class ToolSpec:
    name: str
    params: str
    returns: str
    needs: list
    idempotent: bool = False
    description: str = ""

    @property
    def module(self) -> str:
        return re.sub(r"\W", "_", self.name)

    def param_names(self) -> list:
        return [p.split(":", 1)[0].strip() for p in split_top_level(self.params)]


@dataclass
class FlowSpec:
    name: str
    params: str
    returns: str
    steps: str
    authority: list = field(default_factory=list)

    @property
    def caps_name(self) -> str:
        return f"{self.name}_authority"


@dataclass
class Spec:
    name: str
    purpose: str
    flows: list
    tools: list = field(default_factory=list)
    calls: Optional[int] = None
    time: Optional[str] = None
    cost: Optional[str] = None
    digest: str = ""

    def brief(self) -> str:
        """The spec as the plain text the model is given."""
        out = [f"Project: {self.name}", f"Purpose: {self.purpose}", ""]
        budget = [f"{k} {v}" for k, v in (("calls", self.calls), ("time", self.time), ("cost", self.cost)) if v]
        if budget:
            out += [f"Budget: every flow below must declare `within {{ {self._within()} }}` or stricter. "
                    f"({', '.join(budget)})", ""]
        for f in self.flows:
            out += [f"Flow `{f.name}({f.params}) -> {f.returns}`", f"  What it does: {f.steps}"]
            if f.authority:
                out.append(f"  It must be declared `grants {f.caps_name}`, a capability set that already exists "
                           f"(held authority: {', '.join(f.authority)}). Agents it calls use it with `uses {f.caps_name}`.")
            out.append("")
        if self.tools:
            out.append("Tools (already declared in tools.gmd, with the exact signatures shown there):")
            out += [f"  - {t.name}({t.params}) -> {t.returns}" + (f": {t.description}" if t.description else "")
                    for t in self.tools]
        return "\n".join(out).rstrip() + "\n"

    def _within(self) -> str:
        parts = []
        if self.calls:
            parts.append(f"calls: {self.calls}")
        if self.time:
            parts.append(f"time: {self.time}")
        if self.cost:
            parts.append(f"cost: {self.cost}")
        return ", ".join(parts)


def split_top_level(text: str) -> list:
    """`a: Int, b: [Text: Int]` -> ['a: Int', 'b: [Text: Int]'] (commas inside brackets do not split)."""
    parts, depth, cur = [], 0, []
    for ch in text:
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        if ch == "," and depth == 0:
            parts.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
    last = "".join(cur).strip()
    if last:
        parts.append(last)
    return parts


def seconds_of(text: str) -> Optional[float]:
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*(s|min|h|d)\s*", str(text))
    return float(m.group(1)) * {"s": 1, "min": 60, "h": 3600, "d": 86400}[m.group(2)] if m else None


def dollars_of(text: str) -> Optional[float]:
    m = re.fullmatch(r"\s*\$(\d+(?:\.\d+)?)\s*", str(text))
    return float(m.group(1)) if m else None


def load_spec(path) -> Spec:
    """Read and validate a spec file. Raises SpecError listing every problem found."""
    path = Path(path)
    try:
        raw = path.read_bytes()
    except OSError as e:
        raise SpecError(f"cannot read the spec {path}: {e.strerror or e}") from None
    try:
        data = tomllib.loads(raw.decode("utf-8"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as e:
        raise SpecError(f"{path} is not valid TOML: {e}") from None
    return parse_spec(data, hashlib.sha256(raw).hexdigest())


def parse_spec(data: dict, digest: str = "") -> Spec:
    problems: list = []

    def need(table: dict, key: str, where: str, kind=str):
        v = table.get(key)
        if not isinstance(v, kind) or (kind is str and not v.strip()):
            problems.append(f"{where}: `{key}` is required" + (" and must be text" if kind is str else ""))
            return None
        return v.strip() if kind is str else v

    known = {"project", "budget", "flow", "tool"}
    problems += [f"unknown section [{k}]" for k in data if k not in known]
    project = data.get("project") if isinstance(data.get("project"), dict) else {}
    if not project:
        problems.append("[project] is required, with `name` and `purpose`")
    name = need(project, "name", "[project]") if project else None
    purpose = need(project, "purpose", "[project]") if project else None
    if name and not PROJECT_NAME.fullmatch(name):
        problems.append(f"[project]: name {name!r} may only contain letters, digits, spaces and . _ -")

    budget = data.get("budget") if isinstance(data.get("budget"), dict) else {}
    calls, time, cost = budget.get("calls"), budget.get("time"), budget.get("cost")
    if calls is not None and (not isinstance(calls, int) or isinstance(calls, bool) or calls < 1):
        problems.append("[budget]: `calls` must be a whole number, at least 1")
        calls = None
    if time is not None and seconds_of(time) is None:
        problems.append(f"[budget]: `time` {time!r} is not a duration like 30s, 5min, 2h or 7d")
        time = None
    if cost is not None and dollars_of(cost) is None:
        problems.append(f"[budget]: `cost` {cost!r} is not an amount like \"$0.50\"")
        cost = None
    problems += [f"[budget]: unknown key `{k}`" for k in budget if k not in ("calls", "time", "cost")]

    tools: list = []
    seen_modules: dict = {}
    for i, t in enumerate(data.get("tool") or [], 1):
        where = f"[[tool]] #{i}"
        if not isinstance(t, dict):
            problems.append(f"{where} must be a table")
            continue
        tname = need(t, "name", where)
        where = f"[[tool]] {tname}" if tname else where
        if tname and not re.fullmatch(DOTTED, tname):
            problems.append(f"{where}: name must be words joined by dots, like gh.comment")
        params = t.get("params", "")
        returns = need(t, "returns", where)
        if not isinstance(params, str):
            problems.append(f"{where}: `params` must be text, like \"pr: Int, body: Text\"")
            params = ""
        needs = t.get("needs")
        if not isinstance(needs, list) or not needs or not all(isinstance(n, str) and KIND.match(n) for n in needs):
            problems.append(f"{where}: `needs` is required: the kinds of authority the tool uses, "
                            f"like [\"net\"] or [\"fs.read\"] (kinds only; scopes belong to flows)")
            needs = []
        desc = t.get("description", "")
        if not isinstance(desc, str) or '"' in desc or "\n" in desc:
            problems.append(f"{where}: `description` must be one line of text without double quotes")
            desc = ""
        idem = t.get("idempotent", False)
        if not isinstance(idem, bool):
            problems.append(f"{where}: `idempotent` must be true or false")
            idem = False
        problems += [f"{where}: unknown key `{k}`" for k in t
                     if k not in ("name", "params", "returns", "needs", "idempotent", "description")]
        if tname and returns:
            tool = ToolSpec(tname, params.strip(), returns, needs, idem, desc)
            if tool.module in seen_modules:
                problems.append(f"{where}: its Python module `{tool.module}` collides with tool "
                                f"`{seen_modules[tool.module]}`; rename one")
            seen_modules[tool.module] = tname
            if any(not re.fullmatch(NAME, n) for n in tool.param_names()):
                problems.append(f"{where}: `params` must look like \"name: Type, other: Type\"")
            tools.append(tool)

    flows: list = []
    for i, f in enumerate(data.get("flow") or [], 1):
        where = f"[[flow]] #{i}"
        if not isinstance(f, dict):
            problems.append(f"{where} must be a table")
            continue
        fname = need(f, "name", where)
        where = f"[[flow]] {fname}" if fname else where
        if fname and not re.fullmatch(NAME, fname):
            problems.append(f"{where}: a flow name is one word: letters, digits and _")
        params = f.get("params", "")
        if not isinstance(params, str):
            problems.append(f"{where}: `params` must be text, like \"message: Text\"")
            params = ""
        returns = need(f, "returns", where)
        steps = need(f, "steps", where)
        authority = f.get("authority", [])
        if not isinstance(authority, list) or not all(isinstance(a, str) and AUTHORITY.match(a) for a in authority):
            problems.append(f"{where}: `authority` is a list like [\"fs.read\", \"net(\\\"api.example.com\\\")\"]")
            authority = []
        problems += [f"{where}: unknown key `{k}`" for k in f if k not in ("name", "params", "returns", "steps", "authority")]
        if fname and returns and steps:
            flows.append(FlowSpec(fname, params.strip(), returns, steps, authority))
    if not flows and not any(p.startswith("[[flow]]") for p in problems):
        problems.append("at least one [[flow]] is required")
    names = [f.name for f in flows]
    problems += [f"flow `{n}` is declared twice" for n in sorted({n for n in names if names.count(n) > 1})]
    tool_names = [t.name for t in tools]
    problems += [f"tool `{n}` is declared twice" for n in sorted({n for n in tool_names if tool_names.count(n) > 1})]
    problems += [f"`{n}` is both a flow and a tool" for n in sorted(set(names) & set(tool_names))]

    if problems:
        raise SpecError("the spec has problems:\n" + "\n".join(f"  - {p}" for p in problems))
    return Spec(name, purpose, flows, tools, calls, time, cost, digest)


# ---------------------------------------------------------------- what is rendered, not generated
def render_skeleton(spec: Spec, layout: Layout = NEW_PROJECT) -> dict:
    """The files the model never writes, as {relative path: text}. (Added to an existing project, there is no
    ganymede.toml or .gitignore: the project has its own.)"""
    files = {}
    if layout.new_project:
        files = {"ganymede.toml": MANIFEST.replace("@NAME@", json.dumps(spec.name)).replace("@LANGUAGE@", "1"),
                 ".gitignore": GITIGNORE}
    decls = []
    for f in spec.flows:
        if f.authority:
            decls.append(f"caps {f.caps_name} = [{', '.join(f.authority)}]")
    for t in spec.tools:
        head = f"tool {t.name}({t.params}) -> {t.returns}" + (f" {json.dumps(t.description)}" if t.description else "")
        decls.append(f"{head}\n  needs [{', '.join(t.needs)}]{' idempotent' if t.idempotent else ''}"
                     f" = python \"tools.{t.module}:run\"")
    if decls:
        files[layout.tools] = ("// Written by `gmd generate` from the spec: the tools and the authority each flow holds.\n"
                                  "// Change the spec and generate again rather than widening anything here.\n\n"
                                  + "\n\n".join(decls) + "\n")
    if spec.tools:
        files["tools/__init__.py"] = ""
    for t in spec.tools:
        args = ", ".join(t.param_names())
        files[f"tools/{t.module}.py"] = (
            f'"""Host code for the tool `{t.name}`, declared in {layout.tools}. It runs in a sandboxed worker with only\n'
            f'the authority the calling flow granted ({", ".join(t.needs)})."""\n\n\n'
            f"def run({args}):\n"
            f'    raise NotImplementedError("tool `{t.name}` is not written yet: edit tools/{t.module}.py")\n')
    return files


GUIDE = """\
You write ganymede-flow (.gmd) source. A flow is typed and checked before it runs.

Layout. You write ONLY src/main.gmd. Do not write `import`, `tool` or `caps` declarations: src/tools.gmd (the tools
and capability sets, given to you as "tools.gmd") is imported for you, and a `tool` or `caps` of your own is
rejected. Use the tool and capability-set names exactly as given.

Names. Types start with a capital letter, variants with a lowercase one. A variant is a bare name (`urgent`) or
carries one payload (`rejected(Text)`). Keywords cannot be names: import as type caps tool agent flow needs
idempotent approval uses tools model within grants let mut if else match loop for in max par on_exceed return
fail break await effect true false and or not try with matching min memory per thread event state test mock real
expect. Comments are `// ...`.

Types.
  type Category = billing | bug | other
  type Ticket   = { category: Category, urgency: routine | urgent, summary: Text }
  type Verdict  = approved | rejected(Text)
  [Text] is a list, Text? is a Text or none, [Text: Int] is a map. Built-ins: Text Int Float Bool Unit.

Agents ask a model for a typed answer; the prompt is a string or a text block, and {name} inserts a parameter
(write {{ for a literal brace).
  agent classify(message: Text) -> Ticket
    { "Read this message, pick its category and say how urgent it is.\\n\\n{message}" }
  agent coder(plan: Plan) -> Diff
    uses editor tools [fs.read, fs.write]
    { "Implement this plan: {plan}" }

Flows are ordinary control flow. Budgets, grants and people go in the header.
  flow triage(message: Text) -> Text
    grants editor
    within { calls: 10, time: 5min }
  {
    let ticket = classify(message)
    if ticket.urgency == urgent { await human.approve(ticket) }
    match review(ticket) {
      approved      => return reply(ticket)
      rejected(why) => fail why
    }
  }
Loops must be bounded: `loop max 3 { ... }`, `for x in list { ... }`. Tools are called like functions.
Every `match` must handle every variant. Every path of a flow must `return` or `fail`.

Tests sit in the same file. Every agent, tool and `human.*` call a test can reach must be mocked, and each flow
must be called by at least one test.
  test "urgent tickets wait for approval" {
    mock classify(m) = { category: billing, urgency: urgent, summary: "Charged twice" }
    mock human.approve(v) = approved
    expect triage("I was charged twice!") == "Sorry"
    expect calls(human.approve) == 1
  }
A tool that returns Unit is mocked with an empty block: `mock fs.write(path, text) {}`.

mock.json is a JSON object: each agent name maps to a list of answers, used in order (the last repeats). An
answer is JSON that fits the agent's return type (a plain string for Text), so `gmd run --mock mock.json` works.
Diagnostics carry stable codes (E012 and so on): when you are given some, fix exactly what they say.
"""

GENERATOR_MANIFEST = MANIFEST.replace("@NAME@", '"gmd-generate"').replace("@LANGUAGE@", "1")

GENERATOR_SOURCE = '''\
// The generator behind `gmd generate`, written in ganymede-flow itself: typed answers, bounded calls.
// The orchestration (checking, testing, writing files) is in ganymede_flow/generate.py.

type PlanItem = { kind: Text "type, agent, flow, test or note", name: Text, summary: Text "One sentence" }
type Plan     = { summary: Text "What the project will do, in a sentence or two", items: [PlanItem] }
type Draft    = { source: Text "The complete contents of src/main.gmd",
                  mock_json: Text "The complete contents of mock.json, as JSON text" }

agent plan_project(brief: Text, skeleton: Text, guide: Text) -> Plan
  with { max_tokens: 4000 }
  { """
    You are designing a ganymede-flow project from a spec. List what you will write in src/main.gmd: the types,
    the agents, the flows (exactly those in the spec) and the tests. Add a note for anything the spec leaves
    open that you had to decide.

    Language guide:
    {guide}

    tools.gmd (fixed, already written):
    {skeleton}

    The spec:
    {brief}
    """ }

agent write_draft(brief: Text, skeleton: Text, guide: Text, plan: Plan) -> Draft
  with { max_tokens: 12000 }
  { """
    Write src/main.gmd and mock.json for this plan. Declare every flow in the spec with exactly the signature the
    spec gives. Add at least one test per flow, with every agent, tool and human call mocked. mock.json must
    script every agent so that `gmd run --mock mock.json` works.

    Language guide:
    {guide}

    tools.gmd (fixed, already written):
    {skeleton}

    The spec:
    {brief}

    The approved plan:
    {plan}
    """ }

agent repair_draft(brief: Text, skeleton: Text, guide: Text, plan: Plan, draft: Draft, problems: Text) -> Draft
  with { max_tokens: 12000 }
  { """
    Your draft was checked and has problems. Return the corrected, complete src/main.gmd and mock.json. Fix
    what the problems say and change nothing else.

    Language guide:
    {guide}

    tools.gmd (fixed, already written):
    {skeleton}

    The spec:
    {brief}

    The approved plan:
    {plan}

    Your draft:
    {draft}

    The problems:
    {problems}
    """ }

flow make_plan(brief: Text, skeleton: Text, guide: Text) -> Plan
  within { calls: 2, time: 5min }
{
  return plan_project(brief, skeleton, guide)
}

flow make_draft(brief: Text, skeleton: Text, guide: Text, plan: Plan) -> Draft
  within { calls: 2, time: 10min }
{
  return write_draft(brief, skeleton, guide, plan)
}

flow make_repair(brief: Text, skeleton: Text, guide: Text, plan: Plan, draft: Draft, problems: Text) -> Draft
  within { calls: 2, time: 10min }
{
  return repair_draft(brief, skeleton, guide, plan, draft, problems)
}
'''


def render_readme(spec: Spec) -> str:
    flows = "\n".join(f"- `{f.name}({f.params}) -> {f.returns}`: {f.steps}" for f in spec.flows)
    first = spec.flows[0]
    return (f"# {spec.name}\n\n{spec.purpose}\n\nGenerated by `gmd generate` (experimental) from a spec; "
            f"see `{LOCK_FILE}`.\n\n## Flows\n\n{flows}\n\n## Try it\n\n"
            f"    gmd check\n    gmd test\n    gmd estimate src/main.gmd {first.name}\n"
            f"    gmd run src/main.gmd {first.name} ... --mock mock.json --yes     # no API key needed\n\n"
            + ("## Tools\n\nThe tools are declared in `src/tools.gmd` and their Python code is a stub that raises "
               "`NotImplementedError`: write the bodies in `tools/`.\n" if spec.tools else ""))


# ---------------------------------------------------------------- assembling and verifying a draft
def assemble(spec: Spec, skeleton: dict, source: str, mock_json: str, layout: Layout = NEW_PROJECT) -> dict:
    files = dict(skeleton)
    names = "|".join(re.escape(n) for n in {"tools.gmd", layout.tools_import})      # the model is told "tools.gmd"
    body = "\n".join(l for l in source.splitlines() if not re.match(rf'^\s*import\s+"(?:{names})"\s*$', l)).strip()
    head = "// Written by `gmd generate`; edit freely.\n" + (f'import "{layout.tools_import}"\n' if layout.tools in skeleton else "")
    files[layout.main] = head + "\n" + body + "\n"
    files[layout.mock] = mock_json.strip() + "\n"
    if layout.new_project:
        files["README.md"] = render_readme(spec)
    return files


def _write(root: Path, files: dict) -> None:
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8", newline="\n")


def _uncommented(source: str) -> str:
    return "\n".join(re.sub(r"//.*$", "", line) for line in source.splitlines())


def _shown(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return str(path)


def _error_lines(project, root: Path) -> list:
    out = []
    for path, diagnostics in project.check().items():
        for d in diagnostics:
            if d.is_error:
                line = getattr(getattr(d, "pos", None), "line", "?")
                out.append(f"{_shown(Path(path), root)}:{line}: {d.code} {d.message}" + (f" ({d.help})" if d.help else ""))
    return out


def _norm(text: str) -> str:
    return re.sub(r"\s+", "", re.sub(r'"[^"]*"', "", text))


def _flow_problems(spec: Spec, src: str, main: str = "src/main.gmd") -> list:
    code = _uncommented(src)
    problems = []
    for f in spec.flows:
        m = re.search(rf"(?m)^[ \t]*flow\s+{re.escape(f.name)}\s*\((?P<p>.*?)\)\s*->\s*(?P<r>[^\n{{]*)", code, re.S)
        if not m:
            problems.append(f"flow `{f.name}` is not declared in {main}")
            continue
        returns = re.split(r"\b(?:within|grants)\b", m["r"])[0]
        if _norm(m["p"]) != _norm(f.params) or _norm(returns) != _norm(f.returns):
            problems.append(f"flow `{f.name}` must be declared `flow {f.name}({f.params}) -> {f.returns}` exactly as in the spec")
        if f.authority:
            region = re.split(r"(?m)^[ \t]*(?:flow|agent|tool|type|caps|test|event|state)\b", code[m.end():], maxsplit=1)[0]
            if not re.search(rf"\bgrants\s+{re.escape(f.caps_name)}\b", region):
                problems.append(f"flow `{f.name}` must be declared `grants {f.caps_name}` (the authority the spec gives it)")
    return problems


def verify(spec: Spec, files: dict, layout: Layout = NEW_PROJECT, context: Optional[dict] = None) -> list:
    """Every reason these files are not yet acceptable, as plain text a model can act on. Empty means they are.
    `context` is more files to check them beside (an existing project's ganymede.toml); they are not judged."""
    from .api import Project           # imported here: api imports a lot, and only generation needs it
    src, mock_json = files[layout.main], files[layout.mock]
    main, mock = layout.main, layout.mock
    problems = []
    declared = re.findall(r"(?m)^[ \t]*agent\s+([A-Za-z_][\w.]*)", _uncommented(src))
    if re.search(r"(?m)^[ \t]*(?:tool|caps)\s+[A-Za-z_]", _uncommented(src)):
        problems.append(f"{main} declares a `tool` or `caps` of its own; only {layout.tools} may, and it is fixed")
    try:
        script = json.loads(mock_json)
        if not isinstance(script, dict):
            raise ValueError
    except ValueError:
        problems.append(f"{mock} is not a JSON object of agent name -> list of answers")
    else:
        problems += [f"{mock} scripts `{k}`, which is not an agent in {main}" for k in script if k not in declared]
        problems += [f"{mock} has no answers for agent `{a}`" for a in declared if a not in script]
    problems += _flow_problems(spec, src, main)
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        _write(root, {**(context or {}), **files})
        with Project(root, mock={}, journal=":memory:") as project:
            errors = _error_lines(project, root)
            if errors:
                return problems + errors                    # nothing below means anything until the files check
            results = project.test()
            if not results:
                problems.append(f"there are no tests: add `test` declarations to {main}")
            problems += [f"test \"{r.name}\" fails: {r.message}" for r in results if not r.passed]
            blocks = re.split(r'(?m)^[ \t]*test\s+"', _uncommented(src))[1:]
            problems += [f"no test calls flow `{f.name}`" for f in spec.flows
                         if not any(re.search(rf"\b{re.escape(f.name)}\s*\(", b) for b in blocks)]
            problems += _budget_problems(spec, project)
    return problems


def _budget_problems(spec: Spec, project) -> list:
    if not (spec.calls or spec.time or spec.cost):
        return []
    problems = []
    for f in spec.flows:
        try:
            worst = project.estimate(f.name)
        except GanymedeError as e:
            problems.append(f"cannot estimate flow `{f.name}`: {e}")
            continue
        if spec.calls and worst["calls"] > spec.calls:
            problems.append(f"flow `{f.name}` can make {worst['calls']} model calls; the spec allows {spec.calls}")
        limit = seconds_of(spec.time) if spec.time else None
        if limit is not None and worst["seconds"] > limit:
            problems.append(f"flow `{f.name}` can take {worst['seconds']:.0f}s; the spec allows {spec.time}")
        cap = dollars_of(spec.cost) if spec.cost else None
        if cap is not None and worst["cost_usd"] is not None and worst["cost_usd"] > cap:
            problems.append(f"flow `{f.name}` can cost ${worst['cost_usd']:.2f}; the spec allows {spec.cost}")
    return problems


def check_skeleton(spec: Spec, skeleton: dict, layout: Layout = NEW_PROJECT, context: Optional[dict] = None) -> None:
    """The tools and capability sets must check on their own, before any model is asked anything."""
    if layout.tools not in skeleton:
        return
    from .api import Project
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        _write(root, {**(context or {}), **skeleton})
        with Project(root, mock={}, journal=":memory:") as project:
            errors = _error_lines(project, root)
    if errors:
        raise SpecError("the spec's tools and authority do not check (tools may use only built-in types here, "
                        "such as Text, Int, [Text] or Text?):\n" + "\n".join(f"  - {e}" for e in errors))


# ---------------------------------------------------------------- the run
@dataclass
class Generated:
    target: Path
    files: list
    plan: dict
    repairs: int
    main: str = "src/main.gmd"            # the file with the flows (named after the project when added to one)


def _plan_adding(spec: Spec, target: Path, layout: Layout, skeleton: dict) -> dict:
    """Refuse, before any model is asked, to add to something that is not a project, to overwrite a file, or to
    declare a flow the project already has. Returns the files to check the new ones beside (its ganymede.toml)."""
    from .doctor import flow_files
    from .project import load_manifest
    manifest_file = target / "ganymede.toml"
    if not target.is_dir() or not manifest_file.is_file():
        raise GenerateError(f"{target} has no ganymede.toml, so there is no project to add to "
                            f"(leave out --add to make a new project there)")
    try:
        load_manifest(manifest_file)
    except GanymedeError as e:
        raise GenerateError(f"cannot add to {target}: {e}") from None
    # tools/__init__.py is an empty marker: it is kept if it is there, not a collision
    ours = [p for p in (*skeleton, layout.main, layout.mock, layout.lock) if p != "tools/__init__.py"]
    taken = [p for p in ours if (target / p).exists()]
    if taken:
        raise GenerateError(f"{target} already has {', '.join(taken)}; nothing is overwritten, so move "
                            f"{'it' if len(taken) == 1 else 'them'} or give the spec another project name")
    declared = {}
    for path in flow_files(target):
        for name in re.findall(r"(?m)^[ \t]*flow\s+([A-Za-z_]\w*)", _uncommented(path.read_text(encoding="utf-8", errors="replace"))):
            declared.setdefault(name, path)
    clash = [f"`{f.name}` (in {_shown(declared[f.name], target)})" for f in spec.flows if f.name in declared]
    if clash:
        raise GenerateError(f"the project already has a flow named {', '.join(clash)}; "
                            f"rename it in the spec, so that `gmd run` stays unambiguous")
    return {"ganymede.toml": manifest_file.read_text(encoding="utf-8")}


def _prepare(spec: Spec, target: Path, add: bool):
    """Everything checked before any model is asked: where the files go, and that the spec's tools and authority
    check. Returns (layout, skeleton, context)."""
    layout = layout_for_adding(spec) if add else NEW_PROJECT
    skeleton = render_skeleton(spec, layout)
    context = None
    if add:
        context = _plan_adding(spec, target, layout, skeleton)
    elif target.exists() and (not target.is_dir() or any(target.iterdir())):
        raise GenerateError(f"{target} already exists and is not empty (to add the spec's flows to an existing "
                            f"project, pass --add)")
    check_skeleton(spec, skeleton, layout, context)
    return layout, skeleton, context


def brief(spec: Spec, target, *, add: bool = False) -> str:
    """What the model would be given for `spec`: the spec as text, the fixed tools.gmd and the language guide,
    plus the shape of the answers a `--mock` script gives. Runs the same checks as `generate` before any model is
    asked, and calls no model. Lets another model (or a person) write the script for `gmd generate --mock`."""
    layout, skeleton, _ = _prepare(spec, Path(target), add)
    tools_text = skeleton.get(layout.tools, "(none: the spec declares no tools and no authority)")
    return (f"# The spec\n\n{spec.brief()}\n# tools.gmd (fixed, written by gmd generate; imported for you)\n\n"
            f"{tools_text.rstrip()}\n\n# The language guide\n\n{GUIDE}\n"
            "# Answers in a --mock script\n\n"
            'A script for `gmd generate --mock FILE` is a JSON object with these keys, each a list of answers used in '
            'order:\n'
            '  "plan_project": [{"summary": Text, "items": [{"kind": "type|agent|flow|test|note", "name": Text, '
            '"summary": Text}]}]\n'
            '  "write_draft":  [{"source": "<all of src/main.gmd>", "mock_json": "<all of mock.json, as JSON text>"}]\n'
            '  "repair_draft": [... the same shape as write_draft, one per repair ...]\n')


def generate(spec: Spec, target, *, approve: Callable[[dict], bool], mock=None, api_key: Optional[str] = None,
             provider=None, attempts: int = DEFAULT_ATTEMPTS, say: Callable[[str], None] = lambda _s: None,
             add: bool = False) -> Generated:
    """Generate the project for `spec` into `target` (a folder that does not exist or is empty).

    With `add=True`, `target` is an existing project instead: the spec's flows go into files of their own
    (`src/<name>.gmd`, `src/<name>_tools.gmd`, `<name>.mock.json`, `generate.<name>.lock.json`, and tool stubs in
    tools/), checked beside the project's own ganymede.toml. Nothing that is there is changed or overwritten.

    `approve(plan)` sees the model's plan before any file is written; returning False stops with nothing written.
    The model comes from `provider`, `mock` (a dict or a path, as for `gmd run --mock`), `api_key` or
    ANTHROPIC_API_KEY. After at most `attempts` repairs, a draft that still has problems raises GenerateError
    that lists them. Only a draft that checks, passes its tests and fits the spec's budget is written."""
    from .api import GanymedeUsageError, Project
    from .providers import MockProvider
    if not 0 <= attempts <= MAX_ATTEMPTS:
        raise GenerateError(f"attempts must be between 0 and {MAX_ATTEMPTS}")
    target = Path(target)
    layout, skeleton, context = _prepare(spec, target, add)
    if mock is not None and provider is None:
        script = mock if isinstance(mock, dict) else json.loads(Path(mock).read_text(encoding="utf-8"))
        provider = MockProvider(script)          # one script for the whole generation, consumed across its runs
    brief = spec.brief()
    tools_text = skeleton.get(layout.tools, "(none: the spec declares no tools and no authority)")

    with tempfile.TemporaryDirectory() as d:
        gen = Path(d)
        _write(gen, {"ganymede.toml": GENERATOR_MANIFEST, "generator.gmd": GENERATOR_SOURCE})
        with Project(gen, provider=provider, api_key=api_key, journal=":memory:") as project:
            def ask(flow: str, *args) -> dict:
                try:
                    r = project.run(flow, *args)
                except GanymedeUsageError as e:
                    raise GenerateError(f"{e} (or pass --mock FILE)") from None
                if not r.done:
                    raise GenerateError(f"the generator's `{flow}` step did not finish ({r.status}): {r.message}")
                return r.result

            say("planning")
            plan = ask("make_plan", brief, tools_text, GUIDE)
            if not approve(plan):
                raise GenerateError("the plan was not approved; nothing was written")
            say("drafting")
            draft = ask("make_draft", brief, tools_text, GUIDE, plan)
            repairs = 0
            while True:
                files = assemble(spec, skeleton, draft["source"], draft["mock_json"], layout)
                problems = verify(spec, files, layout, context)
                if not problems:
                    break
                if repairs >= attempts:
                    raise GenerateError(
                        f"the draft still has {len(problems)} problem(s) after {repairs} repair(s); nothing was written:\n"
                        + "\n".join(f"  - {p}" for p in problems))
                repairs += 1
                say(f"repairing ({repairs} of {attempts}): {len(problems)} problem(s)")
                draft = ask("make_repair", brief, tools_text, GUIDE, plan, draft, "\n".join(f"- {p}" for p in problems))

    files[layout.lock] = json.dumps({"generator": "gmd generate (experimental)", "ganymede_flow": __version__,
                                     "language": "1", "spec_sha256": spec.digest, "plan": plan,
                                     **({} if layout.new_project else {"added_to_existing_project": True})},
                                    indent=2) + "\n"
    if (target / "tools/__init__.py").exists():
        files.pop("tools/__init__.py", None)               # an existing project's own marker stays as it is
    _write(target, files)
    return Generated(target, sorted(files), plan, repairs, layout.main)
