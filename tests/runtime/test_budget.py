"""Budget tests: parsing, enforcement at every scope, handlers, and deterministic replay of breaches.

Hand-built ASTs + a fixed-usage mock provider (so token and cost arithmetic is exact); no Lark, no network.
Run:  python -m pytest tests/runtime/test_budget.py     (or)    python tests/runtime/test_budget.py
"""
import os
import sqlite3
import sys
import tempfile
from dataclasses import FrozenInstanceError
from decimal import Decimal

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from ganymede_flow import nodes as N  # noqa: E402
from ganymede_flow.budget import (BudgetMeter, Limits, Price, cost_micro, estimate_input_tokens,  # noqa: E402
                             fmt_cost, fmt_time, fmt_value, parse_budget, strict_limits, wait_seconds)
from ganymede_flow.checker import Checker  # noqa: E402
from ganymede_flow.errors import BudgetConfigError, BudgetExceeded  # noqa: E402
from ganymede_flow.journal import Journal  # noqa: E402
from ganymede_flow.providers import MockProvider  # noqa: E402
from ganymede_flow.runner import RunOptions, resume_run, start_run  # noqa: E402
from ganymede_flow.trace import Tracer  # noqa: E402
from tests import fake_tools  # noqa: E402
from tests.lang.test_checker import P, T, call, flow, prelude, spec  # noqa: E402
from tests.runtime.test_interp import FULL, OK_SCRIPT, tool_program  # noqa: E402
from tests.journal.test_journal import (CrashOnSecondCall, PAR_SCRIPT, checked, labels, par_program,  # noqa: E402
                                text_agent)

PRICES = {"claude-sonnet-5-5": Price(Decimal("3"), Decimal("15"))}      # test prices, not real ones
PER_CALL = 1000 * 3 + 500 * 15                                         # micro-USD for 1000 in / 500 out


class FixedUsage(MockProvider):
    """Every model call reports exactly 1000 input and 500 output tokens."""

    def complete(self, **kw):
        turn = super().complete(**kw)
        turn.usage.input_tokens, turn.usage.output_tokens = 1000, 500
        return turn


def run_flow(decls, script, flow_name="build", args=None, provider=None, journal=None, tracer=None, **opts):
    chk = checked(decls)
    j = journal or Journal(":memory:")
    prov = provider or FixedUsage(script)
    out = start_run(j, chk, chk.callables[flow_name], args or {"task": "t"}, "src", None, [ROOT], prov,
                    tracer or Tracer(enabled=False), RunOptions(interactive=False, **opts))
    return out, prov, j, chk


def resume(j, run_id, chk, script, provider=None, **opts):
    prov = provider or FixedUsage(script)
    out = resume_run(j, run_id, lambda s: chk, prov, Tracer(enabled=False), RunOptions(interactive=False, **opts))
    return out, prov


def budgeted(budget, body=None, **kw):
    f = flow(FULL, body or three_agents())
    f.budget = budget
    return prelude() + [f]


def three_agents():
    return [N.Let("plan", False, call("planner", "task")),
            N.Let("diff", False, call("coder", "plan")),
            N.Let("v", False, call("reviewer", "diff")),
            N.Return(N.Ident("diff"))]


# ---------- parsing and formatting ----------
def test_budget_values_parse_to_base_units():
    lim, errs = parse_budget({"cost": "$0.50", "time": "5min", "calls": "20", "tokens": "60k"})
    assert errs == [] and lim == Limits(calls=20, tokens=60000, cost=500000, time_ms=300000)
    assert parse_budget({"time": "1.5s"})[0].time_ms == 1500 and parse_budget({"tokens": "2m"})[0].tokens == 2_000_000
    _, errs = parse_budget({"cost": "0.5", "time": "5", "calls": "x", "tokens": "-1"})
    assert [k for k, _ in errs] == ["cost", "time", "calls", "tokens"]
    try:
        strict_limits({"cost": "free"})
    except BudgetConfigError as e:
        assert "dollar amount" in str(e)
    else:
        raise AssertionError("expected BudgetConfigError")


def test_formatting():
    assert fmt_cost(123456) == "$0.1235" and fmt_cost(None) == "n/a"
    assert [fmt_time(x) for x in (500, 1500, 90_000, 300_000, 3_900_000)] == ["500ms", "1.5s", "1m30s", "5m", "1h05m"]
    # the boundary at 60s, and a whole number vs. a fraction both under and at 10s
    assert [fmt_time(x) for x in (5000, 15700, 60_000)] == ["5s", "16s", "1m"]


def test_fmt_value_dispatches_by_dimension():
    assert fmt_value("cost", 1_000_000) == "$1.0000"
    assert fmt_value("time", 90_000) == "1m30s"
    assert fmt_value("calls", 5) == "5"
    assert fmt_value("tokens", 1234) == "1,234"


def test_wait_seconds_converts_each_unit_exactly_and_tolerates_surrounding_space():
    assert wait_seconds(" 30s ") == 30
    assert wait_seconds("2min") == 120
    assert wait_seconds("1h") == 3600
    assert wait_seconds("1d") == 86400
    try:
        wait_seconds("0s")
    except ValueError as e:
        assert "longer than zero" in str(e)
    else:
        raise AssertionError("expected ValueError for a zero-length wait")


def test_time_and_tokens_budgets_reject_trailing_garbage_after_a_valid_prefix():
    lim, errs = parse_budget({"time": "2h"})
    assert errs == [] and lim.time_ms == 7_200_000
    _, errs = parse_budget({"time": "5minX", "tokens": "60kX"})
    assert [k for k, _ in errs] == ["time", "tokens"]


def test_cost_budget_parses_whole_dollars_exactly():
    lim, errs = parse_budget({"cost": "$1"})
    assert errs == [] and lim.cost == 1_000_000


def test_budget_rejects_a_negative_calls_count_and_an_unparseable_key():
    _, errs = parse_budget({"calls": "-5"})
    assert [k for k, _ in errs] == ["calls"] and "whole number" in errs[0][1]
    _, errs = parse_budget({"speed": "fast"})
    assert [k for k, _ in errs] == ["speed"] and "unknown budget key" in errs[0][1]


def test_limits_is_frozen():
    lim = Limits(calls=1)
    try:
        lim.calls = 2
    except FrozenInstanceError:
        pass
    else:
        raise AssertionError("Limits should be frozen: scopes share one across threads")


def test_price_caches_needs_both_a_read_and_a_write_price():
    assert not Price(Decimal(1), Decimal(1)).caches
    assert not Price(Decimal(1), Decimal(1), cache_read=Decimal("0.1")).caches
    assert not Price(Decimal(1), Decimal(1), cache_write=Decimal("2")).caches
    assert Price(Decimal(1), Decimal(1), Decimal("0.1"), Decimal("2")).caches


def test_cost_micro_defaults_to_no_cache_and_never_charges_for_more_cache_than_input():
    p = Price(Decimal(1), Decimal(1), Decimal("0.1"), Decimal("2"))
    assert cost_micro(p, 1000, 10) == cost_micro(p, 1000, 10, cache_read=0, cache_write=0)
    # cache_read + cache_write (15) claims more than the 10 input tokens there are: the plain part floors at 0
    assert cost_micro(p, 10, 0, cache_read=10, cache_write=5) == 11


def test_estimate_input_tokens_is_the_system_and_json_length_over_three():
    assert estimate_input_tokens("x" * 30, []) == 11          # ceil((30 + len("[]")) / 3)


def test_checker_reports_bad_budget_values_and_recursive_flows():
    bad = budgeted({"cost": "0.50", "speed": "fast"})
    codes = sorted(d.code for d in Checker(N.Program(bad)).run())
    assert "E064" in codes and "E060" in codes
    loop = [N.FlowDecl("a", [P("task", "Text")], T("Text"), [N.Return(call("b", "task"))]),
            N.FlowDecl("b", [P("task", "Text")], T("Text"), [N.Return(call("a", "task"))])]
    diags = Checker(N.Program(loop)).run()
    assert sorted(d.code for d in diags) == ["E066", "E066"] and "a" in diags[0].message


# ---------- the meter itself ----------
def test_meter_checks_outermost_scope_first_and_shares_spend_across_scopes():
    m = BudgetMeter({"m": Price(Decimal(1), Decimal(1))})
    with m.scope("outer", Limits(calls=1)) as outer:
        with m.scope("inner", Limits(calls=5)) as inner:
            m.preflight("m", 10, 10)
            m.record("m", 10, 10)
            assert (outer.calls, inner.calls, m.calls) == (1, 1, 1)
            try:
                m.preflight("m", 10, 10)
            except BudgetExceeded as e:
                assert e.label == "outer" and e.depth == 0 and e.dimension == "calls"
            else:
                raise AssertionError("expected the outer scope to trip")


def test_record_defaults_to_zero_duration_and_add_time_only_adds_time():
    m = BudgetMeter({"m": Price(Decimal(1), Decimal(1))})
    with m.scope("s", Limits()) as sc:
        m.record("m", 10, 10)                         # no ms given: time_ms must stay 0
        assert sc.time_ms == 0
        m.add_time(250)
        assert (sc.calls, sc.tokens, sc.cost, sc.time_ms) == (1, 20, 20, 250)


def test_preflight_allows_a_call_that_lands_exactly_on_the_cost_limit():
    m = BudgetMeter({"m": Price(Decimal(1), Decimal(1))})
    with m.scope("s", Limits(cost=10)):
        m.preflight("m", 10, 0)            # worst case is exactly 10: at the limit, not over it


def test_check_after_catches_a_breach_that_preflight_could_not_predict():
    m = BudgetMeter()
    with m.scope("s", Limits(time_ms=100)):
        m.add_time(150)                     # a tool's wall-clock time: no preflight estimate exists for it
        try:
            m.check_after()
        except BudgetExceeded as e:
            assert e.dimension == "time"
        else:
            raise AssertionError("expected check_after to catch the time breach")


def test_meter_cost_needs_a_price_and_tokens_count_the_worst_case_output():
    m = BudgetMeter()
    with m.scope("s", Limits(cost=1000)):
        try:
            m.preflight("unpriced", 1, 1)
        except BudgetConfigError as e:
            assert "ganymede.toml" in str(e)
        else:
            raise AssertionError("expected BudgetConfigError")
    with BudgetMeter().scope("s", Limits(tokens=100)):
        pass
    m2 = BudgetMeter()
    with m2.scope("t", Limits(tokens=100)):
        try:
            m2.preflight("x", 10, 200)                          # 10 in + up to 200 out can't fit in 100
        except BudgetExceeded as e:
            assert e.dimension == "tokens" and "could exceed" in e.message
        else:
            raise AssertionError("expected a breach")


# ---------- enforcement through the interpreter ----------
def test_calls_budget_stops_the_run_before_the_extra_call():
    out, prov, j, _ = run_flow(budgeted({"calls": "2"}), OK_SCRIPT)
    assert out.status == "failed" and out.exit_code == 7 and "calls" in out.message and "flow `build`" in out.message
    assert labels(prov) == ["planner", "coder"]                  # the third call was never made
    assert j.get_step(out.run_id, "2")["status"] == "breach"


def test_a_budget_that_is_big_enough_changes_nothing():
    out, prov, _, _ = run_flow(budgeted({"calls": "3", "tokens": "100k", "time": "5min"}), OK_SCRIPT)
    assert out.status == "done" and labels(prov) == ["planner", "coder", "reviewer"]


def test_tokens_budget_counts_real_usage_and_the_next_calls_worst_case():
    out, prov, _, _ = run_flow(budgeted({"tokens": "5000"}), OK_SCRIPT)     # 1500 used + 4096 worst case > 5000
    assert out.status == "failed" and "tokens" in out.message and labels(prov) == ["planner"]


def test_cost_budget_with_prices_and_the_cost_shows_in_the_trace():
    tracer = Tracer(enabled=False)
    out, prov, j, _ = run_flow(budgeted({"cost": "$0.07"}), OK_SCRIPT, prices=PRICES, tracer=tracer)
    assert out.status == "failed" and "cost" in out.message and labels(prov) == ["planner"]
    assert tracer.cost_micro == PER_CALL
    assert j.get_step(out.run_id, "0")["cost"] == PER_CALL       # the journal keeps each step's cost
    ok_tracer = Tracer(enabled=False)
    done, _, _, _ = run_flow(budgeted({"cost": "$1.00"}), OK_SCRIPT, prices=PRICES, tracer=ok_tracer)
    assert done.status == "done" and ok_tracer.cost_micro == 3 * PER_CALL


def test_cost_budget_without_a_price_is_a_clear_configuration_error():
    out, prov, _, _ = run_flow(budgeted({"cost": "$1.00"}), OK_SCRIPT)
    assert out.status == "error" and "ganymede.toml" in out.message and prov.calls == []


def test_agent_level_budget_limits_its_own_rounds():
    fake_tools.WRITES.clear()
    decls = tool_program()
    decls[4].budget = {"calls": "2"}                             # scribe may make at most 2 model calls
    script = {"scribe": [{"tool_calls": [{"name": "fs.write", "input": {"path": "src/a", "data": "1"}}]},
                         {"tool_calls": [{"name": "fs.write", "input": {"path": "src/b", "data": "2"}}]},
                         {"text": "done"}]}
    out, prov, _, _ = run_flow(decls, script, flow_name="go", args={"topic": "x"})
    assert out.status == "failed" and "agent `scribe`" in out.message
    assert len(prov.calls) == 2 and fake_tools.WRITES == [("src/a", "1"), ("src/b", "2")]


# ---------- on_exceed ----------
def within_body(budget, handler):
    return [N.Within(budget,
                     [N.Let("plan", False, call("planner", "task")), N.Let("diff", False, call("coder", "plan"))],
                     handler),
            N.Return(N.Str("full"))]


def text_flow(body, budget=None):
    f = N.FlowDecl("go", [P("task", "Text")], T("Text"), body, grants=FULL)
    f.budget = budget
    return prelude() + [f]


def test_on_exceed_runs_a_fallback_instead_of_failing():
    decls = text_flow(within_body({"calls": "1"}, [N.Return(N.Str("degraded"))]))
    out, prov, _, _ = run_flow(decls, OK_SCRIPT, flow_name="go")
    assert out.status == "done" and out.result == "degraded" and labels(prov) == ["planner"]


def test_without_on_exceed_the_breach_ends_the_run():
    out, _, _, _ = run_flow(text_flow(within_body({"calls": "1"}, None)), OK_SCRIPT, flow_name="go")
    assert out.status == "failed" and out.exit_code == 7 and "`within` block" in out.message


def test_a_handler_cannot_rescue_an_enclosing_budget():
    decls = text_flow(within_body({"calls": "5"}, [N.Return(N.Str("degraded"))]), budget={"calls": "1"})
    out, _, _, _ = run_flow(decls, OK_SCRIPT, flow_name="go")
    assert out.status == "failed" and "flow `go`" in out.message        # the flow's own limit tripped, not the block's


def test_a_handler_catches_a_budget_that_tripped_inside_a_subflow():
    inner = N.FlowDecl("inner", [P("task", "Text")], T("Text"),
                       [N.Let("a", False, call("planner", "task")), N.Let("b", False, call("coder", "a")),
                        N.Return(N.Str("deep"))], budget={"calls": "1"}, grants=FULL)
    outer = N.FlowDecl("go", [P("task", "Text")], T("Text"),
                       [N.Within({"time": "1h"}, [N.Return(call("inner", "task"))], [N.Return(N.Str("rescued"))])],
                       grants=FULL)
    out, _, _, _ = run_flow(prelude() + [inner, outer], OK_SCRIPT, flow_name="go")
    assert out.status == "done" and out.result == "rescued"


# ---------- replay and resume ----------
def test_a_breach_replays_as_the_same_breach_without_new_calls():
    out, prov, j, chk = run_flow(budgeted({"calls": "2"}), OK_SCRIPT)
    j.set_status(out.run_id, "running")
    again, prov2 = resume(j, out.run_id, chk, {})
    assert again.status == "failed" and again.exit_code == 7 and again.message == out.message
    assert prov2.calls == [] and again.replayed == 2


def test_a_handled_breach_replays_to_the_same_result():
    decls = text_flow(within_body({"calls": "1"}, [N.Return(N.Str("degraded"))]))
    out, _, j, chk = run_flow(decls, OK_SCRIPT, flow_name="go")
    j.set_status(out.run_id, "running")
    again, prov = resume(j, out.run_id, chk, {})
    assert again.status == "done" and again.result == "degraded" and prov.calls == []


def test_spend_from_an_earlier_session_still_counts_after_resume():
    fourth = [N.Let("plan", False, call("planner", "task")), N.Let("diff", False, call("coder", "plan")),
              N.Let("v", False, call("reviewer", "diff")), N.Let("s", False, call("shout", "task")),
              N.Return(N.Str("x"))]
    decls = prelude() + [text_agent("shout"), N.FlowDecl("go", [P("task", "Text")], T("Text"), fourth,
                                                         budget={"calls": "3"}, grants=FULL)]
    out, _, j, chk = run_flow(decls, {"planner": [{"risk": "low"}], "coder": [{"patch": "p"}]}, flow_name="go")
    assert out.status == "error"                                          # reviewer had no scripted answer
    full = dict(OK_SCRIPT, shout=["x"])
    again, prov = resume(j, out.run_id, chk, full)
    assert again.status == "failed" and again.exit_code == 7 and "calls" in again.message
    assert labels(prov) == ["reviewer"]                                  # 2 replayed + reviewer = 3; the 4th is refused


def test_an_interrupted_agents_earlier_rounds_count_against_its_budget():
    fake_tools.WRITES.clear()
    decls = tool_program()
    decls[4].budget = {"calls": "2"}
    script = {"scribe": [{"tool_calls": [{"name": "fs.write", "input": {"path": "src/a", "data": "1"}}]},
                         {"tool_calls": [{"name": "fs.write", "input": {"path": "src/b", "data": "2"}}]},
                         {"text": "done"}]}
    crash = CrashOnSecondCall(script)
    out, _, j, chk = run_flow(decls, script, flow_name="go", args={"topic": "x"}, provider=crash)
    assert out.status == "error" and fake_tools.WRITES == [("src/a", "1")]
    again, prov = resume(j, out.run_id, chk, script)
    # round 1 (checkpointed) + round 2 (live) = 2 calls; round 3 would be the third
    assert again.status == "failed" and "agent `scribe`" in again.message
    assert len(prov.calls) == 1 and fake_tools.WRITES == [("src/a", "1"), ("src/b", "2")]


# ---------- parallel branches share their parent's budget ----------
def test_par_branches_spend_from_the_shared_flow_budget_deterministically():
    decls = par_program()
    decls[-1].budget = {"calls": "2"}                                    # the two branches use it up
    out, prov, j, chk = run_flow(decls, PAR_SCRIPT, flow_name="go", args={"task": "t"})
    assert out.status == "failed" and out.exit_code == 7 and sorted(labels(prov)) == ["shout", "whisper"]
    assert j.get_step(out.run_id, "1")["status"] == "breach"
    j.set_status(out.run_id, "running")
    again, prov2 = resume(j, out.run_id, chk, {})
    assert again.status == "failed" and again.message == out.message and prov2.calls == []


# ---------- the journal records cost ----------
def test_a_steps_cost_is_recorded():
    with Journal(":memory:") as j:
        j.create_run("run_x", "f", {}, "src", None, [])
        j.begin("run_x", "0", "agent", "a", "f", "h", {})
        j.finish("run_x", "0", "ok", cost=42)
        assert j.get_step("run_x", "0")["cost"] == 42


def test_a_breach_is_recorded_with_what_it_had_already_spent():
    with Journal(":memory:") as j:
        j.create_run("run_x", "f", {}, "src", None, [])
        j.begin("run_x", "0", "agent", "a", "f", "h", {})
        j.mark_breach("run_x", "0", {"kind": "tokens"}, 2, 300, 40, 1500, 9)
        s = j.get_step("run_x", "0")
        assert s["status"] == "breach"
        assert (s["rounds"], s["tokens_in"], s["tokens_out"], s["duration_ms"], s["cost"]) == (2, 300, 40, 1500, 9)
        try:                                                 # the spend cannot be left out
            j.mark_breach("run_x", "0", {"kind": "tokens"})
        except TypeError:
            pass
        else:
            raise AssertionError("mark_breach recorded a breach without its spend")


if __name__ == "__main__":
    failed = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print("ok  ", name)
            except BaseException as ex:  # noqa: BLE001
                failed += 1
                print("FAIL", name, "->", repr(ex))
    sys.exit(1 if failed else 0)
