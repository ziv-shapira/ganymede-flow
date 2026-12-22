"""`gmd run` arguments: Text as typed, other types as JSON, or `@FILE` to read that JSON from a file (for shells
such as Windows PowerShell 5.1 that cannot pass JSON as an argument).

Run:  python -m pytest tests/cli/test_run_args.py
"""
import json
import os
import sys
import tempfile
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
pytest.importorskip("lark")

from ganymede_flow.checker import Checker  # noqa: E402
from ganymede_flow.parser import parse  # noqa: E402
from ganymede_flow.typeops import TypeEnv  # noqa: E402
from ganymede_flow_cli.commands.run_resume import _coerce_args  # noqa: E402

SRC = 'type Item = { id: Text }\nflow f(items: [Item] max 3, name: Text) -> Text { return name }'


def coerce(*raw):
    chk = Checker(parse(SRC))
    assert [d for d in chk.run() if d.is_error] == []
    return _coerce_args(chk.callables["f"], list(raw), TypeEnv(chk.types))


def test_json_is_read_from_a_file_and_text_starting_with_at_is_kept():
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "items.json"
        path.write_text(json.dumps([{"id": "a"}, {"id": "b"}]), encoding="utf-8")
        assert coerce(f"@{path}", "@alice") == {"items": [{"id": "a"}, {"id": "b"}], "name": "@alice"}


def test_a_file_with_a_byte_order_mark_is_read():
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "items.json"
        path.write_text('[{"id": "a"}]', encoding="utf-8-sig")         # what Windows PowerShell 5.1 writes
        assert coerce(f"@{path}", "x")["items"] == [{"id": "a"}]


def test_a_missing_file_and_a_file_that_does_not_fit_are_clean_errors():
    with pytest.raises(SystemExit, match="argument `items`: cannot read"):
        coerce("@no-such-file.json", "x")
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "items.json"
        path.write_text('[{"id": "a"}, {"id": "b"}, {"id": "c"}, {"id": "d"}]', encoding="utf-8")
        with pytest.raises(SystemExit, match="must be JSON matching its type"):
            coerce(f"@{path}", "x")                                      # four items, at most three


def test_a_text_argument_outside_its_limits_is_a_clean_error():
    chk = Checker(parse('flow f(id: Text matching "^T-[0-9]+$") -> Text { return id }'))
    assert [d for d in chk.run() if d.is_error] == []
    flow, tenv = chk.callables["f"], TypeEnv(chk.types)
    assert _coerce_args(flow, ["T-101"], tenv) == {"id": "T-101"}
    with pytest.raises(SystemExit, match="argument `id`: .*does not match the pattern"):
        _coerce_args(flow, ["nope"], tenv)
