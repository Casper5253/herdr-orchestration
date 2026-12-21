import json

import pytest

from hx import fly, host
from test_q2043 import allocate_clean, log_events, seats  # noqa: F401


def allocate_file(seats, allocator="astra"):
    calls = []

    def notify(target, text):
        calls.append((target, text))
        return "delivered", None

    held = fly.allocate(seats[allocator], seats["opencode"], "pod1", "lead",
                        notifier=notify, file_only_release=True)
    return held, calls


def claim_file(seats):
    allocate_file(seats)
    held = fly.change("claim", seats["sol1"], seats["opencode"], "Q-2372", "lead")
    return dict(held, id=held["claim_id"])


def test_function_opt_in_persists_exact_mode_through_allocation_claim_and_release(seats):
    held = claim_file(seats)
    rows = log_events()
    allocation = next(row for row in rows if row["action"] == "allocate")
    claim = next(row for row in rows if row["action"] == "claim")
    assert allocation["release_mode"] == "file"
    assert held["release_mode"] == "file"
    assert claim["allocation_id"] == allocation["id"]
    assert claim["release_mode"] == "file"
    assert fly.status("dev", seats["opencode"])["release_mode"] == "file"

    fly.release_with_notice(seats["sol1"], seats["opencode"], "done", "lead",
                            notifier=lambda *_: pytest.fail("terminal transport"), inbox=claim["id"])
    release = next(row for row in log_events() if row["action"] == "release")
    assert release["claim_id"] == claim["id"]
    assert release["allocation_id"] == allocation["id"]
    assert release["release_mode"] == "file"
    assert release["notice_required"] is False


def test_cli_allocate_file_only_flag_and_plain_release_guidance(seats, monkeypatch, capsys):
    from hx.__main__ import main

    current = {"member": seats["astra"]}

    class Team:
        def own(self):
            return current["member"]

        def team(self, prefix):
            return {row["name"]: row for row in seats.values()}

    monkeypatch.setattr(host, "detect", Team)
    monkeypatch.setattr(fly, "_notify_allocate_advisory", lambda team, sol: lambda target, text: ("delivered", None))
    assert main(["fly", "allocate", "pod1", "--file-only-release"]) == 0
    current["member"] = seats["sol1"]
    assert main(["fly", "claim", "Q-2372"]) == 0
    claim = fly.status("dev", seats["opencode"])["claim_id"]
    capsys.readouterr()
    assert main(["fly", "release", "--outcome", "done"]) == 1
    err = capsys.readouterr().err
    assert f"hx fly release --inbox {claim}" in err


def test_plain_release_refuses_before_any_mutation_or_notifier_on_both_entry_points(seats):
    claim = claim_file(seats)
    path = fly._location("dev")
    before = path.read_bytes()

    def forbidden(target, text):
        raise AssertionError("terminal notifier was called")

    for release in (
        lambda: fly.release_with_notice(seats["sol1"], seats["opencode"], "done", "lead", notifier=forbidden),
        lambda: fly.change("release", seats["sol1"], seats["opencode"], None, "lead"),
        lambda: fly.release_with_notice(seats["lead"], seats["opencode"], "done", "lead", notifier=forbidden),
    ):
        with pytest.raises(ValueError, match=f"hx fly release --inbox {claim['id']}"):
            release()
    assert path.read_bytes() == before
    assert fly.status("dev", seats["opencode"])["holder"] == "dev-sol1"


def test_exact_inbox_release_is_atomic_once_and_only_recorded_allocator_reads_it(seats, monkeypatch, capsys):
    claim = claim_file(seats)
    calls = []
    result = fly.release_with_notice(
        seats["sol1"], seats["opencode"], "six findings", "lead",
        notifier=lambda target, text: calls.append((target, text)) or ("delivered", None),
        inbox=claim["id"])
    assert result["holder"] is None
    assert calls == []
    before = log_events()
    fly.release_with_notice(seats["sol1"], seats["opencode"], "six findings", "lead",
                            notifier=lambda *_: pytest.fail("terminal transport"), inbox=claim["id"])
    assert log_events() == before
    assert sum(row["action"] == "release" for row in before) == 1
    release = next(row for row in before if row["action"] == "release")
    assert release["notice_required"] is False
    assert "six findings" in release["inbox"]

    current = {"member": seats["lead"]}

    class Team:
        def own(self):
            return current["member"]

        def team(self, prefix):
            return {row["name"]: row for row in seats.values()}

    monkeypatch.setattr(host, "detect", Team)
    seats.pop("opencode")
    capsys.readouterr()
    fly.command("inbox")
    assert "six findings" not in capsys.readouterr().out
    current["member"] = seats["sol1"]
    with pytest.raises(ValueError):
        fly.command("inbox")
    current["member"] = seats["astra"]
    fly.command("inbox")
    assert "six findings" in capsys.readouterr().out


def test_duplicate_allocation_replay_preserves_file_mode_and_intent_without_downgrade(seats):
    held, calls = allocate_file(seats)
    allocation_count = sum(row["action"] == "allocate" for row in log_events())
    assert allocation_count == 1
    assert calls == [("sol1", "ALLOCATE opencode pod1 file-only release")]

    assert fly.allocate(seats["astra"], seats["opencode"], "pod1", "lead",
                        notifier=lambda *_: pytest.fail("new advisory"))["release_mode"] == "file"
    assert fly.allocate(seats["astra"], seats["opencode"], "pod1", "lead",
                        notifier=lambda *_: pytest.fail("new advisory"),
                        file_only_release=True)["release_mode"] == "file"
    with pytest.raises(ValueError, match="release mode"):
        fly.allocate(seats["astra"], seats["opencode"], "pod1", "lead",
                     notifier=lambda *_: pytest.fail("new advisory"), file_only_release=False)
    assert sum(row["action"] == "allocate" for row in log_events()) == allocation_count
    assert calls == [("sol1", "ALLOCATE opencode pod1 file-only release")]
    assert fly.status("dev", seats["opencode"])["release_mode"] == "file"


def test_existing_normal_allocation_cannot_be_flipped_in_place(seats):
    allocate_clean(seats)
    before = fly._location("dev").read_bytes()
    with pytest.raises(ValueError, match="release mode"):
        fly.allocate(seats["astra"], seats["opencode"], "pod1", "lead",
                     notifier=lambda *_: pytest.fail("new advisory"), file_only_release=True)
    assert fly._location("dev").read_bytes() == before
    assert fly.allocate(seats["astra"], seats["opencode"], "pod1", "lead",
                        notifier=lambda *_: pytest.fail("new advisory"))["release_mode"] == "normal"


def test_fresh_allocation_after_closed_file_lifecycle_defaults_to_normal_terminal_release(seats):
    claim = claim_file(seats)
    old_allocation = fly.status("dev", seats["opencode"])["allocation_id"]
    fly.release_with_notice(seats["sol1"], seats["opencode"], "done", "lead",
                            notifier=lambda *_: pytest.fail("terminal transport"), inbox=claim["id"])

    held = fly.allocate(seats["astra"], seats["opencode"], "pod1", "lead",
                        notifier=lambda target, text: ("delivered", None))
    assert held["allocation_id"] != old_allocation
    assert held["release_mode"] == "normal"
    fresh = fly.change("claim", seats["sol1"], seats["opencode"], "Q-2373", "lead")
    calls = []
    fly.release_with_notice(seats["sol1"], seats["opencode"], "done", "lead",
                            notifier=lambda target, text: calls.append((target, text)) or ("delivered", None))
    assert calls == [("astra", "RELEASED opencode Q-2373 done")]
    release = next(row for row in reversed(log_events()) if row["action"] == "release")
    assert release["release_mode"] == "normal"
    assert release["claim_id"] == fresh["claim_id"]


def test_stale_inbox_id_and_wrong_holder_session_never_write_or_transport(seats):
    stale = claim_file(seats)["id"]
    fly.release_with_notice(seats["sol1"], seats["opencode"], "done", "lead",
                            notifier=lambda *_: pytest.fail("terminal transport"), inbox=stale)
    allocate_file(seats)
    fresh = fly.change("claim", seats["sol1"], seats["opencode"], "Q-2374", "lead")["claim_id"]
    before = fly._location("dev").read_bytes()
    for bad in (stale, "", True):
        with pytest.raises(ValueError):
            fly.release_with_notice(seats["sol1"], seats["opencode"], "done", "lead",
                                    notifier=lambda *_: pytest.fail("terminal transport"), inbox=bad)
    wrong = dict(seats["sol1"], session_id="replacement")
    with pytest.raises(ValueError):
        fly.release_with_notice(wrong, seats["opencode"], "done", "lead",
                                notifier=lambda *_: pytest.fail("terminal transport"), inbox=fresh)
    assert fly._location("dev").read_bytes() == before
    assert fly.status("dev", seats["opencode"])["holder"] == "dev-sol1"


def test_prior_unresolved_terminal_notice_does_not_repair_or_replay_through_file_claim(seats):
    allocate_clean(seats)
    fly.change("claim", seats["sol1"], seats["opencode"], "Q-2361", "lead")
    calls = []
    with pytest.raises(ValueError, match="uncertain"):
        fly.release_with_notice(seats["sol1"], seats["opencode"], "done", "lead",
                                notifier=lambda target, text: calls.append((target, text)) or ("uncertain", "stuck"))
    allocate_file(seats)
    claim = dict(fly.change("claim", seats["sol1"], seats["opencode"], "Q-2364", "lead"))
    claim["id"] = claim["claim_id"]
    before = fly._location("dev").read_bytes()
    with pytest.raises(ValueError, match=f"hx fly release --inbox {claim['id']}"):
        fly.release_with_notice(seats["sol1"], seats["opencode"], "done", "lead",
                                notifier=lambda *_: pytest.fail("terminal transport"))
    assert fly._location("dev").read_bytes() == before
    assert calls == [("astra", "RELEASED opencode Q-2361 done")]


def test_malformed_mode_and_conflicting_binding_reject_without_write_or_transport(seats):
    claim_file(seats)
    path = fly._location("dev")
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    rows[0]["release_mode"] = "sometimes"
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    before = path.read_bytes()
    with pytest.raises(ValueError, match="release mode"):
        fly.status("dev", seats["opencode"])
    assert path.read_bytes() == before


def test_explicit_claim_mode_cannot_contradict_its_allocation(seats):
    claim_file(seats)
    path = fly._location("dev")
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    claim = next(row for row in rows if row["action"] == "claim")
    claim["release_mode"] = "normal"
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    before = path.read_bytes()
    with pytest.raises(ValueError, match="binding"):
        fly.release_with_notice(seats["sol1"], seats["opencode"], "done", "lead",
                                notifier=lambda *_: pytest.fail("terminal transport"), inbox=claim["id"])
    assert path.read_bytes() == before


def test_malformed_allocate_flag_is_rejected_before_write_or_transport(seats):
    before_path = fly._location("dev")
    before = before_path.read_bytes() if before_path.exists() else None
    with pytest.raises(ValueError, match="file_only_release"):
        fly.allocate(seats["astra"], seats["opencode"], "pod1", "lead",
                     notifier=lambda *_: pytest.fail("advisory"), file_only_release="file")
    assert (before_path.read_bytes() if before_path.exists() else None) == before


def test_duplicate_allocation_identity_cannot_change_mode_or_binding(seats):
    claim_file(seats)
    path = fly._location("dev")
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    duplicate = dict(next(row for row in rows if row["action"] == "allocate"))
    duplicate["release_mode"] = "normal"
    rows.append(duplicate)
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    before = path.read_bytes()
    with pytest.raises(ValueError, match="binding"):
        fly.status("dev", seats["opencode"])
    assert path.read_bytes() == before


def test_reallocation_over_an_open_claim_is_a_conflict_not_a_mode_change(seats):
    claim_file(seats)
    path = fly._location("dev")
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    replacement = dict(next(row for row in rows if row["action"] == "allocate"))
    replacement["id"] = "replacement-allocation"
    replacement["release_mode"] = "normal"
    rows.append(replacement)
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    before = path.read_bytes()
    with pytest.raises(ValueError, match="binding"):
        fly.status("dev", seats["opencode"])
    assert path.read_bytes() == before
