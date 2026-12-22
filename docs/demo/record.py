"""Record the README's terminal animations from real `gmd` output.

    python docs/demo/record.py             # all of them
    python docs/demo/record.py generate    # docs/demo/generate.svg: `gmd generate` from a spec
    python docs/demo/record.py plugin      # docs/demo/plugin.svg: the Claude Code plugin, install to a run
    python docs/demo/record.py batch-check # docs/demo/batch-check.svg: the refund batch, checked before it runs
    python docs/demo/record.py batch-run   # docs/demo/batch-run.svg: the refund batch waits for a person, then resumes

Each recording copies its project to a temporary folder, runs each command there with scripted model answers
(no API key needed), and writes an SVG that types each command and shows what it printed. The animation uses
SMIL, which GitHub and browsers play in an <img>. Run it again when the output changes.

The `plugin` recording also shows a conversation with Claude Code (`Chat` scenes). It is an illustration, written to
follow the guided skill in plugins/ganymede-flow; every `gmd` line is still real output. The spec, the draft and the
tools' code are in docs/demo/plugin/. It reads a public repository's issues from api.github.com, so it needs a network.

The `batch-*` recordings run examples/refund-batch. `batch-check` first makes two mistakes in its copy (an `Edit`
that is not shown), lets `gmd check` find them, and then shows the fix as an `Edit` that is. `gmd` is always this
checkout's, whatever else is installed.
"""
from __future__ import annotations

import html
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
GMD = [sys.executable, "-m", "ganymede_flow_cli"]

COLS = 98                  # characters per line before a line is cut with …
CHAR_W, LINE_H, FONT = 7.8, 18, 13
PAD_X, PAD_TOP, PAD_BOTTOM = 18, 44, 18
TYPE_S, AFTER_TYPE_S, LINE_S = 0.035, 0.45, 0.05

@dataclass
class Recording:
    out: str                  # the SVG, in docs/demo/
    source: Path              # copied to a temporary folder; the first scene runs in it
    title: str
    label: str
    # each scene: the command shown, the arguments it runs with, lines to keep, how long to show the result, and
    # the folder (inside the copy) it runs in
    scenes: list
    cols: int = 98            # characters per line before a line is cut with …


@dataclass
class Chat:
    """A turn in Claude Code: what the person types (shown after `> `), and Claude's answer, which may name files
    of the recording's source folder as `{file:NAME}` (its lines) or `{plan:NAME}` (the plan in a generate script), and
    the total of the last `gmd estimate` as `{cost}`. With the prompt `● `, it is Claude that speaks."""
    said: str
    answer: list
    hold: float
    prompt: str = "> "


@dataclass
class Files:
    """Files put into the copy (from the source folder: where they go) or removed from it, not shown."""
    copy: dict
    remove: list = field(default_factory=list)

    def apply(self, source: Path, project: Path) -> None:
        for name, to in self.copy.items():
            shutil.copyfile(source / name, project / to)
        for name in self.remove:
            (project / name).unlink()


@dataclass
class Edit:
    """A change to a file of the copy, made between commands: each (old, new) replaces text that occurs once. Shown
    (after `✎ `) as `note` and the lines removed and added, unless `shown` is False."""
    note: str
    file: str
    changes: list
    hold: float = 2.5
    shown: bool = True

    def apply(self, project: Path) -> list[str]:
        path = project / self.file
        text = path.read_text(encoding="utf-8")
        diff = [self.file]
        for old, new in self.changes:
            if text.count(old) != 1:
                raise SystemExit(f"edit of {self.file}: the text to replace occurs {text.count(old)} times: {old!r}")
            text = text.replace(old, new)
            diff += ["- " + l for l in old.splitlines() if l not in new.splitlines()]
            diff += ["+ " + l for l in new.splitlines() if l not in old.splitlines()]
        path.write_text(text, encoding="utf-8")
        return [tidy(l) for l in diff]


def pick(*patterns: str):
    """Keep only the lines that match one of these regular expressions."""
    return lambda lines: [l for l in lines if any(re.search(p, l) for p in patterns)]


# The two mistakes `batch-check` makes before `gmd check` runs, and the fix it then shows.
BATCH_MISTAKES = [("            ask_customer => return for_a_person(t.id)\n", ""),
                  ("flow refund_batch(tickets: [Ticket] max 50) -> Report\n  grants [orders.read, payments.write]",
                   "flow refund_batch(tickets: [Ticket] max 50) -> Report\n  grants [orders.read]")]
BATCH_FIX = [("          match d.verdict {\n            decline      => return not_refunded(t.id)\n",
              "          match d.verdict {\n            decline      => return not_refunded(t.id)\n"
              "            ask_customer => return for_a_person(t.id)\n"),
             ("  grants [orders.read]\n  within", "  grants [orders.read, payments.write]\n  within")]


# What the plugin recording's workflow may reach and when it asks: the `authority` and approval in issue-digest.toml.
LABEL = ["  Can reach       api.github.com; may write files in out/",
         "  Asks you        before saving the digest"]


def chat_lines(answer: list, source: Path) -> list[str]:
    out = []
    for line in answer:
        m = re.fullmatch(r"\{(file|plan):(.+)\}", line)
        if not m:
            out.append(line)
        elif m.group(1) == "file":
            out += ["  " + l if l else "" for l in (source / m.group(2)).read_text(encoding="utf-8").splitlines()]
        else:
            import json
            plan = json.loads((source / m.group(2)).read_text(encoding="utf-8"))["plan_project"][0]
            out.append(f"  {plan['summary']}")
            out += [f"  {i['kind']:6} {i['name']}: {i['summary']}" for i in plan["items"]]
    return [tidy(l) for l in out]


RECORDINGS = {
    "generate": Recording(
        "generate.svg", HERE / "generate",
        "ganymede-flow: generate a project from a spec, then check, test and run it",
        "gmd generate writing a project from a spec, then gmd check, test and run on it",
        [("gmd generate review-bot.toml --mock script.json --yes",
          ["generate", "review-bot.toml", "--mock", "script.json", "--yes"], None, 5.0, "."),
         ("gmd check", ["check"], None, 2.4, "review-bot"),
         ("gmd test", ["test"], None, 3.2, "review-bot"),
         ('gmd run src/main.gmd review_diff "auth.py: skip the password check" --mock mock.json --yes',
          ["run", "src/main.gmd", "review_diff", "auth.py: skip the password check", "--mock", "mock.json", "--yes"],
          None, 4.5, "review-bot")]),
    "plugin": Recording(
        "plugin.svg", HERE / "plugin",
        "ganymede-flow in Claude Code: say what you want, approve what it may cost and reach, and get a workflow "
        "whose tools work",
        "Claude Code installing the ganymede-flow plugin; the new-project skill asks what to build and shows a label: "
        "what it can cost, what it can reach and when it asks you. gmd generate then writes the project, a tool reads "
        "real GitHub issues, gmd check, test, estimate and run pass, and the label is shown again with the worst case",
        [Chat("/plugin install ganymede-flow --marketplace ziv-shapira/ganymede-flow",
              ["ganymede-flow installed, with /ganymede-flow:new-project and /ganymede-flow:change"], 1.2),
         Chat("/ganymede-flow:new-project", ["What should your project do?"], 0.8),
         Chat("Summarize a GitHub repo's newest issues, and save the digest once I approve it.",
              ["Which public repository can I try it on? It only reads."], 1.0),
         Chat("pallets/click", ["issue-digest: summarizes a repository's newest issues and saves the digest",
                                "  Costs at most   $0.50 a run (the limit; the real worst case comes once it is written)",
                                *LABEL, "", "Build this?"], 4.5),
         Chat("Yes", ["Writing it. gmd checks the draft and runs its tests before it saves anything:"], 0.8),
         ("gmd generate issue-digest.toml --mock script.json --yes --max-attempts 0",
          ["generate", "issue-digest.toml", "--mock", "script.json", "--yes", "--max-attempts", "0"], None, 1.8, ".",
          "generated"),
         Files({"tools/github_issues.py": "issue-digest/tools/github_issues.py",
                "tools/digest_save.py": "issue-digest/tools/digest_save.py",
                "try_tool.gmd": "issue-digest/src/try_tool.gmd"}),
         Chat("I wrote the tools' code. Reading issues changes nothing, so I'll try it for real:", [], 0.6, "● "),
         ("gmd run src/try_tool.gmd try_tool --no-journal --mock mock.json",
          ["run", "src/try_tool.gmd", "try_tool", "--no-journal", "--mock", "mock.json"], None, 3.0, "issue-digest"),
         Files({}, remove=["issue-digest/src/try_tool.gmd"]),
         ("gmd test", ["test"], None, 1.6, "issue-digest"),
         ("gmd estimate src/main.gmd digest", ["estimate", "src/main.gmd", "digest"],
          pick(r"^flow ", r"statement", r"total", r"declared", r"[✓✗] "), 2.4, "issue-digest"),
         ("gmd run src/main.gmd digest pallets/click --mock mock.json",
          ["run", "src/main.gmd", "digest", "pallets/click", "--mock", "mock.json"], None, 3.5, "issue-digest"),
         Chat("Done. It stopped to ask you, as it should. What you have:",
              ["issue-digest: summarizes a repository's newest issues and saves the digest",
               "  Costs at most   {cost} a run (worst case, from gmd estimate)", *LABEL,
               "  Tried for real  reading issues: yes. Saving the digest: not yet"], 5.0, "● ")]),
    "batch-check": Recording(
        "batch-check.svg", ROOT / "examples" / "refund-batch",
        "ganymede-flow: a refund batch checked before it runs: two mistakes caught, the worst case as a formula, "
        "and tests for the bad nights",
        "gmd check finds an unhandled case and a sub-flow that could pay without being allowed to; after the fix, "
        "gmd check is clean, gmd estimate shows the worst case growing as 1 + 2n calls within a budget that grows "
        "the same way, and gmd "
        "test passes seven tests reaching every match arm",
        [Edit("make two mistakes", "src/batch.gmd", BATCH_MISTAKES, shown=False),
         ("gmd check", ["check"], None, 6.5, "."),
         Edit("fix: handle ask_customer, and let the batch pay", "src/batch.gmd", BATCH_FIX, 3.5),
         ("gmd check", ["check"], None, 1.8, "."),
         ("gmd estimate src/batch.gmd refund_batch", ["estimate", "src/batch.gmd", "refund_batch"],
          pick(r"^flow |statement|settle|return|─|total|grows|^\s+(calls|tokens|cost|growth) |declared|[✓⚠] "),
          7.0, "."),
         ("gmd test", ["test"], None, 4.0, ".")], cols=106),
    "batch-run": Recording(
        "batch-run.svg", ROOT / "examples" / "refund-batch",
        "ganymede-flow: a night's refund batch runs in parallel, waits for a person on the large refunds, and "
        "resumes without paying anything twice",
        "gmd run settles 12 refund tickets in parallel and suspends with two refunds over $100 waiting for "
        "approval; gmd resume --approve replays the finished steps from the journal, pays the two approved refunds, "
        "and reports $670.00 refunded",
        [('gmd run src/batch.gmd refund_batch "@tickets.json" --mock mock.json',
          ["run", "src/batch.gmd", "refund_batch", "@tickets.json", "--mock", "mock.json"], -15, 6.0, "."),
         ("gmd resume {run} --approve --mock mock.json", ["resume", "{run}", "--approve", "--mock", "mock.json"],
          pick(r"resuming", r"par for", r"payments\.refund", r"human\.approve", r"^✓", r'^\s+"refunded_cents"'),
          8.0, ".")], cols=106),
}


def record(rec: Recording) -> list[tuple[str, str, list[str], float]]:
    """Each scene as (prompt, what is typed, the lines shown, how long they stay)."""
    global COLS
    COLS = rec.cols
    shown = []
    with tempfile.TemporaryDirectory() as tmp:
        project = Path(tmp) / "work"
        shutil.copytree(rec.source, project, ignore=shutil.ignore_patterns(".ganymede", "node_modules"))
        env = {**os.environ, "NO_COLOR": "1", "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1",
               "PYTHONPATH": os.pathsep.join([str(ROOT), str(ROOT / "cli"), os.environ.get("PYTHONPATH", "")])}
        env.pop("ANTHROPIC_API_KEY", None)
        run_id = cost = ""
        for scene in rec.scenes:
            if isinstance(scene, Chat):
                answer = [line.replace("{cost}", cost) for line in scene.answer]
                shown.append((scene.prompt, scene.said, chat_lines(answer, rec.source), scene.hold))
                continue
            if isinstance(scene, Files):
                scene.apply(rec.source, project)
                continue
            if isinstance(scene, Edit):
                diff = scene.apply(project)
                if scene.shown:
                    shown.append(("✎ ", scene.note, diff, scene.hold))
                continue
            command, args, keep, hold, where, *start = scene
            args = [a.replace("{run}", run_id) for a in args]
            done = subprocess.run(GMD + args, cwd=project / where, env=env, stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT, text=True, encoding="utf-8", stdin=subprocess.DEVNULL)
            text = done.stdout
            if "✗ runtime error" in text:
                raise SystemExit(f"`{command}` failed, so nothing was recorded:\n{text}")
            if args[0] == "estimate" and (total := re.search(r"^\s*total .*?\$([\d.,]+)", text, re.M)):
                cost = f"${float(total.group(1).replace(',', '')):.2f}"
            found = re.search(r"\brun_[0-9a-f]+\b", text)
            run_id = run_id or (found.group(0) if found else "")
            for here in {str(project / where), str((project / where).resolve())}:       # paths as the project sees them
                text = text.replace(here + os.sep, "")
            text = text.replace("python " + " ".join(GMD[1:]), "gmd").replace(" ".join(GMD[1:]), "gmd")
            lines = [tidy(line) for line in text.splitlines()]
            lines = drop_next(drop_prompt([line for line in lines if not line.startswith("  resume with:")]))
            if start:                       # leave out what comes before this line (a plan already shown)
                lines = lines[next(i for i, l in enumerate(lines) if l.startswith(start[0])):]
            while lines and not lines[-1].strip():
                lines.pop()
            if callable(keep):
                lines = keep(lines)
            elif keep:
                lines = lines[:keep] if keep > 0 else lines[keep:]
            shown.append(("$ ", command.replace("{run}", run_id), lines, hold))
    return shown


def drop_next(lines: list[str]) -> list[str]:
    """`gmd generate` ends with a `Next:` list of commands the recording runs itself; leave it out, and write the
    folder it made with a `/`, whatever the platform."""
    out, skip = [], False
    for line in lines:
        if line == "Next:":
            skip = True
            continue
        if skip:
            skip = line.startswith("  ")
            if skip:
                continue
            if not line.strip():
                continue
        out.append(re.sub(r"^(generated \S+?)\\$", r"\1/", line))
    return out


def drop_prompt(lines: list[str]) -> list[str]:
    """Nobody answers the approval prompt while recording, so the run suspends; the suspended message says what
    it waits for, so the unanswered prompt (and the blank line before it) is left out."""
    out, skip = [], False
    for line in lines:
        if line.startswith("Approval requested:"):
            skip = True
            if out and not out[-1].strip():
                out.pop()
            continue
        if skip:
            skip = not line.startswith("Approve?")
            continue
        out.append(line)
    return out


def tidy(line: str) -> str:
    line = line.replace(sys.executable + " -m ganymede_flow_cli", "gmd").replace("python -m ganymede_flow_cli", "gmd")
    if line.startswith("── ") or line.lstrip().startswith("--> "):     # a file name: the same on every platform
        line = line.replace("\\", "/")
    return line if len(line) <= COLS else line[: COLS - 1] + "…"


def colour(line: str, prompt: str = "$ ") -> str:
    s = line.lstrip()
    if prompt == "✎ ":                             # an edit: removed and added lines
        return "err" if line.startswith("- ") else "ok" if line.startswith("+ ") else "dim"
    if s.startswith("✓"):
        return "ok"
    if s.startswith(("⏸", "Approval requested", "Approve?")):
        return "wait"
    if s.startswith(("✗", "error")):
        return "err"
    if s.startswith(("▷", "▶")) or "(replayed from journal)" in s or s.startswith("(") or s.startswith("assumes"):
        return "dim"
    return ""


def svg(scenes: list[tuple[str, str, list[str], float]], title: str, label: str) -> str:
    rows = max(len(lines) for _, _, lines, _ in scenes) + 2
    width = round(PAD_X * 2 + COLS * CHAR_W)
    height = PAD_TOP + rows * LINE_H + PAD_BOTTOM
    parts, t = [], 0.0
    for i, (prompt, command, lines, hold) in enumerate(scenes):
        start = t
        typed = start + len(command) * TYPE_S
        shown_at = typed + AFTER_TYPE_S
        end = shown_at + len(lines) * LINE_S + hold
        y0 = PAD_TOP + LINE_H
        steps = ";".join(f"{min(k, len(command) + len(prompt)) * CHAR_W:.1f}"
                         for k in range(len(command) + len(prompt) + 1))
        g = [f'<g opacity="0">{show(start, end)}',
             f'<clipPath id="c{i}"><rect x="{PAD_X}" y="{y0 - LINE_H + 4}" width="0" height="{LINE_H}">'
             f'<animate attributeName="width" values="{steps}" calcMode="discrete" fill="freeze" '
             f'begin="loop.begin+{start:.2f}s" dur="{typed - start + 0.001:.2f}s"/>'
             f'<set attributeName="width" to="0" begin="loop.begin+{end:.2f}s"/></rect></clipPath>',
             f'<text x="{PAD_X}" y="{y0}" clip-path="url(#c{i})"><tspan class="prompt">{html.escape(prompt)}</tspan>'
             f'<tspan class="cmd">{html.escape(command)}</tspan></text>']
        for n, line in enumerate(lines):
            if not line.strip():
                continue
            at = shown_at + n * LINE_S
            kind = colour(line, prompt) or ("say" if prompt in ("> ", "● ") else "")
            cls = f' class="{kind}"' if kind else ""
            g.append(f'<text x="{PAD_X}" y="{y0 + (n + 1) * LINE_H}" opacity="0"{cls} xml:space="preserve">'
                     f'{show(at, end)}{html.escape(line)}</text>')
        g.append("</g>")
        parts.append("".join(g))
        t = end + 0.3
    total = t + 1.0
    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" role="img" aria-label="{html.escape(label)}">
<title>{html.escape(title)}</title>
<style>
  text {{ font: {FONT}px ui-monospace, "Cascadia Code", "SF Mono", Menlo, Consolas, "DejaVu Sans Mono", monospace; fill: #d8d8d2; white-space: pre; }}
  .prompt {{ fill: #69db7c; }} .cmd {{ fill: #ffffff; font-weight: 600; }}
  .ok {{ fill: #69db7c; }} .wait {{ fill: #ffd43b; }} .err {{ fill: #ff8787; }} .dim {{ fill: #8f8f88; }} .say {{ fill: #a5d8ff; }}
</style>
<rect width="{width}" height="{height}" rx="10" fill="#1b1b1a"/>
<circle cx="20" cy="18" r="6" fill="#ff5f57"/><circle cx="40" cy="18" r="6" fill="#febc2e"/><circle cx="60" cy="18" r="6" fill="#28c840"/>
<rect width="0" height="0"><animate id="loop" attributeName="width" from="0" to="0" dur="{total:.2f}s" begin="0s;loop.end"/></rect>
{chr(10).join(parts)}
</svg>
"""


def show(start: float, end: float) -> str:
    return (f'<set attributeName="opacity" to="1" begin="loop.begin+{start:.2f}s"/>'
            f'<set attributeName="opacity" to="0" begin="loop.begin+{end:.2f}s"/>')


if __name__ == "__main__":
    wanted = sys.argv[1:] or list(RECORDINGS)
    unknown = [w for w in wanted if w not in RECORDINGS]
    if unknown:
        raise SystemExit(f"unknown recording {unknown[0]!r}; choose from: {', '.join(RECORDINGS)}")
    for name in wanted:
        rec = RECORDINGS[name]
        out = HERE / rec.out
        out.write_text(svg(record(rec), rec.title, rec.label), encoding="utf-8")
        print(f"wrote {out}")
