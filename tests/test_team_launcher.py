
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.launcher_host import launcher_host as launcher_host


def test_team_launchers_use_the_shared_runtime_policy_resolver() -> None:
    repo = Path(__file__).resolve().parents[1]
    for name in ("Start-HerdrTeam.ps1", "Start-HerdrAppTeam.ps1", "Set-HerdrLead.ps1"):
        text = (repo / "team" / name).read_text(encoding="utf-8")
        assert "Resolve-HxPolicy.ps1" in text
        assert "PYTHONPATH" not in text


def test_runtime_policy_resolver_prefers_the_activated_export(tmp_path):
    powershell = shutil.which("powershell") or shutil.which("pwsh")
    if not powershell:
        pytest.skip("PowerShell is required for the policy resolver")
    repo = Path(__file__).resolve().parents[1]
    home = tmp_path / "home"
    runtime_install = home / ".hx-runtime" / "abc123"
    runtime_install.mkdir(parents=True)
    runtime_policy = runtime_install / "policy.json"
    runtime_policy.write_text('{"persistent_opencode_model":"runtime-model"}', encoding="utf-8")
    (home / ".hx-runtime" / "current").write_text(str(runtime_install) + "\n\n", encoding="utf-8")
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts.parent / "policy.json").write_text(
        '{"persistent_opencode_model":"checkout-model"}', encoding="utf-8")
    command = (
        ". '" + str(repo / "team" / "Resolve-HxPolicy.ps1") + "'; "
        "Resolve-HxPolicyPath -ScriptDir '" + str(scripts) + "'"
    )
    result = subprocess.run([
        powershell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", command],
        capture_output=True, text=True, timeout=30,
        env={**os.environ, "USERPROFILE": str(home), "HX_RUNTIME_ROOT": str(tmp_path / "wrong-runtime")})
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == str(runtime_policy)


@pytest.mark.parametrize("model", ["deepseek-v4.1-flash", "another-policy-model", None, "opencode-go/wrong"])
def test_opencode_launch_uses_policy_over_stale_overlay(tmp_path, model, launcher_host):
    powershell = shutil.which("powershell") or shutil.which("pwsh")
    if not powershell:
        pytest.skip("PowerShell is required for the team launcher")
    repo = Path(__file__).resolve().parents[1]
    project = tmp_path / "project"
    (project / ".git").mkdir(parents=True)
    home = tmp_path / "home"
    home.mkdir()
    launcher = tmp_path / "Start-HerdrTeam.ps1"
    launcher.write_bytes((repo / "team/Start-HerdrTeam.ps1").read_bytes())
    (tmp_path / "DevinModelGate.ps1").write_bytes(
        (repo / "team/DevinModelGate.ps1").read_bytes())
    (tmp_path / "Resolve-HxPolicy.ps1").write_bytes(
        (repo / "team/Resolve-HxPolicy.ps1").read_bytes())
    (tmp_path / "opencode-trusted-dev.jsonc").write_text(
        '{"model":"opencode-go/qwen3.7-plus"}', encoding="utf-8")
    policy = tmp_path / "policy.json"
    policy.write_text(json.dumps({"persistent_opencode_model": model}), encoding="utf-8")
    recording = tmp_path / "calls.jsonl"
    runner = tmp_path / "run.ps1"
    runner.write_text(r'''
param($Project, $HomePath, $PolicyPath, $Launcher, $Recording)
$env:HERDR_ENV = '1'
$env:USERPROFILE = $HomePath
$env:HX_POLICY_PATH = $PolicyPath
$global:LASTEXITCODE = 0
function herdr {
    ConvertTo-Json -Compress -InputObject @($args) | Add-Content -LiteralPath $Recording
    '{"result":{"root_pane":{"pane_id":"fake-lead"},"pane":{"pane_id":"fake-worker"}}}'
}
try { & $Launcher -Project $Project } catch { Write-Output $_.Exception.Message; $global:__HC_RUNNER_CODE = 1; return }
''', encoding="utf-8")
    result = launcher_host([
        powershell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(runner),
        str(project), str(home), str(policy), str(launcher), str(recording),
    ], {})
    calls = [json.loads(line) for line in recording.read_text().splitlines()] if recording.exists() else []
    if model is None or "/" in model:
        assert result.returncode == 1
        assert "policy.persistent_opencode_model" in result.stdout
        assert calls == []
    else:
        assert result.returncode == 0, result.stdout + result.stderr
        start = next(c for c in calls if c[:3] == ["agent", "start", "dev-opencode"])
        # PowerShell consumes -- for a function stub, while native commands receive it.
        assert start[-2:] == ["-m", "opencode-go/" + model]


def test_devin_launch_refuses_a_model_outside_allowed_models(tmp_path, launcher_host):
    powershell = shutil.which("powershell") or shutil.which("pwsh")
    if not powershell:
        pytest.skip("PowerShell is required for the team launcher")
    repo = Path(__file__).resolve().parents[1]
    project = tmp_path / "project"
    (project / ".git").mkdir(parents=True)
    home = tmp_path / "home"
    home.mkdir()
    launcher = tmp_path / "Start-HerdrTeam.ps1"
    launcher.write_bytes((repo / "team/Start-HerdrTeam.ps1").read_bytes())
    (tmp_path / "DevinModelGate.ps1").write_bytes(
        (repo / "team/DevinModelGate.ps1").read_bytes())
    (tmp_path / "Resolve-HxPolicy.ps1").write_bytes(
        (repo / "team/Resolve-HxPolicy.ps1").read_bytes())
    (tmp_path / "opencode-trusted-dev.jsonc").write_text("{}", encoding="utf-8")
    policy = tmp_path / "policy.json"
    policy.write_text(json.dumps({
        "persistent_opencode_model": "deepseek-v4.1-flash",
        "devin": {
            "enabled": True,
            "models": {"medium": "swe-2-high"},
            "allowed_models": ["swe-2-1-xhigh", "swe-2-1-max"],
            "promo": {"ends_at": "2999-01-01T00:00:00Z"},
        },
    }), encoding="utf-8")
    recording = tmp_path / "calls.jsonl"
    runner = tmp_path / "run.ps1"
    runner.write_text(r'''
param($Project, $HomePath, $PolicyPath, $Launcher, $Recording)
$env:HERDR_ENV = '1'
$env:USERPROFILE = $HomePath
$env:HX_POLICY_PATH = $PolicyPath
$global:LASTEXITCODE = 0
function herdr {
    ConvertTo-Json -Compress -InputObject @($args) | Add-Content -LiteralPath $Recording
    '{"result":{"root_pane":{"pane_id":"fake-lead"},"pane":{"pane_id":"fake-worker"}}}'
}
try { & $Launcher -Project $Project -Devin } catch { Write-Output $_.Exception.Message; $global:__HC_RUNNER_CODE = 1; return }
''', encoding="utf-8")
    result = launcher_host([
        powershell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(runner),
        str(project), str(home), str(policy), str(launcher), str(recording),
    ], {})
    calls = [json.loads(line) for line in recording.read_text().splitlines()] if recording.exists() else []
    assert result.returncode == 1
    assert "allowed_models" in result.stdout
    assert calls == []


def test_devin_launch_skips_the_pane_after_the_promo(tmp_path, launcher_host):
    powershell = shutil.which("powershell") or shutil.which("pwsh")
    if not powershell:
        pytest.skip("PowerShell is required for the team launcher")
    repo = Path(__file__).resolve().parents[1]
    project = tmp_path / "project"
    (project / ".git").mkdir(parents=True)
    home = tmp_path / "home"
    home.mkdir()
    launcher = tmp_path / "Start-HerdrTeam.ps1"
    launcher.write_bytes((repo / "team/Start-HerdrTeam.ps1").read_bytes())
    (tmp_path / "DevinModelGate.ps1").write_bytes(
        (repo / "team/DevinModelGate.ps1").read_bytes())
    (tmp_path / "Resolve-HxPolicy.ps1").write_bytes(
        (repo / "team/Resolve-HxPolicy.ps1").read_bytes())
    (tmp_path / "devin-pane.config.json").write_bytes(
        (repo / "team/devin-pane.config.json").read_bytes())
    (tmp_path / "opencode-trusted-dev.jsonc").write_text("{}", encoding="utf-8")
    policy = tmp_path / "policy.json"
    policy.write_text(json.dumps({
        "persistent_opencode_model": "deepseek-v4.1-flash",
        "devin": {
            "enabled": True,
            "models": {"medium": "swe-2-1-xhigh"},
            "allowed_models": ["swe-2-1-xhigh", "swe-2-1-max"],
            "promo": {"ends_at": "2000-01-01T00:00:00Z"},
        },
    }), encoding="utf-8")
    recording = tmp_path / "calls.jsonl"
    runner = tmp_path / "run.ps1"
    runner.write_text(r"""
param($Project, $HomePath, $PolicyPath, $Launcher, $Recording)
$env:HERDR_ENV = '1'
$env:USERPROFILE = $HomePath
$env:HX_POLICY_PATH = $PolicyPath
$global:LASTEXITCODE = 0
function herdr {
    ConvertTo-Json -Compress -InputObject @($args) | Add-Content -LiteralPath $Recording
    '{"result":{"root_pane":{"pane_id":"fake-lead"},"pane":{"pane_id":"fake-worker"}}}'
}
try { & $Launcher -Project $Project -Devin } catch { Write-Output $_.Exception.Message; $global:__HC_RUNNER_CODE = 1; return }
""", encoding="utf-8")
    result = launcher_host([
        powershell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(runner),
        str(project), str(home), str(policy), str(launcher), str(recording),
    ], {})
    calls = [json.loads(line) for line in recording.read_text().splitlines()] if recording.exists() else []
    assert result.returncode == 0, result.stdout + result.stderr
    assert "skipping devin pane" in result.stdout
    starts = [call for call in calls if call[:3] == ["agent", "start", "dev-devin"]]
    assert starts == []
    assert any(call[:3] == ["agent", "start", "dev-codex"] for call in calls)
    assert any(call[:3] == ["agent", "start", "dev-opencode"] for call in calls)


def test_devin_launch_refuses_an_allowlisted_model_the_live_list_tags_paid(tmp_path, launcher_host):
    """Allowlisted is not enough: the live `devin models list` must tag it Free."""
    powershell = shutil.which("powershell") or shutil.which("pwsh")
    if not powershell:
        pytest.skip("PowerShell is required for the team launcher")
    repo = Path(__file__).resolve().parents[1]
    project = tmp_path / "project"
    (project / ".git").mkdir(parents=True)
    home = tmp_path / "home"
    home.mkdir()
    launcher = tmp_path / "Start-HerdrTeam.ps1"
    launcher.write_bytes((repo / "team/Start-HerdrTeam.ps1").read_bytes())
    (tmp_path / "DevinModelGate.ps1").write_bytes(
        (repo / "team/DevinModelGate.ps1").read_bytes())
    (tmp_path / "Resolve-HxPolicy.ps1").write_bytes(
        (repo / "team/Resolve-HxPolicy.ps1").read_bytes())
    (tmp_path / "devin-pane.config.json").write_bytes(
        (repo / "team/devin-pane.config.json").read_bytes())
    (tmp_path / "opencode-trusted-dev.jsonc").write_text("{}", encoding="utf-8")
    policy = tmp_path / "policy.json"
    policy.write_text(json.dumps({
        "persistent_opencode_model": "deepseek-v4.1-flash",
        "devin": {
            "enabled": True,
            "models": {"medium": "swe-2-1-xhigh"},
            "allowed_models": ["swe-2-1-xhigh", "swe-2-1-max"],
            "promo": {"ends_at": "2999-01-01T00:00:00Z"},
        },
    }), encoding="utf-8")
    recording = tmp_path / "calls.jsonl"
    runner = tmp_path / "run.ps1"
    runner.write_text(r'''
param($Project, $HomePath, $PolicyPath, $Launcher, $Recording)
$env:HERDR_ENV = '1'
$env:USERPROFILE = $HomePath
$env:HX_POLICY_PATH = $PolicyPath
$global:LASTEXITCODE = 0
function herdr {
    ConvertTo-Json -Compress -InputObject @($args) | Add-Content -LiteralPath $Recording
    '{"result":{"root_pane":{"pane_id":"fake-lead"},"pane":{"pane_id":"fake-worker"}}}'
}
function devin {
    '{"families":[{"variants":[{"model_uid":"swe-2-1-xhigh","cost_tier":"Paid"}]}]}'
    $global:LASTEXITCODE = 0
}
try { & $Launcher -Project $Project -Devin } catch { Write-Output $_.Exception.Message; $global:__HC_RUNNER_CODE = 1; return }
''', encoding="utf-8")
    result = launcher_host([
        powershell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(runner),
        str(project), str(home), str(policy), str(launcher), str(recording),
    ], {})
    calls = [json.loads(line) for line in recording.read_text().splitlines()] if recording.exists() else []
    assert result.returncode == 1
    assert "not Free" in result.stdout
    assert calls == []


def _run_legacy_devin_launch(tmp_path, policy, launcher_host):
    powershell = shutil.which("powershell") or shutil.which("pwsh")
    if not powershell:
        pytest.skip("PowerShell is required for the team launcher")
    repo = Path(__file__).resolve().parents[1]
    project = tmp_path / "project"
    (project / ".git").mkdir(parents=True)
    home = tmp_path / "home"
    home.mkdir()
    launcher = tmp_path / "Start-HerdrTeam.ps1"
    launcher.write_bytes((repo / "team/Start-HerdrTeam.ps1").read_bytes())
    for name in ("DevinModelGate.ps1", "Resolve-HxPolicy.ps1", "devin-pane.config.json"):
        (tmp_path / name).write_bytes((repo / "team" / name).read_bytes())
    (tmp_path / "opencode-trusted-dev.jsonc").write_text("{}", encoding="utf-8")
    policy_path = tmp_path / "policy.json"
    policy_path.write_text(json.dumps(policy), encoding="utf-8")
    recording = tmp_path / "calls.jsonl"
    runner = tmp_path / "run.ps1"
    runner.write_text(r'''
param($Project, $HomePath, $PolicyPath, $Launcher, $Recording)
$env:HERDR_ENV = '1'
$env:USERPROFILE = $HomePath
$env:HX_POLICY_PATH = $PolicyPath
$global:LASTEXITCODE = 0
function herdr {
    if ($args.Count -ge 3 -and $args[0] -eq 'agent' -and $args[1] -eq 'start' -and $args[2] -eq 'dev-devin') {
        $state = Join-Path $env:USERPROFILE '.herdr-team\state\dev-devin'
        if (-not (Test-Path (Join-Path $state 'config.json')) -or
                -not (Test-Path (Join-Path $state 'command-rules.md'))) {
            throw 'devin started before cold config/rules initialization'
        }
    }
    ConvertTo-Json -Compress -InputObject @($args) | Add-Content -LiteralPath $Recording
    '{"result":{"root_pane":{"pane_id":"fake-lead"},"pane":{"pane_id":"fake-worker"}}}'
}
function devin {
    '{"families":[{"variants":[{"model_uid":"swe-2-1-xhigh","cost_tier":"Free"}]}]}'
    $global:LASTEXITCODE = 0
}
function hx {
    if ($args.Count -ge 3 -and $args[0] -eq 'devin-rules' -and $args[1] -eq 'init') {
        $state = Join-Path $env:USERPROFILE (".herdr-team\state\" + $args[2])
        New-Item -ItemType Directory -Force $state | Out-Null
        'stub enforcing config' | Set-Content (Join-Path $state 'config.json')
        'stub generated rules' | Set-Content (Join-Path $state 'command-rules.md')
        $global:LASTEXITCODE = 0
        return
    }
    throw "unexpected hx invocation: $($args -join ' ')"
}
try { & $Launcher -Project $Project -Devin } catch { Write-Output $_.Exception.Message; $global:__HC_RUNNER_CODE = 1; return }
''', encoding="utf-8")
    result = launcher_host([
        powershell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(runner),
        str(project), str(home), str(policy_path), str(launcher), str(recording),
    ], {})
    calls = [json.loads(line) for line in recording.read_text().splitlines()] if recording.exists() else []
    return result, calls


def _legacy_policy(devin_policy):
    return {
        "persistent_opencode_model": "deepseek-v4.1-flash",
        "devin": {
            "enabled": True,
            "models": {"medium": "swe-2-1-xhigh"},
            "allowed_models": ["swe-2-1-xhigh", "swe-2-1-max"],
            "promo": {"ends_at": "2999-01-01T00:00:00Z"},
            **devin_policy,
        },
    }


@pytest.mark.parametrize(
    "case,devin_policy,message",
    [
        ("disabled", {"enabled": False}, "policy.devin.enabled"),
        ("timezone_missing", {"promo": {"ends_at": "2099-11-30T10:00:00"}}, "policy.devin.promo.ends_at"),
    ],
)
def test_legacy_devin_launch_refuses_an_unusable_policy(tmp_path, case, devin_policy, message, launcher_host):
    result, calls = _run_legacy_devin_launch(tmp_path, _legacy_policy(devin_policy), launcher_host)

    assert result.returncode == 1, case + result.stdout + result.stderr
    assert message in result.stdout
    assert calls == []


def test_legacy_devin_launch_initializes_config_and_rules(tmp_path, launcher_host):
    policy = _legacy_policy({})
    result, calls = _run_legacy_devin_launch(tmp_path, policy, launcher_host)

    assert result.returncode == 0, result.stdout + result.stderr
    assert any(call[:3] == ["agent", "start", "dev-devin"] for call in calls)
    state = tmp_path / "home" / ".herdr-team" / "state" / "dev-devin"
    assert (state / "config.json").exists()
    assert (state / "command-rules.md").read_text(encoding="utf-8").strip() == "stub generated rules"
