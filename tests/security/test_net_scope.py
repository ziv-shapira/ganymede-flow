"""Scoped `net` grants, in real workers (security review finding 9, and the IP gap in limit 1).

A grant like `net("localhost")` lets a tool reach that host by name, and an address only when the scope matches it
or a lookup of an allowed name returned it. Node's own --allow-net can only switch the whole network on or off
(and Node 22 lacks it), so the Node worker checks hosts itself; the Python worker does it in its audit hook.

Nothing here needs the internet: ports 9 and 47 on the loopback address refuse the connection (fetch will not use 9), which counts as
"allowed" (the sandbox let it through), while a refusal by the sandbox is "denied".
"""
import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from tests.security.test_host import Project, policy  # noqa: E402

HAS_NODE = shutil.which("node") is not None
needs_node = pytest.mark.skipif(not HAS_NODE, reason="needs Node.js")

PY_TOOLS = '''
import socket

def _outcome(fn):
    try:
        fn()
    except PermissionError:
        return "denied"
    except OSError:
        return "allowed"
    return "allowed"

def by_name(host):
    return _outcome(lambda: socket.create_connection((host, 9), timeout=0.5).close())

def by_address(address):
    """Connects straight to an address, with no name lookup on the way."""
    def go():
        s = socket.socket(socket.AF_INET6 if ":" in address else socket.AF_INET)
        s.settimeout(0.5)
        try:
            s.connect((address, 9))
        finally:
            s.close()
    return _outcome(go)

def lookup_then_connect(host):
    """Looks a name up, then connects to the first address it returned."""
    info = socket.getaddrinfo(host, 9, type=socket.SOCK_STREAM)
    return by_address(info[0][4][0])

def first_address(host):
    return socket.getaddrinfo(host, 9, type=socket.SOCK_STREAM)[0][4][0]
'''

JS_TOOLS = '''
import net from "node:net";
import dns from "node:dns";
import dgram from "node:dgram";

const verdict = (e) => (e?.code === "ERR_ACCESS_DENIED" || e?.cause?.code === "ERR_ACCESS_DENIED" ? "denied" : "allowed");

export function tcp({ host }) {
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

export function local({ where }) {
  return new Promise((resolve) => {
    try {
      const s = net.connect({ path: where });
      s.on("connect", () => { s.destroy(); resolve("allowed"); });
      s.on("error", (e) => resolve(verdict(e)));
    } catch (e) {
      resolve(verdict(e));
    }
  });
}

export async function http({ url }) {
  try {
    await fetch(url, { signal: AbortSignal.timeout(3000) });
    return "allowed";
  } catch (e) {
    return verdict(e);
  }
}

export async function lookup({ host }) {
  try {
    await dns.promises.lookup(host);
    return "allowed";
  } catch (e) {
    return verdict(e);
  }
}

export async function lookupThenTcp({ host }) {
  const { address } = await dns.promises.lookup(host);
  return tcp({ host: address });
}

export async function udp({ host }) {
  const s = dgram.createSocket("udp4");
  try {
    await new Promise((resolve, reject) => s.send("x", 9, host, (e) => (e ? reject(e) : resolve())));
    return "allowed";
  } catch (e) {
    return verdict(e);
  } finally {
    s.close();
  }
}
'''


@pytest.fixture
def pr():
    with Project() as p:
        (p.dir / "pynet.py").write_text(PY_TOOLS, encoding="utf-8")
        (p.dir / "jsnet.mjs").write_text(JS_TOOLS, encoding="utf-8")
        yield p


LOCAL = policy(net=["localhost"])
LOOPBACK = policy(net=["127.0.0.*"])


# ---------------------------------------------------------------- Python
def test_python_reaches_an_allowed_name_and_the_addresses_it_resolved_to(pr):
    assert pr.call("pynet:by_name", {"host": "localhost"}, LOCAL) == "allowed"
    assert pr.call("pynet:lookup_then_connect", {"host": "localhost"}, LOCAL) == "allowed"


def test_python_refuses_an_address_typed_in_directly(pr):
    assert pr.call("pynet:by_address", {"address": "127.0.0.1"}, LOCAL) == "denied"     # the gap in limit 1
    assert pr.call("pynet:by_address", {"address": "127.0.0.1"}, LOOPBACK) == "allowed"  # the scope matches it
    assert pr.call("pynet:by_address", {"address": "127.0.0.1"}, policy(net="all")) == "allowed"


def test_python_remembers_resolved_addresses_for_one_call_only(pr):
    address = pr.call("pynet:first_address", {"host": "localhost"}, LOCAL)
    assert pr.call("pynet:by_address", {"address": address}, LOCAL) == "denied"


# ---------------------------------------------------------------- Node
@needs_node
def test_node_holds_tcp_to_the_scope(pr):
    assert pr.call("jsnet:tcp", {"host": "localhost"}, LOCAL, lang="ts") == "allowed"
    assert pr.call("jsnet:tcp", {"host": "127.0.0.1"}, LOCAL, lang="ts") == "denied"
    assert pr.call("jsnet:lookupThenTcp", {"host": "localhost"}, LOCAL, lang="ts") == "allowed"
    assert pr.call("jsnet:tcp", {"host": "127.0.0.1"}, LOOPBACK, lang="ts") == "allowed"
    assert pr.call("jsnet:tcp", {"host": "localhost"}, policy(net="all"), lang="ts") == "allowed"


@needs_node
def test_node_refuses_the_network_without_a_net_grant_even_on_node_22(pr):
    # Node 22 has no --allow-net, so this holds only because the worker checks it
    for target, args in (("jsnet:tcp", {"host": "localhost"}), ("jsnet:lookup", {"host": "localhost"}),
                         ("jsnet:udp", {"host": "127.0.0.1"}), ("jsnet:http", {"url": "http://localhost:47/"})):
        assert pr.call(target, args, policy(), lang="ts") == "denied", target


@needs_node
def test_node_checks_fetch_dns_and_udp_against_the_scope(pr):
    assert pr.call("jsnet:http", {"url": "http://localhost:47/"}, LOCAL, lang="ts") == "allowed"
    assert pr.call("jsnet:http", {"url": "http://127.0.0.1:47/"}, LOCAL, lang="ts") == "denied"
    assert pr.call("jsnet:lookup", {"host": "localhost"}, LOCAL, lang="ts") == "allowed"
    assert pr.call("jsnet:lookup", {"host": "example.org"}, LOCAL, lang="ts") == "denied"
    assert pr.call("jsnet:udp", {"host": "127.0.0.1"}, LOOPBACK, lang="ts") == "allowed"
    assert pr.call("jsnet:udp", {"host": "127.0.0.1"}, LOCAL, lang="ts") == "denied"


@needs_node
def test_node_lookups_of_ip_addresses_are_not_checked_and_open_nothing(pr):
    # Some Node versions look up the address a UDP socket binds to (0.0.0.0) through dns.lookup; that does no
    # network I/O, so it must not be refused...
    assert pr.call("jsnet:lookup", {"host": "0.0.0.0"}, LOOPBACK, lang="ts") == "allowed"
    # ...and must not count as a lookup of an allowed name, or it would open the way to that address
    assert pr.call("jsnet:lookupThenTcp", {"host": "127.0.0.1"}, LOCAL, lang="ts") == "denied"


@needs_node
def test_node_refuses_local_sockets_unless_the_network_is_unrestricted(pr):
    where = r"\\.\pipe\ganymede-test-none" if sys.platform == "win32" else "/tmp/ganymede-test-none.sock"
    assert pr.call("jsnet:local", {"where": where}, LOCAL, lang="ts") == "denied"


@needs_node
def test_node_without_a_policy_is_unrestricted(pr):
    assert pr.call("jsnet:tcp", {"host": "127.0.0.1"}, lang="ts") == "allowed"
