import pytest
from hx import fly, host
from test_q2043 import allocate_clean, seats


def setup_seat(seats):
    allocate_clean(seats)
    return fly.change("claim", seats["sol1"], seats["opencode"], "Q-9000", "lead")


def test_file_release_is_atomic_and_never_touches_a_composer(seats, monkeypatch, capsys):
    claim = setup_seat(seats)["claim_id"]
    me = seats["sol1"]
    class Team:
        def own(self):
            return me
        def team(self, prefix):
            return {s["name"]: s for s in seats.values()}
    monkeypatch.setattr(host, "detect", Team)
    monkeypatch.setattr(fly, "_notify_release", lambda *_: pytest.fail("unexpected paste"))
    assert fly.command("release", outcome="six findings", inbox=claim) == 0
    assert fly.command("release", outcome="six findings", inbox=claim) == 0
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
    claim = setup_seat(seats)["claim_id"]
    args = seats["sol1"], seats["opencode"], "done", "lead"
    with pytest.raises(ValueError):
        fly.release_with_notice(*args, notifier=lambda *_: ("uncertain", "unknown"))
    with pytest.raises(ValueError, match="reconcile"):
        fly.release_with_notice(*args, notifier=None, inbox=claim)


def test_wrong_session_cannot_release_to_inbox(seats):
    claim = setup_seat(seats)["claim_id"]
    wrong = dict(seats["sol1"], session_id="replacement")
    with pytest.raises(ValueError):
        fly.release_with_notice(wrong, seats["opencode"], "done", "lead", notifier=None, inbox=claim)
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
    assert main(["fly", "claim", "Q-2292"]) == 0
    claim = fly.status("dev", seats["opencode"])["claim_id"]
    assert claim in capsys.readouterr().out
    assert main(["fly", "release", "--inbox", claim, "--outcome", "review complete"]) == 0
    me = seats["lead"]
    seats.pop("opencode")
    capsys.readouterr()
    assert main(["fly", "inbox"]) == 0
    assert "RELEASED opencode Q-2292 review complete" in capsys.readouterr().out


def test_delayed_release_cannot_close_a_fresh_claim_by_same_sol(seats):
    original = setup_seat(seats)["claim_id"]
    seat = seats["opencode"]
    sol = seats["sol1"]

    def release(claim, sender=sol):
        return fly.release_with_notice(sender, seat, "done", "lead", notifier=None, inbox=claim)

    release(original)
    fly.allocate(seats["lead"], seat, "pod1", "lead", notifier=lambda *_: ("delivered", None))
    fresh = fly.change("claim", sol, seat, "Q-9000", "lead")["claim_id"]
    assert original != fresh
    path = fly._location("dev")
    before = path.read_bytes()
    for bad in (original, "", True):
        with pytest.raises(ValueError, match="claim"):
            release(bad)
    with pytest.raises(ValueError, match="holder"):
        release(fresh, dict(sol, role="sol2"))
    assert path.read_bytes() == before
    assert release(fresh)["holder"] is None
