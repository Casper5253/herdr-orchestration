"""Run launcher scripts in fresh sessions inside one real PowerShell per module."""

import json
import shutil
import subprocess
import threading

import pytest


# Each invocation gets its own PowerShell session, script scope and files. Only
# the executable and loaded assemblies stay warm. The runner sets its synthetic
# home, policy, host and worker environment on every call.
_HOST = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object Text.UTF8Encoding($false)
$shell = [PowerShell]::Create()
try {
    while ($null -ne ($line = [Console]::ReadLine())) {
        $request = ConvertFrom-Json -InputObject $line
        $shell.Commands.Clear()
        $shell.Streams.Error.Clear()
        $shell.Streams.Warning.Clear()
        $shell.Streams.Information.Clear()
        $null = $shell.AddScript({
            param($request)
            $ErrorActionPreference = 'Stop'
            $paths = $request.paths
            $flags = @{}
            foreach ($option in $request.options.psobject.Properties) {
                $flags[$option.Name] = $option.Value
            }
            $global:__HC_RUNNER_CODE = 0
            $lines = & $request.runner @paths @flags *>&1 | ForEach-Object { "$_" }
            $code = if ($global:__HC_RUNNER_CODE) { $global:__HC_RUNNER_CODE } else { $LASTEXITCODE }
            @{code = $code; output = ($lines -join "`n")}
        }).AddArgument($request)
        $originalOut = [Console]::Out
        $capture = New-Object IO.StringWriter
        [Console]::SetOut($capture)
        try {
            $result = @($shell.Invoke())
        } finally {
            [Console]::SetOut($originalOut)
        }
        if ($shell.Streams.Error.Count -gt 0) { throw ($shell.Streams.Error | Out-String) }
        if ($result.Count -ne 1 -or $null -eq $result[0]) { throw "runner returned $($result.Count) results instead of one structured result" }
        $output = $result[0].output
        $captured = $capture.ToString().TrimEnd([char]13, [char]10)
        if ($captured) { $output = if ($output) { $captured + "`n" + $output } else { $captured } }
        [Console]::WriteLine((ConvertTo-Json -Compress -InputObject @{code = $result[0].code; output = $output}))
    }
} finally { $shell.Dispose() }
"""

@pytest.fixture(scope="module")
def launcher_host(tmp_path_factory):
    host = tmp_path_factory.mktemp("launcher") / "host.ps1"
    host.write_text(_HOST, encoding="utf-8")
    exe = shutil.which("powershell") or shutil.which("pwsh")
    if not exe:
        pytest.skip("PowerShell is required for launcher tests")
    cmd = [exe, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(host)]
    with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          text=True, encoding="utf-8") as process:
        def invoke(args, options):
            request = dict(runner=args[5], paths=args[6:], options=options)
            process.stdin.write(json.dumps(request) + "\n")
            process.stdin.flush()
            timeout = threading.Timer(60, process.kill)
            timeout.start()
            try:
                line = process.stdout.readline()
            finally:
                timeout.cancel()
            assert line, "PowerShell stopped or exceeded 60 seconds"
            result = json.loads(line)
            return subprocess.CompletedProcess(args, result["code"], result["output"], "")

        try:
            yield invoke
        finally:
            process.stdin.close()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                raise
            assert process.returncode == 0




