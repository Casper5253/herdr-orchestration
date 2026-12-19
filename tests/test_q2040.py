from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from hx import host, say


_FIXTURE = Path(__file__).parent / "fixtures" / "q2040" / "codex-provider-proof.json"


class FakeClock:

    def __init__(self, start=100.0):
        self.now = start
        self.sleeps = []

    def monotonic(self):
        return self.now

    def time(self):
        return 1000.0 + self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += max(0.0, seconds)


def _member(name, role, address, *, status="idle", turn=7, session_id=None, created_ms=100):
    return host.Member(
        name=name, team="dev", role=role, kind="codex", status=status,
        cwd="C:\\repo", address=address, session_id=session_id,
        session_reason=None, focused=None, turn=turn, created_ms=created_ms,
    )


def _wrap_draft(text, width=78):
    rows = []
    for index, paragraph in enumerate(text.split("\n")):
        if not paragraph:
            rows.append("")
            continue
        prefix = "\u203a " if index == 0 else "  "
        current = prefix
        for word in paragraph.split(" "):
            if current == prefix:
                current += word
            elif len(current) + 1 + len(word) <= width:
                current += " " + word
            else:
                rows.append(current)
                current = "  " + word
        rows.append(current)
    return rows or ["\u203a "]


class _Pane:

    def __init__(self, member, fixture, clock, width=78):
        self.member = member
        self.fixture = fixture
        self.clock = clock
        self.width = width
        self.older_history = list(fixture["older_history"])
        self.transcript = []
        self.queued = []
        self.composer = ""
        self.padding_rows = 2
        self.footer_mode = "idle"
        self.max_rows = None
        self.settled_at = 0.0
        self.burst_seconds = 0.25
        self.auto_submit_after_send = None
        self.keep_draft = False
        self.provider_write_delay = 0.0
        self.accept_delay = 0.0
        self.press_mode = "normal"
        self.enter_shape = "response_item"
        self.read_incomplete_from = None
        self.incomplete_after_send = False
        self.on_after_send = None
        self.on_read = None
        self.reads_after_send = 0
        self.presses = []
        self.premature_enters = []
        self.backspaces = []
        self.queued_events = []
        self.submitted = []
        self.steered = []
        self.events = []

    def render(self):
        lines = []
        if self.member["status"] == "working":
            lines.extend([self.fixture["busy_header"], ""])
        lines.extend(self.older_history)
        for value in self.transcript:
            lines.append("")
            lines.extend(_wrap_draft(value, self.width))
            lines.append("")
        if self.composer:
            lines.extend(_wrap_draft(self.composer, self.width))
        else:
            lines.append("\u203a ")
        lines.extend([""] * self.padding_rows)
        if self.footer_mode == "idle":
            lines.extend(self.fixture["footer_idle"])
        elif self.footer_mode == "busy":
            lines.extend(self.fixture["footer_busy"])
        elif self.footer_mode == "wrapped":
            lines.extend(self.fixture["footer_wrapped"])
        elif self.footer_mode != "missing":
            raise ValueError(self.footer_mode)
        text = "\n".join(lines) + "\n"
        if self.max_rows is not None:
            rows = text.splitlines()
            text = "\n".join(rows[-self.max_rows:]) + "\n"
        return text
class FakeQ2040(host.HcHost):

    def __init__(self, fixture, tmp_path, clock, monkeypatch, *, mode="idle",
                 sender="dev-lead", target="sol2", width=78, padding_rows=2,
                 footer=None, max_rows=None, runtime_root=None):
        super().__init__()
        self.fixture = fixture
        self.root = Path(runtime_root) if runtime_root is not None else tmp_path
        self.clock = clock
        self.sender = sender if sender.startswith("dev-") else f"dev-{sender}"
        self.target = target if target.startswith("dev-") else f"dev-{target}"
        sol_status = "working" if mode == "busy" else "idle"
        self.members = {
            "dev-lead": _member("dev-lead", "lead", "t90",
                                status=("working" if mode == "busy" and self.target == "dev-lead" else "idle"),
                                turn=3, session_id="sess-q2040-lead"),
            "dev-astra": _member("dev-astra", "astra", "t92", status="idle",
                                 turn=5, session_id="sess-q2040-astra"),
            "dev-sol2": _member("dev-sol2", "sol2", "t91",
                                status=(sol_status if self.target == "dev-sol2" else "idle"),
                                turn=7, session_id="sess-q2040-sol2"),
            "dev-codex": _member("dev-codex", "codex", "t93",
                                 status=("working" if mode == "busy" and self.target == "dev-codex" else "idle"),
                                 turn=7, session_id="sess-q2040-codex"),
        }
        self.pane = _Pane(self.members[self.target], fixture, clock, width=width)
        self.pane.padding_rows = padding_rows
        self.pane.max_rows = max_rows
        self.pane.footer_mode = footer or ("busy" if mode == "busy" else "idle")
        self.sent = []
        self.checked = []
        self._provider = []
        self._provider_seq = 0
        sessions = self.root / "codex-sessions"
        sessions.mkdir(parents=True, exist_ok=True)
        monkeypatch.setenv("HX_CODEX_SESSIONS_DIR", str(sessions))
        monkeypatch.setenv("HX_PROJECT_ROOT", str(self.root))
        self.sessions_dir = sessions
        session_id = self.pane.member["session_id"]
        self.rollout = sessions / f"rollout-2026-12-18-{session_id}.jsonl"
        meta = {
            "type": "session_meta",
            "timestamp": "2026-12-18T12:00:00Z",
            "payload": {"id": session_id, "cwd": "C:\\repo"},
        }
        self.rollout.write_text(json.dumps(meta) + "\n", encoding="utf-8")

    def all_members(self):
        return list(self.members.values())

    def team(self, prefix):
        return {name: member for name, member in self.members.items()
                if name.startswith(prefix)}

    def own(self):
        return self.members[self.sender]

    def envelope(self, text):
        return f'<hc from="{self.own()["address"]}">{text}</hc>'

    def _append_provider(self, text, *, shape="response_item"):
        if shape not in {"response_item", "event_msg", "alias", "both"}:
            raise ValueError(shape)
        self._provider_seq += 1
        seconds = self._provider_seq * 5
        timestamp = f"2026-12-18T12:{seconds // 60 % 60:02d}:{seconds % 60:02d}Z"
        records = []
        if shape in {"event_msg", "alias", "both"}:
            records.append({
                "type": "event_msg",
                "timestamp": timestamp,
                "payload": {"type": "user_message", "message": text},
            })
        if shape in {"response_item", "alias", "both"}:
            records.append({
                "type": "response_item",
                "timestamp": timestamp,
                "payload": {
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": text}],
                },
            })
        with self.rollout.open("a", encoding="utf-8") as handle:
            for event in records:
                handle.write(json.dumps(event) + "\n")
                self._provider.append((event["type"], text))

    def append_provider_event(self, text, *, shape="response_item"):
        self._append_provider(text, shape=shape)

    def provider_messages(self):
        return [text for _shape, text in self._provider]

    def provider_records(self):
        return list(self._provider)

    def _record_accept_ui(self, pane, value):
        if pane.member["status"] == "working":
            pane.steered.append(value)
            pane.transcript.append(value)
        else:
            pane.member["turn"] = int(pane.member.get("turn") or 0) + 1
            pane.submitted.append(value)
            pane.transcript.append(value)
            pane.member["status"] = "working"

    def _process_due(self, pane):
        due = []
        keep = []
        for event in pane.events:
            if self.clock.now >= event[0]:
                due.append(event)
            else:
                keep.append(event)
        pane.events = keep
        due.sort(key=lambda event: event[0])
        for _when, kind, data in due:
            if kind == "auto":
                if pane.composer:
                    value = pane.composer
                    if not pane.keep_draft:
                        pane.composer = ""
                    self._record_accept_ui(pane, value)
                    if pane.provider_write_delay > 0:
                        pane.events.append((
                            self.clock.now + pane.provider_write_delay,
                            "provider",
                            (value, pane.enter_shape),
                        ))
                    else:
                        self._append_provider(value, shape=pane.enter_shape)
            elif kind == "accept":
                value = data
                pane.composer = ""
                self._record_accept_ui(pane, value)
                self._append_provider(value, shape=pane.enter_shape)
            elif kind == "provider":
                value, shape = data
                self._append_provider(value, shape=shape)

    def info(self, name):
        if name == self.target:
            self._process_due(self.pane)
        return self.members[name]

    def read(self, name, lines=200):
        assert name == self.target
        pane = self.pane
        if self.sent:
            pane.reads_after_send += 1
            if pane.on_read is not None:
                pane.on_read(pane.reads_after_send, pane, self)
        self._process_due(pane)
        complete = True
        why = None
        how = "screen"
        if pane.read_incomplete_from is not None and pane.reads_after_send >= pane.read_incomplete_from:
            complete, why, how = False, "truncated", "recent-window"
        if pane.incomplete_after_send and self.sent:
            complete, why, how = False, "truncated", "recent-window"
        return host.ReadText(pane.render(), complete=complete, why=why, how=how)

    def send_checked(self, name, text, **kwargs):
        entry = {"name": name, "text": text}
        entry.update(kwargs)
        self.checked.append(entry)
        self.sent.append((name, text))
        pane = self.pane
        status_at_send = pane.member["status"]
        turn_at_send = pane.member.get("turn")
        if kwargs.get("if_status") is not None and status_at_send != kwargs["if_status"]:
            return host.SendResult(
                started=False, status=status_at_send, turn=turn_at_send,
                ended=False, reason="status_mismatch",
            )
        pane.composer = self.envelope(text)
        pane.settled_at = self.clock.now + pane.burst_seconds
        if pane.on_after_send is not None:
            pane.on_after_send(pane, self)
        if pane.auto_submit_after_send is not None:
            pane.events.append((self.clock.now + pane.auto_submit_after_send, "auto", None))
        return host.SendResult(
            started=True, status=status_at_send, turn=turn_at_send,
            ended=False, reason=None,
        )

    def press(self, member, *keys):
        pane = self.pane
        for key in keys:
            pane.presses.append((key, self.clock.now))
        if len(keys) != 1:
            return False
        key = keys[0]
        if key == "tab":
            if pane.composer:
                pane.queued.append(pane.composer)
                pane.queued_events.append(pane.composer)
                pane.composer = ""
            return True
        if key == "backspace":
            if pane.composer.endswith("\n"):
                pane.composer = pane.composer[:-1]
                pane.backspaces.append(self.clock.now)
                return True
            return False
        if key == "enter":
            if not pane.composer:
                return False
            if self.clock.now < pane.settled_at:
                pane.premature_enters.append(self.clock.now)
                pane.composer += "\n"
                return True
            mode = pane.press_mode
            if mode == "fail":
                return False
            if mode == "raise":
                raise OSError("synthetic press transport error")
            value = pane.composer
            if mode == "silent":
                pane.composer = ""
                return True
            if pane.accept_delay > 0:
                pane.events.append((self.clock.now + pane.accept_delay, "accept", value))
                return True
            pane.composer = ""
            self._record_accept_ui(pane, value)
            if pane.provider_write_delay > 0:
                pane.events.append((
                    self.clock.now + pane.provider_write_delay,
                    "provider",
                    (value, pane.enter_shape),
                ))
            else:
                self._append_provider(value, shape=pane.enter_shape)
            return True
        return False


@pytest.fixture
def q2040(monkeypatch, tmp_path):
    fixture = json.loads(_FIXTURE.read_text(encoding="utf-8"))
    clock = FakeClock()
    monkeypatch.setattr(say, "time", clock)
    monkeypatch.setattr(say, "SUBMIT_POLL_SECONDS", 3.0)
    monkeypatch.setattr(say, "KEY_SETTLE_SECONDS", 0.4)
    monkeypatch.setattr(say, "POLL_INTERVAL_SECONDS", 0.1)
    monkeypatch.setattr(say, "_resubmit_wait_seconds", lambda policy: 0.03)
    monkeypatch.setattr(say, "_under_pressure", lambda name: False)
    monkeypatch.setattr(say.seat_memory, "record", lambda *args: {"free_gb": 4.0})
    monkeypatch.setattr(say.handoff_check, "launch", lambda *args, **kwargs: None)
    monkeypatch.setenv("HX_PROJECT_ROOT", str(tmp_path))

    def make(**kwargs):
        detected = FakeQ2040(fixture, tmp_path, clock, monkeypatch, **kwargs)
        monkeypatch.setattr(host, "detect", lambda: detected)
        return detected

    return make


def _records(hc):
    directory = say._outbox_dir(say._sender_key(hc.own()))
    if not directory.exists():
        return []
    records = []
    for path in sorted(directory.glob("*.json")):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            continue
        if isinstance(record, dict):
            records.append(record)
    return records


def _record_by_body(hc, body):
    matches = [record for record in _records(hc) if record.get("body") == body]
    assert matches, "outbox record missing"
    return matches[0] if len(matches) == 1 else matches[-1]


def _record_by_id(hc, outbox_id):
    for record in _records(hc):
        if record.get("id") == outbox_id:
            return record
    raise AssertionError(f"outbox record {outbox_id} missing")


def _outbox_path(hc, outbox_id):
    directory = say._outbox_dir(say._sender_key(hc.own()))
    matches = list(directory.glob(f"{outbox_id}.json"))
    assert len(matches) == 1, f"outbox path for {outbox_id} missing"
    return matches[0]


def _delivery_record(hc, outbox_id):
    path = hc.root / ".hx" / "delivery" / f"{outbox_id}.json"
    assert path.is_file(), f"delivery record {path} missing"
    record = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(record, dict)
    return record


def _assert_codex_delivered(hc, outbox_id, envelope, *, session_id=None):
    record = _delivery_record(hc, outbox_id)
    assert record.get("version") == 1
    assert record.get("state") == "delivered"
    assert record.get("outbox_id") == outbox_id
    assert record.get("provider") == "codex"
    assert record.get("proof")
    blob = json.dumps(record, sort_keys=True)
    digest = hashlib.sha256(envelope.encode("utf-8")).hexdigest()
    assert digest in blob
    expected_session = session_id or hc.members[hc.target]["session_id"]
    assert record["recipient_binding"]["session_id"] == expected_session
    assert record["proof"]["session_id"] == expected_session
    return record


def _event_marker_files(hc):
    root = hc.root / ".hx" / "delivery" / "events"
    if not root.exists():
        return []
    return sorted(path for path in root.rglob("*") if path.is_file())


def _keys(pane):
    return [key for key, _when in pane.presses]


def _output(capsys):
    captured = capsys.readouterr()
    return captured.out + captured.err


@pytest.mark.parametrize("mode", ["idle", "busy"])
def test_q2040_idle_submit_and_busy_steer(q2040, capsys, mode):
    hc = q2040(mode=mode, padding_rows=0)
    pane = hc.pane
    body = hc.fixture["owned_body"]
    header = say.with_header("dev-lead", body)
    envelope = hc.envelope(header)
    result = (say.say("sol2", body) if mode == "idle"
              else say.say("sol2", body, now=True, control=True))
    out = _output(capsys)
    assert result != 0
    assert _keys(pane) == []
    assert pane.backspaces == []
    assert pane.queued_events == []
    assert pane.premature_enters == []
    assert pane.composer == envelope
    assert hc.provider_messages() == []
    assert len(hc.checked) == 1
    assert hc.checked[0]["name"] == "dev-sol2"
    assert hc.checked[0]["text"] == header
    if mode == "busy":
        assert hc.checked[0].get("if_status") == "working"
    outbox = _record_by_body(hc, body)
    assert outbox["state"] != "delivered"
    record = _delivery_record(hc, outbox["id"])
    assert record.get("state") == "failed"
    assert record.get("unresolved") is True
    capability = record.get("draft_evidence") or {}
    assert capability.get("provider") == "codex"
    assert capability.get("capability") == "unavailable"
    lowered = out.lower()
    assert any(word in lowered for word in ("failed", "proof", "draft", "unavailable"))


def test_q2040_wrapped_footer_submits_once(q2040, capsys):
    hc = q2040(footer="wrapped", padding_rows=0)
    pane = hc.pane
    body = hc.fixture["owned_body"]
    envelope = hc.envelope(say.with_header("dev-lead", body))
    result = say.say("sol2", body)
    output = _output(capsys)
    assert result != 0
    assert _keys(pane) == []
    assert pane.composer == envelope
    assert hc.provider_messages() == []
    outbox = _record_by_body(hc, body)
    assert outbox["state"] != "delivered"
    record = _delivery_record(hc, outbox["id"])
    assert record.get("state") != "delivered"
    assert (record.get("draft_evidence") or {}).get("capability") == "unavailable"
    assert any(word in output.lower() for word in ("failed", "proof", "draft", "unavailable"))


def test_q2040_missing_footer_after_send_refuses_visibly(q2040, capsys):
    hc = q2040()
    pane = hc.pane
    body = hc.fixture["owned_body"]
    envelope = hc.envelope(say.with_header("dev-lead", body))

    def after_send(pane, hc):
        pane.footer_mode = "missing"

    pane.on_after_send = after_send
    result = say.say("sol2", body)
    output = _output(capsys)
    assert result != 0
    assert _keys(pane) == []
    assert pane.composer == envelope
    assert hc.provider_messages() == []
    outbox = _record_by_body(hc, body)
    assert outbox["state"] != "delivered"
    assert outbox.get("delivered") is False
    record = _delivery_record(hc, outbox["id"])
    assert record.get("state") != "delivered"
    lowered = output.lower()
    assert "failed" in lowered or "uncertain" in lowered
    assert "footer" in lowered or "composer" in lowered


@pytest.mark.parametrize("stuck", [False, True])
def test_q2040_already_accepted_auto_submit_no_key(q2040, capsys, stuck):
    hc = q2040()
    pane = hc.pane
    pane.auto_submit_after_send = 0.05
    pane.keep_draft = stuck
    body = hc.fixture["owned_body"]
    envelope = hc.envelope(say.with_header("dev-lead", body))
    result = say.say("sol2", body)
    assert result == 0
    assert _keys(pane) == []
    assert hc.provider_messages() == [envelope]
    assert pane.composer == (envelope if stuck else "")
    outbox = _record_by_body(hc, body)
    assert outbox["state"] == "delivered"
    _assert_codex_delivered(hc, outbox["id"], envelope)


def test_q2040_early_auto_submit_delayed_proof(q2040, capsys):
    hc = q2040()
    pane = hc.pane
    pane.auto_submit_after_send = 0.05
    pane.provider_write_delay = 0.5
    body = hc.fixture["owned_body"]
    envelope = hc.envelope(say.with_header("dev-lead", body))
    result = say.say("sol2", body)
    assert result == 0
    assert _keys(pane) == []
    assert pane.composer == ""
    assert hc.provider_messages() == [envelope]
    outbox = _record_by_body(hc, body)
    assert outbox["state"] == "delivered"
    _assert_codex_delivered(hc, outbox["id"], envelope)


def test_q2040_extra_newline_ambiguity_refused(q2040, capsys):
    hc = q2040()
    pane = hc.pane
    body = hc.fixture["owned_body"]
    envelope = hc.envelope(say.with_header("dev-lead", body))

    def after_send(pane, hc):
        pane.composer += "\n"

    pane.on_after_send = after_send
    result = say.say("sol2", body)
    output = _output(capsys)
    assert result != 0
    assert _keys(pane) == []
    assert pane.backspaces == []
    assert pane.composer == envelope + "\n"
    assert hc.provider_messages() == []
    outbox = _record_by_body(hc, body)
    assert outbox["state"] != "delivered"
    record = _delivery_record(hc, outbox["id"])
    assert record.get("state") != "delivered"
    lowered = output.lower()
    assert any(word in lowered for word in ("ambiguous", "proof", "padding", "newline", "draft"))


@pytest.mark.parametrize("padding", [0, 2, 3])
def test_q2040_padding_layout_contract(q2040, capsys, padding):
    hc = q2040(padding_rows=padding)
    pane = hc.pane
    body = hc.fixture["owned_body"]
    envelope = hc.envelope(say.with_header("dev-lead", body))
    result = say.say("sol2", body)
    output = _output(capsys)
    assert result != 0
    assert _keys(pane) == []
    assert pane.composer == envelope
    assert hc.provider_messages() == []
    outbox = _record_by_body(hc, body)
    assert outbox["state"] != "delivered"
    record = _delivery_record(hc, outbox["id"])
    assert record.get("state") != "delivered"
    assert (record.get("draft_evidence") or {}).get("capability") == "unavailable"
    lowered = output.lower()
    assert any(word in lowered for word in ("ambiguous", "padding", "draft", "proof", "unavailable"))


@pytest.mark.parametrize("case", ["incomplete", "missing-footer"])
def test_q2040_long_paste_16_row_shape_no_key(q2040, capsys, case):
    hc = q2040(max_rows=16)
    pane = hc.pane
    body = hc.fixture["body_30_lines"]
    envelope = hc.envelope(say.with_header("dev-lead", body))
    if case == "incomplete":
        pane.incomplete_after_send = True
    else:
        def after_send(pane, hc):
            pane.footer_mode = "missing"

        pane.on_after_send = after_send
    result = say.say("sol2", body)
    output = _output(capsys)
    assert result != 0
    assert _keys(pane) == []
    assert pane.composer == envelope
    assert hc.provider_messages() == []
    outbox = _record_by_body(hc, body)
    assert outbox["state"] != "delivered"
    record = _delivery_record(hc, outbox["id"])
    assert record.get("state") != "delivered"
    lowered = output.lower()
    assert any(word in lowered for word in ("failed", "uncertain", "refused"))
    assert any(word in lowered for word in ("footer", "composer", "recent", "truncated", "incomplete", "read"))


def test_q2040_stale_input_before_cursor_requires_fresh(q2040, capsys):
    hc = q2040(padding_rows=0)
    pane = hc.pane
    pane.auto_submit_after_send = 0.05
    body = hc.fixture["owned_body"]
    envelope = hc.envelope(say.with_header("dev-lead", body))
    hc.append_provider_event(envelope, shape="response_item")
    result = say.say("sol2", body)
    assert result == 0
    assert _keys(pane) == []
    assert hc.provider_messages() == [envelope, envelope]
    outbox = _record_by_body(hc, body)
    assert outbox["state"] == "delivered"
    _assert_codex_delivered(hc, outbox["id"], envelope)


def test_q2040_stale_input_alone_not_delivery(q2040, capsys):
    hc = q2040(padding_rows=0)
    pane = hc.pane
    body = hc.fixture["owned_body"]
    envelope = hc.envelope(say.with_header("dev-lead", body))
    hc.append_provider_event(envelope, shape="event_msg")
    pane.press_mode = "fail"
    result = say.say("sol2", body)
    output = _output(capsys)
    assert result != 0
    assert _keys(pane) == []
    assert hc.provider_messages() == [envelope]
    assert pane.composer == envelope
    outbox = _record_by_body(hc, body)
    assert outbox["state"] != "delivered"
    record = _delivery_record(hc, outbox["id"])
    assert record.get("state") == "failed"
    assert record.get("unresolved") is True
    assert any(word in output.lower() for word in ("failed", "uncertain", "unresolved", "proof"))


def test_q2040_alias_pair_is_one_proof(q2040, capsys):
    hc = q2040(padding_rows=0)
    pane = hc.pane
    pane.enter_shape = "alias"
    pane.auto_submit_after_send = 0.05
    body = hc.fixture["owned_body"]
    envelope = hc.envelope(say.with_header("dev-lead", body))
    result = say.say("sol2", body)
    assert result == 0
    assert _keys(pane) == []
    assert hc.provider_messages() == [envelope, envelope]
    assert [shape for shape, _text in hc.provider_records()] == ["event_msg", "response_item"]
    outbox = _record_by_body(hc, body)
    assert outbox["state"] == "delivered"
    _assert_codex_delivered(hc, outbox["id"], envelope)
    assert len(_event_marker_files(hc)) == 1


def test_q2040_second_identical_without_fresh_event_not_proven(q2040, capsys):
    hc = q2040(padding_rows=0)
    pane = hc.pane
    pane.enter_shape = "alias"
    pane.auto_submit_after_send = 0.05
    body = hc.fixture["owned_body"]
    envelope = hc.envelope(say.with_header("dev-lead", body))
    assert say.say("sol2", body) == 0
    first = _record_by_body(hc, body)
    first_id = first["id"]
    assert hc.provider_messages() == [envelope, envelope]
    pane.auto_submit_after_send = None
    result = say.say("sol2", body, now=True, control=True)
    assert result != 0
    records = [record for record in _records(hc) if record.get("body") == body]
    assert len(records) == 2
    second = next(record for record in records if record["id"] != first_id)
    assert _keys(pane) == []
    assert len(hc.checked) == 2
    assert hc.provider_messages() == [envelope, envelope]
    assert second["state"] != "delivered"
    assert _record_by_id(hc, first_id)["state"] == "delivered"
    second_delivery = _delivery_record(hc, second["id"])
    assert second_delivery.get("state") != "delivered"
    assert second_delivery.get("state") == "failed" or second_delivery.get("unresolved") is True


def test_q2040_two_identical_fresh_alias_pairs_deliver_twice(q2040, capsys):
    hc = q2040(padding_rows=0)
    pane = hc.pane
    pane.enter_shape = "alias"
    pane.auto_submit_after_send = 0.05
    body = hc.fixture["owned_body"]
    envelope = hc.envelope(say.with_header("dev-lead", body))
    assert say.say("sol2", body) == 0
    assert say.say("sol2", body, now=True, control=True) == 0
    assert _keys(pane) == []
    assert hc.provider_messages() == [envelope, envelope, envelope, envelope]
    records = [record for record in _records(hc) if record.get("body") == body]
    assert len(records) == 2
    assert len({record["id"] for record in records}) == 2
    for record in records:
        assert record["state"] == "delivered"
        _assert_codex_delivered(hc, record["id"], envelope)
    assert len(_event_marker_files(hc)) == 2


def test_q2040_delayed_provider_acceptance_polls(q2040, capsys):
    hc = q2040(padding_rows=0)
    pane = hc.pane
    pane.auto_submit_after_send = 0.05
    pane.provider_write_delay = 0.6
    body = hc.fixture["owned_body"]
    envelope = hc.envelope(say.with_header("dev-lead", body))
    result = say.say("sol2", body)
    assert result == 0
    assert _keys(pane) == []
    assert hc.provider_messages() == [envelope]
    outbox = _record_by_body(hc, body)
    assert outbox["state"] == "delivered"
    _assert_codex_delivered(hc, outbox["id"], envelope)


@pytest.mark.parametrize("change", ["session", "turn"])
def test_q2040_identity_churn_before_key_no_action(q2040, capsys, change):
    hc = q2040(padding_rows=0)
    pane = hc.pane
    body = hc.fixture["owned_body"]
    envelope = hc.envelope(say.with_header("dev-lead", body))

    def on_read(count, pane, hc):
        if count == 1:
            if change == "session":
                pane.member["session_id"] = "sess-q2040-other"
            else:
                pane.member["turn"] = int(pane.member["turn"]) + 1

    pane.on_read = on_read
    result = say.say("sol2", body)
    output = _output(capsys)
    assert result != 0
    assert _keys(pane) == []
    assert pane.composer == envelope
    assert hc.provider_messages() == []
    outbox = _record_by_body(hc, body)
    assert outbox["state"] != "delivered"
    record = _delivery_record(hc, outbox["id"])
    assert record.get("state") != "delivered"
    assert record.get("unresolved") is True or bool(record.get("attempts"))
    assert any(word in output.lower() for word in ("failed", "uncertain", "changed", "binding", "session", "turn"))
    retry_code = say.retry_pending(record_id=outbox["id"])
    assert _keys(pane) == []
    assert len(hc.checked) == 1
    assert hc.provider_messages() == []
    assert retry_code != 0
    assert _record_by_id(hc, outbox["id"])["state"] != "delivered"


def test_q2040_identical_payload_serialization(q2040, capsys):
    hc = q2040(padding_rows=0)
    pane = hc.pane
    body = hc.fixture["owned_body"]
    envelope = hc.envelope(say.with_header("dev-lead", body))
    pane.press_mode = "silent"
    first_result = say.say("sol2", body)
    assert first_result != 0
    assert _keys(pane) == []
    assert len(hc.checked) == 1
    assert hc.provider_messages() == []
    first = _record_by_body(hc, body)
    first_id = first["id"]
    assert first["state"] != "delivered"
    first_delivery = _delivery_record(hc, first_id)
    assert first_delivery.get("state") == "failed"
    assert first_delivery.get("unresolved") is True
    second_result = say.say("sol2", body)
    assert second_result != 0
    assert _keys(pane) == []
    assert len(hc.checked) == 1
    assert hc.provider_messages() == []
    records = [record for record in _records(hc) if record.get("body") == body]
    assert len(records) == 2
    second = next(record for record in records if record["id"] != first_id)
    assert second["state"] != "delivered"
    still_first = _delivery_record(hc, first_id)
    assert still_first.get("state") == "failed"
    assert still_first.get("unresolved") is True
    pane.press_mode = "normal"
    body2 = "Synthetic distinct payload follows the unresolved identical one."
    third_result = say.say("sol2", body2)
    assert third_result != 0
    assert _keys(pane) == []
    assert len(hc.checked) == 1
    assert pane.composer == envelope
    assert hc.provider_messages() == []
    # A distinct intent may proceed only once the simulated operator clears
    # the original draft. The unresolved original receipt stays intact.
    pane.composer = ""
    body3 = "Synthetic distinct payload after the composer is empty."
    assert say.say("sol2", body3) != 0
    assert _keys(pane) == []
    assert len(hc.checked) == 2
    assert hc.provider_messages() == []
    assert _delivery_record(hc, first_id).get("unresolved") is True
    distinct = _record_by_body(hc, body3)
    assert distinct["state"] != "delivered"
    distinct_delivery = _delivery_record(hc, distinct["id"])
    assert distinct_delivery.get("state") == "failed"
    assert distinct_delivery.get("unresolved") is True


def test_q2040_no_input_log_fails_before_side_effects(q2040, capsys):
    hc = q2040()
    pane = hc.pane
    body = hc.fixture["owned_body"]
    hc.rollout.unlink()
    result = say.say("sol2", body)
    output = _output(capsys)
    assert result != 0
    assert hc.checked == []
    assert _keys(pane) == []
    assert pane.composer == ""
    assert hc.provider_messages() == []
    outbox = _record_by_body(hc, body)
    assert outbox["state"] != "delivered"
    record = _delivery_record(hc, outbox["id"])
    assert record.get("state") == "failed"
    assert record.get("send_may_have_occurred") is False
    attempts = record.get("attempts") or []
    assert all(attempt.get("state") == "refused" for attempt in attempts)
    lowered = output.lower()
    assert any(word in lowered for word in ("log", "rollout", "session"))
    assert any(word in lowered for word in ("missing", "absent", "not found", "unavailable", "failed", "uncertain"))


@pytest.mark.parametrize("change", ["truncate", "replace", "partial"])
def test_q2040_partial_or_rotated_log_refused(q2040, capsys, change):
    hc = q2040(padding_rows=0)
    pane = hc.pane
    body = hc.fixture["owned_body"]
    envelope = hc.envelope(say.with_header("dev-lead", body))
    pane.press_mode = "fail"

    def after_send(pane, hc):
        if change == "truncate":
            meta = {
                "type": "session_meta",
                "timestamp": "2026-12-18T12:00:00Z",
                "payload": {"id": hc.members[hc.target]["session_id"], "cwd": "C:\\repo"},
            }
            hc.rollout.write_text(json.dumps(meta) + "\n", encoding="utf-8")
        elif change == "replace":
            meta = {
                "type": "session_meta",
                "timestamp": "2026-12-18T12:00:00Z",
                "payload": {"id": "sess-q2040-rotated", "cwd": "C:\\repo"},
            }
            hc.rollout.write_text(json.dumps(meta) + "\n", encoding="utf-8")
        else:
            with hc.rollout.open("ab") as handle:
                handle.write(b'{"type":"response_item","payload":{"type":"message"')

    pane.on_after_send = after_send
    result = say.say("sol2", body)
    output = _output(capsys)
    assert result != 0
    assert pane.composer == envelope
    assert hc.provider_messages() == []
    if change == "partial":
        assert _keys(pane).count("enter") <= 1
    else:
        assert _keys(pane) == []
    outbox = _record_by_body(hc, body)
    assert outbox["state"] != "delivered"
    record = _delivery_record(hc, outbox["id"])
    assert record.get("state") != "delivered"
    assert record.get("state") in ("failed", "submitted") or record.get("unresolved") is True
    assert any(word in output.lower() for word in
               ("failed", "uncertain", "unresolved", "rotated", "truncated", "partial", "log", "record"))


def test_q2040_late_proof_reconciliation_retry(q2040, capsys):
    hc = q2040(padding_rows=0)
    pane = hc.pane
    body = hc.fixture["owned_body"]
    envelope = hc.envelope(say.with_header("dev-lead", body))
    original_session = pane.member["session_id"]
    pane.press_mode = "raise"
    result = say.say("sol2", body)
    assert result != 0
    assert _keys(pane) == []
    assert len(hc.checked) == 1
    assert hc.provider_messages() == []
    outbox = _record_by_body(hc, body)
    outbox_id = outbox["id"]
    assert outbox["state"] != "delivered"
    record = _delivery_record(hc, outbox_id)
    assert record.get("state") == "failed"
    assert record.get("unresolved") is True
    assert record.get("send_may_have_occurred") is True
    assert len(record.get("attempts") or []) == 1
    hc.append_provider_event(envelope, shape="event_msg")
    hc.members[hc.target]["session_id"] = "sess-q2040-other"
    outbox_path = _outbox_path(hc, outbox_id)
    claim_path = outbox_path.with_name(outbox_path.name + ".claim")
    claim_path.write_text("{}", encoding="utf-8")
    fenced = say.retry_pending(record_id=outbox_id)
    assert fenced != 0
    assert _keys(pane) == []
    assert len(hc.checked) == 1
    assert _record_by_id(hc, outbox_id)["state"] == "failed"
    assert _delivery_record(hc, outbox_id).get("state") == "failed"
    assert _event_marker_files(hc) == []
    claim_path.unlink()
    retry_code = say.retry_pending(record_id=outbox_id)
    assert retry_code == 0
    assert _keys(pane) == []
    assert len(hc.checked) == 1
    assert hc.provider_messages() == [envelope]
    assert _record_by_id(hc, outbox_id)["state"] == "delivered"
    delivered = _assert_codex_delivered(hc, outbox_id, envelope, session_id=original_session)
    assert len(delivered.get("attempts") or []) == 1
    assert (delivered.get("proof") or {}).get("session_id") == original_session


def test_q2040_same_frame_missing_draft_proof_authorizes_no_keys(q2040, capsys, tmp_path):
    body = "Synthetic same-frame draft ambiguity fixture."
    exact = q2040(padding_rows=2, runtime_root=tmp_path / "exact")
    exact_result = say.say("sol2", body)
    exact_output = _output(capsys)
    frame = exact.pane.render()
    assert exact_result != 0
    assert _keys(exact.pane) == []
    assert exact.pane.backspaces == []
    assert exact.pane.composer == exact.envelope(say.with_header("dev-lead", body))
    assert exact.provider_messages() == []
    assert _record_by_body(exact, body)["state"] != "delivered"

    newline = q2040(padding_rows=1, runtime_root=tmp_path / "newline")
    newline.pane.on_after_send = lambda pane, hc: setattr(pane, "composer", pane.composer + "\n")
    newline_result = say.say("sol2", body)
    newline_output = _output(capsys)
    assert newline.pane.render() == frame
    assert newline_result != 0
    assert _keys(newline.pane) == []
    assert newline.pane.backspaces == []
    assert newline.pane.composer == newline.envelope(say.with_header("dev-lead", body)) + "\n"
    assert newline.provider_messages() == []
    assert _record_by_body(newline, body)["state"] != "delivered"
    for output in (exact_output, newline_output):
        assert any(word in output.lower()
                   for word in ("ambiguous", "proof", "padding", "newline", "draft"))


@pytest.mark.parametrize("draft", ["foreign", "edited"])
def test_q2040_foreign_or_edited_draft_refused(q2040, capsys, draft):
    hc = q2040(padding_rows=0)
    pane = hc.pane
    body = hc.fixture["owned_body"]
    envelope = hc.envelope(say.with_header("dev-lead", body))
    wrong = hc.fixture["foreign_draft"] if draft == "foreign" else envelope + " [edited]"

    def after_send(pane, hc):
        pane.composer = wrong

    pane.on_after_send = after_send
    result = say.say("sol2", body)
    output = _output(capsys)
    assert result != 0
    assert _keys(pane) == []
    assert pane.composer == wrong
    assert hc.provider_messages() == []
    outbox = _record_by_body(hc, body)
    assert outbox["state"] != "delivered"
    record = _delivery_record(hc, outbox["id"])
    assert record.get("state") != "delivered"
    assert any(word in output.lower() for word in
               ("draft", "composer", "changed", "foreign", "edited", "uncertain", "failed"))


@pytest.mark.parametrize("ok", [True, False])
def test_q2040_no_payload_leakage(q2040, capsys, ok):
    hc = q2040(padding_rows=0)
    pane = hc.pane
    body = hc.fixture["owned_body"]
    header = say.with_header("dev-lead", body)
    envelope = hc.envelope(header)
    if ok:
        pane.auto_submit_after_send = 0.05
        result = say.say("sol2", body)
        output = _output(capsys)
    else:
        def after_send(pane, hc):
            pane.footer_mode = "missing"

        pane.on_after_send = after_send
        result = say.say("sol2", body)
        output = _output(capsys)
    outbox = _record_by_body(hc, body)
    record = _delivery_record(hc, outbox["id"])
    record_text = json.dumps(record)
    assert body not in record_text
    assert header not in record_text
    assert body not in output
    digest = hashlib.sha256(envelope.encode("utf-8")).hexdigest()
    assert digest in record_text
    markers = _event_marker_files(hc)
    for path in markers:
        assert body not in path.read_text(encoding="utf-8", errors="replace")
        assert body not in path.name
    if ok:
        assert result == 0
        assert _keys(pane) == []
        _assert_codex_delivered(hc, outbox["id"], envelope)
        assert markers
    else:
        assert result != 0
        assert record.get("state") != "delivered"


def test_q2046_multiline_edited_draft_preserves_zero_keys(q2040, capsys):
    hc = q2040(padding_rows=0)
    pane = hc.pane
    body = "preserve two words\nsecond line"
    header = say.with_header("dev-lead", body)
    envelope = hc.envelope(header)
    edited = envelope.replace("two words", "twowords")

    def after_send(pane, hc):
        pane.composer = edited

    pane.on_after_send = after_send
    result = say.say("sol2", body)
    output = _output(capsys)
    assert result != 0
    assert _keys(pane) == []
    assert pane.backspaces == []
    assert pane.composer == edited
    assert hc.provider_messages() == []
    assert len(hc.checked) == 1
    outbox = _record_by_body(hc, body)
    assert outbox["state"] != "delivered"
    record = _delivery_record(hc, outbox["id"])
    assert record.get("state") == "failed"
    assert record.get("unresolved") is True
    assert any(word in output.lower() for word in ("draft", "proof", "exact", "failed"))


def test_q2046_zero_pad_exact_frame_missing_proof_no_key(q2040, capsys):
    hc = q2040(padding_rows=0)
    pane = hc.pane
    body = hc.fixture["owned_body"]
    envelope = hc.envelope(say.with_header("dev-lead", body))
    result = say.say("sol2", body)
    output = _output(capsys)
    assert result != 0
    assert _keys(pane) == []
    assert pane.composer == envelope
    assert hc.provider_messages() == []
    outbox = _record_by_body(hc, body)
    assert outbox["state"] != "delivered"
    record = _delivery_record(hc, outbox["id"])
    assert record.get("state") == "failed"
    assert record.get("unresolved") is True
    capability = record.get("draft_evidence") or {}
    assert capability.get("provider") == "codex"
    assert capability.get("capability") == "unavailable"
    assert any(word in output.lower() for word in ("proof", "draft", "unavailable", "failed"))


def test_q2046_busy_new_brief_holds_without_send_or_press(q2040, capsys, monkeypatch):
    hc = q2040(mode="busy")
    pane = hc.pane
    monkeypatch.setattr(say, "_validate_brief_for_receiver", lambda *args, **kwargs: None)
    body = "New brief: read .hx/briefs/example.md and do exactly that."
    result = say.say("sol2", body)
    outbox = _record_by_body(hc, body)
    assert outbox["state"] == "queued-busy"
    assert result == 0
    assert hc.checked == []
    assert _keys(pane) == []
    assert pane.composer == ""
    assert hc.provider_messages() == []
    delivery_path = hc.root / ".hx" / "delivery" / f"{outbox['id']}.json"
    assert not delivery_path.exists()


def test_q2046_busy_authorized_steering_not_held(q2040, capsys):
    hc = q2040(mode="busy", padding_rows=0)
    pane = hc.pane
    body = "Stop the current list and reply with the marker only."
    header = say.with_header("dev-lead", body)
    envelope = hc.envelope(header)
    result = say.say("sol2", body, now=True, control=True)
    output = _output(capsys)
    outbox = _record_by_body(hc, body)
    assert result != 0
    assert len(hc.checked) == 1
    assert hc.checked[0].get("if_status") == "working"
    assert _keys(pane) == []
    assert pane.composer == envelope
    assert hc.provider_messages() == []
    assert outbox["state"] != "queued-busy"
    assert outbox["state"] != "delivered"
    record = _delivery_record(hc, outbox["id"])
    assert record.get("state") == "failed"
    assert record.get("unresolved") is True
    assert any(word in output.lower() for word in ("proof", "draft", "unavailable", "failed"))


def test_q2046_readonly_retry_list_and_dry_run_no_mutation(q2040, capsys):
    hc = q2040(padding_rows=0)
    pane = hc.pane
    body = hc.fixture["owned_body"]
    envelope = hc.envelope(say.with_header("dev-lead", body))

    def after_send(pane, hc):
        pane.footer_mode = "missing"

    pane.on_after_send = after_send
    result = say.say("sol2", body)
    assert result != 0
    outbox = _record_by_body(hc, body)
    outbox_id = outbox["id"]
    assert outbox["state"] == "failed"
    record = _delivery_record(hc, outbox_id)
    assert record.get("state") == "failed"
    assert record.get("unresolved") is True
    assert record.get("attempts")
    hc.append_provider_event(envelope, shape="event_msg")
    outbox_path = _outbox_path(hc, outbox_id)

    def snapshot():
        files = {}
        for path in sorted(hc.root.rglob("*")):
            if path.is_file():
                try:
                    data = path.read_bytes()
                except OSError:
                    data = b""
                files[str(path.relative_to(hc.root))] = hashlib.sha256(data).hexdigest()
        return files

    before = snapshot()
    list_code = say.retry_pending(record_id=outbox_id, list_only=True)
    assert snapshot() == before
    assert _keys(pane) == []
    assert len(hc.checked) == 1
    dry_code = say.retry_pending(record_id=outbox_id, dry_run=True)
    assert snapshot() == before
    assert _event_marker_files(hc) == []
    assert outbox_path.exists()
    assert _record_by_id(hc, outbox_id)["state"] == "failed"
    assert _delivery_record(hc, outbox_id).get("state") == "failed"
    assert list_code != 0 or dry_code != 0


def test_q2040_legacy_host_keeps_its_queue_key():
    screen = ("GPT-6.2-Sol medium \u00b7 ~\\repo \u00b7 82% context left\n"
              "tab to queue message")
    key, word = host._submit_key(screen, "codex")
    assert (key, word) == ("tab", "queued")


def test_q2040_report_preservation(q2040, capsys):
    hc = q2040(sender="dev-sol2", target="dev-astra", padding_rows=0)
    pane = hc.pane
    body = "[team report from dev-sol2] Synthetic report body remains kept for the lead sweep."
    pane.press_mode = "fail"
    result = say.say("astra", body)
    output = _output(capsys)
    assert result != 0
    assert _keys(pane) == []
    assert len(hc.checked) == 1
    assert hc.provider_messages() == []
    outbox = _record_by_body(hc, body)
    outbox_id = outbox["id"]
    assert outbox["state"] == "accepted"
    assert outbox["body"] == body
    assert outbox.get("delivered") is False
    record = _delivery_record(hc, outbox_id)
    assert record.get("state") != "delivered"
    assert record.get("unresolved") is True or record.get("state") == "failed"
    assert any(word in output.lower() for word in ("failed", "uncertain", "unresolved", "proof", "draft"))
    say.retry_pending(record_id=outbox_id)
    assert _keys(pane) == []
    assert len(hc.checked) == 1
    assert hc.provider_messages() == []
    kept = _record_by_id(hc, outbox_id)
    assert kept["state"] == "accepted"
    assert kept["body"] == body


@pytest.mark.parametrize("change", [
    {"address": "t999", "created_ms": 999, "session_id": "ses-replacement"},
    {"turn": 8},
    {"status": "working"},
])
def test_q2046_preflight_churn_after_cursor_never_sends(q2040, monkeypatch, change):
    from hx import codex_proof

    hc = q2040(padding_rows=0)
    old_read = hc.read
    old_capture = codex_proof._capture_cursor
    changed = []

    def capture(*args, **kwargs):
        result = old_capture(*args, **kwargs)

        def read_then_replace(*args, **kwargs):
            screen = old_read(*args, **kwargs)
            if not changed:
                changed.append(True)
                hc.pane.member.update(change)
            return screen

        monkeypatch.setattr(hc, "read", read_then_replace)
        return result

    monkeypatch.setattr(codex_proof, "_capture_cursor", capture)
    body = hc.fixture["owned_body"]
    assert say.say("sol2", body) != 0
    assert changed
    assert hc.checked == []
    assert hc.pane.composer == ""
    assert _keys(hc.pane) == []
    record = _delivery_record(hc, _record_by_body(hc, body)["id"])
    assert record["send_may_have_occurred"] is False
    assert record["unresolved"] is False
    assert not list((hc.root / ".hx" / "delivery" / "payload-gates").glob("*.json"))


@pytest.mark.parametrize("variant", ["wrapped", "unwrapped", "foreign-footer", "edited-placeholder", "foreign-draft", "missing-title", "foreign-hint", "extra-footer"])
def test_live_0179_footer_delivery(q2040, monkeypatch, variant):
    hc = q2040(padding_rows=1)
    pane = hc.pane
    pane.member["title"] = "⠏ Deliver q1219 solution 2 | herdr-orchestration"
    status = "  GPT-6.2-Sol medium · ~\\Documents\\Projects\\herdr-orchestration · Deliver q1219"
    hint = "  ← for agents · ? for shortcuts             ⚠ 1 warning · f2 to view"
    continuation = "  solution 2"
    if variant == "unwrapped":
        status += " solution 2"
    elif variant == "foreign-footer":
        continuation = "  unsent user text"
    elif variant == "missing-title":
        del pane.member["title"]
    footer = [status, hint] if variant == "unwrapped" else [status, continuation, hint]
    if variant == "foreign-hint":
        footer[-1] += " unsent user text"
    elif variant == "extra-footer":
        footer.append("  foreign text mentioning warnings")
    monkeypatch.setitem(pane.fixture, "footer_idle", footer)
    original_render = pane.render
    def render():
        screen = original_render()
        if not pane.composer:
            placeholder = "Ask Codex to do anything"
            if variant == "edited-placeholder":
                placeholder += " edited"
            elif variant == "foreign-draft":
                placeholder += "\n  foreign text"
            screen = screen.replace("\u203a \n", "\u203a " + placeholder + "\n")
        return screen
    monkeypatch.setattr(pane, "render", render)
    pane.auto_submit_after_send = 0.05
    body = hc.fixture["owned_body"]
    result = say.say("sol2", body)
    assert _keys(pane) == []
    if variant in {"wrapped", "unwrapped"}:
        assert result == 0
        assert len(hc.sent) == 1
        assert hc.provider_messages() == [hc.envelope(say.with_header("dev-lead", body))]
    else:
        assert result != 0
        assert hc.sent == []
        assert hc.provider_messages() == []
