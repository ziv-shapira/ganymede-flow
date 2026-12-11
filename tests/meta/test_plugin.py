"""The Claude Code plugin in plugins/ganymede-flow, listed by the marketplace in .claude-plugin/: its manifests parse,
the marketplace points at it, and the guided skill uses only `gmd generate` options that exist."""
import contextlib
import io
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "cli"))

from ganymede_flow_cli import cli  # noqa: E402

MARKETPLACE = ROOT / ".claude-plugin" / "marketplace.json"
SKILL = ROOT / "plugins" / "ganymede-flow" / "skills" / "new-project" / "SKILL.md"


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


def test_the_skill_has_a_name_and_a_description():
    text = SKILL.read_text(encoding="utf-8")
    head = re.match(r"---\n(.*?)\n---\n", text, re.S)
    assert head, "SKILL.md must start with YAML front matter"
    fields = dict(line.split(": ", 1) for line in head.group(1).splitlines())
    assert fields["name"] == SKILL.parent.name and len(fields["description"]) > 40


def test_every_generate_option_the_skill_uses_exists():
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.suppress(SystemExit):
        cli.build_parser().parse_args(["generate", "--help"])
    help_text = out.getvalue()
    used = set(re.findall(r"(?<![\w-])--[a-z][a-z-]*", SKILL.read_text(encoding="utf-8"))) - {"--version"}
    assert {"--brief", "--mock", "--yes", "--max-attempts", "--add"} <= used
    for option in used:
        assert option in help_text, f"the skill uses `{option}`, which `gmd generate` does not have"
