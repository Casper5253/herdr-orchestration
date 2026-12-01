import datetime as dt
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from conftest import ProcessExit, register
from hx import context, ledger


def test_k1_dead_owner_recovery_preserves_mutual_exclusion(lab, monkeypatch):
    path = lab().lock_path
    path.write_text('{"pid":2147483647}', encoding="utf-8")
    monkeypatch.setattr(ledger, "_pid_alive", lambda pid: pid != 2147483647)
    inspected, first_inside = threading.Event(), threading.Event()
    real = ledger._stealable
    local = threading.local()

    def inspect(*args):
        stale = real(*args)
        if stale and getattr(local, "paused", False):
            inspected.set()
            assert first_inside.wait(5), "fixture never entered first critical section"
        return stale

    monkeypatch.setattr(ledger, "_stealable", inspect)

    def contender():
        local.paused = True
        try:
            ledger._acquire_lock(path, retries=3, delay=.01)
        except ledger.LockTimeout:
            return False
        return True

    with ThreadPoolExecutor(max_workers=1) as pool:
        second = pool.submit(contender)
        assert inspected.wait(5), "fixture never inspected original dead owner"
        with ledger.LeaseLock(path):
            first_inside.set()
            overlap = second.result(timeout=5)
    assert not overlap, "two waiters entered one critical section"


def test_t1_conflicting_file_admission_after_interrupted_publication(lab, monkeypatch):
    db = lab()
    publish = ledger._atomic_write_json
    with monkeypatch.context() as patch:
        def stop(path, data):
            if path == db.leases_path:
                raise ProcessExit()
            return publish(path, data)
        patch.setattr(ledger, "_atomic_write_json", stop)
        with pytest.raises(ProcessExit):
            register(db, "first", ["shared.py"])
    restarted = lab()
    assert restarted.get_task("first")["status"] == "open"
    try:
        register(restarted, "second", ["shared.py"])
    except ledger.OwnershipConflict:
        pass
    owners = [t["id"] for t in restarted.list_tasks() if t["status"] in db.OPEN_STATUSES
              and not t.get("released") and t["files"]]
    assert owners == ["first"], f"two open owners of shared.py: {owners}"


def test_t2_done_task_has_completion_checkpoint(lab):
    db = lab()
    register(db)
    db.set_status("build", "done")
    task = db.get_task("build")
    assert task["status"] == "done"
    assert task.get("checkpoint") and Path(task["checkpoint"]).is_file(), "done without a checkpoint"


def test_t3_retry_failed_close_counts_one_attempt(lab, monkeypatch):
    db = lab()
    register(db)
    save = db._save
    with monkeypatch.context() as patch:
        def lose_reply(*args):
            save(*args)
            raise ProcessExit()
        patch.setattr(db, "_save", lose_reply)
        with pytest.raises(ProcessExit):
            db.set_status("build", "failed")
    restarted = lab()
    assert restarted.get_task("build")["attempts"] == 1
    restarted.set_status("build", "failed")
    assert restarted.get_task("build")["attempts"] == 1, "one failed attempt counted twice"


def test_s1_foreign_project_close_preserves_reserved_seat(lab):
    first, second = lab("a"), lab("b")
    register(first)
    register(second)
    first.assign_task("build", owner="fixture-worker", method="persistent", agent="fixture-worker")
    before = json.loads(first.leases_path.read_text())["sessions"]
    assert before["fixture-worker"]["task_id"] == "build"
    second.set_status("build", "failed")
    assert json.loads(first.leases_path.read_text())["sessions"] == before, "foreign project released the seat"


def test_c4_one_compaction_charges_one_guard_count(lab, monkeypatch):
    db = lab()
    register(db)
    ctrl = context.Controller(db, {})
    member = {"kind":"codex", "name":"fixture-lead", "session_id":"fixture-session"}
    monkeypatch.setattr(ctrl, "_agent", lambda name: member)
    monkeypatch.setattr(ctrl, "_is_lead", lambda name: True)
    now = context._now()
    monkeypatch.setattr(context, "_now", lambda: now)
    monkeypatch.setattr(context, "telemetry", lambda *_: {
        "session_id":"fixture-session", "utilisation":.2, "sampled_at":now.isoformat()})
    ledger._atomic_write_json(ctrl.recovery_path, {"fixture-lead":{
        "session_id":"fixture-session", "work_item":"build", "utilisation":.9,
        "at":(now-dt.timedelta(seconds=5)).isoformat()}})
    publish = ledger._atomic_write_json
    with monkeypatch.context() as patch:
        def stop(path, data):
            if path == ctrl.recovery_path:
                raise ProcessExit()
            return publish(path, data)
        patch.setattr(ledger, "_atomic_write_json", stop)
        with pytest.raises(ProcessExit):
            ctrl.self_compacted("fixture-lead", "fixture-session", "build")
    def count():
        return json.loads(ctrl.guard_path.read_text())["fixture-lead"]["tasks"]["build"]["count"]
    assert count() == 1
    ctrl.self_compacted("fixture-lead", "fixture-session", "build")
    assert count() == 1, "one observed recovery consumed two units of guard budget"
