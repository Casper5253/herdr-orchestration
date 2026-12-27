"""Pytest configuration: keep temp dirs inside the repo to avoid Windows
permission issues with the system temp root."""

import json
import os
import shutil
import socketserver
import subprocess
from pathlib import Path

import pytest

from hx import host as _host
from tools.run_scratch import RunScratch


_REAL_MSYS_PROCESS_PARENTS = _host._msys_process_parents
import time as _time


_ORIGINAL_SLEEP = _time.sleep


class _FastTime:
    """Stop host/say pauses from sleeping in tests while keeping real clocks.

    A test that replaces time.sleep (for example with a simulated clock) keeps
    its replacement; otherwise the pause is skipped.
    """
    def __getattr__(self, name):
        return getattr(_time, name)

    def sleep(self, seconds):
        if _time.sleep is not _ORIGINAL_SLEEP:
            return _time.sleep(seconds)
        return None


class _ResponsiveTime(_FastTime):
    """Keep polling deadlines real while making each poll responsive."""
    def sleep(self, seconds):
        if _time.sleep is not _ORIGINAL_SLEEP:
            return _time.sleep(seconds)
        return _time.sleep(min(seconds, 0.001))


PYTEST_TEMP_ROOT = Path(__file__).resolve().parent.parent / ".hx" / "pytest-temp"

_SERVE_FOREVER = socketserver.BaseServer.serve_forever


def _responsive_serve_forever(self, poll_interval=0.01):
    return _SERVE_FOREVER(self, poll_interval=poll_interval)


socketserver.BaseServer.serve_forever = _responsive_serve_forever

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
    # Use the real git binary directly rather than the cmd wrapper, halving
    # process creation for the many small fixture repositories.
    git_bin = Path(r"C:\Program Files\Git\mingw64\bin")
    if git_bin.is_dir() and str(git_bin).lower() not in os.environ.get("PATH", "").lower():
        os.environ["PATH"] = str(git_bin) + os.pathsep + os.environ.get("PATH", "")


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
    # Reconciliation enumerates every family even when testing only OpenCode.
    monkeypatch.setenv("HX_CLAUDE_PROJECTS_DIR", str(tmp_path / "missing-claude-projects"))
    monkeypatch.setenv("HX_DEVIN_CLI_DIR", str(tmp_path / "missing-devin-cli"))
    monkeypatch.setenv("HX_CLAUDE_STATUS", str(tmp_path / "missing-claude-status.json"))
    # Pace reads live usage; tests that cover the pace hold patch it back in.
    from hx import check as _check, handoff_check as _handoff_check
    from hx import say as _say, say_composer as _say_composer, say_intent as _say_intent
    from hx import say_proof as _say_proof, say_receipts as _say_receipts, say_replay as _say_replay
    # Keep wait loops and receipt polling short in tests; the tests exercise
    # the same outcomes without spending wall time in real sleeps.
    monkeypatch.setattr(_say, "DELIVERY_WAIT_SECONDS", 0)
    monkeypatch.setattr(_say, "time", _FastTime())
    monkeypatch.setattr(_say_composer, "time", _ResponsiveTime())
    monkeypatch.setattr(_say_proof, "time", _ResponsiveTime())
    monkeypatch.setattr(_say_replay, "time", _ResponsiveTime())
    monkeypatch.setattr(_check, "time", _ResponsiveTime())
    monkeypatch.setattr(_host, "time", _FastTime())
    # Detached handoff observers are covered directly; ordinary delivery tests
    # must not leak real observer processes outside their synthetic host. Keep
    # Git's background maintenance out of fixture repositories for the same reason.
    monkeypatch.setattr(_handoff_check, "launch", lambda path, check: None)
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "maintenance.auto")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "false")
    # These files check the pause itself, on a simulated clock.
    if request.node.path.name not in {"test_q2018_busy_codex.py", "test_q2603.py",
                                      "test_q2961_bound_delivery.py", "test_q3019_queue_release.py"}:
        monkeypatch.setattr(_host, "CODEX_ENTER_PAUSE", 0)
        monkeypatch.setattr(_host, "SLASH_ENTER_SETTLE_SECONDS", 0)
    monkeypatch.setattr(_say_receipts, "SUBMIT_POLL_SECONDS", 0.01)
    monkeypatch.setattr(_say_receipts, "KEY_SETTLE_SECONDS", 0.002)
    monkeypatch.setattr(_say_receipts, "POLL_INTERVAL_SECONDS", 0.001)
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


def _runtime_git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args], cwd=str(repo), capture_output=True, text=True, check=True)
    return proc.stdout.strip()


@pytest.fixture(scope="session")
def runtime_seed(tmp_path_factory):
    base = tmp_path_factory.mktemp("runtime-seed")
    repo = base / "src"
    # Copy the same source files, including uncommitted changes, once per worker.
    shutil.copytree(
        Path(__file__).resolve().parents[1], repo,
        ignore=shutil.ignore_patterns(
            ".git", ".hx", ".pytest_cache", "__pycache__", "*.pyc",
            "NUL", "nul",
            "node_modules", "vendor", "runs", ".artifacts", "tests", "docs",
            "bench", "evals", "research", "herdr-app", "skills", "scripts"))
    _runtime_git(repo, "init")
    # A copied worktree .git file would make git operate on the real checkout.
    assert Path(_runtime_git(repo, "rev-parse", "--show-toplevel")).resolve() == repo.resolve()
    _runtime_git(repo, "config", "user.email", "scratch@example.com")
    _runtime_git(repo, "config", "user.name", "scratch")
    _runtime_git(repo, "checkout", "-b", "main")
    _runtime_git(repo, "add", "-A")
    _runtime_git(repo, "commit", "-m", "seed")
    origin = base / "origin.git"
    origin.mkdir()
    subprocess.run(["git", "init", "--bare"], cwd=str(origin), check=True, capture_output=True)
    # The relative URL keeps each test paired with its own local bare remote.
    _runtime_git(repo, "remote", "add", "origin", "../origin.git")
    _runtime_git(repo, "push", "-u", "origin", "main")
    # Pack the seed once instead of copying hundreds of loose objects per test.
    _runtime_git(repo, "repack", "-ad")
    return base


@pytest.fixture
def runtime_repo(tmp_path, runtime_seed):
    repo = shutil.copytree(runtime_seed / "src", tmp_path / "src")
    shutil.copytree(runtime_seed / "origin.git", tmp_path / "origin.git")
    assert Path(_runtime_git(repo, "rev-parse", "--show-toplevel")).resolve() == repo.resolve()
    return repo


_WEIGHTS_PATH = Path(__file__).resolve().parent / "loadfile_weights.json"
try:
    _LOADFILE_WEIGHTS = json.loads(_WEIGHTS_PATH.read_text(encoding="utf-8"))
except (OSError, ValueError):
    _LOADFILE_WEIGHTS = {}


def pytest_collection_modifyitems(items):
    # Put long files first in collection order; the loadfile scheduler below
    # hands out work units in that order, so heavy files are spread evenly.
    if _LOADFILE_WEIGHTS:
        items[:] = sorted(
            items,
            key=lambda item: -_LOADFILE_WEIGHTS.get(Path(item.nodeid.split("::", 1)[0]).name, 1.0),
        )


@pytest.hookimpl(optionalhook=True)
def pytest_xdist_make_scheduler(config, log):
    if config.getvalue("dist") != "loadfile":
        return None
    from xdist.scheduler.loadfile import LoadFileScheduling

    class FrontloadFileScheduling(LoadFileScheduling):
        def schedule(self):
            # Keep collection order instead of sorting by test count so runtime
            # and q2144 start early rather than trailing at the end.
            self.config.option.loadscopereorder = False
            return super().schedule()

    return FrontloadFileScheduling(config, log)



