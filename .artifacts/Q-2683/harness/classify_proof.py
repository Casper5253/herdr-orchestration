"""Q-2683 canonical proof classifier — the single source of truth for verdicts.

Portable (stdlib-only Python 3.x, runs on Windows and Linux): the PowerShell
runner invokes this script with the facts JSON on stdin and embeds the emitted
classification verbatim. Truth-table tests in tests/test_q2683_classification.py
exercise this exact logic — there is no second implementation to drift.

Facts shape:
  scenario            'incident' | 'control'
  preflight_passed    bool — isolation preflight ok
  reached_incident    bool — launcher drove the flow to the point under test
                        (incident: a terminal.keep for t42 was issued;
                         control: launcher completed the placement block)
  launcher_error      bool — launcher raised/exited nonzero anywhere
  defect_assertions   list[bool] — passed flags of assertions stating CORRECT
                        behavior (passed = correct behavior present = defect
                        NOT demonstrated; failed = defect demonstrated)
  safety_pins         list[bool] — passed flags of invariants that must hold
  harness_internal_error  bool — runner/fake failure not attributable to the
                        launcher (unknown verb exit 3, seed corruption, ...)

Classification:
  clean-control                     control, everything correct, all pins hold
  expected-incident-reproduction    incident, reached, every defect assertion
                                    FAILED (defects demonstrated), all pins pass
  infrastructure-failure            preflight failed, harness internal error, or
                                    launcher never reached the point under test
  unexpected-result                 anything else: defects absent (fixed?),
                                    pins failing (launcher harmful), control
                                    incomplete — always requires human review
"""

import json
import sys


def classify(facts):
    reasons = []
    if not facts.get('preflight_passed'):
        return 'infrastructure-failure', ['isolation preflight failed']
    if not facts.get('exit_evidence_valid'):
        # Q-2689: without valid native exit evidence nothing else can be
        # trusted — a missing or stale $LASTEXITCODE must never pass as a
        # clean run. Absent key (older runner) is treated as invalid.
        return 'infrastructure-failure', ['native exit evidence missing or invalid — outcome unknowable']
    if facts.get('harness_internal_error'):
        return 'infrastructure-failure', ['harness internal error (fake-host gap or seed corruption)']
    if not facts.get('reached_incident'):
        reasons.append('launcher never reached the point under test')
        if facts.get('launcher_error'):
            reasons.append('launcher died early — harness gap or environment, not the incident')
        return 'infrastructure-failure', reasons

    defects = list(facts.get('defect_assertions') or [])
    pins = list(facts.get('safety_pins') or [])
    demonstrated = [not p for p in defects]  # failed correct-behavior assertion = defect present
    pins_ok = all(pins) and len(pins) > 0

    if facts.get('scenario') == 'control':
        if facts.get('launcher_error'):
            return 'unexpected-result', ['control scenario errored — harness cannot express a healthy run']
        if pins_ok:
            return 'clean-control', ['healthy run completed, all health assertions pass']
        return 'unexpected-result', ['control incomplete or health assertions failing — harness defect suspected']

    # incident scenario
    if not pins_ok:
        return 'unexpected-result', ['safety pins failing — launcher is actively harmful beyond the known defects']
    if all(demonstrated) and len(demonstrated) > 0:
        return 'expected-incident-reproduction', ['every defect assertion failed as designed; pins hold']
    if any(demonstrated):
        return 'unexpected-result', ['only some defects demonstrated — launcher behavior changed or harness drifted']
    return 'unexpected-result', ['no defect demonstrated — launcher may have been fixed; update expectations']


def main():
    facts = json.load(sys.stdin)
    classification, reasons = classify(facts)
    json.dump({'classification': classification, 'reasons': reasons}, sys.stdout)


if __name__ == '__main__':
    main()
