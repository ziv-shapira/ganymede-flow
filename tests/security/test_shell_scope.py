"""Scoped `shell` grants (`shell("git")`), in real workers (security limit 3).

A scope without a slash is a program name, found on PATH; one with a slash is a path pattern in the project.
Nothing here needs the programs to exist: a program the sandbox lets through but that is missing fails with
"not found", which counts as "allowed", while a refusal by the sandbox is "denied".
"""
import os
import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from ganymede_flow.host.worker_py import program_allowed  # noqa: E402
from tests.security.test_host import Project, policy  # noqa: E402

HAS_NODE = shutil.which("node") is not None
needs_node = pytest.mark.skipif(not HAS_NODE, reason="needs Node.js")
WINDOWS = os.name == "nt"

PY_TOOLS = '''
import os, subprocess

def _verdict(fn):
    try:
        fn()
    except PermissionError:
        return "denied"
    except OSError:
        return "allowed"
    return "allowed"

def run(program):
    return _verdict(lambda: subprocess.run([program, "--version"], capture_output=True, timeout=10))

def run_in_shell(command):
    return _verdict(lambda: subprocess.run(command, shell=True, capture_output=True, timeout=10))

def system(command):
    return _verdict(lambda: os.system(command))
'''

JS_TOOLS = '''
import { spawnSync, execSync, execFileSync } from "node:child_process";

const verdict = (e) => (e?.code === "ERR_ACCESS_DENIED" ? "denied" : "allowed");
const attempt = (fn) => { try { fn(); return "allowed"; } catch (e) { return verdict(e); } };

export function run({ program }) {
  return attempt(() => { const r = spawnSync(program, ["--version"]); if (r.error) throw r.error; });
}
export function runFile({ program }) {
  return attempt(() => execFileSync(program, ["--version"], { stdio: "ignore" }));
}
export function runInShell({ command }) {
  return attempt(() => execSync(command, { stdio: "ignore" }));
}
'''

GIT = policy(shell=["git"])
SCRIPTS = policy(shell=["tools/*"])


@pytest.fixture
def pr():
    with Project() as p:
        (p.dir / "procs.py").write_text(PY_TOOLS, encoding="utf-8")
        (p.dir / "procs.mjs").write_text(JS_TOOLS, encoding="utf-8")
        yield p


# ---------------------------------------------------------------- the matching rules
def test_a_name_scope_allows_that_program_on_path_and_nowhere_else(tmp_path):
    bin_dir, elsewhere = tmp_path / "bin", tmp_path / "elsewhere"
    exe = "git.exe" if WINDOWS else "git"
    assert program_allowed("git", ["git"], str(tmp_path), [str(bin_dir)])
    assert program_allowed(str(bin_dir / exe), ["git"], str(tmp_path), [str(bin_dir)])
    assert not program_allowed(str(elsewhere / exe), ["git"], str(tmp_path), [str(bin_dir)])
    assert not program_allowed(os.path.join(".", exe), ["git"], str(tmp_path), [str(bin_dir)])
    assert not program_allowed("gitk", ["git"], str(tmp_path), [str(bin_dir)])
    assert program_allowed("gitk", ["git*"], str(tmp_path), [str(bin_dir)])


def test_a_path_scope_is_relative_to_the_project(tmp_path):
    assert program_allowed(os.path.join("tools", "build.sh"), ["tools/*"], str(tmp_path), [])
    assert program_allowed(str(tmp_path / "tools" / "build.sh"), ["tools/*"], str(tmp_path), [])
    assert not program_allowed(os.path.join("other", "build.sh"), ["tools/*"], str(tmp_path), [])
    assert not program_allowed("build.sh", ["tools/*"], str(tmp_path), [])


@pytest.mark.skipif(not WINDOWS, reason="Windows looks in the current folder before PATH")
def test_on_windows_a_copy_in_the_project_folder_is_not_the_program_on_path(tmp_path):
    (tmp_path / "git.exe").write_bytes(b"")
    assert not program_allowed("git", ["git"], str(tmp_path), [])


# ---------------------------------------------------------------- Python
def test_python_holds_subprocesses_to_the_scope(pr):
    assert pr.call("procs:run", {"program": "git"}, GIT) == "allowed"
    assert pr.call("procs:run", {"program": "curl"}, GIT) == "denied"
    assert pr.call("procs:run", {"program": str(pr.dir / "git")}, GIT) == "denied"       # a copy, not PATH's
    assert pr.call("procs:run", {"program": os.path.join("tools", "build")}, SCRIPTS) == "allowed"
    assert pr.call("procs:run", {"program": "curl"}, policy(shell="all")) == "allowed"
    assert pr.call("procs:run", {"program": "git"}, policy()) == "denied"


def test_python_commands_through_a_shell_need_the_shell_in_the_scope(pr):
    assert pr.call("procs:run_in_shell", {"command": "git --version"}, GIT) == "denied"
    assert pr.call("procs:system", {"command": "git --version"}, GIT) == "denied"
    shell = "cmd" if WINDOWS else "sh"
    assert pr.call("procs:run_in_shell", {"command": "git --version"}, policy(shell=["git", shell])) == "allowed"


# ---------------------------------------------------------------- Node
@needs_node
def test_node_holds_subprocesses_to_the_scope(pr):
    for target in ("procs:run", "procs:runFile"):
        assert pr.call(target, {"program": "git"}, GIT, lang="ts") == "allowed", target
        assert pr.call(target, {"program": "curl"}, GIT, lang="ts") == "denied", target
        assert pr.call(target, {"program": str(pr.dir / "git")}, GIT, lang="ts") == "denied", target
        assert pr.call(target, {"program": os.path.join("tools", "build")}, SCRIPTS, lang="ts") == "allowed", target
        assert pr.call(target, {"program": "curl"}, policy(shell="all"), lang="ts") == "allowed", target


@needs_node
def test_node_commands_through_a_shell_need_the_shell_in_the_scope(pr):
    assert pr.call("procs:runInShell", {"command": "git --version"}, GIT, lang="ts") == "denied"
    shell = "cmd" if WINDOWS else "sh"
    assert pr.call("procs:runInShell", {"command": "git --version"}, policy(shell=["git", shell]),
                   lang="ts") == "allowed"
