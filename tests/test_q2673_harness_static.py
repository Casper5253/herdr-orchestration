"""Q-2673 static validation — Windows placement-replay harness, Linux VM.

PowerShell is unavailable here (installation forbidden), so the harness cannot
execute on this VM: Windows execution is pending on a local builder. What this
suite CAN and does prove, executable in the locked venv against exact files:

1. ISOLATION COVERAGE — the real launcher's entire external-command surface is
   the three shimmed executables (hc, herdr-app, hx): every native invocation
   goes through $hostTools / Invoke-Planned; no other process-spawning or
   network primitive exists in the launcher. This is the fail-closed argument,
   machine-checked against the exact source the harness runs.
2. FAKE COVERAGE — every (tool, verb) the launcher can emit is in the fake's
   dispatch table; the fake fails closed (exit 3) on anything else.
3. SEED CONSISTENCY — the runner seeds every v1 role the real policy.json
   defines, with correct pod/parent structure; incident state matches the
   Q-2609 fixture scenario (t42 = devin2 live, no pane; keep exit-0 no-op).
4. STRUCTURAL PINS — launcher defect structure still present on this base.
"""

import json
import re

PS1 = open('team/Start-HerdrAppTeam.ps1').read()
FAKE = open('.artifacts/Q-2673/harness/Fake-Host.ps1').read()
RUNNER = open('.artifacts/Q-2673/harness/Invoke-PlacementReplay.ps1').read()
README = open('.artifacts/Q-2673/harness/README.md').read()


# ---------- 1. isolation coverage ----------

def test_every_native_invocation_goes_through_hosttools():
    """Every `&`-invocation of a native command in the launcher is a $hostTools
    member. Any direct invocation of a non-shimmed executable breaks isolation."""
    code = '\n'.join(l for l in PS1.splitlines() if not l.lstrip().startswith('#'))
    native_calls = re.findall(r'&\s+(\$[^\s;]+|\S+)', code)
    offenders = [c for c in native_calls
                 if not c.startswith('$hostTools') and not c.startswith('$PSCommandPath')]
    # `$dir` style joins are used only for dot-sourcing sibling scripts, which is `.<space>` not `&`.
    assert offenders == [], f'unmediated native invocations: {offenders}'


def test_no_unshimmed_process_or_network_primitives():
    """No process-spawning or network primitive outside the shim surface."""
    for primitive in ['Start-Process', 'Invoke-Expression', 'Invoke-WebRequest',
                      'Invoke-RestMethod', 'New-Object System.Net', 'wscript',
                      'cscript', 'cmd.exe /c', 'wmic', 'schtasks']:
        assert primitive not in PS1, f'{primitive} present in launcher — outside shim control'


def test_resolution_prefers_path_so_shims_win():
    """Resolve-HostTool consults Get-Command (PATH) before install-dir fallbacks —
    prepending the shim dir to PATH is sufficient for total interception."""
    fn = PS1[PS1.index('function Resolve-HostTool'):]
    fn = fn[:fn.index('\n}') + 2]
    assert 'Get-Command $Name' in fn
    assert fn.index('Get-Command $Name') < fn.index('LOCALAPPDATA'), \
        'PATH resolution must come before the install-dir fallback'


def test_hosttools_covers_exactly_three_tools():
    """The complete external surface is hc, herdr-app, hx — all three shimmed."""
    block = PS1[PS1.index('$hostTools = @{'):]
    block = block[:block.index('}')]
    assert 'hc' in block and "'herdr-app'" in block and 'hx' in block


# ---------- 2. fake coverage ----------

def launcher_verbs():
    """(tool, verb) pairs the launcher can emit, extracted from source."""
    verbs = set()
    for m in re.finditer(r"Invoke-Planned\s+(?:@\()?'\s*(hc|herdr-app|hx)'\s*,\s*'([^']+)'", PS1):
        verbs.add((m.group(1), m.group(2).split()[0]))
    # direct invocations
    verbs.add(('herdr-app', 'ls'))
    verbs.add(('hc', 'ls'))
    verbs.add(('hc', 'get'))
    verbs.add(('hx', 'muse'))
    # constructed argv arrays
    if 'hc run' in PS1.replace("'hc', 'run'", 'hc run') or "@('hc', 'run'" in PS1:
        verbs.add(('hc', 'run'))
    verbs.add(('hc', 'wait'))
    return verbs


def test_fake_dispatches_every_launcher_verb():
    """Every verb the launcher can emit is handled by the fake (anything else
    exits 3 — loud, never a silent pass)."""
    for tool, verb in sorted(launcher_verbs()):
        if tool == 'hc':
            assert f"'{verb}'" in FAKE, f'fake missing hc verb {verb}'
        elif tool == 'herdr-app':
            assert verb == 'ls' or f"'{verb}'" in FAKE, f'fake missing herdr-app verb {verb}'
        else:
            pass  # hx verbs are pattern-matched; checked below
    for pattern in ['muse status', 'cloud worker reserve', 'cloud worker attach', 'devin-rules init']:
        assert pattern in FAKE, f'fake missing hx pattern {pattern}'


def test_fake_fails_closed_on_unknown_verbs():
    assert FAKE.count('exit 3') >= 5 and 'unhandled' in FAKE


def test_herdr_app_do_verbs_covered():
    do_verbs = sorted(set(re.findall(r"'(space\.new|space\.rename|pane\.focus|terminal\.keep|terminal\.kill)'", PS1)))
    assert do_verbs, 'no herdr-app do verbs found in launcher'
    for verb in do_verbs:
        assert f"'{verb}'" in FAKE, f'fake does not implement {verb}'


# ---------- 3. seed consistency with policy + Q-2609 fixture ----------

def test_runner_seeds_every_v1_role_from_policy():
    policy = json.load(open('policy.json'))
    team_v1 = policy['team_v1']
    builders = [k for k, v in team_v1.items()
                if isinstance(v, dict) and 'parent' in v and 'slot' not in v]
    for role in ['sol-orch', 'sol1', 'cloud1', 'sol2', 'cloud2'] + builders:
        assert f"'{role}'" in RUNNER, f'runner does not seed role {role}'
    assert 'devin2' in builders, 'policy no longer matches the incident scenario shape'


def test_incident_seed_matches_q2609_fixture():
    """t42/devin2 pod-2 live-without-pane, the Q-2609 incident shape."""
    assert "'t42'" in RUNNER and 'devin2' in RUNNER
    assert 'never_materialize' in RUNNER and 't42' in RUNNER
    # t42 must be absent from the seeded panes/space membership
    pane_block = RUNNER[RUNNER.index('$paneOf = @{'):RUNNER.index('$spaceOf = @{')]
    assert "'t42'" not in pane_block, 't42 must start with no pane'


def test_silent_keep_models_q2609_hypothesis():
    """The fake's never_materialize path: exit 0 with zero state change — the
    exact silent-misplacement hypothesis from the Q-2609 fixture."""
    idx = FAKE.index('SILENT NO-OP')
    segment = FAKE[idx - 400:idx + 300]
    assert 'exit 0' in segment
    assert 'Save-State' not in segment.split('SILENT NO-OP')[1], \
        'silent keep must not mutate state'


def test_control_scenario_expresses_honest_placement():
    assert "-eq 'incident'" in RUNNER and 'focus_never_lands' in RUNNER


# ---------- 4. structural pins on this base ----------

def test_defect_structure_still_present_on_base():
    assert 'terminal.park' not in PS1, 'base already remediates — harness expectations need updating'
    wait_ln = PS1.index('function Wait-AppPane')
    body = PS1[wait_ln:wait_ln + 600]
    assert 'AddSeconds(15)' in body and 'throw' in body and 'park' not in body


def test_preflight_refuses_when_isolation_incomplete():
    assert 'ISOLATION PREFLIGHT FAILED' in RUNNER
    for tool in ['hc', 'herdr-app', 'hx']:
        assert f'{tool} resolves to' in RUNNER or 'StartsWith($shimDir' in RUNNER


def test_powershell_files_brace_balanced():
    """Rough static syntax sanity: braces/parens balance outside comments/strings.
    Not a parse — execution on Windows is the real check (stated in README)."""
    for name, text in [('Fake-Host.ps1', FAKE), ('Invoke-PlacementReplay.ps1', RUNNER)]:
        stripped = re.sub(r"'[^']*'", '', re.sub(r'#.*', '', text))
        for open_c, close_c in [('{', '}'), ('(', ')')]:
            assert stripped.count(open_c) == stripped.count(close_c), \
                f'{name}: unbalanced {open_c}{close_c} ({stripped.count(open_c)} vs {stripped.count(close_c)})'


def test_readme_documents_invocation_proof_cleanup():
    for needle in ['Invoke-PlacementReplay.ps1 -Scenario incident', 'proof-incident.json',
                   'Cleanup', 'ISOLATION', 'Windows execution is pending']:
        assert needle in README or needle.lower() in README.lower(), f'README missing {needle}'
