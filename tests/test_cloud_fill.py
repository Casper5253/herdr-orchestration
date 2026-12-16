from __future__ import annotations

import datetime as dt
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest

from hx import __main__ as hx_main
from hx import cloud, devin, ocrun, spawn

MODEL = "swe-2-1-xhigh"
PREVIEW_END = dt.datetime(2027, 1, 4, tzinfo=dt.timezone.utc)
NOW = PREVIEW_END - dt.timedelta(days=15)
MARKER = "CLOUD-RESULT branch=cloud/Q-2001 commit=abc1234 acus={} session=devin-99"


def _write_job(root: Path, filename: str, repo: str, jotarium: str, prompt: str, *, blank_sep: bool = False) -> Path:
    qdir = root / ".hx" / "cloud-queue"
    qdir.mkdir(parents=True, exist_ok=True)
    sep = "\n\n" if blank_sep else "\n"
    path = qdir / filename
    path.write_text(f"repo: {repo}\njotarium: {jotarium}{sep}{prompt}\n", encoding="utf-8")
    return path


@pytest.fixture
def cloud_env(tmp_path, monkeypatch):
    binary = tmp_path / "devin.exe"
    binary.write_text("placeholder", encoding="utf-8")
    policy = {
        "ocrun": {"require_idle_pane_check": False},
        "devin": {
            "enabled": True,
            "bin": str(binary),
            "allowed_models": [MODEL],
            "models": {"medium": MODEL},
            "cloud": {
                "enabled": True,
                "target_running": 2,
                "max_concurrent": 4,
                "preview_ends_at": PREVIEW_END.isoformat(),
                "allow_metered": False,
            },
            "promo": {"ends_at": "2027-12-31T00:00:00Z"},
        },
    }
    monkeypatch.setattr("hx.usage.load_policy", lambda: policy)
    monkeypatch.setattr("hx.usage.live_members", lambda: [])
    monkeypatch.setattr(cloud, "_utcnow", lambda: NOW)
    monkeypatch.setattr(cloud, "_read_fill_registry", lambda path: None)
    monkeypatch.setattr(ocrun, "_utcnow", lambda: NOW)
    monkeypatch.setenv("HX_PROJECT_ROOT", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(ocrun, "execute", lambda *a, **kw: pytest.fail("unexpected worker"))

    launched: list[dict] = []
    next_pid = 4000

    def fake_popen(cmd, **kwargs):
        nonlocal next_pid
        next_pid += 1
        stdout = kwargs.get("stdout")
        log_name = getattr(stdout, "name", None)
        launched.append({"cmd": list(cmd), "kwargs": dict(kwargs), "log": log_name, "pid": next_pid})
        return SimpleNamespace(pid=next_pid)

    monkeypatch.setattr(spawn, "Popen", fake_popen)
    return tmp_path, policy, launched


def test_queue_ordering_and_job_parsing(cloud_env):
    root, policy, launched = cloud_env
    _write_job(root, "10-third.md", "repo-c", "Q-3", "Third prompt.")
    _write_job(root, "01-first.md", "repo-a", "Q-1", "First prompt line 1.\nFirst prompt line 2.")
    _write_job(root, "02-second.md", "repo-b", "Q-2", "Second prompt.", blank_sep=True)
    (root / ".hx" / "cloud-queue" / "00-ignore.txt").write_text("not markdown", encoding="utf-8")
    (root / ".hx" / "cloud-queue" / "00-bad.md").write_text("no headers here\n", encoding="utf-8")

    result = cloud.fill(root=root, policy=policy, now=NOW)
    assert result["ok"] is True
    assert [item["filename"] for item in result["started"]] == ["01-first.md", "02-second.md"]
    assert [item["filename"] for item in result["skipped"]] == ["00-bad.md"]
    assert result["remaining"] == 2  # 00-bad.md + 10-third.md still in queue

    assert len(launched) == 2
    assert Path(launched[0]["log"]) == root / ".hx" / "cloud-runs" / "01-first.log"
    assert Path(launched[1]["log"]) == root / ".hx" / "cloud-runs" / "02-second.log"
    assert [j["filename"] for j in cloud.status()["queue"]] == ["00-bad.md", "10-third.md"]


def test_atomic_claim_under_two_concurrent_fills(cloud_env):
    root, policy, launched = cloud_env
    for i in range(6):
        _write_job(root, f"{i:02d}-job.md", "repo", f"Q-{i}", "Prompt")
    barrier = threading.Barrier(2)

    def worker():
        barrier.wait(timeout=5)
        return cloud.fill()

    with ThreadPoolExecutor(2) as pool:
        results = [pool.submit(worker) for _ in range(2)]
    names = [j["filename"] for res in results for j in res.result()["started"]]
    assert sorted(names) == ["00-job.md", "01-job.md"]
    assert cloud.fill()["started"] == []
    assert len(launched) == len(cloud.status()["running"]) == 2
    assert len(cloud.status()["queue"]) == 4


def test_failed_spawn_leaves_job_available(cloud_env, monkeypatch):
    root, _, launched = cloud_env
    job = _write_job(root, "one.md", "repo", "Q-1", "First")

    def fail(*args, **kwargs):
        raise OSError("no process")

    with monkeypatch.context() as m:
        m.setattr(spawn, "Popen", fail)
        assert "no process" in cloud.fill()["refusal"]
    assert job.exists() and not cloud.status()["running"]
    assert cloud.fill()["started"][0]["filename"] == "one.md"


def test_dead_launcher_and_late_child_cannot_take_replacement(cloud_env, monkeypatch):
    root, _, launched = cloud_env
    job = _write_job(root, "one.md", "repo", "Q-1", "First")
    assert cloud.fill()["ok"]
    later = NOW + dt.timedelta(seconds=devin.SLOT_GRACE_S)
    monkeypatch.setattr(cloud, "_utcnow", lambda: later)
    monkeypatch.setattr(ocrun, "_utcnow", lambda: later)
    assert cloud.fill()["started"][0]["filename"] == "one.md"
    assert cloud.run_job(*launched[0]["cmd"][-3:]) == 1
    assert job.exists() and len(cloud.status()["running"]) == 1
    calls = []

    def execute(cmd, *args, **kwargs):
        calls.append(cmd)
        assert not cloud.fill()["started"]
        return 0, MARKER.format("0"), "", False, True

    monkeypatch.setattr(ocrun, "execute", execute)
    assert cloud.run_job(*launched[1]["cmd"][-3:]) == 0
    assert len(calls) == 1 and "First" in calls[0][-1]
    assert not job.exists() and (job.parent / "started" / job.name).exists()
    assert not cloud.status()["running"]


@pytest.mark.parametrize("stop", ["preview", "metered", "paused"])
def test_stop_between_fill_and_child_keeps_job(cloud_env, monkeypatch, stop):
    root, policy, launched = cloud_env
    job = _write_job(root, "one.md", "repo", "Q-1", "Prompt")
    cloud.fill()
    if stop == "preview":
        monkeypatch.setattr(ocrun, "_utcnow", lambda: PREVIEW_END)
    elif stop == "metered":
        (devin.cloud_slots_dir() / "metering-other.json").write_text("1")
    else:
        policy["devin"]["cloud"]["target_running"] = 0
    assert cloud.run_job(*launched[0]["cmd"][-3:]) == 1
    assert job.exists() and not cloud.status()["running"] and len(launched) == 1


def test_target_default_cap_and_cloud_slot_counting(cloud_env):
    root, policy, launched = cloud_env
    for i in range(5):
        _write_job(root, f"{i:02d}-job.md", "herdr-orchestration", f"Q-{i}", f"Prompt {i}")

    # Default target_running is 2 when omitted from policy.
    del policy["devin"]["cloud"]["target_running"]
    # Local slots must not count toward cloud target.
    assert devin.acquire_slot(2, 60, devin.new_slot_info(root, "local-1", MODEL), now=NOW) is not None
    # One active cloud slot + one expired cloud slot -> running count is 1.
    assert devin.acquire_cloud_slot(4, 60, devin.new_slot_info(root, "cloud-live", MODEL), now=NOW) is not None
    expired_at = NOW - dt.timedelta(seconds=60 + devin.SLOT_GRACE_S + 10)
    assert devin.acquire_cloud_slot(4, 60, devin.new_slot_info(root, "cloud-old", MODEL), now=expired_at) is not None

    first = cloud.fill(root=root, policy=policy, now=NOW)
    assert first["ok"] is True
    assert first["target"] == 2
    assert first["running"] == 1
    assert first["free"] == 1
    assert [item["filename"] for item in first["started"]] == ["00-job.md"]

    # target_running above max_concurrent is capped at max_concurrent.
    policy["devin"]["cloud"]["target_running"] = 10
    policy["devin"]["cloud"]["max_concurrent"] = 3
    second = cloud.fill(root=root, policy=policy, now=NOW)
    assert second["ok"] is True
    assert second["target"] == 3
    assert second["max_concurrent"] == 3
    assert second["running"] == 2
    assert [item["filename"] for item in second["started"]] == ["01-job.md"]
    assert len(launched) == 2


def test_refusal_on_preview_ends_at_and_metered_stop(cloud_env, capsys):
    root, policy, launched = cloud_env
    job_path = _write_job(root, "01-job.md", "herdr-orchestration", "Q-1", "Prompt 1")

    # 1. preview_ends_at refusal
    expired = cloud.fill(root=root, policy=policy, now=PREVIEW_END)
    assert expired["ok"] is False
    assert "preview ended" in expired["refusal"]
    assert expired["started"] == []
    assert job_path.exists()
    assert launched == []

    # 2. metered stop refusal (unlocked metering receipt on disk)
    slots_dir = devin.cloud_slots_dir()
    slots_dir.mkdir(parents=True, exist_ok=True)
    (slots_dir / "metering-prev.json").write_text("0.42\n", encoding="utf-8")

    metered = cloud.fill(root=root, policy=policy, now=NOW)
    assert metered["ok"] is False
    assert "allow_metered" in metered["refusal"]
    assert metered["started"] == []
    assert job_path.exists()
    assert launched == []

    # CLI says why and exits non-zero.
    assert hx_main.main(["cloud", "fill"]) == 1
    out = capsys.readouterr().out
    assert "allow_metered" in out

    # Allowing metered clears the refusal and starts the job.
    policy["devin"]["cloud"]["allow_metered"] = True
    allowed = cloud.fill(root=root, policy=policy, now=NOW)
    assert allowed["ok"] is True
    assert [item["filename"] for item in allowed["started"]] == ["01-job.md"]
    assert len(launched) == 1


def test_dry_run_and_status_cli(cloud_env, capsys):
    root, policy, launched = cloud_env
    _write_job(root, "01-a.md", "repo-a", "Q-10", "Prompt A")
    _write_job(root, "02-b.md", "repo-b", "Q-11", "Prompt B")
    _write_job(root, "03-c.md", "repo-c", "Q-12", "Prompt C")
    assert devin.acquire_cloud_slot(4, 60, devin.new_slot_info(root, "active-job", MODEL), now=NOW) is not None

    assert hx_main.main(["cloud", "fill", "--dry-run"]) == 0
    dry_out = capsys.readouterr().out
    assert "would start 1 job(s)" in dry_out
    assert "01-a.md" in dry_out
    assert "repo=repo-a" in dry_out
    assert "jotarium=Q-10" in dry_out
    assert "02-b.md" not in dry_out
    assert launched == []
    assert (root / ".hx" / "cloud-queue" / "01-a.md").exists()

    assert hx_main.main(["cloud", "status"]) == 0
    status_out = capsys.readouterr().out
    assert "1/2 running (max 4), 3 queued" in status_out
    assert "active-job" in status_out
    assert "01-a.md repo=repo-a jotarium=Q-10" in status_out
    assert "03-c.md repo=repo-c jotarium=Q-12" in status_out


def test_chain_fills_once_after_exit_and_stops_when_metered(cloud_env, monkeypatch):
    root, policy, launched = cloud_env
    for n in range(1, 6):
        _write_job(root, f"{n}.md", "repo", f"Q-{n}", f"Job {n}")
    options = dict(cwd=root, worker="devin", policy=policy, repo="repo", cloud=True)
    assert ocrun.run("Brief", MODEL, **options, dry_run=True)["ok"]
    assert not launched
    calls = []

    def execute(cmd, *args, **kwargs):
        calls.append(cmd)
        if len(calls) == 2:
            return 1, "", "disconnected", False, True
        return 0, MARKER.format("0.35" if len(calls) == 4 else "0"), "", False, True

    monkeypatch.setattr(ocrun, "execute", execute)
    assert ocrun.run("Brief", MODEL, **options)["ok"]
    assert len(launched) == 2
    assert cloud.run_job(*launched[0]["cmd"][-3:]) == 1
    assert len(launched) == 2
    assert cloud.run_job(*launched[1]["cmd"][-3:]) == 0
    assert len(launched) == 3
    assert cloud.run_job(*launched[2]["cmd"][-3:]) == 0
    state = cloud.status()
    assert "allow_metered" in state["refusal"]
    assert len(launched) == 3 and len(state["running"]) == 1
    assert [job["filename"] for job in state["queue"]] == ["4.md", "5.md"]
    assert [cmd[-1].splitlines()[0] for cmd in calls] == ["Brief", "Job 1", "Job 2", "Job 3"]


def test_archive_failure_cannot_immediately_repeat_job(cloud_env, monkeypatch):
    root, _, launched = cloud_env
    job = _write_job(root, "one.md", "repo", "Q-1", "First")
    cloud.fill()

    def fail_archive(src, dest):
        raise PermissionError("archive unavailable")

    monkeypatch.setattr(Path, "rename", fail_archive)
    monkeypatch.setattr(ocrun, "execute", lambda *a, **kw: (0, MARKER.format("0"), "", False, True))
    assert cloud.run_job(*launched[0]["cmd"][-3:]) == 1
    assert len(launched) == 1 and job.exists()
    assert len(cloud.status()["running"]) == 1


def test_exit_refreshes_preview_clock(cloud_env, monkeypatch):
    root, policy, launched = cloud_env
    _write_job(root, "one.md", "repo", "Q-1", "First")

    def finish_at_cutoff(*args, **kwargs):
        monkeypatch.setattr(ocrun, "_utcnow", lambda: PREVIEW_END)
        return 0, MARKER.format("0"), "", False, True

    monkeypatch.setattr(ocrun, "execute", finish_at_cutoff)
    result = ocrun.run("Brief", MODEL, cwd=root, worker="devin", policy=policy, repo="repo", cloud=True)
    assert result["ok"] and "preview ended" in result["refill_refusal"]
    assert not launched


def test_background_launch_uses_hidden_console_on_windows(cloud_env, monkeypatch):
    root, policy, launched = cloud_env
    _write_job(root, "01-win.md", "herdr-orchestration", "Q-99", "Win prompt.")
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)

    res = cloud.fill(root=root, policy=policy, now=NOW)
    assert res["ok"] is True
    assert len(launched) == 1
    assert launched[0]["kwargs"]["creationflags"] == 0x08000000
    assert "start_new_session" not in launched[0]["kwargs"]


@pytest.mark.parametrize("message,reason", [
    ("Agent error: Your organization has a billing error. Error: out_of_quota ... "
     "cognition.ai/errorKind billing_restricted, subscription_error out_of_quota", "out_of_quota"),
    ("billing_restricted", "billing_restricted"),
    ("out_of_quota", "out_of_quota"),
])
def test_quota_requeues_and_stops_all_cloud_launches(cloud_env, monkeypatch, capsys, message, reason):
    root, policy, launched = cloud_env
    job = _write_job(root, "one.md", "repo", "Q-1", "First")
    cloud.fill()
    monkeypatch.setattr(ocrun, "execute", lambda *a, **kw: (1, "", message, False, True))
    assert cloud.run_job(*launched[0]["cmd"][-3:]) == 1
    assert job.exists() and not cloud.status()["running"]
    policy["devin"]["cloud"]["allow_metered"] = True
    monkeypatch.setattr(ocrun, "execute", lambda *a, **kw: pytest.fail("unexpected retry"))
    capsys.readouterr()
    cloud.status_command()
    status = capsys.readouterr().out
    expiry = NOW + dt.timedelta(hours=24)
    assert reason in status and expiry.isoformat() in status
    assert reason in cloud.fill()["refusal"] and len(launched) == 1
    result = ocrun.run("Brief", MODEL, cwd=root, worker="devin", policy=policy, repo="repo", cloud=True)
    assert reason in result["failure"]["reason"]
    assert not cloud.fill(now=expiry - dt.timedelta(seconds=1), dry_run=True)["ok"]
    assert cloud.fill(now=expiry, dry_run=True)["started"][0]["filename"] == job.name
    (devin.cloud_slots_dir() / "quota-stop.json").rename(root / "cleared.json")
    assert cloud.fill(dry_run=True)["ok"]


def test_direct_quota_stops_reserved_child_and_respects_custom_delay(cloud_env, monkeypatch):
    root, policy, launched = cloud_env
    policy["devin"]["cloud"]["quota_stop_hours"] = 2
    _write_job(root, "one.md", "repo", "Q-1", "First")
    cloud.fill()
    monkeypatch.setattr(ocrun, "execute", lambda *a, **kw: (0, "billing_restricted", "", False, True))
    result = ocrun.run("Brief", MODEL, cwd=root, worker="devin", policy=policy, repo="repo", cloud=True)
    assert result["failure"]["kind"] == "quota"
    monkeypatch.setattr(ocrun, "execute", lambda *a, **kw: pytest.fail("reserved child launched"))
    assert cloud.run_job(*launched[0]["cmd"][-3:]) == 1
    assert len(cloud.status()["queue"]) == 1
    assert cloud.status(now=NOW + dt.timedelta(hours=1))["refusal"]
    assert not cloud.status(now=NOW + dt.timedelta(hours=2))["refusal"]
