# Q-2673 synthetic fake host — hc / herdr-app / hx in one stateful script.
# Invoked only through the .cmd shims the runner writes; every argument vector is
# appended to commands.jsonl BEFORE any behavior, so the command log is complete
# even when the fake errors. State lives in state.json in $env:FAKE_HOST_DIR.
# Fail-closed: any verb outside the dispatch table exits 3 — a harness gap is a
# loud failure, never a silent pass. This script touches nothing outside
# $env:FAKE_HOST_DIR.
param([Parameter(ValueFromRemainingArguments)][string[]]$Rest)

$ErrorActionPreference = 'Stop'
$dir = $env:FAKE_HOST_DIR
if (-not $dir -or -not (Test-Path -LiteralPath $dir)) { [Console]::Error.WriteLine('FAKE_HOST_DIR unset or missing'); exit 3 }
$statePath = Join-Path $dir 'state.json'
$logPath = Join-Path $dir 'commands.jsonl'
$scenarioPath = Join-Path $dir 'scenario.json'

$tool = $Rest[0]
$argv = @($Rest | Select-Object -Skip 1)
$entry = [ordered]@{ tool = $tool; argv = $argv; at = [DateTime]::UtcNow.ToString('o') }

function Write-Log($Extra) {
    $row = $entry.Clone()
    foreach ($k in $Extra.Keys) { $row[$k] = $Extra[$k] }
    [IO.File]::AppendAllText($logPath, (($row | ConvertTo-Json -Compress -Depth 6) + "`n"))
}

function Load-State { return (Get-Content -LiteralPath $statePath -Raw | ConvertFrom-Json) }
function Save-State($State) { [IO.File]::WriteAllText($statePath, ($State | ConvertTo-Json -Depth 12)) }

$scenario = $null
if (Test-Path -LiteralPath $scenarioPath) {
    $scenario = Get-Content -LiteralPath $scenarioPath -Raw | ConvertFrom-Json
}

function Get-ArgValue($Args, $Flag) {
    for ($i = 0; $i -lt $Args.Count - 1; $i++) {
        if ($Args[$i] -eq $Flag) { return [string]$Args[$i + 1] }
    }
    return $null
}

function Render-AppLs($State) {
    # herdr-app ls shape exactly as the launcher parses it: spaces[].tabs[].terminals[]
    # with .terminal always and .pane truthy only when a pane exists.
    $spaces = @()
    foreach ($sp in $State.spaces) {
        $tabs = @()
        foreach ($tab in $sp.tabs) {
            $terms = @()
            foreach ($t in $tab.terminals) {
                $row = [ordered]@{ terminal = [string]$t.terminal }
                $pane = [string]$t.pane
                if ($pane) { $row.pane = $pane } else { $row.pane = $null }
                $terms += [pscustomobject]$row
            }
            $tabs += [pscustomobject][ordered]@{ terminals = $terms }
        }
        $spaces += [pscustomobject][ordered]@{ id = [string]$sp.id; name = [string]$sp.name; tabs = $tabs }
    }
    return ([pscustomobject][ordered]@{ spaces = $spaces } | ConvertTo-Json -Depth 8 -Compress)
}

function Find-SpaceOfTerminal($State, $Terminal) {
    foreach ($sp in $State.spaces) {
        foreach ($tab in $sp.tabs) {
            foreach ($t in $tab.terminals) {
                if ([string]$t.terminal -eq $Terminal) { return $sp }
            }
        }
    }
    return $null
}

$nextPane = { param($State)
    $State.counters.pane = [int]$State.counters.pane + 1
    return "p$($State.counters.pane)"
}
$nextTerminal = { param($State)
    $State.counters.terminal = [int]$State.counters.terminal + 1
    return "t-gen-$($State.counters.terminal)"
}

switch -CaseSensitive ($tool) {
    'hc' {
        $verb = $argv[0]
        switch -CaseSensitive ($verb) {
            'ls' {
                Write-Log @{ exit = 0 }
                $state = Load-State
                $terms = @($state.terminals | ForEach-Object {
                    [pscustomobject][ordered]@{ address = [string]$_.address; name = [string]$_.name; state = 'live' }
                })
                [pscustomobject][ordered]@{ terminals = $terms } | ConvertTo-Json -Depth 6 -Compress
                exit 0
            }
            'get' {
                $target = $argv[1]
                $state = Load-State
                $detail = @($state.terminals | Where-Object { [string]$_.address -eq $target })[0]
                if (-not $detail) {
                    Write-Log @{ exit = 3; note = 'no such terminal' }
                    [Console]::Error.WriteLine("no such terminal $target")
                    exit 3
                }
                Write-Log @{ exit = 0 }
                $detail | ConvertTo-Json -Depth 8 -Compress
                exit 0
            }
            'label' {
                $target = $argv[1]
                $state = Load-State
                $detail = @($state.terminals | Where-Object { [string]$_.address -eq $target })[0]
                if (-not $detail) { Write-Log @{ exit = 3 }; exit 3 }
                foreach ($kv in @($argv | Select-Object -Skip 2)) {
                    $parts = $kv -split '=', 2
                    if ($parts.Count -eq 2) {
                        if ($detail.labels.PSObject.Properties[$parts[0]]) {
                            $detail.labels.($parts[0]) = $parts[1]
                        } else {
                            $detail.labels | Add-Member -NotePropertyName $parts[0] -NotePropertyValue $parts[1]
                        }
                    }
                }
                Save-State $state
                Write-Log @{ exit = 0 }
                '{}'
                exit 0
            }
            'run' {
                $state = Load-State
                $name = Get-ArgValue $argv '--name'
                $cwd = Get-ArgValue $argv '--cwd'
                $address = & $nextTerminal $state
                $labels = [ordered]@{}
                for ($i = 0; $i -lt $argv.Count - 1; $i++) {
                    if ($argv[$i] -eq '--label' -and $argv[$i + 1] -match '=') {
                        $parts = [string]$argv[$i + 1] -split '=', 2
                        $labels[$parts[0]] = $parts[1]
                    }
                }
                $new = [pscustomobject][ordered]@{
                    address = $address; name = $name; state = 'live'; cwd = $cwd
                    cols = 120; rows = 40
                    labels = [pscustomobject]$labels
                    status = [pscustomobject]@{ app = 'powershell'; state = 'idle' }
                    argv = @()
                }
                $state.terminals += $new
                Save-State $state
                Write-Log @{ exit = 0; note = "spawned $address" }
                [pscustomobject][ordered]@{ address = $address } | ConvertTo-Json -Compress
                exit 0
            }
            'wait' {
                Write-Log @{ exit = 0 }
                '{}'
                exit 0
            }
            default {
                Write-Log @{ exit = 3; note = "unhandled hc verb $verb" }
                [Console]::Error.WriteLine("fake-host: unhandled hc verb '$verb'")
                exit 3
            }
        }
    }
    'herdr-app' {
        if ($argv[0] -eq 'ls') {
            Write-Log @{ exit = 0 }
            Render-AppLs (Load-State)
            exit 0
        }
        if ($argv[0] -ne 'do') {
            Write-Log @{ exit = 3; note = 'unhandled herdr-app form' }
            exit 3
        }
        $verb = $argv[1]
        $state = Load-State
        switch -CaseSensitive ($verb) {
            'space.new' {
                $name = Get-ArgValue $argv '--name'
                $spaceId = "sp-gen-$name"
                $shell = & $nextTerminal $state
                $space = [pscustomobject][ordered]@{
                    id = $spaceId; name = $name
                    tabs = @([pscustomobject]@{ terminals = @([pscustomobject]@{ terminal = $shell; pane = "p-shell-$shell" }) })
                }
                $state.spaces += $space
                Save-State $state
                Write-Log @{ exit = 0; note = "space.new $name -> $spaceId shell $shell" }
                [pscustomobject][ordered]@{ space = $spaceId; terminal = $shell } | ConvertTo-Json -Compress
                exit 0
            }
            'space.rename' {
                $id = Get-ArgValue $argv '--id'
                $name = Get-ArgValue $argv '--name'
                foreach ($sp in $state.spaces) {
                    if ([string]$sp.id -eq $id) { $sp.name = $name }
                }
                Save-State $state
                Write-Log @{ exit = 0 }
                '{}'
                exit 0
            }
            'pane.focus' {
                $target = Get-ArgValue $argv '--terminal'
                # Focus is asynchronous fire-and-forget in the real app. The fake
                # records it as the current focus — unless the scenario scripts a
                # focus failure for this terminal, modeling the focus race.
                $failFocus = $false
                if ($scenario -and $scenario.focus_never_lands) {
                    $failFocus = @($scenario.focus_never_lands) -contains $target
                }
                if (-not $failFocus) {
                    if ($state.PSObject.Properties['focus']) { $state.focus = $target }
                    else { $state | Add-Member -NotePropertyName focus -NotePropertyValue $target }
                    Save-State $state
                }
                Write-Log @{ exit = 0; note = $(if ($failFocus) { 'focus scripted not to land' } else { "focus now $target" }) }
                exit 0
            }
            'terminal.keep' {
                $target = Get-ArgValue $argv '--terminal'
                $place = Get-ArgValue $argv '--place'
                $known = @($state.terminals | Where-Object { [string]$_.address -eq $target })
                if (-not $known) {
                    Write-Log @{ exit = 1; note = 'no running terminal' }
                    [Console]::Error.WriteLine("no running terminal $target")
                    exit 1
                }
                $silent = $false
                if ($scenario -and $scenario.never_materialize) {
                    $silent = @($scenario.never_materialize) -contains $target
                }
                if ($silent) {
                    # INCIDENT MODEL: exit 0, nothing changes — the parked/mis-anchored
                    # invisible-state hypothesis. The pane never materializes.
                    Write-Log @{ exit = 0; note = 'SILENT NO-OP (scenario): keep exits 0, no pane materializes' }
                    exit 0
                }
                # Honest placement: the pane lands in the space of the terminal that
                # currently holds focus — this IS the focus-anchoring behavior of the
                # real app, so a focus race is expressible through focus_never_lands.
                $anchor = [string]$state.focus
                $space = Find-SpaceOfTerminal $state $anchor
                if (-not $space) {
                    Write-Log @{ exit = 1; note = "focus anchor $anchor is in no space; keep cannot anchor" }
                    [Console]::Error.WriteLine("no running terminal $target")
                    exit 1
                }
                $pane = & $nextPane $state
                $space.tabs[0].terminals += [pscustomobject]@{ terminal = $target; pane = $pane }
                Save-State $state
                Write-Log @{ exit = 0; note = "pane $pane materialized in space $($space.name) anchored on focus $anchor place $place" }
                exit 0
            }
            'terminal.kill' {
                $target = Get-ArgValue $argv '--terminal'
                foreach ($sp in $state.spaces) {
                    foreach ($tab in $sp.tabs) {
                        $kept = @($tab.terminals | Where-Object { [string]$_.terminal -ne $target })
                        $tab.terminals = $kept
                    }
                }
                $state.terminals = @($state.terminals | Where-Object { [string]$_.address -ne $target })
                Save-State $state
                Write-Log @{ exit = 0; note = "killed $target" }
                exit 0
            }
            default {
                Write-Log @{ exit = 3; note = "unhandled herdr-app verb $verb" }
                [Console]::Error.WriteLine("fake-host: unhandled herdr-app verb '$verb'")
                exit 3
            }
        }
    }
    'hx' {
        $joined = ($argv -join ' ')
        if ($joined -match '^muse status') {
            Write-Log @{ exit = 0 }
            [pscustomobject]@{ watcher = [pscustomobject]@{ held = $false } } | ConvertTo-Json -Compress
            exit 0
        }
        if ($joined -match '^cloud worker reserve') {
            $slot = $argv[2]
            Write-Log @{ exit = 0; note = "reserve $slot" }
            [pscustomobject][ordered]@{ reservation = "rsv-fake-$slot"; slot = $slot } | ConvertTo-Json -Compress
            exit 0
        }
        if ($joined -match '^cloud worker attach') {
            Write-Log @{ exit = 0; note = "attach $($argv[2])" }
            '{}'
            exit 0
        }
        if ($joined -match '^devin-rules init') {
            Write-Log @{ exit = 0 }
            '{}'
            exit 0
        }
        Write-Log @{ exit = 3; note = "unhandled hx invocation: $joined" }
        [Console]::Error.WriteLine("fake-host: unhandled hx invocation '$joined'")
        exit 3
    }
    default {
        Write-Log @{ exit = 3; note = "unknown tool $tool" }
        [Console]::Error.WriteLine("fake-host: unknown tool '$tool'")
        exit 3
    }
}
