"""Q-2783/Q-2961: a queued Codex preview is queue evidence, not delivery proof."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from hx import host, say, usage
from test_q2018_busy_codex import SID, record, scenario  # noqa: F401

_FIXTURES = Path(__file__).parent / "fixtures" / "q2783"
_MESSAGE = json.loads((_FIXTURES / "message.json").read_text(encoding="utf-8"))
_SENDER = {"address": "t13d", "name": "dev-devin2"}
_TEXT = _MESSAGE["text"]


def _screen(name: str) -> str:
    return (_FIXTURES / name).read_text(encoding="utf-8")


def _preview_host(scenario, monkeypatch: pytest.MonkeyPatch, name: str, after: str,
                  *, after_screen: str | None = None):
    monkeypatch.setattr(say, "_pointer_message", lambda *args, **kwargs: _TEXT)
    hc = scenario(name)
    hc.lead = host.Member(
        name="dev-devin2", team="dev", role="devin2", kind="codex", status="working",
        address="t13d", pid=43, created_ms=123456, session_id=SID,
        session_reason="v2 binding", focused=False, cwd="synthetic", turn=6,
    )
    hc.sol_orch = host.Member(
        name="dev-sol2", team="dev", role="sol2", kind="codex", status="working",
        address="t8m", pid=42, created_ms=123456, session_id=SID,
        session_reason="v2 binding", focused=False, cwd="synthetic", turn=7,
    )
    state = {"screen": _screen("codex-no-preview.txt")}
    hc.read = lambda target, lines=60: host.ReadText(state["screen"], complete=False, how="screen")
    hc.read_address = lambda address, lines: host.ReadText(state["screen"], complete=False, how="screen")
    hc.on_transport = lambda: state.update(screen=_screen(after) if after_screen is None else after_screen)
    return hc


def _outbox_record(hc) -> dict:
    path, = (hc.root / ".hx" / "outbox" / "dev__devin2").glob("*.json")
    return record(path)


@pytest.mark.parametrize("fixture,expected", [
    ("codex-working-preview.txt", True),
    ("codex-compacting-preview.txt", True),
    ("codex-other-preview.txt", False),
    ("codex-no-preview.txt", False),
])
def test_real_seat_preview_fixtures(fixture, expected):
    assert (host._codex_own_inputs(_screen(fixture), _TEXT, _SENDER) > 0) is expected


def test_cut_off_preview_path_must_match():
    screen = _screen("codex-working-preview.txt")
    assert host._codex_own_inputs(screen, _TEXT, _SENDER) > 0
    assert host._codex_own_inputs(screen.replace("Projects\\herdr-", "Projects\\elsewhere-"), _TEXT, _SENDER) == 0


def test_real_preview_matches_own_outbox_id_when_text_is_shortened():
    screen = _screen("codex-other-preview.txt")
    sender = {"address": "t10n", "name": "dev-lead"}
    assert host._codex_queued_preview_count(
        screen, "different message", sender,
        message_id="58eccb04188b475a9f5aa5ce0441e828") == 1
    assert host._codex_queued_preview_count(
        screen, "different message", sender, message_id="0" * 32) == 0



def test_preview_ending_before_id_matches_either_replacement_message_id():
    screen = _screen("codex-working-preview.txt")
    original = _MESSAGE["id"]
    assert original in _TEXT
    for letter in ("a", "b"):
        message_id = letter * 32
        text = _TEXT.replace(original, message_id)
        assert original not in text and message_id in text
        assert host._codex_queued_preview_count(
            screen, text, _SENDER, message_id=message_id) == 1
        assert host._codex_queued_preview_ends_before_id(
            screen, text, _SENDER, message_id=message_id)


def test_preview_shared_with_another_pending_report_is_uncertain_without_resend(
        scenario, monkeypatch, capsys):
    hc = _preview_host(scenario, monkeypatch, "ambiguous", "codex-working-preview.txt")
    other_id = "b" * 32
    other_text = _TEXT.replace(_MESSAGE["id"], other_id)
    outbox = hc.root / ".hx" / "outbox" / "dev__devin2"
    outbox.mkdir(parents=True, exist_ok=True)
    (outbox / f"{other_id}.json").write_text(json.dumps({
        "id": other_id, "sender": "dev-devin2", "sender_key": "dev__devin2",
        "target": "dev-sol2", "body": _MESSAGE["body"], "text": other_text,
        "state": "pending", "created_at": "2026-12-25T18:00:00+00:00",
        "delivered": False, "history": [],
    }), encoding="utf-8")

    assert say.say("sol2", _MESSAGE["body"]) == 1
    output = capsys.readouterr().out
    assert "uncertain" in output and "another pending message" in output
    rows = [record(path) for path in outbox.glob("*.json") if path.stem != other_id]
    assert len(rows) == 1
    assert rows[0]["delivered"] is False and rows[0]["state"] == "uncertain"
    assert hc.calls == [_TEXT]
    assert hc.keys == []


def test_preview_count_must_rise_by_exactly_one(scenario, monkeypatch, capsys):
    screen = _screen("codex-working-preview.txt")
    hc = _preview_host(scenario, monkeypatch, "twice", "codex-working-preview.txt",
                       after_screen=screen + "\n" + screen)
    assert say.say("sol2", _MESSAGE["body"]) == 1
    output = capsys.readouterr().out
    assert "uncertain" in output and "more than one" in output
    row = _outbox_record(hc)
    assert row["delivered"] is False and row["state"] == "uncertain"
    assert hc.calls == [_TEXT]
    assert hc.keys == []

@pytest.mark.parametrize("fixture", [
    "codex-working-preview.txt",
    "codex-compacting-preview.txt",
])
def test_say_marks_our_codex_preview_queued_until_exact_input(scenario, monkeypatch, capsys, fixture):
    hc = _preview_host(scenario, monkeypatch, "preview", fixture)
    assert say.say("sol2", _MESSAGE["body"]) == 1
    assert capsys.readouterr().out.split()[-1] == "retry)"
    row = _outbox_record(hc)
    assert row["delivered"] is False and row["state"] == "uncertain"
    assert row["receipt"] == "queued"
    assert hc.calls == [_TEXT]
    assert hc.keys == []


def test_preview_queued_lead_report_remains_accepted_for_the_sweep(scenario, monkeypatch, capsys):
    monkeypatch.setattr(usage, "load_policy", lambda: {"lead_role": "sol2"})
    hc = _preview_host(scenario, monkeypatch, "lead-preview", "codex-working-preview.txt")

    def send_checked(name, text, **kwargs):
        hc.calls.append(text)
        hc.on_transport()
        return {"started": True, "status": "working", "turn": 7, "reason": None, "ended": False}

    hc.send_checked = send_checked
    assert say.say("sol2", _MESSAGE["body"]) == 0

    row = _outbox_record(hc)
    assert row["state"] == "accepted" and row["receipt"] == "queued"
    assert row["delivered"] is False
    assert hc.calls == [_TEXT]
    assert hc.keys == []


@pytest.mark.parametrize("fixture", [
    "codex-other-preview.txt",
    "codex-no-preview.txt",
])
def test_say_never_receipts_another_or_absent_codex_preview(scenario, monkeypatch, capsys, fixture):
    hc = _preview_host(scenario, monkeypatch, "no-preview", fixture)
    assert say.say("sol2", _MESSAGE["body"]) == 1
    assert "uncertain" in capsys.readouterr().out
    row = _outbox_record(hc)
    assert row["delivered"] is False and row["state"] == "uncertain"
    assert hc.calls == [_TEXT]
    assert hc.keys == []
