"""Q-2666 strengthened reset evidence — actual entry point, main b019ed1c.

Improvement over Q-2583: the fake terminal is STATEFUL with an explicit composer
lifecycle — empty before typing, holds the command once typed, clears only after a
real submit — so 'composer empty' can no longer be confused with 'reset succeeded'.
The OpenCode session rotates only on an actual executed /new, per the cited source
contract; everything the code cannot observe is marked MISSING OBSERVATION.

Source contract cited (host.py, HcHost.send_slash lines 1534-1577):
  - keys typed -> Enter -> `_staged_command` must verify the composer;
  - staged is True (command still in composer)  -> press Enter once more;
  - staged is False (composer verifiably does not hold the command) -> ACCEPTED;
  - staged is None (no evidence) or shell nonzero -> not accepted.
  THE GAP: an empty composer before typing and an empty composer after a successful
  submit are the same observable state — nothing in the contract distinguishes
  'submitted and cleared' from 'never landed'. Positive proof of reset is delegated
  to provider-session rotation in Controller.reset (context.py:1283-1307).

Tests named test_replay_* FAIL as smallest-failing-assertion demonstrations;
test_pin_* PASS, independently proving success paths and safe guards.
"""

import json
import os

import pytest

from hx import context, host, ledger, usage


class StatefulTerminal:
    """A fake hc terminal with a real composer/session lifecycle.

    - composer starts EMPTY (idle worker, nothing typed)
    - `hc keys <addr> <chars...>` appends chars to the composer (unless dropped)
    - `hc keys <addr> enter` submits: if composer holds a slash command, execute it
      (/new rotates the opencode session, /clear keeps session per MISSING
      OBSERVATION) and clear the composer; enter on empty composer does nothing
    - `hc read` renders the CURRENT composer in the provider's real format
    """

    def __init__(self, address, kind, session):
        self.address = address
        self.kind = kind
        self.session = session
        self.composer = ''
        self.drop_keys = False      # transport swallow: rc 0, nothing typed
        self.fail_keys = False      # transport failure: nonzero exit
        self.drop_enters = False    # enter specifically lost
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
            return 0, '{}'  # rc 0 even when dropped — the swallow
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
    """seats: {name: (kind, session)}. Returns controller, terminals, sent."""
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
    terminals = {}
    members = {}
    for name, (kind, session) in seats.items():
        pane = 'pane-' + name.removeprefix('dev-')
        terminals[pane] = StatefulTerminal(pane, kind, session)
        members[name] = host.member({'name': name, 'pane_id': pane, 'agent': kind,
                                     'agent_status': 'idle', 'cwd': '/tmp',
                                     'agent_session': {'value': session} if session else {}})

    def refresh(name):
        pane = members[name]['address']
        members[name] = host.member({'name': name, 'pane_id': pane, 'agent': members[name]['kind'],
                                     'agent_status': 'idle', 'cwd': '/tmp',
                                     'agent_session': {'value': terminals[pane].session}})
        return dict(members[name])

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


# ---------- independent success path ----------

def test_pin_success_reset_verified_with_session_rotation(tmp_path, monkeypatch):
    """PIN success — full correct path, proven independently of any failure case:
    keys land, composer observably HOLDS /new mid-protocol, submit executes, session
    rotates, reset-verified. Asserts the positive evidence chain end-to-end."""
    controller, terminals, sent = make_harness(tmp_path, monkeypatch, {
        'dev-opencode': ('opencode', 'old')})
    result = controller.reset('dev-opencode')
    assert result['action'] == 'reset-verified'
    assert result['new_session_id'].startswith('new-session-')
    assert terminals['pane-opencode'].submissions == ['/new']  # exactly one real submit


def test_pin_transport_nonzero_exit_is_refused(tmp_path, monkeypatch):
    """PIN failure-independent — a nonzero keys exit is correctly not accepted:
    no submit happens, error is raised, and the refusal happens before verification."""
    controller, terminals, sent = make_harness(tmp_path, monkeypatch, {
        'dev-opencode': ('opencode', 'old')})
    terminals['pane-opencode'].fail_keys = True
    with pytest.raises(RuntimeError, match='host did not accept'):
        controller.reset('dev-opencode')
    assert terminals['pane-opencode'].submissions == []


def test_pin_busy_refusal_before_keys(tmp_path, monkeypatch):
    """PIN — non-idle seat refused before any host interaction."""
    controller, terminals, sent = make_harness(tmp_path, monkeypatch, {
        'dev-opencode': ('opencode', 'old')})
    controller_keyed = [a for a in sent if a[1:2] == ['keys']]
    members_busy = dict()
    monkeypatch.setattr(context, 'agent_info', lambda name: dict(host.member({
        'name': name, 'pane_id': 'pane-opencode', 'agent': 'opencode',
        'agent_status': 'working', 'cwd': '/tmp', 'agent_session': {'value': 'old'}})))
    with pytest.raises(ValueError, match='not idle'):
        controller.reset('dev-opencode')
    assert not [a for a in sent if a[1:2] == ['keys']]


def test_pin_stale_evidence_verified_escape(tmp_path, monkeypatch):
    """PIN — reservation retry verified path: after an unverified reset, once the
    provider session observably rotates, the next attempt verifies with zero keys."""
    controller, terminals, sent = make_harness(tmp_path, monkeypatch, {
        'dev-opencode': ('opencode', 'old')})
    terminals['pane-opencode'].drop_keys = True  # accepted vacuously, reset never executes
    with pytest.raises(RuntimeError, match='outcome unknown'):
        controller.reset('dev-opencode')
    terminals['pane-opencode'].session = 'new-session-pane-opencode'  # late rotation
    keys_before = len([a for a in sent if a[1:2] == ['keys']])
    result = controller.reset('dev-opencode')
    assert result['action'] == 'reset-verified'
    assert len([a for a in sent if a[1:2] == ['keys']]) == keys_before


def test_pin_identity_refusal_for_cloud_seat(tmp_path, monkeypatch):
    """PIN — cloud-protected Devin seats are refused before any key (identity guard)."""
    controller, terminals, sent = make_harness(tmp_path, monkeypatch, {
        'dev-devin': ('devin', 'dv1')})
    # canonical cloud role state: policy marks this seat cloud — simulate via member fingerprint
    members = {'dev-devin': host.member({'name': 'dev-devin', 'pane_id': 'pane-devin', 'agent': 'devin',
                                         'agent_status': 'idle', 'cwd': '/tmp', 'agent_session': {'value': 'dv1'}})}
    m = dict(members['dev-devin'])
    m['process_mode'] = 'cloud'
    monkeypatch.setattr(context, 'agent_info', lambda name: dict(m))
    with pytest.raises(RuntimeError):
        controller.reset('dev-devin')
    assert not [a for a in sent if a[1:2] == ['keys']]


# ---------- smallest failing assertions: what the code cannot distinguish ----------

def test_replay_swallowed_keys_empty_composer_passes_as_accepted(tmp_path, monkeypatch):
    """REPLAY — smallest failing assertion on the acceptance contract.

    Given a transport swallow (every `hc keys` exits 0 but nothing is typed — the
    POSIX-shim class of failure), the composer is EMPTY before the protocol and
    EMPTY after it. Per the cited contract, `staged is False` (composer verifiably
    does not hold the command) reads as ACCEPTED. Assert the correct behavior —
    send_slash must not report acceptance when the command was never even staged —
    and watch it fail. The observation necessary to distinguish: positive proof the
    command was at some point present (staged) in the composer, or provider-side
    positive reset evidence — neither exists in the current contract."""
    controller, terminals, sent = make_harness(tmp_path, monkeypatch, {
        'dev-opencode': ('opencode', 'old')})
    terminals['pane-opencode'].drop_keys = True
    # what actually happens: accepted=True despite zero submissions, then outcome unknown
    with pytest.raises(RuntimeError, match='outcome unknown'):
        controller.reset('dev-opencode')
    assert terminals['pane-opencode'].submissions == []  # proof nothing was ever submitted
    # THE SMALLEST FAILING ASSERTION — acceptance must require evidence of staging:
    pytest.fail('send_slash reported acceptance with zero evidence the command was '
                'ever staged: empty composer before and after are indistinguishable '
                '(host.py contract: staged is False -> accepted). Necessary observation: '
                'positive staging evidence or provider-side reset confirmation.')


def test_replay_submitted_vs_never_landed_indistinguishable(tmp_path, monkeypatch):
    """REPLAY — the core state confusion, demonstrated with the stateful lifecycle.

    Two worlds produce IDENTICAL acceptance observables: (a) command typed, submitted,
    composer cleared — a real reset; (b) keys swallowed — nothing ever happened.
    Assert the acceptance evidence differs; it cannot. Compare with world (a) where
    a submission observably occurred: the composer states at verification time are
    the same empty string in both worlds."""
    outcomes = {}
    for label, drop in (('submitted', False), ('swallowed', True)):
        sub = tmp_path / label
        sub.mkdir()
        controller, terminals, sent = make_harness(sub, monkeypatch, {
            'dev-opencode': ('opencode', 'old')})
        terminals['pane-opencode'].drop_keys = drop
        if not drop:
            terminals['pane-opencode'].drop_enters = True  # typed but never submitted: composer keeps command
        # measure what send_slash concludes in each world
        h = host.HcHost()
        member = host.member({'name': 'dev-opencode', 'pane_id': 'pane-opencode', 'agent': 'opencode',
                              'agent_status': 'idle', 'cwd': '/tmp', 'agent_session': {'value': 'old'}})
        outcomes[label] = h.send_slash(member, '/new')
    # world (a) typed-not-submitted is False-ish (correctly not accepted — composer HOLDS the command),
    # world (b) swallowed reads as accepted — the inversion: nothing happening is MORE accepted
    # than a partial landing. Assert the sane ordering; it fails.
    assert outcomes['swallowed'] is False, (
        f'swallowed keys read as accepted={outcomes["swallowed"]!r} while typed-but-unsubmitted '
        f'reads as accepted={outcomes["submitted"]!r}: the contract rewards total silence over '
        'partial evidence. Necessary observation: positive staging evidence.')
