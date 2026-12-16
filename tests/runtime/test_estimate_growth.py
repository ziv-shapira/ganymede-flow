"""The worst case as a function of input size (P-14 step 1): loops over a flow's list parameters count `n`
instead of their `max`, and `gmd estimate` shows the formula.

Run:  python -m pytest tests/runtime/test_estimate_growth.py
"""
import os
import sys
from decimal import Decimal

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
pytest.importorskip("lark")

from ganymede_flow.budget import Price  # noqa: E402
from ganymede_flow.checker import Checker  # noqa: E402
from ganymede_flow.estimate import Est, Estimator, Poly, format_estimate  # noqa: E402
from ganymede_flow.parser import parse  # noqa: E402

PRICES = {"claude-sonnet-5-5": Price(Decimal("3"), Decimal("15"))}      # test prices, not real ones

AGENTS = '''
type Ticket = { title: Text }
agent one(t: Ticket) -> Text { "{t.title}" }
agent other(x: Text) -> Text { "{x}" }
'''


def checked(src):
    chk = Checker(parse(AGENTS + src))
    assert [d for d in chk.run() if d.is_error] == []
    return chk


def growth(src, flow="f", **kw):
    chk = checked(src)
    return Estimator(chk, **kw).growth(chk.callables[flow])


def test_a_loop_over_a_parameter_grows_linearly_and_matches_the_total_at_its_max():
    chk = checked('flow f(tickets: [Ticket]) -> Text {\n'
                  '  for t in tickets max 20 { let a = one(t)\n let b = one(t) }\n'
                  '  return other("done") }')
    est = Estimator(chk)
    g = est.growth(chk.callables["f"])
    assert g.formula(g.est.calls) == "1 + 2·n"
    assert g.big_o() == "O(n)"
    assert g.legend() == "n = len(tickets) ≤ 20"
    assert g.est.calls.at({"tickets": 20}) == est.flow(chk.callables["f"], cap=False).calls == 41


def test_nested_loops_over_two_parameters_multiply_and_take_letters_in_parameter_order():
    g = growth('flow f(owners: [Text], tickets: [Ticket]) -> Text {\n'
               '  for t in tickets max 20 { for o in owners max 5 { let s = other(o) } }\n'
               '  return "x" }')
    assert g.legend() == "n = len(owners) ≤ 5, m = len(tickets) ≤ 20"
    assert g.formula(g.est.calls) == "n·m"
    assert g.big_o() == "O(n·m)"


def test_walking_the_same_list_twice_nested_is_quadratic():
    g = growth('flow f(xs: [Text]) -> Text {\n'
               '  for a in xs max 10 { for b in xs max 10 { let s = other(b) } }\n  return "x" }')
    assert g.formula(g.est.calls) == "n²"
    assert g.big_o() == "O(n²)"


def test_par_for_counts_n_items_and_cost_is_a_formula_with_prices():
    g = growth('flow f(tickets: [Ticket]) -> [Text] {\n'
               '  let r = par for t in tickets max 20 { one(t) }\n  return r }', prices=PRICES)
    per_call = 4_000 * 3 + 4_096 * 15                                   # micro-USD at the test prices
    assert g.est.calls == Poly.size("tickets")
    assert g.est.cost == Poly({("tickets",): per_call})


def test_a_flow_that_does_not_walk_its_inputs_has_no_growth():
    assert growth('flow f(tickets: [Ticket]) -> Text {\n'
                  '  for t in [one({title: "a"})] max 4 { let s = other("x") }\n  loop max 3 { let s = other("y") }\n'
                  '  return "x" }') is None


def test_a_list_that_is_not_a_parameter_keeps_its_max():
    g = growth('flow f(tickets: [Ticket]) -> Text {\n'
               '  let names = ["a", "b"]\n  for n in names max 7 { let s = other(n) }\n'
               '  for t in tickets max 3 { let s = one(t) }\n  return "x" }')
    assert g.formula(g.est.calls) == "7 + n"


def test_a_parameter_bound_again_by_let_no_longer_counts_as_its_size():
    assert growth('flow f(tickets: [Ticket]) -> Text {\n'
                  '  let tickets = [{title: "a"}]\n  for t in tickets max 9 { let s = one(t) }\n'
                  '  return "x" }') is None


def test_a_sub_flow_walking_a_passed_list_grows_with_the_callers_size():
    g = growth('flow each(items: [Ticket]) -> Text { for t in items max 20 { let s = one(t) }\n return "x" }\n'
               'flow f(tickets: [Ticket]) -> Text { let a = each(tickets)\n let b = each([{title: "a"}])\n'
               '  return "x" }')
    assert g.formula(g.est.calls) == "20 + n"
    assert g.legend() == "n = len(tickets) ≤ 20"


def test_a_budget_inside_the_flow_caps_the_formula():
    g = growth('flow f(tickets: [Ticket]) -> Text {\n'
               '  within { calls: 10 } { for t in tickets max 20 { let s = one(t) } }\n  return "x" }')
    assert g.formula(g.est.calls) == "min(n, 10)"
    assert g.est.calls.at({"tickets": 4}) == 4


def test_the_estimate_output_shows_the_formula_only_for_flows_that_grow():
    chk = checked('flow f(tickets: [Ticket]) -> Text { for t in tickets max 20 { let s = one(t) }\n return "x" }\n'
                  'flow g(x: Text) -> Text { return other(x) }')
    est = Estimator(chk, prices=PRICES)
    out = format_estimate(chk, est, chk.callables["f"])
    assert "grows with input size (n = len(tickets) ≤ 20):" in out
    assert "    calls   n\n" in out and "    growth  O(n)" in out
    assert "grows with input size" not in format_estimate(chk, est, chk.callables["g"])


def test_numbers_without_sizes_are_unchanged():
    chk = checked('flow f(tickets: [Ticket]) -> Text { for t in tickets max 20 { let s = one(t) }\n return "x" }')
    assert Estimator(chk).flow(chk.callables["f"], cap=False) == Est(calls=20, tin=80_000, tout=81_920, cost=None,
                                                                     ms=600_000)
