"""Q-2145 regression tests: regular watcher compaction of idle OpenCode seats
with completed task history at the configured boundary.

Defect: with no open tasks, Controller._task selects the newest completed
task, the decision becomes a task compaction, and the full compact() path
requires a valid agent-authored checkpoint for that closed task. A clean idle
seat whose completed task checkpoint is missing or stale is therefore never
compacted by the regular watcher, while a no-history seat compacts fine
through watcher-owned checkpoint semantics. Completed ledger history alone
must not block an otherwise clean, verified idle boundary.
"""
from __future__ import annotations

import json
import sqlite3
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from hx import context, context_watch, host, ledger, usage


def _git(repo: Path, *args: str) -> None:
    proc = subprocess.run(["git", *args], cwd=str(repo), capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr


def _make_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init")
    (path / ".gitignore").write_text(".hx/\n", encoding="utf-8")
    _git(path, "add", ".gitignore")
    _git(path, "-c", "user.email=watch@example.com", "-c", "user.name=watch",
         "commit", "-m", "init")
    return path


def _make_worktree(repo: Path, path: Path) -> Path:
    _git(repo, "worktree", "add", "--detach", str(path))
    return path


# Synthetic OpenCode idle composer: two empty vertical-bar rows, a horizontal
# progress bar and the bottom status/build/model line. No real capture data.
OPENCODE_IDLE = (
    "synthetic session output line\n"
    "▰▰▰▰▰▱▱▱▱▱ 51% context\n"
    "┃  \n"
    "┃  \n"
    "Build · opencode · gpt-synth\n"
)


def _write_opencode_db(db: Path, sid: str, tokens: int, *, offset_ms: int = 0) -> None:
    created = int(time.time() * 1000) + offset_ms
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS message (time_created INTEGER, session_id TEXT, data TEXT)")
        conn.execute(
            "INSERT INTO message VALUES (?, ?, ?)",
            (created, sid, json.dumps({
                "role": "assistant",
                "tokens": {"input": tokens, "cache": {"read": 0}},
                "modelID": "gpt-synth",
                "finish": "stop",
                "time": {"completed": created},
            })))
        conn.commit()


class WatchHarness:
    def __init__(self, tmp_path: Path, monkeypatch, utilisation: float, *,
                 with_history: bool, dirty_pane: bool = False, open_task: bool = False):
        self.mp = monkeypatch
        monkeypatch.setenv("HX_STATE_DIR", str(tmp_path / "state"))
        monkeypatch.setenv("HX_HERDR_PREFIX", "dev-")
        self.tmp = tmp_path
        self.pane_repo = _make_repo(tmp_path / "scratch" / "repo")
        self.other = _make_worktree(self.pane_repo, tmp_path / "scratch" / "other-worktree")
        hx_dir = self.pane_repo / ".hx"
        hx_dir.mkdir(exist_ok=True)
        self.led = ledger.Ledger(
            repo_root=self.pane_repo, ledger_path=hx_dir / "ledger.json",
            leases_path=tmp_path / "state" / "leases.json", lock_path=hx_dir / "ledger.lock")
        (tmp_path / "state").mkdir(exist_ok=True)
        self.db = tmp_path / "opencode-provider.db"
        self.sid = "v2-bound-session-opencode"
        tokens = int(utilisation * 1000)
        _write_opencode_db(self.db, self.sid, tokens)
        if dirty_pane:
            (self.pane_repo / "uncheckpointed-edit.py").write_text("dirty\n", encoding="utf-8")
        if with_history:
            self.led.add_task("t-done", "Completed earlier work", "dev-opencode",
                              ["owned.py"], worktree=str(self.other))
            self.led.set_status("t-done", "failed")  # closed history; no checkpoint machinery
            assert self.led.get_task("t-done")["status"] in ledger.Ledger.CLOSED_STATUSES
        if open_task:
            self.led.add_task("t-open", "Active work", "dev-opencode", ["active.py"],
                              worktree=str(self.other))
        self.policy = {
            "lead_role": "lead",
            "context_limits": {"gpt-synth": 1000},
            "context": {
                "boundary_thresholds": {"opencode": 0.40},
                "pressure_threshold": 0.75,
                "compact_wait_seconds": 0,
                "min_interval_min": 20,
                "max_per_task": 2,
            },
        }
        self.utilisation = utilisation
        lead = dict(name="dev-lead", team="dev", role="lead", kind="claude",
                    address="t-lead", session_id="lead-sid", turn=3, created_ms=50,
                    status="idle", cwd=str(self.pane_repo))
        self.worker = dict(name="dev-opencode", team="dev", role="opencode", kind="opencode",
                           address="t-oc", session_id=self.sid, turn=8, created_ms=100,
                           status="idle", cwd=str(self.pane_repo))
        seats = {"dev-lead": lead, "dev-opencode": self.worker}
        self.keys = []
        self.events = []

        def read(address, lines):
            assert address == "t-oc"
            return host.ReadText(OPENCODE_IDLE, complete=True)

        def info(name):
            return dict(seats[name])

        hc = SimpleNamespace(
            own=lambda: dict(lead),
            team=lambda prefix: {n: dict(m) for n, m in seats.items() if n.startswith(prefix)},
            info=info,
            read_address=read,
        )
        self.hc = hc

        harness = self

        def send_slash(member, command):
            assert command == "/compact"
            harness.keys.append(member["address"])
            # the provider compaction completes: a fresh same-session lower sample
            time.sleep(0.02)
            _write_opencode_db(harness.db, harness.sid, int(utilisation * 1000 * 0.3))
            return True

        monkeypatch.setattr(context, "agent_info", lambda name: info(name))
        monkeypatch.setattr(context, "_send_slash", send_slash)
        monkeypatch.setattr(usage, "default_opencode_db_path", lambda: self.db)
        monkeypatch.setattr(context, "POLL_INTERVAL_SECONDS", 0.01)

    def run(self):
        context_watch.watch_pass(
            {"t-oc": 8}, self.events.append,
            detected=self.hc, led=self.led, policy=self.policy)


@pytest.fixture
def watch(tmp_path, monkeypatch):
    def build(utilisation, **kwargs):
        return WatchHarness(tmp_path / str(utilisation).replace(".", "_"), monkeypatch, utilisation, **kwargs)
    return build


# ---------- telemetry reproduction at the configured 40% boundary ----------

@pytest.mark.parametrize("level,expect_keys", [
    (0.39, False),   # below the boundary: never compact
    (0.40, True),    # the configured boundary itself
    (0.51, True),    # the observed real-world readings
    (0.80, True),
    (0.84, True),
])
def test_clean_idle_opencode_with_completed_history_at_boundary(watch, level, expect_keys):
    """Clean idle OpenCode, completed task in another clean worktree, no open
    work, missing task checkpoint: completed history alone must not block the
    boundary compaction."""
    harness = watch(level, with_history=True)
    harness.run()
    assert (harness.keys == ["t-oc"]) is expect_keys
    if expect_keys:
        compacted = [e for e in harness.events if e.get("type") == "compacted"]
        assert len(compacted) == 1, "exactly one simulated compaction"
        assert compacted[0]["before"] == pytest.approx(level)
        assert compacted[0]["after"] < level, "fresh same-session lower sample"


def test_no_history_clean_idle_control_compacts(watch):
    harness = watch(0.51, with_history=False)
    harness.run()
    assert harness.keys == ["t-oc"]
    assert [e for e in harness.events if e.get("type") == "compacted"]


def test_dirty_pane_repository_holds_without_keys(watch):
    harness = watch(0.84, with_history=True, dirty_pane=True)
    harness.run()
    assert not harness.keys, "a dirty pane repository is a legitimate hold"


def test_open_task_holds_without_keys(watch):
    harness = watch(0.84, with_history=True, open_task=True)
    harness.run()
    assert not harness.keys, "active task admission is not bypassed"


def test_dirty_task_worktree_holds_without_keys(watch):
    harness = watch(0.84, with_history=True)
    (harness.other / "uncheckpointed.py").write_text("dirty\n", encoding="utf-8")
    harness.run()
    assert not harness.keys, "a dirty relevant worktree is a legitimate hold"


def test_final_send_guard_holds_when_work_appears(watch, monkeypatch):
    """Worktree state is revalidated at the final send guard: edits appearing
    between the decision and key dispatch hold the compaction without keys."""
    harness = watch(0.84, with_history=True)
    real_write = context.Controller._write_watch_checkpoint

    def dirty_then_write(self, name, sid, sample):
        (harness.other / "late-edit.py").write_text("late\n", encoding="utf-8")
        return real_write(self, name, sid, sample)

    monkeypatch.setattr(context.Controller, "_write_watch_checkpoint", dirty_then_write)
    harness.run()
    assert not harness.keys, "work appearing before the send must hold without keys"
