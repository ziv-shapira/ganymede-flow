"""docs/python-api.md and docs/http-api.md are contracts: these tests fail when the code and the docs drift."""
import dataclasses
import inspect
import os
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "cli"))

import ganymede_flow  # noqa: E402
from ganymede_flow.journal import JournalFormatError  # noqa: E402
from ganymede_flow.project import ManifestError  # noqa: E402
from ganymede_flow_cli import httpapi  # noqa: E402

PY_DOC = (ROOT / "docs" / "python-api.md").read_text(encoding="utf-8")
HTTP_DOC = (ROOT / "docs" / "http-api.md").read_text(encoding="utf-8")


def section(doc: str, heading: str) -> str:
    return doc.split(heading, 1)[1].split("\n## ", 1)[0]


def first_cells(table_text: str) -> list:
    """The first column of every body row of the markdown tables in `table_text`, backticks kept."""
    rows = [ln for ln in table_text.splitlines() if ln.startswith("| ") and not ln.startswith("|---")]
    return [r.split("|")[1].strip() for r in rows if r.split("|")[1].strip() not in ("Member", "Field", "Option",
                                                                                     "Error", "Method and path")]


# ---------------------------------------------------------------- Python
def test_all_is_exactly_the_documented_public_names():
    listed = section(PY_DOC, "**The public API is exactly").split("\n\n", 2)[1]
    documented = set(re.findall(r"`(\w+)`", listed))
    assert documented == set(ganymede_flow.__all__)
    for name in ganymede_flow.__all__:
        assert getattr(ganymede_flow, name) is not None, name


def test_project_members_and_options_match_the_docs():
    body = section(PY_DOC, "## `Project(")
    members = {re.match(r"`(\w+)", c).group(1) for c in first_cells(body.split("| Member |", 1)[1])}
    for m in members:
        assert hasattr(ganymede_flow.Project, m) or m == "root", f"Project.{m} is documented but missing"
    options = {re.match(r"`(\w+)`", c).group(1) for c in first_cells(body.split("| Member |", 1)[0])}
    params = set(inspect.signature(ganymede_flow.Project.__init__).parameters) - {"self"}
    assert options == params, f"Project options: documented {sorted(options)}, actual {sorted(params)}"
    heading = PY_DOC.split("## `Project(", 1)[1].split("\n", 1)[0]
    assert set(re.findall(r"(\w+)=", heading)) | {"path"} == params


def test_run_result_fields_match_the_docs():
    documented = {n for c in first_cells(section(PY_DOC, "## `RunResult`")) for n in re.findall(r"`(\w+)", c)}
    actual = {f.name for f in dataclasses.fields(ganymede_flow.RunResult)} | {"done", "suspended", "value"}
    assert documented == actual


def test_every_error_the_library_raises_on_purpose_is_a_ganymede_error():
    for cls in (ganymede_flow.GanymedeCheckError, ganymede_flow.GanymedeUsageError, ganymede_flow.RunFailed,
                ManifestError, JournalFormatError):
        assert issubclass(cls, ganymede_flow.GanymedeError), cls
    with tempfile.TemporaryDirectory() as d:
        (Path(d) / "ganymede.toml").write_text('[project]\nlanguage = "9"\n', encoding="utf-8")
        try:
            ganymede_flow.load(d, journal=":memory:")
        except ganymede_flow.GanymedeError as e:
            assert "version 9" in str(e)
        else:
            raise AssertionError("expected a GanymedeError for an unsupported language version")


# ---------------------------------------------------------------- HTTP
def _sample(path: str) -> str:
    return path.replace("{run_id}", "run_0123abcd").replace("{name}", "ticket")


def test_every_route_is_documented_and_every_documented_endpoint_exists():
    rows = first_cells(section(HTTP_DOC, "## Endpoints").split("\n### ", 1)[0])
    documented = [tuple(c.strip("`").split(" ", 1)) for c in rows]
    for method, path in documented:
        assert any(m == method and p.match(_sample(path)) for m, p, _ in httpapi.ROUTES), (method, path)
    for m, p, _ in httpapi.ROUTES:
        assert any(method == m and p.match(_sample(path)) for method, path in documented), (m, p.pattern)
    assert len(documented) == len(httpapi.ROUTES)


def test_every_error_code_is_documented_with_its_status():
    sources = "".join((ROOT / "cli" / "ganymede_flow_cli" / n).read_text(encoding="utf-8")
                      for n in ("httpapi.py", "serve.py"))
    emitted = set(re.findall(r'(?:ServiceError|_error)\(\s*(\d{3}),\s*"(\w+)"', sources))
    emitted = {(int(s), c) for s, c in emitted}
    table = section(HTTP_DOC, "## Errors")
    documented = {(int(s), c) for s, c in re.findall(r"^\| (\d{3}) \| `(\w+)` \|", table, re.M)}
    assert emitted, "found no error codes: the pattern is out of date"
    assert emitted - documented == set(), f"undocumented: {sorted(emitted - documented)}"
    assert documented - emitted == set(), f"documented but never sent: {sorted(documented - emitted)}"


def test_the_documented_api_version_is_the_one_served():
    assert HTTP_DOC.startswith(f"# HTTP API, version {httpapi.API_VERSION}\n")
    assert f'"api": "{httpapi.API_VERSION}"' in HTTP_DOC
