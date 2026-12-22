"""`gmd generate`: the spec, what is rendered rather than generated, and the check-and-repair loop.

The model is a scripted MockProvider throughout, so nothing here needs an API key.
"""
import contextlib
import io
import json
import os
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

import ganymede_flow  # noqa: E402
from ganymede_flow import generate as G  # noqa: E402
from ganymede_flow_cli import cli  # noqa: E402

SPEC = '''
[project]
name = "review-bot"
purpose = "Review a diff, rate its risk, and ask a person to approve the risky ones."

[budget]
calls = 10

[[tool]]
name = "fs.read"
params = "path: Text"
returns = "Text"
needs = ["fs.read"]
idempotent = true
description = "Reads a file."

[[flow]]
name = "review"
params = "diff: Text"
returns = "Text"
steps = "Rate the diff's risk; a high risk waits for approval; return the summary."
authority = ["fs.read"]
'''

GOOD = r'''
type Risk   = low | high
type Review = { risk: Risk, summary: Text }

agent assess(diff: Text) -> Review
  uses review_authority tools [fs.read]
  { "Rate the risk of this diff and summarize it.\n\n{diff}" }

flow review(diff: Text) -> Text
  grants review_authority
  within { calls: 4 }
{
  let r = assess(diff)
  if r.risk == high {
    await human.approve(r)
  }
  return r.summary
}

test "high risk waits for approval" {
  mock assess(d) = { risk: high, summary: "Touches auth" }
  mock fs.read(p) = "code"
  mock human.approve(v) = approved
  expect review("x") == "Touches auth"
  expect calls(human.approve) == 1
}
'''
MOCK_JSON = json.dumps({"assess": [{"risk": "low", "summary": "Looks fine"}]})
PLAN = {"summary": "A review flow.", "items": [{"kind": "flow", "name": "review", "summary": "Rates a diff."}]}


def draft(source=GOOD, mock_json=MOCK_JSON):
    return {"source": source, "mock_json": mock_json}


def script(*drafts, repairs=()):
    return {"plan_project": [PLAN], "write_draft": list(drafts) or [draft()], "repair_draft": list(repairs) or [draft()]}


@pytest.fixture
def tmp_path():
    """A throwaway folder from `tempfile`, as the rest of the suite uses (pytest's own tmp_path cleanup trips over
    its `pytest-current` symlink on Windows)."""
    with tempfile.TemporaryDirectory() as d:
        yield Path(d)


@pytest.fixture
def spec(tmp_path):
    p = tmp_path / "spec.toml"
    p.write_text(SPEC, encoding="utf-8")
    return G.load_spec(p)


def run(spec, target, mock, **kw):
    return G.generate(spec, target, approve=kw.pop("approve", lambda plan: True), mock=mock, **kw)


# ---------------------------------------------------------------- the spec
def test_a_good_spec_loads(spec):
    assert spec.name == "review-bot" and spec.calls == 10
    assert [f.name for f in spec.flows] == ["review"] and [t.name for t in spec.tools] == ["fs.read"]
    assert spec.digest and "review(diff: Text) -> Text" in spec.brief()


def test_the_example_specs_load_and_their_tools_check():
    """examples/specs/*.toml are inputs to `gmd generate`; this keeps them from going stale."""
    specs = sorted((Path(ROOT) / "examples" / "specs").glob("*.toml"))
    assert specs
    for path in specs:
        spec = G.load_spec(path)
        G.check_skeleton(spec, G.render_skeleton(spec))


def test_the_readme_demo_generates_cleanly_with_its_own_script(tmp_path):
    """docs/demo/generate/ feeds the README recording (`python docs/demo/record.py generate`); keep it working."""
    demo = Path(ROOT) / "docs" / "demo" / "generate"
    spec = G.load_spec(demo / "review-bot.toml")
    done = G.generate(spec, tmp_path / "review-bot", approve=lambda plan: True, mock=demo / "script.json")
    assert done.repairs == 0
    with ganymede_flow.load(tmp_path / "review-bot") as project:
        assert all(r.passed for r in project.test()) and project.flows() == ["review_diff", "review"]


def test_the_plugin_recording_generates_cleanly_with_its_own_script(tmp_path):
    """docs/demo/plugin/ feeds the README's Claude Code recording (`python docs/demo/record.py plugin`), which
    passes --max-attempts 0, as the guided skill does: the draft must be good the first time."""
    demo = Path(ROOT) / "docs" / "demo" / "plugin"
    spec = G.load_spec(demo / "issue-digest.toml")
    made = tmp_path / "issue-digest"
    G.generate(spec, made, approve=lambda plan: True, mock=demo / "script.json", attempts=0)
    for tool in (demo / "tools").glob("*.py"):         # the code the recording puts in place of each stub
        assert "NotImplementedError" in (made / "tools" / tool.name).read_text(encoding="utf-8")
    with ganymede_flow.load(made) as project:
        assert all(r.passed for r in project.test()) and project.flows() == ["summarize_titles", "digest"]


def test_every_problem_in_a_spec_is_listed_at_once():
    with pytest.raises(G.SpecError) as e:
        G.parse_spec({"project": {"name": "x/y"}, "budget": {"time": "soon", "cost": "5"},
                      "tool": [{"name": "t", "returns": "Text", "needs": []}],
                      "flow": [{"name": "two words", "returns": "Text", "steps": "s", "authority": ["fs.write(src)"]}],
                      "extra": {}})
    msg = str(e.value)
    for part in ("unknown section [extra]", "`purpose` is required", "may only contain", "not a duration",
                 "not an amount", "`needs` is required", "a flow name is one word", "`authority` is a list"):
        assert part in msg, part


def test_a_spec_needs_a_flow_and_unique_names():
    with pytest.raises(G.SpecError, match="at least one"):
        G.parse_spec({"project": {"name": "x", "purpose": "p"}})
    both = {"project": {"name": "x", "purpose": "p"},
            "tool": [{"name": "same", "returns": "Text", "needs": ["net"]}],
            "flow": [{"name": "same", "returns": "Text", "steps": "s"}]}
    with pytest.raises(G.SpecError, match="both a flow and a tool"):
        G.parse_spec(both)


def test_a_spec_that_is_not_toml_or_not_there_is_a_spec_error(tmp_path):
    bad = tmp_path / "bad.toml"
    bad.write_text("[project\n", encoding="utf-8")
    with pytest.raises(G.SpecError, match="not valid TOML"):
        G.load_spec(bad)
    with pytest.raises(G.SpecError, match="cannot read"):
        G.load_spec(tmp_path / "missing.toml")


# ---------------------------------------------------------------- what is rendered
def test_the_skeleton_holds_the_authority_and_the_tools(spec):
    files = G.render_skeleton(spec)
    tools = files["src/tools.gmd"]
    assert "caps review_authority = [fs.read]" in tools
    assert 'tool fs.read(path: Text) -> Text "Reads a file."' in tools
    assert 'needs [fs.read] idempotent = python "tools.fs_read:run"' in tools
    assert "def run(path):" in files["tools/fs_read.py"] and "NotImplementedError" in files["tools/fs_read.py"]
    assert "tools/__init__.py" in files and 'name = "review-bot"' in files["ganymede.toml"]


def test_a_spec_whose_tools_do_not_check_stops_before_any_model_call(tmp_path, spec):
    spec.tools[0].returns = "Mystery"
    with pytest.raises(G.SpecError, match="do not check"):
        run(spec, tmp_path / "out", {})
    assert not (tmp_path / "out").exists()


def test_tool_params_split_only_at_top_level_commas():
    assert G.split_top_level("a: Int, b: [Text: Int], c: Text?") == ["a: Int", "b: [Text: Int]", "c: Text?"]
    assert G.seconds_of("5min") == 300 and G.seconds_of("2 h") == 7200 and G.seconds_of("soon") is None


# ---------------------------------------------------------------- the loop
def test_a_good_first_draft_is_written_and_the_project_checks_and_passes(tmp_path, spec):
    out = tmp_path / "out"
    done = run(spec, out, script())
    assert done.repairs == 0 and done.target == out
    for rel in ("ganymede.toml", "src/main.gmd", "src/tools.gmd", "mock.json", "README.md", "tools/fs_read.py",
                G.LOCK_FILE):
        assert (out / rel).is_file(), rel
    lock = json.loads((out / G.LOCK_FILE).read_text(encoding="utf-8"))
    assert lock["spec_sha256"] == spec.digest and lock["plan"] == PLAN and lock["language"] == "1"
    assert (out / "src" / "main.gmd").read_text(encoding="utf-8").count('import "tools.gmd"') == 1
    with ganymede_flow.load(out) as project:                    # the generated project stands on its own
        assert all(not [d for d in ds if d.is_error] for ds in project.check().values())
        assert project.test() and all(r.passed for r in project.test())
        assert project.flows() == ["review"]


def test_the_generated_project_runs_with_its_own_mock(tmp_path, spec):
    out = tmp_path / "out"
    run(spec, out, script())
    assert ganymede_flow.run(out, "review", "a diff", mock=out / "mock.json") == "Looks fine"


def test_a_draft_that_does_not_check_is_repaired(tmp_path, spec):
    broken = GOOD.replace("-> Review\n  uses", "-> Revue\n  uses")
    done = run(spec, tmp_path / "out", script(draft(broken), repairs=[draft()]))
    assert done.repairs == 1 and (tmp_path / "out" / "src" / "main.gmd").is_file()


def test_a_draft_that_never_gets_better_writes_nothing(tmp_path, spec):
    broken = draft(GOOD.replace("-> Review\n  uses", "-> Revue\n  uses"))
    with pytest.raises(G.GenerateError) as e:
        run(spec, tmp_path / "out", script(broken, repairs=[broken]), attempts=2)
    assert "after 2 repair" in str(e.value) and "E002" in str(e.value) and "src/main.gmd" in str(e.value)
    assert not (tmp_path / "out").exists()


def test_an_unapproved_plan_writes_nothing(tmp_path, spec):
    with pytest.raises(G.GenerateError, match="not approved"):
        run(spec, tmp_path / "out", script(), approve=lambda plan: False)
    assert not (tmp_path / "out").exists()


def test_a_folder_with_files_in_it_is_refused(tmp_path, spec):
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "keep.txt").write_text("mine", encoding="utf-8")
    with pytest.raises(G.GenerateError, match="not empty"):
        run(spec, tmp_path / "out", script())
    assert (tmp_path / "out" / "keep.txt").read_text(encoding="utf-8") == "mine"


def test_no_model_access_says_how_to_get_it(tmp_path, spec, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(G.GenerateError, match="--mock"):
        run(spec, tmp_path / "out", None)


# ---------------------------------------------------------------- what a draft may not do
def problems_of(spec, source=GOOD, mock_json=MOCK_JSON):
    files = G.assemble(spec, G.render_skeleton(spec), source, mock_json)
    return G.verify(spec, files)


def test_a_clean_draft_has_no_problems(spec):
    assert problems_of(spec) == []


def test_a_draft_may_not_declare_its_own_tools_or_authority(spec):
    wider = GOOD + '\ncaps everything = [fs.write("**")]\n'
    assert any("declares a `tool` or `caps`" in p for p in problems_of(spec, wider))


def test_a_flow_must_keep_the_specs_signature_and_grant(spec):
    renamed = GOOD.replace("flow review(diff: Text) -> Text", "flow review(diff: Text, extra: Text) -> Text")
    assert any("exactly as in the spec" in p for p in problems_of(spec, renamed))
    ungranted = GOOD.replace("  grants review_authority\n", "")
    assert any("must be declared `grants review_authority`" in p for p in problems_of(spec, ungranted))
    missing = GOOD.replace("flow review(", "flow other(")
    assert any("flow `review` is not declared" in p for p in problems_of(spec, missing))


def test_a_flow_without_a_test_is_a_problem(spec):
    untested = GOOD[:GOOD.index("test \"")]
    assert any(p == "there are no tests: add `test` declarations to src/main.gmd" for p in problems_of(spec, untested))


def test_a_failing_test_is_reported_with_its_message(spec):
    failing = GOOD.replace('== "Touches auth"', '== "something else"')
    assert any(p.startswith('test "high risk waits for approval" fails') for p in problems_of(spec, failing))


def test_the_mock_script_must_match_the_agents(spec):
    assert any("not valid" in p or "not a JSON object" in p for p in problems_of(spec, mock_json="[1]"))
    stray = json.dumps({"assess": ["x"], "ghost": ["y"]})
    assert any("`ghost`, which is not an agent" in p for p in problems_of(spec, mock_json=stray))
    assert any("no answers for agent `assess`" in p for p in problems_of(spec, mock_json="{}"))


def test_the_specs_budget_is_checked_against_the_estimate(spec):
    class Project:
        def estimate(self, name):
            return {"calls": 12, "seconds": 400.0, "cost_usd": 0.9}

    spec.time, spec.cost = "5min", "$0.50"
    found = G._budget_problems(spec, Project())
    assert [p.split(" can ")[1].split(";")[0] for p in found] == ["make 12 model calls", "take 400s", "cost $0.90"]
    spec.calls = spec.time = spec.cost = None
    assert G._budget_problems(spec, Project()) == []


# ---------------------------------------------------------------- the command
def call_main(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(list(argv))
    return code, out.getvalue(), err.getvalue()


def test_gmd_generate_writes_a_project_from_a_spec_and_a_mock(tmp_path):
    spec, mock, out = tmp_path / "spec.toml", tmp_path / "mock.json", tmp_path / "bot"
    spec.write_text(SPEC, encoding="utf-8")
    mock.write_text(json.dumps(script()), encoding="utf-8")
    code, stdout, stderr = call_main("generate", str(spec), str(out), "--mock", str(mock), "--yes")
    assert code == 0, stderr
    assert "generated" in stdout and "Plan: A review flow." in stdout and "experimental" in stdout
    assert (out / "src" / "main.gmd").is_file()
    code, stdout, _ = call_main("check", str(out / "src" / "main.gmd"))
    assert code == 0


def test_gmd_generate_wants_approval_when_nobody_can_answer(tmp_path):
    spec, mock = tmp_path / "spec.toml", tmp_path / "mock.json"
    spec.write_text(SPEC, encoding="utf-8")
    mock.write_text(json.dumps(script()), encoding="utf-8")
    with pytest.raises(SystemExit, match="needs your approval"):
        call_main("generate", str(spec), str(tmp_path / "bot"), "--mock", str(mock))
    assert not (tmp_path / "bot").exists()


def test_the_brief_is_what_the_model_is_given_and_asks_no_model(tmp_path, spec):
    text = G.brief(spec, tmp_path / "bot")
    assert spec.brief() in text and G.GUIDE in text
    assert "caps review_authority = [fs.read]" in text and "tool fs.read(path: Text) -> Text" in text
    assert '"plan_project"' in text and '"write_draft"' in text
    assert not (tmp_path / "bot").exists()


def test_the_brief_runs_the_same_checks_before_any_model(tmp_path, spec):
    (tmp_path / "bot").mkdir()
    (tmp_path / "bot" / "x.txt").write_text("x", encoding="utf-8")
    with pytest.raises(G.GenerateError, match="not empty"):
        G.brief(spec, tmp_path / "bot")


def test_a_script_written_from_the_brief_generates_the_project(tmp_path):
    """The guided skill's path: --brief, then the caller writes the plan and draft as a --mock script, with no repairs."""
    spec, mock, out = tmp_path / "spec.toml", tmp_path / "script.json", tmp_path / "bot"
    spec.write_text(SPEC, encoding="utf-8")
    code, stdout, _ = call_main("generate", str(spec), str(out), "--brief")
    assert code == 0 and "# The language guide" in stdout and not out.exists()
    mock.write_text(json.dumps({"plan_project": [PLAN], "write_draft": [draft()]}), encoding="utf-8")
    code, stdout, stderr = call_main("generate", str(spec), str(out), "--mock", str(mock), "--yes", "--max-attempts", "0")
    assert code == 0, stderr
    assert (out / "src" / "main.gmd").is_file()


def test_with_no_repairs_a_bad_draft_lists_its_problems_and_writes_nothing(tmp_path):
    spec, mock, out = tmp_path / "spec.toml", tmp_path / "script.json", tmp_path / "bot"
    spec.write_text(SPEC, encoding="utf-8")
    mock.write_text(json.dumps({"plan_project": [PLAN], "write_draft": [draft(source="flow review(")]}), encoding="utf-8")
    with pytest.raises(SystemExit, match="after 0 repair"):
        call_main("generate", str(spec), str(out), "--mock", str(mock), "--yes", "--max-attempts", "0")
    assert not out.exists()


def test_gmd_generate_reports_a_bad_spec_without_a_traceback(tmp_path):
    spec = tmp_path / "spec.toml"
    spec.write_text('[project]\nname = "x"\n', encoding="utf-8")
    with pytest.raises(SystemExit, match="the spec has problems"):
        call_main("generate", str(spec), str(tmp_path / "bot"), "--yes")


# ---------------------------------------------------------------- adding to an existing project (--add)
OTHER = '''// the project's own flow
agent hello(name: Text) -> Text
  { "Greet {name}." }

flow greet(name: Text) -> Text
{
  return hello(name)
}

test "greets" {
  mock hello(n) = "hi"
  expect greet("x") == "hi"
}
'''


@pytest.fixture
def existing(tmp_path):
    """An existing project with a flow, a test, its own mock and a README that must survive untouched."""
    root = tmp_path / "proj"
    (root / "src").mkdir(parents=True)
    (root / "ganymede.toml").write_text('[project]\nname = "mine"\nlanguage = "1"\n', encoding="utf-8")
    (root / "src" / "main.gmd").write_text(OTHER, encoding="utf-8")
    (root / "mock.json").write_text('{"hello": ["hi"]}', encoding="utf-8")
    (root / "README.md").write_text("mine", encoding="utf-8")
    return root


def snapshot(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def test_adding_puts_the_new_flows_in_files_of_their_own_and_touches_nothing_else(existing, spec):
    before = snapshot(existing)
    done = run(spec, existing, script(), add=True)
    after = snapshot(existing)
    assert all(after[k] == v for k, v in before.items()), "an existing file was changed"
    new = sorted(set(after) - set(before))
    assert new == sorted(["src/review_bot.gmd", "src/review_bot_tools.gmd", "review_bot.mock.json",
                          "generate.review_bot.lock.json", "tools/__init__.py", "tools/fs_read.py"])
    assert done.main == "src/review_bot.gmd" and sorted(done.files) == new
    assert 'import "review_bot_tools.gmd"' in (existing / "src" / "review_bot.gmd").read_text(encoding="utf-8")
    lock = json.loads((existing / "generate.review_bot.lock.json").read_text(encoding="utf-8"))
    assert lock["added_to_existing_project"] is True and lock["spec_sha256"] == spec.digest
    with ganymede_flow.load(existing) as project:                     # both sets of flows live in one project
        assert all(not [d for d in ds if d.is_error] for ds in project.check().values())
        assert sorted(project.flows()) == ["greet", "review"]
        assert all(r.passed for r in project.test()) and len(project.test()) == 2


def test_an_added_flow_runs_with_its_own_mock(existing, spec):
    run(spec, existing, script(), add=True)
    assert ganymede_flow.run(existing, "review", "a diff", mock=existing / "review_bot.mock.json") == "Looks fine"


def test_adding_is_checked_beside_the_projects_own_manifest(existing, spec):
    (existing / "ganymede.toml").write_text(
        '[project]\nname = "mine"\nlanguage = "1"\n[models]\ndefault = "claude-sonnet-5-5"\nsmall = "claude-haiku-5-5"\n',
        encoding="utf-8")
    uses_alias = GOOD.replace("agent assess(diff: Text) -> Review\n", "agent assess(diff: Text) -> Review\n  model small\n")
    run(spec, existing, script(draft(uses_alias)), add=True)        # `small` exists only in this project's manifest


def test_a_draft_that_is_not_good_enough_adds_nothing(existing, spec):
    before = snapshot(existing)
    broken = draft(GOOD.replace("-> Review\n  uses", "-> Revue\n  uses"))
    with pytest.raises(G.GenerateError) as e:
        run(spec, existing, script(broken, repairs=[broken]), attempts=1, add=True)
    assert "src/review_bot.gmd" in str(e.value)                         # problems name the file it would have written
    assert snapshot(existing) == before


def test_adding_never_overwrites_a_file_it_would_write(existing, spec):
    (existing / "src").joinpath("review_bot.gmd").write_text("// mine", encoding="utf-8")
    with pytest.raises(G.GenerateError, match="already has src/review_bot.gmd"):
        run(spec, existing, script(), add=True)
    assert (existing / "src" / "review_bot.gmd").read_text(encoding="utf-8") == "// mine"
    assert not (existing / "review_bot.mock.json").exists()


def test_adding_refuses_a_flow_name_the_project_already_has(existing, spec):
    (existing / "src" / "main.gmd").write_text(OTHER.replace("greet", "review"), encoding="utf-8")
    with pytest.raises(G.GenerateError, match=r"already has a flow named `review` \(in src/main.gmd\)"):
        run(spec, existing, script(), add=True)


def test_adding_needs_a_project_to_add_to(tmp_path, spec):
    (tmp_path / "plain").mkdir()
    with pytest.raises(G.GenerateError, match="no ganymede.toml"):
        run(spec, tmp_path / "plain", script(), add=True)
    with pytest.raises(G.GenerateError, match="no ganymede.toml"):
        run(spec, tmp_path / "missing", script(), add=True)


def test_adding_keeps_the_projects_own_tools_marker(existing, spec):
    (existing / "tools").mkdir()
    (existing / "tools" / "__init__.py").write_text("# mine", encoding="utf-8")
    run(spec, existing, script(), add=True)
    assert (existing / "tools" / "__init__.py").read_text(encoding="utf-8") == "# mine"
    assert (existing / "tools" / "fs_read.py").is_file()


def test_a_tool_module_that_exists_is_not_overwritten(existing, spec):
    (existing / "tools").mkdir()
    (existing / "tools" / "fs_read.py").write_text("def run(path): return 'mine'", encoding="utf-8")
    with pytest.raises(G.GenerateError, match="tools/fs_read.py"):
        run(spec, existing, script(), add=True)


def test_without_add_a_folder_with_files_points_to_the_flag(existing, spec):
    with pytest.raises(G.GenerateError, match="--add"):
        run(spec, existing, script())


def test_gmd_generate_add_from_the_project_folder(existing, tmp_path):
    spec, mock = tmp_path / "spec.toml", tmp_path / "script.json"
    spec.write_text(SPEC, encoding="utf-8")
    mock.write_text(json.dumps(script()), encoding="utf-8")
    old = os.getcwd()
    os.chdir(existing)
    try:
        code, stdout, stderr = call_main("generate", str(spec), "--add", "--mock", str(mock), "--yes")
    finally:
        os.chdir(old)
    assert code == 0, stderr
    assert "added to" in stdout and "src/review_bot.gmd" in stdout and "read src/review_bot.gmd" in stdout
    code, _, _ = call_main("check", str(existing / "src" / "review_bot.gmd"))
    assert code == 0
