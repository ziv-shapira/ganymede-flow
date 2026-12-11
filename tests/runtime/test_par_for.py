"""`par for x in xs max N { body }`: the body once per item, in parallel, giving the list of results in order;
and `[run] max_parallel`, which limits how many `par` branches and `par for` items run at once."""
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import ganymede_flow  # noqa: E402
from ganymede_flow.checker import Checker, check  # noqa: E402
from ganymede_flow.effects import Effects  # noqa: E402
from ganymede_flow.errors import FlowFail, RuntimeFlowError  # noqa: E402
from ganymede_flow.estimate import EstimateConfig, Estimator  # noqa: E402
from ganymede_flow.interp import Interpreter  # noqa: E402
from ganymede_flow.parser import GanymedeSyntaxError, parse  # noqa: E402
from ganymede_flow.project import load_manifest  # noqa: E402
from ganymede_flow.trace import Tracer  # noqa: E402

AGENTS = """
type Summary = { text: Text, n: Int }
agent shout(t: Text) -> Text { "{t}" }
agent sum(n: Int) -> Summary { "{n}" }
"""


def codes(body: str, params: str = "ts: [Text], ns: [Int]", ret: str = "[Text]") -> list:
    return sorted(d.code for d in check(parse(AGENTS + f"flow f({params}) -> {ret} {{\n{body}\n}}")))


# ---------------------------------------------------------------- syntax and checking
def test_par_for_needs_a_bound():
    with pytest.raises(GanymedeSyntaxError) as e:
        parse('flow f(ts: [Text]) -> [Text] {\n  return par for t in ts { shout(t) }\n}')
    assert e.value.diag.code == "E020"


def test_the_result_is_a_list_of_the_body_type():
    assert codes("return par for t in ts max 5 { shout(t) }") == []
    assert codes("let xs = par for n in ns max 5 { sum(n) }\nreturn [xs[0].text]") == []
    assert codes("return par for n in ns max 5 { text.of(n * 2) }") == []
    assert codes("return par for n in ns max 5 { sum(n) }") == ["E012"]          # [Summary] is not [Text]
    assert codes("return par for t in ts max 5 { t }\n") == []                    # any expression


def test_the_item_name_is_only_bound_in_the_body():
    assert "E001" in codes("let xs = par for t in ts max 5 { shout(t) }\nreturn [t]")


def test_par_for_needs_a_list():
    assert codes('return par for t in "abc" max 5 { shout(t) }') == ["E012"]


def test_try_in_the_body_keeps_each_failure():
    src = "let rs = par for t in ts max 5 { try shout(t) }\nreturn [\"x\"]"
    assert codes(src) == []
    body = ("let rs = par for t in ts max 5 { try shout(t) }\nfor r in rs max 5 {\n  match r {\n"
            "    ok(s) => return [s]\n    failed(e) => return [e.message]\n  }\n}\nreturn []")
    assert codes(body) == []


def test_a_record_literal_body_takes_the_declared_item_type():
    extra = "type A = { text: Text }\ntype B = { text: Text }\n"
    src = AGENTS + extra + "flow f(ts: [Text]) -> [A] {\n  return par for t in ts max 5 { { text: t } }\n}"
    assert [d.code for d in check(parse(src))] == []


def test_a_flow_called_from_par_for_counts_for_recursion():
    src = "flow f(ts: [Text]) -> [Text] {\n  return par for t in ts max 5 { f([t])[0] }\n}"
    assert "E066" in [d.code for d in check(parse(src))]


# ---------------------------------------------------------------- running (deterministic fake effects)
class Fake(Effects):
    """Answers `shout(t)` with t upper-cased (after `delay` seconds), and fails on "boom"."""

    def __init__(self, delay: float = 0.0):
        self.delay, self.lock = delay, threading.Lock()
        self.calls, self.running, self.peak = [], 0, 0

    def call_agent(self, agent, args):
        with self.lock:
            self.calls.append(args["t"])
            self.running += 1
            self.peak = max(self.peak, self.running)
        try:
            time.sleep(self.delay)
            if args["t"] == "boom":
                raise FlowFail(f"boom at {args['t']}")
            return args["t"].upper()
        finally:
            with self.lock:
                self.running -= 1


FLOW = AGENTS + "flow f(ts: [Text]) -> [Text] {\n  return par for t in ts max 20 { shout(t) }\n}"


def run(ts, fx, source=FLOW, **kw):
    chk = Checker(parse(source))
    assert not [d for d in chk.run() if d.is_error]
    return Interpreter(chk, fx, Tracer(enabled=False), **kw).run_flow(chk.callables["f"], {"ts": ts})


def test_results_come_back_in_the_list_order():
    items = [f"t{i}" for i in range(12)]
    assert run(items, Fake(delay=0.01)) == [t.upper() for t in items]
    assert run([], Fake()) == []


def test_where_no_thread_can_start_items_run_one_after_another(monkeypatch):
    from ganymede_flow import interp

    class NoThreads(interp.ThreadPoolExecutor):
        def submit(self, *a, **kw):
            raise RuntimeError("can't start new thread")            # what Pyodide says, in the playground
    monkeypatch.setattr(interp, "ThreadPoolExecutor", NoThreads)
    fx = Fake()
    assert run(["a", "b", "c"], fx) == ["A", "B", "C"] and fx.calls == ["a", "b", "c"] and fx.peak == 1
    fx = Fake()
    with pytest.raises(FlowFail, match="boom"):
        run(["a", "boom", "c"], fx)
    assert fx.calls == ["a", "boom"]                                 # as with max_parallel = 1


def test_at_most_max_parallel_items_run_at_once():
    fx = Fake(delay=0.05)
    run([f"t{i}" for i in range(9)], fx, max_parallel=3)
    assert fx.peak == 3
    fx = Fake(delay=0.05)
    run([f"t{i}" for i in range(9)], fx)                     # the default is 8
    assert fx.peak == 8


def test_a_failure_skips_the_items_not_started_and_raises_the_first():
    fx = Fake()
    with pytest.raises(FlowFail, match="boom"):
        run(["a", "boom", "c", "d"], fx, max_parallel=1)
    assert fx.calls == ["a", "boom"]                          # one at a time, in order: c and d never start


def test_a_list_longer_than_max_fails_before_any_item():
    fx = Fake()
    src = FLOW.replace("max 20", "max 2")
    with pytest.raises(RuntimeFlowError, match="3 items, more than 2"):
        run(["a", "b", "c"], fx, source=src)
    assert fx.calls == []


def test_par_branches_respect_max_parallel_too():
    src = AGENTS + ("flow f(ts: [Text]) -> [Text] {\n  par {\n    let a = shout(\"a\")\n    let b = shout(\"b\")\n"
                    "    let c = shout(\"c\")\n  }\n  return [a, b, c]\n}")
    fx = Fake(delay=0.05)
    assert run([], fx, source=src, max_parallel=2) == ["A", "B", "C"]
    assert fx.peak == 2


# ---------------------------------------------------------------- journaled runs
def project(source: str, toml: str = "", mock=None):
    d = tempfile.mkdtemp()
    (Path(d) / "ganymede.toml").write_text('[project]\nname = "t"\n' + toml, encoding="utf-8")
    (Path(d) / "main.gmd").write_text(source, encoding="utf-8")
    return d, mock


def test_a_resumed_run_replays_every_item():
    src = """
flow check(t: Text) -> Text {
  await human.approve(t)
  return t
}
flow f(ts: [Text]) -> [Text] {
  return par for t in ts max 5 { check(t) }
}
"""
    root, _ = project(src)
    with ganymede_flow.load(root, mock={}, journal=":memory:") as app:
        r = app.run("f", ["a", "b", "c"])
        assert r.suspended
        done = app.resume(r.run_id, approve=True)
        assert done.done and done.value() == ["a", "b", "c"]
        steps = sorted(row["step"] for row in app.journal.steps(r.run_id))
        assert steps == ["0.0.0", "0.1.0", "0.2.0"]          # one per item, under the `par for`'s slot


def test_try_in_the_body_gives_a_list_of_outcomes():
    src = """
agent shout(t: Text) -> Text { "{t}" }
flow f(ts: [Text]) -> [Text] {
  let rs = par for t in ts max 5 { try shout(t) }
  let mut out: [Text] = []
  for r in rs max 5 {
    match r {
      ok(s) => out = list.append(out, s)
      failed(e) => out = list.append(out, "failed")
    }
  }
  return out
}
"""
    root, _ = project(src)
    with ganymede_flow.load(root, mock={"shout": ["HI"]}, journal=":memory:") as app:
        assert app.run("f", ["a", "b"]).value() == ["HI", "HI"]


def test_max_parallel_is_read_from_the_manifest():
    root, _ = project("", toml="[run]\nmax_parallel = 3\n")
    assert load_manifest(Path(root) / "ganymede.toml").run_limits == {"max_parallel": 3}
    root, _ = project("", toml="[run]\nmax_parallel = 0\n")
    with pytest.raises(Exception, match="max_parallel"):
        load_manifest(Path(root) / "ganymede.toml")


# ---------------------------------------------------------------- estimates
def test_the_estimate_counts_max_items_and_waves_of_time():
    chk = Checker(parse(FLOW.replace("max 20", "max 10")))
    chk.run()
    one = Estimator(chk, EstimateConfig(max_parallel=8)).agent(chk.callables["shout"])
    e = Estimator(chk, EstimateConfig(max_parallel=4)).flow(chk.callables["f"])
    assert e.calls == 10 * one.calls
    assert e.ms == 3 * one.ms                                 # 10 items, 4 at a time: 3 rounds
    e = Estimator(chk, EstimateConfig(max_parallel=10)).flow(chk.callables["f"])
    assert e.ms == one.ms
