#!/usr/bin/env python3
"""Q-2692 portable paired placement-evidence verifier — read-only CLI.

Gates the two Windows evidence proofs produced by the Q-2683/Q-2689 harness
when they are supplied later. Never writes anything; never executes PowerShell;
never claims a Windows pass itself — it only judges whether the supplied
evidence, taken at face value, is present, internally consistent, untampered,
and shows the required outcome.

Usage:
    python verify_proof_pair.py INCIDENT CONTROL [--facts windows-facts.json]
        INCIDENT / CONTROL: a proof json file, or a directory containing
        proof-incident.json / proof-control.json respectively.
    Exit 0: evidence passes every gate.
    Exit 2: evidence absent, invalid, inconsistent or tampered — nothing is
            proven either way about the launcher.
    Exit 3: evidence is valid but records an OBSERVED FAILURE of the launcher
            or harness (a truthful negative result, not missing evidence).

Gates (each reported by id):
  presence        both proof files exist and parse as JSON objects
  scenario        scenario fields are exactly incident/control in the right files
  recompute       the canonical classifier verdict recomputed from proof.facts
                  matches the recorded classification — tampering detection
  exit-evidence   exit_evidence_valid true in both; control exit_code == 0,
                  incident nonzero — per the Q-2689 fail-closed contract
  control-pins    control classification is clean-control
  incident-pins   incident classification is expected-incident-reproduction
  hashes          launcher_sha256_pre == launcher_sha256_post within each proof
                  AND the same launcher hash across both proofs (same machine,
                  unmodified launcher)
  launcher-path   same launcher path recorded in both proofs
  command-log     non-empty in both; incident log carries the pane.focus/
                  terminal.keep sequence for the incident terminal; control log
                  carries a successful keep; consistency between the recorded
                  facts and the log (reached_incident matches keep presence)
  facts-sheet     optional but recommended: a pinned-facts JSON recorded on the
                  same machine — shape-checked only; the verifier CANNOT prove
                  the facts are true, only that they were pinned (documented).

What this cannot prove (read the report): that the Windows run ever happened,
that the machine was the builder's, that the fake host faithfully models the
real app, or that pinned facts are true. It proves only that IF the evidence
is genuine, it is complete and consistent and shows the required outcome.
"""

import json
import sys
from pathlib import Path

sys.dont_write_bytecode = True

# canonical classifier — the same file the runner uses, loaded by path
_CLASSIFIER = Path(__file__).resolve().parent.parent / 'Q-2683' / 'harness' / 'classify_proof.py'


def _load_classifier():
    import importlib.util
    spec = importlib.util.spec_from_file_location('classify_proof', _CLASSIFIER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.classify


def load_proof(path_or_dir, expect_name):
    path = Path(path_or_dir)
    if path.is_dir():
        path = path / expect_name
    if not path.is_file():
        return None, f'{path}: file absent'
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        return None, f'{path}: unreadable or invalid JSON ({exc})'
    if not isinstance(data, dict):
        return None, f'{path}: not a JSON object'
    return data, None


def join_argv(row):
    argv = row.get('argv')
    return ' '.join(str(a) for a in argv) if isinstance(argv, list) else ''


def check_proof_common(proof, scenario, errors, failures):
    """Evidence-validity gates shared by both proofs. Appends (id, detail)."""
    if not isinstance(proof.get('facts'), dict):
        errors.append(('recompute', 'facts block absent — cannot recompute the verdict'))
        return None
    facts = proof['facts']
    if facts.get('scenario') != scenario or proof.get('scenario') != scenario:
        errors.append(('scenario', f'scenario identity mismatch: proof says {proof.get("scenario")!r}, facts say {facts.get("scenario")!r}'))
    if not facts.get('exit_evidence_valid'):
        failures.append(('exit-evidence', 'native exit evidence invalid — the run itself records infrastructure-failure'))
    try:
        classify = _load_classifier()
        recomputed, _reasons = classify(facts)
    except Exception as exc:  # classifier itself broken — evidence cannot be judged
        errors.append(('recompute', f'canonical classifier failed to load/run: {exc}'))
        return None
    recorded = proof.get('classification')
    if recorded != recomputed:
        errors.append(('recompute', f'recorded classification {recorded!r} != recomputed {recomputed!r} — tampered or drifted evidence'))
    pre, post = proof.get('launcher_sha256_pre'), proof.get('launcher_sha256_post')
    if not pre or pre != post:
        errors.append(('hashes', f'launcher hash mismatch within proof: pre={pre!r} post={post!r}'))
    log = proof.get('command_log')
    if not isinstance(log, list) or not log:
        errors.append(('command-log', 'command log absent or empty — completeness unprovable'))
        log = []
    clean = []
    for i, row in enumerate(log):
        if not isinstance(row, dict):
            errors.append(('command-log', f'{scenario} log row {i} is not an object'))
            continue
        argv = row.get('argv')
        if not isinstance(row.get('tool'), str) or not isinstance(argv, list) or not all(isinstance(a, str) for a in argv):
            errors.append(('command-log', f'{scenario} log row {i} malformed — need string tool and string argv list'))
            continue
        clean.append(row)
    return recomputed, facts, clean


def verify(incident_src, control_src, facts_path=None):
    """Return (exit_code, report lines). Pure function — the CLI is a thin wrapper."""
    errors, failures, lines = [], [], []

    incident, err = load_proof(incident_src, 'proof-incident.json')
    if err:
        errors.append(('presence', 'incident ' + err))
    control, err = load_proof(control_src, 'proof-control.json')
    if err:
        errors.append(('presence', 'control ' + err))
    if errors:
        return 2, _render(errors, failures, lines)

    ic = check_proof_common(incident, 'incident', errors, failures)
    co = check_proof_common(control, 'control', errors, failures)

    if ic and co:
        (inc_verdict, inc_facts, inc_log), (con_verdict, con_facts, con_log) = ic, co

        # exit evidence per scenario
        if inc_facts.get('exit_evidence_valid') and not inc_facts.get('exit_code'):
            errors.append(('exit-evidence', 'incident exit code missing or zero — the incident must die nonzero'))
        if con_facts.get('exit_evidence_valid') and con_facts.get('exit_code') != 0:
            failures.append(('exit-evidence', f"control exit code {con_facts.get('exit_code')!r} — nonzero means failure evidence, never clean"))

        # required verdicts: absence = observed failure, not invalid evidence
        if con_verdict != 'clean-control':
            failures.append(('control-pins', f'control classified {con_verdict!r}, not clean-control'))
        if inc_verdict != 'expected-incident-reproduction':
            failures.append(('incident-pins', f'incident classified {inc_verdict!r}, not expected-incident-reproduction'))

        # cross-run consistency
        if incident.get('launcher') != control.get('launcher'):
            errors.append(('launcher-path', 'launcher paths differ across the pair — not one machine/run context'))
        if incident.get('launcher_sha256_pre') != control.get('launcher_sha256_pre'):
            errors.append(('hashes', 'launcher hashes differ across the pair — different binaries or different machines'))

        # command-log behavioral shape + fact/log consistency
        inc_joined = [join_argv(r) for r in inc_log]
        con_joined = [join_argv(r) for r in con_log]
        has_focus = any('pane.focus' in j and 't30' in j for j in inc_joined)
        has_keep = any('terminal.keep' in j and 't42' in j for j in inc_joined)
        if not (has_focus and has_keep):
            errors.append(('command-log', 'incident log lacks the pane.focus t30 / terminal.keep t42 sequence'))
        if bool(inc_facts.get('reached_incident')) != has_keep:
            errors.append(('command-log', 'reached_incident fact inconsistent with keep presence in log'))
        if not any('terminal.keep' in j and 't42' in j for j in con_joined):
            errors.append(('command-log', 'control log lacks terminal.keep for t42'))
        if not any(j == 'ls' or j.startswith('ls ') for j in inc_joined + con_joined):
            # ls rows are argv ['ls'] for herdr-app tool
            if not any(r.get('tool') == 'herdr-app' and join_argv(r) == 'ls' for r in inc_log + con_log):
                errors.append(('command-log', 'no herdr-app ls polling anywhere — logs implausible'))

        # exit-code evidence: real integers, agreeing with facts — bools rejected even though bool is int
        for label, proof, f in (('incident', incident, inc_facts), ('control', control, con_facts)):
            rec = proof.get('launcher_exit')
            fx = f.get('exit_code')
            if not f.get('exit_evidence_valid'):
                continue
            if not isinstance(rec, int) or isinstance(rec, bool):
                errors.append(('exit-evidence', f'{label}: launcher_exit {rec!r} missing or not a plain integer'))
            elif not isinstance(fx, int) or isinstance(fx, bool):
                errors.append(('exit-evidence', f'{label}: facts exit_code {fx!r} missing or not a plain integer'))
            elif fx != rec:
                errors.append(('exit-evidence', f'{label}: facts exit_code {fx!r} != recorded launcher_exit {rec!r}'))

    # optional pinned facts sheet — presence and shape only, truth unprovable
    if facts_path is not None:
        sheet, ferr = load_proof(facts_path, '')
        if ferr:
            errors.append(('facts-sheet', ferr))
        else:
            missing = [k for k in ('machine', 'pinned_at', 'facts') if k not in sheet]
            inner = sheet.get('facts') if isinstance(sheet.get('facts'), dict) else {}
            missing += [k for k in ('terminal.keep', 'terminal.park', 'pane.focus') if k not in inner]
            if missing:
                errors.append(('facts-sheet', f'pinned facts sheet missing keys: {missing}'))
            lines.append(('facts-sheet', 'shape present — truth of the pinned facts is NOT provable by this verifier'))

    return (2 if errors else 3 if failures else 0), _render(errors, failures, lines)


def _render(errors, failures, notes):
    out = []
    for gate, detail in errors:
        out.append(f'EVIDENCE-INVALID [{gate}] {detail}')
    for gate, detail in failures:
        out.append(f'OBSERVED-FAILURE [{gate}] {detail}')
    for gate, detail in notes:
        out.append(f'NOTE [{gate}] {detail}')
    if not out:
        out.append('PASS: evidence present, consistent, untampered; clean-control and expected-incident-reproduction both verified')
    return out


def main(argv):
    args, facts_path, bad = [], None, False
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == '--facts':
            if facts_path is not None or i + 1 >= len(argv) or argv[i + 1].startswith('--'):
                bad = True
                break
            facts_path = argv[i + 1]
            i += 2
        elif a.startswith('--'):
            bad = True
            break
        else:
            args.append(a)
            i += 1
    if bad or len(args) != 2:
        print(__doc__)
        return 2
    code, lines = verify(args[0], args[1], facts_path)
    for line in lines:
        print(line)
    return code


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
