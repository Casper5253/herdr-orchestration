import os

"""Q-2583 executable replay — 23 Dec hx reset 7/7 failure, against main b019ed1c.

SYNTHETIC REPLAY: every provider behavior here is scripted in the fake host —
nothing about real Codex/Devin/OpenCode behavior is assumed. What is real is the
code under test: `Controller.reset` entry point, the lease reservation/guard logic,
`HerdrHost.send_slash` staging/verification logic, and the CLI wiring. Tests named
`test_replay_*` document the incident by FAILING against the desired correct
behavior; tests named `test_pin_*` PASS, pinning behavior that is already safe or
documenting structural facts. Run: pytest tests/test_q2583_reset_replay.py -x -q
"""

import json

import pytest

from hx import __main__ as cli
from hx import context, host, ledger, usage


def make_controller(tmp_path, monkeypatch, agents, script):
    """agents: {name: raw-member-dict}; script: fn(argv) -> (returncode, stdout)."""
    monkeypatch.setenv('HX_CONTEXT_RESETS_PATH', str(tmp_path / 'context-resets.json'))
    monkeypatch.setenv('HX_PROJECT_ROOT', str(tmp_path))
    monkeypatch.setenv('HERDR_ENV', '1')
    monkeypatch.setenv('HERDR_PANE_ID', 'sender-pane')
    monkeypatch.setenv('HC_TERMINAL_ID', 'self-term')  # exercise HcHost — the incident host (hc terminal staging logic)
    # hc executable must merely exist for tool_path(); every invocation is intercepted below
    bindir = tmp_path / 'bin'
    bindir.mkdir(exist_ok=True)
    hc = bindir / 'hc'
    hc.write_text('#!/bin/sh\nexit 99\n')
    hc.chmod(0o755)
    monkeypatch.setenv('PATH', str(bindir) + ':' + os.environ.get('PATH', ''))
    policy = {'team_prefix': 'dev-', 'context_limits': {'model': 200000},
              'context': {'verification_timeout_seconds': 0.05, 'compact_wait_seconds': 0}}
    monkeypatch.setattr(usage, 'load_policy', lambda: policy)
    monkeypatch.setattr(context, 'POLL_INTERVAL_SECONDS', 0.005)
    members = {n: host.member(raw) for n, raw in agents.items()}
    monkeypatch.setattr(context, 'agent_info', lambda name: dict(members[name]))
    sent = []

    def fake_run(argv, **kw):
        sent.append(list(argv))
        rc, out = script(list(argv))
        return type('Result', (), {'returncode': rc, 'stdout': out, 'stderr': ''})()

    monkeypatch.setattr(host.spawn, 'run', fake_run)
    led = ledger.Ledger(repo_root=tmp_path, ledger_path=tmp_path / 'ledger.json',
                        lock_path=tmp_path / 'lock', leases_path=tmp_path / 'leases.json')
    controller = context.Controller(led, policy)
    return controller, sent, members


def seat(name, kind, status='idle', session='old', pane='pane-1'):
    return {'name': name, 'pane_id': pane, 'agent': kind, 'agent_status': status,
            'agent_session': {'value': session} if session else {}, 'cwd': '/tmp'}



def detail_for(address):
    """Minimal hc terminal detail satisfying own()/member validation."""
    role = 'lead' if address == 'self-term' else address.removeprefix('pane-')
    return json.dumps({
        'address': address, 'pid': os.getpid(), 'state': 'running',
        'labels': {'team': 'dev', 'role': role},
        'status': {'state': 'idle', 'app': 'opencode' if 'opencode' in address else ''},
    })


OC_COMPOSER_EMPTY = '┃\n┃\nBuild 4s\n'  # identifiable empty composer: holds '', not the command


def script_accept(argv):
    """Fake host where every key lands and the composer verifiably clears."""
    if argv[1:2] == ['keys']:
        return 0, '{}'
    if argv[1:2] == ['get']:
        return 0, detail_for(argv[2])
    if argv[1:2] == ['read']:
        return 0, json.dumps({'text': OC_COMPOSER_EMPTY, 'complete': True})
    return 0, '{}'



DEVIN_COMPOSER_EMPTY = 'some earlier output\n❭\n──────────────\n'  # empty devin composer, verifiably clear


def script_accept_devin(argv):
    """Fake host for a Devin pane: keys land, devin-format composer verifiably clears."""
    if argv[1:2] == ['keys']:
        return 0, '{}'
    if argv[1:2] == ['get']:
        return 0, detail_for(argv[2])
    if argv[1:2] == ['read']:
        return 0, json.dumps({'text': DEVIN_COMPOSER_EMPTY, 'complete': True})
    return 0, '{}'


def script_transport_fail(argv):
    """Fake host where the terminal never takes the keys at all."""
    if argv[1:2] == ['keys']:
        return 1, ''
    if argv[1:2] == ['get']:
        return 0, detail_for(argv[2])
    return 0, '{}'


def script_no_evidence(argv):
    """Fake host where keys go out but the screen never yields composer evidence."""
    if argv[1:2] == ['keys']:
        return 0, '{}'
    if argv[1:2] == ['get']:
        return 0, detail_for(argv[2])
    if argv[1:2] == ['read']:
        return 0, json.dumps({'text': 'totally blank screen\n', 'complete': True})
    return 0, '{}'


# ---------- incident replays (FAILING — they assert the correct behavior) ----------

def test_replay_codex_reset_types_slash_new(tmp_path, monkeypatch):
    """REPLAY case 1 — incident: Codex 'not configured', manual /new enter enter worked.

    Desired correct behavior: hx reset dev-codex types /new and verifies. Actual on
    b019ed1c: RESET_COMMANDS (context.py:46) has no codex entry — reset raises before
    the lease and before a single key. This test FAILS, demonstrating the defect.
    """
    controller, sent, _ = make_controller(tmp_path, monkeypatch, {
        'dev-codex': seat('dev-codex', 'codex')}, script_accept)
    result = controller.reset('dev-codex')  # raises ValueError here — replay stops
    assert result['action'] == 'reset-verified'
    assert result['command'] == '/new'


def test_replay_devin_failure_kinds_are_distinguishable(tmp_path, monkeypatch):
    """REPLAY case 2 — incident: Devin 'keys not accepted'.

    Two physically different failures — transport refusal vs missing composer
    evidence — must produce distinguishable errors so operators know whether to
    retry keys or inspect the pane. Actual on b019ed1c: both collapse into the
    identical string 'host did not accept the reset keys'. FAILS by equality.
    """
    errors = []
    for i, script in enumerate((script_transport_fail, script_no_evidence)):
        sub = tmp_path / ('case%d' % i)
        sub.mkdir()
        controller, sent, _ = make_controller(sub, monkeypatch, {
            'dev-devin': seat('dev-devin', 'devin', pane='pane-d')}, script)
        with pytest.raises(RuntimeError) as excinfo:
            controller.reset('dev-devin')
        errors.append(str(excinfo.value))
    assert errors[0] != errors[1], (
        'transport failure and verification failure are indistinguishable: ' + errors[0])


def test_replay_opencode_idle_reset_verifies(tmp_path, monkeypatch):
    """REPLAY case 3 — incident: OpenCode 'outcome unknown' though the reset worked.

    SYNTHETIC provider behavior labeled: per context.py's own docstring, OpenCode
    keeps the pre-reset session id until its first message; an idle worker sends
    none, so the scripted pane keeps session 'old' even though keys were accepted.
    Desired correct behavior: an accepted, verifiably-submitted reset is not
    reported 'outcome unknown'. FAILS: verification demands a new session id that
    cannot arrive for an idle worker.
    """
    controller, sent, _ = make_controller(tmp_path, monkeypatch, {
        'dev-opencode': seat('dev-opencode', 'opencode', pane='pane-o')}, script_accept)
    result = controller.reset('dev-opencode')  # raises 'outcome unknown' here
    assert result['action'] == 'reset-verified'


def test_replay_devin_without_reported_session_can_never_verify(tmp_path, monkeypatch):
    """REPLAY case 4 — structural: pane-stable Devin session identity.

    HYPOTHESIS labeled synthetic: when the Devin seat reports no agent_session,
    _session falls back to 'devin-pane:<address>' (context.py) — constant across a
    reset — so the new-session-id proof can never arrive even when keys are
    accepted and the composer verifiably clears. FAILS demonstrating the defect.
    """
    controller, sent, _ = make_controller(tmp_path, monkeypatch, {
        'dev-devin': seat('dev-devin', 'devin', session=None, pane='pane-d2')}, script_accept_devin)
    result = controller.reset('dev-devin')  # raises 'outcome unknown'
    assert result['action'] == 'reset-verified'


# ---------- pins (PASSING — behavior that is already safe, or structural facts) ----------

def test_pin_wedge_blocks_reservation_retry(tmp_path, monkeypatch):
    """PIN: after an unverified failure, a second reset is refused inside the lease.

    This wedge is safe-by-design — it prevents double resets — and is the 7/7
    multiplier from the incident. Pinned as correct per-seat behavior.
    """
    controller, sent, _ = make_controller(tmp_path, monkeypatch, {
        'dev-opencode': seat('dev-opencode', 'opencode', pane='pane-o')}, script_accept)
    with pytest.raises(RuntimeError, match='outcome unknown'):
        controller.reset('dev-opencode')
    keys_before = len([a for a in sent if a[1:2] == ['keys']])
    with pytest.raises(RuntimeError, match='reservation blocks another send'):
        controller.reset('dev-opencode')
    keys_after = len([a for a in sent if a[1:2] == ['keys']])
    assert keys_after == keys_before  # blocked before any key went out


def test_pin_reservation_retry_verifies_when_session_changes(tmp_path, monkeypatch):
    """PIN: stale-evidence escape — a seat whose session did change verifies cleanly.

    If the provider session eventually rolls over, the next reset attempt observes
    the change inside the reservation and returns reset-verified without sending
    new keys — the safe retry path working as designed.
    """
    controller, sent, members = make_controller(tmp_path, monkeypatch, {
        'dev-opencode': seat('dev-opencode', 'opencode', pane='pane-o')}, script_accept)
    with pytest.raises(RuntimeError, match='outcome unknown'):
        controller.reset('dev-opencode')
    members['dev-opencode'] = host.member(seat('dev-opencode', 'opencode', session='new', pane='pane-o'))
    monkeypatch.setattr(context, 'agent_info', lambda name: dict(members[name]))
    keys_before = len([a for a in sent if a[1:2] == ['keys']])
    result = controller.reset('dev-opencode')
    assert result['action'] == 'reset-verified'
    assert result['new_session_id'] == 'new'
    keys_after = len([a for a in sent if a[1:2] == ['keys']])
    assert keys_after == keys_before  # verified without resending keys


def test_pin_busy_refusal_happens_before_keys(tmp_path, monkeypatch):
    """PIN: a non-idle seat is refused before any key — busy refusal is safe."""
    controller, sent, _ = make_controller(tmp_path, monkeypatch, {
        'dev-opencode': seat('dev-opencode', 'opencode', status='working', pane='pane-o')}, script_accept)
    with pytest.raises(ValueError, match='not idle'):
        controller.reset('dev-opencode')
    assert not [a for a in sent if a[1:2] == ['keys']]


def test_pin_reset_all_absent_single_agent_only():
    """PIN structural fact: there is no reset --all on b019ed1c — single positional
    agent only; batch behavior and any '--all skips busy' semantics do not exist yet.
    """
    src = open('hx/__main__.py').read()
    reset_block = src[src.index('add_parser("reset"'):][:400]
    assert '--all' not in reset_block
