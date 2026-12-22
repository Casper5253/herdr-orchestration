import copy
import json
from pathlib import Path

import pytest

from hx import briefs, fly, host, say, say_intent, say_receipts, seat_memory, team_structure, usage


CODEX_STATUS = "  gpt-6.2-sol medium · 91% context left"
CODEX_EMPTY = f"› \n\n{CODEX_STATUS}\n"
DEVIN_EMPTY = "❭ Guide Devin while it works\n" + "─" * 20 + "\nSWE-2 High · accept edits"
OPENCODE_EMPTY = "┃  \nBuild · opencode"
TERMINALS = {
    "lead": "t5n", "astra": "t8m", "sol1": "t8n", "sol2": "t8r",
    "cloud1": "t8p", "cloud2": "t8s", "opencode": "t8w", "astra-deep": "t8t",
    "devin1": "t91", "opencode1": "t92", "devin2": "t93", "opencode2": "t94",
}
KINDS = {
    "lead": "claude", "astra": "codex", "sol1": "codex", "sol2": "codex",
    "cloud1": "devin", "cloud2": "devin", "opencode": "opencode", "astra-deep": "codex",
    "devin1": "devin", "opencode1": "opencode", "devin2": "devin", "opencode2": "opencode",
}


def member(role, terminal=None, *, status="idle", session="session-18dec"):
    name = f"dev-{role}"
    return host.Member(
        name=name, team="dev", role=role, kind=KINDS[role], status=status,
        cwd="C:\\repo", address=terminal or TERMINALS[role], session_id=session,
        session_reason="synthetic verified binding", focused=None, turn=4,
        created_ms=100 + len(role), pid=5000 + len(role),
    )


def roster():
    return {f"dev-{role}": member(role) for role in TERMINALS}


class RosterHc(host.HcHost):
    def __init__(self, members, own_role="sol1"):
        super().__init__(members[f"dev-{own_role}"]["address"])
        self.members = members
        self.own_role = own_role
        self.sent = []
        self.keys = []
        self.views = {}

    def own(self):
        return copy.deepcopy(self.members[f"dev-{self.own_role}"])

    def all_members(self):
        return list(self.members.values())

    def team(self, prefix):
        return {row["name"]: copy.deepcopy(row) for row in self.members.values() if row["name"].startswith(prefix)}

    def info(self, name):
        return copy.deepcopy(self.members[name])

    def read(self, name, lines=200):
        if name in self.views:
            return self.views[name]
        kind = self.members[name]["kind"]
        return {"codex": CODEX_EMPTY, "devin": DEVIN_EMPTY, "opencode": OPENCODE_EMPTY}.get(kind, "idle\n")

    def read_address(self, address, lines=200):
        row = next(member for member in self.members.values() if member["address"] == address)
        return self.read(row["name"], lines)

    def send(self, name, text):
        return 0

    def send_checked(self, name, text, **kwargs):
        current = self.members[name]
        expected = kwargs.get("expected_member")
        if expected is not None and (
            not host._same_bound_member(expected, current)
            or current.get("turn") != expected.get("turn")
            or current.get("status") != expected.get("status")
        ):
            raise host.SendNotAttempted("receiver changed before conditional send")
        wanted = kwargs.get("if_status")
        if wanted is not None and current["status"] != wanted:
            return host.SendResult(started=False, status=current["status"], turn=None,
                                   ended=False, reason="status_mismatch")
        self.sent.append((name, text))
        current["turn"] += 1
        return host.SendResult(started=True, status=current["status"], turn=4, ended=False, reason=None)

    def send_slash(self, member, command):
        return True

    def press(self, member, *keys):
        self.keys.append((member["name"], *keys))
        self.members[member["name"]]["turn"] += 1
        return True


@pytest.fixture
def v1_host(monkeypatch, tmp_path):
    monkeypatch.setenv("HX_PROJECT_ROOT", str(tmp_path))
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(say.paths, "hx_dir", lambda: tmp_path / ".hx")
    monkeypatch.setattr(say_receipts, "SUBMIT_POLL_SECONDS", 0.01)
    monkeypatch.setattr(say_receipts, "KEY_SETTLE_SECONDS", 0.001)
    monkeypatch.setattr(say_intent, "RESUBMIT_WAIT_SECONDS", 0.01)
    monkeypatch.setattr(say_receipts, "POLL_INTERVAL_SECONDS", 0.001)
    monkeypatch.setattr(say_intent, "_resubmit_wait_seconds", lambda policy: 0.01)
    monkeypatch.setattr(say, "_under_pressure", lambda name: False)
    monkeypatch.setattr(say, "_over_pace", lambda name, body: False)
    monkeypatch.setattr(seat_memory, "record", lambda *args: {"free_gb": 4.0})
    monkeypatch.setattr(team_structure, "cloud_pane_problem", lambda *args: None)
    members = roster()
    for row in members.values():
        row["cwd"] = str(tmp_path)
    hc = RosterHc(members)
    monkeypatch.setattr(host, "detect", lambda: hc)
    return hc


def route(sender, destination, body="coordinate the next step"):
    refusal = getattr(say, "_v1_route_refusal", None)
    assert callable(refusal), "v1 routing needs a verified ownership check"
    return refusal(sender, destination, body, usage.load_policy(), roster())


def test_v1_owner_reports():
    rows = roster()
    def allowed(sender_role, destination_role):
        if sender_role == destination_role:
            return False
        pair = {sender_role, destination_role}
        if pair == {"lead", "astra"}:
            return True
        if sender_role in {"lead", "astra"} and destination_role in {"sol1", "sol2"}:
            return True
        if sender_role == "sol1" and destination_role == "cloud1":
            return True
        if sender_role == "sol2" and destination_role == "cloud2":
            return True
        if sender_role == "cloud1" and destination_role == "sol1":
            return True
        if sender_role == "cloud2" and destination_role == "sol2":
            return True
        if sender_role in {"devin1", "opencode1"} and destination_role == "sol1":
            return True
        if sender_role == "sol1" and destination_role in {"devin1", "opencode1"}:
            return True
        if sender_role in {"devin2", "opencode2"} and destination_role == "sol2":
            return True
        if sender_role == "sol2" and destination_role in {"devin2", "opencode2"}:
            return True
        if pair in ({"astra", "astra-deep"}, {"lead", "astra-deep"}):
            return True
        return False

    checked = 0
    for sender_role in TERMINALS:
        for destination_role in TERMINALS:
            if sender_role == "opencode" or destination_role == "opencode":
                continue
            result = route(rows[f"dev-{sender_role}"], rows[f"dev-{destination_role}"])
            checked += 1
            if allowed(sender_role, destination_role):
                assert result is None, f"{sender_role} must reach {destination_role}: {result}"
            else:
                assert result, f"{sender_role} must not use ordinary delivery to {destination_role}"
    assert checked == (len(TERMINALS) - 1) ** 2


def purpose(sender_role, destination_role, text="coordinate the next step"):
    rows = roster()
    return route(rows[f"dev-{sender_role}"], rows[f"dev-{destination_role}"], text)


def test_v1_builder_routes_are_parent_sol_only_both_ways():
    assert purpose("sol1", "devin1") is None
    assert purpose("devin1", "sol1") is None
    assert purpose("sol1", "opencode1") is None
    assert purpose("opencode1", "sol1") is None
    assert purpose("sol2", "devin2") is None
    assert purpose("devin2", "sol2") is None
    assert purpose("sol2", "opencode2") is None
    assert purpose("opencode2", "sol2") is None
    assert purpose("sol2", "devin1")
    assert purpose("devin1", "sol2")
    assert purpose("lead", "devin1")
    assert purpose("astra", "opencode2")
    assert purpose("devin1", "opencode1")
    rows = roster()
    policy = usage.load_policy()
    assert say._expected_report_owner(rows["dev-devin1"], policy, rows) == "sol1"
    assert say._expected_report_owner(rows["dev-opencode2"], policy, rows) == "sol2"


def test_v1_builder_routes_follow_policy_roles_not_fixed_names():
    policy = copy.deepcopy(usage.load_policy())
    spec = policy["team_v1"].pop("devin1")
    spec["kind"] = "opencode"
    policy["team_v1"]["maker1"] = spec
    rows = roster()
    maker = host.Member(
        name="dev-maker1", team="dev", role="maker1", kind="opencode", status="idle",
        cwd="C:\repo", address="t-maker", session_id="session-maker",
        session_reason="synthetic verified binding", focused=None, turn=4,
        created_ms=199, pid=5199,
    )
    refusal = say._v1_route_refusal(rows["dev-sol1"], maker, "coordinate", policy, rows)
    assert refusal is None
    assert say._v1_route_refusal(maker, rows["dev-sol1"], "coordinate", policy, rows) is None
    assert say._v1_route_refusal(rows["dev-sol2"], maker, "coordinate", policy, rows)
    assert say._v1_route_refusal(maker, rows["dev-sol2"], "coordinate", policy, rows)


def test_v1_purpose_limited_report_routes():
    assert purpose("sol1", "astra", "[team report from dev-sol1] Q-1 done") is None
    assert purpose("sol1", "astra", "MERGE todo-rpg abc123 receipt=/tmp/r jotarium=Q-1") is None
    assert purpose("sol2", "astra", "[team report from dev-sol2] Q-2 done") is None
    assert purpose("sol2", "astra", "MERGE herdr-orchestration abc123 receipt=/tmp/r jotarium=Q-2") is None
    assert purpose("sol2", "lead", "MERGE herdr-orchestration abc123 receipt=/tmp/r jotarium=Q-2 defect=none test=x") is None
    assert purpose("sol2", "astra", "RELEASED opencode Q-3 accepted") is None
    assert purpose("sol2", "astra", "RAM request: 1.1 GB free") is None
    assert purpose("sol1", "sol2", "DEFECT wrong wake evidence=/tmp/e") is None
    assert purpose("sol1", "lead", "[team report from dev-sol1] wrong owner")
    assert purpose("sol2", "lead", "[team report from dev-sol2] wrong owner")
    assert purpose("sol1", "sol2", "ordinary coordination")
    assert purpose("sol2", "lead", "ordinary coordination")


def allocate_and_claim(hc, pod="pod1", task="Q-2013"):
    hc.own_role = "lead"
    allocate = getattr(fly, "allocate", None)
    assert callable(allocate), "hx fly needs lead-only allocation before claims"
    allocate(hc.members["dev-astra"], hc.members["dev-opencode"], pod, "lead")
    sol = hc.members[f"dev-sol{pod[-1]}"]
    return fly.change("claim", sol, hc.members["dev-opencode"], task, "lead")


def test_exact_allocated_sol_claim_and_opencode_pair(v1_host):
    held = allocate_and_claim(v1_host)
    assert held["holder"] == "dev-sol1"
    rows = roster()
    assert route(rows["dev-sol1"], rows["dev-opencode"], "Continue the claimed task") is None
    assert route(rows["dev-opencode"], rows["dev-sol1"], "[team report from dev-opencode] done") is None
    assert route(rows["dev-sol2"], rows["dev-opencode"], "Take this task")
    assert route(rows["dev-opencode"], rows["dev-sol2"], "[team report from dev-opencode] wrong Sol")
    assert route(rows["dev-opencode"], rows["dev-sol1"], "[team report from dev-opencode] Q-999 stale")
    assert route(rows["dev-lead"], rows["dev-opencode"], "direct worker command")


def test_unclaimed_opencode_waits_instead_of_reporting(v1_host):
    rows = roster()
    assert route(rows["dev-opencode"], rows["dev-sol1"], "[team report from dev-opencode] unclaimed")
    assert route(rows["dev-sol1"], rows["dev-opencode"], "Take this task")


def test_normal_send_enforces_ownership_even_with_force_and_control(v1_host):
    v1_host.own_role = "lead"
    for kwargs in ({}, {"force": True}, {"control": True}):
        assert say.say("cloud1", "direct worker command", **kwargs) == 1
    assert v1_host.sent == []
    v1_host.own_role = "sol1"
    assert say.say("cloud1", "owned worker command") == 0
    assert [name for name, _ in v1_host.sent] == ["dev-cloud1"]


def valid_brief(tmp_path, report_line, *, name="Q-2013.md", ref="Q-2013"):
    brief = tmp_path / ".hx" / "briefs" / name
    brief.parent.mkdir(parents=True, exist_ok=True)
    brief.write_text(
        f"Jotarium: {ref}\n"
        "Outside check: focused tests pass.\n"
        "Invariants: existing safeguards pass.\n"
        "Blast radius: hx/say.py.\n"
        + report_line,
        encoding="utf-8",
    )
    return brief


def test_legacy_wrong_astra_report_owner_is_refused_before_delivery(v1_host, tmp_path):
    brief = valid_brief(tmp_path, "Report: hx say astra\n")
    v1_host.own_role = "sol1"
    with pytest.raises(briefs.BriefError) as exc:
        say.say("cloud1", f"New brief: read {brief} and do exactly that.")
    assert "Report: hx say sol1" in str(exc.value)
    assert v1_host.sent == []


def test_correct_worker_report_owner_passes_brief_validation(v1_host, tmp_path):
    brief = valid_brief(tmp_path, "Report: hx say sol1\n")
    v1_host.own_role = "sol1"
    assert say.say("cloud1", f"New brief: read {brief} and do exactly that.") == 0
    assert [name for name, _ in v1_host.sent] == ["dev-cloud1"]


def test_delayed_replay_revalidates_claim_after_reallocation(v1_host):
    allocate_and_claim(v1_host)
    sender = v1_host.members["dev-sol1"]
    target = v1_host.members["dev-opencode"]
    text = "[team from dev-sol1] Continue the claimed task"
    path = say._write_outbox(say._sender_key(sender), sender["name"], target["name"],
                             "Continue the claimed task", text, session_id=target["session_id"])
    say._write_state(path, "queued-busy")
    fly.change("release", sender, target, None, "lead")
    outcome, note, _ = say._deliver(v1_host, sender, "opencode", "Continue the claimed task", path,
                                    retry=True, roster=v1_host.team("dev-"), ram={"free_gb": 4.0})
    assert outcome == "failed"
    assert "flying seat" in note
    assert v1_host.sent == []


def test_fly_allocate_is_lead_only_and_only_allocated_sol_can_claim(v1_host):
    seat = v1_host.members["dev-opencode"]
    allocate = getattr(fly, "allocate", None)
    assert callable(allocate), "hx fly needs lead-only allocation"
    with pytest.raises(ValueError, match="only the team lead"):
        allocate(v1_host.members["dev-sol1"], seat, "pod1", "lead")
    allocate(v1_host.members["dev-lead"], seat, "pod2", "lead")
    allocate(v1_host.members["dev-astra"], seat, "pod1", "lead")
    with pytest.raises(ValueError, match="allocated to pod1"):
        fly.change("claim", v1_host.members["dev-sol2"], seat, "Q-2013", "lead")
    held = fly.change("claim", v1_host.members["dev-sol1"], seat, "Q-2013", "lead")
    assert held["holder"] == "dev-sol1"
    stale = dict(v1_host.members["dev-sol1"], address="t-stale")
    with pytest.raises(ValueError, match="stale|terminal|held"):
        fly.change("claim", stale, seat, "Q-2013", "lead")


def test_release_notifies_astra_once_and_repeated_release_does_not_duplicate(v1_host):
    allocate_and_claim(v1_host)
    v1_host.own_role = "sol1"
    notify = getattr(fly, "release_with_notice", None)
    assert callable(notify), "fly release needs a durable exactly-once Astra notice"
    first = notify(v1_host.members["dev-sol1"], v1_host.members["dev-opencode"], "accepted", "lead",
                   notifier=lambda target, text: v1_host.sent.append((target, text)) or ("delivered", None))
    second = notify(v1_host.members["dev-sol1"], v1_host.members["dev-opencode"], "accepted", "lead",
                    notifier=lambda target, text: v1_host.sent.append((target, text)) or ("delivered", None))
    assert first["holder"] is None and second["holder"] is None
    assert v1_host.sent == [("astra", "RELEASED opencode Q-2013 accepted")]


def test_rejected_release_notice_retries_without_double_release(v1_host):
    allocate_and_claim(v1_host)
    v1_host.own_role = "sol1"
    attempts = []

    def notifier(target, text):
        attempts.append((target, text))
        return ("pending", "blocked") if len(attempts) == 1 else ("delivered", None)

    with pytest.raises(ValueError, match="refused before transport"):
        fly.release_with_notice(v1_host.members["dev-sol1"], v1_host.members["dev-opencode"],
                                "accepted", "lead", notifier=notifier)
    result = fly.release_with_notice(v1_host.members["dev-sol1"], v1_host.members["dev-opencode"],
                                     "accepted", "lead", notifier=notifier)
    assert result["holder"] is None
    assert attempts == [
        ("astra", "RELEASED opencode Q-2013 accepted"),
        ("astra", "RELEASED opencode Q-2013 accepted"),
    ]
    actions = [json.loads(line)["action"] for line in fly._location("dev").read_text().splitlines()]
    assert actions.count("release") == 1
    assert actions.count("release-notice-delivered") == 1


def test_hx_fly_allocate_command_is_lead_only_and_gates_claim(v1_host, capsys):
    from hx import __main__ as hx_main

    v1_host.own_role = "sol1"
    assert hx_main.main(["fly", "allocate", "pod1"]) == 1
    assert "only the team lead" in capsys.readouterr().err
    v1_host.own_role = "lead"
    assert hx_main.main(["fly", "allocate", "pod1"]) == 0
    assert "allocated to pod1" in capsys.readouterr().out
    assert v1_host.sent[-1] == ("dev-sol1", "ALLOCATE opencode pod1")
    v1_host.own_role = "sol2"
    assert hx_main.main(["fly", "claim", "Q-2013"]) == 1
    assert "allocated to pod1" in capsys.readouterr().err
    v1_host.own_role = "sol1"
    assert hx_main.main(["fly", "claim", "Q-2013"]) == 0
    assert "held by dev-sol1" in capsys.readouterr().out


def test_opencode_delivery_requires_the_exact_claimed_task(v1_host):
    allocate_and_claim(v1_host)
    v1_host.own_role = "sol1"
    assert say.say("opencode", "Continue the wrong task", task="Q-999") == 1
    assert v1_host.sent == []
    assert say.say("opencode", "Continue the claimed task", task="Q-2013") == 0
    assert [name for name, _ in v1_host.sent] == ["dev-opencode"]


def test_hx_fly_release_command_notifies_astra_once(v1_host, capsys):
    from hx import __main__ as hx_main

    allocate_and_claim(v1_host)
    v1_host.own_role = "sol1"
    assert hx_main.main(["fly", "release", "--outcome", "accepted"]) == 0
    assert "Flying seat available" in capsys.readouterr().out
    assert len(v1_host.sent) == 1
    target, text = v1_host.sent[0]
    assert target == "dev-astra"
    assert "RELEASED opencode Q-2013 accepted" in text
    assert hx_main.main(["fly", "release", "--outcome", "accepted"]) == 0
    capsys.readouterr()
    assert len(v1_host.sent) == 1


def test_unspecified_opencode_followup_is_bound_to_the_claim_at_send_time(v1_host):
    allocate_and_claim(v1_host)
    v1_host.own_role = "sol1"
    sender = v1_host.members["dev-sol1"]
    target = v1_host.members["dev-opencode"]
    assert say.say("opencode", "Follow up without repeating the task") == 0
    records = say._all_records(say._sender_key(sender))
    record = next(record for record in records if record.get("target") == target["name"])
    assert record["task_id"] == "Q-2013"


def test_worker_brief_without_a_report_owner_is_refused_before_delivery(v1_host, tmp_path):
    brief = valid_brief(tmp_path, "")
    v1_host.own_role = "sol1"
    with pytest.raises(briefs.BriefError) as exc:
        say.say("cloud1", f"New brief: read {brief} and do exactly that.")
    assert "Report: hx say sol1" in str(exc.value)
    assert v1_host.sent == []


def test_unbound_legacy_opencode_replay_fails_closed(v1_host):
    allocate_and_claim(v1_host)
    sender = v1_host.members["dev-sol1"]
    target = v1_host.members["dev-opencode"]
    path = say._write_outbox(say._sender_key(sender), sender["name"], target["name"],
                             "legacy unbound followup", "[team from dev-sol1] legacy unbound followup")
    say._write_state(path, "queued-busy")
    outcome, note, _ = say._deliver(v1_host, sender, "opencode", "legacy unbound followup", path,
                                    retry=True, roster=v1_host.team("dev-"), ram={"free_gb": 4.0})
    assert outcome == "failed"
    assert "unbound message" in note
    assert v1_host.sent == []


def test_opencode_brief_pointer_keeps_its_own_task_for_exact_replay_validation(v1_host, tmp_path):
    allocate_and_claim(v1_host)
    other = valid_brief(tmp_path, "Report: hx say sol1\n", name="Q-999-other.md", ref="Q-999")
    v1_host.own_role = "sol1"
    sender = v1_host.members["dev-sol1"]
    target = v1_host.members["dev-opencode"]
    assert say.say("opencode", f"New brief: read {other} and do exactly that.") == 1
    record = next(record for record in say._all_records(say._sender_key(sender))
                  if record.get("target") == target["name"])
    assert record["task_id"] == "Q-999"
    assert record["state"] == "failed"
    assert v1_host.sent == []


def test_rejected_allocation_notice_does_not_allocate_or_drop_the_request(v1_host):
    seat = v1_host.members["dev-opencode"]

    def rejected(target, text):
        assert (target, text) == ("sol2", "ALLOCATE opencode pod2")
        return "pending", "receiver busy"

    with pytest.raises(ValueError, match="uncertain"):
        fly.allocate(v1_host.members["dev-lead"], seat, "pod2", "lead", notifier=rejected)
    assert fly.status("dev", seat)["allocation"] == "pod2"
    with pytest.raises(ValueError, match="uncertain"):
        fly.allocate(v1_host.members["dev-lead"], seat, "pod2", "lead",
                     notifier=lambda target, text: ("delivered", None))
    assert fly.status("dev", seat)["allocation"] == "pod2"
