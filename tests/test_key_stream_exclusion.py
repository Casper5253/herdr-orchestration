"""Pane key-stream exclusion: one live reservation per target.

Every path that types keys into a pane — an hx say delivery, a guarded or
quick compaction, an hx reset — admits through one rule checked inside the
leases lock, so two key streams can never reach one pane. Reservations that
cannot prove they are alive expire or release instead of blocking forever.
"""

from __future__ import annotations

import copy
import datetime
import json
from pathlib import Path

import pytest

from hx import context, host, ledger, say, say_replay, usage
from screen_helpers import screen_text


POLICY = {
    "team_prefix": "dev-",
    "lead_role": "lead",
    "say": {"work_ttl_seconds": 86400},
    "context": {
        "pressure_threshold": .75,
        "compact_wait_seconds": 0,
        "verification_timeout_seconds": 0,
    },
}


def _member(name: str, role: str | None = None, kind: str = "opencode",
            status: str = "idle", address: str = "t1", session_id: str | None = None,
            turn: int = 4) -> host.Member:
    team = name.rsplit("-", 1)[0]
    return host.Member(
        name=name, team=team, role=role or name.rsplit("-", 1)[-1], kind=kind,
        status=status, cwd="C:\\repo", address=address,
        session_id=session_id or f"ses-{name}", session_reason=None,
        focused=None, turn=turn)


_EMPTY_COMPOSER = {
    "codex": "› \n\n  gpt-5.2-codex high · 91% context left",
    "devin": "❭ \n" + "─" * 20 + "\nSWE-2 High · accept edits",
    "opencode": "┃  \nBuild · opencode",
}


class FakeHc:
    def __init__(self) -> None:
        self.members = {
            "dev-codex": _member("dev-codex", kind="codex", address="t9"),
            "dev-lead": _member("dev-lead", role="lead", kind="claude", address="t24"),
            "dev-opencode": _member("dev-opencode", address="t13", session_id="ses-target"),
        }
        self.sent: list[tuple[str, str]] = []

    def own(self) -> host.Member:
        return self.members["dev-codex"]

    def team(self, prefix: str) -> dict[str, host.Member]:
        return {m["name"]: m for m in self.members.values() if m["name"].startswith(prefix)}

    def info(self, name: str) -> host.Member:
        return self.members[name]

    def send_checked(self, name: str, text: str, **_: object) -> host.SendResult:
        self.sent.append((name, text))
        self.members[name]["turn"] += 1
        return host.SendResult(started=True, status="idle", turn=4, ended=False, reason=None)

    def send_slash(self, member: host.Member, command: str) -> bool:
        return True

    def read(self, name: str, lines: int = 200) -> str:
        # A live provider pane always renders its composer; each kind's empty form.
        return screen_text(_EMPTY_COMPOSER.get(self.members[name]["kind"], "some output\n>"))

    def press(self, member: host.Member, *keys: str) -> bool:
        return True


@pytest.fixture
def led(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ledger.Ledger:
    monkeypatch.setenv("HX_PROJECT_ROOT", str(tmp_path))
    monkeypatch.setenv("HX_LEDGER_PATH", str(tmp_path / ".hx" / "ledger.json"))
    monkeypatch.setenv("HX_LOCK_PATH", str(tmp_path / ".hx" / "ledger.lock"))
    monkeypatch.setenv("HX_LEASES_PATH", str(tmp_path / "leases.json"))
    monkeypatch.setenv("HX_LEASES_LOCK_PATH", str(tmp_path / "leases.lock"))
    monkeypatch.setenv("HX_CONTEXT_RESETS_PATH", str(tmp_path / "resets.json"))
    return ledger.Ledger(
        repo_root=tmp_path,
        ledger_path=tmp_path / ".hx" / "ledger.json",
        lock_path=tmp_path / ".hx" / "ledger.lock",
        leases_path=tmp_path / "leases.json",
    )


@pytest.fixture(autouse=True)
def _fast_replay_wait(monkeypatch):
    monkeypatch.setattr(say_replay, "_WAIT_SECONDS", 0)


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch, led: ledger.Ledger) -> FakeHc:
    hc = FakeHc()
    monkeypatch.setattr(host, "detect", lambda: hc)
    monkeypatch.setattr(say, "_under_pressure", lambda name: False)
    monkeypatch.setattr(say, "_denied_line_for", lambda destination: "")
    monkeypatch.setattr(usage, "load_policy", lambda: POLICY)
    return hc


@pytest.fixture
def controller(monkeypatch: pytest.MonkeyPatch, led: ledger.Ledger) -> context.Controller:
    c = context.Controller(led, POLICY)
    c.member = _member("dev-opencode", session_id="ses-target")
    c.sample = {"session_id": "ses-target", "utilisation": .7,
                "sampled_at": context._now().isoformat()}
    c.calls: list[tuple[str, str]] = []
    monkeypatch.setattr(context, "agent_info", lambda name: copy.deepcopy(c.member))
    monkeypatch.setattr(context, "telemetry", lambda *args: dict(c.sample))

    def send_slash(member: host.Member, command: str) -> bool:
        c.calls.append((member["name"], command))
        return True

    monkeypatch.setattr(context, "_send_slash", send_slash)
    return c


def _seed_operation(led: ledger.Ledger, agent: str = "dev-opencode",
                    sid: str = "ses-target", *, state: str = "compacting",
                    phase: str = "requested", token: str = "op-1") -> None:
    stamp = (
        datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(seconds=30)
    ).isoformat()
    record = {
        "agent": agent,
        "token": token,
        "session_id": sid,
        "state": state,
        "phase": phase,
        "source": "guarded",
        "requested_at": stamp,
        "reserved_at": stamp,
        "before_utilisation": .9,
        "before_sampled_at": stamp,
    }
    led.mutate_leases(
        lambda leases: leases.setdefault("sessions", {}).__setitem__(sid, record))


def _seed_reset_hold(led: ledger.Ledger, agent: str = "dev-opencode",
                     state: str = "reset-unknown", session_id: str = "ses-target") -> None:
    stamp = (
        datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(seconds=30)
    ).isoformat()
    led.mutate_leases(
        lambda leases: leases.setdefault("sessions", {}).__setitem__(
            f"reset:{agent}",
            {"agent": agent, "state": state, "reset_of": agent,
             "session_id": session_id, "requested_at": stamp}))


# reset:<agent> entries carry no token, so a check that only scans compaction

@pytest.mark.parametrize("reset_state", ["resetting", "reset-unknown"])
def test_quick_compaction_must_refuse_while_reset_unverified(
    controller: context.Controller, reset_state: str
) -> None:
    _seed_reset_hold(controller.ledger, state=reset_state)
    result = controller.compact_quick("dev-opencode")
    assert result["action"] == "keep", (
        f"quick compaction typed {controller.calls} while a {reset_state} reset hold exists")
    assert controller.calls == []


# A reset types /new or /clear on the same pane a compaction verifies or an

def test_reset_must_refuse_during_active_compaction(
    controller: context.Controller
) -> None:
    _seed_operation(controller.ledger)
    with pytest.raises(RuntimeError):
        controller.reset("dev-opencode")
    assert controller.calls == [], (
        f"reset keys {controller.calls} went out while a compaction operation was active")


def test_reset_must_refuse_during_delivery_in_flight(
    controller: context.Controller
) -> None:
    controller.ledger.mutate_leases(
        lambda leases: leases.setdefault("deliveries", {}).__setitem__(
            "dev-opencode",
            {"agent": "dev-opencode", "holder": "record-1", "session_id": "ses-target",
             "acquired_at": context._now().isoformat()}))
    with pytest.raises(RuntimeError):
        controller.reset("dev-opencode")
    assert controller.calls == [], (
        f"reset keys {controller.calls} went out while a delivery was in flight")


# A delivery entry whose stamp cannot be read must count as abandoned:

def test_delivery_without_timestamp_must_not_block_forever(
    fake: FakeHc, led: ledger.Ledger, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(say, "DELIVERY_WAIT_SECONDS", .05)
    led.mutate_leases(
        lambda leases: leases.setdefault("deliveries", {}).__setitem__(
            "dev-opencode", {"agent": "dev-opencode", "holder": "dead"}))
    leases = json.loads(led.leases_path.read_text(encoding="utf-8"))
    far_future = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=1)
    assert ledger.delivery_hold(leases, "dev-opencode", far_future) is None, (
        "a delivery entry without a parseable timestamp is held forever")
    assert say.say("opencode", "brief") == 0


def test_recover_holds_obsolete_op_when_live_session_unknown(
    controller: context.Controller
) -> None:
    _seed_operation(controller.ledger, sid="ses-old")
    controller.member["session_id"] = ""
    controller.sample = {"session_id": "", "utilisation": None, "sampled_at": None}
    result = controller.recover("dev-opencode")
    assert result["action"] == "keep", (
        f"obsolete operation on ses-old was released while live sid is unknown: {result}")


def test_pending_force_reuses_exact_held_reset_record(fake, led):
    from hx.__main__ import main

    _seed_reset_hold(led)
    assert say.say("opencode", "original recovery instructions") == 1
    assert say.say("opencode", "other held work") == 1
    records = say.records_for("dev__codex")
    first = next(record for _, record, _ in records if record["body"] == "original recovery instructions")
    second = next(record for _, record, _ in records if record["body"] == "other held work")
    assert main(["say", "--pending", first["id"], "--force"]) == 0
    assert len(fake.sent) == 1 and "original recovery instructions" in fake.sent[0][1]
    all_records = {record["id"]: record for record in say._all_records("dev__codex")}
    assert all_records[first["id"]]["state"] == "delivered"
    assert all_records[second["id"]]["state"] == "pending"
    assert "reset:dev-opencode" in json.loads(led.leases_path.read_text(encoding="utf-8"))["sessions"]


def test_pending_force_cannot_replay_uncertain_delivery(fake, led):
    from hx.__main__ import main

    _seed_reset_hold(led)
    assert say.say("opencode", "unresolved delivery") == 1
    path, record, _ = say.records_for("dev__codex")[0]
    say._write_state(path, "uncertain")
    assert main(["say", "--pending", record["id"], "--force"]) == 1
    assert fake.sent == []


def test_pending_force_requires_one_exact_id(fake, led):
    from hx.__main__ import main

    _seed_reset_hold(led)
    assert say.say("opencode", "held work") == 1
    assert main(["say", "--pending", "--force"]) == 1
    assert fake.sent == []
