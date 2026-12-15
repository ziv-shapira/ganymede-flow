"""Runtime errors raised while executing a flow."""
from typing import Optional


class GanymedeError(Exception):
    """Base class for everything that can stop a run."""


class FlowFail(GanymedeError):
    """The flow executed a `fail "..."` statement (or a human declined).

    `kind` is what `try` reports for it (`flow_failed` or `declined`); `catchable=False` marks a failure that is
    about the setup rather than the flow (no one to ask), which `try` must not hide."""

    def __init__(self, message: str, kind: str = "flow_failed", catchable: bool = True):
        super().__init__(message)
        self.message, self.kind, self.catchable = message, kind, catchable


class ToolFailure(FlowFail):
    """A mocked tool call that fails as a real tool that raised or timed out would: `try` sees `tool_error`.

    Raised by `fail tool_error("...")` in a tool's mock, and by a `FlowTester` mock of a tool, either raised from a
    callable or given as one of its answers: `tester.mock("fetch", ToolFailure("429"), "ok")`."""

    def __init__(self, message: str):
        super().__init__(str(message), kind="tool_error")


class RuntimeFlowError(GanymedeError):
    """The interpreter hit something the checker should have prevented, or an unsupported feature."""


class ValidationFailure(GanymedeError):
    """An agent kept returning output that does not match its declared type."""

    def __init__(self, agent: str, detail: str, output: str):
        super().__init__(f"agent `{agent}` returned invalid output: {detail}")
        self.agent, self.detail, self.output = agent, detail, output


class ProviderError(GanymedeError):
    """The model provider failed (network, auth, rate limit, ...)."""


class Suspended(GanymedeError):
    """The run is waiting (for a person, an event or a time); it can be resumed later from the journal.

    `kind`: approval | review | input (`human.ask`) | event | time. `until`: when a timed wait ends (Unix time)."""

    def __init__(self, run_id: str, step, value, kind: str = "approval", until: Optional[float] = None):
        what = {"input": "an answer", "time": "a time to pass",
                "event": f"event `{value.get('event')}`" if isinstance(value, dict) else "an event"}.get(kind, "approval")
        super().__init__(f"run {run_id} is waiting for {what} at step {step}")
        self.run_id, self.step, self.value, self.kind, self.until = run_id, step, value, kind, until


class Cancelled(GanymedeError):
    """The run was cancelled (`gmd cancel`, `POST /runs/{id}/cancel`, `Project.cancel`). Final; `try` never
    catches it."""


class LeaseLost(Cancelled):
    """Another process took the run over (this one's lease ran out: it was paused, or could not reach the journal).
    Like a cancel, it stops the run at its next step, but this process writes nothing more: the run is not its
    own any more."""


class RunBusy(GanymedeError):
    """A run cannot be resumed now: another process is working on it (or this one already is)."""


class ExpectFailed(GanymedeError):
    """An `expect` in a test was false. `try` never catches it."""

    def __init__(self, message: str, line: int = 0):
        super().__init__(message)
        self.line = line


class MockError(GanymedeError):
    """A test's mock gave something its call cannot take (a value that breaks a limit, a person's answer of the
    wrong kind). `try` never catches it: the test, not the flow, is wrong."""


class StateMismatch(GanymedeError):
    """A thread holds a value of a `state` that no longer fits the type the run declares (the source changed).
    `try` never catches it; the run stays resumable once the value is cleared or set anew."""


class AmbiguousEffect(GanymedeError):
    """A step was interrupted after possibly causing side effects; re-running it needs an explicit --rerun."""


class ReplayMismatch(GanymedeError):
    """Replay diverged from the journal: the flow asked for a different effect than the one recorded."""


class BudgetExceeded(GanymedeError):
    """A `within` budget was (or, for the next model call, could be) exceeded.

    `depth` is the nesting depth of the scope that tripped; an `on_exceed` handler catches a breach of
    its own scope or of any scope opened inside it, never of an enclosing one.
    """

    def __init__(self, label: str, depth: int, dimension: str, message: str):
        super().__init__(message)
        self.label, self.depth, self.dimension, self.message = label, depth, dimension, message

    def to_record(self) -> dict:
        return {"label": self.label, "depth": self.depth, "dimension": self.dimension, "message": self.message}

    @classmethod
    def from_record(cls, r: dict) -> "BudgetExceeded":
        return cls(r["label"], r["depth"], r["dimension"], r["message"])


class BudgetConfigError(GanymedeError):
    """A budget cannot be enforced because something it needs (e.g. a model price) is not configured."""


class HostError(RuntimeFlowError):
    """Something went wrong running a host tool.

    kind: "tool" (the tool function raised), "crash" (the worker process died), "timeout", "startup"
    (the worker could not be started), or "protocol" (the worker and runtime disagree).
    """

    def __init__(self, kind: str, message: str, error_type: str = "", trace=None):
        super().__init__(message)
        self.kind, self.error_type, self.trace = kind, error_type, list(trace or [])


class RecordedFailure(GanymedeError):
    """A failure that `try` caught in an earlier session, raised again when its step is replayed."""

    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind, self.message = kind, message


def failure_of(e: BaseException):
    """(kind, message) if `try` catches this error, else None.

    Caught: an agent answer still invalid after its retries, a tool that raised, timed out or crashed (or returned
    a value of the wrong type), a person's rejection, and a `fail` in a called flow. Never caught: budget
    breaches (that is `on_exceed`'s job), provider and configuration problems, capability violations, and
    replay errors; those still stop the run, which stays resumable where it was before."""
    from .typeops import ValidationError
    if isinstance(e, RecordedFailure):
        return e.kind, e.message
    if isinstance(e, ValidationFailure):
        return "invalid_answer", str(e)
    if isinstance(e, HostError):
        return ("tool_error", str(e)) if e.kind in ("tool", "timeout", "crash") else None
    if isinstance(e, ValidationError):
        return "tool_error", str(e)
    if isinstance(e, FlowFail):
        return (e.kind, e.message) if e.catchable else None
    return None


class InvalidEdit(GanymedeError):
    """A reviewer's edit (`human.review`) was refused before the run continued: it does not fit the value's
    type, or the run is not waiting for a review. The run is left as it was, still waiting."""
