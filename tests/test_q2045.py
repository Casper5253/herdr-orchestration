import json

import pytest

from hx import fly, host, say, usage


def member(role, terminal, session="session-2045"):
    return host.Member(
        name=f"dev-{role}", team="dev", role=role, kind="codex", status="idle",
        cwd="C:\\repo", address=terminal, session_id=session,
        session_reason="synthetic verified binding", focused=None, turn=1,
    )


@pytest.fixture
def seats(monkeypatch, tmp_path):
    monkeypatch.setenv("HX_PROJECT_ROOT", str(tmp_path))
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path / "state"))
    return {
        "lead": member("lead", "t5n"),
        "astra": member("astra", "t8m"),
        "sol1": member("sol1", "t8n"),
        "sol2": member("sol2", "t8r"),
        "opencode": host.Member(
            name="dev-opencode", team="dev", role="opencode", kind="opencode", status="idle",
            cwd="C:\\repo", address="t8w", session_id="session-opencode",
            session_reason="synthetic verified binding", focused=None, turn=1,
        ),
    }


def log_events():
    path = fly._location("dev")
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def allocate_clean(seats, pod="pod1"):
    allocator = seats["astra"] if pod == "pod1" else seats["lead"]
    return fly.allocate(allocator, seats["opencode"], pod, "lead",
                        notifier=lambda target, text: ("delivered", None))


def test_naked_notice_id_is_not_delivery_proof(seats):
    calls = []

    def uncertain(target, text):
        calls.append((target, text))
        return "uncertain", "acceptance unknown"

    with pytest.raises(ValueError, match="uncertain"):
        fly.allocate(seats["astra"], seats["opencode"], "pod1", "lead", notifier=uncertain)
    intent = next(event for event in log_events() if event["action"] == "allocate-notice-intent")

    with pytest.raises(ValueError, match="proof capability|verified proof|missing capability|bare notice id"):
        fly.allocate(seats["astra"], seats["opencode"], "pod1", "lead",
                     notifier=lambda target, text: (_ for _ in ()).throw(AssertionError("replay")),
                     proof=intent["id"])
    assert calls == [("sol1", "ALLOCATE opencode pod1")]
    assert not any(event["action"] == "allocate-notice-delivered" for event in log_events())


def test_replacement_session_cannot_use_claim_idempotence_or_release(seats):
    allocate_clean(seats, "pod2")
    claimed = dict(seats["sol2"], session_id="old-session")
    fly.change("claim", claimed, seats["opencode"], "Q-9002", "lead")
    replacement = dict(seats["sol2"], session_id="replacement-session")
    calls = []

    with pytest.raises(ValueError, match="held|session|verified holder"):
        fly.change("claim", replacement, seats["opencode"], "Q-9002", "lead")
    with pytest.raises(ValueError, match="held|session|verified holder|only dev-sol2"):
        fly.release_with_notice(replacement, seats["opencode"], "completed", "lead",
                                notifier=lambda target, text: calls.append((target, text))
                                or ("delivered", None))
    assert calls == []
    held = fly.status("dev", seats["opencode"])
    assert held["holder"] == "dev-sol2"
    assert held["task"] == "Q-9002"


def test_fully_bound_dict_still_requires_verified_proof_authority(seats, monkeypatch):
    calls = []

    def uncertain(target, text):
        calls.append((target, text))
        return "uncertain", "acceptance unknown"

    with pytest.raises(ValueError, match="uncertain"):
        fly.allocate(seats["astra"], seats["opencode"], "pod1", "lead", notifier=uncertain)
    intent = next(event for event in log_events() if event["action"] == "allocate-notice-intent")
    proof = {"notice": intent["id"], "lifecycle": intent["lifecycle"], "delivered": True,
             "target": intent["target"], "text": intent["text"], "state": "delivered"}

    def forbidden(target, text):
        raise AssertionError("proof attempt replayed transport")

    with pytest.raises(ValueError, match="verified proof authority rejected|unsupported|not verified"):
        fly.allocate(seats["astra"], seats["opencode"], "pod1", "lead",
                     notifier=forbidden, proof=proof)
    monkeypatch.delattr(host, "verify_notice_receipt", raising=False)
    with pytest.raises(ValueError, match="proof capability unavailable"):
        fly.allocate(seats["astra"], seats["opencode"], "pod1", "lead",
                     notifier=forbidden, proof=proof)
    fly.allocate(seats["astra"], seats["opencode"], "pod1", "lead",
                 notifier=forbidden, proof=proof, proof_verifier=lambda proof, intent: True)
    assert calls == [("sol1", "ALLOCATE opencode pod1")]
    assert log_events()[-1]["action"] == "allocate-notice-delivered"


def test_replacement_session_cannot_use_flying_seat_route_or_replay_ownership(seats):
    allocate_clean(seats, "pod2")
    claimed = dict(seats["sol2"], session_id="old-session")
    fly.change("claim", claimed, seats["opencode"], "Q-9002", "lead")
    replacement = dict(seats["sol2"], session_id="replacement-session")
    rows = {row["name"]: row for row in seats.values()}
    policy = usage.load_policy()
    assert say._v1_route_refusal(claimed, seats["opencode"], "Continue Q-9002", policy, rows) is None
    refusal = say._v1_route_refusal(replacement, seats["opencode"], "Continue Q-9002", policy, rows)
    assert refusal and "cannot message" in refusal


def test_legacy_claim_requires_explicit_verified_reclaim_before_release(seats):
    allocate_clean(seats, "pod2")
    path = fly._location("dev")
    with path.open("a", encoding="utf-8") as rows:
        rows.write(json.dumps({
            "at": "2026-12-18T00:00:00+00:00", "action": "claim", "id": "legacy-claim",
            "by": "dev-sol2", "holder": "dev-sol2", "task": "Q-9002", "terminal": "t8r",
        }) + "\n")
    calls = []
    with pytest.raises(ValueError, match="session|verified holder|only dev-sol2"):
        fly.release_with_notice(seats["sol2"], seats["opencode"], "completed", "lead",
                                notifier=lambda target, text: calls.append((target, text))
                                or ("delivered", None))
    assert calls == []
    rows = {row["name"]: row for row in seats.values()}
    policy = usage.load_policy()
    assert say._v1_route_refusal(seats["sol2"], seats["opencode"], "Continue Q-9002", policy, rows)

    fly.change("claim", seats["sol2"], seats["opencode"], "Q-9002", "lead")
    assert say._v1_route_refusal(seats["sol2"], seats["opencode"], "Continue Q-9002", policy, rows) is None
    fly.release_with_notice(seats["sol2"], seats["opencode"], "completed", "lead",
                            notifier=lambda target, text: calls.append((target, text))
                            or ("delivered", None))
    assert calls == [("lead", "RELEASED opencode Q-9002 completed")]


def test_legacy_release_notice_can_be_recovered_only_before_any_transport(seats):
    allocate_clean(seats, "pod2")
    path = fly._location("dev")
    with path.open("a", encoding="utf-8") as rows:
        rows.write(json.dumps({
            "at": "2026-12-18T00:00:00+00:00", "action": "claim", "id": "legacy-claim",
            "by": "dev-sol2", "holder": "dev-sol2", "task": "Q-9002", "terminal": "t8r",
        }) + "\n")
    fly.change("release", seats["lead"], seats["opencode"], None, "lead")
    calls = []
    fly.release_with_notice(seats["sol2"], seats["opencode"], "completed", "lead",
                            notifier=lambda target, text: calls.append((target, text))
                            or ("delivered", None))
    assert calls == [("lead", "RELEASED opencode Q-9002 completed")]


def test_claim_and_allocation_require_verified_provider_session_evidence(seats):
    sessionless_allocator = dict(seats["astra"], session_id=None)
    with pytest.raises(ValueError, match="verified provider session"):
        fly.allocate(sessionless_allocator, seats["opencode"], "pod1", "lead",
                     notifier=lambda target, text: ("delivered", None))
    allocate_clean(seats)
    sessionless_sol = dict(seats["sol1"], session_id=None)
    with pytest.raises(ValueError, match="verified provider session"):
        fly.change("claim", sessionless_sol, seats["opencode"], "Q-9000", "lead")
    assert fly.status("dev", seats["opencode"])["holder"] is None


def test_authority_receipt_need_not_repeat_self_asserted_delivery_state(seats):
    with pytest.raises(ValueError, match="uncertain"):
        fly.allocate(seats["astra"], seats["opencode"], "pod1", "lead",
                     notifier=lambda target, text: ("uncertain", "acceptance unknown"))
    intent = next(event for event in log_events() if event["action"] == "allocate-notice-intent")
    receipt = {"notice": intent["id"], "lifecycle": intent["lifecycle"], "receipt": "authority-evidence"}
    with pytest.raises(ValueError, match="verified proof authority rejected|unsupported|not verified"):
        fly.allocate(seats["astra"], seats["opencode"], "pod1", "lead",
                     notifier=lambda target, text: (_ for _ in ()).throw(AssertionError("replay")),
                     proof=receipt)
    fly.allocate(seats["astra"], seats["opencode"], "pod1", "lead",
                 notifier=lambda target, text: (_ for _ in ()).throw(AssertionError("replay")),
                 proof=receipt, proof_verifier=lambda proof, intent: {"verified": True})
    assert log_events()[-1]["action"] == "allocate-notice-delivered"


def test_legacy_lead_hold_after_historical_releases_can_release_and_allocate(seats):
    path = fly._location("dev")
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = []
    for action, task, stamp in [("claim", "Q-2049", "08:06:01"), ("release", "Q-2049", "08:35:24"),
                                ("claim", "Q-2088", "08:35:25"), ("release", "Q-2088", "08:57:22"),
                                ("claim", "Q-1379", "08:57:24")]:
        rows.append({"at": f"2026-12-19T{stamp}+00:00", "action": action, "by": "dev-lead",
                     "holder": "dev-lead", "task": task, "terminal": "t5n"})
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    calls = []
    notifier = lambda target, text: calls.append((target, text)) or ("delivered", None)
    assert fly.status("dev", seats["opencode"])["task"] == "Q-1379"
    with pytest.raises(ValueError, match="only"):
        fly.release_with_notice(seats["sol2"], seats["opencode"], "completed", "lead", notifier=notifier)
    available = fly.release_with_notice(seats["lead"], seats["opencode"], "completed", "lead", notifier=notifier)
    assert available["holder"] is None and calls == []
    assert log_events()[:len(rows)] == rows
    assert fly.release_with_notice(seats["lead"], seats["opencode"], "completed", "lead", notifier=notifier)["holder"] is None
    assert calls == []
    fly.allocate(seats["lead"], seats["opencode"], "pod2", "lead", notifier=notifier)
    held = fly.change("claim", seats["sol2"], seats["opencode"], "Q-2004", "lead")
    assert held["holder"] == "dev-sol2" and held["task"] == "Q-2004"
    assert calls == [("sol2", "ALLOCATE opencode pod2")]


def test_unsuperseded_idless_release_remains_unreconciled(seats):
    path = fly._location("dev")
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = [{"at": "2026-12-19T08:06:01+00:00", "action": action, "by": "dev-lead",
             "holder": "dev-lead", "task": "Q-2049", "terminal": "t5n"}
            for action in ("claim", "release")]
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    with pytest.raises(ValueError, match="legacy flying-seat release needs reconciliation"):
        fly.release_with_notice(seats["lead"], seats["opencode"], "completed", "lead",
                                notifier=lambda *_: (_ for _ in ()).throw(AssertionError("replay")))
    assert log_events() == rows
