"""The guide for coding agents (docs/writing-gmd.md) and llms.txt stay true: the guide's example program checks
clean and its test passes, every diagnostic code the guide names exists in the language reference, and llms.txt
points only at files that exist."""
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import ganymede_flow  # noqa: E402

GUIDE = (ROOT / "docs" / "writing-gmd.md").read_text(encoding="utf-8")
LANGUAGE = (ROOT / "docs" / "language.md").read_text(encoding="utf-8")
LLMS = (ROOT / "docs" / "llms.txt").read_text(encoding="utf-8")


def test_the_guides_example_program_checks_clean_and_its_test_passes(tmp_path):
    section = GUIDE.split("## The shape of a program", 1)[1]
    program = re.search(r"```\n(.*?)```", section, re.S).group(1)
    (tmp_path / "ganymede.toml").write_text('[project]\nname = "guide"\nlanguage = "1"\n', encoding="utf-8")
    (tmp_path / "main.gmd").write_text(program, encoding="utf-8")
    with ganymede_flow.load(tmp_path, journal=":memory:") as app:
        assert [(d.code, d.message) for ds in app.check().values() for d in ds] == []
        results = app.test()
        assert results and all(r.passed for r in results)


def test_every_code_the_guide_names_is_in_the_language_reference():
    codes = set(re.findall(r"\b[EWB]\d{3}\b", GUIDE))
    assert codes
    assert [c for c in sorted(codes) if f"| {c} |" not in LANGUAGE] == []


@pytest.mark.parametrize("path", re.findall(r"\(https://raw\.githubusercontent\.com/ziv-shapira/ganymede-flow/main/([^)]+)\)", LLMS))
def test_llms_txt_links_to_files_that_exist(path):
    assert (ROOT / path).is_file()
