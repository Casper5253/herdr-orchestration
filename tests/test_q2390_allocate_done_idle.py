"""Q-2390: allocation advisory done→idle settling during the composer read.

Reproduces the false pre-transport refusal: a Sol reports done, the composer
read observes the same terminal incarnation idle with the exact same turn and
identity, and the allocation advisory must deliver through exactly one
conditional idle send. Every other status/identity/composer shape stays a
refusal. Synthetic fake host only — no live terminals, keys, or transport.
"""

from __future__ import annotations

import copy
from pathlib import Path

import pytest

from hx import host, say
from hx.__main__ import main
from test_q2155_allocate_advisory import (
    EMPTY, FOREIGN_DRAFT, POPUP, STATUS, USER_DRAFT, AllocateHc, Incomplete,
    actions, append_lifecycle_event, events_path,
)


class DoneIdleHc(AllocateHc):
    """AllocateHc whose sol2 starts done and whose scripted reads can flip state."""

    def __init__(self) -> None:
        super().__init__()
        self.members["dev-sol2"]["status"] = "done"
        self.read_index = {"dev-sol2": 0}
        self.read_script: dict[str, list] = {}
        self.flip_plan: list[tuple[str, dict]] = []

    def read(self, name: str, lines: int = 60):
        index = self.read_index.get(name, 0)
        self.read_index[name] = index + 1
        for at_index, changes in self.flip_plan:
            if index == at_index:
                self.members[name].update(changes)
        script = self.read_script.get(name)
        if script:
            view = script[min(index, len(script) - 1)]
            self.views[name] = view
        return super().read(name, lines)


@pytest.fixture
def hc(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> DoneIdleHc:
    monkeypatch.setenv("HX_PROJECT_ROOT", str(tmp_path))
    monkeypatch.setenv("HX_LEDGER_PATH", str(tmp_path / ".hx" / "ledger.json"))
    monkeypatch.setenv("HX_LEASES_PATH", str(tmp_path / "leases.json"))
    monkeypatch.setenv("HX_LEASES_LOCK_PATH", str(tmp_path / "leases.lock"))
    monkeypatch.setenv("HX_LOCK_PATH", str(tmp_path / ".hx" / "ledger.lock"))
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path / "state"))
    fake = DoneIdleHc()
    fake.tmp_path = tmp_path
    monkeypatch.setattr(host, "detect", lambda: fake)
    return fake


def allocate_cli() -> int:
    return main(["fly", "allocate", "pod2"])


def arm_done_idle(hc: DoneIdleHc) -> None:
    """The first composer read observes the same incarnation idle, same turn."""
    hc.flip_plan.append((0, {"status": "idle"}))


def test_q2390_done_to_idle_same_turn_delivers_once_conditional_idle(hc, tmp_path):
    """The reproduced production case: initial done, composer read observes
    idle with same turn/identity, fresh read proves empty — exactly one
    conditional idle send, delivered outcome, zero keys."""
    arm_done_idle(hc)
    assert allocate_cli() == 0
    assert hc.transport == [("dev-sol2", "ALLOCATE opencode pod2")]
    assert hc.checked == [{"if_status": "idle"}]
    assert hc.keys == []
    assert "allocate-notice-delivered" in actions(tmp_path)
    assert actions(tmp_path).count("allocate-notice-intent") == 1


@pytest.mark.parametrize("view", [USER_DRAFT, FOREIGN_DRAFT, POPUP, Incomplete(EMPTY)])
def test_q2390_mixed_draft_during_first_read_gets_no_transport(hc, tmp_path, view):
    """A draft or popup observed in the settling read itself is never forgiven
    by a later clean read: no transport, original draft bytes untouched."""
    arm_done_idle(hc)
    hc.read_script["dev-sol2"] = [view, EMPTY, EMPTY]
    assert allocate_cli() == 1
    assert hc.transport == []
    assert hc.keys == []


@pytest.mark.parametrize("view", [USER_DRAFT, FOREIGN_DRAFT, POPUP, Incomplete(EMPTY)])
def test_q2390_occupied_popup_or_incomplete_fresh_read_gets_no_transport(hc, tmp_path, view):
    """The fresh post-settling read must independently prove empty: a draft,
    foreign content, popup, or incomplete read there means no transport."""
    arm_done_idle(hc)
    hc.read_script["dev-sol2"] = [EMPTY, view, EMPTY]
    assert allocate_cli() == 1
    assert hc.transport == []
    assert hc.keys == []


@pytest.mark.parametrize("changes", [
    {"status": "idle", "turn": 5},
    {"status": "idle", "session_id": "session-replaced"},
    {"status": "idle", "pid": 9999},
    {"status": "idle", "created_ms": 9999},
])
def test_q2390_turn_session_or_incarnation_change_during_settling_gets_no_transport(
        hc, tmp_path, changes):
    """The benign settling is only a bare status flip: any turn, session, PID
    or creation change alongside it is a receiver replacement — no transport."""
    hc.flip_plan.append((0, changes))
    assert allocate_cli() == 1
    assert hc.transport == []
    assert hc.keys == []


def test_q2390_idle_to_done_direction_stays_refused(hc, tmp_path):
    """Only done→idle is benign: the reverse transition keeps the existing
    conservative refusal even with an identical turn and clean reads."""
    hc.members["dev-sol2"]["status"] = "idle"
    hc.flip_plan.append((0, {"status": "done"}))
    assert allocate_cli() == 1
    assert hc.transport == []
    assert hc.keys == []


@pytest.mark.parametrize("start", ["working", "active", "blocked"])
def test_q2390_unsettled_start_states_get_no_transport(hc, tmp_path, start):
    """working/active/blocked receivers never qualify, even when the read
    observes idle afterward."""
    hc.members["dev-sol2"]["status"] = start
    hc.flip_plan.append((0, {"status": "idle"}))
    assert allocate_cli() == 1
    assert hc.transport == []
    assert hc.keys == []


def test_q2390_second_transition_during_fresh_read_gets_no_transport(hc, tmp_path):
    """A repeated or unsettled transition — the fresh read observes yet
    another status change — is not the one benign settling: no transport."""
    arm_done_idle(hc)
    hc.flip_plan.append((1, {"status": "working"}))
    assert allocate_cli() == 1
    assert hc.transport == []
    assert hc.keys == []


def test_q2390_done_flip_back_during_fresh_read_gets_no_transport(hc, tmp_path):
    arm_done_idle(hc)
    hc.flip_plan.append((1, {"status": "done"}))
    assert allocate_cli() == 1
    assert hc.transport == []
    assert hc.keys == []


def test_q2390_before_send_false_gets_no_transport(hc, tmp_path, monkeypatch):
    """The allocation participant/lifecycle authority still gates transport:
    when before_send fails after a clean settling, nothing is sent."""
    from hx import fly
    monkeypatch.setattr(fly, "_same_allocate_participants", lambda *args: False)
    arm_done_idle(hc)
    assert allocate_cli() == 1
    assert hc.transport == []
    assert hc.keys == []


def test_q2390_stale_allocation_lifecycle_gets_no_transport(hc, tmp_path):
    hc.members["dev-sol2"]["status"] = "working"
    assert allocate_cli() == 1
    assert hc.transport == []
    append_lifecycle_event(tmp_path, "claim")
    hc.members["dev-sol2"]["status"] = "done"
    arm_done_idle(hc)
    assert allocate_cli() == 1
    assert hc.transport == []
    assert hc.keys == []


def test_q2390_ordinary_advisory_done_to_idle_stays_refused(hc):
    """No broadening: an ordinary (non-allocation) advisory with the same
    done→idle settling remains refused — the exception is allocation-only."""
    arm_done_idle(hc)
    state, reason = say.notify_advisory(
        "sol2", "[team from dev-lead] ordinary follow-up",
        detected=hc, sender_member=hc.own())
    assert state == "not-attempted"
    assert hc.transport == []
    assert hc.keys == []


def test_q2390_envelope_alone_without_allocation_authority_stays_refused(hc):
    """The precise ALLOCATE envelope without the verified allocation
    before_send authority must not open the exception either."""
    arm_done_idle(hc)
    state, reason = say.notify_advisory(
        "sol2", "ALLOCATE opencode pod2",
        detected=hc, sender_member=hc.own())
    assert state == "not-attempted"
    assert hc.transport == []
    assert hc.keys == []


def test_q2390_uncertain_transport_unchanged_and_never_replayed(hc, tmp_path):
    """Transport attempted but ambiguous stays uncertain exactly as before:
    one attempt, uncertain outcome, no replay on retry."""
    arm_done_idle(hc)
    hc.mode = "ambiguous"
    assert allocate_cli() == 1
    assert len(hc.transport) == 1
    assert "allocate-notice-uncertain" in actions(tmp_path)
    assert allocate_cli() == 1
    assert len(hc.transport) == 1
    assert actions(tmp_path).count("allocate-notice-uncertain") == 1


def test_q2390_done_without_transition_still_delivers(hc, tmp_path):
    """Control: a done receiver that simply stays done keeps the existing
    positive behavior — the conditional send uses the done status."""
    assert allocate_cli() == 0
    assert hc.transport == [("dev-sol2", "ALLOCATE opencode pod2")]
    assert hc.checked == [{"if_status": "done"}]
    assert hc.keys == []
