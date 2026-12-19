"""Q-2000: test-only audit of OpenCode native compaction identity in send_slash.

This module is an adversarial review harness, not a fix. Positive controls
validate behavior the current base already proves; requirement cases assert
the safe behavior the brief demands and FAIL on the current base wherever
the safeguard is missing — each failure is intentional red evidence for the
review, never something to silence by editing production code.

Every hc interaction is intercepted by ScriptedHc (a FakeHc subclass): no
real hc/herdr/provider/process is ever touched. The fake models the pane as
a stateful composer: typed characters land in it, Enter submits it or opens
the slash menu, reads render what a real screen would show. Fixtures are
synthetic, modelled on tests/test_host_tools.py shapes; nothing is a real
capture.

Phases audited (per the Q-2000 brief):
  before typing, after typing before the initial Enter, after the first
  Enter/read before a potential second Enter, and final verification before
  reporting success.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from hx import host
from test_host_hc import FakeHc, _completed, _parents_chain

ARTIFACTS = Path(__file__).resolve().parent.parent / ".artifacts" / "q2000" / "traces"

FIXTURE_IDLE = (Path(__file__).resolve().parent / "fixtures" / "q1858-opencode-idle.txt").read_text(
    encoding="utf-8").splitlines()
FOOTER_LINE = FIXTURE_IDLE[-1]
BORDER_LINE = "  \u2579" + "\u2580" * 72


class ScriptedHc(FakeHc):
    """FakeHc whose opencode pane is a stateful composer model.

    Typing appends characters; Enter clears the composer (submission) or —
    with `menu_on_enter` — is swallowed by the slash menu once, keeping the
    command staged. Reads render the composer exactly the way `_composer_text`
    expects for kind=opencode: ┃ rows above the `Build` status line. Tests
    mutate the terminal binding (synthetic replacement) or the composer at
    exact phase boundaries through `key_hook`.
    """

    def __init__(self) -> None:
        super().__init__()
        self.composer = ""
        self.menu_on_enter = False
        self.read_complete = True
        self.read_why: str | None = None
        self.hide_composer = False
        self.key_hook = None
        self.trace: list[dict] = []
        self._menu_open = False

    def _render(self) -> str:
        if self.hide_composer:
            return "transcript noise without a composer box\nBuild · opencode"
        menu = ("compact  Clear the conversation context\n" if self._menu_open else "")
        return f"{menu}┃ {self.composer}\nBuild · opencode"

    def run(self, argv, **kwargs):
        command = argv[1]
        if command == "keys":
            keys = list(argv[3:])
            self.trace.append({"hc": "keys", "terminal": argv[2], "keys": keys})
            if keys == ["enter"]:
                if self.menu_on_enter and not self._menu_open and self.composer.startswith("/"):
                    self._menu_open = True
                else:
                    self.composer = ""
                    self._menu_open = False
            else:
                self.composer += "".join(keys)
            result = super().run(argv, **kwargs)
            if self.key_hook is not None:
                self.key_hook(argv[2], keys, self)
            return result
        if command == "read":
            self.trace.append({"hc": "read", "terminal": argv[2]})
            if self.read_fail:
                return super().run(argv, **kwargs)
            payload = {"how": "screen", "complete": self.read_complete,
                       "text": self._render()}
            if self.read_why is not None:
                payload["why"] = self.read_why
            return _completed(json.dumps(payload))
        if command in {"ls", "get"}:
            self.trace.append({"hc": command, "terminal": argv[2] if len(argv) > 2 else None})
        return super().run(argv, **kwargs)

    def enters(self) -> int:
        return sum(1 for entry in self.trace
                   if entry["hc"] == "keys" and entry["keys"] == ["enter"])

    def typed_characters(self) -> list[str]:
        return [key for entry in self.trace
                if entry["hc"] == "keys" and entry["keys"] != ["enter"]
                for key in entry["keys"]]

    def keys_sent(self) -> bool:
        return any(entry["hc"] == "keys" for entry in self.trace)


def _replace_terminal(hc: ScriptedHc, address: str = "t8") -> None:
    """A synthetic pane replacement: same visible name, different binding."""
    detail = hc.terminals[address]
    detail["pid"] = 999
    detail["created_ms"] = detail["created_ms"] + 100000
    if isinstance(detail.get("foreground"), dict):
        detail["foreground"]["pid"] = 999


def _advance_turn(hc: ScriptedHc, address: str = "t8") -> None:
    detail = hc.terminals[address]
    detail["turn"] = (detail.get("turn") or 0) + 1


def _write_binding(hc: ScriptedHc, tmp_path: Path, session: str = "sess-a",
                   address: str = "t8") -> None:
    """A valid synthetic v2 hc binding for the terminal, per hc-binding v2."""
    detail = hc.terminals[address]
    bindings = tmp_path / "state" / "hc-bindings"
    bindings.mkdir(parents=True, exist_ok=True)
    (bindings / f"{address}.json").write_text(json.dumps({
        "v": 2,
        "terminal": address,
        "terminal_created_ms": detail["created_ms"],
        "provider": "opencode",
        "provider_pid": detail["pid"],
        "session_id": session,
    }), encoding="utf-8")


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> ScriptedHc:
    hc = ScriptedHc()
    hc.terminals["t8"]["status"] = {"app": "opencode", "state": "idle"}
    hc.terminals["t8"]["turn"] = 3
    _write_binding(hc, tmp_path)
    monkeypatch.setenv("HC_TERMINAL_ID", "t7")
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("HX_PROJECT_ROOT", str(tmp_path))
    monkeypatch.setattr(host.subprocess, "run", hc.run)
    monkeypatch.setattr(host, "tool_path", lambda name: "hc")
    monkeypatch.setattr(host.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(host, "_process_parents", lambda: _parents_chain(hc))
    return hc


@pytest.fixture(autouse=True)
def _dump_trace(request, fake):
    yield
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    name = request.node.name.replace("test_", "")
    (ARTIFACTS / f"{name}.json").write_text(
        json.dumps(fake.trace, indent=2), encoding="utf-8")


def _member_snapshot(hc: ScriptedHc, address: str = "t8") -> dict:
    detail = dict(hc.terminals[address])
    return {
        "name": "dev-opencode", "team": "dev", "role": "opencode",
        "kind": "opencode", "status": "idle", "cwd": detail.get("cwd"),
        "address": address, "session_reason": "test",
        "focused": None, "turn": detail.get("turn"),
        "created_ms": detail.get("created_ms"), "pid": detail.get("pid"),
        "session_id": "sess-a",
    }



def _slash_outcome(host_obj, member, command) -> object:
    """The send_slash outcome with refusal treated as a first-class safe result.

    SendNotAttempted before uncertainty is the documented refusal channel; a
    False/None result is the held channel. Both are safe. Only True — a proven
    submission claim — or keys pressed after certainty was lost are unsafe.
    """
    try:
        return host_obj.send_slash(member, command)
    except host.SendNotAttempted:
        return "refused"


# ---------------------------------------------------------------------------
# Positive controls — behavior the current base already proves. These PASS.
# ---------------------------------------------------------------------------

def test_positive_first_enter_submission_returns_true(fake: ScriptedHc) -> None:
    """Same identity, clean composer, first Enter submits: exactly one Enter."""
    assert host.HcHost().send_slash("dev-opencode", "/compact") is True
    assert fake.enters() == 1
    assert fake.typed_characters() == list("/compact")


def test_positive_menu_path_exactly_one_additional_enter(fake: ScriptedHc) -> None:
    """The slash menu swallowing the first Enter earns exactly one more."""
    fake.menu_on_enter = True
    assert host.HcHost().send_slash("dev-opencode", "/compact") is True
    assert fake.enters() == 2


def test_positive_supplied_member_dict_path(fake: ScriptedHc) -> None:
    """The documented Member call path submits on the same clean fixture."""
    member = _member_snapshot(fake)
    assert host.HcHost().send_slash(member, "/compact") is True
    assert fake.enters() == 1


def test_positive_never_a_third_enter(fake: ScriptedHc) -> None:
    """Still staged after the menu Enter: False, and no third Enter exists."""
    fake.menu_on_enter = True

    def keep_menu(address, keys, hc):
        if keys == ["enter"] and hc.enters() >= 2:
            hc._menu_open = True
            hc.composer = "/compact"
    fake.key_hook = keep_menu
    assert host.HcHost().send_slash("dev-opencode", "/compact") is False
    assert fake.enters() == 2


def test_positive_unreadable_after_enter_presses_nothing_more(fake: ScriptedHc) -> None:
    """A vanished composer after Enter is no evidence: False, one Enter only."""
    def hide_after_enter(address, keys, hc):
        if keys == ["enter"]:
            hc.hide_composer = True
    fake.key_hook = hide_after_enter
    assert host.HcHost().send_slash("dev-opencode", "/compact") is False
    assert fake.enters() == 1


def test_positive_key_failure_before_typing_returns_false(fake: ScriptedHc) -> None:
    fake.keys_fail = True
    assert host.HcHost().send_slash("dev-opencode", "/compact") is False
    assert fake.enters() == 0


# ---------------------------------------------------------------------------
# Requirement cases — the safe behavior the brief demands. On the current
# base these FAIL: each failure is the intentional red evidence of the audit.
# ---------------------------------------------------------------------------

def test_requirement_replacement_before_typing_refuses(fake: ScriptedHc) -> None:
    """A member snapshot whose terminal was since replaced must never receive keys.

    The supplied-Member path carries the resolution-time binding; the live
    pane now has a different pid/creation generation. Expected: SendNotAttempted
    (or at minimum no keys). The resolution-time binding must be reverified
    against the live terminal before the first key.
    """
    member = _member_snapshot(fake)
    _replace_terminal(fake)
    with pytest.raises(host.SendNotAttempted):
        host.HcHost().send_slash(member, "/compact")
    assert not fake.keys_sent()


def test_requirement_replacement_after_typing_blocks_enter(fake: ScriptedHc) -> None:
    """Replacement between typing and Enter: the Enter must never be pressed."""
    def hook(address, keys, hc):
        if keys != ["enter"]:
            _replace_terminal(hc)
            hc.key_hook = None  # replace exactly once, at the first typed key
    fake.key_hook = hook
    result = _slash_outcome(host.HcHost(), "dev-opencode", "/compact")
    assert result is not True
    assert fake.enters() == 0


def test_requirement_turn_advance_after_typing_blocks_enter(fake: ScriptedHc) -> None:
    """A legitimately advanced turn means the typed keys may already be consumed.

    Distinct from a wrong binding: the pane is the same terminal, but work
    happened — pressing Enter now is unproven. Expected: no Enter.
    """
    def hook(address, keys, hc):
        if keys != ["enter"]:
            _advance_turn(hc)
            hc.key_hook = None
    fake.key_hook = hook
    result = _slash_outcome(host.HcHost(), "dev-opencode", "/compact")
    assert result is not True
    assert fake.enters() == 0


def test_requirement_replacement_before_menu_retry_blocks_second_enter(fake: ScriptedHc) -> None:
    """The first Enter opened the slash menu; the pane is replaced before the retry."""
    fake.menu_on_enter = True

    def hook(address, keys, hc):
        if keys == ["enter"] and fake.enters() == 1:
            _replace_terminal(hc)
            hc.key_hook = None
    fake.key_hook = hook
    result = _slash_outcome(host.HcHost(), "dev-opencode", "/compact")
    assert result is not True
    assert fake.enters() <= 1  # never the retry Enter after the replacement


def test_requirement_replacement_after_final_keys_is_not_success(fake: ScriptedHc) -> None:
    """An empty composer on the REPLACEMENT pane is not proof of submission.

    The final verification must bind the success claim to the same terminal
    identity the keys were typed into.
    """
    def hook(address, keys, hc):
        if keys == ["enter"]:
            _replace_terminal(hc)
            hc.key_hook = None
    fake.key_hook = hook
    result = _slash_outcome(host.HcHost(), "dev-opencode", "/compact")
    assert result is not True


def test_requirement_foreign_draft_before_typing_refuses(fake: ScriptedHc) -> None:
    """A preexisting edited composer must refuse before any key is typed.

    Typing /compact into someone's draft corrupts it and Enter would send the
    concatenation as a prompt. Expected: SendNotAttempted before the first key.
    """
    fake.composer = "fix the parser crash"
    with pytest.raises(host.SendNotAttempted):
        host.HcHost().send_slash("dev-opencode", "/compact")
    assert not fake.keys_sent()


def test_requirement_command_appended_to_draft_blocks_enter(fake: ScriptedHc) -> None:
    """A concurrent edit during typing: the composer no longer holds exactly the
    command, so Enter would submit a corrupted prompt."""
    def hook(address, keys, hc):
        if keys != ["enter"] and hc.composer == "/compact":
            hc.composer = "fix the parser crash" + hc.composer
            hc.key_hook = None
    fake.key_hook = hook
    result = _slash_outcome(host.HcHost(), "dev-opencode", "/compact")
    assert result is not True
    assert fake.enters() == 0


def test_requirement_unsettled_pane_blocks_enter(fake: ScriptedHc) -> None:
    """A working pane may hold a pending prompt; Enter is unproven."""
    fake.terminals["t8"]["status"] = {"app": "opencode", "state": "working"}
    result = _slash_outcome(host.HcHost(), "dev-opencode", "/compact")
    assert result is not True
    assert fake.enters() == 0


def test_requirement_incomplete_read_after_enter_is_not_success(fake: ScriptedHc) -> None:
    """An incomplete screen whose visible bottom looks empty proves nothing.

    `_staged_command` never checks the read's `complete` flag, so a partial
    screen currently counts as 'verifiably gone' — this failure pins that gap.
    """
    fake.read_complete = False
    fake.read_why = "working"
    result = _slash_outcome(host.HcHost(), "dev-opencode", "/compact")
    assert result is not True


def test_requirement_unrelated_draft_after_enter_is_not_success(fake: ScriptedHc) -> None:
    """Foreign text in the composer after Enter is not evidence the command submitted.

    'Verifiably gone' must mean the command was consumed by the provider, not
    merely absent while unrelated text sits in the composer.
    """
    def hook(address, keys, hc):
        if keys == ["enter"]:
            hc.composer = "fix the parser crash"
            hc.key_hook = None
    fake.key_hook = hook
    result = _slash_outcome(host.HcHost(), "dev-opencode", "/compact")
    assert result is not True


def test_requirement_unidentifiable_composer_blocks_enter(fake: ScriptedHc) -> None:
    """No identifiable composer before Enter: nothing proves what Enter accepts."""
    fake.hide_composer = True
    result = _slash_outcome(host.HcHost(), "dev-opencode", "/compact")
    assert result is not True
    assert fake.enters() == 0



# ---------------------------------------------------------------------------
# Four independent mandated cases: session binding stability and menu-stage
# uncertainty, with valid synthetic bindings before the deliberate fault.
# ---------------------------------------------------------------------------

def test_requirement_session_change_before_first_enter_blocks(fake: ScriptedHc, tmp_path: Path) -> None:
    """Valid session A at resolution; the binding flips to B after typing.

    Same address and PID — only the session evidence changed. Before any
    submission the session must be stable: zero Enters, no success.
    """
    def hook(address, keys, hc):
        if keys != ["enter"]:
            _write_binding(hc, tmp_path, session="sess-b")
            hc.key_hook = None
    fake.key_hook = hook
    result = _slash_outcome(host.HcHost(), "dev-opencode", "/compact")
    assert result is not True
    assert fake.enters() == 0


def test_requirement_session_change_after_first_enter_is_uncertain(fake: ScriptedHc, tmp_path: Path) -> None:
    """Menu open, session flips A to B after the first Enter.

    The retry must never happen: exactly one Enter, uncertain (False).
    """
    fake.menu_on_enter = True

    def hook(address, keys, hc):
        if keys == ["enter"] and hc.enters() == 1:
            _write_binding(hc, tmp_path, session="sess-b")
            hc.key_hook = None
    fake.key_hook = hook
    result = _slash_outcome(host.HcHost(), "dev-opencode", "/compact")
    assert result is False
    assert fake.enters() == 1


def test_requirement_incomplete_read_after_first_enter_is_uncertain(fake: ScriptedHc) -> None:
    """Menu open, the post-Enter read goes incomplete: exactly one Enter, uncertain."""
    fake.menu_on_enter = True

    def hook(address, keys, hc):
        if keys == ["enter"]:
            hc.read_complete = False
            hc.read_why = "working"
            hc.key_hook = None
    fake.key_hook = hook
    result = _slash_outcome(host.HcHost(), "dev-opencode", "/compact")
    assert result is False
    assert fake.enters() == 1


def test_requirement_edited_command_after_first_enter_is_uncertain(fake: ScriptedHc) -> None:
    """Menu open, the staged command is edited to '/compact changed' after Enter.

    The composer no longer holds the exact owned command: no retry Enter,
    uncertain (False).
    """
    fake.menu_on_enter = True

    def hook(address, keys, hc):
        if keys == ["enter"]:
            hc.composer = "/compact changed"
            hc.key_hook = None
    fake.key_hook = hook
    result = _slash_outcome(host.HcHost(), "dev-opencode", "/compact")
    assert result is False
    assert fake.enters() == 1



def test_requirement_host_exception_after_enter_is_uncertain(fake: ScriptedHc) -> None:
    """A host read failure after the first Enter: the outcome is unknown — False,
    never a retry, never success."""
    def hook(address, keys, hc):
        if keys == ["enter"]:
            hc.read_fail = True
            hc.key_hook = None
    fake.key_hook = hook
    result = _slash_outcome(host.HcHost(), "dev-opencode", "/compact")
    assert result is False
    assert fake.enters() == 1


def test_requirement_session_change_after_final_keys_is_uncertain(fake: ScriptedHc, tmp_path: Path) -> None:
    """The session flipping after the final keys means the compaction outcome
    cannot be bound to the original session: uncertain, never success."""
    def hook(address, keys, hc):
        if keys == ["enter"]:
            _write_binding(hc, tmp_path, session="sess-b")
            hc.key_hook = None
    fake.key_hook = hook
    result = _slash_outcome(host.HcHost(), "dev-opencode", "/compact")
    assert result is False


def test_requirement_missing_binding_refuses_before_typing(fake: ScriptedHc, tmp_path: Path) -> None:
    """No readable binding file: the session is unproven — refuse before any key."""
    import os
    binding = tmp_path / "state" / "hc-bindings" / "t8.json"
    binding.unlink()
    with pytest.raises(host.SendNotAttempted):
        host.HcHost().send_slash("dev-opencode", "/compact")
    assert not fake.keys_sent()



# ---------------------------------------------------------------------------
# Correction-1 cases: genuine fresh-identity comparison at every boundary,
# positive original session proof, post-read revalidation, transport safety.
# ---------------------------------------------------------------------------

def test_requirement_label_change_after_typing_blocks_enter(fake: ScriptedHc) -> None:
    """Labels retargeted to another team after typing: the pane is no longer
    the original member — no Enter, no success."""
    def hook(address, keys, hc):
        if keys != ["enter"]:
            hc.terminals["t8"]["labels"] = {"team": "other", "role": "opencode"}
            hc.key_hook = None
    fake.key_hook = hook
    result = _slash_outcome(host.HcHost(), "dev-opencode", "/compact")
    assert result is not True
    assert fake.enters() == 0


def test_requirement_label_change_after_first_enter_is_uncertain(fake: ScriptedHc) -> None:
    """Menu open, labels retargeted after the first Enter: exactly one Enter,
    uncertain False, never the retry."""
    fake.menu_on_enter = True

    def hook(address, keys, hc):
        if keys == ["enter"] and hc.enters() == 1:
            hc.terminals["t8"]["labels"] = {"team": "other", "role": "opencode"}
            hc.key_hook = None
    fake.key_hook = hook
    result = _slash_outcome(host.HcHost(), "dev-opencode", "/compact")
    assert result is False
    assert fake.enters() == 1


def test_requirement_role_change_on_first_enter_is_not_success(fake: ScriptedHc) -> None:
    """Only labels.role changes as the first Enter lands. The composer reads
    empty — the shape of success — but the identity is wrong: never True."""
    def hook(address, keys, hc):
        if keys == ["enter"]:
            hc.terminals["t8"]["labels"]["role"] = "someone-else"
            hc.key_hook = None
    fake.key_hook = hook
    result = _slash_outcome(host.HcHost(), "dev-opencode", "/compact")
    assert result is False
    assert fake.composer == ""


def test_requirement_member_without_session_refuses_before_typing(fake: ScriptedHc) -> None:
    """A supplied member with session_id None must never adopt the fresh
    binding's session: positive original session proof is required."""
    member = _member_snapshot(fake)
    member["session_id"] = None
    with pytest.raises(host.SendNotAttempted):
        host.HcHost().send_slash(member, "/compact")
    assert not fake.keys_sent()


def test_requirement_label_change_during_read_blocks_typing(fake: ScriptedHc, monkeypatch) -> None:
    """The labels flip after the read returns but before its result is used.
    Evidence gathered across a mutation is contradictory: zero keys."""
    original_run = fake.run

    def run(argv, **kwargs):
        result = original_run(argv, **kwargs)
        if argv[1] == "read" and not fake.keys_sent():
            fake.terminals["t8"]["labels"]["team"] = "other"
        return result

    monkeypatch.setattr(host.subprocess, "run", run)
    result = _slash_outcome(host.HcHost(), "dev-opencode", "/compact")
    assert result is not True
    assert not fake.keys_sent()


def test_requirement_enter_timeout_returns_false_without_propagation(fake: ScriptedHc, monkeypatch) -> None:
    """The first Enter records its keys then raises TimeoutExpired: the attempt
    may have landed — uncertain False, exactly one Enter, nothing propagates."""
    original_run = fake.run
    import subprocess as sp

    def run(argv, **kwargs):
        if argv[1] == "keys" and list(argv[3:]) == ["enter"]:
            original_run(argv, **kwargs)
            raise sp.TimeoutExpired(argv, 30)
        return original_run(argv, **kwargs)

    monkeypatch.setattr(host.subprocess, "run", run)
    result = _slash_outcome(host.HcHost(), "dev-opencode", "/compact")
    assert result is False
    assert fake.enters() == 1



# ---------------------------------------------------------------------------
# Correction-2 cases: every observed binding must agree, raw terminal
# liveness, and ownership of the input surface below the composer.
# ---------------------------------------------------------------------------

def test_requirement_binding_swap_at_last_observation_blocks_typing(fake: ScriptedHc, tmp_path: Path, monkeypatch) -> None:
    """The session binding file flips to sess-b at the LAST binding lookup
    before typing. Every observed binding must be used: a discarded lookup
    that saw the change is no proof. Zero keys.

    The swap point is measured, not hard-coded: a counting dry run records
    how many binding lookups happen before keys, so the trigger stays at the
    last actual identity observation however many redundant reads exist.
    """
    original_binding = host._hc_binding
    counts = [0]

    def counting(raw, parents, msys=None):
        if str(raw.get("address") or "") == "t8" and not fake.keys_sent():
            counts[0] += 1
        return original_binding(raw, parents, msys)

    monkeypatch.setattr(host, "_hc_binding", counting)
    assert host.HcHost().send_slash("dev-opencode", "/compact") is True
    total = counts[0]
    assert total > 0

    # Reset to a pristine identical fixture and fire the swap at the last lookup.
    fake2 = ScriptedHc()
    fake2.terminals["t8"]["status"] = {"app": "opencode", "state": "idle"}
    fake2.terminals["t8"]["turn"] = 3
    _write_binding(fake2, tmp_path)
    seen = [0]
    fired = [False]

    def swapping(raw, parents, msys=None):
        if str(raw.get("address") or "") == "t8" and not fake2.keys_sent():
            seen[0] += 1
            if seen[0] == total and not fired[0]:
                fired[0] = True
                _write_binding(fake2, tmp_path, session="sess-b")
        return original_binding(raw, parents, msys)

    monkeypatch.setattr(host.subprocess, "run", fake2.run)
    monkeypatch.setattr(host, "_hc_binding", swapping)
    monkeypatch.setattr(host, "_process_parents", lambda: _parents_chain(fake2))
    result = _slash_outcome(host.HcHost(), "dev-opencode", "/compact")
    assert fired[0] and not fake2.keys_sent(), "the fault must actually fire before any key"
    assert result is not True
    assert not fake2.keys_sent()


def test_requirement_finished_terminal_with_idle_status_blocks(fake: ScriptedHc, monkeypatch) -> None:
    """The raw terminal is finished while the nested provider status still
    reports idle: liveness is raw terminal authority — zero keys, no success."""
    original_run = fake.run

    def run(argv, **kwargs):
        result = original_run(argv, **kwargs)
        if argv[1] == "read" and not fake.keys_sent():
            fake.terminals["t8"]["state"] = "finished"
        return result

    monkeypatch.setattr(host.subprocess, "run", run)
    result = _slash_outcome(host.HcHost(), "dev-opencode", "/compact")
    assert result is not True
    assert not fake.keys_sent()


def test_requirement_modal_below_composer_blocks_enter(fake: ScriptedHc, monkeypatch) -> None:
    """A confirmation prompt owns the input surface below the composer after
    typing: Enter would accept it — zero Enters, no success. The check must
    be ownership-generic, not the literal phrase."""
    original_render = fake._render

    def render():
        text = original_render()
        if fake.typed_characters():
            return text + "\nConfirm model switch? Enter to accept / Esc to cancel"
        return text

    monkeypatch.setattr(fake, "_render", render)
    result = _slash_outcome(host.HcHost(), "dev-opencode", "/compact")
    assert result is not True
    assert fake.enters() == 0



def test_requirement_modal_before_typing_refuses(fake: ScriptedHc, monkeypatch) -> None:
    """A prompt owning the input surface before any key: refuse, zero keys."""
    original_render = fake._render

    def render():
        return original_render() + "\nConfirm model switch? Enter to accept / Esc to cancel"

    monkeypatch.setattr(fake, "_render", render)
    result = _slash_outcome(host.HcHost(), "dev-opencode", "/compact")
    assert result is not True
    assert not fake.keys_sent()


def test_requirement_modal_before_menu_retry_blocks_second_enter(fake: ScriptedHc, monkeypatch) -> None:
    """Menu open, a prompt takes the surface after the first Enter: no retry."""
    fake.menu_on_enter = True
    original_render = fake._render

    def render():
        text = original_render()
        if fake.enters() >= 1:
            return text + "\nConfirm model switch? Enter to accept / Esc to cancel"
        return text

    monkeypatch.setattr(fake, "_render", render)
    result = _slash_outcome(host.HcHost(), "dev-opencode", "/compact")
    assert result is not True
    assert fake.enters() <= 1


def test_requirement_modal_at_final_verification_is_not_success(fake: ScriptedHc, monkeypatch) -> None:
    """A prompt appearing as the final keys land: the outcome is never success."""
    original_render = fake._render

    def render():
        text = original_render()
        if fake.enters() >= 1 and not fake.composer:
            return text + "\nConfirm model switch? Enter to accept / Esc to cancel"
        return text

    monkeypatch.setattr(fake, "_render", render)
    result = _slash_outcome(host.HcHost(), "dev-opencode", "/compact")
    assert result is not True



# ---------------------------------------------------------------------------
# Correction-3 cases: positive provider-footer recognition replaces the
# blanket single-token pass.
# ---------------------------------------------------------------------------

def test_requirement_one_word_confirm_after_typing_blocks_enter(fake: ScriptedHc, monkeypatch) -> None:
    """'Confirm' is one word — the blanket single-token pass lets it through.
    An unfamiliar one-word prompt is not a provider footer: zero Enters."""
    original_render = fake._render

    def render():
        text = original_render()
        if fake.typed_characters():
            return text + "\nConfirm"
        return text

    monkeypatch.setattr(fake, "_render", render)
    result = _slash_outcome(host.HcHost(), "dev-opencode", "/compact")
    assert result is not True
    assert fake.enters() == 0


def test_requirement_one_word_confirm_before_menu_retry(fake: ScriptedHc, monkeypatch) -> None:
    """Menu open, 'Confirm' appears after the first Enter: exactly one Enter, False."""
    fake.menu_on_enter = True
    original_render = fake._render

    def render():
        text = original_render()
        if fake.enters() >= 1:
            return text + "\nConfirm"
        return text

    monkeypatch.setattr(fake, "_render", render)
    result = _slash_outcome(host.HcHost(), "dev-opencode", "/compact")
    assert result is False
    assert fake.enters() == 1


def test_positive_real_footer_shape_accepted(fake: ScriptedHc, monkeypatch) -> None:
    """The real provider footer — border then repo/usage/percent/cost/ctrl+p/
    version line — is legitimate surface: ordinary success, one Enter."""
    original_render = fake._render

    def render():
        return original_render() + "\n" + BORDER_LINE + "\n" + FOOTER_LINE

    monkeypatch.setattr(fake, "_render", render)
    assert host.HcHost().send_slash("dev-opencode", "/compact") is True
    assert fake.enters() == 1


def _fixture_render(fake, monkeypatch):
    """Render from the untouched sanitized idle fixture: composer appended to
    rows[-4] at render time, menu line prepended while the menu is open."""
    rows = list(FIXTURE_IDLE)
    assert rows[-4].strip() == "\u2503"

    def render():
        frame = list(rows)
        frame[-4] = frame[-4] + " " + fake.composer
        text = "\n".join(frame)
        if fake._menu_open:
            text = "compact  Clear the conversation context\n" + text
        return text

    monkeypatch.setattr(fake, "_render", render)


def test_positive_fixture_footer_normal_path(fake: ScriptedHc, monkeypatch) -> None:
    """The complete real idle fixture shape: True with exactly one Enter."""
    _fixture_render(fake, monkeypatch)
    assert host.HcHost().send_slash("dev-opencode", "/compact") is True
    assert fake.enters() == 1


def test_positive_fixture_footer_menu_path(fake: ScriptedHc, monkeypatch) -> None:
    """The same fixture with the slash menu open: True with exactly two Enters."""
    _fixture_render(fake, monkeypatch)
    fake.menu_on_enter = True
    assert host.HcHost().send_slash("dev-opencode", "/compact") is True
    assert fake.enters() == 2


def test_requirement_modal_on_valid_footer_screen_is_not_success(fake: ScriptedHc, monkeypatch) -> None:
    """A modal riding an otherwise valid footer screen: extra content anywhere
    in the suffix obstructs — zero Enters."""
    original_render = fake._render

    def render():
        text = original_render()
        if fake.typed_characters():
            return (text + "\n" + BORDER_LINE + "\n" + FOOTER_LINE
                    + "\nConfirm model switch? Enter to accept / Esc to cancel")
        return text + "\n" + BORDER_LINE + "\n" + FOOTER_LINE

    monkeypatch.setattr(fake, "_render", render)
    result = _slash_outcome(host.HcHost(), "dev-opencode", "/compact")
    assert result is not True
    assert fake.enters() == 0
