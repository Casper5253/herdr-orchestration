
from __future__ import annotations

import codecs
import datetime
import json
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from hx import devin as devin_mod
from hx import ocrun

MODEL = "swe-2-1-xhigh"


@pytest.fixture(autouse=True)
def synthetic_herdr_agents(monkeypatch):
    monkeypatch.setattr("hx.usage.live_members", lambda: [])
    monkeypatch.setattr("hx.usage.free_memory_gb", lambda: 3.0)


def _export_doc(model: str) -> dict:
    return {
        "session_id": "ses_devin_1",
        "agent": {"model_name": "SWE-2.1 XHigh", "extra": {"permission_mode": "accept-edits"}},
        "steps": [
            {
                "source": "agent",
                "model_name": model,
                "extra": {"generation_model": model},
                "message": "",
                "tool_calls": [
                    {
                        "tool_call_id": "c1",
                        "function_name": "exec_command",
                        "arguments": {"command": "python -m pytest tests -q"},
                    }
                ],
                "observation": {
                    "results": [
                        {
                            "source_call_id": "c1",
                            "content": "Output from command `python -m pytest tests -q`: 1 passed",
                        }
                    ]
                },
            },
            {
                "source": "agent",
                "model_name": model,
                "extra": {"generation_model": model},
                "message": "done: wrote the tests",
                "tool_calls": [],
                "observation": {"results": []},
            },
        ],
        "final_metrics": {
            "total_prompt_tokens": 120,
            "total_completion_tokens": 30,
            "total_cached_tokens": 40,
        },
    }


def _free_lister(bin_path):
    return (
        {m: {"model_uid": m, "cost_tier": "Free"} for m in ("swe-2-1-xhigh", "swe-2-1-max")},
        None,
    )


@pytest.fixture
def devin_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[dict, list]:
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path / "state"))
    bin_path = tmp_path / "devin.exe"
    bin_path.write_text("dummy", encoding="utf-8")
    config = tmp_path / "worker.config.json"
    config.write_text("{}", encoding="utf-8")
    policy = {
        "devin": {
            "enabled": True,
            "bin": str(bin_path),
            "worker_config": str(config),
            "kinds": list(devin_mod.DEFAULT_KINDS),
            "models": dict(devin_mod.DEFAULT_MODELS),
            "allowed_models": ["swe-2-1-xhigh", "swe-2-1-max"],
            "permission_mode": "accept-edits",
            "max_concurrent": 1,
            "promo": {"ends_at": "2099-01-01T00:00:00Z"},
        }
    }
    calls: list[dict] = []

    def fake_execute(cmd, cwd, timeout, env=None):
        calls.append({"cmd": list(cmd), "cwd": cwd, "env": env})
        model = cmd[cmd.index("--model") + 1]
        export = Path(cmd[cmd.index("--export") + 1])
        export.write_text(json.dumps(_export_doc(model)), encoding="utf-8")
        return 0, "", "", False, True

    monkeypatch.setattr(ocrun, "execute", fake_execute)
    return policy, calls


@pytest.fixture
def local_start(devin_run, tmp_path, monkeypatch):
    """Run both real wait loops with a synthetic clock, window and child."""
    policy, _ = devin_run
    policy["ocrun"] = {"idle_timeout_s": 90, "max_runtime_s": 105}
    stopped = []

    class Clock:
        now = 0.0

        def monotonic(self):
            return self.now

        def sleep(self, seconds):
            self.now += seconds
            if self.now > 120:
                pytest.fail("worker did not stop")

    clock = Clock()
    monkeypatch.setattr(ocrun, "time", clock)
    monkeypatch.setattr(ocrun, "POLL_INTERVAL_S", 7.0)

    def active():
        # A periodic git scan can take seconds. It must not delay an already due stop.
        if clock.now == 60:
            clock.sleep(5)
        return True

    monkeypatch.setattr(ocrun, "_ActivityTracker", lambda *args: SimpleNamespace(poll=active))
    monkeypatch.setattr(devin_mod, "run_env", lambda: {})

    def run(mode, *, evidence=None, finish=98, timeout=None, empty_repo=False, confirmed=True,
            session_id="ses_devin_1", write_final=True, windows_job=False, preseed=None,
            on_stop=None, starts=None, noise_stdout=False):
        def stop(child):
            stopped.append(clock.now)
            if on_stop is not None:
                on_stop()
            return confirmed

        monkeypatch.setattr(devin_mod, "kill_tree", stop)
        monkeypatch.setattr(ocrun, "_kill_process_tree", pytest.fail if windows_job else stop)
        cwd = tmp_path / "work"
        cwd.mkdir()
        if empty_repo:
            subprocess.run(["git", "init", "-q"], cwd=cwd, check=True, capture_output=True)
        directory = cwd / ".hx" / "runs" / "startup"
        export = directory / devin_mod.EXPORT_FILE

        def poll():
            if clock.now >= finish:
                if write_final:
                    export.write_text(json.dumps(dict(_export_doc(MODEL), session_id=session_id)), encoding="utf-8")
                return 0
            if evidence:
                export.write_text(evidence(clock.now), encoding="utf-8")
            return None

        def execute(cmd, cwd, timeout, *, env, activity, stop_state):
            if starts is not None:
                starts.append("headless")
            child_export = Path(cmd[cmd.index("--export") + 1])
            startup_fingerprint = ocrun._startup_export_fingerprint(child_export)

            def wait(timeout):
                if not confirmed:
                    raise subprocess.TimeoutExpired("synthetic", timeout)
                return 0

            class NoiseStream:
                def __init__(self):
                    self.lines = 3

                def readline(self):
                    if self.lines:
                        self.lines -= 1
                        return "output noise\n"
                    return ""

                def close(self):
                    pass

            child = SimpleNamespace(
                poll=poll, wait=wait, stdout=NoiseStream() if noise_stdout else None,
                stderr=None, returncode=0)
            close_job = (lambda: stop(child)) if windows_job else None
            return ocrun._capture_watched(
                child, activity, close_job, ocrun._ActivityTracker(cwd), stop_state,
                startup_fingerprint=startup_fingerprint)

        def launch(script):
            if starts is not None:
                starts.append("visible")
            (directory / devin_mod.PID_FILE).write_text("123", encoding="ascii")
            return True

        def alive(pid):
            assert pid == 123
            if poll() is None:
                return True
            (directory / ocrun.VISIBLE_DONE_FILE).write_text('{"exit_code": 0}', encoding="utf-8")
            return False

        if preseed is not None:
            original_prepare = devin_mod.prepare_run

            def prepare_with_stale_export(*args, **kwargs):
                files = original_prepare(*args, **kwargs)
                files["export"].write_text(preseed, encoding="utf-8")
                return files

            monkeypatch.setattr(devin_mod, "prepare_run", prepare_with_stale_export)
        monkeypatch.setattr(ocrun, "execute", execute)
        monkeypatch.setattr(ocrun, "launch_visible", launch)
        monkeypatch.setattr(devin_mod, "pid_alive", alive)
        log = tmp_path / "outcomes.jsonl"
        result = ocrun.run_devin(
            "synthetic", MODEL, cwd, timeout=timeout, title="startup",
            mode=mode, policy=policy, models_lister=_free_lister, routing_log=log,
        )
        record = json.loads(log.read_text(encoding="utf-8"))
        assert record["failure"] == result["failure"]
        assert record["session_id"] == result["session_id"]
        return result, stopped

    return run


@pytest.mark.parametrize("mode", ["headless", "visible"])
def test_devin_no_session_in_empty_repo_stops_with_reason(local_start, mode):
    result, stopped = local_start(mode, empty_repo=True)
    assert stopped == [60.0]
    assert not result["ok"] and result["session_id"] is None
    assert result["failure"]["kind"] == "tool"
    assert "session" in result["failure"]["reason"] and "60s" in result["failure"]["reason"]
    assert "no commits" in result["failure"]["reason"]
    assert devin_mod.active_slots() == []


@pytest.mark.parametrize("mode", ["headless", "visible"])
@pytest.mark.parametrize("data", ['{', '{"session_id": " "}', '{"session_id": 1}', '{"other": {"session_id": "x"}}'])
def test_devin_no_session_invalid_export_cannot_extend_startup(local_start, mode, data):
    result, stopped = local_start(mode, evidence=lambda t: data)
    assert stopped == [60.0]
    assert result["session_id"] is None
    assert "session" in result["failure"]["reason"]
    assert "no commits" not in result["failure"]["reason"]


@pytest.mark.parametrize("mode", ["headless", "visible"])
def test_devin_output_noise_cannot_extend_no_session_deadline(local_start, mode):
    result, stopped = local_start(mode, evidence=lambda t: '{', noise_stdout=True)
    assert stopped == [60.0]
    assert not result["ok"] and result["session_id"] is None
    assert "session" in result["failure"]["reason"]


@pytest.mark.parametrize("mode", ["headless", "visible"])
def test_devin_tool_and_token_noise_without_session_id_cannot_extend_startup(local_start, mode):
    noise = _export_doc(MODEL)
    noise.pop("session_id")
    result, stopped = local_start(mode, evidence=lambda t: json.dumps(noise))
    assert stopped == [60.0]
    assert not result["ok"] and result["session_id"] is None
    assert "session" in result["failure"]["reason"]


@pytest.mark.parametrize("mode", ["headless", "visible"])
def test_devin_no_session_unconfirmed_stop_retains_slot(local_start, mode):
    result, stopped = local_start(mode, confirmed=False)
    assert stopped == [60.0]
    assert result["failure"] == {"kind": "tool", "reason": "termination-unconfirmed"}
    assert result["retry_safe"] is False
    assert len(devin_mod.active_slots()) == 1


@pytest.mark.parametrize("confirmed", [True, False])
def test_devin_no_session_windows_job_cleanup(local_start, confirmed):
    result, stopped = local_start("headless", windows_job=True, confirmed=confirmed)
    assert stopped == [60.0]
    assert not result["ok"]
    assert result.get("retry_safe", True) is confirmed
    assert len(devin_mod.active_slots()) == (0 if confirmed else 1)


@pytest.mark.parametrize("mode", ["headless", "visible"])
@pytest.mark.parametrize("write_final", [True, False])
def test_devin_no_session_on_clean_exit_is_not_success(local_start, mode, write_final):
    result, stopped = local_start(mode, finish=7, session_id=None, write_final=write_final, empty_repo=True)
    assert stopped == []
    assert not result["ok"] and "session" in result["failure"]["reason"]
    assert "no commits" in result["failure"]["reason"]
    assert "60s" not in result["failure"]["reason"]


@pytest.mark.parametrize("mode", ["headless", "visible"])
@pytest.mark.parametrize("published", [56, 60])
def test_devin_startup_latches_session_even_during_later_partial_write(local_start, mode, published):
    result, stopped = local_start(
        mode, evidence=lambda t: '{"session_id": "ses_devin_1"}' if t == published else '{', finish=77)
    assert result["ok"] and result["session_id"] == "ses_devin_1"
    assert stopped == []


@pytest.mark.parametrize("mode", ["headless", "visible"])
def test_devin_startup_respects_shorter_max_runtime(local_start, mode):
    result, stopped = local_start(mode, timeout=13)
    assert stopped == [13.0]
    assert result["failure"] == {"kind": "tool", "reason": "max-runtime"}


@pytest.mark.parametrize("mode", ["headless", "visible"])
def test_devin_preexisting_valid_export_is_stale_not_startup_proof(local_start, mode):
    result, stopped = local_start(mode, preseed='{"session_id": "stale-or-foreign"}')
    assert stopped == [60.0]
    assert not result["ok"] and result["session_id"] is None
    assert "session" in result["failure"]["reason"]


@pytest.mark.parametrize("mode", ["headless", "visible"])
def test_devin_preexisting_complete_export_cannot_prove_clean_exit(local_start, mode):
    stale = _export_doc(MODEL)
    stale["session_id"] = "stale-or-foreign"
    result, stopped = local_start(
        mode, preseed=json.dumps(stale), finish=7, write_final=False, empty_repo=True)
    assert stopped == []
    assert not result["ok"] and result["session_id"] is None
    assert "session" in result["failure"]["reason"]


@pytest.mark.parametrize("mode", ["headless", "visible"])
def test_devin_fresh_export_after_preseed_still_proves_startup(local_start, mode):
    result, stopped = local_start(
        mode,
        preseed='{"session_id": "stale-or-foreign"}',
        evidence=lambda t: '{"session_id": "ses_devin_1"}' if t == 56 else '{',
        finish=77,
    )
    assert result["ok"] and result["session_id"] == "ses_devin_1"
    assert stopped == []


@pytest.mark.parametrize("mode", ["headless", "visible"])
def test_devin_session_written_during_late_stop_does_not_latch(local_start, tmp_path, mode):
    def late_export():
        directory = tmp_path / "work" / ".hx" / "runs" / "startup"
        (directory / devin_mod.EXPORT_FILE).write_text('{"session_id": "late"}', encoding="utf-8")

    result, stopped = local_start(mode, evidence=lambda t: '{', on_stop=late_export)
    assert stopped == [60.0]
    assert not result["ok"] and result["session_id"] is None


@pytest.mark.parametrize("mode", ["headless", "visible"])
def test_devin_no_session_stop_has_exactly_one_child_start(local_start, mode):
    starts = []
    result, stopped = local_start(mode, starts=starts)
    assert starts == [mode]
    assert stopped == [60.0]
    assert not result["ok"]


@pytest.mark.parametrize("mode", ["headless", "visible"])
def test_devin_valid_session_at_59s_has_no_premature_stop(local_start, monkeypatch, mode):
    monkeypatch.setattr(ocrun, "POLL_INTERVAL_S", 1.0)
    result, stopped = local_start(
        mode,
        evidence=lambda t: '{"session_id": "ses_devin_1"}' if t >= 59 else '{',
        finish=77,
    )
    assert result["ok"] and result["session_id"] == "ses_devin_1"
    assert stopped == []


@pytest.mark.parametrize("mode", ["headless", "visible"])
def test_devin_confirmed_no_session_stop_releases_reservation_exactly_once(local_start, monkeypatch, mode):
    original_release = devin_mod.release_slot
    releases = []

    def counted_release(slot, slot_id):
        releases.append((slot, slot_id))
        return original_release(slot, slot_id)

    monkeypatch.setattr(devin_mod, "release_slot", counted_release)
    result, stopped = local_start(mode)
    assert stopped == [60.0]
    assert not result["ok"]
    assert len(releases) == 1
    assert devin_mod.active_slots() == []


def test_non_devin_activity_watch_has_no_session_deadline(monkeypatch, tmp_path):
    now = 0.0

    def sleep(seconds):
        nonlocal now
        now += seconds

    monkeypatch.setattr(ocrun, "time", SimpleNamespace(monotonic=lambda: now, sleep=sleep))
    monkeypatch.setattr(ocrun, "_kill_process_tree", pytest.fail)
    child = SimpleNamespace(poll=lambda: 0 if now >= 72 else None, stdout=None, stderr=None, returncode=0)
    watch = ocrun.ActivityWatch(90, 100, extra_files=(tmp_path / "export.json",))
    result = ocrun._capture_watched(child, watch, None, SimpleNamespace(poll=lambda: True), {})
    assert result == (0, "", "", False, True)


def test_devin_headless_ok(devin_run: tuple[dict, list], tmp_path: Path) -> None:
    policy, calls = devin_run
    routing_log = tmp_path / "routing.jsonl"
    result = ocrun.run_devin(
        "write the tests",
        MODEL,
        cwd=tmp_path,
        timeout=5.0,
        title="dv-ok",
        routing_log=routing_log,
        task_id="task_1",
        decision_id="dec_1",
        mode="headless",
        policy=policy,
        models_lister=_free_lister,
    )

    assert result["ok"] is True, result["failure"]
    assert result["worker"] == "devin"
    assert result["provider"] == "devin"
    assert result["model"] == MODEL
    assert result["effort"] == "xhigh"
    assert result["models_seen"] == [MODEL]
    assert result["session_id"] == "ses_devin_1"
    assert result["final_message"] == "[team report from ocrun-devin-dv-ok]\ndone: wrote the tests"
    assert result["exit_code"] == 0
    assert result["tokens"]["input"] == 120
    assert result["tokens"]["cache_read"] == 40

    prompt = (Path(result["run_dir"]) / "prompt.md").read_text(encoding="utf-8")
    assert "You are a Devin worker started by hx" in prompt
    assert "write the tests" in prompt

    entry = json.loads(routing_log.read_text(encoding="utf-8").strip().splitlines()[-1])
    assert entry["kind"] == "outcome"
    assert entry["worker"] == "devin"
    assert entry["provider"] == "devin"
    assert entry["model"] == MODEL
    assert entry["ok"] is True
    assert entry["task_id"] == "task_1"
    assert entry["decision_id"] == "dec_1"
    assert entry["models_seen"] == [MODEL]


def test_one_off_prompt_names_denials_from_current_config(
    devin_run: tuple[dict, list], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    policy, _ = devin_run
    devin_config = Path(policy["devin"]["worker_config"])
    monkeypatch.setattr(devin_mod, "list_models", _free_lister)

    def run_prompt(title: str) -> str:
        result = ocrun.run(
            "do the work", MODEL, cwd=tmp_path, title=title, mode="headless",
            worker="devin", policy=policy,
        )
        assert result["ok"] is True, result["failure"]
        return (Path(result["run_dir"]) / "prompt.md").read_text(encoding="utf-8")

    devin_config.write_text(json.dumps({"permissions": {
        "allow": ["read", "grep", "glob", "edit", "exec"],
        "deny": ["Exec(first-blocked-command)"],
    }}), encoding="utf-8")
    first = run_prompt("denials-first")
    first_line = next(line for line in first.splitlines() if line.startswith("Denied for this one-off run:"))
    assert "`webfetch`" in first_line
    assert "`first-blocked-command`" in first_line

    devin_config.write_text(json.dumps({"permissions": {
        "allow": ["read", "grep", "glob", "edit", "exec", "webfetch"],
        "deny": ["Exec(second-blocked-command)"],
    }}), encoding="utf-8")
    second = run_prompt("denials-second")
    second_line = next(line for line in second.splitlines() if line.startswith("Denied for this one-off run:"))
    assert "`webfetch`" not in second_line
    assert "`second-blocked-command`" in second_line
    assert "`first-blocked-command`" not in second_line


def test_devin_preflight_refusal_never_executes(devin_run: tuple[dict, list], tmp_path: Path) -> None:
    policy, calls = devin_run
    result = ocrun.run_devin(
        "say hi",
        "claude-opus-5-5",
        cwd=tmp_path,
        timeout=5.0,
        title="dv-refused",
        mode="headless",
        policy=policy,
        models_lister=_free_lister,
    )
    assert result["ok"] is False
    assert result["failure"]["kind"] == "policy"
    assert "allowed_models" in result["failure"]["reason"]
    assert calls == []


def test_devin_busy_slot_refusal(devin_run: tuple[dict, list], tmp_path: Path) -> None:
    policy, calls = devin_run
    slot = devin_mod.acquire_slot(1, 600.0, devin_mod.new_slot_info(tmp_path, "other-run", MODEL))
    assert slot is not None
    try:
        result = ocrun.run_devin(
            "say hi",
            MODEL,
            cwd=tmp_path,
            timeout=5.0,
            title="dv-busy",
            mode="headless",
            policy=policy,
            models_lister=_free_lister,
        )
    finally:
        devin_mod.release_slot(slot)
    assert result["ok"] is False
    assert result["failure"]["kind"] == "busy"
    assert calls == []


def test_devin_scrubs_inherited_env(
    devin_run: tuple[dict, list], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    policy, calls = devin_run
    monkeypatch.setenv("DEVIN_MODEL", "swe-2-1-max")
    monkeypatch.setenv("DEVIN_PERMISSION_MODE", "yolo")
    monkeypatch.setenv("HC_TERMINAL_ID", "t2x")
    monkeypatch.setenv("HERDR_PANE_ID", "lead-pane")
    result = ocrun.run_devin(
        "say hi",
        MODEL,
        cwd=tmp_path,
        timeout=5.0,
        title="dv-env",
        mode="headless",
        policy=policy,
        models_lister=_free_lister,
    )
    assert result["ok"] is True, result["failure"]
    env = calls[0]["env"]
    assert env is not None
    for key in devin_mod.SCRUBBED_ENV:
        assert key not in env
    assert "HC_TERMINAL_ID" not in env
    assert "HERDR_PANE_ID" not in env
    assert env["HX_OCRUN_SENDER"] == result["sender"]
    assert result["model"] == MODEL


def test_devin_command_shape(devin_run: tuple[dict, list], tmp_path: Path) -> None:
    policy, calls = devin_run
    result = ocrun.run_devin(
        "say hi",
        MODEL,
        cwd=tmp_path,
        timeout=5.0,
        title="dv-cmd",
        mode="headless",
        policy=policy,
        models_lister=_free_lister,
    )
    assert result["ok"] is True, result["failure"]
    cmd = calls[0]["cmd"]
    assert cmd[0].endswith("devin.exe")
    assert "-p" in cmd
    assert cmd[cmd.index("--model") + 1] == MODEL
    assert cmd[cmd.index("--permission-mode") + 1] == "accept-edits"
    config = Path(cmd[cmd.index("--config") + 1])
    assert config.parent == Path(result["run_dir"])
    assert config.name == devin_mod.CONFIG_FILE
    export = Path(cmd[cmd.index("--export") + 1])
    assert export.parent == Path(result["run_dir"])
    assert "--cloud" not in cmd


def test_write_devin_run_script_scrubs_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for key in devin_mod.SCRUBBED_ENV:
        monkeypatch.setenv(key, "x")
    monkeypatch.setenv("GH_TOKEN", "secret")
    monkeypatch.setenv("QUESTLOG_TOKEN_OPENCODE", "kept")
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    files = {"pid": run_dir / "pid.txt"}
    script = ocrun.write_devin_run_script(
        run_dir,
        ["devin", "-p", "--export", str(run_dir / "export.json")],
        "dv-visible",
        tmp_path,
        "banner",
        files,
    )
    text = script.read_text(encoding="utf-8-sig")
    for key in devin_mod.SCRUBBED_ENV:
        assert f"Remove-Item 'Env:{key}'" in text
    assert "Remove-Item 'Env:GH_TOKEN'" in text
    assert "QUESTLOG_TOKEN_OPENCODE" not in text
    assert "-ErrorAction Stop" in text
    assert script.read_bytes().startswith(codecs.BOM_UTF8)
    assert "done.json" in text
    assert "HX-DONE" in text


def test_wait_devin_visible_done_returns_finished(tmp_path: Path) -> None:
    done = tmp_path / "done.json"
    done.write_text('{"exit_code": 0}', encoding="utf-8")
    assert ocrun._wait_devin_visible(done, tmp_path / "pid.txt", 1.0) == (True, False, True)


def test_devin_unconfirmed_kill_keeps_slot_and_is_not_retry_safe(
    devin_run: tuple[dict, list], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A timed-out run whose kill was not confirmed may still be working:
    its slot stays held until expiry and the result is marked retry_safe False."""
    policy, calls = devin_run

    def fake_execute(cmd, cwd, timeout, env=None):
        calls.append({"cmd": list(cmd), "cwd": cwd, "env": env})
        return None, "", "", True, False

    monkeypatch.setattr(ocrun, "execute", fake_execute)
    result = ocrun.run_devin(
        "say hi",
        MODEL,
        cwd=tmp_path,
        timeout=5.0,
        title="dv-timeout",
        mode="headless",
        policy=policy,
        models_lister=_free_lister,
    )
    assert result["ok"] is False
    assert result["failure"] == {"kind": "tool", "reason": "termination-unconfirmed"}
    assert result["retry_safe"] is False
    held = list(devin_mod.slots_dir().glob("slot-*.json"))
    assert len(held) == 1
    assert len(devin_mod.active_slots()) == 1


def test_devin_finished_run_releases_slot(devin_run: tuple[dict, list], tmp_path: Path) -> None:
    policy, _ = devin_run
    result = ocrun.run_devin(
        "say hi",
        MODEL,
        cwd=tmp_path,
        timeout=5.0,
        title="dv-release",
        mode="headless",
        policy=policy,
        models_lister=_free_lister,
    )
    assert result["ok"] is True, result["failure"]
    assert devin_mod.active_slots() == []
    assert list(devin_mod.slots_dir().glob("slot-*.json")) == []


def test_devin_changed_files_excludes_preexisting_dirt(
    devin_run: tuple[dict, list], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """changed_files is the worker's footprint: files already dirty before
    the run are reported in dirty_before, not attributed to the run."""
    policy, calls = devin_run
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True, capture_output=True)
    (repo / "pre-existing.txt").write_text("dirty before the run", encoding="utf-8")

    def fake_execute(cmd, cwd, timeout, env=None):
        calls.append({"cmd": list(cmd), "cwd": cwd, "env": env})
        model = cmd[cmd.index("--model") + 1]
        export = Path(cmd[cmd.index("--export") + 1])
        export.write_text(json.dumps(_export_doc(model)), encoding="utf-8")
        (cwd / "created-by-worker.txt").write_text("new", encoding="utf-8")
        return 0, "", "", False, True

    monkeypatch.setattr(ocrun, "execute", fake_execute)
    result = ocrun.run_devin(
        "say hi",
        MODEL,
        cwd=repo,
        timeout=5.0,
        title="dv-files",
        mode="headless",
        policy=policy,
        models_lister=_free_lister,
    )
    assert result["ok"] is True, result["failure"]
    assert "pre-existing.txt" in result["dirty_before"]
    assert result["changed_files"] == ["created-by-worker.txt"]


def test_devin_changed_files_includes_touched_preexisting_dirt(
    devin_run: tuple[dict, list], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression, 2026-10-31 live run: a worker that edited files which were
    already untracked reported changed_files == []."""
    policy, calls = devin_run
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True, capture_output=True)
    (repo / "untouched.txt").write_text("dirty before", encoding="utf-8")
    (repo / "edited.txt").write_text("dirty before", encoding="utf-8")

    def fake_execute(cmd, cwd, timeout, env=None):
        calls.append({"cmd": list(cmd), "cwd": cwd, "env": env})
        export = Path(cmd[cmd.index("--export") + 1])
        export.write_text(json.dumps(_export_doc(cmd[cmd.index("--model") + 1])), encoding="utf-8")
        (cwd / "edited.txt").write_text("dirty before, then edited by the worker", encoding="utf-8")
        return 0, "", "", False, True

    monkeypatch.setattr(ocrun, "execute", fake_execute)
    result = ocrun.run_devin(
        "say hi", MODEL, cwd=repo, timeout=5.0, title="dv-touched", mode="headless", policy=policy,
        models_lister=_free_lister,
    )
    assert result["ok"] is True, result["failure"]
    assert result["changed_files"] == ["edited.txt"]


def test_devin_final_message_file_holds_full_text(
    devin_run: tuple[dict, list], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """result["final_message"] is a 4000-char preview; final.md is complete."""
    policy, calls = devin_run
    message = "full answer " * 500

    def fake_execute(cmd, cwd, timeout, env=None):
        calls.append({"cmd": list(cmd), "cwd": cwd, "env": env})
        model = cmd[cmd.index("--model") + 1]
        doc = _export_doc(model)
        doc["steps"][-1]["message"] = message
        Path(cmd[cmd.index("--export") + 1]).write_text(json.dumps(doc), encoding="utf-8")
        return 0, "", "", False, True

    monkeypatch.setattr(ocrun, "execute", fake_execute)
    result = ocrun.run_devin(
        "say hi",
        MODEL,
        cwd=tmp_path,
        timeout=5.0,
        title="dv-final",
        mode="headless",
        policy=policy,
        models_lister=_free_lister,
    )
    assert result["ok"] is True, result["failure"]
    assert len(result["final_message"]) == 4000
    final_file = Path(result["final_message_file"])
    assert final_file.exists()
    assert final_file.read_text(encoding="utf-8") == "[team report from ocrun-devin-dv-final]\n" + message.strip()


def test_devin_headless_watches_its_export_file_as_activity(
    devin_run: tuple[dict, list], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    policy, _ = devin_run
    seen: dict = {}

    def fake_execute(cmd, cwd, timeout, env=None, activity=None, stop_state=None):
        seen["extra_files"] = tuple(getattr(activity, "extra_files", ()))
        seen["export"] = Path(cmd[cmd.index("--export") + 1])
        model = cmd[cmd.index("--model") + 1]
        seen["export"].write_text(json.dumps(_export_doc(model)), encoding="utf-8")
        return 0, "", "", False, True

    monkeypatch.setattr(ocrun, "execute", fake_execute)
    result = ocrun.run_devin(
        "review only",
        MODEL,
        cwd=tmp_path,
        timeout=None,
        title="dv-export",
        mode="headless",
        policy=policy,
        models_lister=_free_lister,
    )
    assert result["ok"] is True, result["failure"]
    assert seen["export"] in seen["extra_files"]


def test_devin_run_renews_slot_while_active(
    devin_run: tuple[dict, list], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    policy, _ = devin_run
    policy = {**policy, "ocrun": {"idle_timeout_s": 0.3, "max_runtime_s": 10.0}}
    monkeypatch.setattr(devin_mod, "SLOT_GRACE_S", 0.2)
    observed: list[dict] = []

    def fake_execute(cmd, cwd, timeout, env=None, activity=None, stop_state=None):
        slots = list(devin_mod.slots_dir().glob("slot-*.json"))
        assert len(slots) == 1
        payload = json.loads(slots[0].read_text(encoding="utf-8"))
        before = datetime.datetime.fromisoformat(payload["expires_at"])
        taken = datetime.datetime.fromisoformat(payload["taken_at"])
        assert (before - taken).total_seconds() == pytest.approx(0.5, abs=0.05)
        for _ in range(8):
            time.sleep(0.05)
            if activity is not None and activity.on_tick is not None:
                activity.on_tick()
        payload_after = json.loads(slots[0].read_text(encoding="utf-8"))
        after = datetime.datetime.fromisoformat(payload_after["expires_at"])
        observed.append({"before": before, "after": after})
        model = cmd[cmd.index("--model") + 1]
        Path(cmd[cmd.index("--export") + 1]).write_text(json.dumps(_export_doc(model)), encoding="utf-8")
        return 0, "", "", False, True

    monkeypatch.setattr(ocrun, "execute", fake_execute)
    result = ocrun.run_devin(
        "keep working",
        MODEL,
        cwd=tmp_path,
        timeout=None,
        title="dv-renew",
        mode="headless",
        policy=policy,
        models_lister=_free_lister,
    )
    assert result["ok"] is True, result["failure"]
    assert observed[0]["after"] > observed[0]["before"]
    assert devin_mod.active_slots() == []


def test_devin_same_title_gets_distinct_run_dirs(devin_run: tuple[dict, list], tmp_path: Path) -> None:
    policy, _ = devin_run
    run_kw = dict(
        cwd=tmp_path,
        timeout=5.0,
        title="dv-dup",
        mode="headless",
        policy=policy,
        models_lister=_free_lister,
    )
    first = ocrun.run_devin("first prompt", MODEL, **run_kw)
    second = ocrun.run_devin("second prompt", MODEL, **run_kw)
    assert first["ok"] is True and second["ok"] is True
    assert first["run_dir"] != second["run_dir"]
    assert Path(first["run_dir"]).name == "dv-dup"
    assert Path(second["run_dir"]).name == "dv-dup-2"


def test_devin_holds_a_local_run_when_its_peak_would_cross_ram_floor(devin_run, monkeypatch, tmp_path):
    policy, calls = devin_run
    policy["devin"]["local_stage_peak_gb"] = 0.5
    monkeypatch.setattr("hx.usage.free_memory_gb", lambda: 1.69)
    result = ocrun.run_devin("probe", MODEL, tmp_path, policy=policy, models_lister=_free_lister)
    assert result["failure"]["kind"] == "busy"
    assert "1.20 GiB" in result["failure"]["reason"]
    assert calls == []


@pytest.mark.parametrize("free_gib", [1.700000001, 3.0])
def test_devin_accepts_stage_that_preserves_ram_floor(devin_run, monkeypatch, tmp_path, free_gib):
    policy, calls = devin_run
    policy["devin"]["local_stage_peak_gb"] = 0.5
    monkeypatch.setattr("hx.usage.free_memory_gb", lambda: free_gib)
    result = ocrun.run_devin("probe", MODEL, tmp_path, policy=policy, models_lister=_free_lister)
    assert result["ok"]
    assert len(calls) == 1


def test_devin_reserves_ram_for_another_local_launch(devin_run, monkeypatch, tmp_path):
    policy, calls = devin_run
    policy["devin"].update(max_concurrent=2, local_stage_peak_gb=0.5)
    first = {**devin_mod.new_slot_info(tmp_path, "first", MODEL), "stage_peak_gb": 0.5}
    assert devin_mod.acquire_slot(2, 60, first)
    monkeypatch.setattr("hx.usage.free_memory_gb", lambda: 2.1)
    result = ocrun.run_devin("probe", MODEL, tmp_path, policy=policy, models_lister=_free_lister)
    assert result["failure"]["kind"] == "busy"
    assert "0.50 GiB reserved" in result["failure"]["reason"]
    assert calls == []


def test_ocrun_admits_local_devin_at_three_gib_with_both_free_cloud_panes(
        devin_run, monkeypatch, tmp_path):
    from hx import host, usage

    policy, calls = devin_run
    policy["devin"].update(max_concurrent=2, local_stage_peak_gb=0.5)
    slots = []
    agents = []
    for role, terminal, slot in (("cloud1", "t83", "DEVIN-CLOUD-02"), ("cloud2", "t84", "DEVIN-CLOUD-01")):
        session = f"synthetic-{role}"
        slots.append({"slot": slot, "status": "attached", "billing_mode": "free",
                      "holder_name": f"dev-{role}", "holder_terminal": terminal, "session_id": session})
        agents.append(host.hc_member({
            "address": terminal,
            "labels": {"team": "dev", "role": role},
            "status": {"app": "devin", "state": "idle"},
            "foreground": {"name": "devin.exe", "argv": ["devin.exe", "--cloud", "-r", session]},
        }))
    registry = tmp_path / "devin-cloud-workers.json"
    registry.write_text(json.dumps({"slots": slots}), encoding="utf-8")
    monkeypatch.setenv("HX_DEVIN_CLOUD_WORKERS", str(registry))
    monkeypatch.setattr(usage, "live_members", lambda: agents)
    monkeypatch.setattr(usage, "load_policy", lambda: policy)
    monkeypatch.setattr(devin_mod, "list_models", _free_lister)
    assert ocrun.main(["--worker", "devin", "--headless", "--model", MODEL,
                       "--cwd", str(tmp_path), "Admission canary."]) == 0
    assert len(calls) == 1
    assert "--cloud" not in calls[0]["cmd"]
