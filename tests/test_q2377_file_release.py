import json

import pytest

from hx import fly, host
from test_q2043 import delivered_proof, log_events, proof_authority, seats  # noqa: F401


def delivered(target, text):
    return "delivered", None


def allocate_normal_pod2(seats):
    return fly.allocate(seats["lead"], seats["opencode"], "pod2", "lead", notifier=delivered)


def allocate_file_pod2(seats):
    return fly.allocate(seats["lead"], seats["opencode"], "pod2", "lead",
                        notifier=delivered, file_only_release=True)


def exact_deadlock_setup(seats):
    allocate_normal_pod2(seats)
    fly.change("claim", seats["sol2"], seats["opencode"], "Q-2361", "lead")
    calls = []

    def uncertain(target, text):
        calls.append((target, text))
        return "uncertain", "terminal write outcome unknown"

    with pytest.raises(ValueError, match="uncertain"):
        fly.release_with_notice(seats["sol2"], seats["opencode"], "done", "lead", notifier=uncertain)
    allocate_file_pod2(seats)
    held = fly.change("claim", seats["sol2"], seats["opencode"], "Q-2364", "lead")
    return dict(held, id=held["claim_id"]), calls


def forbidden_notifier(target, text):
    raise AssertionError("terminal notifier was called")


def test_old_uncertain_notice_does_not_deadlock_exact_new_file_inbox_release(seats):
    claim, calls = exact_deadlock_setup(seats)
    path = fly._location("dev")
    before = path.read_bytes()

    result = fly.release_with_notice(seats["sol2"], seats["opencode"], "done", "lead",
                                     notifier=forbidden_notifier, inbox=claim["id"])

    assert result["holder"] is None
    after = path.read_bytes()
    assert after.startswith(before)
    added = after[len(before):].decode("utf-8").splitlines()
    assert len(added) == 1
    row = json.loads(added[0])
    assert row["action"] == "release"
    assert row["claim_id"] == claim["id"]
    assert row["allocation_id"] == claim["allocation_id"]
    assert row["release_mode"] == "file"
    assert row["notice_required"] is False
    assert calls == [("lead", "RELEASED opencode Q-2361 done")]


def test_plain_file_release_still_refuses_before_replaying_old_uncertain_notice(seats):
    claim, calls = exact_deadlock_setup(seats)
    before = fly._location("dev").read_bytes()
    with pytest.raises(ValueError, match=f"hx fly release --inbox {claim['id']}"):
        fly.release_with_notice(seats["sol2"], seats["opencode"], "done", "lead",
                                notifier=forbidden_notifier)
    with pytest.raises(ValueError, match=f"hx fly release --inbox {claim['id']}"):
        fly.change("release", seats["sol2"], seats["opencode"], None, "lead")
    assert fly._location("dev").read_bytes() == before
    assert calls == [("lead", "RELEASED opencode Q-2361 done")]
    assert fly.status("dev", seats["opencode"])["holder"] == "dev-sol2"


def test_exact_old_proof_reconciles_only_old_notice_without_closing_file_claim(seats):
    claim, calls = exact_deadlock_setup(seats)
    old_intent = next(row for row in log_events()
                      if row["action"] == "release-notice-intent"
                      and row.get("text") == "RELEASED opencode Q-2361 done")
    before = fly._location("dev").read_bytes()

    result = fly.release_with_notice(
        seats["sol2"], seats["opencode"], "done", "lead",
        notifier=forbidden_notifier,
        proof=delivered_proof(old_intent), proof_verifier=proof_authority)

    assert result["holder"] == "dev-sol2"
    assert result["task"] == "Q-2364"
    after = fly._location("dev").read_bytes()
    assert after.startswith(before)
    added = [json.loads(line) for line in after[len(before):].decode("utf-8").splitlines()]
    assert [row["action"] for row in added] == ["release-notice-delivered"]
    assert added[0]["lifecycle"] == old_intent["lifecycle"]
    assert added[0]["notice"] == old_intent["id"]
    assert calls == [("lead", "RELEASED opencode Q-2361 done")]
    assert fly.status("dev", seats["opencode"])["claim_id"] == claim["id"]


def test_wrong_old_proof_never_closes_or_mutates_file_claim(seats):
    claim, _calls = exact_deadlock_setup(seats)
    old_intent = next(row for row in log_events() if row["action"] == "release-notice-intent")
    wrong = dict(delivered_proof(old_intent), lifecycle="different-lifecycle")
    before = fly._location("dev").read_bytes()
    with pytest.raises(ValueError, match="matched proof"):
        fly.release_with_notice(seats["sol2"], seats["opencode"], "done", "lead",
                                notifier=forbidden_notifier,
                                proof=wrong, proof_verifier=proof_authority)
    assert fly._location("dev").read_bytes() == before
    assert fly.status("dev", seats["opencode"])["claim_id"] == claim["id"]


def test_duplicate_file_release_stays_harmless_and_stale_id_cannot_close_fresh_claim(seats):
    claim, _calls = exact_deadlock_setup(seats)
    fly.release_with_notice(seats["sol2"], seats["opencode"], "done", "lead",
                            notifier=forbidden_notifier, inbox=claim["id"])
    before = fly._location("dev").read_bytes()
    fly.release_with_notice(seats["sol2"], seats["opencode"], "done", "lead",
                            notifier=forbidden_notifier, inbox=claim["id"])
    assert fly._location("dev").read_bytes() == before

    allocate_normal_pod2(seats)
    fresh = fly.change("claim", seats["sol2"], seats["opencode"], "Q-2365", "lead")["claim_id"]
    before = fly._location("dev").read_bytes()
    with pytest.raises(ValueError, match="claim"):
        fly.release_with_notice(seats["sol2"], seats["opencode"], "done", "lead",
                                notifier=forbidden_notifier, inbox=claim["id"])
    assert fly._location("dev").read_bytes() == before
    assert fly.status("dev", seats["opencode"])["claim_id"] == fresh


def rows_after_file_claim(seats):
    fly.allocate(seats["lead"], seats["opencode"], "pod1", "lead",
                 notifier=delivered, file_only_release=True)
    fly.change("claim", seats["sol1"], seats["opencode"], "Q-9000", "lead")
    return [json.loads(line) for line in fly._location("dev").read_text(encoding="utf-8").splitlines()]


def write_rows(rows):
    path = fly._location("dev")
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    return path


def assert_fail_closed_without_write_or_transport(seats, path):
    before = path.read_bytes()
    with pytest.raises(ValueError, match="binding|association|release mode"):
        fly.status("dev", seats["opencode"])
    with pytest.raises(ValueError, match="binding|association|release mode"):
        fly.change("release", seats["sol1"], seats["opencode"], None, "lead")
    with pytest.raises(ValueError, match="binding|association|release mode"):
        fly.release_with_notice(seats["sol1"], seats["opencode"], "done", "lead",
                                notifier=forbidden_notifier)
    assert path.read_bytes() == before


def test_lead_repro_file_claim_without_allocation_rows_or_id_fails_closed(seats, monkeypatch, capsys):
    rows = rows_after_file_claim(seats)
    claim = next(row for row in rows if row["action"] == "claim")
    claim = dict(claim)
    claim.pop("allocation_id", None)
    path = write_rows([claim])
    assert_fail_closed_without_write_or_transport(seats, path)

    current = {"member": seats["sol1"]}

    class Team:
        def own(self):
            return current["member"]

        def team(self, prefix):
            return {row["name"]: row for row in seats.values()}

    from hx.__main__ import main
    monkeypatch.setattr(host, "detect", Team)
    before = path.read_bytes()
    capsys.readouterr()
    assert main(["fly", "release", "--outcome", "done"]) == 1
    assert path.read_bytes() == before


def test_lead_repro_missing_allocation_mode_and_claim_id_fails_closed(seats):
    rows = rows_after_file_claim(seats)
    allocation = next(row for row in rows if row["action"] == "allocate")
    claim = next(row for row in rows if row["action"] == "claim")
    allocation.pop("release_mode", None)
    claim.pop("allocation_id", None)
    path = write_rows(rows)
    assert_fail_closed_without_write_or_transport(seats, path)


@pytest.mark.parametrize("mutation", ["lost-allocation-id", "wrong-allocation-mode", "wrong-claim-mode", "reverse"])
def test_file_mode_binding_mutations_fail_closed(seats, mutation):
    rows = rows_after_file_claim(seats)
    allocation = next(row for row in rows if row["action"] == "allocate")
    claim = next(row for row in rows if row["action"] == "claim")
    if mutation == "lost-allocation-id":
        claim.pop("allocation_id", None)
    elif mutation == "wrong-allocation-mode":
        allocation["release_mode"] = "normal"
    elif mutation == "wrong-claim-mode":
        claim["release_mode"] = "normal"
    elif mutation == "reverse":
        rows.remove(allocation)
        rows.remove(claim)
        rows.insert(0, claim)
        rows.insert(1, allocation)
    path = write_rows(rows)
    assert_fail_closed_without_write_or_transport(seats, path)


@pytest.mark.parametrize("target", ["allocation", "claim"])
@pytest.mark.parametrize("bad", [None, True, 3, [], {}])
def test_malformed_release_mode_types_fail_closed(seats, target, bad):
    rows = rows_after_file_claim(seats)
    row = next(item for item in rows if item["action"] == ("allocate" if target == "allocation" else "claim"))
    row["release_mode"] = bad
    path = write_rows(rows)
    before = path.read_bytes()
    with pytest.raises(ValueError, match="release mode"):
        fly.status("dev", seats["opencode"])
    assert path.read_bytes() == before


@pytest.mark.parametrize("field,value", [
    ("allocator", "dev-astra"),
    ("allocator_role", "astra"),
    ("allocator_terminal", "wrong-terminal"),
    ("allocator_session", "wrong-session"),
])
def test_file_claim_allocator_identity_mismatch_fails_closed(seats, field, value):
    rows = rows_after_file_claim(seats)
    claim = next(row for row in rows if row["action"] == "claim")
    claim[field] = value
    path = write_rows(rows)
    assert_fail_closed_without_write_or_transport(seats, path)


def test_file_allocation_claim_missing_mode_or_association_fails_closed(seats):
    rows = rows_after_file_claim(seats)
    claim = next(row for row in rows if row["action"] == "claim")
    claim.pop("release_mode", None)
    path = write_rows(rows)
    assert_fail_closed_without_write_or_transport(seats, path)

def test_valid_file_binding_and_legacy_normal_rows_remain_accepted(seats):
    rows_after_file_claim(seats)
    assert fly.status("dev", seats["opencode"])["release_mode"] == "file"

    # A separate truly legacy normal allocation has no new-mode fields and remains readable.
    seats2 = seats
    path = fly._location("dev")
    path.write_text(json.dumps({
        "at": "2026-12-18T00:00:00+00:00", "action": "allocate",
        "by": "dev-astra", "pod": "pod1",
    }) + "\n", encoding="utf-8")
    held = fly.allocate(seats2["astra"], seats2["opencode"], "pod1", "lead", notifier=delivered)
    assert held["release_mode"] == "normal"


def test_file_claim_cannot_bind_an_older_allocation_after_replacement(seats):
    rows = rows_after_file_claim(seats)
    allocation = next(row for row in rows if row["action"] == "allocate")
    claim_index = next(index for index, row in enumerate(rows) if row["action"] == "claim")
    replacement = dict(allocation, id="replacement-file-allocation")
    rows.insert(claim_index, replacement)
    path = write_rows(rows)
    assert_fail_closed_without_write_or_transport(seats, path)


def test_file_rows_require_their_own_nonempty_lifecycle_ids(seats):
    valid_rows = rows_after_file_claim(seats)
    for action in ("allocate", "claim"):
        rows = json.loads(json.dumps(valid_rows))
        row = next(item for item in rows if item["action"] == action)
        row["id"] = ""
        path = write_rows(rows)
        before = path.read_bytes()
        with pytest.raises(ValueError, match="binding|association"):
            fly.status("dev", seats["opencode"])
        assert path.read_bytes() == before
