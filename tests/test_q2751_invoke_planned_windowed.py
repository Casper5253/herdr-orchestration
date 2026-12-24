import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]

HARNESS = r"""
param(
    [Parameter(Mandatory)][string]$Repo,
    [Parameter(Mandatory)][string]$Work
)

$ErrorActionPreference = 'Stop'
$session = 'fake-provisioned-session-2751'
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

$workItem = Join-Path $Work 'q2751-windowed'
New-Item -ItemType Directory -Force $workItem | Out-Null
$fake = Join-Path $workItem 'herdr-app-fake.exe'
$source = @(
    'using System;',
    'using System.Threading;',
    'public static class WindowedHerdrAppFake {',
    '    public static int Main(string[] args) {',
    '        Thread.Sleep(400);',
    '        bool fail = Array.IndexOf(args, "fail") >= 0;',
    '        if (fail) {',
    '            Console.Error.WriteLine("actionable windowed failure");',
    '            return 7;',
    '        }',
    '        Console.Error.WriteLine("warning noise on stderr");',
    '        Console.Out.WriteLine("{\"address\":\"t42\"}");',
    '        return 0;',
    '    }',
    '}'
) -join [Environment]::NewLine
Add-Type -TypeDefinition $source -OutputType WindowsApplication -OutputAssembly $fake -Language CSharp
try {
    $script:DryRun = $false
    $script:PlannedSessionSecrets = @($session)
    $script:hostTools = @{ 'herdr-app' = $fake }

    $global:LASTEXITCODE = 0
    $out = Invoke-Planned @('herdr-app', 'do', 'space.new', '--name', 'Pod 1', '--folder', 'C:/work', '--tab', '1', '--focus', 'false')
    $parsed = $null
    try { $parsed = $out | ConvertFrom-Json } catch {}
    if ($parsed -isnot [pscustomobject] -or $parsed.address -ne 't42') {
        throw "windowed success returned no JSON: [$out]"
    }
    if ($out.Contains('warning noise on stderr')) {
        throw "windowed success merged stderr into stdout: [$out]"
    }

    $global:LASTEXITCODE = 0
    $failure = $null
    try {
        Invoke-Planned @('herdr-app', 'do', 'fail', '-r', $session) -RedactSession | Out-Null
    } catch {
        $failure = $_.Exception.Message
    }
    if (-not $failure) { throw 'windowed nonzero exit did not throw' }
    if ($failure -notmatch 'actionable windowed failure') { throw "windowed failure lost stderr: $failure" }
    if ($failure.Contains($session)) { throw 'windowed failure leaked the session' }
    if ($failure -notmatch '<redacted>') { throw "windowed failure did not mark redaction: $failure" }

    Write-Output 'WINDOWED-HARNESS PASS'
} finally {
    try { if (Test-Path -LiteralPath $fake -PathType Leaf) { Remove-Item -LiteralPath $fake -Force -ErrorAction Stop } } catch {}
    try { if (Test-Path -LiteralPath $workItem -PathType Container) { Remove-Item -LiteralPath $workItem -Force -Recurse -ErrorAction Stop } } catch {}
}
"""


def test_invoke_planned_waits_for_windowed_program_and_checks_exit_code(tmp_path):
    powershell = shutil.which("powershell") or shutil.which("pwsh")
    if os.name != "nt" or not powershell:
        pytest.skip("Windows PowerShell unavailable")
    harness = tmp_path / "q2751-windowed-harness.ps1"
    harness.write_text(HARNESS, encoding="utf-8")
    result = subprocess.run([
        powershell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
        str(harness), str(REPO), str(tmp_path),
    ], capture_output=True, text=True, timeout=60)
    combined = result.stdout + result.stderr
    assert result.returncode == 0, combined
    assert "WINDOWED-HARNESS PASS" in result.stdout
    assert "fake-provisioned-session-2751" not in combined
