# EDGAR documents DAG: lands new SEC 10-K filings in the Bronze layer of the lake (S3 on the live box), then
# parses them into the Silver layer.
#
# Weekly, two tasks run agent_data runners as subprocesses under /opt/ml-venv:
#   1. ingest_bronze — asks the SEC which 10-K / 10-K/A filings exist for the tracked companies, skips everything
#      already in bronze/ingestion_log, stores each new filing's raw HTML plus a JSON sidecar (with its SHA-256),
#      and verifies Bronze is consistent. A rerun downloads nothing new.
#   2. parse_silver — parses every new or changed Bronze filing into headings, paragraphs and Markdown tables,
#      labels each with its 10-K item, and accepts it (Items 1A and 7 found) or quarantines it with a reason.
#      A rerun parses nothing new.
# Diagram: docs/agent_data/EDGAR_DOCUMENTS_DAG.md.
#
# GATING: this folder (agent_data_dags/) is only synced to the cluster when GENAI_ENABLED=true (see
# scripts/deploy/sync.sh), the same off-switch genai_dags/ uses. Created PAUSED — unpause after a smoke test.
#
# Heavy imports (delta-rs, requests, pyarrow, bs4) live in the runner subprocesses, NOT here, so DAG parsing stays
# light.

import json
import logging
import subprocess
from datetime import timedelta

import pendulum
from airflow.sdk import dag, task

from alerting import on_failure_alert, on_retry_alert, on_success_alert  # Slack + PVC log alerts (shared)

logger = logging.getLogger(__name__)

# The ml-venv Python and the runner module (agent_data is pip-installed into ml-venv in the Airflow image).
_ML_PYTHON = "/opt/ml-venv/bin/python"
_RUNNER_MODULE = "agent_data.domains.edgar.run_bronze"
_SILVER_MODULE = "agent_data.domains.edgar.run_silver"
_AIRFLOW_HOME = "/opt/airflow"
# Hard cap for one run: the first full load is ~80 filings at <=8 requests/s; reruns take about a minute.
_RUNNER_TIMEOUT_SECONDS = 50 * 60
# Parsing takes 1-8 s per filing (about 5 minutes for all 75 on the first run); reruns finish in seconds.
_SILVER_TIMEOUT_SECONDS = 40 * 60


def _runner_command(dry_run: bool) -> list[str]:
    # Build the subprocess command; dry-run lists what would be fetched without downloading or writing.
    command = [_ML_PYTHON, "-m", _RUNNER_MODULE]
    return command + ["--dry-run"] if dry_run else command


def _silver_command(reparse: bool) -> list[str]:
    # Build the Silver subprocess command; reparse re-parses every filing (after a parser change).
    command = [_ML_PYTHON, "-m", _SILVER_MODULE]
    return command + ["--reparse"] if reparse else command


def _parse_summary(stdout: str, runner: str = "Bronze") -> dict:
    # The runner's last stdout line is one JSON summary; anything else means it died before reporting.
    lines = stdout.strip().splitlines()
    if not lines:
        raise RuntimeError(f"{runner} runner printed nothing; check the task log for a crash")
    try:
        return json.loads(lines[-1])
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"{runner} runner's last line was not JSON: {lines[-1][:200]!r}") from exc


def _run_runner(command: list[str], timeout: int, runner: str) -> dict:
    # Run one ml-venv runner, copy its stderr into the task log, and return its JSON summary; fail on rc != 0.
    result = subprocess.run(command, capture_output=True, text=True, timeout=timeout, cwd=_AIRFLOW_HOME)
    for line in result.stderr.splitlines():
        logger.info("[runner] %s", line)
    summary = _parse_summary(result.stdout, runner)
    logger.info("%s summary: %s", runner, json.dumps(summary, sort_keys=True)[:4000])
    if result.returncode != 0:
        raise RuntimeError(f"{runner} runner failed (rc={result.returncode}): "
                           f"{summary.get('error') or summary.get('failures') or summary.get('verify')}")
    return summary


@dag(  # type: ignore
    "edgar_documents",
    default_args={
        "depends_on_past": False,
        "retries": 1,
        "retry_delay": timedelta(minutes=10),
        "execution_timeout": timedelta(minutes=55),
        "on_failure_callback": on_failure_alert,
        "on_success_callback": on_success_alert,
        "on_retry_callback": on_retry_alert,
    },
    description="Land new SEC 10-K filings in Bronze (raw HTML + SHA-256 sidecar), then parse them into Silver",
    schedule="0 5 * * 0",           # Sundays 05:00 ET: off-peak for SEC servers; 10-Ks only arrive yearly
    start_date=pendulum.datetime(2026, 11, 1, tz="America/New_York"),
    catchup=False,
    is_paused_upon_creation=True,   # never auto-runs on deploy — unpause manually after a smoke test
    max_active_runs=1,              # one writer at a time keeps lake commits simple and SEC traffic polite
    # {"dry_run": true} previews Bronze without downloading (and skips Silver); {"silver_only": true} re-runs just
    # the parse step without calling the SEC; add {"reparse": true} to parse every filing again.
    params={"dry_run": False, "silver_only": False, "reparse": False},
    tags=["agent_data", "edgar", "bronze", "silver", "lake"],
)
def edgar_documents():
    """### EDGAR documents → Bronze → Silver

    Two tasks, each running an agent_data runner in ml-venv and returning its JSON summary:
    `ingest_bronze` (discovered / landed / skipped / failures + a Bronze check) and `parse_silver`
    (parsed / quarantined with reasons / elements written + a Silver check).
    """

    @task()
    def ingest_bronze(**context) -> dict:
        # Land new filings; skipped entirely for silver_only runs, and discovery-only for dry runs.
        params = context["params"]
        if params.get("silver_only"):
            logger.info("silver_only=true: skipping the Bronze ingest")
            return {"mode": "skipped"}
        return _run_runner(_runner_command(bool(params.get("dry_run", False))), _RUNNER_TIMEOUT_SECONDS, "Bronze")

    # all_done: one failed SEC download fails ingest_bronze (so Slack alerts) but must not stop the filings that
    # did land from being parsed; if the lake itself is broken, this task fails fast on its own write check.
    @task(trigger_rule="all_done")
    def parse_silver(**context) -> dict:
        # Parse new or changed Bronze filings into Silver; a dry run changes nothing, so it skips this step too.
        params = context["params"]
        if params.get("dry_run") and not params.get("silver_only"):
            logger.info("dry_run=true: skipping the Silver parse")
            return {"mode": "skipped"}
        return _run_runner(_silver_command(bool(params.get("reparse", False))), _SILVER_TIMEOUT_SECONDS, "Silver")

    ingest_bronze() >> parse_silver()


dag = edgar_documents()
