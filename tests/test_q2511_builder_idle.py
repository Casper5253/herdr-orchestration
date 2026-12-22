"""Focused synthetic tests for the Q-2511 corrected pure builder idle core and adapter.

Everything is fake: fixed aware clocks, in-memory dicts, no files, no host, no
providers, no Jotarium. Fixtures follow the evidence schema traced in the cloud
evidence report: receipts are pre-redacted outcome rows, queue facts are counts,
coverage/split rows mirror busy_minutes shapes.
"""
from __future__ import annotations

import datetime as dt

import pytest

from hx import builder_idle
from hx.builder_idle import BuilderIdleTracker, assess_builder, build_observation

UTC = dt.timezone.utc
T0 = dt.datetime(2026, 12, 22, 12, 0, tzinfo=UTC)


def iso(moment: dt.datetime) -> str:
    return moment.isoformat()


POLICY = {
    "team_v1": {
        "sol-orch": {"kind": "codex", "space": "Leads"},
        "opencode": {"kind": "opencode", "space": "OpenCode"},
        "opencode1": {"kind": "opencode", "pod": "1", "parent": "sol1"},
        "opencode2": {"kind": "opencode", "pod": "2", "parent": "sol2"},
        "devin1": {"kind": "devin", "pod": "1", "parent": "sol1"},
        "devin2": {"kind": "devin", "pod": "2", "parent": "sol2"},
        "cloud1": {"kind": "devin", "space": "Pod 1", "parent": "sol1"},
        "cloud2": {"kind": "devin", "space": "Pod 2", "parent": "sol2"},
    },
}


def member(role: str, *, team: str = "dev", status: str = "idle", session: str = "s-1") -> dict:
    return {
        "team": team, "role": role, "name": f"{team}-{role}", "kind": "devin",
        "status": status, "session_id": session, "address": f"t-{role}",
        "turn": 3, "created_ms": 1000, "pid": 500,
    }


_RECEIPT_SEQ = [0]


def receipt(name: str, state: str, at: dt.datetime, reason: str | None = None,
            session: str | None = "s-1", message_id: str | None = None) -> dict:
    if message_id is None:
        _RECEIPT_SEQ[0] += 1
        message_id = f"m-{_RECEIPT_SEQ[0]}"
    return {"state": state, "at": iso(at), "reason": reason, "target": name,
            "session_id": session, "id": message_id,
            "evidence_pointer": f"outbox/{state}-1.json"}


def queue_facts(open_eligible: int, assigned: int, at: dt.datetime,
                team: str = "dev") -> dict:
    return {"open_eligible": open_eligible, "assigned_to_builder": assigned,
            "at": iso(at), "team": team}


# ---------------------------------------------------------------- job 1: core


def test_builder_roles_from_policy_team_qualified_and_no_flying():
    roles = builder_idle.builder_roles(POLICY)
    assert "opencode" not in roles
    assert {"opencode1", "opencode2", "devin1", "devin2", "cloud1", "cloud2"} <= set(roles)
    assert "sol-orch" not in roles
    row = assess_builder("dev", "opencode1", None, T0)
    assert row["team"] == "dev" and row["role"] == "opencode1" and row["name"] == "dev-opencode1"


def test_uncertain_only_evidence_is_unknown_never_accessibility():
    observation = {
        "uncertain": True, "idle_since": iso(T0 - dt.timedelta(minutes=30)),
        "evidence_at": iso(T0 - dt.timedelta(seconds=30)), "status": "idle",
    }
    cause, detail = builder_idle.classify_idle(observation)
    assert cause == "unknown" and "not proof" in detail
    row = assess_builder("dev", "devin1", observation, T0)
    assert row["cause"] == "unknown"
    assert row["defect_key"] is None
    assert row["positive"] is False


def test_positive_failure_evidence_establishes_accessibility():
    for flag in ("refusal", "stuck", "admission_blocked", "attach_blocked"):
        observation = {flag: True, "idle_since": iso(T0 - dt.timedelta(minutes=30)),
                       "evidence_at": iso(T0 - dt.timedelta(seconds=30)), "status": "idle"}
        cause, _detail = builder_idle.classify_idle(observation)
        assert cause == "accessibility", flag
        row = assess_builder("dev", "devin1", observation, T0)
        assert row["positive"] is True
        assert row["defect_key"] == "dev:devin1:accessibility"


def test_working_minutes_come_from_split_row_and_unknown_coverage_is_honest():
    observation = {
        "status": "working", "evidence_at": iso(T0),
        "split_row": {"minutes": 42.5}, "coverage": {"state": "complete"},
    }
    row = assess_builder("dev", "devin1", observation, T0)
    assert row["working_minutes"] == 42.5
    observation["coverage"] = {"state": "unknown", "reason": "missing session identity"}
    row = assess_builder("dev", "devin1", observation, T0)
    assert row["working_minutes"] is None
    assert row["coverage_unknown"] == "missing session identity"
    observation["coverage"] = {"state": "incomplete", "reason": "malformed or unproven session identity"}
    row = assess_builder("dev", "devin1", observation, T0)
    assert row["working_minutes"] is None
    del observation["coverage"]
    row = assess_builder("dev", "devin1", observation, T0)
    assert row["working_minutes"] is None


def test_ten_minute_boundary_inclusive_and_no_notice_below():
    tracker = BuilderIdleTracker("dev", POLICY)
    idle_start = T0 - dt.timedelta(minutes=10)
    observations = {
        role: {"refusal": True, "idle_since": iso(idle_start),
               "evidence_at": iso(T0), "status": "idle", "episode": "ep-1"}
        for role in builder_idle.builder_roles(POLICY)
    }
    snapshot = tracker.observe(T0, observations)
    noticed = [role for role, row in snapshot["builders"].items() if row["notify_director"]]
    assert noticed == sorted(builder_idle.builder_roles(POLICY))
    before = tracker.observe(T0 - dt.timedelta(seconds=1), {})
    assert before["builders"]


def test_below_threshold_never_notifies():
    row = assess_builder("dev", "devin1", {
        "refusal": True, "idle_since": iso(T0 - dt.timedelta(minutes=9, seconds=59)),
        "evidence_at": iso(T0), "status": "idle"}, T0)
    assert row["director_notice"] is False
    assert row["defect_key"] is None


def test_occurrence_key_stable_per_episode_not_per_poll():
    tracker = BuilderIdleTracker("dev", POLICY)
    observation = {"refusal": True, "idle_since": iso(T0 - dt.timedelta(minutes=30)),
                   "evidence_at": iso(T0), "status": "idle", "episode": "ep-9"}
    keys = []
    for minute in range(3):
        moment = T0 + dt.timedelta(minutes=minute)
        observation["evidence_at"] = iso(moment)
        snapshot = tracker.observe(moment, {"devin1": dict(observation)})
        row = snapshot["builders"]["devin1"]
        keys.append(row["occurrence_key"])
    assert keys[0] is not None and len(set(keys)) == 1
    first = tracker.history[0]["builders"]["devin1"]
    assert first["notify_director"] is True
    assert all(not snap["builders"]["devin1"]["notify_director"] for snap in tracker.history[1:])


def test_unknown_sustained_idle_pins_stable_occurrence_key_when_evidence_flows():
    tracker = BuilderIdleTracker("dev", POLICY)
    keys = []
    for minute in range(3):
        moment = T0 + dt.timedelta(minutes=minute)
        observation = {
            "reachable": True, "queued_eligible": False,
            "evidence_at": iso(moment), "status": "idle",
        }
        # no idle_since and no episode: unknown start, but fresh evidence each poll
        snapshot = tracker.observe(moment, {"devin1": dict(observation)})
        keys.append(snapshot["builders"]["devin1"]["occurrence_key"])
    assert keys[0] is not None
    assert len(set(keys)) == 1, keys


def test_unknown_without_any_anchor_or_fresh_evidence_has_no_key():
    tracker = BuilderIdleTracker("dev", POLICY)
    snapshot = tracker.observe(T0, {"devin1": {"status": "idle"}})
    assert snapshot["builders"]["devin1"]["occurrence_key"] is None


def test_defect_resolution_is_cause_specific_not_any_working():
    tracker = BuilderIdleTracker("dev", POLICY)
    routing_obs = {"reachable": True, "queued_eligible": True, "assigned": False,
                   "unassigned": True, "idle_since": iso(T0 - dt.timedelta(minutes=30)),
                   "evidence_at": iso(T0), "status": "idle", "episode": "ep-r"}
    tracker.observe(T0, {"devin1": dict(routing_obs)})
    defect = tracker.defects["dev:devin1:routing"]
    assert defect["status"] == "open"
    # bare working without queue evidence proves nothing about the queue:
    # the routing defect must survive an unrelated work resumption.
    working_obs = {"status": "working", "evidence_at": iso(T0 + dt.timedelta(minutes=1))}
    tracker.observe(T0 + dt.timedelta(minutes=1), {"devin1": dict(working_obs)})
    assert tracker.defects["dev:devin1:routing"]["status"] == "open"
    # queue evidence clearing the cause (work now assigned) resolves it.
    assigned_obs = {"reachable": True, "queued_eligible": True, "assigned": True,
                    "status": "working", "evidence_at": iso(T0 + dt.timedelta(minutes=2))}
    tracker.observe(T0 + dt.timedelta(minutes=2), {"devin1": dict(assigned_obs)})
    assert tracker.defects["dev:devin1:routing"]["status"] == "resolved"
    # accessibility defects DO resolve on verified working: a live turn with
    # bound session is positive proof the seat is reachable — but not while
    # failure flags are still present in the same evidence.
    tracker2 = BuilderIdleTracker("dev", POLICY)
    acc_obs = {"refusal": True, "idle_since": iso(T0 - dt.timedelta(minutes=30)),
               "evidence_at": iso(T0), "status": "idle", "episode": "ep-a"}
    tracker2.observe(T0, {"devin1": dict(acc_obs)})
    assert tracker2.defects["dev:devin1:accessibility"]["status"] == "open"
    still_failing = {"status": "working", "refusal": True,
                     "evidence_at": iso(T0 + dt.timedelta(minutes=1))}
    tracker2.observe(T0 + dt.timedelta(minutes=1), {"devin1": dict(still_failing)})
    assert tracker2.defects["dev:devin1:accessibility"]["status"] == "open"
    tracker2.observe(T0 + dt.timedelta(minutes=2), {"devin1": dict(working_obs)})
    assert tracker2.defects["dev:devin1:accessibility"]["status"] == "resolved"


def test_recurrence_counts_once_per_episode_and_reopens_after_resolution():
    tracker = BuilderIdleTracker("dev", POLICY)
    for episode in ("ep-1", "ep-1", "ep-2"):
        moment = T0 + dt.timedelta(minutes=len(tracker.history))
        obs = {"refusal": True, "idle_since": iso(moment - dt.timedelta(minutes=30)),
               "evidence_at": iso(moment), "status": "idle", "episode": episode}
        tracker.observe(moment, {"devin1": dict(obs)})
    defect = tracker.defects["dev:devin1:accessibility"]
    assert defect["recurrences"] == 2


def test_no_work_is_never_a_defect_and_never_escalates():
    tracker = BuilderIdleTracker("dev", POLICY)
    obs = {"reachable": True, "queued_eligible": False,
           "idle_since": iso(T0 - dt.timedelta(hours=3)),
           "evidence_at": iso(T0), "status": "idle", "episode": "ep-nw"}
    snapshot = tracker.observe(T0, {"devin1": dict(obs)})
    row = snapshot["builders"]["devin1"]
    assert row["cause"] == "no-work"
    assert row["defect_key"] is None
    assert tracker.defects == {}


def test_stale_evidence_is_unknown_but_still_notifies_with_idle_anchor():
    tracker = BuilderIdleTracker("dev", POLICY)
    obs = {"idle_since": iso(T0 - dt.timedelta(minutes=30)), "status": "idle",
           "evidence_at": iso(T0 - dt.timedelta(minutes=10))}
    snapshot = tracker.observe(T0, {"devin1": dict(obs)})
    row = snapshot["builders"]["devin1"]
    assert row["cause"] == "unknown"
    assert "stale" in row["cause_detail"]
    assert row["director_notice"] is True
    assert row["notify_director"] is True
    assert row["occurrence_key"] is not None


# ------------------------------------------------------------- job 2: adapter


def test_adapter_accessibility_from_positive_failed_receipt():
    name = "dev-devin1"
    obs = build_observation("dev", "devin1", now=T0,
                            member=member("devin1"),
                            receipts=[receipt(name, "failed", T0 - dt.timedelta(minutes=5),
                                              "refused: v1 route")],
                            idle_since=iso(T0 - dt.timedelta(minutes=30)))
    assert obs.get("refusal") is True
    assert "uncertain" not in obs
    row = assess_builder("dev", "devin1", obs, T0)
    assert row["cause"] == "accessibility"


def test_adapter_routing_from_queue_facts_with_reachability_proof():
    name = "dev-devin1"
    obs = build_observation("dev", "devin1", now=T0,
                            member=member("devin1"),
                            receipts=[receipt(name, "delivered", T0 - dt.timedelta(minutes=3))],
                            queue=queue_facts(2, 0, T0 - dt.timedelta(minutes=1)),
                            idle_since=iso(T0 - dt.timedelta(minutes=30)))
    assert obs.get("reachable") is True
    assert obs.get("queued_eligible") is True and obs.get("unassigned") is True
    row = assess_builder("dev", "devin1", obs, T0)
    assert row["cause"] == "routing"


def test_adapter_no_work_when_queue_empty():
    name = "dev-devin1"
    obs = build_observation("dev", "devin1", now=T0,
                            member=member("devin1"),
                            receipts=[receipt(name, "delivered", T0 - dt.timedelta(minutes=3))],
                            queue=queue_facts(0, 0, T0 - dt.timedelta(minutes=1)),
                            idle_since=iso(T0 - dt.timedelta(minutes=30)))
    row = assess_builder("dev", "devin1", obs, T0)
    assert row["cause"] == "no-work"


def test_adapter_unknown_when_no_reachability_evidence():
    obs = build_observation("dev", "devin1", now=T0,
                            member=member("devin1"), receipts=[],
                            queue=queue_facts(0, 0, T0 - dt.timedelta(minutes=1)),
                            idle_since=iso(T0 - dt.timedelta(minutes=30)))
    assert "reachable" not in obs
    row = assess_builder("dev", "devin1", obs, T0)
    assert row["cause"] == "unknown"


def test_adapter_uncertain_receipt_never_becomes_failure():
    name = "dev-devin1"
    obs = build_observation("dev", "devin1", now=T0,
                            member=member("devin1"),
                            receipts=[receipt(name, "uncertain", T0 - dt.timedelta(minutes=5))],
                            idle_since=iso(T0 - dt.timedelta(minutes=30)))
    assert obs.get("uncertain") is True
    assert "refusal" not in obs and "stuck" not in obs
    row = assess_builder("dev", "devin1", obs, T0)
    assert row["cause"] == "unknown"


def test_adapter_failed_without_refusal_reason_is_not_positive():
    name = "dev-devin1"
    obs = build_observation("dev", "devin1", now=T0,
                            member=member("devin1"),
                            receipts=[receipt(name, "failed", T0 - dt.timedelta(minutes=5),
                                              "transport exploded unclear")],
                            idle_since=iso(T0 - dt.timedelta(minutes=30)))
    assert "refusal" not in obs


def test_adapter_drops_unbound_mistimed_and_cross_team_receipts():
    name = "dev-devin1"
    foreign = receipt("other-devin1", "failed", T0 - dt.timedelta(minutes=5), "refused: x")
    timeless = {"state": "failed", "reason": "refused: x", "target": name}
    future = receipt(name, "delivered", T0 + dt.timedelta(minutes=5))
    naive = {"state": "delivered", "at": "2026-12-22 11:55:00", "target": name}
    obs = build_observation("dev", "devin1", now=T0,
                            member=member("devin1"),
                            receipts=[foreign, timeless, future, naive],
                            idle_since=iso(T0 - dt.timedelta(minutes=30)))
    assert "refusal" not in obs and "reachable" not in obs


def test_adapter_rejects_cross_team_member_binding():
    obs = build_observation("dev", "devin1", now=T0,
                            member=member("devin1", team="other"),
                            receipts=[], idle_since=iso(T0 - dt.timedelta(minutes=30)))
    assert obs["status"] == "unknown"
    wrong_name = dict(member("devin1"), name="dev-custom")
    obs = build_observation("dev", "devin1", now=T0, member=wrong_name,
                            receipts=[], idle_since=iso(T0 - dt.timedelta(minutes=30)))
    assert obs["status"] == "unknown"


def test_adapter_never_derives_idle_since_from_receipts():
    name = "dev-devin1"
    obs = build_observation("dev", "devin1", now=T0,
                            member=member("devin1"),
                            receipts=[receipt(name, "delivered", T0 - dt.timedelta(hours=2))])
    assert "idle_since" not in obs


def test_adapter_stuck_pending_is_positive_but_fresh_pending_is_not():
    name = "dev-devin1"
    obs = build_observation("dev", "devin1", now=T0,
                            member=member("devin1"),
                            receipts=[receipt(name, "pending", T0 - dt.timedelta(minutes=20))],
                            idle_since=iso(T0 - dt.timedelta(minutes=30)))
    assert obs.get("stuck") is True
    obs = build_observation("dev", "devin1", now=T0,
                            member=member("devin1"),
                            receipts=[receipt(name, "pending", T0 - dt.timedelta(minutes=2))],
                            idle_since=iso(T0 - dt.timedelta(minutes=30)))
    assert "stuck" not in obs


def test_adapter_evidence_at_is_newest_valid_evidence_and_split_passes_through():
    name = "dev-devin1"
    obs = build_observation("dev", "devin1", now=T0,
                            member=member("devin1"),
                            receipts=[receipt(name, "delivered", T0 - dt.timedelta(minutes=4)),
                                      receipt(name, "delivered", T0 - dt.timedelta(minutes=9))],
                            coverage={"state": "complete", "seat": "devin1", "as_of": "2026-12-22"},
                            split_row={"minutes": 17.25, "seat": "devin1", "as_of": "2026-12-22"},
                            idle_since=iso(T0 - dt.timedelta(minutes=30)))
    assert obs["evidence_at"] == iso(T0)  # the member read happens at observation time
    row = assess_builder("dev", "devin1", obs, T0)
    assert row["working_minutes"] == 17.25


def test_adapter_rows_carry_no_message_text_or_rules_content():
    name = "dev-devin1"
    dirty = receipt(name, "failed", T0 - dt.timedelta(minutes=5), "refused: x")
    dirty["body"] = "secret message text"
    dirty["text"] = "wire text"
    dirty["rules"] = "deny everything"
    obs = build_observation("dev", "devin1", now=T0,
                            member=member("devin1"), receipts=[dirty],
                            idle_since=iso(T0 - dt.timedelta(minutes=30)))
    serialized = str(obs) + str(assess_builder("dev", "devin1", obs, T0))
    assert "secret message text" not in serialized
    assert "wire text" not in serialized
    assert "deny everything" not in serialized


def test_naive_or_missing_time_raises_or_degrades_honestly():
    with pytest.raises(ValueError):
        assess_builder("dev", "devin1", {}, dt.datetime(2026, 12, 22, 12, 0))
    with pytest.raises(ValueError):
        build_observation("dev", "devin1", now=dt.datetime(2026, 12, 22, 12, 0))


# ------------------------------------------------------- HOLD job 1 regressions


def test_adapter_working_without_session_is_never_positive():
    obs = build_observation("dev", "devin1", now=T0,
                            member=member("devin1", status="working", session=None))
    assert obs["status"] != "working"
    row = assess_builder("dev", "devin1", obs, T0)
    assert row["cause"] != "working" or row["positive"] is False


def test_adapter_receipts_from_replaced_session_are_dropped():
    name = "dev-devin1"
    old_gen = receipt(name, "failed", T0 - dt.timedelta(minutes=5), "refused: x", session="s-old")
    obs = build_observation("dev", "devin1", now=T0,
                            member=member("devin1", session="s-new"),
                            receipts=[old_gen],
                            idle_since=iso(T0 - dt.timedelta(minutes=30)))
    assert "refusal" not in obs and "reachable" not in obs


def test_adapter_receipts_unbindable_without_member_session():
    name = "dev-devin1"
    delivered = receipt(name, "delivered", T0 - dt.timedelta(minutes=2), session=None)
    obs = build_observation("dev", "devin1", now=T0,
                            member=member("devin1", session=None),
                            receipts=[delivered],
                            idle_since=iso(T0 - dt.timedelta(minutes=30)))
    assert "reachable" not in obs


def test_adapter_stale_refusal_is_history_not_current_accessibility():
    name = "dev-devin1"
    old_failure = receipt(name, "failed", T0 - dt.timedelta(hours=2), "refused: x")
    obs = build_observation("dev", "devin1", now=T0,
                            member=member("devin1"),
                            receipts=[old_failure],
                            idle_since=iso(T0 - dt.timedelta(minutes=30)))
    assert "refusal" not in obs


def test_adapter_unrelated_newer_message_never_cancels_refusal():
    name = "dev-devin1"
    failure = receipt(name, "failed", T0 - dt.timedelta(minutes=8), "refused: x",
                      message_id="m-fail")
    unrelated = receipt(name, "delivered", T0 - dt.timedelta(minutes=5),
                        message_id="m-other")
    obs = build_observation("dev", "devin1", now=T0,
                            member=member("devin1"),
                            receipts=[failure, unrelated],
                            idle_since=iso(T0 - dt.timedelta(minutes=30)))
    assert obs.get("refusal") is True
    assert obs.get("reachable") is True  # fresh delivery still proves reachability


def test_adapter_same_message_later_delivery_supersedes_refusal():
    name = "dev-devin1"
    failure = receipt(name, "failed", T0 - dt.timedelta(minutes=8), "refused: x",
                      message_id="m-same")
    redelivered = receipt(name, "delivered", T0 - dt.timedelta(minutes=5),
                          message_id="m-same")
    obs = build_observation("dev", "devin1", now=T0,
                            member=member("devin1"),
                            receipts=[failure, redelivered],
                            idle_since=iso(T0 - dt.timedelta(minutes=30)))
    assert "refusal" not in obs
    assert obs.get("reachable") is True


def test_adapter_pending_never_survives_its_own_delivered_transition():
    name = "dev-devin1"
    # history-shaped input: both transitions of the same message supplied
    pending = receipt(name, "pending", T0 - dt.timedelta(minutes=40), message_id="m-hist")
    delivered = receipt(name, "delivered", T0 - dt.timedelta(minutes=10), message_id="m-hist")
    obs = build_observation("dev", "devin1", now=T0,
                            member=member("devin1"),
                            receipts=[pending, delivered],
                            idle_since=iso(T0 - dt.timedelta(minutes=30)))
    assert "stuck" not in obs
    assert obs.get("reachable") is True


def test_adapter_uncertain_never_survives_its_own_resolution_and_stale_uncertain_drops():
    name = "dev-devin1"
    uncertain_old = receipt(name, "uncertain", T0 - dt.timedelta(minutes=30), message_id="m-u")
    delivered = receipt(name, "delivered", T0 - dt.timedelta(minutes=10), message_id="m-u")
    obs = build_observation("dev", "devin1", now=T0,
                            member=member("devin1"),
                            receipts=[uncertain_old, delivered],
                            idle_since=iso(T0 - dt.timedelta(minutes=30)))
    assert "uncertain" not in obs
    stale_uncertain = receipt(name, "uncertain", T0 - dt.timedelta(hours=2), message_id="m-u2")
    obs = build_observation("dev", "devin1", now=T0,
                            member=member("devin1"),
                            receipts=[stale_uncertain],
                            idle_since=iso(T0 - dt.timedelta(minutes=30)))
    assert "uncertain" not in obs


def test_adapter_receipt_without_message_id_is_dropped():
    name = "dev-devin1"
    no_id = {"state": "failed", "at": iso(T0 - dt.timedelta(minutes=5)),
             "reason": "refused: x", "target": name, "session_id": "s-1"}
    obs = build_observation("dev", "devin1", now=T0,
                            member=member("devin1"), receipts=[no_id],
                            idle_since=iso(T0 - dt.timedelta(minutes=30)))
    assert "refusal" not in obs


def test_adapter_idle_anchor_from_replaced_session_generation_is_dropped():
    name = "dev-devin1"
    foreign_member = member("devin1")
    foreign_member["created_ms"] = int((T0 - dt.timedelta(minutes=10)).timestamp() * 1000)
    obs = build_observation("dev", "devin1", now=T0,
                            member=foreign_member,
                            receipts=[receipt(name, "delivered", T0 - dt.timedelta(minutes=2))],
                            idle_since=iso(T0 - dt.timedelta(minutes=30)))
    assert "idle_since" not in obs
    same_gen = build_observation("dev", "devin1", now=T0,
                                 member=member("devin1"),
                                 receipts=[receipt(name, "delivered", T0 - dt.timedelta(minutes=2))],
                                 idle_since=iso(T0 - dt.timedelta(minutes=30)))
    assert "idle_since" in same_gen


def test_adapter_split_row_requires_seat_and_window_provenance():
    name = "dev-devin1"
    for bad in ({"minutes": 30},  # no seat, no window
                {"minutes": 30, "seat": "opencode1", "as_of": "2026-12-22"},  # foreign seat
                {"minutes": 30, "seat": "devin1"},  # no window annotation
                {"minutes": 30, "seat": "devin1", "as_of": "2026-12-21"}):  # mismatched window
        obs = build_observation("dev", "devin1", now=T0,
                                member=member("devin1"),
                                coverage={"state": "complete", "seat": "devin1",
                                          "as_of": "2026-12-22"},
                                split_row=bad,
                                idle_since=iso(T0 - dt.timedelta(minutes=30)))
        assert "split_row" not in obs, bad
    good = {"minutes": 30, "seat": "devin1", "as_of": "2026-12-22"}
    obs = build_observation("dev", "devin1", now=T0,
                            member=member("devin1"),
                            coverage={"state": "complete", "seat": "devin1",
                                      "as_of": "2026-12-22"},
                            split_row=good,
                            idle_since=iso(T0 - dt.timedelta(minutes=30)))
    assert obs.get("split_row", {}).get("minutes") == 30


def test_adapter_stuck_pending_is_current_unresolved_proof_even_with_newer_delivery():
    name = "dev-devin1"
    pending = receipt(name, "pending", T0 - dt.timedelta(minutes=30))
    delivered = receipt(name, "delivered", T0 - dt.timedelta(minutes=5))
    obs = build_observation("dev", "devin1", now=T0,
                            member=member("devin1"),
                            receipts=[pending, delivered],
                            idle_since=iso(T0 - dt.timedelta(minutes=30)))
    assert obs.get("stuck") is True


def test_adapter_unrelated_receipt_does_not_refresh_stale_refusal():
    name = "dev-devin1"
    old_failure = receipt(name, "failed", T0 - dt.timedelta(hours=2), "refused: x")
    unrelated = receipt(name, "cancelled", T0 - dt.timedelta(minutes=1))
    obs = build_observation("dev", "devin1", now=T0,
                            member=member("devin1"),
                            receipts=[old_failure, unrelated],
                            idle_since=iso(T0 - dt.timedelta(minutes=30)))
    assert "refusal" not in obs


def test_adapter_stale_queue_evidence_yields_no_queue_facts():
    name = "dev-devin1"
    obs = build_observation("dev", "devin1", now=T0,
                            member=member("devin1"),
                            receipts=[receipt(name, "delivered", T0 - dt.timedelta(minutes=2))],
                            queue=queue_facts(2, 0, T0 - dt.timedelta(hours=1)),
                            idle_since=iso(T0 - dt.timedelta(minutes=30)))
    assert "queued_eligible" not in obs and "assigned" not in obs


def test_adapter_foreign_queue_evidence_is_dropped():
    name = "dev-devin1"
    obs = build_observation("dev", "devin1", now=T0,
                            member=member("devin1"),
                            receipts=[receipt(name, "delivered", T0 - dt.timedelta(minutes=2))],
                            queue=queue_facts(2, 0, T0, team="other"),
                            idle_since=iso(T0 - dt.timedelta(minutes=30)))
    assert "queued_eligible" not in obs


def test_adapter_queue_without_timestamp_yields_unknown():
    name = "dev-devin1"
    obs = build_observation("dev", "devin1", now=T0,
                            member=member("devin1"),
                            receipts=[receipt(name, "delivered", T0 - dt.timedelta(minutes=2))],
                            queue={"open_eligible": 2, "assigned_to_builder": 0},
                            idle_since=iso(T0 - dt.timedelta(minutes=30)))
    assert "queued_eligible" not in obs


def test_adapter_foreign_coverage_is_dropped_and_malformed_state_never_publishes():
    name = "dev-devin1"
    obs = build_observation("dev", "devin1", now=T0,
                            member=member("devin1"),
                            coverage={"state": "complete", "seat": "opencode1"},
                            split_row={"minutes": 30, "seat": "devin1", "as_of": "2026-12-22"},
                            idle_since=iso(T0 - dt.timedelta(minutes=30)))
    assert "coverage" not in obs
    obs = build_observation("dev", "devin1", now=T0,
                            member=member("devin1"),
                            coverage={"state": "garbage-invented", "seat": "devin1"},
                            split_row={"minutes": 30, "seat": "devin1", "as_of": "2026-12-22"},
                            idle_since=iso(T0 - dt.timedelta(minutes=30)))
    row = assess_builder("dev", "devin1", obs, T0)
    assert row["working_minutes"] is None


def test_coverage_malformed_state_never_publishes_minutes_direct():
    for bad in ("unknown", "incomplete", "garbage", "", None):
        observation = {"status": "working", "evidence_at": iso(T0),
                       "split_row": {"minutes": 10},
                       "coverage": {"state": bad, "reason": "x"}}
        row = assess_builder("dev", "devin1", observation, T0)
        assert row["working_minutes"] is None, bad
    observation["coverage"] = {"state": "complete", "reason": "ok"}
    row = assess_builder("dev", "devin1", observation, T0)
    assert row["working_minutes"] == 10


# ------------------------------------------------------- HOLD job 2 regressions


def test_one_notice_across_unknown_routing_accessibility_transitions():
    tracker = BuilderIdleTracker("dev", POLICY)
    episode = "ep-transition"
    base = {"episode": episode, "idle_since": iso(T0 - dt.timedelta(minutes=30))}
    phases = [
        {"status": "idle"},  # unknown: no reachability evidence
        {"reachable": True, "queued_eligible": True, "assigned": False,
         "unassigned": True, "status": "idle"},  # routing
        {"refusal": True, "status": "idle"},  # accessibility
    ]
    notices = []
    causes = []
    for index, phase in enumerate(phases):
        moment = T0 + dt.timedelta(minutes=index)
        obs = dict(base, **phase)
        obs["evidence_at"] = iso(moment)
        snapshot = tracker.observe(moment, {"devin1": obs})
        row = snapshot["builders"]["devin1"]
        notices.append(bool(row["notify_director"]))
        causes.append(row["cause"])
    assert causes == ["unknown", "routing", "accessibility"]
    assert sum(notices) == 1, notices
    keys = [snap["builders"]["devin1"]["occurrence_key"] for snap in tracker.history]
    assert len(set(keys)) == 1 and keys[0] is not None


def test_distinct_later_episode_earns_new_notice():
    tracker = BuilderIdleTracker("dev", POLICY)
    for episode in ("ep-a", "ep-b"):
        moment = T0 + dt.timedelta(minutes=len(tracker.history) * 5)
        obs = {"refusal": True, "episode": episode,
               "idle_since": iso(moment - dt.timedelta(minutes=30)),
               "evidence_at": iso(moment), "status": "idle"}
        snapshot = tracker.observe(moment, {"devin1": obs})
        assert snapshot["builders"]["devin1"]["notify_director"] is True


def test_occurrence_keys_restart_stable_under_identical_evidence_replay():
    def replay():
        tracker = BuilderIdleTracker("dev", POLICY)
        keys = []
        for minute in range(3):
            moment = T0 + dt.timedelta(minutes=minute)
            obs = {"reachable": True, "queued_eligible": False,
                   "evidence_at": iso(moment), "status": "idle",
                   "idle_since": iso(T0 - dt.timedelta(minutes=30))}
            snapshot = tracker.observe(moment, {"devin1": dict(obs)})
            keys.append(snapshot["builders"]["devin1"]["occurrence_key"])
        return keys

    assert replay() == replay()
    assert replay()[0] is not None


def test_assigned_but_idle_is_honest_unknown_not_no_work():
    observation = {"reachable": True, "queued_eligible": True, "assigned": True,
                   "evidence_at": iso(T0), "status": "idle",
                   "idle_since": iso(T0 - dt.timedelta(minutes=30))}
    cause, detail = builder_idle.classify_idle(observation)
    assert cause == "unknown"
    assert "assigned" in detail
