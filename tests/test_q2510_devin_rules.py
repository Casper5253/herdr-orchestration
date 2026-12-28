from __future__ import annotations

import json
import shutil
import textwrap
from pathlib import Path

import pytest

from hx import boundary, devin, host, say, say_intent, say_receipts, usage
from screen_helpers import screen_text
from hx.__main__ import main


def _permissions_config() -> dict:
    return {
        "permissions": {
            "allow": ["read", "grep", "edit", "exec", "mcp__jotarium__*"],
            "deny": [
                "Exec(git push)",
                "Exec(herdr)",
                "Exec(hx route)",
                "Write(.env*)",
                "Read(~/.ssh/**)",
            ],
        },
        "setup_state": {"org_token": "secret-value-not-for-rules"},
    }


def _write_config(tmp_path: Path, name: str = "dev-devin", config: dict | None = None) -> Path:
    state = tmp_path / name
    state.mkdir(parents=True, exist_ok=True)
    path = state / "config.json"
    path.write_text("// pane copy keeps template comments\n" + json.dumps(config or _permissions_config()),
                    encoding="utf-8")
    return path


def _write_template_config(tmp_path: Path, name: str) -> Path:
    state = tmp_path / name
    state.mkdir(parents=True, exist_ok=True)
    path = state / "config.json"
    path.write_bytes(devin.pane_config_template().read_bytes())
    return path


def _auth_member(name: str, role: str | None = None, kind: str = "codex",
                 status: str = "idle", address: str = "t1", **extra) -> host.Member:
    team = name.rsplit("-", 1)[0]
    member = host.Member(
        name=name, team=team, role=role or name.rsplit("-", 1)[-1],
        kind=kind, status=status, cwd="C:/repo", address=address,
        session_id=f"ses-{name}", session_reason="test binding", focused=None, turn=1,
        created_ms=1794205754477 + sum(ord(char) for char in name),
        pid=1000 + sum(ord(char) for char in name))
    member.update(extra)
    return member


class RulesHost:

    def __init__(self, own: host.Member | None, members: list[host.Member]):
        self._own = own
        self.members = members

    def own(self) -> host.Member | None:
        return self._own

    def team(self, prefix: str) -> dict[str, host.Member]:
        team = prefix.removesuffix("-")
        return {member["name"]: member for member in self.members if member.get("team") == team}


def _v1_rules_policy() -> dict:
    return {
        "team_prefix": "dev-",
        "lead_role": "lead",
        "team_v1": {
            "sol1": {"kind": "codex"},
            "sol2": {"kind": "codex"},
            "devin1": {"kind": "devin", "pod": "1", "parent": "sol1"},
            "devin2": {"kind": "devin", "pod": "2", "parent": "sol2"},
            "cloud1": {"kind": "devin", "slot": "DEVIN-CLOUD-02", "parent": "sol1"},
            "cloud2": {"kind": "devin", "slot": "DEVIN-CLOUD-01", "parent": "sol2"},
        },
    }


def _install_rules_host(monkeypatch: pytest.MonkeyPatch, own: host.Member | None,
                        members: list[host.Member], policy: dict) -> None:
    monkeypatch.setattr(host, "detect", lambda: RulesHost(own, members))
    monkeypatch.setattr(usage, "load_policy", lambda: policy)


def _install_flat_lead(monkeypatch: pytest.MonkeyPatch, target_names: list[str] | None = None) -> None:
    lead = _auth_member("dev-claude", role="claude", kind="claude", address="t1")
    members = [lead]
    for index, name in enumerate(target_names or ["dev-devin"], start=2):
        members.append(_auth_member(name, kind=devin.PROVIDER, address=f"t{index}", process_mode="local"))
    _install_rules_host(monkeypatch, lead, members, {
        "team_prefix": "dev-", "lead_role": "claude", "team_v1": {},
    })


def test_generated_rules_copy_exact_permission_fields_without_secrets(tmp_path, monkeypatch):
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path))
    config = _permissions_config()
    _write_config(tmp_path, config=config)

    result = devin.write_pane_rules("dev-devin")
    path = Path(result["path"])
    text = path.read_text(encoding="utf-8")

    assert result["changed"] is True
    assert path == tmp_path / "dev-devin" / devin.PANE_RULES_FILE
    lines = text.splitlines()
    for rule in config["permissions"]["allow"] + config["permissions"]["deny"]:
        assert f"- `{rule}`" in lines
    positions = [lines.index(f"- `{rule}`") for rule in
                 config["permissions"]["allow"] + config["permissions"]["deny"]]
    assert positions == sorted(positions)
    assert "secret-value-not-for-rules" not in text
    assert "org_token" not in text
    assert not list(path.parent.glob("*.tmp"))
    assert devin.write_pane_rules("dev-devin")["changed"] is False


def test_changed_permission_config_regenerates_the_rules_file(tmp_path, monkeypatch):
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path))
    config = _permissions_config()
    config_path = _write_config(tmp_path, config=config)
    first = devin.write_pane_rules("dev-devin")
    first_text = Path(first["path"]).read_text(encoding="utf-8")

    config["permissions"]["deny"].insert(0, "Exec(hx ocrun)")
    config_path.write_text(json.dumps(config), encoding="utf-8")
    second = devin.write_pane_rules("dev-devin")
    second_text = Path(second["path"]).read_text(encoding="utf-8")

    assert second["changed"] is True
    assert second_text != first_text
    assert "- `Exec(hx ocrun)`" in second_text.splitlines()
    assert second_text.index("- `Exec(git push)`") > second_text.index("- `Exec(hx ocrun)`")


def test_rules_write_dry_run_reports_change_without_mutating(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path))
    _install_flat_lead(monkeypatch)
    config_path = _write_config(tmp_path)
    before = config_path.read_bytes()

    assert main(["devin-rules", "write", "dev-devin", "--dry-run", "--json"]) == 0
    rows = json.loads(capsys.readouterr().out)

    assert rows[0]["changed"] is True
    assert rows[0]["written"] is False
    assert not (tmp_path / "dev-devin" / devin.PANE_RULES_FILE).exists()
    assert config_path.read_bytes() == before


def test_devin_rules_write_all_regenerates_every_configured_pane(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path))
    _install_flat_lead(monkeypatch, ["dev-devin", "dev-devin2"])
    _write_config(tmp_path, "dev-devin")
    _write_config(tmp_path, "dev-devin2")

    assert main(["devin-rules", "write", "--all", "--json"]) == 0
    rows = json.loads(capsys.readouterr().out)

    assert [row["name"] for row in rows] == ["dev-devin", "dev-devin2"]
    assert all(row["written"] for row in rows)
    assert (tmp_path / "dev-devin" / devin.PANE_RULES_FILE).exists()
    assert (tmp_path / "dev-devin2" / devin.PANE_RULES_FILE).exists()


def test_manual_rules_write_denies_an_unknown_caller(tmp_path, monkeypatch):
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path))
    _write_config(tmp_path)
    _install_rules_host(monkeypatch, None, [], {"team_prefix": "dev-", "lead_role": "claude"})

    assert main(["devin-rules", "write", "dev-devin"]) == 1

    assert not (tmp_path / "dev-devin" / devin.PANE_RULES_FILE).exists()


def test_manual_rules_write_denies_a_nonlead(tmp_path, monkeypatch):
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path))
    _write_config(tmp_path)
    worker = _auth_member("dev-opencode1", role="opencode1", kind="opencode", address="t8")
    target = _auth_member("dev-devin", kind=devin.PROVIDER, address="t9", process_mode="local")
    _install_rules_host(monkeypatch, worker, [worker, target], {
        "team_prefix": "dev-", "lead_role": "claude", "team_v1": {},
    })

    assert main(["devin-rules", "write", "dev-devin"]) == 1

    assert not (tmp_path / "dev-devin" / devin.PANE_RULES_FILE).exists()


def test_manual_rules_write_denies_the_wrong_pod_seat(tmp_path, monkeypatch):
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path))
    _write_config(tmp_path, "dev-devin2")
    sol1 = _auth_member("dev-sol1", role="sol1", address="t10")
    target = _auth_member("dev-devin2", role="devin2", kind=devin.PROVIDER,
                          address="t11", process_mode="local")
    _install_rules_host(monkeypatch, sol1, [sol1, target], _v1_rules_policy())

    assert main(["devin-rules", "write", "dev-devin2"]) == 1

    assert not (tmp_path / "dev-devin2" / devin.PANE_RULES_FILE).exists()


def test_manual_rules_write_denies_the_owning_pod_lead_for_an_existing_pane(tmp_path, monkeypatch):
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path))
    _write_config(tmp_path, "dev-devin2")
    sol2 = _auth_member("dev-sol2", role="sol2", address="t12")
    target = _auth_member("dev-devin2", role="devin2", kind=devin.PROVIDER,
                          address="t13", process_mode="local")
    _install_rules_host(monkeypatch, sol2, [sol2, target], _v1_rules_policy())

    assert main(["devin-rules", "write", "dev-devin2"]) == 1

    assert not (tmp_path / "dev-devin2" / devin.PANE_RULES_FILE).exists()


def test_manual_rules_write_allows_the_owning_pod_lead_only_before_the_pane_is_live(tmp_path, monkeypatch):
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path))
    _write_config(tmp_path, "dev-devin2")
    sol2 = _auth_member("dev-sol2", role="sol2", address="t12")
    _install_rules_host(monkeypatch, sol2, [sol2], _v1_rules_policy())

    assert main(["devin-rules", "write", "dev-devin2"]) == 0

    assert (tmp_path / "dev-devin2" / devin.PANE_RULES_FILE).exists()


def test_manual_rules_write_allows_the_verified_team_lead(tmp_path, monkeypatch):
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path))
    _write_config(tmp_path, "dev-devin2")
    lead = _auth_member("dev-lead", role="lead", kind="claude", address="t14")
    target = _auth_member("dev-devin2", role="devin2", kind=devin.PROVIDER,
                          address="t15", process_mode="local")
    _install_rules_host(monkeypatch, lead, [lead, target], _v1_rules_policy())

    assert main(["devin-rules", "write", "dev-devin2"]) == 0

    assert (tmp_path / "dev-devin2" / devin.PANE_RULES_FILE).exists()


def test_manual_rules_write_denies_a_rebound_caller_identity(tmp_path, monkeypatch):
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path))
    _write_config(tmp_path, "dev-devin2")
    lead = _auth_member("dev-lead", role="lead", kind="claude", address="t14")
    roster_lead = dict(lead)
    roster_lead["pid"] = int(lead["pid"]) + 1
    target = _auth_member("dev-devin2", role="devin2", kind=devin.PROVIDER,
                          address="t15", process_mode="local")
    _install_rules_host(monkeypatch, lead, [roster_lead, target], _v1_rules_policy())

    assert main(["devin-rules", "write", "dev-devin2"]) == 1

    assert not (tmp_path / "dev-devin2" / devin.PANE_RULES_FILE).exists()


@pytest.mark.parametrize("field", ["address", "session_id"])
def test_manual_rules_write_denies_a_nonunique_caller_binding(tmp_path, monkeypatch, field):
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path))
    _write_config(tmp_path, "dev-devin2")
    lead = _auth_member("dev-lead", role="lead", kind="claude", address="t14")
    other = _auth_member("dev-sol1", role="sol1", address="t16")
    other[field] = lead[field]
    target = _auth_member("dev-devin2", role="devin2", kind=devin.PROVIDER,
                          address="t15", process_mode="local")
    _install_rules_host(monkeypatch, lead, [lead, other, target], _v1_rules_policy())

    assert main(["devin-rules", "write", "dev-devin2"]) == 1

    assert not (tmp_path / "dev-devin2" / devin.PANE_RULES_FILE).exists()


@pytest.mark.parametrize("override", [
    {"kind": "unknown"},
    {"role": "devin1"},
    {"process_mode": "cloud"},
])
def test_manual_rules_write_denies_a_wrong_or_unknown_existing_pane(tmp_path, monkeypatch, override):
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path))
    _write_config(tmp_path, "dev-devin2")
    lead = _auth_member("dev-lead", role="lead", kind="claude", address="t14")
    values = dict(kind=devin.PROVIDER, role="devin2", process_mode="local")
    values.update(override)
    target = _auth_member("dev-devin2", address="t15", **values)
    _install_rules_host(monkeypatch, lead, [lead, target], _v1_rules_policy())

    assert main(["devin-rules", "write", "dev-devin2"]) == 1

    assert not (tmp_path / "dev-devin2" / devin.PANE_RULES_FILE).exists()


def test_manual_rules_write_denies_a_target_outside_the_caller_team(tmp_path, monkeypatch):
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path))
    _write_config(tmp_path, "hx-devin2")
    lead = _auth_member("dev-lead", role="lead", kind="claude", address="t14")
    _install_rules_host(monkeypatch, lead, [lead], _v1_rules_policy())

    assert main(["devin-rules", "write", "hx-devin2"]) == 1

    assert not (tmp_path / "hx-devin2" / devin.PANE_RULES_FILE).exists()


def test_launcher_initialization_allows_a_configured_pane_before_it_is_live(tmp_path, monkeypatch):
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path))
    _write_config(tmp_path, "dev-devin2")
    lead = _auth_member("dev-lead", role="lead", kind="claude", address="t14")
    sol2 = _auth_member("dev-sol2", role="sol2", address="t12")
    _install_rules_host(monkeypatch, lead, [lead, sol2], _v1_rules_policy())

    assert main(["devin-rules", "write", "dev-devin2"]) == 0

    assert (tmp_path / "dev-devin2" / devin.PANE_RULES_FILE).exists()


def test_legacy_launcher_initialization_allows_the_flat_devin_seat_before_it_is_live(tmp_path, monkeypatch):
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path))
    _write_config(tmp_path)
    lead = _auth_member("dev-claude", role="claude", kind="claude", address="t1")
    _install_rules_host(monkeypatch, lead, [lead], {
        "team_prefix": "dev-", "lead_role": "claude", "team_v1": {},
    })

    assert main(["devin-rules", "write", "dev-devin"]) == 0

    assert (tmp_path / "dev-devin" / devin.PANE_RULES_FILE).exists()


@pytest.mark.parametrize("host_case", ["no-live-host", "unlabeled-shell"])
def test_cold_launch_init_actual_invocation_initializes_exact_config_and_rules(
        tmp_path, monkeypatch, capsys, host_case):
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path))
    if host_case == "no-live-host":
        monkeypatch.setattr(host, "detect", lambda: None)
    else:
        _install_rules_host(monkeypatch, None, [], _v1_rules_policy())
    monkeypatch.setattr(usage, "load_policy", _v1_rules_policy)

    assert main(["devin-rules", "init", "dev-devin2", "--json"]) == 0
    rows = json.loads(capsys.readouterr().out)

    assert len(rows) == 1
    row = rows[0]
    config_path = tmp_path / "dev-devin2" / "config.json"
    rules_path = tmp_path / "dev-devin2" / devin.PANE_RULES_FILE
    assert row["written"] is True
    assert config_path.read_bytes() == devin.pane_config_template().read_bytes()
    config = devin._load_pane_config("dev-devin2")
    assert rules_path.read_text(encoding="utf-8") == devin.render_pane_rules("dev-devin2", config)
    assert "org_token" not in rules_path.read_text(encoding="utf-8")

    assert main(["devin-rules", "init", "dev-devin2", "--json"]) == 0
    second = json.loads(capsys.readouterr().out)[0]
    assert second["changed"] is False
    assert second["written"] is False


def test_cold_launch_init_supports_the_legacy_flat_devin_seat(tmp_path, monkeypatch):
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path))
    monkeypatch.setattr(host, "detect", lambda: None)
    monkeypatch.setattr(usage, "load_policy", lambda: {
        "team_prefix": "dev-", "lead_role": "claude", "team_v1": {},
    })

    assert main(["devin-rules", "init", "dev-devin"]) == 0

    assert (tmp_path / "dev-devin" / "config.json").exists()
    assert (tmp_path / "dev-devin" / devin.PANE_RULES_FILE).exists()


def test_cold_launch_init_refuses_an_existing_target_even_on_the_scoped_path(tmp_path, monkeypatch):
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path))
    state = tmp_path / "dev-devin2"
    state.mkdir()
    config_path = state / "config.json"
    rules_path = state / devin.PANE_RULES_FILE
    config_path.write_bytes(b"live provider setup state")
    rules_path.write_text("live pane rules\n", encoding="utf-8")
    target = _auth_member("dev-devin2", role="devin2", kind=devin.PROVIDER,
                          address="t15", process_mode="local")
    _install_rules_host(monkeypatch, None, [target], _v1_rules_policy())

    assert main(["devin-rules", "init", "dev-devin2"]) == 1

    assert config_path.read_bytes() == b"live provider setup state"
    assert rules_path.read_text(encoding="utf-8") == "live pane rules\n"


def test_cold_launch_init_fails_closed_when_the_live_roster_cannot_be_verified(tmp_path, monkeypatch):
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path))

    class BrokenHost:

        def team(self, prefix):
            raise RuntimeError("roster query failed")

    monkeypatch.setattr(host, "detect", lambda: BrokenHost())
    monkeypatch.setattr(usage, "load_policy", _v1_rules_policy)

    assert main(["devin-rules", "init", "dev-devin2"]) == 1

    assert not (tmp_path / "dev-devin2" / "config.json").exists()
    assert not (tmp_path / "dev-devin2" / devin.PANE_RULES_FILE).exists()


def test_cold_launch_init_refuses_a_cloud_or_unconfigured_seat(tmp_path, monkeypatch):
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path))
    monkeypatch.setattr(host, "detect", lambda: None)
    monkeypatch.setattr(usage, "load_policy", _v1_rules_policy)

    assert main(["devin-rules", "init", "dev-cloud1"]) == 1
    assert main(["devin-rules", "init", "dev-devin9"]) == 1

    assert not (tmp_path / "dev-cloud1" / "config.json").exists()
    assert not (tmp_path / "dev-devin9" / "config.json").exists()


def test_cold_launch_init_dry_run_reports_without_mutating(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path))
    monkeypatch.setattr(host, "detect", lambda: None)
    monkeypatch.setattr(usage, "load_policy", _v1_rules_policy)

    assert main(["devin-rules", "init", "dev-devin2", "--dry-run", "--json"]) == 0
    rows = json.loads(capsys.readouterr().out)

    assert rows[0]["changed"] is True
    assert rows[0]["written"] is False
    assert not (tmp_path / "dev-devin2" / "config.json").exists()
    assert not (tmp_path / "dev-devin2" / devin.PANE_RULES_FILE).exists()


def test_cold_launch_init_resets_stale_config_for_a_fresh_replacement_pane(tmp_path, monkeypatch):
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path))
    config_path = _write_template_config(tmp_path, "dev-devin2")
    config_path.write_bytes(config_path.read_bytes() + b"\n<!-- stale provider setup state -->\n")
    monkeypatch.setattr(host, "detect", lambda: None)
    monkeypatch.setattr(usage, "load_policy", _v1_rules_policy)

    assert main(["devin-rules", "init", "dev-devin2"]) == 0

    assert config_path.read_bytes() == devin.pane_config_template().read_bytes()
    assert (tmp_path / "dev-devin2" / devin.PANE_RULES_FILE).exists()


def test_launcher_initialization_still_denies_a_nonlead(tmp_path, monkeypatch):
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path))
    _write_config(tmp_path, "dev-devin2")
    worker = _auth_member("dev-opencode1", role="opencode1", kind="opencode", address="t8")
    _install_rules_host(monkeypatch, worker, [worker], _v1_rules_policy())

    assert main(["devin-rules", "write", "dev-devin2"]) == 1

    assert not (tmp_path / "dev-devin2" / devin.PANE_RULES_FILE).exists()


def test_launcher_initialization_denies_an_unconfigured_devin_seat(tmp_path, monkeypatch):
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path))
    _write_config(tmp_path, "dev-devin9")
    lead = _auth_member("dev-lead", role="lead", kind="claude", address="t14")
    _install_rules_host(monkeypatch, lead, [lead], _v1_rules_policy())

    assert main(["devin-rules", "write", "dev-devin9"]) == 1

    assert not (tmp_path / "dev-devin9" / devin.PANE_RULES_FILE).exists()


def test_devin_rules_write_all_stays_inside_the_caller_team(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path))
    _install_flat_lead(monkeypatch, ["dev-devin"])
    _write_config(tmp_path, "dev-devin")
    _write_config(tmp_path, "hx-devin")

    assert main(["devin-rules", "write", "--all", "--json"]) == 0
    rows = json.loads(capsys.readouterr().out)

    assert [row["name"] for row in rows] == ["dev-devin"]
    assert (tmp_path / "dev-devin" / devin.PANE_RULES_FILE).exists()
    assert not (tmp_path / "hx-devin" / devin.PANE_RULES_FILE).exists()


def test_no_caller_controlled_launcher_flag_bypasses_manual_authorization(tmp_path, monkeypatch):
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path))
    _write_config(tmp_path, "dev-devin2")
    worker = _auth_member("dev-opencode1", role="opencode1", kind="opencode", address="t8")
    _install_rules_host(monkeypatch, worker, [worker], _v1_rules_policy())

    assert main(["devin-rules", "write", "dev-devin2", "--launcher"]) != 0

    assert not (tmp_path / "dev-devin2" / devin.PANE_RULES_FILE).exists()


def test_internal_automatic_regeneration_does_not_use_manual_caller_authorization(tmp_path, monkeypatch):
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path))
    _write_config(tmp_path)
    worker = _auth_member("dev-opencode1", role="opencode1", kind="opencode", address="t8")
    monkeypatch.setattr(host, "detect", lambda: RulesHost(worker, [worker]))

    line = devin.pane_denied_line("dev-devin")

    assert line.startswith("Your command rules: ")
    assert (tmp_path / "dev-devin" / devin.PANE_RULES_FILE).exists()


def test_malformed_enforcing_config_fails_closed(tmp_path, monkeypatch):
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path))
    state = tmp_path / "dev-devin"
    state.mkdir()
    (state / "config.json").write_text("{ not json", encoding="utf-8")

    with pytest.raises(devin.PaneRulesError):
        devin.write_pane_rules("dev-devin")

    assert not (state / devin.PANE_RULES_FILE).exists()


def test_missing_permission_fields_fail_closed(tmp_path, monkeypatch):
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path))
    _write_config(tmp_path, config={"permissions": {"deny": ["Exec(git push)"]}})

    with pytest.raises(devin.PaneRulesError):
        devin.write_pane_rules("dev-devin")

    assert not (tmp_path / "dev-devin" / devin.PANE_RULES_FILE).exists()


def test_stale_or_tampered_rules_file_is_replaced_from_the_enforcing_config(tmp_path, monkeypatch):
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path))
    _write_config(tmp_path)
    rules = tmp_path / "dev-devin" / devin.PANE_RULES_FILE
    rules.write_text("tampered: no command rules here\n", encoding="utf-8")

    line = devin.pane_denied_line("dev-devin")
    text = rules.read_text(encoding="utf-8")

    assert "tampered" not in text
    assert "- `Exec(git push)`" in text.splitlines()
    assert line.startswith("Your command rules: ")
    assert len(line) < 300


def test_one_off_preamble_keeps_its_full_existing_denied_section():
    section = devin._denied_section_for_config(_permissions_config())

    assert section.startswith("Denied for this one-off run: ")
    assert "command prefixes `git push`, `herdr`, `hx route`" in section
    assert "Other denied rules: `Write(.env*)`, `Read(~/.ssh/**)`." in section
    assert devin.PANE_RULES_FILE not in section


def test_golden_old_long_rule_list_pushes_the_composer_out_of_an_18x85_pane():
    commands, other = boundary.devin_deny_lists("pane")
    old_line = devin._pane_deny_line(
        ", ".join(f"`{command}`" for command in commands),
        ", ".join(f"`{rule}`" for rule in other),
    )
    sent = f"[team from dev-codex] brief ends here {old_line}"
    screen = _devin_18x85_screen(sent)

    assert len(old_line) > 300
    assert host._composer_text(screen, "devin") is None


def _devin_18x85_screen(text: str) -> str:
    width = 85
    wrapped = textwrap.wrap(
        text, width=width - 2, break_long_words=False, break_on_hyphens=False) or [""]
    rows = [("❭ " if index == 0 else "  ") + row for index, row in enumerate(wrapped)]
    rows += [
        "─" * width,
        "SWE-2 High · bypass",
        "Type while the agent works to queue messages; press Enter on an empty input to send",
        "Update v3000.14.30821 available!",
    ]
    return "\n".join(rows[-18:])


def _empty_devin_18x85() -> str:
    rows = [""] * 13 + [
        "❭ Guide Devin while it works",
        "─" * 85,
        "SWE-2 High · bypass",
        "Type while the agent works to queue messages; press Enter on an empty input to send",
        "Update v3000.14.30821 available!",
    ]
    return "\n".join(rows)


def _member(name, role=None, kind="codex", status="idle", address="t1"):
    team = name.rsplit("-", 1)[0]
    return host.Member(
        name=name, team=team, role=role or name.rsplit("-", 1)[-1],
        kind=kind, status=status, cwd="C:/repo", address=address,
        session_id=None, session_reason=None, focused=None, turn=4)


class DevinPaneHc:

    def __init__(self):
        self.members = {
            "dev-codex": _member("dev-codex", address="t9"),
            "dev-devin": _member("dev-devin", kind="devin", address="t46"),
        }
        self.sent = []
        self.keys = []
        self.views = {"dev-devin": _empty_devin_18x85()}
        self.on_send = None

    def own(self):
        return self.members["dev-codex"]

    def all_members(self):
        return list(self.members.values())

    def team(self, prefix):
        return {m["name"]: m for m in self.members.values() if m["name"].startswith(prefix)}

    def info(self, name):
        return self.members[name]

    def send(self, name, text):
        return 0

    def send_checked(self, name, text, **_):
        self.sent.append((name, text))
        if self.on_send:
            self.on_send(name)
        return host.SendResult(started=True, status="idle", turn=4, ended=False, reason=None)

    def read(self, name, lines=200):
        return screen_text(self.views[name])

    def press(self, member, *keys):
        self.keys.append(list(keys))
        self.views[member["name"]] = _empty_devin_18x85()
        member["turn"] += 1
        return True


@pytest.fixture
def devin_pane(monkeypatch, tmp_path):
    monkeypatch.setattr(say_receipts, "SUBMIT_POLL_SECONDS", 0.03)
    monkeypatch.setattr(say_receipts, "KEY_SETTLE_SECONDS", 0.005)
    monkeypatch.setattr(say_intent, "RESUBMIT_WAIT_SECONDS", 0.03)
    monkeypatch.setattr(say_receipts, "POLL_INTERVAL_SECONDS", 0.002)
    monkeypatch.setattr(say_intent, "_resubmit_wait_seconds", lambda policy: 0.03)
    monkeypatch.setenv("HX_PROJECT_ROOT", str(tmp_path))
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(say, "_under_pressure", lambda name: False)
    monkeypatch.setattr(usage, "load_policy", lambda: {
        "team_prefix": "dev-", "lead_role": "codex",
        "context": {"pressure_threshold": .75},
        "devin": {"enabled": True, "promo": {"ends_at": "2999-01-01T00:00:00Z"}},
    })
    state = tmp_path / "state" / "dev-devin"
    state.mkdir(parents=True, exist_ok=True)
    shutil.copy(devin.pane_config_template(), state / "config.json")
    hc = DevinPaneHc()
    monkeypatch.setattr(host, "detect", lambda: hc)
    return hc


def test_exact_18x85_devin_pane_accepts_one_short_message_with_one_enter(devin_pane):
    def stage_exact(name):
        sent = devin_pane.sent[-1][1]
        devin_pane.views[name] = _devin_18x85_screen(sent)

    devin_pane.on_send = stage_exact
    assert say.say("devin", "brief ends here") == 0

    name, sent = devin_pane.sent[0]
    assert name == "dev-devin"
    prefix = "[team from dev-codex] brief ends here"
    assert sent.startswith(prefix)
    overhead = sent[len(prefix):].strip()
    assert 0 < len(overhead) < 300
    assert devin.PANE_RULES_FILE in overhead
    assert "Denied for you" not in overhead
    assert "Exec(" not in overhead
    assert devin_pane.keys == [["enter"]]


@pytest.mark.parametrize("case", ["question", "edited", "partial"])
def test_ambiguous_or_wrong_18x85_devin_composer_gets_no_enter(devin_pane, case):
    def stage_wrong(name):
        sent = devin_pane.sent[-1][1]
        visible = sent
        if case == "question":
            visible += " Can I edit this first?"
        elif case == "edited":
            visible = visible[:-5] + "edited"
        else:
            visible = visible[-72:]
        devin_pane.views[name] = _devin_18x85_screen(visible)

    devin_pane.on_send = stage_wrong
    assert say.say("devin", "brief ends here") == 1
    assert devin_pane.keys == []
