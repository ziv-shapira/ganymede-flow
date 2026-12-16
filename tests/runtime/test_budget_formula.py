"""Budgets that grow with input size (P-14 step 2): `within { calls: 1 + 2 * len(tickets) }` on a flow is
checked (E103), compared with the symbolic worst case (B001), and becomes a number when the run starts.

Run:  python -m pytest tests/runtime/test_budget_formula.py
"""
import os
import sys
from decimal import Decimal

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
pytest.importorskip("lark")

from ganymede_flow.budget import (FormulaError, Limits, Price, formula_terms, parse_budget,  # noqa: E402
                                  strict_limits)
from ganymede_flow.checker import Checker  # noqa: E402
from ganymede_flow.errors import BudgetConfigError  # noqa: E402
from ganymede_flow.estimate import Estimator, budget_diagnostics, format_estimate  # noqa: E402
from ganymede_flow.parser import parse  # noqa: E402
from tests.runtime.test_budget import labels, run_flow  # noqa: E402

PRICES = {"claude-sonnet-5-5": Price(Decimal("3"), Decimal("15"))}      # test prices, not real ones

AGENTS = '''
type Ticket = { title: Text }
agent one(t: Ticket) -> Text { "{t.title}" }
'''

TWO_PER_TICKET = ('{\n  for t in tickets max 20 { let a = one(t)\n  let b = one(t) }\n'
                  '  return one({title: "done"}) }')          # calls: 1 + 2·n


def program(budget, body=TWO_PER_TICKET, params="tickets: [Ticket] max 20, name: Text"):
    return AGENTS + f"flow f({params}) -> Text within {{ {budget} }} {body}"


def diags(src, prices=None):
    chk = Checker(parse(src))
    found = chk.run()
    if any(d.is_error for d in found):
        return chk, found
    return chk, found + budget_diagnostics(chk, Estimator(chk, prices=prices))


def codes(src, prices=None):
    return [d.code for d in diags(src, prices)[1]]


# ---------------------------------------------------------------- parsing
def test_a_budget_formula_is_kept_as_text_in_its_own_spelling():
    f = parse(program("calls: 1 + 2 * len(tickets), cost: $0.01 + $0.02*list.len(tickets)")).decls[-1]
    assert f.budget == {"calls": "1 + 2 * len(tickets)", "cost": "$0.01 + $0.02 * list.len(tickets)"}


def test_formula_terms_are_keyed_by_sorted_sizes_in_the_keys_unit():
    assert formula_terms("calls", "1 + 2 * len(t) + len(t)") == {(): 1, ("t",): 3}
    assert formula_terms("cost", "$0.01 + $0.02 * len(b) * len(a)") == {(): 10_000, ("a", "b"): 20_000}
    assert formula_terms("tokens", "4k * len(t)") == {("t",): 4_000}
    with pytest.raises(FormulaError):
        formula_terms("calls", "2 * 3 * len(t)")
    with pytest.raises(FormulaError):
        formula_terms("calls", "size(t)")
    with pytest.raises(ValueError):
        formula_terms("cost", "len(t)")                     # a cost needs its dollar amount


def test_a_formula_has_a_number_only_once_the_sizes_are_known():
    budget = {"calls": "1 + 2 * len(tickets)", "cost": "$0.50"}
    assert parse_budget(budget)[0] == Limits(cost=500_000)               # left out: no cap for an estimate
    assert parse_budget(budget, {"tickets": 3})[0] == Limits(calls=7, cost=500_000)
    assert strict_limits(budget, {"tickets": 0}).calls == 1
    with pytest.raises(BudgetConfigError):
        strict_limits(budget)                                            # never run without the sizes
    assert parse_budget({"calls": "2 + 3"})[0].calls == 5                # no `len`: just a number


# ---------------------------------------------------------------- checking (E103, E064)
@pytest.mark.parametrize("budget, code", [
    ("calls: 1 + 2 * len(tickets)", None),
    ("calls: len(tickets) * len(tickets)", None),
    ("calls: len(nope)", "E103"),                            # not a parameter
    ("calls: len(name)", "E103"),                            # not a list
    ("calls: len(owners)", "E103"),                          # a list with no `max`: the caller could raise it
    ("calls: size(tickets)", "E103"),                        # only `len`
    ("calls: 2 * 3 * len(tickets)", "E103"),                 # two numbers in one term
    ("time: 2s * len(tickets)", "E103"),                     # time stays a duration
    ("cost: 2 * len(tickets)", "E064"),                      # a malformed number in a formula
])
def test_the_checker_accepts_a_formula_only_in_its_shape(budget, code):
    found = [c for c in codes(program(budget, params="tickets: [Ticket] max 20, name: Text, owners: [Text]"))
             if c.startswith("E")]
    assert found == ([code] if code else [])


def test_an_optional_list_has_no_length():
    assert "E103" in codes(program("calls: len(tickets)", params="tickets: [Ticket]?"))


def test_only_a_flows_own_budget_may_grow_with_input_size():
    agent = AGENTS + 'agent a(ts: [Ticket]) -> Text within { calls: len(ts) } { "x" }\n'
    assert "E103" in codes(agent)
    block = AGENTS + ('flow f(tickets: [Ticket]) -> Text {\n  within { calls: len(tickets) } { let a = one(tickets[0]) }\n'
                      '  return "x" }')
    assert "E103" in codes(block)


# ---------------------------------------------------------------- the symbolic comparison (B001)
def test_a_budget_whose_every_coefficient_covers_the_estimates_fits_for_every_input():
    src = program("calls: 1 + 2 * len(tickets)")
    assert codes(src) == []
    chk = Checker(parse(src))
    chk.run()
    out = format_estimate(chk, Estimator(chk), chk.callables["f"])
    assert "✓ calls: worst case 1 + 2·n is within the limit 1 + 2·n for every input" in out


def test_b001_names_the_sizes_where_the_worst_case_crosses_the_budget():
    chk, found = diags(program("calls: 9 + len(tickets)"))           # 1 + 2n > 9 + n when n > 8
    b001 = [d for d in found if d.code == "B001"]
    assert len(b001) == 1
    assert "calls 1 + 2·len(tickets) > 9 + len(tickets) when len(tickets) > 8" in b001[0].message
    out = format_estimate(chk, Estimator(chk), chk.callables["f"])
    assert "⚠ calls: worst case 1 + 2·n exceeds the limit 9 + n when len(tickets) > 8" in out


def test_a_bigger_coefficient_that_only_crosses_past_the_loops_max_is_not_b001():
    # 1 + 2n <= 30 + n for every n up to 20: a longer list fails the run before its loop starts
    src = program("calls: 30 + len(tickets)")
    assert codes(src) == []
    chk = Checker(parse(src))
    chk.run()
    out = format_estimate(chk, Estimator(chk), chk.callables["f"])
    assert "for every input up to each loop's `max`" in out


def test_a_budget_too_small_for_small_inputs_says_so():
    found = diags(program("calls: 2 * len(tickets)"))[1]          # 1 + 2n > 2n for every n
    assert any(d.code == "B001" and "whatever len(tickets) is" in d.message for d in found)
    found = diags(program("calls: 5 * len(tickets)"))[1]          # 1 + 2n > 5n only when n = 0
    assert any(d.code == "B001" and "when len(tickets) < 1" in d.message for d in found)


def test_cost_and_tokens_formulas_are_compared_too():
    per_call = 4_000 * 3 + 4_096 * 15                              # micro-USD at the test prices
    roomy = f"${(3 * per_call) / 1e6:.6f} + ${(3 * per_call) / 1e6:.6f} * len(tickets)"
    assert codes(program(f"cost: {roomy}, tokens: 30k + 30k * len(tickets)"), PRICES) == []
    found = diags(program("cost: $0.01 + $0.01 * len(tickets)"), PRICES)[1]
    assert any(d.code == "B001" and "cost $" in d.message for d in found)


def test_a_flow_that_does_not_grow_is_compared_with_the_budget_at_empty_lists():
    body = '{ return one({title: "x"}) }'                           # 1 call, whatever the input
    assert codes(program("calls: 1 + len(tickets)", body=body)) == []
    found = diags(program("calls: 2 * len(tickets)", body=body))[1]
    assert any(d.code == "B001" and "when tickets is empty" in d.message for d in found)


def test_two_sizes_name_the_first_point_over_the_budget():
    body = ('{\n  for t in tickets max 5 { for o in owners max 4 { let s = one(t) } }\n  return "x" }')
    src = AGENTS + (f"flow f(tickets: [Ticket] max 5, owners: [Text] max 4) -> Text within "
                    f"{{ calls: 3 * len(tickets) }} {body}")
    found = diags(src)[1]
    assert any(d.code == "B001" and "when len(tickets) = 1 and len(owners) = 4" in d.message for d in found)
    src = AGENTS + (f"flow f(tickets: [Ticket] max 5, owners: [Text] max 4) -> Text within "
                    f"{{ calls: len(tickets) * len(owners) }} {body}")
    assert diags(src)[1] == []


# ---------------------------------------------------------------- at run time
def run(budget, n, params="tickets: [Ticket] max 20"):
    decls = parse(program(budget, params=params)).decls
    tickets = [{"title": f"t{i}"} for i in range(n)]
    return run_flow(decls, {"one": ["ok"] * (2 * n + 1)}, flow_name="f", args={"tickets": tickets})


def test_the_limit_is_computed_from_the_argument_lengths_before_the_first_call():
    out, prov, _, _ = run("calls: 1 + 2 * len(tickets)", 3)        # 7 calls allowed, 7 needed
    assert out.status == "done" and len(labels(prov)) == 7
    out, prov, _, _ = run("calls: 2 * len(tickets)", 3)            # 6 allowed: the last call never starts
    assert out.status == "failed" and "calls" in out.message and len(labels(prov)) == 6
    out, prov, _, _ = run("calls: 2 * len(tickets)", 0)            # 0 allowed: not even the first
    assert out.status == "failed" and labels(prov) == []


ONE_PER_TICKET = '{\n  for t in tickets max 10 { let a = one(t) }\n  return "x" }'


def test_a_longer_list_than_the_parameters_max_cannot_raise_the_budget():
    # called past whatever checked the arguments: the length still counts at most the parameter's `max`
    decls = parse(program("calls: len(tickets)", body=ONE_PER_TICKET, params="tickets: [Ticket] max 2")).decls
    tickets = [{"title": f"t{i}"} for i in range(3)]
    out, prov, _, _ = run_flow(decls, {"one": ["ok"] * 3}, flow_name="f", args={"tickets": tickets})
    assert out.status == "failed" and "calls" in out.message and len(labels(prov)) == 2


def test_a_parameter_max_below_the_loops_is_where_the_check_says_it_crosses():
    src = program("calls: len(tickets)", body=ONE_PER_TICKET, params="tickets: [Ticket] max 2")
    found = diags(src)[1]
    assert any(d.code == "B001" and "when len(tickets) > 2" in d.message for d in found)
    assert diags(program("calls: len(tickets)", body=ONE_PER_TICKET, params="tickets: [Ticket] max 10"))[1] == []
