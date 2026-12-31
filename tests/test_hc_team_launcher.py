
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.launcher_host import launcher_host as launcher_host

REPO = Path(__file__).resolve().parents[1]
POLICY = {
    "persistent_opencode_model": "deepseek-v4.1-flash",
    "codex_bin_dir": "~/Documents/Codex/CLI/codex/0.167.0/bin",
    "codex": {"strong_model": "gpt-6.2-sol"},
    "team_v1": {
        "sol-orch": {"kind": "codex", "model": "gpt-6.2-sol", "effort": "medium", "space": "Leads"},
        "astra-deep": {"kind": "codex", "model": "gpt-6.3-astra", "effort": "high", "space": "Leads"},
        "sol1": {"kind": "codex", "space": "Pod 1", "cloud": "cloud1"},
        "cloud1": {"kind": "devin", "space": "Pod 1", "slot": "DEVIN-CLOUD-02", "parent": "sol1"},
        "sol2": {"kind": "codex", "space": "Pod 2", "cloud": "cloud2"},
        "cloud2": {"kind": "devin", "space": "Pod 2", "slot": "DEVIN-CLOUD-01", "parent": "sol2"},
    },
    "devin": {
        "enabled": True,
        "allowed_models": ["swe-2-1-xhigh"],
        "models": {"medium": "swe-2-1-xhigh"},
        "promo": {"ends_at": "2099-11-30T10:00:00Z"},
    },
}
RUNNER = r"""
param($Project, $HomePath, $PolicyPath, $Launcher, $Recording, $HcLsFile, $AppLsFile, $CounterFile, $FaultFile, $ModelsFile, $HxStatusFile, [switch]$InHc, [switch]$Dry, [switch]$Muse, [switch]$DeepAstra, $Team = 'dev', $Lead = '', $Structure = '', $Pod1Project = '')
# The stub launcher uses only built-in cmdlets. Skipping module discovery and
# progress rendering cuts roughly a third off each per-test PowerShell start.
$ProgressPreference = 'SilentlyContinue'
$env:PSModulePath = ''
$env:USERPROFILE = $HomePath
$env:HX_POLICY_PATH = $PolicyPath
Remove-Item Env:HX_DEVIN_CLOUD_WORKERS -ErrorAction SilentlyContinue
$global:LASTEXITCODE = 0
if ($InHc) { $env:HC_TERMINAL_ID = 't1' } else { Remove-Item Env:HC_TERMINAL_ID -ErrorAction SilentlyContinue }
function hc {
    ('[' + (($args | ForEach-Object { ConvertTo-Json -Compress $_ }) -join ',') + ']') |
        Add-Content -LiteralPath $Recording
    if (Test-Path $FaultFile) {
        $fault = Get-Content -Raw $FaultFile | ConvertFrom-Json
        if ($fault.query -eq ('hc-' + $args[0])) { $global:LASTEXITCODE = 1; return '{}' }
    }
    if ($args.Count -ge 1 -and $args[0] -eq 'ls') { Get-Content -Raw $HcLsFile; return }
    if ($args[0] -eq 'get') {
        $roster = Get-Content -Raw $HcLsFile | ConvertFrom-Json
        $address = $args[1]
        $t = $roster.terminals | Where-Object { $_.address -eq $address }
        if ($t) {
            $count = 1
            if ($t.PSObject.Properties['get_count'] -and $t.get_count) { $count = [int]$t.get_count + 1 }
            if ($t.PSObject.Properties['get_count']) { $t.get_count = $count } else { $t | Add-Member -NotePropertyName get_count -NotePropertyValue $count }
            if ($t.PSObject.Properties['mutate_pid_on_get'] -and $count -eq [int]$t.mutate_pid_on_get) {
                $t.pid = 99999
                if ($t.foreground) { $t.foreground.pid = 99999 }
            }
            if ($t.PSObject.Properties['mutate_label_on_get'] -and $count -eq [int]$t.mutate_label_on_get) {
                $t.labels.role = 'other'
            }
            if ($t.PSObject.Properties['mutate_process_on_get'] -and $count -eq [int]$t.mutate_process_on_get) {
                $t.process_list = @($t.process_list) + [pscustomobject]@{ ProcessId = 7777; ParentProcessId = 4321; Name = 'node.exe' }
            }
            $roster | ConvertTo-Json -Depth 30 | Set-Content $HcLsFile
        }
        $t | ConvertTo-Json -Depth 20 -Compress
        return
    }
    if ($args[0] -eq 'read') {
        $roster = Get-Content -Raw $HcLsFile | ConvertFrom-Json
        $address = $args[1]
        $t = $roster.terminals | Where-Object { $_.address -eq $address }
        if ($t.screen_text) { [string]$t.screen_text } else { '' }
        return
    }
    if ($args[0] -eq 'label') {
        $roster = Get-Content -Raw $HcLsFile | ConvertFrom-Json
        $address = $args[1]
        foreach ($t in @($roster.terminals | Where-Object { $_.address -eq $address })) {
            if (-not $t.labels) { $t | Add-Member -NotePropertyName labels -NotePropertyValue ([pscustomobject]@{}) }
            for ($i = 2; $i -lt $args.Count; $i++) {
                $parts = ([string]$args[$i]) -split '=', 2
                if ($parts.Count -eq 2) {
                    if ($t.labels.PSObject.Properties[$parts[0]]) { $t.labels.($parts[0]) = $parts[1] }
                    else { $t.labels | Add-Member -NotePropertyName $parts[0] -NotePropertyValue $parts[1] }
                }
            }
        }
        $roster | ConvertTo-Json -Depth 20 | Set-Content $HcLsFile
        '{}'
        return
    }
    if ($args[0] -eq 'kill') {
        $roster = Get-Content -Raw $HcLsFile | ConvertFrom-Json
        $address = $args[1]
        foreach ($t in @($roster.terminals | Where-Object { $_.address -eq $address })) { $t.state = 'finished' }
        $roster | ConvertTo-Json -Depth 20 | Set-Content $HcLsFile
        '{}'
        return
    }
    if ($args.Count -ge 1 -and $args[0] -eq 'run') {
        $nameIndex = [array]::IndexOf($args, '--name')
        $requestedName = $args[$nameIndex + 1]
        if ($requestedName -match '^dev-devin[0-9]*$') {
            $state = Join-Path $env:USERPROFILE (".herdr-team\state\" + $requestedName)
            if (-not (Test-Path (Join-Path $state 'config.json')) -or
                    -not (Test-Path (Join-Path $state 'command-rules.md'))) {
                throw "$requestedName started before cold config/rules initialization"
            }
        }
        $roster = Get-Content -Raw $HcLsFile | ConvertFrom-Json
        if (@($roster.terminals | Where-Object { $_.state -eq 'live' -and $_.name -eq $requestedName }).Count) {
            throw "live name already in use: $requestedName"
        }
        $n = 10
        if (Test-Path $CounterFile) { $n = [int](Get-Content $CounterFile -Raw).Trim() }
        do {
            $address = "t$n"
            $n++
        } while (@($roster.terminals | Where-Object { $_.address -eq $address }).Count -gt 0)
        $n | Set-Content $CounterFile
        $cwdIndex = [array]::IndexOf($args, '--cwd')
        $cwd = if ($cwdIndex -ge 0) { [string]$args[$cwdIndex + 1] } else { '' }
        $labels = @{}
        for ($i = 0; $i -lt $args.Count - 1; $i++) {
            if ($args[$i] -eq '--label') {
                $parts = ([string]$args[$i + 1]) -split '=', 2
                if ($parts.Count -eq 2) { $labels[$parts[0]] = $parts[1] }
            }
        }
        $dash = [array]::IndexOf($args, '--')
        $argv = @()
        if ($dash -ge 0 -and $dash + 1 -lt $args.Count) { $argv = @($args[($dash + 1)..($args.Count - 1)] | ForEach-Object { [string]$_ }) }
        $commandText = ($argv -join ' ')
        if (($argv | Where-Object { [string]$_ -like '*cpu_limit.py' }) -and $argv -contains 'start') {
            $recordIndex = [array]::IndexOf($argv, '--record')
            if ($recordIndex -ge 0) {
                $recordPath = [string]$argv[$recordIndex + 1]
                $limitStatus = 'inside'
                $limitWarning = $null
                if (Test-Path $FaultFile) {
                    $fault = Get-Content -Raw $FaultFile | ConvertFrom-Json
                    if ($fault.query -eq 'cpu-limit-failed') { $limitStatus = 'unlimited'; $limitWarning = 'CPU limit assignment failed; starting unlimited outside the shared job: Windows error 5' }
                }
                New-Item -ItemType Directory -Force (Split-Path $recordPath) | Out-Null
                @{ status = $limitStatus; warning = $limitWarning } | ConvertTo-Json -Compress | Set-Content -LiteralPath $recordPath -Encoding UTF8
            }
        }
        $provider = 'unknown'
        if ($commandText -match '(^|\s)codex(\s|$)') { $provider = 'codex' }
        if ($commandText -match '(^|\s)opencode(\s|$)') { $provider = 'opencode' }
        if ($commandText -match '(^|\s)devin(\s|$)') { $provider = 'devin' }
        $shellPid = 5000 + $n
        $terminal = [pscustomobject]@{
            address = $address; name = $requestedName; state = 'live'; agent = $null
            cwd = $cwd; argv = $argv; labels = [pscustomobject]$labels; pid = $shellPid; created_ms = 1000 + $n
            status = [pscustomobject]@{ app = $provider; state = 'idle' }
            foreground = [pscustomobject]@{ name = ($provider + '.exe'); pid = ($shellPid + 1); argv = $argv; cwd = $cwd }
        }
        $roster.terminals = @($roster.terminals) + $terminal
        $roster | ConvertTo-Json -Depth 30 | Set-Content $HcLsFile
        '{"address":"' + $address + '","name":"new"}'
        return
    }
}
function herdr-app {
    ('[' + (($args | ForEach-Object { ConvertTo-Json -Compress $_ }) -join ',') + ']') |
        Add-Content -LiteralPath $Recording
    if (Test-Path $FaultFile) {
        $fault = Get-Content -Raw $FaultFile | ConvertFrom-Json
        if ($fault.query -eq ('app-' + $args[0])) { $global:LASTEXITCODE = 1; return '{}' }
    }
    if ($args.Count -ge 1 -and $args[0] -eq 'ls') { Get-Content -Raw $AppLsFile; return }
    if (Test-Path $FaultFile) {
        $fault = Get-Content -Raw $FaultFile | ConvertFrom-Json
        if ($args[1] -eq 'terminal.keep' -and $args[3] -eq $fault.terminal) {
            $global:LASTEXITCODE = 1
            return 'placement failed'
        }
    }
    if ($args[1] -eq 'terminal.keep') {
        $app = Get-Content -Raw $AppLsFile | ConvertFrom-Json
        $app.spaces[0].tabs[0].terminals += [pscustomobject]@{terminal=$args[3]; pane='p'+$args[3]}
        $app | ConvertTo-Json -Depth 20 | Set-Content $AppLsFile
    }
    '{"pane":"px","terminal":"t42"}'
}
function hx {
    if ($args.Count -ge 3 -and $args[0] -eq 'muse' -and $args[1] -eq 'status' -and $args[2] -eq '--json') {
        Get-Content -Raw $HxStatusFile
        return
    }
    if ($args.Count -ge 3 -and $args[0] -eq 'cloud' -and $args[1] -eq 'worker' -and $args[2] -eq 'attach') {
        '{"ok":true}'
        return
    }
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
function python {
    ('[' + (ConvertTo-Json -Compress 'python') + ',' + (($args | ForEach-Object { ConvertTo-Json -Compress $_ }) -join ',') + ']') |
        Add-Content -LiteralPath $Recording
    if (($args | Where-Object { [string]$_ -like '*cpu_limit.py' }) -and $args -contains 'start') {
        $recordIndex = [array]::IndexOf($args, '--record')
        if ($recordIndex -ge 0) {
            $recordPath = [string]$args[$recordIndex + 1]
            $status = 'inside'
            $warning = $null
            if (Test-Path $FaultFile) {
                $fault = Get-Content -Raw $FaultFile | ConvertFrom-Json
                if ($fault.query -eq 'cpu-limit-failed') { $status = 'unlimited'; $warning = 'CPU limit assignment failed; starting unlimited outside the shared job: Windows error 5' }
            }
            New-Item -ItemType Directory -Force (Split-Path $recordPath) | Out-Null
            @{ status = $status; warning = $warning } | ConvertTo-Json -Compress | Set-Content -LiteralPath $recordPath -Encoding UTF8
        }
        $global:LASTEXITCODE = 0
        return
    }
    if ($args.Count -ge 2 -and $args[1] -eq 'close-address') {
        if (Test-Path $FaultFile) {
            $fault = Get-Content -Raw $FaultFile | ConvertFrom-Json
            if ($fault.query -eq 'close-refusal') {
                '{"outcome":"refused","address":"","name":null,"refusal_field":"fixture","detail":"fixture refusal"}'
                $global:LASTEXITCODE = 2
                return
            }
        }
        $addressIndex = [array]::IndexOf($args, '--address')
        $address = if ($addressIndex -ge 0) { [string]$args[$addressIndex + 1] } else { '' }
        $pretend = $args -contains '--pretend'
        if (-not $pretend -and $address) {
            $roster = Get-Content -Raw $HcLsFile | ConvertFrom-Json
            foreach ($t in @($roster.terminals | Where-Object { $_.address -eq $address })) { $t.state = 'finished' }
            $roster | ConvertTo-Json -Depth 20 | Set-Content $HcLsFile
            '{"outcome":"closed","address":"' + $address + '","name":null,"refusal_field":null,"detail":null}'
        } else {
            '{"outcome":"pretend","address":"' + $address + '","name":null,"refusal_field":null,"detail":null}'
        }
        $global:LASTEXITCODE = 0
        return
    }
    throw "unexpected python invocation: $($args -join ' ')"
}
function devin {
    if (Test-Path $FaultFile) {
        $fault = Get-Content -Raw $FaultFile | ConvertFrom-Json
        if ($fault.query -eq 'models') { $global:LASTEXITCODE = 1; return '{}' }
    }
    Get-Content -Raw $ModelsFile
}
try {
    $launchParams = @{ Project = $Project; Team = $Team; DryRun = $Dry; Muse = $Muse; Lead = $Lead; DeepAstra = [bool]$DeepAstra }
    if ($Structure) { $launchParams.Structure = $Structure }
    if ($Pod1Project) { $launchParams.Pod1Project = $Pod1Project }
    $env:HC_TEAM_LAUNCHER_NOEXIT = '1'
    $global:HC_TEAM_LAUNCHER_EXIT_CODE = $null
    & $Launcher @launchParams
    if ($null -ne $global:HC_TEAM_LAUNCHER_EXIT_CODE) { $global:__HC_RUNNER_CODE = [int]$global:HC_TEAM_LAUNCHER_EXIT_CODE }
} catch { Write-Output $_.Exception.Message; $global:__HC_RUNNER_CODE = 1; return }
"""


def _powershell():
    exe = shutil.which("powershell") or shutil.which("pwsh")
    if not exe:
        pytest.skip("PowerShell is required for the team launcher")
    return exe


def _cpu_limit_inner(run_call):
    helper_index = next((i for i, part in enumerate(run_call) if str(part).endswith("cpu_limit.py")), None)
    assert helper_index is not None, run_call
    separator = run_call.index("--", helper_index)
    return run_call[separator + 1:]


def _hc_ls(*members):
    return {
        "hidden_finished": 0,
        "terminals": [
            {"address": "t1", "name": None, "state": "live", "agent": "claude-code",
             "status": {"app": "claude-code", "state": "done"}, "cols": 240, "rows": 60},
            *[
                {"address": addr, "name": name, "state": "live", "agent": name.rsplit("-", 1)[-1]}
                for addr, name in members
            ],
        ],
    }


def _app_ls(*addresses):
    return {
        "spaces": [
            {
                "id": "sp1",
                "tabs": [
                    {
                        "id": "tb1",
                        "terminals": [
                            {"terminal": a, "pane": "p" + a, "sub_agents": []} for a in addresses
                        ],
                    }
                ],
            }
        ]
    }


def _empty_shell_member(address, name, cwd, screen_text, *, foreground_pid=4321, foreground_name="powershell.exe", root_pid=None):
    role = name.rsplit("-", 1)[-1]
    return {
        "address": address, "name": name, "state": "live", "agent": None,
        "cwd": str(cwd), "argv": ["powershell", "-NoLogo", "-NoExit", "-Command", "codex --no-daemon -p trusted-dev"],
        "labels": {"team": "dev", "role": role}, "pid": root_pid or foreground_pid, "restored": True,
        "foreground": {"name": foreground_name, "pid": foreground_pid, "argv": [foreground_name], "cwd": str(cwd)},
        "process_list": [{"ProcessId": root_pid or foreground_pid, "ParentProcessId": 1, "Name": foreground_name}],
        "screen_text": screen_text,
    }


def _close_gate_calls(calls, address=None, reason=None):
    found = [c for c in calls if len(c) > 2 and c[0] == "python" and c[2] == "close-address"]
    if address is not None:
        found = [c for c in found if "--address" in c and c[c.index("--address") + 1] == address]
    if reason is not None:
        found = [c for c in found if "--reason" in c and c[c.index("--reason") + 1] == reason]
    return found


class Stage:
    def __init__(self, tmp_path, invoke=None):
        self.invoke = invoke
        project = self.project = tmp_path / "project"
        (project / ".git").mkdir(parents=True)
        self.pod1 = tmp_path / "todo-rpg"
        (self.pod1 / ".git").mkdir(parents=True)
        self.home = tmp_path / "home"
        self.home.mkdir()
        (self.home / ".herdr-team").mkdir()
        self.registry = self.home / ".herdr-team" / "devin-cloud-workers.json"
        self.set_registry()
        runtime = self.home / ".hx-runtime" / "runtime-one"
        (runtime / "hx").mkdir(parents=True)
        (runtime / "hx" / "__main__.py").write_text("", encoding="utf-8")
        self.close_gate = runtime / "hx" / "close_seat.py"
        self.close_gate.write_bytes((REPO / "hx" / "close_seat.py").read_bytes())
        (self.home / ".hx-runtime" / "current").write_text(str(runtime) + "\n", encoding="utf-8")
        team_dir = self.team_dir = tmp_path / "team"
        team_dir.mkdir()
        launcher = team_dir / "Start-HerdrAppTeam.ps1"
        launcher.write_bytes((REPO / "team" / "Start-HerdrAppTeam.ps1").read_bytes())
        (team_dir / "DevinModelGate.ps1").write_bytes(
            (REPO / "team" / "DevinModelGate.ps1").read_bytes())
        (team_dir / "Resolve-HxPolicy.ps1").write_bytes(
            (REPO / "team" / "Resolve-HxPolicy.ps1").read_bytes())
        (team_dir / "cpu_limit.py").write_bytes(
            (REPO / "team" / "cpu_limit.py").read_bytes())
        (team_dir / "devin-pane.config.json").write_bytes(
            (REPO / "team" / "devin-pane.config.json").read_bytes()
        )
        policy = self.policy = tmp_path / "policy.json"
        policy.write_text(json.dumps(POLICY), encoding="utf-8")
        self._hc_ls = tmp_path / "hc-ls.json"
        app_ls = self.app_ls = tmp_path / "app-ls.json"
        app_ls.write_text(json.dumps(_app_ls("t1")), encoding="utf-8")
        runner = tmp_path / "run.ps1"
        runner.write_text(RUNNER, encoding="utf-8")
        self._recording = tmp_path / "calls.jsonl"
        self.fault = tmp_path / "fault.json"
        self.models = tmp_path / "models.json"
        self.models.write_text(json.dumps({"families": [{"variants": [
            {"model_uid": "swe-2-1-xhigh", "cost_tier": "Free"}]}]}))
        self.hx_status = tmp_path / "hx-status.json"
        self.set_watcher_lock(True)
        self._args = [
            _powershell(), "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(runner),
            str(project), str(self.home), str(policy), str(launcher), str(self._recording),
            str(self._hc_ls), str(app_ls), str(tmp_path / "counter.txt"),
            str(self.fault), str(self.models), str(self.hx_status),
        ]

    def set_registry(self, *slots):
        if not slots:
            slots = (
                {"slot": "DEVIN-CLOUD-01", "session_id": "fake-session-01-secret",
                 "billing_mode": "free", "status": "available"},
                {"slot": "DEVIN-CLOUD-02", "session_id": "fake-session-02-secret",
                 "billing_mode": "free", "status": "available"},
            )
        self.registry.write_text(json.dumps({"slots": list(slots)}), encoding="utf-8")

    def set_watcher_lock(self, held, *, pid=None, legacy_tasks=(), config_ok=True, credentials="set"):
        self.hx_status.write_text(json.dumps({
            "watcher": {"held": held, "pid": pid},
            "legacy_tasks": legacy_tasks,
            "config_ok": config_ok,
            "credentials": credentials,
        }), encoding="utf-8")

    def run(self, hc_roster, in_hc=True, dry=True, team="dev", lead=None, muse=True,
            structure="flat", pod1_project=None, deep_astra=False):
        for t in (hc_roster.get("terminals") or []) if isinstance(hc_roster, dict) else []:
            if t.get("state") == "live" and t.get("name"):
                role = t["name"].rsplit("-", 1)[-1]
                t.setdefault("cwd", str(self.project))
                t.setdefault("labels", {"team": "dev", "role": role})
                t.setdefault("argv", ["devin", "--model", "swe-2-1-xhigh"] if role == "devin" else [
                    "powershell", "-Command", "codex --no-daemon -p trusted-dev -m gpt-6.2-sol"
                    if role == "codex" else "opencode -m opencode-go/deepseek-v4.1-flash"])
        self._hc_ls.write_text(json.dumps(hc_roster), encoding="utf-8")
        if self._recording.exists():
            self._recording.unlink()
        options = {"Team": team}
        if structure is not None:
            options["Structure"] = structure
        if pod1_project:
            options["Pod1Project"] = str(pod1_project)
        if lead:
            options["Lead"] = lead
        for key, enabled in (("InHc", in_hc), ("Dry", dry), ("Muse", muse), ("DeepAstra", deep_astra)):
            if enabled:
                options[key] = True
        if self.invoke:
            proc = self.invoke(self._args, options)
        else:
            args = list(self._args)
            for key, value in options.items():
                args.append("-" + key)
                if value is not True:
                    args.append(value)
            proc = subprocess.run(args, capture_output=True, text=True, timeout=60)
        calls = (
            [json.loads(line) for line in self._recording.read_text().splitlines()]
            if self._recording.exists()
            else []
        )
        return proc, calls


@pytest.fixture
def stage(tmp_path, launcher_host):
    return Stage(tmp_path, launcher_host)


def test_refuses_outside_hc(stage):
    proc, calls = stage.run(_hc_ls(), in_hc=False)
    assert proc.returncode == 1
    assert "HC_TERMINAL_ID" in proc.stdout
    assert calls == []


def test_dry_run_no_team_starts_all_three(stage):
    proc, calls = stage.run(_hc_ls())
    assert proc.returncode == 0, proc.stdout + proc.stderr
    lines = proc.stdout.splitlines()
    runs = [line for line in lines if line.startswith("hc run ")]
    assert len(runs) == 3
    # The devin line must start with exactly this prefix; a permission rule matches it.
    assert any(line.startswith("hc run --bg --outlive-parent --name dev-devin") for line in runs)
    assert {line.split("--name ", 1)[1].split(" ", 1)[0] for line in runs} == {
        "dev-codex", "dev-devin", "dev-opencode"}
    assert all("--label team=dev" in line for line in runs)
    assert "codex --no-daemon -p trusted-dev" in proc.stdout
    assert "opencode -m opencode-go/deepseek-v4.1-flash" in proc.stdout
    assert "OPENCODE_CONFIG=" in proc.stdout
    devin = next(line for line in runs if "dev-devin" in line)
    assert "-- devin --model swe-2-1-xhigh" in devin
    assert "--permission-mode dangerous" in devin
    keeps = [line for line in lines if line.startswith("herdr-app do terminal.keep")]
    assert [line.rsplit(" ", 1)[-1] for line in keeps] == ["right", "down", "tab"]
    assert "hc label t1 team=dev role=lead" in lines
    assert calls == [["ls", "--json"], ["ls"], ["get", "t1", "--json"]]


def test_launcher_starts_one_muse_watcher_as_a_lead_child(stage):
    stage.set_watcher_lock(False)
    proc, calls = stage.run(_hc_ls(), dry=False)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    watchers = [c for c in calls if c[0] == "run" and "service=muse" in c]
    assert len(watchers) == 1
    watcher = watchers[0]
    assert watcher[watcher.index("--parent") + 1] == "t1"
    assert "--outlive-parent" not in watcher
    assert "team=dev" in watcher and "role=muse" in watcher and "service=muse" in watcher
    command = watcher[watcher.index("-c") + 1]
    assert "main(['muse','watch'])" in command
    assert watcher[-1].endswith("runtime-one")
    label = next(c for c in calls if c[0] == "label")
    assert calls.index(label) < calls.index(watcher)


def test_without_muse_switch_no_watcher_starts(stage):
    stage.set_watcher_lock(False)
    proc, calls = stage.run(_hc_ls(), dry=False, muse=False)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert not [c for c in calls if c[0] == "run" and "service=muse" in c]
    assert "muse watcher off" in proc.stdout


def test_a_held_muse_lock_reports_external_watcher_and_legacy_task(stage):
    remove_command = "Unregister-ScheduledTask -TaskName 'Muse Mail' -TaskPath '\\Old\\' -Confirm:$false"
    stage.set_watcher_lock(True, pid=12345, legacy_tasks=[{
        "name": "Muse Mail", "path": "\\Old\\", "remove_command": remove_command,
    }])
    proc, calls = stage.run(_hc_ls(), dry=False)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert not [c for c in calls if c[0] == "run" and "service=muse" in c]
    assert "pid 12345" in proc.stdout
    assert "mail handoff is off until" in proc.stdout
    assert "Muse Mail at \\Old\\" in proc.stdout
    assert remove_command in proc.stdout


@pytest.mark.parametrize("config_ok, credentials, reasons", [
    (False, "set", ("config missing or invalid",)),
    (True, "missing", ("credentials missing",)),
    (False, "missing", ("config missing or invalid", "credentials missing")),
])
def test_launcher_explains_why_an_unconfigured_muse_watcher_was_skipped(
    stage, config_ok, credentials, reasons,
):
    stage.set_watcher_lock(False, config_ok=config_ok, credentials=credentials)
    proc, calls = stage.run(_hc_ls(), dry=False)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert not [c for c in calls if c[0] == "run" and "service=muse" in c]
    message = next(line for line in proc.stdout.splitlines() if "muse watcher skipped" in line)
    assert all(reason in message for reason in reasons)


def test_a_labelled_muse_service_is_reused_even_before_it_takes_the_lock(stage):
    roster = _hc_ls()
    service = _unnamed("t30", "muse", "", str(stage.project))
    service["labels"]["service"] = "muse"
    roster["terminals"].append(service)
    stage.set_watcher_lock(False)
    proc, calls = stage.run(roster, dry=False)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert not [c for c in calls if c[0] == "run" and "service=muse" in c]
    assert "muse watcher already live t30" in proc.stdout


def test_a_second_lead_is_refused(stage):
    roster = _hc_ls()
    roster["terminals"].append({"address": "t5", "name": None, "state": "live", "agent": "devin",
                                "labels": {"team": "dev", "role": "lead"}})
    proc, calls = stage.run(roster, dry=False)
    assert proc.returncode != 0, proc.stdout
    assert "t5 already holds role=lead" in proc.stdout
    assert not [c for c in calls if c[0] in {"run", "label", "do"}]


def test_dry_run_all_live_starts_nothing(stage):
    stage.app_ls.write_text(json.dumps(_app_ls("t1", "t9", "t11", "t13")))
    roster = _hc_ls(("t9", "dev-codex"), ("t11", "dev-devin"), ("t13", "dev-opencode"))
    proc, calls = stage.run(roster)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert not [line for line in proc.stdout.splitlines() if line.startswith("hc run ")]
    assert not [line for line in proc.stdout.splitlines() if line.startswith("herdr-app do")]
    assert "already live t9" in proc.stdout
    assert "already live t11" in proc.stdout
    assert "already live t13" in proc.stdout
    assert calls == [["ls", "--json"], ["ls"], ["get", "t1", "--json"],
                     ["get", "t9", "--json"], ["get", "t11", "--json"],
                     ["get", "t13", "--json"]]


def test_empty_shell_is_closed_and_started_again_after_positive_proof(stage):
    roster = _hc_ls()
    roster["terminals"].append(_empty_shell_member(
        "t9", "dev-codex", stage.project, "Microsoft Windows PowerShell\nPS C:\\project>\n"))

    proc, calls = stage.run(roster, dry=False)

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "empty shell t9 (dev-codex) closed after process and prompt proof" in proc.stdout
    gate = next(c for c in _close_gate_calls(calls, "t9", "empty-shell"))
    assert Path(gate[1]) == stage.close_gate
    run = next(c for c in calls if c[0] == "run" and "--name" in c and c[c.index("--name") + 1] == "dev-codex")
    assert calls.index(gate) < calls.index(run)
    assert not [c for c in calls if c[0] == "kill"]
    assert "started" in proc.stdout


def test_every_dry_run_start_goes_through_the_one_cpu_limit_wrapper(stage):
    proc, _ = stage.run(_hc_ls())
    assert proc.returncode == 0, proc.stdout + proc.stderr
    starts = [line.split() for line in proc.stdout.splitlines() if line.startswith("hc run ")]
    assert len(starts) == 3
    for parts in starts:
        helper_index = next((i for i, part in enumerate(parts) if part.endswith("cpu_limit.py")), None)
        assert helper_index is not None, parts
        assert "start" in parts[:parts.index("--", helper_index)]
        assert "--record" in parts[:parts.index("--", helper_index)]
        assert parts[parts.index("--", helper_index) + 1] in {"powershell", "devin"}


def test_cpu_limit_unlimited_warning_is_printed_for_the_started_seat(stage):
    stage.fault.write_text(json.dumps({"query": "cpu-limit-failed"}), encoding="utf-8")
    proc, _ = stage.run(_hc_ls(), dry=False)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "dev-codex cpu limit: CPU limit assignment failed; starting unlimited outside the shared job: Windows error 5" in proc.stdout


def test_wrapped_empty_shell_is_closed_and_started_again_after_positive_proof(stage):
    member = _empty_shell_member(
        "t9", "dev-codex", stage.project, "PS C:\project>" + chr(10),
        foreground_pid=4321, root_pid=4320)
    member["argv"] = ["python", str(stage.team_dir / "cpu_limit.py"), "--state", str(stage.project / ".hx" / "cpu-limit"),
                      "start", "--record", str(stage.project / ".hx" / "cpu-limit" / "record.json"), "--",
                      "powershell", "-NoLogo", "-NoExit", "-Command", "codex --no-daemon -p trusted-dev"]
    member["process_list"] = [
        {"ProcessId": 4320, "ParentProcessId": 1, "Name": "python.exe"},
        {"ProcessId": 4321, "ParentProcessId": 4320, "Name": "powershell.exe"},
    ]
    roster = _hc_ls()
    roster["terminals"].append(member)

    proc, calls = stage.run(roster, dry=False)

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "empty shell t9 (dev-codex) closed after process and prompt proof" in proc.stdout
    assert _close_gate_calls(calls, "t9", "empty-shell")


def test_installed_launcher_fails_clearly_when_pinned_runtime_has_no_close_gate(stage):
    stage.close_gate.unlink()
    proc, calls = stage.run(_hc_ls(), dry=False)

    assert proc.returncode != 0
    assert "shared close gate is missing from the pinned hx runtime" in proc.stdout
    assert not calls


def test_close_gate_refusal_has_no_direct_kill_fallback(stage):
    roster = _hc_ls()
    roster["terminals"].append(_empty_shell_member(
        "t9", "dev-codex", stage.project, "PS C:\project>" + chr(10)))
    stage.fault.write_text(json.dumps({"query": "close-refusal"}))

    proc, calls = stage.run(roster, dry=False)

    assert proc.returncode != 0
    assert "shared close gate refused t9" in proc.stdout
    assert _close_gate_calls(calls, "t9", "empty-shell")
    assert not [c for c in calls if c[0] in {"kill", "run"}]
    assert not [c for c in calls if c[:2] == ["do", "terminal.kill"]]


def test_empty_shell_with_text_at_prompt_is_never_closed(stage):
    roster = _hc_ls()
    roster["terminals"].append(_empty_shell_member(
        "t9", "dev-codex", stage.project, "PS C:\\project> echo do-not-wipe\n"))

    proc, calls = stage.run(roster, dry=False)

    assert proc.returncode != 0
    assert "restored state, process tree, or prompt cannot be proven empty" in proc.stdout
    assert not [c for c in calls if c[0] in {"kill", "run"}]


def test_empty_shell_restart_second_run_noop_and_proves_agent_model_folder(stage):
    roster = _hc_ls()
    roster["terminals"].append(_empty_shell_member(
        "t9", "dev-devin", stage.project, "PS C:\\project>" + "\n"))

    first, first_calls = stage.run(roster, dry=False)

    assert first.returncode == 0, first.stdout + first.stderr
    assert "empty shell t9 (dev-devin) closed" in first.stdout
    saved = json.loads(stage._hc_ls.read_text(encoding="utf-8"))
    started = next(t for t in saved["terminals"] if t.get("name") == "dev-devin" and t.get("state") == "live")

    second, second_calls = stage.run(saved, dry=False)

    assert second.returncode == 0, second.stdout + second.stderr
    proof = f"verified {started['address']} (dev-devin) agent=devin model=swe-2-1-xhigh folder={stage.project.resolve()}"
    assert proof in first.stdout
    assert not [c for c in second_calls if c[0] in {"kill", "run"}]


def test_busy_shell_is_left_and_named(stage):
    member = _empty_shell_member("t9", "dev-codex", stage.project, "PS C:\\project>" + "\n")
    member["status"] = {"state": "working"}
    roster = _hc_ls()
    roster["terminals"].append(member)

    proc, calls = stage.run(roster, dry=False)

    assert proc.returncode != 0
    assert "t9 (dev-codex)" in proc.stdout and "leaving it untouched" in proc.stdout
    assert not [c for c in calls if c[0] == "kill"]


def test_shell_changed_between_proofs_is_refused_and_named(stage):
    for mutation in ("mutate_pid_on_get", "mutate_label_on_get"):
        member = _empty_shell_member("t9", "dev-codex", stage.project, "PS C:\\project>" + "\n")
        member[mutation] = 2
        roster = _hc_ls()
        roster["terminals"].append(member)

        proc, calls = stage.run(roster, dry=False)

        assert proc.returncode != 0
        assert "t9 (dev-codex) changed" in proc.stdout and "refusing to close" in proc.stdout
        assert not [c for c in calls if c[0] == "kill"]


def test_unrestored_hand_opened_shell_is_left_and_named(stage):
    member = _empty_shell_member("t9", "dev-codex", stage.project, "PS C:\\project>\n")
    member.pop("restored")
    roster = _hc_ls()
    roster["terminals"].append(member)

    proc, calls = stage.run(roster, dry=False)

    assert proc.returncode != 0
    assert "t9 (dev-codex)" in proc.stdout and "leaving it untouched" in proc.stdout
    assert not [c for c in calls if c[0] == "kill"]


def test_restored_shell_with_forgotten_test_server_is_left_and_named(stage):
    member = _empty_shell_member("t9", "dev-codex", stage.project, "PS C:\\project>\n")
    member["process_list"].append({"ProcessId": 7777, "ParentProcessId": 4321, "Name": "node.exe"})
    roster = _hc_ls()
    roster["terminals"].append(member)

    proc, calls = stage.run(roster, dry=False)

    assert proc.returncode != 0
    assert "t9 (dev-codex)" in proc.stdout and "leaving it untouched" in proc.stdout
    assert not [c for c in calls if c[0] == "kill"]


def test_incomplete_process_inventory_is_never_closed(stage):
    for rows in (
        [{"ProcessId": 200, "ParentProcessId": 1, "Name": "other.exe"}],
        [{"ProcessId": 200, "ParentProcessId": 1, "Name": "other.exe"}, {"ParentProcessId": 4321, "Name": "pidless.exe"}],
    ):
        member = _empty_shell_member("t9", "dev-codex", stage.project, r"PS C:\\project>\n")
        member["process_list"] = rows
        roster = _hc_ls()
        roster["terminals"].append(member)

        proc, calls = stage.run(roster, dry=False)

        assert proc.returncode != 0
        assert "t9 (dev-codex)" in proc.stdout and "leaving it untouched" in proc.stdout
        assert not [c for c in calls if c[0] == "kill"]


def test_bare_cmd_prompt_and_text_after_powershell_prompt_are_not_empty(stage):
    for screen in (r"C:\project>\n", r"PS C:\\project> echo >\n"):
        roster = _hc_ls()
        roster["terminals"].append(_empty_shell_member("t9", "dev-codex", stage.project, screen))

        proc, calls = stage.run(roster, dry=False)

        assert proc.returncode != 0
        assert "t9 (dev-codex)" in proc.stdout and "leaving it untouched" in proc.stdout
        assert not [c for c in calls if c[0] == "kill"]


def test_foreground_child_is_not_treated_as_an_empty_shell(stage):
    stage.app_ls.write_text(json.dumps(_app_ls("t1", "t9")))
    roster = _hc_ls()
    roster["terminals"].append(_empty_shell_member(
        "t9", "dev-codex", stage.project, "PS C:\\project>\n", foreground_pid=9988, foreground_name="codex.exe"))

    proc, calls = stage.run(roster)

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "already live t9" in proc.stdout
    assert not [line for line in proc.stdout.splitlines() if line.startswith("hc kill ")]


def test_dry_run_one_missing_role(stage):
    stage.app_ls.write_text(json.dumps(_app_ls("t1", "t9", "t13")))
    roster = _hc_ls(("t9", "dev-codex"), ("t13", "dev-opencode"))
    proc, calls = stage.run(roster)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    lines = proc.stdout.splitlines()
    runs = [line for line in lines if line.startswith("hc run ")]
    assert len(runs) == 1
    assert runs[0].startswith("hc run --bg --outlive-parent --name dev-devin")
    assert "hx devin-rules init dev-devin" in lines
    assert [line for line in lines if line.startswith("hx devin-rules init")] == [
        "hx devin-rules init dev-devin"]
    assert not (stage.home / ".herdr-team" / "state" / "dev-devin" / "command-rules.md").exists()
    keeps = [line for line in lines if line.startswith("herdr-app do terminal.keep")]
    assert keeps == ["herdr-app do terminal.keep --terminal t-new-devin --place down"]


def test_finished_terminal_does_not_count_as_live(stage):
    roster = _hc_ls()
    roster["terminals"].append({"address": "t7", "name": "dev-codex", "state": "finished"})
    proc, _ = stage.run(roster)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    runs = [line for line in proc.stdout.splitlines() if line.startswith("hc run ")]
    assert any("--name dev-codex" in line for line in runs)


def test_live_run_places_the_grid(stage):
    proc, calls = stage.run(_hc_ls(), dry=False)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "started t10" in proc.stdout
    assert "started t11" in proc.stdout
    assert "started t12" in proc.stdout
    runs = [c for c in calls if c[0] == "run"]
    assert [c[4] for c in runs] == ["dev-codex", "dev-devin", "dev-opencode"]
    codex_command = runs[0][runs[0].index("-Command") + 1]
    assert "codex --no-daemon -p trusted-dev" in codex_command
    assert str(stage.home) in codex_command
    devin_argv = _cpu_limit_inner(runs[1])
    assert devin_argv[:2] == ["devin", "--model"]
    assert devin_argv[devin_argv.index("--config") + 1].endswith("dev-devin\\config.json")
    assert devin_argv[devin_argv.index("--export") + 1].endswith("dev-devin\\transcript.json")
    assert devin_argv[devin_argv.index("--permission-mode") + 1] == "dangerous"
    # The pane writes setup state into its config, so it gets a fresh template copy.
    assert (stage.home / ".herdr-team" / "state" / "dev-devin" / "config.json").exists()
    assert (stage.home / ".herdr-team" / "state" / "dev-devin" / "command-rules.md").read_text(
        encoding="utf-8").strip() == "stub generated rules"
    dos = [c for c in calls if c[0] == "do"]
    assert dos == [
        ["do", "pane.focus", "--terminal", "t1"],
        ["do", "terminal.keep", "--terminal", "t10", "--place", "right"],
        ["do", "pane.focus", "--terminal", "t1"],
        ["do", "terminal.keep", "--terminal", "t11", "--place", "down"],
        ["do", "terminal.keep", "--terminal", "t12", "--place", "tab"],
    ]
    assert "opencode t12 placed in tab" in proc.stdout
    proc2, calls2 = stage.run(
        _hc_ls(("t10", "dev-codex"), ("t11", "dev-devin"), ("t12", "dev-opencode")),
        dry=False,
    )
    assert proc2.returncode == 0, proc2.stdout + proc2.stderr
    assert not [c for c in calls2 if c[0] == "run"]
    assert not [c for c in calls2 if c[0] == "do"]
    assert "already live t10" in proc2.stdout


@pytest.mark.parametrize("change", ["disabled", "disallowed", "paid", "unavailable"])
def test_devin_admission_refuses_before_any_mutation(stage, change):
    policy = json.loads(stage.policy.read_text())
    if change == "disabled":
        policy["devin"]["enabled"] = False
    elif change == "disallowed":
        policy["devin"]["models"]["medium"] = "swe-2-1-xhigh-lightning"
    else:
        stage.models.write_text(json.dumps({"families": [{"variants": [] if change == "unavailable" else [
            {"model_uid": "swe-2-1-xhigh", "cost_tier": "Paid"}]}]}))
    stage.policy.write_text(json.dumps(policy))
    proc, calls = stage.run(_hc_ls(), dry=False)
    assert proc.returncode != 0, proc.stdout
    assert not [c for c in calls if c[0] in {"run", "label", "do"}], calls


def test_expired_promo_starts_the_team_without_a_devin_pane(stage):
    policy = json.loads(stage.policy.read_text())
    policy["devin"]["promo"]["ends_at"] = "2000-01-01T00:00:00Z"
    stage.policy.write_text(json.dumps(policy))

    proc, calls = stage.run(_hc_ls(), dry=False)

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "skipping devin pane" in proc.stdout
    runs = [call for call in calls if call and call[0] == "run"]
    names = [call[call.index("--name") + 1] for call in runs if "--name" in call]
    assert "dev-devin" not in names
    assert {"dev-codex", "dev-opencode"} <= set(names)


def test_timezoneless_promo_cutoff_is_refused_before_any_mutation(stage):
    policy = json.loads(stage.policy.read_text())
    policy["devin"]["promo"]["ends_at"] = "2099-11-30T10:00:00"
    stage.policy.write_text(json.dumps(policy))

    proc, calls = stage.run(_hc_ls(), dry=False)

    assert proc.returncode != 0, proc.stdout
    assert "policy.devin.promo.ends_at" in proc.stdout
    assert not [c for c in calls if c[0] in {"run", "label", "do"}]


def test_expired_promo_does_not_require_devin_model_inputs(stage):
    policy = json.loads(stage.policy.read_text())
    policy["devin"]["promo"]["ends_at"] = "2000-01-01T00:00:00Z"
    del policy["devin"]["models"]
    stage.policy.write_text(json.dumps(policy))

    proc, calls = stage.run(_hc_ls(), dry=False)

    assert proc.returncode == 0, proc.stdout + proc.stderr
    runs = [call for call in calls if call and call[0] == "run"]
    names = [call[call.index("--name") + 1] for call in runs if "--name" in call]
    assert "dev-devin" not in names
    assert {"dev-codex", "dev-opencode"} <= set(names)


def test_expired_promo_ignores_a_leftover_devin_roster_conflict(stage):
    roster = _hc_ls(("t9", "dev-devin"))
    roster["terminals"][1]["cwd"] = str(stage.home)
    policy = json.loads(stage.policy.read_text())
    policy["devin"]["promo"]["ends_at"] = "2000-01-01T00:00:00Z"
    stage.policy.write_text(json.dumps(policy))

    proc, calls = stage.run(roster, dry=False)

    assert proc.returncode == 0, proc.stdout + proc.stderr
    runs = [call for call in calls if call and call[0] == "run"]
    names = [call[call.index("--name") + 1] for call in runs if "--name" in call]
    assert "dev-devin" not in names
    assert {"dev-codex", "dev-opencode"} <= set(names)


@pytest.mark.parametrize("conflict", ["cwd", "labels", "argv", "duplicate"])
def test_conflicting_live_identity_is_refused(stage, conflict):
    roster = _hc_ls(("t9", "dev-codex"))
    t = roster["terminals"][1]
    if conflict == "cwd":
        t["cwd"] = str(stage.home)
    elif conflict == "labels":
        t["labels"] = {"team": "other", "role": "codex"}
    elif conflict == "argv":
        t["argv"] = ["powershell", "-Command", "Write-Host codex"]
    else:
        roster["terminals"].append(dict(t, address="t99"))
    proc, calls = stage.run(roster, dry=False)
    assert proc.returncode != 0, proc.stdout
    assert "t9" in proc.stdout
    assert not [c for c in calls if c[0] in {"run", "label", "do"}]


@pytest.mark.parametrize("boundary", ["t10", "t11", "t12"])
def test_retry_completes_missing_panes_after_each_placement_failure(stage, boundary):
    stage.app_ls.write_text(json.dumps(_app_ls("t1")))
    stage.fault.write_text(json.dumps({"terminal": boundary}))
    first, _ = stage.run(_hc_ls(), dry=False)
    assert first.returncode != 0
    stage.fault.unlink()
    roster = _hc_ls(("t10", "dev-codex"), ("t11", "dev-devin"), ("t12", "dev-opencode"))
    second, calls = stage.run(roster, dry=False)
    assert second.returncode == 0, second.stdout + second.stderr
    assert not [c for c in calls if c[0] == "run"]
    panes = json.loads(stage.app_ls.read_text(encoding="utf-8-sig"))["spaces"][0]["tabs"][0]["terminals"]
    assert sorted(p["terminal"] for p in panes) == ["t1", "t10", "t11", "t12"]


def test_only_authorized_dev_team_is_supported(stage):
    proc, calls = stage.run(_hc_ls(), team="other", dry=False)
    assert proc.returncode != 0
    assert calls == []


@pytest.mark.parametrize("source", ["hc", "app"])
@pytest.mark.parametrize("document", [{}, {"error": "failed"}, {"terminals": None}, []])
def test_malformed_rosters_fail_closed(stage, source, document):
    if source == "app":
        stage.app_ls.write_text(json.dumps(document))
    proc, calls = stage.run(document if source == "hc" else _hc_ls(), dry=False)
    assert proc.returncode != 0, proc.stdout
    assert not [c for c in calls if c[0] in {"run", "label", "do"}]


@pytest.mark.parametrize("query", ["hc-ls", "hc-get", "app-ls", "models"])
def test_failed_queries_refuse_before_mutation(stage, query):
    stage.fault.write_text(json.dumps({"query": query}))
    proc, calls = stage.run(_hc_ls(("t9", "dev-codex")), dry=False)
    assert proc.returncode != 0
    assert not [c for c in calls if c[0] in {"run", "label", "do"}]


def test_missing_codex_pane_is_placed_before_new_opencode(stage):
    roster = _hc_ls(("t9", "dev-codex"), ("t11", "dev-devin"))
    stage.app_ls.write_text(json.dumps(_app_ls("t1", "t11")))
    proc, calls = stage.run(roster, dry=False)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert [c[4] for c in calls if c[0] == "run"] == ["dev-opencode"]
    assert [c for c in calls if c[:2] == ["do", "terminal.keep"]] == [
        ["do", "terminal.keep", "--terminal", "t9", "--place", "right"],
        ["do", "terminal.keep", "--terminal", "t10", "--place", "tab"],
    ]


def test_live_identity_accepts_canonical_cwd(stage):
    roster = _hc_ls(("t9", "dev-codex"), ("t11", "dev-devin"), ("t13", "dev-opencode"))
    for t in roster["terminals"][1:]:
        t["cwd"] = str(stage.project) + "\\."
    stage.app_ls.write_text(json.dumps(_app_ls("t1", "t9", "t11", "t13")))
    proc, calls = stage.run(roster, dry=False)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert not [c for c in calls if c[0] in {"run", "do"}]


def _unnamed(addr, role, app, cwd, **extra):
    detail = {
        "address": addr, "name": None, "state": "live", "cwd": cwd,
        "labels": {"team": "dev", "role": role},
        "status": {"app": app, "state": "done"},
        "argv": ["powershell.exe", "-NoExit", "-Command", "prompt"],
    }
    detail.update(extra)
    return detail


def test_an_unnamed_labelled_worker_is_reused(stage):
    roster = _hc_ls()
    roster["terminals"].append(_unnamed("t24", "codex", "codex", str(stage.project)))
    roster["terminals"].append(_unnamed("t11", "devin", "devin", str(stage.project)))
    roster["terminals"].append(_unnamed("t13", "opencode", "opencode", str(stage.project)))
    stage.app_ls.write_text(json.dumps(_app_ls("t1", "t24", "t11", "t13")))
    proc, calls = stage.run(roster)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "already live t24" in proc.stdout
    assert not [line for line in proc.stdout.splitlines() if line.startswith("hc run ")]
    proc2, calls2 = stage.run(roster)
    assert proc2.returncode == 0
    assert not [line for line in proc2.stdout.splitlines() if line.startswith("hc run ")]


@pytest.mark.parametrize("kind", ["provider", "cwd"])
def test_an_incompatible_labelled_worker_is_a_conflict(stage, kind):
    t = _unnamed("t24", "codex", "codex", str(stage.project))
    if kind == "provider":
        t["status"] = {"app": "claude-code", "state": "done"}
    else:
        t["cwd"] = str(stage.home)
    roster = _hc_ls()
    roster["terminals"].append(t)
    proc, calls = stage.run(roster, dry=False)
    assert proc.returncode != 0
    assert "t24" in proc.stdout
    assert not [c for c in calls if c[0] in {"run", "label", "do"}]


def test_a_stale_named_teammate_warns_but_never_blocks(stage):
    roster = _hc_ls()
    roster["terminals"].append(_unnamed(
        "t24", "lead", "codex", str(stage.project), name="dev-codex",
        argv=["powershell.exe", "-Command", "codex --no-daemon -p trusted-dev"]))
    stage.app_ls.write_text(json.dumps(_app_ls("t1", "t24")))
    proc, calls = stage.run(roster, lead="t24", dry=False)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "stale" in (proc.stdout + proc.stderr)
    starts = [c for c in calls if c[0] == "run"]
    assert len(starts) == 3
    assert all(c[4] != "dev-codex" for c in starts)
    assert "role=codex" in starts[0]


def test_a_foreign_name_squatter_is_a_conflict(stage):
    roster = _hc_ls()
    roster["terminals"].append({
        "address": "t40", "name": "dev-codex", "state": "live",
        "cwd": str(stage.project), "argv": ["powershell.exe", "-Command", "codex"],
        "labels": {"team": "other", "role": "codex"},
        "status": {"app": "codex", "state": "done"}})
    proc, calls = stage.run(roster, dry=False)
    assert proc.returncode != 0
    assert "t40" in proc.stdout
    assert not [c for c in calls if c[0] in {"run", "label", "do"}]


def test_a_worker_terminal_as_lead_is_refused(stage):
    roster = _hc_ls(("t9", "dev-codex"))
    stage.app_ls.write_text(json.dumps(_app_ls("t1", "t9")))
    proc, calls = stage.run(roster, lead="t9", dry=False)
    assert proc.returncode != 0
    assert "Set-HerdrLead" in proc.stdout
    assert not [c for c in calls if c[0] in {"run", "label", "do"}]


def test_opencode_placement_is_reported_as_a_tab(stage):
    proc, calls = stage.run(_hc_ls())
    assert proc.returncode == 0, proc.stdout + proc.stderr
    keeps = [line for line in proc.stdout.splitlines() if line.startswith("herdr-app do terminal.keep")]
    assert keeps[-1] == "herdr-app do terminal.keep --terminal t-new-opencode --place tab"
    assert "opencode t-new-opencode placed in tab" in proc.stdout
    focus = [line for line in proc.stdout.splitlines() if "pane.focus" in line]
    assert all("t-new-opencode" not in line for line in focus)


def test_recovery_never_splits_an_opencode_lead(stage):
    roster = _hc_ls()
    roster["terminals"].extend([
        _unnamed("t24", "codex", "codex", str(stage.project)),
        _unnamed("t26", "devin", "devin", str(stage.project)),
        _unnamed("t2h", "lead", "opencode", str(stage.project)),
    ])
    stage.app_ls.write_text(json.dumps(_app_ls("t2h", "t26")))
    proc, calls = stage.run(roster, lead="t2h", dry=False)
    assert proc.returncode == 3, proc.stdout + proc.stderr
    assert "ready, 2 seats unverified" in proc.stdout
    keeps = [c for c in calls if c[:2] == ["do", "terminal.keep"]]
    assert keeps and all(c[-1] == "tab" for c in keeps)
    assert not [c for c in calls if c[:2] == ["do", "pane.focus"]]


@pytest.mark.parametrize("status", [{"app": "unrecognized-provider"}, {"app": ""}, {}])
def test_current_unknown_provider_never_falls_back_to_startup_argv(stage, status):
    roster = _hc_ls()
    roster["terminals"].append(_unnamed(
        "t24", "codex", "codex", str(stage.project), status=status,
        argv=["powershell", "-Command", "codex --no-daemon"]))
    proc, calls = stage.run(roster, dry=False)
    assert proc.returncode != 0
    assert "t24" in proc.stdout
    assert not [c for c in calls if c[0] in {"run", "label", "do"}]


def test_dry_run_resolves_installed_tools_without_path(tmp_path):
    # This case changes PATH and compiles executables. Keep its process isolated.
    stage = Stage(tmp_path)
    local = stage.home / "local"
    core = local / "Programs" / "herdr-core"
    app = local / "Programs" / "herdr-app"
    core.mkdir(parents=True)
    app.mkdir(parents=True)
    detail = stage.home / "lead.json"
    detail.write_text(json.dumps(_hc_ls()["terminals"][0]))
    runner = Path(stage._args[5])
    prelude = r'''
$env:LOCALAPPDATA = Join-Path $HomePath 'local'
$env:HX_TEST_HC_LS = $HcLsFile
$env:HX_TEST_HC_DETAIL = Join-Path $HomePath 'lead.json'
$env:HX_TEST_APP_LS = $AppLsFile
$code = @'
using System;
using System.IO;
public class HostFixture {
    public static int Main(string[] args) {
        string tool = Path.GetFileNameWithoutExtension(Environment.GetCommandLineArgs()[0]);
        string key = tool == "herdr-app" ? "HX_TEST_APP_LS" :
            args.Length > 0 && args[0] == "get" ? "HX_TEST_HC_DETAIL" : "HX_TEST_HC_LS";
        Console.WriteLine(File.ReadAllText(Environment.GetEnvironmentVariable(key)));
        return 0;
    }
}
'@
$hcExe = Join-Path $env:LOCALAPPDATA 'Programs\herdr-core\hc.exe'
Add-Type -TypeDefinition $code -OutputAssembly $hcExe -OutputType ConsoleApplication
Copy-Item $hcExe (Join-Path $env:LOCALAPPDATA 'Programs\herdr-app\herdr-app.exe')
$env:PATH = Join-Path $env:SystemRoot 'System32'
'''
    runner.write_text(
        RUNNER.replace("function hc {", "function fixture-hc {")
        .replace("function herdr-app {", "function fixture-app {")
        .replace("$global:LASTEXITCODE = 0", "$global:LASTEXITCODE = 0\n" + prelude),
        encoding="utf-8",
    )
    proc, calls = stage.run(_hc_ls())
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "hc run --bg" in proc.stdout
    assert "--place tab" in proc.stdout
    assert calls == []


def _v1_app_ls(*spaces):
    return {
        "spaces": [
            {
                "id": sid,
                "name": name,
                "folder": folder,
                "tabs": [
                    {
                        "id": "tb-" + sid,
                        "name": "1",
                        "terminals": [
                            {"terminal": addr, "pane": "p" + addr, "sub_agents": []}
                            for addr in terminals
                        ],
                    }
                ],
            }
            for sid, name, folder, terminals in spaces
        ]
    }


def _v1_worker(addr, name, role, provider, cwd, **labels):
    base = {"team": "dev", "role": role}
    base.update(labels)
    argv = {
        "codex": ["powershell", "-NoLogo", "-NoExit", "-Command",
                  "codex --no-daemon -p trusted-dev -m gpt-6.2-sol"],
        "devin": ["devin", "--cloud", "-r", "fake-session-02-secret"],
        "opencode": ["powershell", "-NoLogo", "-NoExit", "-Command",
                     "opencode -m opencode-go/deepseek-v4.1-flash"],
    }[provider]
    member = {
        "address": addr, "name": name, "state": "live", "agent": provider,
        "cwd": str(cwd), "labels": base,
        "status": {"app": provider, "state": "done"}, "argv": argv, "cols": 80, "rows": 40,
    }
    if provider == "devin" and "slot" in labels:
        member["screen_text"] = "Cloud Free (powered by SWE-2.1 XHigh)"
    return member


def _v1_fresh_app(stage):
    return _v1_app_ls(("sp-old", "Old", str(stage.home), ("t1",)))


def _v1_full_app(stage):
    return _v1_app_ls(
        ("sp-leads", "Leads", str(stage.home), ("t1", "t7")),
        ("sp-pod1", "Pod 1", str(stage.pod1), ("t8", "t9")),
        ("sp-pod2", "Pod 2", str(stage.project), ("t10", "t11")),
    )


def _v1_full_roster(stage):
    lead = {
        "address": "t1", "name": None, "state": "live", "agent": "claude-code",
        "status": {"app": "claude-code", "state": "done"},
        "labels": {"team": "dev", "role": "lead"},
        "cwd": str(stage.project), "argv": ["claude"],
    }
    workers = [
        _v1_worker("t7", "dev-sol-orch", "sol-orch", "codex", stage.project),
        _v1_worker("t8", "dev-sol1", "sol1", "codex", stage.pod1, pod="1"),
        _v1_worker("t9", "dev-cloud1", "cloud1", "devin", stage.pod1,
                   pod="1", slot="DEVIN-CLOUD-02"),
        _v1_worker("t10", "dev-sol2", "sol2", "codex", stage.project, pod="2"),
        _v1_worker("t11", "dev-cloud2", "cloud2", "devin", stage.project,
                   pod="2", slot="DEVIN-CLOUD-01"),
    ]
    return {"hidden_finished": 0, "terminals": [lead, *workers]}


def _v1_attached_registry(stage):
    stage.set_registry(
        {"slot": "DEVIN-CLOUD-01", "session_id": "fake-session-01-secret",
         "billing_mode": "free", "status": "attached", "terminal": "t11", "model": "swe-2-1-xhigh"},
        {"slot": "DEVIN-CLOUD-02", "session_id": "fake-session-02-secret",
         "billing_mode": "free", "status": "attached", "terminal": "t9", "model": "swe-2-1-xhigh"},
    )


def _v1_builder_policy(stage, builders=None):
    builders = builders if builders is not None else [
        {"role": "devin1", "kind": "devin", "pod": "1", "parent": "sol1", "space": "Pod 1"},
        {"role": "opencode1", "kind": "opencode", "pod": "1", "parent": "sol1", "space": "Pod 1"},
        {"role": "devin2", "kind": "devin", "pod": "2", "parent": "sol2", "space": "Pod 2"},
        {"role": "opencode2", "kind": "opencode", "pod": "2", "parent": "sol2", "space": "Pod 2"},
    ]
    policy = json.loads(stage.policy.read_text(encoding="utf-8"))
    team = {
        "sol-orch": {"kind": "codex", "model": "gpt-6.2-sol", "space": "Leads"},
        "sol1": {"kind": "codex", "space": "Pod 1", "cloud": "cloud1"},
        "cloud1": {"kind": "devin", "space": "Pod 1", "slot": "DEVIN-CLOUD-02", "parent": "sol1"},
        "sol2": {"kind": "codex", "space": "Pod 2", "cloud": "cloud2"},
        "cloud2": {"kind": "devin", "space": "Pod 2", "slot": "DEVIN-CLOUD-01", "parent": "sol2"},
    }
    for builder in builders:
        team[builder["role"]] = {key: value for key, value in builder.items() if key != "role"}
    policy["team_v1"] = team
    stage.policy.write_text(json.dumps(policy), encoding="utf-8")


def _v1_builder_members(stage):
    members = [
        _v1_worker("t14", "dev-devin1", "devin1", "devin", stage.pod1, pod="1"),
        _v1_worker("t15", "dev-opencode1", "opencode1", "opencode", stage.pod1, pod="1"),
        _v1_worker("t16", "dev-devin2", "devin2", "devin", stage.project, pod="2"),
        _v1_worker("t17", "dev-opencode2", "opencode2", "opencode", stage.project, pod="2"),
    ]
    for member in members:
        role = member["labels"]["role"]
        if role not in {"devin1", "devin2"}:
            continue
        state = stage.home / ".herdr-team" / "state" / f"dev-{role}"
        member["argv"] = [
            "devin", "--model", POLICY["devin"]["models"]["medium"],
            "--config", str(state / "config.json"),
            "--permission-mode", "dangerous",
            "--export", str(state / "transcript.json"),
        ]
    return members


def _v1_builder_roster(stage):
    roster = _v1_full_roster(stage)
    roster["terminals"].extend(_v1_builder_members(stage))
    return roster


def _v1_builder_app(stage):
    return _v1_app_ls(
        ("sp-leads", "Leads", str(stage.home), ("t1", "t7")),
        ("sp-pod1", "Pod 1", str(stage.pod1), ("t8", "t9", "t14", "t15")),
        ("sp-pod2", "Pod 2", str(stage.project), ("t10", "t11", "t16", "t17")),
    )


def test_v1_dry_run_prints_full_layout_without_real_session_ids(stage):
    stage.app_ls.write_text(json.dumps(_v1_fresh_app(stage)))
    stage.set_registry()

    proc, calls = stage.run(_hc_ls(), structure="v1")

    assert proc.returncode == 0, proc.stdout + proc.stderr
    out = proc.stdout
    lines = out.splitlines()
    assert "hc label t1 team=dev role=lead" in lines
    assert "herdr-app do space.rename --id sp-old --name Leads" in lines
    assert "fake-session-01-secret" not in out
    assert "fake-session-02-secret" not in out

    coordinator_run = next(line for line in lines
                     if line.startswith("hc run --bg --outlive-parent --name dev-sol-orch"))
    assert "-m gpt-6.2-sol" in coordinator_run
    assert "-c model_reasoning_effort=medium" in coordinator_run
    assert "-c mcp_servers.codedb.enabled=false" in coordinator_run
    assert "-c mcp_servers.davinci_resolve.enabled=false" in coordinator_run

    assert out.count("-c mcp_servers.codedb.enabled=false") == 3
    assert out.count("-c mcp_servers.davinci_resolve.enabled=false") == 3
    for plugin in ("computer-use", "unified-computer-use"):
        flag = f"-c plugins.{plugin}@openai-bundled.enabled=false"
        assert flag in coordinator_run
        assert out.count(flag) == 3
    assert out.count("-m gpt-6.2-sol") == 3

    assert f"herdr-app do space.new --name 'Pod 1' --folder {stage.pod1}" in out
    assert f"herdr-app do space.new --name 'Pod 2' --folder {stage.project}" in out

    sol1_run = next(line for line in lines
                    if line.startswith("hc run --bg --outlive-parent --name dev-sol1"))
    assert f"--cwd {stage.pod1}" in sol1_run
    assert "--label pod=1" in sol1_run
    assert "-m gpt-6.2-sol" in sol1_run

    cloud1_run = next(line for line in lines
                      if line.startswith("hc run --bg --outlive-parent --parent t-new-sol1 "
                                         "--name dev-cloud1"))
    assert f"--cwd {stage.pod1}" in cloud1_run
    assert "--label role=cloud1" in cloud1_run
    assert "--label pod=1" in cloud1_run
    assert "--label slot=DEVIN-CLOUD-02" in cloud1_run
    assert "-- devin --cloud -r '<redacted>'" in cloud1_run
    cloud2_run = next(line for line in lines
                      if line.startswith("hc run --bg --outlive-parent --parent t-new-sol2 "
                                         "--name dev-cloud2"))
    assert "--label slot=DEVIN-CLOUD-01" in cloud2_run
    assert "-- devin --cloud -r '<redacted>'" in cloud2_run

    assert "hx cloud worker reserve DEVIN-CLOUD-02 --role cloud1 --json" in lines
    assert ("hx cloud worker attach DEVIN-CLOUD-02 --terminal t-new-cloud1 "
            "--json --reservation dry-run-reservation") in lines
    assert "hx cloud worker reserve DEVIN-CLOUD-01 --role cloud2 --json" in lines
    assert ("hx cloud worker attach DEVIN-CLOUD-01 --terminal t-new-cloud2 "
            "--json --reservation dry-run-reservation") in lines

    keeps = [line for line in lines if line.startswith("herdr-app do terminal.keep")]
    assert keeps == [
        "herdr-app do terminal.keep --terminal t-new-sol-orch --place right",
        "herdr-app do terminal.keep --terminal t-new-sol1 --place right",
        "herdr-app do terminal.keep --terminal t-new-cloud1 --place right",
        "herdr-app do terminal.keep --terminal t-new-sol2 --place right",
        "herdr-app do terminal.keep --terminal t-new-cloud2 --place right",
    ]
    assert not [line for line in lines if line.startswith("herdr-app do terminal.kill")]
    setup_labels = [line for line in lines if line.startswith("hc label t-new-shell-")]
    assert setup_labels == [
        "hc label t-new-shell-sol1 purpose=setup setup_id=t-new-shell-sol1",
        "hc label t-new-shell-sol2 purpose=setup setup_id=t-new-shell-sol2",
    ]
    gates = [line for line in lines if " close-address --address t-new-shell-" in line]
    assert len(gates) == 2
    assert all("--reason setup --json" in line and line.endswith("--pretend") for line in gates)
    assert any("--address t-new-shell-sol1" in line for line in gates)
    assert any("--address t-new-shell-sol2" in line for line in gates)
    for slot, cloud in (("DEVIN-CLOUD-02", "cloud1"), ("DEVIN-CLOUD-01", "cloud2")):
        wait = f"hc wait t-new-{cloud} --timeout 10 --json"
        attach = f"hx cloud worker attach {slot} --terminal t-new-{cloud} --json --reservation dry-run-reservation"
        assert lines.index(keeps[-1]) < lines.index(wait) < lines.index(attach)
    assert "herdr-app do pane.focus --terminal t1" in lines
    assert "herdr-app do pane.focus --terminal t-new-shell-sol1" in lines
    assert "herdr-app do pane.focus --terminal t-new-sol1" in lines
    assert calls == [["ls", "--json"], ["ls"], ["get", "t1", "--json"]]


def test_v1_builders_missing_start_beside_their_sol_in_dry_run(stage):
    _v1_builder_policy(stage)
    stage.app_ls.write_text(json.dumps(_v1_full_app(stage)))
    _v1_attached_registry(stage)

    proc, _ = stage.run(_v1_full_roster(stage), structure="v1")

    assert proc.returncode == 0, proc.stdout + proc.stderr
    lines = proc.stdout.splitlines()
    runs = [line for line in lines if line.startswith("hc run ")]
    assert len(runs) == 4
    for role, parent, cwd in (
        ("devin1", "t8", stage.pod1), ("opencode1", "t8", stage.pod1),
        ("devin2", "t10", stage.project), ("opencode2", "t10", stage.project),
    ):
        run = next(line for line in runs if f" --name dev-{role} " in line)
        assert f"--parent {parent}" in run
        assert f"--cwd {cwd}" in run
        assert f"--label role={role}" in run
    devin_run = next(line for line in runs if " --name dev-devin1 " in line)
    assert "-- devin --model swe-2-1-xhigh" in devin_run
    assert "--permission-mode dangerous" in devin_run
    assert r".herdr-team\state\dev-devin1\config.json" in devin_run
    assert "devin --cloud" not in devin_run
    assert "hx devin-rules init dev-devin1" in lines
    assert "hx devin-rules init dev-devin2" in lines
    assert sorted(line for line in lines if line.startswith("hx devin-rules init")) == [
        "hx devin-rules init dev-devin1", "hx devin-rules init dev-devin2"]
    assert not [line for line in lines if line.startswith("hx devin-rules init")
                and ("sol-orch" in line or "astra-deep" in line)]
    assert not (stage.home / ".herdr-team" / "state" / "dev-devin1" / "command-rules.md").exists()
    assert not (stage.home / ".herdr-team" / "state" / "dev-devin2" / "command-rules.md").exists()
    for role in ("opencode1", "opencode2"):
        run = next(line for line in runs if f" --name dev-{role} " in line)
        assert f"$env:OPENCODE_DB=(hx opencode-db {role});" in run
        assert run.index("OPENCODE_DB") < run.index("opencode -m ")
    keeps = [line for line in lines if line.startswith("herdr-app do terminal.keep")]
    assert keeps == [
        "herdr-app do terminal.keep --terminal t-new-devin1 --place down",
        "herdr-app do terminal.keep --terminal t-new-opencode1 --place down",
        "herdr-app do terminal.keep --terminal t-new-devin2 --place down",
        "herdr-app do terminal.keep --terminal t-new-opencode2 --place down",
    ]
    assert "herdr-app do pane.focus --terminal t8" in lines
    assert "herdr-app do pane.focus --terminal t9" in lines
    assert "herdr-app do pane.focus --terminal t10" in lines
    assert "herdr-app do pane.focus --terminal t11" in lines


def test_v1_builders_all_live_rerun_starts_and_places_nothing(stage):
    _v1_builder_policy(stage)
    stage.app_ls.write_text(json.dumps(_v1_builder_app(stage)))
    _v1_attached_registry(stage)

    proc, calls = stage.run(_v1_builder_roster(stage), structure="v1", dry=False, muse=False)

    assert proc.returncode == 0, proc.stdout + proc.stderr
    lines = proc.stdout.splitlines()
    assert not [line for line in lines if line.startswith("hc run ")]
    assert not [line for line in lines if line.startswith("herdr-app do terminal.keep")]
    for role, terminal in (("devin1", "t14"), ("opencode1", "t15"), ("devin2", "t16"), ("opencode2", "t17")):
        assert f"{role} {terminal} already has a pane" in lines
    assert not [c for c in calls if c[0] in {"run", "label", "do", "kill"}]


def test_v1_unknown_builder_kind_is_refused_before_anything_starts(stage):
    _v1_builder_policy(stage, builders=[
        {"role": "badbuilder", "kind": "claude", "pod": "1", "parent": "sol1", "space": "Pod 1"},
    ])
    stage.app_ls.write_text(json.dumps(_v1_fresh_app(stage)))

    proc, calls = stage.run(_hc_ls(), structure="v1", dry=False)

    assert proc.returncode != 0
    assert "unknown kind 'claude'" in proc.stdout
    assert calls == []


def test_v1_paid_devin_builder_model_is_refused_before_mutation(stage):
    _v1_builder_policy(stage)
    stage.models.write_text(json.dumps(PAID_MODELS))
    stage.app_ls.write_text(json.dumps(_v1_full_app(stage)))
    _v1_attached_registry(stage)

    proc, calls = stage.run(_v1_full_roster(stage), structure="v1", dry=False)

    assert proc.returncode != 0, proc.stdout
    assert "not Free" in proc.stdout or "unavailable" in proc.stdout
    assert not [c for c in calls if c[0] in {"run", "label", "do"}]


@pytest.mark.parametrize("argv", [
    ["devin", "--model", "swe-2-1-max", "--permission-mode", "dangerous"],
    ["devin", "--permission-mode", "dangerous"],
    ["devin", "--model", "swe-2-1-xhigh", "--model", "swe-2-1-max", "--permission-mode", "dangerous"],
    ["devin", "--cloud", "-r", "fake-session-02-secret", "--model", "swe-2-1-xhigh"],
])
def test_v1_live_devin_builder_model_conflict_is_refused_before_mutation(stage, argv):
    _v1_builder_policy(stage)
    stage.app_ls.write_text(json.dumps(_v1_builder_app(stage)))
    _v1_attached_registry(stage)
    roster = _v1_builder_roster(stage)
    member = next(m for m in roster["terminals"] if m.get("name") == "dev-devin1")
    member["argv"] = argv

    proc, calls = stage.run(roster, structure="v1", dry=False, muse=False)

    assert proc.returncode != 0, proc.stdout
    assert "exactly --model swe-2-1-xhigh" in proc.stdout
    assert not [c for c in calls if c[0] in {"run", "label", "do", "kill"}]


def test_v1_live_devin_builder_still_requires_a_free_configured_model(stage):
    _v1_builder_policy(stage)
    stage.models.write_text(json.dumps(PAID_MODELS))
    stage.app_ls.write_text(json.dumps(_v1_builder_app(stage)))
    _v1_attached_registry(stage)

    proc, calls = stage.run(_v1_builder_roster(stage), structure="v1", dry=False, muse=False)

    assert proc.returncode != 0, proc.stdout
    assert "not Free" in proc.stdout or "unavailable" in proc.stdout
    assert not [c for c in calls if c[0] in {"run", "label", "do", "kill"}]


def test_v1_astra_and_deep_astra_models_and_efforts_are_independent(stage):
    policy = json.loads(stage.policy.read_text(encoding="utf-8"))
    policy["team_v1"] = {
        "sol-orch": {"kind": "codex", "model": "gpt-6.3-astra-main", "effort": "medium", "space": "Leads"},
        "astra-deep": {"kind": "codex", "model": "gpt-6.3-astra-deep", "effort": "xhigh", "space": "Leads"},
    }
    stage.policy.write_text(json.dumps(policy), encoding="utf-8")
    stage.app_ls.write_text(json.dumps(_v1_fresh_app(stage)))

    proc, _ = stage.run(_hc_ls(), structure="v1", deep_astra=True)

    assert proc.returncode == 0, proc.stdout + proc.stderr
    lines = proc.stdout.splitlines()
    coordinator_run = next(line for line in lines if line.startswith("hc run --bg --outlive-parent --name dev-sol-orch "))
    deep_run = next(line for line in lines if line.startswith("hc run --bg --outlive-parent --name dev-astra-deep "))
    assert "-m gpt-6.3-astra-main" in coordinator_run
    assert "-c model_reasoning_effort=medium" in coordinator_run
    assert "-m gpt-6.3-astra-deep" in deep_run
    assert "-c model_reasoning_effort=xhigh" in deep_run


def test_v1_small_pod_panes_put_builders_in_tabs(stage):
    _v1_builder_policy(stage)
    stage.app_ls.write_text(json.dumps(_v1_full_app(stage)))
    _v1_attached_registry(stage)
    roster = _v1_full_roster(stage)
    for terminal in roster["terminals"]:
        terminal["cols"] = 60
        terminal["rows"] = 30

    proc, _ = stage.run(roster, structure="v1")

    assert proc.returncode == 0, proc.stdout + proc.stderr
    keeps = [line for line in proc.stdout.splitlines() if line.startswith("herdr-app do terminal.keep")]
    assert keeps == [
        "herdr-app do terminal.keep --terminal t-new-devin1 --place tab",
        "herdr-app do terminal.keep --terminal t-new-opencode1 --place tab",
        "herdr-app do terminal.keep --terminal t-new-devin2 --place tab",
        "herdr-app do terminal.keep --terminal t-new-opencode2 --place tab",
    ]


def test_v1_cold_launch_without_anchor_geometry_puts_builders_in_tabs(stage):
    _v1_builder_policy(stage)
    stage.app_ls.write_text(json.dumps(_v1_fresh_app(stage)))
    stage.set_registry()

    proc, _ = stage.run(_hc_ls(), structure="v1", muse=False)

    assert proc.returncode == 0, proc.stdout + proc.stderr
    lines = proc.stdout.splitlines()
    keeps = [
        line for line in lines
        if line.startswith("herdr-app do terminal.keep")
        and any(f"--terminal t-new-{role} " in line for role in ("devin1", "opencode1", "devin2", "opencode2"))
    ]
    assert len(keeps) == 4
    assert all(line.endswith("--place tab") for line in keeps)


@pytest.mark.parametrize("rows,expected", [
    (42, ["down", "tab", "tab"]),
    (100, ["down", "down", "tab"]),
])
@pytest.mark.parametrize("dry", [True, False])
def test_v1_repeated_builders_on_one_anchor_use_tabs_after_the_split_floor(stage, dry, rows, expected):
    _v1_builder_policy(stage, builders=[
        {"role": "devin1", "kind": "devin", "pod": "1", "parent": "sol1", "space": "Pod 1"},
        {"role": "maker1", "kind": "devin", "pod": "1", "parent": "sol1", "space": "Pod 1"},
        {"role": "mender1", "kind": "devin", "pod": "1", "parent": "sol1", "space": "Pod 1"},
    ])
    stage.app_ls.write_text(json.dumps(_v1_full_app(stage)))
    _v1_attached_registry(stage)
    roster = _v1_full_roster(stage)
    sol = next(m for m in roster["terminals"] if m.get("name") == "dev-sol1")
    sol.update(cols=100, rows=rows)

    proc, calls = stage.run(roster, structure="v1", dry=dry, muse=False)

    assert proc.returncode == 0, proc.stdout + proc.stderr
    if dry:
        keeps = [line for line in proc.stdout.splitlines() if line.startswith("herdr-app do terminal.keep")]
        places = [line.rsplit(" ", 1)[-1] for line in keeps]
    else:
        places = [c[-1] for c in calls if c[:2] == ["do", "terminal.keep"]]
    assert places == expected


def test_v1_default_roster_omits_deep_astra(stage):
    stage.app_ls.write_text(json.dumps(_v1_fresh_app(stage)))

    proc, _ = stage.run(_hc_ls(), structure="v1")

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "dev-astra-deep" not in proc.stdout
    assert "gpt-6.3-astra" not in proc.stdout
    coordinator_run = next(line for line in proc.stdout.splitlines() if line.startswith(
        "hc run --bg --outlive-parent --name dev-sol-orch "))
    assert "-m gpt-6.2-sol -c model_reasoning_effort=medium" in coordinator_run
    assert proc.stdout.count("-c mcp_servers.codedb.enabled=false") == 3


def test_v1_deep_astra_flag_adds_the_opt_in_seat_in_leads(stage):
    stage.app_ls.write_text(json.dumps(_v1_fresh_app(stage)))

    proc, calls = stage.run(_hc_ls(), structure="v1", deep_astra=True)

    assert proc.returncode == 0, proc.stdout + proc.stderr
    lines = proc.stdout.splitlines()
    deep_run = next(line for line in lines if line.startswith(
        "hc run --bg --outlive-parent --name dev-astra-deep "))
    assert "--label team=dev" in deep_run
    assert "--label role=astra-deep" in deep_run
    assert f"--cwd {stage.project}" in deep_run
    assert "-m gpt-6.3-astra" in deep_run
    assert "-c model_reasoning_effort=high" in deep_run
    for flag in (
        "-c mcp_servers.codedb.enabled=false",
        "-c mcp_servers.davinci_resolve.enabled=false",
        "-c plugins.computer-use@openai-bundled.enabled=false",
        "-c plugins.unified-computer-use@openai-bundled.enabled=false",
    ):
        assert flag in deep_run
    assert proc.stdout.count("-c mcp_servers.codedb.enabled=false") == 4
    assert proc.stdout.count("-m gpt-6.3-astra") == 1
    coordinator_run = next(line for line in lines if line.startswith(
        "hc run --bg --outlive-parent --name dev-sol-orch "))
    assert "-m gpt-6.2-sol" in coordinator_run

    assert [line for line in lines if line.startswith("herdr-app do space.new")] == [
        f"herdr-app do space.new --name 'Pod 1' --folder {stage.pod1} --tab 1 --focus false",
        f"herdr-app do space.new --name 'Pod 2' --folder {stage.project} --tab 1 --focus false",
    ]
    keeps = [line for line in lines if line.startswith("herdr-app do terminal.keep")]
    assert keeps == [
        "herdr-app do terminal.keep --terminal t-new-sol-orch --place right",
        "herdr-app do terminal.keep --terminal t-new-astra-deep --place right",
        "herdr-app do terminal.keep --terminal t-new-sol1 --place right",
        "herdr-app do terminal.keep --terminal t-new-cloud1 --place right",
        "herdr-app do terminal.keep --terminal t-new-sol2 --place right",
        "herdr-app do terminal.keep --terminal t-new-cloud2 --place right",
    ]
    anchor_focus = lines.index("herdr-app do pane.focus --terminal t-new-sol-orch")
    deep_keep = lines.index(
        "herdr-app do terminal.keep --terminal t-new-astra-deep --place right")
    assert anchor_focus < deep_keep
    assert "astra-deep t-new-astra-deep placed in right" in lines
    assert calls == [["ls", "--json"], ["ls"], ["get", "t1", "--json"]]


def test_v1_deep_astra_restores_beside_an_existing_coordinator_in_leads(stage):
    stage.app_ls.write_text(json.dumps(_v1_full_app(stage)))
    _v1_attached_registry(stage)

    proc, calls = stage.run(_v1_full_roster(stage), structure="v1", deep_astra=True)

    assert proc.returncode == 0, proc.stdout + proc.stderr
    lines = proc.stdout.splitlines()
    runs = [line for line in lines if line.startswith("hc run ")]
    assert len(runs) == 1
    assert runs[0].startswith("hc run --bg --outlive-parent --name dev-astra-deep ")
    assert "sol-orch t7 already has a pane" in lines
    assert "herdr-app do pane.focus --terminal t7" in lines
    assert ("herdr-app do terminal.keep --terminal t-new-astra-deep --place right"
            in lines)
    assert [line for line in lines if line.startswith("herdr-app do space.new")] == []
    assert not [c for c in calls if c[0] in {"run", "label", "do"}]


def test_v1_deep_astra_is_reused_when_already_live(stage):
    stage.app_ls.write_text(json.dumps(_v1_app_ls(
        ("sp-leads", "Leads", str(stage.home), ("t1", "t7", "t13")),
        ("sp-pod1", "Pod 1", str(stage.pod1), ("t8", "t9")),
        ("sp-pod2", "Pod 2", str(stage.project), ("t10", "t11")),
    )))
    _v1_attached_registry(stage)
    roster = _v1_full_roster(stage)
    deep = _v1_worker("t13", "dev-astra-deep", "astra-deep", "codex", stage.project)
    roster["terminals"].append(deep)

    proc, calls = stage.run(roster, structure="v1", deep_astra=True)

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "astra-deep t13 already has a pane" in proc.stdout
    assert not [line for line in proc.stdout.splitlines() if line.startswith("hc run ")]
    assert not [c for c in calls if c[0] in {"run", "label", "do"}]


def test_v1_pod1_project_is_configurable(stage, tmp_path):
    custom = tmp_path / "other-pod"
    (custom / ".git").mkdir(parents=True)
    stage.app_ls.write_text(json.dumps(_v1_fresh_app(stage)))

    proc, _ = stage.run(_hc_ls(), structure="v1", pod1_project=custom)

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert f"herdr-app do space.new --name 'Pod 1' --folder {custom}" in proc.stdout
    assert f"--name dev-sol1 --cwd {custom}" in proc.stdout
    assert f"--name dev-cloud1 --cwd {custom}" in proc.stdout


def test_v1_repeated_dry_run_reuses_everything_and_adopts_cloud_panes(stage):
    stage.app_ls.write_text(json.dumps(_v1_full_app(stage)))
    _v1_attached_registry(stage)

    proc, calls = stage.run(_v1_full_roster(stage), structure="v1")

    assert proc.returncode == 0, proc.stdout + proc.stderr
    out = proc.stdout
    lines = out.splitlines()
    assert "hc label t1 team=dev role=lead" not in lines
    assert any(line.startswith("hc run ") for line in lines) is False
    assert not [line for line in lines if line.startswith("herdr-app do ")]
    assert "hx cloud worker attach DEVIN-CLOUD-02 --terminal t9 --json" in lines
    assert "hx cloud worker attach DEVIN-CLOUD-01 --terminal t11 --json" in lines
    assert all("--reservation" not in line for line in lines)
    assert "fake-session-01-secret" not in out
    assert "fake-session-02-secret" not in out
    for role, terminal in (("sol-orch", "t7"), ("sol1", "t8"), ("cloud1", "t9"),
                           ("sol2", "t10"), ("cloud2", "t11")):
        assert f"{role} {terminal} already has a pane" in lines
    assert "already live t7" in lines
    assert "already live t9" in lines
    assert not [c for c in calls if c[0] in {"run", "label", "do"}]


def test_v1_muse_watcher_is_still_started_before_seats(stage):
    stage.app_ls.write_text(json.dumps(_v1_fresh_app(stage)))
    stage.set_watcher_lock(False)

    proc, _ = stage.run(_hc_ls(), structure="v1")

    assert proc.returncode == 0, proc.stdout + proc.stderr
    lines = proc.stdout.splitlines()
    label_index = lines.index("hc label t1 team=dev role=lead")
    muse_index = next(i for i, line in enumerate(lines)
                      if line.startswith("hc run --bg --parent t1 --name dev-muse"))
    assert label_index < muse_index
    assert any(line.startswith("hc run --bg --outlive-parent --name dev-sol1")
               for line in lines)


@pytest.mark.parametrize("case,message", [
    ("paid", "not a Free session"),
    ("missing_session", "no valid provisioned session id"),
    ("missing_slot", "not registered"),
    ("unavailable", "unavailable"),
])
def test_v1_refuses_an_unusable_cloud_registry_before_mutation(stage, case, message):
    stage.app_ls.write_text(json.dumps(_v1_fresh_app(stage)))
    slots = [
        {"slot": "DEVIN-CLOUD-01", "session_id": "fake-session-01-secret",
         "billing_mode": "free", "status": "available"},
        {"slot": "DEVIN-CLOUD-02", "session_id": "fake-session-02-secret",
         "billing_mode": "free", "status": "available"},
    ]
    if case == "paid":
        slots[0]["billing_mode"] = "paid"
    elif case == "missing_session":
        slots[0]["session_id"] = ""
    elif case == "missing_slot":
        slots = slots[:1]
    elif case == "unavailable":
        slots[0]["status"] = "unavailable"
    stage.set_registry(*slots)

    proc, calls = stage.run(_hc_ls(), structure="v1", dry=False)

    assert proc.returncode != 0, proc.stdout
    assert message in proc.stdout
    assert "fake-session-01-secret" not in proc.stdout
    assert not [line for line in proc.stdout.splitlines()
                if line.startswith(("hc run ", "hc label ", "herdr-app do "))]
    assert not [c for c in calls if c[0] in {"run", "label", "do"}]


def test_v1_conflicting_live_roster_is_refused_before_mutation(stage):
    stage.app_ls.write_text(json.dumps(_v1_full_app(stage)))
    _v1_attached_registry(stage)
    roster = _v1_full_roster(stage)
    roster["terminals"][2]["cwd"] = str(stage.home)

    proc, calls = stage.run(roster, structure="v1", dry=False)

    assert proc.returncode != 0, proc.stdout
    assert "Conflicting live terminal t8" in proc.stdout
    assert not [c for c in calls if c[0] in {"run", "label", "do"}]


def test_q2503_all_live_legacy_director_and_flying_panes_refused_without_mutation(stage):
    stage.app_ls.write_text(json.dumps(_v1_app_ls(
        ("sp-leads", "Leads", str(stage.home), ("t1", "t7")),
        ("sp-pod1", "Pod 1", str(stage.pod1), ("t8", "t9")),
        ("sp-pod2", "Pod 2", str(stage.project), ("t10", "t11")),
        ("sp-opencode", "OpenCode", str(stage.project), ("t12",)),
    )))
    _v1_attached_registry(stage)
    roster = _v1_full_roster(stage)
    coordinator = next(t for t in roster["terminals"] if t.get("address") == "t7")
    coordinator.update(name="dev-astra", labels={"team": "dev", "role": "astra"})
    roster["terminals"].append(
        _v1_worker("t12", "dev-opencode", "opencode", "opencode", stage.project))

    proc, calls = stage.run(roster, structure="v1", dry=False, muse=False)

    assert proc.returncode != 0, proc.stdout
    assert "Legacy coordinator role astra is still live at t7" in proc.stdout
    assert "Retired flying seat role opencode is still live at t12" in proc.stdout
    assert "hc label t7 team=dev role=sol-orch" in proc.stdout
    assert "hx alias activate --team dev" in proc.stdout
    assert "herdr-app do terminal.kill --terminal t12" in proc.stdout
    assert not [c for c in calls if c[0] in {"run", "label", "do", "kill"}]
    assert not [line for line in proc.stdout.splitlines()
                if line.startswith(("hc run ", "hc label ", "herdr-app do "))]


# --- Q-2403: omitted -Structure with -Muse on an existing v1 team -------------


def test_q2403_omitted_structure_muse_on_existing_v1_starts_only_the_watcher(stage):
    """Q-2198 reproduction: rerunning the canonical launcher with -Muse alone
    (Structure unbound) against a positively identified existing v1 team must
    target only the missing Muse watcher on the existing lead — never the
    unwanted flat dev-codex/dev-devin launch the flat default produced."""
    stage.app_ls.write_text(json.dumps(_v1_full_app(stage)))
    _v1_attached_registry(stage)
    stage.set_watcher_lock(False)

    proc, calls = stage.run(_v1_full_roster(stage), structure=None, dry=False)

    assert proc.returncode == 0, proc.stdout + proc.stderr
    runs = [c for c in calls if c[0] == "run"]
    assert len(runs) == 1
    watcher = runs[0]
    assert "service=muse" in watcher
    assert watcher[watcher.index("--parent") + 1] == "t1"
    assert "--outlive-parent" not in watcher
    # Exact call trace: roster + app reads, one get per live terminal, the one
    # watcher run. No label, no herdr-app do, no worker run, no cloud attach.
    gets = [["get", a, "--json"] for a in ("t1", "t7", "t8", "t9", "t10", "t11")]
    assert calls == [["ls", "--json"], ["ls"], *gets, watcher]
    assert not [c for c in calls if c[0] in {"label", "do"}]
    lines = proc.stdout.splitlines()
    assert not [line for line in lines if line.startswith(
        ("hc label", "herdr-app do", "hx cloud worker"))]
    assert not [line for line in lines if line.startswith("hc run --bg --outlive-parent")]
    assert "muse watcher" in proc.stdout


def test_q2403_omitted_structure_muse_watcher_already_live_starts_nothing(stage):
    stage.app_ls.write_text(json.dumps(_v1_full_app(stage)))
    _v1_attached_registry(stage)
    roster = _v1_full_roster(stage)
    service = _unnamed("t30", "muse", "", str(stage.project))
    service["labels"]["service"] = "muse"
    roster["terminals"].append(service)
    stage.set_watcher_lock(False)

    proc, calls = stage.run(roster, structure=None, dry=False)

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert not [c for c in calls if c[0] in {"run", "label", "do"}]
    assert "muse watcher already live t30" in proc.stdout


def test_q2403_omitted_structure_muse_lock_held_elsewhere_starts_nothing(stage):
    stage.app_ls.write_text(json.dumps(_v1_full_app(stage)))
    _v1_attached_registry(stage)
    stage.set_watcher_lock(True, pid=12345)

    proc, calls = stage.run(_v1_full_roster(stage), structure=None, dry=False)

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert not [c for c in calls if c[0] in {"run", "label", "do"}]
    assert "pid 12345" in proc.stdout


@pytest.mark.parametrize("config_ok, credentials", [(False, "set"), (True, "missing")])
def test_q2403_omitted_structure_muse_config_credential_guards_hold(stage, config_ok, credentials):
    stage.app_ls.write_text(json.dumps(_v1_full_app(stage)))
    _v1_attached_registry(stage)
    stage.set_watcher_lock(False, config_ok=config_ok, credentials=credentials)

    proc, calls = stage.run(_v1_full_roster(stage), structure=None, dry=False)

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert not [c for c in calls if c[0] in {"run", "label", "do"}]
    assert "muse watcher skipped" in proc.stdout


def test_q2403_omitted_structure_mixed_flat_v1_topology_refused_before_mutation(stage):
    stage.app_ls.write_text(json.dumps(_v1_full_app(stage)))
    _v1_attached_registry(stage)
    stage.set_watcher_lock(False)
    roster = _v1_full_roster(stage)
    roster["terminals"].append(_unnamed("t24", "codex", "codex", str(stage.project)))

    proc, calls = stage.run(roster, structure=None, dry=False)

    assert proc.returncode != 0, proc.stdout
    assert "ixed" in proc.stdout or "topology" in proc.stdout
    assert not [c for c in calls if c[0] in {"run", "label", "do"}]


def test_q2403_omitted_structure_wrong_provider_v1_member_refused(stage):
    stage.app_ls.write_text(json.dumps(_v1_full_app(stage)))
    _v1_attached_registry(stage)
    stage.set_watcher_lock(False)
    roster = _v1_full_roster(stage)
    roster["terminals"][1]["status"]["app"] = "devin"  # astra must be codex

    proc, calls = stage.run(roster, structure=None, dry=False)

    assert proc.returncode != 0, proc.stdout
    assert not [c for c in calls if c[0] in {"run", "label", "do"}]


def test_q2403_omitted_structure_duplicate_v1_role_refused(stage):
    stage.app_ls.write_text(json.dumps(_v1_full_app(stage)))
    _v1_attached_registry(stage)
    stage.set_watcher_lock(False)
    roster = _v1_full_roster(stage)
    roster["terminals"].append(
        _v1_worker("t20", "dev-sol1-dup", "sol1", "codex", stage.pod1, pod="1"))

    proc, calls = stage.run(roster, structure=None, dry=False)

    assert proc.returncode != 0, proc.stdout
    assert not [c for c in calls if c[0] in {"run", "label", "do"}]


def test_q2403_omitted_structure_unconfirmed_lead_refused(stage):
    """v1 workers live but the lead terminal does not positively hold the team
    lead identity: fail closed rather than infer anything."""
    stage.app_ls.write_text(json.dumps(_v1_full_app(stage)))
    _v1_attached_registry(stage)
    stage.set_watcher_lock(False)
    roster = _v1_full_roster(stage)
    roster["terminals"][0]["labels"] = {"team": "dev"}

    proc, calls = stage.run(roster, structure=None, dry=False)

    assert proc.returncode != 0, proc.stdout
    assert not [c for c in calls if c[0] in {"run", "label", "do"}]


def test_q2403_omitted_structure_cold_launch_keeps_flat_default(stage):
    """No v1 evidence anywhere: the cold-launch flat default is unchanged when
    Structure is omitted — workers and lead label exactly as before."""
    proc, calls = stage.run(_hc_ls(), structure=None)

    assert proc.returncode == 0, proc.stdout + proc.stderr
    lines = proc.stdout.splitlines()
    runs = [line for line in lines if line.startswith("hc run ")]
    assert len(runs) == 3
    assert {line.split("--name ", 1)[1].split(" ", 1)[0] for line in runs} == {
        "dev-codex", "dev-devin", "dev-opencode"}
    assert "hc label t1 team=dev role=lead" in lines


def test_q2403_explicit_flat_on_v1_roster_keeps_legacy_behavior(stage):
    """An explicitly bound -Structure flat never triggers the watcher-only
    path: the legacy flat launch against the same v1 roster is preserved."""
    stage.app_ls.write_text(json.dumps(_v1_full_app(stage)))
    _v1_attached_registry(stage)

    proc, calls = stage.run(_v1_full_roster(stage), structure="flat")

    assert proc.returncode == 0, proc.stdout + proc.stderr
    lines = proc.stdout.splitlines()
    runs = [line for line in lines if line.startswith("hc run ")]
    names = {line.split("--name ", 1)[1].split(" ", 1)[0] for line in runs}
    assert "dev-codex" in names and "dev-devin" in names
    assert "hc label t1 team=dev role=lead" not in lines


# --- Q-2404: Windows-gate correction findings on the watcher-only path --------

PAID_MODELS = {"families": [{"variants": [
    {"model_uid": "swe-2-1-xhigh", "cost_tier": "Paid"}]}]}


def test_q2404_watcher_only_does_not_require_flat_devin_model_offer(stage):
    """Exact Windows-gate finding 1: full clean existing v1 team, missing
    watcher, confirmed lead — a Paid flat Devin offer must not block the
    watcher-only path, which launches no Devin worker at all."""
    stage.app_ls.write_text(json.dumps(_v1_full_app(stage)))
    _v1_attached_registry(stage)
    stage.set_watcher_lock(False)
    stage.models.write_text(json.dumps(PAID_MODELS))

    proc, calls = stage.run(_v1_full_roster(stage), structure=None, dry=False)

    assert proc.returncode == 0, proc.stdout + proc.stderr
    runs = [c for c in calls if c[0] == "run"]
    assert len(runs) == 1
    watcher = runs[0]
    assert "service=muse" in watcher
    assert watcher[watcher.index("--parent") + 1] == "t1"
    gets = [["get", a, "--json"] for a in ("t1", "t7", "t8", "t9", "t10", "t11")]
    assert calls == [["ls", "--json"], ["ls"], *gets, watcher]
    assert not [c for c in calls if c[0] in {"label", "do"}]


def test_q2404_missing_team_labels_on_v1_workers_refused_before_mutation(stage):
    """Exact Windows-gate finding 2: v1-shaped workers whose labels lost team
    ownership are incomplete conflicting evidence, never a cold launch — the
    omitted-Structure + Muse path must refuse before any mutation."""
    stage.app_ls.write_text(json.dumps(_v1_full_app(stage)))
    _v1_attached_registry(stage)
    stage.set_watcher_lock(False)
    roster = _v1_full_roster(stage)
    for terminal in roster["terminals"][1:6]:
        terminal["labels"].pop("team")

    proc, calls = stage.run(roster, structure=None, dry=False)

    assert proc.returncode != 0, proc.stdout
    assert not [c for c in calls if c[0] in {"run", "label", "do"}]
    lines = proc.stdout.splitlines()
    assert not [line for line in lines if line.startswith(
        ("hc run ", "hc label ", "herdr-app do ", "hx cloud worker"))]


def test_q2404_name_only_v1_hint_refused_before_mutation(stage):
    """An unlabelled terminal merely named like a v1 worker indicates ambiguity
    but never proves ownership: refuse rather than fall through as cold."""
    stage.set_watcher_lock(False)
    roster = _hc_ls()
    roster["terminals"].append({
        "address": "t20", "name": "dev-sol-orch", "state": "live", "agent": "codex",
        "cwd": str(stage.project), "labels": {}, "argv": ["powershell"],
    })

    proc, calls = stage.run(roster, structure=None, dry=False)

    assert proc.returncode != 0, proc.stdout
    assert not [c for c in calls if c[0] in {"run", "label", "do"}]


def test_q2404_teamless_v1_role_hint_alone_refused(stage):
    """A single teamless v1-shaped role label is already incomplete evidence."""
    stage.set_watcher_lock(False)
    roster = _hc_ls()
    roster["terminals"].append({
        "address": "t20", "name": None, "state": "live", "agent": "codex",
        "cwd": str(stage.project), "labels": {"role": "sol1"},
        "status": {"app": "codex", "state": "done"}, "argv": ["powershell"],
    })

    proc, calls = stage.run(roster, structure=None, dry=False)

    assert proc.returncode != 0, proc.stdout
    assert not [c for c in calls if c[0] in {"run", "label", "do"}]


def test_q2404_foreign_team_members_do_not_block_cold_default(stage):
    """Legitimately unrelated foreign teams stay out of the topology decision:
    an ops-team astra neither proves nor blocks anything."""
    roster = _hc_ls()
    roster["terminals"].append({
        "address": "t20", "name": "ops-astra", "state": "live", "agent": "codex",
        "cwd": str(stage.project), "labels": {"team": "ops", "role": "astra"},
        "status": {"app": "codex", "state": "done"}, "argv": ["powershell"],
    })

    proc, calls = stage.run(roster, structure=None)

    assert proc.returncode == 0, proc.stdout + proc.stderr
    lines = proc.stdout.splitlines()
    runs = [line for line in lines if line.startswith("hc run ")]
    assert len(runs) == 3


def test_q2404_cold_omitted_paid_model_still_refused(stage):
    """Free-check control: the cold omitted-Structure path still refuses a Paid
    Devin offer before any mutation — the pricing gate is intact where workers
    actually launch."""
    stage.models.write_text(json.dumps(PAID_MODELS))

    proc, calls = stage.run(_hc_ls(), structure=None)

    assert proc.returncode != 0, proc.stdout
    assert "not Free" in proc.stdout or "unavailable" in proc.stdout
    assert not [c for c in calls if c[0] in {"run", "label", "do"}]
    lines = proc.stdout.splitlines()
    assert not [line for line in lines if line.startswith(("hc run ", "hc label "))]


def test_q2404_explicit_flat_paid_model_still_refused(stage):
    stage.models.write_text(json.dumps(PAID_MODELS))

    proc, calls = stage.run(_hc_ls(), structure="flat")

    assert proc.returncode != 0, proc.stdout
    assert not [c for c in calls if c[0] in {"run", "label", "do"}]


# --- Q-2406: confirmed lead handover raw-name regression ----------------------


def test_q2406_confirmed_lead_with_old_astra_name_can_start_watcher(tmp_path):
    """Ported Q-2405 confirmed-lead handover regression: a positively bound
    selected lead with retained raw name dev-astra is not an ambiguous v1 hint."""
    stage = Stage(tmp_path)
    roster = _v1_full_roster(stage)
    lead = roster["terminals"][0]
    lead.update(name="dev-astra", agent="codex", status={"app": "codex", "state": "done"}, argv=["powershell"])
    roster["terminals"] = [t for t in roster["terminals"] if t["address"] != "t7"]
    app = _v1_full_app(stage)
    for space in app["spaces"]:
        for tab in space["tabs"]:
            tab["terminals"] = [t for t in tab["terminals"] if t["terminal"] != "t7"]
    stage.app_ls.write_text(json.dumps(app))
    _v1_attached_registry(stage)
    stage.set_watcher_lock(False)
    proc, calls = stage.run(roster, structure=None, dry=False)
    runs = [c for c in calls if c[0] == "run"]
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert len(runs) == 1 and "service=muse" in runs[0] and runs[0][runs[0].index("--parent") + 1] == "t1"
    assert not [c for c in calls if c[0] in {"label", "do"}]


def test_q2406_stale_unconfirmed_lead_name_still_refused_before_mutation(tmp_path, launcher_host):
    """A stale v1-shaped name on a lead without confirmed team/role labels remains
    incomplete evidence and must fail closed before any mutation."""
    stage = Stage(tmp_path, launcher_host)
    roster = _v1_full_roster(stage)
    lead = roster["terminals"][0]
    lead.update(name="dev-astra", agent="codex", status={"app": "codex", "state": "done"}, argv=["powershell"])
    lead["labels"] = {"team": "dev"}
    roster["terminals"] = [t for t in roster["terminals"] if t["address"] != "t7"]
    app = _v1_full_app(stage)
    for space in app["spaces"]:
        for tab in space["tabs"]:
            tab["terminals"] = [t for t in tab["terminals"] if t["terminal"] != "t7"]
    stage.app_ls.write_text(json.dumps(app))
    _v1_attached_registry(stage)
    stage.set_watcher_lock(False)
    proc, calls = stage.run(roster, structure=None, dry=False)
    assert proc.returncode != 0, proc.stdout
    assert not [c for c in calls if c[0] in {"run", "label", "do"}]


def test_every_managed_codex_role_has_a_usable_auto_compact_limit():
    policy = json.loads((REPO / "policy.json").read_text(encoding="utf-8"))
    table = policy["codex"]["auto_compact_token_limit_by_role"]

    assert set(table) == {"sol-orch", "sol1", "sol2", "astra-deep"}
    assert all(type(value) is int and 40_000 <= value <= 400_000 for value in table.values())


def _v1_auto_compact_policy(stage, *, omit=()):
    policy = json.loads(stage.policy.read_text(encoding="utf-8"))
    policy["team_v1"] = {
        "sol-orch": {"kind": "codex", "model": "gpt-6.3-astra", "space": "Leads"},
        "astra-deep": {"kind": "codex", "model": "gpt-6.3-astra-deep", "effort": "high", "space": "Leads"},
        "sol1": {"kind": "codex", "space": "Pod 1", "cloud": "cloud1"},
        "cloud1": {"kind": "devin", "space": "Pod 1", "slot": "DEVIN-CLOUD-02", "parent": "sol1"},
        "sol2": {"kind": "codex", "space": "Pod 2", "cloud": "cloud2"},
        "cloud2": {"kind": "devin", "space": "Pod 2", "slot": "DEVIN-CLOUD-01", "parent": "sol2"},
    }
    policy.setdefault("codex", {})["auto_compact_token_limit_by_role"] = {
        role: limit
        for role, limit in {
            "sol-orch": 80000,
            "sol1": 80000,
            "sol2": 160000,
            "astra-deep": 160000,
        }.items()
        if role not in omit
    }
    stage.policy.write_text(json.dumps(policy), encoding="utf-8")


def _run_line(lines, role):
    return next(line for line in lines
                if line.startswith(f"hc run --bg --outlive-parent --name dev-{role} "))


def test_v1_launcher_passes_each_policy_auto_compact_limit(stage):
    _v1_auto_compact_policy(stage)
    stage.app_ls.write_text(json.dumps(_v1_fresh_app(stage)))

    proc, _ = stage.run(_hc_ls(), structure="v1", deep_astra=True)

    assert proc.returncode == 0, proc.stdout + proc.stderr
    lines = proc.stdout.splitlines()
    assert "-c model_auto_compact_token_limit=80000" in _run_line(lines, "sol-orch")
    assert "-c model_auto_compact_token_limit=80000" in _run_line(lines, "sol1")
    assert "-c model_auto_compact_token_limit=160000" in _run_line(lines, "sol2")
    assert "-c model_auto_compact_token_limit=160000" in _run_line(lines, "astra-deep")


def test_v1_launcher_reports_a_role_without_an_auto_compact_line(stage):
    _v1_auto_compact_policy(stage, omit={"sol2"})
    stage.app_ls.write_text(json.dumps(_v1_fresh_app(stage)))

    proc, _ = stage.run(_hc_ls(), structure="v1")

    assert proc.returncode == 0, proc.stdout + proc.stderr
    sol2 = _run_line(proc.stdout.splitlines(), "sol2")
    assert "model_auto_compact_token_limit" not in sol2
    assert "no auto-compact limit line for sol2" in proc.stdout


@pytest.mark.parametrize("on", [[], ["astra-deep"], ["sol-orch", "sol1", "sol2", "astra-deep"]])
def test_v1_launcher_sets_paste_burst_only_for_the_named_roles(stage, on):
    _v1_auto_compact_policy(stage)
    policy = json.loads(stage.policy.read_text(encoding="utf-8"))
    policy["codex"]["disable_paste_burst_roles"] = on
    stage.policy.write_text(json.dumps(policy), encoding="utf-8")
    stage.app_ls.write_text(json.dumps(_v1_fresh_app(stage)))

    proc, _ = stage.run(_hc_ls(), structure="v1", deep_astra=True)

    assert proc.returncode == 0, proc.stdout + proc.stderr
    for role in ("sol-orch", "sol1", "sol2", "astra-deep"):
        assert ("-c tui.disable_paste_burst=true" in _run_line(proc.stdout.splitlines(), role)) == (role in on)


def test_v1_restarted_sol_proves_codex_model_and_folder(stage):
    stage.app_ls.write_text(json.dumps(_v1_full_app(stage)))
    _v1_attached_registry(stage)
    roster = _v1_full_roster(stage)
    replacement = _empty_shell_member(
        "t10", "dev-sol2", stage.project, "PS C:\\project>" + "\n")
    replacement["labels"]["pod"] = "2"
    roster["terminals"] = [
        replacement if t.get("name") == "dev-sol2" else t
        for t in roster["terminals"]
    ]

    first, _ = stage.run(roster, structure="v1", dry=False)

    assert first.returncode == 0, first.stdout + first.stderr
    saved = json.loads(stage._hc_ls.read_text(encoding="utf-8"))
    started = next(t for t in saved["terminals"] if t.get("name") == "dev-sol2" and t.get("state") == "live")
    proof = f"verified {started['address']} (dev-sol2) agent=codex model=gpt-6.2-sol folder={stage.project.resolve()}"
    assert proof in first.stdout

    second, second_calls = stage.run(saved, structure="v1", dry=False)

    assert second.returncode == 0, second.stdout + second.stderr
    assert not [c for c in second_calls if c[0] in {"kill", "run"}]


def test_close_reproof_uses_fresh_process_inventory(stage):
    member = _empty_shell_member("t9", "dev-codex", stage.project, "PS C:\\project>" + "\n")
    member["mutate_process_on_get"] = 2
    roster = _hc_ls()
    roster["terminals"].append(member)

    proc, calls = stage.run(roster, dry=False)

    assert proc.returncode != 0
    assert "t9 (dev-codex) changed" in proc.stdout and "refusing to close" in proc.stdout
    assert not [c for c in calls if c[0] == "kill"]


def test_all_empty_flat_shells_restart_and_second_run_is_noop(stage):
    rows = [
        {"ProcessId": 4001, "ParentProcessId": 1, "Name": "powershell.exe"},
        {"ProcessId": 4002, "ParentProcessId": 1, "Name": "powershell.exe"},
        {"ProcessId": 4003, "ParentProcessId": 1, "Name": "powershell.exe"},
    ]
    roster = _hc_ls()
    for address, name, pid in (("t9", "dev-codex", 4001), ("t11", "dev-devin", 4002), ("t13", "dev-opencode", 4003)):
        member = _empty_shell_member(
            address, name, stage.project, "PS C:\project>" + "\n",
            foreground_pid=pid, root_pid=pid)
        member["process_list"] = [dict(row) for row in rows]
        roster["terminals"].append(member)

    first, _ = stage.run(roster, dry=False)

    assert first.returncode == 0, first.stdout + first.stderr
    assert first.stdout.count("empty shell") == 3
    assert "agent=devin model=swe-2-1-xhigh" in first.stdout
    assert "agent=opencode model=opencode-go/deepseek-v4.1-flash" in first.stdout
    saved = json.loads(stage._hc_ls.read_text(encoding="utf-8"))

    second, second_calls = stage.run(saved, dry=False)

    assert second.returncode == 0, second.stdout + second.stderr
    assert not [c for c in second_calls if c[0] in {"kill", "run"}]


def _full_v1_live_run(stage):
    stage.app_ls.write_text(json.dumps(_v1_full_app(stage)))
    _v1_attached_registry(stage)
    return stage.run(_v1_full_roster(stage), structure="v1", dry=False, muse=False)


def test_model_outcome_verified_prints_ready_and_exits_zero(stage):
    proc, _ = _full_v1_live_run(stage)

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "ready: all seats verified" in proc.stdout
    assert "verified t7 (dev-sol-orch) agent=codex model=gpt-6.2-sol" in proc.stdout
    assert "verified t9 (dev-cloud1) agent=devin model=swe-2-1-xhigh" in proc.stdout


def test_model_outcome_wrong_names_seat_leaves_it_open_and_exits_one(stage):
    stage.app_ls.write_text(json.dumps(_v1_full_app(stage)))
    _v1_attached_registry(stage)
    roster = _v1_full_roster(stage)
    sol2 = next(t for t in roster["terminals"] if t.get("name") == "dev-sol2")
    sol2["argv"][-1] = sol2["argv"][-1].replace("gpt-6.2-sol", "gpt-6-luna")

    proc, calls = stage.run(roster, structure="v1", dry=False, muse=False)

    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "model errors: dev-sol2 expected gpt-6.2-sol actual gpt-6-luna" in proc.stdout
    assert "verified t10 (dev-sol2)" not in proc.stdout
    assert not [c for c in calls if c[0] in {"kill", "run"}]
    assert not _close_gate_calls(calls)


def test_model_outcome_unreadable_actual_is_unverified_and_exits_three(stage):
    stage.app_ls.write_text(json.dumps(_v1_full_app(stage)))
    _v1_attached_registry(stage)
    roster = _v1_full_roster(stage)
    sol2 = next(t for t in roster["terminals"] if t.get("name") == "dev-sol2")
    sol2["argv"][-1] = sol2["argv"][-1].replace(" -m gpt-6.2-sol", "")

    proc, _ = stage.run(roster, structure="v1", dry=False, muse=False)

    assert proc.returncode == 3, proc.stdout + proc.stderr
    assert "ready, 1 seat unverified: dev-sol2 (model not readable)" in proc.stdout
    assert "verified t10 (dev-sol2)" not in proc.stdout


def test_model_outcome_missing_expected_policy_model_is_a_policy_fault(stage):
    policy = json.loads(stage.policy.read_text(encoding="utf-8"))
    del policy["codex"]["strong_model"]
    stage.policy.write_text(json.dumps(policy), encoding="utf-8")

    proc, _ = _full_v1_live_run(stage)

    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "policy.codex.strong_model is not set" in proc.stdout
    assert "no expected model configured" in proc.stdout


def test_cloud_uncertain_screen_is_unverified_and_never_printed_verified(stage):
    stage.app_ls.write_text(json.dumps(_v1_full_app(stage)))
    _v1_attached_registry(stage)
    roster = _v1_full_roster(stage)
    for terminal in roster["terminals"]:
        if terminal.get("labels", {}).get("role") in {"cloud1", "cloud2"}:
            terminal["screen_text"] = "Cloud Free (powered by SWE-2.1)"

    proc, _ = stage.run(roster, structure="v1", dry=False, muse=False)

    assert proc.returncode == 3, proc.stdout + proc.stderr
    assert "ready, 2 seats unverified" in proc.stdout
    assert "dev-cloud1 (model not readable)" in proc.stdout
    assert "verified t9 (dev-cloud1)" not in proc.stdout


def test_cloud_without_registry_model_is_unverified_and_resume_carries_no_model(stage):
    stage.app_ls.write_text(json.dumps(_v1_full_app(stage)))
    stage.set_registry(
        {"slot": "DEVIN-CLOUD-01", "session_id": "fake-session-01-secret",
         "billing_mode": "free", "status": "attached", "terminal": "t11"},
        {"slot": "DEVIN-CLOUD-02", "session_id": "fake-session-02-secret",
         "billing_mode": "free", "status": "attached", "terminal": "t9"},
    )
    roster = _v1_full_roster(stage)

    proc, calls = stage.run(roster, structure="v1", dry=False, muse=False)

    assert proc.returncode == 3, proc.stdout + proc.stderr
    assert "dev-cloud1 (no expected model configured)" in proc.stdout
    assert "verified t9 (dev-cloud1)" not in proc.stdout
    cloud = next(t for t in roster["terminals"] if t.get("name") == "dev-cloud1")
    assert "--model" not in cloud["argv"]
    assert not [c for c in calls if c[0] in {"kill", "run"}]
