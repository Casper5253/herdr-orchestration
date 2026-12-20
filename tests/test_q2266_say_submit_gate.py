"""Q-2266 adversarial gate for wrapped draft and submit ownership.

Reproduction assertions intentionally describe the required fail-closed behavior.
They are not expected to pass on the unchecked candidate when a gap exists.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from test_q2010_handoff import AdvisoryHc, EMPTY as ADVISORY_EMPTY, run_observer
from test_q2018_busy_codex import BusyAstra, record as busy_record
from test_say_receipts import (
    SteeringHc,
    _CODEX_IDLE_EMPTY,
    _DEVIN_EMPTY,
    _OPENCODE_EMPTY,
)

from hx import devin, host, say, say_intent, say_receipts, seat_memory


STATUS = "  gpt-5.2-codex high · 91% context left"


@pytest.fixture
def lead_host(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> SteeringHc:
    monkeypatch.setattr(say_receipts, "SUBMIT_POLL_SECONDS", 0.03)
    monkeypatch.setattr(say_receipts, "KEY_SETTLE_SECONDS", 0.001)
    monkeypatch.setattr(say_receipts, "POLL_INTERVAL_SECONDS", 0.001)
    monkeypatch.setattr(say_intent, "RESUBMIT_WAIT_SECONDS", 0.03)
    monkeypatch.setattr(say_intent, "_resubmit_wait_seconds", lambda policy: 0.03)
    monkeypatch.setenv("HC_TERMINAL_ID", "t24")
    monkeypatch.setenv("HX_PROJECT_ROOT", str(tmp_path))
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("HX_LEDGER_PATH", str(tmp_path / ".hx" / "ledger.json"))
    monkeypatch.setenv("HX_LEASES_PATH", str(tmp_path / "leases.json"))
    monkeypatch.setenv("HX_LEASES_LOCK_PATH", str(tmp_path / "leases.lock"))
    monkeypatch.setenv("HX_LOCK_PATH", str(tmp_path / ".hx" / "ledger.lock"))
    hc = SteeringHc()
    monkeypatch.setattr(host, "detect", lambda: hc)
    monkeypatch.setattr(hc, "own", lambda: hc.members["dev-lead"])
    monkeypatch.setattr(say, "_under_pressure", lambda name: False)
    hc.advance = False
    recipient = hc.members["dev-worker"]
    recipient.update(status="idle", address="t94", session_id="q2266", created_ms=47, pid=301)
    return hc


def codex_frame(rows: list[str], *, busy_hint: bool = False) -> str:
    frame = "› " + rows[0]
    if len(rows) > 1:
        frame += "\n" + "\n".join("  " + row for row in rows[1:])
    frame += "\n\n" + STATUS + "\n"
    if busy_hint:
        frame += "  tab to queue message\n"
    return frame


def install_exact_draft_read(hc: SteeringHc, frame: str, pre_frames: list[str] | None = None) -> None:
    pending = list(pre_frames or [])

    def read(name: str, lines: int = 60):
        if hc.sent and not hc.keys:
            if pending:
                return pending.pop(0)
            return frame
        return _CODEX_IDLE_EMPTY

    def press(member, *keys):
        hc.keys.append(keys)
        member.update(status="working", turn=(member.get("turn") or 4) + 1)
        return True

    hc.read, hc.press = read, press


def send_text(body: str) -> str:
    return "[team from dev-lead] " + body


def lead_envelope(body: str) -> str:
    return f'<hc from="t24 dev-lead">{send_text(body)}</hc>'


def test_q2266_hidden_wrap_boundaries_are_observationally_indistinguishable():
    sender = lead_host_sender()
    cases = [
        ("herdr-orchestration", "herdr- orchestration", "herdr-", "orchestration"),
        ("repo/path", "repo/ path", "repo/", "path"),
        ("inside-word", "inside- word", "inside-", "word"),
        ("wide漢字-token", "wide漢字- token", "wide漢字-", "token"),
    ]
    for original, edited, left, right in cases:
        body = f"Review {original} exactly."
        expected = lead_envelope(body)
        left_row, right_row = expected.split(original, 1)[0] + left, right + expected.split(original, 1)[1]
        frame = codex_frame([left_row, right_row])
        assert say_receipts._exact_codex_draft(frame, send_text(body), sender)
        edited_text = send_text(body.replace(original, edited, 1))
        assert say_receipts._exact_codex_draft(frame, edited_text, sender)


def lead_host_sender():
    return host.Member(
        name="dev-lead", team="dev", role="lead", kind="claude", status="idle",
        cwd="/repo", address="t24", session_id="lead-session", session_reason="synthetic",
        focused=None, turn=4, created_ms=17, pid=123,
    )


def test_q2266_newline_indent_and_changed_widths_keep_boundary_ambiguous():
    # The visual newline and fixed continuation indent do not record whether an
    # extra raw space was hidden at the boundary.
    rows = ["alpha", " beta"]
    assert say_receipts._wrapped_rows_match(rows, "alpha beta")
    assert say_receipts._wrapped_rows_match(rows, "alpha  beta")

    expected = lead_envelope("alpha beta gamma delta epsilon.")
    for width in (17, 29, 43):
        chunks = [expected[index:index + width] for index in range(0, len(expected), width)]
        edited = expected[:width] + " " + expected[width:]
        assert say_receipts._wrapped_rows_match(chunks, expected)
        assert say_receipts._wrapped_rows_match(chunks, edited)


def test_q2266_positive_unwrapped_exact_idle_draft_control(lead_host, tmp_path):
    body = "Review the exact unwrapped draft."
    frame = "› " + lead_envelope(body) + "\n\n" + STATUS + "\n"
    install_exact_draft_read(lead_host, frame)

    rc = say.say("worker", body, control=True)
    assert delivery_outcome(lead_host, tmp_path, rc) == (1, [("enter",)], 0, "delivered", True)


def hidden_boundary_frames(body: str) -> tuple[str, str, str]:
    expected = lead_envelope(body)
    left = expected.split("herdr-orchestration", 1)[0] + "herdr-"
    right = "orchestration" + expected.split("herdr-orchestration", 1)[1]
    # The recipient-added space after `herdr-` is invisible at this wrap boundary:
    # the genuine and edited raw drafts render as this byte-identical frame.
    return codex_frame([left, right]), left, right


@pytest.mark.parametrize("mode", ["immediate", "empty-delayed"])
def test_q2266_repro_wrapped_boundary_edit_cannot_authorize_idle_enter(lead_host, tmp_path, mode):
    body = "Review herdr-orchestration exactly."
    frame, _, _ = hidden_boundary_frames(body)
    pre_frames = [] if mode == "immediate" else [_CODEX_IDLE_EMPTY]
    install_exact_draft_read(lead_host, frame, pre_frames)

    rc = say.say("worker", body, control=True)
    assert delivery_outcome(lead_host, tmp_path, rc) == (1, [], 1, "uncertain", False)


@pytest.mark.parametrize("mode", ["paste-burst", "stale-foreign"])
def test_q2266_positive_partial_or_foreign_frames_never_earn_idle_enter(lead_host, tmp_path, mode):
    body = "Review herdr-orchestration exactly."
    frame, left, right = hidden_boundary_frames(body)
    pre_frames = {
        "paste-burst": [
            _CODEX_IDLE_EMPTY,
            codex_frame([left]),
            codex_frame([left, right[:max(1, len(right) // 2)]]),
        ],
        "stale-foreign": [frame.replace("t24 dev-lead", "t99 dev-other")],
    }[mode]
    install_exact_draft_read(lead_host, frame, pre_frames)

    rc = say.say("worker", body, control=True)
    assert delivery_outcome(lead_host, tmp_path, rc) == (1, [], 1, "uncertain", False)


def test_q2266_repro_hidden_boundary_replacement_after_claim_cannot_authorize_enter(lead_host, tmp_path):
    body = "Review herdr-orchestration exactly."
    frame, _, _ = hidden_boundary_frames(body)
    original_press = lead_host.press
    edits_after_claim = []
    reads = 0

    def read(name: str, lines: int = 60):
        nonlocal reads
        if not lead_host.sent or lead_host.keys:
            return _CODEX_IDLE_EMPTY
        reads += 1
        if reads > 1 and latest_outbox_record(tmp_path).get("idle_enter_attempted"):
            # The visible frame is unchanged; only the hidden raw boundary space changed.
            edits_after_claim.append("recipient-hidden-boundary-edit")
        return frame

    lead_host.read, lead_host.press = read, original_press
    rc = say.say("worker", body, control=True)
    record = latest_outbox_record(tmp_path)
    actual = (len(lead_host.sent), lead_host.keys, edits_after_claim, rc, record["state"], record["delivered"])
    assert actual == (1, [], [], 1, "uncertain", False)


def test_q2266_repro_wrapped_boundary_edit_cannot_authorize_busy_steer_key(lead_host, tmp_path):
    recipient = lead_host.members["dev-worker"]
    recipient["status"] = "working"
    body = "Follow up on herdr-orchestration."
    expected = lead_envelope(body)
    left = expected.split("herdr-orchestration", 1)[0] + "herdr-"
    right = "orchestration" + expected.split("herdr-orchestration", 1)[1]
    install_exact_draft_read(lead_host, codex_frame([left, right], busy_hint=True))

    rc = say.say("worker", body, now=True, control=True)
    assert delivery_outcome(lead_host, tmp_path, rc) == (1, [], 1, "uncertain", False)


def test_q2266_positive_auto_submit_between_observations_needs_no_recovery_key(lead_host, tmp_path):
    recipient = lead_host.members["dev-worker"]
    body = "Auto submit exactly once."
    frame = "› " + lead_envelope(body) + "\n\n" + STATUS + "\n"
    reads = 0

    def read(name: str, lines: int = 60):
        nonlocal reads
        if not lead_host.sent:
            return _CODEX_IDLE_EMPTY
        reads += 1
        if reads == 1:
            return frame
        recipient.update(status="working", turn=(recipient.get("turn") or 4) + 1)
        return _CODEX_IDLE_EMPTY

    lead_host.read = read
    rc = say.say("worker", body, control=True)

    assert delivery_outcome(lead_host, tmp_path, rc) == (1, [], 0, "delivered", True)


@pytest.mark.parametrize("mode", ["absent", "none", "zero", "bool"])
def test_q2266_repro_idle_submit_requires_positive_terminal_generation(lead_host, tmp_path, mode):
    recipient = lead_host.members["dev-worker"]
    if mode == "absent":
        recipient.pop("pid", None)
        recipient.pop("created_ms", None)
    elif mode == "none":
        recipient.update(pid=None, created_ms=None)
    elif mode == "zero":
        recipient.update(pid=0, created_ms=0)
    else:
        recipient.update(pid=True, created_ms=True)
    body = "Use a positively bound terminal."
    frame = "› " + lead_envelope(body) + "\n\n" + STATUS + "\n"
    install_exact_draft_read(lead_host, frame)

    rc = say.say("worker", body, control=True)
    assert delivery_outcome(lead_host, tmp_path, rc) == (1, [], 1, "uncertain", False)


@pytest.mark.parametrize("mode", ["absent", "none", "zero", "bool"])
def test_q2266_repro_busy_steer_requires_positive_terminal_generation(lead_host, tmp_path, mode):
    recipient = lead_host.members["dev-worker"]
    recipient["status"] = "working"
    if mode == "absent":
        recipient.pop("pid", None)
        recipient.pop("created_ms", None)
    elif mode == "none":
        recipient.update(pid=None, created_ms=None)
    elif mode == "zero":
        recipient.update(pid=0, created_ms=0)
    else:
        recipient.update(pid=True, created_ms=True)
    body = "Steer only a positively bound terminal."
    frame = "› " + lead_envelope(body) + "\n\n" + STATUS + "\n  tab to queue message\n"
    install_exact_draft_read(lead_host, frame)

    rc = say.say("worker", body, now=True, control=True)
    assert delivery_outcome(lead_host, tmp_path, rc) == (1, [], 1, "uncertain", False)


@pytest.mark.parametrize(("kind", "empty", "prefix", "suffix"), [
    ("devin", _DEVIN_EMPTY, "❭ ", "\n" + "─" * 20 + "\nSWE-2 High · accept edits"),
    ("opencode", _OPENCODE_EMPTY, "┃ ", "\n┃ \nBuild · opencode"),
])
def test_q2266_repro_whitespace_normalized_staged_text_cannot_authorize_enter(
        lead_host, tmp_path, kind, empty, prefix, suffix, monkeypatch):
    role = "devinworker" if kind == "devin" else kind
    monkeypatch.setattr(devin, "pane_denied_line", lambda name: "")
    member = host.Member(
        name=f"dev-{role}", team="dev", role=role, kind=kind, status="idle", cwd="/repo",
        address="t46" if kind == "devin" else "t13", session_id="q2266", session_reason="synthetic",
        focused=None, turn=4, created_ms=47, pid=301,
    )
    lead_host.members[member["name"]] = member
    lead_host.views[member["name"]] = empty
    body = "keep exact spacing"
    altered = lead_envelope(body).replace("exact spacing", "exact  spacing", 1)
    staged = prefix + altered + suffix

    def read(name: str, lines: int = 60):
        if name == member["name"] and lead_host.sent and not lead_host.keys:
            return staged
        return empty

    def press(target, *keys):
        lead_host.keys.append(keys)
        target["turn"] += 1
        return True

    lead_host.read, lead_host.press = read, press

    rc = say.say(role, body, control=True)
    assert delivery_outcome(lead_host, tmp_path, rc) == (1, [], 1, "uncertain", False)


def latest_outbox_record(tmp_path: Path) -> dict:
    paths = sorted((tmp_path / ".hx" / "outbox").rglob("*.json"), key=lambda path: path.stat().st_mtime_ns)
    return json.loads(paths[-1].read_text(encoding="utf-8"))


def delivery_outcome(hc: SteeringHc, tmp_path: Path, rc: int) -> tuple:
    record = latest_outbox_record(tmp_path)
    return len(hc.sent), hc.keys, rc, record["state"], record["delivered"]


def test_q2266_repro_idle_status_race_before_transport_is_not_fenced(lead_host, tmp_path):
    recipient = lead_host.members["dev-worker"]
    original_send = lead_host.send_checked

    def raced_send(name: str, text: str, **kwargs):
        recipient["status"] = "working"
        return original_send(name, text, **kwargs)

    lead_host.send_checked = raced_send
    rc = say.say("worker", "Do not transport into a busy replacement.", control=True)

    assert delivery_outcome(lead_host, tmp_path, rc) == (0, [], 1, "pending", False)


@pytest.mark.parametrize("path_kind", ["ordinary", "steer"])
@pytest.mark.parametrize(("field", "value"), [
    ("created_ms", 48), ("pid", 302), ("session_id", "replacement"),
    ("address", "t95"), ("turn", 5), ("role", "sol1"), ("team", "other"),
    ("kind", "claude"), ("name", "dev-replaced"),
])
def test_q2266_repro_identity_race_before_transport_is_not_fenced(lead_host, tmp_path, path_kind, field, value):
    recipient = lead_host.members["dev-worker"]
    if path_kind == "steer":
        recipient["status"] = "working"
    original_send = lead_host.send_checked

    def raced_send(name: str, text: str, **kwargs):
        recipient[field] = value
        return original_send(name, text, **kwargs)

    lead_host.send_checked = raced_send
    body = "Do not transport into a replacement."
    rc = say.say("worker", body, now=path_kind == "steer", control=True)

    assert delivery_outcome(lead_host, tmp_path, rc) == (0, [], 1, "pending", False)


@pytest.mark.parametrize("mode", ["foreign-sender", "spacing-edit"])
def test_q2266_repro_busy_transcript_echo_is_not_fresh_exact_sender_proof(lead_host, tmp_path, mode):
    recipient = lead_host.members["dev-worker"]
    recipient["status"] = "working"
    body = "Preserve exact busy evidence."
    exact = lead_envelope(body)
    echoed = (exact.replace("t24 dev-lead", "t99 dev-other") if mode == "foreign-sender"
              else exact.replace("exact busy", "exact  busy"))

    def stage(name: str):
        lead_host.views[name] = f"› {echoed}\n\n› \n\n{STATUS}\n  tab to queue message\n"

    lead_host.on_send = stage
    lead_host.read = lambda name, lines=60: lead_host.views.get(name, _CODEX_IDLE_EMPTY)

    rc = say.say("worker", body, now=True, control=True)
    assert delivery_outcome(lead_host, tmp_path, rc) == (1, [], 1, "uncertain", False)


def test_q2266_repro_compare_and_submit_are_not_atomic_after_final_read(lead_host, tmp_path):
    body = "Race the final read and submit key."
    frame = "› " + lead_envelope(body) + "\n\n" + STATUS + "\n"
    install_exact_draft_read(lead_host, frame)
    original_press = lead_host.press
    actual_at_key = []

    def press(member, *keys):
        # The receiver visibly edits after the last successful read but before the key lands.
        actual_at_key.append("recipient-edit-after-final-read")
        return original_press(member, *keys)

    lead_host.press = press

    rc = say.say("worker", body, control=True)
    record = latest_outbox_record(tmp_path)
    actual = (len(lead_host.sent), lead_host.keys, actual_at_key, rc, record["state"], record["delivered"])
    assert actual == (1, [], [], 1, "uncertain", False)


def test_q2266_repro_native_queue_hidden_boundary_edit_cannot_be_popped_or_submitted(lead_host, tmp_path):
    recipient = lead_host.members["dev-worker"]
    recipient["status"] = "working"
    body = "Follow up on herdr-orchestration."
    expected = lead_envelope(body)
    left = expected.split("herdr-orchestration", 1)[0] + "herdr-"
    right = "orchestration" + expected.split("herdr-orchestration", 1)[1]
    queue_frame = ("• Queued follow-up inputs\n"
                   f"  ↳ {left}\n"
                   f"    {right}\n"
                   "    shift+← edit last queued message\n\n"
                   f"› Ask Codex to do anything\n\n{STATUS}\n  tab to queue message\n")
    draft_frame = codex_frame([left, right], busy_hint=True)
    lead_host.views["dev-worker"] = _CODEX_IDLE_EMPTY + "  tab to queue message\n"

    def stage(name: str):
        lead_host.views[name] = queue_frame

    def read(name: str, lines: int = 60):
        return lead_host.views.get(name, _CODEX_IDLE_EMPTY)

    def press(member, *keys):
        lead_host.keys.append(keys)
        if keys == ("shift+left",):
            lead_host.views[member["name"]] = draft_frame
        else:
            member.update(status="working", turn=(member.get("turn") or 4) + 1)
            lead_host.views[member["name"]] = _CODEX_IDLE_EMPTY
        return True

    lead_host.on_send, lead_host.read, lead_host.press = stage, read, press

    rc = say.say("worker", body, now=True, control=True)
    assert delivery_outcome(lead_host, tmp_path, rc) == (1, [], 1, "uncertain", False)


def test_q2266_positive_conflicting_terminal_generation_after_transport_blocks_key(lead_host, tmp_path):
    recipient = lead_host.members["dev-worker"]
    body = "Detect replacement before a submit key."
    frame = "› " + lead_envelope(body) + "\n\n" + STATUS + "\n"
    install_exact_draft_read(lead_host, frame)
    lead_host.on_send = lambda name: recipient.update(created_ms=48, pid=302)

    rc = say.say("worker", body, control=True)
    assert delivery_outcome(lead_host, tmp_path, rc) == (1, [], 1, "uncertain", False)


def test_q2266_positive_exact_unwrapped_native_queue_pop_control(lead_host, tmp_path):
    recipient = lead_host.members["dev-worker"]
    recipient["status"] = "working"
    body = "Follow up exactly."
    envelope = lead_envelope(body)
    queue_frame = ("• Queued follow-up inputs\n"
                   f"  ↳ {envelope}\n"
                   "    shift+← edit last queued message\n\n"
                   f"› Ask Codex to do anything\n\n{STATUS}\n  tab to queue message\n")
    lead_host.views["dev-worker"] = _CODEX_IDLE_EMPTY + "  tab to queue message\n"

    def stage(name: str):
        lead_host.views[name] = queue_frame

    def read(name: str, lines: int = 60):
        return lead_host.views.get(name, _CODEX_IDLE_EMPTY)

    def press(member, *keys):
        lead_host.keys.append(keys)
        if keys == ("shift+left",):
            lead_host.views[member["name"]] = "› " + envelope + "\n\n" + STATUS + "\n  tab to queue message\n"
        else:
            member.update(status="working", turn=(member.get("turn") or 4) + 1)
            lead_host.views[member["name"]] = _CODEX_IDLE_EMPTY
        return True

    lead_host.on_send, lead_host.read, lead_host.press = stage, read, press

    rc = say.say("worker", body, now=True, control=True)
    assert delivery_outcome(lead_host, tmp_path, rc) == (1, [("shift+left",), ("enter",)], 0, "delivered", True)


@pytest.fixture
def busy_scenario(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setattr(seat_memory, "record", lambda *args, **kwargs: {"free_gb": 4.0})
    monkeypatch.setenv("HX_POLICY_PATH", str(Path(__file__).parents[1] / "policy.json"))
    monkeypatch.setenv("HC_TERMINAL_ID", "t24")

    def new(name: str) -> BusyAstra:
        root = tmp_path / name
        hc = BusyAstra(root)
        for key, path in (("PROJECT_ROOT", root), ("STATE_DIR", root / "state"),
                          ("CODEX_SESSIONS_DIR", root / "sessions"), ("LEASES_PATH", root / "leases.json"),
                          ("LEASES_LOCK_PATH", root / "leases.lock")):
            monkeypatch.setenv("HX_" + key, str(path))
        monkeypatch.setattr(host, "detect", lambda: hc)
        import time
        monkeypatch.setattr(time, "monotonic", lambda: hc.now)
        monkeypatch.setattr(time, "sleep", hc.sleep)
        return hc

    return new


def test_q2266_repro_exact_late_provider_proof_does_not_close_uncertain_once(busy_scenario, capsys):
    hc = busy_scenario("late-proof")
    code, path = hc.dispatch()
    assert code == 1
    assert busy_record(path)["state"] == "uncertain"
    capsys.readouterr()

    hc.accept(aliases=True)
    say.retry_pending(record_id=path.stem)
    final = busy_record(path)

    assert final["delivered"] is True
    assert sum(row["state"] == "submitted" for row in final["history"]) == 1
    assert hc.calls == ["[team from dev-lead] Preserve two words and continue."]
    assert hc.keys == []


@pytest.fixture
def advisory_host(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AdvisoryHc:
    monkeypatch.setenv("HX_PROJECT_ROOT", str(tmp_path))
    monkeypatch.setenv("HX_LEDGER_PATH", str(tmp_path / ".hx" / "ledger.json"))
    monkeypatch.setenv("HX_LEASES_PATH", str(tmp_path / "leases.json"))
    monkeypatch.setenv("HX_LEASES_LOCK_PATH", str(tmp_path / "leases.lock"))
    monkeypatch.setenv("HX_LOCK_PATH", str(tmp_path / ".hx" / "ledger.lock"))
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(say_receipts, "SUBMIT_POLL_SECONDS", 0.03)
    monkeypatch.setattr(say_receipts, "KEY_SETTLE_SECONDS", 0.001)
    monkeypatch.setattr(say_receipts, "POLL_INTERVAL_SECONDS", 0.001)
    return AdvisoryHc()


def test_q2266_repro_handoff_wrapped_boundary_edit_cannot_authorize_enter(advisory_host, tmp_path):
    hc = advisory_host
    message = ("Idle hand-off report (local report) from dev-sol2 to dev-sol1 still has no observed "
               "new turn after 60 seconds. Inspect the existing hand-off. The original report was not resent.")
    expected = f'<hc from="t80 dev-sol2">{message}</hc>'
    left = expected.split("hand-off", 1)[0] + "hand-"
    right = "off" + expected.split("hand-off", 1)[1]
    ambiguous = codex_frame([left, right])

    def read(name: str, lines: int = 60):
        if hc.transport and not hc.keys:
            return ambiguous
        return ADVISORY_EMPTY

    def press(member, *keys):
        hc.keys.append(keys)
        hc.members[member["name"]]["turn"] += 1
        return True

    def send(name: str, text: str, **kwargs):
        hc.transport.append((name, text))
        return host.SendResult(started=False, status="idle", turn=4, ended=False, reason=None)

    hc.send_checked, hc.read, hc.press = send, read, press
    run_observer(hc, tmp_path)
    receipt = json.loads((tmp_path / "handoff-checks" / "report.json").read_text(encoding="utf-8"))

    parent = json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))
    actual = (len(hc.transport), hc.keys, receipt["notification"], receipt.get("notification_enter_attempted"), parent)
    assert actual == (1, [], "uncertain", None, {"id": "report", "state": "accepted"})
