from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools" / "teamboard"))
sys.path.insert(0, str(ROOT))

import collect as collect_mod
from hx import busy_minutes, host


def member(team: str, role: str, session: str | None, *, name: str | None = None,
           kind: str = "codex", address: str | None = None, pid: int = 1, created_ms: int = 1) -> dict:
    return {
        "name": name if name is not None else f"{team}-{role}",
        "team": team,
        "role": role,
        "kind": kind,
        "status": "idle",
        "cwd": "",
        "address": address or f"t-{team}-{role}",
        "session_id": session,
        "session_reason": "synthetic binding",
        "focused": False,
        "turn": 1,
        "created_ms": created_ms,
        "pid": pid,
    }


class FakeAdapter:
    def __init__(self, own: dict | None, members: list[dict]):
        self._own = own
        self._members = members
        self.member_calls = 0

    def own(self):
        return self._own

    def all_members(self):
        self.member_calls += 1
        return list(self._members)


def install_adapter(monkeypatch, adapter):
    monkeypatch.setattr(host, "detect", lambda: adapter)


def test_contradictory_owner_name_blocks_before_roster_flying_or_evidence(monkeypatch):
    contradictory = member("dev", "sol2", "own", name="other-sol2", address="t-dev-sol2")
    valid_own = member("dev", "sol2", "own", address="t-dev-sol2")
    foreign = member("other", "sol2", "foreign")
    adapter = FakeAdapter(contradictory, [valid_own, foreign])
    install_adapter(monkeypatch, adapter)
    flying_calls = []
    evidence_calls = []
    monkeypatch.setattr("hx.fly.status", lambda *args, **kwargs: flying_calls.append((args, kwargs)) or {"unknown": False})
    monkeypatch.setattr(busy_minutes, "load_evidence", lambda **kwargs: evidence_calls.append(kwargs) or ([], []))

    team = busy_minutes.verified_own_team()
    roster = busy_minutes.load_roster()
    import io
    from unittest import mock
    from hx import __main__ as cli
    out = io.StringIO()
    with mock.patch("sys.stdout", out):
        assert cli.main(["split", "--json", "--timezone", "UTC"]) == 0

    assert team is None
    assert roster["sol2"].get("session_id") is None
    assert adapter.member_calls == 0
    assert flying_calls == []
    assert evidence_calls == []


@pytest.mark.parametrize("team,role", [("dev", "sol2"), ("dev-team", "astra-deep")])
def test_positive_exact_owner_survives_either_member_order(monkeypatch, team, role):
    own = member(team, role, "own")
    foreign = member("other", role, "foreign")
    for members in ([own, foreign], [foreign, own]):
        adapter = FakeAdapter(own, members)
        install_adapter(monkeypatch, adapter)
        monkeypatch.setattr("hx.fly.status", lambda *args, **kwargs: {"holder": None, "unknown": False})
        assert busy_minutes.verified_own_team() == team
        assert busy_minutes.load_roster()[role].get("session_id") == "own"


def hc_row(name: str, address: str, *, team: str = "dev", role: str = "sol2",
           pid: int = 10, created_ms: int = 2, app: str = "codex") -> dict:
    return {
        "address": address,
        "name": name,
        "pid": pid,
        "created_ms": created_ms,
        "labels": {"team": team, "role": role},
        "status": {"app": app, "state": "idle"},
        "cwd": "synthetic",
        "title": "",
    }


def install_hc(monkeypatch, rows: list[dict], details: dict[str, dict | None]):
    def fake_run(args, exe=None):
        if args[:2] == ["ls", "--json"]:
            return {"terminals": [dict(row) for row in rows]}
        address = args[1]
        detail = details.get(address)
        return dict(detail) if isinstance(detail, dict) else None

    monkeypatch.setattr(collect_mod, "_run_hc", fake_run)
    monkeypatch.setattr(host, "_process_parents", lambda: {10: 0})


def test_conflicting_hc_name_never_reaches_binding_but_valid_control_does(monkeypatch):
    conflict = hc_row("other-sol2", "t-foreign")
    valid = hc_row("dev-sol2", "t-valid")
    rows = [conflict, valid]
    details = {"t-foreign": conflict, "t-valid": valid}
    install_hc(monkeypatch, rows, details)
    calls = []

    def binding_spy(raw, parents, msys=None):
        calls.append(str(raw.get("address") or ""))
        return ("foreign-session" if raw.get("address") == "t-foreign" else "valid-session", "spy")

    monkeypatch.setattr(host, "_hc_binding", binding_spy)
    workers = collect_mod.read_hc_workers(trusted_team="dev")
    by_address = {worker["terminal"]: worker for worker in workers}

    assert calls == ["t-valid"]
    assert by_address["t-foreign"].get("session_id") is None
    assert by_address["t-foreign"]["name"] == "other-sol2"
    assert by_address["t-valid"].get("session_id") == "valid-session"


@pytest.mark.parametrize("mutation", [
    lambda row: row.update({"name": "other-sol2"}),
    lambda row: row["labels"].update({"team": "dev-team"}),
    lambda row: row["labels"].update({"role": "opencode"}),
    lambda row: row.update({"pid": 11}),
    lambda row: row.update({"created_ms": 3}),
    lambda row: row.update({"address": "t-other"}),
    lambda row: row["status"].update({"app": "opencode"}),
])
def test_conflicting_fresh_detail_rejects_before_binding(monkeypatch, mutation):
    listed = hc_row("dev-sol2", "t-valid")
    detail = hc_row("dev-sol2", "t-valid")
    mutation(detail)
    install_hc(monkeypatch, [listed], {"t-valid": detail})
    calls = []
    monkeypatch.setattr(host, "_hc_binding", lambda *args: calls.append(args) or ("valid-session", "spy"))
    workers = collect_mod.read_hc_workers(trusted_team="dev")

    assert calls == []
    assert workers[0].get("session_id") is None


def test_missing_failed_duplicate_and_prefix_cases_reject_before_binding(monkeypatch):
    valid = hc_row("dev-sol2", "t-valid")
    missing = hc_row("dev-sol1", "t-missing", role="sol1")
    duplicate_a = hc_row("dev-astra", "t-a", role="astra")
    duplicate_b = hc_row("dev-astra", "t-b", role="astra")
    prefix = hc_row("dev-team-sol2", "t-prefix", team="dev-team")
    rows = [valid, missing, duplicate_a, duplicate_b, prefix]
    details = {"t-valid": valid, "t-a": duplicate_a, "t-b": duplicate_b, "t-prefix": prefix}
    install_hc(monkeypatch, rows, details)
    calls = []
    monkeypatch.setattr(host, "_hc_binding", lambda raw, *args: calls.append(raw.get("address")) or ("valid-session", "spy"))
    workers = collect_mod.read_hc_workers(trusted_team="dev")
    by_address = {worker["terminal"]: worker for worker in workers}

    assert calls == ["t-valid"]
    assert by_address["t-missing"].get("session_id") is None
    assert by_address["t-a"].get("session_id") is None
    assert by_address["t-b"].get("session_id") is None
    assert by_address["t-prefix"].get("session_id") is None


def test_compound_role_valid_control_reaches_binding(monkeypatch):
    valid = hc_row("dev-team-astra-deep", "t-deep", team="dev-team", role="astra-deep")
    install_hc(monkeypatch, [valid], {"t-deep": valid})
    calls = []
    monkeypatch.setattr(host, "_hc_binding", lambda raw, *args: calls.append(raw.get("address")) or ("deep-session", "spy"))
    workers = collect_mod.read_hc_workers(trusted_team="dev-team")

    assert calls == ["t-deep"]
    assert workers[0].get("session_id") == "deep-session"


def test_raw_hc_adapter_never_binds_foreign_members(monkeypatch):
    import subprocess

    own = member("dev", "sol2", "own", address="t-own", pid=10, created_ms=2)
    foreign = member("other", "sol2", "foreign", address="t-foreign", pid=10, created_ms=2)

    def detail_from(member_row):
        return {
            "address": member_row["address"], "name": member_row["name"],
            "pid": member_row["pid"], "created_ms": member_row["created_ms"],
            "labels": {"team": member_row["team"], "role": member_row["role"]},
            "status": {"app": member_row["kind"], "state": "idle"},
            "cwd": "", "title": "",
        }

    details = {row["address"]: detail_from(row) for row in (own, foreign)}

    class RawAdapter(FakeAdapter):
        def _run(self, *args, timeout=30):
            if args[:2] == ("ls", "--json"):
                import json
                return subprocess.CompletedProcess(["hc"], 0, json.dumps({"terminals": [{"address": "t-own"}, {"address": "t-foreign"}]}), "")
            raise AssertionError(args)

        def _detail(self, address):
            return dict(details[address])

    adapter = RawAdapter(own, [])
    install_adapter(monkeypatch, adapter)
    monkeypatch.setattr("hx.fly.status", lambda *args, **kwargs: {"holder": None, "unknown": False})
    monkeypatch.setattr(host, "_process_parents", lambda: {10: 0})
    calls = []
    monkeypatch.setattr(host, "_hc_binding", lambda raw, *args: calls.append(raw.get("address")) or ("own", "spy"))
    roster = busy_minutes.load_roster()

    assert adapter.member_calls == 0
    assert calls == ["t-own"]
    assert roster["sol2"].get("session_id") == "own"


def test_list_side_conflicts_service_rows_and_duplicate_addresses_reject_before_binding(monkeypatch):
    valid = hc_row("dev-sol2", "t-valid")
    stale_listed = dict(valid, pid=11)
    team_conflict = dict(valid, labels={"team": "other", "role": "sol2"})
    service = hc_row("dev-sol1", "t-service", role="sol1")
    service["labels"]["service"] = "board"
    duplicate_a = hc_row("dev-astra", "t-dupe", role="astra")
    duplicate_b = hc_row("dev-astra", "t-dupe", role="astra")
    rows = [valid, stale_listed, team_conflict, service, duplicate_a, duplicate_b]
    # Distinct addresses exercise independent rejection; t-valid remains the positive control.
    stale_listed["address"] = "t-stale"
    team_conflict["address"] = "t-team-conflict"
    details = {
        "t-valid": valid,
        "t-stale": hc_row("dev-sol2", "t-stale"),
        "t-team-conflict": hc_row("dev-sol2", "t-team-conflict"),
        "t-service": service,
        "t-dupe": duplicate_a,
    }
    install_hc(monkeypatch, rows, details)
    calls = []
    monkeypatch.setattr(host, "_hc_binding", lambda raw, *args: calls.append(raw.get("address")) or ("valid-session", "spy"))
    workers = collect_mod.read_hc_workers(trusted_team="dev")
    by_address = {worker["terminal"]: worker for worker in workers}

    assert calls == ["t-valid"]
    assert by_address["t-stale"].get("session_id") is None
    assert by_address["t-team-conflict"].get("session_id") is None
    assert "t-service" not in by_address
    assert by_address["t-dupe"].get("session_id") is None


def test_missing_raw_name_preserves_display_but_not_evidence_authority(monkeypatch):
    listed = hc_row("dev-sol2", "t-valid")
    detail = hc_row("dev-sol2", "t-valid")
    detail["name"] = None
    install_hc(monkeypatch, [listed], {"t-valid": detail})
    calls = []
    monkeypatch.setattr(host, "_hc_binding", lambda raw, *args: calls.append(raw.get("address")) or ("valid-session", "spy"))
    workers = collect_mod.read_hc_workers(trusted_team="dev")

    assert calls == []
    assert workers[0]["name"] == "dev-sol2"
    assert workers[0].get("session_id") is None
