# Helpers shared by every command-line runner the Airflow DAGs start under /opt/ml-venv: print the one-line JSON
# summary the DAG parses (always the LAST stdout line) and end the process promptly once all work is committed.

from __future__ import annotations

import json
import logging
import os
import sys
from typing import Any


def print_summary(result: dict[str, Any]) -> None:
    # One JSON object on one line; dates and other non-JSON values are written as text.
    print(json.dumps(result, default=str, sort_keys=True))


def exit_now(code: int) -> None:
    # Flush every output, then end the process at once. All lake writes are already committed by now; skipping
    # native-library teardown avoids a rare hang in pyarrow's thread-pool shutdown at interpreter exit, which
    # would otherwise leave the Airflow task stuck until its timeout.
    sys.stdout.flush()
    sys.stderr.flush()
    logging.shutdown()
    os._exit(code)
