"""Record the terminal animation at the top of the README (docs/demo/demo.svg) from real `gmd` output.

    python docs/demo/record.py

It copies the demo project to a temporary folder, runs each command there with the scripted answers in
demo/mock.json (no API key needed), and writes an SVG that types each command and shows what it printed. The
animation uses SMIL, which GitHub and browsers play in an <img>. Run it again when the output changes.
"""
from __future__ import annotations

import html
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
GMD = [sys.executable, "-m", "ganymede_flow_cli"]

COLS = 98                  # characters per line before a line is cut with …
CHAR_W, LINE_H, FONT = 7.8, 18, 13
PAD_X, PAD_TOP, PAD_BOTTOM = 18, 44, 18
TYPE_S, AFTER_TYPE_S, LINE_S = 0.035, 0.45, 0.05

# each scene: the command shown, the arguments it runs with, lines to keep, and how long to show the result
SCENES = [
    ("gmd check", ["check"], None, 2.6),
    ("gmd estimate src/main.gmd", ["estimate", "src/main.gmd"], 10, 3.6),
    ('gmd run src/main.gmd triage "I was charged twice!" --mock mock.json',
     ["run", "src/main.gmd", "triage", "I was charged twice!", "--mock", "mock.json"], None, 4.0),
    ("gmd resume {run} --approve --mock mock.json", ["resume", "{run}", "--approve", "--mock", "mock.json"], None, 5.0),
]


def record() -> list[tuple[str, list[str], float]]:
    shown = []
    with tempfile.TemporaryDirectory() as tmp:
        project = Path(tmp) / "demo"
        shutil.copytree(ROOT / "demo", project, ignore=shutil.ignore_patterns(".ganymede", "node_modules"))
        env = {**os.environ, "NO_COLOR": "1", "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"}
        env.pop("ANTHROPIC_API_KEY", None)
        run_id = ""
        for command, args, keep, hold in SCENES:
            args = [a.replace("{run}", run_id) for a in args]
            done = subprocess.run(GMD + args, cwd=project, env=env, stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT, text=True, encoding="utf-8", stdin=subprocess.DEVNULL)
            text = done.stdout
            found = re.search(r"\brun_[0-9a-f]+\b", text)
            run_id = run_id or (found.group(0) if found else "")
            lines = [tidy(line) for line in text.replace(" ".join(GMD[1:]), "gmd").splitlines()]
            lines = drop_prompt([line for line in lines if not line.startswith("  resume with:")])
            while lines and not lines[-1].strip():
                lines.pop()
            shown.append((command.replace("{run}", run_id), lines[:keep] if keep else lines, hold))
    return shown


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


def svg(scenes: list[tuple[str, list[str], float]]) -> str:
    rows = max(len(lines) for _, lines, _ in scenes) + 2
    width = round(PAD_X * 2 + COLS * CHAR_W)
    height = PAD_TOP + rows * LINE_H + PAD_BOTTOM
    parts, t = [], 0.0
    for i, (command, lines, hold) in enumerate(scenes):
        start = t
        typed = start + len(command) * TYPE_S
        shown_at = typed + AFTER_TYPE_S
        end = shown_at + len(lines) * LINE_S + hold
        y0 = PAD_TOP + LINE_H
        steps = ";".join(f"{min(k, len(command) + 2) * CHAR_W:.1f}" for k in range(len(command) + 3))
        g = [f'<g opacity="0">{show(start, end)}',
             f'<clipPath id="c{i}"><rect x="{PAD_X}" y="{y0 - LINE_H + 4}" width="0" height="{LINE_H}">'
             f'<animate attributeName="width" values="{steps}" calcMode="discrete" fill="freeze" '
             f'begin="loop.begin+{start:.2f}s" dur="{typed - start + 0.001:.2f}s"/>'
             f'<set attributeName="width" to="0" begin="loop.begin+{end:.2f}s"/></rect></clipPath>',
             f'<text x="{PAD_X}" y="{y0}" clip-path="url(#c{i})"><tspan class="prompt">$ </tspan>'
             f'<tspan class="cmd">{html.escape(command)}</tspan></text>']
        for n, line in enumerate(lines):
            if not line.strip():
                continue
            at = shown_at + n * LINE_S
            cls = f' class="{colour(line)}"' if colour(line) else ""
            g.append(f'<text x="{PAD_X}" y="{y0 + (n + 1) * LINE_H}" opacity="0"{cls} xml:space="preserve">'
                     f'{show(at, end)}{html.escape(line)}</text>')
        g.append("</g>")
        parts.append("".join(g))
        t = end + 0.3
    total = t + 1.0
    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" role="img" aria-label="gmd check, estimate, run and resume in a terminal">
<title>ganymede-flow: check a flow, see its worst case, run it until it waits for approval, and resume it</title>
<style>
  text {{ font: {FONT}px ui-monospace, "Cascadia Code", "SF Mono", Menlo, Consolas, "DejaVu Sans Mono", monospace; fill: #d8d8d2; white-space: pre; }}
  .prompt {{ fill: #69db7c; }} .cmd {{ fill: #ffffff; font-weight: 600; }}
  .ok {{ fill: #69db7c; }} .wait {{ fill: #ffd43b; }} .err {{ fill: #ff8787; }} .dim {{ fill: #8f8f88; }}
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
    out = HERE / "demo.svg"
    out.write_text(svg(record()), encoding="utf-8")
    print(f"wrote {out}")
