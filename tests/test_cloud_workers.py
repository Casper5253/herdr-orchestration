from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from hx import __main__ as hx_main
from hx import cloud, cloud_worker, devin, doctor, ocrun, spawn

MODEL = "swe-2-1-xhigh"
PREVIEW_END = dt.datetime(2027, 1, 4, tzinfo=dt.timezone.utc)
NOW = PREVIEW_END - dt.timedelta(days=15)
RESULT_LINE = "CLOUD-RESULT branch=cloud/Q-1929 commit=abc1234 tests=1 passed usage=unknown"


def _registry(path: Path, slots: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"slots": slots}), encoding="utf-8")


def _slot(name="alpha", session="sess-alpha", status="available", repo="herdr-orchestration"):
    return {
        "slot": name,
        "session_id": session,
        "billing_mode": "Free",
        "status": status,
        "current_task": None,
        "last_activity": NOW.isoformat(),
        "repo": repo,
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
    registry = tmp_path / "home" / "devin-cloud-workers.json"
    monkeypatch.setenv("HX_DEVIN_CLOUD_WORKERS", str(registry))
    monkeypatch.setenv("HX_PROJECT_ROOT", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("hx.usage.load_policy", lambda: policy)
    monkeypatch.setattr(cloud, "_utcnow", lambda: NOW)
    monkeypatch.setattr(ocrun, "_utcnow", lambda: NOW)
    calls = []

    def execute(command, cwd, timeout, env=None, **kwargs):
        calls.append(list(command))
        return 0, RESULT_LINE + "\n1 passed in 0.01s", "", False, True

    monkeypatch.setattr(ocrun, "execute", execute)
    prompt = tmp_path / "brief.md"
    prompt.write_text("Implement the worker slot.\n", encoding="utf-8")
    return tmp_path, policy, registry, prompt, calls


def test_cloud_worker_registry_is_hermetic_by_default(tmp_path):
    assert os.environ.get("HX_DEVIN_CLOUD_WORKERS") == str(tmp_path / "devin-cloud-workers.json")
    assert cloud_worker.load_registry() == {"slots": []}


def test_worker_send_reuses_session_without_model_flag(worker_env):
    root, policy, registry_path, prompt, calls = worker_env
    _registry(registry_path, [_slot()])

    result = cloud_worker.send("alpha", prompt, "Q-1929", policy=policy, cwd=root)

    assert result["ok"] is True
    assert len(calls) == 1
    command = calls[0]
    assert "--model" not in command
    assert command[:4] == [str(root / "devin.exe"), "--cloud", "-r", "sess-alpha"]
    assert command[-2] == "-p"
    assert "Implement the worker slot." in command[-1]
    stored = json.loads(registry_path.read_text(encoding="utf-8"))["slots"][0]
    assert stored["status"] == "available"
    assert stored["current_task"] is None
    assert stored["session_id"] == "sess-alpha"


def test_worker_send_refuses_busy_slot(worker_env):
    root, policy, registry_path, prompt, calls = worker_env
    _registry(registry_path, [_slot(status="busy")])

    with pytest.raises(cloud_worker.WorkerSlotRefusal, match="busy"):
        cloud_worker.send("alpha", prompt, "Q-1929", policy=policy, cwd=root)
    assert calls == []


def test_unusable_session_marks_unavailable_and_prints_replacement(worker_env, monkeypatch, capsys):
    root, policy, registry_path, prompt, calls = worker_env
    _registry(registry_path, [_slot(session="expired-session")])

    def execute(command, cwd, timeout, env=None, **kwargs):
        calls.append(list(command))
        return 1, "", "session not found or expired", False, True

    monkeypatch.setattr(ocrun, "execute", execute)
    rc = hx_main.main([
        "cloud", "worker", "send", "alpha",
        "--prompt-file", str(prompt), "--task-id", "Q-1929",
    ])

    assert rc == 1
    stored = json.loads(registry_path.read_text(encoding="utf-8"))["slots"][0]
    assert stored["status"] == "unavailable"
    assert "session not found or expired" in stored["unavailable_reason"]
    expected = (
        "Creator: please manually replace Devin cloud worker slot alpha; "
        "session expired-session is unusable "
        "(session not found or expired: session not found or expired). "
        "Reprovision a Free-mode cloud session, then run: "
        "hx cloud worker set alpha --session <new-session-id>"
    )
    assert expected in capsys.readouterr().out
    assert len(calls) == 1
    assert "-r" in calls[0]
    assert "--model" not in calls[0]


def test_worker_prose_about_quota_without_result_is_no_result_not_unusable(worker_env, monkeypatch):
    root, policy, registry_path, prompt, calls = worker_env
    _registry(registry_path, [_slot()])

    def execute(command, cwd, timeout, env=None, **kwargs):
        calls.append(list(command))
        return 0, "The worker discussed quota, billing, expired sessions, 401 and 403 in prose.", "", False, True

    monkeypatch.setattr(ocrun, "execute", execute)
    result = cloud_worker.send("alpha", prompt, "Q-1929", policy=policy, cwd=root)

    assert result["ok"] is False
    assert result["failure"]["kind"] == "no-result"
    stored = json.loads(registry_path.read_text(encoding="utf-8"))["slots"][0]
    assert stored["status"] == "busy"
    assert "unavailable_reason" not in stored


def test_agent_error_line_on_stdout_can_mark_slot_unusable(worker_env, monkeypatch):
    root, policy, registry_path, prompt, calls = worker_env
    _registry(registry_path, [_slot()])

    def execute(command, cwd, timeout, env=None, **kwargs):
        return 1, "Agent error: out_of_quota while opening the cloud session", "", False, True

    monkeypatch.setattr(ocrun, "execute", execute)
    result = cloud_worker.send("alpha", prompt, "Q-1929", policy=policy, cwd=root)

    assert result["failure"]["kind"] == "unusable"
    stored = json.loads(registry_path.read_text(encoding="utf-8"))["slots"][0]
    assert stored["status"] == "unavailable"
    assert "out_of_quota" in stored["unavailable_reason"]


def test_unusable_replacement_is_recorded_and_reported_by_doctor(worker_env, monkeypatch):
    root, policy, registry_path, prompt, calls = worker_env
    _registry(registry_path, [_slot(session="sess-dead")])

    def execute(command, cwd, timeout, env=None, **kwargs):
        return 1, "", "out_of_quota", False, True

    monkeypatch.setattr(ocrun, "execute", execute)
    result = cloud_worker.send("alpha", prompt, "Q-1929", policy=policy, cwd=root)

    assert result["ok"] is False
    request_log = root / ".hx" / "cloud-worker-requests.jsonl"
    records = [json.loads(line) for line in request_log.read_text(encoding="utf-8").splitlines()]
    assert len(records) == 1
    assert records[0]["slot"] == "alpha"
    assert records[0]["session_id"] == "sess-dead"
    assert "out_of_quota" in records[0]["reason"]
    assert records[0]["at"]

    verdict = doctor.ready({}, {}, detected=None)
    expected = cloud_worker.replacement_request("alpha", "sess-dead", records[0]["reason"])
    assert any(expected in message for message in verdict["missing"])


def test_worker_list_json_and_set_reprovisions_session(worker_env, capsys):
    root, policy, registry_path, prompt, calls = worker_env
    _registry(registry_path, [_slot(status="unavailable")])

    assert hx_main.main(["cloud", "worker", "list", "--json"]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert listed["slots"][0]["slot"] == "alpha"
    assert listed["slots"][0]["status"] == "unavailable"
    assert listed["slots"][0]["billing_mode"] == "Free"
    assert listed["slots"][0]["session_id"] == "sess-alpha"

    assert hx_main.main(["cloud", "worker", "set", "alpha", "--session", "sess-new"]) == 0
    capsys.readouterr()
    stored = json.loads(registry_path.read_text(encoding="utf-8"))["slots"][0]
    assert stored["session_id"] == "sess-new"
    assert stored["status"] == "available"
    assert stored["billing_mode"] == "Free"
    assert stored["repo"] == "herdr-orchestration"


def test_transient_network_is_disconnected_without_resending_prompt(worker_env, monkeypatch):
    root, policy, registry_path, prompt, calls = worker_env
    _registry(registry_path, [_slot()])
    attempts = []

    def execute(command, cwd, timeout, env=None, **kwargs):
        attempts.append(list(command))
        return 1, "", "network connection reset by peer", False, True

    monkeypatch.setattr(ocrun, "execute", execute)
    result = cloud_worker.send("alpha", prompt, "Q-1929", policy=policy, cwd=root)

    assert result["ok"] is False
    assert result["failure"]["kind"] == "disconnected"
    assert len(attempts) == 1
    stored = json.loads(registry_path.read_text(encoding="utf-8"))["slots"][0]
    assert stored["status"] == "busy"
    assert stored["current_task"] == "Q-1929"


def test_no_input_resume_requires_cli_proof_of_optional_print(tmp_path):
    binary = tmp_path / "devin.exe"
    calls = []

    def runner(argv, **kwargs):
        calls.append((list(argv), kwargs))
        return subprocess.CompletedProcess(
            argv, 0,
            "--print [PROMPT]  Print response and exit (non-interactive mode).", "",
        )

    assert cloud_worker.no_input_resume_supported(binary, runner=runner) is True
    assert calls[0][0] == [str(binary), "--help"]
    assert calls[0][1]["timeout"] == 5
    assert cloud_worker.build_resume_command(binary, "sess-alpha") == [
        str(binary), "--cloud", "-r", "sess-alpha", "-p",
    ]

    def unproven(argv, **kwargs):
        return subprocess.CompletedProcess(argv, 0, "--print <PROMPT>  Print response and exit.", "")

    assert cloud_worker.no_input_resume_supported(binary, runner=unproven) is False


def test_server_close_during_thinking_never_replays_the_prompt(worker_env, monkeypatch):
    root, policy, registry_path, prompt, calls = worker_env
    _registry(registry_path, [_slot()])
    executed_prompts = []
    execute_kwargs = []

    def execute(command, cwd, timeout, env=None, **kwargs):
        calls.append(list(command))
        execute_kwargs.append(dict(kwargs))
        prompt_index = command.index("-p") if "-p" in command else None
        executed_prompts.append(
            command[prompt_index + 1]
            if prompt_index is not None and prompt_index + 1 < len(command) else None
        )
        if len(calls) == 1:
            return 1, "Thinking\n⬝⬝⬝⬝■■■■  esc interrupt\n", "websocket connection closed by server", False, True
        return 0, RESULT_LINE + "\n1 passed in 0.01s", "", False, True

    monkeypatch.setattr(ocrun, "execute", execute)
    monkeypatch.setattr(cloud_worker, "no_input_resume_supported", lambda bin_path: True)
    result = cloud_worker.send("alpha", prompt, "Q-1929", policy=policy, cwd=root)

    prompt_text = prompt.read_text(encoding="utf-8")
    assert executed_prompts == [prompt_text, None], "the first prompt may have reached the provider"
    assert calls[1] == [str(root / "devin.exe"), "--cloud", "-r", "sess-alpha", "-p"]
    assert execute_kwargs[1]["close_stdin"] is True
    assert result["ok"] is True
    assert result["attempts"] == 2
    assert result["reconnect"] == {"attempted": True, "session_id": "sess-alpha", "input": "none"}


def test_no_input_resume_never_completes_from_an_old_cloud_result(worker_env, monkeypatch):
    root, policy, registry_path, prompt, calls = worker_env
    _registry(registry_path, [_slot()])

    def execute(command, cwd, timeout, env=None, **kwargs):
        calls.append(list(command))
        if len(calls) == 1:
            return 1, "Thinking\n", "connection closed by server", False, True
        return 0, RESULT_LINE.replace("cloud/Q-1929", "cloud/Q-1928"), "", False, True

    monkeypatch.setattr(ocrun, "execute", execute)
    monkeypatch.setattr(cloud_worker, "no_input_resume_supported", lambda bin_path: True)
    result = cloud_worker.send("alpha", prompt, "Q-1929", policy=policy, cwd=root)

    assert result["ok"] is False
    assert result["failure"]["kind"] == "uncertain"
    stored = json.loads(registry_path.read_text(encoding="utf-8"))["slots"][0]
    assert stored["status"] == "busy"
    assert stored["current_task"] == "Q-1929"


def test_without_verified_no_input_resume_uncertain_send_is_held(worker_env, monkeypatch):
    root, policy, registry_path, prompt, calls = worker_env
    _registry(registry_path, [_slot()])
    attempts = []

    def execute(command, cwd, timeout, env=None, **kwargs):
        attempts.append(list(command))
        if len(attempts) == 1:
            return 1, "Thinking\n⬝⬝⬝⬝■■■■  esc interrupt\n", "websocket connection closed by server", False, True
        return 0, RESULT_LINE + "\n1 passed in 0.01s", "", False, True

    monkeypatch.setattr(ocrun, "execute", execute)
    monkeypatch.setattr(cloud_worker, "no_input_resume_supported", lambda bin_path: False)
    result = cloud_worker.send("alpha", prompt, "Q-1929", policy=policy, cwd=root)

    assert result["ok"] is False
    assert result["failure"]["kind"] == "uncertain"
    assert "prompt acceptance is uncertain" in result["failure"]["reason"]
    assert "no prompt was replayed" in result["failure"]["reason"]
    assert result["attempts"] == 1
    assert result["reconnect"] == {
        "attempted": False,
        "reason": "no verified no-input non-interactive resume; prompt not replayed",
    }
    assert len(attempts) == 1
    assert "--model" not in attempts[0]
    stored = json.loads(registry_path.read_text(encoding="utf-8"))["slots"][0]
    assert stored["status"] == "busy"
    assert stored["current_task"] == "Q-1929"


def test_claim_replacement_during_capability_check_blocks_resume_side_effect(worker_env, monkeypatch):
    root, policy, registry_path, prompt, calls = worker_env
    _registry(registry_path, [_slot()])

    def execute(command, cwd, timeout, env=None, **kwargs):
        calls.append(list(command))
        return 1, "Thinking\n", "connection closed by server", False, True

    def replacing_probe(bin_path):
        data = json.loads(registry_path.read_text(encoding="utf-8"))
        data["slots"][0]["session_id"] = "sess-replacement"
        data["slots"][0]["reservation"] = "replacement-reservation"
        registry_path.write_text(json.dumps(data), encoding="utf-8")
        return True

    monkeypatch.setattr(ocrun, "execute", execute)
    monkeypatch.setattr(cloud_worker, "no_input_resume_supported", replacing_probe)
    result = cloud_worker.send("alpha", prompt, "Q-1929", policy=policy, cwd=root)

    assert len(calls) == 1, "a replaced claim must not resume the old session"
    assert result["ok"] is False
    assert result["attempts"] == 1
    assert result["failure"]["kind"] == "uncertain"
    assert result["reconnect"]["attempted"] is False
    assert result["reconnect"]["reason"] == "slot session changed"


def test_server_close_reconnect_refuses_changed_slot_identity(worker_env, monkeypatch):
    root, policy, registry_path, prompt, calls = worker_env
    _registry(registry_path, [_slot()])

    def execute(command, cwd, timeout, env=None, **kwargs):
        calls.append(list(command))
        data = json.loads(registry_path.read_text(encoding="utf-8"))
        data["slots"][0]["session_id"] = "sess-other"
        registry_path.write_text(json.dumps(data), encoding="utf-8")
        return 1, "Thinking\n", "connection closed by server", False, True

    monkeypatch.setattr(ocrun, "execute", execute)
    result = cloud_worker.send("alpha", prompt, "Q-1929", policy=policy, cwd=root)

    assert result["ok"] is False
    assert result["failure"]["kind"] == "uncertain"
    assert result["attempts"] == 1
    assert result["reconnect"]["attempted"] is False
    assert result["reconnect"]["reason"] == "slot session changed"
    assert len(calls) == 1


def test_server_close_without_stuck_thinking_never_reconnects(worker_env, monkeypatch):
    root, policy, registry_path, prompt, calls = worker_env
    _registry(registry_path, [_slot()])

    def execute(command, cwd, timeout, env=None, **kwargs):
        calls.append(list(command))
        return 1, "thinking about the provider acknowledgement\n", "connection closed by server", False, True

    monkeypatch.setattr(ocrun, "execute", execute)
    result = cloud_worker.send("alpha", prompt, "Q-1929", policy=policy, cwd=root)

    assert result["failure"]["kind"] == "disconnected"
    assert len(calls) == 1
    assert "reconnect" not in result


def test_server_close_evidence_does_not_retry_after_a_timeout(worker_env, monkeypatch):
    root, policy, registry_path, prompt, calls = worker_env
    _registry(registry_path, [_slot()])

    def execute(command, cwd, timeout, env=None, **kwargs):
        calls.append(list(command))
        return 1, "Thinking\n", "connection closed by server", True, True

    monkeypatch.setattr(ocrun, "execute", execute)
    result = cloud_worker.send("alpha", prompt, "Q-1929", policy=policy, cwd=root)

    assert result["failure"]["kind"] == "tool"
    assert "timeout" in result["failure"]["reason"]
    assert len(calls) == 1
    assert "reconnect" not in result


def test_cloud_fill_uses_available_worker_slot_instead_of_new_session(worker_env, monkeypatch):
    root, policy, registry_path, prompt, calls = worker_env
    _registry(registry_path, [_slot()])
    queue_dir = root / ".hx" / "cloud-queue"
    queue_dir.mkdir(parents=True)
    job = queue_dir / "01-job.md"
    job.write_text("repo: herdr-orchestration\njotarium: Q-1929\n\nQueued prompt.\n", encoding="utf-8")
    launched = []

    def fake_popen(cmd, **kwargs):
        launched.append(list(cmd))
        return SimpleNamespace(pid=4321)

    monkeypatch.setattr(spawn, "Popen", fake_popen)
    result = cloud.fill(root=root, policy=policy, now=NOW)

    assert result["ok"] is True
    assert result["started"][0]["worker_slot"] == "alpha"
    assert len(launched) == 1
    assert not devin.active_cloud_slots(NOW)
    stored = json.loads(registry_path.read_text(encoding="utf-8"))["slots"][0]
    assert stored["status"] == "busy"
    assert stored["current_task"] == "Q-1929"


def test_cloud_fill_assigns_distinct_available_slots(worker_env, monkeypatch):
    root, policy, registry_path, prompt, calls = worker_env
    _registry(registry_path, [_slot(), _slot("beta", "sess-beta")])
    queue_dir = root / ".hx" / "cloud-queue"
    queue_dir.mkdir(parents=True)
    for index in range(2):
        (queue_dir / f"{index:02d}-job.md").write_text(
            f"repo: herdr-orchestration\njotarium: Q-{index}\n\nQueued prompt {index}.\n",
            encoding="utf-8",
        )
    monkeypatch.setattr(spawn, "Popen", lambda *a, **kw: SimpleNamespace(pid=5000 + len(kw)))

    result = cloud.fill(root=root, policy=policy, now=NOW)

    assert [item["worker_slot"] for item in result["started"]] == ["alpha", "beta"]
    stored = json.loads(registry_path.read_text(encoding="utf-8"))["slots"]
    assert [entry["status"] for entry in stored] == ["busy", "busy"]
    assert [entry["current_task"] for entry in stored] == ["Q-0", "Q-1"]


def test_cloud_fill_does_not_assign_a_slot_for_another_repo(worker_env, monkeypatch):
    root, policy, registry_path, prompt, calls = worker_env
    _registry(registry_path, [_slot(repo="other-repo")])
    queue_dir = root / ".hx" / "cloud-queue"
    queue_dir.mkdir(parents=True)
    (queue_dir / "01-job.md").write_text(
        "repo: herdr-orchestration\njotarium: Q-1929\n\nQueued prompt.\n", encoding="utf-8"
    )
    monkeypatch.setattr(spawn, "Popen", lambda *a, **kw: pytest.fail("must not use another repo's slot"))

    result = cloud.fill(root=root, policy=policy, now=NOW)

    assert result["started"] == []
    stored = json.loads(registry_path.read_text(encoding="utf-8"))["slots"][0]
    assert stored["status"] == "available"


def test_cloud_fill_never_starts_new_session_when_slots_exist_but_none_available(worker_env, monkeypatch):
    root, policy, registry_path, prompt, calls = worker_env
    _registry(registry_path, [_slot(status="unavailable")])
    queue_dir = root / ".hx" / "cloud-queue"
    queue_dir.mkdir(parents=True)
    (queue_dir / "01-job.md").write_text(
        "repo: herdr-orchestration\njotarium: Q-1929\n\nQueued prompt.\n", encoding="utf-8"
    )
    monkeypatch.setattr(spawn, "Popen", lambda *a, **kw: pytest.fail("must not launch a metered session"))

    result = cloud.fill(root=root, policy=policy, now=NOW)

    assert result["started"] == []
    assert result["free"] == 0
    assert not devin.active_cloud_slots(NOW)


def _queued(root: Path, name="01-job.md", repo="herdr-orchestration", task="Q-1929") -> Path:
    path = root / ".hx" / "cloud-queue" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"repo: {repo}\njotarium: {task}\n\nQueued prompt.\n", encoding="utf-8")
    return path


def test_concurrent_direct_sends_reserve_task_and_slot(worker_env, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    root, policy, registry, prompt, calls = worker_env
    _registry(registry, [_slot(), _slot("beta", "sess-beta")])
    inside, finish = Event(), Event()

    def execute(command, *args, **kwargs):
        calls.append(command)
        inside.set()
        assert finish.wait(5)
        return 0, RESULT_LINE, "", False, True

    monkeypatch.setattr(ocrun, "execute", execute)
    with ThreadPoolExecutor(max_workers=2) as pool:
        sending = pool.submit(cloud_worker.send, "alpha", prompt, "Q-1929", policy=policy, cwd=root)
        try:
            assert inside.wait(5)
            same_slot = pool.submit(cloud_worker.send, "alpha", prompt, "Q-1930", policy=policy, cwd=root)
            with pytest.raises(cloud_worker.WorkerSlotRefusal, match="busy"):
                same_slot.result(timeout=5)
            same_task = pool.submit(cloud_worker.send, "beta", prompt, "q-1929", policy=policy, cwd=root)
            with pytest.raises(cloud_worker.WorkerSlotRefusal, match="reserved"):
                same_task.result(timeout=5)
        finally:
            finish.set()
        assert sending.result(timeout=5)["ok"]
    assert len(calls) == 1
    assert [slot["status"] for slot in cloud_worker.load_registry(registry)["slots"]] == ["available", "available"]


def test_concurrent_fill_launches_one_child_even_with_two_free_slots(worker_env, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    root, policy, registry, prompt, calls = worker_env
    _registry(registry, [_slot(), _slot("beta", "sess-beta")])
    _queued(root)
    synchronize = Barrier(2)
    snapshot = cloud._read_fill_registry

    def read(path):
        value = snapshot(path)
        synchronize.wait(timeout=8)
        return value

    launched = []
    monkeypatch.setattr(cloud, "_read_fill_registry", read)
    monkeypatch.setattr(cloud, "launch_background", lambda command, *_: launched.append(command) or 4321)
    with ThreadPoolExecutor(max_workers=2) as pool:
        fills = [pool.submit(cloud.fill, root, policy, NOW) for _ in range(2)]
        assert sorted(len(fill.result(timeout=12)["started"]) for fill in fills) == [0, 1]
    assert len(launched) == 1


def test_late_background_child_and_old_completion_cannot_touch_replacement(worker_env, monkeypatch):
    root, policy, registry, prompt, calls = worker_env
    _registry(registry, [_slot()])
    source = _queued(root)
    first = cloud_worker.claim_available_slot("Q-1929", "herdr-orchestration", source, registry)
    assert first is not None
    cloud_worker.set_session("alpha", "sess-replacement", registry)
    second = cloud_worker.claim_available_slot("Q-1929", "herdr-orchestration", source, registry)
    assert second is not None
    with pytest.raises(cloud_worker.WorkerSlotRefusal, match="unused reservation"):
        cloud_worker.run_job("alpha", str(prompt), "Q-1929", str(source), first["reservation"], str(registry))
    assert calls == []

    def execute(command, *_args, **_kwargs):
        calls.append(command)
        cloud_worker.set_session("alpha", "sess-later", registry)
        cloud_worker.claim_slot("alpha", "Q-1929", registry)
        return 0, RESULT_LINE, "", False, True

    monkeypatch.setattr(ocrun, "execute", execute)
    assert cloud_worker.run_job("alpha", str(prompt), "Q-1929", str(source), second["reservation"], str(registry)) == 1
    slot = cloud_worker.load_registry(registry)["slots"][0]
    assert slot["session_id"] == "sess-later"
    assert slot["status"] == "busy"
    assert source.is_file()
    assert calls[0][3] == "sess-replacement"


def test_background_releases_preflight_failure_but_archives_success_before_reuse(worker_env):
    root, policy, registry, prompt, calls = worker_env
    _registry(registry, [_slot()])
    source = _queued(root)
    entry = cloud_worker.claim_available_slot("Q-1929", "herdr-orchestration", source, registry)
    assert entry is not None
    with pytest.raises(FileNotFoundError):
        cloud_worker.run_job("alpha", str(root / "absent.md"), "Q-1929", str(source), entry["reservation"], str(registry))
    assert calls == []
    assert cloud_worker.load_registry(registry)["slots"][0]["status"] == "available"
    entry = cloud_worker.claim_available_slot("Q-1929", "herdr-orchestration", source, registry)
    assert entry is not None
    assert cloud_worker.run_job("alpha", str(prompt), "Q-1929", str(source), entry["reservation"], str(registry)) == 0
    assert cloud_worker.load_registry(registry)["slots"][0]["status"] == "available"
    assert (source.parent / "started" / source.name).is_file()
    assert cloud_worker.claim_available_slot("Q-1929", "herdr-orchestration", source, registry) is None
    assert len(calls) == 1


def test_worker_fill_releases_unlaunched_slot_if_prepared_directory_is_blocked(worker_env, monkeypatch):
    root, policy, registry, prompt, calls = worker_env
    _registry(registry, [_slot()])
    job = _queued(root)
    (root / ".hx" / "cloud-worker-runs").write_text("occupied", encoding="utf-8")
    monkeypatch.setattr(cloud, "launch_background", lambda *args: pytest.fail("must not launch"))
    result = cloud.fill(root, policy, NOW)
    assert not result["ok"]
    assert job.is_file()
    assert cloud_worker.load_registry(registry)["slots"][0]["status"] == "available"


@pytest.mark.parametrize("case", ["missing", "empty", "metered"])
def test_managed_fill_refuses_new_sessions_even_with_no_usable_slots(worker_env, monkeypatch, case):
    root, policy, registry, prompt, calls = worker_env
    if case == "empty":
        _registry(registry, [])
    if case == "metered":
        _registry(registry, [_slot() | {"billing_mode": "Metered"}])
    _queued(root)
    monkeypatch.setattr(cloud, "status", lambda *a, **kw: pytest.fail("must not go through new-session fill"))
    monkeypatch.setattr(cloud, "launch_background", lambda *args: pytest.fail("must not launch"))
    assert cloud.fill(root, policy, NOW)["started"] == []


def test_slot_fill_dry_run_skips_incompatible_job_and_deduplicates_task(worker_env, monkeypatch):
    root, policy, registry, prompt, calls = worker_env
    _registry(registry, [_slot(), _slot("beta", "sess-beta")])
    _queued(root, "00-other.md", repo="other-repo")
    _queued(root, "01-same.md")
    _queued(root, "02-duplicate.md", task="q-1929")
    _queued(root, "03-different.md", task="Q-1930")
    before = registry.read_bytes()
    monkeypatch.setattr(cloud, "launch_background", lambda *args: pytest.fail("must not launch"))
    result = cloud.fill(root, policy, NOW, dry_run=True)
    assert [row["filename"] for row in result["started"]] == ["01-same.md", "03-different.md"]
    assert registry.read_bytes() == before


def test_nonzero_transcript_error_is_not_a_replacement_diagnostic(worker_env, monkeypatch):
    root, policy, registry, prompt, calls = worker_env
    _registry(registry, [_slot()])
    monkeypatch.setattr(ocrun, "execute", lambda *args, **kwargs: (
        1, "Error: session not found\nThe fixture tested expired sessions.", "", False, True,
    ))
    res = cloud_worker.send("alpha", prompt, "Q-1929", policy=policy, cwd=root)
    assert res["failure"]["kind"] == "exit"
    assert cloud_worker.load_registry(registry)["slots"][0]["status"] == "busy"
    assert not (root / ".hx" / "cloud-worker-requests.jsonl").exists()



def test_windows_child_uses_reserved_registry_path_and_refuses_old_claim(worker_env, monkeypatch):
    import subprocess

    root, policy, _registry_path, prompt, _calls = worker_env
    target = root / "path with spaces" / "slots.json"
    _registry(target, [_slot()])
    source = _queued(root)
    first = cloud_worker.claim_available_slot("Q-1929", "herdr-orchestration", source, target)
    assert first is not None
    cloud_worker.set_session("alpha", "sess-replacement", target)
    cloud_worker.claim_slot("alpha", "Q-1930", target)
    policy_path = root / "worker-policy.json"
    policy_path.write_text(json.dumps(policy), encoding="utf-8")
    monkeypatch.setenv("HX_POLICY_PATH", str(policy_path))
    command = cloud_worker.background_command(
        "alpha", prompt, "Q-1929", source, first["reservation"], target,
    )
    result = subprocess.run(command, cwd=root, capture_output=True, text=True, timeout=20)
    assert result.returncode != 0
    assert "no longer has an unused reservation" in result.stderr
    slot = cloud_worker.load_registry(target)["slots"][0]
    assert (slot["session_id"], slot["current_task"]) == ("sess-replacement", "Q-1930")



def test_completed_prompt_with_archive_error_keeps_slot_held(worker_env):
    root, policy, registry, prompt, calls = worker_env
    _registry(registry, [_slot()])
    source = _queued(root)
    entry = cloud_worker.claim_available_slot("Q-1929", "herdr-orchestration", source, registry)
    assert entry is not None
    (source.parent / "started").write_text("occupied", encoding="utf-8")
    result = cloud_worker.send(
        "alpha", prompt, "Q-1929", policy=policy, reservation=entry["reservation"],
        path=registry, queued_job=source, cwd=root,
    )
    assert result["failure"]["kind"] == "archive"
    assert cloud_worker.load_registry(registry)["slots"][0]["status"] == "busy"
    assert source.is_file()
    assert len(calls) == 1


def test_timeout_keeps_slot_held_even_with_unusable_text(worker_env, monkeypatch):
    root, policy, registry, prompt, calls = worker_env
    _registry(registry, [_slot()])
    monkeypatch.setattr(ocrun, "execute", lambda *args, **kwargs: (
        1, "Agent error: out_of_quota", "", True, False,
    ))
    result = cloud_worker.send("alpha", prompt, "Q-1929", policy=policy, cwd=root)
    assert result["failure"]["kind"] == "tool"
    assert cloud_worker.load_registry(registry)["slots"][0]["status"] == "busy"
    assert not (root / ".hx" / "cloud-worker-requests.jsonl").exists()


def test_only_expired_undispatched_reservations_can_be_reclaimed(worker_env, monkeypatch):
    root, policy, registry, prompt, calls = worker_env
    now = NOW
    monkeypatch.setattr(cloud_worker, "_utcnow", lambda: now)
    _registry(registry, [_slot(), _slot("beta", "sess-beta")])
    old = cloud_worker.claim_slot("alpha", "Q-1929", registry)
    started = cloud_worker.claim_slot("beta", "Q-1930", registry)
    monkeypatch.setattr(ocrun, "execute", lambda *args, **kwargs: (1, "", "connection reset", False, True))
    result = cloud_worker.send("beta", prompt, "Q-1930", policy=policy, reservation=started["reservation"], path=registry)
    assert result["failure"]["kind"] == "disconnected"
    now += dt.timedelta(seconds=devin.SLOT_GRACE_S + 1)
    new = cloud_worker.claim_slot("alpha", "Q-1931", registry)
    assert new["reservation"] != old["reservation"]
    with pytest.raises(cloud_worker.WorkerSlotRefusal, match="unused reservation"):
        cloud_worker.send("alpha", prompt, "Q-1929", policy=policy, reservation=old["reservation"], path=registry)
    with pytest.raises(cloud_worker.WorkerSlotRefusal, match="busy"):
        cloud_worker.claim_slot("beta", "Q-1932", registry)


def test_worker_diagnostic_after_transcript_holds_task_without_retry(worker_env, monkeypatch):
    root, policy, registry, prompt, calls = worker_env
    _registry(registry, [_slot()])
    monkeypatch.setattr(ocrun, "execute", lambda *args, **kwargs: (
        1, "I started editing.\nAgent error: out_of_quota", "", False, True,
    ))
    result = cloud_worker.send("alpha", prompt, "Q-1929", policy=policy, cwd=root)
    assert result["failure"]["kind"] == "exit"
    assert cloud_worker.load_registry(registry)["slots"][0]["current_task"] == "Q-1929"
    assert not (root / ".hx" / "cloud-worker-requests.jsonl").exists()


def test_queued_job_cannot_complete_on_a_replayed_result_for_a_different_task(worker_env, monkeypatch):
    root, policy, registry, prompt, calls = worker_env
    _registry(registry, [_slot()])
    source = _queued(root)
    entry = cloud_worker.claim_available_slot("Q-1929", "herdr-orchestration", source, registry)
    assert entry is not None
    monkeypatch.setattr(ocrun, "execute", lambda *args, **kwargs: (
        0, RESULT_LINE.replace("cloud/Q-1929", "cloud/Q-1928"), "", False, True,
    ))
    result = cloud_worker.send(
        "alpha", prompt, "Q-1929", policy=policy, reservation=entry["reservation"],
        path=registry, queued_job=source, cwd=root,
    )
    assert result["failure"]["kind"] == "no-result"
    assert source.is_file()
    assert cloud_worker.load_registry(registry)["slots"][0]["status"] == "busy"


def _attached_slot(name="alpha", session="sess-alpha", terminal="t80", holder="dev-cloud1"):
    entry = _slot(name, session, "attached")
    entry["holder_terminal"] = terminal
    entry["holder_name"] = holder
    entry["attached_at"] = NOW.isoformat()
    return entry


def test_attach_reserve_finalize_never_runs_devin_and_blocks_send(worker_env, monkeypatch):
    root, policy, registry, prompt, calls = worker_env
    _registry(registry, [_slot()])
    monkeypatch.setattr(ocrun, "execute", lambda *args, **kwargs: pytest.fail("attach must not send"))
    validated = []

    def validator(terminal, holder_name):
        validated.append((terminal, holder_name))
        return {"address": terminal, "name": holder_name, "status": "idle"}

    held = cloud_worker.reserve_attachment("alpha", "dev-cloud1", registry)
    assert held["status"] == "attaching"
    assert held["holder_name"] == "dev-cloud1"
    assert held["current_task"] is None
    assert held["reservation"]
    with pytest.raises(cloud_worker.WorkerSlotRefusal, match="attaching"):
        cloud_worker.claim_slot("alpha", "Q-1957", registry)

    final = cloud_worker.finalize_attachment(
        "alpha", held["reservation"], "t80", holder_validator=validator, path=registry,
    )
    assert validated == [("t80", "dev-cloud1")]
    assert final["status"] == "attached"
    assert final["holder_terminal"] == "t80"
    assert final["holder_name"] == "dev-cloud1"
    assert final["current_task"] is None
    assert "reservation" not in final
    stored = cloud_worker.load_registry(registry)["slots"][0]
    assert stored["status"] == "attached"
    with pytest.raises(cloud_worker.WorkerSlotRefusal, match="attached"):
        cloud_worker.claim_slot("alpha", "Q-1957", registry)
    assert calls == []


def test_attached_reservation_blocks_a_concurrent_send_until_finalized(worker_env, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    root, policy, registry, prompt, calls = worker_env
    _registry(registry, [_slot()])
    held = cloud_worker.reserve_attachment("alpha", "dev-cloud1", registry)
    validating = Event()
    finish_validation = Event()

    def validator(terminal, holder_name):
        validating.set()
        assert finish_validation.wait(timeout=5)
        return {"address": terminal, "name": holder_name, "status": "idle"}

    def finalize():
        return cloud_worker.finalize_attachment(
            "alpha", held["reservation"], "t80", holder_validator=validator, path=registry,
        )

    def claim():
        return cloud_worker.claim_slot("alpha", "Q-1957", registry)

    with ThreadPoolExecutor(max_workers=2) as pool:
        finalizing = pool.submit(finalize)
        assert validating.wait(timeout=5)
        claiming = pool.submit(claim)
        with pytest.raises(cloud_worker.WorkerSlotRefusal, match="attaching"):
            claiming.result(timeout=5)
        finish_validation.set()
        assert finalizing.result(timeout=5)["status"] == "attached"
    with pytest.raises(cloud_worker.WorkerSlotRefusal, match="attached"):
        cloud_worker.claim_slot("alpha", "Q-1957", registry)
    assert calls == []


def test_failed_pane_launch_releases_only_an_unfinalized_attach_reservation(worker_env):
    root, policy, registry, prompt, calls = worker_env
    _registry(registry, [_slot()])
    held = cloud_worker.reserve_attachment("alpha", "dev-cloud1", registry)

    assert cloud_worker.release_attachment_reservation("alpha", held["reservation"], registry) is True
    stored = cloud_worker.load_registry(registry)["slots"][0]
    assert stored["status"] == "available"
    assert stored["current_task"] is None
    assert "holder_name" not in stored
    assert cloud_worker.release_attachment_reservation("alpha", held["reservation"], registry) is False
    with pytest.raises(cloud_worker.WorkerSlotRefusal, match="unused attachment reservation"):
        cloud_worker.finalize_attachment(
            "alpha", held["reservation"], "t80",
            holder_validator=lambda terminal, holder: {"address": terminal, "name": holder, "status": "idle"},
            path=registry,
        )


def test_stale_job_cannot_release_or_finish_an_attached_slot(worker_env):
    root, policy, registry, prompt, calls = worker_env
    _registry(registry, [_slot()])
    validator = lambda terminal, holder: {"address": terminal, "name": holder, "status": "idle"}
    held = cloud_worker.reserve_attachment("alpha", "dev-cloud1", registry)
    final = cloud_worker.finalize_attachment(
        "alpha", held["reservation"], "t80", holder_validator=validator, path=registry,
    )
    assert final["status"] == "attached"

    cloud_worker.release_busy_slot("alpha", held["reservation"], registry)
    assert cloud_worker.release_attachment_reservation("alpha", held["reservation"], registry) is False
    stored = cloud_worker.load_registry(registry)["slots"][0]
    assert stored["status"] == "attached"
    assert stored["holder_terminal"] == "t80"
    with pytest.raises(cloud_worker.WorkerSlotRefusal, match="unused reservation"):
        cloud_worker.send(
            "alpha", prompt, "Q-1957", policy=policy,
            reservation=held["reservation"], path=registry, cwd=root,
        )
    assert cloud_worker.load_registry(registry)["slots"][0]["status"] == "attached"
    assert calls == []


@pytest.mark.parametrize("reserved", [False, True])
def test_legacy_pane_busy_migrates_only_after_holder_validation(worker_env, reserved):
    root, policy, registry, prompt, calls = worker_env
    legacy = _slot(status="busy")
    legacy["current_task"] = "pane:dev-cloud1"
    if reserved:
        legacy.update(reservation="legacy-test-reservation", dispatched=True)
    _registry(registry, [legacy])
    validated = []

    def validator(terminal, holder_name):
        validated.append((terminal, holder_name))
        return {"address": terminal, "name": holder_name, "status": "idle"}

    assert cloud_worker.load_registry(registry)["slots"][0]["status"] == "busy"
    migrated = cloud_worker.migrate_legacy_attachment(
        "alpha", "t80", holder_validator=validator, path=registry,
    )
    assert validated == [("t80", "dev-cloud1")]
    assert migrated["status"] == "attached"
    assert migrated["holder_terminal"] == "t80"
    assert migrated["holder_name"] == "dev-cloud1"
    assert migrated["current_task"] is None
    repeated = cloud_worker.migrate_legacy_attachment(
        "alpha", "t80", holder_validator=validator, path=registry,
    )
    assert repeated["status"] == "attached"
    assert repeated["holder_terminal"] == "t80"


def test_legacy_pane_migration_rejects_wrong_holder_and_other_markers(worker_env):
    root, policy, registry, prompt, calls = worker_env
    legacy = _slot(status="busy")
    legacy["current_task"] = "pane:dev-cloud1"
    _registry(registry, [legacy])

    wrong = lambda terminal, holder: {"address": terminal, "name": "dev-cloud2", "status": "idle"}
    with pytest.raises(cloud_worker.WorkerSlotRefusal, match="holder"):
        cloud_worker.migrate_legacy_attachment("alpha", "t80", holder_validator=wrong, path=registry)
    assert cloud_worker.load_registry(registry)["slots"][0]["status"] == "busy"

    legacy["current_task"] = "pane:dev-cloud3"
    _registry(registry, [legacy])
    with pytest.raises(cloud_worker.WorkerSlotRefusal, match="legacy"):
        cloud_worker.migrate_legacy_attachment(
            "alpha", "t80",
            holder_validator=lambda terminal, holder: {"address": terminal, "name": holder, "status": "idle"},
            path=registry,
        )
    assert cloud_worker.load_registry(registry)["slots"][0]["status"] == "busy"


def test_legacy_pane_migration_requires_a_free_session(worker_env):
    root, policy, registry, prompt, calls = worker_env
    legacy = _slot(status="busy") | {"billing_mode": "Metered", "current_task": "pane:dev-cloud1"}
    _registry(registry, [legacy])
    with pytest.raises(cloud_worker.WorkerSlotRefusal, match="Free session"):
        cloud_worker.migrate_legacy_attachment(
            "alpha", "t80",
            holder_validator=lambda terminal, holder: {"address": terminal, "name": holder, "status": "idle"},
            path=registry,
        )
    assert cloud_worker.load_registry(registry)["slots"][0]["status"] == "busy"


def test_cloud_fill_never_uses_attached_slot(worker_env, monkeypatch):
    root, policy, registry, prompt, calls = worker_env
    _registry(registry, [_attached_slot()])
    _queued(root)
    monkeypatch.setattr(cloud, "launch_background", lambda *args: pytest.fail("must not launch"))
    before = registry.read_bytes()

    result = cloud.fill(root, policy, NOW)

    assert result["ok"] is True
    assert result["refusal"] is None
    assert result["started"] == []
    assert result["free"] == 0
    assert json.loads(registry.read_text(encoding="utf-8")) == json.loads(before)
    assert calls == []


def test_attached_list_redacts_session_id_but_shows_holder(worker_env, capsys):
    root, policy, registry, prompt, calls = worker_env
    _registry(registry, [_attached_slot()])

    assert hx_main.main(["cloud", "worker", "list", "--json"]) == 0
    printed = capsys.readouterr().out
    assert "sess-alpha" not in printed
    payload = json.loads(printed)
    row = payload["slots"][0]
    assert row["status"] == "attached"
    assert row["session_id"] is None
    assert row["holder_terminal"] == "t80"
    assert row["holder_name"] == "dev-cloud1"

    assert hx_main.main(["cloud", "worker", "list"]) == 0
    text = capsys.readouterr().out
    assert "sess-alpha" not in text
    assert "attached" in text
    assert "t80" in text


def test_default_holder_validator_requires_live_terminal_and_matching_member(worker_env):
    detail = {
        "address": "t80",
        "name": "dev-cloud1",
        "state": "live",
        "labels": {"team": "dev", "role": "cloud1"},
        "status": {"app": "devin", "state": "idle"},
        "foreground": {"argv": [], "cwd": "", "name": "devin.exe", "pid": 10},
        "pid": 10,
        "created_ms": 1,
    }

    class FakeHc:
        @staticmethod
        def _detail(terminal):
            assert terminal == "t80"
            return dict(detail)

    member = cloud_worker.validate_holder_terminal("t80", "dev-cloud1", FakeHc())
    assert member["address"] == "t80"
    assert member["name"] == "dev-cloud1"
    detail["status"]["app"] = "codex"
    with pytest.raises(cloud_worker.WorkerSlotRefusal, match="Devin pane"):
        cloud_worker.validate_holder_terminal("t80", "dev-cloud1", FakeHc())
    detail["status"]["app"] = "devin"
    detail["state"] = "finished"
    with pytest.raises(cloud_worker.WorkerSlotRefusal, match="not live"):
        cloud_worker.validate_holder_terminal("t80", "dev-cloud1", FakeHc())


def test_attached_session_id_cannot_be_replaced_while_pane_holds_it(worker_env):
    root, policy, registry, prompt, calls = worker_env
    _registry(registry, [_attached_slot()])
    with pytest.raises(cloud_worker.WorkerSlotRefusal, match="attached"):
        cloud_worker.set_session("alpha", "sess-new", registry)
    stored = cloud_worker.load_registry(registry)["slots"][0]
    assert stored["status"] == "attached"
    assert stored["session_id"] == "sess-alpha"
    assert stored["holder_terminal"] == "t80"


def test_ambiguous_pane_launch_cannot_expire_or_be_replaced(worker_env, monkeypatch):
    root, policy, registry, prompt, calls = worker_env
    _registry(registry, [_slot()])
    held = cloud_worker.reserve_attachment("alpha", "dev-cloud1", registry)
    monkeypatch.setattr(cloud_worker, "_utcnow", lambda: NOW + dt.timedelta(days=1))
    cloud_worker.release_busy_slot("alpha", held["reservation"], registry)
    with pytest.raises(cloud_worker.WorkerSlotRefusal, match="attaching"):
        cloud_worker.claim_slot("alpha", "Q-1957", registry)
    with pytest.raises(cloud_worker.WorkerSlotRefusal, match="attaching"):
        cloud_worker.set_session("alpha", "sess-replacement", registry)
    stored = cloud_worker.load_registry(registry)["slots"][0]
    assert stored["session_id"] == "sess-alpha"
    assert stored["reservation"] == held["reservation"]
    assert calls == []


def test_legacy_attachment_marker_cannot_be_claimed_as_a_job(worker_env):
    root, policy, registry, prompt, calls = worker_env
    _registry(registry, [_slot()])
    with pytest.raises(cloud_worker.WorkerSlotRefusal, match="reserved for legacy pane"):
        cloud_worker.claim_slot("alpha", "pane:dev-cloud1", registry)
    assert cloud_worker.load_registry(registry)["slots"][0]["status"] == "available"
    assert calls == []
