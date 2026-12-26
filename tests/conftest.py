"""Pytest configuration: keep temp dirs inside the repo to avoid Windows
permission issues with the system temp root."""

import os
from pathlib import Path

import pytest

from hx import host as _host
from tools.run_scratch import RunScratch


_REAL_MSYS_PROCESS_PARENTS = _host._msys_process_parents
PYTEST_TEMP_ROOT = Path(__file__).resolve().parent.parent / ".hx" / "pytest-temp"

collect_ignore_glob = ["fixtures/concept_audit/**/*.py"]


def pytest_configure(config):
    # pytest clears an existing basetemp before use. Give each run a fresh
    # child, even for an explicit parent, so that no peer can be cleared.
    parent = PYTEST_TEMP_ROOT
    if config.option.basetemp and not hasattr(config, "workerinput"):
        parent = Path(config.option.basetemp).absolute()
    scratch = RunScratch(parent)
    config.add_cleanup(scratch.close)
    config.option.basetemp = scratch.root / f"run-{os.getpid()}"
    os.environ["GIT_CEILING_DIRECTORIES"] = str(parent)


@pytest.fixture(autouse=True)
def _hermetic_env(monkeypatch: pytest.MonkeyPatch, tmp_path, request):
    # Tests must never inherit the agent session's HERDR_ENV=1, which flips
    monkeypatch.delenv("HERDR_ENV", raising=False)
    # Tests must never inherit an hc terminal either: host.detect() would use
    monkeypatch.delenv("HC_TERMINAL_ID", raising=False)
    # Likewise the session's pane id and prefix would make team_prefix() query
    monkeypatch.delenv("HERDR_PANE_ID", raising=False)
    monkeypatch.delenv("HX_HERDR_PREFIX", raising=False)
    monkeypatch.delenv("HC_SCOPE", raising=False)
    monkeypatch.delenv("HC_TERMINAL_SOCKET", raising=False)
    # Other tests must never spawn Git ps.exe and mix real pids into fake tables.
    monkeypatch.setattr(_host, "_msys_process_parents", lambda: {})
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path / "state"))
    # Synthetic ocrun entry-point tests must not depend on host RAM. Tests
    # for the admission boundary override this sufficient-memory default.
    if (request.node.path.name.startswith("test_ocrun")
            or request.node.path.name in {"test_admission.py", "test_route.py",
                                          "test_cloud_fill.py", "test_devin_cloud.py"}):
        from hx import usage
        monkeypatch.setattr(usage, "free_memory_gb", lambda: 8.0)
    monkeypatch.setenv("HX_DEVIN_CLOUD_WORKERS", str(tmp_path / "devin-cloud-workers.json"))
    monkeypatch.setenv("HX_OPENCODE_DB", str(tmp_path / "missing-opencode.db"))
    monkeypatch.setenv("HX_CODEX_SESSIONS_DIR", str(tmp_path / "missing-codex-sessions"))
    monkeypatch.setenv("HX_CLAUDE_STATUS", str(tmp_path / "missing-claude-status.json"))
    # Pace reads live usage; tests that cover the pace hold patch it back in.
    from hx import say as _say, say_intent as _say_intent
    # Synthetic brief references must not depend on the creator's live tasks.
    monkeypatch.setattr(_say_intent, "_jotarium_status", lambda ref: None)
    if not request.node.get_closest_marker("pace_hold"):
        monkeypatch.setattr(_say, "_over_pace", lambda name, body: False)
    # A one-off ocrun worker running the suite must not make hx say refuse.
    monkeypatch.delenv("HX_OCRUN_SENDER", raising=False)
    monkeypatch.setenv("HX_OPENCODE_AUTH", str(tmp_path / "missing-opencode-auth.json"))
    monkeypatch.setenv("HX_CONTEXT_RESETS_PATH", str(tmp_path / "context-resets.json"))
    monkeypatch.setenv("HX_LEASES_PATH", str(tmp_path / "leases.json"))
    monkeypatch.setenv("HX_LEASES_LOCK_PATH", str(tmp_path / "leases.lock"))
    monkeypatch.setenv("HX_TASK_INDEX_PATH", str(tmp_path / "task-index.json"))
    monkeypatch.setenv("HX_TASK_INDEX_LOCK_PATH", str(tmp_path / "task-index.lock"))


@pytest.fixture
def real_msys_process_parents(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(_host, "_msys_process_parents", _REAL_MSYS_PROCESS_PARENTS)
    return _REAL_MSYS_PROCESS_PARENTS
