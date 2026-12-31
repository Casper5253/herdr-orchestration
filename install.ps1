# Installs team/ into the live locations. Every replaced file is backed up next to itself as *.bak-<timestamp>.
# Usage: powershell -NoProfile -ExecutionPolicy Bypass -File install.ps1
#        add -DryRun to print every file it would touch and change nothing.
#        -HomeDir overrides the target home (tests use a scratch dir).
param(
    [string]$HomeDir = $env:USERPROFILE,
    [switch]$DryRun
)
$ErrorActionPreference = 'Stop'
# A linked worktree has a .git file, not a folder. It is often behind main, and on 26 Dec one put old rules live.
$sideCopy = Test-Path -LiteralPath (Join-Path $PSScriptRoot '.git') -PathType Leaf
$realHome = [IO.Path]::GetFullPath($HomeDir).TrimEnd('\') -eq [IO.Path]::GetFullPath([Environment]::GetFolderPath('UserProfile')).TrimEnd('\')
if ($sideCopy -and $realHome -and -not $DryRun) {
    throw 'refusing: this is a linked worktree. Install from the main checkout, or pass -HomeDir with a scratch folder.'
}
$src = Join-Path $PSScriptRoot 'team'
$home_ = $HomeDir
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'

function Install-File($to, [byte[]]$bytes) {
    if ($script:DryRun) {
        Write-Host "would install $to"
        return
    }
    New-Item -ItemType Directory -Force (Split-Path $to) | Out-Null
    $tmp = "$to.tmp-$stamp"
    [IO.File]::WriteAllBytes($tmp, $bytes)
    if (Test-Path $to) { Copy-Item $to "$to.bak-$stamp" }
    Move-Item -Force $tmp $to
    Write-Host "installed $to"
}

# Read every source before stopping the guard or changing any installed file.
$staged = foreach ($file in (Get-Content -Raw (Join-Path $src 'install-files.json') | ConvertFrom-Json)) {
    @{
        Target = Join-Path $home_ $file.target
        Bytes = [IO.File]::ReadAllBytes((Join-Path $PSScriptRoot $file.source))
    }
}

# Retire the old per-seat laptop guard before the new shared cap can be activated.
# The guard cooperatively lifts every cap when its stop file appears. A stale active
# cap still refuses installation because the old guard may only be temporarily absent.
$guardStateDir = Join-Path $home_ '.herdr-team\state'
$guardStop = Join-Path $guardStateDir 'laptop-guard.stop'
$guardState = Join-Path $guardStateDir 'laptop-guard.json'
if ($DryRun) {
    Write-Host "would stop and retire the legacy laptop guard"
} else {
    New-Item -ItemType Directory -Force $guardStateDir | Out-Null
    [IO.File]::WriteAllText($guardStop, "retired by install.ps1 at $stamp`n", (New-Object Text.UTF8Encoding $false))
    if (Test-Path $guardState) {
        $deadline = [DateTime]::UtcNow.AddSeconds(15)
        $lifted = $false
        while ([DateTime]::UtcNow -lt $deadline) {
            try {
                $raw = Get-Content -LiteralPath $guardState -Raw
                $state = $raw | ConvertFrom-Json
            } catch {
                # The guard may be in the middle of writing its last record.
                Start-Sleep -Milliseconds 250
                continue
            }
            $cap = $state.cap
            $numeric = $cap -is [int] -or $cap -is [long] -or $cap -is [double] -or $cap -is [decimal]
            if (-not $raw.TrimStart().StartsWith('{') -or -not $numeric) {
                throw 'legacy laptop guard did not report a numeric cap'
            }
            if ($cap -eq 0) { $lifted = $true; break }
            Start-Sleep -Milliseconds 250
        }
        if (-not $lifted) { throw 'legacy laptop guard did not lift its per-seat CPU caps after the stop file appeared' }
    }
    Write-Host 'legacy laptop guard retired; per-seat caps do not overlap the shared team job'
}

foreach ($file in $staged) {
    Install-File $file.Target $file.Bytes
}

# Codex SessionStart binding hook: merge one entry into ~/.codex/hooks.json,
# keeping every existing entry. Already-present is a no-op; unparseable JSON
# is refused untouched (never silently overwritten).
$hooksJson = Join-Path $home_ '.codex\hooks.json'
$bindingScript = ($PSScriptRoot + '/hooks/codex_session_binding.py')
$hookCommand = 'python "' + $bindingScript + '"'
$needEntry = $true
$data = $null
if (Test-Path $hooksJson) {
    try { $data = Get-Content -Raw $hooksJson | ConvertFrom-Json }
    catch { throw "refusing to touch unparseable $hooksJson" }
    $existing = @()
    if ($data.hooks -and $data.hooks.SessionStart) { $existing = @($data.hooks.SessionStart) }
    foreach ($block in $existing) {
        foreach ($h in @($block.hooks)) {
            if ($h.command -and $h.command.Contains('codex_session_binding.py')) { $needEntry = $false }
        }
    }
}
if ($needEntry) {
    $entry = [pscustomobject]@{
        matcher = 'startup|resume|clear|compact'
        hooks   = @([pscustomobject]@{ type = 'command'; command = $hookCommand; timeout = 10 })
    }
    if ($DryRun) {
        Write-Host "would add SessionStart binding entry to $hooksJson"
    } else {
        if (Test-Path $hooksJson) { Copy-Item $hooksJson "$hooksJson.bak-$stamp" }
        if ($null -eq $data) { $data = [pscustomobject]@{ hooks = [pscustomobject]@{} } }
        if ($null -eq $data.hooks) { $data | Add-Member -NotePropertyName hooks -NotePropertyValue ([pscustomobject]@{}) -Force }
        $list = @()
        if ($data.hooks.SessionStart) { $list = @($data.hooks.SessionStart) }
        $data.hooks | Add-Member -NotePropertyName SessionStart -NotePropertyValue ($list + $entry) -Force
        New-Item -ItemType Directory -Force (Split-Path $hooksJson) | Out-Null
        [IO.File]::WriteAllText($hooksJson, ($data | ConvertTo-Json -Depth 10), (New-Object Text.UTF8Encoding $false))
        Write-Host "installed SessionStart binding into $hooksJson"
    }
} else {
    Write-Host "SessionStart binding already present in $hooksJson"
}

# Codex profile: make the identity line team-neutral and trust this repo. Other content (trust entries) is kept.
$profile_ = Join-Path $home_ '.codex\trusted-dev.config.toml'
if (Test-Path $profile_) {
    $text = [IO.File]::ReadAllText($profile_, [Text.Encoding]::UTF8)
    $text = $text.Replace('You are dev-codex in a trusted Herdr dev team (dev-claude, dev-codex, dev-opencode).',
        'You are the Codex member of a trusted Herdr dev team: <team>-claude (lead), <team>-codex (you) and <team>-opencode, where <team> is dev or hx. Your own name is the herdr agent list entry whose pane_id equals HERDR_PANE_ID; address only teammates with your own prefix.')
    # Codex 0.163.0 fixed the elevated sandbox (#51634); drop the MXC workaround from the team profile.
    $text = $text.Replace("[windows]`r`nsandbox = `"mxc`"`r`n", "").Replace("[windows]`nsandbox = `"mxc`"`n", "")
    $text = $text.Replace("[features]`r`nprefer_mxc = true`r`n", "").Replace("[features]`nprefer_mxc = true`n", "")
    $repoKey = "[projects.'" + $PSScriptRoot.ToLower() + "']"
    if (-not $text.Contains($repoKey)) { $text += "`r`n$repoKey`r`ntrust_level = `"trusted`"`r`n" }
    if ($DryRun) {
        Write-Host "would update $profile_"
    } else {
        Copy-Item $profile_ "$profile_.bak-$stamp"
        [IO.File]::WriteAllText($profile_, $text, (New-Object Text.UTF8Encoding $false))
        Write-Host "updated $profile_"
    }
} else {
    Write-Host "skipped $profile_ (absent)"
}

# Skills: repo copies are the source; pstack sync distributes them to Claude, OpenCode and Codex.
$python = (Get-Command python).Source
$syncPy = Join-Path $home_ '.agents\pstack\sync.py'
if (Test-Path $syncPy) {
    if ($DryRun) {
        Write-Host "would run $syncPy"
    } else {
        & $python -I $syncPy
        & $python -I $syncPy --check
        if ($LASTEXITCODE -ne 0) { throw 'pstack sync --check failed' }
    }
} else {
    Write-Host "skipped pstack sync (not installed at $syncPy)"
}

# hx on PATH (~/.local/bin is already on PATH): a .cmd for PowerShell/cmd and a shell script for Git Bash.
# Both load hx only from the activated runtime pointer (see `hx activate`), never from the
# source checkout, so unreviewed edits there cannot go live by being on PYTHONPATH.
$bin = Join-Path $home_ '.local\bin'
if (-not $DryRun) { New-Item -ItemType Directory -Force $bin | Out-Null }
function Install-Text($to, $content) {
    Install-File $to ([Text.Encoding]::UTF8.GetBytes($content))
}
# The shims call one absolute Python: the WindowsApps python stub on PATH cannot run inside Codex's sandbox.
$hxPython = $null
if (Get-Command uv -ErrorAction SilentlyContinue) { $hxPython = (& uv python find 3.11 2>$null) }
if (-not $hxPython) { $hxPython = $python }
$hxPythonPosix = $hxPython.Replace('\', '/')
$shimSrc = Join-Path $PSScriptRoot 'team\shims'
$cmdContent = [IO.File]::ReadAllText((Join-Path $shimSrc 'hx.cmd'), [Text.Encoding]::UTF8)
$cmdContent = $cmdContent.Replace('__HX_PYTHON__', $hxPython) -replace "`r?`n", "`r`n"
$shContent = [IO.File]::ReadAllText((Join-Path $shimSrc 'hx'), [Text.Encoding]::UTF8)
$shContent = $shContent.Replace('__HX_PYTHON_POSIX__', $hxPythonPosix) -replace "`r`n", "`n"
Install-Text (Join-Path $bin 'hx.cmd') $cmdContent
Install-Text (Join-Path $bin 'hx') $shContent
if ($DryRun) { Write-Host "would install $bin\hx(.cmd)" } else { Write-Host "installed $bin\hx(.cmd)" }

# One pointer line in the global Claude instructions, added once.
$claudeMd = Join-Path $home_ '.claude\CLAUDE.md'
if (Test-Path $claudeMd) {
    $line = '- Routing, quota checks, task tracking and compaction for the team run through the `hx` CLI: follow the `hx-router` skill when leading.'
    if (-not (Select-String -Path $claudeMd -SimpleMatch $line -Quiet)) {
        if ($DryRun) {
            Write-Host "would update $claudeMd"
        } else {
            Copy-Item $claudeMd "$claudeMd.bak-$stamp"
            $text = [IO.File]::ReadAllText($claudeMd, [Text.Encoding]::UTF8)
            $text = $text.Replace("- Prefer working solo for independent, bounded tasks;", "$line`n- Prefer working solo for independent, bounded tasks;")
            [IO.File]::WriteAllText($claudeMd, $text, (New-Object Text.UTF8Encoding $false))
            Write-Host "updated $claudeMd"
        }
    }
} else {
    Write-Host "skipped $claudeMd (absent)"
}
