"""Check that a release tag matches the code, and write its release notes.

    python .github/scripts/check_release.py v0.8.0                  # in the release workflow
    python .github/scripts/check_release.py v0.8.0 --notes notes.md

Stops with a message unless:
  - the tag is `vX.Y.Z`,
  - every version in the repo (both Python packages, both `__version__`s, the extension, the CLI's pin on the
    engine) is exactly X.Y.Z,
  - CHANGELOG.md has a `## X.Y.Z - YYYY-MM-DD` section (not "unreleased") with something in it.
That section becomes the GitHub release notes. Writes `version` to $GITHUB_OUTPUT when it is set.
"""
from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))

from stamp_build import CHECKED_ONLY, ENGINE_PIN, VERSION_FILES  # noqa: E402


def versions(root: Path) -> dict:
    out = {}
    for rel, pat in {**VERSION_FILES, **CHECKED_ONLY}.items():
        m = re.search(pat, (root / rel).read_text(encoding="utf-8"), re.M)
        out[rel] = m.group(2) if m else None
    rel, pat = ENGINE_PIN
    m = re.search(pat, (root / rel).read_text(encoding="utf-8"))
    out[f"{rel} (pin on ganymede-flow)"] = m.group(2) if m else None
    return out


def changelog_section(root: Path, version: str) -> str:
    text = (root / "CHANGELOG.md").read_text(encoding="utf-8")
    m = re.search(rf"^## {re.escape(version)}(?P<rest>[^\n]*)\n(?P<body>.*?)(?=^## |\Z)", text, re.M | re.S)
    if not m:
        raise SystemExit(f"CHANGELOG.md has no `## {version} - YYYY-MM-DD` section")
    if not re.fullmatch(r" - \d{4}-\d{2}-\d{2}", m.group("rest")):
        raise SystemExit(f"CHANGELOG.md: date the {version} section (`## {version} - YYYY-MM-DD`), "
                         f"found `## {version}{m.group('rest')}`")
    body = m.group("body").strip()
    if not body:
        raise SystemExit(f"CHANGELOG.md: the {version} section is empty")
    return body


def check(tag: str, root: Path = ROOT) -> tuple:
    m = re.fullmatch(r"v(\d+\.\d+\.\d+)", tag)
    if not m:
        raise SystemExit(f"release tags look like v1.2.3, got {tag!r}")
    version = m.group(1)
    wrong = {k: v for k, v in versions(root).items() if v != version}
    if wrong:
        raise SystemExit(f"tag {tag} does not match the code; set these to {version} and tag again: "
                         + ", ".join(f"{k}={v}" for k, v in wrong.items()))
    return version, changelog_section(root, version)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("tag", nargs="?", default=os.environ.get("GITHUB_REF_NAME"))
    ap.add_argument("--notes", type=Path, help="write the release notes here")
    ap.add_argument("--root", type=Path, default=ROOT)
    args = ap.parse_args(argv)
    if not args.tag:
        raise SystemExit("need a tag, e.g. v0.8.0 (or GITHUB_REF_NAME)")
    version, notes = check(args.tag, args.root)
    if args.notes:
        args.notes.write_text(notes + "\n", encoding="utf-8")
    print(f"release {version} ok")
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as f:
            f.write(f"version={version}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
