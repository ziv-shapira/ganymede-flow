"""Tools for the rattle-prover example. Each runs in a worker limited to what its caller holds: here, reading the crate,
writing in crate/proofs, and starting `bazel`. Bazel itself, once started, is outside that limit (see README.md)."""
import subprocess
from pathlib import Path

REPORT_CHARS = 6000


def read(path: str) -> str:
    return Path(path).read_text(encoding="utf-8")


def write(path: str, text: str) -> None:
    Path(path).write_text(text, encoding="utf-8", newline="\n")


def build() -> dict:
    """Build the crate, which also checks its proofs. Only Bazel's "the build failed" (1) counts as "not proved yet":
    any other failure is a problem with the setup, and asking a model for another proof would only waste money."""
    try:
        done = subprocess.run(["bazel", "build", "//:refund"], cwd="crate", capture_output=True, text=True,
                              encoding="utf-8", errors="replace")
    except FileNotFoundError:
        raise RuntimeError("`bazel` was not found: a real run needs Linux, Rattle and Bazelisk (see README.md). "
                           "`gmd test` needs none of them") from None
    report = (done.stdout + done.stderr).strip()[-REPORT_CHARS:]
    if done.returncode not in (0, 1):
        raise RuntimeError(f"bazel stopped with exit code {done.returncode}, which is not about the proof: {report}")
    return {"proved": done.returncode == 0, "report": report}
