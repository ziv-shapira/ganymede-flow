"""Build the browser playground into a folder ready to serve: the page, a wheel of the engine in this checkout,
and the example projects it offers.

    python playground/build.py              # writes playground/_site
    python -m http.server -d playground/_site 8000

The playground runs the engine (ganymede-flow, pure Python) in the browser with Pyodide, so `gmd check`, `gmd test`
and mocked runs work with nothing installed. Tools are not run there: tests mock them.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent

# name shown in the picker, project folder (relative to the repository), the .gmd file to open, other files the
# flow reads, and the arguments the Run box starts with
PROJECTS = [
    ("Support triage", "demo", "src/main.gmd", [], "I was charged twice this month!"),
    ("Invoice intake", "examples/invoice-intake", "src/intake.gmd", ["inbox/acme-1042.txt"], "inbox/acme-1042.txt"),
    ("Refund desk", "examples/refund-desk", "src/desk.gmd", [], "Order A-1042 arrived broken"),
    ("Research brief", "examples/research-brief", "src/brief.gmd", [], "the history of the metric system"),
    ("PR review", "examples/pr-review", "src/review.gmd", [], "main"),
]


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
    for title, folder, main, extra, args in PROJECTS:
        project = ROOT / folder
        files = {main: (project / main).read_text(encoding="utf-8")}
        for name in extra:
            files[name] = (project / name).read_text(encoding="utf-8")
        files["ganymede.toml"] = _strip_journal((project / "ganymede.toml").read_text(encoding="utf-8"))
        mock = project / "mock.json"
        examples.append({"title": title, "main": main, "files": files, "args": args,
                         "mock": mock.read_text(encoding="utf-8") if mock.is_file() else "{}"})

    manifest = {"wheel": f"wheels/{wheels[0]}", "examples": examples}
    (out / "manifest.json").write_text(json.dumps(manifest, indent=1), encoding="utf-8")
    shutil.copy(HERE / "index.html", out / "index.html")
    write_llms(out)
    print(f"built {out} ({wheels[0]}, {len(examples)} examples, llms.txt)")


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
