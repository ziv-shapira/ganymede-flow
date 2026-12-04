"""P-7: agents and flows an agent may call as tools, and descriptions for what a model may call."""
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import ganymede_flow  # noqa: E402
from ganymede_flow.checker import Checker, check  # noqa: E402
from ganymede_flow.estimate import EstimateConfig, Estimator  # noqa: E402
from ganymede_flow.parser import parse  # noqa: E402
from ganymede_flow.providers import MockProvider  # noqa: E402

BASE = """
type Findings = { facts: [Text] }
agent researcher(question: Text "What to find out") -> Findings "Finds facts about a question."
  { "Research: {question}" }
agent writer(facts: Findings) -> Text { "Write up: {facts}" }
flow report(topic: Text) -> Text "Writes a report on a topic."
{
  let f = researcher(topic)
  return writer(f)
}
agent lead(task: Text) -> Text
  tools [researcher, report]
  { "Do this: {task}" }
flow main(task: Text) -> Text {
  return lead(task)
}
"""


def codes(src: str) -> list:
    return sorted(d.code for d in check(parse(src)))


def project(source: str) -> str:
    d = tempfile.mkdtemp()
    (Path(d) / "ganymede.toml").write_text('[project]\nname = "t"\n', encoding="utf-8")
    (Path(d) / "main.gmd").write_text(source, encoding="utf-8")
    return d


def load(source: str, script: dict):
    app = ganymede_flow.load(project(source), provider=MockProvider(script), journal=":memory:")
    return app, app._provider


def call(name: str, **args) -> dict:
    return {"tool_calls": [{"name": name, "input": args}]}


def sent(mock, label: str) -> list:
    return [c for c in mock.calls if c["label"] == label]


def tool_results(mock_call: dict) -> list:
    return [b for m in mock_call["messages"] if isinstance(m["content"], list)
            for b in m["content"] if b.get("type") == "tool_result"]


# ---------------------------------------------------------------- checking
def test_an_agent_may_list_agents_and_flows():
    assert codes(BASE) == []


def test_unknown_names_in_tools_are_e001():
    assert codes(BASE.replace("tools [researcher, report]", "tools [resercher]")) == ["E001"]


def test_a_callee_must_not_need_more_than_the_agent_holds():
    src = BASE.replace('-> Findings "Finds facts about a question."',
                       '-> Findings "Finds facts about a question." uses [net] tools [web]')
    src = 'tool web(url: Text) -> Text needs [net] = python "m:f"\n' + src
    assert codes(src) == ["E031", "E032"]           # lead lacks net; so does the flow `report` that calls it
    ok = (src.replace("tools [researcher, report]", "uses [net] tools [researcher, report]")
             .replace('"Writes a report on a topic."', '"Writes a report on a topic." grants [net]')
             .replace("flow main(task: Text) -> Text", "flow main(task: Text) -> Text grants [net]"))
    assert codes(ok) == []                           # and `uses [net]` is not W001: its callees need it


def test_scopes_only_narrow_through_callees():
    src = """
tool save(path: Text, body: Text) -> Unit needs [fs.write] = python "m:f"
agent clerk(x: Text) -> Text uses [fs.write] tools [save] { "{x}" }
agent boss(x: Text) -> Text uses [fs.write("out/**")] tools [clerk] { "{x}" }
"""
    assert codes(src) == ["E031"]                    # clerk holds all of fs.write; boss only out/**


def test_an_agent_cannot_reach_itself():
    assert codes('agent a(x: Text) -> Text tools [a] { "{x}" }') == ["E066"]
    loop = ('agent a(x: Text) -> Text tools [f] { "{x}" }\n'
            'flow f(x: Text) -> Text {\n  return a(x)\n}')
    assert codes(loop) == ["E066", "E066"]           # both are part of the cycle


def test_a_memory_agent_reached_through_tools_cannot_run_in_parallel():
    src = BASE.replace('agent writer(facts: Findings) -> Text', 'agent writer(facts: Findings) -> Text memory 2')
    src += "flow many(ts: [Text]) -> [Text] {\n  return par for t in ts max 3 { lead(t) }\n}\n"
    assert codes(src) == ["E084"]                    # lead -> report -> writer


def test_descriptions_parse_on_tools_agents_flows_and_parameters():
    chk = Checker(parse(BASE + 'tool t(path: Text "A path") -> Text "Reads a file." needs [fs.read] = python "m:f"'))
    chk.run()
    assert chk.callables["researcher"].doc == "Finds facts about a question."
    assert chk.callables["researcher"].params[0].doc == "What to find out"
    assert chk.callables["report"].doc == "Writes a report on a topic."
    assert chk.callables["t"].doc == "Reads a file." and chk.callables["t"].params[0].doc == "A path"
    assert chk.callables["lead"].doc is None


# ---------------------------------------------------------------- running
def test_a_model_calls_an_agent_and_gets_its_answer():
    app, mock = load(BASE, {"lead": [call("researcher", question="tides"), "Tides come from the moon."],
                            "researcher": [{"facts": ["the moon pulls the sea"]}]})
    with app:
        r = app.run("main", "explain tides")
        assert r.value() == "Tides come from the moon."
        steps = [(s["step"], s["kind"], s["name"]) for s in app.journal.steps(r.run_id) if s["sub"] == 0]
    assert steps == [("0", "agent", "lead"), ("0.1.0", "agent", "researcher")]
    [res] = sent(mock, "researcher")
    assert res["messages"][-1]["content"] == "Research: tides"
    second = sent(mock, "lead")[1]
    assert tool_results(second)[0]["content"] == '{"facts": ["the moon pulls the sea"]}'


def test_the_model_is_told_what_each_callee_does():
    app, mock = load(BASE, {"lead": ["done"]})
    with app:
        app.run("main", "x")
    tools = {t["name"]: t for t in sent(mock, "lead")[0]["tools"]}
    assert tools["researcher"]["description"] == "Finds facts about a question."
    assert tools["researcher"]["input_schema"]["properties"]["question"] == {"type": "string",
                                                                             "description": "What to find out"}
    assert tools["report"]["description"] == "Writes a report on a topic."


def test_a_flow_called_as_a_tool_runs_its_own_steps():
    app, mock = load(BASE, {"lead": [call("report", topic="tides"), "ok"],
                            "researcher": [{"facts": ["f"]}], "writer": ["A report."]})
    with app:
        r = app.run("main", "x")
        assert r.value() == "ok"
        steps = [(s["step"], s["name"]) for s in app.journal.steps(r.run_id) if s["sub"] == 0]
    assert steps == [("0", "lead"), ("0.1.0", "researcher"), ("0.1.1", "writer")]
    assert tool_results(sent(mock, "lead")[1])[0]["content"] == "A report."


def test_bad_arguments_and_failures_go_back_to_the_model():
    app, mock = load(BASE, {"lead": [call("researcher", topic="wrong name"), call("researcher", question="q"), "gave up"],
                            "researcher": ["not json"]})
    with app:
        assert app.run("main", "x").value() == "gave up"
    first, second = tool_results(sent(mock, "lead")[1]), tool_results(sent(mock, "lead")[2])
    assert first[0]["is_error"] and "invalid_arguments" in first[0]["content"] and "question" in first[0]["content"]
    assert second[-1]["is_error"] and "invalid_answer" in second[-1]["content"]
    assert len(sent(mock, "researcher")) == 3                     # called once, with its retries, after the fix


def test_a_flow_called_as_a_tool_can_wait_for_a_person_and_resume():
    src = BASE.replace("  let f = researcher(topic)\n", "  let f = researcher(topic)\n  await human.approve(f)\n")
    app, mock = load(src, {"lead": [call("report", topic="tides"), "ok"],
                           "researcher": [{"facts": ["f"]}], "writer": ["A report."]})
    with app:
        r = app.run("main", "x")
        assert r.suspended
        assert app.journal.pending_step(r.run_id)["step"] == "0.1.1"
        done = app.resume(r.run_id, approve=True)
        assert done.value() == "ok" and done.replayed >= 1
    assert len(sent(mock, "researcher")) == 1                     # replayed, never asked again
    assert len(sent(mock, "lead")) == 2                           # the conversation continued from its checkpoint


def test_what_a_callee_spends_counts_toward_the_callers_budget():
    src = BASE.replace("  tools [researcher, report]", "  tools [researcher, report]\n  within { calls: 2 }")
    app, mock = load(src, {"lead": [call("researcher", question="q"), "ok"], "researcher": [{"facts": []}]})
    with app:
        r = app.run("main", "x")
    assert r.status != "done" and "calls budget" in r.message    # lead 1 + researcher 1, so lead's 2nd call stops


def test_a_replayed_agent_brings_back_what_its_callees_spent():
    # Live, `plain` would be the 4th call of 3. Resumed, the replayed `lead` must count researcher's call again.
    src = BASE + """
agent plain(x: Text) -> Text { "{x}" }
flow budgeted(task: Text) -> Text
  within { calls: 3 }
{
  let a = lead(task)
  await human.approve(a)
  return plain(a)
}
"""
    app, mock = load(src, {"lead": [call("researcher", question="q"), "ok"], "researcher": [{"facts": []}],
                           "plain": ["p"]})
    with app:
        r = app.run("budgeted", "x")
        assert r.suspended
        done = app.resume(r.run_id, approve=True)
    assert done.status != "done" and "calls budget" in done.message


def test_the_estimate_counts_what_callees_may_spend():
    chk = Checker(parse(BASE))
    chk.run()
    cfg = EstimateConfig()
    est = Estimator(chk, cfg)
    lead, researcher, report = (est.agent(chk.callables[n]) if n != "report" else est.flow(chk.callables[n])
                                for n in ("lead", "researcher", "report"))
    alone = est._agent_alone(chk.callables["lead"])
    dearest = report if report.calls >= researcher.calls else researcher
    assert lead.calls == alone.calls + dearest.calls * alone.calls * cfg.tools_per_round
