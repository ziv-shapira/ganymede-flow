"""The engine must stay usable without the CLI: nothing in ganymede_flow may import ganymede_flow_cli."""
import ast
from pathlib import Path

ENGINE = Path(__file__).resolve().parent.parent.parent / "ganymede_flow"


def test_engine_does_not_import_the_cli():
    offenders = []
    for path in sorted(ENGINE.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            offenders += [f"{path.relative_to(ENGINE.parent)}:{node.lineno}" for n in names
                          if n.split(".")[0] == "ganymede_flow_cli"]
    assert not offenders, "engine imports the CLI: " + ", ".join(offenders)
