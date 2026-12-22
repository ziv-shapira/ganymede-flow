"""Build the browser playground into a folder ready to serve: the page, a wheel of the engine in this checkout,
and the example projects it offers.

    python playground/build.py              # writes playground/_site
    python -m http.server -d playground/_site 8000

The playground runs the engine (ganymede-flow, pure Python) in the browser with Pyodide, so `gmd check`, `gmd test`
and mocked runs work with nothing installed. Tools are not run there: tests mock them.
"""
from __future__ import annotations

import html
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent

# name shown in the picker, its link name (`#slug` opens it), one line on what it does, project folder (relative
# to the repository), the .gmd file to open, other files the flow reads, and the arguments the Run box starts with.
# The first one is what a visitor without a `#slug` sees.
PROJECTS = [
    ("Refund batch", "refund-batch", "Settles a night's refund tickets in parallel; refunds over $100 wait for a person.",
     "examples/refund-batch", "src/batch.gmd", [], '[{"id": "T-101", "order": "A-2001", "message": "The teapot arrived in pieces."}]'),
    ("Support triage", "support-triage", "Sorts a customer message into a typed ticket; urgent ones wait for a person.",
     "demo", "src/main.gmd", [], "I was charged twice this month!"),
    ("Refund desk", "refund-desk", "A support assistant that may refund orders, with a person approving each refund.",
     "examples/refund-desk", "src/desk.gmd", [], "Order A-1042 arrived broken"),
    ("Invoice intake", "invoice-intake", "Reads an invoice, checks its sums, then waits up to a week for the payment.",
     "examples/invoice-intake", "src/intake.gmd", ["inbox/acme-1042.txt"], "inbox/acme-1042.txt"),
    ("Research brief", "research-brief", "Plans the questions, researches each in parallel, and writes a one-page brief.",
     "examples/research-brief", "src/brief.gmd", [], "the history of the metric system"),
    ("PR review", "pr-review", "Reviews a branch file by file and drafts one review comment for a person to edit.",
     "examples/pr-review", "src/review.gmd", [], "main"),
]

# Why an example cannot be run in the browser, where it cannot: the page says so instead of failing.
NO_RUN = {
    "refund-batch": "It looks orders up and pays refunds through tools, and tools don't run in the browser. "
                    "Estimate, break and test it here, then run it on your machine with gmd run.",
    "pr-review": "Its flow calls git itself, and tools don't run in the browser, so check and test it here, then run "
                 "it on your machine with gmd run.",
}

# What "Break it" changes, where there is a better mistake to show than a misspelled agent: the text to replace (it
# must be in the file exactly once), what replaces it, and the line that invites a visitor to try.
BREAKS = {
    "refund-batch": ("flow refund_batch(tickets: [Ticket] max 50) -> Report\n  grants [orders.read, payments.write]",
                     "flow refund_batch(tickets: [Ticket] max 50) -> Report\n  grants [orders.read]",
                     "Take away the batch's permission to pay. The checker finds the step inside it that still could."),
}

# The flow the Run box picks, where it is not the file's first one.
RUN_FLOW = {"research-brief": "brief", "refund-batch": "refund_batch"}


def build(out: Path) -> None:
    if out.exists():
        shutil.rmtree(out)
    (out / "wheels").mkdir(parents=True)
    leftovers = ROOT / "build"                  # setuptools' work folder: removed again if this made it
    had_leftovers = leftovers.exists()
    subprocess.run([sys.executable, "-m", "pip", "wheel", str(ROOT), "--no-deps",
                    "-w", str(out / "wheels"), "-q"], check=True)
    if not had_leftovers and leftovers.exists():
        shutil.rmtree(leftovers)
    wheels = sorted(p.name for p in (out / "wheels").glob("ganymede_flow-*.whl"))
    if len(wheels) != 1:
        raise SystemExit(f"expected one ganymede_flow wheel, got {wheels}")

    examples = []
    for title, slug, blurb, folder, main, extra, args in PROJECTS:
        project = ROOT / folder
        files = {main: (project / main).read_text(encoding="utf-8")}
        for name in extra:
            files[name] = (project / name).read_text(encoding="utf-8")
        files["ganymede.toml"] = _strip_journal((project / "ganymede.toml").read_text(encoding="utf-8"))
        mistake = None
        if slug in BREAKS:
            before, after, say = BREAKS[slug]
            if files[main].count(before) != 1:
                raise SystemExit(f"{folder}/{main}: the text that `Break it` changes is not there exactly once")
            mistake = {"before": before, "after": after, "say": say}
        mock = project / "mock.json"
        examples.append({"title": title, "slug": slug, "blurb": blurb, "no_run": NO_RUN.get(slug, ""),
                         "flow": RUN_FLOW.get(slug, ""), "break": mistake, "main": main,
                         "files": files, "args": args,
                         "mock": mock.read_text(encoding="utf-8") if mock.is_file() else "{}"})

    manifest = {"wheel": f"wheels/{wheels[0]}", "examples": examples}
    (out / "manifest.json").write_text(json.dumps(manifest, indent=1), encoding="utf-8")
    shutil.copy(HERE / "index.html", out / "index.html")
    shutil.copy(HERE / "social.png", out / "social.png")              # the picture a shared link shows
    shutil.copy(ROOT / "docs" / "logo" / "logo-mark.svg", out / "logo-mark.svg")
    write_llms(out)
    pages = write_use_case_pages(out)
    print(f"built {out} ({wheels[0]}, {len(examples)} examples, llms.txt{''.join(', ' + p for p in pages)})")


# Use-case pages and their "Book a build" link. The link comes from the environment (in CI, the repository variable
# CONTACT_URL), so no address is kept in the repository; without it the pages are left out rather than published
# with a dead button.
USE_CASE_PAGES = ["invoices.html", "chat-satisfaction.html"]
CONTACT_PLACEHOLDER = "{{CONTACT_URL}}"


def write_use_case_pages(out: Path) -> list:
    contact = os.environ.get("GANYMEDE_CONTACT_URL", "").strip()
    if not contact:
        print("note: GANYMEDE_CONTACT_URL is not set, so the use-case pages are left out", file=sys.stderr)
        return []
    if not contact.startswith(("https://", "mailto:")):
        raise SystemExit("GANYMEDE_CONTACT_URL must start with https:// or mailto:")
    for name in USE_CASE_PAGES:
        page = (HERE / name).read_text(encoding="utf-8")
        (out / name).write_text(page.replace(CONTACT_PLACEHOLDER, html.escape(contact, quote=True)), encoding="utf-8")
    return USE_CASE_PAGES


def write_llms(out: Path) -> None:
    """`llms.txt`, the index for language models, and `llms-full.txt`: the agent guide and the language reference
    in one file, so a coding agent can read all of what it needs from one URL."""
    docs = ROOT / "docs"
    shutil.copy(docs / "llms.txt", out / "llms.txt")
    parts = [(docs / name).read_text(encoding="utf-8").strip() for name in ("writing-gmd.md", "language.md")]
    (out / "llms-full.txt").write_text("\n\n---\n\n".join(parts) + "\n", encoding="utf-8")


def _strip_journal(toml: str) -> str:
    """The playground keeps its journal in memory, so a project's journal path is left out."""
    return "\n".join(line for line in toml.splitlines() if not line.strip().startswith("journal ")) + "\n"


if __name__ == "__main__":
    build(Path(sys.argv[1]) if len(sys.argv) > 1 else HERE / "_site")
