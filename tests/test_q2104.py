"""Q-2104 synthetic cloud-finish event ownership and replay seam checks."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from hx import handoff_check, host


def _member(name: str, address: str, turn: int, *, status: str = "idle", created_ms: int = 1) -> host.Member:
    team, role = host._split_name(name)
    return host.Member(
        name=name, team=team, role=role, kind="devin" if role.startswith("cloud") else "codex",
        status=status, cwd="/repo", address=address, session_id=f"ses-{name}",
        session_reason=None, focused=None, turn=turn, created_ms=created_ms,
    )


class FakeHost:
    def __init__(self, *members: host.Member):
        self.members = {member["name"]: member for member in members}

    def info(self, name: str) -> host.Member:
        return self.members[name]


def _cloud_check() -> dict:
    return {
        "child": "dev-cloud2",
        "child_address": "t84",
        "child_created_ms": 22,
        "child_turn": 7,
        "recipient": "dev-sol2",
        "sender": "dev-sol2",
        "source": "cloud finish",
        "sent_at": 100.0,
        "flag_to": "lead",
        "parent_at_dispatch": {
            "status": "idle", "address": "t80", "created_ms": 11, "turn": 4,
        },
    }


def _run_repeated_completion(
    path: Path,
    check: dict,
    detected: FakeHost,
    notification: tuple[str, str | None],
) -> tuple[list[tuple[str, str]], Path]:
    now = 100.0

    def clock() -> float:
        return now

    def sleep(_seconds: float) -> None:
        nonlocal now
        now += 61.0

    alerts: list[tuple[str, str]] = []

    def notify(target: str, message: str, claim_enter) -> tuple[str, str | None]:
        alerts.append((target, message))
        return notification

    for _ in range(2):
        handoff_check.observe_cloud_finish(
            path, check, detected=detected, clock=clock, sleep=sleep, notify=notify,
        )
    return alerts, path.parent / "handoff-checks" / path.name


@pytest.mark.parametrize("receipt_state", ["accepted", "uncertain"])
def test_repeated_cloud_finish_event_notifies_once_for_accepted_or_uncertain_receipt(
    tmp_path: Path, receipt_state: str,
):
    child = _member("dev-cloud2", "t84", 8, created_ms=22)
    parent = _member("dev-sol2", "t80", 4, created_ms=11)
    detected = FakeHost(child, parent)
    path = tmp_path / ("a" * 32 + ".json")
    path.write_text(json.dumps({
        "id": "a" * 32, "sender": "dev-sol2", "target": "dev-cloud2",
        "body": "finished cloud turn", "state": receipt_state,
    }), encoding="utf-8")

    alerts, observation = _run_repeated_completion(
        path, _cloud_check(), detected, ("uncertain", "enter could not be proven"),
    )

    assert len(alerts) == 1
    receipt = json.loads(observation.read_text(encoding="utf-8"))
    assert receipt["outcome"] == "flagged"
    assert receipt["notification"] == "uncertain"
    assert receipt["notification_reason"] == "enter could not be proven"
    assert receipt["child"] == "dev-cloud2"
    assert receipt["child_turn"] == 7
    assert receipt["recipient"] == "dev-sol2"
    assert receipt["turn"] == 4
    assert json.loads(path.read_text(encoding="utf-8"))["state"] == receipt_state


@pytest.mark.parametrize("mutation", ["wrong-address", "wrong-created-ms", "same-turn"])
def test_cloud_finish_event_refuses_the_wrong_child_seat_or_turn(tmp_path: Path, mutation: str):
    turn = 7 if mutation == "same-turn" else 8
    address = "t99" if mutation == "wrong-address" else "t84"
    created_ms = 23 if mutation == "wrong-created-ms" else 22
    child = _member("dev-cloud2", address, turn, created_ms=created_ms)
    parent = _member("dev-sol2", "t80", 4, created_ms=11)
    detected = FakeHost(child, parent)
    now = 100.0

    def clock() -> float:
        return now

    def sleep(_seconds: float) -> None:
        nonlocal now
        now += 4000.0

    alerts = []
    handoff_check.observe_cloud_finish(
        tmp_path / ("b" * 32 + ".json"), _cloud_check(), detected=detected,
        clock=clock, sleep=sleep,
        notify=lambda target, message, claim_enter: alerts.append((target, message)) or ("uncertain", None),
    )

    assert alerts == []
    assert not (tmp_path / "handoff-checks").exists()


@pytest.mark.parametrize("mutation", ["exact", "wrong-address", "wrong-created-ms"])
def test_finished_turn_ownership_requires_the_exact_parent_seat(tmp_path: Path, mutation: str):
    child = _member("dev-cloud2", "t84", 8, created_ms=22)
    address = "t99" if mutation == "wrong-address" else "t80"
    created_ms = 12 if mutation == "wrong-created-ms" else 11
    parent = _member("dev-sol2", address, 5, created_ms=created_ms)
    detected = FakeHost(child, parent)
    path = tmp_path / ("c" * 32 + ".json")
    now = 100.0

    def clock() -> float:
        return now

    def sleep(_seconds: float) -> None:
        nonlocal now
        now += 61.0

    alerts = []
    handoff_check.observe_cloud_finish(
        path, _cloud_check(), detected=detected, clock=clock, sleep=sleep,
        notify=lambda target, message, claim_enter: alerts.append((target, message)) or ("uncertain", None),
    )

    receipt = json.loads((path.parent / "handoff-checks" / path.name).read_text(encoding="utf-8"))
    if mutation == "exact":
        assert receipt["outcome"] == "started"
        assert alerts == []
        assert "notification" not in receipt
    else:
        assert receipt["outcome"] == "flagged"
        assert len(alerts) == 1
        assert receipt["notification"] == "uncertain"


def test_a_long_cloud_unit_is_watched_without_flooding_the_laptop(tmp_path: Path):
    """Each look starts several programs; two per second-pair for an hour filled the processor (26 Dec)."""
    child = _member("dev-cloud2", "t84", 7, created_ms=22)
    child["status"] = "working"
    parent = _member("dev-sol2", "t80", 4, created_ms=11)

    class Counting(FakeHost):
        looks = 0

        def info(self, name):
            Counting.looks += 1
            return super().info(name)

    now = 100.0

    def sleep(seconds: float) -> None:
        nonlocal now
        now += seconds

    handoff_check.observe_cloud_finish(
        tmp_path / ("d" * 32 + ".json"), _cloud_check(), detected=Counting(child, parent),
        clock=lambda: now, sleep=sleep, notify=lambda *args, **kwargs: ("uncertain", None),
    )
    assert now >= 3600
    assert 2 < Counting.looks <= 2 * 3600 / 10 + 2


_AGENTS = {"result": {"agents": [
    {"name": "dev-claude", "pane_id": "w8:p1", "agent_status": "idle"},
    {"name": "dev-codex", "pane_id": "w8:p2", "agent_status": "idle"},
]}}


@pytest.fixture
def durable_host(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[list[str]]:
    calls: list[list[str]] = []
    monkeypatch.setenv("HERDR_ENV", "1")
    monkeypatch.setenv("HERDR_PANE_ID", "w8:p2")
    monkeypatch.setenv("HX_PROJECT_ROOT", str(tmp_path))
    monkeypatch.setattr(host.HerdrHost, "all_members", lambda self: [host.member(a) for a in _AGENTS["result"]["agents"]])
    class Done:
        returncode = 0
        stdout = '{"result":{"type":"agent_prompted","agent":{"agent_status":"working","turn":1}}}'
        stderr = ""

    monkeypatch.setattr(host.subprocess, "run", lambda argv, **_: calls.append(argv) or Done())
    return calls


@pytest.mark.parametrize("receipt_state", ["accepted", "uncertain"])
def test_repeated_completion_delivery_id_never_replays_terminal_receipt(
    durable_host: list[list[str]], monkeypatch: pytest.MonkeyPatch, tmp_path: Path, receipt_state: str,
):
    from hx import say, usage

    monkeypatch.setattr(usage, "load_policy", lambda: {"lead_role": "claude"})
    delivery_id = "d" * 32
    message = "[muse] repeated completion fixture"

    assert say.say("claude", message, delivery_id=delivery_id) == 0
    assert sum(1 for call in durable_host if call[:3] == ["herdr", "agent", "prompt"]) == 1
    record_path = tmp_path / ".hx" / "outbox" / "dev__codex" / f"{delivery_id}.json"
    say._write_state(record_path, receipt_state, note="synthetic terminal receipt boundary")

    assert say.say("claude", message, delivery_id=delivery_id) == 1

    assert sum(1 for call in durable_host if call[:3] == ["herdr", "agent", "prompt"]) == 1
    assert json.loads(record_path.read_text(encoding="utf-8"))["state"] == receipt_state
