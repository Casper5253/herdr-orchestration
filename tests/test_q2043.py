import pytest

from hx import fly, host, team_structure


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
        "opencode": host.Member(
            name="dev-opencode", team="dev", role="opencode", kind="opencode", status="idle",
            cwd="C:\\repo", address="t8w", session_id="session-opencode",
            session_reason="synthetic verified binding", focused=None, turn=1,
        ),
    }


def allocate_clean(seats):
    return fly.allocate(seats["lead"], seats["opencode"], "pod1", "lead",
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
