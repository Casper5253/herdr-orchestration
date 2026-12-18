import json

import pytest

from hx import fly, host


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

    with pytest.raises(ValueError, match="proof capability|verified proof|missing capability"):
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
    with pytest.raises(ValueError, match="held|session|verified holder"):
        fly.release_with_notice(replacement, seats["opencode"], "completed", "lead",
                                notifier=lambda target, text: calls.append((target, text))
                                or ("delivered", None))
    assert calls == []
    held = fly.status("dev", seats["opencode"])
    assert held["holder"] == "dev-sol2"
    assert held["task"] == "Q-9002"
