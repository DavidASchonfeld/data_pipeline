# Tests for the Silver command-line runner: modes, JSON summary on stdout, exit codes, and a real subprocess.

from __future__ import annotations

import json

import pytest

from agent_data.domains.edgar import run_silver
from agent_data.domains.edgar.__tests__.filings import ten_k
from agent_data.domains.edgar.__tests__.test_silver import land
from agent_data.engine.lake.delta_store import DeltaLakeStore
from agent_data.engine.parse.html_bs4 import Bs4HtmlParser


@pytest.fixture
def lake(tmp_path) -> DeltaLakeStore:
    return DeltaLakeStore(str(tmp_path / "lake"))


def _last_json(capsys) -> dict:
    return json.loads(capsys.readouterr().out.strip().splitlines()[-1])


def test_parse_mode_prints_a_summary_and_exits_zero(lake, capsys):
    land(lake, "0001-24-000001", ten_k())
    assert run_silver.main([], lake=lake, parser=Bs4HtmlParser()) == 0
    out = _last_json(capsys)
    assert out["mode"] == "parse" and out["parsed"] == 1 and out["verify"]["ok"]


def test_verify_only_needs_no_parser_and_fails_when_filings_are_unparsed(lake, capsys):
    land(lake, "0001-24-000002", ten_k())
    assert run_silver.main(["--verify-only"], lake=lake) == 1
    assert _last_json(capsys)["verify"]["problems"] == ["not parsed yet: 0001-24-000002"]


def test_parsing_only_some_accessions_is_still_ok(lake, capsys):
    land(lake, "0001-24-000003", ten_k())
    land(lake, "0001-24-000004", ten_k(), ticker="MSFT")
    assert run_silver.main(["--accessions", "0001-24-000003"], lake=lake, parser=Bs4HtmlParser()) == 0
    assert _last_json(capsys)["parsed"] == 1


def test_a_config_error_is_reported_as_json(clean_env, capsys):
    clean_env.setenv("PARSER", "nope")
    assert run_silver.main([]) == 1
    out = _last_json(capsys)
    assert out["mode"] == "error" and "PARSER" in out["error"]


def test_bad_arguments_are_rejected():
    with pytest.raises(SystemExit):
        run_silver.parse_args(["--reparse", "--verify-only"])
    with pytest.raises(SystemExit):
        run_silver.parse_args(["--batch-size", "0"])


def test_module_entry_point_exits_cleanly_in_a_real_subprocess(tmp_path):
    # End to end: python -m ... must return promptly with the JSON line and the right exit code.
    import os
    import subprocess
    import sys

    env = {**os.environ, "LAKE_URI": str(tmp_path / "lake"), "PLATFORM_PROFILE": "local"}
    result = subprocess.run([sys.executable, "-m", "agent_data.domains.edgar.run_silver"],
                            capture_output=True, text=True, timeout=60, env=env, cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    out = json.loads(result.stdout.strip().splitlines()[-1])
    assert out["mode"] == "parse" and out["bronze_filings"] == 0
