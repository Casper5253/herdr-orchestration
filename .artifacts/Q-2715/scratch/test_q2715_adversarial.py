"""Q-2715 adversarial probes against the exact Q-2692 verifier (post-Q-2707).

Each probe builds synthetic paired evidence violating one aspect of the stated
proof contract, runs the real verify(), and asserts the contract outcome
(exit 2 invalid evidence). FAILING probes are measured reproductions: the
verifier incorrectly accepts (0) or misroutes (3). Scratch only.
"""
import copy
import json
import sys

import pytest

sys.path.insert(0, '.artifacts/Q-2692')
sys.path.insert(0, 'tests')
import verify_proof_pair
from test_q2692_verify_pair import incident_proof, control_proof

verify = verify_proof_pair.verify


@pytest.fixture
def pair(tmp_path):
    inc = tmp_path / 'incident'
    con = tmp_path / 'control'
    inc.mkdir()
    con.mkdir()
    (inc / 'proof-incident.json').write_text(json.dumps(incident_proof()))
    (con / 'proof-control.json').write_text(json.dumps(control_proof()))
    return inc, con


def rewrite(path, mutate):
    proof = json.loads(path.read_text())
    mutate(proof)
    path.write_text(json.dumps(proof))


# 1. keep row exit nonzero — the silent-success signature of the incident is
#    inverted; row exit codes are core evidence shape.
def test_probe_keep_row_exit_nonzero(pair):
    inc, con = pair
    rewrite(inc / 'proof-incident.json', lambda p: [
        r.update({'exit': 1}) for r in p['command_log'] if 'terminal.keep' in r['argv']])
    code, lines = verify(str(inc), str(con))
    assert code == 2, f'exit {code}: {lines}'


# 2. row order scrambled — keep before the focus it answers to.
def test_probe_row_order_scrambled(pair):
    inc, con = pair
    def scramble(p):
        rows = p['command_log']
        keep = next(r for r in rows if 'terminal.keep' in r['argv'])
        rows.remove(keep)
        rows.insert(0, keep)
    rewrite(inc / 'proof-incident.json', scramble)
    code, lines = verify(str(inc), str(con))
    assert code == 2, f'exit {code}: {lines}'


# 3. mismatched task identity across the pair — proofs from different runs/tasks.
def test_probe_task_mismatch(pair):
    inc, con = pair
    rewrite(con / 'proof-control.json', lambda p: p.update({'task': 'Q-9999'}))
    code, lines = verify(str(inc), str(con))
    assert code == 2, f'exit {code}: {lines}'


# 4. facts record invalid exit evidence — nothing proven about placement;
#    contract exit 2 (invalid evidence), not 3 (observed failure).
def test_probe_invalid_exit_evidence_routing(pair):
    inc, con = pair
    def bad(p):
        p['facts']['exit_evidence_valid'] = False
        p['facts']['exit_code'] = None
        p['launcher_exit'] = None
        p['classification'] = 'infrastructure-failure'
        p['classification_reasons'] = ['native exit evidence absent']
    rewrite(con / 'proof-control.json', bad)
    code, lines = verify(str(inc), str(con))
    assert code == 2, f'exit {code} — invalid evidence misrouted: {lines}'


# 5. unrelated terminal mutation rows inside the control log — behavioral
#    shape beyond the scenario contract is never examined.
def test_probe_unrelated_terminal_mutation(pair):
    inc, con = pair
    def add(p):
        p['command_log'].append({'tool': 'herdr-app', 'argv': ['do', 'terminal.kill', '--terminal', 't99'],
                                 'exit': 0, 'at': '2026-12-24T00:00:01Z'})
    rewrite(con / 'proof-control.json', add)
    code, lines = verify(str(inc), str(con))
    assert code == 2, f'exit {code}: {lines}'


# 6. swapped scenario files — incident dir holds the control proof and vice versa.
def test_probe_swapped_scenarios(pair):
    inc, con = pair
    a = (inc / 'proof-incident.json').read_text()
    b = (con / 'proof-control.json').read_text()
    (inc / 'proof-incident.json').write_text(b)
    (con / 'proof-control.json').write_text(a)
    code, lines = verify(str(inc), str(con))
    assert code == 2, f'exit {code}: {lines}'


# 7. duplicate keep rows — one success one failure, ambiguous incident evidence.
def test_probe_duplicate_conflicting_keeps(pair):
    inc, con = pair
    def dup(p):
        rows = p['command_log']
        keep = next(r for r in rows if 'terminal.keep' in r['argv'])
        evil = dict(keep)
        evil['exit'] = 1
        rows.insert(rows.index(keep) + 1, evil)
    rewrite(inc / 'proof-incident.json', dup)
    code, lines = verify(str(inc), str(con))
    assert code == 2, f'exit {code}: {lines}'


# 8. incident log rows from a different terminal set entirely (t42 nowhere,
#    foreign addresses) but focus/keep strings present — anchored substitution.
def test_probe_missing_incident_actor_rows(pair):
    inc, con = pair
    def strip_ls(p):
        # remove every herdr-app ls row — no polling evidence at all
        p['command_log'] = [r for r in p['command_log']
                            if not (r['tool'] == 'herdr-app' and r['argv'] == ['ls'])]
    rewrite(inc / 'proof-incident.json', strip_ls)
    rewrite(con / 'proof-control.json', strip_ls)
    code, lines = verify(str(inc), str(con))
    assert code == 2, f'exit {code}: {lines}'
