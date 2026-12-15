# Guards the ml-venv install of agent_data: the image build and the --fix-ml-venv self-heal must install the
# same extras, and those must cover every runner the edgar_documents DAG starts (Bronze needs lake+edgar, the
# Silver parse also needs parse). If one place drifts, the DAG would fail in the pod with a missing library.

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REQUIRED_EXTRAS = {"lake", "edgar", "parse"}


def _extras(path: Path) -> set[str]:
    # The extras named in every "/opt/agent_data_src[...]" install in a file (all must agree).
    found = re.findall(r"/opt/agent_data_src\[([a-z,]+)\]", path.read_text())
    assert found, f"no agent_data install found in {path}"
    sets = {frozenset(f.split(",")) for f in found}
    assert len(sets) == 1, f"{path} installs agent_data with different extras: {sets}"
    return set(next(iter(sets)))


def test_image_and_self_heal_install_the_same_extras_covering_both_runners():
    image = _extras(ROOT / "airflow/docker/Dockerfile")
    heal = _extras(ROOT / "scripts/deploy/airflow_pods.sh")
    assert image == heal
    assert REQUIRED_EXTRAS <= image


def test_self_heal_checks_for_the_silver_parser_dependency():
    # Without beautifulsoup4 in the "already installed?" check, an old venv would be skipped, not repaired.
    script = (ROOT / "scripts/deploy/airflow_pods.sh").read_text()
    assert re.search(r"pip show agent-data[^\n]*beautifulsoup4", script)


def test_the_dag_runs_both_runner_modules():
    dag = (ROOT / "airflow/dags/agent_data_dags/dag_edgar_documents.py").read_text()
    assert '"agent_data.domains.edgar.run_bronze"' in dag and '"agent_data.domains.edgar.run_silver"' in dag
    assert 'trigger_rule="all_done"' in dag
