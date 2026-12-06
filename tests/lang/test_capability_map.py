"""ganymede.toml [capabilities]: a capability kind a project makes up (`db.write`) is enforced while its tools run,
as the fs/net/shell grants it maps to; a made-up kind with no entry is only checked before the run (W006)."""
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import ganymede_flow  # noqa: E402
from ganymede_flow import nodes as N  # noqa: E402
from ganymede_flow.checker import check  # noqa: E402
from ganymede_flow.modules import compile_file  # noqa: E402
from ganymede_flow.parser import parse  # noqa: E402
from ganymede_flow.project import ManifestError, load_manifest  # noqa: E402
from ganymede_flow.sandbox import compute_policy  # noqa: E402

Cap = N.Cap

TOOLS = '''
import socket

def reach(host):
    """Tries to open a connection: "denied" if the sandbox refuses it, "allowed" if it got as far as the network."""
    try:
        socket.create_connection((host, 9), timeout=0.3).close()
    except PermissionError:
        return "denied"
    except OSError:
        return "allowed"
    return "allowed"

def tally(n):
    return n + 1
'''

SOURCE = '''
tool save(host: Text) -> Text needs [db.write] = python "dbtools:reach"
tool score(n: Int) -> Int needs [pricing.override] = python "dbtools:tally"
tool fetch(host: Text) -> Text needs [] = python "dbtools:reach"

flow store(host: Text) -> Text grants [db.write] {
  return save(host)
}
flow both(host: Text) -> Text grants [db.write] {
  return fetch(host)
}
flow price(n: Int) -> Int grants [pricing.override] {
  return score(n)
}
'''


def project(capabilities: str = "") -> Path:
    d = Path(tempfile.mkdtemp())
    (d / "ganymede.toml").write_text('[project]\nname = "t"\n[host]\npaths = ["."]\n' + capabilities,
                                     encoding="utf-8")
    (d / "main.gmd").write_text(SOURCE, encoding="utf-8")
    (d / "dbtools.py").write_text(TOOLS, encoding="utf-8")
    return d


def warnings(root: Path) -> list:
    return [(d.code, d.message) for d in compile_file(root / "main.gmd").diagnostics if d.code == "W006"]


# ---------------------------------------------------------------- the manifest table
def test_the_table_maps_kinds_to_grants():
    root = project('[capabilities]\n"db.write" = [\'net("db.internal")\', \'fs.read("cfg/**")\']\n'
                   '"pricing.override" = []\n')
    m = load_manifest(root / "ganymede.toml")
    assert m.capabilities == {"db.write": [Cap("net", "db.internal"), Cap("fs.read", "cfg/**")],
                              "pricing.override": []}
    assert m.warnings == []


@pytest.mark.parametrize("entry, says", [
    ('"fs.secret" = []', "enforced already"),                      # fs/net/shell are not for mapping
    ('"db.write" = \'net("x")\'', "list of grants"),                # not a list
    ('"db.write" = ["db.read"]', "not an fs, net or shell grant"),  # mapped to another made-up kind
    ('"db.write" = ["net(x)"]', "not an fs, net or shell grant"),   # the scope needs quotes
    ('"db.write" = [\'net("db.internal:5432")\']', "without a port"),
    ('"db write" = []', "not a capability name"),
])
def test_bad_entries_are_refused(entry, says):
    root = project("[capabilities]\n" + entry + "\n")
    with pytest.raises(ManifestError, match=says):
        load_manifest(root / "ganymede.toml")


# ---------------------------------------------------------------- W006
def test_an_unmapped_kind_warns_once_with_the_line_to_add():
    found = warnings(project())
    assert [c for c, _ in found] == ["W006", "W006"]               # db.write and pricing.override; never `net`
    assert "`db.write`" in found[0][1] and "save" in found[0][1]
    diag = next(d for d in compile_file(project() / "main.gmd").diagnostics if d.code == "W006")
    assert '[capabilities] "db.write"' in diag.help


def test_a_mapped_kind_or_an_empty_mapping_does_not_warn():
    assert warnings(project('[capabilities]\n"db.write" = [\'net("db.internal")\']\n"pricing.override" = []\n')) == []
    assert [m for _, m in warnings(project('[capabilities]\n"db" = []\n'))][0].startswith("`pricing.override`")


def test_the_warning_without_a_manifest_and_never_for_builtin_kinds():
    src = ('tool a(p: Text) -> Text needs [fs.read, net.get, shell] = python "m:f"\n'
           'tool b(p: Text) -> Text needs [email.send] = python "m:f"\n')
    assert [d.code for d in check(parse(src))] == ["W006"]
    assert [d.code for d in check(parse(src), {"email": []})] == []


# ---------------------------------------------------------------- the policy
def test_a_held_mapped_kind_adds_exactly_its_grants():
    caps = {"db.write": [Cap("net", "db.internal"), Cap("fs.read", "cfg/**")]}
    p = compute_policy([Cap("db.write")], [Cap("db.write")], caps)
    assert p["net"] == ["db.internal"] and p["fs.read"] == ["cfg/**"]
    assert p["fs.write"] is None and p["shell"] is None


def test_a_broader_builtin_grant_held_by_the_caller_does_not_widen_the_mapping():
    caps = {"db.write": [Cap("net", "db.internal")]}
    p = compute_policy([Cap("db.write")], [Cap("db.write"), Cap("net"), Cap("fs")], caps)
    assert p["net"] == ["db.internal"]                             # not "all": the tool never declared `net`
    assert p["fs.read"] is None


def test_mapped_grants_join_the_tools_own_builtin_needs():
    caps = {"db.write": [Cap("net", "db.internal")]}
    p = compute_policy([Cap("db.write"), Cap("net")], [Cap("db.write"), Cap("net", "api.example.com")], caps)
    assert p["net"] == ["api.example.com", "db.internal"]


def test_nothing_is_added_when_the_caller_lacks_the_kind_or_it_maps_to_nothing():
    caps = {"db.write": [Cap("net", "db.internal")], "pricing.override": []}
    assert compute_policy([Cap("db.write")], [], caps)["net"] is None
    p = compute_policy([Cap("pricing.override")], [Cap("pricing.override"), Cap("net")], caps)
    assert all(v is None for v in p.values())                      # fully locked down


def test_a_broader_entry_covers_narrower_kinds():
    p = compute_policy([Cap("db.write")], [Cap("db")], {"db": [Cap("net", "db.internal")]})
    assert p["net"] == ["db.internal"]


# ---------------------------------------------------------------- end to end, in a real worker
def run(root: Path, flow: str, *args):
    with ganymede_flow.load(root, mock={}, journal=":memory:") as app:
        return app.run(flow, *args).value()


def test_an_unmapped_kind_runs_locked_down_and_a_mapped_one_reaches_only_its_host():
    assert run(project(), "store", "127.0.0.1") == "denied"
    mapped = project('[capabilities]\n"db.write" = [\'net("127.0.0.1")\']\n')
    assert run(mapped, "store", "127.0.0.1") == "allowed"
    assert run(mapped, "store", "localhost") == "denied"           # any other host is still refused


def test_a_kind_mapped_to_nothing_still_runs_pure_computation():
    assert run(project('[capabilities]\n"pricing.override" = []\n'), "price", 41) == 42


def test_a_mapping_never_reaches_a_tool_that_does_not_declare_the_kind():
    mapped = project('[capabilities]\n"db.write" = [\'net("127.0.0.1")\']\n')
    assert run(mapped, "both", "127.0.0.1") == "denied"            # the flow holds db.write; `fetch` needs nothing
