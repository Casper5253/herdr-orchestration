"""Focused fake-host acceptance tests for the Q-2018 scratch lifecycle."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import threading

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from synthetic_lifecycle import (  # noqa: E402
    RAM_FLOOR_BYTES, FakeTransport, Supervisor, TeamExclusion, notice_id, ram_allows,
)


def dispatch(created_ms: int = 1_000, ttl_ms: int = 86_400_000) -> dict:
    return {"task_id": "Q-2018", "outbox_id": "dispatch-1", "created_ms": created_ms,
            "work_deadline_ms": created_ms + ttl_ms}


def row(role: str, state: str, *, turn: int = 6, address: str | None = None,
        created_ms: int = 44, session: str = "ses-a", with_dispatch: bool = True) -> dict:
    addresses = {"cloud1": "t45", "cloud2": "t46", "sol1": "t90", "sol2": "t91",
                 "astra": "t92", "lead": "t93", "opencode": "t94"}
    row_ = {
        "team": "dev", "role": role, "name": f"dev-{role}", "address": address or addresses[role],
        "created_ms": created_ms, "provider_session": session if role.startswith("cloud") else f"ses-{role}",
        "provider_kind": "devin" if role.startswith("cloud") else "codex", "state": state, "turn": turn,
    }
    if with_dispatch and role.startswith("cloud"):
        row_["dispatch"] = dispatch()
    return row_


def roster(cloud_state: str = "working", cloud_turn: int = 6, owner_created_ms: int = 70) -> list[dict]:
    return [
        row("cloud2", cloud_state, turn=cloud_turn),
        row("sol2", "idle", turn=3, created_ms=owner_created_ms),
    ]


def event(seq: int, role_row: dict, state: str | None = None, turn: int | None = None) -> dict:
    row_ = dict(role_row)
    if state is not None:
        row_["state"] = state
    if turn is not None:
        row_["turn"] = turn
    return {"type": "status", "seq": seq, "terminal": row_}


@pytest.fixture
def case(tmp_path: Path):
    root = tmp_path / "scratch"
    sup = Supervisor(root)
    assert sup.claim_authority(pid=os.getpid(), now_ms=1)
    sup.connect_snapshot("epoch-1", 100, roster(), now_ms=1)
    return sup, root


def finish_work(sup: Supervisor, epoch: str = "epoch-1", start_seq: int = 101) -> list[str]:
    rows = roster()
    assert sup.process_events(epoch, [
        event(start_seq, rows[0], "working", 6),
        event(start_seq + 8, rows[0], "idle", 7),
    ], now_ms=2_000, roster=rows) == []
    wrong = {"generation": rows[0], "task_id": "Q-2018", "dispatch_outbox_id": "dispatch-1",
             "turn": 6, "receipt": "wrong-turn"}
    assert sup.recheck_result("cloud2", wrong, 2_050, rows) == "pending"
    assert sup.recheck_result("cloud2", wrong, 2_060, rows) == "pending"
    return list(sup.snapshot()["notices"])


def test_exact_uncertain_restart_proof_is_durable_and_never_duplicated(case):
    sup, root = case
    ids = finish_work(sup)
    assert len(ids) == 1
    transport = FakeTransport()
    transport.results.append(("uncertain", "synthetic receipt boundary", "fake-outbox-uncertain"))
    assert sup.process_notices(roster("idle", 7), transport, now_ms=2_100) == ids
    assert len(transport.calls) == 1

    restarted = Supervisor(root)
    assert restarted.claim_authority(pid=os.getpid(), now_ms=3_000)
    assert restarted.process_notices(roster("idle", 7), transport, now_ms=3_100) == []
    state = restarted.snapshot()
    assert state["notices"][ids[0]]["state"] == "uncertain"
    assert len(transport.calls) == 1


def test_cross_epoch_repeat_observation_uses_one_stable_notice_id(case):
    sup, _root = case
    ids = finish_work(sup)
    assert len(ids) == 1
    sup.connect_snapshot("epoch-2", 200, roster(), now_ms=4_000)
    assert sup.process_events("epoch-2", [
        event(201, roster()[0], "working", 6),
        event(209, roster()[0], "idle", 7),
    ], now_ms=4_100, roster=roster()) == []
    wrong = {"generation": roster()[0], "task_id": "Q-2018", "dispatch_outbox_id": "dispatch-1",
             "turn": 6, "receipt": "wrong-turn"}
    assert sup.recheck_result("cloud2", wrong, 4_200, roster()) == "pending"
    assert list(sup.snapshot()["notices"]) == ids
    assert len(sup.snapshot()["notices"]) == 1


def test_filtered_sequence_jumps_and_below_fence_events_are_accepted(case):
    sup, _root = case
    ids = finish_work(sup, start_seq=103)
    assert len(ids) == 1
    assert sup.process_events("epoch-1", [event(99, roster()[0], "idle", 7)], 2_200, roster()) == []
    assert sup.snapshot()["stream"]["state"] == "ready"
    assert sup.snapshot()["stream"]["last_processed_seq"] == 111


def test_duplicate_event_is_ignored_but_conflicting_regression_degrades(case):
    sup, _root = case
    rows = roster()
    first = event(101, rows[0], "working", 6)
    sup.process_events("epoch-1", [first, dict(first)], 2_000, rows)
    assert sup.snapshot()["stream"]["state"] == "ready"
    later = event(109, rows[0], "working", 6)
    sup.process_events("epoch-1", [later], 2_050, rows)
    sup.process_events("epoch-1", [dict(first)], 2_060, rows)
    assert sup.snapshot()["stream"]["state"] == "ready"
    conflicting = event(100, rows[0], "idle", 7)
    sup.process_events("epoch-1", [conflicting], 2_100, rows)
    assert sup.snapshot()["stream"]["state"] == "ready"  # below the snapshot fence is ignored
    conflicting["seq"] = 101
    sup.process_events("epoch-1", [conflicting], 2_200, rows)
    assert sup.snapshot()["stream"]["degraded_reason"] == "invalid-order"


@pytest.mark.parametrize("bad", [{"type": "missed"}, {"type": "disconnect"}])
def test_missed_or_disconnect_suspends_actions(case, bad):
    sup, _root = case
    ids = finish_work(sup)
    sup.process_events("epoch-1", [bad], 2_200, roster())
    transport = FakeTransport()
    assert sup.process_notices(roster("idle", 7), transport, 2_300) == []
    assert transport.calls == []
    assert sup.snapshot()["notices"][ids[0]]["state"] == "ready"


def test_three_heartbeat_loss_suspends_and_fresh_snapshot_does_not_infer_completion(case):
    sup, _root = case
    assert sup.check_heartbeat(45_001) is True
    assert sup.check_heartbeat(46_001) is False
    assert sup.snapshot()["stream"]["degraded_reason"] == "heartbeat-loss"
    sup.connect_snapshot("epoch-2", 200, roster("idle", 7), now_ms=46_100)
    assert sup.snapshot()["notices"] == {}
    transport = FakeTransport()
    assert sup.process_notices(roster("idle", 7), transport, 46_200) == []
    assert transport.calls == []


def test_stale_generation_and_owner_drift_never_reroute_or_send(case, tmp_path):
    sup, _root = case
    ids = finish_work(sup)
    transport = FakeTransport()
    changed_owner = roster("idle", 7, owner_created_ms=71)
    assert sup.process_notices(changed_owner, transport, 2_100) == []
    assert transport.calls == []
    assert sup.snapshot()["notices"][ids[0]]["state"] == "stale-owner"

    root2 = tmp_path / "second-scratch"
    sup2 = Supervisor(root2)
    assert sup2.claim_authority(pid=os.getpid(), now_ms=1)
    sup2.connect_snapshot("epoch-1", 100, roster(), now_ms=1)
    ids2 = finish_work(sup2)
    state = json.loads((root2 / "supervisor-state.json").read_text())
    state["seats"]["cloud2"]["generation"]["created_ms"] = 999
    (root2 / "supervisor-state.json").write_text(json.dumps(state))
    assert sup2.process_notices(roster("idle", 7), transport, 2_100) == []
    assert sup2.snapshot()["notices"][ids2[0]]["state"] == "stale-source"


def test_expired_proof_and_original_deadline_block_without_send(case):
    sup, root = case
    ids = finish_work(sup)
    transport = FakeTransport()
    assert sup.process_notices(roster("idle", 7), transport, now_ms=32_001) == []
    assert transport.calls == []
    assert sup.snapshot()["notices"][ids[0]]["state"] == "expired"

    root2 = root.parent / "deadline"
    sup2 = Supervisor(root2)
    assert sup2.claim_authority(pid=os.getpid(), now_ms=1)
    rows = roster()
    rows[0]["dispatch"] = dispatch(created_ms=0, ttl_ms=1_000)
    sup2.connect_snapshot("epoch-1", 100, rows, now_ms=1)
    sup2.process_events("epoch-1", [event(101, rows[0], "working", 6), event(102, rows[0], "idle", 7)], 500, rows)
    sup2.process_notices(rows, transport, now_ms=1_001)
    assert transport.calls == []


def test_positive_pre_send_refusal_retries_once_fresh_but_terminal_states_do_not(case):
    sup, _root = case
    ids = finish_work(sup)
    transport = FakeTransport()
    transport.results.extend([("pending", "blocked", None), ("delivered", None, "outbox-1")])
    assert sup.process_notices(roster("idle", 7), transport, 2_100) == ids
    assert sup.snapshot()["notices"][ids[0]]["state"] == "pending-pre-send"
    assert sup.process_notices(roster("idle", 7), transport, 2_200) == ids
    assert sup.snapshot()["notices"][ids[0]]["state"] == "delivered"
    assert sup.process_notices(roster("idle", 7), transport, 2_300) == []
    assert len(transport.calls) == 2


@pytest.mark.parametrize("terminal", ["accepted", "delivered", "uncertain"])
def test_terminal_receipts_are_retained_and_never_replayed(case, terminal):
    sup, _root = case
    ids = finish_work(sup)
    transport = FakeTransport()
    transport.results.append((terminal, None if terminal != "uncertain" else "boundary", "outbox-1"))
    sup.process_notices(roster("idle", 7), transport, 2_100)
    sup.process_notices(roster("idle", 7), transport, 2_200)
    assert len(transport.calls) == 1
    assert sup.snapshot()["notices"][ids[0]]["outbox_id"] == "outbox-1"


def test_same_turn_sleep_is_attention_not_completion_and_exact_late_result_reconciles(case):
    sup, _root = case
    rows = roster()
    assert sup.process_events("epoch-1", [event(101, rows[0], "sleep", 6)], 2_000, rows) == []
    seat = sup.snapshot()["seats"]["cloud2"]
    assert seat["result"]["state"] == "pending-result"
    assert seat["observed_state"] == "sleep"
    exact = {"generation": rows[0], "task_id": "Q-2018", "dispatch_outbox_id": "dispatch-1",
             "turn": 6, "receipt": "late-result-1"}
    assert sup.recheck_result("cloud2", exact, 2_100, rows) == "done"
    assert sup.snapshot()["escalations"] == []
    assert sup.snapshot()["notices"] == {}


def test_wrong_result_rechecks_escalate_once_and_do_not_finish(case):
    sup, _root = case
    rows = roster()
    assert sup.process_events("epoch-1", [
        event(103, rows[0], "working", 6),
        event(104, rows[0], "idle", 7),
    ], 2_100, rows) == []
    wrong = {"generation": rows[0], "task_id": "Q-2018", "dispatch_outbox_id": "dispatch-1",
             "turn": 6, "receipt": "wrong-turn"}
    assert sup.recheck_result("cloud2", wrong, 2_200, rows) == "pending"
    assert sup.recheck_result("cloud2", wrong, 2_300, rows) == "pending"
    assert sup.recheck_result("cloud2", wrong, 2_400, rows) == "pending"
    assert len(sup.snapshot()["escalations"]) == 1
    assert sup.snapshot()["seats"]["cloud2"]["result"]["state"] == "pending-result"
    exact = dict(wrong, turn=7, receipt="result-1")
    assert sup.recheck_result("cloud2", exact, 2_500, rows) == "done"


def test_startup_idle_and_turn_advance_alone_are_only_baselines(case):
    sup, _root = case
    rows = roster("idle", 7)
    sup.connect_snapshot("epoch-x", 300, rows, now_ms=10)
    assert sup.process_events("epoch-x", [event(301, rows[0], "idle", 8)], 20, rows) == []
    assert sup.snapshot()["notices"] == {}


def test_park_survives_restart_and_replacement_and_unpark_baselines(case):
    sup, root = case
    ids = finish_work(sup)
    assert not sup.set_park("cloud2", True, {"role": "cloud2"}, "self", roster()[0], 2_100)
    assert not sup.set_park("cloud2", True, {"role": "sol2"}, "unverified owner claim", roster()[0], 2_100)
    assert sup.set_park("cloud2", True, {"role": "sol2", "verified": True}, "owner", roster()[0], 2_100)
    transport = FakeTransport()
    assert sup.process_notices(roster("idle", 7), transport, 2_200) == []
    assert transport.calls == []

    restarted = Supervisor(root)
    assert restarted.claim_authority(pid=os.getpid(), now_ms=2_300)
    replacement = roster()
    replacement[0]["created_ms"] = 99
    restarted.connect_snapshot("epoch-2", 200, replacement, now_ms=2_400)
    assert restarted.snapshot()["parks"]["cloud2"]["parked"] is True
    assert restarted.process_notices(replacement, transport, 2_500) == []
    assert restarted.set_park("cloud2", False, {"role": "lead", "verified": True}, "manual recovery", replacement[0], 2_600)
    assert restarted.snapshot()["seats"]["cloud2"]["work_evidence"]["working_turn"] is None


def test_unrounded_ram_floor_after_budgets_and_higher_gate():
    assert not ram_allows(RAM_FLOOR_BYTES - 1)
    assert ram_allows(RAM_FLOOR_BYTES)
    assert not ram_allows(RAM_FLOOR_BYTES + 99, 100)
    assert ram_allows(RAM_FLOOR_BYTES + 100, 100)
    assert not ram_allows(RAM_FLOOR_BYTES + 200, 0, RAM_FLOOR_BYTES + 300)
    assert ram_allows(RAM_FLOOR_BYTES + 300, 0, RAM_FLOOR_BYTES + 300)


def test_ram_floor_blocks_fake_transport_at_exact_unrounded_boundary(case):
    sup, _root = case
    finish_work(sup)
    transport = FakeTransport()
    assert sup.process_notices(roster("idle", 7), transport, 2_100,
                               free_ram_bytes=RAM_FLOOR_BYTES + 99, budgets_reservations=100) == []
    assert transport.calls == []
    assert sup.process_notices(roster("idle", 7), transport, 2_100,
                               free_ram_bytes=RAM_FLOOR_BYTES + 100, budgets_reservations=100)
    assert len(transport.calls) == 1


def test_canonical_owner_routes_have_no_self_or_unknown_fallback(case):
    sup, _root = case
    rows = [row("sol1", "idle"), row("sol2", "idle"), row("astra", "idle"), row("lead", "idle")]
    assert sup._target_generation("cloud1", rows)["role"] == "sol1"
    assert sup._target_generation("cloud2", rows)["role"] == "sol2"
    assert sup._target_generation("sol1", rows)["role"] == "astra"
    assert sup._target_generation("sol2", rows)["role"] == "astra"
    assert sup._target_generation("astra", rows)["role"] == "lead"
    assert sup._target_generation("lead", rows) is None
    assert sup._target_generation("unknown-worker", rows) is None


def test_unclaimed_flying_seat_has_no_owner_fallback_and_claimed_owner_is_generation_bound(tmp_path: Path):
    def flying_case(holder: str | None):
        root = tmp_path / f"flying-{holder or 'none'}"
        sup = Supervisor(root)
        assert sup.claim_authority(pid=os.getpid(), now_ms=1)
        flying = row("opencode", "working", turn=2, session="ses-flying")
        flying["dispatch"] = dispatch()
        if holder:
            flying["flying_holder"] = holder
        rows = [flying, row("sol1", "idle", turn=1), row("sol2", "idle", turn=1)]
        sup.connect_snapshot("epoch-1", 100, rows, now_ms=1)
        assert sup.process_events("epoch-1", [
            event(101, flying, "working", 2), event(102, flying, "idle", 3),
        ], 1_000, rows) == []
        wrong = {"generation": flying, "task_id": "Q-2018", "dispatch_outbox_id": "dispatch-1",
                 "turn": 2, "receipt": "wrong-turn"}
        assert sup.recheck_result("opencode", wrong, 1_010, rows) == "pending"
        assert sup.recheck_result("opencode", wrong, 1_020, rows) == "pending"
        return sup, rows, list(sup.snapshot()["notices"])

    unclaimed, _rows, ids = flying_case(None)
    assert ids == []
    assert unclaimed.snapshot()["notices"] == {}
    assert any(alert["type"] == "no-canonical-owner" for alert in unclaimed.snapshot()["alerts"])

    claimed, rows, ids = flying_case("sol1")
    assert len(ids) == 1
    notice = claimed.snapshot()["notices"][ids[0]]
    assert notice["destination"]["role"] == "sol1"
    changed = [dict(row_) for row_ in rows]
    changed[0]["flying_holder"] = "sol2"
    changed[0].update(state="idle", turn=3)
    transport = FakeTransport()
    assert claimed.process_notices(changed, transport, 1_100) == []
    assert transport.calls == []
    assert claimed.snapshot()["notices"][ids[0]]["state"] == "stale-owner"


def test_terminal_record_survives_time_without_reenabling_transport(case):
    sup, _root = case
    ids = finish_work(sup)
    transport = FakeTransport()
    sup.process_notices(roster("idle", 7), transport, 2_100)
    assert sup.snapshot()["notices"][ids[0]]["state"] == "delivered"
    assert sup.process_notices(roster("idle", 7), transport, 999_999_999) == []
    assert len(transport.calls) == 1
    assert sup.snapshot()["notices"][ids[0]]["state"] == "delivered"


def test_takeover_contender_cannot_enter_during_serialized_send(case):
    sup, _root = case
    finish_work(sup)
    started = threading.Event()
    release = threading.Event()

    class BlockingTransport(FakeTransport):
        def send(self, notice):
            self.calls.append(dict(notice))
            started.set()
            assert release.wait(2)
            return "delivered", None, "outbox-blocked"

    transport = BlockingTransport()
    outcome = []
    worker = threading.Thread(
        target=lambda: outcome.append(sup.process_notices(roster("idle", 7), transport, 2_100)))
    worker.start()
    assert started.wait(2)
    direct = TeamExclusion(_root / "dev-supervisor.lock")
    assert not direct.acquire()
    contender = Supervisor(_root)
    assert not contender.claim_authority(pid=os.getpid() + 1000, now_ms=2_110)
    release.set()
    worker.join(2)
    assert not worker.is_alive()
    assert len(transport.calls) == 1
    state = sup.snapshot()
    assert state["fencing_token"] == 1
    assert state["authority"]["pid"] == os.getpid()


def test_os_lock_blocks_a_real_subprocess_contender(tmp_path: Path):
    if os.name != "posix":
        pytest.skip("Linux POSIX verification only; no Windows claim")
    lock_path = tmp_path / "team.lock"
    child = subprocess.Popen([
        sys.executable, "-c",
        "import sys,time;sys.path.insert(0,sys.argv[1]);"
        "from synthetic_lifecycle import TeamExclusion;"
        "x=TeamExclusion(sys.argv[2]);assert x.acquire();print('locked',flush=True);time.sleep(3)",
        str(Path(__file__).parent), str(lock_path),
    ], stdout=subprocess.PIPE, text=True)
    try:
        assert child.stdout and child.stdout.readline().strip() == "locked"
        contender = TeamExclusion(lock_path)
        assert not contender.acquire()
    finally:
        child.kill()
        child.wait()
    released = TeamExclusion(lock_path)
    assert released.acquire()
    released.release()


def test_live_hung_holder_blocks_takeover_without_side_effects(tmp_path: Path):
    root = tmp_path / "scratch"
    first = Supervisor(root)
    assert first.claim_authority(pid=os.getpid(), now_ms=1)
    second = Supervisor(root, alive=lambda pid: True)
    assert not second.claim_authority(pid=os.getpid() + 9999, now_ms=2)
    state = second.snapshot()
    assert state["authority"]["pid"] == os.getpid()
    assert any(alert["type"] == "authority-blocked" for alert in state["alerts"])


@pytest.mark.parametrize("crash", ["before-transport", "after-transport"])
def test_process_death_reconciles_orphaned_claim_uncertain(case, crash):
    sup, root = case
    ids = finish_work(sup)
    state = json.loads((root / "supervisor-state.json").read_text())
    state["authority"]["pid"] = 999_999
    state["notices"][ids[0]]["state"] = "claimed"
    state["notices"][ids[0]].setdefault("attempts", []).append({"result": "claimed", "crash": crash})
    (root / "supervisor-state.json").write_text(json.dumps(state))

    replacement = Supervisor(root, alive=lambda pid: False)
    assert replacement.claim_authority(pid=os.getpid(), now_ms=3_000)
    notice = replacement.snapshot()["notices"][ids[0]]
    assert notice["state"] == "uncertain"
    assert notice["recovery_suppressed"] is True
    transport = FakeTransport()
    assert replacement.process_notices(roster("idle", 7), transport, 3_100) == []
    assert transport.calls == []


def test_stale_authority_token_and_unreadable_state_fail_closed(case):
    sup, root = case
    finish_work(sup)
    state_path = root / "supervisor-state.json"
    state = json.loads(state_path.read_text())
    state["authority"]["fencing_token"] = 999
    state_path.write_text(json.dumps(state))
    transport = FakeTransport()
    assert sup.process_notices(roster("idle", 7), transport, 2_100) == []
    assert transport.calls == []

    state_path.write_text("{not json")
    assert not sup.claim_authority(pid=os.getpid(), now_ms=3_000)

@pytest.mark.parametrize("drift", ["task", "turn", "state", "missing", "late-result"])
def test_source_drift_refuses_notice(case, drift):
    sup, _root = case
    ids = finish_work(sup)
    rows = roster("idle", 7)
    if drift == "task":
        rows[0]["dispatch"] = dict(dispatch(), task_id="Q-new", outbox_id="new-dispatch")
        sup.process_events("epoch-1", [event(110, rows[0], "working", 8)], 2100, rows)
    elif drift == "turn":
        rows[0]["turn"] = 8
    elif drift == "state":
        rows[0]["state"] = "working"
    elif drift == "missing":
        rows = rows[1:]
        sup.connect_snapshot("epoch-2", 200, rows, 2100)
        assert sup.snapshot()["seats"]["cloud2"]["result"]["state"] == "pending-result"
        assert sup.recheck_result("cloud2", {}, 2150, rows) == "missing"
    else:
        exact = {"generation": rows[0], "task_id": "Q-2018", "dispatch_outbox_id": "dispatch-1",
                 "turn": 7, "receipt": "late-result"}
        assert sup.recheck_result("cloud2", exact, 2100, rows) == "done"
    transport = FakeTransport()
    assert sup.process_notices(rows, transport, 2200) == []
    assert transport.calls == []
    assert sup.snapshot()["notices"][ids[0]]["state"] == "stale-source"


def test_stale_authority_cannot_mutate_durable_state(case):
    old, root = case
    finish_work(old)
    new = Supervisor(root)
    assert new.claim_authority(now_ms=2100)
    before = (root / "supervisor-state.json").read_bytes()
    old.close(2200)
    assert (root / "supervisor-state.json").read_bytes() == before
    old.connect_snapshot("stale", 999, [], 2200)
    assert (root / "supervisor-state.json").read_bytes() == before
    old.process_events("epoch-1", [{"type": "missed"}], 2200)
    assert (root / "supervisor-state.json").read_bytes() == before
    old.degrade("stale", 2200)
    old.recheck_result("cloud2", {}, 2200, roster())
    assert not old.set_park("cloud2", True, {"role": "lead", "verified": True}, "stale", roster()[0], 2200)
    assert (root / "supervisor-state.json").read_bytes() == before


def test_snapshot_dispatch_change_resets_work_without_refreshing_same_dispatch_deadline(case):
    sup, _root = case
    ids = finish_work(sup)
    rows = roster("idle", 7)
    rows[0]["dispatch"]["work_deadline_ms"] += 100_000
    original = sup.snapshot()["seats"]["cloud2"]["dispatch"]["work_deadline_ms"]
    sup.connect_snapshot("epoch-2", 200, rows, 2100)
    assert sup.snapshot()["seats"]["cloud2"]["dispatch"]["work_deadline_ms"] == original
    rows[0]["dispatch"]["outbox_id"] = "new-dispatch"
    sup.connect_snapshot("epoch-3", 300, rows, 2200)
    assert sup.snapshot()["seats"]["cloud2"]["result"]["state"] == "none"
    transport = FakeTransport()
    assert sup.process_notices(rows, transport, 2300) == []
    assert transport.calls == []
    assert sup.snapshot()["notices"][ids[0]]["state"] == "stale-source"

def test_takeover_requires_fresh_snapshot_before_ready_notice(case):
    old, root = case
    ids = finish_work(old)
    new = Supervisor(root)
    assert new.claim_authority(now_ms=2100)
    rows = roster("idle", 7)
    transport = FakeTransport()
    assert new.process_notices(rows, transport, 2200) == []
    assert transport.calls == []
    assert new.snapshot()["notices"][ids[0]]["state"] == "ready"
    new.connect_snapshot("epoch-1", 200, rows, 2250)
    assert new.process_notices(rows, transport, 2260) == []
    new.connect_snapshot("epoch-2", 200, rows, 2300)
    assert new.process_notices(rows, transport, 2400) == ids
    assert len(transport.calls) == 1
