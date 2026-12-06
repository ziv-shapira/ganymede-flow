"""The example projects in examples/*/ (the gallery the README links to) check with no errors or warnings, and
their `test` declarations pass, so they never go stale."""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import ganymede_flow  # noqa: E402

PROJECTS = sorted(p.parent for p in (ROOT / "examples").glob("*/ganymede.toml"))


def test_there_are_example_projects():
    assert len(PROJECTS) >= 4


@pytest.mark.parametrize("project", PROJECTS, ids=lambda p: p.name)
def test_example_checks_clean_and_its_tests_pass(project):
    with ganymede_flow.load(project, journal=":memory:") as app:
        problems = [(f.name, d.code, d.message) for f, ds in app.check().items() for d in ds]
        assert problems == []
        results = app.test()
        assert results, "every example has tests"
        assert [(r.name, r.message) for r in results if not r.passed] == []
    assert (project / "README.md").is_file()
