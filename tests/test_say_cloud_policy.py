from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from hx import boundary, devin, host, say, say_intent, say_routing
from screen_helpers import screen_text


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
            "opencode1": {"kind": "opencode", "pod": "1", "parent": "sol1"},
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
        process_mode="cloud", devin_resume_fingerprint=FINGERPRINT, created_ms=1234, **extra)


class CloudHc(host.HcHost):

    def __init__(self, members: dict[str, host.Member], details: dict[str, dict]):
        super().__init__("t80")
        self.members = members
        self.details = details
        self.sent: list[tuple[str, str, dict]] = []
        self.pressed: list[tuple[str, tuple[str, ...]]] = []
        self.read_screen = DEVIN_IDLE
        self.cloud_screen = "Cloud \N{MIDDLE DOT} Free"
        self.read_complete = True
        self.cloud_complete = True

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

    def read(self, name: str, lines: int = 200) -> host.ReadText:
        return screen_text(self.read_screen, self.read_complete)

    def read_address(self, terminal: str, lines: int) -> host.ReadText:
        return screen_text(self.cloud_screen, self.cloud_complete)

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
        self.pressed.append((str(member.get("name") if isinstance(member, dict) else member), keys))
        return True


def _details() -> dict[str, dict]:
    return {
        "t84": {
            "state": "live",
            "address": "t84",
            "created_ms": 1234,
            "labels": {"team": "dev", "role": "cloud2"},
            "parent": "t80",
            "foreground": {"argv": ["devin", "--cloud", "-r", SESSION]},
        },
        "t83": {
            "state": "live",
            "address": "t83",
            "created_ms": 1234,
            "labels": {"team": "dev", "role": "cloud1"},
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
        "dev-opencode1": _member("dev-opencode1", role="opencode1", kind="opencode", address="t13"),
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
    monkeypatch.setenv("HX_PROJECT_ROOT", str(tmp_path))
    monkeypatch.setattr(host, "detect", lambda: state["host"])
    monkeypatch.setattr(say_routing, "_policy", lambda: policy)
    monkeypatch.setattr(say.seat_memory, "record", lambda *args: {"free_gb": 3.0})
    monkeypatch.setattr(say, "_under_pressure", lambda name: False)
    local_state = tmp_path / "state" / "dev-devin"
    local_state.mkdir(parents=True, exist_ok=True)
    shutil.copy(devin.pane_config_template(), local_state / "config.json")
    state["host"] = CloudHc(_members(), _details())
    return SimpleNamespace(host=state["host"], registry=registry, policy=policy)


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


def _denied(text: str) -> str:
    assert "Denied for you" in text
    return text.split("Denied for you", 1)[1]


def test_verified_attached_free_cloud_pane_gets_no_repeated_message_policy(cloud_host, monkeypatch):
    detected = cloud_host.host
    text = say._prompt_policy_line(detected, detected.members["dev-cloud2"], cloud_host.policy, detected.members)
    assert text == ""
    _published_brief_git(monkeypatch)
    assert say.say("cloud2", _Q2089_POINTER) == 0
    assert len(detected.sent) == 1
    assert CLOUD_LINE not in detected.sent[0][1]
    assert "Private cloud/<item>-<slug> task branch" not in detected.sent[0][1]


@pytest.mark.parametrize("complete", [False, None])
def test_incomplete_empty_cloud_screen_is_not_successful_composer_proof(cloud_host, monkeypatch, complete):
    detected = cloud_host.host
    _published_brief_git(monkeypatch)
    detected.read_screen = host.ReadText(DEVIN_IDLE, complete=complete, how="screen")

    assert say.say("cloud2", _Q2089_POINTER) == 1
    assert detected.sent == []
    assert detected.pressed == []


@pytest.mark.parametrize("body", [
    "New brief: do the scoped cloud check",
    "New task: do the scoped cloud check",
    "Follow up: do the scoped cloud check",
    "A short ordinary prompt for the current cloud task.",
    "Control: continue Q-2090",
])
def test_cloud_work_without_a_published_brief_is_refused(cloud_host, body):
    assert say.say("cloud2", body) == 1
    assert cloud_host.host.sent == []


@pytest.mark.parametrize("flags", [{"control": True}, {"force": True}])
def test_cloud_short_control_escalation_retains_boundary_without_long_paste(cloud_host, monkeypatch, flags):
    detected = cloud_host.host
    _published_brief_git(monkeypatch)
    assert say.say("cloud2", _Q2089_POINTER) == 0
    detected.members["dev-cloud2"]["status"] = "working"
    assert say.say("cloud2", "Control: continue Q-2090", **flags) == 0
    assert len(detected.sent) == 2
    text = detected.sent[-1][1]
    assert "Control: continue Q-2090" in text
    assert boundary.cloud_summary() in text
    assert "current task" in text and "full cloud boundary policy" in text
    assert CLOUD_LINE not in text and len(text) <= 1000


def test_q2503_q2510_replay_pod_opencode_skips_claim_check_but_keeps_cloud_policy(cloud_host, monkeypatch):
    detected = cloud_host.host
    cloud_host.policy["team_v1"]["opencode2"] = {
        "kind": devin.PROVIDER, "pod": "2", "parent": "sol2", "slot": "DEVIN-CLOUD-SYNTHETIC",
    }
    target = _cloud_member("dev-opencode2", "opencode2", "t85")
    detected.members["dev-opencode2"] = target
    sender = detected.members["dev-sol2"]
    body = "A short follow-up for the current pod builder task."
    path = say._write_outbox(
        say._sender_key(sender), sender["name"], target["name"], body, body,
        session_id=target.get("session_id"))
    say._write_state(path, "queued-busy")
    monkeypatch.setattr(say.team_structure, "cloud_pane_problem", lambda *args: None)
    monkeypatch.setattr(say, "_cloud_prompt_policy_applies", lambda *args: True)

    outcome, note, _delivery = say._deliver(
        detected, sender, "opencode2", body, path, retry=True,
        roster=detected.members, ram={"free_gb": 4.0})

    assert outcome == "failed"
    assert "cloud work requires a published brief carrying the cloud policy" in str(note)
    assert "flying" not in str(note).casefold()
    assert "claim" not in str(note).casefold()
    assert detected.sent == []


def test_cloud_published_pointer_and_policy_are_rechecked_on_retry(cloud_host, monkeypatch):
    calls = _published_brief_git(monkeypatch)
    detected = cloud_host.host
    busy = (Path(__file__).parent / "fixtures" / "q1858-devin-busy.txt").read_text(encoding="utf-8")
    detected.read_screen = busy
    detected.members["dev-cloud2"]["status"] = "working"
    assert say.say("cloud2", _Q2089_POINTER) == 0
    assert detected.sent == []
    detected.read_screen = DEVIN_IDLE
    detected.members["dev-cloud2"]["status"] = "idle"
    counts = say.retry_pending_for(detected, "dev-cloud2")
    assert counts["delivered"] == 1
    assert len(detected.sent) == 1
    assert len(detected.sent[0][1]) <= 280 and CLOUD_LINE not in detected.sent[0][1]
    assert len([call for call in calls if call != ["git", "remote"]]) == 8


def test_local_devin_pane_gets_the_laptop_rules_pointer(cloud_host):
    detected = cloud_host.host
    assert say.say("devin", "New brief: local pane work") == 0
    name, text, _ = detected.sent[0]
    assert name == "dev-devin"
    assert devin.PANE_RULES_FILE in text
    prefix = "[team from dev-sol2] New brief: local pane work"
    assert text.startswith(prefix)
    assert len(text[len(prefix):].strip()) < 300
    assert "Denied for you" not in text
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

_Q2089_SHA = "a" * 40
_Q2089_REF = "refs/heads/cloud/brief-q2090"
_Q2089_PATH = "cloud-briefs/Q-2090.md"
_Q2089_REPO = "https://github.com/Casper5253/herdr-orchestration.git"
_Q2089_POINTER = (f"Cloud brief Q-2090: `git fetch {_Q2089_REPO} {_Q2089_REF}` then "
                  f"`git show {_Q2089_SHA}:{_Q2089_PATH}`. Read and follow full brief/policy.")


def _published_brief_git(monkeypatch, *, tip=_Q2089_SHA, policy=True, root=None, repo=_Q2089_REPO,
                         owner="sol2", environment=True):
    from hx import cloud_env, spawn

    calls = []

    def run(argv, **kwargs):
        calls.append(argv)
        if argv == ["git", "rev-parse", "--show-toplevel"] and root is not None:
            return SimpleNamespace(returncode=0, stdout=str(root) + "\n", stderr="")
        if root is not None:
            assert Path(kwargs["cwd"]).resolve() == root.resolve()
        if argv in (["git", "ls-tree", "HEAD", "--", cloud_env.LOCK_PATH],
                    ["git", "ls-tree", _Q2089_SHA, "--", cloud_env.LOCK_PATH]):
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        if argv == ["git", "remote"]:
            return SimpleNamespace(returncode=0, stdout="origin\n", stderr="")
        if argv == ["git", "remote", "get-url", "origin"]:
            return SimpleNamespace(returncode=0, stdout=repo + "\n", stderr="")
        if argv == ["git", "ls-remote", "--exit-code", "origin", _Q2089_REF]:
            return SimpleNamespace(returncode=0, stdout=f"{tip}\t{_Q2089_REF}\n", stderr="")
        if argv == ["git", "show", f"{_Q2089_SHA}:{_Q2089_PATH}"]:
            text = f"Jotarium: Q-2090\nSynthetic scoped brief.\nReport: {owner}\n"
            if policy:
                if environment:
                    text = text.rstrip() + cloud_env.section(None, "Q-2090") + "\n"
                text += "\n## Cloud policy\n" + CLOUD_LINE + "\n"
            return SimpleNamespace(returncode=0, stdout=text, stderr="")
        raise AssertionError(f"unexpected git command {argv}")

    monkeypatch.setattr(spawn, "run", run)
    monkeypatch.setattr(say_intent, "_jotarium_status", lambda *_: "in_progress")
    return calls


@pytest.mark.parametrize("body,flags", [
    ("A synthetic long task. " * 100, {}),
    ("\n".join("synthetic line" for _ in range(10)), {}),
    ("A synthetic long task. " * 100, {"force": True}),
    ("A synthetic long task. " * 100, {"control": True}),
])
def test_q2089_long_cloud_paste_refused_before_transport(cloud_host, capsys, body, flags):
    assert say.say("cloud2", body, **flags) == 1
    assert cloud_host.host.sent == []
    assert "hx cloud worker send" in capsys.readouterr().out


def test_q2089_published_pointer_is_short_and_preserves_remote_brief(cloud_host, monkeypatch):
    calls = _published_brief_git(monkeypatch)
    assert say.say("cloud2", _Q2089_POINTER) == 0
    assert len(cloud_host.host.sent) == 1
    name, text, _ = cloud_host.host.sent[0]
    assert name == "dev-cloud2" and _Q2089_POINTER in text
    assert len(text) <= 280 and CLOUD_LINE not in text
    assert calls == [["git", "remote"], ["git", "remote", "get-url", "origin"],
                     ["git", "remote"], ["git", "ls-remote", "--exit-code", "origin", _Q2089_REF],
                     ["git", "show", f"{_Q2089_SHA}:{_Q2089_PATH}"],
                     ["git", "ls-tree", _Q2089_SHA, "--", "requirements-test.txt"]]


@pytest.mark.parametrize("tip,policy", [("b" * 40, True), (_Q2089_SHA, False)])
def test_q2089_unverified_published_pointer_refused(cloud_host, monkeypatch, tip, policy):
    _published_brief_git(monkeypatch, tip=tip, policy=policy)
    assert say.say("cloud2", _Q2089_POINTER) == 1
    assert cloud_host.host.sent == []


def test_q2089_queued_pointer_rechecks_published_tip(cloud_host, monkeypatch):
    _published_brief_git(monkeypatch)
    detected = cloud_host.host
    detected.read_screen = (Path(__file__).parent / "fixtures" / "q1858-devin-busy.txt").read_text(encoding="utf-8")
    detected.members["dev-cloud2"]["status"] = "working"
    assert say.say("cloud2", _Q2089_POINTER) == 0
    assert detected.sent == []
    _published_brief_git(monkeypatch, tip="b" * 40)
    detected.read_screen = DEVIN_IDLE
    detected.members["dev-cloud2"]["status"] = "idle"
    say.retry_pending_for(detected, "dev-cloud2")
    assert detected.sent == []


def test_q2137_legacy_published_dispatch_and_queued_replay_refuse_environment_missing(cloud_host, monkeypatch):
    detected = cloud_host.host
    _published_brief_git(monkeypatch, environment=False)
    assert say.say("cloud2", _Q2089_POINTER) == 1
    assert detected.sent == []
    _published_brief_git(monkeypatch)
    detected.read_screen = (Path(__file__).parent / "fixtures" / "q1858-devin-busy.txt").read_text(encoding="utf-8")
    detected.members["dev-cloud2"]["status"] = "working"
    assert say.say("cloud2", _Q2089_POINTER) == 0
    _published_brief_git(monkeypatch, environment=False)
    detected.read_screen = DEVIN_IDLE
    detected.members["dev-cloud2"]["status"] = "idle"
    say.retry_pending_for(detected, "dev-cloud2")
    assert detected.sent == []


def test_q2137_bound_pause_remains_available_without_revalidating_legacy_brief(cloud_host, monkeypatch):
    _published_brief_git(monkeypatch)
    detected = cloud_host.host
    assert say.say("cloud2", _Q2089_POINTER) == 0
    detected.members["dev-cloud2"]["status"] = "working"
    calls = _published_brief_git(monkeypatch, environment=False)
    assert say.say("cloud2", "Control: pause Q-2090", control=True) == 0
    assert len(detected.sent) == 2
    assert calls == []


def test_q2089_short_cloud_follow_up_requires_a_published_brief(cloud_host):
    assert say.say("cloud2", "A short follow-up for the current cloud task.") == 1
    assert cloud_host.host.sent == []


def test_q2089_published_pointer_wrong_attachment_refuses(cloud_host, monkeypatch):
    _published_brief_git(monkeypatch)
    _registry(cloud_host.registry, holder_terminal="t-other", holder_name="dev-sol2")
    assert say.say("cloud2", _Q2089_POINTER) == 1
    assert cloud_host.host.sent == []


def test_q2089_cli_prepare_then_published_send(cloud_host, monkeypatch, tmp_path, capsys):
    from hx import usage
    from hx.__main__ import main

    _published_brief_git(monkeypatch, root=tmp_path)
    cloud_host.policy["devin"]["cloud"] = {"enabled": True}
    monkeypatch.setattr(usage, "load_policy", lambda: cloud_host.policy)
    cloud_host.host.members["dev-cloud2"]["cwd"] = str(tmp_path / "different-repo")
    monkeypatch.chdir(tmp_path)
    source = tmp_path / "source.md"
    source.write_text("Jotarium: Q-2090\nSynthetic scoped brief.\nReport: sol2\n", encoding="utf-8")
    args = ["cloud", "worker", "send", "DEVIN-CLOUD-01", "--task-id", "Q-2090", "--prompt-file"]
    assert main(args + [str(source), "--prepare"]) == 0
    prepared = tmp_path / _Q2089_PATH
    assert prepared.read_text(encoding="utf-8").endswith(CLOUD_LINE + "\n")
    assert cloud_host.host.sent == []
    assert main(args + [str(source), "--prepare"]) == 0
    assert main(args + [str(prepared), "--published-ref", _Q2089_REF]) == 0
    assert len(cloud_host.host.sent) == 1
    assert _Q2089_POINTER in cloud_host.host.sent[0][1]
    assert len(cloud_host.host.sent[0][1]) <= 280
    assert str(tmp_path) not in cloud_host.host.sent[0][1]
    prepared.write_text("different local content", encoding="utf-8")
    assert main(args + [str(prepared), "--published-ref", _Q2089_REF]) == 1
    assert "differs from the published commit" in capsys.readouterr().err
    assert len(cloud_host.host.sent) == 1


def test_q2089_published_pointer_wrong_pod_refuses(cloud_host, monkeypatch):
    _published_brief_git(monkeypatch)
    monkeypatch.setattr(cloud_host.host, "own", lambda: cloud_host.host.members["dev-sol1"])
    assert say.say("cloud2", _Q2089_POINTER) == 1
    assert cloud_host.host.sent == []


def test_q2089_published_pointer_wrong_task_refuses(cloud_host, monkeypatch):
    _published_brief_git(monkeypatch)
    assert say.say("cloud2", _Q2089_POINTER, task="Q-1234") == 1
    assert cloud_host.host.sent == []


def test_q2089_queued_pointer_for_closed_task_is_expired(cloud_host, monkeypatch):
    _published_brief_git(monkeypatch)
    detected = cloud_host.host
    detected.read_screen = (Path(__file__).parent / "fixtures" / "q1858-devin-busy.txt").read_text(encoding="utf-8")
    detected.members["dev-cloud2"]["status"] = "working"
    assert say.say("cloud2", _Q2089_POINTER) == 0
    assert detected.sent == []
    monkeypatch.setattr(say_intent, "_jotarium_status", lambda *_: "done")
    detected.read_screen = DEVIN_IDLE
    detected.members["dev-cloud2"]["status"] = "idle"
    say.retry_pending_for(detected, "dev-cloud2")
    assert detected.sent == []
    records = say._all_records("dev__sol2")
    assert any(record.get("task_id") == "Q-2090" and record.get("state") == "expired" for record in records)


def test_q2089_wrong_remote_refuses_even_when_branch_matches(cloud_host, monkeypatch):
    _published_brief_git(monkeypatch, repo="https://github.com/Casper5253/other-repo.git")
    assert say.say("cloud2", _Q2089_POINTER) == 1
    assert cloud_host.host.sent == []


def test_q2089_queued_cli_pointer_keeps_selected_repository(cloud_host, monkeypatch, tmp_path):
    from hx import usage
    from hx.__main__ import main

    _published_brief_git(monkeypatch, root=tmp_path)
    cloud_host.policy["devin"]["cloud"] = {"enabled": True}
    monkeypatch.setattr(usage, "load_policy", lambda: cloud_host.policy)
    detected = cloud_host.host
    detected.members["dev-cloud2"]["cwd"] = str(tmp_path / "different-repo")
    source = tmp_path / "source.md"
    source.write_text("Jotarium: Q-2090\nSynthetic scoped brief.\nReport: sol2\n", encoding="utf-8")
    args = ["cloud", "worker", "send", "DEVIN-CLOUD-01", "--task-id", "Q-2090", "--prompt-file"]
    assert main(args + [str(source), "--prepare"]) == 0
    detected.read_screen = (Path(__file__).parent / "fixtures" / "q1858-devin-busy.txt").read_text(encoding="utf-8")
    detected.members["dev-cloud2"]["status"] = "working"
    assert main(args + [str(tmp_path / _Q2089_PATH), "--published-ref", _Q2089_REF]) == 0
    assert detected.sent == []
    detected.members["dev-cloud2"]["cwd"] = str(tmp_path / "another-repo")
    detected.members["dev-cloud2"]["status"] = "idle"
    detected.read_screen = DEVIN_IDLE
    assert say.retry_pending_for(detected, "dev-cloud2")["delivered"] == 1
    assert len(detected.sent) == 1
    assert _Q2089_POINTER in detected.sent[0][1]


def test_q2089_published_pointer_wrong_report_owner_refuses(cloud_host, monkeypatch):
    _published_brief_git(monkeypatch, owner="sol1")
    assert say.say("cloud2", _Q2089_POINTER) == 1
    assert cloud_host.host.sent == []


@pytest.mark.parametrize("flags", [{"control": True}, {"force": True}])
@pytest.mark.parametrize("body", ["New task Q-999991: start an unrelated synthetic assignment. Report: sol1", "Control: continue Q-2090"])
def test_q2089_compact_control_without_current_task_refuses(cloud_host, body, flags):
    assert say.say("cloud2", body, **flags) == 1
    assert cloud_host.host.sent == []


@pytest.mark.parametrize("change", [{"turn": 9}, {"created_ms": 9999}])
def test_q2089_compact_control_rejects_replaced_turn_or_binding(cloud_host, monkeypatch, change):
    _published_brief_git(monkeypatch)
    detected = cloud_host.host
    assert say.say("cloud2", _Q2089_POINTER) == 0
    detected.members["dev-cloud2"].update(status="working", **change)
    assert say.say("cloud2", "Control: continue Q-2090", control=True) == 1
    assert len(detected.sent) == 1


def test_q2089_compact_control_rechecks_after_pending_and_force(cloud_host, monkeypatch):
    from hx.__main__ import main

    _published_brief_git(monkeypatch)
    detected = cloud_host.host
    assert say.say("cloud2", _Q2089_POINTER) == 0
    detected.members["dev-cloud2"]["status"] = "working"
    detected.read_screen = DEVIN_IDLE.replace("Guide Devin while it works", "Creator draft")
    assert say.say("cloud2", "Control: continue Q-2090", control=True) == 1
    record = next(record for _, record, state in say.records_for("dev__sol2")
                  if record["body"] == "Control: continue Q-2090" and state == "pending")
    detected.read_screen = DEVIN_IDLE
    detected.members["dev-cloud2"]["turn"] += 1
    assert main(["say", "--pending", record["id"], "--force"]) == 1
    assert len(detected.sent) == 1


def test_q2089_compact_control_rechecks_after_admission(cloud_host, monkeypatch):
    _published_brief_git(monkeypatch)
    detected = cloud_host.host
    assert say.say("cloud2", _Q2089_POINTER) == 0
    detected.members["dev-cloud2"]["status"] = "working"
    admit = say._admit_delivery
    def raced(*args, **kwargs):
        result = admit(*args, **kwargs)
        detected.members["dev-cloud2"]["turn"] += 1
        return result
    monkeypatch.setattr(say, "_admit_delivery", raced)
    assert say.say("cloud2", "Control: continue Q-2090", control=True) == 1
    assert len(detected.sent) == 1


def test_q2089_compact_control_wrong_task_refuses_after_published_brief(cloud_host, monkeypatch):
    _published_brief_git(monkeypatch)
    detected = cloud_host.host
    assert say.say("cloud2", _Q2089_POINTER) == 0
    detected.members["dev-cloud2"]["status"] = "working"
    assert say.say("cloud2", "Control: continue Q-999991", control=True) == 1
    assert len(detected.sent) == 1


@pytest.mark.parametrize("flags", [[], ["--force"]])
def test_q2089_held_control_cannot_rebind_to_replacement_same_task(cloud_host, monkeypatch, flags):
    from hx.__main__ import main

    _published_brief_git(monkeypatch)
    detected = cloud_host.host
    member = detected.members["dev-cloud2"]
    assert say.say("cloud2", _Q2089_POINTER) == 0
    member["status"] = "working"
    detected.read_screen = DEVIN_IDLE.replace("Guide Devin while it works", "Creator draft")
    assert say.say("cloud2", "Control: stop Q-2090", control=True) == 1
    old = next(record for _, record, state in say.records_for("dev__sol2") if state == "pending")
    held_turn = member["turn"]
    original = next(record for record in say._all_records("dev__sol2") if record.get("body") == _Q2089_POINTER)
    assert old["cloud_control_receipt"] == original["id"]
    assert old["cloud_control_binding"]["turn"] == held_turn
    detected.read_screen = DEVIN_IDLE
    member["status"] = "idle"
    assert say.say("cloud2", _Q2089_POINTER) == 0
    member["status"] = "working"
    assert member["turn"] != held_turn
    assert main(["say", "--pending", old["id"], *flags]) == 1
    assert len(detected.sent) == 2


def test_q2089_held_control_can_retry_same_published_receipt(cloud_host, monkeypatch):
    from hx.__main__ import main

    _published_brief_git(monkeypatch)
    detected = cloud_host.host
    assert say.say("cloud2", _Q2089_POINTER) == 0
    detected.members["dev-cloud2"]["status"] = "working"
    detected.read_screen = DEVIN_IDLE.replace("Guide Devin while it works", "Creator draft")
    assert say.say("cloud2", "Control: continue Q-2090", control=True) == 1
    old = next(record for _, record, state in say.records_for("dev__sol2") if state == "pending")
    assert old["cloud_control_receipt"]
    detected.read_screen = DEVIN_IDLE
    assert main(["say", "--pending", old["id"], "--force"]) == 0
    assert len(detected.sent) == 2
