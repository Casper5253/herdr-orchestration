"""The board registers exactly the live HC seats without inventing identities."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools" / "teamboard"))
import collect

ROSTER = [
    ("t10n", None, "claude-code", "done", "lead", None),
    ("t132", "dev-sol-orch", "codex", "working", "sol-orch", None),
    ("t134", "dev-sol1", "codex", "working", "sol1", None),
    ("t137", "dev-sol2", "codex", "working", "sol2", None),
    ("t13g", "dev-opencode1", "opencode", "idle", "opencode1", None),
    ("t13m", "dev-astra-deep", "codex", "working", "astra-deep", None),
    ("t13n", "dev-astra-trade", "codex", "working", "astra-trade", None),
    ("t13p", "dev-astra-world", "codex", "done", "astra-world", None),
    ("t13q", "dev-astra-couple", "codex", "working", "astra-couple", None),
    ("t13r", "dev-astra-lego", "codex", "working", "astra-lego", None),
    ("t13s", "dev-astra-fence", "codex", "working", "astra-fence", None),
    ("t13t", "dev-astra-team", "codex", "done", "astra-team", None),
    ("t13v", "dev-astra-news", "codex", "working", "astra-news", None),
    ("t15f", "dev-cloud2", "devin", "idle", "cloud2", None),
    ("t15h", "dev-opencode2", "opencode", "working", "opencode2", None),
    ("t15j", "dev-devin2", "devin", "working", "devin2", None),
    ("t15k", "dev-muse", "python.exe", None, "muse", "muse"),
    ("t15m", "dev-devin1", "devin", "working", "devin1", None),
    ("t15n", "dev-cloud1", "devin", "idle", "cloud1", None),
]
CODEX_ADDRESSES = {
    "t132", "t134", "t137", "t13m", "t13n", "t13p",
    "t13q", "t13r", "t13s", "t13t", "t13v",
}


def listing_row(address, name, agent, status):
    row = {"address": address, "agent": agent, "cwd": "C:/repo", "state": "live", "turn": 1}
    if name is not None:
        row["name"] = name
    if status is not None:
        row["status"] = status
    return row


def detail_row(address, name, agent, status, role, service):
    labels = {"team": "dev", "role": role}
    if service:
        labels["service"] = service
    return {
        "address": address,
        "name": name,
        "labels": labels,
        "status": None if status is None else {"app": agent, "state": status},
        "cwd": "C:/repo",
        "pid": 1000 + len(address),
        "created_ms": 2000 + len(address),
        "status_ms": 3000,
        "turn": 1,
    }


@pytest.fixture
def current_roster(monkeypatch):
    rows = [listing_row(address, name, agent, status) for address, name, agent, status, _role, _service in ROSTER]
    details = {
        address: detail_row(address, name, agent, status, role, service)
        for address, name, agent, status, role, service in ROSTER
    }
    monkeypatch.setattr(
        collect,
        "_run_hc",
        lambda args, exe: {"terminals": rows} if args[0] == "ls" else details[args[1]],
    )
    monkeypatch.setattr(collect.host, "_process_parents", lambda: {})
    monkeypatch.setattr(collect.host, "_MsysParents", lambda: object())
    calls = []

    def fake_binding(raw, parents, msys):
        calls.append(raw["address"])
        return None, "test binding unavailable"

    monkeypatch.setattr(collect.host, "_hc_binding", fake_binding)
    workers = collect.read_hc_workers(trusted_team="dev")
    return workers, calls


def test_hc_ls_roster_keeps_19_distinct_identities_without_inventing_the_lead(current_roster):
    workers, binding_calls = current_roster
    assert len(workers) == 19
    assert len({worker["id"] for worker in workers}) == 19
    lead = next(worker for worker in workers if worker["terminal"] == "t10n")
    assert not lead["name"]
    assert lead["id"] == "terminal:t10n"
    assert lead["role"] == "lead"
    assert not any(worker["name"] == "dev-lead" for worker in workers)
    muse = next(worker for worker in workers if worker["terminal"] == "t15k")
    assert muse["name"] == "dev-muse"
    assert muse["service"] == "muse"
    assert muse["agent"] == ""
    assert sorted(binding_calls) == sorted(CODEX_ADDRESSES)


def test_current_roster_covers_the_board_and_unknowns_say_why(monkeypatch, current_roster):
    workers, _binding_calls = current_roster
    monkeypatch.setattr(collect, "_v1_hierarchy", lambda *_: None)
    monkeypatch.setattr(collect, "read_devin_cloud_slots", lambda *_: ([], None))
    board = collect.collect(now=collect.parse_time("2026-12-27T15:30:00+00:00"), roots=[], hc_workers=workers, busy_reader=False)
    live = [agent for agent in board["agents"] if agent.get("status_source") == "pane"]
    assert len(live) == 19
    assert len({agent["id"] for agent in live}) == 19
    lead = next(agent for agent in live if agent["id"] == "terminal:t10n")
    assert lead["label"] == "unnamed lead"
    assert not lead["name"]
    assert lead["aliases"] == []
    assert lead["task"] is None
    assert lead["progress"] is None
    assert not any(agent["id"] == "dev-lead" and agent.get("status_source") == "pane" for agent in live)
    by_id = {agent["id"]: agent for agent in live}
    assert by_id["dev-devin2"]["task_unknown_reason"] == collect.UNSUPPORTED_TASK
    assert by_id["dev-opencode2"]["task_unknown_reason"] == collect.UNSUPPORTED_TASK
    assert by_id["dev-sol2"]["task_unknown_reason"] == "We can't verify this session."
    assert all(agent["task"] is None for agent in live)
    assert all(agent["progress"] is None for agent in live)
