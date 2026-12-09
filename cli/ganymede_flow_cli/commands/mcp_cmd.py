"""`gmd mcp`."""
import sys
from pathlib import Path

from ..mcpserver import McpServer
from ganymede_flow.api import Project
from ganymede_flow.errors import GanymedeError


def cmd_mcp(args) -> int:
    root = Path(args.path)
    if not root.exists():
        raise SystemExit(f"error: no such project or file: {root}")
    try:
        project = Project(root, mock=args.mock, journal=args.journal)
    except (GanymedeError, OSError) as e:
        raise SystemExit(f"error: {e}")
    with project:
        server = McpServer(project, thread=args.thread)
        if not server.flows:
            raise SystemExit("error: no flows to serve: `gmd check` shows what is wrong with the project's files")
        print(f"gmd mcp: serving {len(server.flows)} flow(s) of {project.root} on stdin/stdout", file=sys.stderr)
        server.serve()
    return 0
