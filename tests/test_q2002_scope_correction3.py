"""Q-2002 correction 3: raw HcHost owner proof precedes any binding access."""

import copy
import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from hx import busy_minutes, fly, host


def owner_detail(name="dev-sol2", *, team="dev", role="sol2", address="t-own"):
    return {
        "name": name,
        "address": address,
        "labels": {"team": team, "role": role},
        "pid": 10,
        "created_ms": 2,
        "status": {"app": "codex", "state": "idle"},
        "cwd": "synthetic",
        "state": "live",
    }


class SyntheticHcHost(host.HcHost):
    def __init__(self, detail, rows=None):
        super().__init__("t-own")
        self.fixture = detail
        self.rows = rows if rows is not None else [{"address": "t-own"}]
        self.detail_calls = []
        self.run_calls = []

    def _detail(self, terminal):
        self.detail_calls.append(terminal)
        if terminal != "t-own":
            raise ValueError("synthetic terminal missing")
        return copy.deepcopy(self.fixture)

    def _run(self, *args, timeout=30):
        self.run_calls.append(args)
        if args == ("ls", "--json"):
            return subprocess.CompletedProcess(
                args, 0, stdout=json.dumps({"terminals": copy.deepcopy(self.rows)}), stderr="")
        return subprocess.CompletedProcess(args, 1, stdout="", stderr="synthetic refusal")


def install_hc_owner(monkeypatch, detail, *, rows=None, ancestry=True):
    adapter = SyntheticHcHost(detail, rows)
    monkeypatch.setattr(host, "detect", lambda: adapter)
    monkeypatch.setattr(host, "_process_parents", lambda: {})

    class HarmlessMsys:
        def get(self):
            return {}

    monkeypatch.setattr(host, "_MsysParents", HarmlessMsys)
    monkeypatch.setattr(
        host, "_is_descendant_with_msys",
        lambda pid, ancestor, parents, msys=None: ancestry,
    )
    binding_calls = []

    def binding(raw, *args):
        binding_calls.append(str(raw.get("name") or ""))
        return "foreign-session", "synthetic"

    monkeypatch.setattr(host, "_hc_binding", binding)
    flying_calls = []

    def flying(*args):
        flying_calls.append(args)
        return {"holder": None, "unknown": False}

    monkeypatch.setattr(fly, "status", flying)
    return adapter, binding_calls, flying_calls


def assert_untrusted_without_dependent_reads(adapter, binding_calls, flying_calls):
    assert busy_minutes.verified_own_team() is None
    roster = busy_minutes.load_roster()
    assert binding_calls == []
    assert adapter.run_calls == []
    assert flying_calls == []
    assert all(not spec.get("session_id") for spec in roster.values())


def test_contradictory_raw_owner_never_normalizes_or_reads_binding(monkeypatch):
    adapter, binding_calls, flying_calls = install_hc_owner(
        monkeypatch, owner_detail("other-sol2"), ancestry=True)

    assert_untrusted_without_dependent_reads(adapter, binding_calls, flying_calls)


def test_failed_owner_ancestry_never_reads_binding_in_rejection_diagnostic(monkeypatch):
    adapter, binding_calls, flying_calls = install_hc_owner(
        monkeypatch, owner_detail("dev-sol2"), ancestry=False)

    assert_untrusted_without_dependent_reads(adapter, binding_calls, flying_calls)


@pytest.mark.parametrize("mutate", [
    lambda row: row.update({"state": "finished"}),
    lambda row: row.update({"address": "t-other"}),
    lambda row: row.update({"pid": None}),
    lambda row: row.update({"pid": True}),
    lambda row: row.update({"created_ms": None}),
    lambda row: row.update({"created_ms": True}),
    lambda row: row.update({"name": None}),
    lambda row: row.update({"name": "dev"}),
    lambda row: row.update({"labels": {}}),
    lambda row: row.update({"labels": {"team": "dev!", "role": "sol2"}}),
    lambda row: row.update({"status": {"app": "wrong-provider", "state": "idle"}}),
])
def test_missing_or_malformed_owner_proof_is_untrusted_before_binding(monkeypatch, mutate):
    detail = owner_detail()
    mutate(detail)
    adapter, binding_calls, flying_calls = install_hc_owner(monkeypatch, detail, ancestry=True)

    assert_untrusted_without_dependent_reads(adapter, binding_calls, flying_calls)


def test_valid_raw_owner_authorizes_actual_roster_binding(monkeypatch):
    adapter, binding_calls, flying_calls = install_hc_owner(
        monkeypatch, owner_detail(), ancestry=True)

    team = busy_minutes.verified_own_team()
    roster = busy_minutes.load_roster()

    assert team == "dev"
    assert binding_calls == ["dev-sol2"]
    assert adapter.run_calls == [("ls", "--json")]
    assert len(flying_calls) == 1
    assert roster["sol2"]["session_id"] == "foreign-session"
    assert roster["sol2"]["address"] == "t-own"


def test_hyphenated_team_and_compound_role_owner_control(monkeypatch):
    detail = owner_detail(
        "dev-team-astra-deep", team="dev-team", role="astra-deep")
    adapter, binding_calls, flying_calls = install_hc_owner(
        monkeypatch, detail, ancestry=True)

    assert busy_minutes.verified_own_team() == "dev-team"
    roster = busy_minutes.load_roster()

    assert binding_calls == ["dev-team-astra-deep"]
    assert roster["astra-deep"]["session_id"] == "foreign-session"


def test_contradictory_hyphenated_compound_owner_is_rejected_before_binding(monkeypatch):
    detail = owner_detail(
        "other-team-astra-deep", team="dev-team", role="astra-deep")
    adapter, binding_calls, flying_calls = install_hc_owner(
        monkeypatch, detail, ancestry=True)

    assert_untrusted_without_dependent_reads(adapter, binding_calls, flying_calls)
