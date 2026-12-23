"""Q-2707 — verifier guard regressions. Red before the fix, green after.

Three defect classes proven against the exact CLI/library:
1. CLI flag parsing: the --facts value must not count as positional; missing
   values, unknown flags and duplicate flags are usage errors (exit 2).
2. launcher_exit missing/malformed must not pass when facts claim valid exit
   evidence: require a real integer (bool rejected) agreeing with facts.
3. malformed command-log rows must yield evidence-invalid, never an exception.
"""

import json
import subprocess
import sys

import pytest

sys.path.insert(0, '.artifacts/Q-2692')
import verify_proof_pair

verify = verify_proof_pair.verify
from test_q2692_verify_pair import incident_proof, control_proof, evidence  # noqa


def run_cli(*args):
    return subprocess.run([sys.executable, '.artifacts/Q-2692/verify_proof_pair.py', *map(str, args)],
                          capture_output=True, text=True)


# ---------- 1. CLI parsing ----------

def test_cli_facts_value_not_positional(evidence, tmp_path):
    sheet = tmp_path / 'facts.json'
    sheet.write_text(json.dumps({'machine': 'm', 'pinned_at': 't',
                                 'facts': {'terminal.keep': 'x', 'terminal.park': 'y', 'pane.focus': 'z'}}))
    out = run_cli(evidence[0], evidence[1], '--facts', sheet)
    assert out.returncode == 0, out.stdout + out.stderr


def test_cli_facts_missing_value_rejected(evidence):
    out = run_cli(evidence[0], evidence[1], '--facts')
    assert out.returncode == 2


def test_cli_unknown_flag_rejected(evidence):
    out = run_cli(evidence[0], evidence[1], '--bogus')
    assert out.returncode == 2


def test_cli_duplicate_facts_rejected(evidence, tmp_path):
    sheet = tmp_path / 'facts.json'
    sheet.write_text(json.dumps({'machine': 'm', 'pinned_at': 't',
                                 'facts': {'terminal.keep': 'x', 'terminal.park': 'y', 'pane.focus': 'z'}}))
    out = run_cli(evidence[0], evidence[1], '--facts', sheet, '--facts', sheet)
    assert out.returncode == 2


# ---------- 2. launcher_exit validation ----------

def test_missing_launcher_exit_is_invalid(evidence):
    proof = control_proof()
    del proof['launcher_exit']
    (evidence[1] / 'proof-control.json').write_text(json.dumps(proof))
    code, lines = verify(str(evidence[0]), str(evidence[1]))
    assert code == 2, lines


def test_bool_launcher_exit_rejected(evidence):
    proof = control_proof()
    proof['launcher_exit'] = False  # bool is an int subclass — must still reject
    proof['facts']['exit_code'] = 0
    (evidence[1] / 'proof-control.json').write_text(json.dumps(proof))
    code, lines = verify(str(evidence[0]), str(evidence[1]))
    assert code == 2, lines


def test_string_launcher_exit_rejected(evidence):
    proof = control_proof()
    proof['launcher_exit'] = '0'
    (evidence[1] / 'proof-control.json').write_text(json.dumps(proof))
    code, lines = verify(str(evidence[0]), str(evidence[1]))
    assert code == 2, lines


def test_bool_facts_exit_code_rejected(evidence):
    proof = control_proof()
    proof['facts']['exit_code'] = True
    proof['launcher_exit'] = 1
    (evidence[1] / 'proof-control.json').write_text(json.dumps(proof))
    code, lines = verify(str(evidence[0]), str(evidence[1]))
    assert code == 2, lines


# ---------- 3. malformed log rows ----------

def test_non_dict_log_row_is_invalid_not_raising(evidence):
    proof = incident_proof()
    proof['command_log'] = incident_proof()['command_log'] + ['not-a-dict']
    (evidence[0] / 'proof-incident.json').write_text(json.dumps(proof))
    code, lines = verify(str(evidence[0]), str(evidence[1]))
    assert code == 2
    assert any('command-log' in l for l in lines)


def test_non_list_argv_is_invalid_not_raising(evidence):
    proof = incident_proof()
    proof['command_log'] = incident_proof()['command_log'] + [{'tool': 'herdr-app', 'argv': 'ls', 'exit': 0}]
    (evidence[0] / 'proof-incident.json').write_text(json.dumps(proof))
    code, lines = verify(str(evidence[0]), str(evidence[1]))
    assert code == 2
    assert any('command-log' in l for l in lines)


def test_missing_tool_is_invalid_not_raising(evidence):
    proof = control_proof()
    proof['command_log'] = control_proof()['command_log'] + [{'argv': ['ls'], 'exit': 0}]
    (evidence[1] / 'proof-control.json').write_text(json.dumps(proof))
    code, lines = verify(str(evidence[0]), str(evidence[1]))
    assert code == 2


def test_non_string_argv_items_invalid(evidence):
    proof = incident_proof()
    proof['command_log'] = incident_proof()['command_log'] + [{'tool': 'herdr-app', 'argv': ['ls', {'nested': 1}], 'exit': 0}]
    (evidence[0] / 'proof-incident.json').write_text(json.dumps(proof))
    code, lines = verify(str(evidence[0]), str(evidence[1]))
    assert code == 2
