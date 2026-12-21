"""Q-2301 independent synthetic challenges to the Q-2293 release-inbox proposal.

Every probe uses synthetic CLI/mock state only. A failure is a candidate
finding reported with exact expected/observed; passes are positive controls.
"""

import json

import pytest

from hx import fly, host
from test_q2043 import allocate_clean, member, seats


def setup_seat(seats):
    allocate_clean(seats)
    fly.change("claim", seats["sol1"], seats["opencode"], "Q-9000", "lead")


def log_events(team="dev"):
    path = fly._location(team)
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def log_bytes(team="dev"):
    path = fly._location(team)
    return path.read_bytes() if path.exists() else b""


def cli_team(me, seats):
    class Team:
        def own(self):
            return me
        def team(self, prefix):
            return {s["name"]: s for s in seats.values()}
    return Team


def inbox_read(me, seats, monkeypatch, capsys):
    monkeypatch.setattr(host, "detect", cli_team(me, seats))
    capsys.readouterr()
    code = fly.command("inbox")
    return code, capsys.readouterr().out


def test_q2301_inbox_release_atomic_single_durable_no_notifier(seats):
    """Terminal-free release: exactly one durable release row carrying the
    notice, zero notice-intent rows, zero notifier calls, seat available."""
    setup_seat(seats)
    calls = []

    def exploding_notifier(target, text):
        calls.append((target, text))
        raise AssertionError("notifier must never fire in inbox mode")

    result = fly.release_with_notice(seats["sol1"], seats["opencode"], "three findings", "lead",
                                     notifier=exploding_notifier, inbox=True)
    assert calls == []
    rows = log_events()
    releases = [r for r in rows if r["action"] == "release"]
    assert len(releases) == 1
    assert releases[0]["inbox"] == "RELEASED opencode Q-9000 three findings"
    assert releases[0]["notice_required"] is False
    assert not [r for r in rows if r["action"].startswith("release-notice") or r["action"].startswith("release-notify")]
    assert fly.status("dev", seats["opencode"])["holder"] is None


def test_q2301_inbox_duplicate_release_is_harmless_no_new_rows(seats):
    """A repeated release after the seat is already free must not append
    anything — no duplicate release, no duplicate notice."""
    setup_seat(seats)
    fly.release_with_notice(seats["sol1"], seats["opencode"], "done", "lead",
                            notifier=lambda *_: pytest.fail("no notifier"), inbox=True)
    before = log_bytes()
    again = fly.release_with_notice(seats["sol1"], seats["opencode"], "done", "lead",
                                    notifier=lambda *_: pytest.fail("no notifier"), inbox=True)
    assert again["holder"] is None
    assert log_bytes() == before


def test_q2301_inbox_read_repeated_same_id_no_mutation(seats, monkeypatch, capsys):
    """Repeated inbox reads return the same release id/data and never mutate
    the ledger — there is no ack semantics hidden in reading."""
    setup_seat(seats)
    fly.release_with_notice(seats["sol1"], seats["opencode"], "stable outcome", "lead",
                            notifier=lambda *_: pytest.fail("no notifier"), inbox=True)
    before = log_bytes()
    code1, out1 = inbox_read(seats["astra"], seats, monkeypatch, capsys)
    code2, out2 = inbox_read(seats["astra"], seats, monkeypatch, capsys)
    assert code1 == code2 == 0
    assert out1 == out2 and "stable outcome" in out1
    first = json.loads(out1.strip().splitlines()[0])
    assert set(first) == {"at", "id", "holder", "inbox"}, f"undocumented fields printed: {sorted(first)}"
    assert log_bytes() == before


@pytest.mark.parametrize("mutation", [
    pytest.param(lambda s: dict(s, session_id="replacement-session"), id="wrong-session"),
    pytest.param(lambda s: dict(s, address="t-other-terminal"), id="wrong-terminal"),
    pytest.param(lambda s: dict(s, name="dev-sol2", role="sol2"), id="wrong-name-role"),
])
def test_q2301_wrong_identity_cannot_inbox_release_no_mutation(seats, mutation):
    """Wrong session/terminal/name must be refused before any mutation."""
    setup_seat(seats)
    before = log_bytes()
    impostor = mutation(seats["sol1"])
    with pytest.raises(ValueError):
        fly.release_with_notice(impostor, seats["opencode"], "done", "lead",
                                notifier=lambda *_: pytest.fail("no notifier"), inbox=True)
    assert log_bytes() == before
    assert fly.status("dev", seats["opencode"])["holder"] == "dev-sol1"


def test_q2301_lead_cannot_inbox_release(seats):
    """The team lead is not a Sol holder: even exactly matching identity the
    lead role must be refused inbox release with no mutation."""
    setup_seat(seats)
    before = log_bytes()
    with pytest.raises(ValueError):
        fly.release_with_notice(seats["lead"], seats["opencode"], "done", "lead",
                                notifier=lambda *_: pytest.fail("no notifier"), inbox=True)
    assert log_bytes() == before
    assert fly.status("dev", seats["opencode"])["holder"] == "dev-sol1"


def test_q2301_allocating_role_only_receives_its_notice_lead(seats, monkeypatch, capsys):
    """Lead-allocated release: only the lead inbox shows the notice; astra must
    not see it."""
    fly.allocate(seats["lead"], seats["opencode"], "pod1", "lead",
                 notifier=lambda *_: ("delivered", None))
    fly.change("claim", seats["sol1"], seats["opencode"], "Q-9001", "lead")
    fly.release_with_notice(seats["sol1"], seats["opencode"], "lead only", "lead",
                            notifier=lambda *_: pytest.fail("no notifier"), inbox=True)
    _, lead_out = inbox_read(seats["lead"], seats, monkeypatch, capsys)
    _, astra_out = inbox_read(seats["astra"], seats, monkeypatch, capsys)
    assert "lead only" in lead_out
    assert "lead only" not in astra_out


def test_q2301_allocating_role_only_receives_its_notice_astra(seats, monkeypatch, capsys):
    """Astra-allocated release: only astra sees it; the lead must not."""
    setup_seat(seats)  # allocate_clean allocates as astra
    fly.release_with_notice(seats["sol1"], seats["opencode"], "astra only", "lead",
                            notifier=lambda *_: pytest.fail("no notifier"), inbox=True)
    _, astra_out = inbox_read(seats["astra"], seats, monkeypatch, capsys)
    _, lead_out = inbox_read(seats["lead"], seats, monkeypatch, capsys)
    assert "astra only" in astra_out
    assert "astra only" not in lead_out


def test_q2301_ordinary_workers_cannot_read_inbox(seats, monkeypatch, capsys):
    """Neither sol1 nor sol2 may read the release inbox."""
    setup_seat(seats)
    for role in ("sol1", "sol2"):
        monkeypatch.setattr(host, "detect", cli_team(seats[role], seats))
        with pytest.raises(ValueError):
            fly.command("inbox")


def test_q2301_inbox_read_never_opens_nonmatching_team_log(seats, monkeypatch, capsys, tmp_path):
    """A foreign team log carrying inbox rows must never surface in the dev
    lead's inbox read."""
    foreign = fly._location("ops")
    foreign.parent.mkdir(parents=True, exist_ok=True)
    foreign.write_text(json.dumps({
        "at": "2026-12-21T00:00:00+00:00", "action": "release", "id": "foreign1",
        "by": "ops-sol1", "holder": "ops-sol1", "task": "Q-foreign",
        "inbox": "RELEASED opencode Q-foreign secret-outcome", "notice_required": False,
        "allocator_role": "lead",
    }) + "\n", encoding="utf-8")
    setup_seat(seats)
    _, out = inbox_read(seats["lead"], seats, monkeypatch, capsys)
    assert "secret-outcome" not in out
    assert "Q-foreign" not in out


def test_q2301_legacy_pending_uncertain_release_inbox_refused_no_mutation(seats):
    """A pending uncertain legacy terminal notice must block inbox mode with
    zero mutation: no conversion, no duplicate terminal send, no new rows."""
    setup_seat(seats)
    calls = []
    def uncertain_notifier(target, text):
        calls.append((target, text))
        return ("uncertain", "acceptance unknown")
    with pytest.raises(ValueError):
        fly.release_with_notice(seats["sol1"], seats["opencode"], "done", "lead",
                                notifier=uncertain_notifier)
    before = log_bytes()
    extra_calls = len(calls)
    with pytest.raises(ValueError, match="reconcile"):
        fly.release_with_notice(seats["sol1"], seats["opencode"], "done", "lead",
                                notifier=lambda *_: pytest.fail("no notifier"), inbox=True)
    assert log_bytes() == before
    assert len(calls) == extra_calls  # no duplicate terminal send attempted


def test_q2301_inbox_mode_rejects_prior_proof_argument(seats):
    """Inbox mode cannot reconcile a prior terminal notice: passing proof is a
    caller error before any state is touched."""
    setup_seat(seats)
    before = log_bytes()
    with pytest.raises(ValueError):
        fly.release_with_notice(seats["sol1"], seats["opencode"], "done", "lead",
                                notifier=None, inbox=True, proof={"any": "proof"})
    assert log_bytes() == before


def test_q2301_default_legacy_release_still_uses_notice_no_inbox(seats):
    """Default behavior unchanged: a non-inbox holder release produces exactly
    one terminal notice to the allocator and NO inbox entry."""
    setup_seat(seats)
    calls = []
    def recording_notifier(target, text):
        calls.append((target, text))
        return ("delivered", None)
    fly.release_with_notice(seats["sol1"], seats["opencode"], "legacy outcome", "lead",
                            notifier=recording_notifier)
    assert calls == [("astra", "RELEASED opencode Q-9000 legacy outcome")]
    rows = [r for r in log_events() if r["action"] == "release"]
    assert len(rows) == 1
    assert "inbox" not in rows[0]


def test_q2301_stale_release_rows_remain_historical_after_reallocation(seats, monkeypatch, capsys):
    """After reallocation and a fresh claim/release cycle, the inbox shows both
    releases in order — repeated reads never collapse or rewrite history."""
    setup_seat(seats)
    fly.release_with_notice(seats["sol1"], seats["opencode"], "first outcome", "lead",
                            notifier=lambda *_: pytest.fail("no notifier"), inbox=True)
    fly.allocate(seats["astra"], seats["opencode"], "pod1", "lead",
                 notifier=lambda *_: ("delivered", None))
    fly.change("claim", seats["sol1"], seats["opencode"], "Q-9002", "lead")
    fly.release_with_notice(seats["sol1"], seats["opencode"], "second outcome", "lead",
                            notifier=lambda *_: pytest.fail("no notifier"), inbox=True)
    _, out = inbox_read(seats["astra"], seats, monkeypatch, capsys)
    lines = [json.loads(line) for line in out.strip().splitlines() if line.strip()]
    texts = [row["inbox"] for row in lines]
    assert texts == [
        "RELEASED opencode Q-9000 first outcome",
        "RELEASED opencode Q-9002 second outcome",
    ]
    ids = [row["id"] for row in lines]
    assert len(set(ids)) == 2


def test_q2301_release_route_rejects_wrong_session_and_terminal(seats):
    """release_route must return None for a replayer with no exact claim
    identity: wrong session or wrong terminal never earns the route."""
    setup_seat(seats)
    assert fly.release_route(seats["sol1"], seats["opencode"]) == "astra"
    wrong_session = dict(seats["sol1"], session_id="other-session")
    wrong_terminal = dict(seats["sol1"], address="t-other")
    assert fly.release_route(wrong_session, seats["opencode"]) is None
    assert fly.release_route(wrong_terminal, seats["opencode"]) is None
    no_session = dict(seats["sol1"], session_id=None)
    assert fly.release_route(no_session, seats["opencode"]) is None


def test_q2301_inbox_release_after_realloc_requires_exact_new_holder(seats):
    """After reallocation, the OLD holder identity cannot release the seat to
    the inbox — only the exact new holder/session can."""
    setup_seat(seats)
    fly.release_with_notice(seats["sol1"], seats["opencode"], "done", "lead",
                            notifier=lambda *_: pytest.fail("no notifier"), inbox=True)
    fly.allocate(seats["astra"], seats["opencode"], "pod1", "lead",
                 notifier=lambda *_: ("delivered", None))
    fly.change("claim", seats["sol1"], seats["opencode"], "Q-9003", "lead")
    before = log_bytes()
    stale = dict(seats["sol1"], session_id="stale-previous-session")
    with pytest.raises(ValueError):
        fly.release_with_notice(stale, seats["opencode"], "done", "lead",
                                notifier=lambda *_: pytest.fail("no notifier"), inbox=True)
    assert log_bytes() == before


def test_q2301_append_failure_mid_release_leaves_no_partial_state(seats, monkeypatch):
    """Crash/append boundary: if the durable append itself fails, no partial
    release exists and the seat is still held — the release is atomic."""
    setup_seat(seats)
    before = log_bytes()
    real_append = fly._append
    def failing_append(path, event):
        if event.get("action") == "release":
            raise OSError("injected append failure")
        return real_append(path, event)
    monkeypatch.setattr(fly, "_append", failing_append)
    with pytest.raises(OSError):
        fly.release_with_notice(seats["sol1"], seats["opencode"], "done", "lead",
                                notifier=lambda *_: pytest.fail("no notifier"), inbox=True)
    assert log_bytes() == before
    assert fly.status("dev", seats["opencode"])["holder"] == "dev-sol1"


def test_q2301_inbox_rows_carry_no_private_state_beyond_documented(seats, monkeypatch, capsys):
    """The printed inbox row contains exactly the documented keys even when the
    outcome text is large/unusual; nothing else leaks."""
    setup_seat(seats)
    outcome = "x" * 500 + " token=notasecret-but-sensitive-looking"
    fly.release_with_notice(seats["sol1"], seats["opencode"], outcome, "lead",
                            notifier=lambda *_: pytest.fail("no notifier"), inbox=True)
    _, out = inbox_read(seats["astra"], seats, monkeypatch, capsys)
    row = json.loads(out.strip().splitlines()[0])
    assert sorted(row) == ["at", "holder", "id", "inbox"]
    assert "session" not in row and "terminal" not in row


def test_q2301_legacy_retryable_release_inbox_refused_no_mutation(seats):
    """A legacy release whose notice is retryable (positively unsent) must also
    block inbox conversion with zero mutation — retry belongs to the terminal
    path, never a silent inbox rewrite."""
    setup_seat(seats)
    def refused_notifier(target, text):
        return ("refused", "blocked")
    with pytest.raises(ValueError):
        fly.release_with_notice(seats["sol1"], seats["opencode"], "done", "lead",
                                notifier=refused_notifier)
    before = log_bytes()
    with pytest.raises(ValueError, match="reconcile"):
        fly.release_with_notice(seats["sol1"], seats["opencode"], "done", "lead",
                                notifier=lambda *_: pytest.fail("no notifier"), inbox=True)
    assert log_bytes() == before


def test_q2301_command_release_missing_opencode_seat_in_roster(seats, monkeypatch):
    """When the roster has no live opencode flying seat, the CLI release must
    fail before touching any state."""
    setup_seat(seats)
    before = log_bytes()
    reduced = {k: v for k, v in seats.items() if k != "opencode"}
    class Team:
        def own(self):
            return seats["sol1"]
        def team(self, prefix):
            return {s["name"]: s for s in reduced.values()}
    monkeypatch.setattr(host, "detect", Team)
    with pytest.raises(ValueError):
        fly.command("release", outcome="done", inbox=True)
    assert log_bytes() == before


def test_q2301_uncertain_release_bare_string_proof_is_not_delivery_proof(seats):
    """A bare notice id string is never verified delivery proof: the uncertain
    release stays unreconciled and unmutated."""
    setup_seat(seats)
    def uncertain_notifier(target, text):
        return ("uncertain", "acceptance unknown")
    with pytest.raises(ValueError):
        fly.release_with_notice(seats["sol1"], seats["opencode"], "done", "lead",
                                notifier=uncertain_notifier)
    before = log_bytes()
    with pytest.raises(ValueError):
        fly.release_with_notice(seats["sol1"], seats["opencode"], "done", "lead",
                                notifier=lambda *_: ("delivered", None), proof="bare-notice-id")
    assert log_bytes() == before
