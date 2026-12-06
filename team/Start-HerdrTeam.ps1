# Opens a Herdr team for one project: <team>-claude (lead), <team>-codex and <team>-opencode.
# Usage (from any Herdr pane):
#   & "$env:USERPROFILE\.herdr-team\Start-HerdrTeam.ps1" C:\path\to\repo [-Team <name>, default dev] [-NoOpenCode]
#   Add -LeadPane <pane-id> to keep an already-running Claude as the lead: it is renamed <team>-claude and the
#   other two agents open beside it in that pane's workspace instead of a new workspace.
#   Add -Devin to open <team>-devin as well: a SWE-2.1 pane split down from the codex pane. It refuses to
#   start once the free promotion in policy.json devin.promo.ends_at has passed.
param([Parameter(Mandatory)][string]$Project, [ValidatePattern('^[a-z0-9][a-z0-9-]*$')][string]$Team = 'dev', [string]$LeadPane, [switch]$NoOpenCode, [switch]$Devin)

$ErrorActionPreference = 'Stop'
if ($env:HERDR_ENV -ne '1') { throw 'Run this from inside a Herdr pane.' }
$Project = (Resolve-Path $Project).Path
if (-not (Test-Path (Join-Path $Project '.git'))) { throw "$Project is not a Git repository root." }
$dir = Split-Path $PSCommandPath
. (Join-Path $dir 'Resolve-HxPolicy.ps1')

function Invoke-Herdr { $out = & herdr @args; if ($LASTEXITCODE -ne 0) { throw "herdr $args failed: $out" }; $out | ConvertFrom-Json }

# Launch models come from policy, regardless of stale installed overlay defaults.
$devinModel = $null
$opencodeModel = $null
if ($Devin -or -not $NoOpenCode) {
    $policyPath = Resolve-HxPolicyPath -ScriptDir $dir
    $policy = Get-Content -Raw $policyPath | ConvertFrom-Json
}
if (-not $NoOpenCode) {
    $model = $policy.persistent_opencode_model
    if ($model -isnot [string] -or $model -notmatch '^[a-zA-Z0-9][a-zA-Z0-9._-]*$') {
        throw 'policy.persistent_opencode_model must be a model ID without a provider prefix.'
    }
    $opencodeModel = "opencode-go/$model"
}
if ($Devin) {
    . (Join-Path $dir 'DevinModelGate.ps1')
    $usability = Get-DevinUsability -Policy $policy
    if (-not $usability.Usable) {
        if ($usability.Kind -eq 'expired') {
            Write-Output 'skipping devin pane: SWE-2.1 promotion ended'
            $Devin = $false
            $devinModel = $null
        } elseif ($usability.Kind -eq 'disabled') {
            throw 'policy.devin.enabled must be true.'
        } else {
            throw 'policy.devin.promo.ends_at must be a valid timestamp with an explicit time zone; re-verify pricing and get approval before re-enabling.'
        }
    } else {
        $devinModel = $policy.devin.models.medium
        if (-not $devinModel) { throw 'policy.devin.models.medium is not set.' }
        Assert-DevinModelFree -Policy $policy -Model $devinModel
    }
}

if ($LeadPane) {
    $lead = $LeadPane
    Invoke-Herdr agent rename $lead "$Team-claude" | Out-Null
} else {
    $ws = Invoke-Herdr workspace create --cwd $Project --label ("team-" + (Split-Path $Project -Leaf)) --focus
    $lead = $ws.result.root_pane.pane_id
}
# Team Codex runs the pinned CLI (0.163.0 fixes the elevated-sandbox regression, openai/codex #51634 via PR #51822),
# first on PATH for this pane only; the desktop app's own codex is left alone.
$codexBin = Join-Path $env:USERPROFILE 'Documents\Codex\CLI\codex\0.167.0\bin'
$codexEnv = @()
if (Test-Path (Join-Path $codexBin 'codex.exe')) { $codexEnv = @('--env', "PATH=$codexBin;$env:PATH") }
$right = (Invoke-Herdr pane split $lead --direction right --cwd $Project --no-focus @codexEnv).result.pane.pane_id
if (-not $NoOpenCode) {
    $below = (Invoke-Herdr pane split $right --direction down --cwd $Project --env "OPENCODE_CONFIG=$dir\opencode-trusted-dev.jsonc" --no-focus).result.pane.pane_id
}

# Each start returns once the agent is ready, or agent_not_ready if it shows a first-run trust prompt (answer it in that pane).
if (-not $LeadPane) { & herdr agent start "$Team-claude" --kind claude --pane $lead --timeout 120000 -- --permission-mode auto --settings "$dir\claude-settings.json" }
# Pre-trust repos under Documents\Projects in the team Codex profile, so Codex shows no trust prompt.
$projRoot = Join-Path $env:USERPROFILE 'Documents\Projects'
$full = (Resolve-Path $Project).Path
if ($full.StartsWith($projRoot, [StringComparison]::OrdinalIgnoreCase)) {
    $profileToml = Join-Path $env:USERPROFILE '.codex\trusted-dev.config.toml'
    $key = "[projects.'$($full.ToLower())']"
    if (-not (Select-String -Path $profileToml -SimpleMatch $key -Quiet)) {
        Add-Content -Path $profileToml -Encoding utf8 -Value "`n$key`ntrust_level = `"trusted`""
    }
}
& herdr agent start "$Team-codex" --kind codex --pane $right --timeout 120000 -- -p trusted-dev
if (-not $NoOpenCode) { & herdr agent start "$Team-opencode" --kind opencode --pane $below --timeout 120000 -- -m $opencodeModel }
if ($Devin) {
    # The pane writes setup state (org id, shell setup, theme) into its config, so it gets a fresh copy
    # of the template on every launch.
    $devinState = Join-Path $env:USERPROFILE ".herdr-team\state\$Team-devin"
    New-Item -ItemType Directory -Force $devinState | Out-Null
    Copy-Item (Join-Path $dir 'devin-pane.config.json') (Join-Path $devinState 'config.json') -Force
    $devinPane = (Invoke-Herdr pane split $right --direction down --cwd $Project --no-focus).result.pane.pane_id
    & herdr agent start "$Team-devin" --kind devin --pane $devinPane --timeout 120000 -- --model $devinModel --config "$devinState\config.json" --permission-mode accept-edits --export "$devinState\transcript.json"
}
& herdr agent list
