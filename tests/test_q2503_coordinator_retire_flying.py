from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import pytest

from hx import board, coordinator, host, say, say_routing, team_structure, usage
from hx.__main__ import _build_parser


POLICY = {
    "team_prefix": "dev-",
    "lead_role": "lead",
    "seat_name_compound_roles": ["sol-orch", "astra-deep"],
    "coordinator": {
        "role": "sol-orch",
        "aliases": ["astra"],
        "alias_window_seconds": 604800,
    },
    "team_v1": {
        "sol-orch": {"kind": "codex", "model": "gpt-6.3-astra", "space": "Leads"},
        "astra-deep": {"kind": "codex", "model": "gpt-6.3-astra", "effort": "high", "space": "Leads"},
        "sol1": {"kind": "codex", "space": "Pod 1", "cloud": "cloud1"},
        "cloud1": {"kind": "devin", "space": "Pod 1", "slot": "DEVIN-CLOUD-02", "parent": "sol1"},
        "devin1": {"kind": "devin", "pod": "1", "parent": "sol1", "space": "Pod 1"},
        "opencode1": {"kind": "opencode", "pod": "1", "parent": "sol1", "space": "Pod 1"},
        "sol2": {"kind": "codex", "space": "Pod 2", "cloud": "cloud2"},
        "cloud2": {"kind": "devin", "space": "Pod 2", "slot": "DEVIN-CLOUD-01", "parent": "sol2"},
        "devin2": {"kind": "devin", "pod": "2", "parent": "sol2", "space": "Pod 2"},
        "opencode2": {"kind": "opencode", "pod": "2", "parent": "sol2", "space": "Pod 2"},
    },
    "context": {"lead_peer": "sol-orch"},
}


def _member(role: str, address: str = "t1") -> host.Member:
    return host.Member(
        name=f"dev-{role}", team="dev", role=role, kind="codex", status="idle",
        cwd="C:\\repo", address=address, session_id=f"ses-{role}",
        session_reason="synthetic verified binding", focused=None, turn=1,
        created_ms=1000, pid=500)


@pytest.fixture
def alias_state(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    path = tmp_path / "state" / "coordinator-alias.json"
    monkeypatch.setenv("HX_COORDINATOR_ALIAS_PATH", str(path))
    return path


def test_policy_defines_canonical_coordinator_and_no_flying_seat() -> None:
    policy = json.loads((Path(__file__).resolve().parents[1] / "policy.json").read_text(encoding="utf-8"))
    assert policy["coordinator"]["role"] == "sol-orch"
    assert policy["coordinator"]["alias_window_seconds"] == 604800
    assert policy["seat_name_compound_roles"] == ["sol-orch", "astra-deep"]
    assert "sol-orch" in policy["team_v1"]
    assert "astra" not in policy["team_v1"]
    assert "astra-deep" in policy["team_v1"]
    assert "opencode" not in policy["team_v1"]
    assert {"opencode1", "opencode2"} <= set(policy["team_v1"])
    assert policy["context"]["lead_peer"] == "sol-orch"


def test_alias_fails_closed_before_activation_and_when_state_unreadable(alias_state: Path) -> None:
    sender = _member("sol1")
    with pytest.raises(ValueError, match="sol-orch"):
        say_routing.resolve(sender, "astra", {"dev-sol-orch": _member("sol-orch")})
    alias_state.parent.mkdir(parents=True, exist_ok=True)
    alias_state.write_text("{broken", encoding="utf-8")
    with pytest.raises(ValueError, match="not active|invalid|unreadable"):
        coordinator.resolve_target("dev", "dev-astra", policy=POLICY)


def test_alias_window_before_at_and_after_expiry(alias_state: Path) -> None:
    start = dt.datetime(2026, 12, 22, 12, 0, tzinfo=dt.timezone.utc)
    activated = coordinator.activate_alias("dev", policy=POLICY, now=start, activated_by="dev-lead")
    assert activated["active"] is True
    assert activated["expires_at"] == (start + dt.timedelta(days=7)).isoformat()
    assert "sol-orch" in activated["notice"] and activated["expires_at"] in activated["notice"]

    before = coordinator.alias_status("dev", policy=POLICY, now=start - dt.timedelta(seconds=1))
    assert before["active"] is False and before["state"] == "before-start"
    active = coordinator.alias_status("dev", policy=POLICY, now=start)
    assert active["active"] is True
    edge = coordinator.alias_status("dev", policy=POLICY, now=start + dt.timedelta(days=7))
    assert edge["active"] is False and edge["state"] == "expired"
    assert "sol-orch" in edge["notice"] and edge["expires_at"] in edge["notice"]
    after = coordinator.alias_status("dev", policy=POLICY, now=start + dt.timedelta(days=8))
    assert after["active"] is False and after["state"] == "expired"
    with pytest.raises(ValueError, match="expired.*sol-orch|sol-orch.*expired"):
        coordinator.resolve_target("dev", "astra", policy=POLICY, now=start + dt.timedelta(days=7))


def test_repeated_activation_is_idempotent_and_never_extends_the_original_window(alias_state: Path) -> None:
    start = dt.datetime(2026, 12, 22, 12, 0, tzinfo=dt.timezone.utc)
    first = coordinator.activate_alias("dev", policy=POLICY, now=start, activated_by="dev-lead")
    original = alias_state.read_bytes()
    later = coordinator.activate_alias(
        "dev", policy=POLICY, now=start + dt.timedelta(days=2), activated_by="dev-sol-orch")
    assert later["active"] is True
    assert later["expires_at"] == first["expires_at"] == activated_expiry(start)
    assert later["activated_at"] == start.isoformat()
    assert alias_state.read_bytes() == original


@pytest.mark.parametrize("delay", [dt.timedelta(days=7), dt.timedelta(days=8)])
def test_activation_at_or_after_expiry_refuses_and_retains_original_expiry(
    alias_state: Path, delay: dt.timedelta,
) -> None:
    start = dt.datetime(2026, 12, 22, 12, 0, tzinfo=dt.timezone.utc)
    coordinator.activate_alias("dev", policy=POLICY, now=start, activated_by="dev-lead")
    original = alias_state.read_bytes()
    with pytest.raises(ValueError, match="expired.*sol-orch|sol-orch.*expired"):
        coordinator.activate_alias(
            "dev", policy=POLICY, now=start + delay, activated_by="dev-sol-orch")
    assert alias_state.read_bytes() == original
    status = coordinator.alias_status("dev", policy=POLICY, now=start + delay)
    assert status["active"] is False and status["state"] == "expired"
    assert status["expires_at"] == activated_expiry(start)


@pytest.mark.parametrize("content", [
    "{broken",
    "[]",
    json.dumps({"kind": "hx-coordinator-alias", "team": "dev"}),
    json.dumps({
        "kind": "hx-coordinator-alias", "team": "dev", "canonical_role": "sol-orch",
        "aliases": ["astra"], "window_seconds": 604800,
        "activated_at": "not-a-time", "expires_at": "also-not-a-time",
    }),
])
def test_malformed_existing_state_refuses_activation_without_rewrite(
    alias_state: Path, content: str,
) -> None:
    alias_state.parent.mkdir(parents=True, exist_ok=True)
    alias_state.write_text(content, encoding="utf-8")
    original = alias_state.read_bytes()
    start = dt.datetime(2026, 12, 22, 12, 0, tzinfo=dt.timezone.utc)
    with pytest.raises(ValueError, match="refusing|use sol-orch|unreadable|invalid"):
        coordinator.activate_alias("dev", policy=POLICY, now=start, activated_by="dev-lead")
    assert alias_state.read_bytes() == original


def test_old_and_new_coordinator_inputs_resolve_to_same_live_identity(alias_state: Path, capsys) -> None:
    start = dt.datetime(2026, 12, 22, 12, 0, tzinfo=dt.timezone.utc)
    coordinator.activate_alias("dev", policy=POLICY, now=start)
    members = {"dev-sol-orch": _member("sol-orch", "t11j"), "dev-astra-deep": _member("astra-deep", "t9z")}
    monkeypatch_now = start
    original = coordinator.resolve_target

    def fake_resolve(team, target, *, policy=None, now=None, path=None):
        return original(team, target, policy=policy, now=monkeypatch_now, path=path)

    say_routing.coordinator.resolve_target = fake_resolve
    try:
        for target in ("sol-orch", "dev-sol-orch", "astra", "dev-astra"):
            name, member = say_routing.resolve(_member("sol1"), target, members)
            assert name == "dev-sol-orch" and member["address"] == "t11j"
        out = capsys.readouterr().err
        assert "sol-orch" in out and activated_expiry(start) in out
        name, member = say_routing.resolve(_member("sol1"), "astra-deep", members)
        assert name == "dev-astra-deep" and member["address"] == "t9z"
    finally:
        say_routing.coordinator.resolve_target = original


def activated_expiry(start: dt.datetime) -> str:
    return (start + dt.timedelta(days=7)).isoformat()


def test_alias_does_not_cross_team_or_rename_deep_astra(alias_state: Path) -> None:
    start = dt.datetime(2026, 12, 22, 12, 0, tzinfo=dt.timezone.utc)
    coordinator.activate_alias("dev", policy=POLICY, now=start)
    target, notice = coordinator.resolve_target("dev", "astra-deep", policy=POLICY, now=start)
    assert target == "astra-deep" and notice is None
    target, notice = coordinator.resolve_target("dev", "other-astra", policy=POLICY, now=start)
    assert target == "other-astra" and notice is None


def test_v1_seats_detect_sol_orch_and_keep_independent_pod_opencode_builders() -> None:
    seats = team_structure.v1_seats(POLICY, ["sol-orch", "sol1", "sol2"])
    assert "sol-orch" in seats and "astra-deep" in seats
    builders = team_structure.builder_seats(POLICY)
    assert {"devin1", "opencode1", "devin2", "opencode2"} <= set(builders)
    assert "opencode" not in builders


def test_retired_flying_role_and_legacy_astra_have_no_route() -> None:
    roster = {f"dev-{role}": _member(role) for role in ("sol-orch", "astra", "opencode", "sol1")}
    policy = {**POLICY}
    refusal = say_routing._v1_route_refusal(
        roster["dev-sol1"], roster["dev-opencode"], "coordinate", policy, roster)
    assert refusal and "retired" in refusal
    refusal = say_routing._v1_route_refusal(
        roster["dev-sol1"], roster["dev-astra"], "coordinate", policy, roster)
    assert refusal and "sol-orch" in refusal


def test_fly_cli_is_retired_and_board_has_no_flying_row() -> None:
    parser = _build_parser()
    subparsers = next(action for action in parser._actions if action.dest == "command")
    assert "fly" not in subparsers.choices
    assert "alias" in subparsers.choices
    output = board.render_tui({"team_hierarchy": {"free_gb": 4.0, "spaces": []}})
    assert "Flying seat" not in output
    assert "4.00 GB free RAM" in output


def test_alias_command_runs_from_the_command_line(monkeypatch, tmp_path, capsys):
    """The command itself, not only the coordinator module behind it."""
    import json
    import types

    from hx import __main__ as cli

    lead = {"name": "dev-lead", "team": "dev", "role": "lead"}
    monkeypatch.setattr(cli.host, "detect", lambda: types.SimpleNamespace(own=lambda: lead))
    seen = []
    for name in ("alias_status", "activate_alias"):
        monkeypatch.setattr(cli.coordinator, name,
                            lambda team, _n=name, **_: seen.append((_n, team)) or {"active": True})
    assert cli.main(["alias", "status", "--team", "dev"]) == 0
    assert cli.main(["alias", "activate", "--team", "dev"]) == 0
    assert seen == [("alias_status", "dev"), ("activate_alias", "dev")]
    assert "active" in capsys.readouterr().out
