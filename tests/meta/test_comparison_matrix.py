"""The comparison matrix image (docs/comparison/matrix.svg) is drawn from docs/comparison/matrix.py, and stays in
step with docs/comparison.md, which holds the sources for every cell."""
import importlib.util
import xml.dom.minidom
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "docs" / "comparison" / "matrix.py"


def matrix():
    spec = importlib.util.spec_from_file_location("comparison_matrix", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_image_is_up_to_date_with_its_table():
    m = matrix()
    assert (ROOT / "docs" / "comparison" / "matrix.svg").read_text(encoding="utf-8") == m.render(), \
        "run: python docs/comparison/matrix.py"


def test_the_image_is_well_formed_and_describes_every_cell():
    m = matrix()
    doc = xml.dom.minidom.parseString(m.render())
    desc = doc.getElementsByTagName("desc")[0].firstChild.data
    for label, cells in m.ROWS:
        assert label in desc
        assert len(cells) == len(m.COLUMNS)
        assert all(level in m.LEVELS for level, _ in cells)


def test_the_check_date_matches_the_comparison_page():
    m = matrix()
    page = (ROOT / "docs" / "comparison.md").read_text(encoding="utf-8")
    assert f"on {m.CHECKED}" in page, "update CHECKED and docs/comparison.md together"


def test_every_column_is_a_tool_the_comparison_page_covers():
    m = matrix()
    page = (ROOT / "docs" / "comparison.md").read_text(encoding="utf-8")
    for column in m.COLUMNS:
        for name in column.split(" · "):
            assert name in page, name
