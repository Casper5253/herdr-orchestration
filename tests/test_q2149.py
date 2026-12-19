"""Cross-process local RAM admission with synthetic workers and isolated state."""
from __future__ import annotations

import datetime
import json
import multiprocessing
import os
from pathlib import Path

import pytest

from hx import devin, ocrun, usage
from tests.test_ocrun import SUCCESS_STREAM


def _options(root, name, mode="headless", worker="opencode"):
    cwd = root / name
    cwd.mkdir()
    return dict(cwd=cwd, title=name, worker=worker, mode=mode, model="synthetic", prompt="probe",
                routing_log=cwd / "routing.jsonl", policy={"ocrun": {"require_idle_pane_check": False},
                                                         "devin": {"local_stage_peak_gb": 0.5}})


def _contender(root, name, mode, worker, free, rendezvous):
    """Both cross the start line together. Neither exits until both have a verdict."""
    os.environ["HX_STATE_DIR"] = str(root / "state")
    options = _options(root, name, mode, worker)
    launched = False

    def hold():
        nonlocal launched
        launched = True
        rendezvous.wait(timeout=15)

    def execute(*args, **kwargs):
        hold()
        return 0, SUCCESS_STREAM, "", False, True

    def launch(script):
        (script.parent / "done.json").write_text('{"exit_code": 0}', encoding="utf-8")
        hold()
        return True

    def finish(*args, **kwargs):
        return ocrun._outcome_result(None, "synthetic", None, 1, 0, False, True, "visible", None)

    usage.free_memory_gb = lambda: free
    usage.live_members = lambda: []
    ocrun.execute = execute
    ocrun.launch_visible = launch
    ocrun._finish_opencode_visible = ocrun._finish_codex_visible = finish
    rendezvous.wait(timeout=15)
    if worker == "devin":
        # A local Devin run performs its final RAM check inside acquire_slot.
        try:
            slot = devin.acquire_slot(1, 60, {"id": "devin", "stage_peak_gb": 0.5})
        except devin.LocalMemoryRefusal as exc:
            result = {"ok": False, "failure": {"kind": "busy", "reason": str(exc)}}
        else:
            assert slot is not None
            hold()
            devin.release_slot(slot, "devin")
            result = {"ok": True}
    else:
        result = ocrun.run_visible(options) if mode == "direct" else ocrun.run(**options)
    if not launched:
        rendezvous.wait(timeout=15)
    (root / f"{name}.json").write_text(json.dumps([launched, result]), encoding="utf-8")


@pytest.mark.parametrize("second", [
    ("headless", "opencode"), ("visible", "codex"), ("direct", "opencode"), ("headless", "devin"),
])
@pytest.mark.parametrize(("free", "expected"), [(2.0, 1), (2.25, 2)])
def test_shared_admission_across_processes(tmp_path, second, free, expected):
    ctx = multiprocessing.get_context("spawn")
    barrier = ctx.Barrier(2)
    workers = [ctx.Process(target=_contender, args=(tmp_path, name, *kind, free, barrier))
               for name, kind in (("first", ("headless", "opencode")), ("second", second))]
    for proc in workers:
        proc.start()
    for proc in workers:
        proc.join(40)
        assert proc.exitcode == 0
    outcomes = [json.loads((tmp_path / f"{name}.json").read_text(encoding="utf-8"))
                for name in ("first", "second")]
    assert sum(launched for launched, _ in outcomes) == expected
    for (launched, result), worker in zip(outcomes, ("opencode", second[1])):
        assert result["ok"] is launched
        if not launched:
            assert result["failure"]["kind"] == ("busy" if worker == "devin" else "memory")
            amount = "0.50" if worker == "devin" else "0.500"
            assert f"{amount} GiB reserved" in result["failure"]["reason"]
            assert "run_dir" not in result
    assert devin.active_slots() == []
    assert not list(devin.slots_dir().glob("ram-*.json"))


@pytest.fixture
def local(monkeypatch, tmp_path):
    monkeypatch.setattr(usage, "live_members", lambda: [])
    monkeypatch.setattr(usage, "free_memory_gb", lambda: 2.0)
    monkeypatch.setattr(ocrun, "execute", lambda *a, **k: (0, SUCCESS_STREAM, "", False, True))
    monkeypatch.setattr(ocrun, "launch_visible", lambda *a: pytest.fail("unexpected launch"))
    return lambda name, *args: _options(tmp_path, name, *args)


def test_direct_visible_cannot_skip_a_held_headless_budget(local, monkeypatch):
    def execute(*args, **kwargs):
        assert devin.active_slots() == []
        result = ocrun.run_visible(dict(local("inner", "visible", "codex"), memory_checked=True))
        assert result["failure"]["kind"] == "memory"
        return 0, SUCCESS_STREAM, "", False, True

    monkeypatch.setattr(ocrun, "execute", execute)
    assert ocrun.run(**local("outer"))["ok"]


def test_devin_rechecks_under_its_slot_lock_and_counts_each_worker_once(local, monkeypatch):
    def execute(*args, **kwargs):
        info = {"id": "devin", "stage_peak_gb": 0.5}
        with pytest.raises(devin.LocalMemoryRefusal):
            devin.acquire_slot(1, 60, info)
        monkeypatch.setattr(usage, "free_memory_gb", lambda: 2.25)
        slot = devin.acquire_slot(1, 60, info)
        assert slot is not None
        assert len(devin.active_slots()) == 1
        assert ocrun._heavy_memory_failure({})["kind"] == "memory"
        devin.release_slot(slot, "devin")
        return 0, SUCCESS_STREAM, "", False, True

    monkeypatch.setattr(ocrun, "execute", execute)
    assert ocrun.run(**local("outer"))["ok"]


def test_non_devin_counts_existing_devin_once(local, monkeypatch):
    slot = devin.acquire_slot(1, 60, {"id": "devin", "stage_peak_gb": 0.5})
    assert slot is not None
    assert ocrun.run(**local("refused"))["failure"]["kind"] == "memory"
    monkeypatch.setattr(usage, "free_memory_gb", lambda: 2.25)
    assert ocrun.run(**local("fits"))["ok"]
    assert [s["id"] for s in devin.active_slots()] == ["devin"]


@pytest.mark.parametrize("how", ["failed-launch", "exception", "exit", "unconfirmed"])
def test_reservation_lifetime(local, monkeypatch, how):
    held = []

    def observe():
        paths = list(devin.slots_dir().glob("ram-*.json"))
        assert len(paths) == 1
        held.extend(paths)
        assert not devin.active_slots()
        assert ocrun._heavy_memory_failure({})["kind"] == "memory"

    def execute(*args, **kwargs):
        observe()
        if how == "exception":
            raise RuntimeError("synthetic start failure")
        if how == "unconfirmed":
            return None, "", "", True, False
        return 0, SUCCESS_STREAM, "", False, True

    def launch(script):
        observe()
        return False

    monkeypatch.setattr(ocrun, "execute", execute)
    monkeypatch.setattr(ocrun, "launch_visible", launch)
    if how == "exception":
        with pytest.raises(RuntimeError, match="synthetic start failure"):
            ocrun.run(**local("error"))
    else:
        mode = "visible" if how == "failed-launch" else "headless"
        result = ocrun.run(**local("one", mode))
        assert result["ok"] is (how == "exit")
    assert len(held) == 1
    if how == "unconfirmed":
        assert held[0].exists()
        assert ocrun.run(**local("retry"))["failure"]["kind"] == "memory"
    else:
        assert not held[0].exists()
        assert ocrun._heavy_memory_failure({}) is None


def _seed_claim(**changes):
    directory = devin.slots_dir()
    directory.mkdir(exist_ok=True, parents=True)
    data = {"id": "test", "stage_peak_gb": 0.5, "expires_at": "2099-01-01T00:00:00+00:00", **changes}
    path = directory / "ram-test.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


@pytest.mark.parametrize("bad", ["truncated", "wrong-owner", "invalid-peak", "invalid-expiry"])
def test_malformed_claim_holds_both_local_routes_but_not_cloud_or_dry_run(local, monkeypatch, bad):
    path = _seed_claim()
    if bad == "truncated":
        path.write_text("{", encoding="utf-8")
    elif bad == "wrong-owner":
        _seed_claim(id="other")
    elif bad == "invalid-peak":
        _seed_claim(stage_peak_gb=-1)
    else:
        _seed_claim(expires_at="unknown")
    monkeypatch.setattr(usage, "free_memory_gb", lambda: 10.0)
    monkeypatch.setattr(ocrun, "execute", lambda *a, **k: pytest.fail("unexpected launch"))
    result = ocrun.run(**local("refused"))
    assert result["failure"]["kind"] == "memory"
    assert "reservations" in result["failure"]["reason"]
    with pytest.raises(devin.LocalMemoryRefusal):
        devin.acquire_slot(1, 60, {"id": "d", "stage_peak_gb": 0.5})
    monkeypatch.setattr(ocrun, "run_devin_cloud", lambda *a, **k: {"ok": True})
    assert ocrun.run(**local("cloud", "headless", "devin"), cloud=True, repo="synthetic/repo")["ok"]
    assert ocrun.run(**local("dry"), dry_run=True)["ok"]
    assert path.is_file()


def test_expired_claim_is_recovered(local):
    path = _seed_claim(expires_at="2000-01-01T00:00:00+00:00")
    assert ocrun.run(**local("next"))["ok"]
    assert not path.exists()


def test_cannot_publish_budget_refuses_before_launch(local, monkeypatch):
    def fail(*a, **k):
        raise PermissionError("private synthetic detail")

    monkeypatch.setattr(os, "replace", fail)
    monkeypatch.setattr(ocrun, "execute", lambda *a, **k: pytest.fail("unexpected launch"))
    result = ocrun.run(**local("denied"))
    assert result["failure"]["kind"] == "memory"
    assert "private" not in result["failure"]["reason"]
    assert "run_dir" not in result
    assert not list(devin.slots_dir().glob("ram-*.json"))


def test_reclaiming_dead_devin_does_not_charge_its_replacement_twice(local, monkeypatch):
    monkeypatch.setattr(devin, "pid_alive", lambda pid: False)
    first = devin.acquire_slot(1, 60, {"id": "stale", "hx_pid": 123, "stage_peak_gb": 0.5})
    assert first is not None
    assert devin.acquire_slot(1, 60, {"id": "next", "stage_peak_gb": 0.5}) == first


def test_wrong_owner_cannot_release_another_budget(local, monkeypatch):
    def execute(*args, **kwargs):
        claim, = devin.slots_dir().glob("ram-*.json")
        devin.release_slot(claim, "foreign")
        assert claim.exists()
        assert ocrun._heavy_memory_failure({})["kind"] == "memory"
        return 0, SUCCESS_STREAM, "", False, True

    monkeypatch.setattr(ocrun, "execute", execute)
    assert ocrun.run(**local("held"))["ok"]
    assert ocrun._heavy_memory_failure({}) is None


def test_admission_lock_cannot_age_out_while_the_owner_reads_ram(local, monkeypatch):
    monkeypatch.setattr(devin, "SLOT_LOCK_WAIT_S", 0)
    with devin.local_admission_lock():
        os.utime(devin.slots_dir() / ".lock", (1, 1))
        assert ocrun.run(**local("busy"))["failure"]["kind"] == "memory"
        assert devin.acquire_slot(1, 60, {"id": "d", "stage_peak_gb": 0.5}) is None
    assert ocrun.run(**local("after"))["ok"]


def test_visible_unconfirmed_holds_through_grace_then_recovers(local, monkeypatch):
    clock = devin._utcnow()
    monkeypatch.setattr(devin, "_utcnow", lambda: clock)
    monkeypatch.setattr(ocrun, "launch_visible", lambda script: True)
    monkeypatch.setattr(ocrun, "wait_for_done", lambda *args: False)
    monkeypatch.setattr(ocrun, "find_session_by_title", lambda *a, **k: None)
    result = ocrun.run(**local("timeout", "visible"), timeout=15)
    assert result["retry_safe"] is False
    clock += datetime.timedelta(seconds=15 + devin.SLOT_GRACE_S - 1)
    assert ocrun.run(**local("early"))["failure"]["kind"] == "memory"
    clock += datetime.timedelta(seconds=1)
    assert ocrun.run(**local("late"))["ok"]
