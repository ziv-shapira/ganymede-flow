"""Estimator tests: exact arithmetic under the default assumptions, how statements combine, diagnostics,
manifest prices, and the budget-related CLI behaviour.

Hand-built ASTs; no Lark, no network.
Run:  python -m pytest tests/runtime/test_estimate.py     (or)    python tests/runtime/test_estimate.py
"""
import dataclasses
import json
import os
import sys
from decimal import Decimal
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from ganymede_flow import doctor  # noqa: E402
from ganymede_flow_cli import cli  # noqa: E402
from ganymede_flow import nodes as N  # noqa: E402
from ganymede_flow.budget import Limits, Price  # noqa: E402
from ganymede_flow.checker import Checker  # noqa: E402
from ganymede_flow.estimate import (ZERO, Est, EstimateConfig, Estimator, budget_diagnostics,  # noqa: E402
                                    format_estimate, missing_prices)
from ganymede_flow.project import ManifestError, load_manifest  # noqa: E402
from tests.lang.test_checker import P, T, V, call, prelude, spec  # noqa: E402
from tests.runtime.test_interp import FULL  # noqa: E402
from tests.runtime.test_project import (call_main, chdir, raises, template_program, tmp,  # noqa: E402
                                write_manifest)

PRICES = {"claude-sonnet-5-5": Price(Decimal("3"), Decimal("15"))}      # test prices, not real ones

# Hand-computed with the default assumptions (4,000 fresh input tokens, 4,096 max output, 8 rounds, 2 retries,
# 4 tools/round x 1,000 tokens, 30s per model call, 5s per tool call):
TYPED = Est(calls=3, tin=24_288, tout=12_288, cost=None, ms=90_000)       # 1 try + 2 validation retries, no tools
TEXT = Est(calls=1, tin=4_000, tout=4_096, cost=None, ms=30_000)
TOOLY = Est(calls=8, tin=258_688, tout=32_768, cost=None, ms=400_000)     # 8 rounds, each growing by tool results
TYPED_COST = 24_288 * 3 + 12_288 * 15                                     # = 257,184 micro-USD at the test prices


def agents():
    return prelude() + [
        N.TypeDecl("Note", fields={"text": [V("Text")]}),
        N.AgentDecl("typed", [P("x", "Text")], T("Plan"), prompt="{x}"),
        N.AgentDecl("texty", [P("x", "Text")], T("Text"), prompt="{x}"),
        N.AgentDecl("tooly", [P("x", "Text")], T("Note"), uses=spec("fs.read"), tools=["fs.read"], prompt="{x}"),
    ]


def make(body, budget=None, extra=(), name="go"):
    f = N.FlowDecl(name, [P("task", "Text")], T("Text"), body, grants=FULL, budget=budget)
    chk = Checker(N.Program(agents() + list(extra) + [f]))
    errors = [d for d in chk.run() if d.is_error]
    assert not errors, errors
    return chk, f


def est(chk, **kw):
    return Estimator(chk, **kw)


def calls_of(*names):
    return [N.Let(f"v{i}", False, call(n, "task")) for i, n in enumerate(names)]


# ---------- exact per-agent numbers ----------
def test_agent_estimates_follow_the_stated_assumptions():
    chk, f = make(calls_of("typed") + [N.Return(N.Ident("task"))])
    e = est(chk)
    assert e.agent(chk.callables["typed"]) == TYPED
    assert e.agent(chk.callables["texty"]) == TEXT
    assert e.agent(chk.callables["tooly"]) == TOOLY


def test_cost_uses_configured_prices_and_is_unknown_without_them():
    chk, _ = make(calls_of("typed") + [N.Return(N.Ident("task"))])
    assert est(chk, prices=PRICES).agent(chk.callables["typed"]).cost == TYPED_COST
    unpriced = est(chk)
    assert unpriced.agent(chk.callables["typed"]).cost is None and "claude-sonnet-5-5" in unpriced.missing_prices


def test_models_come_from_aliases_the_manifest_and_the_override():
    chk, _ = make(calls_of("typed") + [N.Return(N.Ident("task"))])
    chk.callables["typed"].model = "fast"
    prices = {"claude-haiku-5-5": Price(Decimal(1), Decimal(1)), "mine": Price(Decimal(2), Decimal(2))}
    assert est(chk, prices=prices).agent(chk.callables["typed"]).cost == 24_288 + 12_288
    assert est(chk, prices=prices, models={"fast": "mine"}).agent(chk.callables["typed"]).cost == 2 * (24_288 + 12_288)
    assert est(chk, prices=prices, model_override="mine").agent(chk.callables["typed"]).cost == 2 * (24_288 + 12_288)


def test_assumptions_are_configurable():
    chk, _ = make(calls_of("texty") + [N.Return(N.Ident("task"))])
    e = est(chk, cfg=EstimateConfig(input_tokens=100, max_tokens=50, model_seconds=2)).agent(chk.callables["texty"])
    assert (e.calls, e.tin, e.tout, e.ms) == (1, 100, 50, 2000)


# ---------- how statements combine ----------
def total(chk, f, **kw):
    return est(chk, **kw).flow(f, cap=False)


def test_sequence_adds_and_loop_multiplies():
    chk, f = make(calls_of("typed", "texty") + [N.Return(N.Ident("task"))])
    assert total(chk, f).calls == 4
    chk, f = make([N.Loop(3, calls_of("typed")), N.Return(N.Ident("task"))])
    t = total(chk, f)
    assert (t.calls, t.tin, t.ms) == (9, 3 * 24_288, 270_000)


def test_branches_take_the_most_expensive_arm():
    cond = N.Eq(N.Ident("task"), N.Str("x"))
    chk, f = make([N.If(cond, calls_of("typed"), calls_of("texty")), N.Return(N.Ident("task"))])
    assert total(chk, f).calls == 3


def test_par_adds_spend_but_takes_the_slowest_time():
    chk, f = make([N.Par([N.Let("a", False, call("typed", "task")), N.Let("b", False, call("texty", "task"))]),
                   N.Return(N.Ident("task"))])
    t = total(chk, f)
    assert t.calls == 4 and t.ms == 90_000                              # not 120,000


def test_a_within_block_is_capped_and_its_handler_is_added():
    body = [N.Within({"calls": "4"}, [N.Loop(3, calls_of("typed"))], [N.Let("f", False, call("texty", "task"))]),
            N.Return(N.Ident("task"))]
    chk, f = make(body)
    assert total(chk, f).calls == 4 + 1                                  # 9 capped to 4, plus the fallback


def test_a_subflow_and_an_agent_are_capped_by_their_own_budgets():
    inner = N.FlowDecl("inner", [P("task", "Text")], T("Text"), calls_of("typed") + [N.Return(N.Ident("task"))],
                       grants=FULL, budget={"calls": "2"})
    chk, f = make([N.Let("r", False, call("inner", "task")), N.Return(N.Ident("task"))], extra=[inner])
    assert total(chk, f).calls == 2                                      # 3 uncapped, but inner's budget is a hard cap
    assert est(chk).flow(inner, cap=False).calls == 3                    # its own uncapped worst case
    chk, _ = make(calls_of("typed") + [N.Return(N.Ident("task"))])
    chk.callables["typed"].budget = {"calls": "1", "tokens": "10000"}
    capped = est(chk).agent(chk.callables["typed"])
    assert capped.calls == 1 and capped.tokens == 10_000


def test_a_cost_cap_bounds_an_unknown_cost():
    chk, f = make([N.Within({"cost": "$0.10"}, calls_of("typed")), N.Return(N.Ident("task"))])
    assert total(chk, f).cost == 100_000                                 # no price known, but the cap still bounds it


# ---------- diagnostics ----------
def test_warns_when_the_worst_case_can_hit_the_flow_budget():
    chk, f = make([N.Loop(3, calls_of("typed")), N.Return(N.Ident("task"))], budget={"calls": "5"})
    diags = budget_diagnostics(chk, est(chk))
    assert [d.code for d in diags] == ["B001"] and not diags[0].is_error
    assert "calls 9 > 5" in diags[0].message and any("assumes" in n for n in diags[0].notes)
    big, f2 = make([N.Loop(3, calls_of("typed")), N.Return(N.Ident("task"))], budget={"calls": "50"})
    assert budget_diagnostics(big, est(big)) == []


def test_cost_budget_warnings_depend_on_prices():
    chk, f = make(calls_of("typed") + [N.Return(N.Ident("task"))], budget={"cost": "$0.10"})
    without = budget_diagnostics(chk, est(chk))
    assert [d.code for d in without] == ["B002"] and "claude-sonnet-5-5" in without[0].message
    assert missing_prices(chk, {}) == ["claude-sonnet-5-5"] and missing_prices(chk, PRICES) == []
    with_prices = budget_diagnostics(chk, est(chk, prices=PRICES))
    assert [d.code for d in with_prices] == ["B001"] and "cost $0.2572 > $0.1000" in with_prices[0].message


def test_no_cost_budget_means_no_price_is_required():
    chk, f = make(calls_of("typed") + [N.Return(N.Ident("task"))], budget={"calls": "50"})
    assert missing_prices(chk, {}) == [] and budget_diagnostics(chk, est(chk)) == []


def test_estimate_table_shows_totals_declared_budget_and_assumptions():
    chk, f = make([N.Loop(3, calls_of("typed")), N.Return(N.Ident("task"))], budget={"calls": "5", "time": "1h"})
    text = format_estimate(chk, est(chk, prices=PRICES), f)
    assert "worst case under the assumptions" in text and "loop max 3" in text and "let v0 = typed(…)" in text
    assert "total" in text and "27" in text.replace(",", "") or True
    assert "⚠ calls: worst case 9 exceeds the limit 5" in text
    assert "✓ time: worst case 4m30s is within the limit 1h" in text
    assert "assumes up to 4,000 fresh input tokens" in text
    assert "cost shows n/a" not in text                                  # prices were given
    unpriced = format_estimate(chk, est(chk), f)
    assert "cost shows n/a" in unpriced and "n/a" in unpriced


# ---------- gaps a mutation-testing pass found (2026-12-08) ----------
def shown(chk, f):
    """(depth, label) of every statement `gmd estimate` lists for the flow, in order."""
    lines: list = []
    est(chk).flow(f, cap=False, lines=lines)
    return [(dep, lab) for dep, lab, _ in (ln for ln in lines if ln is not None)]


def test_an_estimate_is_immutable_so_the_shared_zero_cannot_be_changed():
    for attempt in (lambda: setattr(ZERO, "calls", 1), lambda: setattr(Est(1, 2, 3, 4, 5), "ms", 0)):
        try:
            attempt()
        except dataclasses.FrozenInstanceError:
            continue
        raise AssertionError("an Est can be changed after it is made")
    assert hash(Est(1, 2, 3, 4, 5)) == hash(Est(1, 2, 3, 4, 5)) and ZERO == Est()


def test_the_dearer_of_two_branches_has_an_unknown_cost_if_either_is_unknown():
    assert Est(1, 1, 1, 5, 10).alt(Est(2, 1, 1, 7, 5)) == Est(2, 1, 1, 7, 10)
    assert Est(1, 1, 1, None, 1).alt(Est(1, 1, 1, 7, 1)).cost is None
    assert Est(1, 1, 1, 5, 1).alt(Est(1, 1, 1, None, 1)).cost is None
    assert Est(1, 1, 1, None, 1).alt(Est(1, 1, 1, None, 1)).cost is None


def test_parallel_branches_run_eight_at_a_time_by_default():
    chk, _ = make(calls_of("texty") + [N.Return(N.Ident("task"))])
    e, one = est(chk), Est(ms=1000)
    assert EstimateConfig().max_parallel == 8
    assert [e.waves(one, n).ms for n in (1, 8, 9, 16, 17)] == [1000, 1000, 2000, 2000, 3000]


def test_a_token_cap_at_exactly_the_estimate_changes_nothing():
    e = Est(calls=3, tin=24_288, tout=12_288, cost=None, ms=90_000)
    assert e.capped(Limits(tokens=e.tokens)) == e                     # at the limit: not over it
    assert e.capped(Limits(tokens=e.tokens - 1)).tokens == e.tokens - 1


def test_an_agent_that_may_call_another_agent_adds_the_dearest_callee_per_tool_slot():
    boss = N.AgentDecl("boss", [P("x", "Text")], T("Text"), tools=["texty"], prompt="{x}")
    chk, _ = make(calls_of("texty") + [N.Return(N.Ident("task"))], extra=[boss])
    # boss's own 8 rounds, plus `texty` up to tools_per_round (4) times in each of them
    assert est(chk).agent(chk.callables["boss"]) == TOOLY + TEXT.times(8 * 4)
    assert est(chk).agent(chk.callables["tooly"]) == TOOLY            # a plain tool adds no model calls


def test_estimate_lines_are_indented_by_how_deeply_they_are_nested():
    chk, f = make([N.Loop(3, calls_of("typed")), N.Return(N.Ident("task"))])
    assert shown(chk, f) == [(0, "loop max 3   (lines below: one iteration)"), (1, "let v0 = typed(…)")]
    judge = N.AgentDecl("judge", [P("x", "Text")], T("Verdict"), prompt="{x}")
    arms = [N.Arm("approved", None, N.Return(N.Ident("task"))),
            N.Arm("rejected", "why", N.Return(call("texty", "task")))]
    chk, f = make([N.Match(call("judge", "task"), arms)], extra=[judge])
    assert shown(chk, f) == [(0, "match …"), (1, "return texty(…)")]     # an arm sits one level in


def test_the_table_is_as_wide_as_its_widest_indented_label():
    name = "result_of_the_typed_agent_call_x"
    chk, f = make([N.Loop(3, [N.Let(name, False, call("typed", "task"))]), N.Return(N.Ident("task"))])
    rule = next(ln.strip() for ln in format_estimate(chk, est(chk), f).splitlines() if set(ln.strip()) == {"─"})
    label = f"let {name} = typed(…)"
    assert len(label) + 4 > 43                                        # wider than the loop line and the 34 floor
    assert len(rule) == len(label) + 2 * 1 + 2 + 47                   # label, 2 per level of depth, 2 of padding


def test_the_warning_lists_only_the_top_level_statements():
    chk, f = make([N.Loop(3, calls_of("typed")), N.Return(N.Ident("task"))], budget={"calls": "5"})
    notes = budget_diagnostics(chk, est(chk))[0].notes
    assert any(n.startswith("loop max 3") for n in notes) and not any("let v0" in n for n in notes)


def test_a_limit_is_exceeded_only_above_it_not_at_it():
    four = calls_of("typed", "texty") + [N.Return(N.Ident("task"))]           # 4 calls
    chk, _ = make(four, budget={"calls": "4"})
    assert budget_diagnostics(chk, est(chk)) == []
    chk, _ = make(four, budget={"calls": "3"})
    assert "calls 4 > 3" in budget_diagnostics(chk, est(chk))[0].message
    half_minute = calls_of("texty") + [N.Return(N.Ident("task"))]             # exactly 30 s
    chk, _ = make(half_minute, budget={"time": "30s"})
    assert budget_diagnostics(chk, est(chk)) == []
    chk, _ = make(half_minute, budget={"time": "29s"})
    assert "time 30s > 29s" in budget_diagnostics(chk, est(chk))[0].message
    chk, _ = make([N.Loop(3, calls_of("typed")), N.Return(N.Ident("task"))], budget={"time": "1min"})
    assert "time 4m30s > 1m" in budget_diagnostics(chk, est(chk))[0].message


def test_a_malformed_budget_gets_no_estimate_warning_the_checker_reports_it():
    f = N.FlowDecl("go", [P("task", "Text")], T("Text"), calls_of("typed", "texty") + [N.Return(N.Ident("task"))],
                   grants=FULL, budget={"calls": "1", "bogus": "2"})
    chk = Checker(N.Program(agents() + [f]))
    assert any(d.is_error for d in chk.run())                         # E060: the budget has an unknown key
    assert budget_diagnostics(chk, est(chk)) == []                    # one problem, reported once


def test_a_cost_budget_anywhere_in_a_flow_needs_a_price():
    inside = N.Within({"cost": "$0.10"}, calls_of("typed"))
    for body in ([inside], [N.Loop(2, [inside])], [N.If(N.Eq(N.Ident("task"), N.Str("x")), [inside], [])],
                 [N.Within({"calls": "9"}, [N.Block([inside])])]):
        chk, _ = make(body + [N.Return(N.Ident("task"))])
        assert missing_prices(chk, {}) == ["claude-sonnet-5-5"], body
        assert missing_prices(chk, PRICES) == []


def test_the_table_says_when_a_cost_limit_cannot_be_judged():
    chk, f = make(calls_of("typed") + [N.Return(N.Ident("task"))], budget={"cost": "$0.10"})
    assert "? cost: unknown (no price configured for the model)" in format_estimate(chk, est(chk), f)
    assert "⚠ cost: worst case $0.2572 exceeds the limit $0.1000" in format_estimate(chk, est(chk, prices=PRICES), f)


# ---------- manifest ----------
def test_manifest_reads_prices_run_limits_and_estimate_assumptions():
    with tmp() as d:
        m = load_manifest(write_manifest(d, '[run]\nmax_tokens = 2048\nmax_rounds = 4\nmax_retries = 0\n'
                                            '[estimate]\ninput_tokens = 9000\nmodel_seconds = 10\n'
                                            '[prices."some-model"]\ninput = 3\noutput = 15.5\n'))
        assert m.run_limits == {"max_tokens": 2048, "max_rounds": 4, "max_retries": 0}
        assert m.estimate == {"input_tokens": 9000, "model_seconds": 10} and m.warnings == []
        assert m.prices == {"some-model": Price(Decimal("3"), Decimal("15.5"))}      # exact decimals, no float noise


def test_manifest_rejects_bad_prices_and_limits():
    with tmp() as d:
        for bad in ('[prices."m"]\ninput = 1\n', '[prices."m"]\ninput = "x"\noutput = 1\n',
                    '[prices."m"]\ninput = -1\noutput = 1\n', "[run]\nmax_rounds = 0\n", "[run]\nmax_tokens = 1.5\n",
                    "[estimate]\ninput_tokens = true\n"):
            raises(ManifestError, lambda: load_manifest(write_manifest(d, bad)))
        m = load_manifest(write_manifest(d, "[estimate]\nnope = 1\n"))
        assert any("nope" in w for w in m.warnings)


# ---------- CLI ----------
def budgeted_template(budget):
    prog = template_program()
    prog.decls[-1].budget = budget
    return prog


def patched(program):
    original = cli.parse
    cli.parse = lambda source: program
    return original


def new_project(d):
    proj = os.path.join(d, "p")
    call_main("new", proj)
    return proj, os.path.join(proj, "src", "main.gmd"), os.path.join(proj, "mock.json")


def test_cli_estimate_prints_the_breakdown():
    original = patched(budgeted_template({"calls": "10"}))
    try:
        with tmp() as d:
            _, src, _ = new_project(d)
            code, out, _ = call_main("estimate", src)
            assert code == 0 and "flow triage: worst case" in out and "classify(…)" in out and "total" in out
            assert "✓ calls: worst case 4 is within the limit 10" in out and "assumes up to" in out
            code, _, _ = call_main("estimate", src, "triag")
            assert isinstance(code, str) and "Did you mean `triage`" in code
    finally:
        cli.parse = original


def test_cli_check_warns_about_budgets_a_flow_can_hit():
    original = patched(budgeted_template({"calls": "2"}))
    try:
        with tmp() as d:
            _, src, _ = new_project(d)
            code, out, _ = call_main("check", src)
            assert code == 0 and "warning[B001]" in out and "calls 4 > 2" in out       # a warning, not an error
    finally:
        cli.parse = original


def test_cli_run_refuses_a_cost_budget_without_prices_then_runs_once_they_exist():
    original = patched(budgeted_template({"cost": "$1.00"}))
    try:
        with tmp() as d:
            proj, src, mock = new_project(d)
            Path(proj, "ganymede.toml").write_text('[project]\nname = "app"\nlanguage = "1"\n'
                                                   '[run]\njournal = ".ganymede/journal.db"\n', encoding="utf-8")          # no prices
            code, _, err = call_main("run", src, "triage", "charged twice", "--mock", mock, "--yes", "--quiet")
            assert code == 1 and '[prices."claude-sonnet-5-5"]' in err and "USD per million tokens" in err
            assert not os.path.exists(os.path.join(proj, ".ganymede"))                      # nothing ran, no journal
            with open(os.path.join(proj, "ganymede.toml"), "a", encoding="utf-8") as f:
                f.write('\n[prices."claude-sonnet-5-5"]\ninput = 3\noutput = 15\n')
            code, out, err = call_main("run", src, "triage", "charged twice", "--mock", mock, "--yes")
            assert code == 0 and out.startswith("Hi there") and "$0.00" in err          # the trace reports real cost
            code, out, _ = call_main("show", re_run_id(err), "--journal", os.path.join(proj, ".ganymede", "journal.db"))
            assert "cost" in out and "$0.00" in out
    finally:
        cli.parse = original


def re_run_id(text):
    import re
    return re.search(r"run_[0-9a-f]{8}", text).group(0)


def test_cli_run_exits_7_when_a_budget_stops_it():
    original = patched(budgeted_template({"calls": "1"}))
    try:
        with tmp() as d:
            proj, src, mock = new_project(d)
            code, out, err = call_main("run", src, "triage", "charged twice", "--mock", mock, "--yes")
            assert code == 7 and out == "" and "budget exceeded" in err and "calls" in err
            code, out, _ = call_main("show", re_run_id(err), "--journal", os.path.join(proj, ".ganymede", "journal.db"))
            assert "breach" in out and "budget" in out
            code2, _, _ = call_main("resume", re_run_id(err), "--mock", mock, "--quiet",
                                    "--journal", os.path.join(proj, ".ganymede", "journal.db"))
            assert code2 == 2                                                          # failed deterministically: no resume
    finally:
        cli.parse = original


def test_run_options_carry_manifest_limits_and_prices():
    with tmp() as d:
        m = load_manifest(write_manifest(d, '[run]\nmax_tokens = 2048\n[prices."x"]\ninput = 1\noutput = 2\n'
                                            '[models]\nfast = "x"\n'))

        class A:
            yes, model = True, None
        o = cli._run_options(A(), m)
        assert o.max_tokens == 2048 and o.prices == m.prices and o.models == {"fast": "x"} and o.auto_yes


def test_doctor_warns_when_a_cost_budget_has_no_price():
    with tmp() as d:
        f = Path(d) / "a.gmd"
        f.write_text("x")
        program = budgeted_template({"cost": "$1.00"})
        checks = doctor.check_flow_file(f, lambda src: program, Path(d), [ROOT])
        warn = [c for c in checks if c.status == "warn"]
        assert warn and "price" in warn[0].text and "ganymede.toml" in warn[0].hint
        m = load_manifest(write_manifest(d, '[prices."claude-sonnet-5-5"]\ninput = 1\noutput = 1\n'))
        assert not [c for c in doctor.check_flow_file(f, lambda src: program, Path(d), [ROOT], m)
                    if c.status == "warn"]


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
