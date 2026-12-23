"""Q-2692 — verifier tests over synthetic fixtures only.

Positive, tampered, missing, cross-run and observed-failure evidence. No
Windows content: every proof here is constructed, and the suite never claims
a Windows pass — it proves the gate logic itself.
"""

import copy
import json
import subprocess
import sys

import pytest

sys.path.insert(0, '.artifacts/Q-2692')
import verify_proof_pair

verify = verify_proof_pair.verify

LAUNCHER_HASH = 'a' * 64
LAUNCHER_PATH = 'C:\\repo\\team\\Start-HerdrAppTeam.ps1'


def row(tool, argv, exit=0):
    return {'tool': tool, 'argv': argv, 'exit': exit, 'at': '2026-12-24T00:00:00Z'}


def incident_proof():
    return {
        'task': 'Q-2683', 'scenario': 'incident', 'launcher': LAUNCHER_PATH,
        'launcher_sha256_pre': LAUNCHER_HASH, 'launcher_sha256_post': LAUNCHER_HASH,
        'launcher_unmodified': True, 'launcher_exit': 1,
        'launcher_error': 'herdr-app shows no pane for t42; refusing to focus it.',
        'classification': 'expected-incident-reproduction',
        'classification_reasons': ['every defect assertion failed as designed; pins hold'],
        'facts': {
            'scenario': 'incident', 'preflight_passed': True, 'reached_incident': True,
            'launcher_error': True, 'defect_assertions': [False, False, False],
            'safety_pins': [True, True, True, True, True], 'harness_internal_error': False,
            'exit_evidence_valid': True, 'exit_code': 1,
        },
        'command_log': [
            row('herdr-app', ['ls']),
            row('herdr-app', ['do', 'pane.focus', '--terminal', 't30']),
            row('herdr-app', ['do', 'terminal.keep', '--terminal', 't42', '--place', 'down'], exit=0),
            row('herdr-app', ['ls']),
        ],
    }


def control_proof():
    return {
        'task': 'Q-2683', 'scenario': 'control', 'launcher': LAUNCHER_PATH,
        'launcher_sha256_pre': LAUNCHER_HASH, 'launcher_sha256_post': LAUNCHER_HASH,
        'launcher_unmodified': True, 'launcher_exit': 0, 'launcher_error': None,
        'classification': 'clean-control',
        'classification_reasons': ['healthy run completed'],
        'facts': {
            'scenario': 'control', 'preflight_passed': True, 'reached_incident': True,
            'launcher_error': False, 'defect_assertions': [],
            'safety_pins': [True, True, True], 'harness_internal_error': False,
            'exit_evidence_valid': True, 'exit_code': 0,
        },
        'command_log': [
            row('herdr-app', ['ls']),
            row('herdr-app', ['do', 'pane.focus', '--terminal', 't30']),
            row('herdr-app', ['do', 'terminal.keep', '--terminal', 't42', '--place', 'down'], exit=0),
            row('herdr-app', ['ls']),
        ],
    }


@pytest.fixture
def evidence(tmp_path):
    inc_dir = tmp_path / 'incident'
    con_dir = tmp_path / 'control'
    inc_dir.mkdir()
    con_dir.mkdir()
    (inc_dir / 'proof-incident.json').write_text(json.dumps(incident_proof()))
    (con_dir / 'proof-control.json').write_text(json.dumps(control_proof()))
    return inc_dir, con_dir


def facts_sheet(tmp_path):
    path = tmp_path / 'windows-facts.json'
    path.write_text(json.dumps({
        'machine': 'builder-win-01', 'pinned_at': '2026-12-24T00:00:00Z',
        'facts': {'terminal.keep': 'exits 0 silently when parked',
                  'terminal.park': 'resets invisible placement',
                  'pane.focus': 'async, no readback'}}))
    return path


# ---------- positive ----------

def test_positive_pair_passes(evidence):
    code, lines = verify(str(evidence[0]), str(evidence[1]))
    assert code == 0, lines
    assert any('PASS' in l for l in lines)


def test_positive_pair_with_facts_sheet(evidence, tmp_path):
    code, lines = verify(str(evidence[0]), str(evidence[1]), str(facts_sheet(tmp_path)))
    assert code == 0, lines
    assert any('facts-sheet' in l and 'NOT provable' in l for l in lines)


def test_cli_entrypoint(evidence):
    out = subprocess.run([sys.executable, '.artifacts/Q-2692/verify_proof_pair.py',
                          str(evidence[0]), str(evidence[1])], capture_output=True, text=True)
    assert out.returncode == 0 and 'PASS' in out.stdout


def test_verifier_writes_nothing(evidence, tmp_path):
    before = {p: p.read_bytes() for p in tmp_path.rglob('*') if p.is_file()}
    verify(str(evidence[0]), str(evidence[1]))
    after = {p: p.read_bytes() for p in tmp_path.rglob('*') if p.is_file()}
    assert before == after


# ---------- missing / invalid evidence (exit 2) ----------

def test_missing_incident_file(tmp_path):
    code, lines = verify(str(tmp_path), str(tmp_path))
    assert code == 2
    assert any('EVIDENCE-INVALID [presence]' in l for l in lines)


def test_corrupt_json_is_invalid(tmp_path):
    (tmp_path / 'proof-incident.json').write_text('{not json')
    (tmp_path / 'proof-control.json').write_text(json.dumps(control_proof()))
    code, lines = verify(str(tmp_path), str(tmp_path))
    assert code == 2


def test_tampered_classification_detected(evidence):
    """Recompute gate: editing the recorded verdict without touching facts is tampering."""
    proof = incident_proof()
    proof['classification'] = 'clean-control'  # impossible lie
    (evidence[0] / 'proof-incident.json').write_text(json.dumps(proof))
    code, lines = verify(str(evidence[0]), str(evidence[1]))
    assert code == 2
    assert any('recompute' in l for l in lines)


def test_tampered_facts_detected(evidence):
    """Flipping a defect assertion in facts changes the recomputed verdict — caught."""
    proof = incident_proof()
    proof['facts']['defect_assertions'] = [True, True, True]  # pretends defects absent
    (evidence[0] / 'proof-incident.json').write_text(json.dumps(proof))
    code, lines = verify(str(evidence[0]), str(evidence[1]))
    assert code in (2, 3)
    assert any('recompute' in l or 'incident-pins' in l for l in lines)


def test_hash_mismatch_within_proof_invalid(evidence):
    proof = control_proof()
    proof['launcher_sha256_post'] = 'b' * 64
    (evidence[1] / 'proof-control.json').write_text(json.dumps(proof))
    code, lines = verify(str(evidence[0]), str(evidence[1]))
    assert code == 2
    assert any('hashes' in l for l in lines)


def test_cross_run_hash_mismatch_invalid(evidence):
    """Different launcher hashes across the pair — different binaries or machines."""
    proof = control_proof()
    proof['launcher_sha256_pre'] = proof['launcher_sha256_post'] = 'c' * 64
    (evidence[1] / 'proof-control.json').write_text(json.dumps(proof))
    code, lines = verify(str(evidence[0]), str(evidence[1]))
    assert code == 2
    assert any('hashes' in l and 'pair' in l for l in lines)


def test_cross_run_launcher_path_mismatch(evidence):
    proof = control_proof()
    proof['launcher'] = 'C:\\other\\Start-HerdrAppTeam.ps1'
    (evidence[1] / 'proof-control.json').write_text(json.dumps(proof))
    code, lines = verify(str(evidence[0]), str(evidence[1]))
    assert code == 2


def test_empty_command_log_invalid(evidence):
    proof = incident_proof()
    proof['command_log'] = []
    (evidence[0] / 'proof-incident.json').write_text(json.dumps(proof))
    code, _ = verify(str(evidence[0]), str(evidence[1]))
    assert code == 2


def test_facts_log_inconsistency_invalid(evidence):
    """reached_incident true but no keep in the log — internally inconsistent."""
    proof = incident_proof()
    proof['command_log'] = [r for r in proof['command_log'] if 'terminal.keep' not in ' '.join(r['argv'])]
    (evidence[0] / 'proof-incident.json').write_text(json.dumps(proof))
    code, lines = verify(str(evidence[0]), str(evidence[1]))
    assert code == 2
    assert any('command-log' in l for l in lines)


def test_facts_sheet_missing_keys_invalid(evidence, tmp_path):
    bad = tmp_path / 'bad-facts.json'
    bad.write_text(json.dumps({'machine': 'x'}))
    code, lines = verify(str(evidence[0]), str(evidence[1]), str(bad))
    assert code == 2
    assert any('facts-sheet' in l for l in lines)


# ---------- observed failure: valid evidence, truthful negative (exit 3) ----------

def test_control_nonzero_exit_is_observed_failure_not_invalid(evidence):
    """Valid evidence recording a failed control: nonzero exit is consistently
    recorded everywhere — that is an honest negative, not missing evidence."""
    proof = control_proof()
    proof['launcher_exit'] = 1
    proof['launcher_error'] = 'something failed'
    proof['classification'] = 'unexpected-result'
    proof['facts']['launcher_error'] = True
    proof['facts']['exit_code'] = 1
    proof['facts']['safety_pins'] = [True, False, True]
    (evidence[1] / 'proof-control.json').write_text(json.dumps(proof))
    code, lines = verify(str(evidence[0]), str(evidence[1]))
    assert code == 3, lines
    assert any('OBSERVED-FAILURE' in l for l in lines)
    assert not any('EVIDENCE-INVALID' in l for l in lines)


def test_incident_unexpected_verdict_is_observed_failure(evidence):
    """Launcher fixed or harness drifted: evidence valid, verdict unexpected-result."""
    proof = incident_proof()
    proof['classification'] = 'unexpected-result'
    proof['facts']['defect_assertions'] = [True, True, True]
    (evidence[0] / 'proof-incident.json').write_text(json.dumps(proof))
    code, lines = verify(str(evidence[0]), str(evidence[1]))
    assert code == 3
    assert any('incident-pins' in l for l in lines)


def test_exit_code_field_inconsistency_invalid(evidence):
    proof = control_proof()
    proof['launcher_exit'] = 7  # contradicts facts exit_code 0
    (evidence[1] / 'proof-control.json').write_text(json.dumps(proof))
    code, lines = verify(str(evidence[0]), str(evidence[1]))
    assert code == 2


# ---------- documented limits ----------

def test_documented_inability_is_in_the_cli():
    doc = verify_proof_pair.__doc__
    assert 'cannot prove' in doc.lower() or 'CANNOT prove' in doc
    assert 'never claims a Windows pass' in doc
