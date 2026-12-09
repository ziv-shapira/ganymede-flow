"""`gmd mcp`: a project's flows as tools of a Model Context Protocol server, over stdio (docs/mcp.md).

An MCP client (Claude, Cursor, any agent) sees each flow as a tool whose input is the flow's parameters. A call runs
the flow in the project's own journal, with the checks, budgets and tool sandbox of any run, and answers with its
result. A run that reaches `human.approve`, `human.review`, `human.ask` or `event.wait` does not fail: the call
answers `suspended` with the run's id and what it waits for. The server gives the client no way to approve: a
person decides outside, with `gmd resume` or `gmd serve`, and the client may read the run's status.

The wire format is newline-delimited JSON-RPC 2.0 on stdin and stdout. Nothing else may be written to stdout.
"""
import json
import sys
from typing import Optional

from . import __version__
from ganymede_flow.errors import GanymedeError

SUPPORTED = ("2025-06-18", "2025-03-26", "2024-11-05")
STATUS_TOOL = "ganymede_run_status"

INSTRUCTIONS = ("Each tool runs a ganymede-flow workflow. A workflow has hard limits on cost, time and calls, and may "
                "stop and wait for a person to approve something. When a call returns status `suspended`, tell the "
                "user which run is waiting and what it asks; do not retry the call, because a person decides and you "
                f"cannot. Use {STATUS_TOOL} to see whether the run has finished.")


def tool_name(flow: str) -> str:
    """A flow's name as an MCP tool name (letters, digits, `_` and `-`): a dot becomes `__`."""
    return flow.replace(".", "__")


class McpServer:
    def __init__(self, project, *, thread: Optional[str] = None):
        self.project, self.thread = project, thread
        self.flows = {tool_name(f["name"]): f for f in project.flow_schemas()}

    # ---------------------------------------------------------------- the tools
    def _tool_list(self) -> list:
        tools = []
        for name, f in self.flows.items():
            about = f["doc"] or f"Runs the `{f['name']}` flow."
            if f["budget"]:
                about += " Limits: " + ", ".join(f"{k} {v}" for k, v in f["budget"].items()) + "."
            about += " May pause for a person's approval; the call then returns status `suspended`."
            props = {}
            for p in f["params"]:
                props[p["name"]] = dict(p["schema"], **({"description": p["doc"]} if p["doc"] else {}))
            tools.append({"name": name, "description": about,
                          "inputSchema": {"type": "object", "properties": props,
                                          "required": [p["name"] for p in f["params"]]},
                          "annotations": {"openWorldHint": True}})
        tools.append({"name": STATUS_TOOL,
                      "description": "The state of a run started by one of the other tools: running, suspended "
                                     "(waiting for a person), done (with its result), or failed. Changes nothing.",
                      "inputSchema": {"type": "object", "properties": {"run_id": {"type": "string"}},
                                      "required": ["run_id"]},
                      "annotations": {"readOnlyHint": True, "idempotentHint": True}})
        return tools

    @staticmethod
    def _answer(r) -> dict:
        data = {"status": r.status, "run_id": r.run_id}
        if r.status == "done":
            data["result"] = r.result
            text = r.result if isinstance(r.result, str) else json.dumps(r.result, ensure_ascii=False)
            return {"content": [{"type": "text", "text": text}], "structuredContent": data}
        if r.status == "suspended":
            data["awaiting"] = r.awaiting
            asking = json.dumps((r.awaiting or {}).get("asking"), ensure_ascii=False)
            text = (f"Run {r.run_id} is waiting for a person ({(r.awaiting or {}).get('kind', 'a decision')}): "
                    f"{asking}. A person continues it with `gmd resume {r.run_id}` or the HTTP API. "
                    f"Check on it with {STATUS_TOOL}.")
            return {"content": [{"type": "text", "text": text}], "structuredContent": data}
        data["message"] = r.message
        return {"content": [{"type": "text", "text": f"Run {r.run_id} {r.status}: {r.message}"}],
                "structuredContent": data, "isError": True}

    @staticmethod
    def _failure(message: str) -> dict:
        return {"content": [{"type": "text", "text": message}], "isError": True}

    def _call(self, name: str, arguments: dict) -> dict:
        try:
            if name == STATUS_TOOL:
                run_id = arguments.get("run_id")
                if not isinstance(run_id, str):
                    return self._failure("run_id must be a string")
                return self._answer(self.project.get(run_id))
            f = self.flows.get(name)
            if f is None:
                return self._failure(f"no tool `{name}`")
            missing = [p["name"] for p in f["params"] if p["name"] not in arguments]
            if missing:
                return self._failure(f"missing argument(s): {', '.join(missing)}")
            extra = sorted(set(arguments) - {p["name"] for p in f["params"]})
            if extra:
                return self._failure(f"unknown argument(s): {', '.join(extra)}")
            args = [arguments[p["name"]] for p in f["params"]]      # by position: a parameter may be called `file`
            return self._answer(self.project.run(f["name"], *args, file=f["file"], thread=self.thread))
        except GanymedeError as e:
            return self._failure(str(e))

    # ---------------------------------------------------------------- JSON-RPC
    def handle(self, message) -> Optional[dict]:
        """The response to one JSON-RPC message, or None for a notification."""
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "not a JSON-RPC 2.0 request"}}
        method, rid, params = message.get("method"), message.get("id"), message.get("params") or {}
        if "id" not in message:                                     # a notification: no answer, whatever it is
            return None

        def ok(result):
            return {"jsonrpc": "2.0", "id": rid, "result": result}

        def error(code, text):
            return {"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": text}}

        if method == "initialize":
            wanted = params.get("protocolVersion")
            return ok({"protocolVersion": wanted if wanted in SUPPORTED else SUPPORTED[0],
                       "capabilities": {"tools": {"listChanged": False}},
                       "serverInfo": {"name": "ganymede-flow", "version": __version__},
                       "instructions": INSTRUCTIONS})
        if method == "ping":
            return ok({})
        if method == "tools/list":
            return ok({"tools": self._tool_list()})
        if method == "tools/call":
            name, arguments = params.get("name"), params.get("arguments") or {}
            if not isinstance(name, str) or not isinstance(arguments, dict):
                return error(-32602, "tools/call needs a tool `name` and an `arguments` object")
            return ok(self._call(name, arguments))
        return error(-32601, f"method not found: {method}")

    def serve(self, stdin=None, stdout=None) -> None:
        stdin, stdout = stdin or sys.stdin, stdout or sys.stdout
        for line in stdin:
            if not line.strip():
                continue
            try:
                response = self.handle(json.loads(line))
            except json.JSONDecodeError:
                response = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}}
            if response is not None:
                stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
                stdout.flush()
