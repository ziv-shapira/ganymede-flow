"""The playground's page and its examples stay in step: "Break it" shows a real error, "Estimate it" prints what
`gmd estimate` prints, and a shared link has a description and a picture that exist."""
import importlib.util
import json
import re
import struct
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import ganymede_flow  # noqa: E402

PAGE = (ROOT / "playground" / "index.html").read_text(encoding="utf-8")


def load_build():
    spec = importlib.util.spec_from_file_location("playground_build", ROOT / "playground" / "build.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


BUILD = load_build()
PROJECTS = {slug: (folder, main) for _, slug, _, folder, main, _, _ in BUILD.PROJECTS}


def page_python(tmp_path):
    """The Python the page runs in the browser, with its project folder moved into `tmp_path`."""
    source = re.search(r"const PY = String\.raw`(.*?)`;", PAGE, re.S).group(1)
    scope: dict = {}
    exec(compile(source, "playground/index.html", "exec"), scope)
    scope["ROOT"] = tmp_path / "project"
    return scope


def files_of(slug):
    folder, main = PROJECTS[slug]
    return {name: (ROOT / folder / name).read_text(encoding="utf-8") for name in (main, "ganymede.toml")}


def test_the_first_example_is_the_refund_batch():
    assert BUILD.PROJECTS[0][1] == "refund-batch"


@pytest.mark.parametrize("slug", sorted(BUILD.BREAKS))
def test_break_it_makes_an_error_the_checker_reports(slug, tmp_path):
    before, after, _ = BUILD.BREAKS[slug]
    main = PROJECTS[slug][1]
    files = files_of(slug)
    assert files[main].count(before) == 1
    files[main] = files[main].replace(before, after)
    scope = page_python(tmp_path)
    diags = json.loads(scope["check"](json.dumps(files)))["diagnostics"]
    assert [d["code"] for d in diags if d["level"] == "error"] == ["E033"]
    assert json.loads(scope["estimate"](json.dumps(files), "refund_batch"))["text"] == ""      # fix it first
    scope["_app"].close()


def test_estimate_it_shows_the_worst_case_of_every_example(tmp_path):
    scope = page_python(tmp_path)
    for slug in PROJECTS:
        files = json.dumps(files_of(slug))
        flows = json.loads(scope["check"](files))["flows"]
        flow = BUILD.RUN_FLOW.get(slug, flows[0])
        answer = json.loads(scope["estimate"](files, flow))
        text = answer["text"]
        assert answer["worst"]["calls"] > 0 and answer["worst"]["cost_usd"] is not None, slug      # the headline
        assert text.startswith(f"flow {flow}: worst case"), slug
    scope["_app"].close()


def test_a_shared_link_has_a_description_and_a_picture():
    assert '<meta name="description" content="' in PAGE and '<meta property="og:title" content="' in PAGE
    image = re.search(r'<meta property="og:image" content="https://ziv-shapira\.github\.io/ganymede-flow/([^"]+)">', PAGE)
    data = (ROOT / "playground" / image.group(1)).read_bytes()
    assert data.startswith(b"\x89PNG") and struct.unpack(">II", data[16:24]) == (1200, 630)
