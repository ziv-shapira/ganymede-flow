"""Runtime errors raised while executing a flow."""


class GanymedeError(Exception):
    """Base class for everything that can stop a run."""


class FlowFail(GanymedeError):
    """The flow executed a `fail "..."` statement (or a human declined)."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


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
    """The run is waiting for a human; it can be resumed later from the journal."""

    def __init__(self, run_id: str, step: int, value):
        super().__init__(f"run {run_id} is waiting for approval at step {step}")
        self.run_id, self.step, self.value = run_id, step, value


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
