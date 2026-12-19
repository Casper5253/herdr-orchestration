import pytest

from test_say_replay import EMPTY, _ago, _record, _state, fake

from hx import host, say, say_intent, say_routing
from hx.__main__ import main


@pytest.fixture(autouse=True)
def isolate(monkeypatch, fake, tmp_path):
    monkeypatch.delenv("HX_OCRUN_SENDER", raising=False)
    monkeypatch.setitem(EMPTY, "codex", EMPTY["codex"].replace("\u276f", "\u203a"))
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(say_routing, "_policy", lambda: {"lead_role": "lead"})
    monkeypatch.setattr(say, "_over_pace", lambda name, body: False)
    monkeypatch.setattr(say, "_admit_delivery", lambda *a, **kw: (True, None))
    monkeypatch.setattr(say, "_release_delivery", lambda *a, **kw: None)
    monkeypatch.setattr(say_intent, "_jotarium_status", lambda ref: None)
    monkeypatch.setattr(say.devin, "devin_usable", lambda _: {"usable": True})
    monkeypatch.setattr(host, "chat_ack_received", lambda *a, **kw: False)


def _screen(kind, text):
    if kind == "codex":
        return EMPTY[kind].replace("\u203a ", f"\u203a {text}", 1)
    if kind == "devin":
        return EMPTY[kind].replace("Guide Devin while it works", text, 1)
    return EMPTY[kind].replace("\u2503  ", f"\u2503 {text}", 1)


@pytest.mark.parametrize("kind", ["codex", "opencode", "devin"])
def test_busy_with_our_text_still_staged(fake, tmp_path, kind):
    name = "dev-worker"
    member = fake.members[name] = dict(fake.members["dev-opencode"], name=name, kind=kind)
    body = "Please run the pending smoke check."
    text = f"[team from dev-codex] {body}"

    def paste_without_submission(_name):
        fake.views[name] = _screen(kind, text)
        member["status"] = "working"  # Another job started. Our paste remains in the draft.

    fake.on_send = paste_without_submission
    fake.press = lambda *a: False
    say.say(name, body)
    [path] = (tmp_path / ".hx/outbox/dev__codex").glob("*.json")
    assert fake.sent == [(name, text)]
    assert host._composer_text(fake.views[name], kind) == text
    assert _state(path) == "pending"


@pytest.mark.parametrize("history_type", ["prior-send", "assistant-quote"])
def test_never_sent_record_is_not_a_transcript_match(fake, tmp_path, history_type):
    name = "dev-opencode"
    body = "Please run the pending smoke check."
    text = f"[team from dev-codex] {body}"
    row = text if history_type == "prior-send" else f'Assistant: The checklist says "{body}"'
    fake.views[name] = f"{row}\n\n{EMPTY['opencode']}"
    path = _record(tmp_path, body=body, text=text, target=name, state="queued-busy",
                   note="worker working; queued until idle")
    fake.advance = True
    say.retry_pending()
    assert fake.sent == [(name, text)], (_state(path), say._read_record(path).get("note"))


@pytest.mark.parametrize("entry", ["pending", "watcher"])
def test_expiry_honors_claim(fake, tmp_path, entry):
    path = _record(tmp_path, target="dev-opencode", state="queued-busy",
                   created_at=_ago(hours=25), body="Read C:/repo/.hx/briefs/Q-1.md")
    assert say._claim(path) == "claimed"  # Another delivery owns the record.
    before = path.read_bytes()
    if entry == "watcher":
        say.retry_pending_for(fake, "dev-opencode")
    else:
        say.retry_pending()
    assert path.read_bytes() == before, (_state(path), say._read_record(path).get("note"))


def test_dry_run_cannot_cancel(fake, tmp_path):
    path = _record(tmp_path, target="dev-opencode")
    before = path.read_bytes()
    try:
        main(["say", "--cancel", path.stem, "--dry-run"])
    except SystemExit as exc:
        assert exc.code == 2
    assert path.read_bytes() == before, _state(path)


def test_pending_dry_run_counts_ordinary_age_expiry(fake, tmp_path, capsys):
    path = _record(tmp_path, target="dev-opencode", created_at=_ago(minutes=35))
    main(["say", "--pending", "--dry-run"])
    dry = capsys.readouterr().out
    assert _state(path) == "pending"
    main(["say", "--pending"])
    actual = capsys.readouterr().out
    assert _state(path) == "expired" and "Expired" in actual
    assert "expire 1 keep 0 resend 0" in dry, dry


@pytest.mark.parametrize("hold,expected", [("pressure", "pending"), ("pace", "failed")])
def test_fresh_pending_respects_hold(fake, tmp_path, monkeypatch, hold, expected):
    path = _record(tmp_path, target="dev-opencode", body="Run the smoke check")
    monkeypatch.setattr(say, "_under_pressure", lambda _: hold == "pressure")
    monkeypatch.setattr(say, "_over_pace", lambda *_: hold == "pace")
    say.retry_pending()
    assert fake.sent == []
    assert _state(path) == expected


def test_codex_history_duplicate_send_is_the_documented_known_limit(fake, tmp_path):
    """No-baseline Codex screen history is not delivery evidence, so a copy
    already visible can cause one duplicate resend. That is the safe limit:
    losing the record would be worse."""
    name = "dev-codex"
    fake.own_member = fake.members["dev-opencode"]
    body = "Please run the pending smoke check."
    text = f"[team from dev-opencode] {body}"
    fake.views[name] = f"{text}\n\n{EMPTY['codex']}"
    path = _record(tmp_path, body=body, sender="dev-opencode", text=text, target=name)
    fake.advance = True
    say.retry_pending()
    assert fake.sent == [(name, text)], _state(path)
    assert _state(path) == "delivered"




@pytest.mark.parametrize("entry", ["pending", "watcher", "dry-run"])
def test_missing_brief_does_not_abort_sweep(fake, tmp_path, entry):
    _record(tmp_path, id="a", target="dev-opencode",
            body="New brief: read .hx/briefs/Q-989898.md and do exactly that.")
    valid = _record(tmp_path, id="b", target="dev-opencode", body="Run the smoke check")
    fake.advance = True
    if entry == "watcher":
        say.retry_pending_for(fake, "dev-opencode")
    elif entry == "dry-run":
        main(["say", "--dry-run", "--outbox-root", str(valid.parent.parent)])
    else:
        say.retry_pending()
    if entry != "dry-run":
        assert _state(valid) == "delivered"


def test_plain_instruction_mentioning_brief_directory_uses_its_ttl(fake, tmp_path):
    body = "Before the next dispatch, leave the .hx/briefs/ directory alone."
    path = _record(tmp_path, target="dev-opencode", body=body, state="queued-busy",
                   created_at=_ago(hours=25), expires_at=_ago(hours=-1))
    fake.advance = True
    say.retry_pending()
    assert _state(path) == "delivered", say._read_record(path).get("note")
