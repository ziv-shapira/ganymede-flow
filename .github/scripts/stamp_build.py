"""Stamp a CI build number (branch + GitHub Actions run number) into the package versions before building.

    python .github/scripts/stamp_build.py                     # in CI: reads GITHUB_HEAD_REF / GITHUB_REF_NAME, GITHUB_RUN_NUMBER
    python .github/scripts/stamp_build.py --branch feature/x --run 57 --root path/to/copy --dry-run

Builds of the main branch get a standard development version of the release in the files (here 0.8.0), and
builds of any other branch are named by the branch and run alone. With run 57:

                main                                    branch `feature/x`
    build_id    0.8.0.dev57                             feature.x.57            artifact names
    py_version  0.8.0.dev57                             57+feature.x            both Python packages, the CLI's
                -> ganymede_flow-0.8.0.dev57-py3-...    -> ganymede_flow-57+feature.x-py3-...    pin, `gmd --version`
    vsix_name   ganymede-vscode-0.8.0-57.vsix           ganymede-vscode-57-feature.x.vsix

A main build's version is a valid PEP 440 pre-release that sorts below the 0.8.0 release, so it could go to a
test index. A branch build's version only identifies the build: PEP 440 allows a branch name only in the local
label (after `+`), which PyPI refuses, and run numbers sort above release versions (57 > 0.8.0), so never put
branch builds on a package index.

Either way the release version in the files is checked: the Python packages and the VS Code extension must all
agree on it, or the build stops. The extension's own version is not stamped, because VS Code requires X.Y.Z
there; only its file name carries the build number. A release builds from the files as committed, without this
script.
Writes build_id, py_version and vsix_name to $GITHUB_OUTPUT when it is set.
"""
from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path

VERSION_FILES = {                       # path -> pattern whose group 2 is the version; these get stamped
    "pyproject.toml": r'^(version = ")([^"]+)(")',
    "cli/pyproject.toml": r'^(version = ")([^"]+)(")',
    "ganymede_flow/__init__.py": r'^(__version__ = ")([^"]+)(")',
    "cli/ganymede_flow_cli/__init__.py": r'^(__version__ = ")([^"]+)(")',
}
CHECKED_ONLY = {                        # must agree with the others, but keep their X.Y.Z
    "editors/vscode/package.json": r'^(  "version": ")([^"]+)(")',
}
ENGINE_PIN = ("cli/pyproject.toml", r'("ganymede-flow==)([^"]+)(")')


def slug(branch: str) -> str:
    """`feature/Add_X` -> `feature.add.x`: lowercase letters and digits joined by dots, valid in both PEP 440 local
    labels and file names."""
    s = ".".join(p for p in re.split(r"[^a-z0-9]+", branch.lower()) if p)
    return s or "unknown"


MAIN_BRANCH = "main"


def stamp(root: Path, branch: str, run: str, dry_run: bool = False, main_branch: str = MAIN_BRANCH) -> dict:
    if not run.isdigit():
        raise SystemExit(f"run number must be digits, got {run!r}")
    found, texts = {}, {}
    for rel, pat in {**VERSION_FILES, **CHECKED_ONLY}.items():
        text = (root / rel).read_bytes().decode("utf-8")
        m = re.search(pat, text, re.M)
        if not m:
            raise SystemExit(f"no version found in {rel}")
        found[rel], texts[rel] = m.group(2), text
    if len(set(found.values())) != 1:
        raise SystemExit("versions disagree, bump them together first: "
                         + ", ".join(f"{k}={v}" for k, v in found.items()))
    release = next(iter(found.values()))
    if not re.fullmatch(r"\d+\.\d+\.\d+", release):
        raise SystemExit(f"release version {release!r} is not plain X.Y.Z (already stamped?)")

    n = int(run)
    if branch == main_branch:
        py_version = f"{release}.dev{n}"
        out = {"build_id": py_version, "py_version": py_version, "vsix_name": f"ganymede-vscode-{release}-{n}.vsix"}
    else:
        b = slug(branch)
        py_version = f"{n}+{b}"
        out = {"build_id": f"{b}.{n}", "py_version": py_version, "vsix_name": f"ganymede-vscode-{n}-{b}.vsix"}
    for rel, pat in VERSION_FILES.items():
        texts[rel] = re.sub(pat, rf"\g<1>{py_version}\g<3>", texts[rel], count=1, flags=re.M)
    rel, pat = ENGINE_PIN
    texts[rel], n = re.subn(pat, rf"\g<1>{py_version}\g<3>", texts[rel])
    if n != 1:
        raise SystemExit(f"expected exactly one ganymede-flow== pin in {rel}, found {n}")
    if not dry_run:
        for rel in VERSION_FILES:
            (root / rel).write_bytes(texts[rel].encode("utf-8"))
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--branch", default=os.environ.get("GITHUB_HEAD_REF") or os.environ.get("GITHUB_REF_NAME"))
    ap.add_argument("--run", default=os.environ.get("GITHUB_RUN_NUMBER"))
    ap.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[2])
    ap.add_argument("--main-branch", default=MAIN_BRANCH, help="the branch whose builds get X.Y.Z.devN")
    ap.add_argument("--dry-run", action="store_true", help="print the numbers, change no files")
    args = ap.parse_args(argv)
    if not args.branch or not args.run:
        raise SystemExit("need --branch and --run (or GITHUB_REF_NAME and GITHUB_RUN_NUMBER)")
    out = stamp(args.root, args.branch, args.run, args.dry_run, args.main_branch)
    for k, v in out.items():
        print(f"{k}={v}")
    if os.environ.get("GITHUB_OUTPUT") and not args.dry_run:
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as f:
            f.writelines(f"{k}={v}\n" for k, v in out.items())
    return 0


if __name__ == "__main__":
    sys.exit(main())
