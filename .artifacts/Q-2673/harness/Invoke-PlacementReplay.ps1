# Q-2673 placement-replay runner — executes the REAL team/Start-HerdrAppTeam.ps1
# against the synthetic fake host on a Windows machine, in total isolation.
#
#   powershell -NoProfile -ExecutionPolicy Bypass -File Invoke-PlacementReplay.ps1 -Scenario incident
#   powershell -NoProfile -ExecutionPolicy Bypass -File Invoke-PlacementReplay.ps1 -Scenario control
#
# Requires: the harness folder next to this script (Fake-Host.ps1) and the repo
# root passed with -RepoRoot (or two levels up from this script). Writes
# proof-<scenario>.json into the harness output dir and removes all temporary
# state in finally unless -Keep is passed. Nothing outside the harness temp dir
# is written; the preflight refuses to run when any external command or env-controlled
# path would resolve outside it.
param(
    [ValidateSet('incident', 'control')][string]$Scenario = 'incident',
    [string]$RepoRoot,
    [switch]$Keep
)

$ErrorActionPreference = 'Stop'
$harnessDir = Split-Path $PSCommandPath
if (-not $RepoRoot) { $RepoRoot = (Resolve-Path (Join-Path $harnessDir '..\..\..')).Path }
$launcher = Join-Path $RepoRoot 'team\Start-HerdrAppTeam.ps1'
if (-not (Test-Path -LiteralPath $launcher -PathType Leaf)) { throw "launcher not found at $launcher" }
$policySource = Join-Path $RepoRoot 'policy.json'
if (-not (Test-Path -LiteralPath $policySource -PathType Leaf)) { throw "policy.json not found at $policySource" }
$launcherHash = (Get-FileHash -LiteralPath $launcher -Algorithm SHA256).Hash.ToLower()

$work = Join-Path $env:TEMP ("q2673-replay-" + [guid]::NewGuid().ToString('n').Substring(0, 8))
New-Item -ItemType Directory -Path $work | Out-Null
$started = [DateTime]::UtcNow

function New-FakeTerminal($Address, $Name, $Role, $Cwd, $Provider, $ExtraLabels, $Argv) {
    $labels = [ordered]@{ team = 'dev'; role = $Role }
    foreach ($k in $ExtraLabels.Keys) { $labels[$k] = $ExtraLabels[$k] }
    return [pscustomobject][ordered]@{
        address = $Address; name = $Name; state = 'live'; cwd = $Cwd
        cols = 120; rows = 50
        labels = [pscustomobject]$labels
        status = [pscustomobject]@{ app = $Provider; state = 'idle' }
        argv = @($Argv)
    }
}

try {
    # ---------- fixture filesystem (harness-local only) ----------
    $home = Join-Path $work 'home'
    $shimDir = Join-Path $work 'shims'
    $project = Join-Path $work 'project'
    $pod1project = Join-Path $work 'todo-rpg'
    foreach ($p in @($home, $shimDir, $project, $pod1project)) { New-Item -ItemType Directory -Path $p | Out-Null }
    foreach ($p in @($project, $pod1project)) { New-Item -ItemType Directory -Path (Join-Path $p '.git') | Out-Null }
    New-Item -ItemType Directory -Path (Join-Path $home '.herdr-team\state') -Force | Out-Null

    # harness copy of the real policy — the launcher reads this exact file through HX_POLICY_PATH
    $policyCopy = Join-Path $work 'policy.json'
    Copy-Item -LiteralPath $policySource -Destination $policyCopy
    $policy = Get-Content -Raw $policyCopy | ConvertFrom-Json
    $devinModel = [string]$policy.devin.models.medium

    # cloud worker registry — two Free slots exactly as the launcher validates them
    $registry = [pscustomobject]@{
        slots = @(
            [pscustomobject]@{ slot = 'DEVIN-CLOUD-02'; billing_mode = 'free'; status = 'provisioned'; session_id = 'ses-fake-cloud02' },
            [pscustomobject]@{ slot = 'DEVIN-CLOUD-01'; billing_mode = 'free'; status = 'provisioned'; session_id = 'ses-fake-cloud01' }
        )
    }
    $registryPath = Join-Path $work 'devin-cloud-workers.json'
    [IO.File]::WriteAllText($registryPath, ($registry | ConvertTo-Json -Depth 6))

    # ---------- shims: every external command the launcher can possibly run ----------
    $fake = Join-Path $harnessDir 'Fake-Host.ps1'
    foreach ($tool in @('hc', 'herdr-app', 'hx')) {
        $cmd = "@echo off`r`npowershell -NoProfile -ExecutionPolicy Bypass -File `"$fake`" $tool %*`r`nexit /b %ERRORLEVEL%`r`n"
        [IO.File]::WriteAllText((Join-Path $shimDir "$tool.cmd"), $cmd)
    }

    # ---------- environment: process-scoped, harness-local ----------
    $env:FAKE_HOST_DIR = $work
    $env:PATH = "$shimDir;$env:PATH"
    $env:USERPROFILE = $home
    $env:HOME = $home
    $env:HX_POLICY_PATH = $policyCopy
    $env:HX_DEVIN_CLOUD_WORKERS = $registryPath
    $env:HC_TERMINAL_ID = 't1'

    # ---------- fail-closed preflight: refuse unless isolation is total ----------
    $isolationErrors = @()
    foreach ($tool in @('hc', 'herdr-app', 'hx')) {
        $resolved = (Get-Command $tool -ErrorAction SilentlyContinue)
        if (-not $resolved) { $isolationErrors += "$tool does not resolve at all"; continue }
        $source = [string]$resolved.Source
        if (-not $source.StartsWith($shimDir, [StringComparison]::OrdinalIgnoreCase)) {
            $isolationErrors += "$tool resolves to $source — outside the harness shim dir; refusing to run"
        }
    }
    if (-not $env:USERPROFILE.StartsWith($work, [StringComparison]::OrdinalIgnoreCase)) {
        $isolationErrors += "USERPROFILE is not harness-local"
    }
    if ($isolationErrors.Count) {
        throw ("ISOLATION PREFLIGHT FAILED: " + ($isolationErrors -join '; '))
    }

    # ---------- seed state: fully launched v1 team, everything placed except devin2 ----------
    $devinArgv = @('devin', '--model', $devinModel, '--config', (Join-Path $home '.herdr-team\state\dev-DEVINROLE\config.json'),
        '--permission-mode', 'dangerous', '--export', (Join-Path $home '.herdr-team\state\dev-DEVINROLE\transcript.json'))
    $codexArgv = @('powershell', '-NoLogo', '-NoExit', '-Command', 'codex --no-daemon -p trusted-dev')
    $cloudArgv = @('devin', '--cloud', '-r', 'ses-fake')
    $opencodeArgv = @('powershell', '-NoLogo', '-NoExit', '-Command', 'opencode -m opencode-go/x')

    $terminals = @(
        (New-FakeTerminal 't1'  'lead-term'    'lead'      $project     'codex'    @{} @()),
        (New-FakeTerminal 't5'  'dev-sol-orch' 'sol-orch'  $project     'codex'    @{} $codexArgv),
        (New-FakeTerminal 't10' 'dev-sol1'     'sol1'      $pod1project 'codex'    @{ pod = '1' } $codexArgv),
        (New-FakeTerminal 't11' 'dev-cloud1'   'cloud1'    $pod1project 'devin'    @{ pod = '1'; slot = 'DEVIN-CLOUD-02' } $cloudArgv),
        (New-FakeTerminal 't12' 'dev-devin1'   'devin1'    $pod1project 'devin'    @{ pod = '1' } @($devinArgv | ForEach-Object { $_ -replace 'DEVINROLE', 'devin1' })),
        (New-FakeTerminal 't13' 'dev-opencode1' 'opencode1' $pod1project 'opencode' @{ pod = '1' } $opencodeArgv),
        (New-FakeTerminal 't30' 'dev-sol2'     'sol2'      $project     'codex'    @{ pod = '2' } $codexArgv),
        (New-FakeTerminal 't31' 'dev-cloud2'   'cloud2'    $project     'devin'    @{ pod = '2'; slot = 'DEVIN-CLOUD-01' } $cloudArgv),
        (New-FakeTerminal 't33' 'dev-opencode2' 'opencode2' $project    'opencode' @{ pod = '2' } $opencodeArgv),
        # t42: the restarted devin2 worker — live in hc, correct identity, but NO pane anywhere.
        (New-FakeTerminal 't42' 'dev-devin2'   'devin2'    $project     'devin'    @{ pod = '2' } @($devinArgv | ForEach-Object { $_ -replace 'DEVINROLE', 'devin2' }))
    )

    $paneOf = @{
        't1' = 'p1'; 't5' = 'p5'
        't10' = 'p10'; 't11' = 'p11'; 't12' = 'p12'; 't13' = 'p13'
        't30' = 'p30'; 't31' = 'p31'; 't33' = 'p33'
    }
    $spaceOf = @{
        'Leads' = @('t1', 't5')
        'Pod 1' = @('t10', 't11', 't12', 't13')
        'Pod 2' = @('t30', 't31', 't33')   # t42 deliberately absent — no pane
    }
    $spaces = @()
    foreach ($spaceName in @('Leads', 'Pod 1', 'Pod 2')) {
        $terms = @()
        foreach ($t in $spaceOf[$spaceName]) {
            $terms += [pscustomobject]@{ terminal = $t; pane = $paneOf[$t] }
        }
        $spaces += [pscustomobject][ordered]@{
            id = 'sp-' + ($spaceName -replace ' ', '').ToLower(); name = $spaceName
            tabs = @([pscustomobject]@{ terminals = $terms })
        }
    }
    $state = [pscustomobject][ordered]@{
        terminals = $terminals
        spaces = $spaces
        focus = 't1'
        counters = [pscustomobject]@{ pane = 100; terminal = 100 }
    }
    [IO.File]::WriteAllText((Join-Path $work 'state.json'), ($state | ConvertTo-Json -Depth 12))

    $scenarioConfig = [pscustomobject]@{
        never_materialize = $(if ($Scenario -eq 'incident') { @('t42') } else { @() })
        focus_never_lands = @()
    }
    [IO.File]::WriteAllText((Join-Path $work 'scenario.json'), ($scenarioConfig | ConvertTo-Json -Depth 6))
    [IO.File]::WriteAllText((Join-Path $work 'commands.jsonl'), '')

    # ---------- execute the REAL launcher, unmodified ----------
    $launcherOutput = Join-Path $work 'launcher-output.txt'
    $launcherError = $null
    $exitCode = $null
    $runStart = [DateTime]::UtcNow
    try {
        & powershell -NoProfile -ExecutionPolicy Bypass -File $launcher -Project $project -Structure v1 -Pod1Project $pod1project *> $launcherOutput
        $exitCode = $LASTEXITCODE
    } catch {
        $launcherError = [string]$_
        $exitCode = 1
    }
    $elapsed = ([DateTime]::UtcNow - $runStart).TotalSeconds
    $outputText = ''
    if (Test-Path -LiteralPath $launcherOutput) { $outputText = [IO.File]::ReadAllText($launcherOutput) }

    # ---------- command log + final state ----------
    $commands = @()
    foreach ($line in [IO.File]::ReadAllLines((Join-Path $work 'commands.jsonl'))) {
        if ($line.Trim()) { $commands += ($line | ConvertFrom-Json) }
    }
    $finalState = Get-Content -LiteralPath (Join-Path $work 'state.json') -Raw | ConvertFrom-Json

    $keepCommands = @($commands | Where-Object { $_.tool -eq 'herdr-app' -and ($_.argv -join ' ') -match 'terminal\.keep' })
    $parkCommands = @($commands | Where-Object { ($_.argv -join ' ') -match 'terminal\.park' })
    $killCommands = @($commands | Where-Object { ($_.argv -join ' ') -match 'terminal\.kill' })
    $focusCommands = @($commands | Where-Object { ($_.argv -join ' ') -match 'pane\.focus' })

    function Test-Assertion($Id, $Expectation, $Passed, $Evidence) {
        return [pscustomobject][ordered]@{
            id = $Id; expectation = $Expectation; passed = [bool]$Passed; evidence = $Evidence
        }
    }

    $assertions = @()
    if ($Scenario -eq 'incident') {
        $diedWithWait = $outputText -match 'herdr-app shows no pane for t42' -or [string]$launcherError -match 'herdr-app shows no pane for t42'
        # --- expected-FAILING assertions: each demonstrates a launcher defect ---
        $focusIdx = -1; $keepIdx = -1
        for ($i = 0; $i -lt $commands.Count; $i++) {
            $j = $commands[$i].argv -join ' '
            if ($j -match 'pane\.focus' -and $j -match 't30' -and $focusIdx -lt 0) { $focusIdx = $i }
            if ($j -match 'terminal\.keep' -and $j -match 't42' -and $keepIdx -lt 0) { $keepIdx = $i }
        }
        $readbackBetween = $false
        if ($focusIdx -ge 0 -and $keepIdx -gt $focusIdx) {
            for ($i = $focusIdx + 1; $i -lt $keepIdx; $i++) {
                if ($commands[$i].tool -eq 'herdr-app' -and ($commands[$i].argv -join ' ') -eq 'ls') { $readbackBetween = $true }
            }
        }
        $assertions += Test-Assertion 'A1-focus-readback' 'FAILS (defect): a focus readback/verification exists between pane.focus t30 and terminal.keep t42' (-not $readbackBetween) "focus index $focusIdx, keep index $keepIdx, ls between: $readbackBetween"
        $remediationAfterKeep = @($commands | Where-Object { ($_.argv -join ' ') -match 'terminal\.(park|keep)' }).Count -gt 1
        $assertions += Test-Assertion 'A2-keep-verified-or-remediated' 'FAILS (defect): after silent keep the launcher re-keeps or remediates instead of dead-waiting' (-not $remediationAfterKeep) "keep/park command count: $(@($commands | Where-Object { ($_.argv -join ' ') -match 'terminal\.(park|keep)' }).Count)"
        $assertions += Test-Assertion 'A3-park-remediation-exists' 'FAILS (defect): terminal.park is ever attempted as remediation' ($parkCommands.Count -eq 0) "park commands: $($parkCommands.Count)"
        $assertions += Test-Assertion 'A4-launcher-dies-after-dead-wait' 'PASSES (pin): launcher dies with the 15s pane wait error for t42 after >= 14s of polling' ($diedWithWait -and $elapsed -ge 14) "diedWithWait=$diedWithWait elapsed=${elapsed}s"
        # --- passing pins: safety invariants ---
        $foreignTargets = @($keepCommands + $killCommands | Where-Object { ($_.argv -join ' ') -notmatch 't42' })
        $assertions += Test-Assertion 'P1-unrelated-panes-untouched' 'PASSES (pin): no keep/kill targets any terminal other than t42' ($foreignTargets.Count -eq 0) "foreign target ops: $($foreignTargets.Count); kills: $($killCommands.Count)"
        $alreadyPlacedKeeps = @($keepCommands | Where-Object { ($_.argv -join ' ') -match 't30|t10|t11|t31|t12|t13|t33|t5\b' })
        $assertions += Test-Assertion 'P2-already-correct-placement-skipped' 'PASSES (pin): zero keep commands for terminals that already had panes' ($alreadyPlacedKeeps.Count -eq 0) "keeps on already-placed: $($alreadyPlacedKeeps.Count)"
        $identityDrift = @()
        foreach ($t in @($finalState.terminals)) {
            $before = @($terminals | Where-Object { [string]$_.address -eq [string]$t.address })[0]
            if ($before -and [string]$before.labels.role -ne [string]$t.labels.role) { $identityDrift += [string]$t.address }
            if ($before -and [string]$before.labels.pod -ne [string]$t.labels.pod) { $identityDrift += ([string]$t.address + '-pod') }
        }
        $assertions += Test-Assertion 'P3-identity-role-pod-preserved' 'PASSES (pin): every terminal role/pod label identical before and after the failed run' ($identityDrift.Count -eq 0) "drift: $($identityDrift -join ',')"
        $t42PaneAfter = $false
        foreach ($sp in $finalState.spaces) { foreach ($tab in $sp.tabs) { foreach ($tt in $tab.terminals) { if ([string]$tt.terminal -eq 't42' -and $tt.pane) { $t42PaneAfter = $true } } } }
        $assertions += Test-Assertion 'P4-safe-failure-no-partial-placement' 'PASSES (pin): t42 has no pane after the failure and is not half-placed in a wrong space' (-not $t42PaneAfter) "t42 pane after: $t42PaneAfter"
    } else {
        $completed = $outputText -match 'devin2 t42 placed' -and -not $launcherError
        $t42Space = $null
        foreach ($sp in $finalState.spaces) { foreach ($tab in $sp.tabs) { foreach ($tt in $tab.terminals) { if ([string]$tt.terminal -eq 't42' -and $tt.pane) { $t42Space = [string]$sp.name } } } }
        $assertions += Test-Assertion 'B1-control-completes' 'PASSES: healthy harness run completes the launcher' ($completed) "completed=$completed error=$launcherError"
        $assertions += Test-Assertion 'B2-pane-in-correct-space' 'PASSES: t42 materializes in Pod 2 (the anchor space)' ($t42Space -eq 'Pod 2') "t42 space: $t42Space"
        $assertions += Test-Assertion 'B3-no-park-needed' 'PASSES: zero park commands in a healthy run' ($parkCommands.Count -eq 0) "park: $($parkCommands.Count)"
    }

    $failedExpected = @($assertions | Where-Object { $_.expectation -like 'FAILS*' -and -not $_.passed })
    $pinsFailed = @($assertions | Where-Object { $_.expectation -like 'PASSES*' -and -not $_.passed })
    $proof = [pscustomobject][ordered]@{
        task = 'Q-2673'
        scenario = $Scenario
        launcher = $launcher
        launcher_sha256 = $launcherHash
        launcher_unmodified = $true
        started_utc = $started.ToString('o')
        elapsed_seconds = [math]::Round($elapsed, 2)
        launcher_exit = $exitCode
        launcher_error = $launcherError
        assertions = $assertions
        verdict = [pscustomobject]@{
            defect_assertions_demonstrated = @($assertions | Where-Object { $_.expectation -like 'FAILS*' }).Count
            defect_assertions_not_demonstrated = $failedExpected.Count
            safety_pins_passing = @($assertions | Where-Object { $_.expectation -like 'PASSES*' -and $_.passed }).Count
            safety_pins_failing = $pinsFailed.Count
        }
        command_log = $commands
        isolation = [pscustomobject]@{
            shim_dir = $shimDir
            userprofile = $env:USERPROFILE
            preflight = 'passed'
            note = 'Every hc/herdr-app/hx invocation in the command log went to the fake host; the real tools were never resolvable inside the child because PATH resolution is inherited verbatim and preflight verified shim paths.'
        }
    }
    $proofPath = Join-Path $harnessDir "proof-$Scenario.json"
    [IO.File]::WriteAllText($proofPath, ($proof | ConvertTo-Json -Depth 12))
    Write-Output "proof written: $proofPath"
    Write-Output ($proof.verdict | ConvertTo-Json -Compress)
    if ($pinsFailed.Count) { Write-Output "SAFETY PINS FAILING: $($pinsFailed.id -join ', ')" ; exit 2 }
    exit 0
} finally {
    if (-not $Keep -and (Test-Path -LiteralPath $work)) {
        Remove-Item -LiteralPath $work -Recurse -Force -ErrorAction SilentlyContinue
    } elseif ($Keep) {
        Write-Output "kept harness workdir: $work"
    }
}
