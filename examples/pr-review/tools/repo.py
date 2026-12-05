"""Tools for the pr-review example. ganymede-flow runs each in a worker process limited to the authority its caller
holds: here, starting `git` and reading files."""
import subprocess
from pathlib import Path


def changed_files(base: str) -> list[str]:
    out = _git("diff", "--name-only", "--diff-filter=AM", f"{base}...HEAD")
    return [line for line in out.splitlines() if line.strip()]


def diff(base: str, file: str) -> str:
    return _git("diff", f"{base}...HEAD", "--", file)


def read(path: str) -> str:
    return Path(path).read_text(encoding="utf-8")


def _git(*args: str) -> str:
    done = subprocess.run(["git", *args], capture_output=True, text=True, encoding="utf-8", check=True)
    return done.stdout
