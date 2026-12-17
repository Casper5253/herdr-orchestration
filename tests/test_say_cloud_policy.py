from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from hx import boundary, devin, host, say


SESSION = "cloud-session-01"
FINGERPRINT = hashlib.sha256(SESSION.encode("utf-8")).hexdigest()
DEVIN_IDLE = "❭ Guide Devin while it works\n" + "─" * 20 + "\nSWE-2 High · accept edits"
CLOUD_LINE = devin.cloud_pane_denied_line()


def _policy() -> dict:
    return {
        "team_prefix": "dev-",
        "lead_role": "lead",
        "team_v1": {
            "sol1": {"kind": "codex", "cloud": "cloud1"},
            "cloud1": {"kind": "devin", "slot": "DEVIN-CLOUD-02", "parent": "sol1"},
            "sol2": {"kind": "codex", "cloud": "cloud2"},
            "cloud2": {"kind": "devin", "slot": "DEVIN-CLOUD-01", "parent": "sol2"},
            "opencode": {"kind": "opencode"},
        },
        "context": {"pressure_threshold": 0.75},
        "devin": {"enabled": True, "promo": {"ends_at": "2999-01-01T00:00:00Z"}},
        "say": {},
    }


def _member(name: str, role: str | None = None, kind: str = "codex", status: str = "idle",
            address: str = "t1", **extra) -> host.Member:
    team = name.rsplit("-", 1)[0]
    member = host.Member(
        name=name, team=team, role=role or name.rsplit("-", 1)[-1], kind=kind, status=status,
        cwd="C:\\repo", address=address, session_id=None, session_reason=None,
        focused=None, turn=4)
    member.update(extra)
    return member


def _cloud_member(name="dev-cloud2", role="cloud2", address="t84", **extra) -> host.Member:
    return _member(
        name, role=role, kind=devin.PROVIDER, address=address,
        process_mode="cloud", devin_resume_fingerprint=FINGERPRINT, **extra)


class CloudHc(host.HcHost):

    def __init__(self, members: dict[str, host.Member], details: dict[str, dict]):
        super().__init__("t80")
        self.members = members
        self.details = details
        self.sent: list[tuple[str, str, dict]] = []
        self.read_screen = DEVIN_IDLE
        self.cloud_screen = "Cloud \N{MIDDLE DOT} Free"

    def own(self) -> host.Member | None:
        return self.members["dev-sol2"]

    def all_members(self) -> list[host.Member]:
        return list(self.members.values())

    def team(self, prefix: str) -> dict[str, host.Member]:
        return {name: member for name, member in self.members.items() if name.startswith(prefix)}

    def info(self, name: str) -> host.Member:
        return self.members[name]

    def _detail(self, terminal: str) -> dict:
        return self.details[terminal]

    def read(self, name: str, lines: int = 200) -> str:
        return self.read_screen

    def read_address(self, terminal: str, lines: int) -> str:
        return self.cloud_screen

    def send(self, name: str, text: str) -> int:
        return 0

    def send_checked(self, name: str, text: str, **kwargs) -> host.SendResult:
        member = self.members[name]
        sent_turn = member.get("turn") or 0
        member["turn"] = sent_turn + 1
        self.sent.append((name, text, kwargs))
        return host.SendResult(
            started=True, status=member["status"], turn=sent_turn, ended=False, reason=None)

    def press(self, member, *keys: str) -> bool:
        return True


def _details() -> dict[str, dict]:
    return {
        "t84": {
            "state": "live",
            "parent": "t80",
            "foreground": {"argv": ["devin", "--cloud", "-r", SESSION]},
        },
        "t83": {
            "state": "live",
            "parent": "t79",
            "foreground": {"argv": ["devin", "--cloud", "-r", "cloud-session-02"]},
        },
    }


def _members() -> dict[str, host.Member]:
    return {
        "dev-sol1": _member("dev-sol1", role="sol1", address="t79"),
        "dev-cloud1": _cloud_member("dev-cloud1", "cloud1", "t83"),
        "dev-sol2": _member("dev-sol2", role="sol2", address="t80"),
        "dev-cloud2": _cloud_member(),
        "dev-devin": _member("dev-devin", role="devin", kind=devin.PROVIDER, address="t46",
                             process_mode="local", devin_resume_fingerprint=None),
        "dev-opencode": _member("dev-opencode", role="opencode", kind="opencode", address="t13"),
    }


def _registry(path: Path, **overrides) -> None:
    slot = {
        "slot": "DEVIN-CLOUD-01",
        "session_id": SESSION,
        "billing_mode": "Free",
        "status": "attached",
        "holder_terminal": "t84",
        "holder_name": "dev-cloud2",
    }
    slot.update(overrides)
    path.write_text(json.dumps({"slots": [slot]}), encoding="utf-8")


@pytest.fixture
def cloud_host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    policy = _policy()
    registry = tmp_path / "devin-cloud-workers.json"
    _registry(registry)
    state: dict[str, CloudHc] = {}
    monkeypatch.setenv("HX_DEVIN_CLOUD_WORKERS", str(registry))
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(host, "detect", lambda: state["host"])
    monkeypatch.setattr(say, "_policy", lambda: policy)
    monkeypatch.setattr(say.seat_memory, "record", lambda *args: {"free_gb": 3.0})
    monkeypatch.setattr(say, "_under_pressure", lambda name: False)
    state["host"] = CloudHc(_members(), _details())
    return SimpleNamespace(host=state["host"], registry=registry, policy=policy)


def _denied(text: str) -> str:
    assert "Denied for you" in text
    return text.split("Denied for you", 1)[1]


def test_cloud_section_carves_out_only_the_private_branch_workflow():
    commands, other = boundary.cloud_deny_lists()
    for allowed in ("git clone", "git fetch", "git checkout", "git switch", "git commit"):
        assert allowed not in commands
    assert "git push" not in commands
    for denied in (
        "git push origin main", "git checkout main", "git switch main",
        "git checkout -f", "git commit --amend", "git reset", "git rebase",
        "git filter-branch", "git filter-repo", "gh", "npm publish", "curl", "wget", "ssh",
    ):
        assert denied in commands
    assert any(".env" in rule for rule in other)
    assert any(".ssh" in rule for rule in other)
    pane_commands, _ = boundary.devin_deny_lists("pane")
    worker_commands, _ = boundary.devin_deny_lists("worker")
    for command in ("git clone", "git fetch", "git checkout", "git switch", "git commit", "git push"):
        assert command in pane_commands
        assert command in worker_commands


def test_verified_attached_free_cloud_pane_gets_cloud_prompt_policy(cloud_host):
    detected = cloud_host.host
    assert say.say("cloud2", "New brief: do the scoped cloud check") == 0
    assert len(detected.sent) == 1
    name, text, _ = detected.sent[0]
    assert name == "dev-cloud2"
    assert CLOUD_LINE and CLOUD_LINE in text
    assert "Private cloud/<item>-<slug> task branch" in text
    assert "Allowed: `git clone`, `git fetch`, `git checkout`, `git switch`, `git add`, `git commit`, `git push origin cloud/`." in text
    denied = _denied(text)
    for allowed in ("`git clone`", "`git fetch`", "`git checkout`", "`git switch`", "`git commit`"):
        assert allowed not in denied
    for denied_rule in (
        "`git push origin main`", "`git checkout main`", "`git switch main`",
        "`git checkout -f`", "`git commit --amend`", "`git reset`", "`git rebase`",
        "`git filter-branch`", "`gh`", "`npm publish`", "`curl`", "`ssh`",
    ):
        assert denied_rule in denied
    assert "Also denied:" in denied


@pytest.mark.parametrize("flags", [{"control": True}, {"force": True}])
def test_cloud_prompt_policy_is_used_on_control_escalation(cloud_host, flags):
    detected = cloud_host.host
    assert say.say("cloud2", "Control: continue the scoped cloud check", **flags) == 0
    assert len(detected.sent) == 1
    assert CLOUD_LINE in detected.sent[0][1]


def test_cloud_prompt_policy_is_used_on_retry(cloud_host):
    detected = cloud_host.host
    busy = (Path(__file__).parent / "fixtures" / "q1858-devin-busy.txt").read_text(encoding="utf-8")
    detected.read_screen = busy
    detected.members["dev-cloud2"]["status"] = "working"
    assert say.say("cloud2", "New brief: queued cloud check") == 0
    assert detected.sent == []
    detected.read_screen = DEVIN_IDLE
    detected.members["dev-cloud2"]["status"] = "idle"
    counts = say.retry_pending_for(detected, "dev-cloud2")
    assert counts["delivered"] == 1
    assert len(detected.sent) == 1
    assert CLOUD_LINE in detected.sent[0][1]


def test_local_devin_pane_keeps_the_laptop_deny_line(cloud_host):
    detected = cloud_host.host
    assert say.say("devin", "New brief: local pane work") == 0
    name, text, _ = detected.sent[0]
    assert name == "dev-devin"
    denied = _denied(text)
    for command in ("`git clone`", "`git fetch`", "`git checkout`", "`git switch`", "`git commit`", "`git push`"):
        assert command in denied
    assert "Private cloud/<item>-<slug>" not in text


def test_unmatched_attachment_keeps_the_local_policy(cloud_host):
    _registry(cloud_host.registry, holder_terminal="t-other", holder_name="dev-sol2")
    detected = cloud_host.host
    assert say.say("cloud2", "New brief: unmatched pane check") == 0
    name, text, _ = detected.sent[0]
    assert name == "dev-cloud2"
    denied = _denied(text)
    for command in ("`git clone`", "`git fetch`", "`git checkout`", "`git switch`", "`git commit`"):
        assert command in denied
    assert "Private cloud/<item>-<slug>" not in text


def test_forged_cloud_role_on_a_local_devin_process_keeps_the_local_policy(cloud_host):
    detected = cloud_host.host
    detected.members["dev-cloud2"]["process_mode"] = "local"
    detected.members["dev-cloud2"]["devin_resume_fingerprint"] = None
    assert say.say("cloud2", "New brief: forged role check") == 0
    name, text, _ = detected.sent[0]
    assert name == "dev-cloud2"
    denied = _denied(text)
    assert "`git clone`" in denied and "`git commit`" in denied
    assert "Private cloud/<item>-<slug>" not in text


def test_forged_cloud_role_on_another_provider_is_refused(cloud_host):
    detected = cloud_host.host
    detected.members["dev-cloud2"] = _member(
        "dev-cloud2", role="cloud2", kind="opencode", address="t84")
    assert say.say("cloud2", "New brief: forged provider check") == 1
    assert detected.sent == []
