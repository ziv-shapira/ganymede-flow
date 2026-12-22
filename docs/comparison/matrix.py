"""Draw the comparison matrix at the top of the README from the table below.

    python docs/comparison/matrix.py         # writes docs/comparison/matrix.svg

Every cell says what docs/comparison.md says, as of the date in CHECKED, and the README links there for the
sources. Change a cell here only together with that page: tests/meta/test_comparison_matrix.py fails if the
image is out of date or the dates differ.
"""
from __future__ import annotations

from html import escape
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT = HERE / "matrix.svg"

CHECKED = "2026-12-22"         # when the other projects' cells were last checked against their own documentation

# Levels, from most to least done for you. The three fills are one blue ramp, darker for more (validated as an
# ordinal ramp on white); "not built in" is an outline, so no level is told apart by colour alone: each cell
# also says its level in words.
LEVELS = {
    "checked": ("Checked up front", "#0e3d7e", "#ffffff"),
    "built":   ("Built in",               "#2370cd", "#ffffff"),
    "partly":  ("Partly",                 "#84b9f3", "#0b0b0b"),
    "none":    ("Not built in",           None,      "#666666"),
}

COLUMNS = ["ganymede-flow", "Pydantic AI", "LangGraph", "Temporal", "DBOS · Restate · Inngest", "Plain Python"]

# (row, [(level, note) per column]). A note is a few words; "" for none.
ROWS = [
    ("Typed answers from the model", [
        ("checked", "checked in the flow"), ("built", "output_type, retried"), ("built", "LangChain: retried"),
        ("none", "your SDK's types"), ("partly", "Restate: final answer"), ("built", "Pydantic, Instructor")]),
    ("Every outcome handled", [
        ("checked", "a missed case is E013"), ("none", "your type checker"), ("none", ""), ("none", ""),
        ("none", ""), ("none", "your type checker")]),
    ("Limits on what tools touch", [
        ("checked", "proved, then enforced"), ("partly", "file and shell rules"), ("partly", "Deep Agents: files"),
        ("none", ""), ("none", "guardrails you write"), ("none", "")]),
    ("A hard cap on spend", [
        ("built", "no call starts past it"), ("built", "per run, day, month"), ("partly", "LangChain: call count"),
        ("none", "not for models"), ("partly", "Restate: step count"), ("none", "")]),
    ("Worst case before a run", [
        ("checked", "gmd estimate, formula"), ("none", "none in its docs"), ("none", "none in its docs"),
        ("none", "not for models"), ("none", "none in their docs"), ("none", "")]),
    ("Wait days for a person", [
        ("built", "holds no process"), ("partly", "new run, or an engine"), ("built", "interrupt()"),
        ("built", "signals"), ("built", "waits for events"), ("none", "")]),
    ("Survive a crash", [
        ("built", "journal replay"), ("partly", "with a durable engine"), ("built", "checkpoints"),
        ("built", "its core feature"), ("built", "their core feature"), ("none", "")]),
    ("Free code, big ecosystem", [
        ("none", "by design: use tools"), ("built", ""), ("built", ""), ("built", ""), ("built", ""),
        ("built", "whatever you import")]),
]

INK, INK_2, HAIRLINE, BASELINE, SURFACE = "#191919", "#666666", "#e7e7e7", "#c2c2c2", "#ffffff"
FONT = "-apple-system, BlinkMacSystemFont, 'Segoe UI', Helvetica, Arial, sans-serif"

LABEL_W, COL_W, ROW_H, HEAD_H, TOP, PAD = 206, 140, 56, 46, 78, 24
PILL_W, PILL_H = 124, 22


def _text(x, y, s, size, fill, weight="normal", anchor="start") -> str:
    return (f'<text x="{x}" y="{y}" font-size="{size}" font-weight="{weight}" fill="{fill}" '
            f'text-anchor="{anchor}">{escape(s)}</text>')


def _pill(cx, y, level) -> list[str]:
    word, fill, ink = LEVELS[level]
    x = cx - PILL_W / 2
    if fill:
        box = f'<rect x="{x}" y="{y}" width="{PILL_W}" height="{PILL_H}" rx="4" fill="{fill}"/>'
    else:
        box = (f'<rect x="{x + 0.5}" y="{y + 0.5}" width="{PILL_W - 1}" height="{PILL_H - 1}" rx="4" '
               f'fill="{SURFACE}" stroke="{BASELINE}"/>')
    return [box, _text(cx, y + 15, word, 12.5, ink, "600", "middle")]


def render() -> str:
    width = PAD * 2 + LABEL_W + COL_W * len(COLUMNS)
    grid_top = TOP + HEAD_H
    legend_y = grid_top + ROW_H * len(ROWS) + 26
    height = legend_y + 60
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
           f'viewBox="0 0 {width} {height}" font-family="{FONT}" role="img" '
           f'aria-labelledby="title desc">',
           '<title id="title">How ganymede-flow compares</title>',
           '<desc id="desc">' + escape(_description()) + '</desc>',
           f'<rect width="{width}" height="{height}" rx="12" fill="{SURFACE}" stroke="{HAIRLINE}"/>',
           _text(PAD, 36, "How ganymede-flow compares", 20, INK, "700"),
           _text(PAD, 58, f"What each tool does for you. From docs/comparison.md, which has the sources: drawn from "
                          f"each project's own docs, last checked {CHECKED} by ganymede-flow's author.", 12.5, INK_2)]
    for i, name in enumerate(COLUMNS):
        cx = PAD + LABEL_W + COL_W * i + COL_W / 2
        out.append(_text(cx, TOP + 28, name, 14 if len(name) < 20 else 12, INK, "700" if i == 0 else "600",
                         "middle"))
    # ganymede-flow's column, picked out by a faint band behind it
    out.insert(4, f'<rect x="{PAD + LABEL_W + 4}" y="{TOP + 6}" width="{COL_W - 8}" '
                  f'height="{HEAD_H + ROW_H * len(ROWS) - 4}" rx="8" fill="#f2f7fe"/>')
    for r, (label, cells) in enumerate(ROWS):
        y = grid_top + ROW_H * r
        out.append(f'<line x1="{PAD}" y1="{y}" x2="{width - PAD}" y2="{y}" stroke="{HAIRLINE}"/>')
        out.append(_text(PAD, y + 32, label, 14, INK, "600"))
        for i, (level, note) in enumerate(cells):
            cx = PAD + LABEL_W + COL_W * i + COL_W / 2
            out += _pill(cx, y + 8, level)
            if note:
                out.append(_text(cx, y + 47, note, 12, INK_2, anchor="middle"))
    out.append(f'<line x1="{PAD}" y1="{grid_top + ROW_H * len(ROWS)}" x2="{width - PAD}" '
               f'y2="{grid_top + ROW_H * len(ROWS)}" stroke="{BASELINE}"/>')
    x = PAD
    out.append(_text(x, legend_y + 15, "Levels:", 12, INK_2, "600"))
    x += 56
    for level in LEVELS:
        out += _pill(x + PILL_W / 2, legend_y, level)
        x += PILL_W + 12
    out.append(_text(PAD, legend_y + 44, "“Checked up front”: gmd check or gmd estimate proves it before anything "
                                         "runs. “Not built in”: you write it, or it is out of scope; the notes say "
                                         "which.", 12, INK_2))
    out.append("</svg>")
    return "\n".join(out) + "\n"


def _description() -> str:
    """The whole matrix in words, for screen readers."""
    parts = []
    for label, cells in ROWS:
        said = "; ".join(f"{col}: {LEVELS[lv][0].lower()}" + (f" ({note})" if note else "")
                         for col, (lv, note) in zip(COLUMNS, cells))
        parts.append(f"{label}. {said}.")
    return " ".join(parts)


if __name__ == "__main__":
    OUT.write_text(render(), encoding="utf-8", newline="\n")
    print(f"wrote {OUT.relative_to(HERE.parent.parent)}")
