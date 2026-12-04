"""`gmd eval`: run a flow over a file of cases, score each result, and compare with an earlier eval.

Each case is a JSON object whose keys name the flow's parameters (other keys are kept for the scorer, as expected
answers say). Every case is an ordinary journaled run, with the real model unless a mock script is given. The
scorer is a flow returning Float in 0.0..1.0; it gets its parameters by name from the case, plus `result` (what
the flow returned). A case whose run or scorer does not finish scores 0.0 and counts as a failure.
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from .errors import GanymedeError
from .journal import Journal
from .runner import RunOptions, cancel_run, start_run
from .trace import Tracer
from .typeops import TypeEnv, ValidationError
from .values import to_jsonable


class EvalError(GanymedeError):
    """An eval that cannot start: bad cases, a scorer that does not fit, or a budget the worst case exceeds."""


@dataclass
class EvalCase:
    index: int                        # its line in the cases file, from 1
    input: dict
    status: str = "done"              # done | failed (the flow or the scorer did not finish)
    score: float = 0.0
    result: Any = None
    message: str = ""
    run_id: Optional[str] = None
    cost_usd: Optional[float] = None  # the flow's run and the scorer's together; None if no call was priced


@dataclass
class EvalResult:
    flow: str
    scorer: str
    cases: list = field(default_factory=list)          # EvalCase, in the order of the cases file
    baseline: Optional[dict] = None   # {"mean": float, "scores": {index: score}} of the eval compared against

    @property
    def mean(self) -> float:
        return sum(c.score for c in self.cases) / len(self.cases) if self.cases else 0.0

    @property
    def failures(self) -> int:
        return sum(c.status != "done" for c in self.cases)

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
        return {"flow": self.flow, "scorer": self.scorer, "mean": self.mean, "failures": self.failures,
                "cost_usd": self.cost_usd, "cases": [asdict(c) for c in self.cases]}

    def save(self, path) -> None:
        Path(path).write_text(json.dumps(self.to_json(), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def load_baseline(path) -> dict:
    """An earlier eval's saved results (`--out`), as {"mean", "scores": {index: score}}."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return {"mean": float(data["mean"]), "scores": {int(c["index"]): float(c["score"]) for c in data["cases"]}}
    except (OSError, ValueError, KeyError, TypeError) as e:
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


def check_eval(chk, flow, scorer, cases: list) -> None:
    """Refuse, before anything runs, a scorer that is not a flow returning Float, or a case that leaves out one
    of the flow's or the scorer's parameters."""
    types = TypeEnv(chk.types)
    if types.base_name(scorer.ret) != "Float":
        raise EvalError(f"the scorer `{scorer.name}` must return Float (a score in 0.0..1.0)")
    for n, case in cases:
        for who, names in ((f"flow `{flow.name}`", [p.name for p in flow.params]),
                           (f"scorer `{scorer.name}`", [p.name for p in scorer.params if p.name != "result"])):
            missing = [x for x in names if x not in case]
            if missing:
                raise EvalError(f"case on line {n} has no {', '.join(missing)} (needed by {who})")


def check_budget(estimator, flow, scorer, n: int, budget_usd: Optional[float]) -> Optional[float]:
    """The eval's worst-case cost in USD (`gmd estimate` of the flow and the scorer, times the cases), or None if
    some model has no price. With `budget_usd`, EvalError if that worst case is over it or cannot be known."""
    a, b = estimator.flow(flow, cap=False), estimator.flow(scorer, cap=False)
    worst = None if a.cost is None or b.cost is None else (a.cost + b.cost) * n / 1_000_000
    if budget_usd is not None:
        if worst is None:
            raise EvalError("a budget was given, but a model the flow or the scorer may call has no price, so the "
                            "eval's worst case is not known (add [prices.\"<model>\"] to ganymede.toml)")
        if worst > budget_usd:
            raise EvalError(f"not starting: {n} cases could cost up to ${worst:.4f} (worst case of the flow and "
                            f"the scorer), over the budget of ${budget_usd:.4f}")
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


def run_eval(journal: Journal, chk, flow, scorer, cases: list, *, source: str, file_path, base_dirs,
             provider: Callable[[], Any], opts: RunOptions, baseline: Optional[dict] = None,
             on_case: Optional[Callable] = None) -> EvalResult:
    """Run `flow` on every case and score it with `scorer` (both checked flows of `chk`). `provider()` gives the
    model access for one run. A run that stops to wait (for a person, an event or time) is cancelled: an eval
    does not wait. `on_case(case)` is called after each."""
    check_eval(chk, flow, scorer, cases)
    out = EvalResult(flow.name, scorer.name, baseline=baseline)

    def one(decl, args) -> tuple:
        tracer = Tracer(enabled=False)
        o = start_run(journal, chk, decl, args, source, file_path, base_dirs, provider(), tracer, opts)
        if o.status == "suspended":
            cancel_run(journal, o.run_id)
            o.message = f"it stopped to wait ({o.kind or 'approval'}); an eval does not wait, so it was cancelled"
        return o, None if tracer.cost_micro is None else tracer.cost_micro / 1_000_000

    for n, case in cases:
        c = EvalCase(n, case)
        try:
            o, c.cost_usd = one(flow, _bind(chk, flow, case))
            c.run_id = o.run_id
            if o.status != "done":
                c.status, c.message = "failed", f"the flow {o.status}: {o.message.partition(chr(10))[0]}"
            else:
                c.result = to_jsonable(o.result)
                s, cost = one(scorer, _bind(chk, scorer, {**case, "result": c.result}))
                if cost is not None:
                    c.cost_usd = (c.cost_usd or 0) + cost
                score = to_jsonable(s.result) if s.status == "done" else None
                if s.status != "done":
                    c.status, c.message = "failed", f"the scorer {s.status}: {s.message.partition(chr(10))[0]}"
                elif not isinstance(score, (int, float)) or not 0.0 <= score <= 1.0:
                    c.status, c.message = "failed", f"the scorer returned {score!r}, not a score in 0.0..1.0"
                else:
                    c.score = float(score)
        except ValidationError as e:
            c.status, c.message = "failed", f"the case does not fit: {e}"
        out.cases.append(c)
        if on_case is not None:
            on_case(c)
    return out
