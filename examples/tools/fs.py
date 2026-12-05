"""Host tools for the examples. ganymede-flow runs them in a sandboxed Python worker process, limited to what each
tool declares and the calling agent holds (set `mode = "inprocess"` under [host] only to debug a tool)."""
from pathlib import Path


def read(path: str) -> str:
    return Path(path).read_text(encoding="utf-8")


def write(path: str, data: str) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(data, encoding="utf-8")
