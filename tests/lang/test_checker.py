"""Checker tests built from hand-made ASTs, so they run without Lark.

Run:  python -m pytest tests/lang/test_checker.py     (or)    python tests/lang/test_checker.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from ganymede_flow import nodes as N
from ganymede_flow.checker import check, covers

V = N.Variant
Cap = N.Cap


def T(*names):
    return [V(n) for n in names]


def spec(*caps):
    return N.CapSpec([c if isinstance(c, N.Cap) else Cap(c) for c in caps])


def P(name, *types):
    return N.Param(name, T(*types))


def prelude(coder_uses=("fs.read", "fs.write")):
    return [
        N.TypeDecl("Plan", fields={"risk": [V("low"), V("high")]}),
        N.TypeDecl("Diff", fields={"patch": [V("Text")]}),
        N.TypeDecl("Abort", fields={"reason": [V("Text")]}),
        N.TypeDecl("Verdict", variants=[V("approved"), V("rejected", "Text")]),
        N.CapsDecl("readonly", spec("fs.read")),
        N.ToolDecl("fs.read", [P("path", "Text")], T("Text"), spec("fs.read")),
        N.ToolDecl("fs.write", [P("path", "Text"), P("data", "Text")], T("Unit"), spec("fs.write")),
        N.AgentDecl("planner", [P("task", "Text")], T("Plan"),
                    uses=N.CapSpec(set_ref="readonly"), tools=["fs.read"], prompt="plan {task}"),
        N.AgentDecl("coder", [P("plan", "Plan")], T("Diff"),
                    uses=spec(*coder_uses), tools=["fs.read", "fs.write"], prompt="do {plan}"),
        N.AgentDecl("maybe_coder", [P("plan", "Plan")], T("Diff", "Abort"),
                    uses=spec("fs.read", "fs.write"), tools=["fs.read", "fs.write"], prompt="try {plan}"),
        N.AgentDecl("reviewer", [P("d", "Diff")], T("Verdict"),
                    uses=N.CapSpec(set_ref="readonly"), tools=["fs.read"], prompt="review {d}"),
    ]


def codes(diags):
    return sorted(d.code for d in diags)


def call(name, *args):
    return N.Call(name, [N.Ident(a) for a in args])


def good_body():
    return [
        N.Let("plan", False, call("planner", "task")),
        N.Let("diff", False, call("coder", "plan")),
        N.Match(call("reviewer", "diff"), [
            N.Arm("approved", None, N.Return(N.Ident("diff"))),
            N.Arm("rejected", "why", N.Fail(N.Str("rejected"))),
        ]),
        N.Fail(N.Str("unreachable")),
    ]


def flow(grants, body):
    return N.FlowDecl("build", [P("task", "Text")], T("Diff"), body, grants=grants)


def run(grants, body, **kw):
    return check(N.Program(prelude(**kw) + [flow(grants, body)]))


# ---------- capability algebra ----------
def test_covers_names_and_prefixes():
    assert covers(Cap("fs.read"), Cap("fs.read"))
    assert covers(Cap("fs"), Cap("fs.read"))
    assert not covers(Cap("fs.read"), Cap("fs.write"))
    assert not covers(Cap("fs.read"), Cap("fs"))
    assert not covers(Cap("fsx"), Cap("fs.read"))


def test_covers_scopes():
    assert covers(Cap("fs.write"), Cap("fs.write", "/src/a.py"))           # unscoped grant covers all
    assert not covers(Cap("fs.write", "/src/**"), Cap("fs.write"))        # scoped never covers unscoped
    assert covers(Cap("fs.write", "/src/**"), Cap("fs.write", "/src/a/b.py"))
    assert not covers(Cap("fs.write", "/src/**"), Cap("fs.write", "/etc/passwd"))


# ---------- whole-program behaviour ----------
def test_clean_program_has_no_diagnostics():
    assert codes(run(spec("fs.read", "fs.write"), good_body())) == []


def test_E032_agent_exceeds_flow_grants():
    diags = run(spec("fs.read"), good_body())
    assert codes(diags) == ["E032"]
    assert "fs.write" in diags[0].message and "coder" in diags[0].message


def test_E031_tool_exceeds_agent_uses():
    # coder lists fs.write as a tool but only declares fs.read
    diags = run(spec("fs.read", "fs.write"), good_body(), coder_uses=("fs.read",))
    assert "E031" in codes(diags)


def test_capset_expansion():
    body = [N.Let("plan", False, call("planner", "task")), N.Fail(N.Str("x"))]
    assert codes(run(N.CapSpec(set_ref="readonly"), body)) == []


def test_flow_without_grants_denies_everything():
    body = [N.Let("plan", False, call("planner", "task")), N.Fail(N.Str("x"))]
    assert codes(run(None, body)) == ["E032"]


def test_E012_and_E013_on_union_result():
    body = [
        N.Let("plan", False, call("planner", "task")),
        N.Let("diff", False, call("maybe_coder", "plan")),      # Diff | Abort
        N.Match(call("reviewer", "diff"), [                     # passes Diff | Abort to Diff
            N.Arm("approved", None, N.Return(N.Ident("diff"))),
        ]),                                                      # missing `rejected`
    ]
    got = codes(run(spec("fs.read", "fs.write"), body))
    assert "E012" in got and "E013" in got


def test_E015_assign_to_immutable():
    body = [
        N.Let("plan", False, call("planner", "task")),
        N.Assign("plan", call("planner", "task")),
        N.Fail(N.Str("x")),
    ]
    assert "E015" in codes(run(spec("fs.read"), body))


def test_W004_unreachable_comparison():
    body = [
        N.Let("plan", False, call("planner", "task")),
        N.If(N.Eq(N.Ident("plan.risk"), N.Ident("critical")), [N.Fail(N.Str("too risky"))]),
        N.Fail(N.Str("x")),
    ]
    diags = run(spec("fs.read"), body)
    assert codes(diags) == ["W004"]


def test_E050_prompt_unknown_variable():
    decls = prelude()
    decls.append(N.AgentDecl("bad", [P("x", "Text")], T("Text"), prompt="hi {y}"))
    assert "E050" in codes(check(N.Program(decls)))


def test_W001_unused_capability():
    decls = prelude()
    decls.append(N.AgentDecl("greedy", [P("x", "Text")], T("Text"),
                             uses=spec("fs.read", "fs.write"), tools=["fs.read"], prompt="{x}"))
    got = check(N.Program(decls))
    assert [d.code for d in got] == ["W001"] and not got[0].is_error


# ---------- scope semantics: tools declare kinds, grants carry scopes ----------
def test_scoped_agent_grant_over_unscoped_tool_need_is_fine():
    """The old design flagged this as E031; scopes narrow *use* of a tool, not the tool itself."""
    decls = prelude(coder_uses=("fs.read",))
    decls = [d for d in decls if getattr(d, "name", "") != "coder"]
    decls.append(N.AgentDecl("coder", [P("plan", "Plan")], T("Diff"),
                             uses=spec(Cap("fs.read"), Cap("fs.write", "src/api/**")),
                             tools=["fs.read", "fs.write"], prompt="do {plan}"))
    got = check(N.Program(decls))
    assert "E031" not in codes(got)


def test_flow_scope_must_contain_agent_scope():
    decls = [d for d in prelude() if getattr(d, "name", "") != "coder"]
    decls.append(N.AgentDecl("coder", [P("plan", "Plan")], T("Diff"),
                             uses=spec(Cap("fs.read"), Cap("fs.write", "src/**")),
                             tools=["fs.read", "fs.write"], prompt="do {plan}"))
    narrow = spec(Cap("fs.read"), Cap("fs.write", "src/api/**"))      # narrower than the agent: not enough
    decls.append(flow(narrow, good_body()))
    assert "E032" in codes(check(N.Program(decls)))
    decls[-1] = flow(spec(Cap("fs.read"), Cap("fs.write", "src/**")), good_body())   # equal scope: fine
    assert "E032" not in codes(check(N.Program(decls)))


def test_E062_scope_on_a_tool_need():
    decls = prelude() + [N.ToolDecl("fs.zap", [P("path", "Text")], T("Unit"),
                                    spec(Cap("fs.write", "src/**")))]
    assert "E062" in codes(check(N.Program(decls)))


def test_E063_scoped_grant_on_tool_without_path_param():
    decls = prelude() + [
        N.ToolDecl("db.put", [P("row", "Text")], T("Unit"), spec("db.write")),
        N.AgentDecl("writer", [P("x", "Text")], T("Unit"),
                    uses=spec(Cap("db.write", "orders/*")), tools=["db.put"], prompt="{x}"),
    ]
    got = check(N.Program(decls))
    assert "E063" in codes(got) and "E031" not in codes(got)


def test_net_and_shell_scopes_need_no_path_param():
    # The workers check these against the hosts a tool reaches and the programs it starts, not its arguments
    decls = prelude() + [
        N.ToolDecl("net.post", [P("url", "Text")], T("Unit"), spec("net.post")),
        N.ToolDecl("git.log", [P("n", "Int")], T("Text"), spec("shell")),
        N.AgentDecl("worker", [P("x", "Text")], T("Unit"),
                    uses=spec(Cap("net.post", "api.example.com"), Cap("shell", "git")),
                    tools=["net.post", "git.log"], prompt="{x}"),
    ]
    assert "E063" not in codes(check(N.Program(decls)))


def test_covers_kind_ignores_scope():
    from ganymede_flow.checker import covers_kind
    assert covers_kind(Cap("fs.write", "src/**"), Cap("fs.write"))
    assert not covers_kind(Cap("fs.read"), Cap("fs.write"))


if __name__ == "__main__":
    failed = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print("ok  ", name)
            except Exception as e:  # noqa: BLE001
                failed += 1
                print("FAIL", name, "->", repr(e))
    sys.exit(1 if failed else 0)
