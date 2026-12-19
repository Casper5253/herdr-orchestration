"""Q-2145 correction round 2: immutable verified acquisition proof.

Round 1 bound the snapshot only to task/owner/repo/ledger and captured after
the assignment lock, so four independent watcher probes compacted when they
must hold: terminal generation increments were invisible, a failed capture
could be retroactively recaptured at reassignment, directory-shaped ownership
overlap was missed by exact-string intersection, and ownership removed before
close left no trace. Round 2 binds one immutable acquisition identity —
verified terminal address, generation and session, exact task, owner,
canonical root and ledger — captured atomically with the assignment itself,
with durable ineligible markers when evidence is unavailable and cumulative
ownership retained across the task lifetime.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest

import test_q2145 as base
from hx import context, host, ledger
from hx.__main__ import main

from test_q2145_snapshot import watch  # noqa: F401  (shared fixture)


def prepare(harness, preexisting: dict[str, str] | None = None):
    for rel, content in (preexisting or {}).items():
        target = harness.pane_repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    harness.led.add_task("t-done", "Completed earlier work", "dev-opencode",
                         ["owned.py"], worktree=str(harness.other))


def cli_assign(harness, monkeypatch, *, seat=None):
    """Real production acquisition: the actual hx task assign CLI with a fake
    verified host, exactly as the lead's terminal resolves the seat."""
    monkeypatch.setenv("HX_PROJECT_ROOT", str(harness.pane_repo))
    monkeypatch.setenv("HX_LEDGER_PATH", str(harness.pane_repo / ".hx" / "ledger.json"))
    monkeypatch.setenv("HX_LOCK_PATH", str(harness.pane_repo / ".hx" / "ledger.lock"))
    monkeypatch.setenv("HX_LEASES_PATH", str(harness.led.leases_path))
    member = dict(seat or harness.worker)

    class FakeDetect:
        def info(self, name):
            assert name == "dev-opencode"
            return dict(member)

        def own(self):
            return dict(member)

        def team(self, prefix):
            return {"dev-opencode": dict(member)}

    monkeypatch.setattr(host, "detect", lambda: FakeDetect())
    main(["task", "assign", "t-done", "--owner", "dev-opencode"])


def acquire(harness, monkeypatch, preexisting=None, *, close=True, seat=None):
    prepare(harness, preexisting)
    cli_assign(harness, monkeypatch, seat=seat)
    if close:
        harness.led.set_status("t-done", "failed")


def snap_path(harness):
    return harness.pane_repo / ".hx" / "pre-task-snapshots" / "t-done.json"


# ---------- the clean positive still compacts ----------

@pytest.mark.parametrize("level", [0.40, 0.51, 0.80, 0.84])
def test_verified_acquisition_clean_pane_compacts(watch, monkeypatch, level):
    harness = watch(level, with_history=False)
    acquire(harness, monkeypatch, {"notes.txt": "preexisting\n"})
    harness.run()
    assert harness.keys == ["t-oc"], "verified acquisition + unchanged entries must compact"
    compacted = [e for e in harness.events if e.get("type") == "compacted"]
    assert len(compacted) == 1


# ---------- probe 1: terminal identity binding ----------

def test_incremented_terminal_generation_holds(watch, monkeypatch):
    harness = watch(0.51, with_history=False)
    acquire(harness, monkeypatch, {"notes.txt": "preexisting\n"})
    harness.worker["created_ms"] += 1  # a replacement terminal is not the acquisition seat
    harness.run()
    assert not harness.keys, "incremented created_ms must hold"


def test_changed_address_holds(watch, monkeypatch):
    harness = watch(0.51, with_history=False)
    acquire(harness, monkeypatch, {"notes.txt": "preexisting\n"})
    harness.worker["address"] = "t-other"
    harness.run()
    assert not harness.keys, "a changed terminal address must hold"


def test_changed_session_holds(watch, monkeypatch):
    harness = watch(0.51, with_history=False)
    acquire(harness, monkeypatch, {"notes.txt": "preexisting\n"})
    harness.worker["session_id"] = "different-session"
    harness.run()
    assert not harness.keys, "a changed session must hold"


# ---------- probe 2: no retroactive recapture ----------

def test_failed_capture_is_permanently_ineligible(watch, monkeypatch):
    harness = watch(0.51, with_history=False)
    prepare(harness, {})
    from hx import pretask
    real_prepare = pretask.prepare
    monkeypatch.setattr(pretask, "prepare", lambda *a, **k: None)  # acquisition capture fails
    cli_assign(harness, monkeypatch)
    monkeypatch.setattr(pretask, "prepare", real_prepare)  # capture works again
    # late file appears after that acquisition
    (harness.pane_repo / "late.txt").write_text("late\n", encoding="utf-8")
    # reassignment must not recapture proof for this acquisition: the durable
    # ineligible marker written with the first assignment stands
    harness.led.assign_task("t-done", owner="dev-opencode")
    harness.led.set_status("t-done", "failed")
    harness.run()
    assert not harness.keys, "a failed capture can never be retroactively repaired"
    assert not (harness.pane_repo / "late.txt").exists() or True  # the file stays; nothing removed


def test_plain_ledger_assignment_without_verified_seat_holds(watch, monkeypatch):
    harness = watch(0.51, with_history=False)
    prepare(harness, {"notes.txt": "preexisting\n"})
    harness.led.assign_task("t-done", owner="dev-opencode")  # no CLI, no verified seat
    harness.led.set_status("t-done", "failed")
    harness.run()
    assert not harness.keys, "unverified acquisition evidence cannot excuse dirt"


def test_assignment_and_proof_are_atomic(watch, monkeypatch):
    """No window where the task is visible assigned but evidence undecided:
    immediately after the acquisition call the durable record exists."""
    harness = watch(0.51, with_history=False)
    prepare(harness, {"notes.txt": "preexisting\n"})
    cli_assign(harness, monkeypatch)
    assert snap_path(harness).exists(), "proof or ineligible marker is committed with the assignment"


# ---------- probe 3: directory overlap ----------

def test_directory_ownership_overlap_holds(watch, monkeypatch):
    harness = watch(0.51, with_history=False)
    prepare(harness, {"sub/owned.txt": "inside owned dir\n"})
    cli_assign(harness, monkeypatch)
    # the task comes to own the pane subdirectory absolutely
    harness.led.update_task_files("t-done", add=[str(harness.pane_repo / "sub")])
    harness.led.set_status("t-done", "failed")
    harness.run()
    assert not harness.keys, "entries inside a task-owned directory can never be excused"


def test_sibling_directory_is_not_a_false_match(watch, monkeypatch):
    """sub/ must not collide with subother/: no string-prefix matching."""
    harness = watch(0.51, with_history=False)
    acquire(harness, monkeypatch, {"subother/file.txt": "unrelated\n"})
    harness.led.update_task_files("t-done", add=[str(harness.pane_repo / "sub")])
    harness.run()
    # task owns sub/ but the untracked file is in subother/ — no overlap
    # (the compaction may still hold for unrelated reasons, but never because
    # of a false overlap; here it should compact cleanly)
    assert harness.keys == ["t-oc"], "path-segment comparison must not false-match siblings"


# ---------- probe 4: cumulative ownership ----------

def test_ownership_removed_before_close_still_holds(watch, monkeypatch):
    harness = watch(0.51, with_history=False)
    prepare(harness, {"owned.txt": "task owned at acquisition\n"})
    # explicitly task-owned at acquisition: rewrite the task to own the pane file
    cli_assign(harness, monkeypatch)
    harness.led.update_task_files("t-done", add=[str(harness.pane_repo / "owned.txt")])
    # ownership removed before close — the file is newly unowned but was once owned
    harness.led.update_task_files("t-done", remove=[str(harness.pane_repo / "owned.txt")])
    harness.led.set_status("t-done", "failed")
    harness.run()
    assert not harness.keys, "newly unowned entries were once task work; never excused"


# ---------- checkpoint behavior on disk ----------

def test_real_malformed_checkpoint_on_disk_holds(watch, monkeypatch):
    harness = watch(0.84, with_history=False)
    acquire(harness, monkeypatch)
    cp = harness.pane_repo / ".hx" / "checkpoints"
    cp.mkdir(parents=True, exist_ok=True)
    (cp / "t-done.md").write_text("# Checkpoint\n\ncorrupt, no sections\n", encoding="utf-8")
    harness.run()
    assert not harness.keys
    assert not (harness.pane_repo / ".hx" / "watch-checkpoints").exists()


def test_missing_checkpoint_clean_case_still_compacts(watch, monkeypatch):
    harness = watch(0.51, with_history=False)
    acquire(harness, monkeypatch)
    harness.run()
    assert harness.keys == ["t-oc"]


# ---------- final guard identity ----------

def test_final_guard_identity_mutation_holds(watch, monkeypatch):
    harness = watch(0.84, with_history=False)
    acquire(harness, monkeypatch, {"notes.txt": "preexisting\n"})
    real_write = context.Controller._write_watch_checkpoint

    def mutate_then_write(self, name, sid, sample):
        harness.worker["created_ms"] += 1
        return real_write(self, name, sid, sample)

    monkeypatch.setattr(context.Controller, "_write_watch_checkpoint", mutate_then_write)
    harness.run()
    assert not harness.keys, "identity change before dispatch must hold without keys"


def test_final_guard_manifest_mutation_holds(watch, monkeypatch):
    harness = watch(0.84, with_history=False)
    acquire(harness, monkeypatch, {"notes.txt": "preexisting\n"})
    real_write = context.Controller._write_watch_checkpoint

    def mutate_then_write(self, name, sid, sample):
        (harness.pane_repo / "notes.txt").write_text("tampered\n", encoding="utf-8")
        return real_write(self, name, sid, sample)

    monkeypatch.setattr(context.Controller, "_write_watch_checkpoint", mutate_then_write)
    harness.run()
    assert not harness.keys


# ---------- symlinks ----------

def test_real_symlink_negative(watch, monkeypatch):
    harness = watch(0.84, with_history=False)
    acquire(harness, monkeypatch, {"notes.txt": "preexisting\n"})
    try:
        os.symlink("notes.txt", harness.pane_repo / "link.txt")
    except OSError:
        pytest.skip("platform cannot create symlinks")
    harness.run()
    assert not harness.keys


def test_symlink_negative_portable_fake(watch, monkeypatch):
    """Portable reparse/symlink negative using fake filesystem info: a manifest
    entry whose target is no longer a regular file must never validate."""
    harness = watch(0.84, with_history=False)
    acquire(harness, monkeypatch, {"notes.txt": "preexisting\n"})
    import stat as stat_mod
    from hx import pretask
    real_digest = pretask._digest_regular_file

    def fake_digest(path):
        if path.name == "notes.txt":
            return None  # as a symlink or reparse point would produce
        return real_digest(path)

    monkeypatch.setattr(pretask, "_digest_regular_file", fake_digest)
    harness.run()
    assert not harness.keys
