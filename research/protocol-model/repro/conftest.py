"""Use a new retained synthetic workspace for each test, including machine-wide state."""
import sys
import tempfile
from pathlib import Path

import pytest

MODEL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(MODEL.parents[1]))
from hx import ledger


class ProcessExit(BaseException):
    """Stop at an identified write boundary; unwinding models eventual lock recovery."""


@pytest.fixture
def lab(monkeypatch):
    scratch = MODEL / "scratch"
    scratch.mkdir(exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix="repro-", dir=scratch))
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(folder))
    monkeypatch.setenv("GIT_OPTIONAL_LOCKS", "0")
    for key, suffix in {
        "HX_STATE_DIR": "machine", "HX_LEASES_LOCK_PATH": "machine/leases.lock",
        "HX_TASK_INDEX_PATH": "machine/task-index.json", "HX_TASK_INDEX_LOCK_PATH": "machine/task-index.lock",
        "HX_COMPACT_GUARD_PATH": "machine/compact-guard.json", "HX_CHECKPOINTS_DIR": "checkpoints",
    }.items():
        monkeypatch.setenv(key, str(folder / suffix))

    def make(project="a"):
        root = folder / project
        local = root / ".hx"
        local.mkdir(parents=True, exist_ok=True)
        return ledger.Ledger(ledger_path=local / "ledger.json", leases_path=folder / "machine/leases.json",
                             lock_path=local / "ledger.lock", repo_root=root)
    return make


def register(db, name="build", files=()):
    return db.add_task(name, title="Synthetic fixture", owner="fixture-worker",
                       files=list(files), base_commit="synthetic")
