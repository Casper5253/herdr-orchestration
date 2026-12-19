param(
    [Parameter(Mandatory)][string]$Repo,
    [Parameter(Mandatory)][string]$Work
)

$ErrorActionPreference = 'Stop'
$session = 'fake-provisioned-session-001'
$scriptPath = Join-Path $Repo 'team\Start-HerdrAppTeam.ps1'
$tokens = $null
$parseErrors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($scriptPath, [ref]$tokens, [ref]$parseErrors)
if ($parseErrors.Count) { throw "Start-HerdrAppTeam.ps1 does not parse: $($parseErrors[0].Message)" }
foreach ($functionName in @('Format-Command', 'Protect-OutputText', 'Get-SessionSecrets', 'Invoke-Planned')) {
    $node = $ast.Find({
        param($item)
        $item -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $item.Name -eq $functionName
    }, $true)
    if (-not $node) { throw "missing function $functionName" }
    . ([scriptblock]::Create($node.Extent.Text))
}

$workItem = Join-Path $Work 'q2001-invoke-planned'
New-Item -ItemType Directory -Force $workItem | Out-Null
$fake = Join-Path $workItem 'hc.cmd'
$cmd = @"
@echo off
if `"%~1`"==`"run`" (
  echo {"address":"t42"}
  echo successful-run stderr echo $session 1>&2
  exit /b 0
)
echo stdout noise
echo actionable attach failure with $session 1>&2
exit /b 7
"@
Set-Content -LiteralPath $fake -Value $cmd -Encoding Ascii
try {
    $script:DryRun = $false
    $script:PlannedSessionSecrets = @($session)
    $script:hostTools = @{ hc = $fake }
    $runArgv = @('hc', 'run', '--json', '--', 'devin', '--cloud', '-r', $session)

    $script:DryRun = $true
    Invoke-Planned $runArgv -RedactSession
    $script:DryRun = $false

    $out = Invoke-Planned $runArgv -RedactSession
    $parsed = $null
    try { $parsed = $out | Out-String | ConvertFrom-Json } catch {}
    if ($parsed -isnot [pscustomobject] -or $parsed.address -ne 't42') {
        throw 'success did not preserve stdout-only JSON'
    }
    if (($out | Out-String).Contains($session)) { throw 'success output leaked the session' }

    $failure = $null
    try {
        Invoke-Planned @('hc', 'attach', '--json') | Out-Null
    } catch {
        $failure = $_.Exception.Message
    }
    if (-not $failure) { throw 'failure exit did not throw' }
    if ($failure -notmatch 'actionable attach failure') { throw "failure lost stderr: $failure" }
    if ($failure.Contains($session)) { throw 'failure output leaked the session' }
    if ($failure -notmatch '<redacted>') { throw "failure did not mark redaction: $failure" }

    Write-Output 'INVOKE-PLANNED-HARNESS PASS'
} finally {
    if (Test-Path -LiteralPath $fake -PathType Leaf) { Remove-Item -LiteralPath $fake -Force }
    if (Test-Path -LiteralPath $workItem -PathType Container) { Remove-Item -LiteralPath $workItem -Force }
}
