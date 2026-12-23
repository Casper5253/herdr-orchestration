"""Q-2589 executable replay — 23 Dec launcher placement failure, main b019ed1c.

PowerShell is unavailable on this Linux VM (explicit limitation, see report): the
launcher `team/Start-HerdrAppTeam.ps1` cannot execute here. What this file provides:
1. STRUCTURAL executable evidence — the launcher source is parsed and the exact
   defect patterns are asserted against the current main text (line-referenced).
2. TRANSCRIPTION replay — a line-referenced Python transcription of the exact
   placement protocol (labeled synthetic) driven against scripted `herdr-app`
   responses reproducing the incident host behavior: keep exits 0, pane never
   materializes. The recorded command log is the evidence: no focus readback, no
   park remediation, 15s dead wait. Nothing here claims real Windows behavior.
`test_replay_*` FAIL demonstrating defects; `test_pin_*` PASS pinning safe paths.
"""

import re
import time

import pytest

PS1 = open('team/Start-HerdrAppTeam.ps1').read()
LINES = PS1.splitlines()


def line_no(needle, start=0):
    for i, ln in enumerate(LINES[start:], start + 1):
        if needle in ln:
            return i
    raise AssertionError(f'{needle!r} not found in launcher')


# ---------- structural evidence (line-referenced, executable) ----------

def test_replay_focus_is_read_back_before_keep():
    """REPLAY structural — desired correct behavior: after `pane.focus` the launcher
    verifies focus actually landed before issuing terminal.keep (keep anchors to
    whatever is focused). Actual on b019ed1c: focus is fire-and-forget — no readback
    anywhere in the builder placement block. FAILS: no verification exists."""
    focus_ln = line_no('pane.focus', 1000)
    keep_ln = line_no('terminal.keep', focus_ln)
    between = '\n'.join(LINES[focus_ln:keep_ln])
    assert re.search(r'pane\.(ls|show|get|focus).*==|Get-AppFocus|focused', between), (
        f'no focus readback between pane.focus (line {focus_ln}) and terminal.keep (line {keep_ln})')


def test_replay_keep_success_is_verified():
    """REPLAY structural — desired: terminal.keep success is verified by observing the
    placed pane, not inferred from exit code 0. Actual: Place-AppTerminal breaks on
    the first zero exit (line ~383-384); only the literal error 'no running terminal'
    retries. FAILS: no placement verification in the retry loop."""
    place_ln = line_no('function Place-AppTerminal')
    body = '\n'.join(LINES[place_ln - 1:place_ln + 12])
    assert 'pane' in body and re.search(r'verify|confirm|Get-AppPanes', body), (
        'terminal.keep exit-0 is treated as success without any placement verification')


def test_replay_wait_loop_has_remediation():
    """REPLAY structural — desired: when Wait-AppPane's poll expires the launcher
    remediates (the manual recovery was terminal.park, refocus, re-keep). Actual:
    15s poll then throw, zero remediation; `terminal.park` appears nowhere in the
    entire launcher. FAILS on both facts."""
    assert 'terminal.park' in PS1, 'terminal.park appears nowhere in the launcher — no remediation path exists'


def test_pin_incident_structure_present():
    """PIN structural — the incident-structure facts on b019ed1c, line-referenced:
    builder placement block focuses without readback, keep exit-0 breaks the loop,
    Wait-AppPane throws after a 15s poll with no remediation, park absent."""
    assert 'terminal.park' not in PS1
    wait_ln = line_no('function Wait-AppPane')
    body = '\n'.join(LINES[wait_ln - 1:wait_ln + 8])
    assert 'AddSeconds(15)' in body and 'throw' in body
    assert 'park' not in body and 'keep' not in body  # no remediation inside the wait
    place_ln = line_no('function Place-AppTerminal')
    place_body = '\n'.join(LINES[place_ln - 1:place_ln + 12])
    assert 'break' in place_body and 'no running terminal' in place_body


def test_pin_already_correct_placement_is_skipped():
    """PIN structural — safe path exists: builders already holding a pane are skipped
    (`already has a pane` guard) — already-correct placement is preserved."""
    guard = line_no('already has a pane', 1000)  # builder placement block occurrence
    block = '\n'.join(LINES[guard - 6:guard + 2])
    assert '-in $panes' in block and 'continue' in block


# ---------- transcription replay (synthetic, line-referenced) ----------

class FakeApp:
    """Scripted herdr-app host reproducing the incident: keep exits 0 but the pane
    never materializes (parked/mis-anchored terminal — SYNTHETIC, hypothesis B1 of
    the Q-2609 fixture). Records every command the protocol issues."""

    def __init__(self, panes=(), keep_exit_zero=True, pane_appears=False):
        self.panes = set(panes)
        self.log = []
        self.keep_exit_zero = keep_exit_zero
        self.pane_appears = pane_appears

    def run(self, *args):
        self.log.append(args)
        if args[:2] == ('do', 'pane.focus'):
            return 0  # focus command accepted — whether it landed is never checked
        if args[:2] == ('do', 'terminal.keep'):
            if self.pane_appears:
                self.panes.add(args[3] if '--terminal' not in args else args[args.index('--terminal') + 1])
            return 0 if self.keep_exit_zero else 1
        if args[:2] == ('do', 'terminal.park'):
            return 0
        return 0

    def app_panes(self):
        return list(self.panes)


def placement_protocol(app, builder_terminal, anchor, place, *, poll_seconds=0.2, tick=0.01):
    """Line-referenced transcription of the launcher block (lines 1016-1022) plus
    Place-AppTerminal (380-389) and Wait-AppPane (391-398). SYNTHETIC: transcribed,
    not executed PowerShell. Raises the same error text on expiry. Returns the
    outcome and the recorded command log."""
    # line 1019: pane.focus --terminal <anchor> — fire and forget, never read back
    app.run('do', 'pane.focus', '--terminal', anchor)
    # Place-AppTerminal (380-389): exit-0 breaks immediately, no verification
    deadline = time.monotonic() + 15
    while True:
        rc = app.run('do', 'terminal.keep', '--terminal', builder_terminal, '--place', place)
        if rc == 0:
            break
        if time.monotonic() > deadline:
            raise RuntimeError('terminal.keep failed')
        time.sleep(tick)
    # Wait-AppPane (391-398): poll for the pane, throw after 15s, no remediation
    deadline = time.monotonic() + poll_seconds  # compressed 15s -> 0.2s for the suite
    while builder_terminal not in app.app_panes():
        if time.monotonic() > deadline:
            raise RuntimeError(f'herdr-app shows no pane for {builder_terminal}; refusing to focus it.')
        time.sleep(tick)
    return 'placed'


def test_replay_incident_keep_succeeds_pane_never_appears():
    """REPLAY behavioral — incident transcription: keep exits 0 (silent success on a
    mis-anchored/parked terminal), pane never materializes. Desired correct behavior:
    the launcher detects this and remediates (park/refocus/re-keep) instead of dying.
    FAILS: protocol dies after the dead wait; the command log proves zero remediation.
    """
    app = FakeApp(panes={'t-sol', 't-cloud'}, keep_exit_zero=True, pane_appears=False)
    with pytest.raises(RuntimeError, match='refusing to focus'):
        placement_protocol(app, 't-devin', 't-sol', 'down')
    commands = [a[1] for a in app.log]
    # the defect evidence: focus never read back, park never attempted, keep once
    assert 'terminal.park' not in commands, 'no remediation was ever attempted'
    focus_reads = [a for a in app.log if a[1] in ('pane.ls', 'pane.show', 'pane.get')]
    assert not focus_reads, 'focus state was never read back'
    keeps = [a for a in app.log if a[1] == 'terminal.keep']
    assert len(keeps) == 1, 'keep succeeded silently on the first try and was never retried'
    pytest.fail('incident reproduced: launcher died after the dead wait with zero '
                'remediation — correct behavior requires verification and a park/retry path')


def test_pin_unrelated_panes_preserved_and_identity():
    """PIN behavioral — the failure does not disturb unrelated panes or role/pod
    identity: the protocol only ever targets the builder and its anchor."""
    app = FakeApp(panes={'t-sol', 't-cloud', 't-otherpod'}, keep_exit_zero=True, pane_appears=False)
    with pytest.raises(RuntimeError):
        placement_protocol(app, 't-devin', 't-sol', 'down')
    targeted = {a[a.index('--terminal') + 1] for a in app.log if '--terminal' in a}
    assert targeted <= {'t-devin', 't-sol'}
    assert 't-otherpod' not in targeted and 't-cloud' not in targeted
    assert app.panes == {'t-sol', 't-cloud', 't-otherpod'}  # nothing dropped


def test_pin_keep_failure_retries_within_deadline():
    """PIN behavioral — the one safe path that does exist: nonzero keep exits retry
    (the 'no running terminal' loop) — already-correct retry behavior preserved."""
    calls = []

    class FlakyApp(FakeApp):
        def run(self, *args):
            if args[:2] == ('do', 'terminal.keep'):
                calls.append(1)
                if len(calls) < 3:
                    return 1
                self.panes.add('t-devin')
                return 0
            return super().run(*args)

    app = FlakyApp(panes={'t-sol'}, keep_exit_zero=True)
    result = placement_protocol(app, 't-devin', 't-sol', 'down')
    assert result == 'placed'
    assert len(calls) == 3
