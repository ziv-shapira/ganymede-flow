"""Record the README's terminal animations from real `gmd` output.

    python docs/demo/record.py             # both
    python docs/demo/record.py demo        # docs/demo/demo.svg: check, estimate, run, resume
    python docs/demo/record.py generate    # docs/demo/generate.svg: `gmd generate` from a spec
    python docs/demo/record.py plugin      # docs/demo/plugin.svg: the Claude Code plugin, install to a run

Each recording copies its project to a temporary folder, runs each command there with scripted model answers
(no API key needed), and writes an SVG that types each command and shows what it printed. The animation uses
SMIL, which GitHub and browsers play in an <img>. Run it again when the output changes.

The `plugin` recording also shows a conversation with Claude Code (`Chat` scenes), abridged from a real session
of the guided skill in plugins/ganymede-flow. Claude's answers there are the spec and the plan in
docs/demo/plugin/, so they stay in step with what `gmd generate` is given; every `gmd` line is still real output.
"""
from __future__ import annotations

import html
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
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


@dataclass
class Chat:
    """A turn in Claude Code: what the person types (shown after `> `), and Claude's answer, which may name files
    of the recording's source folder as `{file:NAME}` (its lines) or `{plan:NAME}` (the plan in a generate script)."""
    said: str
    answer: list
    hold: float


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
    "demo": Recording(
        "demo.svg", ROOT / "demo",
        "ganymede-flow: check a flow, see its worst case, run it until it waits for approval, and resume it",
        "gmd check, estimate, run and resume in a terminal",
        [("gmd check", ["check"], None, 2.6, "."),
         ("gmd estimate src/main.gmd", ["estimate", "src/main.gmd"], 10, 3.6, "."),
         ('gmd run src/main.gmd triage "I was charged twice!" --mock mock.json',
          ["run", "src/main.gmd", "triage", "I was charged twice!", "--mock", "mock.json"], None, 4.0, "."),
         ("gmd resume {run} --approve --mock mock.json",
          ["resume", "{run}", "--approve", "--mock", "mock.json"], None, 5.0, ".")]),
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
        "ganymede-flow in Claude Code: install the plugin, answer a few questions, and get a project that checks, "
        "passes its tests and runs",
        "Claude Code installing the ganymede-flow plugin; the new-project skill asks what to build, shows the spec "
        "and the plan, then gmd generate, check, test and run on the new project",
        [Chat("/plugin install ganymede-flow --marketplace ziv-shapira/ganymede-flow",
              ["ganymede-flow installed, with the skill /ganymede-flow:new-project"], 1.6),
         Chat("/ganymede-flow:new-project", ["What should your project do?"], 1.0),
         Chat("Sort customer emails and draft a reply. Ask me before answering an angry customer.",
              ["Does it reach anything outside: an API, files, a program?"], 1.2),
         Chat("No", ["Here is the spec, support-desk.toml:", "", "{file:support-desk.toml}", "",
                     "It may reach nothing outside, and the model cannot widen that. Write this spec?"], 4.0),
         Chat("Yes", ["The plan:", "", "{plan:script.json}", "", "Write this project?"], 4.0),
         Chat("Yes", ["Writing it. gmd generate checks the draft and runs its tests first:"], 0.8),
         ("gmd generate support-desk.toml --mock script.json --yes --max-attempts 0",
          ["generate", "support-desk.toml", "--mock", "script.json", "--yes", "--max-attempts", "0"], None, 2.6, ".",
          "generated"),
         ("gmd check", ["check"], None, 2.0, "support-desk"),
         ("gmd test", ["test"], None, 2.6, "support-desk"),
         ('gmd run src/main.gmd answer "You charged me twice for March!" --mock mock.json --yes',
          ["run", "src/main.gmd", "answer", "You charged me twice for March!", "--mock", "mock.json", "--yes"],
          None, 4.5, "support-desk")]),
}


def record(rec: Recording) -> list[tuple[str, str, list[str], float]]:
    """Each scene as (prompt, what is typed, the lines shown, how long they stay)."""
    shown = []
    with tempfile.TemporaryDirectory() as tmp:
        project = Path(tmp) / "work"
        shutil.copytree(rec.source, project, ignore=shutil.ignore_patterns(".ganymede", "node_modules"))
        env = {**os.environ, "NO_COLOR": "1", "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"}
        env.pop("ANTHROPIC_API_KEY", None)
        run_id = ""
        for scene in rec.scenes:
            if isinstance(scene, Chat):
                shown.append(("> ", scene.said, chat_lines(scene.answer, rec.source), scene.hold))
                continue
            command, args, keep, hold, where, *start = scene
            args = [a.replace("{run}", run_id) for a in args]
            done = subprocess.run(GMD + args, cwd=project / where, env=env, stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT, text=True, encoding="utf-8", stdin=subprocess.DEVNULL)
            text = done.stdout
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
            shown.append(("$ ", command.replace("{run}", run_id), lines[:keep] if keep else lines, hold))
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
    if line.startswith("── "):                  # a file heading: the same on every platform
        line = line.replace("\\", "/")
    return line if len(line) <= COLS else line[: COLS - 1] + "…"


def colour(line: str) -> str:
    s = line.lstrip()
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
            kind = colour(line) or ("say" if prompt == "> " else "")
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
