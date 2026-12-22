"""The Claude Code plugin in plugins/ganymede-flow, listed by the marketplace in .claude-plugin/: its manifests parse,
the marketplace points at it, and the skills use only `gmd` commands and options that exist."""
import contextlib
import io
import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "cli"))

from ganymede_flow_cli import cli  # noqa: E402

MARKETPLACE = ROOT / ".claude-plugin" / "marketplace.json"
SKILLS = sorted((ROOT / "plugins" / "ganymede-flow" / "skills").glob("*/SKILL.md"))
NEW_PROJECT = ROOT / "plugins" / "ganymede-flow" / "skills" / "new-project" / "SKILL.md"
OPTION = r"(?<![\w-])--[a-z][a-z-]*"


def load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def test_the_marketplace_lists_each_plugin_by_a_folder_with_a_matching_manifest():
    market = load(MARKETPLACE)
    assert market["name"] and market["owner"]["name"] and market["plugins"]
    for entry in market["plugins"]:
        folder = (ROOT / entry["source"]).resolve()
        manifest = load(folder / ".claude-plugin" / "plugin.json")
        assert manifest["name"] == entry["name"]
        assert re.fullmatch(r"\d+\.\d+\.\d+", manifest["version"])


def test_the_marketplace_and_the_plugin_describe_it_the_same_way():
    for entry in load(MARKETPLACE)["plugins"]:
        assert load(ROOT / entry["source"] / ".claude-plugin" / "plugin.json")["description"] == entry["description"]


def test_both_skills_are_there():
    assert [s.parent.name for s in SKILLS] == ["change", "new-project"]


@pytest.mark.parametrize("skill", SKILLS, ids=lambda s: s.parent.name)
def test_a_skill_has_a_name_and_a_description(skill):
    head = re.match(r"---\n(.*?)\n---\n", skill.read_text(encoding="utf-8"), re.S)
    assert head, "SKILL.md must start with YAML front matter"
    fields = dict(line.split(": ", 1) for line in head.group(1).splitlines())
    assert fields["name"] == skill.parent.name and 40 < len(fields["description"]) <= 1024
    assert ": " not in fields["description"], "an unquoted `: ` breaks YAML"


def options_of(command: str) -> set:
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.suppress(SystemExit):
        cli.build_parser().parse_args([command, "--help"])
    assert out.getvalue(), f"there is no `gmd {command}`"
    return set(re.findall(OPTION, out.getvalue()))


@pytest.mark.parametrize("skill", SKILLS, ids=lambda s: s.parent.name)
def test_every_command_and_option_a_skill_uses_exists(skill):
    text = skill.read_text(encoding="utf-8")
    known = {"--version"}
    for command, rest in re.findall(r"\bGMD ([a-z]+)([^`\n]*)", text):
        known |= options_of(command)
        used = set(re.findall(OPTION, rest.split("#")[0]))
        assert used <= options_of(command), f"`gmd {command}` does not have {used - options_of(command)}"
    # options named on their own, in prose, belong to one of these commands
    for command in ("generate", "run", "resume"):
        known |= options_of(command)
    assert set(re.findall(OPTION, text)) <= known


def test_the_guided_skill_has_gmd_check_its_draft():
    used = set(re.findall(OPTION, NEW_PROJECT.read_text(encoding="utf-8")))
    assert {"--brief", "--mock", "--yes", "--max-attempts", "--add"} <= used


@pytest.mark.parametrize("skill", SKILLS, ids=lambda s: s.parent.name)
def test_a_skill_shows_the_label_and_keeps_keys_out_of_the_chat(skill):
    text = skill.read_text(encoding="utf-8")
    for line in ("Costs at most", "Can reach", "Asks you", "Tried for real"):
        assert line in text
    assert "never ask the user to\npaste one into the chat" in text
    assert "only after a clear yes" in text
