"""Q-2301 independent synthetic challenges to the Q-2292 compact-title proposal
at exact f12449dc. FakeHc frames only: no real keys, panes, transport, or
compaction. A failure is a candidate finding; passes are positive controls.
"""

import json

import pytest

from hx import host
from test_host_hc import FakeHc, _completed
from test_host_tools import (
    _CODEX_IDLE,
    _CODEX_PLACEHOLDER,
    _CODEX_STAGED,
    fake,  # noqa: F401  (shared fixture)
)


def reads_sequence(fake, monkeypatch, screens):
    frames = iter(screens)
    original = fake.run

    def run(argv, **kwargs):
        if argv[1] == "read":
            return _completed(json.dumps({
                "how": "screen", "complete": True, "text": next(frames)}))
        return original(argv, **kwargs)

    monkeypatch.setattr(host.subprocess, "run", run)
    monkeypatch.setattr(host.time, "sleep", lambda _: None)


def key_shapes(fake):
    return [call[3:] for call in fake.keys]


def enters(fake):
    return [call for call in fake.keys if call[3:] == ["enter"]]


def test_q2301_precheck_zero_keys_when_initial_nonempty_draft(fake, monkeypatch):
    """A nonempty initial draft must produce zero key calls — the precheck
    refuses before anything is typed."""
    from hx import context
    draft = _CODEX_IDLE.replace("› ", "› unfinished user text")
    fake.read_payload = {"how": "screen", "complete": True, "text": draft}
    monkeypatch.setattr(context, "_detect", host.HcHost)
    monkeypatch.setattr(host.time, "sleep", lambda _: None)
    with pytest.raises(host.SendNotAttempted):
        context._send_slash(host.HcHost().info("dev-codex"), "/compact")
    assert fake.keys == []


def test_q2301_offer_after_precheck_before_first_enter_zero_enters(fake, monkeypatch):
    """Changed frame the API can observe: the precheck sees a clean pane, but
    the post-typing read shows a model-switch offer below the status line —
    zero Enter keys may be pressed."""
    from hx import context
    offer = (_CODEX_STAGED + "\n"
             "  Switch to gpt-6-luna to keep going? [Enter] yes\n")
    reads_sequence(fake, monkeypatch, [_CODEX_PLACEHOLDER, offer, offer])
    monkeypatch.setattr(context, "_detect", host.HcHost)
    with pytest.raises(host.SendNotAttempted):
        context._send_slash(host.HcHost().info("dev-codex"), "/compact")
    assert enters(fake) == []


def test_q2301_draft_visible_after_precheck_never_enters(fake, monkeypatch):
    """A draft that appears after the initial check corrupts the staged text:
    the composer no longer holds exactly the command, so zero Enters."""
    from hx import context
    polluted = "› user draft text/compact\n  gpt-5.2-codex high · 91% context left"
    reads_sequence(fake, monkeypatch, [_CODEX_PLACEHOLDER, polluted, polluted])
    monkeypatch.setattr(context, "_detect", host.HcHost)
    with pytest.raises(host.SendNotAttempted):
        context._send_slash(host.HcHost().info("dev-codex"), "/compact")
    assert enters(fake) == []


def test_q2301_incomplete_frame_after_precheck_never_enters(fake, monkeypatch):
    """A partial read after typing is no evidence at all — zero Enters."""
    from hx import context
    frames = iter([_CODEX_PLACEHOLDER])
    original = fake.run

    def run(argv, **kwargs):
        if argv[1] == "read":
            try:
                text = next(frames)
                return _completed(json.dumps({"how": "screen", "complete": True, "text": text}))
            except StopIteration:
                return _completed(json.dumps({
                    "how": "screen", "complete": False, "why": "working", "text": "partial"}))
        return original(argv, **kwargs)

    monkeypatch.setattr(host.subprocess, "run", run)
    monkeypatch.setattr(host.time, "sleep", lambda _: None)
    monkeypatch.setattr(context, "_detect", host.HcHost)
    with pytest.raises(host.SendNotAttempted):
        context._send_slash(host.HcHost().info("dev-codex"), "/compact")
    assert enters(fake) == []


def test_q2301_offer_after_first_enter_blocks_second_enter(fake, monkeypatch):
    """New offer after the first Enter (slash menu still staged): the second
    Enter must be refused — exactly one Enter total, and the run fails."""
    enters_seen = [0]
    original = fake.run

    def run(argv, **kwargs):
        if argv[1] == "read":
            if enters_seen[0] == 0:
                text = _CODEX_STAGED
            else:
                text = (_CODEX_STAGED + "\n"
                        "  Switch to gpt-6-luna to keep going? [Enter] yes\n")
            return _completed(json.dumps({"how": "screen", "complete": True, "text": text}))
        result = original(argv, **kwargs)
        if argv[1] == "keys" and argv[3] == "enter":
            enters_seen[0] += 1
        return result

    monkeypatch.setattr(host.subprocess, "run", run)
    monkeypatch.setattr(host.time, "sleep", lambda _: None)
    with pytest.raises(host.SendNotAttempted):
        host.HcHost().send_slash("dev-codex", "/compact")
    assert len(enters(fake)) == 1
    assert key_shapes(fake)[0] == list("/compact")


def test_q2301_positive_placeholder_only_exact_key_sequence(fake, monkeypatch):
    """Positive control: placeholder-only complete settled frame, clean footer,
    staged /compact, idle after a single Enter — exact key sequence, success."""
    from hx import context
    reads_sequence(fake, monkeypatch, [_CODEX_PLACEHOLDER, _CODEX_STAGED, _CODEX_IDLE])
    monkeypatch.setattr(context, "_detect", host.HcHost)
    assert context._send_slash(host.HcHost().info("dev-codex"), "/compact") is True
    assert key_shapes(fake) == [list("/compact"), ["enter"]]


def test_q2301_direct_entry_empty_composer_positive_control(fake, monkeypatch):
    """Positive control: direct HcHost.send_slash on an empty composer types
    the command and presses Enter exactly once when it submits first time."""
    reads_sequence(fake, monkeypatch, [_CODEX_STAGED, _CODEX_IDLE])
    assert host.HcHost().send_slash("dev-codex", "/compact") is True
    assert key_shapes(fake) == [list("/compact"), ["enter"]]


def test_q2301_direct_entry_nonempty_draft_types_keys_before_refusing(fake, monkeypatch):
    """Documented behavior probe: direct HcHost.send_slash has NO precheck —
    with a nonempty initial draft it types keys into the draft before the
    staged-text mismatch refuses Enter. This either confirms the bypass is
    observable (candidate architectural finding: only the context entry is
    protected) or proves the draft is never polluted. Zero Enters either way."""
    draft = _CODEX_IDLE.replace("› ", "› unfinished user text")
    polluted = "› unfinished user text/compact\n  gpt-5.2-codex high · 91% context left"
    reads_sequence(fake, monkeypatch, [draft, polluted, polluted])
    with pytest.raises(host.SendNotAttempted):
        host.HcHost().send_slash("dev-codex", "/compact")
    assert enters(fake) == []
    typed = [call for call in key_shapes(fake) if call != ["enter"]]
    if typed:
        print("OBSERVED: direct entry typed keys into a nonempty draft before refusing — "
              "the compact precheck protects only the context entry")


def test_q2301_clear_entry_unchanged_no_precheck(fake, monkeypatch):
    """Non-compact entry preserves old behavior: /clear is typed without the
    compact precheck and submits on a clean frame."""
    staged_clear = "› /clear\n  gpt-5.2-codex high · 91% context left"
    reads_sequence(fake, monkeypatch, [staged_clear, _CODEX_IDLE])
    assert host.HcHost().send_slash("dev-codex", "/clear") is True
    assert key_shapes(fake) == [list("/clear"), ["enter"]]


def test_q2301_non_compact_context_entry_has_no_precheck(fake, monkeypatch):
    """The /clear path through context._send_slash must not gain the compact
    precheck — a nonempty draft does not block typing it."""
    from hx import context
    draft = _CODEX_IDLE.replace("› ", "› some draft")
    staged = "› some draft/clear\n  gpt-5.2-codex high · 91% context left"
    reads_sequence(fake, monkeypatch, [draft, staged, staged])
    monkeypatch.setattr(context, "_detect", host.HcHost)
    with pytest.raises(host.SendNotAttempted):
        context._send_slash(host.HcHost().info("dev-codex"), "/clear")
    # typed (old behavior preserved), but Enter still refused on mismatch
    assert enters(fake) == []
    assert any(call == list("/clear") for call in key_shapes(fake))


def test_q2301_pane_turning_busy_after_precheck_never_enters(fake, monkeypatch):
    """Observable changed frame: precheck passes on a settled pane, the pane
    turns working while the command is typed — the post-typing check must
    refuse with zero Enters even though keys were already typed."""
    from hx import context
    original = fake.run

    def run(argv, **kwargs):
        if argv[1] == "read":
            return _completed(json.dumps({"how": "screen", "complete": True, "text": _CODEX_STAGED}))
        result = original(argv, **kwargs)
        if argv[1] == "keys" and argv[3:] != ["enter"]:
            fake.terminals["t7"]["status"] = {"app": "codex", "state": "working"}
        return result

    monkeypatch.setattr(host.subprocess, "run", run)
    monkeypatch.setattr(host.time, "sleep", lambda _: None)
    monkeypatch.setattr(context, "_detect", host.HcHost)
    # first read is the precheck: placeholder-only settled frame
    precheck_frames = iter([_CODEX_PLACEHOLDER])
    real_run = run

    def sequenced(argv, **kwargs):
        if argv[1] == "read":
            try:
                return _completed(json.dumps({"how": "screen", "complete": True, "text": next(precheck_frames)}))
            except StopIteration:
                return _completed(json.dumps({"how": "screen", "complete": True, "text": _CODEX_STAGED}))
        return real_run(argv, **kwargs)

    monkeypatch.setattr(host.subprocess, "run", sequenced)
    with pytest.raises(host.SendNotAttempted):
        context._send_slash(host.HcHost().info("dev-codex"), "/compact")
    assert enters(fake) == []
    # non-vacuous: the command WAS typed before the refusal — the refusal is
    # the post-typing check observing the changed frame, not the precheck
    assert any(call == list("/compact") for call in key_shapes(fake))


def test_q2301_working_pane_precheck_zero_keys(fake, monkeypatch):
    """An unsettled pane at precheck time refuses before any key is typed."""
    from hx import context
    fake.terminals["t7"]["status"] = {"app": "codex", "state": "working"}
    fake.read_payload = {"how": "screen", "complete": True, "text": _CODEX_PLACEHOLDER}
    monkeypatch.setattr(context, "_detect", host.HcHost)
    monkeypatch.setattr(host.time, "sleep", lambda _: None)
    with pytest.raises(host.SendNotAttempted):
        context._send_slash(host.HcHost().info("dev-codex"), "/compact")
    assert fake.keys == []


def test_q2301_footer_hint_row_alone_does_not_block_positive(fake, monkeypatch):
    """Positive control: Codex's own key-hint row under the status line is not
    an offer — the compact flow still completes."""
    idle_with_hint = _CODEX_IDLE + "\n  ? for shortcuts\n"
    staged_with_hint = _CODEX_STAGED + "\n  ? for shortcuts\n"
    reads_sequence(fake, monkeypatch, [staged_with_hint, idle_with_hint])
    assert host.HcHost().send_slash("dev-codex", "/compact") is True
    assert key_shapes(fake) == [list("/compact"), ["enter"]]
