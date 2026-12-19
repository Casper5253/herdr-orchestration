"""Q-2145 correction round 3 of 3: the five independently reproduced watcher
probes on exact base 2024534 — persistence-failure recapture, busy-seat
acquisition, foreign-cwd acquisition, byte-identical same-path replacement,
and a newer completed boundary appearing before the final send — plus ledger
authoritative acquisition binding, nonce linkage, and legacy-task safety."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

import test_q2145 as base  # noqa: F401
from hx import context, host, ledger, pretask

from test_q2145_snapshot import watch  # noqa: F401  (shared fixture)
from test_q2145_snapshot_r2 import acquire, cli_assign, prepare


def test_persistence_failure_is_durable_ineligible_no_recapture(watch, monkeypatch):
    """Probe 1: the manifest/record persistence fails at the first verified
    CLI assignment. The assignment still commits — so the durable ineligible
    binding must commit with it, inside authoritative ledger state. A retry
    after late dirt appears must never recapture."""
    harness = watch(0.84, with_history=False)
    prepare(harness, {"notes.txt": "preexisting\n"})
    harness.led.add_task("t-done", "Completed earlier work", "dev-opencode",
                         ["owned.py"], worktree=str(harness.other))
    real_commit = pretask.commit
    state = {"fail": True}

    def flaky(*args, **kwargs):
        if state["fail"]:
            return False  # simulated persistence failure of the acquisition record
        return real_commit(*args, **kwargs)

    monkeypatch.setattr(pretask, "commit", flaky)
    cli_assign(harness, monkeypatch)
    assert harness.led.get_task("t-done")["status"] == "assigned", "assignment itself still works"
    # late dirt appears AFTER the first assignment
    (harness.pane_repo / "late.txt").write_text("late\n", encoding="utf-8")
    # retry the same acquisition with persistence restored
    state["fail"] = False
    harness.led.set_status("t-done", "ready")
    cli_assign(harness, monkeypatch)
    harness.led.set_status("t-done", "failed")
    harness.run()
    assert not harness.keys, "a retry after a failed first capture must never recapture late dirt"


def test_durable_ineligible_even_when_proof_file_missing(watch, monkeypatch):
    """Even when the sidecar proof file is absent/removed, the ledger-bound
    acquisition state decides: no recapture and no exception to the hold."""
    harness = watch(0.84, with_history=False)
    acquire(harness, monkeypatch, {"notes.txt": "preexisting\n"})
    sidecar = pretask.snapshot_path(harness.led, "t-done")
    if sidecar is not None and sidecar.exists():
        sidecar.unlink()
    harness.run()
    assert not harness.keys, "missing sidecar must never be repaired or excused"


def test_busy_seat_at_acquisition_holds(watch, monkeypatch):
    """Probe 2: the seat is genuinely verified but status=working at the actual
    acquisition; later the same identity is idle. Ongoing work at acquisition
    is not a pre-task baseline."""
    harness = watch(0.84, with_history=False)
    busy = dict(harness.worker)
    busy["status"] = "working"
    acquire(harness, monkeypatch, {"notes.txt": "preexisting\n"}, seat=busy)
    harness.run()
    assert not harness.keys, "a seat busy at acquisition can never prove a pre-task baseline"


def test_foreign_cwd_at_acquisition_holds(watch, monkeypatch):
    """Probe 3: the verified seat's cwd resolves to a different registered
    worktree at acquisition; the snapshot must bind the actual pane root
    evidence, not assume the ledger root."""
    harness = watch(0.84, with_history=False)
    foreign = dict(harness.worker)
    foreign["cwd"] = str(harness.other)
    acquire(harness, monkeypatch, {"notes.txt": "preexisting\n"}, seat=foreign)
    harness.run()
    assert not harness.keys, "acquisition from a foreign pane root must be ineligible"


def test_byte_identical_replacement_holds(watch, monkeypatch):
    """Probe 4: same path, same bytes, NEW file identity via os.replace.
    The digest matches exactly — the replacement itself must hold."""
    harness = watch(0.84, with_history=False)
    acquire(harness, monkeypatch, {"notes.txt": "preexisting\n"})
    content = (harness.pane_repo / "notes.txt").read_bytes()
    staging = harness.pane_repo / "staging.tmp"
    staging.write_bytes(content)
    os.replace(staging, harness.pane_repo / "notes.txt")
    assert (harness.pane_repo / "notes.txt").read_bytes() == content
    harness.run()
    assert not harness.keys, "a same-path replacement must hold even with byte-identical content"


def test_newer_completed_boundary_at_final_guard_holds(watch, monkeypatch):
    """Probe 5: after the decision, a newer task owned by the seat closes
    before the send. The boundary the proof was validated for is stale."""
    harness = watch(0.84, with_history=False)
    acquire(harness, monkeypatch, {"notes.txt": "preexisting\n"})
    real_write = context.Controller._write_watch_checkpoint

    def mutate_then_write(self, name, sid, sample):
        harness.led.add_task("t-newer", "newer completed work", "dev-opencode",
                             ["other2.py"], worktree=str(harness.other))
        harness.led.assign_task("t-newer", owner="dev-opencode")
        harness.led.set_status("t-newer", "failed")
        return real_write(self, name, sid, sample)

    monkeypatch.setattr(context.Controller, "_write_watch_checkpoint", mutate_then_write)
    harness.run()
    assert not harness.keys, "a newer completed boundary before the send must hold without keys"


def test_reopened_work_at_final_guard_holds(watch, monkeypatch):
    """The boundary task itself being reopened before the send invalidates
    the finished boundary."""
    harness = watch(0.84, with_history=False)
    acquire(harness, monkeypatch, {"notes.txt": "preexisting\n"})
    real_write = context.Controller._write_watch_checkpoint

    def mutate_then_write(self, name, sid, sample):
        harness.led.set_status("t-done", "in_progress")
        harness.led.set_status("t-done", "failed")  # reopen + reclose: revision advanced
        return real_write(self, name, sid, sample)

    monkeypatch.setattr(context.Controller, "_write_watch_checkpoint", mutate_then_write)
    harness.run()
    assert not harness.keys


def test_turn_advance_at_final_guard_holds(watch, monkeypatch):
    """A new turn between decision and send means new work happened."""
    harness = watch(0.84, with_history=False)
    acquire(harness, monkeypatch, {"notes.txt": "preexisting\n"})
    real_write = context.Controller._write_watch_checkpoint

    def mutate_then_write(self, name, sid, sample):
        harness.worker["turn"] = harness.worker.get("turn", 0) + 1
        return real_write(self, name, sid, sample)

    monkeypatch.setattr(context.Controller, "_write_watch_checkpoint", mutate_then_write)
    harness.run()
    assert not harness.keys


def test_legacy_task_without_acquisition_holds(watch, monkeypatch):
    """A previously assigned/closed task with no acquisition record — the
    legacy shape — must never retroactively gain proof."""
    harness = watch(0.84, with_history=False)
    prepare(harness, {"notes.txt": "preexisting\n"})
    harness.led.add_task("t-done", "Completed earlier work", "dev-opencode",
                         ["owned.py"], worktree=str(harness.other))
    # legacy acquisition: direct ledger call, no CLI, then strip any record
    harness.led.assign_task("t-done", owner="dev-opencode")
    harness.led.set_status("t-done", "failed")
    sidecar = pretask.snapshot_path(harness.led, "t-done")
    if sidecar is not None and sidecar.exists():
        sidecar.unlink()
    task = harness.led.get_task("t-done")
    if "acquisition" in task:
        harness.led.update_task("t-done", acquisition=None)
    harness.run()
    assert not harness.keys


def test_sidecar_from_wrong_acquisition_holds(watch, monkeypatch):
    """A sidecar whose acquisition id does not match the ledger-bound id is
    foreign evidence — non-authoritative at best."""
    harness = watch(0.84, with_history=False)
    acquire(harness, monkeypatch, {"notes.txt": "preexisting\n"})
    sidecar = pretask.snapshot_path(harness.led, "t-done")
    assert sidecar is not None and sidecar.exists()
    doc = json.loads(sidecar.read_text(encoding="utf-8"))
    doc["acquisition"] = "foreign-acquisition-id"
    sidecar.write_text(json.dumps(doc), encoding="utf-8")
    harness.run()
    assert not harness.keys, "a sidecar not linked to the authoritative acquisition must hold"


def test_positive_normal_verified_flow_still_compacts(watch, monkeypatch):
    """The genuine positive: fresh verified idle opencode CLI assignment,
    assigned -> in_progress -> closed, exact pane root, real fake session /
    address / generation — the pre-task baseline is still excused."""
    harness = watch(0.84, with_history=False)
    acquire(harness, monkeypatch, {"notes.txt": "preexisting\n", "data/ref.log": "x\n"})
    harness.run()
    assert harness.keys == ["t-oc"], f"clean verified acquisition must compact; got {harness.keys}"
