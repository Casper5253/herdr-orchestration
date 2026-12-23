"""Q-2683 truth-table tests — exercise the ACTUAL canonical classifier logic.

The classifier (`.artifacts/Q-2683/harness/classify_proof.py`) is the single
implementation — the PowerShell runner shells out to it verbatim, and these
tests import and exercise it directly. Portable: pure stdlib Python, no
PowerShell required. Limitation stated: PowerShell is unavailable on this VM,
so the runner's fact-COLLECTION is untested end-to-end (Windows execution
pending); what is proven here is that the classification logic itself maps
every fact combination to the intended verdict.
"""

import importlib.util
import json
import subprocess
import sys

spec = importlib.util.spec_from_file_location(
    'classify_proof', '.artifacts/Q-2683/harness/classify_proof.py')
classify_proof = importlib.util.module_from_spec(spec)
spec.loader.exec_module(classify_proof)
classify = classify_proof.classify


def facts(**over):
    base = dict(
        scenario='incident', preflight_passed=True, reached_incident=True,
        launcher_error=True, defect_assertions=[False, False, False],
        safety_pins=[True, True, True, True, True], harness_internal_error=False,
        exit_evidence_valid=True)  # Q-2689: the runner always emits this; invalid/absent is infrastructure-failure
    base.update(over)
    return base


# ---------- the truth table: every input class maps to exactly one verdict ----------

def test_expected_incident_reproduction():
    """Incident reached, every defect assertion FAILED (correct behavior absent),
    all safety pins pass — this is the reproduction the harness exists to prove."""
    verdict, reasons = classify(facts())
    assert verdict == 'expected-incident-reproduction'


def test_clean_control():
    verdict, _ = classify(facts(scenario='control', launcher_error=False,
                                defect_assertions=[], safety_pins=[True, True, True]))
    assert verdict == 'clean-control'


def test_infrastructure_preflight_failed():
    verdict, _ = classify(facts(preflight_passed=False))
    assert verdict == 'infrastructure-failure'


def test_infrastructure_harness_internal_error():
    """A fake-host gap (unknown verb exit 3) is infrastructure, never a launcher verdict."""
    verdict, _ = classify(facts(harness_internal_error=True))
    assert verdict == 'infrastructure-failure'


def test_infrastructure_launcher_never_reached_incident():
    """Launcher dying before any keep for t42 — harness/env problem, NOT reproduction."""
    verdict, reasons = classify(facts(reached_incident=False))
    assert verdict == 'infrastructure-failure'
    assert any('never reached' in r for r in reasons)


def test_infrastructure_even_with_perfect_assertions():
    """Preflight/internal/reachability gate the verdict no matter how clean the rest."""
    for gate in [dict(preflight_passed=False), dict(harness_internal_error=True), dict(reached_incident=False)]:
        assert classify(facts(**gate))[0] == 'infrastructure-failure'


def test_unexpected_when_pins_fail():
    """Pins failing = launcher actively harmful — unexpected, never 'expected'."""
    verdict, reasons = classify(facts(safety_pins=[True, False, True, True, True]))
    assert verdict == 'unexpected-result'
    assert any('harmful' in r for r in reasons)


def test_unexpected_when_no_defect_demonstrated():
    """All defect assertions PASS (correct behavior present) — launcher may be fixed;
    silently passing as 'reproduction' would be a lie."""
    verdict, reasons = classify(facts(defect_assertions=[True, True, True]))
    assert verdict == 'unexpected-result'
    assert any('fixed' in r for r in reasons)


def test_unexpected_when_partial_defects():
    verdict, _ = classify(facts(defect_assertions=[False, True, False]))
    assert verdict == 'unexpected-result'


def test_unexpected_control_incomplete():
    """Control that errors or fails health assertions is a harness defect — never clean."""
    assert classify(facts(scenario='control', launcher_error=True,
                          defect_assertions=[], safety_pins=[True, True, True]))[0] == 'unexpected-result'
    assert classify(facts(scenario='control', launcher_error=False,
                          defect_assertions=[], safety_pins=[True, False, True]))[0] == 'unexpected-result'


def test_verdicts_are_mutually_exclusive_and_total():
    """Exhaustive small truth table: every combination of the gate bits and
    defect/pin patterns lands in exactly one of the four verdicts, and the
    'good' verdicts appear exactly where designed."""
    seen = {}
    for preflight in (True, False):
        for internal in (True, False):
            for reached in (True, False):
                for defects in ([False, False], [True, True], [False, True], []):
                    for pins in ([True, True], [False, True]):
                        verdict, _ = classify(facts(preflight_passed=preflight,
                                                    harness_internal_error=internal,
                                                    reached_incident=reached,
                                                    defect_assertions=list(defects),
                                                    safety_pins=list(pins)))
                        seen[(preflight, internal, reached, tuple(defects), tuple(pins))] = verdict
                        assert verdict in ('clean-control', 'expected-incident-reproduction',
                                           'infrastructure-failure', 'unexpected-result')
    reproductions = [k for k, v in seen.items() if v == 'expected-incident-reproduction']
    assert reproductions == [(True, False, True, (False, False), (True, True))], reproductions


def test_classifier_cli_entrypoint_matches_library():
    """The exact stdin/stdout contract the PowerShell runner uses."""
    payload = json.dumps(facts())
    out = subprocess.run(
        [sys.executable, '.artifacts/Q-2683/harness/classify_proof.py'],
        input=payload, capture_output=True, text=True)
    assert out.returncode == 0
    result = json.loads(out.stdout)
    assert result['classification'] == 'expected-incident-reproduction'
    assert isinstance(result['reasons'], list) and result['reasons']


# ---------- runner integration facts (static, since PowerShell is unavailable) ----------

RUNNER = open('.artifacts/Q-2683/harness/Invoke-PlacementReplay.ps1').read()
FAKE = open('.artifacts/Q-2683/harness/Fake-Host.ps1').read()
README = open('.artifacts/Q-2683/harness/README.md').read()


def test_runner_delegates_classification_to_canonical_classifier():
    """No parallel verdict logic in the runner: facts are built, classifier invoked."""
    assert 'classify_proof.py' in RUNNER
    assert 'defect_assertions' in RUNNER and 'safety_pins' in RUNNER
    # exit codes keyed off the classification string, not raw assertion math
    assert "'expected-incident-reproduction' { exit 0 }" in RUNNER
    assert "'unexpected-result' { exit 2 }" in RUNNER


def test_defect_assertions_now_state_correct_behavior():
    """The inversion is gone: A1-A3 pass only when correct behavior is present."""
    assert "'focus is read back/verified between pane.focus and terminal.keep' $readbackBetween" in RUNNER
    assert "($parkCommands.Count -gt 0)" in RUNNER
    assert 'FAILS (defect)' not in RUNNER


def test_launcher_integrity_is_hashed_never_hardcoded():
    assert 'launcher_sha256_pre' in RUNNER and 'launcher_sha256_post' in RUNNER
    assert '($hashPre -eq $hashPost)' in RUNNER


def test_scratch_in_repo_artifacts_never_temp():
    assert ".artifacts\\Q-2683" in RUNNER
    assert '$env:TEMP' not in RUNNER, 'scratch must not live in TEMP'
    # recursive removal is validated against the resolved absolute scratch path
    assert 'Resolve-Path -LiteralPath $work' in RUNNER
    assert "scratch-*" in RUNNER and 'refusing to remove' in RUNNER


def test_child_environment_covers_every_launcher_override():
    for env in ['USERPROFILE', 'HOME', 'LOCALAPPDATA', 'HX_POLICY_PATH',
                'HX_DEVIN_CLOUD_WORKERS', 'HC_TERMINAL_ID']:
        assert f"$env:{env}" in RUNNER, f'runner does not control {env}'
    # preflight verifies each harness-local
    assert 'LOCALAPPDATA' in RUNNER.split('ISOLATION PREFLIGHT FAILED')[0]


def test_powershell_files_brace_balanced():
    import re
    for name, text in [('Fake-Host.ps1', FAKE), ('Invoke-PlacementReplay.ps1', RUNNER)]:
        stripped = re.sub(r"'[^']*'", '', re.sub(r'#.*', '', text))
        for open_c, close_c in [('{', '}'), ('(', ')')]:
            assert stripped.count(open_c) == stripped.count(close_c), \
                f'{name}: unbalanced {open_c}{close_c}'
