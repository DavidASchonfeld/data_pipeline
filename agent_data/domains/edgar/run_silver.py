# Command-line runner for the Silver parse. The Airflow DAG runs it as a subprocess under /opt/ml-venv right
# after the Bronze ingest (so BeautifulSoup and delta-rs never load inside the scheduler process); it also runs
# on a laptop for the local profile.
#   python -m agent_data.domains.edgar.run_silver                         # parse every new or changed filing
#   python -m agent_data.domains.edgar.run_silver --reparse               # parse every filing again
#   python -m agent_data.domains.edgar.run_silver --accessions 0000320193-24-000123
#   python -m agent_data.domains.edgar.run_silver --verify-only           # audit Silver without parsing
# Logs go to stderr; the LAST stdout line is one JSON summary the DAG parses. Exit 0 = clean, 1 = something failed.
# A quarantined filing is a data outcome (listed in the summary and in silver/filings), not a failure.

from __future__ import annotations

import argparse
import logging
import sys
import uuid
from collections.abc import Sequence
from dataclasses import asdict
from datetime import datetime, timezone
from typing import Any

from agent_data import platform
from agent_data.domains.edgar.silver import DEFAULT_BATCH_SIZE, build_silver, verify_silver
from agent_data.engine._shared.cli import exit_now, print_summary
from agent_data.engine._shared.errors import AgentDataError
from agent_data.engine.lake.base import LakeStore
from agent_data.engine.parse.base import Parser


def parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    # The runner's options; defaults cover the scheduled weekly run.
    parser = argparse.ArgumentParser(description="Parse Bronze 10-K filings into the Silver lake layer.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--reparse", action="store_true", help="parse every selected filing again, even if current")
    mode.add_argument("--verify-only", action="store_true", help="check Silver consistency without parsing")
    parser.add_argument("--accessions", nargs="+", help="only these accession numbers (default: all of Bronze)")
    parser.add_argument("--batch-size", type=int, default=DEFAULT_BATCH_SIZE,
                        help="filings per lake commit (default: %(default)s)")
    args = parser.parse_args(argv)
    if args.batch_size < 1:
        parser.error("--batch-size must be at least 1")
    return args


def run(args: argparse.Namespace, lake: LakeStore, parser: Parser | None) -> dict[str, Any]:
    # Do the requested mode and return the summary dict (the caller prints it and picks the exit code).
    if args.verify_only:
        report = verify_silver(lake)
        return {"mode": "verify", "ok": report["ok"], "verify": report}
    if parser is None:
        raise AgentDataError("A parser is required to build Silver")
    lake.check_writable()   # fail fast with an access hint before reading any filing
    run_id = f"{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}-{uuid.uuid4().hex[:8]}"
    summary = build_silver(lake, parser, run_id, accessions=args.accessions, reparse=args.reparse,
                           batch_size=args.batch_size)
    report = verify_silver(lake)
    # A partial run (--accessions) leaves other filings unparsed on purpose, so only it skips that check.
    ok_verify = report["ok"] or (bool(args.accessions) and _only_unparsed(report))
    return {"mode": "parse", "ok": not summary.failures and ok_verify, **asdict(summary), "verify": report}


def _only_unparsed(report: dict[str, Any]) -> bool:
    # True when every verify problem is just "not parsed yet" (expected after parsing only some filings).
    return report["problem_count"] <= len(report["problems"]) and all(
        p.startswith("not parsed yet:") for p in report["problems"])


def main(argv: Sequence[str] | None = None, *, lake: LakeStore | None = None, parser: Parser | None = None) -> int:
    # Entry point: set up stderr logging, build the lake and parser from settings, run, print the JSON summary.
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(levelname)s %(name)s: %(message)s")
    args = parse_args(argv)
    try:
        settings = platform.load_settings() if lake is None or (parser is None and not args.verify_only) else None
        lake = lake or platform.get_lake(settings)
        parser = parser or (None if args.verify_only else platform.get_parser(settings))
        result = run(args, lake, parser)
    except AgentDataError as exc:
        # Known failure (config, lake, parser setup): same JSON shape so the DAG can always parse it.
        result = {"mode": "error", "ok": False, "error": f"{type(exc).__name__}: {exc}"}
    print_summary(result)
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    exit_now(main())
