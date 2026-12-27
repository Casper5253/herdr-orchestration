"""A turn's own user input is the witness, even if a different receipt arrived last."""
from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools" / "teamboard"))
import collect

SESSION = "12345678-1111-2222-3333-123456789abc"
PICKUP = "6c477c905b8f4554ab83b197d3b3cb7a"


def stamp(time):
    return f"2026-12-24T{time}+01:00"


@pytest.fixture
def seat(tmp_path, monkeypatch):
    monkeypatch.setenv("HX_CODEX_SESSIONS_DIR", str(tmp_path))
    monkeypatch.setattr(collect, "_v1_hierarchy", lambda *_: None)
    monkeypatch.setattr(collect, "read_devin_cloud_slots", lambda *_: ([], None))
    return dict(name="dev-sol-orch", team="dev", role="sol-orch", agent="codex",
                session_id=SESSION, status="working", cwd=str(tmp_path), terminal="t1",
                title="Q-999 old terminal title")


def envelope(seat, sender, rid, body, created, delivered=None, *, pointer=True, **extra):
    path = Path(seat["cwd"]) / ".hx" / "outbox" / sender.replace("-", "__", 1) / f"{rid}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    text = f"[team from {sender}] " + (f"Long report ready. Read {path}." if pointer else body)
    row = dict(id=rid, sender=sender, target=seat["name"], session_id=SESSION, pointer=pointer,
               body=body, text=text, state="delivered" if delivered else "uncertain",
               created_at=stamp(created), updated_at=stamp(delivered or created),
               delivered_at=stamp(delivered) if delivered else None)
    path.write_text(json.dumps({**row, **extra}), encoding="utf-8")
    return f'<hc from="t10n">{text}</hc>'


def turn(seat, start, *inputs, end=None, meta=SESSION):
    seat["status_ms"] = int(datetime.fromisoformat(stamp(start)).timestamp() * 1000)
    path = Path(seat["cwd"]) / f"rollout-{SESSION}.jsonl"
    rows = [("session_meta", dict(id=meta)), ("event_msg", dict(type="task_started", turn_id="active"))]
    for text in inputs:
        rows.append(("response_item", dict(type="message", role="user",
                                           content=[dict(type="input_text", text=text)])))
    if end:
        rows.append(("event_msg", dict(type=end, turn_id="active")))
    path.write_text("".join(json.dumps(dict(timestamp=stamp(start), type=kind, payload=p)) + "\n"
                            for kind, p in rows), encoding="utf-8")
    return path


def snapshot(seat, now="15:44:02"):
    return collect.collect(now=datetime.fromisoformat(stamp(now)), roots=[Path(seat["cwd"]) / ".hx"],
                           hc_workers=[seat], busy_reader=False)


def topic(board):
    row = next(a for a in board["agents"] if a["name"] == board["workers"][0]["name"])
    return (row.get("task") or {}).get("ref")


@pytest.mark.parametrize("case", [
    "registered", "unregistered", "relabelled", "other provider", "old generation", "other session",
])
def test_astra_pickup_requires_a_matching_live_identity(seat, monkeypatch, tmp_path, case):
    role = "astra-unlisted" if case == "unregistered" else "astra-team"
    seat.update(name=f"dev-{role}", role=role)
    message = envelope(seat, "dev-lead", PICKUP, "Q-2876", "15:43:20")
    turn(seat, "15:43:27", message)
    detail = dict(name=seat["name"], labels={"team": "dev", "role": role}, address="t1",
                  status={"app": "opencode" if case == "other provider" else "codex", "state": "working"},
                  cwd=seat["cwd"], pid=123, created_ms=456, status_ms=seat["status_ms"])
    listed = detail
    if case == "relabelled":
        listed = dict(detail, name="dev-astra-news", labels={"team": "dev", "role": "astra-news"})
    monkeypatch.setattr(collect, "_run_hc", lambda args, exe: {"terminals": [listed]} if args[0] == "ls" else detail)
    monkeypatch.setattr(collect.host, "_process_parents", lambda: {123: 1})
    monkeypatch.setattr(collect.host, "_hc_state_dir", lambda: tmp_path)
    session = "98765432-1111-2222-3333-123456789abc" if case == "other session" else SESSION
    binding = dict(v=2, terminal="t1", terminal_created_ms=455 if case == "old generation" else 456,
                   provider="codex", provider_pid=123, session_id=session)
    (tmp_path / "hc-bindings").mkdir()
    (tmp_path / "hc-bindings" / "t1.json").write_text(json.dumps(binding), encoding="utf-8")
    if case in {"unregistered", "relabelled", "other provider"}:
        monkeypatch.setattr(collect.host, "_hc_binding", lambda *_: pytest.fail("untrusted binding read"))

    board = collect.collect(now=datetime.fromisoformat(stamp("15:44:02")), roots=[tmp_path / ".hx"],
                            trusted_team="dev", busy_reader=False)
    assert topic(board) == ("Q-2876" if case == "registered" else None)
    if case != "registered":
        assert board["workers"][0]["task"] is None
        reason = board["workers"][0]["task_unknown_reason"]
        assert reason == next(a for a in board["agents"] if a["name"] == seat["name"])["task_unknown_reason"]
        if case in {"relabelled", "unregistered", "old generation"}:
            assert "verify this session" in reason
        elif case == "other provider":
            assert "check this agent" in reason
        else:
            assert "No matching message" in reason


def test_dec24_154402_picked_up_report_supersedes_older_brief(seat):
    envelope(seat, "dev-lead", "ece6c4b39ab84a2586180f4af586e4ba",
             "Read .hx/briefs/Q-2762.md", "13:17:31", "13:18:45", pointer=False)
    report = envelope(seat, "dev-sol2", PICKUP, "[team report from dev-sol2] Q-2757 WHY: private-detail",
                      "15:42:18", "15:43:29")
    turn(seat, "15:43:27", report)
    board = snapshot(seat)
    assert topic(board) == "Q-2757"
    assert board["workers"][0]["task"]["ref"] == "Q-2757"
    assert board["workers"][0]["progress"] is None
    assert "private-detail" not in json.dumps(board)


def test_dec24_late_q2727_receipt_does_not_replace_q2756_pickup(seat):
    seat.update(name="dev-sol1", role="sol1")
    picked = envelope(seat, "dev-sol-orch", "5a6a8931b8db4c6fa320a175147bae77",
                      "Work on Q-2756", "12:59:50")
    envelope(seat, "dev-lead", "2ad51d092224480a82b481dcf306c2b8",
             "Earlier Q-2727", "12:33:28", "13:00:36")
    turn(seat, "13:00:22", picked)
    assert topic(snapshot(seat, "13:00:56")) == "Q-2756"


@pytest.mark.parametrize("created,updated", [
    ("15:43:28", "15:43:30"),
    ("15:43:20", "15:44:03"),
])
def test_board_needs_an_envelope_created_by_pickup_and_visible_at_snapshot(seat, created, updated):
    message = envelope(seat, "dev-lead", PICKUP, "Q-2757", created, updated)
    turn(seat, "15:43:27", message)
    assert topic(snapshot(seat)) is None


def test_input_after_observation_does_not_change_the_current_topic(seat):
    first = envelope(seat, "dev-lead", PICKUP, "Q-2757", "15:43:22")
    later = envelope(seat, "dev-lead", "b" * 32, "Q-2758", "15:43:48")
    path = turn(seat, "15:43:27", first)
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(dict(timestamp=stamp("15:44:06"), type="event_msg",
                                     payload=dict(type="user_message", message=later))) + "\n")
    assert topic(snapshot(seat)) == "Q-2757"
    assert topic(snapshot(seat, "15:44:07")) is None


@pytest.mark.parametrize("changes", [
    {"session_id": "unrelated"}, {"target": "dev-sol1"}, {"unverified_sender": "someone"},
    {"state": "cancelled"}, {"task_id": "F-24"}, {"batch_messages": ["Q-2757", "Q-998"]},
    {"id": "a" * 32},
])
def test_unbound_or_conflicting_envelope_is_unknown(seat, changes):
    message = envelope(seat, "dev-lead", PICKUP, "Q-2757", "15:43:20", **changes)
    turn(seat, "15:43:27", message)
    assert topic(snapshot(seat)) is None


@pytest.mark.parametrize("end", ["task_complete", "turn_aborted", "task_started"])
def test_closed_or_replaced_turn_cannot_supply_a_topic(seat, end):
    message = envelope(seat, "dev-lead", PICKUP, "Read .hx/briefs/Q-2757.md",
                       "15:43:26", "15:43:28", pointer=False)
    turn(seat, "15:43:27", message, end=end)
    board = snapshot(seat)
    assert topic(board) is None
    assert board["workers"][0]["task"] is None
    assert "old terminal title" not in json.dumps(board)


def test_rollout_must_be_unambiguous_and_complete(seat):
    msg = envelope(seat, "dev-lead", PICKUP, "Q-2757", "15:43:25", pointer=False)
    turn(seat, "15:43:27", msg, meta="other")
    assert topic(snapshot(seat)) is None
    path = turn(seat, "15:43:27", msg)
    assert topic(snapshot(seat)) == "Q-2757"
    seat["status_ms"] += 20000
    assert topic(snapshot(seat)) is None
    seat["status_ms"] -= 20000
    with path.open("ab") as stream:
        stream.write(b'{"type":"event_msg","payload":')
    assert topic(snapshot(seat)) is None


def test_direct_input_must_match_exactly_and_uniquely(seat):
    text = "Handle Q-2757 confidential"
    msg = envelope(seat, "dev-lead", PICKUP, text, "15:43:25", pointer=False)
    turn(seat, "15:43:27", msg.replace("Handle", "Other"))
    assert topic(snapshot(seat)) is None
    turn(seat, "15:43:27", msg)
    board = snapshot(seat)
    assert topic(board) == "Q-2757"
    assert "confidential" not in json.dumps(board)
    envelope(seat, "dev-lead", "b" * 32, text, "15:43:28", pointer=False)
    assert topic(snapshot(seat)) is None


@pytest.mark.parametrize("other", ["Q-2758", "Q-2757 and F-22", "no reference"])
def test_steering_cannot_leave_an_unsupported_topic_on_screen(seat, other):
    first = envelope(seat, "dev-lead", PICKUP, "Q-2757", "15:43:20")
    second = envelope(seat, "dev-lead", "a" * 32, other, "15:43:30", pointer=False)
    turn(seat, "15:43:27", first, second)
    result = snapshot(seat)
    assert topic(result) is None
    assert "single brief" in result["workers"][0]["task_unknown_reason"]
    turn(seat, "15:43:27", first, "A new direct request")
    assert topic(snapshot(seat)) is None


def test_event_alias_is_user_evidence_but_an_assistant_quote_is_not(seat):
    text = envelope(seat, "dev-lead", PICKUP, "Q-2757", "15:43:20")
    path = turn(seat, "15:43:27")
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(dict(timestamp=stamp("15:43:30"), type="response_item", payload=dict(type="message", role="assistant",
                                content=[dict(type="output_text", text=text)]))) + "\n")
    assert topic(snapshot(seat)) is None
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(dict(timestamp=stamp("15:43:32"), type="event_msg",
                                     payload=dict(type="user_message", message=text))) + "\n")
    assert topic(snapshot(seat)) == "Q-2757"
