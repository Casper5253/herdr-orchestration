from __future__ import annotations

import json

import pytest

from hx import host, team_stalls, team_watch


POLICY = {
    "lead_role": "lead",
    "team_prefix": "dev-",
    "stall_minutes": 30,
    "seat_name_compound_roles": ["sol-orch"],
    "context": {"lead_peer": "astra"},
}


def member(name: str, status: str = "working", *, kind: str = "codex",
           address: str | None = None, session: str | None = None,
           created: int = 100, turn: int = 1) -> host.Member:
    team, role = host._split_name(name, policy=POLICY)
    return host.Member(
        name=name, team=team, role=role, kind=kind, status=status,
        cwd="C:\\repo", address=address or f"t-{role}",
        session_id=session or f"session-{role}", session_reason="fixture",
        focused=None, turn=turn, created_ms=created, pid=1000 + created,
    )


class FakeHost:
    def __init__(self, members):
        self.members = {item["name"]: item for item in members}
        self.owner = self.members.get(
            "dev-lead", member("dev-lead", address="t-lead", session="session-lead"))
        self.screens = {}
        self.sent = []
        self.reads = []
        self.send_queues = {}

    def own(self):
        return self.owner

    def team(self, prefix):
        if prefix.endswith("-"):
            return {name: item for name, item in self.members.items()
                    if name.startswith(prefix)}
        return {name: item for name, item in self.members.items()
                if item["team"] == prefix}

    def all_members(self):
        return list(self.members.values())

    def info(self, name):
        return self.members[name]

    def read(self, name, lines=200):
        self.reads.append(name)
        return self.screens.get(name, "")

    def send_checked(self, name, text, **_kwargs):
        self.sent.append((name, text))
        queue = self.send_queues.get(name)
        if queue:
            return queue.pop(0)
        return {"started": True, "status": "working", "turn": 1,
                "ended": False, "reason": None}


class FakeController:
    def __init__(self):
        self.policy = POLICY
        self.decisions = []

    def decide(self, name):
        self.decisions.append(name)
        return {"disposition": "keep", "action": "keep"}


@pytest.fixture(autouse=True)
def no_worker_pending_replay(monkeypatch):
    monkeypatch.setattr(
        team_watch.say, "retry_pending_for",
        lambda detected, name: {"considered": 0, "delivered": 0})


def watch_once(fake, controller, steps, *, wall, incident_path, timeout=0.1):
    out = []
    monotonic = [0.0]
    steps = iter(steps)

    def sleep(_):
        monotonic[0] += 1
        try:
            next(steps)()
        except StopIteration:
            pass

    rc = team_watch.watch(
        "dev", interval=1.0, timeout=timeout, detected=fake,
        controller=controller, emit=out.append, sleep=sleep,
        clock=lambda: monotonic[0], wall_clock=lambda: wall[0],
        incident_state_path=incident_path)
    return rc, [json.loads(line) for line in out]


def capture_notify(monkeypatch, outcomes=None):
    calls = []
    outcomes = outcomes or {}

    def notify(target, text, *, expected_destination=None):
        calls.append((target, text))
        outcome = outcomes.get(target, ("delivered", None))
        if isinstance(outcome, list):
            return outcome.pop(0) if outcome else ("delivered", None)
        return outcome

    monkeypatch.setattr(team_watch.say, "notify", notify)
    return calls


def incidents(path):
    return json.loads(path.read_text(encoding="utf-8"))["incidents"]


def test_finish_idle_wakes_the_director_not_the_chief(monkeypatch, tmp_path):
    worker = member("dev-codex", turn=7)
    fake = FakeHost([
        member("dev-lead"),
        member("dev-astra", status="idle"),
        worker,
    ])
    incident_path = tmp_path / "team-incidents.json"
    calls = capture_notify(monkeypatch)

    rc, _events = watch_once(fake, FakeController(), [
        lambda: worker.update(status="idle")], wall=[0.0],
        incident_path=incident_path, timeout=5)

    assert rc == 0
    assert [target for target, _text in calls] == ["dev-astra"]
    assert "finished" in calls[0][1] or "idle" in calls[0][1]
    (incident,) = incidents(incident_path).values()
    assert incident["notices"]["director"]["state"] == "delivered"
    assert incident["notices"]["chief"]["state"] == "unsent"


def test_the_canonical_coordinator_role_policy_controls_the_recipient(monkeypatch, tmp_path):
    policy = {**POLICY, "coordinator": {"role": "sol-orch"}}
    worker = member("dev-codex", turn=7)
    fake = FakeHost([
        member("dev-lead"),
        member("dev-astra", status="idle"),
        member("dev-sol-orch", status="idle"),
        worker,
    ])
    incident_path = tmp_path / "team-incidents.json"
    calls = capture_notify(monkeypatch)
    controller = FakeController()
    controller.policy = policy

    rc, _events = watch_once(fake, controller, [
        lambda: worker.update(status="idle")], wall=[0.0],
        incident_path=incident_path, timeout=5)

    assert rc == 0
    assert [target for target, _text in calls] == ["dev-sol-orch"]


def test_pre_relabel_canonical_director_pends_then_post_relabel_delivery(monkeypatch, tmp_path):
    policy = {**POLICY, "coordinator": {"role": "sol-orch"}}
    worker = member("dev-codex", turn=7)
    legacy = member("dev-astra", status="idle", address="t11j")
    fake = FakeHost([
        member("dev-lead"),
        legacy,
        worker,
    ])
    incident_path = tmp_path / "team-incidents.json"
    calls = capture_notify(monkeypatch)
    controller = FakeController()
    controller.policy = policy

    rc, _events = watch_once(fake, controller, [
        lambda: worker.update(status="idle")], wall=[0.0],
        incident_path=incident_path, timeout=5)

    assert rc == 1
    assert calls == []
    (incident,) = incidents(incident_path).values()
    assert incident["notices"]["director"]["state"] == "pending"
    assert incident["notices"]["director"]["reason"] == "recipient-unverified"

    relabeled = fake.members.pop("dev-astra")
    relabeled.update(name="dev-sol-orch", role="sol-orch")
    fake.members["dev-sol-orch"] = relabeled
    watch_once(fake, controller, [lambda: None], wall=[1.0],
               incident_path=incident_path)

    assert [target for target, _text in calls] == ["dev-sol-orch"]
    (incident,) = incidents(incident_path).values()
    assert incident["notices"]["director"]["state"] == "delivered"
    assert incident["notices"]["director"]["target"] == "dev-sol-orch"


def test_finish_escalates_once_at_the_first_poll_after_fifteen_minutes(monkeypatch, tmp_path):
    worker = member("dev-codex", turn=7)
    fake = FakeHost([
        member("dev-lead"),
        member("dev-astra", status="idle"),
        worker,
    ])
    incident_path = tmp_path / "team-incidents.json"
    calls = capture_notify(monkeypatch)
    wall = [0.0]
    watch_once(fake, FakeController(), [
        lambda: worker.update(status="idle")], wall=wall,
        incident_path=incident_path, timeout=5)
    assert [target for target, _text in calls] == ["dev-astra"]

    wall[0] = 14 * 60 + 59
    watch_once(fake, FakeController(), [lambda: None], wall=wall,
               incident_path=incident_path)
    assert [target for target, _text in calls] == ["dev-astra"]

    wall[0] = 15 * 60
    watch_once(fake, FakeController(), [lambda: None], wall=wall,
               incident_path=incident_path)
    assert [target for target, _text in calls] == ["dev-astra", "dev-lead"]

    wall[0] = 16 * 60
    watch_once(fake, FakeController(), [lambda: None], wall=wall,
               incident_path=incident_path)
    assert [target for target, _text in calls] == ["dev-astra", "dev-lead"]


def test_a_resolved_finish_incident_never_escalates(monkeypatch, tmp_path):
    worker = member("dev-codex", turn=7)
    fake = FakeHost([
        member("dev-lead"),
        member("dev-astra", status="idle"),
        worker,
    ])
    incident_path = tmp_path / "team-incidents.json"
    calls = capture_notify(monkeypatch)
    wall = [0.0]
    watch_once(fake, FakeController(), [
        lambda: worker.update(status="idle")], wall=wall,
        incident_path=incident_path, timeout=5)

    worker.update(status="working", turn=8)
    wall[0] = 20 * 60
    watch_once(fake, FakeController(), [lambda: None], wall=wall,
               incident_path=incident_path)

    assert [target for target, _text in calls] == ["dev-astra"]
    (incident,) = incidents(incident_path).values()
    assert incident["resolved_at"] is not None


def test_a_blocked_message_goes_to_the_director_and_uncertain_is_not_replayed(monkeypatch, tmp_path):
    worker = member("dev-devin", kind="devin", turn=7)
    fake = FakeHost([
        member("dev-lead"),
        member("dev-astra", status="idle"),
        worker,
    ])
    fake.screens["dev-devin"] = " working\n\n ✗ cd repo && npm test\n\n❭ Ask Devin"
    monkeypatch.setattr(team_watch.say, "has_report_since_brief", lambda worker, lead: False)
    calls = capture_notify(monkeypatch, {
        "dev-astra": [("uncertain", "receipt boundary")],
        "dev-lead": [("delivered", None)],
    })
    incident_path = tmp_path / "team-incidents.json"
    wall = [0.0]
    watch_once(fake, FakeController(), [
        lambda: worker.update(status="idle")], wall=wall,
        incident_path=incident_path, timeout=5)
    assert [target for target, _text in calls] == ["dev-astra"]

    wall[0] = 5 * 60
    watch_once(fake, FakeController(), [lambda: None], wall=wall,
               incident_path=incident_path)
    assert [target for target, _text in calls] == ["dev-astra"]

    wall[0] = 15 * 60
    watch_once(fake, FakeController(), [lambda: None], wall=wall,
               incident_path=incident_path)
    assert [target for target, _text in calls] == ["dev-astra", "dev-lead"]

    wall[0] = 20 * 60
    watch_once(fake, FakeController(), [lambda: None], wall=wall,
               incident_path=incident_path)
    assert [target for target, _text in calls] == ["dev-astra", "dev-lead"]


def test_a_positive_pending_director_notice_can_retry_until_delivered(monkeypatch, tmp_path):
    worker = member("dev-codex", turn=7)
    fake = FakeHost([
        member("dev-lead"),
        member("dev-astra", status="idle"),
        worker,
    ])
    calls = capture_notify(monkeypatch, {
        "dev-astra": [("pending", "receiver blocked"), ("delivered", None)],
    })
    incident_path = tmp_path / "team-incidents.json"
    wall = [0.0]

    watch_once(fake, FakeController(), [
        lambda: worker.update(status="idle"), lambda: None], wall=wall,
        incident_path=incident_path, timeout=5)

    assert [target for target, _text in calls] == ["dev-astra", "dev-astra"]
    watch_once(fake, FakeController(), [lambda: None], wall=wall,
               incident_path=incident_path)
    assert [target for target, _text in calls] == ["dev-astra", "dev-astra"]


@pytest.mark.parametrize("problem", ["missing", "foreign", "wrong-role"])
def test_a_missing_or_wrong_director_fails_closed_without_cross_team_send(monkeypatch, tmp_path, problem):
    worker = member("dev-codex", turn=7)
    seats = [member("dev-lead"), worker]
    if problem == "missing":
        pass
    elif problem == "foreign":
        foreign = member("other-astra", status="idle")
        seats.append(foreign)
    else:
        wrong = member("dev-astra", status="idle")
        wrong["role"] = "sol-orch"
        seats.append(wrong)
    fake = FakeHost(seats)
    incident_path = tmp_path / "team-incidents.json"
    calls = capture_notify(monkeypatch)

    watch_once(fake, FakeController(), [
        lambda: worker.update(status="idle")], wall=[0.0],
        incident_path=incident_path, timeout=5)

    assert calls == []
    (incident,) = incidents(incident_path).values()
    assert incident["notices"]["director"]["state"] == "pending"
    assert "unverified" in incident["notices"]["director"]["reason"]


def test_a_missing_chief_fails_closed_at_escalation(monkeypatch, tmp_path):
    worker = member("dev-codex", turn=7)
    fake = FakeHost([
        member("dev-astra", status="idle"),
        worker,
    ])
    incident_path = tmp_path / "team-incidents.json"
    calls = capture_notify(monkeypatch)
    wall = [0.0]
    watch_once(fake, FakeController(), [
        lambda: worker.update(status="idle")], wall=wall,
        incident_path=incident_path, timeout=5)
    assert [target for target, _text in calls] == ["dev-astra"]

    wall[0] = 15 * 60
    watch_once(fake, FakeController(), [lambda: None], wall=wall,
               incident_path=incident_path)

    assert [target for target, _text in calls] == ["dev-astra"]
    (incident,) = incidents(incident_path).values()
    assert incident["notices"]["chief"]["state"] == "pending"
    assert "unverified" in incident["notices"]["chief"]["reason"]


def stall_fixture(tmp_path):
    worker = member("dev-devin")
    fake = FakeHost([
        member("dev-lead"),
        member("dev-astra", status="idle"),
        worker,
    ])
    fake.screens["dev-devin"] = "⠋ Typing 131m 38s\n> work"
    state = tmp_path / "state" / "team-stalls.json"
    log = tmp_path / "state" / "stalls.log"
    incident_path = tmp_path / "state" / "team-incidents.json"
    return fake, state, log, incident_path


def run_stalls(fake, state, log, incident_path, now):
    return team_stalls.check(
        fake, team="dev", policy=POLICY, now=now, state_path=state,
        log_path=log, incident_state_path=incident_path)


def test_a_stall_alerts_the_director_then_escalates_once(tmp_path):
    fake, state, log, incident_path = stall_fixture(tmp_path)
    run_stalls(fake, state, log, incident_path, 0)
    assert fake.sent == []

    rows = run_stalls(fake, state, log, incident_path, 30 * 60)
    assert next(row for row in rows if row["name"] == "dev-devin")["alert"] == "sent"
    assert [target for target, _text in fake.sent] == ["dev-astra"]

    run_stalls(fake, state, log, incident_path, 44 * 60 + 59)
    assert [target for target, _text in fake.sent] == ["dev-astra"]

    run_stalls(fake, state, log, incident_path, 45 * 60)
    assert [target for target, _text in fake.sent] == ["dev-astra", "dev-lead"]

    run_stalls(fake, state, log, incident_path, 46 * 60)
    assert [target for target, _text in fake.sent] == ["dev-astra", "dev-lead"]


def test_a_resolved_stall_never_escalates(tmp_path):
    fake, state, log, incident_path = stall_fixture(tmp_path)
    run_stalls(fake, state, log, incident_path, 0)
    run_stalls(fake, state, log, incident_path, 30 * 60)
    assert [target for target, _text in fake.sent] == ["dev-astra"]

    fake.screens["dev-devin"] += "\nnew output"
    run_stalls(fake, state, log, incident_path, 45 * 60)

    assert [target for target, _text in fake.sent] == ["dev-astra"]


def test_an_uncertain_stall_director_alert_is_not_replayed(tmp_path):
    fake, state, log, incident_path = stall_fixture(tmp_path)
    fake.send_queues["dev-astra"] = [
        {"started": None, "status": "unknown", "turn": None,
         "ended": False, "reason": "timeout"},
    ]
    run_stalls(fake, state, log, incident_path, 0)
    run_stalls(fake, state, log, incident_path, 30 * 60)
    assert [target for target, _text in fake.sent] == ["dev-astra"]

    run_stalls(fake, state, log, incident_path, 31 * 60)
    assert [target for target, _text in fake.sent] == ["dev-astra"]

    run_stalls(fake, state, log, incident_path, 45 * 60)
    assert [target for target, _text in fake.sent] == ["dev-astra", "dev-lead"]


def test_a_positive_pending_stall_alert_can_retry_without_duplicating_delivery(tmp_path):
    fake, state, log, incident_path = stall_fixture(tmp_path)
    fake.send_queues["dev-astra"] = [
        {"started": False, "status": "blocked", "turn": None,
         "ended": False, "reason": "blocked"},
        {"started": True, "status": "working", "turn": 2,
         "ended": False, "reason": None},
    ]
    run_stalls(fake, state, log, incident_path, 0)
    run_stalls(fake, state, log, incident_path, 30 * 60)
    run_stalls(fake, state, log, incident_path, 31 * 60)
    assert [target for target, _text in fake.sent] == ["dev-astra", "dev-astra"]

    run_stalls(fake, state, log, incident_path, 32 * 60)
    assert [target for target, _text in fake.sent] == ["dev-astra", "dev-astra"]


class SwappedSeat(FakeHost):
    """The director's name moves to another terminal just before the send."""

    def __init__(self, members, replacement):
        super().__init__(members)
        self.replacement = replacement
        self.commands = []

    def _member_named(self, name):
        return self.replacement

    def _send_address(self, name):
        return self.replacement["address"]

    def _run(self, *args, **_kwargs):
        self.commands.append(args)
        raise OSError("no transport in tests")

    send_checked = host.HcHost.send_checked


def notify_during_swap(monkeypatch, replacement):
    target = member("dev-sol-orch", "done")
    fake = SwappedSeat([member("dev-lead", address="t-lead"), target], replacement)
    monkeypatch.setattr(team_watch.say.host, "detect", lambda: fake)
    monkeypatch.setattr(team_watch.say, "_admit_delivery", lambda *a, **k: (True, ""))
    monkeypatch.setattr(team_watch.say, "_release_delivery", lambda *a, **k: None)
    monkeypatch.setattr(team_watch.say, "resolve", lambda *a, **k: ("dev-sol-orch", target))
    monkeypatch.setattr(team_watch.say, "_host_member", lambda *a, **k: target)
    return fake, team_watch._notify_watch_target(fake, target, "a worker stopped")


def test_notice_never_reaches_the_seat_that_took_over_the_name(monkeypatch):
    other = member("dev-sol-orch", "done", address="t-other", session="other", created=200)
    fake, (outcome, reason) = notify_during_swap(monkeypatch, other)
    assert fake.commands == []
    assert outcome == "pending"
    assert "receiver changed" in reason


def test_notice_still_goes_to_the_same_seat(monkeypatch):
    fake, _ = notify_during_swap(monkeypatch, member("dev-sol-orch", "done"))
    assert [command[:2] for command in fake.commands] == [("send", "t-sol-orch")]
