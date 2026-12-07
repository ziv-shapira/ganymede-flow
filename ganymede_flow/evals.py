"""`gmd eval`: run a flow over a file of cases, score each result, and compare with an earlier eval.

Each case is a JSON object whose keys name the flow's parameters (other keys are kept for the scorer, as expected
answers say). Every case is an ordinary journaled run, with the real model unless a mock script is given; with
`repeat`, each case is run that many times, to see how much its score varies. Each scorer is a flow returning
Float in 0.0..1.0; it gets its parameters by name from the case, plus `result` (what the flow returned). Every
run is scored by every scorer. A run whose flow or one of whose scorers does not finish scores 0.0 with every
scorer and counts as a failure.
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from .errors import GanymedeError
from .journal_store import JournalStore
from .runner import RunOptions, cancel_run, start_run
from .trace import Tracer
from .typeops import TypeEnv, ValidationError
from .values import to_jsonable


class EvalError(GanymedeError):
    """An eval that cannot start: bad cases, a scorer that does not fit, or a budget the worst case exceeds."""


@dataclass
class EvalRun:
    """One run of the flow on a case, scored by every scorer."""
    status: str = "done"              # done | failed (the flow or a scorer did not finish)
    scores: dict = field(default_factory=dict)          # scorer -> score; 0.0 for each when the run failed
    result: Any = None
    message: str = ""
    run_id: Optional[str] = None
    cost_usd: Optional[float] = None  # the flow's run and its scorers' together; None if no call was priced

    @property
    def score(self) -> float:
        return _mean(list(self.scores.values()))


@dataclass
class EvalCase:
    index: int                        # its line in the cases file (or its place in the list), from 1
    input: dict
    runs: list = field(default_factory=list)            # EvalRun, `repeat` of them

    @property
    def status(self) -> str:
        return "done" if all(r.status == "done" for r in self.runs) else "failed"

    @property
    def score(self) -> float:
        """The mean over its runs of each run's mean over the scorers."""
        return _mean([r.score for r in self.runs])

    @property
    def scores(self) -> dict:
        """Each scorer's mean over the runs."""
        return {s: _mean([r.scores[s] for r in self.runs]) for s in (self.runs[0].scores if self.runs else {})}

    @property
    def spread(self) -> float:
        """How much `score` varies between runs: the standard deviation of the runs' scores (0.0 for one run)."""
        return _stdev([r.score for r in self.runs])

    @property
    def result(self) -> Any:
        return self.runs[0].result if self.runs else None

    @property
    def run_id(self) -> Optional[str]:
        return self.runs[0].run_id if self.runs else None

    @property
    def message(self) -> str:
        return next((r.message for r in self.runs if r.message), "")

    @property
    def cost_usd(self) -> Optional[float]:
        costs = [r.cost_usd for r in self.runs if r.cost_usd is not None]
        return sum(costs) if costs else None

    def to_json(self) -> dict:
        return {"index": self.index, "input": self.input, "status": self.status, "score": self.score,
                "scores": self.scores, "spread": self.spread, "result": self.result, "message": self.message,
                "run_id": self.run_id, "cost_usd": self.cost_usd, "runs": [asdict(r) for r in self.runs]}


def _mean(xs: list) -> float:
    return sum(xs) / len(xs) if xs else 0.0


def _stdev(xs: list) -> float:
    """The population standard deviation: how far scores of the same case fall from their mean."""
    if len(xs) < 2:
        return 0.0
    m = _mean(xs)
    return (sum((x - m) ** 2 for x in xs) / len(xs)) ** 0.5


@dataclass
class EvalResult:
    flow: str
    scorers: list                     # the scorer flows' names, in the order given
    repeat: int = 1                   # runs per case
    cases: list = field(default_factory=list)          # EvalCase, in the order of the cases
    baseline: Optional[dict] = None   # {"mean", "means": {scorer: mean}, "scores": {index: score}} compared against

    @property
    def mean(self) -> float:
        return _mean([c.score for c in self.cases])

    @property
    def means(self) -> dict:
        """Each scorer's mean over all cases."""
        return {s: _mean([c.scores[s] for c in self.cases]) for s in self.scorers}

    @property
    def spread(self) -> dict:
        """For each scorer, how much its score of a case varies between runs: the mean over the cases of the
        standard deviation of their runs' scores. All 0.0 with `repeat=1`."""
        return {s: _mean([_stdev([r.scores[s] for r in c.runs]) for c in self.cases]) for s in self.scorers}

    @property
    def failures(self) -> int:
        """How many runs did not finish (the flow or a scorer failed, or the run stopped to wait)."""
        return sum(r.status != "done" for c in self.cases for r in c.runs)

    @property
    def cost_usd(self) -> Optional[float]:
        costs = [c.cost_usd for c in self.cases if c.cost_usd is not None]
        return sum(costs) if costs else None

    def changes(self) -> list:
        """Cases whose score differs from the baseline's for the same case: (index, before, after)."""
        if not self.baseline:
            return []
        before = self.baseline["scores"]
        return [(c.index, before[c.index], c.score) for c in self.cases
                if c.index in before and abs(before[c.index] - c.score) > 1e-9]

    def to_json(self) -> dict:
        return {"flow": self.flow, "scorers": self.scorers, "repeat": self.repeat, "mean": self.mean,
                "means": self.means, "spread": self.spread, "failures": self.failures, "cost_usd": self.cost_usd,
                "cases": [c.to_json() for c in self.cases]}

    def save(self, path) -> None:
        Path(path).write_text(json.dumps(self.to_json(), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def load_baseline(path) -> dict:
    """An earlier eval's saved results (`--out`), as {"mean", "means": {scorer: mean}, "scores": {index: score}}."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return {"mean": float(data["mean"]), "means": {str(k): float(v) for k, v in data.get("means", {}).items()},
                "scores": {int(c["index"]): float(c["score"]) for c in data["cases"]}}
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        raise EvalError(f"cannot read the baseline {path}: {e}") from None


def load_cases(path) -> list:
    """The cases of a JSONL file: one JSON object per line (blank lines are skipped), as (line, object)."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError as e:
        raise EvalError(f"cannot read the cases file: {e}") from None
    out = []
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            case = json.loads(line)
        except ValueError as e:
            raise EvalError(f"{path}, line {n}: not JSON ({e})") from None
        if not isinstance(case, dict):
            raise EvalError(f"{path}, line {n}: each case is a JSON object whose keys name the flow's parameters")
        out.append((n, case))
    if not out:
        raise EvalError(f"{path} has no cases")
    return out


def check_eval(chk, flow, scorers: list, cases: list) -> None:
    """Refuse, before anything runs, a scorer that is not a flow returning Float, or a case that leaves out one
    of the flow's or a scorer's parameters."""
    types = TypeEnv(chk.types)
    for scorer in scorers:
        if types.base_name(scorer.ret) != "Float":
            raise EvalError(f"the scorer `{scorer.name}` must return Float (a score in 0.0..1.0)")
    for n, case in cases:
        for who, names in ((f"flow `{flow.name}`", [p.name for p in flow.params]),
                           *((f"scorer `{s.name}`", [p.name for p in s.params if p.name != "result"])
                             for s in scorers)):
            missing = [x for x in names if x not in case]
            if missing:
                raise EvalError(f"case on line {n} has no {', '.join(missing)} (needed by {who})")


def check_scorers(scorers: list) -> None:
    names = [s.name for s in scorers]
    if not names:
        raise EvalError("an eval needs at least one scorer")
    twice = sorted({n for n in names if names.count(n) > 1})
    if twice:
        raise EvalError(f"the scorer {', '.join(f'`{n}`' for n in twice)} is given more than once")


def check_repeat(repeat) -> int:
    if isinstance(repeat, bool) or not isinstance(repeat, int) or not 1 <= repeat <= 100:
        raise EvalError(f"repeat is how many times to run each case, from 1 to 100, not {repeat!r}")
    return repeat


def check_budget(estimator, flow, scorers: list, n: int, budget_usd: Optional[float], repeat: int = 1) \
        -> Optional[float]:
    """The eval's worst-case cost in USD (`gmd estimate` of the flow and every scorer, times the cases and the
    runs per case), or None if some model has no price. With `budget_usd`, EvalError if that worst case is over
    it or cannot be known."""
    costs = [estimator.flow(d, cap=False).cost for d in (flow, *scorers)]
    worst = None if any(c is None for c in costs) else sum(costs) * n * repeat / 1_000_000
    if budget_usd is not None:
        if worst is None:
            raise EvalError("a budget was given, but a model the flow or a scorer may call has no price, so the "
                            "eval's worst case is not known (add [prices.\"<model>\"] to ganymede.toml)")
        if worst > budget_usd:
            runs = f"{n} cases" + (f" × {repeat} runs" if repeat > 1 else "")
            raise EvalError(f"not starting: {runs} could cost up to ${worst:.4f} (worst case of the flow and "
                            f"the scorers), over the budget of ${budget_usd:.4f}")
    return worst


def parse_usd(text: str) -> float:
    """`$5`, `5`, `0.25` as USD."""
    try:
        value = float(str(text).strip().lstrip("$"))
    except ValueError:
        raise EvalError(f"a budget is an amount in USD, like $5 or 0.25, not `{text}`") from None
    if value < 0:
        raise EvalError("a budget cannot be negative")
    return value


def _bind(chk, decl, values: dict) -> dict:
    types, out = TypeEnv(chk.types), {}
    for p in decl.params:
        v = values[p.name]
        out[p.name] = v if types.is_text(p.type) and isinstance(v, str) else types.validate(p.type, v, path=p.name)
    return out


def run_eval(journal: JournalStore, chk, flow, scorers: list, cases: list, *, source: str, file_path, base_dirs,
             provider: Callable[[], Any], opts: RunOptions, baseline: Optional[dict] = None, repeat: int = 1,
             on_case: Optional[Callable] = None) -> EvalResult:
    """Run `flow` `repeat` times on every case and score each run with every scorer (all checked flows of
    `chk`). `provider()` gives the model access for one run. A run that stops to wait (for a person, an event or
    time) is cancelled: an eval does not wait. `on_case(case)` is called after each case."""
    check_scorers(scorers)
    check_repeat(repeat)
    check_eval(chk, flow, scorers, cases)
    out = EvalResult(flow.name, [s.name for s in scorers], repeat, baseline=baseline)

    def one(decl, args) -> tuple:
        tracer = Tracer(enabled=False)
        o = start_run(journal, chk, decl, args, source, file_path, base_dirs, provider(), tracer, opts)
        if o.status == "suspended":
            cancel_run(journal, o.run_id)
            o.message = f"it stopped to wait ({o.kind or 'approval'}); an eval does not wait, so it was cancelled"
        return o, None if tracer.cost_micro is None else tracer.cost_micro / 1_000_000

    def scored(case: dict) -> EvalRun:
        r = EvalRun(scores={s.name: 0.0 for s in scorers})
        try:
            o, r.cost_usd = one(flow, _bind(chk, flow, case))
            r.run_id = o.run_id
            if o.status != "done":
                r.status, r.message = "failed", f"the flow {o.status}: {o.message.partition(chr(10))[0]}"
                return r
            r.result = to_jsonable(o.result)
            got = {}
            for scorer in scorers:
                s, cost = one(scorer, _bind(chk, scorer, {**case, "result": r.result}))
                if cost is not None:
                    r.cost_usd = (r.cost_usd or 0) + cost
                score = to_jsonable(s.result) if s.status == "done" else None
                if s.status != "done":
                    r.status, r.message = "failed", f"the scorer `{scorer.name}` {s.status}: " \
                                                    f"{s.message.partition(chr(10))[0]}"
                elif not isinstance(score, (int, float)) or not 0.0 <= score <= 1.0:
                    r.status, r.message = "failed", f"the scorer `{scorer.name}` returned {score!r}, not a score " \
                                                    f"in 0.0..1.0"
                if r.status != "done":
                    return r                       # a failed run scores 0.0 with every scorer
                got[scorer.name] = float(score)
            r.scores = got
        except ValidationError as e:
            r.status, r.message = "failed", f"the case does not fit: {e}"
        return r

    for n, case in cases:
        c = EvalCase(n, case, [scored(case) for _ in range(repeat)])
        out.cases.append(c)
        if on_case is not None:
            on_case(c)
    return out
