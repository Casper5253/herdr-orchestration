import pytest
from hx import fly, host
from test_q2043 import allocate_clean, seats


def setup_seat(seats):
    allocate_clean(seats)
    fly.change("claim", seats["sol1"], seats["opencode"], "Q-9000", "lead")


def test_file_release_is_atomic_and_never_touches_a_composer(seats, monkeypatch, capsys):
    setup_seat(seats)
    me = seats["sol1"]
    class Team:
        def own(self):
            return me
        def team(self, prefix):
            return {s["name"]: s for s in seats.values()}
    monkeypatch.setattr(host, "detect", Team)
    monkeypatch.setattr(fly, "_notify_release", lambda *_: pytest.fail("unexpected paste"))
    assert fly.command("release", outcome="six findings", inbox=True) == 0
    assert fly.command("release", outcome="six findings", inbox=True) == 0
    assert fly.command("release") == 0
    assert fly.status("dev", seats["opencode"])["holder"] is None
    events = fly._events(fly._location("dev"))
    assert [r["action"] for r in events if r["action"].startswith("release")] == ["release"]
    with pytest.raises(ValueError):
        fly.command("inbox")
    me = seats["lead"]
    capsys.readouterr()
    fly.command("inbox")
    assert "six findings" not in capsys.readouterr().out
    me = seats["astra"]
    fly.command("inbox")
    assert capsys.readouterr().out.count("RELEASED opencode Q-9000 six findings") == 1


def test_inbox_never_reconciles_uncertain_release(seats):
    setup_seat(seats)
    args = seats["sol1"], seats["opencode"], "done", "lead"
    with pytest.raises(ValueError):
        fly.release_with_notice(*args, notifier=lambda *_: ("uncertain", "unknown"))
    with pytest.raises(ValueError, match="reconcile"):
        fly.release_with_notice(*args, notifier=None, inbox=True)


def test_wrong_session_cannot_release_to_inbox(seats):
    setup_seat(seats)
    wrong = dict(seats["sol1"], session_id="replacement")
    with pytest.raises(ValueError):
        fly.release_with_notice(wrong, seats["opencode"], "done", "lead", notifier=None, inbox=True)
    assert fly.status("dev", seats["opencode"])["holder"] == "dev-sol1"


def test_cli_lead_inbox_after_flying_seat_closes(seats, monkeypatch, capsys):
    from hx.__main__ import main
    me = seats["sol1"]
    class Team:
        def own(self):
            return me
        def team(self, prefix):
            return {s["name"]: s for s in seats.values()}
    monkeypatch.setattr(host, "detect", Team)
    fly.allocate(seats["lead"], seats["opencode"], "pod1", "lead",
                 notifier=lambda *_: ("delivered", None))
    fly.change("claim", me, seats["opencode"], "Q-2292", "lead")
    assert main(["fly", "release", "--inbox", "--outcome", "review complete"]) == 0
    me = seats["lead"]
    seats.pop("opencode")
    capsys.readouterr()
    assert main(["fly", "inbox"]) == 0
    assert "RELEASED opencode Q-2292 review complete" in capsys.readouterr().out
