import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from hx import host, say, seat_memory, team_structure, usage


def _roster():
    return {
        f"dev-{role}": {"team": "dev", "role": role, "name": f"dev-{role}", "address": f"t-{role}",
                         "terminal": f"t-{role}", "status": "idle", "session_id": f"session-{role}",
                         "created_ms": 1234}
        for role in ("lead", "sol-orch", "sol1", "cloud1", "sol2", "cloud2")
    }



def test_builder_seats_come_from_policy_not_a_fixed_list():
    policy = usage.load_policy()
    assert set(team_structure.builder_seats(policy)) == {"devin1", "opencode1", "devin2", "opencode2"}
    assert team_structure.builder_seats(policy)["devin1"]["parent"] == "sol1"
    custom = {"team_v1": {"sol1": {"kind": "codex"}, "maker": {"kind": "opencode", "pod": "1", "parent": "sol1"}}}
    assert set(team_structure.builder_seats(custom)) == {"maker"}


def test_pid_reuse_and_other_seats_do_not_inflate_memory():
    P = seat_memory.Process
    processes = {
        1: P(0, 100, 10),
        2: P(1, 105, 20),
        3: P(2, 95, 500),
        4: P(3, 106, 500),
        5: P(1, 107, 40),
        6: P(5, 108, 1),
        7: P(2, 105, 500),
    }
    seats = [{"name": "sol", "pid": 1}, {"name": "cloud", "pid": 5},
             {"name": "old", "pid": 3, "created_ms": 100000}]
    assert seat_memory.seat_memory(seats, processes) == {"sol": 30, "cloud": 41, "old": None}


def test_cloud_pane_must_resume_the_mapped_free_slot(monkeypatch):
    roster = _roster()
    member = roster["dev-cloud2"]
    spec = usage.load_policy()["team_v1"]["cloud2"]
    slot = {"slot": "devin-cloud-01", "status": "attached", "billing_mode": "Free", "session_id": "example-only"}

    class Live(host.HcHost):
        screen = "Cloud \N{MIDDLE DOT} Free (powered by SWE-2.1)"
        parent = "t-sol2"
        argv = ["devin", "--cloud", "-r", "example-only"]

        def _detail(self, address):
            assert address == "t-cloud2"
            return {"state": "live", "address": address, "created_ms": 1234,
                    "labels": {"team": "dev", "role": "cloud2"},
                    "parent": self.parent, "foreground": {"argv": self.argv}}

        def read_address(self, address, lines):
            return self.screen

    monkeypatch.setattr(team_structure.cloud_worker, "load_registry", lambda: {"slots": [slot]})
    monkeypatch.setattr(host, "_hc_binding", lambda raw, parents=None, msys=None: (
        f"session-{raw['labels']['role']}", "synthetic binding"))
    live = Live("t-lead")
    assert team_structure.cloud_pane_problem(live, member, spec, roster) is None
    live.screen = "Cloud \N{MIDDLE DOT} Metered"
    assert "Free footer" in team_structure.cloud_pane_problem(live, member, spec, roster)
    # Q-2458: the registered session proves Free; a tip, an old screen or no screen does not veto it.
    for screen in ("Cloud \N{MIDDLE DOT} Free (powered by SWE-2.1)   Press Ctrl+O to view the full thinking trace",
                   "Cloud \N{MIDDLE DOT} Free (powered by SWE-9)   a tip nobody has seen yet",
                   "scrolled up to an old answer", "", None):
        live.screen = screen
        assert team_structure.cloud_pane_problem(live, member, spec, roster) is None
    live.argv[-1] = "wrong-resume"
    assert "must resume Free slot" in team_structure.cloud_pane_problem(live, member, spec, roster)
    live.argv[-1] = "example-only"
    live.parent = "t-sol1"
    assert "child of sol2" in team_structure.cloud_pane_problem(live, member, spec, roster)
    slot["billing_mode"] = "metered"
    assert "provisioned Free" in team_structure.cloud_pane_problem(live, member, spec, roster)


@pytest.mark.parametrize(("role", "key", "status", "terminal", "screen_mode", "error"), [
    ("sol2", "ctrl+u", "idle", "t-cloud2", "plain", None),
    ("lead", "enter", "done", "t-cloud2", "plain", None),
    ("sol2", "esc", "working", "t-cloud2", "plain", None),
    ("sol1", "enter", "idle", "t-cloud2", "plain", "only the lead or sol2"),
    ("sol2", "enter", "idle", "t-other", "plain", "no matching live attachment"),
    ("sol2", "enter", "blocked", "t-cloud2", "plain", "not ready"),
    ("sol2", "enter", "working", "t-cloud2", "plain", "requires an idle cloud pane"),
    ("sol2", "tab", "idle", "t-cloud2", "plain", "key must be one of"),
    ("sol2", "ctrl+o", "idle", "t-cloud2", "truncated", None),
    ("sol2", "q", "idle", "t-cloud2", "pager", None),
    ("sol2", "ctrl+o", "idle", "t-cloud2", "pager", "requires a truncated draft"),
    ("sol2", "q", "idle", "t-cloud2", "metered_pager", "live view does not show the Cloud Free footer"),
    ("sol2", "ctrl+o", "idle", "t-cloud2", "metered_truncated", "live view does not show the Cloud Free footer"),
    ("sol2", "q", "idle", "t-cloud2", "latest_free_pager", None),
    ("sol2", "ctrl+o", "idle", "t-cloud2", "latest_free_truncated", None),
    ("sol2", "q", "idle", "t-cloud2", "truncated", "requires an open pager"),
    ("sol2", "ctrl+o", "idle", "t-cloud2", "plain", "requires a truncated draft"),
    ("sol2", "q", "idle", "t-cloud2", "plain", "requires an open pager"),
    ("sol2", "q", "idle", "t-cloud2", "pager_in_history", "requires an open pager"),
    ("sol2", "ctrl+o", "idle", "t-cloud2", "truncation_in_history", "requires a truncated draft"),
    ("sol1", "q", "idle", "t-cloud2", "pager", "only the lead or sol2"),
    ("sol2", "ctrl+o", "idle", "t-other", "truncated", "no matching live attachment"),
    ("sol2", "q", "working", "t-cloud2", "pager", "requires an idle cloud pane"),
])
def test_cloud_pane_keys_validate_authority_and_exact_attachment(
    monkeypatch, role, key, status, terminal, screen_mode, error,
):
    roster = _roster()
    member = roster["dev-cloud2"]
    member.update(kind="devin", status=status)
    slot = {
        "slot": "DEVIN-CLOUD-01", "status": "attached", "billing_mode": "Free",
        "session_id": "example-only", "holder_name": member["name"], "holder_terminal": terminal,
    }
    pressed = []

    class Live(host.HcHost):
        def _detail(self, address):
            assert address == member["address"]
            return {"state": "live", "address": address, "created_ms": 1234,
                    "labels": {"team": "dev", "role": "cloud2"}, "parent": "t-sol2",
                    "foreground": {"argv": ["devin", "--cloud", "-r", "example-only"]}}

        def read_address(self, address, lines):
            footer = "Cloud \N{MIDDLE DOT} Free (powered by SWE-2.1)"
            truncated = ("\u276d synthetic owned brief\n"
                         "[... 23 lines truncated (ctrl+o to expand) ...]\n"
                         "  final draft lines\n")
            pager = " 5823/5863 \N{MIDDLE DOT} 99%   j/k scroll \N{MIDDLE DOT} g/G top/bot \N{MIDDLE DOT} q exit"
            empty = "\u276d Ask Devin to build features, fix bugs, or work on your code\n"
            return {
                "plain": empty + footer,
                "truncated": truncated + footer,
                "pager": truncated + footer + "\n" + pager,
                "metered_pager": truncated + footer + "\nCloud \N{MIDDLE DOT} Metered\n" + pager,
                "metered_truncated": truncated + footer + "\nCloud \N{MIDDLE DOT} Metered",
                "latest_free_pager": truncated + "Cloud \N{MIDDLE DOT} Metered\n" + footer + "\n" + pager,
                "latest_free_truncated": truncated + "Cloud \N{MIDDLE DOT} Metered\n" + footer,
                "pager_in_history": pager + "\n" + empty + footer,
                "truncation_in_history": truncated + "\n" + empty + footer,
            }[screen_mode]

        def press(self, target, *keys):
            pressed.append((target["address"], keys))
            return True

    live = Live(f"t-{role}")
    monkeypatch.setattr(team_structure, "_attachment_team",
                        lambda: (live, roster[f"dev-{role}"], roster, usage.load_policy()))
    monkeypatch.setattr(team_structure.cloud_worker, "load_registry", lambda **_: {"slots": [slot]})
    monkeypatch.setattr(host, "_hc_binding", lambda raw, parents=None, msys=None: (
        f"session-{raw['labels']['role']}", "synthetic binding"))
    if error:
        with pytest.raises(ValueError, match=error):
            team_structure.cloud_keys_command("cloud2", key)
        assert pressed == []
    else:
        assert team_structure.cloud_keys_command("cloud2", key) == 0
        assert pressed == [(member["address"], (key,))]


def test_documented_pod_commands_pass_the_installed_codex_policy():
    codex = shutil.which("codex")
    rules = Path.home() / ".codex" / "rules" / "herdr-team.rules"
    if not codex or not rules.is_file():
        pytest.skip("installed Herdr Codex execpolicy required")
    doc = (Path(__file__).resolve().parents[1] / "docs" / "TEAM-STRUCTURE-V1.md").read_text(encoding="utf-8")
    examples = [example for example in re.findall(r"`((?:hc|hx) [^`]+)`", doc)
                if "|" not in example and "\n" not in example and not example.endswith("...")]
    assert "hc read dev-cloud1" in examples
    assert "hx cloud worker keys cloud2 ctrl+u" in examples
    for example in examples:
        command = example.split()
        result = subprocess.run([codex, "execpolicy", "check", "--rules", str(rules), "--", *command],
                                check=True, capture_output=True, encoding="utf-8")
        expected = "prompt" if example == "hc label <terminal> team=dev role=sol-orch" else "allow"
        assert json.loads(result.stdout).get("decision") == expected, example


def test_v1_cloud_fill_never_launches_when_registry_is_missing(tmp_path, monkeypatch):
    from hx import cloud

    monkeypatch.delenv("HX_DEVIN_CLOUD_WORKERS")
    monkeypatch.setenv("HC_TERMINAL_ID", "t-sol2")
    monkeypatch.setattr(cloud.cloud_worker, "registry_path", lambda: tmp_path / "absent.json")
    monkeypatch.setattr(host.HcHost, "own", lambda self: _roster()["dev-sol2"])
    monkeypatch.setattr(host.HcHost, "team", lambda self, prefix: _roster())
    def reject_new_session(*args):
        raise AssertionError("v1 tried the new-session path")
    monkeypatch.setattr(cloud, "status", reject_new_session)
    result = cloud.fill(root=tmp_path, policy=usage.load_policy(), dry_run=True)
    assert result["started"] == []
    assert "existing Free slot registry" in result["refusal"]


def test_cloud_attach_cli_reserves_and_adopts_a_verified_live_pane(tmp_path, monkeypatch, capsys):
    from hx import __main__ as hx_main

    policy = usage.load_policy()
    roster = _roster()
    worker = roster.pop("dev-cloud2")
    registry = tmp_path / "devin-cloud-workers.json"
    registry.write_text(json.dumps({"slots": [{
        "slot": "DEVIN-CLOUD-01", "session_id": "only-test-id", "billing_mode": "free", "status": "available",
    }]}), encoding="utf-8")
    monkeypatch.setattr(host, "detect", lambda: host.HcHost("t-lead"))
    monkeypatch.setattr(host.HcHost, "own", lambda self: roster["dev-lead"])
    monkeypatch.setattr(host.HcHost, "team", lambda self, prefix: roster)
    monkeypatch.setattr(usage, "load_policy", lambda *args: policy)
    monkeypatch.setattr(host.HcHost, "_detail", lambda self, addr: {
        "state": "live", "address": addr, "created_ms": 1234,
        "labels": {"team": "dev", "role": "cloud2"}, "parent": "t-sol2",
        "foreground": {"argv": ["devin", "--cloud", "-r", "only-test-id"]},
    })
    monkeypatch.setattr(host.HcHost, "read_address", lambda *args: "Cloud \N{MIDDLE DOT} Free")
    monkeypatch.setattr(host, "_hc_binding", lambda raw, parents=None, msys=None: (
        f"session-{raw['labels']['role']}", "synthetic binding"))
    args = ["cloud", "worker"]
    assert hx_main.main([*args, "reserve", "DEVIN-CLOUD-01", "--role", "cloud2", "--json"]) == 0
    reserved = json.loads(capsys.readouterr().out)
    assert reserved["reservation"]
    assert "session_id" not in reserved
    assert json.loads(registry.read_text())["slots"][0]["status"] == "attaching"

    roster["dev-cloud2"] = {**worker, "kind": "devin"}
    assert hx_main.main([*args, "attach", "DEVIN-CLOUD-01", "--terminal", "t-cloud2", "--json"]) == 0
    attached = json.loads(capsys.readouterr().out)
    assert attached["status"] == "attached" and attached["holder_terminal"] == "t-cloud2"
    assert attached["session_id"] is None
    assert hx_main.main([*args, "attach", "DEVIN-CLOUD-01", "--terminal", "t-cloud2", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "attached"


def test_reserve_reuses_free_session_only_after_previous_pane_is_confirmed_finished(tmp_path, monkeypatch, capsys):
    from hx import __main__ as hx_main

    roster = _roster()
    roster.pop("dev-cloud2")
    policy = usage.load_policy()
    registry = tmp_path / "devin-cloud-workers.json"
    registry.write_text(json.dumps({"slots": [{
        "slot": "DEVIN-CLOUD-01", "session_id": "only-test-id", "billing_mode": "free",
        "status": "attached", "holder_name": "dev-cloud2", "holder_terminal": "t-old",
        "attach_reservation": "old-reservation",
    }]}), encoding="utf-8")
    snapshot = {"state": "live", "address": "t-old"}
    monkeypatch.setattr(host, "detect", lambda: host.HcHost("t-lead"))
    monkeypatch.setattr(host.HcHost, "own", lambda self: roster["dev-lead"])
    monkeypatch.setattr(host.HcHost, "team", lambda self, prefix: roster)
    monkeypatch.setattr(host.HcHost, "_detail", lambda self, addr: snapshot)
    monkeypatch.setattr(usage, "load_policy", lambda *args: policy)
    args = ["cloud", "worker", "reserve", "DEVIN-CLOUD-01", "--role", "cloud2", "--json"]
    assert hx_main.main(args) == 1
    assert "is attached" in capsys.readouterr().err
    snapshot["state"] = "finished"
    assert hx_main.main(args) == 0
    result = json.loads(capsys.readouterr().out)
    entry = json.loads(registry.read_text())["slots"][0]
    assert entry["status"] == "attaching" and entry["session_id"] == "only-test-id"
    assert result["reservation"] != "old-reservation"


def test_a_control_send_cannot_bypass_cloud_free_verification(tmp_path, monkeypatch, capsys):
    roster = _roster()
    roster["dev-cloud2"]["kind"] = "devin"

    class Team(host.HcHost):
        def own(self):
            return roster["dev-sol2"]

        def team(self, prefix):
            return roster

        def send(self, *args, **kwargs):
            raise AssertionError("unverified cloud pane reached transport")

    monkeypatch.setattr(host, "detect", lambda: Team("t-sol2"))
    monkeypatch.setattr(say.paths, "hx_dir", lambda: tmp_path / ".hx")
    monkeypatch.setattr(seat_memory, "_snapshot", lambda: {})
    monkeypatch.setattr(usage, "free_memory_gb", lambda: 3.0)
    monkeypatch.setattr(team_structure, "cloud_pane_problem", lambda *args: "missing Cloud Free footer")
    assert say.say("cloud2", "Status request", force=True) == 1
    assert "missing Cloud Free footer" in capsys.readouterr().out
