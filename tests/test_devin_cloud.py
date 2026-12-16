from __future__ import annotations

import datetime as dt
import json
import subprocess
from pathlib import Path

import pytest

from hx import devin, ocrun

MODEL = "swe-2-1-xhigh"
PREVIEW_END = dt.datetime(2027, 1, 4, tzinfo=dt.timezone.utc)
NOW = PREVIEW_END - dt.timedelta(days=15)
MARKER = "CLOUD-RESULT branch=cloud/Q-1907 commit=492a610 acus={} session=devin-42"


@pytest.fixture
def cloud(tmp_path, monkeypatch):
    binary = tmp_path / "devin.exe"
    binary.write_text("test placeholder", encoding="utf-8")
    policy = {
        "ocrun": {"require_idle_pane_check": False},
        "devin": {
            "enabled": True,
            "bin": str(binary),
            "allowed_models": [MODEL],
            "cloud": {
                "enabled": True, "target_running": 2, "max_concurrent": 4,
                "preview_ends_at": PREVIEW_END.isoformat(), "allow_metered": False,
            },
            "promo": {"ends_at": "2027-12-31T00:00:00Z"},
        },
    }
    monkeypatch.setattr("hx.usage.load_policy", lambda: policy)
    monkeypatch.setattr("hx.usage.live_members", lambda: [])
    monkeypatch.setattr(ocrun, "_utcnow", lambda: NOW)
    calls = []

    def fake_execute(command, cwd, timeout, env=None):
        calls.append(command)
        return 0, MARKER.format("0") + "\n9 passed in 0.16s", "", False, True

    monkeypatch.setattr(ocrun, "execute", fake_execute)

    def run(**overrides):
        options = dict(cwd=tmp_path, worker="devin", policy=policy,
                       repo="herdr-orchestration", cloud=True, task_id="Q-1907")
        return ocrun.run("Review the route.", MODEL, **(options | overrides))

    return policy, calls, run


def test_dry_run_shows_exact_command_and_wrapped_prompt(cloud, tmp_path, capsys):
    _, calls, run = cloud
    args = [
        "--worker", "devin", "--cloud", "--repo", "herdr-orchestration",
        "--model", MODEL, "--cwd", str(tmp_path), "--task-id", "Q-1907",
        "--dry-run", "Review the route.",
    ]
    assert ocrun.main(args) == 0
    plan = json.loads(capsys.readouterr().out)
    assert calls == []
    assert not (tmp_path / ".hx").exists()
    result = run()
    assert result["ok"] and result["route"] == "ocrun-devin-cloud"
    assert plan["command"] == calls[0]
    assert plan["command_line"] == subprocess.list2cmdline(calls[0])
    assert plan["command"][:5] == [str(tmp_path / "devin.exe"), "--cloud", "--model", MODEL, "-p"]
    assert plan["prompt"] == calls[0][-1]
    for text in ("Review the route.", "~/repos/herdr-orchestration", "cloud/Q-1907",
                 "origin/main", "git push", "never open a PR", "devin_session_insights"):
        assert text in plan["prompt"]
    assert result["test_summary"] == "9 passed in 0.16s"


@pytest.mark.parametrize("flags", [
    ["--worker", "opencode", "--cloud", "--repo", "r"],
    ["--worker", "devin", "--cloud"],
    ["--worker", "devin", "--repo", "r"],
])
def test_invalid_cloud_flags(cloud, flags):
    with pytest.raises(SystemExit):
        ocrun.main([*flags, "--model", MODEL, "brief"])
    assert cloud[1] == []


@pytest.mark.parametrize("dry_run", [False, True])
def test_cloud_profile_is_validated_before_dispatch(cloud, dry_run):
    policy, calls, run = cloud
    missing = run(profile="missing", dry_run=dry_run, allow_preflight_risk=True)
    assert missing["failure"]["kind"] == "admission"
    assert "unknown profile missing" in missing["failure"]["reason"]
    policy["profiles"] = {"example": {"deny": [], "allow": [], "write_roots": ["cwd"]}}
    unsupported = run(profile="example", dry_run=dry_run)
    assert unsupported["failure"]["kind"] == "admission"
    assert "cannot apply a local execution profile" in unsupported["failure"]["reason"]
    assert calls == []


def test_cloud_cap_is_separate_and_a_dead_local_pid_does_not_free_cloud_space(cloud, tmp_path, monkeypatch):
    _, calls, run = cloud
    local = [devin.acquire_slot(2, 60, devin.new_slot_info(tmp_path, str(n), MODEL), now=NOW) for n in range(2)]
    assert all(local)
    assert devin.acquire_slot(2, 60, devin.new_slot_info(tmp_path, "full", MODEL), now=NOW) is None
    slots = [devin.acquire_cloud_slot(4, 60, devin.new_slot_info(tmp_path, str(n), MODEL), now=NOW) for n in range(4)]
    assert all(slots) and len(set(slots)) == 4
    monkeypatch.setattr(devin, "pid_alive", lambda pid: False)
    assert run()["failure"]["kind"] == "busy"
    assert calls == []
    later = NOW + dt.timedelta(seconds=60 + devin.SLOT_GRACE_S)
    monkeypatch.setattr(ocrun, "_utcnow", lambda: later)
    assert run()["ok"]
    assert len(calls) == 1


def test_disconnected_client_keeps_capacity_until_the_lease_expires(cloud, monkeypatch):
    policy, _, run = cloud
    policy["devin"]["cloud"]["max_concurrent"] = 1
    monkeypatch.setattr(ocrun, "execute", lambda *args, **kwargs: (1, "", "disconnected", False, True))
    result = run(timeout=30)
    assert result["failure"]["kind"] == "exit"
    assert result["retry_safe"] is False
    assert run(timeout=30)["failure"]["kind"] == "busy"
    later = NOW + dt.timedelta(seconds=30 + devin.SLOT_GRACE_S)
    monkeypatch.setattr(ocrun, "_utcnow", lambda: later)
    monkeypatch.setattr(ocrun, "execute", lambda *args, **kwargs: (0, MARKER.format("unknown"), "", False, True))
    assert run(timeout=30)["ok"]
    assert run(timeout=30)["ok"]


def test_in_flight_receipt_allows_a_second_eligible_run(cloud, monkeypatch):
    _, _, run = cloud
    launched = 0

    def execute(*args, **kwargs):
        nonlocal launched
        launched += 1
        if launched == 1:
            assert run()["ok"]
        return 0, MARKER.format("0"), "", False, True

    monkeypatch.setattr(ocrun, "execute", execute)
    assert run()["ok"]
    assert launched == 2


@pytest.mark.parametrize("write_fails", [False, True])
def test_metering_is_recorded_before_release_and_fails_closed(cloud, tmp_path, monkeypatch, write_fails):
    policy, _, run = cloud
    original_release = devin.release_slot
    attempts = []

    def fail_to_write(*args):
        raise PermissionError("metering store became unwritable")

    def release_after_recording(slot, slot_id):
        if not attempts:
            receipt = slot.parent / f"metering-{slot_id}.json"
            assert receipt.read_text(encoding="utf-8").strip() == ("" if write_fails else "0.35")
        attempts.append(slot_id)
        original_release(slot, slot_id)

    if write_fails:
        monkeypatch.setattr(devin, "_write_cloud_metering", fail_to_write)
    monkeypatch.setattr(devin, "release_slot", release_after_recording)
    monkeypatch.setattr(
        ocrun, "execute", lambda *args, **kwargs: (
            0, MARKER.format("0.35 acus=0") + "\n9 passed", MARKER.format("0"), False, True,
        ),
    )
    log = tmp_path / "routing.jsonl"
    result = run(routing_log=log)
    assert result["ok"] is not write_fails
    assert "0.35" in result["warning"] and result["acus"] == 0.35
    last = json.loads(log.read_text(encoding="utf-8").splitlines()[-1])
    assert last["route"] == "ocrun-devin-cloud" and last["acus"] == 0.35

    monkeypatch.setattr(ocrun, "execute", lambda *args, **kwargs: (0, MARKER.format("0"), "", False, True))
    assert "allow_metered" in run()["failure"]["reason"]
    policy["devin"]["cloud"]["allow_metered"] = True
    assert run()["ok"]


@pytest.mark.parametrize(("transcript", "acus", "session"), [
    (MARKER.format("0"), 0, "devin-42"),
    (MARKER.format("unknown").replace("devin-42", "unknown"), None, None),
    (MARKER.format("0.35") + "\n" + MARKER.format("unknown"), 0.35, "devin-42"),
    (MARKER.format("0.35 acus=0"), 0.35, "devin-42"),
    (MARKER.format("0 acus=0.35"), 0.35, "devin-42"),
])
def test_parser_preserves_a_positive_acu_observation(transcript, acus, session):
    result = devin.parse_cloud_result(f"Working…\n{transcript}\n9 passed in 0.16s\n")
    assert result == {
        "branch": "cloud/Q-1907", "commit": "492a610", "acus": acus,
        "session_id": session, "test_summary": "9 passed in 0.16s",
    }


def test_missing_result_is_a_failure(cloud, monkeypatch):
    _, _, run = cloud
    assert devin.parse_cloud_result("no marker") is None
    assert devin.parse_cloud_result(MARKER.format("nan")) is None
    monkeypatch.setattr(ocrun, "execute", lambda *args, **kwargs: (0, "done", "", False, True))
    assert "missing CLOUD-RESULT" in run()["failure"]["reason"]


def test_preview_cutoff_refuses_cloud_without_expiring_local_promo(cloud, monkeypatch):
    policy, calls, run = cloud
    monkeypatch.setattr(ocrun, "_utcnow", lambda: PREVIEW_END)
    assert "preview ended" in run()["failure"]["reason"]
    assert calls == []
    assert devin.promo_status(policy, now=PREVIEW_END)["active"]
    shipped = json.loads((Path(__file__).resolve().parents[1] / "policy.json").read_text(encoding="utf-8"))
    assert shipped["devin"]["cloud"] == policy["devin"]["cloud"]
    assert shipped["devin"]["promo"]["ends_at"] == policy["devin"]["promo"]["ends_at"]
