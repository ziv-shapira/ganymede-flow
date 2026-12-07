"""The release scripts in .github/scripts: CI build numbering, and the tag check that gates a PyPI release."""
import re
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / ".github" / "scripts"))

import check_release  # noqa: E402
import stamp_build  # noqa: E402

FILES = [*stamp_build.VERSION_FILES, *stamp_build.CHECKED_ONLY, "CHANGELOG.md"]


@pytest.fixture
def repo():
    """A copy of just the files the scripts read."""
    with tempfile.TemporaryDirectory() as d:
        for rel in FILES:
            (Path(d) / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / rel, Path(d) / rel)
        yield Path(d)


def current_version() -> str:
    return check_release.versions(ROOT)["pyproject.toml"]


def date_changelog(root: Path, version: str) -> None:
    """Date the coming release's section, with a line in it: right after a release that section is still empty."""
    p = root / "CHANGELOG.md"
    p.write_text(p.read_text(encoding="utf-8").replace(f"## {version} - unreleased",
                                                       f"## {version} - 2026-12-01\n\n- A change."),
                 encoding="utf-8")


def refused(tag, root) -> str:
    with pytest.raises(SystemExit) as e:
        check_release.check(tag, root)
    return str(e.value)


def test_all_versions_in_the_repo_agree():
    assert len(set(check_release.versions(ROOT).values())) == 1


def test_the_changelog_has_a_section_for_the_current_version():
    """Between releases the section says `unreleased`; check_release.py insists on a date only when tagging."""
    assert f"## {current_version()} - " in (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")


def test_a_matching_tag_with_a_dated_changelog_passes(repo):
    v = current_version()
    date_changelog(repo, v)
    version, notes = check_release.check(f"v{v}", repo)
    assert version == v and notes and not re.search(r"^## ", notes, re.M)     # just this version's section
    assert "](docs/" not in notes                                              # links work on the release page


def test_release_notes_link_to_the_files_at_the_tag():
    base = "https://github.com/o/r/blob/v1.2.3"
    notes = check_release.absolute_links(
        "See [the journal](docs/journal.md#where-the-journal-is-kept), [site](https://x.example/a) and [below](#fixed).",
        base)
    assert notes == (f"See [the journal]({base}/docs/journal.md#where-the-journal-is-kept), "
                     "[site](https://x.example/a) and [below](#fixed).")


def test_an_undated_changelog_section_is_refused(repo):
    v = current_version()
    p = repo / "CHANGELOG.md"
    p.write_text(re.sub(rf"^## {re.escape(v)} - .*$", f"## {v} - unreleased", p.read_text(encoding="utf-8"),
                        flags=re.M), encoding="utf-8")
    msg = refused(f"v{v}", repo)
    assert "date the" in msg or "no `##" in msg


def test_a_tag_that_does_not_match_the_code_is_refused(repo):
    date_changelog(repo, current_version())
    msg = refused("v99.0.0", repo)
    assert "does not match the code" in msg and "pyproject.toml" in msg


def test_a_malformed_tag_is_refused(repo):
    for tag in ("0.8.0", "v0.8", "v0.8.0rc1", "release"):
        assert "look like v1.2.3" in refused(tag, repo), tag


def test_main_builds_get_a_standard_dev_version(repo):
    v = current_version()
    out = stamp_build.stamp(repo, "main", "18")
    assert out == {"build_id": f"{v}.dev18", "py_version": f"{v}.dev18", "vsix_name": f"ganymede-vscode-{v}-18.vsix"}
    versions = check_release.versions(repo)
    assert versions["pyproject.toml"] == versions["cli/pyproject.toml (pin on ganymede-flow)"] == f"{v}.dev18"
    assert versions["editors/vscode/package.json"] == v                     # VS Code needs plain X.Y.Z


def test_branch_builds_are_named_by_run_and_branch_only(repo):
    out = stamp_build.stamp(repo, "feature/Add_X", "57")
    assert out == {"build_id": "feature.add.x.57", "py_version": "57+feature.add.x",
                   "vsix_name": "ganymede-vscode-57-feature.add.x.vsix"}
    assert check_release.versions(repo)["ganymede_flow/__init__.py"] == "57+feature.add.x"


def test_a_ci_build_number_never_passes_the_release_check(repo):
    v = current_version()
    date_changelog(repo, v)
    stamp_build.stamp(repo, "main", "18")
    assert "does not match the code" in refused(f"v{v}", repo)
