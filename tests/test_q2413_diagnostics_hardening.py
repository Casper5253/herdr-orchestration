"""Q-2413: hardening corrections for the Q-1945 send diagnostics.

Gate findings corrected here:
1. user-controlled slot/task/prompt/output metadata must never reach the
   diagnostic body, the filename, or the newly added JSON fields;
2. redirected storage (POSIX symlink, Windows junction/reparse point) must be
   refused before any diagnostic creation;
3. private creation must be enforced or the write must fail closed with no
   diagnostic file at all.

Synthetic temp state and stubbed subprocesses only.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import stat
from pathlib import Path

import pytest

from hx import cloud, cloud_worker, ocrun

MODEL = "swe-2-1-xhigh"
PREVIEW_END = dt.datetime(2027, 1, 4, tzinfo=dt.timezone.utc)
NOW = PREVIEW_END - dt.timedelta(days=15)
CANARY = "sk-q2413-synthetic-private-identifier"
POSIX_PRIVATE = os.name != "nt"


def _registry(path: Path, slots: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"slots": slots}), encoding="utf-8")


def _slot(name, session="sess-alpha"):
    return {
        "slot": name,
        "session_id": session,
        "billing_mode": "Free",
        "status": "available",
        "current_task": None,
        "last_activity": NOW.isoformat(),
        "repo": "herdr-orchestration",
    }


@pytest.fixture
def worker_env(tmp_path, monkeypatch):
    binary = tmp_path / "devin.exe"
    binary.write_text("placeholder", encoding="utf-8")
    policy = {
        "ocrun": {"require_idle_pane_check": False},
        "devin": {
            "enabled": True,
            "bin": str(binary),
            "allowed_models": [MODEL],
            "models": {"medium": MODEL},
            "cloud": {"enabled": True, "target_running": 2, "max_concurrent": 4,
                      "preview_ends_at": PREVIEW_END.isoformat(), "allow_metered": False},
            "promo": {"ends_at": "2027-12-31T00:00:00Z"},
        },
    }
    registry = tmp_path / "home" / "devin-cloud-workers.json"
    monkeypatch.setenv("HX_DEVIN_CLOUD_WORKERS", str(registry))
    monkeypatch.setenv("HX_PROJECT_ROOT", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("hx.usage.load_policy", lambda: policy)
    monkeypatch.setattr(cloud, "_utcnow", lambda: NOW)
    monkeypatch.setattr(ocrun, "_utcnow", lambda: NOW)
    monkeypatch.setattr(ocrun, "execute", lambda *a, **k: (0, "", "", False, True))
    prompt = tmp_path / "brief.md"
    prompt.write_text(f"synthetic prompt body {CANARY}\n", encoding="utf-8")
    return tmp_path, policy, registry, prompt


def _diag_file(result):
    """POSIX: the private diagnostics path. Windows: fail-closed, no file."""
    if POSIX_PRIVATE:
        return Path(result["diagnostics"])
    assert "diagnostics" not in result
    assert result["diagnostics_error"]
    return None


def test_q2413_arbitrary_task_and_slot_never_reach_body_filename_or_json(worker_env):
    root, policy, registry_path, prompt = worker_env
    evil_slot = f"alpha\n{CANARY}\n" + "S" * 3000
    evil_task = f"Q-1945-SYNTHETIC-PRIVATE-IDENTIFIER\nINJECTED-HEADER\n" + CANARY + "T" * 6000
    _registry(registry_path, [_slot(evil_slot)])

    result = cloud_worker.send(evil_slot, prompt, evil_task, policy=policy, cwd=root)

    assert result["ok"] is False
    # Newly added JSON fields carry no user-controlled content.
    for field in ("diagnostics", "diagnostics_error"):
        value = result.get(field)
        if value is not None:
            assert CANARY not in value
            assert "INJECTED-HEADER" not in value
            assert "\n" not in value
    target = _diag_file(result)
    if target is None:
        return
    # Opaque fixed-length filename: no task/slot content, fixed charset.
    assert re.fullmatch(r"[0-9a-f]{32}\.log", target.name), target.name
    text = target.read_text(encoding="utf-8")
    assert CANARY not in text
    assert "INJECTED-HEADER" not in text
    assert evil_slot not in text
    assert evil_task not in text
    # Bounded byte length and fixed structure even for 6000+ char inputs.
    assert len(text.encode("utf-8")) < 2048
    keys = set()
    for line in text.splitlines():
        if line.startswith("  "):
            keys.add(line.strip().split(":", 1)[0])
    assert keys == {"exit_code", "timed_out", "terminated", "thinking",
                    "server_closed_while_thinking", "transient_network",
                    "unusable", "cloud_result"}
    for line in text.splitlines():
        if line.startswith("#"):
            assert line in {"# hx cloud worker send diagnostics"} or \
                re.fullmatch(r"# written: .+|# resume_attempted: (True|False)", line), line


def test_q2413_symlinked_cloud_runs_refused_and_destination_untouched(worker_env, tmp_path):
    if os.name == "nt":
        pytest.skip("POSIX symlink semantics; Windows junction proof is a native Sol1 check")
    root, policy, registry_path, prompt = worker_env
    _registry(registry_path, [_slot("alpha")])
    sibling = tmp_path / "elsewhere"
    sibling.mkdir()
    registry_path.parent.mkdir(parents=True, exist_ok=True)
    (registry_path.parent / "cloud-runs").symlink_to(sibling)

    result = cloud_worker.send("alpha", prompt, "Q-2413", policy=policy, cwd=root)

    assert result["ok"] is False
    assert "diagnostics" not in result
    assert result["diagnostics_error"]
    assert list(sibling.iterdir()) == []
    stored = json.loads(registry_path.read_text(encoding="utf-8"))["slots"][0]
    assert stored["status"] == "busy"
    assert stored["current_task"] == "Q-2413"


def test_q2413_preexisting_nonprivate_dir_fails_closed(worker_env):
    if not POSIX_PRIVATE:
        pytest.skip("POSIX permission semantics")
    root, policy, registry_path, prompt = worker_env
    _registry(registry_path, [_slot("alpha")])
    cloud_runs = registry_path.parent / "cloud-runs"
    cloud_runs.mkdir(parents=True)
    os.chmod(cloud_runs, 0o755)

    result = cloud_worker.send("alpha", prompt, "Q-2413", policy=policy, cwd=root)

    assert result["ok"] is False
    assert "diagnostics" not in result
    assert result["diagnostics_error"]
    assert list(cloud_runs.iterdir()) == []
    assert stat.S_IMODE(cloud_runs.stat().st_mode) == 0o755  # never weakened or tightened


def test_q2413_private_dir_and_file_creation_proven(worker_env):
    if not POSIX_PRIVATE:
        pytest.skip("POSIX permission semantics")
    root, policy, registry_path, prompt = worker_env
    _registry(registry_path, [_slot("alpha")])

    result = cloud_worker.send("alpha", prompt, "Q-2413", policy=policy, cwd=root)

    target = Path(result["diagnostics"])
    cloud_runs = registry_path.parent / "cloud-runs"
    assert stat.S_IMODE(cloud_runs.stat().st_mode) == 0o700
    assert cloud_runs.stat().st_uid == os.geteuid()
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert target.stat().st_uid == os.geteuid()
    assert target.parent == cloud_runs


def test_q2413_privacy_unavailable_platform_fails_closed(worker_env, monkeypatch):
    """Where stdlib private creation cannot be established (Windows ACLs),
    the fixed failure indication is returned and no diagnostic file exists."""
    root, policy, registry_path, prompt = worker_env
    _registry(registry_path, [_slot("alpha")])
    monkeypatch.setattr(cloud_worker, "_diagnostics_privacy_supported", lambda: False)

    result = cloud_worker.send("alpha", prompt, "Q-2413", policy=policy, cwd=root)

    assert result["ok"] is False
    assert "diagnostics" not in result
    indication = result["diagnostics_error"]
    assert indication and CANARY not in indication and "\n" not in indication
    assert not (registry_path.parent / "cloud-runs").exists()
    stored = json.loads(registry_path.read_text(encoding="utf-8"))["slots"][0]
    assert stored["status"] == "busy"
    assert stored["current_task"] == "Q-2413"


def test_q2413_success_and_existing_fields_unchanged(worker_env, monkeypatch):
    root, policy, registry_path, prompt = worker_env
    _registry(registry_path, [_slot("alpha")])
    result_line = "CLOUD-RESULT branch=cloud/Q-2413 commit=abc1234 tests=1 passed usage=unknown"
    monkeypatch.setattr(ocrun, "execute", lambda *a, **k: (0, result_line + "\nok", "", False, True))

    result = cloud_worker.send("alpha", prompt, "Q-2413", policy=policy, cwd=root)

    assert result["ok"] is True
    assert "diagnostics" not in result
    assert "diagnostics_error" not in result
    assert not (registry_path.parent / "cloud-runs").exists()
