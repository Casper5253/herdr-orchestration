"""Q-2313 independent final gate: compaction precheck inside HcHost.

Challenges the corrected 6659f14e revision where the pre-typing compaction
gate moved into HcHost.send_slash itself, covering both the direct entry and
the normal context._send_slash path. Fully scripted FakeHc read frames; no
real keys, panes, transport, or browser. Every negative probe asserts exact
key counts/sequences and precise refusal reasons; positives prove exact frame
consumption, never unconditional fake success.
"""

import json

import pytest

from hx import host
from test_host_hc import FakeHc, _completed  # noqa: F401  (fake fixture lives in test_host_tools)
from test_host_tools import (  # noqa: F401
    _CODEX_IDLE, _CODEX_PLACEHOLDER, _CODEX_STAGED, fake,
)

_CODEX_OFFER_FRAME = (
    "› /compact\n"
    "  gpt-5.2-codex high · 91% context left\n"
    "  Switch to gpt-6-luna to keep working?  › Switch model   Esc to dismiss\n")
_DRAFT_FRAME = "› unfinished user text\n  gpt-5.2-codex high · 91% context left"
_FOOTER_HINT_FRAME = _CODEX_PLACEHOLDER + "\n  Allow once"
_MISSING_COMPOSER_FRAME = "some chat output without any composer row\n  more output\n"
_POPUP_FRAME = _CODEX_PLACEHOLDER + "\n  Switch to gpt-6-luna to keep going? [Enter] yes\n"


def reads_sequence(fake, monkeypatch, frames):
    """Script exact read frames in order; extra reads raise StopIteration."""
    frames_iter = iter(frames)
    original = fake.run

    def run(argv, **kwargs):
        if argv[1] == "read":
            fake.runs.append(list(argv))
            return _completed(json.dumps({"how": "screen", "complete": True, "text": next(frames_iter)}))
        return original(argv, **kwargs)

    monkeypatch.setattr(host.subprocess, "run", run)
    monkeypatch.setattr(host.time, "sleep", lambda _: None)




def read_count(fake):
    return len([r for r in fake.runs if r[1] == "read"])

def key_shapes(fake):
    return [call[3:] for call in fake.keys]


def enters(fake):
    return [call for call in fake.keys if call[3:] == ["enter"]]


def typed_command_keys(fake):
    return any(call == list("/compact") for call in key_shapes(fake))


def _route(monkeypatch, route):
    if route == "context":
        from hx import context
        monkeypatch.setattr(context, "_detect", host.HcHost)

        def send():
            return context._send_slash(host.HcHost().info("dev-codex"), "/compact")
    else:
        def send():
            return host.HcHost().send_slash("dev-codex", "/compact")
    return send


@pytest.mark.parametrize("route", ["context", "direct"])
@pytest.mark.parametrize("frame,reason", [
    (_DRAFT_FRAME, "cannot verify an empty Codex composer before compaction"),
    (_FOOTER_HINT_FRAME, "content below the Codex status line before compaction"),
    (_CODEX_STAGED, "cannot verify an empty Codex composer before compaction"),
    (_POPUP_FRAME, "content below the Codex status line before compaction"),
    (_MISSING_COMPOSER_FRAME, "cannot verify an empty Codex composer before compaction"),
])
def test_q2313_precheck_zero_keys_exact_refusal(fake, monkeypatch, route, frame, reason):
    """Nonempty draft, ambiguous footer (including a plain-word row matching
    a title word like 'Allow once'), already-staged text, popup offer, and
    missing composer: ZERO keys of any kind at both entry points."""
    fake.read_payload = {"how": "screen", "complete": True, "text": frame}
    monkeypatch.setattr(host.time, "sleep", lambda _: None)
    send = _route(monkeypatch, route)
    with pytest.raises(host.SendNotAttempted) as excinfo:
        send()
    assert fake.keys == [], f"keys were typed: {key_shapes(fake)}"
    assert str(excinfo.value) == reason, f"exact refusal reason: {excinfo.value!r}"


@pytest.mark.parametrize("route", ["context", "direct"])
def test_q2313_precheck_incomplete_read_zero_keys(fake, monkeypatch, route):
    """An incomplete read at precheck: zero keys, refusal names the incompletion."""
    fake.read_payload = {"how": "screen", "complete": False, "why": "still rendering",
                         "text": _CODEX_PLACEHOLDER}
    monkeypatch.setattr(host.time, "sleep", lambda _: None)
    send = _route(monkeypatch, route)
    with pytest.raises(host.SendNotAttempted) as excinfo:
        send()
    assert str(excinfo.value) == "the pane read is incomplete (still rendering); a pending prompt may be off-screen", (
        f"exact refusal: {excinfo.value!r}")
    assert fake.keys == []


@pytest.mark.parametrize("route", ["context", "direct"])
def test_q2313_precheck_working_pane_zero_keys(fake, monkeypatch, route):
    """An unsettled pane at precheck: zero keys, refusal names the state."""
    fake.terminals["t7"]["status"] = {"app": "codex", "state": "working"}
    fake.read_payload = {"how": "screen", "complete": True, "text": _CODEX_PLACEHOLDER}
    monkeypatch.setattr(host.time, "sleep", lambda _: None)
    send = _route(monkeypatch, route)
    with pytest.raises(host.SendNotAttempted) as excinfo:
        send()
    assert str(excinfo.value) == "the pane is working; a pending prompt may hold it", (
        f"exact refusal: {excinfo.value!r}")
    assert fake.keys == []


@pytest.mark.parametrize("route", ["context", "direct"])
def test_q2313_positive_exact_keys_and_frame_consumption(fake, monkeypatch, route):
    """Exact positive control: placeholder-only settled complete screen, then
    staged, then idle. Exactly the command keys plus one Enter; exactly three
    reads consumed — proving the frame sequence was really exercised."""
    reads_sequence(fake, monkeypatch, [_CODEX_PLACEHOLDER, _CODEX_STAGED, _CODEX_IDLE])
    send = _route(monkeypatch, route)
    read_calls_before = len([r for r in fake.runs if r[1] == "read"])
    assert send() is True
    assert key_shapes(fake) == [list("/compact"), ["enter"]]
    read_calls = len([r for r in fake.runs if r[1] == "read"])
    assert read_calls - read_calls_before == 3, f"expected exactly 3 reads consumed, saw {read_calls - read_calls_before}"


@pytest.mark.parametrize("route", ["context", "direct"])
@pytest.mark.parametrize("bad_second,reason", [
    (_CODEX_OFFER_FRAME, "below"),
    ("› /compact garbage appended\n  gpt-5.2-codex high · 91% context left", "not the typed"),
])
def test_q2313_changed_frame_after_precheck_typing_zero_enters(fake, monkeypatch, route, bad_second, reason):
    """Observable changed frame across the precheck→typing boundary: precheck
    passes on the clean placeholder screen (proving no early failure), the
    command keys ARE typed, then the staged check observes an offer row or
    polluted draft — exactly zero Enters, precise refusal reason."""
    reads_sequence(fake, monkeypatch, [_CODEX_PLACEHOLDER, bad_second])
    send = _route(monkeypatch, route)
    with pytest.raises(host.SendNotAttempted) as excinfo:
        send()
    assert enters(fake) == []
    assert key_shapes(fake) == [list("/compact")], (
        f"exact complete key sequence must be the typed command alone: {key_shapes(fake)}")
    assert read_count(fake) == 2, f"exactly precheck+post-typing reads consumed: {read_count(fake)}"
    assert reason in str(excinfo.value)


@pytest.mark.parametrize("route", ["context", "direct"])
def test_q2313_pane_turning_busy_after_precheck_zero_enters(fake, monkeypatch, route):
    """Pane turns working while keys are typed: the post-typing detail check
    observes it — zero Enters, refusal names the unsettled state."""
    reads_sequence(fake, monkeypatch, [_CODEX_PLACEHOLDER, _CODEX_STAGED])
    chained = host.subprocess.run

    def run(argv, **kwargs):
        result = chained(argv, **kwargs)
        if argv[1] == "keys" and argv[3:] != ["enter"]:
            fake.terminals["t7"]["status"] = {"app": "codex", "state": "working"}
        return result

    monkeypatch.setattr(host.subprocess, "run", run)
    send = _route(monkeypatch, route)
    with pytest.raises(host.SendNotAttempted, match="working"):
        send()
    assert enters(fake) == []
    assert key_shapes(fake) == [list("/compact")]
    assert read_count(fake) == 2, f"exactly precheck+post-typing reads: {read_count(fake)}"


@pytest.mark.parametrize("route", ["context", "direct"])
def test_q2313_incomplete_read_after_typing_zero_enters(fake, monkeypatch, route):
    reads = iter([
        {"how": "screen", "complete": True, "text": _CODEX_PLACEHOLDER},
        {"how": "screen", "complete": False, "why": "still rendering", "text": _CODEX_STAGED},
    ])
    original = fake.run

    def run(argv, **kwargs):
        if argv[1] == "read":
            fake.runs.append(list(argv))
            return _completed(json.dumps(next(reads)))
        return original(argv, **kwargs)

    monkeypatch.setattr(host.subprocess, "run", run)
    monkeypatch.setattr(host.time, "sleep", lambda _: None)
    send = _route(monkeypatch, route)
    with pytest.raises(host.SendNotAttempted, match="incomplete"):
        send()
    assert enters(fake) == []
    assert key_shapes(fake) == [list("/compact")]
    assert read_count(fake) == 2, f"exactly precheck+post-typing reads: {read_count(fake)}"


@pytest.mark.parametrize("route", ["context", "direct"])
def test_q2313_offer_after_first_enter_exactly_one_enter(fake, monkeypatch, route):
    """After the first Enter lands in the slash menu, a new offer surfacing
    before the second Enter: exactly one Enter total, then refusal."""
    reads_sequence(fake, monkeypatch, [
        _CODEX_PLACEHOLDER,      # precheck
        _CODEX_STAGED,           # post-typing check: clean
        _CODEX_STAGED,           # post-first-enter read: still staged (menu open)
        _CODEX_OFFER_FRAME,      # pre-second-enter recheck: offer appeared
    ])
    send = _route(monkeypatch, route)
    with pytest.raises(host.SendNotAttempted, match="below"):
        send()
    assert key_shapes(fake) == [list("/compact"), ["enter"]], (
        f"exact key sequence must be command plus exactly one Enter: {key_shapes(fake)}")
    assert read_count(fake) == 4, f"exactly four reads consumed: {read_count(fake)}"


@pytest.mark.parametrize("route", ["context", "direct"])
def test_q2313_busy_after_first_enter_never_second_enter(fake, monkeypatch, route):
    """Pane goes busy after the first Enter: the staged probe reports no
    evidence, so no second Enter is ever pressed. Honest limitation: this is
    the mock-observable contract — the read/key gap on a live pane is not
    atomic and cannot be proven by mocks."""
    reads_sequence(fake, monkeypatch, [
        _CODEX_PLACEHOLDER,
        _CODEX_STAGED,
        _CODEX_STAGED,  # still staged after first enter
    ])
    chained = host.subprocess.run
    enters_seen = [0]

    def run(argv, **kwargs):
        result = chained(argv, **kwargs)
        if argv[1] == "keys" and argv[3:] == ["enter"]:
            enters_seen[0] += 1
            fake.terminals["t7"]["status"] = {"app": "codex", "state": "working"}
        return result

    monkeypatch.setattr(host.subprocess, "run", run)
    send = _route(monkeypatch, route)
    result = send()
    assert enters_seen[0] == 1, f"exactly one Enter, saw {enters_seen[0]}"
    assert key_shapes(fake) == [list("/compact"), ["enter"]]
    assert read_count(fake) == 3, f"precheck+post-typing+post-enter reads: {read_count(fake)}"
    assert result is False, f"unsettled pane must report failure, got {result!r}"


@pytest.mark.parametrize("route", ["context", "direct"])
def test_q2313_wrapped_matching_title_row_never_proves_enter(fake, monkeypatch, route):
    """The exact live-shape trap: terminal title 'Read Astra deep Allow once'
    with a clean recognizable placeholder composer, matching status line, and
    an indented 'Allow once' tail below the status line — a plain-word row
    matching the title is still a pending prompt candidate, so zero keys with
    the exact below-status refusal."""
    fake.terminals["t7"]["title"] = "⠋ Read Astra deep Allow once | herdr-orchestration"
    frame = (
        "› Ask Codex to do anything\n\n"
        "  GPT-6.3-Astra xhigh · ~\\Documents\\Projects\\herdr-orchestration · Read Astra deep\n"
        "  Allow once\n")
    fake.read_payload = {"how": "screen", "complete": True, "text": frame}
    monkeypatch.setattr(host.time, "sleep", lambda _: None)
    send = _route(monkeypatch, route)
    with pytest.raises(host.SendNotAttempted) as excinfo:
        send()
    assert fake.keys == []
    assert str(excinfo.value) == "content below the Codex status line before compaction", (
        f"exact refusal: {excinfo.value!r}")


@pytest.mark.parametrize("route", ["context", "direct"])
def test_q2313_initial_unknown_state_zero_keys_exact_refusal(fake, monkeypatch, route):
    """Unknown settle state independent of the working state: the provider is
    still identified as codex (status.app present) but no settled/working
    state is reported — complete readable frame, zero keys, exact refusal.
    (Architectural boundary, documented not asserted: when status itself is
    entirely absent the member kind resolves to unknown, the pane is not a
    codex member at all, and the codex-scoped guard does not apply — that is
    provider-identity loss, a different contract surface.)"""
    fake.terminals["t7"]["status"] = {"app": "codex"}
    fake.read_payload = {"how": "screen", "complete": True, "text": _CODEX_PLACEHOLDER}
    monkeypatch.setattr(host.time, "sleep", lambda _: None)
    send = _route(monkeypatch, route)
    with pytest.raises(host.SendNotAttempted) as excinfo:
        send()
    assert fake.keys == []
    assert str(excinfo.value) == "the pane is unknown; a pending prompt may hold it", (
        f"exact refusal: {excinfo.value!r}")


@pytest.mark.parametrize("route", ["context", "direct"])
def test_q2313_incomplete_before_second_enter_exactly_one_enter(fake, monkeypatch, route):
    """After the first Enter the command stays staged (menu open), then the
    pre-second-Enter recheck reads an incomplete frame: exactly one Enter,
    exact incomplete refusal, exactly four reads consumed."""
    reads = iter([
        {"how": "screen", "complete": True, "text": _CODEX_PLACEHOLDER},
        {"how": "screen", "complete": True, "text": _CODEX_STAGED},
        {"how": "screen", "complete": True, "text": _CODEX_STAGED},
        {"how": "screen", "complete": False, "why": "still rendering", "text": _CODEX_STAGED},
    ])
    original = fake.run

    def run(argv, **kwargs):
        if argv[1] == "read":
            fake.runs.append(list(argv))
            return _completed(json.dumps(next(reads)))
        return original(argv, **kwargs)

    monkeypatch.setattr(host.subprocess, "run", run)
    monkeypatch.setattr(host.time, "sleep", lambda _: None)
    send = _route(monkeypatch, route)
    with pytest.raises(host.SendNotAttempted) as excinfo:
        send()
    assert key_shapes(fake) == [list("/compact"), ["enter"]], (
        f"exactly one Enter after the typed command: {key_shapes(fake)}")
    assert "the pane read is incomplete (still rendering); a pending prompt may be off-screen" == str(excinfo.value), (
        f"exact refusal: {excinfo.value!r}")
    assert read_count(fake) == 4, f"exactly four reads consumed: {read_count(fake)}"


@pytest.mark.parametrize("route", ["context", "direct"])
def test_q2313_footer_hint_row_alone_does_not_block_positive(fake, monkeypatch, route):
    """Positive control: the live footer hint rows (? for shortcuts / f2 to
    view) are part of a normal settled frame and must not block."""
    staged = _CODEX_STAGED + "\n  ← for agents · ? for shortcuts                            ⚠ 4 warnings · f2 to view\n"
    idle = _CODEX_IDLE + "\n  ← for agents · ? for shortcuts                            ⚠ 4 warnings · f2 to view\n"
    reads_sequence(fake, monkeypatch, [
        _CODEX_PLACEHOLDER + "\n  ← for agents · ? for shortcuts                            ⚠ 4 warnings · f2 to view\n",
        staged, idle])
    send = _route(monkeypatch, route)
    assert send() is True
    assert key_shapes(fake) == [list("/compact"), ["enter"]]


def test_q2313_clear_command_never_prechecked(fake, monkeypatch):
    """Non-compact commands keep prior behavior: /clear types without the
    empty-composer precheck even on a nonempty draft frame."""
    staged = "› /clear\n  gpt-5.2-codex high · 91% context left"
    reads_sequence(fake, monkeypatch, [staged, _CODEX_IDLE])
    assert host.HcHost().send_slash("dev-codex", "/clear") is True
    assert key_shapes(fake)[0] == list("/clear")


def test_q2313_non_compact_context_entry_no_precheck(fake, monkeypatch):
    from hx import context
    staged = "› /clear\n  gpt-5.2-codex high · 91% context left"
    reads_sequence(fake, monkeypatch, [staged, _CODEX_IDLE])
    monkeypatch.setattr(context, "_detect", host.HcHost)
    assert context._send_slash(host.HcHost().info("dev-codex"), "/clear") is True
    assert key_shapes(fake)[0] == list("/clear")
