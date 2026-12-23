"""Q-2689 — native exit-code correction regression evidence.

Portable, no PowerShell: exercises the exact corrected classifier module and
pins the exact corrected runner anchors. Linux cannot exercise PowerShell —
stated explicitly; what is proven here is the full decision logic for every
native-exit evidence shape, plus that the runner's fact collection encodes
them fail-closed. Windows execution remains pending on the builder.

Regression cases mandated by the brief: native nonzero with otherwise clean
control pins, native nonzero with incident pins, true zero, exception,
unknown (missing/invalid) status.
"""

import importlib.util
import re

spec = importlib.util.spec_from_file_location(
    'classify_proof', '.artifacts/Q-2683/harness/classify_proof.py')
classify_proof = importlib.util.module_from_spec(spec)
spec.loader.exec_module(classify_proof)
classify = classify_proof.classify

RUNNER = open('.artifacts/Q-2683/harness/Invoke-PlacementReplay.ps1').read()


def facts(**over):
    base = dict(
        scenario='incident', preflight_passed=True, reached_incident=True,
        launcher_error=True, defect_assertions=[False, False, False],
        safety_pins=[True, True, True, True, True], harness_internal_error=False,
        exit_evidence_valid=True, exit_code=1)
    base.update(over)
    return base


def control_facts(**over):
    base = facts(scenario='control', launcher_error=False, exit_code=0,
                 defect_assertions=[], safety_pins=[True, True, True])
    base.update(over)
    return base


# ---------- the mandated regression cases ----------

def test_nonzero_native_exit_with_clean_control_pins_is_not_clean():
    """THE Q-2686 false-positive: control pins all green but native exit 1 —
    before the correction this classified clean-control. Now: unexpected-result,
    because launcher_error carries the nonzero exit."""
    assert classify(control_facts())[0] == 'clean-control'  # baseline sanity
    verdict, reasons = classify(control_facts(launcher_error=True, exit_code=1))
    assert verdict == 'unexpected-result'
    assert 'clean-control' not in verdict


def test_nonzero_native_exit_with_incident_pins_is_still_reproduction():
    """Incident EXPECTS the launcher to die nonzero — the correction must not
    break the intended verdict for the failure evidence the scenario is built on."""
    verdict, _ = classify(facts(exit_code=1, launcher_error=True))
    assert verdict == 'expected-incident-reproduction'


def test_true_zero_exit_control_is_clean():
    verdict, _ = classify(control_facts(exit_code=0, launcher_error=False))
    assert verdict == 'clean-control'


def test_exception_with_valid_evidence_behaves_per_scenario():
    """Exception evidence (launcher_error true): incident still reproduces,
    control can never be clean."""
    assert classify(facts(launcher_error=True))[0] == 'expected-incident-reproduction'
    assert classify(control_facts(launcher_error=True))[0] == 'unexpected-result'


def test_unknown_status_missing_evidence_is_infrastructure_failure():
    """Missing/invalid exit evidence: outcome unknowable — infrastructure-failure
    in BOTH scenarios even when every pin is green."""
    assert classify(facts(exit_evidence_valid=False))[0] == 'infrastructure-failure'
    assert classify(control_facts(exit_evidence_valid=False, exit_code=None))[0] == 'infrastructure-failure'


def test_absent_exit_evidence_key_is_invalid():
    """Facts from an older runner that never emitted the key must fail closed."""
    stale = facts()
    del stale['exit_evidence_valid']
    assert classify(stale)[0] == 'infrastructure-failure'


def test_evidence_gate_beats_perfect_pins():
    """Even a byte-perfect pin set cannot rescue unknowable exit status."""
    verdict, reasons = classify(control_facts(exit_evidence_valid=False,
                                              safety_pins=[True, True, True]))
    assert verdict == 'infrastructure-failure'
    assert any('exit evidence' in r for r in reasons)


# ---------- exact runner anchors: the fact collection encodes it fail-closed ----------

def test_runner_never_fabricates_exit_codes():
    """The catch block no longer writes a hardcoded 1 — evidence is captured
    or absent, never invented."""
    assert '$exitCode = 1' not in RUNNER, 'a fabricated exit code survives anywhere in the runner'
    assert RUNNER.count('$exitCode = $LASTEXITCODE') == 2, \
        'both try and catch capture actual evidence, nothing else assigns it' + \
        ('' if RUNNER.count('$exitCode = $LASTEXITCODE') == 2 else ' — shape changed, re-audit')


def test_runner_clears_stale_lastexitcode_before_launch():
    assert '$global:LASTEXITCODE = $null' in RUNNER
    clear_idx = RUNNER.index('$global:LASTEXITCODE = $null')
    launch_idx = RUNNER.index('& powershell -NoProfile -ExecutionPolicy Bypass -File $launcher')
    assert clear_idx < launch_idx


def test_runner_composite_failure_evidence_in_facts():
    assert 'or -not $exitEvidenceValid -or $exitCode -ne 0' in RUNNER
    assert 'exit_evidence_valid' in RUNNER


def test_control_completion_requires_zero_exit_and_valid_evidence():
    idx = RUNNER.index("$completed = ($outputText -match 'devin2 t42 placed'")
    block = RUNNER[idx:idx + 260]
    assert '$exitEvidenceValid' in block and '$exitCode -eq 0' in block


def test_no_other_fabricated_native_exit_paths():
    """Sweep for remaining false-positive native exit handling: nowhere else in
    fact collection may a missing exit be coerced to success or an arbitrary code."""
    assert not re.search(r'\$exitCode = \d', RUNNER), 'a hardcoded exit assignment exists'
    # classifier invocation: python missing/failing falls back to infrastructure, never a verdict
    assert "'python unavailable for canonical classifier'" in RUNNER


def test_powershell_runner_brace_balanced():
    stripped = re.sub(r"'[^']*'", '', re.sub(r'#.*', '', RUNNER))
    for open_c, close_c in [('{', '}'), ('(', ')')]:
        assert stripped.count(open_c) == stripped.count(close_c), \
            f'unbalanced {open_c}{close_c} — static sanity only, Windows execution pending'


def test_readme_records_required_evidence():
    readme = open('.artifacts/Q-2683/harness/README.md').read()
    assert 'exit evidence' in readme.lower() or 'exit_evidence' in readme
