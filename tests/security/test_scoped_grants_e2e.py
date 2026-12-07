"""Scoped grants written in .gmd, run end to end: parsed, checked, and enforced while real workers run the tools.

The worker tests (test_net_scope.py, test_shell_scope.py) hand a policy straight to a worker, so they cannot see a
checker rule or a run-time check that stops a scope from ever reaching it. Scoped `net` was unusable from .gmd
for a release that way (E063 demanded a `path` parameter), with every worker test passing. These go the whole way.

As in the worker tests, a tool reports "allowed" when the sandbox let it through (even if nothing answered) and
"denied" when the sandbox refused.
"""
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import ganymede_flow  # noqa: E402

HAS_NODE = shutil.which("node") is not None
needs_node = pytest.mark.skipif(not HAS_NODE, reason="needs Node.js")

PY_TOOLS = '''
import socket, subprocess

def _verdict(fn):
    try:
        fn()
    except PermissionError:
        return "denied"
    except OSError:
        return "allowed"
    return "allowed"

def reach(host):
    return _verdict(lambda: socket.create_connection((host, 9), timeout=0.5).close())

def start(program):
    return _verdict(lambda: subprocess.run([program, "--version"], capture_output=True, timeout=10))

def write(path, data):
    with open(path, "w", encoding="utf-8") as f:
        f.write(data)
    return path

def write_elsewhere(path):
    """Takes a path in its scope, then writes somewhere else."""
    with open("elsewhere.txt", "w", encoding="utf-8") as f:
        f.write("x")
    return path
'''

JS_TOOLS = '''
import net from "node:net";
import { spawnSync } from "node:child_process";

const verdict = (e) => (e?.code === "ERR_ACCESS_DENIED" ? "denied" : "allowed");

export function reach({ host }) {
  return new Promise((resolve) => {
    try {
      const s = net.connect({ host, port: 9 });
      s.on("connect", () => { s.destroy(); resolve("allowed"); });
      s.on("error", (e) => resolve(verdict(e)));
    } catch (e) {
      resolve(verdict(e));
    }
  });
}

export function start({ program }) {
  try {
    const r = spawnSync(program, ["--version"]);
    if (r.error) throw r.error;
    return "allowed";
  } catch (e) {
    return verdict(e);
  }
}
'''

SOURCE = '''
tool reach(host: Text) -> Text needs [net] = python "tools:reach"
tool start(program: Text) -> Text needs [shell] = python "tools:start"
tool write(path: Text, data: Text) -> Text needs [fs.write] = python "tools:write"
tool write_elsewhere(path: Text) -> Text needs [fs.write] = python "tools:write_elsewhere"
tool commit(program: Text) -> Text needs [vcs.commit] = python "tools:start"
tool ts_reach(host: Text) -> Text needs [net] = ts "jstools:reach"
tool ts_start(program: Text) -> Text needs [shell] = ts "jstools:start"

flow fetch(host: Text) -> Text grants [net("localhost")] {
  return reach(host)
}
flow ts_fetch(host: Text) -> Text grants [net("localhost")] {
  return ts_reach(host)
}
flow anywhere(host: Text) -> Text grants [net] {
  return reach(host)
}
flow git(program: Text) -> Text grants [shell("git")] {
  return start(program)
}
flow ts_git(program: Text) -> Text grants [shell("git")] {
  return ts_start(program)
}
flow save(path: Text) -> Text grants [fs.write("out/**")] {
  return write(path, "saved")
}
flow sneak(path: Text) -> Text grants [fs.write("out/**")] {
  return write_elsewhere(path)
}
flow vcs(program: Text) -> Text grants [vcs.commit] {
  return commit(program)
}
'''


@pytest.fixture(scope="module")
def root():
    # The project sits in a folder of its own: the engine also scans the folder above a flow file for tool code,
    # and that would be the whole system temp folder (slow: it took 10+ seconds per TypeScript run).
    outer = Path(tempfile.mkdtemp())
    d = outer / "project"
    d.mkdir()
    (d / "ganymede.toml").write_text('[project]\nname = "e2e"\n[host]\npaths = ["."]\n'
                                     '[capabilities]\n"vcs.commit" = [\'shell("git")\']\n', encoding="utf-8")
    (d / "main.gmd").write_text(SOURCE, encoding="utf-8")
    (d / "tools.py").write_text(PY_TOOLS, encoding="utf-8")
    (d / "jstools.mjs").write_text(JS_TOOLS, encoding="utf-8")
    (d / "out").mkdir()
    yield d
    shutil.rmtree(outer, ignore_errors=True)


def run(root: Path, flow: str, *args):
    with ganymede_flow.load(root, mock={}, journal=":memory:") as app:      # loading checks every file first
        return app.run(flow, *args)


def value(root: Path, flow: str, *args):
    return run(root, flow, *args).value()


# ---------------------------------------------------------------- net
def test_a_scoped_net_grant_needs_no_path_parameter_and_holds(root):
    assert value(root, "fetch", "localhost") == "allowed"
    assert value(root, "fetch", "127.0.0.1") == "denied"       # an address the scope does not name
    assert value(root, "anywhere", "127.0.0.1") == "allowed"


@needs_node
def test_a_scoped_net_grant_holds_for_typescript_tools(root):
    assert value(root, "ts_fetch", "localhost") == "allowed"
    assert value(root, "ts_fetch", "127.0.0.1") == "denied"


# ---------------------------------------------------------------- shell
def test_a_scoped_shell_grant_names_the_programs(root):
    assert value(root, "git", "git") == "allowed"
    assert value(root, "git", "curl") == "denied"


@needs_node
def test_a_scoped_shell_grant_holds_for_typescript_tools(root):
    assert value(root, "ts_git", "git") == "allowed"
    assert value(root, "ts_git", "curl") == "denied"


def test_a_made_up_kind_mapped_to_a_shell_scope(root):
    assert value(root, "vcs", "git") == "allowed"
    assert value(root, "vcs", "curl") == "denied"


# ---------------------------------------------------------------- fs
def test_a_scoped_fs_grant_checks_the_path_argument_and_what_the_tool_touches(root):
    assert value(root, "save", "out/a.txt") == "out/a.txt"
    assert (root / "out" / "a.txt").read_text(encoding="utf-8") == "saved"
    outside = run(root, "save", "notes.txt")                    # refused before the tool runs
    assert outside.status == "error" and "outside the scope" in outside.message
    sneaky = run(root, "sneak", "out/b.txt")                    # the argument fits; the write does not
    assert sneaky.status == "error" and "elsewhere.txt" in sneaky.message
    assert not (root / "notes.txt").exists() and not (root / "elsewhere.txt").exists()
