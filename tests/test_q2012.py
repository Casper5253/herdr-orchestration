"""Q-2012: dead compact-unknown leases release only for proven seat replacement."""

from __future__ import annotations

import copy
import datetime as dt
from pathlib import Path

import pytest

from hx import context, host, ledger


FIXED_NOW = dt.datetime(2026, 12, 18, 12, 0, tzinfo=dt.timezone.utc)
LEASE_STAMP = "2026-12-17T05:01:00+00:00"
SEAT_CREATED_MS = 1_797_480_000_000
POLICY = {
    "team_prefix": "dev-",
    "lead_role": "lead",
    "context": {"verification_timeout_seconds": 0, "compact_wait_seconds": 0},
}


def member(
    name: str = "dev-opencode",
    *,
    team: str = "dev",
    role: str = "opencode",
    kind: str = "opencode",
    address: str = "t13",
    created_ms: int = SEAT_CREATED_MS,
    session_id: str | None = "ses-B",
    session_reason: str | None = "v2 binding",
    status: str = "idle",
) -> host.Member:
    return host.Member(
        name=name, team=team, role=role, kind=kind, status=status, cwd="/repo",
        address=address, session_id=session_id, session_reason=session_reason,
        focused=None, turn=7, created_ms=created_ms, pid=777,
    )


class FakeHost:
    def __init__(self, current: host.Member):
        self.current = copy.deepcopy(current)
        self.members = [copy.deepcopy(current)]
        self.info_error: Exception | None = None
        self.roster_error: Exception | None = None
        self.sent: list[tuple[str, str]] = []
        self.keys: list[tuple[str, str]] = []

    def own(self):
        return copy.deepcopy(self.current)

    def all_members(self):
        if self.roster_error is not None:
            raise self.roster_error
        return copy.deepcopy(self.members)

    def team(self, prefix):
        return {row["name"]: copy.deepcopy(row) for row in self.all_members()
                if row["name"].startswith(prefix)}

    def info(self, name):
        if self.info_error is not None:
            raise self.info_error
        for row in self.members:
            if row["name"] == name:
                return copy.deepcopy(row)
        raise KeyError(name)

    def send_checked(self, name, text, **kwargs):
        self.sent.append((name, text))
        return host.SendResult(started=True, status="idle", turn=8, ended=False, reason=None)

    def send_slash(self, member, command):
        self.keys.append((member["name"], command))
        return True

    def read(self, name, lines):
        return ""

    def press(self, member, *keys):
        return True


@pytest.fixture
def case(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("HX_PROJECT_ROOT", str(tmp_path))
    monkeypatch.setenv("HX_LEDGER_PATH", str(tmp_path / ".hx" / "ledger.json"))
    monkeypatch.setenv("HX_LOCK_PATH", str(tmp_path / ".hx" / "ledger.lock"))
    monkeypatch.setenv("HX_LEASES_PATH", str(tmp_path / "leases.json"))
    monkeypatch.setenv("HX_LEASES_LOCK_PATH", str(tmp_path / "leases.lock"))
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path / "state"))
    led = ledger.Ledger(
        repo_root=tmp_path,
        ledger_path=tmp_path / ".hx" / "ledger.json",
        lock_path=tmp_path / ".hx" / "ledger.lock",
        leases_path=tmp_path / "leases.json",
    )
    current = member()
    fake = FakeHost(current)
    monkeypatch.setattr(host, "detect", lambda: fake)
    monkeypatch.setattr(context, "_now", lambda: FIXED_NOW)
    monkeypatch.setattr(context, "telemetry", lambda *a: {
        "session_id": "ses-B", "utilisation": None, "sampled_at": None,
    })
    return led, context.Controller(led, POLICY), fake


def seed_compact_unknown(
    led: ledger.Ledger,
    *,
    sid: str = "ses-A",
    state: str = "compact-unknown",
    phase: str = "unknown",
    token: str = "op-old",
    identity: bool = True,
) -> dict:
    record = {
        "agent": "dev-opencode",
        "task_id": None,
        "token": token,
        "session_id": sid,
        "state": state,
        "phase": phase,
        "source": "watch",
        "reserved_at": LEASE_STAMP,
        "requested_at": LEASE_STAMP,
        "before_utilisation": 0.9,
        "before_sampled_at": LEASE_STAMP,
    }
    if identity:
        record.update({
            "team": "dev", "role": "opencode", "provider_kind": "opencode",
            "address": "t13", "terminal_created_ms": SEAT_CREATED_MS,
        })

    def write(leases):
        leases.setdefault("sessions", {})[sid] = copy.deepcopy(record)

    led.mutate_leases(write)
    return record


def sessions(led: ledger.Ledger) -> dict:
    return copy.deepcopy(led._load_leases().get("sessions", {}))


def recovery_audit(led: ledger.Ledger) -> list[dict]:
    return copy.deepcopy(led._load_leases().get("compact_recovery_audit", []))


def test_verified_same_seat_session_replacement_recovers_old_lease_then_admits(
    case,
) -> None:
    led, controller, fake = case
    seed_compact_unknown(led)

    result = controller.recover("dev-opencode")

    assert result["action"] == "recovered"
    assert result["operation_session"] == "ses-A"
    assert "verified replacement" in result["reason"]
    assert "ses-A" not in sessions(led)
    audit = recovery_audit(led)
    assert len(audit) == 1
    assert audit[0]["proof"] == "recorded-seat"
    assert audit[0]["operation"]["session_id"] == "ses-A"
    assert audit[0]["operation"]["token"] == "op-old"
    assert audit[0]["replacement"]["session_id"] == "ses-B"
    assert audit[0]["replacement"]["address"] == "t13"
    assert audit[0]["released_at"] == FIXED_NOW.isoformat()
    admitted, reason = led.admit_delivery("dev-opencode", "q2012-test", session_id="ses-B")
    assert admitted, reason
    assert fake.sent == []
    assert fake.keys == []


@pytest.mark.parametrize(
    "mutation",
    [
        pytest.param(lambda row: row.update(session_id="ses-A"), id="live-a-same-session"),
        pytest.param(lambda row: row.update(session_id=None, session_reason="no readable binding file"), id="absent-current-session"),
        pytest.param(lambda row: row.update(team="ops"), id="wrong-team"),
        pytest.param(lambda row: row.update(address="t99"), id="conflicting-address"),
        pytest.param(lambda row: row.update(created_ms=SEAT_CREATED_MS + 3_700_000), id="conflicting-generation"),
        pytest.param(lambda row: row.update(kind="codex"), id="conflicting-provider"),
        pytest.param(lambda row: row.update(session_reason="binding is for another terminal generation"), id="unverified-current-binding"),
    ],
)
def test_replacement_requires_positive_current_identity(case, mutation, monkeypatch) -> None:
    led, controller, _fake = case
    original = seed_compact_unknown(led)
    current = member()
    mutation(current)
    fake = FakeHost(current)
    # Replace the host seen by context after the fixture has been wired.
    monkeypatch.setattr(host, "detect", lambda: fake)
    result = controller.recover("dev-opencode")

    assert result["action"] == "keep"
    assert sessions(led)["ses-A"] == original


def test_ambiguous_or_transient_roster_keeps_the_old_lease(case) -> None:
    led, controller, fake = case
    original = seed_compact_unknown(led)
    duplicate = member(address="t99", created_ms=SEAT_CREATED_MS + 3_700_000, session_id="ses-C")
    fake.members.append(duplicate)
    assert controller.recover("dev-opencode")["action"] == "keep"
    assert sessions(led)["ses-A"] == original

    fake.members = [member()]
    fake.roster_error = RuntimeError("transient roster failure")
    assert controller.recover("dev-opencode")["action"] == "keep"
    assert sessions(led)["ses-A"] == original


def test_unknown_held_identity_never_releases(case) -> None:
    led, controller, _fake = case
    seed_compact_unknown(led, identity=False)

    def corrupt(leases):
        del leases["sessions"]["ses-A"]["session_id"]

    led.mutate_leases(corrupt)
    original = sessions(led)["ses-A"]
    assert controller.recover("dev-opencode")["action"] == "keep"
    assert sessions(led)["ses-A"] == original


@pytest.mark.parametrize("address, created_ms", [
    ("t13", SEAT_CREATED_MS), ("t99", SEAT_CREATED_MS - 10000),
    ("t99", SEAT_CREATED_MS + 3700000),
])
def test_identity_free_legacy_lease_requires_reconciliation(case, address, created_ms):
    led, controller, fake = case
    original = seed_compact_unknown(led, identity=False)
    fake.members = [member(address=address, created_ms=created_ms)]
    assert controller.recover("dev-opencode")["action"] == "keep"
    assert sessions(led)["ses-A"] == original
    assert recovery_audit(led) == []
    assert fake.sent == [] and fake.keys == []


def test_recorded_hyphenated_role_replacement_recovers(case):
    led, controller, fake = case
    seed_compact_unknown(led)
    fake.members = [member("dev-astra-deep", role="astra-deep", kind="codex")]
    led.mutate_leases(lambda db: db["sessions"]["ses-A"].update(
        agent="dev-astra-deep", role="astra-deep", provider_kind="codex"))
    assert controller.recover("dev-astra-deep")["action"] == "recovered"
    assert "ses-A" not in sessions(led)
    assert recovery_audit(led)[-1]["proof"] == "recorded-seat"
    assert fake.sent == [] and fake.keys == []


@pytest.mark.parametrize(
    ("state", "phase"),
    [("compacting", "requested"), ("compact-unknown", "requested"), ("compacting", "reserved")],
)
def test_only_exact_compact_unknown_can_use_replacement_recovery(case, state: str, phase: str) -> None:
    led, controller, _fake = case
    original = seed_compact_unknown(led, state=state, phase=phase)

    assert controller.recover("dev-opencode")["action"] == "keep"
    assert sessions(led)["ses-A"] == original


def test_newer_live_session_lease_is_left_untouched(case) -> None:
    led, controller, _fake = case
    old = seed_compact_unknown(led, sid="ses-A")
    new = seed_compact_unknown(led, sid="ses-B", token="op-new")
    before = sessions(led)

    result = controller.recover("dev-opencode", session_id="ses-A", token="op-old")

    assert result["action"] == "recovered"
    after = sessions(led)
    assert "ses-A" not in after
    assert after["ses-B"] == before["ses-B"] == new
    assert before["ses-A"] == old


def test_wrong_token_or_newer_lease_does_not_mutate(case) -> None:
    led, controller, _fake = case
    original = seed_compact_unknown(led)

    assert controller.recover("dev-opencode", token="wrong")["action"] == "keep"
    assert sessions(led)["ses-A"] == original
    assert recovery_audit(led) == []

    newer = dict(original, token="op-newer")
    led.mutate_leases(lambda leases: leases["sessions"].__setitem__("ses-A", copy.deepcopy(newer)))
    assert controller.recover("dev-opencode", token="op-old")["action"] == "keep"
    assert sessions(led)["ses-A"] == newer


def test_repeated_recovery_restart_and_reset_hold_are_stable(case) -> None:
    led, controller, _fake = case
    seed_compact_unknown(led)
    reset_hold = {
        "agent": "dev-opencode", "state": "reset-unknown", "session_id": "ses-B",
        "requested_at": LEASE_STAMP, "token": "reset-token",
    }
    led.mutate_leases(lambda leases: leases["sessions"].__setitem__("reset:dev-opencode", copy.deepcopy(reset_hold)))

    assert controller.recover("dev-opencode")["action"] == "recovered"
    persisted = sessions(led)
    assert "ses-A" not in persisted
    assert persisted["reset:dev-opencode"] == reset_hold

    restarted = context.Controller(led, POLICY)
    audit = recovery_audit(led)
    assert restarted.recover("dev-opencode")["action"] == "keep"
    assert sessions(led) == persisted
    assert sessions(led)["reset:dev-opencode"] == reset_hold
    assert recovery_audit(led) == audit


def test_replacement_roster_race_before_mutation_keeps_lease(case, monkeypatch) -> None:
    led, controller, fake = case
    original = seed_compact_unknown(led)
    reads = {"count": 0}
    stable = copy.deepcopy(fake.members)

    def racing_members():
        reads["count"] += 1
        if reads["count"] == 1:
            return copy.deepcopy(stable)
        return [member(address="t99", created_ms=SEAT_CREATED_MS, session_id="ses-C")]

    fake.all_members = racing_members
    assert controller.recover("dev-opencode")["action"] == "keep"
    assert sessions(led)["ses-A"] == original
    assert reads["count"] >= 2


def test_real_decision_admission_clears_proven_dead_lease_without_input(case, monkeypatch) -> None:
    led, controller, fake = case
    seed_compact_unknown(led)
    monkeypatch.setattr(context, "telemetry", lambda *args: {
        "session_id": "ses-B", "utilisation": 0.2, "sampled_at": FIXED_NOW.isoformat(),
    })

    result = controller.decide("dev-opencode")

    assert result["action"] == "keep"
    assert "session is leased" not in result.get("reason", "")
    assert "ses-A" not in sessions(led)
    assert recovery_audit(led)[-1]["proof"] == "recorded-seat"
    assert fake.sent == []
    assert fake.keys == []


def test_internally_stale_recorded_proof_cannot_release_lease(case) -> None:
    led, controller, fake = case
    seed_compact_unknown(led)
    newer_generation = SEAT_CREATED_MS + 3_700_000
    fake.members = [member(created_ms=newer_generation)]

    def make_stale(leases):
        leases["sessions"]["ses-A"]["terminal_created_ms"] = newer_generation

    # A copied or stale seat proof cannot predate the terminal generation it claims.
    led.mutate_leases(make_stale)
    original = sessions(led)["ses-A"]
    assert controller.recover("dev-opencode")["action"] == "keep"
    assert sessions(led)["ses-A"] == original
    assert recovery_audit(led) == []


def test_real_decision_admission_still_refuses_unproven_dead_lease(case, monkeypatch) -> None:
    led, controller, fake = case
    original = seed_compact_unknown(led, identity=False)
    fake.members = [member(created_ms=SEAT_CREATED_MS + 3_700_000, session_id="ses-C")]
    monkeypatch.setattr(context, "telemetry", lambda *args: {
        "session_id": "ses-C", "utilisation": 0.2, "sampled_at": FIXED_NOW.isoformat(),
    })

    result = controller.decide("dev-opencode")

    assert "session is leased" in result.get("reason", "")
    assert sessions(led)["ses-A"] == original
    assert recovery_audit(led) == []
    assert fake.sent == []
    assert fake.keys == []


def test_actual_say_admission_clears_verified_replacement_without_keys(case, monkeypatch):
    from hx import say, say_routing
    led, controller, fake = case
    seed_compact_unknown(led)
    monkeypatch.setattr(ledger, "default_ledger", lambda: led)
    monkeypatch.setattr(say_routing, "_policy", lambda: POLICY)
    admitted, reason = say._admit_delivery("dev-opencode", "q2012-admission", fake.current)
    assert admitted, reason
    assert "ses-A" not in sessions(led)
    assert fake.sent == [] and fake.keys == []


def test_old_provider_session_visible_on_other_pane_is_not_dead(case):
    led, controller, fake = case
    original = seed_compact_unknown(led)
    fake.members.append(member("dev-other", role="other", address="t99", session_id="ses-A"))
    assert controller.recover("dev-opencode")["action"] == "keep"
    assert sessions(led)["ses-A"] == original
    assert recovery_audit(led) == []


def test_lead_same_session_watch_unknown_recovery_preserves_no_retry_guard(case, monkeypatch):
    led, controller, fake = case
    current = member("dev-astra-deep", role="astra-deep", kind="codex", address="t94", session_id="ses-deep")
    fake.current = current
    fake.members = [current]
    seed_compact_unknown(led, sid="ses-deep", identity=False)
    at = dt.datetime(2026, 12, 19, 13, 26, tzinfo=dt.timezone.utc)
    requested = "2026-12-19T13:12:00+00:00"
    def amend(leases):
        leases["sessions"]["ses-deep"].update(agent="dev-astra-deep", requested_at=requested,
                                               reserved_at=requested, task_id="Q-2012")
    led.mutate_leases(amend)
    monkeypatch.setattr(context, "_now", lambda: at)
    monkeypatch.setattr(context, "telemetry", lambda *a: {"session_id":"ses-deep", "utilisation":0.66,
                                                            "sampled_at":at.isoformat()})
    guard = {"ses-deep": {"tasks": {"Q-2012": {"count": 1}}, "last_at": requested}}
    ledger._atomic_write_json(controller.guard_path, guard)
    before = controller.guard_path.read_bytes()
    result = controller.recover("dev-astra-deep")
    assert result["action"] == "recovered"
    assert "no-retry guard" in result["reason"]
    assert "ses-deep" not in sessions(led)
    assert controller.guard_path.read_bytes() == before
    assert fake.sent == [] and fake.keys == []


def test_malformed_lease_key_cannot_remove_replacement_session_entry(case):
    led, controller, fake = case
    original = seed_compact_unknown(led)
    def move_to_live_key(leases):
        leases["sessions"]["ses-B"] = leases["sessions"].pop("ses-A")
    led.mutate_leases(move_to_live_key)
    assert controller.recover("dev-opencode")["action"] == "keep"
    assert sessions(led)["ses-B"] == original
    assert recovery_audit(led) == []
