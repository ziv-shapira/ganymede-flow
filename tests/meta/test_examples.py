"""The example projects in examples/*/ (the gallery the README links to) check with no errors or warnings, and
their `test` declarations pass, so they never go stale."""
import importlib.util
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import ganymede_flow  # noqa: E402
from ganymede_flow_cli import cli  # noqa: E402

PROJECTS = sorted(p.parent for p in (ROOT / "examples").glob("*/ganymede.toml"))


def test_there_are_example_projects():
    assert len(PROJECTS) >= 4


@pytest.mark.parametrize("project", PROJECTS, ids=lambda p: p.name)
def test_example_checks_clean_and_its_tests_pass(project):
    with ganymede_flow.load(project, journal=":memory:") as app:
        problems = [(f.name, d.code, d.message) for f, ds in app.check().items() for d in ds]
        assert problems == []
        results = app.test()
        assert results, "every example has tests"
        assert [(r.name, r.message) for r in results if not r.passed] == []
    assert (project / "README.md").is_file()


def review_eval(tmp_path, mock) -> dict:
    """The eval of the pr-review example, by the command its README gives, as `--out` saves it."""
    evals = ROOT / "examples" / "pr-review" / "evals"
    code = cli.main(["eval", str(evals / "score.gmd"), "review", "--cases", str(evals / "cases.jsonl"),
                     "--score", "verdict", "--score", "names_problem", "--mock", str(mock),
                     "--journal", str(tmp_path / "journal.db"), "--out", str(tmp_path / "out.json")])
    assert code == 0
    return json.loads((tmp_path / "out.json").read_text(encoding="utf-8"))


def test_the_pr_review_eval_runs_offline_and_its_mock_model_gets_everything_right(tmp_path):
    result = review_eval(tmp_path, ROOT / "examples" / "pr-review" / "evals" / "mock.json")
    assert [(c["id"], c["message"]) for c in result["cases"] if c["score"] != 1.0] == []
    assert len(result["cases"]) == 10


def test_the_pr_review_eval_runs_from_python_too(tmp_path):
    """Its scorers are in a file of their own, which imports the flow."""
    evals = ROOT / "examples" / "pr-review" / "evals"
    scorers = ["verdict", "names_problem"]
    with ganymede_flow.load(evals.parent, mock=evals / "mock.json", journal=tmp_path / "journal.db") as app:
        result = app.eval("review", evals / "cases.jsonl", score=scorers, file="evals/score.gmd")
        assert result.means == {"verdict": 1.0, "names_problem": 1.0} and len(result.cases) == 10
        with pytest.raises(ganymede_flow.GanymedeUsageError, match="name it with file="):
            app.eval("review", evals / "cases.jsonl", score=scorers)
        # Only an eval looks at imports: elsewhere a flow still belongs to the file that declares it.
        with pytest.raises(ganymede_flow.GanymedeUsageError, match="no flow named"):
            app.run("review", "main", file="evals/score.gmd")


def test_the_pr_review_eval_catches_a_reviewer_that_approves_everything(tmp_path):
    lazy = tmp_path / "lazy.json"
    lazy.write_text(json.dumps({"review_file": [{"file": "x", "findings": []}],
                                "summarize": [{"verdict": "approve", "text": "Looks good."}]}), encoding="utf-8")
    result = review_eval(tmp_path, lazy)
    clean = {"parameterized-query", "rename-only", "docs-only"}
    assert result["failures"] == 0 and {c["id"] for c in result["cases"] if c["score"] == 1.0} == clean
    assert all(c["score"] == 0.0 for c in result["cases"] if c["id"] not in clean)


PROVER = ROOT / "examples" / "rattle-prover"


@pytest.mark.parametrize("path, allowed", [("crate/proofs/Lib.antt", True), ("crate/specs/Lib.antt", False),
                                           ("crate/src/lib.rt", False), ("crate/BUILD.bazel", False),
                                           ("crate/proofs/../specs/Lib.antt", False)])
def test_the_prover_may_write_proofs_and_nothing_else(tmp_path, path, allowed):
    """With the real tool and the example's own authority, not a mock: what the example promises."""
    project = tmp_path / "prover"
    shutil.copytree(PROVER, project, ignore=shutil.ignore_patterns(".ganymede", "__pycache__", "bazel-*"))
    source = project / "src" / "prove.gmd"
    source.write_text(source.read_text(encoding="utf-8") + f'''
flow write_to() -> Unit grants prover {{ crate.write("{path}", "changed") }}
''', encoding="utf-8")
    before = (project / path).read_text(encoding="utf-8")
    with ganymede_flow.load(project, mock={}, journal=":memory:") as app:
        result = app.run("write_to")
    assert result.status == ("done" if allowed else "error"), result
    assert allowed or "outside the scope" in result.message or "contains `..`" in result.message
    assert (project / path).read_text(encoding="utf-8") == ("changed" if allowed else before)


@pytest.mark.parametrize("code, proved", [(0, True), (1, False), (2, None), (37, None)])
def test_only_a_failed_build_counts_as_not_proved_yet(monkeypatch, code, proved):
    spec = importlib.util.spec_from_file_location("prover_tools", PROVER / "tools" / "crate.py")
    tools = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tools)
    monkeypatch.setattr(tools.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, code, "out", "err"))
    if proved is None:
        with pytest.raises(RuntimeError, match=f"exit code {code}"):
            tools.build()
    else:
        assert tools.build() == {"proved": proved, "report": "outerr"}


def test_a_missing_bazel_says_what_to_install(monkeypatch):
    spec = importlib.util.spec_from_file_location("prover_tools", PROVER / "tools" / "crate.py")
    tools = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tools)

    def missing(*args, **kwargs):
        raise FileNotFoundError(2, "not found")
    monkeypatch.setattr(tools.subprocess, "run", missing)
    with pytest.raises(RuntimeError, match="README"):
        tools.build()


def test_the_deep_agents_refund_flow_pays_an_order_once_and_asks_a_person_over_100(tmp_path, monkeypatch):
    """The flow with its real tools, called as the agent calls it: again and again, each time as a new run."""
    shop = tmp_path / "shop"
    shutil.copytree(ROOT / "examples" / "deep-agent", shop,
                    ignore=shutil.ignore_patterns(".ganymede", "refunds", "__pycache__"))
    monkeypatch.chdir(shop)
    paid = shop / "data" / "refunds"
    with ganymede_flow.load(shop, journal=":memory:", mock=shop / "mock.json") as app:
        assert app.run("refund", "T-101").value()["variant"] == "refunded"
        assert app.run("refund", "T-101").value()["variant"] == "for_a_person"
        assert app.run("refund", "T-103").value()["variant"] == "not_refunded"
        waiting = app.run("refund", "T-102")
        assert waiting.suspended and waiting.awaiting["asking"]["cents"] == 18900
        assert [f.name for f in paid.iterdir()] == ["A-2001.json"]
        assert app.resume(waiting.run_id, approve=True).value()["variant"] == "refunded"
        assert sorted(f.name for f in paid.iterdir()) == ["A-2001.json", "A-2002.json"]


def test_the_deep_agent_script_compiles():
    path = ROOT / "examples" / "deep-agent" / "agent.py"
    compile(path.read_text(encoding="utf-8"), str(path), "exec")


def test_the_langgraph_example_starts_one_run_and_its_approval_survives_a_restart(tmp_path):
    """Needs `langgraph` and `langgraph-checkpoint-sqlite`, which ganymede-flow itself does not."""
    sqlite = pytest.importorskip("langgraph.checkpoint.sqlite")
    shop = tmp_path / "shop"
    shutil.copytree(ROOT / "examples" / "deep-agent", shop,
                    ignore=shutil.ignore_patterns(".ganymede", "refunds", "__pycache__"))
    spec = importlib.util.spec_from_file_location("deep_agent_graph", shop / "graph.py")
    example = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(example)

    def settle(ticket, approve=None):                   # opens everything afresh, as a new process would
        with (ganymede_flow.load(shop, mock=shop / "mock.json", journal=tmp_path / "journal.db") as app,
              sqlite.SqliteSaver.from_conn_string(str(tmp_path / "graph.db")) as saver):
            return example.settle(example.build(app, saver), ticket, approve), [r["status"] for r in app.runs()]

    asked, runs = settle("T-102")
    assert asked["waiting_for_a_person"]["cents"] == 18900 and runs == ["suspended"]
    assert settle("T-102") == (asked, ["suspended"])
    outcome, runs = settle("T-102", approve=True)
    assert outcome["variant"] == "refunded" and runs == ["done"]
    assert [f.name for f in (shop / "data" / "refunds").iterdir()] == ["A-2002.json"]


def test_the_langgraph_script_compiles():
    path = ROOT / "examples" / "deep-agent" / "graph.py"
    compile(path.read_text(encoding="utf-8"), str(path), "exec")
