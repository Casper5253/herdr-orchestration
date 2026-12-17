import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from pathlib import Path

from hx import fly, host, say, seat_memory, team_structure, usage
from tools.teamboard import collect


def _roster():
    return {
        f"dev-{role}": {"team": "dev", "role": role, "name": f"dev-{role}", "address": f"t-{role}",
                         "terminal": f"t-{role}", "status": "idle"}
        for role in ("lead", "astra", "sol1", "cloud1", "sol2", "cloud2", "opencode")
    }


def test_two_pods_cannot_both_claim_the_flying_seat():
    roster = _roster()
    flying = roster["dev-opencode"]
    ready = Barrier(2)

    def claim(role):
        ready.wait()
        try:
            return fly.change("claim", roster[role], flying, "Q-1954", "lead")["holder"]
        except ValueError as exc:
            assert "flying seat held by" in str(exc)
            return None

    with ThreadPoolExecutor(2) as pool:
        outcomes = list(pool.map(claim, ["dev-sol1", "dev-sol2"]))
    winners = [role for role in outcomes if role]
    assert len(winners) == 1
    assert fly.status("dev", flying)["holder"] == winners[0]
    fly.change("release", roster[winners[0]], flying, None, "lead")
    assert fly.status("dev", flying)["holder"] is None
    assert [json.loads(line)["action"] for line in fly._location("dev").read_text().splitlines()] == ["claim", "release"]


def test_brief_ownership_and_heavy_backpressure(tmp_path):
    policy = usage.load_policy()
    roster = _roster()
    sol1, sol2 = roster["dev-sol1"], roster["dev-sol2"]
    flying, cloud = roster["dev-opencode"], roster["dev-cloud1"]
    brief = tmp_path / ".hx" / "briefs" / "heavy.md"
    brief.parent.mkdir(parents=True)
    brief.write_text("Heavy: yes\n", encoding="utf-8")
    pointer = f"New brief: read {brief.as_posix()} and do exactly that."
    fly.change("claim", sol1, flying, "Q-1954", "lead")
    assert say._v1_admission(sol2, flying, pointer, policy, roster, 4)[0] == "failed"
    assert say._v1_admission(sol2, flying, "Status update", policy, roster, 1) is None
    state, reason = say._v1_admission(sol1, flying, pointer, policy, roster, 1.999)
    assert state == "pending"
    assert "cloud1" in reason
    assert say._v1_admission(sol1, flying, pointer, policy, roster, 2.0) is None
    assert say._v1_admission(sol1, cloud, pointer, policy, roster, 1.0) is None
    assert say._v1_admission(sol1, flying, pointer, policy, {flying["name"]: flying}, 1.0) is None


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


def test_board_hierarchy_records_ram_and_shows_flying_owner(monkeypatch):
    roster = _roster()
    fly.change("claim", roster["dev-sol2"], roster["dev-opencode"], "Q-1954", "lead")
    monkeypatch.setattr(usage, "free_memory_gb", lambda: 1.85)
    monkeypatch.setattr(seat_memory, "_snapshot", lambda: {})
    board = collect.collect(roots=[], hc_workers=list(roster.values()))
    hierarchy = board["team_hierarchy"]
    assert hierarchy["free_gb"] == 1.85
    assert hierarchy["flying"]["holder"] == "dev-sol2"
    assert {space["name"]: [seat["role"] for seat in space["seats"]] for space in hierarchy["spaces"]} == {
        "Leads": ["lead", "astra"], "Pod 1": ["sol1", "cloud1"],
        "Pod 2": ["sol2", "cloud2"], "OpenCode": ["opencode"],
    }
    samples = Path(seat_memory.team_structure.state_dir(), "seat-memory.jsonl").read_text().splitlines()
    assert json.loads(samples[0])["source"] == "board"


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
            return {"state": "live", "parent": self.parent, "foreground": {"argv": self.argv}}

        def read_address(self, address, lines):
            return self.screen

    monkeypatch.setattr(team_structure.cloud_worker, "load_registry", lambda: {"slots": [slot]})
    live = Live("t-lead")
    assert team_structure.cloud_pane_problem(live, member, spec, roster) is None
    live.screen = "Cloud \N{MIDDLE DOT} Metered"
    assert "Free footer" in team_structure.cloud_pane_problem(live, member, spec, roster)
    live.argv[-1] = "wrong-resume"
    assert "must resume Free slot" in team_structure.cloud_pane_problem(live, member, spec, roster)
    live.argv[-1] = "example-only"
    live.parent = "t-sol1"
    assert "child of sol2" in team_structure.cloud_pane_problem(live, member, spec, roster)
    slot["billing_mode"] = "metered"
    assert "provisioned Free" in team_structure.cloud_pane_problem(live, member, spec, roster)
