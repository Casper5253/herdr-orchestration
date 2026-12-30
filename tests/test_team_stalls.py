
from __future__ import annotations

import datetime as dt
import json
import subprocess
import time

import pytest

from hx import host, team_stalls


def member(name: str, status: str = "working", session: str = "s1",
           created: int = 1, turn: int = 1) -> host.Member:
    team, role = host._split_name(name)
    return host.Member(
        name=name, team=team, role=role, kind="opencode", status=status,
        cwd="", address=name, session_id=session,
        session_reason="fixture", focused=None, turn=turn, created_ms=created,
        pid=1000 + created,
    )


class FakeHost:
    def __init__(self, members, screens):
        self.members = {item["name"]: item for item in members}
        self.screens = screens
        self.sent = []
        self.reads = []
        self.unreadable = set()
        self.timed_out = set()

    def team(self, prefix):
        return {name: item for name, item in self.members.items()
                if name.startswith(prefix)}

    def all_members(self):
        return list(self.members.values())

    def read(self, name, lines=team_stalls.SCREEN_LINES):
        if name in self.unreadable:
            raise RuntimeError("unreadable screen")
        if name in self.timed_out:
            raise subprocess.TimeoutExpired(["hc", "read", name], 30)
        self.reads.append(name)
        return self.screens[name]

    def send_checked(self, name, text, **_kwargs):
        self.sent.append((name, text))
        return {"started": True, "status": "working", "turn": 1,
                "ended": False, "reason": None}


POLICY = {"lead_role": "lead", "team_prefix": "dev-", "stall_minutes": 30,
          "context": {"lead_peer": "astra"}}
LEAD = member("dev-lead", status="working", session="lead")
ASTRA = member("dev-astra", status="idle", session="astra")
DEVIN = member("dev-devin")
CODEX = member("dev-codex", status="idle")


def fixture(tmp_path, screens=None):
    screens = screens or {
        "dev-astra": "idle\n",
        "dev-devin": "⠋ Typing 131m 38s\n> work",
        "dev-codex": "⠙ Typing 131m 38s\n> work",
        "dev-lead": "⠹ Typing 131m 38s\n> work",
    }
    fake = FakeHost([LEAD, ASTRA, DEVIN], screens)
    state = tmp_path / "state" / "team-stalls.json"
    log = tmp_path / "state" / "stalls.log"
    return fake, state, log


def run(fake, state, log, now, *, policy=None, dry_run=False, outbox_root=None):
    return team_stalls.check(
        fake, team="dev", policy=policy or POLICY, now=now,
        state_path=state, log_path=log,
        incident_state_path=state.parent / "team-incidents.json",
        outbox_root=outbox_root,
        dry_run=dry_run)


def worker_row(rows, name="dev-devin"):
    return next(row for row in rows if row.get("name") == name)


def _iso(seconds):
    return dt.datetime.fromtimestamp(seconds, dt.timezone.utc).isoformat()


def _urgent_record(root, sender="dev-sol2", target="dev-devin", *, waiting_at=0.0):
    directory = root / "dev__sol2"
    directory.mkdir(parents=True)
    record = {
        "id": "a" * 32, "sender": sender, "sender_key": "dev__sol2", "target": target,
        "body": "Correct course now.", "text": "Correct course now.",
        "created_at": _iso(waiting_at), "updated_at": _iso(waiting_at),
        "state": "queued-busy", "history": [{"state": "queued-busy", "at": _iso(waiting_at)}],
        "delivered": False, "delivered_at": None, "task_id": "Q-3478", "session_id": "s1",
        "expires_at": None, "supersedes": None, "now": True, "control": False,
        "unverified_sender": None, "waiting_since": _iso(waiting_at),
    }
    (directory / ("a" * 32 + ".json")).write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")


def test_an_urgent_wait_alerts_its_sender_once_at_five_minutes(tmp_path):
    fake, state, log = fixture(tmp_path)
    sol2 = member("dev-sol2", status="working", session="sol2", created=9)
    fake.members[sol2["name"]] = sol2
    outbox = tmp_path / "outbox"
    _urgent_record(outbox, waiting_at=0.0)

    before = run(fake, state, log, 5 * 60 - 1, outbox_root=outbox)
    assert not any(row.get("type") == "urgent-wait" for row in before)
    assert not fake.sent

    due = run(fake, state, log, 5 * 60, outbox_root=outbox)
    row = next(row for row in due if row.get("type") == "urgent-wait")
    assert row["alert"] == "sent"
    assert len(fake.sent) == 1
    assert fake.sent[0][0] == "dev-sol2"
    assert "dev-devin" in fake.sent[0][1]

    repeat = run(fake, state, log, 6 * 60, outbox_root=outbox)
    assert len(fake.sent) == 1
    assert next(row for row in repeat if row.get("type") == "urgent-wait")["alert"] == "already"

    restarted = FakeHost(list(fake.members.values()), fake.screens)
    rerun = run(restarted, state, log, 7 * 60, outbox_root=outbox)
    assert next(row for row in rerun if row.get("type") == "urgent-wait")["alert"] == "already"
    assert restarted.sent == []


def test_spinner_timers_and_counters_do_not_count_as_change():
    a = "⠋ Typing 131m 38s\nTokens: 12,345\n> work"
    b = "⠙ Typing 9m 5s\nTokens: 98,765\n> work"
    assert team_stalls.digest(a) == team_stalls.digest(b)
    assert team_stalls.digest("\x1b[31mred\x1b[0m") == team_stalls.digest("red")
    assert team_stalls.digest(a) != team_stalls.digest(a + "\nnew line")


def test_a_working_screen_stalls_at_the_policy_threshold(tmp_path):
    fake, state, log = fixture(tmp_path)
    first = run(fake, state, log, 0)
    assert {row["name"] for row in first} == {"dev-astra", "dev-devin"}
    assert not fake.sent

    assert not worker_row(run(fake, state, log, 29 * 60))["stalled"]
    stalled = run(fake, state, log, 30 * 60)
    assert worker_row(stalled)["stalled"] is True
    assert worker_row(stalled)["alert"] == "sent"
    assert len(fake.sent) == 1
    assert fake.sent[0][0] == "dev-astra"
    assert "dev-devin" in fake.sent[0][1]
    assert "30m" in fake.sent[0][1]
    assert "> work" in fake.sent[0][1]
    entry = json.loads(log.read_text(encoding="utf-8").splitlines()[0])
    assert entry["worker"] == "dev-devin"


def test_one_alert_per_stall_then_reset_on_screen_change(tmp_path):
    fake, state, log = fixture(tmp_path)
    run(fake, state, log, 0)
    run(fake, state, log, 30 * 60)
    assert len(fake.sent) == 1

    again = run(fake, state, log, 31 * 60)
    assert worker_row(again)["alert"] == "already"
    assert len(fake.sent) == 1

    fake.screens["dev-devin"] += "\nnew output"
    reset = run(fake, state, log, 32 * 60)
    assert worker_row(reset)["stalled"] is False
    assert worker_row(reset)["alerted"] is False
    assert not worker_row(run(fake, state, log, 61 * 60))["stalled"]
    assert worker_row(run(fake, state, log, 62 * 60))["alert"] == "sent"
    assert len(fake.sent) == 2


def test_idle_and_blocked_workers_are_never_stalled(tmp_path):
    fake, state, log = fixture(tmp_path)
    fake.members["dev-devin"] = member("dev-devin", status="idle")
    fake.members["dev-codex"] = member("dev-codex", status="blocked")
    rows = run(fake, state, log, 120 * 60)
    assert all(row["stalled"] is False for row in rows)
    assert not fake.sent
    assert not log.exists()
    state_data = json.loads(state.read_text(encoding="utf-8"))
    assert state_data["workers"] == {}


def test_a_restart_resets_the_clock(tmp_path):
    fake, state, log = fixture(tmp_path)
    run(fake, state, log, 0)
    fake.members["dev-devin"] = member("dev-devin", session="s2")
    restarted = run(fake, state, log, 40 * 60)
    assert worker_row(restarted)["stalled"] is False
    assert not fake.sent
    assert not worker_row(run(fake, state, log, 69 * 60))["stalled"]
    assert worker_row(run(fake, state, log, 70 * 60))["alert"] == "sent"


def test_unreadable_screen_is_unknown_not_stalled(tmp_path):
    fake, state, log = fixture(tmp_path)
    run(fake, state, log, 0)
    fake.unreadable.add("dev-devin")
    rows = run(fake, state, log, 120 * 60)
    devin = next(row for row in rows if row["name"] == "dev-devin")
    assert devin["stalled"] is False
    assert devin["note"] == "screen unreadable"
    assert not fake.sent


def test_a_timed_out_read_is_a_logged_error_not_a_crash(tmp_path):
    fake, state, log = fixture(tmp_path)
    run(fake, state, log, 0)
    fake.timed_out.add("dev-devin")
    rows = run(fake, state, log, 120 * 60)
    devin = next(row for row in rows if row["name"] == "dev-devin")
    assert devin["stalled"] is False
    assert devin["note"] == "read timed out"
    assert not fake.sent
    entry = json.loads(log.read_text(encoding="utf-8").splitlines()[-1])
    assert entry["event"] == "read_timeout"
    assert entry["worker"] == "dev-devin"


def test_a_timed_out_roster_call_is_a_logged_run_error(monkeypatch, tmp_path):
    class HungHost:
        def team(self, prefix):
            raise subprocess.TimeoutExpired(["hc", "ls", "--json"], 30)

        def all_members(self):
            raise subprocess.TimeoutExpired(["hc", "ls", "--json"], 30)

    state = tmp_path / "state" / "team-stalls.json"
    log = tmp_path / "state" / "stalls.log"
    monkeypatch.setattr(host, "HcHost", lambda: HungHost())
    monkeypatch.setattr(team_stalls.usage, "load_policy", lambda: POLICY)

    code = team_stalls.run(team="dev", dry_run=True, state_path=state, log_path=log,
                    incident_state_path=state.parent / "team-incidents.json")

    assert code == 1
    entry = json.loads(log.read_text(encoding="utf-8").splitlines()[-1])
    assert entry["event"] == "run"
    assert entry["status"] == "error"
    assert "timed out" in entry["error"]


def test_dry_run_sends_logs_and_saves_nothing(tmp_path):
    fake, state, log = fixture(tmp_path)
    run(fake, state, log, 0)
    before = state.read_text(encoding="utf-8")
    rows = run(fake, state, log, 31 * 60, dry_run=True)
    assert worker_row(rows)["alert"] == "would-alert"
    assert not fake.sent
    assert not log.exists()
    assert state.read_text(encoding="utf-8") == before


def test_policy_threshold_override(tmp_path):
    fake, state, log = fixture(tmp_path)
    override = {**POLICY, "stall_minutes": 5}
    run(fake, state, log, 0, policy=override)
    assert not worker_row(run(fake, state, log, 4 * 60, policy=override))["stalled"]
    assert worker_row(run(fake, state, log, 5 * 60, policy=override))["alert"] == "sent"


def test_the_lead_is_never_checked(tmp_path):
    fake, state, log = fixture(tmp_path)
    rows = run(fake, state, log, 0)
    assert "dev-lead" not in {row["name"] for row in rows}
    assert "dev-lead" not in fake.reads

def test_devin_frozen_screen_from_21_nov_counts_as_unchanged():
    from hx import team_stalls
    first = "Now Q-823 tests 1b, 1c, new 1d, and 2d.\n\n⢰⠀ Typing · 131m 38s (esc twice to interrupt)\nSWE-2 High · bypass  Context: 115k / 262k tokens (43%)"
    later = "Now Q-823 tests 1b, 1c, new 1d, and 2d.\n\n⠤⠄ Typing · 132m 28s (esc twice to interrupt)\nSWE-2 High · bypass  Context: 115k / 262k tokens (43%)"
    assert team_stalls.digest(first) == team_stalls.digest(later)


def test_opencode_progress_bar_frames_count_as_unchanged():
    from hx import team_stalls
    first = "Thinking\n⬝⬝⬝⬝■■■■  esc interrupt  28.3K (3%)"
    later = "Thinking\n■■⬝⬝⬝⬝■■  esc interrupt  28.3K (3%)"
    assert team_stalls.digest(first) == team_stalls.digest(later)


def test_run_uses_hc_without_terminal_identity(monkeypatch, tmp_path):
    fake, state, log = fixture(tmp_path)
    monkeypatch.delenv("HC_TERMINAL_ID", raising=False)
    monkeypatch.setattr(host, "HcHost", lambda: fake)

    def forbidden_detect():
        raise AssertionError("host.detect must not run for the stall observer")

    monkeypatch.setattr(host, "detect", forbidden_detect)
    monkeypatch.setattr(team_stalls.usage, "load_policy", lambda: POLICY)

    code = team_stalls.run(team="dev", dry_run=True, state_path=state, log_path=log,
                    incident_state_path=state.parent / "team-incidents.json")

    assert code == 0
    entry = json.loads(log.read_text(encoding="utf-8").splitlines()[-1])
    assert entry["event"] == "run"
    assert entry["status"] == "ok"
    assert entry["dry_run"] is True
    assert entry["workers"] == 2
    assert not state.exists()


def test_run_alerts_the_director_without_terminal_identity(monkeypatch, tmp_path):
    fake, state, log = fixture(tmp_path)
    screen = fake.screens["dev-devin"]
    state.parent.mkdir(parents=True, exist_ok=True)
    state.write_text(json.dumps({"version": 1, "workers": {"dev-devin": {
        "hash": team_stalls.digest(screen), "since": time.time() - 31 * 60,
        "alerted": False, "alerted_at": None, "status": "working",
        "session_id": "s1", "created_ms": 1, "turn": 1}}}), encoding="utf-8")
    monkeypatch.delenv("HC_TERMINAL_ID", raising=False)
    monkeypatch.setattr(host, "HcHost", lambda: fake)

    def forbidden_detect():
        raise AssertionError("host.detect must not run for the stall observer")

    monkeypatch.setattr(host, "detect", forbidden_detect)
    monkeypatch.setattr(team_stalls.usage, "load_policy", lambda: POLICY)

    code = team_stalls.run(team="dev", state_path=state, log_path=log,
                    incident_state_path=state.parent / "team-incidents.json")

    assert code == 0
    assert fake.sent and fake.sent[0][0] == "dev-astra"
    lines = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    assert any(entry["event"] == "alert" for entry in lines)
    assert lines[-1]["event"] == "run"
    assert lines[-1]["status"] == "ok"
    assert lines[-1]["alerts"] == 1


def test_run_logs_its_own_error(monkeypatch, tmp_path, capsys):
    class BrokenHost:
        def team(self, prefix):
            raise RuntimeError("hc down")

    state = tmp_path / "state" / "team-stalls.json"
    log = tmp_path / "state" / "stalls.log"
    monkeypatch.setattr(host, "HcHost", lambda: BrokenHost())
    monkeypatch.setattr(team_stalls.usage, "load_policy", lambda: POLICY)

    code = team_stalls.run(team="dev", dry_run=True, state_path=state, log_path=log,
                    incident_state_path=state.parent / "team-incidents.json")

    assert code == 1
    assert "hc down" in capsys.readouterr().out
    entry = json.loads(log.read_text(encoding="utf-8").splitlines()[-1])
    assert entry["event"] == "run"
    assert entry["status"] == "error"
    assert entry["error"] == "hc down"


def test_a_failed_alert_is_logged(tmp_path):
    fake, state, log = fixture(tmp_path)

    def fail(name, text, **_kwargs):
        return {"started": False, "status": "error", "turn": None,
                "ended": False, "reason": "error"}

    fake.send_checked = fail
    run(fake, state, log, 0)
    rows = run(fake, state, log, 30 * 60)

    assert worker_row(rows)["alert"] == "pending"
    assert worker_row(rows)["send_reason"] == "error"
    entry = json.loads(log.read_text(encoding="utf-8").splitlines()[-1])
    assert entry["event"] == "send_failed"
    assert entry["worker"] == "dev-devin"
    assert entry["reason"] == "error"


def _ordinary_record(root, sender="dev-sol2", target="dev-devin", *, waiting_at=0.0,
                     state="uncertain", record_id="b" * 32, expiry_notice=None):
    directory = root / "dev__sol2"
    directory.mkdir(parents=True, exist_ok=True)
    record = {
        "id": record_id, "sender": sender, "sender_key": "dev__sol2", "target": target,
        "body": "Please finish the scoped check.", "text": "[team from dev-sol2] Please finish the scoped check.",
        "created_at": _iso(waiting_at), "updated_at": _iso(waiting_at),
        "state": state, "history": [{"state": "held", "at": _iso(waiting_at)}],
        "delivered": False, "delivered_at": None, "task_id": "Q-3484", "session_id": "s1",
        "expires_at": None, "supersedes": None, "control": False,
        "unverified_sender": None, "waiting_since": _iso(waiting_at),
    }
    if expiry_notice is not None:
        record["expiry_notice"] = expiry_notice
    (directory / (record_id + ".json")).write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    return directory / (record_id + ".json")


def test_q3484_waiting_uncertain_message_notices_sender_once_after_restart(tmp_path):
    fake, state, log = fixture(tmp_path)
    sol2 = member("dev-sol2", status="working", session="sol2", created=9)
    fake.members[sol2["name"]] = sol2
    outbox = tmp_path / "outbox"
    _ordinary_record(outbox, waiting_at=0.0)

    early = run(fake, state, log, 5 * 60 - 1, outbox_root=outbox)
    assert not any(row.get("type") == "waiting-message" for row in early)
    assert not fake.sent

    due = run(fake, state, log, 5 * 60, outbox_root=outbox)
    row = next(row for row in due if row.get("type") == "waiting-message")
    assert row["alert"] == "sent"
    assert len(fake.sent) == 1
    assert fake.sent[0][0] == "dev-sol2"
    assert "Please finish the scoped check" in fake.sent[0][1]
    assert "dev-devin" in fake.sent[0][1]
    assert "uncertain" in fake.sent[0][1]
    assert "check the receiver" in fake.sent[0][1]

    repeat = run(fake, state, log, 6 * 60, outbox_root=outbox)
    assert len(fake.sent) == 1
    assert next(row for row in repeat if row.get("type") == "waiting-message")["alert"] == "already"

    restarted = FakeHost(list(fake.members.values()), fake.screens)
    rerun = run(restarted, state, log, 7 * 60, outbox_root=outbox)
    assert next(row for row in rerun if row.get("type") == "waiting-message")["alert"] == "already"
    assert restarted.sent == []


def test_q3484_proven_receiver_history_suppresses_waiting_notice(tmp_path):
    fake, state, log = fixture(tmp_path)
    sol2 = member("dev-sol2", status="working", session="sol2", created=9)
    fake.members[sol2["name"]] = sol2
    outbox = tmp_path / "outbox"
    record = _ordinary_record(outbox, waiting_at=0.0)
    fake.members["dev-devin"]["kind"] = "devin"
    fake.screens["dev-devin"] = ("User output\n\n[team from dev-sol2] Please finish the scoped check.\n\n"
                                 "────────────────────\n❭ Guide Devin while it works\n"
                                 "────────────────────\nSWE-2 High · accept edits")

    rows = run(fake, state, log, 5 * 60, outbox_root=outbox)

    row = next(row for row in rows if row.get("type") == "waiting-message")
    assert row["alert"] == "not-needed"
    assert fake.sent == []
    assert "proven" in row["reason"]


def test_q3484_expiry_notice_is_sent_once_and_gone_sender_goes_to_lead(tmp_path):
    fake, state, log = fixture(tmp_path)
    sol2 = member("dev-sol2", status="working", session="sol2", created=9)
    fake.members[sol2["name"]] = sol2
    outbox = tmp_path / "outbox"
    path = _ordinary_record(outbox, waiting_at=0.0, state="expired", record_id="c" * 32)

    rows = run(fake, state, log, 60, outbox_root=outbox)

    row = next(row for row in rows if row.get("type") == "expiry-notice")
    assert row["alert"] == "sent"
    assert fake.sent[0][0] == "dev-sol2"
    assert "was not delivered" in fake.sent[0][1]
    assert "dev-devin" in fake.sent[0][1]
    assert "send it again" in fake.sent[0][1]
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["expiry_notice"]["state"] == "sent"

    fake.sent.clear()
    repeat = run(fake, state, log, 120, outbox_root=outbox)
    assert fake.sent == []
    assert next(row for row in repeat if row.get("type") == "expiry-notice")["alert"] == "already"

    other = _ordinary_record(outbox, sender="dev-gone", state="expired", record_id="d" * 32,
                             expiry_notice={"state": "needed", "reason": "expired test"})
    rows = run(fake, state, log, 180, outbox_root=outbox)
    gone_row = next(row for row in rows if row.get("type") == "expiry-notice" and row["id"] == "d" * 32)
    assert gone_row["alert"] == "sent"
    assert fake.sent[-1][0] == "dev-lead"
    assert "sender dev-gone is gone" in fake.sent[-1][1]


def test_q3484_expiry_and_sender_notice_happen_together(tmp_path):
    fake, state, log = fixture(tmp_path)
    sol2 = member("dev-sol2", status="working", session="sol2", created=9)
    fake.members[sol2["name"]] = sol2
    outbox = tmp_path / "outbox"
    path = _ordinary_record(outbox, waiting_at=0.0, state="pending")
    record = json.loads(path.read_text(encoding="utf-8"))
    record["expires_at"] = _iso(30.0)
    path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")

    rows = run(fake, state, log, 60.0, outbox_root=outbox)

    assert any(row.get("type") == "expired" for row in rows)
    notice = next(row for row in rows if row.get("type") == "expiry-notice")
    assert notice["alert"] == "sent"
    assert len(fake.sent) == 1
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["state"] == "expired"
    assert saved["expiry_notice"]["state"] == "sent"


@pytest.mark.parametrize("state", ["pending", "queued-busy", "uncertain", "accepted", "awaiting-input"])
def test_q3484_every_waiting_kind_gets_the_five_minute_notice(tmp_path, state):
    fake, state_file, log = fixture(tmp_path)
    sol2 = member("dev-sol2", status="working", session="sol2", created=9)
    fake.members[sol2["name"]] = sol2
    outbox = tmp_path / "outbox"
    _ordinary_record(outbox, waiting_at=0.0, state=state, record_id="e" * 32)

    rows = run(fake, state_file, log, 5 * 60, outbox_root=outbox)

    row = next(row for row in rows if row.get("type") == "waiting-message")
    assert row["alert"] == "sent"
    assert len(fake.sent) == 1


def test_q3484_control_expiry_notice_is_exactly_once_across_restart(tmp_path):
    fake, state, log = fixture(tmp_path)
    sol2 = member("dev-sol2", status="working", session="sol2", created=9)
    fake.members[sol2["name"]] = sol2
    outbox = tmp_path / "outbox"
    path = _ordinary_record(outbox, waiting_at=0.0, state="queued-busy", record_id="f" * 32)
    record = json.loads(path.read_text(encoding="utf-8"))
    record.update({"body": "Control: stop Q-3484", "text": "[team from dev-sol2] Control: stop Q-3484",
                   "control": True, "waiting_since": _iso(0.0), "queued_at": _iso(0.0)})
    path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")

    before = run(fake, state, log, 599.0, outbox_root=outbox)
    assert not any(row.get("type") in {"expired", "expiry-notice"} for row in before)
    assert not any("was not delivered" in text for _, text in fake.sent)
    fake.sent.clear()

    due = run(fake, state, log, 600.0, outbox_root=outbox)
    assert any(row.get("type") == "expired" for row in due)
    notice = next(row for row in due if row.get("type") == "expiry-notice")
    assert notice["alert"] == "sent"
    assert len(fake.sent) == 1
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["state"] == "expired"
    assert saved["expiry_notice"]["state"] == "sent"

    repeat = run(fake, state, log, 601.0, outbox_root=outbox)
    assert len(fake.sent) == 1
    assert next(row for row in repeat if row.get("type") == "expiry-notice")["alert"] == "already"

    restarted = FakeHost(list(fake.members.values()), fake.screens)
    rerun = run(restarted, state, log, 602.0, outbox_root=outbox)
    assert next(row for row in rerun if row.get("type") == "expiry-notice")["alert"] == "already"
    assert restarted.sent == []
