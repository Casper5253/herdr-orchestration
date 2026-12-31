from __future__ import annotations

import json

import pytest

from hx import host, team_watch


def _member(name, status="idle", address="t1", turn=7, kind="codex"):
    team, role = name.rsplit("-", 1)
    return host.Member(name=name, team=team, role=role, kind=kind,
                       status=status, cwd="C:\\repo", address=address,
                       session_id=f"session-{role}", session_reason="fixture", focused=None, turn=turn,
                       created_ms=1, pid=1001)


class FakeHost:
    def __init__(self):
        self.members = {"dev-astra": _member("dev-astra", "idle", "t-astra")}
        self.screen = ""

    def own(self):
        return _member("dev-lead", status="working", address="t23")

    def team(self, prefix):
        return {n: m for n, m in self.members.items() if m["team"] == prefix}

    def info(self, name):
        return self.members[name]

    def read(self, name, lines=200):
        return self.screen


class FakeController:
    def __init__(self):
        self.policy = {"lead_role": "lead", "context": {"lead_peer": "astra"}}
        self.decisions = []

    def decide(self, name):
        self.decisions.append(name)
        return {"disposition": "keep", "action": "keep"}


@pytest.fixture(autouse=True)
def isolated_incident_state(tmp_path, monkeypatch):
    monkeypatch.setattr(team_watch.notice_summary, "read", lambda *args, **kwargs: [])
    path = tmp_path / "team-incidents.json"
    monkeypatch.setattr(team_watch.team_stalls, "_incident_state_path", lambda: path)
    monkeypatch.setattr(team_watch.say, "notify", lambda target, text, **_: ("delivered", None))
    monkeypatch.setattr(team_watch.say, "retry_pending_for",
                        lambda detected, name: {"considered": 0, "delivered": 0})


def _watch(host, controller, steps):
    out = []
    t = [0.0]
    steps = iter(steps)

    def sleep(_):
        t[0] += 1
        try:
            next(steps)()
        except StopIteration:
            pass

    rc = team_watch.watch(
        "dev", interval=1.0, timeout=30, detected=host,
        controller=controller, emit=out.append, sleep=sleep, clock=lambda: t[0])
    return rc, [json.loads(line) for line in out]


def test_a_worker_going_idle_wakes_the_director():
    hc = FakeHost()
    hc.members["dev-codex"] = _member("dev-codex", "working", "t24")
    controller = FakeController()
    rc, events = _watch(hc, controller, [
        lambda: hc.members["dev-codex"].update(status="idle")])
    assert rc == 0
    (event,) = events
    assert event["to"] == "idle" and event["from"] == "working"
    assert event["address"] == "t24" and event["role"] == "codex" and event["turn"] == 7
    assert controller.decisions == ["dev-codex"]


def test_a_startup_idle_worker_never_counts_as_finished():
    hc = FakeHost()
    hc.members["dev-codex"] = _member("dev-codex", "idle", "t24")
    rc, events = _watch(hc, FakeController(), [lambda: None] * 5)
    assert rc == 0 and events == []


def test_a_heartbeat_does_not_fire():
    hc = FakeHost()
    hc.members["dev-codex"] = _member("dev-codex", "working", "t24")
    rc, events = _watch(hc, FakeController(), [lambda: None] * 5)
    assert rc == 0 and events == []


def test_blocked_and_exit_both_wake():
    hc = FakeHost()
    hc.members["dev-codex"] = _member("dev-codex", "working", "t24")
    rc, events = _watch(hc, FakeController(), [
        lambda: hc.members["dev-codex"].update(status="blocked")])
    assert events[0]["to"] == "blocked"

    hc = FakeHost()
    hc.members["dev-codex"] = _member("dev-codex", "working", "t24")
    rc, events = _watch(hc, FakeController(), [lambda: hc.members.pop("dev-codex")])
    assert events[0]["to"] == "exit" and events[0]["from"] == "working"


def test_a_new_worker_is_picked_up_mid_watch():
    hc = FakeHost()
    controller = FakeController()

    def spawn():
        hc.members["dev-opencode"] = _member("dev-opencode", "working", "t13")

    rc, events = _watch(hc, controller, [
        spawn,
        lambda: hc.members["dev-opencode"].update(status="done")])
    assert events[0]["name"] == "dev-opencode" and events[0]["to"] == "done"


def test_q1914_queued_addition_drains_when_no_compaction_is_needed(monkeypatch):
    """Replay of the 16 Dec lead-to-Astra queued-busy correction."""
    hc = FakeHost()
    hc.members["dev-astra"] = _member("dev-astra", "working", "t31")
    deliveries = []
    monkeypatch.setattr(
        team_watch.say, "retry_pending_for",
        lambda detected, name: deliveries.append(name) or {"delivered": 1})
    rc, events = _watch(hc, FakeController(), [
        lambda: hc.members["dev-astra"].update(status="idle")])
    assert rc == 0
    assert deliveries == ["dev-astra"]
    assert events[0]["delivery"] == {"delivered": 1}


def test_q1914_queued_addition_drains_when_the_watcher_starts_after_idle(monkeypatch):
    """The same queued correction must not depend on seeing the busy-to-idle edge."""
    hc = FakeHost()
    hc.members["dev-astra"] = _member("dev-astra", "idle", "t31")
    deliveries = []
    monkeypatch.setattr(
        team_watch.say, "retry_pending_for",
        lambda detected, name: deliveries.append(name) or {"considered": 0})
    rc, events = _watch(hc, FakeController(), [lambda: None] * 2)
    assert rc == 0
    assert events == []
    assert deliveries == ["dev-astra"]


def test_q1914_ready_event_drains_again_after_a_startup_scan(monkeypatch):
    """A startup drain must not suppress the next finished-work drain."""
    hc = FakeHost()
    hc.members["dev-astra"] = _member("dev-astra", "idle", "t31")
    deliveries = []
    monkeypatch.setattr(
        team_watch.say, "retry_pending_for",
        lambda detected, name: deliveries.append(name) or {"considered": 1})
    rc, events = _watch(hc, FakeController(), [
        lambda: hc.members["dev-astra"].update(status="working"),
        lambda: hc.members["dev-astra"].update(status="idle")])
    assert rc == 0
    assert deliveries == ["dev-astra", "dev-astra"]
    assert events[0]["delivery"] == {"considered": 1}


def test_decide_runs_once_for_a_deferred_idle():
    hc = FakeHost()
    hc.members["dev-codex"] = _member("dev-codex", "working", "t24")
    controller = FakeController()
    _watch(hc, controller, [lambda: hc.members["dev-codex"].update(status="idle")])
    assert controller.decisions == ["dev-codex"]


def test_the_lead_itself_is_not_watched():
    hc = FakeHost()
    hc.members["dev-lead"] = hc.own()
    hc.members["dev-lead"]["status"] = "working"
    rc, events = _watch(hc, FakeController(), [lambda: None] * 5)
    assert events == []


def test_the_lead_is_excluded_even_with_an_explicit_team():
    hc = FakeHost()
    hc.members["dev-lead"] = hc.own()
    hc.members["dev-lead"]["status"] = "working"
    controller = FakeController()
    rc, events = _watch(hc, controller, [
        lambda: hc.members["dev-lead"].update(status="idle"),
        lambda: None] * 2)
    assert events == [] and controller.decisions == []


def test_unknown_to_idle_at_the_same_turn_is_no_event():
    hc = FakeHost()
    hc.members["dev-codex"] = _member("dev-codex", "unknown", "t24")
    controller = FakeController()
    rc, events = _watch(hc, controller, [
        lambda: hc.members["dev-codex"].update(status="idle"),
        lambda: None] * 2)
    assert events == [] and controller.decisions == []


def test_a_turn_advance_between_scans_is_an_event():
    hc = FakeHost()
    hc.members["dev-codex"] = _member("dev-codex", "idle", "t24", turn=4)
    controller = FakeController()
    rc, events = _watch(hc, controller, [
        lambda: hc.members["dev-codex"].update(turn=5)])
    (event,) = events
    assert event["name"] == "dev-codex" and event["turn"] == 5
    assert controller.decisions == ["dev-codex"]


def test_a_task_starting_does_not_wake_the_director():
    hc = FakeHost()
    hc.members["dev-codex"] = _member("dev-codex", "idle", "t24", turn=4)
    controller = FakeController()
    rc, events = _watch(hc, controller, [
        lambda: hc.members["dev-codex"].update(status="working", turn=5),
        lambda: None] * 2)
    assert events == [] and controller.decisions == []


def test_unknown_keeps_the_working_baseline():
    hc = FakeHost()
    hc.members["dev-codex"] = _member("dev-codex", "working", "t24", turn=4)
    controller = FakeController()
    rc, events = _watch(hc, controller, [
        lambda: hc.members["dev-codex"].update(status="unknown"),
        lambda: hc.members["dev-codex"].update(status="idle")])
    (event,) = events
    assert event["from"] == "working" and event["to"] == "idle"


def test_main_wires_the_team_watch_command(monkeypatch, capsys):
    from hx.__main__ import main
    seen = {}
    monkeypatch.setattr(team_watch, "watch", lambda team, **kw: seen.update(team=team) or 0)
    assert main(["team", "watch", "--team", "dev", "--timeout", "5"]) == 0
    assert seen["team"] == "dev"




def test_blocked_command_is_read_from_the_last_screen_lines():
    lines = [" ✗ cd old && false"] + [f" working {index}" for index in range(20)]
    lines.append(" ✗ cd repo && npm test")
    assert team_watch.blocked_command("\n".join(lines)) == "cd repo && npm test"


def test_a_blocked_line_outside_the_tail_is_not_a_current_stop():
    lines = [" ✗ cd old && false"] + [f" working {index}" for index in range(20)]
    assert team_watch.blocked_command("\n".join(lines)) is None
    assert team_watch.blocked_command(" ✓ tests pass\n ✓ reported") is None


def test_a_devin_stop_on_a_blocked_command_notifies_the_director(monkeypatch):
    hc = FakeHost()
    hc.members["dev-devin"] = _member("dev-devin", "working", "t46", kind="devin")
    hc.screen = " working\n\n ✗ cd repo && npm test\n\n❭ Ask Devin to build features"
    monkeypatch.setattr(
        team_watch.say, "has_report_since_brief", lambda worker, lead: False)
    notices = []
    monkeypatch.setattr(
        team_watch.say, "notify",
        lambda target, text, **_: notices.append((target, text)) or ("delivered", None))
    rc, events = _watch(hc, FakeController(), [
        lambda: hc.members["dev-devin"].update(status="idle")])
    assert rc == 0
    assert events[-1]["notice"] == (
        "[hx] dev-devin stopped on a blocked command: cd repo && npm test")
    assert notices == [("dev-astra", events[-1]["notice"])]


def test_a_devin_stop_with_a_report_since_the_brief_is_only_a_finish_notice(monkeypatch):
    hc = FakeHost()
    hc.members["dev-devin"] = _member("dev-devin", "working", "t46", kind="devin")
    hc.screen = " ✗ cd repo && npm test"
    monkeypatch.setattr(
        team_watch.say, "has_report_since_brief", lambda worker, lead: True)
    notices = []
    monkeypatch.setattr(
        team_watch.say, "notify",
        lambda target, text, **_: notices.append((target, text)) or ("delivered", None))
    _watch(hc, FakeController(), [
        lambda: hc.members["dev-devin"].update(status="idle")])
    assert len(notices) == 1
    assert notices[0][0] == "dev-astra"
    assert "finished" in notices[0][1]
    assert "blocked command" not in notices[0][1]


def test_a_blocked_line_only_changes_the_notice_for_devin(monkeypatch):
    hc = FakeHost()
    hc.members["dev-codex"] = _member("dev-codex", "working", "t24")
    hc.screen = " ✗ cd repo && npm test"
    monkeypatch.setattr(
        team_watch.say, "has_report_since_brief", lambda worker, lead: False)
    notices = []
    monkeypatch.setattr(
        team_watch.say, "notify",
        lambda target, text, **_: notices.append((target, text)) or ("delivered", None))
    _watch(hc, FakeController(), [
        lambda: hc.members["dev-codex"].update(status="idle")])
    assert len(notices) == 1
    assert "finished" in notices[0][1]
    assert "blocked command" not in notices[0][1]

    hc = FakeHost()
    hc.members["dev-devin"] = _member("dev-devin", "working", "t46", kind="devin")
    hc.screen = " ✓ tests pass\n ✓ report sent"
    _watch(hc, FakeController(), [
        lambda: hc.members["dev-devin"].update(status="idle")])
    assert len(notices) == 2
    assert "finished" in notices[1][1]
    assert "blocked command" not in notices[1][1]


@pytest.mark.parametrize("terminal_outcome", ["uncertain", "accepted"])
def test_an_ambiguous_or_accepted_notice_is_never_retried(monkeypatch, terminal_outcome):
    hc = FakeHost()
    hc.members["dev-devin"] = _member("dev-devin", "working", "t46", kind="devin")
    hc.screen = " ✗ cd repo && npm test"
    monkeypatch.setattr(team_watch.say, "has_report_since_brief", lambda worker, lead: False)
    attempts = []

    def notify(target, text, *, expected_destination=None):
        attempts.append((target, text))
        return terminal_outcome, "receipt boundary"

    monkeypatch.setattr(team_watch.say, "notify", notify)
    rc, events = _watch(hc, FakeController(), [lambda: hc.members["dev-devin"].update(status="idle")])
    assert len(attempts) == 1
    assert rc == 1
    held = [event for event in events if event.get("type") == "notice-held"]
    assert held and held[0]["outcome"] == terminal_outcome


def test_a_notice_exception_is_held_as_uncertain_not_replayed(monkeypatch):
    hc = FakeHost()
    hc.members["dev-devin"] = _member("dev-devin", "working", "t46", kind="devin")
    hc.screen = " ✗ cd repo && npm test"
    monkeypatch.setattr(team_watch.say, "has_report_since_brief", lambda worker, lead: False)
    attempts = []

    def notify(target, text, *, expected_destination=None):
        attempts.append((target, text))
        raise RuntimeError("transport outcome unknown")

    monkeypatch.setattr(team_watch.say, "notify", notify)
    rc, events = _watch(hc, FakeController(), [lambda: hc.members["dev-devin"].update(status="idle")])
    assert len(attempts) == 1
    assert rc == 1
    held = [event for event in events if event.get("type") == "notice-held"]
    assert held and held[0]["outcome"] == "uncertain"
    assert "transport outcome unknown" in held[0]["reason"]


def test_a_positive_pending_notice_no_send_can_retry_until_delivered(monkeypatch):
    hc = FakeHost()
    source = _member("dev-devin", "working", "t46", kind="devin")
    source["created_ms"] = 44
    source["session_id"] = "ses-a"
    hc.members["dev-devin"] = source
    hc.screen = " ✗ cd repo && npm test"
    monkeypatch.setattr(team_watch.say, "has_report_since_brief", lambda worker, lead: False)
    outcomes = iter([("pending", "blocked"), ("delivered", None)])
    attempts = []

    def notify(target, text, *, expected_destination=None):
        attempts.append((target, text))
        return next(outcomes)

    monkeypatch.setattr(team_watch.say, "notify", notify)
    rc, events = _watch(hc, FakeController(), [lambda: hc.members["dev-devin"].update(status="idle")])
    assert rc == 0
    assert len(attempts) == 2
    assert sum(event.get("type") == "notice-pending" for event in events) == 1

def test_a_replaced_source_retires_a_pending_notice_without_resend(monkeypatch):
    hc = FakeHost()
    source = _member("dev-devin", "working", "t46", kind="devin")
    source["created_ms"] = 44
    source["session_id"] = "ses-a"
    hc.members["dev-devin"] = source
    hc.screen = " ✗ cd repo && npm test"
    monkeypatch.setattr(team_watch.say, "has_report_since_brief", lambda worker, lead: False)
    outcomes = iter([("pending", "blocked"), ("delivered", None)])
    attempts = []

    def notify(target, text, *, expected_destination=None):
        attempts.append((target, text))
        return next(outcomes)

    def replace_source():
        replacement = _member("dev-devin", "working", "t99", turn=8, kind="devin")
        replacement["created_ms"] = 99
        replacement["session_id"] = "ses-b"
        hc.members["dev-devin"] = replacement

    monkeypatch.setattr(team_watch.say, "notify", notify)
    rc, events = _watch(hc, FakeController(), [
        lambda: hc.members["dev-devin"].update(status="idle"),
        replace_source,
    ])
    assert len(attempts) == 1
    assert rc == 1
    stale = [event for event in events if event.get("type") == "notice-held"
             and event.get("outcome") == "stale-source"]
    assert stale


def test_a_newer_turn_on_the_same_address_retires_a_pending_notice(monkeypatch):
    hc = FakeHost()
    source = _member("dev-devin", "working", "t46", kind="devin")
    source["created_ms"] = 44
    source["session_id"] = "ses-a"
    hc.members["dev-devin"] = source
    hc.screen = " ✗ cd repo && npm test"
    monkeypatch.setattr(team_watch.say, "has_report_since_brief", lambda worker, lead: False)
    outcomes = iter([("pending", "blocked"), ("delivered", None)])
    attempts = []

    def notify(target, text, *, expected_destination=None):
        attempts.append((target, text))
        return next(outcomes)

    def advance_same_seat():
        newer = _member("dev-devin", "working", "t46", turn=8, kind="devin")
        newer["created_ms"] = 44
        newer["session_id"] = "ses-a"
        hc.members["dev-devin"] = newer

    monkeypatch.setattr(team_watch.say, "notify", notify)
    rc, events = _watch(hc, FakeController(), [
        lambda: hc.members["dev-devin"].update(status="idle"),
        advance_same_seat,
    ])
    assert len(attempts) == 1
    assert rc == 1
    stale = [event for event in events if event.get("type") == "notice-held"
             and event.get("outcome") == "stale-source"]
    assert stale

def test_a_same_poll_source_replacement_blocks_the_first_notice_send(monkeypatch):
    hc = FakeHost()
    source = _member("dev-devin", "working", "t46", kind="devin")
    source["created_ms"] = 44
    source["session_id"] = "ses-a"
    hc.members["dev-devin"] = source
    hc.screen = " ✗ cd repo && npm test"
    monkeypatch.setattr(team_watch.say, "has_report_since_brief", lambda worker, lead: False)
    attempts = []
    monkeypatch.setattr(
        team_watch.say, "notify",
        lambda target, text: attempts.append((target, text)) or ("delivered", None))

    class ReplacingController(FakeController):
        def decide(self, name):
            replacement = _member("dev-devin", "working", "t99", turn=8, kind="devin")
            replacement["created_ms"] = 99
            replacement["session_id"] = "ses-b"
            hc.members["dev-devin"] = replacement
            return super().decide(name)

    rc, events = _watch(hc, ReplacingController(), [
        lambda: hc.members["dev-devin"].update(status="idle")])
    assert attempts == []
    assert rc == 1
    stale = [event for event in events if event.get("type") == "notice-held"
             and event.get("outcome") == "stale-source"]
    assert stale


def test_a_source_lookup_failure_blocks_the_first_notice_send_without_closing(monkeypatch):
    hc = FakeHost()
    source = _member("dev-devin", "working", "t46", kind="devin")
    source["created_ms"] = 44
    source["session_id"] = "ses-a"
    hc.members["dev-devin"] = source
    hc.screen = " ✗ cd repo && npm test"
    monkeypatch.setattr(team_watch.say, "has_report_since_brief", lambda worker, lead: False)
    attempts = []
    monkeypatch.setattr(
        team_watch.say, "notify",
        lambda target, text: attempts.append((target, text)) or ("delivered", None))

    def unreadable(name):
        raise RuntimeError("host lookup unavailable")

    hc.info = unreadable
    rc, events = _watch(hc, FakeController(), [
        lambda: hc.members["dev-devin"].update(status="idle")])
    assert attempts == []
    assert rc == 1
    assert not [event for event in events if event.get("type") == "notice-held"]

def test_an_idle_replacement_is_a_new_baseline_not_old_work_completing():
    hc = FakeHost()
    old = _member("dev-codex", "working", "t46", turn=7)
    old["created_ms"] = 44
    old["session_id"] = "ses-old"
    hc.members["dev-codex"] = old
    replacement = _member("dev-codex", "idle", "t99", turn=1)
    replacement["created_ms"] = 99
    replacement["session_id"] = "ses-new"
    decisions = []

    class RecordingController(FakeController):
        def decide(self, name):
            member = hc.members[name]
            decisions.append((name, member["address"], member["turn"], member["created_ms"]))
            return super().decide(name)

    def replace_with_idle_seat():
        hc.members["dev-codex"] = replacement

    rc, events = _watch(hc, RecordingController(), [
        replace_with_idle_seat,
        lambda: replacement.update(status="working", turn=8),
        lambda: replacement.update(status="idle", turn=9),
    ])
    assert rc == 0
    assert len(events) == 1
    assert events[0]["address"] == "t99"
    assert events[0]["turn"] == 9
    assert decisions == [("dev-codex", "t99", 9, 99)]
