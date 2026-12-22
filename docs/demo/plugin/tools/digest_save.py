"""Host code for the tool `digest.save`, declared in src/tools.gmd."""
from pathlib import Path


def run(path, text):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(text, encoding="utf-8")
