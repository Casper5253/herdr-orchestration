"""Q-2052: reset-unknown admission clears only on positive readiness proof."""

import datetime as dt
import json
from pathlib import Path

import pytest

from hx import context, host, ledger, say, usage


POLICY = {
    "team_prefix": "dev-",
    "lead_role": "lead",
    "say": {"work_ttl_seconds": 86400},
    "context": {
        "pressure_threshold": .75,
        "compact_wait_seconds": 0,
        "verification_timeout_seconds": 0,
        "reset_grace_min": 10,
    },
}


def _member(name, role=None, kind="opencode", status="idle", address="t13",
            session_id="ses-old", turn=4):
    team = name.rsplit("-", 1)[0]
    return host.Member(
        name=name, team=team, role=role or name.rsplit("-", 1)[-1], kind=kind,
        status=status, cwd="C:\\repo", address=address,
        session_id=session_id, session_reason="synthetic verified binding",
        focused=None, turn=turn)


EMPTY_COMPOSER = {
    "codex": "› \n\n  gpt-5.2-codex high · 91% context left",
    "opencode": "┃  \nBuild · opencode",
}
STAGED_COMPOSER = "┃ draft still waiting\nBuild · opencode"


class FakeHc:
    def __init__(self):
        self.members = {
            "dev-codex": _member("dev-codex", kind="codex", address="t9", session_id="ses-sender"),
            "dev-opencode": _member("dev-opencode"),
        }
        self.sent = []
        self.slashes = []
        self.opencode_screen = EMPTY_COMPOSER["opencode"]
        self.opencode_complete = True
        self.opencode_how = "screen"
        self.accept_slashes = True

    def own(self):
        return self.members["dev-codex"]

    def team(self, prefix):
        return {m["name"]: m for m in self.members.values() if m["name"].startswith(prefix)}

    def info(self, name):
        return self.members[name]

    def send_checked(self, name, text, **_):
        self.sent.append((name, text))
        self.members[name]["turn"] += 1
        return host.SendResult(started=True, status="idle", turn=4, ended=False, reason=None)

    def send_slash(self, member, command):
        self.slashes.append((member["name"], command))
        return self.accept_slashes

    def read(self, name, lines=200):
        if name == "dev-opencode":
            return host.ReadText(self.opencode_screen, complete=self.opencode_complete,
                                 how=self.opencode_how)
        return EMPTY_COMPOSER.get(self.members[name]["kind"], "idle\n")

    def press(self, member, *keys):
        return True


@pytest.fixture
def led(tmp_path, monkeypatch):
    monkeypatch.setenv("HX_PROJECT_ROOT", str(tmp_path))
    monkeypatch.setenv("HX_LEDGER_PATH", str(tmp_path / ".hx" / "ledger.json"))
    monkeypatch.setenv("HX_LOCK_PATH", str(tmp_path / ".hx" / "ledger.lock"))
    monkeypatch.setenv("HX_LEASES_PATH", str(tmp_path / "leases.json"))
    monkeypatch.setenv("HX_LEASES_LOCK_PATH", str(tmp_path / "leases.lock"))
    monkeypatch.setenv("HX_CONTEXT_RESETS_PATH", str(tmp_path / "resets.json"))
    return ledger.Ledger(
        repo_root=tmp_path,
        ledger_path=tmp_path / ".hx" / "ledger.json",
        lock_path=tmp_path / ".hx" / "ledger.lock",
        leases_path=tmp_path / "leases.json",
    )


@pytest.fixture
def fake(monkeypatch, led):
    hc = FakeHc()
    monkeypatch.setattr(host, "detect", lambda: hc)
    monkeypatch.setattr(say, "_under_pressure", lambda name: False)
    monkeypatch.setattr(say, "_denied_line_for", lambda destination: "")
    monkeypatch.setattr(usage, "load_policy", lambda: POLICY)
    return hc


@pytest.fixture
def controller(led):
    return context.Controller(led, POLICY)


def sessions(led):
    return json.loads(led.leases_path.read_text(encoding="utf-8"))["sessions"]


def run_unverified_reset(controller, fake):
    with pytest.raises(RuntimeError, match="outcome unknown|did not accept"):
        controller.reset("dev-opencode")
    hold = sessions(controller.ledger)["reset:dev-opencode"]
    assert hold["state"] == "reset-unknown"
    assert hold["session_id"] == "ses-old"
    if fake.accept_slashes:
        recorded = json.loads(controller.resets_path.read_text(encoding="utf-8"))["dev-opencode"]
        assert recorded["session_id"] == "ses-old"
    return hold


def test_recorded_reset_empty_ready_pane_clears_real_admission(fake, controller):
    run_unverified_reset(controller, fake)

    assert say.say("opencode", "new work after reset") == 0

    assert "reset:dev-opencode" not in sessions(controller.ledger)
    assert [name for name, _ in fake.sent] == ["dev-opencode"]
    assert fake.slashes == [("dev-opencode", "/new")], "admission must never replay the reset"


def test_positive_replacement_session_on_t92_clears_real_admission(fake, controller, led):
    stamp = context._now().isoformat()
    led.mutate_leases(lambda leases: leases.setdefault("sessions", {}).__setitem__(
        "reset:dev-opencode", {"agent": "dev-opencode", "state": "reset-unknown",
                               "reset_of": "dev-opencode", "session_id": "ses-old",
                               "requested_at": stamp}))
    fake.members["dev-opencode"]["address"] = "t92"
    fake.members["dev-opencode"]["session_id"] = "ses-replacement"

    assert say.say("opencode", "new work for replacement") == 0

    assert "reset:dev-opencode" not in sessions(led)
    assert [name for name, _ in fake.sent] == ["dev-opencode"]
    assert fake.slashes == []


def test_manually_recorded_reset_empty_ready_pane_clears_real_admission(fake, controller, led):
    stamp = context._now().isoformat()
    led.mutate_leases(lambda leases: leases.setdefault("sessions", {}).__setitem__(
        "reset:dev-opencode", {"agent": "dev-opencode", "state": "reset-unknown",
                               "reset_of": "dev-opencode", "session_id": "ses-old",
                               "requested_at": stamp}))
    context.write_reset(controller.resets_path, "dev-opencode", "ses-old")

    assert say.say("opencode", "new work after recorded reset") == 0

    assert "reset:dev-opencode" not in sessions(led)
    assert [name for name, _ in fake.sent] == ["dev-opencode"]


def test_unrecorded_reset_empty_pane_stays_held(fake, controller):
    fake.accept_slashes = False
    run_unverified_reset(controller, fake)

    assert say.say("opencode", "must not enter yet") == 1

    assert "reset:dev-opencode" in sessions(controller.ledger)
    assert fake.sent == []


def test_staged_or_busy_pane_stays_held_even_after_recorded_reset(fake, controller):
    run_unverified_reset(controller, fake)
    fake.opencode_screen = STAGED_COMPOSER

    assert say.say("opencode", "must not overwrite staged input") == 1
    assert "reset:dev-opencode" in sessions(controller.ledger)
    assert fake.sent == []

    fake.opencode_screen = EMPTY_COMPOSER["opencode"]
    fake.members["dev-opencode"]["status"] = "working"
    assert say.say("opencode", "must not race active work") == 0  # queued for idle, never typed
    assert "reset:dev-opencode" in sessions(controller.ledger)
    assert fake.sent == []
    assert fake.slashes == [("dev-opencode", "/new")]



def test_missing_or_changed_session_identity_stays_held(fake, controller):
    run_unverified_reset(controller, fake)
    fake.members["dev-opencode"]["session_id"] = None

    assert say.say("opencode", "must wait for a proven session") == 1

    assert "reset:dev-opencode" in sessions(controller.ledger)
    assert fake.sent == []


def test_changed_reset_lease_is_not_cleared_by_stale_proof(fake, controller, monkeypatch):
    run_unverified_reset(controller, fake)

    def changed_during_proof(agent):
        def change(leases):
            leases["sessions"]["reset:dev-opencode"]["requested_at"] = "changed-by-concurrent-claim"
        controller.ledger.mutate_leases(change)
        return True

    monkeypatch.setattr(context, "_reset_recovery_ready_pane", changed_during_proof)

    assert say.say("opencode", "must not use stale lease proof") == 1

    hold = sessions(controller.ledger)["reset:dev-opencode"]
    assert hold["requested_at"] == "changed-by-concurrent-claim"
    assert fake.sent == []



def test_recover_uses_the_same_bounded_reset_readiness_proof(fake, controller):
    run_unverified_reset(controller, fake)

    out = controller.recover("dev-opencode")

    assert out["action"] == "recovered"
    assert "reset:dev-opencode" not in sessions(controller.ledger)
    assert fake.sent == []
    assert fake.slashes == [("dev-opencode", "/new")]



def test_older_reset_record_does_not_authorize_newer_failed_reset(fake, controller):
    context.write_reset(controller.resets_path, "dev-opencode", "ses-old",
                        now=context._now() - dt.timedelta(seconds=5))
    fake.accept_slashes = False
    run_unverified_reset(controller, fake)

    assert say.say("opencode", "must not trust an older reset record") == 1

    assert "reset:dev-opencode" in sessions(controller.ledger)
    assert fake.sent == []


def test_incomplete_recent_unwrapped_idle_placeholder_does_not_clear(fake, controller):
    run_unverified_reset(controller, fake)
    fake.opencode_screen = '┃  Ask anything… "try"\nBuild · opencode'
    fake.opencode_complete = False
    fake.opencode_how = "recent-unwrapped"

    assert say.say("opencode", "must not trust an incomplete idle read") == 1

    assert "reset:dev-opencode" in sessions(controller.ledger)
    assert fake.sent == []



@pytest.mark.parametrize("change", [
    {"session_id": "ses-race"},
    {"turn": 5},
    {"status": "working"},
])
def test_rechecked_session_turn_or_status_change_stays_held(fake, controller, monkeypatch, change):
    run_unverified_reset(controller, fake)

    def raced(name):
        current = dict(fake.members[name])
        current.update(change)
        return current

    monkeypatch.setattr(context, "agent_info", raced)

    assert say.say("opencode", "must not use stale readiness proof") == 1

    assert "reset:dev-opencode" in sessions(controller.ledger)
    assert fake.sent == []



def test_acceptance_from_before_current_reset_request_stays_held(fake, controller):
    run_unverified_reset(controller, fake)
    stale_acceptance = context._now() - dt.timedelta(seconds=5)

    def older_success(leases):
        hold = leases["sessions"]["reset:dev-opencode"]
        hold["requested_at"] = context._now().isoformat()
        hold["accepted_at"] = stale_acceptance.isoformat()

    controller.ledger.mutate_leases(older_success)

    assert say.say("opencode", "must not trust acceptance from an older reset") == 1

    assert "reset:dev-opencode" in sessions(controller.ledger)
    assert fake.sent == []


def test_missing_request_and_acceptance_cannot_use_older_reset_record(fake, controller):
    context.write_reset(controller.resets_path, "dev-opencode", "ses-old",
                        now=context._now() - dt.timedelta(seconds=5))
    fake.accept_slashes = False
    run_unverified_reset(controller, fake)

    def strip_timestamps(leases):
        hold = leases["sessions"]["reset:dev-opencode"]
        hold.pop("requested_at", None)
        hold.pop("accepted_at", None)

    controller.ledger.mutate_leases(strip_timestamps)

    assert say.say("opencode", "must not trust untied reset evidence") == 1

    assert "reset:dev-opencode" in sessions(controller.ledger)
    assert fake.sent == []


@pytest.mark.parametrize("bad_acceptance", [None, "not-a-timestamp"])
def test_missing_or_malformed_acceptance_alone_cannot_clear(fake, controller, bad_acceptance):
    run_unverified_reset(controller, fake)
    controller.resets_path.write_text("{}", encoding="utf-8")

    def break_acceptance(leases):
        hold = leases["sessions"]["reset:dev-opencode"]
        if bad_acceptance is None:
            hold.pop("accepted_at", None)
        else:
            hold["accepted_at"] = bad_acceptance

    controller.ledger.mutate_leases(break_acceptance)

    assert say.say("opencode", "must not trust malformed token acceptance") == 1

    assert "reset:dev-opencode" in sessions(controller.ledger)
    assert fake.sent == []


def test_valid_accepted_token_can_bind_same_session_proof_without_request_timestamp(fake, controller):
    run_unverified_reset(controller, fake)
    controller.resets_path.write_text("{}", encoding="utf-8")

    def strip_request(leases):
        leases["sessions"]["reset:dev-opencode"].pop("requested_at", None)

    controller.ledger.mutate_leases(strip_request)

    assert say.say("opencode", "token-bound accepted reset may clear") == 0

    assert "reset:dev-opencode" not in sessions(controller.ledger)
    assert [name for name, _ in fake.sent] == ["dev-opencode"]


@pytest.mark.parametrize("bad_token", [None, "", "not-a-token"])
def test_missing_or_malformed_accepted_token_cannot_clear(fake, controller, bad_token):
    run_unverified_reset(controller, fake)
    controller.resets_path.write_text("{}", encoding="utf-8")

    def break_token(leases):
        hold = leases["sessions"]["reset:dev-opencode"]
        if bad_token is None:
            hold.pop("token", None)
        else:
            hold["token"] = bad_token

    controller.ledger.mutate_leases(break_token)

    assert say.say("opencode", "must not trust malformed token binding") == 1

    assert "reset:dev-opencode" in sessions(controller.ledger)
    assert fake.sent == []


def test_orphan_acceptance_timestamp_cannot_bind_older_reset_record(fake, controller):
    prior = context._now() - dt.timedelta(seconds=5)
    context.write_reset(controller.resets_path, "dev-opencode", "ses-old", now=prior)
    fake.accept_slashes = False
    run_unverified_reset(controller, fake)

    def corrupt(leases):
        hold = leases["sessions"]["reset:dev-opencode"]
        hold.pop("requested_at", None)
        hold.pop("token", None)
        hold["accepted_at"] = prior.isoformat()
        hold["command_accepted"] = False

    controller.ledger.mutate_leases(corrupt)
    assert say.say("opencode", "must refuse orphan acceptance timestamp") == 1
    assert "reset:dev-opencode" in sessions(controller.ledger)
    assert fake.sent == []


@pytest.mark.parametrize("bad_accepted", ["false", 1])
def test_non_boolean_command_acceptance_cannot_clear(fake, controller, bad_accepted):
    run_unverified_reset(controller, fake)
    controller.resets_path.write_text("{}", encoding="utf-8")

    def corrupt(leases):
        hold = leases["sessions"]["reset:dev-opencode"]
        hold["command_accepted"] = bad_accepted

    controller.ledger.mutate_leases(corrupt)
    assert say.say("opencode", "must refuse non-boolean acceptance") == 1
    assert "reset:dev-opencode" in sessions(controller.ledger)
    assert fake.sent == []
