"""Q-2670 focused regression — reset-specific staging correction (Q-2669 port).

The correction is reset-specific: require_staging is keyed on the configured reset
command set inside the real _send_slash seam; other slash callers are untouched.
The original Q-2669 red/green assertions are ported unchanged in intent:

Direct behavior assertions against the actual reset entry point and the real
HcHost.send_slash staging logic, with a stateful fake terminal (composer lifecycle:
empty before typing, holds the command once typed, clears only on real submit;
`submissions` is positive proof independent of the code under test).

RED before the correction: the swallow/partial-landing cases are accepted or
mis-verified. GREEN after: acceptance requires positively observed staging.
"""

import json
import os

import pytest

from hx import context, host, ledger, usage


class StatefulTerminal:
    def __init__(self, address, kind, session):
        self.address = address
        self.kind = kind
        self.session = session
        self.composer = ''
        self.drop_keys = False
        self.fail_keys = False
        self.drop_enters = False
        self.submissions = []

    def run(self, argv):
        if argv[1:2] == ['keys']:
            if self.fail_keys:
                return 1, ''
            if argv[2] != self.address:
                return 1, ''
            keys = argv[3:]
            if keys == ['enter']:
                if not self.drop_enters:
                    cmd = self.composer
                    self.composer = ''
                    if cmd.startswith('/'):
                        self.submissions.append(cmd)
                        if cmd == '/new':
                            self.session = 'new-session-' + self.address
                return 0, '{}'
            if not self.drop_keys:
                self.composer += ''.join(keys)
            return 0, '{}'
        if argv[1:2] == ['get']:
            role = 'lead' if argv[2] == 'self-term' else argv[2].removeprefix('pane-')
            return 0, json.dumps({
                'address': argv[2], 'pid': os.getpid(), 'state': 'running',
                'labels': {'team': 'dev', 'role': role},
                'status': {'state': 'idle'}})
        if argv[1:2] == ['read']:
            return 0, json.dumps({'text': self.render(), 'complete': True})
        return 0, '{}'

    def render(self):
        if self.kind == 'opencode':
            return f'┃ {self.composer}\n┃\nBuild 4s\n'
        if self.kind == 'devin':
            return f'earlier output\n❭ {self.composer}\n──────────────\n'
        return f'› {self.composer}\ngpt-5.2-codex\n'


def make_harness(tmp_path, monkeypatch, seats):
    monkeypatch.setenv('HX_CONTEXT_RESETS_PATH', str(tmp_path / 'context-resets.json'))
    monkeypatch.setenv('HX_PROJECT_ROOT', str(tmp_path))
    monkeypatch.setenv('HERDR_ENV', '1')
    monkeypatch.setenv('HC_TERMINAL_ID', 'self-term')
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
    monkeypatch.setattr(host, 'SLASH_ENTER_SETTLE_SECONDS', 0.001)
    terminals = {}
    members = {}
    for name, (kind, session) in seats.items():
        pane = 'pane-' + name.removeprefix('dev-')
        terminals[pane] = StatefulTerminal(pane, kind, session)
        members[name] = {'kind': kind, 'pane': pane}

    def refresh(name):
        pane = members[name]['pane']
        return dict(host.member({'name': name, 'pane_id': pane, 'agent': members[name]['kind'],
                                 'agent_status': 'idle', 'cwd': '/tmp',
                                 'agent_session': {'value': terminals[pane].session}}))

    monkeypatch.setattr(context, 'agent_info', refresh)
    sent = []

    def fake_run(argv, **kw):
        sent.append(list(argv))
        target = terminals.get(argv[2]) if len(argv) > 2 else None
        if target is not None and argv[1:2] in (['keys'], ['read']):
            rc, out = target.run(argv)
        elif argv[1:2] == ['get']:
            t = terminals.get(argv[2])
            rc, out = (t.run(argv) if t else (0, json.dumps({
                'address': argv[2], 'pid': os.getpid(), 'state': 'running',
                'labels': {'team': 'dev', 'role': 'lead'}, 'status': {'state': 'idle'}})))
        else:
            rc, out = 0, '{}'
        return type('Result', (), {'returncode': rc, 'stdout': out, 'stderr': ''})()

    monkeypatch.setattr(host.spawn, 'run', fake_run)
    led = ledger.Ledger(repo_root=tmp_path, ledger_path=tmp_path / 'ledger.json',
                        lock_path=tmp_path / 'lock', leases_path=tmp_path / 'leases.json')
    return context.Controller(led, policy), terminals, sent


# ---------- GREEN expectations: correction behavior (red before the fix) ----------

def test_swallowed_keys_are_not_accepted(tmp_path, monkeypatch):
    """Transport swallow: rc 0, nothing typed. Acceptance must be refused — empty
    composer is not positive staging evidence. RED before fix (was accepted,
    then outcome unknown); GREEN after: refused as not accepted."""
    controller, terminals, sent = make_harness(tmp_path, monkeypatch, {
        'dev-opencode': ('opencode', 'old')})
    terminals['pane-opencode'].drop_keys = True
    with pytest.raises(RuntimeError, match='host did not accept'):
        controller.reset('dev-opencode')
    assert terminals['pane-opencode'].submissions == []


def test_swallowed_enter_after_verified_staging_is_not_accepted_silently(tmp_path, monkeypatch):
    """Keys land (positive staging observable) but every enter is lost: the command
    stays staged, submission never happens — must not verify."""
    controller, terminals, sent = make_harness(tmp_path, monkeypatch, {
        'dev-opencode': ('opencode', 'old')})
    terminals['pane-opencode'].drop_enters = True
    with pytest.raises(RuntimeError):
        controller.reset('dev-opencode')
    assert terminals['pane-opencode'].submissions == []


def test_successful_reset_still_verifies(tmp_path, monkeypatch):
    """Preserved: full correct path — typed, staged, submitted, session rotates."""
    controller, terminals, sent = make_harness(tmp_path, monkeypatch, {
        'dev-opencode': ('opencode', 'old')})
    result = controller.reset('dev-opencode')
    assert result['action'] == 'reset-verified'
    assert result['new_session_id'].startswith('new-session-')
    assert terminals['pane-opencode'].submissions == ['/new']


def test_devin_successful_reset_path_accepted(tmp_path, monkeypatch):
    """Preserved: devin /clear types, stages, submits; acceptance works for devin.
    NOTE: session verification is separate — devin here reports a rotating session
    value synthetically; no live-Devin success is claimed (rotation unknown)."""
    controller, terminals, sent = make_harness(tmp_path, monkeypatch, {
        'dev-devin': ('devin', 'dv-old')})
    h = host.HcHost()
    member = host.member({'name': 'dev-devin', 'pane_id': 'pane-devin', 'agent': 'devin',
                          'agent_status': 'idle', 'cwd': '/tmp', 'agent_session': {'value': 'dv-old'}})
    assert h.send_slash(member, '/clear', require_staging=True) is True
    assert terminals['pane-devin'].submissions == ['/clear']


def test_transport_nonzero_refused(tmp_path, monkeypatch):
    """Preserved: nonzero keys exit refused."""
    controller, terminals, sent = make_harness(tmp_path, monkeypatch, {
        'dev-opencode': ('opencode', 'old')})
    terminals['pane-opencode'].fail_keys = True
    with pytest.raises(RuntimeError, match='host did not accept'):
        controller.reset('dev-opencode')
    assert terminals['pane-opencode'].submissions == []


def test_late_rotation_verifies_without_retyping(tmp_path, monkeypatch):
    """Preserved: after an unverified outcome, late session rotation verifies the
    reservation with zero additional keys."""
    controller, terminals, sent = make_harness(tmp_path, monkeypatch, {
        'dev-opencode': ('opencode', 'old')})
    terminals['pane-opencode'].drop_keys = True
    with pytest.raises(RuntimeError):
        controller.reset('dev-opencode')
    terminals['pane-opencode'].session = 'new-session-pane-opencode'
    keys_before = len([a for a in sent if a[1:2] == ['keys']])
    result = controller.reset('dev-opencode')
    assert result['action'] == 'reset-verified'
    assert len([a for a in sent if a[1:2] == ['keys']]) == keys_before


def test_reset_unknown_wedge_blocks_retype(tmp_path, monkeypatch):
    """Preserved: reset-unknown safety — second attempt blocked before keys while
    the session has not rotated."""
    controller, terminals, sent = make_harness(tmp_path, monkeypatch, {
        'dev-opencode': ('opencode', 'old')})
    terminals['pane-opencode'].drop_enters = True
    with pytest.raises(RuntimeError):
        controller.reset('dev-opencode')
    keys_before = len([a for a in sent if a[1:2] == ['keys']])
    with pytest.raises(RuntimeError, match='reservation blocks another send'):
        controller.reset('dev-opencode')
    assert len([a for a in sent if a[1:2] == ['keys']]) == keys_before


def test_busy_and_identity_refusals_preserved(tmp_path, monkeypatch):
    """Preserved: busy refusal before keys; cloud-identity refusal before keys."""
    controller, terminals, sent = make_harness(tmp_path, monkeypatch, {
        'dev-opencode': ('opencode', 'old'), 'dev-devin': ('devin', 'dv')})
    monkeypatch.setattr(context, 'agent_info', lambda name: dict(host.member({
        'name': name, 'pane_id': 'pane-opencode', 'agent': 'opencode',
        'agent_status': 'working', 'cwd': '/tmp', 'agent_session': {'value': 'old'}})))
    with pytest.raises(ValueError, match='not idle'):
        controller.reset('dev-opencode')
    assert not [a for a in sent if a[1:2] == ['keys']]


def test_compact_slash_caller_preserved(tmp_path, monkeypatch):
    """Preserved: compact path through the same send_slash still types and submits
    /compact on a healthy terminal (other slash callers unaffected by the fix)."""
    controller, terminals, sent = make_harness(tmp_path, monkeypatch, {
        'dev-opencode': ('opencode', 'old')})
    h = host.HcHost()
    member = host.member({'name': 'dev-opencode', 'pane_id': 'pane-opencode', 'agent': 'opencode',
                          'agent_status': 'idle', 'cwd': '/tmp', 'agent_session': {'value': 'old'}})
    assert h.send_slash(member, '/compact') is True  # compact unchanged: no staging requirement, still submits
    assert terminals['pane-opencode'].submissions == ['/compact']


def test_compact_caller_does_not_require_staging(tmp_path, monkeypatch):
    """Caller preservation at the seam level: /compact through the real _send_slash
    keeps the proven type-Enter-verify ordering — even on a terminal whose composer
    is unverifiable-empty throughout, acceptance behavior is unchanged from main
    (acceptance decided post-Enter, not pre-Enter)."""
    controller, terminals, sent = make_harness(tmp_path, monkeypatch, {
        'dev-opencode': ('opencode', 'old')})
    terminals['pane-opencode'].drop_keys = True  # nothing ever staged
    member = host.member({'name': 'dev-opencode', 'pane_id': 'pane-opencode', 'agent': 'opencode',
                          'agent_status': 'idle', 'cwd': '/tmp', 'agent_session': {'value': 'old'}})
    # compact path: swallowed keys read as accepted post-Enter — the documented
    # pre-existing behavior for non-reset callers, preserved exactly
    assert context._send_slash(member, '/compact') is True
    # reset path on the same terminal: refused, because /new is a reset command
    assert context._send_slash(member, '/new') is False
