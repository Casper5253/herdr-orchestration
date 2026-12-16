from __future__ import annotations

import datetime as dt
import json
import subprocess
import sys
import threading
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
    monkeypatch.setattr(ocrun, "_utcnow", lambda: NOW)
    monkeypatch.setenv("HX_PROJECT_ROOT", str(tmp_path))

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

    assert not (root / ".hx" / "cloud-queue" / "01-first.md").exists()
    assert not (root / ".hx" / "cloud-queue" / "02-second.md").exists()
    assert (root / ".hx" / "cloud-queue" / "started" / "01-first.md").exists()
    assert (root / ".hx" / "cloud-queue" / "started" / "02-second.md").exists()
    assert (root / ".hx" / "cloud-queue" / "10-third.md").exists()
    assert (root / ".hx" / "cloud-queue" / "00-bad.md").exists()

    assert len(launched) == 2
    first_cmd = launched[0]["cmd"]
    assert "--worker" in first_cmd and "devin" in first_cmd
    assert "--cloud" in first_cmd
    assert first_cmd[first_cmd.index("--repo") + 1] == "repo-a"
    assert first_cmd[first_cmd.index("--task-id") + 1] == "Q-1"
    prompt_file = Path(first_cmd[first_cmd.index("--prompt-file") + 1])
    assert prompt_file.read_text(encoding="utf-8") == "First prompt line 1.\nFirst prompt line 2."
    assert Path(launched[0]["log"]) == root / ".hx" / "cloud-runs" / "01-first.log"
    assert Path(launched[1]["log"]) == root / ".hx" / "cloud-runs" / "02-second.log"


def test_atomic_claim_under_two_concurrent_fills(cloud_env, monkeypatch):
    root, policy, launched = cloud_env
    policy["devin"]["cloud"]["target_running"] = 4
    policy["devin"]["cloud"]["max_concurrent"] = 4
    for i in range(4):
        _write_job(root, f"{i:02d}-job.md", "herdr-orchestration", f"Q-{i}", f"Prompt {i}")

    barrier = threading.Barrier(2)
    orig_claim = cloud._claim_job
    lock = threading.Lock()
    first_pass = set()

    def synchronized_claim(src: Path, dest_dir: Path):
        tid = threading.get_ident()
        wait = False
        with lock:
            if tid not in first_pass:
                first_pass.add(tid)
                wait = True
        if wait:
            barrier.wait(timeout=5)
        return orig_claim(src, dest_dir)

    monkeypatch.setattr(cloud, "_claim_job", synchronized_claim)

    results: list[dict] = []
    errors: list[Exception] = []

    def worker():
        try:
            results.append(cloud.fill(root=root, policy=policy, now=NOW))
        except Exception as exc:
            errors.append(exc)

    t1 = threading.Thread(target=worker)
    t2 = threading.Thread(target=worker)
    t1.start()
    t2.start()
    t1.join(timeout=10)
    t2.join(timeout=10)

    assert errors == []
    assert len(results) == 2
    claimed_names = [item["filename"] for res in results for item in res["started"]]
    assert sorted(claimed_names) == ["00-job.md", "01-job.md", "02-job.md", "03-job.md"]
    assert len(claimed_names) == len(set(claimed_names))
    assert len(launched) == 4
    assert list((root / ".hx" / "cloud-queue").glob("*.md")) == []
    assert sorted(p.name for p in (root / ".hx" / "cloud-queue" / "started").glob("*.md")) == [
        "00-job.md", "01-job.md", "02-job.md", "03-job.md",
    ]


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
    assert second["running"] == 1
    assert [item["filename"] for item in second["started"]] == ["01-job.md", "02-job.md"]
    assert len(launched) == 3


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


def test_chain_calls_fill_on_exit_for_any_outcome_and_respects_metered_stop(cloud_env, monkeypatch):
    root, policy, launched = cloud_env
    _write_job(root, "01-next.md", "herdr-orchestration", "Q-2002", "Next prompt.")

    # 1. Dry-run does NOT chain.
    monkeypatch.setattr(ocrun, "execute", lambda *args, **kwargs: (0, MARKER.format("0"), "", False, True))
    dry = ocrun.run(
        "Brief", MODEL, cwd=root, worker="devin", policy=policy,
        repo="herdr-orchestration", cloud=True, task_id="Q-2001", dry_run=True,
    )
    assert dry["ok"] is True
    assert launched == []
    assert (root / ".hx" / "cloud-queue" / "01-next.md").exists()

    # 2. Normal exit (acus=0) releases slot and chains fill to launch 01-next.md.
    ok_res = ocrun.run(
        "Brief", MODEL, cwd=root, worker="devin", policy=policy,
        repo="herdr-orchestration", cloud=True, task_id="Q-2001",
    )
    assert ok_res["ok"] is True
    assert len(launched) == 1
    assert (root / ".hx" / "cloud-queue" / "started" / "01-next.md").exists()

    # 3. Non-zero exit still calls fill once and starts 02-after-fail.md (target=2, 1 slot held by failed run).
    _write_job(root, "02-after-fail.md", "herdr-orchestration", "Q-2003", "After fail.")
    monkeypatch.setattr(ocrun, "execute", lambda *args, **kwargs: (1, "", "boom", False, True))
    fail_res = ocrun.run(
        "Brief", MODEL, cwd=root, worker="devin", policy=policy,
        repo="herdr-orchestration", cloud=True, task_id="Q-2001",
    )
    assert fail_res["ok"] is False
    assert fail_res["failure"]["kind"] == "exit"
    assert len(launched) == 2
    assert (root / ".hx" / "cloud-queue" / "started" / "02-after-fail.md").exists()

    # 4. Metered exit (acus=0.35) writes receipt before release, so chained fill refuses and starts nothing.
    _write_job(root, "03-blocked.md", "herdr-orchestration", "Q-2004", "Should not start.")
    monkeypatch.setattr(ocrun, "execute", lambda *args, **kwargs: (0, MARKER.format("0.35"), "", False, True))
    metered_res = ocrun.run(
        "Brief", MODEL, cwd=root, worker="devin", policy=policy,
        repo="herdr-orchestration", cloud=True, task_id="Q-2001",
    )
    assert metered_res["ok"] is True
    assert metered_res["acus"] == 0.35
    assert len(launched) == 2
    assert (root / ".hx" / "cloud-queue" / "03-blocked.md").exists()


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
