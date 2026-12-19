from __future__ import annotations

import json
import math
from pathlib import Path

import pytest

from hx import devin, ocrun
from hx import usage
from tests.test_ocrun import SUCCESS_STREAM, _fake_execute


def policy() -> dict:
    return {
        "ocrun": {"require_idle_pane_check": False},
        "devin": {"local_stage_peak_gb": 0.5},
    }


def memory_reader(monkeypatch: pytest.MonkeyPatch, value):
    calls = {"count": 0}

    def read():
        calls["count"] += 1
        return value() if callable(value) else value

    monkeypatch.setattr(usage, "free_memory_gb", read)
    return calls


def no_shared_reservations(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(devin, "active_slots", lambda **kwargs: [])


def test_two_gib_free_with_existing_stage_reservation_refuses_before_headless_launch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cwd = tmp_path / "repo"
    cwd.mkdir()
    routing_log = tmp_path / "routing.jsonl"
    memory = memory_reader(monkeypatch, 2.0)
    monkeypatch.setattr(devin, "active_slots", lambda **kwargs: [{"stage_peak_gb": 0.5}])
    monkeypatch.setattr(ocrun, "execute", lambda *a, **k: pytest.fail("heavy worker spawned"))

    result = ocrun.run(
        "fix it", "qwen3.8-flash", cwd=cwd, routing_log=routing_log,
        policy=policy(), mode="headless", worker="opencode",
    )

    assert result["ok"] is False
    assert result["failure"]["kind"] == "memory"
    assert "1.2 GiB" in result["failure"]["reason"]
    assert "free RAM" in result["failure"]["reason"]
    assert "run_dir" not in result
    assert memory["count"] == 1
    assert not (cwd / ".hx" / "runs").exists()
    entries = [json.loads(line) for line in routing_log.read_text(encoding="utf-8").splitlines()]
    assert entries[-1]["failure"]["kind"] == "memory"
    assert entries[-1]["worker"] == "opencode"


@pytest.mark.parametrize("bad", [None, math.nan, math.inf, -math.inf, -0.1, 0.0, "unreadable"])
def test_unknown_or_invalid_memory_reading_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bad
) -> None:
    cwd = tmp_path / "repo"
    cwd.mkdir()
    memory_reader(monkeypatch, bad)
    no_shared_reservations(monkeypatch)
    monkeypatch.setattr(ocrun, "execute", lambda *a, **k: pytest.fail("heavy worker spawned"))

    result = ocrun.run("fix it", "qwen3.8-flash", cwd=cwd, policy=policy(), routing_log=tmp_path / "routing.jsonl")

    assert result["ok"] is False
    assert result["failure"]["kind"] == "memory"
    assert "unavailable" in result["failure"]["reason"] or "invalid" in result["failure"]["reason"]


EXACT_STAGE_BOUNDARY_GIB = (1_288_490_189 + (1024 ** 3 // 2)) / (1024 ** 3)


@pytest.mark.parametrize(
    ("free_gib", "allowed"),
    [
        (EXACT_STAGE_BOUNDARY_GIB - 1e-12, False),
        (1.7, False),
        (EXACT_STAGE_BOUNDARY_GIB, True),
        (EXACT_STAGE_BOUNDARY_GIB + 1e-12, True),
    ],
)
def test_exact_unrounded_ram_boundary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, free_gib: float, allowed: bool
) -> None:
    cwd = tmp_path / "repo"
    cwd.mkdir()
    memory_reader(monkeypatch, free_gib)
    no_shared_reservations(monkeypatch)
    launches = {"count": 0}

    def fake_execute(cmd, cwd, timeout, env=None, **kwargs):
        launches["count"] += 1
        return _fake_execute(SUCCESS_STREAM, 0)(cmd, cwd, timeout, env=env)

    monkeypatch.setattr(ocrun, "execute", fake_execute)
    result = ocrun.run("fix it", "qwen3.8-flash", cwd=cwd, policy=policy(), routing_log=tmp_path / "routing.jsonl")

    assert launches["count"] == (1 if allowed else 0)
    assert result["ok"] is allowed
    if not allowed:
        assert result["failure"]["kind"] == "memory"


@pytest.mark.parametrize(
    ("worker", "mode"),
    [("opencode", "headless"), ("opencode", "visible"), ("codex", "visible"), ("devin", "headless"), ("devin", "visible")],
)
def test_low_memory_refuses_every_supported_local_worker_and_mode_before_launch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, worker: str, mode: str
) -> None:
    cwd = tmp_path / "repo"
    cwd.mkdir()
    memory_reader(monkeypatch, 1.0)
    no_shared_reservations(monkeypatch)
    monkeypatch.setattr(ocrun, "execute", lambda *a, **k: pytest.fail("headless worker spawned"))
    monkeypatch.setattr(ocrun, "launch_visible", lambda script: pytest.fail("visible worker spawned"))
    monkeypatch.setattr(ocrun, "run_devin", lambda *a, **k: pytest.fail("devin worker entered"))

    result = ocrun.run(
        "fix it", "qwen3.8-flash", cwd=cwd, policy=policy(), mode=mode, worker=worker,
        routing_log=tmp_path / "routing.jsonl",
    )

    assert result["ok"] is False
    assert result["failure"]["kind"] == "memory"
    assert result["mode"] == mode
    assert result["worker"] == worker
    assert not (cwd / ".hx" / "runs").exists()


def test_cloud_route_is_not_charged_local_heavy_ram(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cwd = tmp_path / "repo"
    cwd.mkdir()
    memory_reader(monkeypatch, 0.0)
    no_shared_reservations(monkeypatch)
    called = {"count": 0}

    def fake_cloud(*args, **kwargs):
        called["count"] += 1
        return {"ok": True, "failure": None, "mode": "cloud", "worker": "devin"}

    monkeypatch.setattr(ocrun, "run_devin_cloud", fake_cloud)
    result = ocrun.run(
        "fix it", "swe-2-1-xhigh", cwd=cwd, policy=policy(), worker="devin", cloud=True,
        repo="example/repo", routing_log=tmp_path / "routing.jsonl",
    )

    assert result["ok"] is True
    assert called["count"] == 1


def test_memory_refusal_cli_is_nonzero_and_writes_result_and_routing_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    cwd = tmp_path / "repo"
    cwd.mkdir()
    result_path = tmp_path / "result.json"
    routing_log = tmp_path / "routing.jsonl"
    monkeypatch.setenv("HX_ROUTING_LOG", str(routing_log))
    memory_reader(monkeypatch, 1.0)
    no_shared_reservations(monkeypatch)
    monkeypatch.setattr("hx.usage.load_policy", policy)
    monkeypatch.setattr(ocrun, "execute", lambda *a, **k: pytest.fail("heavy worker spawned"))

    code = ocrun.main([
        "fix it", "--model", "qwen3.8-flash", "--cwd", str(cwd),
        "--headless", "--result-file", str(result_path),
    ])

    captured = capsys.readouterr()
    assert code != 0
    payload = json.loads(result_path.read_text(encoding="utf-8"))
    assert payload["failure"]["kind"] == "memory"
    assert json.loads(captured.out) == payload
    assert "ocrun failed (memory):" in captured.err
    entries = [json.loads(line) for line in routing_log.read_text(encoding="utf-8").splitlines()]
    assert entries[-1]["failure"]["kind"] == "memory"


def test_direct_visible_entry_also_refuses_before_files_or_launch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cwd = tmp_path / "repo"
    cwd.mkdir()
    memory_reader(monkeypatch, 1.0)
    no_shared_reservations(monkeypatch)
    monkeypatch.setattr(ocrun, "launch_visible", lambda script: pytest.fail("visible worker spawned"))

    result = ocrun.run_visible({
        "prompt": "fix it", "model": "qwen3.8-flash", "cwd": cwd,
        "worker": "opencode", "policy": policy(), "routing_log": tmp_path / "routing.jsonl",
    })

    assert result["ok"] is False
    assert result["failure"]["kind"] == "memory"
    assert not (cwd / ".hx").exists()

@pytest.mark.parametrize("reader", ["memory", "reservations"])
def test_reader_exception_is_sanitized_memory_refusal(tmp_path, monkeypatch, reader):
    cwd = tmp_path / "repo"
    cwd.mkdir()
    def fail(**kwargs):
        raise OSError("synthetic-private-diagnostic")
    memory_reader(monkeypatch, fail if reader == "memory" else 3.0)
    monkeypatch.setattr(devin, "active_slots", fail if reader == "reservations" else lambda **kwargs: [])
    monkeypatch.setattr(ocrun, "execute", lambda *a, **k: pytest.fail("heavy worker spawned"))
    routing_log = tmp_path / "routing.jsonl"
    result = ocrun.run("fix it", "qwen3.8-flash", cwd=cwd, policy=policy(), routing_log=routing_log)
    assert result["ok"] is False
    assert result["failure"]["kind"] == "memory"
    assert "synthetic-private-diagnostic" not in result["failure"]["reason"]
    assert "synthetic-private-diagnostic" not in routing_log.read_text(encoding="utf-8")
    assert not (cwd / ".hx" / "runs").exists()


@pytest.mark.parametrize("problem", ["permission", "truncated", "invalid-shape", "invalid-expiry"])
def test_actual_reservation_reader_uncertainty_refuses_heavy_launch(tmp_path, monkeypatch, problem):
    slots = tmp_path / "slots"
    slots.mkdir()
    slot = slots / "slot-1.json"
    slot.write_text(json.dumps({"stage_peak_gb": 0.5, "expires_at": "2099-01-01T00:00:00+00:00"}), encoding="utf-8")
    monkeypatch.setattr(devin, "slots_dir", lambda: slots)
    memory_reader(monkeypatch, 2.0)
    assert ocrun._heavy_memory_failure({})["kind"] == "memory"
    if problem == "permission":
        original = Path.read_text

        def read(path, *args, **kwargs):
            if path == slot:
                raise PermissionError("synthetic-private-reservation")
            return original(path, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", read)
    elif problem == "truncated":
        slot.write_text('{"stage_peak_gb":', encoding="utf-8")
    elif problem == "invalid-shape":
        slot.write_text('[]', encoding="utf-8")
    else:
        slot.write_text('{"expires_at":"invalid"}', encoding="utf-8")
    assert devin.active_slots() == []
    failure = ocrun._heavy_memory_failure({})
    assert failure is not None and failure["kind"] == "memory"
    assert "reservations" in failure["reason"]
    assert "synthetic-private-reservation" not in failure["reason"]
    monkeypatch.setattr(ocrun, "execute", lambda *a, **k: pytest.fail("heavy launch attempted"))
    result = ocrun.run("fix it", "qwen3.8-flash", cwd=tmp_path, policy=policy(), routing_log=tmp_path / "routing.jsonl")
    assert result["failure"]["kind"] == "memory"
    assert "synthetic-private-reservation" not in (tmp_path / "routing.jsonl").read_text(encoding="utf-8")


def test_actual_reservation_reader_missing_and_expired_controls(tmp_path, monkeypatch):
    slots = tmp_path / "missing"
    monkeypatch.setattr(devin, "slots_dir", lambda: slots)
    memory_reader(monkeypatch, 2.0)
    assert ocrun._heavy_memory_failure({}) is None
    slots.mkdir()
    (slots / "slot-1.json").write_text(json.dumps({"stage_peak_gb": 0.5, "expires_at": "2000-01-01T00:00:00+00:00"}), encoding="utf-8")
    assert devin.active_slots() == []
    assert ocrun._heavy_memory_failure({}) is None


def test_reservation_directory_read_failure_is_a_sanitized_memory_refusal(tmp_path, monkeypatch):
    slots = tmp_path / "slots"
    slots.mkdir()
    monkeypatch.setattr(devin, "slots_dir", lambda: slots)
    memory_reader(monkeypatch, 2.0)
    original = Path.iterdir

    def list_directory(path):
        if path == slots:
            raise PermissionError("synthetic-private-directory")
        return original(path)

    monkeypatch.setattr(Path, "iterdir", list_directory)
    failure = ocrun._heavy_memory_failure({})
    assert failure["kind"] == "memory"
    assert "synthetic-private-directory" not in failure["reason"]
