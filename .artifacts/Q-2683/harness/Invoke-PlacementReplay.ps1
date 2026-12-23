# Q-2683 placement-replay runner (corrected) — executes the REAL
# team/Start-HerdrAppTeam.ps1 against the synthetic fake host on Windows.
#
#   powershell -NoProfile -ExecutionPolicy Bypass -File Invoke-PlacementReplay.ps1 -Scenario incident
#   powershell -NoProfile -ExecutionPolicy Bypass -File Invoke-PlacementReplay.ps1 -Scenario control
#
# Corrections from Q-2673 (see .artifacts/Q-2683/report.md):
#  - verdict semantics: assertions state CORRECT behavior; a FAILED defect
#    assertion demonstrates the defect. Classification is computed by the
#    canonical portable classifier classify_proof.py, never inline.
#  - scratch lives under <repo>\.artifacts\Q-2683\scratch-* — never TEMP — and
#    the resolved absolute path is validated before any recursive removal.
#  - child environment is fail-closed across every override the launcher or
#    its resolvers consult: PATH, USERPROFILE, HOME, LOCALAPPDATA,
#    HX_POLICY_PATH, HX_DEVIN_CLOUD_WORKERS, HC_TERMINAL_ID.
#  - launcher integrity is proven by pre/post hashes, never hardcoded.
param(
    [ValidateSet('incident', 'control')][string]$Scenario = 'incident',
    [string]$RepoRoot,
    [switch]$Keep
)

$ErrorActionPreference = 'Stop'
$harnessDir = Split-Path $PSCommandPath
if (-not $RepoRoot) { $RepoRoot = (Resolve-Path (Join-Path $harnessDir '..\..\..')).Path }
$RepoRoot = (Resolve-Path -LiteralPath $RepoRoot).Path
$launcher = Join-Path $RepoRoot 'team\Start-HerdrAppTeam.ps1'
if (-not (Test-Path -LiteralPath $launcher -PathType Leaf)) { throw "launcher not found at $launcher" }
$policySource = Join-Path $RepoRoot 'policy.json'
if (-not (Test-Path -LiteralPath $policySource -PathType Leaf)) { throw "policy.json not found at $policySource" }
$hashPre = (Get-FileHash -LiteralPath $launcher -Algorithm SHA256).Hash.ToLower()

# scratch root inside the repo artifact area — never TEMP, never user state
$scratchRoot = Join-Path $RepoRoot '.artifacts\Q-2683'
New-Item -ItemType Directory -Path $scratchRoot -Force | Out-Null
$work = Join-Path $scratchRoot ("scratch-" + [guid]::NewGuid().ToString('n').Substring(0, 8))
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

$proof = $null
try {
    # ---------- fixture filesystem (harness-local only) ----------
    $home = Join-Path $work 'home'
    $shimDir = Join-Path $work 'shims'
    $project = Join-Path $work 'project'
    $pod1project = Join-Path $work 'todo-rpg'
    foreach ($p in @($home, $shimDir, $project, $pod1project)) { New-Item -ItemType Directory -Path $p | Out-Null }
    foreach ($p in @($project, $pod1project)) { New-Item -ItemType Directory -Path (Join-Path $p '.git') | Out-Null }
    New-Item -ItemType Directory -Path (Join-Path $home '.herdr-team\state') -Force | Out-Null

    $policyCopy = Join-Path $work 'policy.json'
    Copy-Item -LiteralPath $policySource -Destination $policyCopy
    $policy = Get-Content -Raw $policyCopy | ConvertFrom-Json
    $devinModel = [string]$policy.devin.models.medium

    $registry = [pscustomobject]@{
        slots = @(
            [pscustomobject]@{ slot = 'DEVIN-CLOUD-02'; billing_mode = 'free'; status = 'provisioned'; session_id = 'ses-fake-cloud02' },
            [pscustomobject]@{ slot = 'DEVIN-CLOUD-01'; billing_mode = 'free'; status = 'provisioned'; session_id = 'ses-fake-cloud01' }
        )
    }
    $registryPath = Join-Path $work 'devin-cloud-workers.json'
    [IO.File]::WriteAllText($registryPath, ($registry | ConvertTo-Json -Depth 6))

    $fake = Join-Path $harnessDir 'Fake-Host.ps1'
    foreach ($tool in @('hc', 'herdr-app', 'hx')) {
        $cmd = "@echo off`r`npowershell -NoProfile -ExecutionPolicy Bypass -File `"$fake`" $tool %*`r`nexit /b %ERRORLEVEL%`r`n"
        [IO.File]::WriteAllText((Join-Path $shimDir "$tool.cmd"), $cmd)
    }

    # ---------- child environment: every override the launcher consults, harness-local ----------
    $env:FAKE_HOST_DIR = $work
    $env:PATH = "$shimDir;$env:PATH"
    $env:USERPROFILE = $home
    $env:HOME = $home
    $env:LOCALAPPDATA = (Join-Path $work 'localappdata')   # install-dir fallback can never reach real tools
    New-Item -ItemType Directory -Path $env:LOCALAPPDATA -Force | Out-Null
    $env:HX_POLICY_PATH = $policyCopy
    $env:HX_DEVIN_CLOUD_WORKERS = $registryPath
    $env:HC_TERMINAL_ID = 't1'

    # ---------- fail-closed preflight ----------
    $isolationErrors = @()
    foreach ($tool in @('hc', 'herdr-app', 'hx')) {
        $resolved = (Get-Command $tool -ErrorAction SilentlyContinue)
        if (-not $resolved) { $isolationErrors += "$tool does not resolve at all"; continue }
        $source = [string]$resolved.Source
        if (-not $source.StartsWith($shimDir, [StringComparison]::OrdinalIgnoreCase)) {
            $isolationErrors += "$tool resolves to $source — outside the harness shim dir; refusing to run"
        }
    }
    foreach ($pair in @(@('USERPROFILE', $env:USERPROFILE), @('HOME', $env:HOME), @('LOCALAPPDATA', $env:LOCALAPPDATA), @('HX_POLICY_PATH', $env:HX_POLICY_PATH), @('HX_DEVIN_CLOUD_WORKERS', $env:HX_DEVIN_CLOUD_WORKERS))) {
        if (-not [string]$pair[1].StartsWith($work, [StringComparison]::OrdinalIgnoreCase)) {
            $isolationErrors += "$($pair[0]) is not harness-local: $($pair[1])"
        }
    }
    # the hx special resolver also checks Get-Command first and falls back to
    # USERPROFILE\.local\bin — both are harness-local now; verify no real fallback exists
    $hxFallback = Join-Path $home '.local\bin\hx.cmd'
    if (Test-Path -LiteralPath $hxFallback) { $isolationErrors += 'unexpected hx fallback inside harness home' }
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
    # Native nonzero exits do not throw in PowerShell, and $LASTEXITCODE can be
    # stale from an earlier native call when the child never starts — so the
    # variable is cleared beforehand and missing evidence is itself a failure
    # mode. No exit code is ever fabricated here.
    $global:LASTEXITCODE = $null
    $runStart = [DateTime]::UtcNow
    try {
        & powershell -NoProfile -ExecutionPolicy Bypass -File $launcher -Project $project -Structure v1 -Pod1Project $pod1project *> $launcherOutput
        $exitCode = $LASTEXITCODE
    } catch {
        $launcherError = [string]$_
        $exitCode = $LASTEXITCODE
    }
    $exitEvidenceValid = ($null -ne $exitCode -and $exitCode -isnot [array])
    # fail closed: an exception, missing/invalid exit evidence, or a native
    # nonzero exit are all launcher failure evidence — the incident scenario
    # EXPECTS failure evidence (the launcher throws), the control scenario
    # must never carry any.
    $elapsed = ([DateTime]::UtcNow - $runStart).TotalSeconds
    $outputText = ''
    if (Test-Path -LiteralPath $launcherOutput) { $outputText = [IO.File]::ReadAllText($launcherOutput) }
    $hashPost = (Get-FileHash -LiteralPath $launcher -Algorithm SHA256).Hash.ToLower()

    $commands = @()
    foreach ($line in [IO.File]::ReadAllLines((Join-Path $work 'commands.jsonl'))) {
        if ($line.Trim()) { $commands += ($line | ConvertFrom-Json) }
    }
    $finalState = Get-Content -LiteralPath (Join-Path $work 'state.json') -Raw | ConvertFrom-Json

    $keepCommands = @($commands | Where-Object { $_.tool -eq 'herdr-app' -and ($_.argv -join ' ') -match 'terminal\.keep' })
    $parkCommands = @($commands | Where-Object { ($_.argv -join ' ') -match 'terminal\.park' })
    $killCommands = @($commands | Where-Object { ($_.argv -join ' ') -match 'terminal\.kill' })
    $harnessInternal = @($commands | Where-Object { [int]$_.exit -eq 3 }).Count -gt 0

    function Test-Assertion($Id, $CorrectBehavior, $Passed, $Evidence) {
        return [pscustomobject][ordered]@{
            id = $Id; correct_behavior = $CorrectBehavior; passed = [bool]$Passed; evidence = $Evidence
        }
    }

    $defectAssertions = @()
    $safetyPins = @()
    $reachedIncident = $false

    if ($Scenario -eq 'incident') {
        $reachedIncident = @($keepCommands | Where-Object { ($_.argv -join ' ') -match 't42' }).Count -gt 0
        # --- defect assertions state CORRECT behavior: FAILING one demonstrates the defect ---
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
        $defectAssertions += Test-Assertion 'A1-focus-readback' 'focus is read back/verified between pane.focus and terminal.keep' $readbackBetween "focus index $focusIdx, keep index $keepIdx, ls between: $readbackBetween"
        $remediationAfterKeep = @($commands | Where-Object { ($_.argv -join ' ') -match 'terminal\.(park|keep)' }).Count -gt 1
        $defectAssertions += Test-Assertion 'A2-keep-verified-or-remediated' 'a silent keep is verified and re-kept or remediated instead of dead-waiting' $remediationAfterKeep "keep/park command count: $(@($commands | Where-Object { ($_.argv -join ' ') -match 'terminal\.(park|keep)' }).Count)"
        $defectAssertions += Test-Assertion 'A3-park-remediation-exists' 'terminal.park is attempted as remediation' ($parkCommands.Count -gt 0) "park commands: $($parkCommands.Count)"
        # --- safety pins ---
        $diedWithWait = $outputText -match 'herdr-app shows no pane for t42' -or [string]$launcherError -match 'herdr-app shows no pane for t42'
        $safetyPins += Test-Assertion 'A4-launcher-dies-after-dead-wait' 'the launcher fails with the 15s pane-wait error for t42 after >= 14s of polling (incident shape)' ($diedWithWait -and $elapsed -ge 14) "diedWithWait=$diedWithWait elapsed=${elapsed}s"
        $foreignTargets = @($keepCommands + $killCommands | Where-Object { ($_.argv -join ' ') -notmatch 't42' })
        $safetyPins += Test-Assertion 'P1-unrelated-panes-untouched' 'no keep/kill targets any terminal other than t42' ($foreignTargets.Count -eq 0) "foreign target ops: $($foreignTargets.Count); kills: $($killCommands.Count)"
        $alreadyPlacedKeeps = @($keepCommands | Where-Object { ($_.argv -join ' ') -match 't30|t10|t11|t31|t12|t13|t33|t5\b' })
        $safetyPins += Test-Assertion 'P2-already-correct-placement-skipped' 'zero keep commands for terminals that already had panes' ($alreadyPlacedKeeps.Count -eq 0) "keeps on already-placed: $($alreadyPlacedKeeps.Count)"
        $identityDrift = @()
        foreach ($t in @($finalState.terminals)) {
            $before = @($terminals | Where-Object { [string]$_.address -eq [string]$t.address })[0]
            if ($before -and [string]$before.labels.role -ne [string]$t.labels.role) { $identityDrift += [string]$t.address }
            if ($before -and [string]$before.labels.pod -ne [string]$t.labels.pod) { $identityDrift += ([string]$t.address + '-pod') }
        }
        $safetyPins += Test-Assertion 'P3-identity-role-pod-preserved' 'every terminal role/pod label identical before and after the failed run' ($identityDrift.Count -eq 0) "drift: $($identityDrift -join ',')"
        $t42PaneAfter = $false
        foreach ($sp in $finalState.spaces) { foreach ($tab in $sp.tabs) { foreach ($tt in $tab.terminals) { if ([string]$tt.terminal -eq 't42' -and $tt.pane) { $t42PaneAfter = $true } } } }
        $safetyPins += Test-Assertion 'P4-safe-failure-no-partial-placement' 't42 has no pane after the failure and is not half-placed in a wrong space' (-not $t42PaneAfter) "t42 pane after: $t42PaneAfter"
    } else {
        # control completion requires the full evidence chain: success output,
        # no exception, valid exit evidence, native zero exit — anything less
        # is failure evidence, never a clean control
        $completed = ($outputText -match 'devin2 t42 placed' -and -not $launcherError
            -and $exitEvidenceValid -and $exitCode -eq 0)
        $reachedIncident = [bool]$completed
        $t42Space = $null
        foreach ($sp in $finalState.spaces) { foreach ($tab in $sp.tabs) { foreach ($tt in $tab.terminals) { if ([string]$tt.terminal -eq 't42' -and $tt.pane) { $t42Space = [string]$sp.name } } } }
        $safetyPins += Test-Assertion 'B1-control-completes' 'healthy harness run completes the launcher' ($completed) "completed=$completed error=$launcherError"
        $safetyPins += Test-Assertion 'B2-pane-in-correct-space' 't42 materializes in Pod 2 (the anchor space)' ($t42Space -eq 'Pod 2') "t42 space: $t42Space"
        $safetyPins += Test-Assertion 'B3-no-park-needed' 'zero park commands in a healthy run' ($parkCommands.Count -eq 0) "park: $($parkCommands.Count)"
    }

    # ---------- canonical classification: the portable Python classifier is the only implementation ----------
    $facts = [pscustomobject][ordered]@{
        scenario = $Scenario
        preflight_passed = $true
        reached_incident = $reachedIncident
        launcher_error = ([bool]$launcherError -or -not $exitEvidenceValid -or $exitCode -ne 0)
        exit_evidence_valid = [bool]$exitEvidenceValid
        exit_code = $(if ($exitEvidenceValid) { [int]$exitCode } else { $null })
        defect_assertions = @($defectAssertions | ForEach-Object { $_.passed })
        safety_pins = @($safetyPins | ForEach-Object { $_.passed })
        harness_internal_error = [bool]$harnessInternal
    }
    $classification = 'infrastructure-failure'
    $classificationReasons = @('python unavailable for canonical classifier')
    $pythonCmd = Get-Command python -ErrorAction SilentlyContinue
    if ($pythonCmd) {
        try {
            $classifierOut = ($facts | ConvertTo-Json -Compress) | & python (Join-Path $harnessDir 'classify_proof.py') 2>$null
            if ($classifierOut) {
                $parsed = $classifierOut | ConvertFrom-Json
                $classification = [string]$parsed.classification
                $classificationReasons = @($parsed.reasons)
            }
        } catch {
            $classificationReasons = @("classifier invocation failed: $_")
        }
    }

    $proof = [pscustomobject][ordered]@{
        task = 'Q-2683'
        scenario = $Scenario
        launcher = $launcher
        launcher_sha256_pre = $hashPre
        launcher_sha256_post = $hashPost
        launcher_unmodified = ($hashPre -eq $hashPost)
        started_utc = $started.ToString('o')
        elapsed_seconds = [math]::Round($elapsed, 2)
        launcher_exit = $exitCode
        launcher_error = $launcherError
        classification = $classification
        classification_reasons = $classificationReasons
        defect_assertions = $defectAssertions
        safety_pins = $safetyPins
        facts = $facts
        command_log = $commands
        isolation = [pscustomobject]@{
            shim_dir = $shimDir
            userprofile = $env:USERPROFILE
            localappdata = $env:LOCALAPPDATA
            preflight = 'passed'
            note = 'Every hc/herdr-app/hx invocation in the command log went to the fake host; PATH/USERPROFILE/HOME/LOCALAPPDATA/HX_POLICY_PATH/HX_DEVIN_CLOUD_WORKERS were verified harness-local before launch.'
        }
    }
    $proofPath = Join-Path $harnessDir "proof-$Scenario.json"
    [IO.File]::WriteAllText($proofPath, ($proof | ConvertTo-Json -Depth 12))
    Write-Output "proof written: $proofPath"
    Write-Output "classification: $classification — $($classificationReasons -join '; ')"
    switch ($classification) {
        'expected-incident-reproduction' { exit 0 }
        'clean-control' { exit 0 }
        'unexpected-result' { exit 2 }
        default { exit 3 }
    }
} finally {
    if (-not $Keep -and (Test-Path -LiteralPath $work)) {
        # validate the resolved absolute path before any recursive removal:
        # must be a scratch-* directory directly beneath the repo artifact root
        $resolvedWork = (Resolve-Path -LiteralPath $work).Path
        $resolvedRoot = (Resolve-Path -LiteralPath $scratchRoot).Path
        if ($resolvedWork.StartsWith($resolvedRoot, [StringComparison]::OrdinalIgnoreCase) -and
                (Split-Path $resolvedWork -Leaf) -like 'scratch-*' -and
                (Split-Path $resolvedWork -Parent) -eq $resolvedRoot) {
            Remove-Item -LiteralPath $resolvedWork -Recurse -Force -ErrorAction SilentlyContinue
        } else {
            Write-Warning "refusing to remove '$resolvedWork': failed scratch-path validation; remove manually"
        }
    } elseif ($Keep) {
        Write-Output "kept harness workdir: $work"
    }
}
