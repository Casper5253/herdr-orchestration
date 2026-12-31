"""Q-3140: a stale queued work instruction must not arrive as new after a newer
instruction has verifiably reached that seat.

Incident shape (redacted, synthetic relative times): same sender, seat, session.
A brief instruction created at t0 went queued-busy. A replacement for the same
task and brief fingerprint, with different surrounding text, was created at
t1 > t0, delivered and acknowledged — the seat verifiably started a turn on it.
The older record was later retried and arrived as if new.

The guard may only drop the older record on strictly newer, valid same-target
evidence: same sender, seat, session and task, proven matching brief
fingerprints and a proven acknowledgement. It must never drop because of a
delayed report, an unproven receipt, another seat, an unrelated session, a
cancelled record or mere file mtimes. Synthetic values throughout; no live
host, outbox or logs.
"""
from __future__ import annotations

import datetime
import json
import types
import uuid
from pathlib import Path

import pytest

from hx import host, say, say_intent, say_outbox, say_routing
from screen_helpers import screen_text

NOW = datetime.datetime.now(datetime.timezone.utc)
EMPTY_COMPOSER = {
    "codex": "\u276f \n\n  gpt-5.2-codex high \u00b7 91% context left",
    "opencode": "\u2503  \nBuild \u00b7 opencode",
}


def iso(seconds: float = 0) -> str:
    return (NOW + datetime.timedelta(seconds=seconds)).isoformat()


def freeze_clock(monkeypatch: pytest.MonkeyPatch, clock: dict) -> None:
    class Clock(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            current = clock["now"]
            return current.astimezone(tz) if tz else current.replace(tzinfo=None)

    monkeypatch.setattr(say.datetime, "datetime", Clock)


def _member(name, role=None, kind="codex", status="idle", address="t1", session_id=None):
    team = name.rsplit("-", 1)[0]
    return host.Member(
        name=name, team=team, role=role or name.rsplit("-", 1)[-1], kind=kind,
        status=status, cwd="C:\\repo", address=address, session_id=session_id or f"ses-{name}",
        session_reason=None, focused=None, turn=4)


class FakeHc:
    """Synthetic host counting transport calls. No process, network or system access."""

    def __init__(self):
        self.members = {
            "dev-codex": _member("dev-codex", address="t9"),
            "dev-lead": _member("dev-lead", role="lead", kind="claude", address="t24"),
            "dev-opencode": _member("dev-opencode", kind="opencode", address="t13",
                                    session_id="ses-opencode"),
        }
        self.sent = []

    def own(self):
        return self.members["dev-codex"]

    def all_members(self):
        return list(self.members.values())

    def team(self, prefix):
        return {m["name"]: m for m in self.members.values() if m["name"].startswith(prefix)}

    def info(self, name):
        return self.members[name]

    def send(self, name, text):
        return 0

    def send_checked(self, name, text, **_):
        self.sent.append((name, text))
        self.members[name]["turn"] += 1
        return host.SendResult(started=True, status=self.members[name]["status"],
                               turn=4, ended=False, reason=None)

    def send_slash(self, member, command):
        return True

    def read(self, name, lines=200):
        return screen_text(EMPTY_COMPOSER.get(self.members[name]["kind"], "some output\n>"))

    def press(self, member, *keys):
        return True


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    clock = {"now": NOW}
    freeze_clock(monkeypatch, clock)
    hc = FakeHc()
    monkeypatch.setenv("HC_TERMINAL_ID", "t9")
    monkeypatch.setenv("HX_PROJECT_ROOT", str(tmp_path))
    monkeypatch.setenv("HX_LEDGER_PATH", str(tmp_path / ".hx" / "ledger.json"))
    monkeypatch.setenv("HX_LOCK_PATH", str(tmp_path / ".hx" / "ledger.lock"))
    monkeypatch.setattr(host, "detect", lambda: hc)
    monkeypatch.setattr(say, "_under_pressure", lambda name: False)
    monkeypatch.setattr(say, "_over_pace", lambda *args, **kwargs: False)
    monkeypatch.setattr(say_routing, "_validate_brief_for_receiver", lambda *args, **kwargs: None)
    monkeypatch.setattr(say_routing, "_validate_report_owner", lambda *args, **kwargs: None)
    policy = {"lead_role": "lead", "say": {"work_ttl_seconds": 86400, "pending_max_age_s": 1800,
                                           "resubmit_wait_seconds": 0.01}}
    monkeypatch.setattr(say_routing, "_policy", lambda: policy)
    monkeypatch.setattr(say_intent, "_jotarium_status", lambda ref: "in_progress")
    return types.SimpleNamespace(hc=hc, tmp=tmp_path, clock=clock, policy=policy,
                                 monkeypatch=monkeypatch)


def _data(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _real_brief(env, name: str = "q3140.md", text: str = "Jotarium: Q-3140\nDo the work\n") -> Path:
    path = env.tmp / ".hx" / "briefs" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _real_record(env, body: str, *, created_at: str, message_id: str, state: str = "pending",
                 target: str = "dev-opencode", session_id: str = "ses-opencode",
                 task_id: str = "Q-3140", expires_at: str | None = None, **fields) -> Path:
    with env.monkeypatch.context() as context_patch:
        context_patch.setattr(say_outbox, "_now", lambda: created_at)
        path = say._write_outbox(
            "dev__codex", "dev-codex", target, body, f"[team from dev-codex] {body}",
            task_id=task_id, session_id=session_id,
            expires_at=expires_at if expires_at is not None else iso(3600),
            message_id=message_id)
    if state == "delivered":
        say._write_state(path, "delivered", receipt="submitted")
    elif state != "pending" or fields:
        say._write_state(path, state, **fields)
    return path


def _acknowledge(path: Path) -> None:
    """Mark the seat's verifiable turn start on a delivered record, exactly what
    a real acknowledged transport writes into the history."""
    record = _data(path)
    record["history"].append({"state": "acknowledged", "at": record["updated_at"]})
    record["receipt_evidence"] = {"sent_turn": 5, "session_id": record.get("session_id"),
                                  "samples": [{"probe": "synthetic"}]}
    path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")


def _incident(env, *, acknowledge: bool = True, state: str = "queued-busy",
              new_body_suffix: str = "follow it completely."):
    """The redacted incident order with synthetic values and relative times:
    t0 old brief instruction queued-busy, t1 > t0 replacement for the same task
    and brief fingerprint but different surrounding text, delivered."""
    brief = _real_brief(env)
    old_body = f"New brief: read {brief.as_posix()} and do exactly that."
    new_body = f"Correction: read {brief.as_posix()} and {new_body_suffix}"
    old = _real_record(env, old_body, created_at=iso(-600), message_id="q3140old", state=state)
    new = _real_record(env, new_body, created_at=iso(-300), message_id="q3140new", state="delivered")
    assert _data(old)["brief_fingerprints"] == _data(new)["brief_fingerprints"]
    if acknowledge:
        _acknowledge(new)
    return old, new


# ---- the incident: acknowledged replacement, both transport paths ----------


@pytest.mark.parametrize("state", ["queued-busy", "pending"])
def test_acknowledged_replacement_stops_stale_work_before_transport(env, state):
    old, new = _incident(env, state=state)
    assert say.retry_pending() == 0
    assert env.hc.sent == [], "the stale instruction must never reach transport"
    after = _data(old)
    assert after["state"] in {"expired", "cancelled"}
    assert _data(new)["state"] == "delivered"


def test_manual_retry_of_the_selected_record_also_stops(env):
    old, new = _incident(env)
    assert say.retry_pending(record_id=old.stem) in (0, 1)
    assert env.hc.sent == []
    assert _data(old)["state"] in {"expired", "cancelled"}


# ---- valid controls: never drop on unproven or unrelated evidence ----------


def test_unacknowledged_delivery_never_drops_distinct_text(env):
    """The seat never verifiably started the replacement: an unproven receipt
    is no evidence, the older instruction must still arrive."""
    old, new = _incident(env, acknowledge=False)
    assert say.retry_pending() == 0
    assert len(env.hc.sent) == 1
    assert _data(old)["state"] == "delivered"


def test_changed_brief_content_never_drops(env):
    brief = _real_brief(env)
    other = _real_brief(env, "q3140-revised.md", "Jotarium: Q-3140\nDo revised work\n")
    old_body = f"New brief: read {brief.as_posix()} and do exactly that."
    old = _real_record(env, old_body, created_at=iso(-600), message_id="q3140old", state="queued-busy")
    new_body = f"Correction: read {other.as_posix()} and follow it completely."
    new = _real_record(env, new_body, created_at=iso(-300), message_id="q3140new", state="delivered")
    _acknowledge(new)
    assert _data(old)["brief_fingerprints"] != _data(new)["brief_fingerprints"]
    assert say.retry_pending() == 0
    assert len(env.hc.sent) == 1
    assert _data(old)["state"] == "delivered"


@pytest.mark.parametrize("field,value", [
    ("session_id", "ses-other-session"),
    ("task_id", "Q-9999"),
    ("target", "dev-lead"),
])
def test_unrelated_seat_session_or_task_never_drops(env, field, value):
    brief = _real_brief(env)
    old_body = f"New brief: read {brief.as_posix()} and do exactly that."
    old = _real_record(env, old_body, created_at=iso(-600), message_id="q3140old", state="queued-busy")
    new_body = f"Correction: read {brief.as_posix()} and follow it completely."
    kwargs = {field: value}
    if field == "target":
        kwargs["session_id"] = "ses-dev-lead"
    new = _real_record(env, new_body, created_at=iso(-300), message_id="q3140new",
                       state="delivered", **kwargs)
    _acknowledge(new)
    assert say.retry_pending() == 0
    assert len(env.hc.sent) == 1, f"evidence differing in {field} must never drop"
    assert _data(old)["state"] == "delivered"


def test_cancelled_replacement_is_no_evidence(env):
    old, new = _incident(env)
    say._write_state(new, "cancelled", note="withdrawn")
    assert say.retry_pending() == 0
    assert len(env.hc.sent) == 1
    assert _data(old)["state"] == "delivered"


def test_delayed_report_is_never_replacement_evidence(env):
    brief = _real_brief(env)
    old_body = f"New brief: read {brief.as_posix()} and do exactly that."
    old = _real_record(env, old_body, created_at=iso(-600), message_id="q3140old", state="queued-busy")
    report = _real_record(env, "[team report from dev-codex] STATUS: done",
                          created_at=iso(-300), message_id="q3140report", state="delivered")
    _acknowledge(report)
    assert say.retry_pending() == 0
    assert len(env.hc.sent) == 1, "a delayed report must never suppress valid work"
    assert _data(old)["state"] == "delivered"


def test_same_timestamp_is_not_strictly_newer(env):
    brief = _real_brief(env)
    old_body = f"New brief: read {brief.as_posix()} and do exactly that."
    new_body = f"Correction: read {brief.as_posix()} and follow it completely."
    old = _real_record(env, old_body, created_at=iso(-300), message_id="q3140old", state="queued-busy")
    new = _real_record(env, new_body, created_at=iso(-300), message_id="q3140new", state="delivered")
    _acknowledge(new)
    assert say.retry_pending() == 0
    assert len(env.hc.sent) == 1
    assert _data(old)["state"] == "delivered"


def test_valid_queued_control_still_delivers(env):
    """Fresh work with no newer evidence is preserved end to end."""
    brief = _real_brief(env)
    body = f"New brief: read {brief.as_posix()} and do exactly that."
    old = _real_record(env, body, created_at=iso(-600), message_id="q3140solo", state="queued-busy")
    assert say.retry_pending() == 0
    assert len(env.hc.sent) == 1
    assert _data(old)["state"] == "delivered"


def test_text_identical_equivalence_still_drops_without_acknowledgement(env):
    """The pre-existing same-text guard is unchanged and needs no acknowledgement."""
    brief = _real_brief(env)
    body = f"New brief: read {brief.as_posix()} and do exactly that."
    old = _real_record(env, body, created_at=iso(-600), message_id="q3140old", state="queued-busy")
    new = _real_record(env, body, created_at=iso(-300), message_id="q3140new", state="delivered")
    assert say.retry_pending() == 0
    assert env.hc.sent == []
    assert _data(old)["state"] in {"expired", "cancelled"}
    assert _data(new)["state"] == "delivered"


# ---- automatic queue drain: the watch tick must stop it too ----------------

import json as _json

from hx import say_intent as _say_intent
from hx.__main__ import main as _main
from test_q2018_busy_codex import SID, scenario  # noqa: F401


def _drain_incident(hc, monkeypatch, *, acknowledge=True):
    freeze_clock(monkeypatch, {"now": NOW})
    brief = hc.root / ".hx" / "briefs" / "q3140d.md"
    brief.parent.mkdir(parents=True, exist_ok=True)
    brief.write_text("Jotarium: Q-3140\nGoal: do the drain work.\n"
                        "Outside check: synthetic fake-host transport assertions.\n"
                        f"Project: {hc.root}\n"
                        "Invariants: no live sends.\n"
                        "Blast radius: synthetic fixtures only.\n", encoding="utf-8")
    monkeypatch.setattr(_say_intent, "_jotarium_status", lambda ref: "in_progress")
    hc.sol_orch["status"] = "idle"
    old_body = f"New brief: read {brief.as_posix()} and do exactly that."
    new_body = f"Correction: read {brief.as_posix()} and follow it completely."

    def write(body, message_id, created, state):
        with monkeypatch.context() as patch:
            patch.setattr(say_outbox, "_now", lambda: created)
            path = say_outbox._write_outbox(
                "dev__lead", "dev-lead", "dev-sol-orch", body,
                f"[team from dev-lead] {body}", task_id="Q-3140", session_id=SID,
                message_id=message_id)
        if state == "delivered":
            say_outbox._write_state(path, "delivered", receipt="submitted")
        else:
            say_outbox._write_state(path, state)
        return path

    old = write(old_body, "a" * 32, iso(-600), "queued-busy")
    new = write(new_body, "b" * 32, iso(-300), "delivered")
    assert _data(old)["brief_fingerprints"] == _data(new)["brief_fingerprints"]
    if acknowledge:
        _acknowledge(new)
    return old, new


def test_drain_queued_never_transports_stale_work_after_acknowledged_replacement(scenario, monkeypatch):
    # Leave room for the outbox record ID and atomic write suffix on Windows.
    hc = scenario("s")
    old, new = _drain_incident(hc, monkeypatch)
    assert _main(["say", "--drain-queued"]) == 0
    assert hc.calls == [], "the automatic drain transported the stale instruction"
    assert not hc.keys
    assert _data(old)["state"] in {"expired", "cancelled"}
    assert _data(new)["state"] == "delivered"


def test_drain_queued_delivers_valid_queued_work_without_acknowledged_replacement(scenario, monkeypatch):
    hc = scenario("drain-valid")
    old, new = _drain_incident(hc, monkeypatch, acknowledge=False)

    def send(name, wire, **kwargs):
        hc.calls.append(wire)
        hc.accept(f'<hc from="t24 dev-lead">{wire}</hc>')
        return host.SendResult(started=True, status="working", turn=8, ended=False, reason=None)

    hc.send_checked = send
    before = hc.now
    assert _main(["say", "--drain-queued"]) == 0
    assert hc.calls, "valid queued work must still drain"
    assert hc.now - before <= 120
