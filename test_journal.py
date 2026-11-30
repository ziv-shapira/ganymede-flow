"""Durable execution tests: journaling, replay, suspend/resume, interrupted-step safety.

Hand-built ASTs + MockProvider + in-memory SQLite: no Lark, no network.
Run:  python -m pytest tests/test_journal.py     (or)    python tests/test_journal.py
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from ganymede_flow import nodes as N  # noqa: E402
from ganymede_flow.checker import Checker  # noqa: E402
import sqlite3  # noqa: E402
import threading  # noqa: E402

from ganymede_flow.errors import ProviderError  # noqa: E402
from ganymede_flow.journal import Journal  # noqa: E402
from ganymede_flow.providers import MockProvider  # noqa: E402
from ganymede_flow.runner import RunOptions, resume_run, start_run  # noqa: E402
from ganymede_flow.trace import Tracer  # noqa: E402
from ganymede_flow.values import Variant, decode, encode  # noqa: E402
from tests import fake_tools  # noqa: E402
from tests.test_checker import P, T, V, call, flow, good_body, prelude, spec  # noqa: E402
from tests.test_interp import (FULL, OK_SCRIPT, approval_flow, direct_tool_program,  # noqa: E402
                               tool_program)


Cap = N.Cap


def checked(decls):
    chk = Checker(N.Program(decls))
    errors = [d for d in chk.run() if d.is_error]
    assert not errors, errors
    return chk


def start(j, chk, script, flow_name="build", args=None, provider=None, **opts):
    prov = provider or MockProvider(script)
    out = start_run(j, chk, chk.callables[flow_name], args or {"task": "t"}, "src", None, [ROOT],
                    prov, Tracer(enabled=False), RunOptions(interactive=False, **opts))
    return out, prov


def resume(j, run_id, chk, script, provider=None, **opts):
    prov = provider or MockProvider(script)
    out = resume_run(j, run_id, lambda src: chk, prov, Tracer(enabled=False),
                     RunOptions(interactive=False, **opts))
    return out, prov


def labels(prov):
    return [c["label"] for c in prov.calls]


def good():
    return checked(prelude() + [flow(FULL, good_body())])


# ---------- recording ----------
def test_every_effect_is_recorded_and_run_marked_done():
    j, chk = Journal(":memory:"), good()
    out, _ = start(j, chk, OK_SCRIPT)
    assert out.status == "done" and out.result == {"patch": "p"}
    rows = [r for r in j.steps(out.run_id) if r["sub"] == 0]
    assert [(r["kind"], r["name"], r["status"]) for r in rows] == [
        ("agent", "planner", "ok"), ("agent", "coder", "ok"), ("agent", "reviewer", "ok")]
    assert all(r["flow"] == "build" and r["rounds"] == 1 and r["tokens_in"] > 0 for r in rows)
    run = j.get_run(out.run_id)
    assert run["status"] == "done" and run["source"] == "src"


def test_variants_survive_the_journal_round_trip():
    v = {"risk": Variant("high"), "r": Variant("rejected", {"why": [Variant("x")]})}
    assert decode(encode(v)) == v


def test_tool_calls_inside_an_agent_are_audited():
    j, chk = Journal(":memory:"), checked(tool_program())
    fake_tools.WRITES.clear()
    script = {"scribe": [{"tool_calls": [{"name": "fs.write", "input": {"path": "src/a", "data": "1"}}]},
                         {"text": "done"}]}
    out, _ = start(j, chk, script, flow_name="go", args={"topic": "x"})
    assert out.status == "done"
    top = j.get_step(out.run_id, 0)
    assert top["rounds"] == 2
    subs = j.subs(out.run_id, 0)
    assert [(s["name"], s["status"]) for s in subs] == [("fs.write", "ok")]


# ---------- replay ----------
def test_resume_replays_finished_steps_without_calling_the_model():
    j, chk = Journal(":memory:"), good()
    out, _ = start(j, chk, OK_SCRIPT)
    j.set_status(out.run_id, "running")                      # pretend the process died at the very end
    again, prov = resume(j, out.run_id, chk, {})             # empty script: any model call would raise
    assert again.status == "done" and again.result == {"patch": "p"}
    assert again.replayed == 3 and prov.calls == []


def test_resuming_a_finished_run_just_returns_its_result():
    j, chk = Journal(":memory:"), good()
    out, _ = start(j, chk, OK_SCRIPT)
    again, prov = resume(j, out.run_id, chk, {})
    assert again.status == "done" and again.result == {"patch": "p"} and prov.calls == []


def test_replay_detects_a_diverging_journal():
    j, chk = Journal(":memory:"), good()
    out, _ = start(j, chk, OK_SCRIPT)
    j.set_status(out.run_id, "running")
    with j.db:
        j.db.execute("UPDATE journal SET input_hash='sha256:tampered' WHERE run_id=? AND step=0", (out.run_id,))
    again, _ = resume(j, out.run_id, chk, OK_SCRIPT)
    assert again.status == "error" and again.exit_code == 6 and "non-deterministically" in again.message


def test_transient_provider_failure_resumes_from_where_it_stopped():
    j, chk = Journal(":memory:"), good()
    out, _ = start(j, chk, {"planner": [{"risk": "low"}]})   # no response scripted for coder -> ProviderError
    assert out.status == "error" and out.exit_code == 4
    assert j.get_step(out.run_id, 0)["status"] == "ok" and j.get_step(out.run_id, 1)["status"] == "error"
    again, prov = resume(j, out.run_id, chk, OK_SCRIPT)
    assert again.status == "done" and again.result == {"patch": "p"}
    assert labels(prov) == ["coder", "reviewer"] and again.replayed == 1   # planner came from the journal


# ---------- human approval: suspend and resume ----------
def high_risk():
    decls, script = approval_flow("high")
    return checked(decls), script


def test_unanswered_approval_suspends_the_run():
    j = Journal(":memory:")
    chk, script = high_risk()
    out, _ = start(j, chk, script)
    assert out.status == "suspended" and out.exit_code == 10 and out.step == "1"
    assert j.get_run(out.run_id)["status"] == "suspended"
    assert j.get_step(out.run_id, 0)["status"] == "ok" and j.get_step(out.run_id, 1)["status"] == "pending"


def test_resume_with_approval_continues_without_redoing_earlier_steps():
    j = Journal(":memory:")
    chk, script = high_risk()
    out, _ = start(j, chk, script)
    again, prov = resume(j, out.run_id, chk, script, decision=True)
    assert again.status == "done" and again.result == {"patch": "p"}
    assert labels(prov) == ["coder"] and again.replayed == 1        # planner replayed, not re-asked
    assert j.get_step(out.run_id, 1)["status"] == "ok"


def test_resume_with_rejection_fails_the_run_for_good():
    j = Journal(":memory:")
    chk, script = high_risk()
    out, _ = start(j, chk, script)
    again, prov = resume(j, out.run_id, chk, script, decision=False)
    assert again.status == "failed" and again.message == "human declined" and labels(prov) == []
    final, _ = resume(j, out.run_id, chk, script)
    assert final.status == "failed" and final.exit_code == 2


def test_resume_without_a_decision_keeps_waiting():
    j = Journal(":memory:")
    chk, script = high_risk()
    out, _ = start(j, chk, script)
    again, _ = resume(j, out.run_id, chk, script)
    assert again.status == "suspended" and j.get_step(out.run_id, 1)["status"] == "pending"


def test_auto_yes_is_recorded_as_a_decision():
    j = Journal(":memory:")
    chk, script = high_risk()
    out, _ = start(j, chk, script, auto_yes=True)
    assert out.status == "done"
    row = j.get_step(out.run_id, 1)
    assert row["status"] == "ok" and '"approved":true' in row["output"] and "auto" in row["output"]


# ---------- interrupted steps: never repeat side effects silently ----------
class CrashOnSecondCall(MockProvider):
    def complete(self, **kw):
        if len(self.calls) >= 1:
            self.calls.append({"label": kw.get("label")})
            raise ProviderError("connection dropped")
        return super().complete(**kw)


def test_agent_interrupted_between_rounds_continues_from_its_checkpoint():
    """The tool already ran and its result is recorded: resume must not repeat it, and needs no flag."""
    j, chk = Journal(":memory:"), checked(tool_program())
    fake_tools.WRITES.clear()
    script = {"scribe": [{"tool_calls": [{"name": "fs.write", "input": {"path": "src/a", "data": "1"}}]},
                         {"text": "done"}]}
    out, _ = start(j, chk, script, flow_name="go", args={"topic": "x"}, provider=CrashOnSecondCall(script))
    assert out.status == "error" and fake_tools.WRITES == [("src/a", "1")]
    assert j.load_checkpoint(out.run_id, "0")["rounds"] == 1

    again, prov = resume(j, out.run_id, chk, script)
    assert again.status == "done" and again.result == {"text": "done"}
    assert fake_tools.WRITES == [("src/a", "1")]                        # nothing repeated, no --rerun needed
    # the model saw the earlier tool result: the conversation continued rather than restarted
    sent = prov.calls[0]["messages"]
    assert sent[-1]["role"] == "user" and sent[-1]["content"][0]["type"] == "tool_result"


# ---------- a tool in flight when the process dies ----------
FLAKY_SCRIPT = {"scribe": [{"tool_calls": [{"name": "fs.write", "input": {"path": "src/a", "data": "1"}}]},
                           {"text": "done"}]}


def flaky_program(idempotent):
    scoped = Cap("fs.write", "src/**")
    return [
        N.TypeDecl("Note", fields={"text": [V("Text")]}),
        N.ToolDecl("fs.write", [P("path", "Text"), P("data", "Text")], T("Unit"), spec("fs.write"),
                   host_target="tests.fake_tools:flaky", idempotent=idempotent),
        N.AgentDecl("scribe", [P("topic", "Text")], T("Note"), uses=spec(scoped), tools=["fs.write"],
                    prompt="write about {topic}"),
        N.FlowDecl("go", [P("topic", "Text")], T("Note"), [N.Return(call("scribe", "topic"))],
                   grants=spec(scoped)),
    ]


def interrupted_mid_tool(idempotent):
    fake_tools.WRITES.clear()
    fake_tools.FLAKY["armed"] = True
    j, chk = Journal(":memory:"), checked(flaky_program(idempotent))
    out, _ = start(j, chk, FLAKY_SCRIPT, flow_name="go", args={"topic": "x"})
    assert out.status == "interrupted"
    assert [s["status"] for s in j.subs(out.run_id, "0")] == ["started"]   # began, never recorded a result
    return j, chk, out


def test_tool_in_flight_is_refused_unless_rerun_is_given():
    j, chk, out = interrupted_mid_tool(idempotent=False)
    blocked, _ = resume(j, out.run_id, chk, FLAKY_SCRIPT)
    assert blocked.status == "error" and blocked.exit_code == 6
    assert "idempotent" in blocked.message and "--rerun" in blocked.message
    assert fake_tools.WRITES == []
    forced, _ = resume(j, out.run_id, chk, FLAKY_SCRIPT, rerun=True)
    assert forced.status == "done" and fake_tools.WRITES == [("src/a", "1")]


def test_idempotent_tool_in_flight_is_simply_run_again():
    j, chk, out = interrupted_mid_tool(idempotent=True)
    again, _ = resume(j, out.run_id, chk, FLAKY_SCRIPT)                   # no flag needed
    assert again.status == "done" and fake_tools.WRITES == [("src/a", "1")]


def test_direct_tool_step_is_replayed_not_repeated():
    j, chk = Journal(":memory:"), checked(direct_tool_program("src/ok.py"))
    fake_tools.WRITES.clear()
    out, _ = start(j, chk, {}, flow_name="go", args={"t": "x"})
    assert out.status == "done" and fake_tools.WRITES == [("src/ok.py", "d")]
    j.set_status(out.run_id, "running")
    again, _ = resume(j, out.run_id, chk, {})
    assert again.status == "done" and again.replayed == 1 and len(fake_tools.WRITES) == 1


def test_direct_idempotent_tool_that_never_finished_reruns_silently():
    decls = direct_tool_program("src/ok.py")
    decls[0].idempotent = True
    j, chk = Journal(":memory:"), checked(decls)
    fake_tools.WRITES.clear()
    out, _ = start(j, chk, {}, flow_name="go", args={"t": "x"})
    with j.db:
        j.db.execute("UPDATE journal SET status='started', output=NULL WHERE run_id=? AND step='0'", (out.run_id,))
    j.set_status(out.run_id, "running")
    again, _ = resume(j, out.run_id, chk, {})
    assert again.status == "done" and len(fake_tools.WRITES) == 2


def test_direct_tool_that_started_but_never_finished_is_flagged():
    j, chk = Journal(":memory:"), checked(direct_tool_program("src/ok.py"))
    out, _ = start(j, chk, {}, flow_name="go", args={"t": "x"})
    with j.db:                                                         # simulate a crash mid-tool
        j.db.execute("UPDATE journal SET status='started', output=NULL WHERE run_id=? AND step=0", (out.run_id,))
    j.set_status(out.run_id, "running")
    again, _ = resume(j, out.run_id, chk, {})
    assert again.status == "error" and again.exit_code == 6


# ---------- par: real concurrency, deterministic journal ----------
def text_agent(name):
    return N.AgentDecl(name, [P("x", "Text")], T("Text"), prompt="{x}")


def par_program(second="agent"):
    """par { a = shout(task); b = whisper(task) }  then  finish(a)  (or a human approval as branch b)."""
    b = (N.Let("b", False, call("whisper", "task")) if second == "agent"
         else N.Let("b", False, N.Call("human.approve", [N.Ident("task")])))
    body = [N.Par([N.Let("a", False, call("shout", "task")), b]),
            N.Let("c", False, call("finish", "a")), N.Return(N.Ident("c"))]
    return [text_agent("shout"), text_agent("whisper"), text_agent("finish"),
            N.FlowDecl("go", [P("task", "Text")], T("Text"), body)]


PAR_SCRIPT = {"shout": ["LOUD"], "whisper": ["quiet"], "finish": ["done"]}


class NeedsBothAtOnce(MockProvider):
    """shout and whisper each wait for the other: only truly concurrent execution gets past the barrier."""

    def __init__(self, script):
        super().__init__(script)
        self.barrier = threading.Barrier(2, timeout=5)

    def complete(self, **kw):
        if kw.get("label") in ("shout", "whisper"):
            self.barrier.wait()
        return super().complete(**kw)


def test_par_branches_really_run_concurrently_with_structural_step_ids():
    j, chk = Journal(":memory:"), checked(par_program())
    out, _ = start(j, chk, PAR_SCRIPT, flow_name="go", args={"task": "t"}, provider=NeedsBothAtOnce(PAR_SCRIPT))
    assert out.status == "done" and out.result == "done"
    ids = [r["step"] for r in j.steps(out.run_id) if r["sub"] == 0]
    assert ids == ["0.0.0", "0.1.0", "1"]                       # par slot 0 -> branches 0,1; then step 1
    names = {r["step"]: r["name"] for r in j.steps(out.run_id) if r["sub"] == 0}
    assert names == {"0.0.0": "shout", "0.1.0": "whisper", "1": "finish"}


def test_par_run_replays_without_model_calls():
    j, chk = Journal(":memory:"), checked(par_program())
    out, _ = start(j, chk, PAR_SCRIPT, flow_name="go", args={"task": "t"})
    j.set_status(out.run_id, "running")
    again, prov = resume(j, out.run_id, chk, {})
    assert again.status == "done" and again.replayed == 3 and prov.calls == []


def test_par_branch_failure_keeps_the_other_branchs_work():
    j, chk = Journal(":memory:"), checked(par_program())
    out, _ = start(j, chk, {"shout": ["LOUD"], "finish": ["done"]}, flow_name="go", args={"task": "t"})
    assert out.status == "error" and out.exit_code == 4                    # whisper had no scripted response
    assert j.get_step(out.run_id, "0.0.0")["status"] == "ok"               # shout finished and was journaled
    assert j.get_step(out.run_id, "0.1.0")["status"] == "error"
    again, prov = resume(j, out.run_id, chk, PAR_SCRIPT)
    assert again.status == "done" and again.replayed == 1
    assert sorted(labels(prov)) == ["finish", "whisper"]                    # shout was not asked again


def test_par_branch_can_suspend_while_its_sibling_finishes():
    j, chk = Journal(":memory:"), checked(par_program(second="human"))
    out, _ = start(j, chk, PAR_SCRIPT, flow_name="go", args={"task": "t"})
    assert out.status == "suspended" and out.step == "0.1.0"
    assert j.get_step(out.run_id, "0.0.0")["status"] == "ok"
    assert j.get_step(out.run_id, "0.1.0")["status"] == "pending"
    again, prov = resume(j, out.run_id, chk, PAR_SCRIPT, decision=True)
    assert again.status == "done" and labels(prov) == ["finish"] and again.replayed == 1


# ---------- journals written by the previous version ----------
def test_old_journal_files_are_migrated(tmp_path=None):
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "old.db")
        db = sqlite3.connect(path)
        db.executescript("""
            CREATE TABLE runs (run_id TEXT PRIMARY KEY, flow TEXT NOT NULL, args TEXT NOT NULL, source TEXT NOT NULL,
                source_hash TEXT NOT NULL, file_path TEXT, base_dirs TEXT NOT NULL, status TEXT NOT NULL,
                result TEXT, error TEXT, created REAL NOT NULL, updated REAL NOT NULL);
            CREATE TABLE journal (run_id TEXT NOT NULL, step INTEGER NOT NULL, sub INTEGER NOT NULL DEFAULT 0,
                kind TEXT NOT NULL, name TEXT NOT NULL, flow TEXT, input_hash TEXT, input TEXT, output TEXT,
                status TEXT NOT NULL, rounds INTEGER DEFAULT 0, tokens_in INTEGER DEFAULT 0,
                tokens_out INTEGER DEFAULT 0, duration_ms INTEGER DEFAULT 0, error TEXT, ts REAL NOT NULL,
                PRIMARY KEY (run_id, step, sub));
            INSERT INTO journal (run_id, step, sub, kind, name, status, ts) VALUES ('run_old', 0, 0, 'agent', 'planner', 'ok', 1.0);
            INSERT INTO journal (run_id, step, sub, kind, name, status, ts) VALUES ('run_old', 10, 0, 'agent', 'coder', 'ok', 2.0);
            INSERT INTO journal (run_id, step, sub, kind, name, status, ts) VALUES ('run_old', 2, 0, 'agent', 'reviewer', 'ok', 3.0);
        """)
        db.commit()
        db.close()
        j = Journal(path)
        assert [r["step"] for r in j.steps("run_old")] == ["0", "2", "10"]   # numeric order, not text order
        assert j.get_step("run_old", 2)["name"] == "reviewer"
        j.close()


# ---------- scripted provider fast-forward ----------
def test_mock_skip_consumes_responses():
    m = MockProvider({"a": [1, 2, 3]})
    m.skip("a", 2)
    assert m.script["a"] == [3]
    m.skip("a", 5)
    assert m.script["a"] == [3]                                        # the last response is never consumed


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
