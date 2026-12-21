"""Q-2398: the allocation done→idle exception requires authenticated authority.

The Q-2390 repair keyed the benign settling exception on a non-null before_send
plus the exact envelope — but the public notify_advisory wrapper forwards
arbitrary caller callbacks, so any caller could impersonate allocation
authority. The exception must be reachable only through the authenticated
internal allocation path that hx/fly.py drives under its verified lifecycle
lock. Synthetic fake host only — no live terminals, keys, or transport.
"""

from __future__ import annotations

import copy
from pathlib import Path

import pytest

from hx import host, say
from hx.__main__ import main
from test_q2155_allocate_advisory import EMPTY, POPUP, USER_DRAFT, Incomplete, actions
from test_q2390_allocate_done_idle import DoneIdleHc


class AuthorityHc(DoneIdleHc):
    """DoneIdleHc with per-read hooks and a pre-send read counter."""

    def __init__(self) -> None:
        super().__init__()
        self.read_hooks: dict[tuple[str, int], object] = {}
        self.reads_at_send: int | None = None

    def read(self, name: str, lines: int = 60):
        index = self.read_index.get(name, 0)
        hook = self.read_hooks.get((name, index))
        if hook is not None:
            hook()
        return super().read(name, lines)

    def send_checked(self, name: str, text: str, **kwargs):
        if self.reads_at_send is None and name == "dev-sol2":
            self.reads_at_send = self.read_index.get(name, 0)
        return super().send_checked(name, text, **kwargs)


@pytest.fixture
def hc(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AuthorityHc:
    monkeypatch.setenv("HX_PROJECT_ROOT", str(tmp_path))
    monkeypatch.setenv("HX_LEDGER_PATH", str(tmp_path / ".hx" / "ledger.json"))
    monkeypatch.setenv("HX_LEASES_PATH", str(tmp_path / "leases.json"))
    monkeypatch.setenv("HX_LEASES_LOCK_PATH", str(tmp_path / "leases.lock"))
    monkeypatch.setenv("HX_LOCK_PATH", str(tmp_path / ".hx" / "ledger.lock"))
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path / "state"))
    fake = AuthorityHc()
    fake.tmp_path = tmp_path
    monkeypatch.setattr(host, "detect", lambda: fake)
    return fake


def allocate_cli(*extra: str) -> int:
    return main(["fly", "allocate", "pod2", *extra])


def arm_done_idle(hc: AuthorityHc, name: str = "dev-sol2") -> None:
    hc.members[name]["status"] = "done"
    hc.flip_plan.append((0, {"status": "idle"}))


# --- Public-wrapper impersonation: the exact Q-2398 regression --------------

@pytest.mark.parametrize("envelope", [
    "ALLOCATE opencode pod1 file-only release",
    "ALLOCATE opencode pod1",
])
def test_q2398_public_exact_envelope_arbitrary_callback_refused(hc, envelope):
    """The exact reproduced regression: the public wrapper with the precise
    allocation envelope and an arbitrary true callback — no expected binding,
    no allocation lifecycle — must never reach the done→idle exception."""
    arm_done_idle(hc, "dev-sol1")
    state, reason = say.notify_advisory(
        "sol1", envelope, detected=hc, sender_member=hc.own(),
        before_send=lambda: True)
    assert state == "not-attempted"
    assert hc.transport == []
    assert hc.keys == []


@pytest.mark.parametrize("envelope", [
    "ALLOCATE opencode pod1 file-only release",
    "ALLOCATE opencode pod1",
])
def test_q2398_public_exact_envelope_copied_binding_arbitrary_callback_refused(hc, envelope):
    """Copying the receiver's current binding into expected_destination and
    passing an arbitrary callback still is not allocation authority: the
    public generic path refuses the exception with or without the binding."""
    arm_done_idle(hc, "dev-sol1")
    copied = copy.deepcopy(hc.members["dev-sol1"])
    state, reason = say.notify_advisory(
        "sol1", envelope, detected=hc, sender_member=hc.own(),
        expected_destination=copied, before_send=lambda: True)
    assert state == "not-attempted"
    assert hc.transport == []
    assert hc.keys == []


# --- Authenticated allocation positives -------------------------------------

def test_q2398_authenticated_legacy_done_idle_positive_exact_reads(hc, tmp_path):
    """The genuine allocate CLI done→idle positive: exactly two complete empty
    composer reads before the single conditional idle send, observed turn
    advance and empty post-read, durable delivered outcome."""
    arm_done_idle(hc)
    assert allocate_cli() == 0
    assert hc.transport == [("dev-sol2", "ALLOCATE opencode pod2")]
    assert hc.checked == [{"if_status": "idle"}]
    assert hc.keys == []
    assert hc.reads_at_send == 2
    assert "allocate-notice-delivered" in actions(tmp_path)


def test_q2398_authenticated_file_only_done_idle_positive(hc, tmp_path):
    arm_done_idle(hc)
    assert allocate_cli("--file-only-release") == 0
    assert hc.transport == [("dev-sol2", "ALLOCATE opencode pod2 file-only release")]
    assert hc.checked == [{"if_status": "idle"}]
    assert hc.keys == []
    assert hc.reads_at_send == 2
    assert "allocate-notice-delivered" in actions(tmp_path)


# --- Lifecycle recheck under the lock ---------------------------------------

def test_q2398_lifecycle_claim_during_fresh_read_gets_no_transport(hc, tmp_path, capsys):
    """A claim landing between the settling read and the final pre-send
    recheck makes the lifecycle stale: the recheck refuses without send."""
    from test_q2155_allocate_advisory import append_lifecycle_event
    arm_done_idle(hc)
    hc.read_hooks[("dev-sol2", 1)] = lambda: append_lifecycle_event(tmp_path, "claim")
    assert allocate_cli() == 1
    assert hc.transport == []
    assert hc.keys == []
    refusal = capsys.readouterr().err
    assert "refused before transport" in refusal
    assert "allocate-notice-unsent" in actions(tmp_path)
    assert "allocate-notice-delivered" not in actions(tmp_path)


def test_q2398_before_send_participant_false_gets_no_transport(hc, tmp_path, monkeypatch):
    from hx import fly
    monkeypatch.setattr(fly, "_same_allocate_participants", lambda *args: False)
    arm_done_idle(hc)
    assert allocate_cli() == 1
    assert hc.transport == []
    assert hc.keys == []


# --- Guard pins through the authenticated path -------------------------------

@pytest.mark.parametrize("changes", [
    {"status": "idle", "turn": 5},
    {"status": "idle", "session_id": "session-replaced"},
    {"status": "idle", "pid": 9999},
    {"status": "idle", "created_ms": 9999},
    {"status": "idle", "address": "t999"},
])
def test_q2398_identity_or_turn_change_during_settling_refused(hc, tmp_path, changes):
    hc.members["dev-sol2"]["status"] = "done"
    hc.flip_plan.append((0, changes))
    assert allocate_cli() == 1
    assert hc.transport == []
    assert hc.keys == []


@pytest.mark.parametrize("turn", [None, "4", 4.0])
def test_q2398_unknown_or_malformed_turn_refused(hc, tmp_path, turn):
    hc.members["dev-sol2"]["status"] = "done"
    hc.members["dev-sol2"]["turn"] = turn
    hc.flip_plan.append((0, {"status": "idle"}))
    assert allocate_cli() == 1
    assert hc.transport == []
    assert hc.keys == []


@pytest.mark.parametrize("at_index", [0, 1])
@pytest.mark.parametrize("view", [USER_DRAFT, POPUP, Incomplete(EMPTY)])
def test_q2398_draft_popup_or_incomplete_first_or_fresh_read_refused(hc, tmp_path, at_index, view):
    arm_done_idle(hc)
    script = [EMPTY, EMPTY, EMPTY]
    script[at_index] = view
    hc.read_script["dev-sol2"] = script
    assert allocate_cli() == 1
    assert hc.transport == []
    assert hc.keys == []


@pytest.mark.parametrize("start", ["working", "active", "blocked"])
def test_q2398_unsettled_start_states_refused(hc, tmp_path, start):
    hc.members["dev-sol2"]["status"] = start
    hc.flip_plan.append((0, {"status": "idle"}))
    assert allocate_cli() == 1
    assert hc.transport == []
    assert hc.keys == []


def test_q2398_reverse_idle_to_done_refused(hc, tmp_path):
    hc.members["dev-sol2"]["status"] = "idle"
    hc.flip_plan.append((0, {"status": "done"}))
    assert allocate_cli() == 1
    assert hc.transport == []
    assert hc.keys == []


def test_q2398_repeated_transition_during_fresh_read_refused(hc, tmp_path):
    arm_done_idle(hc)
    hc.flip_plan.append((1, {"status": "working"}))
    assert allocate_cli() == 1
    assert hc.transport == []
    assert hc.keys == []


@pytest.mark.parametrize("envelope", [
    "ALLOCATE opencode pod3",
    "ALLOCATE opencode pod1 extra",
    "allocate opencode pod1",
    "ALLOCATE opencode pod1 file-only release ",
    " ALLOCATE opencode pod1",
])
def test_q2398_near_envelope_public_path_refused(hc, envelope):
    """Loose or near allocation shapes never qualify anywhere: with a settling
    receiver and arbitrary true callback the public path refuses."""
    arm_done_idle(hc, "dev-sol1")
    state, reason = say.notify_advisory(
        "sol1", envelope, detected=hc, sender_member=hc.own(),
        before_send=lambda: True)
    assert state == "not-attempted"
    assert hc.transport == []
    assert hc.keys == []


def test_q2398_uncertain_transport_attempted_once_without_replay(hc, tmp_path):
    arm_done_idle(hc)
    hc.mode = "ambiguous"
    assert allocate_cli() == 1
    assert len(hc.transport) == 1
    assert "allocate-notice-uncertain" in actions(tmp_path)
    assert allocate_cli() == 1
    assert len(hc.transport) == 1
    assert actions(tmp_path).count("allocate-notice-uncertain") == 1


def test_q2398_stable_done_control_still_delivers(hc, tmp_path):
    assert allocate_cli() == 0
    assert hc.transport == [("dev-sol2", "ALLOCATE opencode pod2")]
    assert hc.checked == [{"if_status": "done"}]
    assert hc.keys == []
