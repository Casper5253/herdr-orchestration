# Builds the Herdr app team grid for one project from the lead's own hc terminal:
# the lead (this terminal) top-left, coordinator to its right, devin below it; v1 pod builders
# tile in their pod spaces. Members are found by their team/role labels, never a raw name.
#   & team\Start-HerdrAppTeam.ps1 -Project C:\path\to\repo -Structure v1 [-Pod1Project <dir>]
# Usage:
#   & team\Start-HerdrAppTeam.ps1 -Project C:\path\to\repo [-Team dev] [-DevinCwd <dir>] [-Lead <terminal>] [-DryRun]
# Safe to run twice: validated live roles are reused and missing panes are restored.
# Existing panes are not moved. -DevinCwd defaults to -Project. -Lead (the grid anchor that gets role=<policy
# lead_role>) defaults to this terminal. -DryRun prints every hc and herdr-app command
# it would run and runs none of them (roster queries still run).
# Non-dry exit codes: 0 when every seat is model-verified, 3 when the team is ready but one or
# more seats are unverified, and 1 for a wrong model, model-policy fault, or hard error.
param(
    [Parameter(Mandatory)][string]$Project,
    [ValidateSet('dev')][string]$Team = 'dev',
    [ValidateSet('flat', 'v1')][string]$Structure = 'flat',
    [string]$Pod1Project,
    [string]$DevinCwd,
    [string]$Lead,
    [switch]$Muse,
    [switch]$DeepAstra,
    [ValidateSet('medium','high','xhigh')][string]$DeepAstraEffort = 'high',
    [switch]$DryRun
)

$ErrorActionPreference = 'Stop'
if ($DeepAstra -and $Structure -ne 'v1') { throw '-DeepAstra is only supported with -Structure v1.' }
if (-not $env:HC_TERMINAL_ID) { throw 'Run this from the lead terminal inside the Herdr app (HC_TERMINAL_ID is unset).' }
$lead = if ($Lead) { $Lead } else { $env:HC_TERMINAL_ID }
$Project = (Resolve-Path $Project).Path
if (-not (Test-Path (Join-Path $Project '.git'))) { throw "$Project is not a Git repository root." }
if ($Structure -eq 'v1') {
    if (-not $Pod1Project) { $Pod1Project = Join-Path (Split-Path $Project -Parent) 'todo-rpg' }
    $Pod1Project = (Resolve-Path $Pod1Project).Path
    if (-not (Test-Path (Join-Path $Pod1Project '.git'))) { throw "$Pod1Project is not a Git repository root." }
} else {
    if (-not $DevinCwd) { $DevinCwd = $Project }
    $DevinCwd = (Resolve-Path $DevinCwd).Path
}
$dir = Split-Path $PSCommandPath
. (Join-Path $dir 'Resolve-HxPolicy.ps1')

# Launch models and bin paths come from policy, regardless of stale installed overlay defaults.
$policyPath = Resolve-HxPolicyPath -ScriptDir $dir
$policy = Get-Content -Raw $policyPath | ConvertFrom-Json
$leadRole = if ($policy.lead_role) { [string]$policy.lead_role } else { 'lead' }
$devinInPlan = $false
$devinModel = $null
if ($Structure -eq 'flat') {
    . (Join-Path $dir 'DevinModelGate.ps1')
    $devinUsability = Get-DevinUsability -Policy $policy
    $devinInPlan = $devinUsability.Usable
    if (-not $devinInPlan) {
        if ($devinUsability.Kind -eq 'expired') {
            Write-Output 'skipping devin pane: SWE-2.1 promotion ended'
        } elseif ($devinUsability.Kind -eq 'disabled') {
            throw 'policy.devin.enabled must be true.'
        } else {
            throw 'policy.devin.promo.ends_at must be a valid timestamp with an explicit time zone; re-verify pricing and get approval before starting a Devin pane.'
        }
    }
} elseif ($policy.devin -and $policy.devin.cloud -and $policy.devin.cloud.enabled -eq $false) {
    throw 'policy.devin.cloud.enabled must be true.'
}

$model = $policy.persistent_opencode_model
if ($model -isnot [string] -or $model -notmatch '^[a-zA-Z0-9][a-zA-Z0-9._-]*$') {
    throw 'policy.persistent_opencode_model must be a model ID without a provider prefix.'
}
$opencodeModel = "opencode-go/$model"
if ($devinInPlan) {
    $devinModel = $policy.devin.models.medium
    if (-not $devinModel) { throw 'policy.devin.models.medium is not set.' }
}
$codexBin = $policy.codex_bin_dir
if ($codexBin -isnot [string] -or -not $codexBin) { throw 'policy.codex_bin_dir is not set.' }
if ($codexBin.StartsWith('~/') -or $codexBin.StartsWith('~\')) {
    $codexBin = $env:USERPROFILE + ($codexBin.Substring(1) -replace '/', '\')
}
$opencodeConfig = Join-Path $env:USERPROFILE '.herdr-team\opencode-trusted-dev.jsonc'
$devinState = Join-Path $env:USERPROFILE ".herdr-team\state\$Team-devin"

$coordinatorRole = if ($policy.coordinator -and $policy.coordinator.role) { [string]$policy.coordinator.role } else { 'sol-orch' }
$v1Config = @{
    LeadsSpace = 'Leads'
    Pod1Space = 'Pod 1'
    Pod2Space = 'Pod 2'
    Cloud1Slot = 'DEVIN-CLOUD-02'
    Cloud2Slot = 'DEVIN-CLOUD-01'
    CoordinatorModel = 'gpt-6.2-sol'
    CoordinatorEffort = 'medium'
    DeepAstraModel = 'gpt-6.3-astra'
    DeepAstraEffort = 'high'
    SolModel = if ($policy.codex -and $policy.codex.strong_model) { [string]$policy.codex.strong_model } else { 'gpt-6.2-sol' }
}
if ($policy.team_v1) {
    $coordinatorSpec = $policy.team_v1.$coordinatorRole
    if ($coordinatorSpec.model) { $v1Config.CoordinatorModel = [string]$coordinatorSpec.model }
    if ($coordinatorSpec.effort) { $v1Config.CoordinatorEffort = [string]$coordinatorSpec.effort }
    if ($policy.team_v1.cloud1 -and $policy.team_v1.cloud1.slot) { $v1Config.Cloud1Slot = [string]$policy.team_v1.cloud1.slot }
    if ($policy.team_v1.cloud2 -and $policy.team_v1.cloud2.slot) { $v1Config.Cloud2Slot = [string]$policy.team_v1.cloud2.slot }
    if ($coordinatorSpec.space) { $v1Config.LeadsSpace = [string]$coordinatorSpec.space }
    if ($policy.team_v1.'astra-deep' -and $policy.team_v1.'astra-deep'.model) { $v1Config.DeepAstraModel = [string]$policy.team_v1.'astra-deep'.model }
    if ($policy.team_v1.'astra-deep' -and $policy.team_v1.'astra-deep'.effort) { $v1Config.DeepAstraEffort = [string]$policy.team_v1.'astra-deep'.effort }
    if ($policy.team_v1.sol1 -and $policy.team_v1.sol1.space) { $v1Config.Pod1Space = [string]$policy.team_v1.sol1.space }
    if ($policy.team_v1.sol2 -and $policy.team_v1.sol2.space) { $v1Config.Pod2Space = [string]$policy.team_v1.sol2.space }
}
if ($policy.team_v1 -and -not $policy.team_v1.$coordinatorRole) {
    throw "policy team_v1 must define the canonical coordinator role '$coordinatorRole'."
}
if ($PSBoundParameters.ContainsKey('DeepAstraEffort')) { $v1Config.DeepAstraEffort = $DeepAstraEffort }
if ($v1Config.DeepAstraEffort -notin @('medium','high','xhigh')) {
    throw 'team_v1.astra-deep.effort must be medium, high, or xhigh.'
}
$flatCodexModel = if ($policy.codex -and $policy.codex.strong_model) { [string]$policy.codex.strong_model } else { $null }
$flatCodexModelFlag = if ($flatCodexModel) { " -m $flatCodexModel" } else { '' }
$codexModelFault = if ($flatCodexModel) { $null } else { 'policy.codex.strong_model is not set' }

$v1Builders = [ordered]@{}
if ($policy.team_v1) {
    foreach ($property in @($policy.team_v1.PSObject.Properties)) {
        $spec = $property.Value
        if ($spec -isnot [pscustomobject] -or -not $spec.PSObject.Properties['parent'] -or $spec.PSObject.Properties['slot']) { continue }
        $role = [string]$property.Name
        if ($role -notmatch '^[a-z0-9][a-z0-9-]*$') {
            throw "team_v1 builder seat name '$role' is not a valid hc role label."
        }
        if ($spec.PSObject.Properties['role'] -and [string]$spec.role -ne $role) {
            throw "team_v1 builder seat $role has mismatched role '$($spec.role)'."
        }
        $kind = [string]$spec.kind
        if ($kind -notin @('devin','opencode')) {
            throw "team_v1 builder seat $role has unknown kind '$kind'; expected devin or opencode."
        }
        $pod = [string]$spec.pod
        $parent = [string]$spec.parent
        if ($pod -notin @('1','2') -or $parent -ne "sol$pod") {
            throw "team_v1 builder seat $role needs pod 1 or 2 and the matching parent sol$pod."
        }
        $parentSpec = $policy.team_v1.$parent
        if (-not $parentSpec -or [string]$parentSpec.kind -ne 'codex') {
            throw "team_v1 builder seat $role parent $parent is not a configured Codex Sol."
        }
        $space = if ($spec.space) { [string]$spec.space } elseif ($parentSpec.space) { [string]$parentSpec.space } else { "Pod $pod" }
        $v1Builders[$role] = @{ Role = $role; Kind = $kind; Pod = $pod; Parent = $parent; Space = $space }
    }
}

function Format-Command([string[]]$Argv, [switch]$RedactSession) {
    $parts = @()
    for ($i = 0; $i -lt $Argv.Count; $i++) {
        $part = $Argv[$i]
        if (($RedactSession -and $i -gt 0 -and $Argv[$i - 1] -eq '-r') -or
                $part -in @($script:PlannedSessionSecrets)) { $part = '<redacted>' }
        if ($part -match '^[A-Za-z0-9_./\\:=+-]+$') { $parts += $part } else { $parts += "'" + ($part -replace "'", "''") + "'" }
    }
    return ($parts -join ' ')
}

function Resolve-HostTool([string]$Name, [string]$Folder) {
    $command = Get-Command $Name -ErrorAction SilentlyContinue
    if ($command) {
        if ($command.CommandType -in @('Function', 'Filter', 'Alias')) { return $Name }
        return $command.Source
    }
    $install = Join-Path $env:LOCALAPPDATA "Programs\$Folder"
    $candidates = @((Join-Path $install "$Name.exe"), (Join-Path $install $Name))
    foreach ($candidate in $candidates) {
        if (Test-Path -LiteralPath $candidate -PathType Leaf) { return $candidate }
    }
    throw "No $Name executable found; searched PATH and $($candidates -join ', ')."
}

function Resolve-HxTool {
    $command = Get-Command hx -ErrorAction SilentlyContinue
    if ($command) {
        if ($command.CommandType -in @('Function', 'Filter', 'Alias')) { return 'hx' }
        return $command.Source
    }
    $candidates = @((Join-Path $env:USERPROFILE '.local\bin\hx.cmd'), (Join-Path $env:USERPROFILE '.local\bin\hx'))
    foreach ($candidate in $candidates) {
        if (Test-Path -LiteralPath $candidate -PathType Leaf) { return $candidate }
    }
    throw "No hx executable found; searched PATH and $($candidates -join ', ')."
}

$hostTools = @{
    hc = Resolve-HostTool 'hc' 'herdr-core'
    'herdr-app' = Resolve-HostTool 'herdr-app' 'herdr-app'
    hx = Resolve-HxTool
}
$script:PlannedSessionSecrets = @()
$script:plannedBuilderAnchorSizes = @{}

function Protect-OutputText([AllowNull()][string]$Text, [string[]]$Secrets) {
    foreach ($secret in $Secrets) {
        if ($secret) { $Text = $Text.Replace($secret, '<redacted>') }
    }
    return $Text
}

function Get-SessionSecrets([string[]]$Argv, [switch]$RedactSession) {
    $secrets = @($script:PlannedSessionSecrets)
    if ($RedactSession) {
        for ($i = 1; $i -lt $Argv.Count; $i++) {
            if ($Argv[$i - 1] -eq '-r' -and $Argv[$i]) { $secrets += [string]$Argv[$i] }
        }
    }
    return @($secrets | Select-Object -Unique)
}

function Resolve-CloseGatePython {
    $command = Get-Command python -ErrorAction SilentlyContinue
    if ($command) {
        if ($command.CommandType -in @('Function', 'Filter', 'Alias')) { return 'python' }
        return $command.Source
    }
    throw 'No Python executable found for the shared close gate.'
}

function Get-RealSeatArgv($Argv) {
    $parts = @($Argv | ForEach-Object { [string]$_ })
    for ($index = 0; $index -lt $parts.Count; $index++) {
        if ($parts[$index] -ne '--' -or $index -eq 0) { continue }
        $before = @($parts[0..($index - 1)])
        $helper = @($before | Where-Object { $_.ToLowerInvariant().EndsWith('cpu_limit.py') }).Count -gt 0 -and $before -contains 'start'
        if ($helper -and $index + 1 -lt $parts.Count) { return @($parts[($index + 1)..($parts.Count - 1)]) }
    }
    return $parts
}

$script:CpuLimitLaunchCount = 0
function Get-CpuLimitedStart([string]$Name, [object[]]$Command) {
    $helper = Join-Path $dir 'cpu_limit.py'
    if (-not (Test-Path -LiteralPath $helper -PathType Leaf)) {
        throw "cpu limit helper is missing beside the launcher at '$helper'; install team/cpu_limit.py before starting seats."
    }
    $python = Resolve-CloseGatePython
    $script:CpuLimitLaunchCount += 1
    $safeName = ($Name -replace '[^A-Za-z0-9_.-]', '-')
    $stateDir = Join-Path $Project '.hx\cpu-limit'
    $record = Join-Path $stateDir ("launcher-{0}-{1}-{2}.json" -f $safeName, $PID, $script:CpuLimitLaunchCount)
    $argv = @($python, $helper, '--state', $stateDir, 'start', '--record', $record, '--') + @($Command)
    return [pscustomobject]@{ Argv = $argv; Record = $record }
}

function Write-CpuLimitStartOutcome([string]$Name, [string]$RecordPath) {
    if ($DryRun) { return }
    $deadline = [DateTime]::UtcNow.AddSeconds(3)
    while (-not (Test-Path -LiteralPath $RecordPath -PathType Leaf) -and [DateTime]::UtcNow -lt $deadline) {
        Start-Sleep -Milliseconds 100
    }
    if (-not (Test-Path -LiteralPath $RecordPath -PathType Leaf)) {
        Write-Output "$Name cpu limit membership is unknown: the helper wrote no start record"
        return
    }
    $record = try { Get-Content -LiteralPath $RecordPath -Raw | ConvertFrom-Json } catch { $null }
    if (-not $record) {
        Write-Output "$Name cpu limit membership is unknown: the helper start record is unreadable"
        return
    }
    if ($record.warning) {
        Write-Output "$Name cpu limit: $($record.warning)"
    } elseif ($record.status -eq 'inside') {
        Write-Output "$Name inside shared 70 percent CPU job"
    } else {
        Write-Output "$Name cpu limit membership is $($record.status)"
    }
}

function Invoke-SharedCloseGate([string]$Address, [string]$Reason) {
    $python = Resolve-CloseGatePython
    $gate = Resolve-CloseGate
    $gateArgv = @($gate, 'close-address', '--address', $Address, '--reason', $Reason, '--json', '--hc', [string]$hostTools.hc)
    if ($DryRun) { $gateArgv += '--pretend' }
    if ($DryRun -and $Address -like 't-new-*') {
        [Console]::WriteLine((Format-Command (@('python') + $gateArgv)))
        return [pscustomobject]@{ outcome = 'pretend'; address = $Address }
    }
    $out = & $python @gateArgv | Out-String
    $exitCode = $LASTEXITCODE
    $result = try { $out | ConvertFrom-Json } catch { $null }
    if ($exitCode -ne 0 -or -not $result -or $result.outcome -notin @('closed', 'pretend')) {
        $field = if ($result -and $result.refusal_field) { $result.refusal_field } else { 'gate' }
        $detail = if ($result -and $result.detail) { $result.detail } else { $out.Trim() }
        throw "shared close gate refused $Address at ${field}: $detail"
    }
    return $result
}

function Invoke-Planned([string[]]$Argv, [switch]$RedactSession) {
    if ($DryRun) { [Console]::WriteLine((Format-Command $Argv -RedactSession:$RedactSession)); return }
    $rest = @($Argv | Select-Object -Skip 1)
    # herdr-app.exe is a windowed program: PowerShell neither waits for it nor captures its output
    # unless it sits in a pipeline, so every call pipes (9 Nov: a plain assignment returned nothing).
    # Native stderr is merged only for command-scoped type separation: stdout stays the return
    # value, while stderr is available redacted when the native command fails.
    $secrets = Get-SessionSecrets $Argv -RedactSession:$RedactSession
    $previousPreference = $ErrorActionPreference
    try {
        # Windows PowerShell 5.1 turns native stderr into a terminating error
        # under Stop, before it can be redacted. Keep the override local.
        $ErrorActionPreference = 'Continue'
        $merged = @(& $hostTools[$Argv[0]] @rest 2>&1 | ForEach-Object { $_ })
        $exitCode = $LASTEXITCODE
    } catch {
        $safeError = Protect-OutputText -Text $_.Exception.Message -Secrets $secrets
        throw "$(Format-Command $Argv -RedactSession:$RedactSession) failed: $safeError"
    } finally {
        $ErrorActionPreference = $previousPreference
    }
    $stdoutRows = @()
    $stderrRows = @()
    foreach ($row in $merged) {
        if ($row -is [System.Management.Automation.ErrorRecord]) {
            $stderrRows += [string]$row
        } else {
            $stdoutRows += $row
        }
    }
    $out = Protect-OutputText -Text ([string]($stdoutRows | Out-String)) -Secrets $secrets
    $err = Protect-OutputText -Text ([string]($stderrRows | Out-String)) -Secrets $secrets
    if ($exitCode -ne 0) {
        $details = @()
        if ($out.Trim()) { $details += $out.TrimEnd() }
        if ($err.Trim()) { $details += $err.TrimEnd() }
        throw "$(Format-Command $Argv -RedactSession:$RedactSession) failed: $($details -join [Environment]::NewLine)"
    }
    return $out
}

function Get-MuseWatcherStatus {
    $out = & $hostTools.hx 'muse' 'status' '--json' | Out-String
    if ($LASTEXITCODE -ne 0) { throw "hx muse status --json failed: $out" }
    $status = try { $out | ConvertFrom-Json } catch { throw 'hx muse status --json returned no JSON.' }
    if ($status -isnot [pscustomobject] -or $status.watcher -isnot [pscustomobject]) {
        throw 'hx muse status --json returned no watcher state.'
    }
    return $status
}

function Resolve-CloseGate {
    $gate = Join-Path (Resolve-HxRuntime) 'hx\close_seat.py'
    if (-not (Test-Path -LiteralPath $gate -PathType Leaf)) {
        throw "shared close gate is missing from the pinned hx runtime at '$gate'; repair or roll back the hx runtime."
    }
    return $gate
}

function Resolve-HxRuntime {
    $pointer = Join-Path $env:USERPROFILE '.hx-runtime\current'
    if (-not (Test-Path -LiteralPath $pointer -PathType Leaf)) {
        throw 'No hx runtime is activated; run hx activate before launching the team.'
    }
    $runtime = ((Get-Content -LiteralPath $pointer -TotalCount 1) | Out-String).Trim()
    if (-not $runtime -or -not (Test-Path -LiteralPath (Join-Path $runtime 'hx\__main__.py') -PathType Leaf)) {
        throw "The activated hx runtime is missing at '$runtime'; run hx activate --rollback."
    }
    return $runtime
}

function Resolve-MusePython {
    # The installed hx shim carries the exact Python installer chosen at activation time.
    if (Test-Path -LiteralPath $hostTools.hx -PathType Leaf) {
        foreach ($line in Get-Content -LiteralPath $hostTools.hx) {
            if ($line -match '^"(?<python>.+)"\s+-I\s+-B\s+-c\s') { return $Matches.python }
        }
    }
    $command = Get-Command python -ErrorAction SilentlyContinue
    if ($command) { return $command.Source }
    throw 'No Python executable found for the Muse watcher.'
}

# A terminal has a pane once herdr-app ls lists it under a tab; a sub-agent without one sits in
# its parent's sub_agents. pane.focus errors with "no such pane" before that.
function Get-AppState {
    $out = & $hostTools['herdr-app'] ls | Out-String
    if ($LASTEXITCODE -ne 0) { throw 'herdr-app ls failed.' }
    $ls = try { $out | ConvertFrom-Json } catch { throw 'herdr-app ls returned no JSON.' }
    if ($ls -isnot [pscustomobject] -or $ls.spaces -isnot [array]) { throw 'Invalid herdr-app roster.' }
    foreach ($space in $ls.spaces) {
        if ($space.tabs -isnot [array]) { throw 'Invalid herdr-app tabs.' }
        foreach ($tab in $space.tabs) {
            if ($tab.terminals -isnot [array]) { throw 'Invalid herdr-app terminals.' }
            foreach ($t in $tab.terminals) {
                if (-not $t.terminal) { throw 'Invalid herdr-app terminal.' }
            }
        }
    }
    return $ls
}

function Get-PanesFromState($State) {
    foreach ($space in $State.spaces) {
        foreach ($tab in $space.tabs) {
            foreach ($t in $tab.terminals) {
                if ($t.pane) { $t.terminal }
            }
        }
    }
}

function Get-AppPanes {
    $ls = Get-AppState
    Get-PanesFromState $ls
}

function Get-SpaceList($State, [string]$Name) {
    return @($State.spaces | Where-Object { [string]$_.name -eq $Name })
}

function Get-SpaceOfTerminal($State, [string]$Terminal) {
    foreach ($space in $State.spaces) {
        foreach ($tab in $space.tabs) {
            foreach ($t in $tab.terminals) {
                if ($t.terminal -eq $Terminal) { return $space }
            }
        }
    }
    return $null
}

function Get-TerminalsInSpace($Space) {
    $list = @()
    foreach ($tab in $Space.tabs) {
        foreach ($t in $tab.terminals) { $list += [string]$t.terminal }
    }
    return $list
}

function Get-TerminalSize([string]$Terminal) {
    $detail = $null
    if (-not $DryRun) {
        $out = & $hostTools.hc get $Terminal --json | Out-String
        if ($LASTEXITCODE -eq 0) {
            try { $detail = $out | ConvertFrom-Json } catch { $detail = $null }
        }
    } elseif ($script:details -and $script:details.ContainsKey($Terminal)) {
        $detail = $script:details[$Terminal]
    }
    if ($detail -and $detail.cols -gt 0 -and $detail.rows -gt 0) {
        return [pscustomobject]@{ Cols = [int]$detail.cols; Rows = [int]$detail.rows }
    }
    return $null
}

function Get-BuilderPlace([string]$Anchor) {
    $size = Get-TerminalSize $Anchor
    if ($script:plannedBuilderAnchorSizes.ContainsKey($Anchor)) {
        $planned = $script:plannedBuilderAnchorSizes[$Anchor]
        if ($size) {
            $size = [pscustomobject]@{
                Cols = [Math]::Min($size.Cols, $planned.Cols)
                Rows = [Math]::Min($size.Rows, $planned.Rows)
            }
        } else {
            $size = $planned
        }
    }
    if ($size -and $size.Cols -ge 80 -and $size.Rows -ge 40) {
        $script:plannedBuilderAnchorSizes[$Anchor] = [pscustomobject]@{
            Cols = $size.Cols; Rows = [Math]::Floor($size.Rows / 2)
        }
        return 'down'
    }
    if ($size -and -not $script:plannedBuilderAnchorSizes.ContainsKey($Anchor)) {
        $script:plannedBuilderAnchorSizes[$Anchor] = $size
    }
    return 'tab'
}

function Place-AppTerminal([string]$Terminal, [string]$Place) {
    $deadline = [DateTime]::UtcNow.AddSeconds(15)
    while ($true) {
        try { Invoke-Planned @('herdr-app', 'do', 'terminal.keep', '--terminal', $Terminal, '--place', $Place) | Out-Null; break }
        catch {
            if ("$_" -notmatch 'no running terminal' -or [DateTime]::UtcNow -gt $deadline) { throw }
            Start-Sleep -Milliseconds 500
        }
    }
}

function Wait-AppPane([string]$Terminal) {
    if ($DryRun) { return }
    $deadline = [DateTime]::UtcNow.AddSeconds(15)
    while ($Terminal -notin @(Get-AppPanes)) {
        if ([DateTime]::UtcNow -gt $deadline) { throw "herdr-app shows no pane for $Terminal; refusing to focus it." }
        Start-Sleep -Milliseconds 250
    }
}

# Fail before any launch or cleanup if the installed runtime cannot close seats.
Resolve-CloseGate | Out-Null
$lsOut = & $hostTools.hc ls --json
if ($LASTEXITCODE -ne 0) { throw 'hc ls --json failed.' }
$roster = try { $lsOut | Out-String | ConvertFrom-Json } catch { throw 'hc ls --json returned no JSON.' }
if ($roster -isnot [pscustomobject] -or $roster.terminals -isnot [array]) { throw 'Invalid hc roster.' }
$terminals = $roster.terminals
foreach ($t in $terminals) {
    if (-not $t.address -or $t.state -notin @('live', 'finished')) { throw 'Invalid hc terminal.' }
}
$appState = Get-AppState
$panes = @(Get-PanesFromState $appState)
if ($lead -notin $panes) { throw "Lead $lead has no app pane." }

if ($Structure -eq 'v1') {
    $script:MissingAutoCompactLimitRoles = @{}
    function Add-AutoCompactLimit([string]$Command, [string]$Role) {
        $table = if ($policy.codex) { $policy.codex.auto_compact_token_limit_by_role } else { $null }
        if ($null -eq $table -or -not $table.PSObject.Properties[$Role]) {
            $script:MissingAutoCompactLimitRoles[$Role] = $true
            return $Command
        }
        $value = $table.$Role
        if (($value -isnot [int] -and $value -isnot [long]) -or $value -le 0) {
            throw "codex.auto_compact_token_limit_by_role.$Role must be a positive integer."
        }
        return "$Command -c model_auto_compact_token_limit=$value"
    }
    # Codex reads a pasted message plus Enter as one paste, and the text stays in the box (Q-3461).
    function Add-PasteSetting([string]$Command, [string]$Role) {
        if ($policy.codex -and @($policy.codex.disable_paste_burst_roles) -contains $Role) {
            return "$Command -c tui.disable_paste_burst=true"
        }
        return $Command
    }
    $leanFlags = '-c mcp_servers.codedb.enabled=false -c mcp_servers.davinci_resolve.enabled=false -c plugins.computer-use@openai-bundled.enabled=false -c plugins.unified-computer-use@openai-bundled.enabled=false'
    $coordinatorCommand = Add-PasteSetting (Add-AutoCompactLimit "`$env:PATH='$codexBin;'+`$env:PATH; codex --no-daemon -p trusted-dev -m $($v1Config.CoordinatorModel) -c model_reasoning_effort=$($v1Config.CoordinatorEffort) $leanFlags" $coordinatorRole) $coordinatorRole
    # Astra reads whole documents: at the shared 80K it compacted every 29 calls (25 Dec).
    $deepAstraCommand = "`$env:PATH='$codexBin;'+`$env:PATH; codex --no-daemon -p trusted-dev -m $($v1Config.DeepAstraModel) -c model_reasoning_effort=$($v1Config.DeepAstraEffort) $leanFlags"
    $solCommand = "`$env:PATH='$codexBin;'+`$env:PATH; codex --no-daemon -p trusted-dev -m $($v1Config.SolModel) $leanFlags"
    $roles = [ordered]@{}
    $roles[$coordinatorRole] = @{
        Cwd = $Project
        Argv = @('powershell', '-NoLogo', '-NoExit', '-Command', $coordinatorCommand)
        Provider = 'codex'; Pod = $null; Slot = $null; Space = $v1Config.LeadsSpace; RootSpace = $false; Cloud = $false
        ExpectedModel = $v1Config.CoordinatorModel
        ExpectedModelFault = if ($coordinatorSpec -and $coordinatorSpec.model) { $null } else { "policy.team_v1.$coordinatorRole.model is not set" }
    }
    $roles['sol1'] = @{
        Cwd = $Pod1Project
        Argv = @('powershell', '-NoLogo', '-NoExit', '-Command', (Add-PasteSetting (Add-AutoCompactLimit $solCommand 'sol1') 'sol1'))
        Provider = 'codex'; Pod = '1'; Slot = $null; Space = $v1Config.Pod1Space; RootSpace = $true; Cloud = $false
        ExpectedModel = $v1Config.SolModel; ExpectedModelFault = $codexModelFault
    }
    $roles['cloud1'] = @{
        Cwd = $Pod1Project; Argv = $null
        Provider = 'devin'; Pod = '1'; Slot = $v1Config.Cloud1Slot; Space = $v1Config.Pod1Space; RootSpace = $false; Cloud = $true; Parent = 'sol1'
        ExpectedModel = $null; ExpectedModelFault = $null
    }
    $roles['sol2'] = @{
        Cwd = $Project
        Argv = @('powershell', '-NoLogo', '-NoExit', '-Command', (Add-PasteSetting (Add-AutoCompactLimit $solCommand 'sol2') 'sol2'))
        Provider = 'codex'; Pod = '2'; Slot = $null; Space = $v1Config.Pod2Space; RootSpace = $true; Cloud = $false
        ExpectedModel = $v1Config.SolModel; ExpectedModelFault = $codexModelFault
    }
    $roles['cloud2'] = @{
        Cwd = $Project; Argv = $null
        Provider = 'devin'; Pod = '2'; Slot = $v1Config.Cloud2Slot; Space = $v1Config.Pod2Space; RootSpace = $false; Cloud = $true; Parent = 'sol2'
        ExpectedModel = $null; ExpectedModelFault = $null
    }
    if ($DeepAstra) {
        $roles['astra-deep'] = @{
            Cwd = $Project
            Argv = @('powershell', '-NoLogo', '-NoExit', '-Command', (Add-PasteSetting (Add-AutoCompactLimit $deepAstraCommand 'astra-deep') 'astra-deep'))
            Provider = 'codex'; Pod = $null; Slot = $null; Space = $v1Config.LeadsSpace; RootSpace = $false; Cloud = $false
            ExpectedModel = $v1Config.DeepAstraModel
            ExpectedModelFault = if ($policy.team_v1 -and $policy.team_v1.'astra-deep' -and $policy.team_v1.'astra-deep'.model) { $null } else { 'policy.team_v1.astra-deep.model is not set' }
        }
    }
    $v1DevinBuilderRoles = @($v1Builders.Keys | Where-Object { $v1Builders[$_].Kind -eq 'devin' })
    $skipDevinBuilders = $false
    if ($v1DevinBuilderRoles.Count -gt 0) {
        . (Join-Path $dir 'DevinModelGate.ps1')
        $devinUsability = Get-DevinUsability -Policy $policy
        if (-not $devinUsability.Usable) {
            if ($devinUsability.Kind -eq 'expired') {
                Write-Output 'skipping local devin builder panes: SWE-2.1 promotion ended'
                $skipDevinBuilders = $true
                $v1DevinBuilderRoles = @()
            } elseif ($devinUsability.Kind -eq 'disabled') {
                throw 'policy.devin.enabled must be true.'
            } else {
                throw 'policy.devin.promo.ends_at must be a valid timestamp with an explicit time zone; re-verify pricing and get approval before starting a Devin pane.'
            }
        }
        if (-not $skipDevinBuilders) {
            $devinModel = $policy.devin.models.medium
            if (-not $devinModel) { throw 'policy.devin.models.medium is not set.' }
        }
    }
    foreach ($builderRole in $v1Builders.Keys) {
        $builder = $v1Builders[$builderRole]
        if ($builder.Kind -eq 'devin' -and $skipDevinBuilders) { continue }
        $builderCwd = if ($builder.Pod -eq '1') { $Pod1Project } else { $Project }
        $builderState = Join-Path $env:USERPROFILE ".herdr-team\state\$Team-$builderRole"
        if ($builder.Kind -eq 'devin') {
            $builderArgv = @('devin', '--model', $devinModel, '--config', (Join-Path $builderState 'config.json'),
                '--permission-mode', 'dangerous', '--export', (Join-Path $builderState 'transcript.json'))
        } else {
            # Two OpenCode panes on one database stop each other (Q-2475), so each pane asks for its own.
            $builderArgv = @('powershell', '-NoLogo', '-NoExit', '-Command',
                ("`$env:OPENCODE_DB=(hx opencode-db $builderRole); if (`$LASTEXITCODE -or -not `$env:OPENCODE_DB) { throw 'no database for $builderRole' }; " +
                    "`$env:OPENCODE_CONFIG='$opencodeConfig'; opencode -m $opencodeModel"))
        }
        $builderExpected = if ($builder.Kind -eq 'devin') { $devinModel } else { $opencodeModel }
        $builderFault = if ($builder.Kind -eq 'devin' -and -not $devinModel) { 'policy.devin.models.medium is not set' } else { $null }
        $roles[$builderRole] = @{
            Cwd = $builderCwd; Argv = $builderArgv; Provider = $builder.Kind; Pod = $builder.Pod
            Slot = $null; Space = $builder.Space; RootSpace = $false; Cloud = $false
            Parent = $builder.Parent; Builder = $true; State = $builderState
            ExpectedModel = $builderExpected; ExpectedModelFault = $builderFault
        }
    }
} else {
    $roles = [ordered]@{
        codex = @{
            Cwd = $Project
            Argv = @('powershell', '-NoLogo', '-NoExit', '-Command',
                "`$env:PATH='$codexBin;'+`$env:PATH; codex --no-daemon -p trusted-dev$flatCodexModelFlag")
            Provider = 'codex'; Pod = $null; Slot = $null; Cloud = $false
            ExpectedModel = $flatCodexModel; ExpectedModelFault = $codexModelFault
        }
        devin = @{
            Cwd = $DevinCwd
            Argv = @('devin', '--model', $devinModel, '--config', (Join-Path $devinState 'config.json'),
                '--permission-mode', 'dangerous', '--export', (Join-Path $devinState 'transcript.json'))
            Provider = 'devin'; Pod = $null; Slot = $null; Cloud = $false
            ExpectedModel = $devinModel; ExpectedModelFault = $null
        }
        opencode = @{
            Cwd = $Project
            Argv = @('powershell', '-NoLogo', '-NoExit', '-Command',
                "`$env:OPENCODE_CONFIG='$opencodeConfig'; opencode -m $opencodeModel")
            Provider = 'opencode'; Pod = $null; Slot = $null; Cloud = $false
            ExpectedModel = $opencodeModel; ExpectedModelFault = $null
        }
    }
    if (-not $devinInPlan) { $roles.Remove('devin') | Out-Null }
}

# Details for every live terminal once: labels are the canonical identity (a raw
# name is set at launch, cannot be renamed, and may be stale after a handover).
$details = @{}
foreach ($t in @($terminals | Where-Object { $_.state -eq 'live' })) {
    $out = & $hostTools.hc get $t.address --json | Out-String
    if ($LASTEXITCODE -ne 0) { throw "hc get $($t.address) failed." }
    $detail = try { $out | ConvertFrom-Json } catch { throw "Invalid terminal details for $($t.address)." }
    if ($detail.address -ne $t.address -or $detail.state -ne 'live') { throw "Invalid terminal details for $($t.address)." }
    $details[$t.address] = $detail
}

function Get-ProviderKind($Detail) {
    # `hc get` reports the provider under status.app; a raw name says nothing about it.
    $app = [string]$Detail.status.app
    switch ($app) {
        'claude-code' { return 'claude' }
        'codex' { return 'codex' }
        'opencode' { return 'opencode' }
        'devin' { return 'devin' }
        default { return $null }
    }
}

function Test-SeatProvider($Detail, [string]$Expected) {
    if ((Get-ProviderKind $Detail) -eq $Expected) { return $true }
    if ($null -ne $Detail.status) { return $false }
    $argv = @(Get-RealSeatArgv $Detail.argv)
    if ($Expected -eq 'devin') {
        return $argv.Count -gt 0 -and [IO.Path]::GetFileNameWithoutExtension($argv[0]) -eq 'devin'
    }
    if ($argv.Count -ge 3 -and [IO.Path]::GetFileNameWithoutExtension($argv[0]) -in @('powershell', 'pwsh')) {
        $commandIndex = [array]::IndexOf($argv, '-Command')
        return $commandIndex -ge 0 -and $commandIndex + 1 -lt $argv.Count -and
            $argv[$commandIndex + 1] -match "(?:^|;)\s*$Expected(?:\s|$)"
    }
    return $false
}

function Get-DevinArgvModel([string[]]$Argv) {
    $models = @()
    for ($i = 0; $i -lt $Argv.Count; $i++) {
        if ($Argv[$i] -eq '--model') {
            if ($i + 1 -ge $Argv.Count -or -not $Argv[$i + 1] -or $Argv[$i + 1].StartsWith('-')) { return $null }
            $models += $Argv[$i + 1]
            $i++
        } elseif ($Argv[$i] -like '--model=*') {
            $models += $Argv[$i].Substring('--model='.Length)
        }
    }
    if ($models.Count -ne 1 -or -not $models[0]) { return $null }
    return $models[0]
}

function Get-SeatModelsFromArgv([string[]]$Argv) {
    $models = @()
    for ($i = 0; $i -lt $Argv.Count; $i++) {
        $token = [string]$Argv[$i]
        if ($token -in @('--model', '-m')) {
            if ($i + 1 -lt $Argv.Count -and $Argv[$i + 1] -and -not ([string]$Argv[$i + 1]).StartsWith('-')) {
                $models += [string]$Argv[$i + 1]
                $i++
            }
        } elseif ($token -like '--model=*') {
            $models += $token.Substring('--model='.Length)
        } else {
            foreach ($match in [regex]::Matches($token, '(?:^|\s)(?:--model|-m)\s+([^\s]+)')) {
                $models += [string]$match.Groups[1].Value
            }
        }
    }
    return @($models | Where-Object { $_ } | Select-Object -Unique)
}

function Get-SeatDetailModel($Detail) {
    $models = @()
    if ($Detail.argv) { $models += @(Get-SeatModelsFromArgv @(Get-RealSeatArgv $Detail.argv)) }
    if ($Detail.foreground -and $Detail.foreground.argv) {
        $models += @(Get-SeatModelsFromArgv @(Get-RealSeatArgv $Detail.foreground.argv))
    }
    $unique = @($models | Where-Object { $_ } | Select-Object -Unique)
    if ($unique.Count -ne 1) { return $null }
    return [string]$unique[0]
}

function Get-ModelFromScreen([string]$Text, [string]$Provider) {
    if (-not $Text) { return $null }
    $models = @()
    $options = [System.Text.RegularExpressions.RegexOptions]::IgnoreCase
    foreach ($pattern in @('swe-2-1-[a-z0-9]+(?:-[a-z0-9]+)*', 'gpt-\d+(?:\.\d+)?-[a-z0-9]+(?:-[a-z0-9]+)*', 'opencode-go/[a-z0-9][a-z0-9._-]*')) {
        foreach ($match in [regex]::Matches($Text, $pattern, $options)) { $models += $match.Value.ToLowerInvariant() }
    }
    if ($Provider -eq 'devin') {
        foreach ($match in [regex]::Matches($Text, 'SWE-2\.1\s+(XHigh|Max|High|Medium|Low)\b', $options)) {
            $models += ('swe-2-1-' + $match.Groups[1].Value.ToLowerInvariant())
        }
    } elseif ($Provider -eq 'codex') {
        foreach ($match in [regex]::Matches($Text, 'GPT-(\d+(?:\.\d+)?)\s+([A-Za-z][A-Za-z0-9]*)(?=\s+(?:low|medium|high|xhigh|max)\b|\s|$)', $options)) {
            $models += ('gpt-' + $match.Groups[1].Value.ToLowerInvariant() + '-' + $match.Groups[2].Value.ToLowerInvariant())
        }
    }
    $unique = @($models | Where-Object { $_ } | Select-Object -Unique)
    if ($unique.Count -ne 1) { return $null }
    return [string]$unique[0]
}

function Get-SeatActualModel($Detail) {
    $actual = Get-SeatDetailModel $Detail
    if ($actual) { return $actual }
    $address = [string]$Detail.address
    if (-not $address) { return $null }
    $out = & $hostTools.hc read $address 2>&1 | Out-String
    if ($LASTEXITCODE -ne 0) { return $null }
    return Get-ModelFromScreen $out (Get-ProviderKind $Detail)
}

function Get-SeatModelOutcome([string]$Address, [string]$Name, $Spec) {
    $expected = if ($Spec.ExpectedModel) { [string]$Spec.ExpectedModel } else { $null }
    $fault = if ($Spec.ExpectedModelFault) { [string]$Spec.ExpectedModelFault } else { $null }
    $actual = $null
    $fresh = $null
    $providerOk = $false
    $sameCwd = $false
    $deadline = [DateTime]::UtcNow.AddSeconds(15)
    while ([DateTime]::UtcNow -le $deadline) {
        $out = & $hostTools.hc get $Address --json 2>&1 | Out-String
        if ($LASTEXITCODE -eq 0) {
            $fresh = try { $out | ConvertFrom-Json } catch { $null }
            if ($fresh) {
                $providerOk = Test-SeatProvider $fresh ([string]$Spec.Provider)
                try { $sameCwd = (Resolve-Path $fresh.cwd).Path -eq $Spec.Cwd } catch { $sameCwd = $false }
                if ($providerOk -and $sameCwd) {
                    if (-not $expected) { break }
                    $actual = Get-SeatActualModel $fresh
                    if ($actual) { break }
                    if ([string]$fresh.status.state -in @('done', 'idle')) { break }
                }
            }
        }
        if (-not $expected) { break }
        Start-Sleep -Milliseconds 500
    }
    if (-not $providerOk -or -not $sameCwd) {
        $seenProvider = if ($fresh) { Get-ProviderKind $fresh } else { '<unreadable>' }
        $seenCwd = if ($fresh) { [string]$fresh.cwd } else { '<unreadable>' }
        throw "$Name at $Address did not prove agent $($Spec.Provider) and folder $($Spec.Cwd) after start; saw agent $seenProvider folder $seenCwd."
    }
    $outcome = 'unverified'
    $reason = $null
    if ($expected -and $actual -and $actual -ceq $expected) {
        $outcome = 'verified'
    } elseif ($expected -and $actual) {
        $outcome = 'wrong'
    } elseif (-not $expected) {
        $reason = 'no expected model configured'
        if ($fault) { $reason += " ($fault)" }
    } else {
        $reason = 'model not readable'
    }
    return [pscustomobject]@{
        Address = $Address; Name = $Name; Provider = [string]$Spec.Provider; Folder = [string]$Spec.Cwd
        Expected = $expected; Actual = $actual; Outcome = $outcome; Reason = $reason; PolicyFault = $fault
    }
}

function Write-ModelOutcomeSummary($Roles, $Live, [string]$Team) {
    if ($DryRun) { return 0 }
    $outcomes = @()
    foreach ($role in $Roles.Keys) {
        if (-not $Live.ContainsKey($role)) { throw "$Team-$role did not start and cannot be model-proven." }
        $outcomes += Get-SeatModelOutcome ([string]$Live[$role]) "$Team-$role" $Roles[$role]
    }
    foreach ($item in $outcomes) {
        if ($item.Outcome -eq 'verified') {
            [Console]::WriteLine("verified $($item.Address) ($($item.Name)) agent=$($item.Provider) model=$($item.Expected) folder=$($item.Folder)")
        } elseif ($item.Outcome -eq 'wrong') {
            [Console]::WriteLine("wrong model $($item.Address) ($($item.Name)): expected $($item.Expected) actual $($item.Actual); seat left open")
        } else {
            [Console]::WriteLine("unverified model $($item.Address) ($($item.Name)): $($item.Reason); seat left open")
        }
    }
    $wrong = @($outcomes | Where-Object { $_.Outcome -eq 'wrong' })
    $faulted = @($outcomes | Where-Object { $_.PolicyFault })
    if ($wrong.Count -gt 0 -or $faulted.Count -gt 0) {
        $parts = @()
        foreach ($item in $wrong) { $parts += "$($item.Name) expected $($item.Expected) actual $($item.Actual)" }
        foreach ($item in $faulted) {
            if ($item.Outcome -ne 'wrong') { $parts += "$($item.Name) (no expected model configured: $($item.PolicyFault))" }
        }
        [Console]::WriteLine("model errors: $($parts -join '; ')")
        return 1
    }
    $unverified = @($outcomes | Where-Object { $_.Outcome -eq 'unverified' })
    if ($unverified.Count -gt 0) {
        $seatWord = if ($unverified.Count -eq 1) { 'seat' } else { 'seats' }
        $parts = @($unverified | ForEach-Object { "$($_.Name) ($($_.Reason))" })
        [Console]::WriteLine("ready, $($unverified.Count) $seatWord unverified: $($parts -join ', ')")
        return 3
    }
    [Console]::WriteLine('ready: all seats verified')
    return 0
}

function Complete-Launcher([int]$Code) {
    if ($env:HC_TEAM_LAUNCHER_NOEXIT -eq '1') {
        $global:HC_TEAM_LAUNCHER_EXIT_CODE = $Code
    } else {
        exit $Code
    }
}

function Test-RestoredTerminal($Detail) {
    # Only an explicit restored marker counts. A hand-opened terminal with the
    # same shell shape is unknown and is left alone.
    if ($Detail.PSObject.Properties['restored'] -and $Detail.restored -eq $true) { return $true }
    foreach ($field in @('reason', 'template')) {
        $value = [string]$Detail.$field
        if ($value -match '^(restored|restart-restored|restored-after-restart)$') { return $true }
    }
    return $false
}

function Get-ProcessValue($Process, [string[]]$Names) {
    foreach ($name in $Names) {
        $property = @($Process.PSObject.Properties | Where-Object { $_.Name -eq $name } | Select-Object -First 1)
        if ($property.Count -eq 1) { return $property[0].Value }
    }
    return $null
}

function Get-ProcessInventory($Detail) {
    # Recorded fixtures carry process_list; live proof asks the operating system
    # freshly on every proof. A cached list is never evidence for a close.
    if ($Detail.PSObject.Properties['process_list'] -and $null -ne $Detail.process_list) { return @($Detail.process_list) }
    try {
        return @(Get-CimInstance Win32_Process | Select-Object ProcessId, ParentProcessId, Name, CommandLine)
    } catch {
        return @()
    }
}

function Test-ProcessIdValue($Value) {
    $number = 0
    return [int]::TryParse([string]$Value, [ref]$number) -and $number -ge 0
}

function Test-SameLabeledSeat($Before, $After) {
    if (-not $Before -or -not $After) { return $false }
    foreach ($key in @('address', 'name', 'pid', 'created_ms', 'cwd', 'state')) {
        if ([string]$Before.$key -ne [string]$After.$key) { return $false }
    }
    $beforeLabels = if ($Before.labels) { $Before.labels | ConvertTo-Json -Compress -Depth 10 } else { '' }
    $afterLabels = if ($After.labels) { $After.labels | ConvertTo-Json -Compress -Depth 10 } else { '' }
    return $beforeLabels -ceq $afterLabels
}

function Test-CpuLimitWrappedArgv($Argv) {
    $parts = @($Argv | ForEach-Object { [string]$_ })
    for ($index = 1; $index -lt $parts.Count; $index++) {
        if ($parts[$index] -ne '--') { continue }
        $before = @($parts[0..($index - 1)])
        $helper = @($before | Where-Object { $_.ToLowerInvariant().EndsWith('cpu_limit.py') }).Count -gt 0 -and $before -contains 'start'
        if ($helper) { return $true }
    }
    return $false
}

function Test-ShellLeaf($Detail) {
    if ($Detail.state -ne 'live') { return $false }
    $foreground = $Detail.foreground
    if (-not $foreground) { return $false }
    $rootPid = 0
    $foregroundPid = 0
    if (-not [int]::TryParse([string]$Detail.pid, [ref]$rootPid)) { return $false }
    if (-not [int]::TryParse([string]$foreground.pid, [ref]$foregroundPid)) { return $false }
    if ($rootPid -le 0) { return $false }
    $name = [IO.Path]::GetFileNameWithoutExtension([string]$foreground.name).ToLowerInvariant()
    if ($name -notin @('powershell', 'pwsh', 'cmd')) { return $false }
    if ($rootPid -eq $foregroundPid) { return $true }
    return Test-CpuLimitWrappedArgv $Detail.argv
}

function Test-EmptyShellProcess($Detail) {
    # Positive proof that no child program is running: the terminal explicitly
    # says it was restored, hc reports the shell itself as the foreground leaf,
    # and a complete process list shows no descendant of the terminal root.
    if (-not (Test-RestoredTerminal $Detail)) { return $false }
    if (-not (Test-ShellLeaf $Detail)) { return $false }
    $rootPid = 0
    if (-not [int]::TryParse([string]$Detail.pid, [ref]$rootPid)) { return $false }
    $state = [string]($Detail.status.state)
    if ($state.ToLowerInvariant() -in @('working', 'busy', 'running')) { return $false }
    $processes = Get-ProcessInventory $Detail
    if ($processes.Count -eq 0) { return $false }
    $rootSeen = $false
    $children = @{}
    foreach ($process in $processes) {
        $childIdValue = Get-ProcessValue $process @('ProcessId', 'process_id', 'pid')
        $parentValue = Get-ProcessValue $process @('ParentProcessId', 'parent_process_id', 'parentPid', 'parent_pid')
        if (-not (Test-ProcessIdValue $childIdValue) -or -not (Test-ProcessIdValue $parentValue)) { return $false }
        $childIdNumber = 0
        $parentNumber = 0
        [void][int]::TryParse([string]$childIdValue, [ref]$childIdNumber)
        [void][int]::TryParse([string]$parentValue, [ref]$parentNumber)
        if ($childIdNumber -le 0) { return $false }
        if ($childIdNumber -eq $rootPid) { $rootSeen = $true }
        $parent = [string]$parentNumber
        if (-not $children.ContainsKey($parent)) { $children[$parent] = @() }
        $children[$parent] += $process
    }
    if (-not $rootSeen) { return $false }
    $stack = New-Object System.Collections.ArrayList
    [void]$stack.Add([string]$rootPid)
    $seen = @{}
    while ($stack.Count -gt 0) {
        $parent = [string]$stack[$stack.Count - 1]
        $stack.RemoveAt($stack.Count - 1)
        foreach($child in @($children[$parent])) {
            $childPid = [string](Get-ProcessValue $child @('ProcessId', 'process_id', 'pid'))
            if ($childPid -and -not $seen.ContainsKey($childPid)) {
                $seen[$childPid] = $true
                [void]$stack.Add($childPid)
            }
        }
    }
    if (-not (Test-CpuLimitWrappedArgv $Detail.argv)) { return $seen.Count -eq 0 }
    if ($seen.Count -ne 1) { return $false }
    $foregroundPidText = [string]$Detail.foreground.pid
    if (-not $seen.ContainsKey($foregroundPidText)) { return $false }
    $names = @()
    foreach ($pidKey in $seen.Keys) {
        foreach ($process in @($processes)) {
            if ([string](Get-ProcessValue $process @('ProcessId', 'process_id', 'pid')) -eq $pidKey) {
                $names += [IO.Path]::GetFileNameWithoutExtension([string](Get-ProcessValue $process @('Name', 'name'))).ToLowerInvariant()
            }
        }
    }
    $shellName = [IO.Path]::GetFileNameWithoutExtension([string]$Detail.foreground.name).ToLowerInvariant()
    return $names.Count -eq 1 -and $names[0] -eq $shellName
}

function Test-EmptyShellScreen([string]$Text) {
    # The last visible line must be an untouched shell prompt. Text after it may
    # be a human command draft and is never wiped.
    $lines = @($Text -split "`r?`n" | Where-Object { $_.Trim() })
    if ($lines.Count -eq 0) { return $false }
    $last = $lines[-1].TrimEnd()
    return $last -match '^PS\s+[^>]+>$'
}

function Test-EmptyShell($Detail) {
    if (-not (Test-EmptyShellProcess $Detail)) { return $false }
    $out = & $hostTools.hc read $Detail.address 2>&1 | Out-String
    if ($LASTEXITCODE -ne 0) { return $false }
    return Test-EmptyShellScreen $out
}

# A -Lead that already holds a worker role would be silently stripped of it; refuse first.
$leadDetail = $details[$lead]
if (-not $leadDetail) { throw "Lead $lead is not a live hc terminal." }
if ($leadDetail.labels.team -and $leadDetail.labels.team -ne $Team) {
    throw "$lead is labelled team=$($leadDetail.labels.team); refusing to pull a foreign terminal into team $Team."
}
if ($leadDetail.labels.team -eq $Team -and $leadDetail.labels.role -and $leadDetail.labels.role -ne $leadRole) {
    throw "$lead already holds role=$($leadDetail.labels.role) on team $Team; hand the seat over with Set-HerdrLead.ps1 first."
}
if ($Structure -eq 'v1') {
    $legacyProblems = @()
    $legacyCoordinators = @($details.Values | Where-Object {
        $_.labels.team -eq $Team -and $_.labels.role -eq 'astra' })
    if ($legacyCoordinators.Count -gt 0) {
        $legacy = $legacyCoordinators[0]
        $legacyProblems += "Legacy coordinator role astra is still live at $($legacy.address); this launcher does not auto-relabel or start a duplicate $coordinatorRole. Lead command: hc label $($legacy.address) team=$Team role=$coordinatorRole; then hx alias activate --team $Team."
    }
    $legacyFlying = @($details.Values | Where-Object {
        $_.labels.team -eq $Team -and $_.labels.role -eq 'opencode' })
    if ($legacyFlying.Count -gt 0) {
        $legacy = $legacyFlying[0]
        $legacyProblems += "Retired flying seat role opencode is still live at $($legacy.address); this launcher does not auto-close or relabel it. Lead command: herdr-app do terminal.kill --terminal $($legacy.address)."
    }
    if ($legacyProblems.Count -gt 0) { throw ($legacyProblems -join ' ') }
}

$live = @{}
$emptyShellRestartRoles = @{}
foreach ($role in $roles.Keys) {
    $name = "$Team-$role"
    $candidates = @($details.Values | Where-Object {
        $_.labels.team -eq $Team -and $_.labels.role -eq $role })
    if ($candidates.Count -gt 1) {
        throw "Conflicting live role $name at $(($candidates | ForEach-Object { $_.address }) -join ', '); correct it before retrying."
    }
    if ($candidates.Count -eq 1) {
        $detail = $candidates[0]
        $spec = $roles[$role]
        $address = $detail.address
        if (Test-ShellLeaf $detail) {
            if (-not (Test-EmptyShell $detail)) {
                throw "$address ($name) is a shell whose restored state, process tree, or prompt cannot be proven empty; leaving it untouched."
            }
            if (-not $DryRun) {
                $freshOut = & $hostTools.hc get $address --json | Out-String
                if ($LASTEXITCODE -ne 0) { throw "hc get $address failed during empty-shell proof." }
                $fresh = try { $freshOut | ConvertFrom-Json } catch { throw "Invalid terminal details for $address during empty-shell proof." }
                if (-not (Test-SameLabeledSeat $detail $fresh)) {
                    throw "$address ($name) changed while its empty shell was being proven; refusing to close it."
                }
                if (-not (Test-EmptyShell $fresh)) {
                    throw "$address ($name) changed while its empty shell was being proven; refusing to close it."
                }
            }
            Invoke-SharedCloseGate $address 'empty-shell' | Out-Null
            $details.Remove($address) | Out-Null
            $emptyShellRestartRoles[$role] = $true
            Write-Output "empty shell $address ($name) closed after process and prompt proof; $name will start again"
            continue
        }
        $sameCwd = $false
        try { $sameCwd = (Resolve-Path $detail.cwd).Path -eq $spec.Cwd } catch {}
        # status.app identifies the provider even when the terminal was opened by hand
        # and its argv is only the shell; a launcher-shaped argv is the fallback.
        $programOK = Test-SeatProvider $detail ([string]$spec.Provider)
        if (-not $sameCwd -or -not $programOK) {
            throw "Conflicting live terminal $address ($name); expected cwd $($spec.Cwd), team=$Team, role=$role and program $($spec.Provider). Correct it before retrying."
        }
        if ($spec.Pod -and $detail.labels.pod -and [string]$detail.labels.pod -ne [string]$spec.Pod) {
            throw "Conflicting live terminal $address ($name); expected pod=$($spec.Pod). Correct it before retrying."
        }
        if ($spec.Slot -and $detail.labels.slot -and [string]$detail.labels.slot -ne [string]$spec.Slot) {
            throw "Conflicting live terminal $address ($name); expected slot=$($spec.Slot). Correct it before retrying."
        }
        if ($spec.Builder -and $spec.Provider -eq 'devin') {
            $argv = @(Get-RealSeatArgv $detail.argv)
            $program = if ($argv.Count -gt 0) { [IO.Path]::GetFileNameWithoutExtension($argv[0]) } else { '' }
            $argvModel = Get-DevinArgvModel $argv
            if ($program -ne 'devin' -or $argvModel -cne $devinModel -or $argv -ccontains '--cloud') {
                throw "Conflicting live terminal $address ($name); expected a local Devin launch with exactly --model $devinModel. Correct it before retrying."
            }
        }
        $live[$role] = $address
    }
    # A terminal named like the role whose labels do not claim it: a foreign squatter
    # is a conflict; a teammate with a stale post-handover name only warns.
    foreach ($sq in @($details.Values | Where-Object {
            $_.name -eq $name -and -not ($_.labels.team -eq $Team -and $_.labels.role -eq $role) })) {
        if ($sq.labels.team -eq $Team) {
            Write-Warning "$($sq.address) is named $name but holds role=$($sq.labels.role); its raw name is stale."
        } else {
            throw "$($sq.address) is named $name but is not a $Team $role; correct the conflict before retrying."
        }
    }
}

# Two terminals with one role break every hx lookup on the team, so a second lead is refused.
foreach ($t in @($details.Values)) {
    if ($t.address -eq $lead -or $t.address -in $live.Values) { continue }
    if ($t.labels.team -eq $Team -and $t.labels.role -eq $leadRole) {
        throw "$($t.address) already holds role=$leadRole on team $Team. Hand the seat over with Set-HerdrLead.ps1 first."
    }
}

$v1CloudSessions = @{}
$v1LeadSpace = $null
if ($Structure -eq 'v1') {
    $registryPath = if ($env:HX_DEVIN_CLOUD_WORKERS) { $env:HX_DEVIN_CLOUD_WORKERS } else { Join-Path $env:USERPROFILE '.herdr-team\devin-cloud-workers.json' }
    if (-not (Test-Path -LiteralPath $registryPath -PathType Leaf)) { throw "Devin cloud worker registry is missing: $registryPath" }
    $registry = try { Get-Content -LiteralPath $registryPath -Raw | ConvertFrom-Json } catch { throw "Invalid Devin cloud worker registry: $registryPath" }
    if ($registry -isnot [pscustomobject] -or $registry.slots -isnot [array]) { throw "Invalid Devin cloud worker registry: $registryPath" }
    $slots = @{}
    $seenSessions = @{}
    foreach ($entry in $registry.slots) {
        if ($entry -isnot [pscustomobject] -or -not $entry.slot -or $entry.slot -isnot [string]) {
            throw 'Invalid Devin cloud worker registry: every slot needs a non-empty slot name.'
        }
        $slotName = [string]$entry.slot
        if ($slots.ContainsKey($slotName)) { throw "Invalid Devin cloud worker registry: duplicate slot $slotName." }
        $slots[$slotName] = $entry
    }
    foreach ($role in @('cloud1', 'cloud2')) {
        if (-not $roles.Contains($role)) { continue }
        $slotName = [string]$roles[$role].Slot
        if (-not $slots.ContainsKey($slotName)) { throw "cloud worker slot $slotName is not registered." }
        $entry = $slots[$slotName]
        if (([string]$entry.status) -ceq 'unavailable') { throw "cloud worker slot $slotName is unavailable; creator must replace its session." }
        if (([string]$entry.billing_mode) -ine 'free') { throw "cloud worker slot $slotName is not a Free session; refusing to resume a metered session." }
        $sessionId = [string]$entry.session_id
        if (-not $sessionId -or $sessionId.StartsWith('-') -or $sessionId -match '\s') { throw "cloud worker slot $slotName has no valid provisioned session id." }
        if ($seenSessions.ContainsKey($sessionId)) { throw "cloud worker slot $slotName shares its session id with another slot." }
        if ($entry.PSObject.Properties['model'] -and $entry.model) { $roles[$role].ExpectedModel = [string]$entry.model }
        $seenSessions[$sessionId] = $true
        $v1CloudSessions[$slotName] = $sessionId
    }
    $script:PlannedSessionSecrets = @($v1CloudSessions.Values)
    $v1LeadSpace = Get-SpaceOfTerminal $appState $lead
    if (-not $v1LeadSpace) { throw "Lead $lead is not shown in a herdr-app space." }
    $targetNames = @($v1Config.LeadsSpace, $v1Config.Pod1Space, $v1Config.Pod2Space)
    foreach ($targetName in $targetNames) {
        $found = @(Get-SpaceList $appState $targetName)
        if ($found.Count -gt 1) { throw "Conflicting herdr-app spaces named '$targetName'; correct them before retrying." }
    }
    $leadsFound = @(Get-SpaceList $appState $v1Config.LeadsSpace)
    if ($leadsFound.Count -eq 1) {
        if ($leadsFound[0].id -ne $v1LeadSpace.id) {
            throw "Lead $lead is in space '$([string]$v1LeadSpace.name)' but '$($v1Config.LeadsSpace)' already exists."
        }
    } elseif ([string]$v1LeadSpace.name -in @($v1Config.Pod1Space, $v1Config.Pod2Space)) {
        throw "Lead $lead sits in reserved space '$([string]$v1LeadSpace.name)'; cannot make it '$($v1Config.LeadsSpace)'."
    }
}

# The watcher is a service, not a worker: labels give it team identity for `hx say lead`,
# while kind=service keeps it out of agent routing and quota.
$museService = $null
$museCandidates = @($details.Values | Where-Object {
    $_.labels.team -eq $Team -and $_.labels.role -eq 'muse' -and $_.labels.service -eq 'muse' })
if ($museCandidates.Count -gt 1) {
    throw "Conflicting live Muse watchers at $(($museCandidates | ForEach-Object { $_.address }) -join ', '); correct them before retrying."
}
if ($museCandidates.Count -eq 1) { $museService = $museCandidates[0].address }
$partialMuse = @($details.Values | Where-Object {
    $_.labels.team -eq $Team -and ($_.labels.role -eq 'muse' -or $_.labels.service -eq 'muse') -and
        $_.address -ne $museService })
if ($partialMuse.Count -gt 0) {
    throw "Conflicting partial Muse watcher identity at $(($partialMuse | ForEach-Object { $_.address }) -join ', '); correct it before retrying."
}
$museStatus = Get-MuseWatcherStatus
$museLockHeld = $museStatus.watcher.held -eq $true

$launchNames = @{}
$takenNames = @{}
foreach ($detail in $details.Values) {
    if ($detail.name) { $takenNames[[string]$detail.name] = $true }
}
foreach ($role in $roles.Keys) {
    if ($live.ContainsKey($role)) { continue }
    $baseName = "$Team-$role"
    $name = $baseName
    for ($n = 2; $takenNames.ContainsKey($name); $n++) { $name = "$baseName-$n" }
    $takenNames[$name] = $true
    $launchNames[$role] = $name
}
$museLaunchName = "$Team-muse"
for ($n = 2; $takenNames.ContainsKey($museLaunchName); $n++) { $museLaunchName = "$Team-muse-$n" }

# Q-2403: an omitted -Structure with -Muse against a positively identified existing v1
# team is the /afk watcher top-up, never a flat relaunch of unwanted dev-codex/dev-devin.
# Topology comes only from team/role labels with provider confirmation; a bare name
# proves nothing. Mixed or ambiguous evidence and an unconfirmed lead fail closed
# before any mutation; explicit -Structure flat/v1 and cold launches are untouched.
$watcherOnly = $false
if (-not $PSBoundParameters.ContainsKey('Structure') -and $Muse) {
    $v1RoleProvider = @{ 'astra-deep' = 'codex'; sol1 = 'codex'; sol2 = 'codex'; cloud1 = 'devin'; cloud2 = 'devin' }
    $v1RoleProvider[$coordinatorRole] = 'codex'
    foreach ($builderRole in $v1Builders.Keys) { $v1RoleProvider[$builderRole] = $v1Builders[$builderRole].Kind }
    # Positive canonical ownership requires team + role labels with provider confirmation.
    # Anything v1-shaped short of that — a teamless role label, a mismatched provider, or
    # a bare v1 worker name — is an ambiguity hint: names may indicate ambiguity, never
    # prove ownership. Legitimately foreign teams are neither evidence nor hints.
    $v1Members = @()
    $v1Hints = @()
    foreach ($d in $details.Values) {
        $dRole = [string]$d.labels.role
        $dTeam = [string]$d.labels.team
        $roleIsV1Shape = $v1RoleProvider.ContainsKey($dRole)
        $positive = $dTeam -eq $Team -and $roleIsV1Shape -and (Get-ProviderKind $d) -eq $v1RoleProvider[$dRole]
        if ($positive) { $v1Members += $d; continue }
        $nameIsV1Shape = $false
        $leadNameIsStale = $false
        if ($d.name) {
            foreach ($v1ShapeRole in $v1RoleProvider.Keys) {
                if ($d.name -eq "$Team-$v1ShapeRole" -or $d.name -match "^$([regex]::Escape($Team))-$v1ShapeRole-\d+$") {
                    $nameIsV1Shape = $true
                    if ($d.address -eq $lead -and $dTeam -eq $Team -and $dRole -eq $leadRole -and (Get-ProviderKind $d) -eq $v1RoleProvider[$v1ShapeRole]) { $leadNameIsStale = $true }
                    break
                }
            }
        }
        if ($dTeam -and $dTeam -ne $Team -and -not $nameIsV1Shape) { continue }
        if (($dTeam -eq $Team -or -not $dTeam) -and $roleIsV1Shape) { $v1Hints += $d; continue }
        if ($nameIsV1Shape -and -not $leadNameIsStale) { $v1Hints += $d }
    }
    if ($v1Hints.Count -gt 0) {
        throw "Incomplete or conflicting v1 worker evidence at $(($v1Hints | ForEach-Object { $_.address }) -join ', '); this is ambiguous, not a cold launch - correct the identity or use explicit -Structure before any mutation."
    }
    if ($v1Members.Count -gt 0) {
        $flatMembers = @($details.Values | Where-Object {
            $_.labels.team -eq $Team -and @('codex', 'devin') -contains [string]$_.labels.role })
        if ($flatMembers.Count -gt 0) {
            throw "Mixed flat/v1 worker topology at $(($flatMembers | ForEach-Object { $_.address }) -join ', '); explicit -Structure is required before any mutation."
        }
        $seenV1Roles = @{}
        foreach ($v1Member in $v1Members) {
            $v1MemberRole = [string]$v1Member.labels.role
            if ($seenV1Roles.ContainsKey($v1MemberRole)) {
                throw "Ambiguous v1 topology: duplicate live role $v1MemberRole at $($seenV1Roles[$v1MemberRole]) and $($v1Member.address); correct it before retrying."
            }
            $seenV1Roles[$v1MemberRole] = [string]$v1Member.address
        }
        if (-not ($leadDetail.labels.team -eq $Team -and $leadDetail.labels.role -eq $leadRole)) {
            throw "Existing v1 workers are live but lead $lead is not a confirmed $Team $leadRole; refusing watcher-only launch with bad lead identity."
        }
        $watcherOnly = $true
    }
}

if ($Structure -eq 'flat' -and -not $watcherOnly -and $devinInPlan -and -not $live.ContainsKey('devin')) {
    Assert-DevinModelFree -Policy $policy -Model $devinModel
}
if ($Structure -eq 'v1' -and -not $watcherOnly -and $v1DevinBuilderRoles.Count -gt 0) {
    $configuredLocalDevin = @($v1DevinBuilderRoles | Where-Object { $roles.Contains($_) })
    if ($configuredLocalDevin.Count -gt 0) { Assert-DevinModelFree -Policy $policy -Model $devinModel }
}

$leadIdentityCorrect = $leadDetail.labels.team -eq $Team -and $leadDetail.labels.role -eq $leadRole
if (-not $watcherOnly -and -not $leadIdentityCorrect) {
    Invoke-Planned @('hc', 'label', $lead, "team=$Team", "role=$leadRole") | Out-Null
}

# Exactly one Muse watcher starts after the lead identity exists. It deliberately has no
# --outlive-parent: hc ends this child when the lead terminal ends.
if ($museService) {
    Write-Output "muse watcher already live $museService"
} elseif (-not $Muse) {
    # Creator, 14 Dec: Muse is for reaching the phone while away; /afk starts the watcher with -Muse.
    Write-Output 'muse watcher off (rerun with -Muse when the creator goes away)'
} elseif ($museLockHeld) {
    $lockPid = if ($museStatus.watcher.pid) { $museStatus.watcher.pid } else { 'unknown' }
    Write-Output "muse watcher lock held outside this team (pid $lockPid). Muse mail handoff is off until that watcher stops."
    foreach ($task in $museStatus.legacy_tasks) {
        Write-Output "muse legacy logon task $($task.name) at $($task.path). Remove it with: $($task.remove_command)"
    }
} elseif ($museStatus.config_ok -ne $true -or $museStatus.credentials -ne 'set') {
    $reasons = @(
        if ($museStatus.config_ok -ne $true) { 'config missing or invalid' }
        if ($museStatus.credentials -ne 'set') { 'credentials missing' }
    )
    Write-Output "muse watcher skipped: $($reasons -join ', ')"
} else {
    # Python is the terminal root process, not a shell wrapper that could orphan the watcher.
    $musePython = Resolve-MusePython
    $hxRuntime = Resolve-HxRuntime
    $bootstrap = "import sys; sys.path.insert(0, sys.argv[1]); from hx.__main__ import main; raise SystemExit(main(['muse','watch']))"
    $cpuLaunch = Get-CpuLimitedStart $museLaunchName @($musePython, '-I', '-B', '-c', $bootstrap, $hxRuntime)
    $runArgv = @('hc', 'run', '--bg', '--parent', $lead, '--name', $museLaunchName, '--cwd', $Project,
        '--label', "team=$Team", '--label', 'role=muse', '--label', 'service=muse', '--json', '--') + $cpuLaunch.Argv
    $out = Invoke-Planned $runArgv
    $museService = if ($DryRun) { 't-new-muse' } else { ($out | Out-String | ConvertFrom-Json).address }
    if (-not $museService) { throw "hc run returned no address for $museLaunchName." }
    if (-not $DryRun) { Write-Output "muse watcher $museService started with parent $lead" }
    Write-CpuLimitStartOutcome $museLaunchName $cpuLaunch.Record
}

if ($watcherOnly) { return }

if ($Structure -eq 'v1') {
    $v1SpaceIds = @{}
    foreach ($targetName in @($v1Config.LeadsSpace, $v1Config.Pod1Space, $v1Config.Pod2Space)) {
        $found = @(Get-SpaceList $appState $targetName)
        if ($found.Count -eq 1) { $v1SpaceIds[$targetName] = [string]$found[0].id }
    }
    if (-not $v1SpaceIds.ContainsKey($v1Config.LeadsSpace)) {
        Invoke-Planned @('herdr-app', 'do', 'space.rename', '--id', [string]$v1LeadSpace.id, '--name', $v1Config.LeadsSpace) | Out-Null
        $v1SpaceIds[$v1Config.LeadsSpace] = [string]$v1LeadSpace.id
        Write-Output "renamed space $($v1LeadSpace.id) to $($v1Config.LeadsSpace)"
    }
    $v1SpaceShells = @{}
    $v1PendingCloud = @{}
    foreach ($role in $roles.Keys) {
        $spec = $roles[$role]
        $name = "$Team-$role"
        if ($spec.Cloud) {
            if ($live.ContainsKey($role)) {
                $address = $live[$role]
                $v1PendingCloud[$role] = @{ Slot = $spec.Slot; Reservation = $null }
                Write-Output "already live $address"
                continue
            }
            $reservation = 'dry-run-reservation'
            if ($DryRun) {
                Invoke-Planned @('hx', 'cloud', 'worker', 'reserve', $spec.Slot, '--role', $role, '--json') | Out-Null
            } else {
                $out = Invoke-Planned @('hx', 'cloud', 'worker', 'reserve', $spec.Slot, '--role', $role, '--json')
                $reservation = $null
                try { $reservation = ($out | Out-String | ConvertFrom-Json).reservation } catch {}
                if (-not $reservation -or $reservation -isnot [string]) { throw "hx cloud worker reserve returned no reservation for slot $($spec.Slot)." }
            }
            $parentAddress = $live[$spec.Parent]
            if (-not $parentAddress) { throw "Cannot start $role without live parent $($spec.Parent)." }
            $freshRegistry = try { Get-Content -LiteralPath $registryPath -Raw | ConvertFrom-Json } catch { throw "Invalid Devin cloud worker registry after reserve: $registryPath" }
            if ($freshRegistry -isnot [pscustomobject] -or $freshRegistry.slots -isnot [array]) { throw "Invalid Devin cloud worker registry after reserve: $registryPath" }
            $freshSlot = @($freshRegistry.slots | Where-Object { [string]$_.slot -ceq [string]$spec.Slot })
            if ($freshSlot.Count -ne 1) { throw "cloud worker slot $($spec.Slot) is no longer registered after reserve." }
            if (([string]$freshSlot[0].billing_mode) -ine 'free') { throw "cloud worker slot $($spec.Slot) is not a Free session after reserve." }
            $sessionId = [string]$freshSlot[0].session_id
            if (-not $sessionId -or $sessionId.StartsWith('-') -or $sessionId -match '\s') { throw "cloud worker slot $($spec.Slot) has no valid provisioned session id after reserve." }
            $script:PlannedSessionSecrets += $sessionId
            $cpuLaunch = Get-CpuLimitedStart $name @('devin', '--cloud', '-r', $sessionId)
            $runArgv = @('hc', 'run', '--bg', '--outlive-parent', '--parent', $parentAddress, '--name', $name, '--cwd', $spec.Cwd,
                '--label', "team=$Team", '--label', "role=$role", '--label', "pod=$($spec.Pod)", '--label', "slot=$($spec.Slot)",
                '--json', '--') + $cpuLaunch.Argv
            $out = Invoke-Planned $runArgv -RedactSession
            $live[$role] = if ($DryRun) { "t-new-$role" } else { ($out | Out-String | ConvertFrom-Json).address }
            if (-not $live[$role]) { throw "hc run returned no address for $name." }
            if (-not $DryRun) { Write-Output "started $($live[$role])" }
            Write-CpuLimitStartOutcome $name $cpuLaunch.Record
            $v1PendingCloud[$role] = @{ Slot = $spec.Slot; Reservation = $reservation }
            continue
        }
        if ($spec.RootSpace) {
            $spaceName = $spec.Space
            if (-not $v1SpaceIds.ContainsKey($spaceName) -or -not $v1SpaceIds[$spaceName]) {
                $out = Invoke-Planned @('herdr-app', 'do', 'space.new', '--name', $spaceName, '--folder', $spec.Cwd, '--tab', '1', '--focus', 'false')
                $spaceId = "sp-new-$role"
                $shellTerminal = "t-new-shell-$role"
                if (-not $DryRun) {
                    $created = $null
                    try { $created = $out | Out-String | ConvertFrom-Json } catch {}
                    if ($created -isnot [pscustomobject] -or -not $created.space -or -not $created.terminal) {
                        throw "herdr-app space.new returned no space and terminal for $spaceName."
                    }
                    $spaceId = [string]$created.space
                    $shellTerminal = [string]$created.terminal
                }
                $setupId = $shellTerminal
                if ($created -and $created.PSObject.Properties['setup_id'] -and $created.setup_id) { $setupId = [string]$created.setup_id }
                elseif ($created -and $created.PSObject.Properties['id'] -and $created.id) { $setupId = [string]$created.id }
                Invoke-Planned @('hc', 'label', $shellTerminal, 'purpose=setup', "setup_id=$setupId") | Out-Null
                $v1SpaceIds[$spaceName] = $spaceId
                $v1SpaceShells[$spaceName] = $shellTerminal
                Write-Output "created space $spaceName"
            }
        }
        if ($live.ContainsKey($role)) {
            Write-Output "already live $($live[$role])"
            continue
        }
        if ($script:MissingAutoCompactLimitRoles.ContainsKey($role)) {
            Write-Output "no auto-compact limit line for $role; starting with the Codex default"
        }
        if ($spec.Builder -and $spec.Provider -eq 'devin') {
            Invoke-Planned @('hx', 'devin-rules', 'init', $name) | Out-Null
        }
        $runArgv = @('hc', 'run', '--bg', '--outlive-parent')
        if ($spec.Parent -and -not $spec.Cloud) {
            $parentAddress = $live[$spec.Parent]
            if (-not $parentAddress) { throw "Cannot start $role without live parent $($spec.Parent)." }
            $runArgv += @('--parent', $parentAddress)
        }
        $runArgv += @('--name', $name, '--cwd', $spec.Cwd,
            '--label', "team=$Team", '--label', "role=$role")
        if ($spec.Pod) { $runArgv += @('--label', "pod=$($spec.Pod)") }
        $cpuLaunch = Get-CpuLimitedStart $name @($spec.Argv)
        $runArgv += @('--json', '--') + $cpuLaunch.Argv
        $out = Invoke-Planned $runArgv
        $live[$role] = if ($DryRun) { "t-new-$role" } else { ($out | Out-String | ConvertFrom-Json).address }
        if (-not $live[$role]) { throw "hc run returned no address for $name." }
        if (-not $DryRun) { Write-Output "started $($live[$role])" }
        Write-CpuLimitStartOutcome $name $cpuLaunch.Record
    }

    $coordinatorTerminal = $live[$coordinatorRole]
    if ($coordinatorTerminal -in $panes) {
        Write-Output "$coordinatorRole $coordinatorTerminal already has a pane"
    } else {
        Wait-AppPane $lead
        Invoke-Planned @('herdr-app', 'do', 'pane.focus', '--terminal', $lead) | Out-Null
        Place-AppTerminal $coordinatorTerminal 'right'
        Wait-AppPane $coordinatorTerminal
        Write-Output "$coordinatorRole $coordinatorTerminal placed in right"
    }

    if ($roles.Contains('astra-deep')) {
        $deepTerminal = $live['astra-deep']
        if ($deepTerminal -in $panes) {
            Write-Output "astra-deep $deepTerminal already has a pane"
        } else {
            Wait-AppPane $coordinatorTerminal
            Invoke-Planned @('herdr-app', 'do', 'pane.focus', '--terminal', $coordinatorTerminal) | Out-Null
            Place-AppTerminal $deepTerminal 'right'
            Wait-AppPane $deepTerminal
            Write-Output "astra-deep $deepTerminal placed in right"
        }
    }

    $podSpaces = @(
        @{ Name = $v1Config.Pod1Space; Root = 'sol1'; Cloud = 'cloud1'; Builders = @($v1Builders.Keys | Where-Object { $v1Builders[$_].Pod -eq '1' -and $roles.Contains($_) }) },
        @{ Name = $v1Config.Pod2Space; Root = 'sol2'; Cloud = 'cloud2'; Builders = @($v1Builders.Keys | Where-Object { $v1Builders[$_].Pod -eq '2' -and $roles.Contains($_) }) }
    )
    foreach ($pod in $podSpaces) {
        $rootTerminal = $live[$pod.Root]
        $cloudTerminal = $live[$pod.Cloud]
        $shell = if ($v1SpaceShells.ContainsKey($pod.Name)) { $v1SpaceShells[$pod.Name] } else { $null }
        if ($shell) {
            if ($rootTerminal -in $panes) {
                Write-Output "$($pod.Root) $rootTerminal already has a pane"
            } else {
                Wait-AppPane $shell
                Invoke-Planned @('herdr-app', 'do', 'pane.focus', '--terminal', $shell) | Out-Null
                Place-AppTerminal $rootTerminal 'right'
                Wait-AppPane $rootTerminal
                Write-Output "$($pod.Root) $rootTerminal placed in right"
            }
            if ($cloudTerminal -in $panes) {
                Write-Output "$($pod.Cloud) $cloudTerminal already has a pane"
            } else {
                Wait-AppPane $rootTerminal
                Invoke-Planned @('herdr-app', 'do', 'pane.focus', '--terminal', $rootTerminal) | Out-Null
                Place-AppTerminal $cloudTerminal 'right'
                Wait-AppPane $cloudTerminal
                Write-Output "$($pod.Cloud) $cloudTerminal placed in right"
            }
            Invoke-SharedCloseGate $shell 'setup' | Out-Null
            Write-Output "closed setup terminal $shell"
        } else {
            if ($rootTerminal -in $panes) {
                Write-Output "$($pod.Root) $rootTerminal already has a pane"
            } else {
                $found = @(Get-SpaceList $appState $pod.Name)
                $anchors = @()
                if ($found.Count -eq 1) { $anchors = @(Get-TerminalsInSpace $found[0]) }
                if ($anchors.Count -lt 1) { throw "Space '$($pod.Name)' has no pane to restore $($pod.Root)." }
                $anchor = $anchors[0]
                Wait-AppPane $anchor
                Invoke-Planned @('herdr-app', 'do', 'pane.focus', '--terminal', $anchor) | Out-Null
                Place-AppTerminal $rootTerminal 'right'
                Wait-AppPane $rootTerminal
                Write-Output "$($pod.Root) $rootTerminal placed in right"
            }
            if ($cloudTerminal -in $panes) {
                Write-Output "$($pod.Cloud) $cloudTerminal already has a pane"
            } else {
                Wait-AppPane $rootTerminal
                Invoke-Planned @('herdr-app', 'do', 'pane.focus', '--terminal', $rootTerminal) | Out-Null
                Place-AppTerminal $cloudTerminal 'right'
                Wait-AppPane $cloudTerminal
                Write-Output "$($pod.Cloud) $cloudTerminal placed in right"
            }
        }
        foreach ($builderRole in @($pod.Builders)) {
            if (-not $live.ContainsKey($builderRole)) { continue }
            $builderTerminal = $live[$builderRole]
            if ($builderTerminal -in $panes) {
                Write-Output "$builderRole $builderTerminal already has a pane"
                continue
            }
            $builderAnchor = $rootTerminal
            if ($roles[$builderRole].Provider -eq 'opencode' -and $cloudTerminal) { $builderAnchor = $cloudTerminal }
            $builderPlace = Get-BuilderPlace $builderAnchor
            Wait-AppPane $builderAnchor
            Invoke-Planned @('herdr-app', 'do', 'pane.focus', '--terminal', $builderAnchor) | Out-Null
            Place-AppTerminal $builderTerminal $builderPlace
            Wait-AppPane $builderTerminal
            Write-Output "$builderRole $builderTerminal placed in $builderPlace"
        }
    }

    $attachErrors = @()
    foreach ($pod in $podSpaces) {
        $pending = $v1PendingCloud[$pod.Cloud]
        $terminal = $live[$pod.Cloud]
        Wait-AppPane $terminal
        $attachArgv = @('hx', 'cloud', 'worker', 'attach', $pending.Slot, '--terminal', $terminal, '--json')
        try {
            if ($pending.Reservation) {
                Invoke-Planned @('hc', 'wait', $terminal, '--timeout', '10', '--json') | Out-Null
                $attachArgv += @('--reservation', $pending.Reservation)
            }
            Invoke-Planned $attachArgv | Out-Null
        } catch {
            $attachErrors += "cloud attachment for $($pending.Slot) failed: $_"
        }
    }
    if ($attachErrors.Count) { throw ($attachErrors -join [Environment]::NewLine) }

    $modelExitCode = Write-ModelOutcomeSummary $roles $live $Team
    Complete-Launcher $modelExitCode
    return
}

foreach ($role in $roles.Keys) {
    if ($live.ContainsKey($role)) {
        Write-Output "already live $($live[$role])"
        continue
    }
    $name = $launchNames[$role]
    if ($role -eq 'devin') {
        Invoke-Planned @('hx', 'devin-rules', 'init', $name) | Out-Null
    }
    $spec = $roles[$role]
    $cpuLaunch = Get-CpuLimitedStart $name @($spec.Argv)
    $runArgv = @('hc', 'run', '--bg', '--outlive-parent', '--name', $name, '--cwd', $spec.Cwd,
        '--label', "team=$Team", '--label', "role=$role", '--json', '--') + $cpuLaunch.Argv
    $out = Invoke-Planned $runArgv
    $live[$role] = if ($DryRun) { "t-new-$role" } else { ($out | Out-String | ConvertFrom-Json).address }
    if (-not $live[$role]) { throw "hc run returned no address for $name." }
    if (-not $DryRun) { Write-Output "started $($live[$role])" }
    Write-CpuLimitStartOutcome $name $cpuLaunch.Record
}

foreach ($role in $roles.Keys) {
    $terminal = $live[$role]
    if (-not $DryRun) { $panes = @(Get-AppPanes) }
    if ($terminal -in $panes) {
        Write-Output "$role $terminal already has a pane"
        continue
    }
    # OpenCode segfaults at a small pane size (Bun, measured at 37x16 on 9 Nov); a tab
    # is the proven large surface, so it never gets a grid slot.
    $leadProvider = Get-ProviderKind $leadDetail
    $place = if ($role -eq 'opencode' -or -not $leadProvider -or $leadProvider -eq 'opencode') {
        'tab'
    } elseif ($role -eq 'codex') { 'right' } else { 'down' }
    if ($place -ne 'tab') {
        Wait-AppPane $lead
        Invoke-Planned @('herdr-app', 'do', 'pane.focus', '--terminal', $lead) | Out-Null
    }
    # A terminal hc just started can take a moment before herdr-app sees it running.
    $deadline = [DateTime]::UtcNow.AddSeconds(15)
    while ($true) {
        try { Invoke-Planned @('herdr-app', 'do', 'terminal.keep', '--terminal', $terminal, '--place', $place) | Out-Null; break }
        catch {
            if ("$_" -notmatch 'no running terminal' -or [DateTime]::UtcNow -gt $deadline) { throw }
            Start-Sleep -Milliseconds 500
        }
    }
    Wait-AppPane $terminal
    Write-Output "$role $terminal placed in $place"
}

$modelExitCode = Write-ModelOutcomeSummary $roles $live $Team
Complete-Launcher $modelExitCode
