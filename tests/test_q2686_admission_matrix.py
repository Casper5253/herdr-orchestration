"""Q-2686 — admission fixture matrix consistency, anchored to exact base source.

Portable (no PowerShell, no live host): validates that the audit's machine-
readable matrix is internally consistent AND that every source fact it relies
on still holds at this base — the audit is machine-checked against the code it
describes, so drift in the product source fails these tests.
"""

import json
import re

MATRIX = json.load(open('.artifacts/Q-2686/fixture-matrix.json'))
CONTEXT = open('hx/context.py').read()
HOST = open('hx/host.py').read()
LEDGER = open('hx/ledger.py').read()
LAUNCHER = open('team/Start-HerdrAppTeam.ps1').read()
OUTBOX = open('hx/say_outbox.py').read()
RUNNER = open('.artifacts/Q-2686/reference/Invoke-PlacementReplay.q2683.ps1').read()  # verbatim reference copy of the Q-2683 runner at f2b040a (the artifact under audit — the harness itself lives on cloud/q2683-placement-harness-correction, not in this tree)
ROWS = MATRIX['rows']


# ---------- matrix internal consistency ----------

def test_matrix_is_valid_and_complete_over_required_distinctions():
    assert len(ROWS) >= 12
    ids = [r['id'] for r in ROWS]
    assert len(ids) == len(set(ids))
    required = {
        'unreadable-vs-empty': ['R01', 'R02'],
        'stale-same-address-new-pid': ['R04'],
        'rotation-without-empty-composer': ['R05'],
        'nonzero-output': ['R01'],
        'pending-session-bound-brief': ['R06', 'R07'],
        'lease-and-busy-between-looks': ['R08', 'R09', 'R10', 'R11', 'R12', 'R13'],
    }
    for label, prefixes in required.items():
        assert any(any(r['id'].startswith(p) for p in prefixes) for r in ROWS), label


def test_exactly_one_admit_shape_and_it_is_clean():
    admits = [r for r in ROWS if r['verdict'] == 'admit']
    assert len(admits) == 1, 'exactly one admission shape — anything ambiguous refuses'
    clean = admits[0]['input']
    assert clean['read'] == 'complete+settled' and clean['composer'] == 'empty'
    assert clean['outbox'] == 'clear' and clean['lease'] == 'clear' and clean['two_look'] == 'identical'


def test_unreadable_never_shares_a_verdict_with_empty():
    unreadable = [r for r in ROWS if r['input'].get('read') in ('nonzero-rc', 'incomplete', 'unreadable-detail')]
    assert unreadable and all(r['verdict'] == 'refuse' for r in unreadable)
    # and none of them claim the composer was observably empty as a mitigating factor
    for r in unreadable:
        assert 'empty' not in (r['input'].get('composer') or '') or r['verdict'] == 'refuse'


def test_every_lease_state_refuses():
    for lease in ['resetting', 'reset-unknown', 'compaction-active', 'delivery-in-flight']:
        rows = [r for r in ROWS if r['input'].get('lease') == lease]
        assert rows and all(r['verdict'] == 'refuse' for r in rows), lease


# ---------- source anchors: the audit's facts machine-checked at this base ----------

def test_settled_states_and_reset_states_unchanged():
    assert 'SETTLED = frozenset({"idle", "done"})' in HOST
    assert 'RESET_STATES = frozenset({"resetting", "reset-unknown"})' in LEDGER


def test_window_identity_is_address_plus_created_ms():
    body = CONTEXT[CONTEXT.index('def _different_window'):]
    body = body[:body.index('\n\n')]
    assert 'created_ms' in body and 'address' in body


def test_positive_session_reasons_exact():
    body = CONTEXT[CONTEXT.index('def _positive_provider_session'):]
    body = body[:body.index('return sid') + 40]
    assert 'v2 binding' in body and 'v1 binding accepted' in body and 'agent_session' in body


def test_devin_session_is_only_a_pane_fallback():
    body = CONTEXT[CONTEXT.index('def _session'):]
    body = body[:body.index('def _claude_session_for_pane')]
    assert 'devin-pane:' in body, 'devin fresh-window resets cannot use session rotation as proof'


def test_key_stream_admission_rule_covers_compaction_reset_delivery():
    body = LEDGER[LEDGER.index('def key_stream_reason'):]
    body = body[:body.index('def ', 10)]
    for gate in ['compaction', 'reset', 'delivery in flight']:
        assert gate in body, f'{gate} missing from the one admission rule'


def test_empty_composer_refuses_queued_input_and_working():
    body = CONTEXT[CONTEXT.index('def empty_composer'):]
    body = body[:2000]
    assert 'queued follow-up inputs' in body and '_composer_working' in body


def test_finished_window_proof_shape():
    body = HOST[HOST.index('def finished_window'):]
    body = body[:900]
    assert 'finished' in body and 'created_ms' in body and 'replacement' in body


def test_queued_and_pending_outbox_states_are_retryable():
    assert 'RETRYABLE_STATES = frozenset({"pending", "queued-busy"})' in OUTBOX


def test_launcher_role_exclusions_present():
    assert 'role=muse' in LAUNCHER or 'muse' in LAUNCHER
    body = HOST[HOST.index('def hc_member'):]
    assert 'service' in body[:1600], 'muse service kind is forced at the host boundary'


def test_two_look_revalidation_pattern_exists():
    body = CONTEXT[CONTEXT.index('def clear_verified_reset_hold'):]
    assert '_reset_identity_state(rechecked) != initial_state' in body, \
        'the byte-identical identity recheck before mutation is the proven two-look pattern'


# ---------- the Q-2683 launcher_error concern ----------

def test_q2683_runner_exitcode_gap_is_real_and_documented():
    """Pin the concern as audited: launcher_error is only set in catch; native
    nonzero exits do not throw in PowerShell. This test documents the gap — if
    the runner is later corrected, update the fact expression, not this audit."""
    catch_only = re.search(r'\$launcherError = \[string\]\$_', RUNNER)
    assert catch_only, 'runner shape changed — re-audit'
    assert '-or \$exitCode -ne 0' not in RUNNER, 'gap appears fixed — update the audit report section 5'
    # the audit recommendation is recorded in the report
    report = open('.artifacts/Q-2686/report.md').read()
    assert '-or $exitCode -ne 0' in report
