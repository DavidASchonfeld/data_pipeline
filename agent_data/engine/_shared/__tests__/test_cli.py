# Tests for the shared runner helpers: the JSON summary line and the prompt process exit.

from __future__ import annotations

import json
from datetime import date

from agent_data.engine._shared import cli


def test_print_summary_writes_one_sorted_json_line(capsys):
    cli.print_summary({"b": 1, "a": date(2024, 1, 2)})
    out = capsys.readouterr().out
    assert out.count("\n") == 1
    assert json.loads(out) == {"a": "2024-01-02", "b": 1}


def test_exit_now_flushes_then_ends_the_process_with_the_code(monkeypatch):
    calls = []
    monkeypatch.setattr(cli.os, "_exit", lambda code: calls.append(("exit", code)))
    monkeypatch.setattr(cli.logging, "shutdown", lambda: calls.append(("logging", None)))
    cli.exit_now(1)
    assert calls == [("logging", None), ("exit", 1)]
