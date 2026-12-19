"""Q-2145 correction round 1: trusted pre-task snapshots for unrelated
untracked entries in the shared pane checkout.

A regular watcher compaction over a completed task holds when the shared pane
checkout has untracked entries, because nothing proves they predate the task.
At real task acquisition (Ledger.assign_task) a trusted snapshot of untracked
regular files (relative path + SHA256) is captured into local control state.
When the finished task's snapshot proves the entries are byte-identical and
the set is unchanged, the pane-uncheckpointed hold is lifted for the regular
watcher only; any new/changed/removed/replaced entry, missing or malformed
snapshot, overlap with ownership, tracked dirt or sensitive path still holds.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest

from hx import context, ledger

import test_q2145 as base
from test_q2145 import WatchHarness


@pytest.fixture
def watch(tmp_path, monkeypatch):
    def build(utilisation, **kwargs):
        return WatchHarness(tmp_path / str(utilisation).replace(".", "_"), monkeypatch, utilisation, **kwargs)
    return build


def acquire(harness: WatchHarness, monkeypatch=None, *, preexisting: dict[str, str] | None = None) -> None:
    """Real acquisition: write pre-task untracked files first, then add the
    task and assign it through the genuine CLI entry point with a fake
    verified host, then close it."""
    for rel, content in (preexisting or {}).items():
        target = harness.pane_repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    harness.led.add_task("t-done", "Completed earlier work", "dev-opencode",
                         ["owned.py"], worktree=str(harness.other))
    mp = monkeypatch if monkeypatch is not None else getattr(harness, "mp", None)
    if mp is not None:
        from test_q2145_snapshot_r2 import cli_assign
        cli_assign(harness, mp)
    else:
        harness.led.assign_task("t-done", owner="dev-opencode")
    harness.led.set_status("t-done", "failed")


def build(watch, level=0.51, preexisting=None, monkeypatch=None):
    harness = watch(level, with_history=False)
    acquire(harness, monkeypatch, preexisting=preexisting)
    return harness


# ---------- the clean final case ----------

@pytest.mark.parametrize("level", [0.40, 0.51, 0.80, 0.84])
def test_proven_pretask_untracked_entries_compact(watch, level):
    """Pre-task untracked entries proven unchanged by the acquisition snapshot
    must not hold the clean idle boundary compaction."""
    harness = build(watch, level, {"notes.txt": "preexisting\n", "data/ref.log": "reference\n"})
    harness.run()
    assert harness.keys == ["t-oc"], "proven pre-task entries must not hold the compaction"
    compacted = [e for e in harness.events if e.get("type") == "compacted"]
    assert len(compacted) == 1, "exactly one simulated compaction"
    assert compacted[0]["after"] < compacted[0]["before"], "fresh same-session lower sample"


def test_snapshot_written_at_acquisition(watch):
    harness = build(watch, 0.51, {"notes.txt": "preexisting\n"})
    snap = harness.pane_repo / ".hx" / "pre-task-snapshots" / "t-done.json"
    assert snap.exists(), "acquisition captures the trusted snapshot"
    data = json.loads(snap.read_text(encoding="utf-8"))
    assert data["task"] == "t-done"
    assert data["owner"] == "dev-opencode"
    paths = {entry["path"] for entry in data["entries"]}
    assert paths == {"notes.txt"}
    entry = data["entries"][0]
    assert len(entry["sha256"]) == 64
    assert "preexisting" not in snap.read_text(encoding="utf-8"), "no raw file content stored"


# ---------- every mutation holds ----------

def test_changed_bytes_hold(watch):
    harness = build(watch, 0.84, {"notes.txt": "preexisting\n"})
    (harness.pane_repo / "notes.txt").write_text("tampered\n", encoding="utf-8")
    harness.run()
    assert not harness.keys, "changed bytes must hold"


def test_same_path_replacement_same_length_holds(watch):
    harness = build(watch, 0.84, {"notes.txt": "preexisting\n"})
    (harness.pane_repo / "notes.txt").write_text("preexistinG\n", encoding="utf-8")
    harness.run()
    assert not harness.keys, "same-path byte replacement must hold"


def test_new_untracked_entry_holds(watch):
    harness = build(watch, 0.84, {"notes.txt": "preexisting\n"})
    (harness.pane_repo / "appeared-later.txt").write_text("new\n", encoding="utf-8")
    harness.run()
    assert not harness.keys, "an entry outside the snapshot must hold"


def test_removed_entry_holds(watch):
    harness = build(watch, 0.84, {"notes.txt": "preexisting\n", "gone.txt": "x\n"})
    os.unlink(harness.pane_repo / "gone.txt")
    harness.run()
    assert not harness.keys, "a removed snapshot entry must hold"


def test_tracked_dirt_still_holds(watch):
    harness = build(watch, 0.84, {"notes.txt": "preexisting\n"})
    tracked = harness.pane_repo / ".gitignore"
    tracked.write_text(".hx/\nextra\n", encoding="utf-8")
    harness.run()
    assert not harness.keys, "tracked dirt is never excused"


def test_symlink_untracked_holds(watch):
    harness = build(watch, 0.84, {"notes.txt": "preexisting\n"})
    os.symlink("notes.txt", harness.pane_repo / "link.txt")
    harness.run()
    assert not harness.keys, "symlinks are never part of the proof"


def test_sensitive_env_file_holds(watch):
    harness = watch(0.84, with_history=False)
    (harness.pane_repo / ".env").write_text("SECRET=1\n", encoding="utf-8")
    harness.led.add_task("t-done", "Completed earlier work", "dev-opencode",
                         ["owned.py"], worktree=str(harness.other))
    harness.led.assign_task("t-done", owner="dev-opencode")
    harness.led.set_status("t-done", "failed")
    harness.run()
    assert not harness.keys, "sensitive paths are excluded from any proof"


def test_overlap_with_task_ownership_holds(watch):
    """An untracked pane entry whose canonical path the task owns is the
    task's own uncheckpointed work product, never an excusable pre-task file."""
    harness = watch(0.84, with_history=False)
    (harness.pane_repo / "owned.py").write_text("untracked but task-owned\n", encoding="utf-8")
    harness.led.add_task("t-done", "Completed earlier work", "dev-opencode",
                         [str(harness.pane_repo / "owned.py")], worktree=str(harness.other))
    harness.led.assign_task("t-done", owner="dev-opencode")
    harness.led.set_status("t-done", "failed")
    harness.run()
    assert not harness.keys, "entries overlapping task ownership cannot be excused"


def test_same_named_unrelated_file_in_pane_is_excused(watch):
    """Same name, different canonical path: the task owns owned.py inside its
    own worktree, so an unrelated untracked owned.py in the pane is genuinely
    pre-task and the compaction proceeds."""
    harness = build(watch, 0.51, {"owned.py": "unrelated preexisting\n"})
    harness.run()
    assert harness.keys == ["t-oc"]


# ---------- snapshot validity and binding ----------

def test_missing_snapshot_retains_previous_hold(watch):
    harness = build(watch, 0.84, {"notes.txt": "preexisting\n"})
    snap = harness.pane_repo / ".hx" / "pre-task-snapshots" / "t-done.json"
    if snap.exists():
        snap.unlink()
    harness.run()
    assert not harness.keys, "legacy/missing proof retains the previous hold"


def test_malformed_snapshot_holds(watch):
    harness = build(watch, 0.84, {"notes.txt": "preexisting\n"})
    snap = harness.pane_repo / ".hx" / "pre-task-snapshots" / "t-done.json"
    if snap.exists():
        snap.write_text("{ not json", encoding="utf-8")
    harness.run()
    assert not harness.keys, "malformed evidence cannot excuse dirt"


def test_wrong_owner_binding_holds(watch):
    harness = build(watch, 0.84, {"notes.txt": "preexisting\n"})
    snap = harness.pane_repo / ".hx" / "pre-task-snapshots" / "t-done.json"
    if snap.exists():
        data = json.loads(snap.read_text(encoding="utf-8"))
        data["owner"] = "dev-other"
        snap.write_text(json.dumps(data), encoding="utf-8")
    harness.run()
    assert not harness.keys, "a snapshot bound to another seat cannot excuse"


def test_appearance_before_final_guard_holds(watch, monkeypatch):
    harness = build(watch, 0.84, {"notes.txt": "preexisting\n"})
    real_write = context.Controller._write_watch_checkpoint

    def mutate_then_write(self, name, sid, sample):
        (harness.pane_repo / "late-arrival.txt").write_text("late\n", encoding="utf-8")
        return real_write(self, name, sid, sample)

    monkeypatch.setattr(context.Controller, "_write_watch_checkpoint", mutate_then_write)
    harness.run()
    assert not harness.keys, "entries appearing before the send must hold without keys"


def test_mutation_before_final_guard_holds(watch, monkeypatch):
    harness = build(watch, 0.84, {"notes.txt": "preexisting\n"})
    real_write = context.Controller._write_watch_checkpoint

    def mutate_then_write(self, name, sid, sample):
        (harness.pane_repo / "notes.txt").write_text("changed\n", encoding="utf-8")
        return real_write(self, name, sid, sample)

    monkeypatch.setattr(context.Controller, "_write_watch_checkpoint", mutate_then_write)
    harness.run()
    assert not harness.keys, "mutation before the send must hold without keys"


# ---------- acquisition semantics ----------

def test_reassignment_does_not_recapture(watch, monkeypatch):
    harness = watch(0.51, with_history=False)
    for rel, content in {"notes.txt": "preexisting\n"}.items():
        (harness.pane_repo / rel).write_text(content, encoding="utf-8")
    harness.led.add_task("t-done", "Completed earlier work", "dev-opencode",
                         ["owned.py"], worktree=str(harness.other))
    from test_q2145_snapshot_r2 import cli_assign
    cli_assign(harness, monkeypatch)
    snap = harness.pane_repo / ".hx" / "pre-task-snapshots" / "t-done.json"
    assert snap.exists()
    before = snap.read_text(encoding="utf-8")
    (harness.pane_repo / "later.txt").write_text("later\n", encoding="utf-8")
    harness.led.assign_task("t-done", owner="dev-opencode")
    assert snap.read_text(encoding="utf-8") == before, "retry/re-claim never recaptures"


def test_no_retroactive_capture_at_compaction(watch):
    harness = watch(0.84, with_history=True, dirty_pane=True)
    harness.run()
    assert not harness.keys
    assert not (harness.pane_repo / ".hx" / "pre-task-snapshots").exists(), \
        "the watcher never captures a retroactive baseline"


# ---------- checkpoint distinction ----------

def test_present_invalid_checkpoint_stays_held(watch):
    """A present but invalid/corrupt checkpoint is evidence, not absence:
    the watcher fallback must not fire and the compaction holds."""
    harness = build(watch, 0.84)
    cp = harness.pane_repo / ".hx" / "checkpoints"
    cp.mkdir(parents=True, exist_ok=True)
    (cp / "t-done.md").write_text("# Checkpoint\n\ncorrupt content without sections\n",
                                  encoding="utf-8")
    harness.run()
    assert not harness.keys, "an invalid present checkpoint stays held"
    assert not (harness.pane_repo / ".hx" / "watch-checkpoints").exists()


def test_missing_checkpoint_clean_pane_still_compacts(watch):
    """Regression: the original missing-checkpoint clean case still compacts."""
    harness = build(watch, 0.51)
    harness.run()
    assert harness.keys == ["t-oc"]
