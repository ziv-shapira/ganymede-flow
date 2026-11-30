"""docs/language.md must match the code: every diagnostic code and keyword, and the `language` version rules."""
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from ganymede_flow import project, scaffold  # noqa: E402
from ganymede_flow.project import ManifestError, load_manifest  # noqa: E402

SPEC = (ROOT / "docs" / "language.md").read_text(encoding="utf-8")
CODE = re.compile(r'"([EWB]\d{3})"')


def emitted_codes() -> set:
    return {c for p in (ROOT / "ganymede_flow").rglob("*.py") for c in CODE.findall(p.read_text(encoding="utf-8"))}


def documented_codes() -> set:
    section = SPEC.split("## Diagnostic codes", 1)[1].split("\n## ", 1)[0]
    return set(re.findall(r"^\| ([EWB]\d{3}) \|", section, re.M))


def test_every_diagnostic_code_is_documented_and_nothing_else():
    emitted, documented = emitted_codes(), documented_codes()
    assert emitted, "found no diagnostic codes in the engine: the pattern is out of date"
    assert emitted - documented == set(), f"add these to docs/language.md: {sorted(emitted - documented)}"
    assert documented - emitted == set(), f"documented but never emitted: {sorted(documented - emitted)}"


def test_every_keyword_in_the_grammar_is_listed():
    grammar = re.sub(r"//[^\n]*", "", (ROOT / "ganymede_flow" / "ganymede.lark").read_text(encoding="utf-8"))
    keywords = set(re.findall(r'"([a-z_]+)"', grammar))
    listed = SPEC.split("- **Keywords**:", 1)[1].split("\n- ", 1)[0].split("\n\n", 1)[0]
    missing = sorted(k for k in keywords if f" {k} " not in f" {' '.join(listed.replace('`', ' ').split())} ")
    assert missing == [], f"keywords missing from docs/language.md: {missing}"


def manifest(text: str):
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "ganymede.toml"
        p.write_text(text, encoding="utf-8")
        return load_manifest(p)


def refused(text: str) -> str:
    try:
        manifest(text)
    except ManifestError as e:
        return str(e)
    raise AssertionError("expected ManifestError")


def test_language_version_defaults_to_1_and_is_known():
    assert manifest('[project]\nname = "x"\n').language == "1"
    m = manifest('[project]\nlanguage = "1"\n')
    assert m.language == "1" and m.warnings == []


def test_a_newer_language_version_is_refused_with_an_upgrade_hint():
    msg = refused('[project]\nlanguage = "2"\n')
    assert "version 2" in msg and "supports up to version 1" in msg and "Upgrade" in msg


def test_malformed_or_unknown_language_versions_are_refused():
    for bad in ("1", '"1.0"', '"one"', '"01"', '""'):
        assert "version number in quotes" in refused(f"[project]\nlanguage = {bad}\n"), bad
    assert "no Ganymede language version 0" in refused('[project]\nlanguage = "0"\n')


def test_new_projects_declare_the_current_language_version():
    with tempfile.TemporaryDirectory() as d:
        scaffold.create_project(Path(d) / "app", "app")
        m = load_manifest(Path(d) / "app" / "ganymede.toml")
        assert m.language == project.LANGUAGE_DEFAULT and m.warnings == []
    assert f'language = "{project.LANGUAGE_DEFAULT}"' in SPEC
