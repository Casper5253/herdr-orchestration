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
param(
    [Parameter(Mandatory)][string]$Project,
    [ValidateSet('dev')][string]$Team = 'dev',
    [ValidateSet('flat', 'v1')][string]$Structure = 'flat',
    [string]$Pod1Project,
    [string]$DevinCwd,
    [string]$Lead,
    [string[]]$Reset,
    [switch]$Muse,
    [switch]$DeepAstra,
    [ValidateSet('medium','high','xhigh')][string]$DeepAstraEffort = 'high',
    [switch]$DryRun
)

$ErrorActionPreference = 'Stop'
$resetMode = $PSBoundParameters.ContainsKey('Reset')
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
    CoordinatorModel = 'gpt-6.3-astra'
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
        $merged = @(& $hostTools[$Argv[0]] @rest 2>&1)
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
    $leanFlags = '-c mcp_servers.codedb.enabled=false -c mcp_servers.davinci_resolve.enabled=false -c plugins.computer-use@openai-bundled.enabled=false -c plugins.unified-computer-use@openai-bundled.enabled=false'
    $coordinatorCommand = "`$env:PATH='$codexBin;'+`$env:PATH; codex --no-daemon -p trusted-dev -m $($v1Config.CoordinatorModel) -c model_reasoning_effort=$($v1Config.CoordinatorEffort) $leanFlags"
    $deepAstraCommand = "`$env:PATH='$codexBin;'+`$env:PATH; codex --no-daemon -p trusted-dev -m $($v1Config.DeepAstraModel) -c model_reasoning_effort=$($v1Config.DeepAstraEffort) $leanFlags"
    $solCommand = "`$env:PATH='$codexBin;'+`$env:PATH; codex --no-daemon -p trusted-dev -m $($v1Config.SolModel) $leanFlags"
    $roles = [ordered]@{}
    $roles[$coordinatorRole] = @{
        Cwd = $Project
        Argv = @('powershell', '-NoLogo', '-NoExit', '-Command', $coordinatorCommand)
        Provider = 'codex'; Pod = $null; Slot = $null; Space = $v1Config.LeadsSpace; RootSpace = $false; Cloud = $false
    }
    $roles['sol1'] = @{
        Cwd = $Pod1Project
        Argv = @('powershell', '-NoLogo', '-NoExit', '-Command', $solCommand)
        Provider = 'codex'; Pod = '1'; Slot = $null; Space = $v1Config.Pod1Space; RootSpace = $true; Cloud = $false
    }
    $roles['cloud1'] = @{
        Cwd = $Pod1Project; Argv = $null
        Provider = 'devin'; Pod = '1'; Slot = $v1Config.Cloud1Slot; Space = $v1Config.Pod1Space; RootSpace = $false; Cloud = $true; Parent = 'sol1'
    }
    $roles['sol2'] = @{
        Cwd = $Project
        Argv = @('powershell', '-NoLogo', '-NoExit', '-Command', $solCommand)
        Provider = 'codex'; Pod = '2'; Slot = $null; Space = $v1Config.Pod2Space; RootSpace = $true; Cloud = $false
    }
    $roles['cloud2'] = @{
        Cwd = $Project; Argv = $null
        Provider = 'devin'; Pod = '2'; Slot = $v1Config.Cloud2Slot; Space = $v1Config.Pod2Space; RootSpace = $false; Cloud = $true; Parent = 'sol2'
    }
    if ($DeepAstra) {
        $roles['astra-deep'] = @{
            Cwd = $Project
            Argv = @('powershell', '-NoLogo', '-NoExit', '-Command', $deepAstraCommand)
            Provider = 'codex'; Pod = $null; Slot = $null; Space = $v1Config.LeadsSpace; RootSpace = $false; Cloud = $false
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
        $roles[$builderRole] = @{
            Cwd = $builderCwd; Argv = $builderArgv; Provider = $builder.Kind; Pod = $builder.Pod
            Slot = $null; Space = $builder.Space; RootSpace = $false; Cloud = $false
            Parent = $builder.Parent; Builder = $true; State = $builderState
        }
    }
} else {
    $roles = [ordered]@{
        codex = @{
            Cwd = $Project
            Argv = @('powershell', '-NoLogo', '-NoExit', '-Command',
                "`$env:PATH='$codexBin;'+`$env:PATH; codex --no-daemon -p trusted-dev")
            Provider = 'codex'; Pod = $null; Slot = $null; Cloud = $false
        }
        devin = @{
            Cwd = $DevinCwd
            Argv = @('devin', '--model', $devinModel, '--config', (Join-Path $devinState 'config.json'),
                '--permission-mode', 'dangerous', '--export', (Join-Path $devinState 'transcript.json'))
            Provider = 'devin'; Pod = $null; Slot = $null; Cloud = $false
        }
        opencode = @{
            Cwd = $Project
            Argv = @('powershell', '-NoLogo', '-NoExit', '-Command',
                "`$env:OPENCODE_CONFIG='$opencodeConfig'; opencode -m $opencodeModel")
            Provider = 'opencode'; Pod = $null; Slot = $null; Cloud = $false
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
        $sameCwd = $false
        try { $sameCwd = (Resolve-Path $detail.cwd).Path -eq $spec.Cwd } catch {}
        # status.app identifies the provider even when the terminal was opened by hand
        # and its argv is only the shell; a launcher-shaped argv is the fallback.
        $provider = Get-ProviderKind $detail
        $programOK = $provider -eq $spec.Provider
        if (-not $programOK -and $null -eq $detail.status) {
            $argv = @($detail.argv)
            if ($spec.Provider -eq 'devin') {
                $programOK = $argv.Count -gt 0 -and [IO.Path]::GetFileNameWithoutExtension($argv[0]) -eq 'devin'
            } elseif ($argv.Count -ge 3 -and [IO.Path]::GetFileNameWithoutExtension($argv[0]) -in @('powershell', 'pwsh')) {
                $commandIndex = [array]::IndexOf($argv, '-Command')
                $programOK = $commandIndex -ge 0 -and $commandIndex + 1 -lt $argv.Count -and
                    $argv[$commandIndex + 1] -match "(?:^|;)\s*$($spec.Provider)(?:\s|$)"
            }
        }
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
            $argv = @($detail.argv | ForEach-Object { [string]$_ })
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

if ($resetMode) {
    $script:resetWaitMs = if ($env:HERDR_TEAM_RESET_TIMEOUT_MS) {
        [int]$env:HERDR_TEAM_RESET_TIMEOUT_MS
    } else {
        15000
    }
    $script:resetOrder = @()
    $script:resetInfo = @{}
    $script:resetOpening = @{}
    function Get-SeatFree([string]$Role) {
        $previous = $ErrorActionPreference
        try {
            $ErrorActionPreference = 'Continue'
            $raw = & $hostTools.hx 'seat-free' $Role '--json' 2>$null | Out-String
            $code = $LASTEXITCODE
        } catch {
            return [pscustomobject]@{
                Free = $false
                Reason = 'cannot read seat'
                Address = ''
                Pid = ''
                Session = ''
                Status = ''
            }
        } finally {
            $ErrorActionPreference = $previous
        }
        try {
            $data = $raw | ConvertFrom-Json
        } catch {
            $data = $null
        }
        if ($data -isnot [pscustomobject]) {
            return [pscustomobject]@{
                Free = $false
                Reason = 'cannot read seat'
                Address = ''
                Pid = ''
                Session = ''
                Status = ''
            }
        }
        $session = if ($null -ne $data.session) { [string]$data.session } else { '' }
        $reason = if ($data.reason) { [string]$data.reason } else { if ($code -eq 0) { '' } else { 'seat not free' } }
        $address = if ($data.address) { [string]$data.address } else { '' }
        $seatPid = if ($null -ne $data.pid) { [string]$data.pid } else { '' }
        $status = if ($data.status) { [string]$data.status } else { '' }
        return [pscustomobject]@{
            Free = ($code -eq 0 -and $data.free -eq $true)
            Reason = $reason
            Address = $address
            Pid = $seatPid
            Session = $session
            Status = $status
        }
    }
    function Wait-ResetClosed([string]$Address) {
        $deadline = [DateTime]::UtcNow.AddMilliseconds($script:resetWaitMs)
        while ([DateTime]::UtcNow -lt $deadline) {
            try {
                $out = & $hostTools.hc ls --json 2>&1 | Out-String
                if ($LASTEXITCODE -eq 0) {
                    $listing = $out | ConvertFrom-Json
                    $found = @($listing.terminals | Where-Object { $_.address -eq $Address })
                    if ($found.Count -eq 0 -or [string]$found[0].state -eq 'finished') {
                        return $true
                    }
                }
            } catch {}
            Start-Sleep -Milliseconds 100
        }
        return $false
    }
    function Wait-ResetProof([string]$Role, [string]$Address, $Info) {
        $deadline = [DateTime]::UtcNow.AddMilliseconds($script:resetWaitMs)
        $last = 'new window not ready'
        while ([DateTime]::UtcNow -lt $deadline) {
            $check = Get-SeatFree $Role
            if ($check.Free -and $check.Address -ceq $Address -and
                    $check.Pid -and ($Info.OldPid -eq '' -or $check.Pid -cne $Info.OldPid)) {
                return @{
                    Ok = $true
                    Pid = $check.Pid
                    Session = $check.Session
                    Status = $check.Status
                }
            }
            if (-not $check.Free) {
                $last = if ($check.Reason) { $check.Reason } else { 'seat not free' }
            } elseif ($check.Address -cne $Address) {
                $last = 'new address differs'
            } elseif (-not $check.Pid) {
                $last = 'new process not observed'
            } else {
                $last = 'new process matches old'
            }
            Start-Sleep -Milliseconds 100
        }
        return @{
            Ok = $false
            Reason = $last
        }
    }
    function New-ResetInfo([string]$Status, [string]$Reason, [string]$Name) {
        return [pscustomobject]@{
            Status = $Status
            Reason = $Reason
            Name = $Name
            OldAddress = $null
            OldPid = $null
            OldSession = $null
            NewAddress = $null
            NewPid = $null
            NewSession = $null
            NewStatus = $null
        }
    }
    function Complete-ResetOutcomes {
        foreach ($role in $script:resetOrder) {
            $info = $script:resetInfo[$role]
            if ($info.Status -ne 'opening') { continue }
            $addr = $live[$role]
            if (-not $addr) {
                $info.Status = 'missing'
                $info.Reason = 'seat missing after launch'
                continue
            }
            $proof = Wait-ResetProof $role $addr $info
            if (-not $proof.Ok) {
                $info.Status = 'missing'
                $info.Reason = $proof.Reason
                continue
            }
            $info.Status = 'reset'
            $info.NewAddress = $addr
            $info.NewPid = $proof.Pid
            $info.NewSession = $proof.Session
            $info.NewStatus = $proof.Status
        }
        foreach ($role in $script:resetOrder) {
            $info = $script:resetInfo[$role]
            switch ($info.Status) {
                'refused' { Write-Output "refused $role ($($info.Reason))" }
                'unclear' {
                    $repair = "hc kill $($info.OldAddress), then rerun this launcher with -Reset $role"
                    Write-Output "unclear $role ($($info.Reason); repair: $repair)"
                }
                'missing' { Write-Output "missing $role ($($info.Reason))" }
                'dry-run' { Write-Output "reset $role old=$($info.OldAddress) (dry-run)" }
                'reset' {
                    $old = if ($info.OldAddress) { $info.OldAddress } else { 'none' }
                    $session = if ($info.NewSession) { $info.NewSession } else { 'pending' }
                    $line = "reset $role new=$($info.NewAddress) pid=$($info.NewPid) session=$session"
                    $line += " composer=empty status=$($info.NewStatus) lease=none old=$old"
                    Write-Output $line
                }
                default { Write-Output "missing $role (not attempted)" }
            }
        }
    }
    $tokens = @($Reset | ForEach-Object { $_ -split ',' } | ForEach-Object { $_.Trim() } | Where-Object { $_ })
    if ($tokens.Count -eq 0) { throw '-Reset needs one or more worker roles, or all.' }
    $wanted = if ($tokens -contains 'all') { @($roles.Keys) } else { $tokens }
    foreach ($token in $wanted) {
        $role = $token
        if ($role.StartsWith("$Team-")) { $role = $role.Substring($Team.Length + 1) }
        if ($role -eq 'muse') {
            if (-not $script:resetInfo.ContainsKey('muse')) {
                $script:resetOrder += 'muse'
                $script:resetInfo['muse'] = New-ResetInfo 'refused' 'muse is never reset' "$Team-muse"
            }
            continue
        }
        if ($role -eq 'lead' -or $role -eq $leadRole) {
            if (-not $script:resetInfo.ContainsKey($role)) {
                $script:resetOrder += $role
                $script:resetInfo[$role] = New-ResetInfo 'refused' 'lead is never reset' "$Team-$role"
            }
            continue
        }
        if (-not $roles.Contains($role)) { throw "Unknown worker role '$token' for -Reset." }
        if ($script:resetInfo.ContainsKey($role)) { continue }
        $script:resetOrder += $role
        $script:resetInfo[$role] = New-ResetInfo 'pending' $null "$Team-$role"
    }
    foreach ($role in $script:resetOrder) {
        $info = $script:resetInfo[$role]
        if ($info.Status -eq 'refused') { continue }
        if (-not $live.ContainsKey($role)) {
            $info.Status = 'opening'
            $script:resetOpening[$role] = $true
            continue
        }
        $check = Get-SeatFree $role
        if (-not $check.Free) {
            $info.Status = 'refused'
            $info.Reason = $check.Reason
            continue
        }
        $info.OldAddress = $check.Address
        $info.OldPid = $check.Pid
        $info.OldSession = $check.Session
        if ($DryRun) {
            Invoke-Planned @('hc', 'kill', $check.Address) | Out-Null
            $info.Status = 'dry-run'
            $live.Remove($role)
            $details.Remove($check.Address)
        }
    }
    if (-not $DryRun) {
        foreach ($role in $script:resetOrder) {
            $info = $script:resetInfo[$role]
            if ($info.Status -ne 'pending') { continue }
            $second = Get-SeatFree $role
            if (-not $second.Free) {
                $info.Status = 'refused'
                $info.Reason = $second.Reason
                continue
            }
            if ($second.Address -cne $info.OldAddress -or
                    $second.Pid -cne $info.OldPid -or
                    $second.Session -cne $info.OldSession) {
                $info.Status = 'refused'
                $info.Reason = 'seat changed'
                continue
            }
            try {
                Invoke-Planned @('hc', 'kill', $info.OldAddress) | Out-Null
            } catch {
                $info.Status = 'unclear'
                $info.Reason = 'kill failed'
                continue
            }
            if (-not (Wait-ResetClosed $info.OldAddress)) {
                $info.Status = 'unclear'
                $info.Reason = 'window did not close'
                continue
            }
            $info.Status = 'opening'
            $script:resetOpening[$role] = $true
            $live.Remove($role)
            $details.Remove($info.OldAddress)
        }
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
    $runArgv = @('hc', 'run', '--bg', '--parent', $lead, '--name', $museLaunchName, '--cwd', $Project,
        '--label', "team=$Team", '--label', 'role=muse', '--label', 'service=muse', '--json', '--',
        $musePython, '-I', '-B', '-c', $bootstrap, $hxRuntime)
    $out = Invoke-Planned $runArgv
    $museService = if ($DryRun) { 't-new-muse' } else { ($out | Out-String | ConvertFrom-Json).address }
    if (-not $museService) { throw "hc run returned no address for $museLaunchName." }
    if (-not $DryRun) { Write-Output "muse watcher $museService started with parent $lead" }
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
            $runArgv = @('hc', 'run', '--bg', '--outlive-parent', '--parent', $parentAddress, '--name', $name, '--cwd', $spec.Cwd,
                '--label', "team=$Team", '--label', "role=$role", '--label', "pod=$($spec.Pod)", '--label', "slot=$($spec.Slot)",
                '--json', '--', 'devin', '--cloud', '-r', $sessionId)
            $out = Invoke-Planned $runArgv -RedactSession
            $live[$role] = if ($DryRun) { "t-new-$role" } else { ($out | Out-String | ConvertFrom-Json).address }
            if (-not $live[$role]) { throw "hc run returned no address for $name." }
            if (-not $DryRun) { Write-Output "started $($live[$role])" }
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
                $v1SpaceIds[$spaceName] = $spaceId
                $v1SpaceShells[$spaceName] = $shellTerminal
                Write-Output "created space $spaceName"
            }
        }
        if ($live.ContainsKey($role)) {
            Write-Output "already live $($live[$role])"
            continue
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
        $runArgv += @('--json', '--') + $spec.Argv
        $resetSeat = $resetMode -and $resetOpening.ContainsKey($role)
        if ($resetSeat) {
            try {
                $out = Invoke-Planned $runArgv
            } catch {
                $info = $script:resetInfo[$role]
                $info.Status = 'missing'
                $info.Reason = 'opening failed'
                continue
            }
        } else {
            $out = Invoke-Planned $runArgv
        }
        $live[$role] = if ($DryRun) { "t-new-$role" } else { ($out | Out-String | ConvertFrom-Json).address }
        if (-not $live[$role]) { throw "hc run returned no address for $name." }
        if (-not $DryRun) { Write-Output "started $($live[$role])" }
    }

    if ($resetMode) {
        $appState = Get-AppState
        $panes = @(Get-PanesFromState $appState)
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
            Invoke-Planned @('herdr-app', 'do', 'terminal.kill', '--terminal', $shell) | Out-Null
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
    if ($resetMode) { Complete-ResetOutcomes }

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
    $runArgv = @('hc', 'run', '--bg', '--outlive-parent', '--name', $name, '--cwd', $spec.Cwd,
        '--label', "team=$Team", '--label', "role=$role", '--json', '--') + $spec.Argv
    $resetSeat = $resetMode -and $resetOpening.ContainsKey($role)
    if ($resetSeat) {
        try {
            $out = Invoke-Planned $runArgv
        } catch {
            $info = $script:resetInfo[$role]
            $info.Status = 'missing'
            $info.Reason = 'opening failed'
            continue
        }
    } else {
        $out = Invoke-Planned $runArgv
    }
    $live[$role] = if ($DryRun) { "t-new-$role" } else { ($out | Out-String | ConvertFrom-Json).address }
    if (-not $live[$role]) { throw "hc run returned no address for $name." }
    if (-not $DryRun) { Write-Output "started $($live[$role])" }
}

foreach ($role in $roles.Keys) {
    if ($resetMode -and $script:resetInfo.ContainsKey($role) -and
            $script:resetInfo[$role].Status -eq 'missing') {
        continue
    }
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
if ($resetMode) { Complete-ResetOutcomes }
