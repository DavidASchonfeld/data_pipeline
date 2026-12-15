# Guards the "no notebook outputs in git" rule. Notebooks keep their outputs in the working copy, but the version
# git stores (staged or committed) must have none: nbstripout's git filter removes them on `git add`. If the
# filter was never installed (a fresh clone without `make test` / `make notebook-setup`), this test fails
# instead of letting outputs, which can hold data or local paths, slip into a commit.

import json
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _git(*args: str) -> str:
    # Run a read-only git command in the repo and return its output.
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=True, timeout=30).stdout


def _stored_notebooks() -> list[str]:
    # Every notebook git knows about (staged or committed); none when this isn't a git checkout.
    try:
        return [p for p in _git("ls-files", "--", "*.ipynb").splitlines() if p]
    except (OSError, subprocess.CalledProcessError):
        return []


def _problems(notebook: dict) -> list[str]:
    # What a stored notebook still carries that the filter should have removed.
    found = []
    for n, cell in enumerate(notebook.get("cells", [])):
        if cell.get("cell_type") != "code":
            continue
        if cell.get("outputs"):
            found.append(f"cell {n} has outputs")
        if cell.get("execution_count") is not None:
            found.append(f"cell {n} has an execution count")
    return found


def test_gitattributes_routes_notebooks_through_nbstripout():
    attributes = (ROOT / ".gitattributes").read_text()
    assert "*.ipynb filter=nbstripout" in attributes


@pytest.mark.parametrize("path", _stored_notebooks() or [pytest.param(None, marks=pytest.mark.skip("no notebooks"))])
def test_stored_notebooks_have_no_outputs(path):
    stored = json.loads(_git("show", f":{path}"))   # ":path" = the staged copy, i.e. what a commit would contain
    assert _problems(stored) == [], f"{path}: run `make notebook-setup`, then `git add {path}` again"
