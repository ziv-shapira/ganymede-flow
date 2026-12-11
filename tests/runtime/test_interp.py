"""Interpreter tests: hand-built ASTs + MockProvider, so no Lark and no network needed.

Run:  python -m pytest tests/runtime/test_interp.py     (or)    python tests/runtime/test_interp.py
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from ganymede_flow import nodes as N  # noqa: E402
from ganymede_flow.checker import Checker  # noqa: E402
from ganymede_flow.effects import LiveEffects  # noqa: E402
from ganymede_flow.errors import FlowFail, ValidationFailure  # noqa: E402
from ganymede_flow.interp import Interpreter  # noqa: E402
from ganymede_flow.providers import MockProvider  # noqa: E402
from ganymede_flow.trace import Tracer  # noqa: E402
from ganymede_flow.typeops import TypeEnv, ValidationError  # noqa: E402
from ganymede_flow.values import Variant  # noqa: E402
from tests import fake_tools  # noqa: E402
from tests.lang.test_checker import P, T, V, call, flow, good_body, prelude, spec  # noqa: E402

Cap = N.Cap


def raises(exc, fn):
    try:
        fn()
    except exc as e:
        return e
    raise AssertionError(f"expected {exc.__name__}")


def run(decls, script, flow_name="build", args=None, **kw):
    prog = N.Program(decls)
    chk = Checker(prog)
    errors = [d for d in chk.run() if d.is_error]
    assert not errors, errors
    prov = MockProvider(script)
    tracer = Tracer(enabled=False)
    kw.setdefault("interactive", False)
    fx = LiveEffects(chk, prov, tracer, **kw)
    result = Interpreter(chk, fx, tracer).run_flow(chk.callables[flow_name], args or {"task": "t"})
    return result, prov


FULL = spec("fs.read", "fs.write")
OK_SCRIPT = {"planner": [{"risk": "low"}], "coder": [{"patch": "p"}], "reviewer": [{"variant": "approved"}]}


def labels(prov):
    return [c["label"] for c in prov.calls]


# ---------- control flow ----------
def test_happy_path_returns_validated_record():
    result, prov = run(prelude() + [flow(FULL, good_body())], OK_SCRIPT)
    assert result == {"patch": "p"}
    assert labels(prov) == ["planner", "coder", "reviewer"]


def test_prompt_is_interpolated_and_schema_sent():
    _, prov = run(prelude() + [flow(FULL, good_body())], OK_SCRIPT)
    assert prov.calls[0]["messages"][0]["content"] == "plan t"
    assert "JSON Schema" in prov.calls[0]["system"]
    assert prov.calls[0]["model"] == "claude-sonnet-5-5" or os.environ.get("GANYMEDE_MODEL_DEFAULT")


def replan_agent():
    return N.AgentDecl("replan", [P("plan", "Plan"), P("why", "Text")], T("Plan"),
                       uses=N.CapSpec(set_ref="readonly"), tools=["fs.read"], prompt="fix {plan} because {why}")


def loop_body():
    return [
        N.Let("plan", True, call("planner", "task")),
        N.Loop(3, [
            N.Let("diff", False, call("coder", "plan")),
            N.Match(call("reviewer", "diff"), [
                N.Arm("approved", None, N.Return(N.Ident("diff"))),
                N.Arm("rejected", "why", N.Assign("plan", N.Call("replan", [N.Ident("plan"), N.Ident("why")]))),
            ]),
        ]),
        N.Fail(N.Str("review loop exhausted")),
    ]


def test_loop_rejects_then_approves_and_payload_reaches_next_agent():
    script = dict(OK_SCRIPT,
                  coder=[{"patch": "v1"}, {"patch": "v2"}],
                  reviewer=[{"variant": "rejected", "value": "needs tests"}, {"variant": "approved"}],
                  replan=[{"risk": "low"}])
    result, prov = run(prelude() + [replan_agent(), flow(FULL, loop_body())], script)
    assert result == {"patch": "v2"}
    assert labels(prov) == ["planner", "coder", "reviewer", "replan", "coder", "reviewer"]
    assert "needs tests" in prov.calls[3]["messages"][0]["content"]


def test_loop_exhaustion_reaches_fail():
    script = dict(OK_SCRIPT, reviewer=[{"variant": "rejected", "value": "no"}], replan=[{"risk": "low"}])
    e = raises(FlowFail, lambda: run(prelude() + [replan_agent(), flow(FULL, loop_body())], script))
    assert e.message == "review loop exhausted"


# ---------- validation and retries ----------
def test_invalid_output_is_retried_with_the_error_fed_back():
    script = dict(OK_SCRIPT, coder=["this is not json", {"patch": "ok"}])
    result, prov = run(prelude() + [flow(FULL, good_body())], script)
    assert result == {"patch": "ok"}
    coder_calls = [c for c in prov.calls if c["label"] == "coder"]
    assert len(coder_calls) == 2
    assert "invalid" in coder_calls[1]["messages"][-1]["content"]


def test_validation_failure_after_retries_exhausted():
    script = dict(OK_SCRIPT, coder=["garbage"])
    e = raises(ValidationFailure, lambda: run(prelude() + [flow(FULL, good_body())], script, max_retries=2))
    assert e.agent == "coder"


class CutOff(MockProvider):
    """A model that stops at max_tokens on any reply that never closes: the provider reports why it stopped."""

    def complete(self, **kw):
        turn = super().complete(**kw)
        if turn.text.startswith("{") and not turn.text.endswith("}"):
            turn.stop_reason = "max_tokens"
        return turn


def run_cut_off(script, **kw):
    chk = Checker(N.Program(prelude() + [flow(FULL, good_body())]))
    assert not [d for d in chk.run() if d.is_error]
    prov = CutOff(script)
    fx = LiveEffects(chk, prov, Tracer(enabled=False), interactive=False, **kw)
    return (lambda: Interpreter(chk, fx, Tracer(enabled=False)).run_flow(chk.callables["build"], {"task": "t"})), prov


def test_a_reply_cut_off_at_max_tokens_is_fed_back_as_cut_off():
    go, prov = run_cut_off(dict(OK_SCRIPT, coder=['{"patch": "xxxxxxxx', {"patch": "ok"}]))
    assert go() == {"patch": "ok"}
    feedback = [c for c in prov.calls if c["label"] == "coder"][1]["messages"][-1]["content"]
    assert "cut off at max_tokens (4096)" in feedback and "Expecting value" not in feedback


def test_a_reply_cut_off_every_time_fails_saying_so():
    go, _ = run_cut_off(dict(OK_SCRIPT, coder=['{"patch": "xxxxxxxx']), max_tokens=800, max_retries=1)
    e = raises(ValidationFailure, go)
    assert "cut off at max_tokens (800)" in str(e) and e.output == '{"patch": "xxxxxxxx'


def test_a_reply_that_ended_keeps_its_own_error():
    go, prov = run_cut_off(dict(OK_SCRIPT, coder=['{"patch": 1}', {"patch": "ok"}]))   # complete, wrong type
    assert go() == {"patch": "ok"}
    feedback = [c for c in prov.calls if c["label"] == "coder"][1]["messages"][-1]["content"]
    assert "cut off" not in feedback and "invalid" in feedback


def test_wrong_shape_is_rejected_then_fenced_json_accepted():
    script = dict(OK_SCRIPT, coder=[{"wrong": 1}, "```json\n{\"patch\": \"x\"}\n```"])
    result, _ = run(prelude() + [flow(FULL, good_body())], script)
    assert result == {"patch": "x"}


def test_text_agent_returns_raw_text():
    decls = prelude() + [
        N.AgentDecl("shout", [P("x", "Text")], T("Text"), prompt="say {x}"),
        N.FlowDecl("go", [P("task", "Text")], T("Text"), [N.Return(call("shout", "task"))]),
    ]
    result, prov = run(decls, {"shout": ["  HELLO \n"]}, flow_name="go")
    assert result == "HELLO"
    assert "JSON Schema" not in prov.calls[0]["system"]


# ---------- human approval ----------
def approval_flow(script_risk):
    body = [
        N.Let("plan", False, call("planner", "task")),
        N.If(N.Eq(N.Ident("plan.risk"), N.Ident("high")), [N.ExprStmt(N.Call("human.approve", [N.Ident("plan")]))]),
        N.Let("diff", False, call("coder", "plan")),
        N.Return(N.Ident("diff")),
    ]
    return prelude() + [flow(FULL, body)], dict(OK_SCRIPT, planner=[{"risk": script_risk}])


def test_low_risk_skips_approval():
    decls, script = approval_flow("low")
    assert run(decls, script)[0] == {"patch": "p"}          # non-interactive, no --yes: would fail if asked


def test_high_risk_needs_approval():
    decls, script = approval_flow("high")
    assert run(decls, script, auto_yes=True)[0] == {"patch": "p"}
    raises(FlowFail, lambda: run(decls, script))             # non-interactive without --yes
    raises(FlowFail, lambda: run(decls, script, interactive=True, input_fn=lambda _: "n"))
    assert run(decls, script, interactive=True, input_fn=lambda _: "y")[0] == {"patch": "p"}


# ---------- tools and runtime capability enforcement ----------
def tool_program():
    src = Cap("fs.write", "src/**")
    return [
        N.TypeDecl("Note", fields={"text": [V("Text")]}),
        # tools declare only the kind of authority; scopes live on the grants below
        N.ToolDecl("fs.write", [P("path", "Text"), P("data", "Text")], T("Unit"), spec("fs.write"),
                   host_target="tests.fake_tools:write"),
        N.ToolDecl("fs.read", [P("path", "Text")], T("Text"), spec("fs.read"),
                   host_target="tests.fake_tools:read"),
        N.ToolDecl("fs.delete", [P("path", "Text")], T("Unit"), spec("fs.delete"),
                   host_target="tests.fake_tools:delete"),
        N.AgentDecl("scribe", [P("topic", "Text")], T("Note"), uses=spec(src, "fs.read"),
                    tools=["fs.write", "fs.read"], prompt="write about {topic}"),
        N.FlowDecl("go", [P("topic", "Text")], T("Note"), [N.Return(call("scribe", "topic"))],
                   grants=spec(src, "fs.read")),
    ]


def tool_run(first_turn):
    fake_tools.WRITES.clear()
    fake_tools.DELETES.clear()
    return run(tool_program(), {"scribe": [{"tool_calls": first_turn}, {"text": "done"}]},
               flow_name="go", args={"topic": "x"}, base_dirs=[ROOT])


def tool_results(prov):
    return prov.calls[1]["messages"][-1]["content"]


def test_tool_loop_executes_tools_and_feeds_results_back():
    result, prov = tool_run([{"name": "fs.write", "input": {"path": "src/a.txt", "data": "hi"}},
                             {"name": "fs.read", "input": {"path": "src/a.txt"}}])
    assert result == {"text": "done"}
    assert fake_tools.WRITES == [("src/a.txt", "hi")]
    blocks = tool_results(prov)
    assert [b["type"] for b in blocks] == ["tool_result", "tool_result"]
    assert blocks[1]["content"] == "contents of src/a.txt"
    assert not any(b.get("is_error") for b in blocks)


def test_scope_violation_is_blocked_at_runtime():
    _, prov = tool_run([{"name": "fs.write", "input": {"path": "/etc/passwd", "data": "x"}}])
    assert fake_tools.WRITES == []
    assert tool_results(prov)[0]["is_error"]


def test_path_traversal_is_blocked():
    _, prov = tool_run([{"name": "fs.write", "input": {"path": "src/../secrets", "data": "x"}}])
    assert fake_tools.WRITES == [] and tool_results(prov)[0]["is_error"]


def test_tool_not_listed_for_agent_is_refused():
    _, prov = tool_run([{"name": "fs.delete", "input": {"path": "src/a.txt"}}])
    assert fake_tools.DELETES == [] and tool_results(prov)[0]["is_error"]


def test_bad_tool_arguments_are_reported_to_the_model():
    _, prov = tool_run([{"name": "fs.read", "input": {"path": 42}}])
    assert tool_results(prov)[0]["is_error"]


# ---------- the scope design fix: one tool, different scopes per caller ----------
def shared_tool_program():
    api, web = Cap("fs.write", "src/api/**"), Cap("fs.write", "src/web/**")
    return [
        N.TypeDecl("Note", fields={"text": [V("Text")]}),
        N.ToolDecl("fs.write", [P("path", "Text"), P("data", "Text")], T("Unit"), spec("fs.write"),
                   host_target="tests.fake_tools:write"),
        N.AgentDecl("api_dev", [P("t", "Text")], T("Note"), uses=spec(api), tools=["fs.write"], prompt="{t}"),
        N.AgentDecl("web_dev", [P("t", "Text")], T("Note"), uses=spec(web), tools=["fs.write"], prompt="{t}"),
        N.FlowDecl("go", [P("t", "Text")], T("Note"),
                   [N.Let("a", False, call("api_dev", "t")), N.Return(call("web_dev", "t"))],
                   grants=spec(Cap("fs.write", "src/**"))),
    ]


def test_one_tool_two_agents_with_different_scopes():
    fake_tools.WRITES.clear()
    script = {
        "api_dev": [{"tool_calls": [{"name": "fs.write", "input": {"path": "src/api/a.py", "data": "1"}},
                                    {"name": "fs.write", "input": {"path": "src/web/a.py", "data": "2"}}]},
                    {"text": "ok"}],
        "web_dev": [{"tool_calls": [{"name": "fs.write", "input": {"path": "src/web/b.py", "data": "3"}},
                                    {"name": "fs.write", "input": {"path": "src/api/b.py", "data": "4"}}]},
                    {"text": "ok"}],
    }
    run(shared_tool_program(), script, flow_name="go", args={"t": "x"}, base_dirs=[ROOT])
    assert fake_tools.WRITES == [("src/api/a.py", "1"), ("src/web/b.py", "3")]   # each stayed in its lane


def direct_tool_program(path):
    return [
        N.ToolDecl("fs.write", [P("path", "Text"), P("data", "Text")], T("Unit"), spec("fs.write"),
                   host_target="tests.fake_tools:write"),
        N.FlowDecl("go", [P("t", "Text")], T("Text"),
                   [N.ExprStmt(N.Call("fs.write", [N.Str(path), N.Str("d")])), N.Return(N.Ident("t"))],
                   grants=spec(Cap("fs.write", "src/**"))),
    ]


def test_flow_calling_a_tool_directly_is_scope_checked():
    from ganymede_flow.errors import RuntimeFlowError
    fake_tools.WRITES.clear()
    run(direct_tool_program("src/ok.py"), {}, flow_name="go", args={"t": "x"}, base_dirs=[ROOT])
    assert fake_tools.WRITES == [("src/ok.py", "d")]
    fake_tools.WRITES.clear()
    raises(RuntimeFlowError,
           lambda: run(direct_tool_program("etc/passwd"), {}, flow_name="go", args={"t": "x"}, base_dirs=[ROOT]))
    assert fake_tools.WRITES == []


# ---------- type validation ----------
def env():
    return TypeEnv({d.name: d for d in prelude() if isinstance(d, N.TypeDecl)})


def test_enum_and_tagged_union_validation():
    e = env()
    assert e.validate(T("Verdict"), {"variant": "approved"}) == Variant("approved")
    assert e.validate(T("Verdict"), {"variant": "rejected", "value": "x"}) == Variant("rejected", "x")
    raises(ValidationError, lambda: e.validate(T("Verdict"), {"variant": "maybe"}))
    raises(ValidationError, lambda: e.validate(T("Verdict"), {"variant": "rejected"}))
    assert e.validate([V("low"), V("high")], "low") == Variant("low")
    raises(ValidationError, lambda: e.validate([V("low"), V("high")], "medium"))


def test_union_of_records_and_record_fields():
    e = env()
    got = e.validate(T("Diff", "Abort"), {"variant": "Abort", "value": {"reason": "r"}})
    assert got == Variant("Abort", {"reason": "r"})
    raises(ValidationError, lambda: e.validate(T("Diff"), {}))
    raises(ValidationError, lambda: e.validate(T("Diff"), {"patch": 3}))


def test_primitives_and_lists():
    e = env()
    assert e.validate(T("[Int]"), [1, 2.0]) == [1, 2]
    raises(ValidationError, lambda: e.validate(T("Int"), True))
    raises(ValidationError, lambda: e.validate(T("Int"), 1.5))
    raises(ValidationError, lambda: e.validate(T("Text"), 5))
    assert e.validate(T("Unit"), None) is None


def test_schema_shapes_and_alias_detection():
    e = env()
    assert len(e.schema(T("Verdict"))["anyOf"]) == 2
    plan = e.schema(T("Plan"))
    assert plan["required"] == ["risk"] and plan["properties"]["risk"]["enum"] == ["low", "high"]
    aliased = TypeEnv({"Path": N.TypeDecl("Path", variants=[V("Text")])})
    assert aliased.is_text(T("Path")) and not aliased.is_unit(T("Path"))


if __name__ == "__main__":
    failed = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print("ok  ", name)
            except Exception as ex:  # noqa: BLE001
                failed += 1
                print("FAIL", name, "->", repr(ex))
    sys.exit(1 if failed else 0)
