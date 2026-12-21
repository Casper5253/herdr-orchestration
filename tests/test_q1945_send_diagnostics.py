"""Q-1945: readable per-attempt diagnostics for process-owned cloud worker send.

Only fixed, allowlisted diagnostic facts may be serialized: attempt number,
exit code, timeout/termination flags, the known disconnect/Thinking/result
classifications and whether the no-input resume was attempted. Raw stdout,
stderr, prompt text, environment, exception strings and session identifiers
must never reach the diagnostic file or the added JSON fields. Synthetic
fixtures and stubbed subprocesses only.
"""

from __future__ import annotations

import datetime as dt
import os
import json
import stat
from pathlib import Path

import pytest

from hx import cloud, cloud_worker, ocrun

MODEL = "swe-2-1-xhigh"
PREVIEW_END = dt.datetime(2027, 1, 4, tzinfo=dt.timezone.utc)
NOW = PREVIEW_END - dt.timedelta(days=15)
RESULT_LINE = "CLOUD-RESULT branch=cloud/Q-1945 commit=abc1234 tests=1 passed usage=unknown"
CANARY = "sk-synthetic-canary-never-persist"
POSIX_PRIVATE = os.name != "nt"


def _diag_file(result):
    """POSIX: the private diagnostics path. Windows: fail-closed, no file exists."""
    if POSIX_PRIVATE:
        return Path(result["diagnostics"])
    assert "diagnostics" not in result
    assert result["diagnostics_error"]
    return None


def _registry(path: Path, slots: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"slots": slots}), encoding="utf-8")


def _slot(name="alpha", session="sess-alpha", status="available"):
    return {
        "slot": name,
        "session_id": session,
        "billing_mode": "Free",
        "status": status,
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
    prompt = tmp_path / "brief.md"
    prompt.write_text(f"Implement the task with token {CANARY} inside.\n", encoding="utf-8")
    return tmp_path, policy, registry, prompt


def test_q1945_missing_result_exposes_bounded_diagnostic_without_private_content(worker_env, monkeypatch):
    root, policy, registry_path, prompt = worker_env
    _registry(registry_path, [_slot()])

    def execute(command, cwd, timeout, env=None, **kwargs):
        return 0, f"transcript line mentioning {CANARY} on stdout", f"stderr secret {CANARY}", False, True

    monkeypatch.setattr(ocrun, "execute", execute)
    result = cloud_worker.send("alpha", prompt, "Q-1945", policy=policy, cwd=root)

    assert result["ok"] is False
    assert result["failure"]["kind"] == "no-result"
    target = _diag_file(result)
    if target is None:
        return
    assert target.is_file()
    assert target.parent == registry_path.parent / "cloud-runs"
    text = target.read_text(encoding="utf-8")
    # Fixed allowlisted facts are present and readable.
    assert "attempt 1" in text
    assert "exit_code: 0" in text
    assert "timed_out: False" in text
    assert "cloud_result: missing" in text
    assert "resume_attempted: False" in text
    # Secret-like and private synthetic markers never appear anywhere.
    assert CANARY not in text
    assert CANARY not in json.dumps(result)
    assert "sess-alpha" not in text
    assert "transcript line" not in text
    assert "stderr secret" not in text
    # The diagnostic is bounded: a handful of fixed lines, never a transcript.
    assert len(text.splitlines()) < 40
    assert len(text) < 4096
    # Private file permissions.
    mode = stat.S_IMODE(target.stat().st_mode)
    assert mode == 0o600, oct(mode)


def test_q1945_diagnostics_unique_under_repeated_timestamps(worker_env, monkeypatch):
    root, policy, registry_path, prompt = worker_env
    _registry(registry_path, [_slot()])
    monkeypatch.setattr(cloud_worker, "_utcnow", lambda: NOW)
    monkeypatch.setattr(ocrun, "execute", lambda *a, **k: (0, "", "", False, True))

    first = cloud_worker.send("alpha", prompt, "Q-1945", policy=policy, cwd=root)
    stored = json.loads(registry_path.read_text(encoding="utf-8"))["slots"][0]
    stored["status"] = "available"
    stored["current_task"] = None
    _registry(registry_path, [stored])
    second = cloud_worker.send("alpha", prompt, "Q-1945", policy=policy, cwd=root)

    if not POSIX_PRIVATE:
        assert "diagnostics" not in first and "diagnostics" not in second
        assert first["diagnostics_error"] and second["diagnostics_error"]
        return
    assert first["diagnostics"] != second["diagnostics"]
    assert Path(first["diagnostics"]).is_file()
    assert Path(second["diagnostics"]).is_file()


def test_q1945_log_write_failure_preserves_original_outcome(worker_env, monkeypatch, tmp_path):
    root, policy, registry_path, prompt = worker_env
    _registry(registry_path, [_slot()])
    monkeypatch.setattr(ocrun, "execute", lambda *a, **k: (0, "", "", False, True))
    # The controlled log area cannot be created: it is a plain file.
    registry_path.parent.mkdir(parents=True, exist_ok=True)
    (registry_path.parent / "cloud-runs").write_text("blocker", encoding="utf-8")

    result = cloud_worker.send("alpha", prompt, "Q-1945", policy=policy, cwd=root)

    assert result["ok"] is False
    assert result["failure"]["kind"] == "no-result"
    assert "diagnostics" not in result
    indication = result.get("diagnostics_error", "")
    assert indication
    assert CANARY not in indication
    # The slot state is exactly the original outcome: busy, task still held.
    stored = json.loads(registry_path.read_text(encoding="utf-8"))["slots"][0]
    assert stored["status"] == "busy"
    assert stored["current_task"] == "Q-1945"


def test_q1945_successful_result_writes_no_diagnostics(worker_env, monkeypatch):
    root, policy, registry_path, prompt = worker_env
    _registry(registry_path, [_slot()])
    monkeypatch.setattr(ocrun, "execute", lambda *a, **k: (0, RESULT_LINE + "\nok", "", False, True))

    result = cloud_worker.send("alpha", prompt, "Q-1945", policy=policy, cwd=root)

    assert result["ok"] is True
    assert "diagnostics" not in result
    assert "diagnostics_error" not in result
    assert not (registry_path.parent / "cloud-runs").exists()


def test_q1945_transport_error_preserves_outcome_and_writes_diagnostics(worker_env, monkeypatch):
    root, policy, registry_path, prompt = worker_env
    _registry(registry_path, [_slot()])
    monkeypatch.setattr(
        ocrun, "execute",
        lambda *a, **k: (1, "", f"connection reset by peer {CANARY}", False, True))

    result = cloud_worker.send("alpha", prompt, "Q-1945", policy=policy, cwd=root)

    assert result["failure"]["kind"] == "disconnected"
    stored = json.loads(registry_path.read_text(encoding="utf-8"))["slots"][0]
    assert stored["status"] == "busy"
    target = _diag_file(result)
    if target is None:
        return
    text = target.read_text(encoding="utf-8")
    assert "transient_network: True" in text
    assert CANARY not in text


def test_q1945_resume_attempts_are_independent_diagnostics_without_input_replay(worker_env, monkeypatch):
    root, policy, registry_path, prompt = worker_env
    _registry(registry_path, [_slot()])
    commands = []

    def execute(command, cwd, timeout, env=None, **kwargs):
        commands.append(list(command))
        if len(commands) == 1:
            return 1, "Thinking\nserver said closed by server", "", False, True
        return 1, "", "", False, True

    monkeypatch.setattr(ocrun, "execute", execute)
    monkeypatch.setattr(cloud_worker, "no_input_resume_supported", lambda bin_path: True)
    result = cloud_worker.send("alpha", prompt, "Q-1945", policy=policy, cwd=root)

    assert result["attempts"] == 2
    assert result["reconnect"]["attempted"] is True
    assert result["reconnect"]["input"] == "none"
    # The resume never replays the prompt: the second command is the bare -p form.
    assert commands[1][-1] == "-p"
    assert all(CANARY not in part for part in commands[1])
    target = _diag_file(result)
    if target is None:
        return
    text = target.read_text(encoding="utf-8")
    assert "attempt 1" in text and "attempt 2" in text
    assert "initial" in text and "no-input-resume" in text
    assert "server_closed_while_thinking: True" in text
    assert "resume_attempted: True" in text
    assert CANARY not in text
    assert "Thinking" not in text


def test_q1945_uncertain_outcome_never_released_and_diagnostic_written(worker_env, monkeypatch):
    root, policy, registry_path, prompt = worker_env
    _registry(registry_path, [_slot()])
    monkeypatch.setattr(
        ocrun, "execute",
        lambda *a, **k: (1, "Thinking\nclosed by server", "", False, True))
    monkeypatch.setattr(cloud_worker, "no_input_resume_supported", lambda bin_path: False)

    result = cloud_worker.send("alpha", prompt, "Q-1945", policy=policy, cwd=root)

    assert result["failure"]["kind"] == "uncertain"
    stored = json.loads(registry_path.read_text(encoding="utf-8"))["slots"][0]
    assert stored["status"] == "busy"
    assert stored["current_task"] == "Q-1945"
    target = _diag_file(result)
    if target is not None:
        assert target.is_file()


def test_q1945_published_attachment_path_uses_no_process_logger(tmp_path, monkeypatch):
    """The published-pointer path has no command-owned worker output at all:
    it must neither invoke send() nor touch the diagnostics writer."""
    from hx import say, team_structure
    from hx import cloud_brief

    spy = []
    monkeypatch.setattr(
        cloud_worker, "write_send_diagnostics",
        lambda *a, **k: spy.append(a) or pytest.fail("attached transport must not log process output"))
    monkeypatch.setattr(
        cloud_worker, "send",
        lambda *a, **k: pytest.fail("published path has no command-owned process"))

    roster = {
        "dev-sol1": {"name": "dev-sol1", "team": "dev", "role": "sol1", "kind": "devin",
                     "address": "t8n", "status": "idle"},
    }
    own = {"name": "dev-lead", "team": "dev", "role": "lead"}
    policy = {
        "team_v1": {"sol1": {"slot": "DEVIN-CLOUD-01"}},
        "devin": {"enabled": True, "cloud": {"enabled": True}},
    }
    entry = {"status": "attached", "holder_name": "dev-sol1", "holder_terminal": "t8n"}
    monkeypatch.setattr(team_structure, "_attachment_team", lambda: (object(), own, roster, policy))
    monkeypatch.setattr(team_structure, "_attachment_context", lambda *a: ({}, entry))
    monkeypatch.setattr(team_structure, "cloud_pane_problem", lambda *a: None)
    monkeypatch.setattr(cloud_brief, "repository_root", lambda parent: tmp_path)
    monkeypatch.setattr(cloud_brief, "brief_path", lambda task_id: Path("cloud-briefs") / f"{task_id}.md")
    monkeypatch.setattr(cloud_brief, "branch_ref", lambda ref: ref)
    monkeypatch.setattr(cloud_brief, "origin_url", lambda root: "https://example.invalid/repo.git")
    monkeypatch.setattr(cloud_brief, "remote_commit", lambda root, ref: "0" * 40)
    brief_dir = tmp_path / "cloud-briefs"
    brief_dir.mkdir()
    source = brief_dir / "Q-1945.md"
    source.write_text("synthetic brief", encoding="utf-8")
    monkeypatch.setattr(cloud_brief, "read_committed", lambda brief, root: "synthetic brief")
    sent = []
    monkeypatch.setattr(say, "say", lambda *a, **k: sent.append(a) or 0)

    rc = cloud_worker.send_command("devin-cloud-01", str(source), "Q-1945", published_ref="cloud/brief-q1945")

    assert rc == 0
    assert len(sent) == 1
    assert spy == []
    assert not (tmp_path / "cloud-runs").exists()
