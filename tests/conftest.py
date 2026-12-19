"""Pytest configuration: keep temp dirs inside the repo to avoid Windows
permission issues with the system temp root."""

import os
import shutil
import threading
import time
from pathlib import Path

import pytest

from hx import host as _host


_REAL_MSYS_PROCESS_PARENTS = _host._msys_process_parents
PYTEST_TEMP_ROOT = Path(__file__).resolve().parent.parent / ".hx" / "pytest-temp"

collect_ignore_glob = ["fixtures/concept_audit/**/*.py"]
TEMP_RETENTION_SECONDS = 24 * 60 * 60


def _clean_stale_runs(current: Path) -> None:
    # A full-suite temp tree can be very large, and a synchronous rmtree of an
    # old one blocks pytest_configure for minutes. Prune off the critical path;
    # the janitor is a daemon and only touches run-* roots older than the cutoff.
    def prune() -> None:
        cutoff = time.time() - TEMP_RETENTION_SECONDS
        try:
            entries = list(PYTEST_TEMP_ROOT.iterdir())
        except OSError:
            return
        keep = current.resolve()
        for entry in entries:
            if not entry.is_dir() or not entry.name.startswith("run-"):
                continue
            try:
                if entry.resolve() == keep:
                    continue
                if entry.stat().st_mtime < cutoff:
                    shutil.rmtree(entry, ignore_errors=True)
            except OSError:
                continue

    threading.Thread(target=prune, name="pytest-temp-janitor", daemon=True).start()


def pytest_configure(config):
    # One basetemp per run: pytest wipes basetemp at start, and a shared one let a
    if hasattr(config, "workerinput") or not config.option.basetemp:
        base = PYTEST_TEMP_ROOT / f"run-{os.getpid()}"
        _clean_stale_runs(base)
        base.mkdir(parents=True, exist_ok=True)
        config.option.basetemp = base
    else:
        _clean_stale_runs(Path(config.option.basetemp))
    # git may never walk up from a temp dir into this repo. Without this, a test
    os.environ["GIT_CEILING_DIRECTORIES"] = str(PYTEST_TEMP_ROOT)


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
