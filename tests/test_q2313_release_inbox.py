"""Q-2313 independent final gate: claim-ID release-inbox protocol.

Challenges the corrected hx fly release --inbox CLAIM_ID protocol at exact
8a5f183c using only synthetic ledger state in pytest tmp roots and mocked
host detection. No live panes, keys, transport, browser, or real team state.
Every negative probe asserts byte-level non-mutation of the owning team's
ledger; positives prove the exact protocol roundtrip end to end.
"""

import json
import re

import pytest

from hx import fly, host
from test_q2043 import allocate_clean, seats  # noqa: F401  (fixture)


def _team_detect(monkeypatch, seats, me):
    state = {"me": me}

    class Team:
        def own(self):
            return state["me"]

        def team(self, prefix):
            return {s["name"]: s for s in seats.values()}

    monkeypatch.setattr(host, "detect", Team)
    return state


def _claim(seats, who="sol1", task="Q-2313", allocator="astra"):
    fly.allocate(seats[allocator], seats["opencode"], "pod1" if who == "sol1" else "pod2", "lead",
                 notifier=lambda *_: ("delivered", None))
    return fly.change("claim", seats[who], seats["opencode"], task, "lead")


def _path(team="dev"):
    return fly._location(team)


def _rows(team="dev"):
    return fly._events(_path(team))


def _release_rows(team="dev"):
    return [r for r in _rows(team) if r["action"] == "release"]


def test_q2313_cli_claim_parse_release_roundtrip_exact(seats, monkeypatch, capsys):
    """Full CLI roundtrip: claim prints a parseable nonempty Claim ID that
    matches the ledger's current claim; release --inbox with exactly that ID
    writes one durable release row, never calls the notifier, frees the seat,
    and only the allocating role reads the same ID and outcome."""
    from hx.__main__ import main

    me = seats["sol1"]
    state = _team_detect(monkeypatch, seats, me)
    allocate_clean(seats)
    capsys.readouterr()
    assert main(["fly", "claim", "Q-2313"]) == 0
    out = capsys.readouterr().out
    match = re.search(r"^Claim ID: (\S+)$", out, re.MULTILINE)
    assert match, f"no parseable Claim ID line in claim output: {out!r}"
    claim_id = match.group(1)
    assert claim_id and len(claim_id) >= 8
    held = fly.status("dev", seats["opencode"])
    assert held["claim_id"] == claim_id

    monkeypatch.setattr(fly, "_notify_release", lambda *_: pytest.fail("notifier must not run"))
    before = len(_rows())
    assert main(["fly", "release", "--inbox", claim_id, "--outcome", "five findings"]) == 0
    rows = _rows()
    releases = [r for r in rows if r["action"] == "release"]
    assert len(releases) == 1
    assert len(rows) == before + 1, "exactly one durable row appended, no notice-intent rows"
    release = releases[0]
    assert release["claim_id"] == claim_id
    assert release["inbox"] == "RELEASED opencode Q-2313 five findings"
    assert release["notice_required"] is False
    assert fly.status("dev", seats["opencode"])["holder"] is None

    # only the allocating role reads it: allocate_clean allocates as astra
    capsys.readouterr()
    state["me"] = seats["sol2"]
    with pytest.raises(ValueError):
        fly.command("inbox")
    state["me"] = seats["lead"]
    fly.command("inbox")
    assert "five findings" not in capsys.readouterr().out
    state["me"] = seats["astra"]
    ledger_before_read = _path().read_bytes()
    fly.command("inbox")
    printed = capsys.readouterr().out
    assert "RELEASED opencode Q-2313 five findings" in printed
    line = next(ln for ln in printed.splitlines() if "five findings" in ln)
    record = json.loads(line)
    assert sorted(record) == ["at", "holder", "id", "inbox"]
    assert record["id"] == release["id"], "printed id must be the actual durable release row id"
    assert record["inbox"] == "RELEASED opencode Q-2313 five findings"
    # repeated reads return the same record and never mutate the ledger
    fly.command("inbox")
    printed2 = capsys.readouterr().out
    line2 = next(ln for ln in printed2.splitlines() if "five findings" in ln)
    assert json.loads(line2) == record
    assert _path().read_bytes() == ledger_before_read


def test_q2313_cli_release_inbox_missing_argument_refuses_before_mutation(seats, monkeypatch, capsys):
    """`hx fly release --inbox` with no claim-ID argument is a parser refusal
    before any ledger mutation or notifier call."""
    from hx.__main__ import main

    me = seats["sol1"]
    state = _team_detect(monkeypatch, seats, me)
    claim = _claim(seats)["claim_id"]
    monkeypatch.setattr(fly, "_notify_release", lambda *_: pytest.fail("notifier must not run"))
    before = _path().read_bytes()
    with pytest.raises(SystemExit) as excinfo:
        main(["fly", "release", "--inbox"])
    assert excinfo.value.code == 2, f"argparse must refuse with exit 2, got {excinfo.value.code}"
    assert _path().read_bytes() == before
    assert fly.status("dev", seats["opencode"])["holder"] == seats["sol1"]["name"]


@pytest.mark.parametrize("who,pod,visible,invisible", [
    ("sol1", "pod1", "lead", "astra"),
    ("sol2", "pod2", "lead", "astra"),
])
def test_q2313_allocating_role_visibility_per_pod(seats, monkeypatch, capsys, who, pod, visible, invisible):
    """Both pods: the allocating role alone sees the release; the other
    lead-role reader sees nothing."""
    me = seats[who]
    state = _team_detect(monkeypatch, seats, me)
    fly.allocate(seats["lead"], seats["opencode"], pod, "lead",
                 notifier=lambda *_: ("delivered", None))
    fly.change("claim", seats[who], seats["opencode"], "Q-2313", "lead")
    claim_id = fly.status("dev", seats["opencode"])["claim_id"]
    monkeypatch.setattr(fly, "_notify_release", lambda *_: pytest.fail("notifier must not run"))
    fly.release_with_notice(seats[who], seats["opencode"], "pod outcome", "lead",
                            notifier=None, inbox=claim_id)
    capsys.readouterr()
    state["me"] = seats[visible] if visible in seats else seats["lead"]
    fly.command("inbox")
    assert "pod outcome" in capsys.readouterr().out
    state["me"] = seats[invisible]
    fly.command("inbox")
    assert "pod outcome" not in capsys.readouterr().out


def test_q2313_astra_allocated_release_visible_only_to_astra(seats, monkeypatch, capsys):
    me = seats["sol1"]
    state = _team_detect(monkeypatch, seats, me)
    fly.allocate(seats["astra"], seats["opencode"], "pod1", "lead",
                 notifier=lambda *_: ("delivered", None))
    fly.change("claim", seats["sol1"], seats["opencode"], "Q-2313", "lead")
    claim_id = fly.status("dev", seats["opencode"])["claim_id"]
    fly.release_with_notice(seats["sol1"], seats["opencode"], "astra outcome", "lead",
                            notifier=None, inbox=claim_id)
    capsys.readouterr()
    state["me"] = seats["lead"]
    fly.command("inbox")
    assert "astra outcome" not in capsys.readouterr().out
    state["me"] = seats["astra"]
    fly.command("inbox")
    assert "astra outcome" in capsys.readouterr().out


def test_q2313_reclaim_replay_original_claim_id_refused_bytes_unchanged(seats):
    """Same task, same Sol, same terminal/session: claim A released, reclaim
    yields fresh ID B; replaying A with the same outcome and exact same
    identity raises the claim-ID refusal with zero ledger bytes changed and
    B still held; fresh B release succeeds."""
    seat = seats["opencode"]
    sol = seats["sol1"]
    claim_a = _claim(seats)["claim_id"]
    fly.release_with_notice(sol, seat, "done", "lead", notifier=None, inbox=claim_a)
    assert fly.status("dev", seat)["holder"] is None
    fly.allocate(seats["lead"], seat, "pod1", "lead", notifier=lambda *_: ("delivered", None))
    claim_b = fly.change("claim", sol, seat, "Q-2313", "lead")["claim_id"]
    assert claim_b and claim_b != claim_a

    before = _path().read_bytes()
    with pytest.raises(ValueError, match="claim ID"):
        fly.release_with_notice(sol, seat, "done", "lead", notifier=None, inbox=claim_a)
    assert _path().read_bytes() == before
    held = fly.status("dev", seat)
    assert held["holder"] == sol["name"] and held["claim_id"] == claim_b

    result = fly.release_with_notice(sol, seat, "done", "lead", notifier=None, inbox=claim_b)
    assert result["holder"] is None


def test_q2313_repeat_inbox_release_after_free_appends_nothing(seats):
    """Repeating the same release after the seat is already free is an
    idempotent no-op: no error, no new ledger rows."""
    seat = seats["opencode"]
    sol = seats["sol1"]
    claim = _claim(seats)["claim_id"]
    fly.release_with_notice(sol, seat, "done", "lead", notifier=None, inbox=claim)
    before_rows = len(_rows())
    before_bytes = _path().read_bytes()
    # idempotent no-op (distinguished from refusal): the call returns cleanly
    result = fly.release_with_notice(sol, seat, "done", "lead", notifier=None, inbox=claim)
    assert result["holder"] is None
    assert len(_rows()) == before_rows
    assert _path().read_bytes() == before_bytes


@pytest.mark.parametrize("bad_id,label", [
    ("", "empty"),
    (True, "bool"),
    ("nonexistent-claim-id", "wrong-id"),
])
def test_q2313_bad_claim_id_shapes_refused_no_mutation(seats, bad_id, label):
    seat = seats["opencode"]
    sol = seats["sol1"]
    _claim(seats)
    before = _path().read_bytes()
    with pytest.raises(ValueError, match="claim ID"):
        fly.release_with_notice(sol, seat, "done", "lead", notifier=None, inbox=bad_id)
    assert _path().read_bytes() == before, label
    assert fly.status("dev", seat)["holder"] == sol["name"]


@pytest.mark.parametrize("mutation,label", [
    ({"session_id": "other-session"}, "wrong-session"),
    ({"address": "w9:p9"}, "wrong-terminal"),
    ({"name": "dev-sol2"}, "wrong-name"),
    ({"role": "sol2"}, "wrong-role-even-with-holder-identity"),
    ({"role": "lead"}, "nonholder-lead-role"),
])
def test_q2313_wrong_identity_refused_bytes_preserved(seats, mutation, label):
    seat = seats["opencode"]
    sol = seats["sol1"]
    claim = _claim(seats)["claim_id"]
    bad = dict(sol, **mutation)
    before = _path().read_bytes()
    with pytest.raises(ValueError):
        fly.release_with_notice(bad, seat, "done", "lead", notifier=None, inbox=claim)
    assert _path().read_bytes() == before, label
    assert fly.status("dev", seat)["holder"] == sol["name"]


def test_q2313_lead_with_correct_claim_id_still_refused(seats):
    """A nonholder lead cannot post an inbox release even with the exact
    correct claim ID: holder identity is required, not just the ID."""
    seat = seats["opencode"]
    sol = seats["sol1"]
    claim = _claim(seats)["claim_id"]
    before = _path().read_bytes()
    with pytest.raises(ValueError, match="Sol holder"):
        fly.release_with_notice(seats["lead"], seat, "done", "lead", notifier=None, inbox=claim)
    assert _path().read_bytes() == before
    assert fly.status("dev", seat)["holder"] == sol["name"]


def test_q2313_foreign_team_release_never_touches_owning_team(seats, tmp_path):
    """A sender carrying a foreign team never affects the owning team's
    records: the owning ledger stays byte-identical."""
    seat = seats["opencode"]
    sol = seats["sol1"]
    claim = _claim(seats)["claim_id"]
    foreign = dict(sol, team="other")
    foreign_log = _path("other")
    foreign_bytes_before = foreign_log.read_bytes() if foreign_log.exists() else None
    before = _path("dev").read_bytes()
    notifier_calls = []
    result = fly.release_with_notice(
        foreign, seat, "done", "lead",
        notifier=lambda t, x: notifier_calls.append((t, x)) or ("delivered", None), inbox=claim)
    # actual observed behavior, evidenced not labelled: the foreign team's own
    # empty ledger holds no claim, so the call is a foreign-scoped no-op that
    # returns holderless ownership without writing anything anywhere
    assert result["holder"] is None and result.get("claim_id") is None, (
        f"actual foreign no-op result shape: {result!r}")
    assert notifier_calls == [], "no notifier call may happen for the foreign attempt"
    assert _path("dev").read_bytes() == before, "owning team ledger mutated"
    foreign_bytes_after = foreign_log.read_bytes() if foreign_log.exists() else None
    assert foreign_bytes_after == foreign_bytes_before, "foreign ledger mutated"
    assert fly.status("dev", seat)["holder"] == sol["name"], "owner claim must still be current"
    assert fly.status("dev", seat)["claim_id"] == claim


def test_q2313_inbox_plus_prior_proof_rejected_pre_state(seats):
    seat = seats["opencode"]
    sol = seats["sol1"]
    claim = _claim(seats)["claim_id"]
    before = _path().read_bytes()
    with pytest.raises(ValueError, match="prior terminal notice"):
        fly.release_with_notice(sol, seat, "done", "lead", notifier=None,
                                inbox=claim, proof="some-proof")
    assert _path().read_bytes() == before
    assert fly.status("dev", seat)["holder"] == sol["name"]


def test_q2313_pending_uncertain_legacy_blocks_inbox_no_terminal_calls(seats):
    """Pending legacy uncertain transport with a matching correct claim ID:
    no conversion, no mutation, no extra terminal calls; the mismatch error
    names reconciliation."""
    seat = seats["opencode"]
    sol = seats["sol1"]
    claim = _claim(seats)["claim_id"]
    calls = []

    def uncertain_notifier(target, text):
        calls.append((target, text))
        return ("uncertain", "unknown")

    with pytest.raises(ValueError):
        fly.release_with_notice(sol, seat, "done", "lead", notifier=uncertain_notifier)
    assert len(calls) == 1  # exactly the original legacy attempt
    before = _path().read_bytes()
    with pytest.raises(ValueError, match="reconcile"):
        fly.release_with_notice(sol, seat, "done", "lead", notifier=uncertain_notifier, inbox=claim)
    assert _path().read_bytes() == before
    assert len(calls) == 1, "no extra terminal calls during refused inbox conversion"


def test_q2313_pending_retryable_legacy_blocks_inbox_no_mutation(seats):
    """Actual supported retryable disposition: the notifier's positive unsent
    outcome records release-notice-unsent (retryable), the initial attempt
    errors as refused-before-transport after exactly one terminal call, and
    the inbox retry is refused with the exact reconciliation message, no extra
    calls, unchanged bytes."""
    seat = seats["opencode"]
    sol = seats["sol1"]
    claim = _claim(seats)["claim_id"]
    calls = []

    def unsent_notifier(target, text):
        calls.append((target, text))
        return ("unsent", "no live terminal")

    with pytest.raises(ValueError, match="refused before transport"):
        fly.release_with_notice(sol, seat, "done", "lead", notifier=unsent_notifier)
    assert len(calls) == 1, f"exactly one initial terminal attempt, saw {len(calls)}"
    states = [r["action"] for r in _rows() if r["action"].startswith("release-notice")]
    assert "release-notice-unsent" in states, f"retryable disposition must be recorded: {states}"
    before = _path().read_bytes()
    with pytest.raises(ValueError, match="reconcile the existing terminal notice before using the inbox"):
        fly.release_with_notice(sol, seat, "done", "lead", notifier=unsent_notifier, inbox=claim)
    assert _path().read_bytes() == before
    assert len(calls) == 1, "no extra terminal calls during the refused inbox conversion"


def test_q2313_default_legacy_release_positive_preserved(seats):
    """Positive control: default legacy release still emits exactly one
    terminal notice to the allocating role and carries no inbox field."""
    seat = seats["opencode"]
    sol = seats["sol1"]
    _claim(seats)
    calls = []
    result = fly.release_with_notice(
        sol, seat, "legacy done", "lead",
        notifier=lambda target, text: calls.append((target, text)) or ("delivered", "proof-1"))
    assert result["holder"] is None
    assert len(calls) == 1, f"exactly one terminal notice, saw {len(calls)}"
    assert calls[0][0] == "astra", f"allocating-role target must be exactly astra: {calls}"
    assert calls[0][1] == "RELEASED opencode Q-2313 legacy done"
    releases = _release_rows()
    assert len(releases) == 1
    assert "inbox" not in releases[0]


def test_q2313_inbox_read_never_opens_foreign_team_log(seats, monkeypatch, capsys, tmp_path):
    """The reader opens only its own team log: a foreign team's ledger with
    sensitive-looking rows is never read, while the matching-team record IS
    shown (nonvacuous)."""
    foreign_log = fly._location("other")
    foreign_log.parent.mkdir(parents=True, exist_ok=True)
    foreign_row = {"action": "release", "inbox": "RELEASED opencode Q-SECRET foreign outcome",
                   "id": "foreign-id", "holder": "h", "at": "2026-01-01T00:00:00+00:00",
                   "allocator_role": "lead"}
    foreign_log.write_text(json.dumps(foreign_row) + "\n", encoding="utf-8")
    assert foreign_log.read_bytes(), "valid foreign ledger must exist at the real location"

    me = seats["sol1"]
    state = _team_detect(monkeypatch, seats, me)
    claim = _claim(seats, allocator="lead")["claim_id"]
    fly.release_with_notice(seats["sol1"], seats["opencode"], "own outcome", "lead",
                            notifier=None, inbox=claim)
    own_release_id = _release_rows()[0]["id"]

    opened = []
    original_events = fly._events

    def spy_events(path):
        opened.append(str(path))
        return original_events(path)

    monkeypatch.setattr(fly, "_events", spy_events)
    state["me"] = seats["lead"]
    capsys.readouterr()
    fly.command("inbox")
    out = capsys.readouterr().out
    line = next((ln for ln in out.splitlines() if "own outcome" in ln), None)
    assert line is not None, "nonvacuous: matching-team record must be shown"
    record = json.loads(line)
    assert record["id"] == own_release_id, "shown record is exactly the owning-team release row"
    assert record["inbox"] == "RELEASED opencode Q-2313 own outcome"
    assert "Q-SECRET" not in out and "foreign-id" not in out
    assert str(foreign_log) not in opened, f"foreign log opened: {opened}"
    assert str(_path("dev")) in opened, f"nonvacuous: owning ledger must actually be opened: {opened}"


def test_q2313_inbox_read_is_non_mutating_and_exact_fields(seats, monkeypatch, capsys):
    me = seats["sol1"]
    state = _team_detect(monkeypatch, seats, me)
    claim = _claim(seats, allocator="lead")["claim_id"]
    fly.release_with_notice(seats["sol1"], seats["opencode"], "field check", "lead",
                            notifier=None, inbox=claim)
    before = _path().read_bytes()
    capsys.readouterr()
    state["me"] = seats["lead"]
    fly.command("inbox")
    out = capsys.readouterr().out
    assert _path().read_bytes() == before, "reading the inbox mutates the ledger"
    line = next(ln for ln in out.splitlines() if "field check" in ln)
    record = json.loads(line)
    assert sorted(record) == ["at", "holder", "id", "inbox"]
    assert record["inbox"] == "RELEASED opencode Q-2313 field check"


@pytest.mark.parametrize("role", ["sol1", "sol2", "opencode"])
def test_q2313_ordinary_workers_cannot_read_inbox(seats, monkeypatch, role):
    """Each ordinary non-lead identity is independently refused the inbox;
    the observed sender role is asserted, not assumed."""
    me = seats["sol1"]
    state = _team_detect(monkeypatch, seats, me)
    claim = _claim(seats)["claim_id"]
    fly.release_with_notice(seats["sol1"], seats["opencode"], "hidden", "lead",
                            notifier=None, inbox=claim)
    state["me"] = seats[role]
    assert state["me"]["role"] == role, f"observed sender role must be exactly {role}"
    assert state["me"]["role"] not in {"lead", "astra"}
    with pytest.raises(ValueError, match="team leads"):
        fly.command("inbox")


def test_q2313_inbox_reader_after_flying_seat_closed(seats, monkeypatch, capsys):
    """The inbox read must not need a live flying seat: after the seat leaves
    the roster the allocating role still reads the stored release."""
    me = seats["sol1"]
    state = _team_detect(monkeypatch, seats, me)
    claim = _claim(seats, allocator="lead")["claim_id"]
    fly.release_with_notice(seats["sol1"], seats["opencode"], "post-close", "lead",
                            notifier=None, inbox=claim)
    seats.pop("opencode")
    capsys.readouterr()
    state["me"] = seats["lead"]
    assert fly.command("inbox") == 0
    assert "post-close" in capsys.readouterr().out


def test_q2313_append_failure_before_write_leaves_no_partial_state(seats, monkeypatch):
    """Before-append failure: an exploding _append inside the release path
    surfaces the failure and the ledger gains no release row. (A crash truly
    mid-write is an architectural torn-write limitation of append-only logs,
    not testable as atomicity here — reported, not claimed.)"""
    seat = seats["opencode"]
    sol = seats["sol1"]
    claim = _claim(seats)["claim_id"]
    original = fly._append
    calls = [0]

    def exploding(path, event):
        calls[0] += 1
        if event.get("action") == "release":
            raise OSError("injected storage failure before write")
        return original(path, event)

    monkeypatch.setattr(fly, "_append", exploding)
    before = _path().read_bytes()
    with pytest.raises(OSError):
        fly.release_with_notice(sol, seat, "done", "lead", notifier=None, inbox=claim)
    assert _path().read_bytes() == before
    assert fly.status("dev", seat)["holder"] == sol["name"]
    assert _release_rows() == []
