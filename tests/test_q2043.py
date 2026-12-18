import json
import threading

import pytest

from hx import fly, host, say, team_structure, usage


def member(role, terminal):
    return host.Member(
        name=f"dev-{role}", team="dev", role=role, kind="codex", status="idle",
        cwd="C:\\repo", address=terminal, session_id="session-2043",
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


def allocate_clean(seats):
    return fly.allocate(seats["astra"], seats["opencode"], "pod1", "lead",
                        notifier=lambda target, text: ("delivered", None))


def test_uncertain_release_notice_is_not_replayed_as_a_new_intent(seats):
    allocate_clean(seats)
    fly.change("claim", seats["sol1"], seats["opencode"], "Q-9000", "lead")
    calls = []

    def uncertain_then_delivered(target, text):
        calls.append((target, text))
        return ("uncertain", "acceptance unknown") if len(calls) == 1 else ("delivered", None)

    with pytest.raises(ValueError, match="acceptance unknown"):
        fly.release_with_notice(seats["sol1"], seats["opencode"], "completed", "lead",
                                notifier=uncertain_then_delivered)
    with pytest.raises(ValueError):
        fly.release_with_notice(seats["sol1"], seats["opencode"], "completed", "lead",
                                notifier=uncertain_then_delivered)
    assert calls == [("astra", "RELEASED opencode Q-9000 completed")]


def test_uncertain_allocation_notice_is_not_replayed_as_a_new_intent(seats):
    calls = []

    def uncertain_then_delivered(target, text):
        calls.append((target, text))
        return ("uncertain", "acceptance unknown") if len(calls) == 1 else ("delivered", None)

    with pytest.raises(ValueError, match="acceptance unknown"):
        fly.allocate(seats["lead"], seats["opencode"], "pod1", "lead",
                     notifier=uncertain_then_delivered)
    with pytest.raises(ValueError):
        fly.allocate(seats["lead"], seats["opencode"], "pod1", "lead",
                     notifier=uncertain_then_delivered)
    assert calls == [("sol1", "ALLOCATE opencode pod1")]


def log_events():
    path = fly._location("dev")
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def latest_intent(kind):
    prefix = f"{kind}-notice-intent"
    return next(event for event in reversed(log_events()) if event["action"] == prefix)


def delivered_proof(intent):
    return {"notice": intent["id"], "lifecycle": intent["lifecycle"], "delivered": True,
            "target": intent["target"], "text": intent["text"], "state": "delivered"}


def proof_authority(proof, intent):
    return True


def test_positive_no_attempt_allocation_retry_is_allowed_once(seats):
    calls = []

    def blocked_then_delivered(target, text):
        calls.append((target, text))
        return ("pending", "blocked") if len(calls) == 1 else ("delivered", None)

    with pytest.raises(ValueError, match="refused before transport"):
        fly.allocate(seats["astra"], seats["opencode"], "pod1", "lead", notifier=blocked_then_delivered)
    fly.allocate(seats["astra"], seats["opencode"], "pod1", "lead", notifier=blocked_then_delivered)
    assert calls == [("sol1", "ALLOCATE opencode pod1"), ("sol1", "ALLOCATE opencode pod1")]
    actions = [event["action"] for event in log_events()]
    assert actions.count("allocate") == 1
    assert actions.count("allocate-notice-unsent") == 1
    assert actions.count("allocate-notice-delivered") == 1


def test_uncertain_allocation_reconciles_with_matching_late_proof_without_replay(seats):
    calls = []

    def uncertain(target, text):
        calls.append((target, text))
        return "uncertain", "acceptance unknown"

    with pytest.raises(ValueError, match="uncertain"):
        fly.allocate(seats["astra"], seats["opencode"], "pod1", "lead", notifier=uncertain)
    intent = latest_intent("allocate")

    def forbidden(target, text):
        raise AssertionError("uncertain notice was replayed")

    with pytest.raises(ValueError, match="matched proof"):
        fly.allocate(seats["astra"], seats["opencode"], "pod1", "lead", notifier=forbidden)
    fly.allocate(seats["astra"], seats["opencode"], "pod1", "lead",
                 notifier=forbidden, proof=delivered_proof(intent), proof_verifier=proof_authority)
    assert calls == [("sol1", "ALLOCATE opencode pod1")]
    assert log_events()[-1]["action"] == "allocate-notice-delivered"


def test_replaced_allocator_identity_cannot_retry_even_a_known_no_attempt(seats):
    calls = []

    def blocked_then_delivered(target, text):
        calls.append((target, text))
        return ("pending", "blocked") if len(calls) == 1 else ("delivered", None)

    with pytest.raises(ValueError, match="refused before transport"):
        fly.allocate(seats["astra"], seats["opencode"], "pod1", "lead", notifier=blocked_then_delivered)
    replaced = dict(seats["astra"], session_id="replacement-session")
    with pytest.raises(ValueError, match="verified allocator"):
        fly.allocate(replaced, seats["opencode"], "pod1", "lead", notifier=blocked_then_delivered)
    fly.allocate(seats["astra"], seats["opencode"], "pod1", "lead", notifier=blocked_then_delivered)
    assert len(calls) == 2


def test_replaced_holder_identity_cannot_retry_even_a_known_no_attempt(seats):
    allocate_clean(seats)
    fly.change("claim", seats["sol1"], seats["opencode"], "Q-9000", "lead")
    calls = []

    def blocked_then_delivered(target, text):
        calls.append((target, text))
        return ("pending", "blocked") if len(calls) == 1 else ("delivered", None)

    with pytest.raises(ValueError, match="refused before transport"):
        fly.release_with_notice(seats["sol1"], seats["opencode"], "completed", "lead",
                                notifier=blocked_then_delivered)
    replaced = dict(seats["sol1"], session_id="replacement-session")
    with pytest.raises(ValueError, match="verified holder"):
        fly.release_with_notice(replaced, seats["opencode"], "completed", "lead",
                                notifier=blocked_then_delivered)
    fly.release_with_notice(seats["sol1"], seats["opencode"], "completed", "lead",
                            notifier=blocked_then_delivered)
    assert len(calls) == 2


def test_opus_pod2_allocation_records_verified_lead_as_release_recipient(seats):
    fly.allocate(seats["lead"], seats["opencode"], "pod2", "lead",
                 notifier=lambda target, text: ("delivered", None))
    fly.change("claim", seats["sol2"], seats["opencode"], "Q-9002", "lead")
    calls = []
    fly.release_with_notice(seats["sol2"], seats["opencode"], "accepted", "lead",
                            notifier=lambda target, text: calls.append((target, text)) or ("delivered", None))
    assert calls == [("lead", "RELEASED opencode Q-9002 accepted")]


def test_late_release_proof_is_fenced_to_old_lifecycle_and_does_not_release_new_claim(seats):
    allocate_clean(seats)
    fly.change("claim", seats["sol1"], seats["opencode"], "Q-9000", "lead")
    calls = []

    def uncertain(target, text):
        calls.append((target, text))
        return "uncertain", "acceptance unknown"

    with pytest.raises(ValueError, match="uncertain"):
        fly.release_with_notice(seats["sol1"], seats["opencode"], "completed", "lead", notifier=uncertain)
    old_intent = latest_intent("release")

    allocate_clean(seats)
    fly.change("claim", seats["sol1"], seats["opencode"], "Q-9001", "lead")

    def forbidden(target, text):
        raise AssertionError("late proof caused a transport replay")

    fly.release_with_notice(seats["sol1"], seats["opencode"], "completed", "lead",
                            notifier=forbidden, proof=delivered_proof(old_intent), proof_verifier=proof_authority)
    held = fly.status("dev", seats["opencode"])
    assert held["holder"] == "dev-sol1"
    assert held["task"] == "Q-9001"
    assert calls == [("astra", "RELEASED opencode Q-9000 completed")]


def test_safe_release_retry_after_reallocation_does_not_release_the_new_claim(seats):
    allocate_clean(seats)
    fly.change("claim", seats["sol1"], seats["opencode"], "Q-9000", "lead")
    calls = []

    def blocked_then_delivered(target, text):
        calls.append((target, text))
        return ("pending", "blocked") if len(calls) == 1 else ("delivered", None)

    with pytest.raises(ValueError, match="refused before transport"):
        fly.release_with_notice(seats["sol1"], seats["opencode"], "completed", "lead",
                                notifier=blocked_then_delivered)
    allocate_clean(seats)
    fly.change("claim", seats["sol1"], seats["opencode"], "Q-9001", "lead")
    fly.release_with_notice(seats["sol1"], seats["opencode"], "completed", "lead",
                            notifier=blocked_then_delivered)
    held = fly.status("dev", seats["opencode"])
    assert held["holder"] == "dev-sol1"
    assert held["task"] == "Q-9001"
    assert calls[-1] == ("astra", "RELEASED opencode Q-9000 completed")

    fly.release_with_notice(seats["sol1"], seats["opencode"], "done", "lead",
                            notifier=lambda target, text: calls.append((target, text)) or ("delivered", None))
    assert fly.status("dev", seats["opencode"])["holder"] is None
    assert calls[-1] == ("astra", "RELEASED opencode Q-9001 done")


def test_notifier_exception_is_uncertain_not_a_safe_retry(seats):
    calls = []

    def raises(target, text):
        calls.append((target, text))
        raise RuntimeError("transport crashed")

    with pytest.raises(RuntimeError, match="transport crashed"):
        fly.allocate(seats["astra"], seats["opencode"], "pod1", "lead", notifier=raises)

    def forbidden(target, text):
        raise AssertionError("crashed notice was replayed")

    with pytest.raises(ValueError, match="matched proof"):
        fly.allocate(seats["astra"], seats["opencode"], "pod1", "lead", notifier=forbidden)
    assert calls == [("sol1", "ALLOCATE opencode pod1")]
    assert any(event["action"] == "allocate-notice-uncertain" for event in log_events())


def test_concurrent_allocate_calls_have_one_transport(seats):
    started = threading.Event()
    finish = threading.Event()
    calls = []
    errors = []

    def slow_delivered(target, text):
        calls.append((target, text))
        started.set()
        assert finish.wait(2)
        return "delivered", None

    def run():
        try:
            fly.allocate(seats["astra"], seats["opencode"], "pod1", "lead", notifier=slow_delivered)
        except ValueError as exc:
            errors.append(str(exc))

    first = threading.Thread(target=run)
    second = threading.Thread(target=run)
    first.start()
    assert started.wait(2)
    second.start()
    second.join(2)
    finish.set()
    first.join(2)
    assert not first.is_alive() and not second.is_alive()
    assert calls == [("sol1", "ALLOCATE opencode pod1")]
    assert len(errors) == 1 and "uncertain" in errors[0]


def test_concurrent_release_calls_have_one_transport_and_one_release(seats):
    allocate_clean(seats)
    fly.change("claim", seats["sol1"], seats["opencode"], "Q-9000", "lead")
    started = threading.Event()
    finish = threading.Event()
    calls = []
    errors = []

    def slow_delivered(target, text):
        calls.append((target, text))
        started.set()
        assert finish.wait(2)
        return "delivered", None

    def run():
        try:
            fly.release_with_notice(seats["sol1"], seats["opencode"], "completed", "lead",
                                    notifier=slow_delivered)
        except ValueError as exc:
            errors.append(str(exc))

    first = threading.Thread(target=run)
    second = threading.Thread(target=run)
    first.start()
    assert started.wait(2)
    second.start()
    second.join(2)
    finish.set()
    first.join(2)
    assert not first.is_alive() and not second.is_alive()
    assert calls == [("astra", "RELEASED opencode Q-9000 completed")]
    assert len(errors) == 1 and "uncertain" in errors[0]
    actions = [event["action"] for event in log_events()]
    assert actions.count("release") == 1


def test_slow_release_outcome_can_arrive_after_reallocation_without_touching_new_claim(seats):
    allocate_clean(seats)
    fly.change("claim", seats["sol1"], seats["opencode"], "Q-9000", "lead")
    started = threading.Event()
    finish = threading.Event()
    calls = []
    errors = []

    def slow_uncertain(target, text):
        calls.append((target, text))
        started.set()
        assert finish.wait(2)
        return "uncertain", "late acceptance unknown"

    def run_release():
        try:
            fly.release_with_notice(seats["sol1"], seats["opencode"], "completed", "lead",
                                    notifier=slow_uncertain)
        except ValueError as exc:
            errors.append(str(exc))

    thread = threading.Thread(target=run_release)
    thread.start()
    assert started.wait(2)
    allocate_clean(seats)
    fly.change("claim", seats["sol1"], seats["opencode"], "Q-9001", "lead")
    finish.set()
    thread.join(2)
    assert not thread.is_alive()
    assert len(errors) == 1 and "uncertain" in errors[0]
    held = fly.status("dev", seats["opencode"])
    assert held["holder"] == "dev-sol1"
    assert held["task"] == "Q-9001"
    assert calls == [("astra", "RELEASED opencode Q-9000 completed")]
    old_events = [event for event in log_events()
                  if event.get("lifecycle") == latest_intent("release")["lifecycle"]]
    assert any(event["action"] == "release-notice-uncertain" for event in old_events)


def test_sol2_release_can_reach_opus_only_for_exact_verified_pod2_ownership(seats):
    rows = {row["name"]: row for row in seats.values()}
    policy = usage.load_policy()
    message = "RELEASED opencode Q-9002 accepted"
    refusal = say._v1_route_refusal(seats["sol2"], seats["lead"], message, policy, rows)
    assert refusal and "cannot message" in refusal

    fly.allocate(seats["lead"], seats["opencode"], "pod2", "lead",
                 notifier=lambda target, text: ("delivered", None))
    fly.change("claim", seats["sol2"], seats["opencode"], "Q-9002", "lead")
    assert fly.release_route(seats["sol2"], seats["opencode"]) == "lead"
    assert say._v1_route_refusal(seats["sol2"], seats["lead"], message, policy, rows) is None

    replaced = dict(seats["sol2"], session_id="replacement-session")
    assert fly.release_route(replaced, seats["opencode"]) is None
    assert say._v1_route_refusal(replaced, seats["lead"], message, policy, rows)


def test_astra_pod2_allocation_does_not_route_release_to_opus(seats):
    rows = {row["name"]: row for row in seats.values()}
    policy = usage.load_policy()
    fly.allocate(seats["astra"], seats["opencode"], "pod2", "lead",
                 notifier=lambda target, text: ("delivered", None))
    fly.change("claim", seats["sol2"], seats["opencode"], "Q-9002", "lead")
    assert fly.release_route(seats["sol2"], seats["opencode"]) == "astra"
    assert say._v1_route_refusal(seats["sol2"], seats["lead"],
                                 "RELEASED opencode Q-9002 accepted", policy, rows)
    assert say._v1_route_refusal(seats["sol2"], seats["astra"],
                                 "RELEASED opencode Q-9002 accepted", policy, rows) is None


def test_mismatched_proof_does_not_reconcile_or_replay_uncertain_notice(seats):
    calls = []

    def uncertain(target, text):
        calls.append((target, text))
        return "uncertain", "acceptance unknown"

    with pytest.raises(ValueError, match="uncertain"):
        fly.allocate(seats["astra"], seats["opencode"], "pod1", "lead", notifier=uncertain)
    intent = latest_intent("allocate")
    wrong = dict(delivered_proof(intent), lifecycle="different-lifecycle")

    def forbidden(target, text):
        raise AssertionError("mismatched proof caused a replay")

    with pytest.raises(ValueError, match="matched proof"):
        fly.allocate(seats["astra"], seats["opencode"], "pod1", "lead",
                     notifier=forbidden, proof=wrong)
    assert calls == [("sol1", "ALLOCATE opencode pod1")]
    assert not any(event["action"] == "allocate-notice-delivered" for event in log_events())


def test_allocation_claim_release_lifecycles_are_unique_and_linked(seats):
    allocate_clean(seats)
    fly.change("claim", seats["sol1"], seats["opencode"], "Q-9000", "lead")
    fly.release_with_notice(seats["sol1"], seats["opencode"], "completed", "lead",
                            notifier=lambda target, text: ("delivered", None))
    rows = log_events()
    allocation = next(event for event in rows if event["action"] == "allocate")
    claim = next(event for event in rows if event["action"] == "claim")
    release = next(event for event in rows if event["action"] == "release")
    assert len({allocation["id"], claim["id"], release["id"]}) == 3
    assert claim["allocation_id"] == allocation["id"]
    assert release["claim_id"] == claim["id"]
    assert release["allocation_id"] == allocation["id"]
    intents = [event for event in rows if event["action"].endswith("notice-intent")]
    assert {event["lifecycle"] for event in intents} == {allocation["id"], release["id"]}
    assert len({event["id"] for event in intents}) == 2


def test_new_holder_can_release_new_lifecycle_while_old_holder_notice_remains_uncertain(seats):
    allocate_clean(seats)
    fly.change("claim", seats["sol1"], seats["opencode"], "Q-9000", "lead")
    old_calls = []

    with pytest.raises(ValueError, match="uncertain"):
        fly.release_with_notice(seats["sol1"], seats["opencode"], "completed", "lead",
                                notifier=lambda target, text: old_calls.append((target, text))
                                or ("uncertain", "acceptance unknown"))

    fly.allocate(seats["lead"], seats["opencode"], "pod2", "lead",
                 notifier=lambda target, text: ("delivered", None))
    fly.change("claim", seats["sol2"], seats["opencode"], "Q-9002", "lead")
    new_calls = []
    fly.release_with_notice(seats["sol2"], seats["opencode"], "accepted", "lead",
                            notifier=lambda target, text: new_calls.append((target, text))
                            or ("delivered", None))
    assert new_calls == [("lead", "RELEASED opencode Q-9002 accepted")]
    assert fly.status("dev", seats["opencode"])["holder"] is None

    with pytest.raises(ValueError, match="matched proof"):
        fly.release_with_notice(seats["sol1"], seats["opencode"], "completed", "lead",
                                notifier=lambda target, text: (_ for _ in ()).throw(AssertionError("replay")))
    assert old_calls == [("astra", "RELEASED opencode Q-9000 completed")]


def test_pending_without_positive_pre_send_proof_is_uncertain_and_not_replayed(seats):
    calls = []

    def pending_then_delivered(target, text):
        calls.append((target, text))
        return ("pending", "receiver busy") if len(calls) == 1 else ("delivered", None)

    with pytest.raises(ValueError, match="uncertain"):
        fly.allocate(seats["astra"], seats["opencode"], "pod1", "lead",
                     notifier=pending_then_delivered)
    with pytest.raises(ValueError, match="matched proof"):
        fly.allocate(seats["astra"], seats["opencode"], "pod1", "lead",
                     notifier=pending_then_delivered)
    assert calls == [("sol1", "ALLOCATE opencode pod1")]
    assert not any(event["action"] == "allocate-notice-unsent" for event in log_events())


def test_legacy_completed_allocation_is_not_notified_again(seats):
    path = fly._location("dev")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "at": "2026-12-18T00:00:00+00:00", "action": "allocate",
        "by": "dev-astra", "pod": "pod1",
    }) + "\n", encoding="utf-8")
    calls = []
    held = fly.allocate(seats["astra"], seats["opencode"], "pod1", "lead",
                        notifier=lambda target, text: calls.append((target, text)) or ("delivered", None))
    assert held["allocation"] == "pod1"
    assert calls == []


def test_notice_intent_is_durable_before_allocation_and_release_transport(seats):
    observed = []

    def allocation_notifier(target, text):
        observed.append(("allocate", any(
            event["action"] == "allocate-notice-intent" and event.get("text") == text
            for event in log_events())))
        return "delivered", None

    fly.allocate(seats["astra"], seats["opencode"], "pod1", "lead", notifier=allocation_notifier)
    fly.change("claim", seats["sol1"], seats["opencode"], "Q-9000", "lead")

    def release_notifier(target, text):
        observed.append(("release", any(
            event["action"] == "release-notice-intent" and event.get("text") == text
            for event in log_events())))
        return "delivered", None

    fly.release_with_notice(seats["sol1"], seats["opencode"], "completed", "lead",
                            notifier=release_notifier)
    assert observed == [("allocate", True), ("release", True)]
