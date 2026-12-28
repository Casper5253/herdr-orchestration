"""Q-3267: exact staged Codex input is submitted once and proven by an empty box."""

import subprocess

from hx import host, say_composer
from hx.say import say
from test_q2018_busy_codex import BODY, ENVELOPE, TEXT, record, scenario  # noqa: F401


class FlexibleSendMixin:
    def _run(self, *args, **kwargs):
        if args[0] == "send":
            assert args[1] == "t8m"
            self.calls.append(args[2])
            if self.on_transport:
                self.on_transport()
            else:
                self.draft = f'<hc from="t24 dev-lead">{args[2]}</hc>\n'
            return subprocess.CompletedProcess(args, 0, '{"started":true,"status":"working","turn":7}')
        return super()._run(*args, **kwargs)


class IncompleteReadMixin:
    def read(self, name, lines=60):
        screen = super().read(name, lines)
        return host.ReadText(str(screen), complete=False, how=getattr(screen, "how", "screen"))


class IncompleteAfterKeyMixin:
    def read(self, name, lines=60):
        screen = super().read(name, lines)
        complete = getattr(screen, "complete", True) if not self.keys else False
        return host.ReadText(str(screen), complete=complete, how=getattr(screen, "how", "screen"))


class TabSubmittingHostMixin:
    def _run(self, *args, **kwargs):
        if args[0] == "keys" and "tab" in args[2:]:
            self.keys.extend(key for key in args[2:] if key == "tab")
            self.entered.append(self.draft)
            self.draft = ""
            return subprocess.CompletedProcess(args, 0, "")
        return super()._run(*args, **kwargs)


def flexible(hc, *mixins):
    hc.__class__ = type("FlexibleBusySolOrch", (*mixins, FlexibleSendMixin, hc.__class__), {})
    return hc


def test_idle_exact_staged_message_gets_one_enter_and_empty_box_proves_submission(scenario):  # noqa: F811
    hc = flexible(scenario("visual-proof"))
    hc.sol_orch["status"] = "idle"

    code, path = hc.dispatch()

    row = record(path)
    assert code == 0
    assert row["state"] == "delivered"
    assert row["receipt"] == "submitted"
    assert hc.calls == [TEXT]
    assert hc.keys == ["enter"]
    assert hc.entered == [ENVELOPE + "\n"]


def test_uncertain_enter_result_is_not_followed_by_a_second_key(scenario):  # noqa: F811
    hc = flexible(scenario("one-key"))
    hc.sol_orch["status"] = "idle"
    original_press = hc.press

    def uncertain_press(member, key):
        assert original_press(member, key)
        hc.draft = ENVELOPE + "\n"
        return False

    hc.press = uncertain_press
    code, path = hc.dispatch()

    assert code != 0
    assert hc.calls == [TEXT]
    assert hc.keys == ["enter"]
    assert record(path)["state"] != "delivered"


def test_unbound_idle_exact_staged_message_also_uses_empty_box_proof(scenario):  # noqa: F811
    hc = flexible(scenario("unbound-visual-proof"))
    hc.sol_orch.update(status="idle", session_reason=None)

    code, path = hc.dispatch()

    row = record(path)
    assert code == 0
    assert row["state"] == "delivered"
    assert row["receipt"] == "submitted"
    assert hc.keys == ["enter"]
    assert hc.entered == [ENVELOPE + "\n"]



EXIT_NOTE = '<hc>t15t dev-devin1 exited (exit 1). Read: hc read t15t</hc>'
BRIEF_EXIT_NOTE_SCREEN = f"""• Working (22m 15s • esc to interrupt)
› {EXIT_NOTE}
  GPT-6.2 Sol medium · ~\\Documents\\Projects\\todo-rpg · Read the team report
  tab to queue message
"""


def test_exact_brief_exit_note_screen_is_recognized_and_needs_tab():
    complete = host.ReadText(BRIEF_EXIT_NOTE_SCREEN, complete=True, how="screen")
    incomplete = host.ReadText(BRIEF_EXIT_NOTE_SCREEN, complete=False, how="screen")
    assert say_composer.exact_exit_note(complete) == EXIT_NOTE
    assert say_composer.exact_exit_note(incomplete) is None
    assert say_composer.exact_exit_note(BRIEF_EXIT_NOTE_SCREEN) is None
    assert host._submit_key(BRIEF_EXIT_NOTE_SCREEN, "codex") == ("tab", "queued")


def test_busy_pod_lead_exit_note_is_tabbed_once_then_the_message_can_send(scenario):  # noqa: F811
    hc = scenario("exit-note")
    hc.sol_orch.update(name="dev-sol1", role="sol1", status="working")
    flexible(hc, TabSubmittingHostMixin)
    hc.draft = EXIT_NOTE
    hc.history = "• Working (22m 15s • esc to interrupt)\n"

    before = set(hc.outbox.glob("*.json"))
    code = say("sol1", BODY)
    path, = set(hc.outbox.glob("*.json")) - before
    row = record(path)

    assert code != 0  # the synthetic busy receipt stays conservative; the transport is what matters here
    assert hc.keys == ["tab", "enter"]
    assert hc.entered == [EXIT_NOTE, ENVELOPE + "\n"]
    assert hc.calls == [TEXT]
    assert row["enter_used"] is True


def test_exit_note_key_is_never_repeated_for_the_same_terminal_note(scenario):  # noqa: F811
    hc = flexible(scenario("exit-note-once"), TabSubmittingHostMixin)
    hc.sol_orch["status"] = "idle"
    hc.draft = EXIT_NOTE

    assert say_composer.release_exit_note(hc, hc.sol_orch) == "released"
    hc.draft = EXIT_NOTE
    assert say_composer.release_exit_note(hc, hc.sol_orch) == "held"
    assert hc.keys == ["tab"]


def test_edited_or_mixed_exit_note_text_is_never_submitted(scenario):  # noqa: F811
    from hx import say_composer
    for index, draft in enumerate((
            EXIT_NOTE.replace("</hc>", "x</hc>"),
            "please read this: " + EXIT_NOTE,
            EXIT_NOTE.replace("hc read t15t", "hc read t16t"))):
        hc = flexible(scenario(f"edited-note-{index}"), TabSubmittingHostMixin)
        hc.draft = draft
        assert say_composer.release_exit_note(hc, hc.sol_orch) == "absent"
        assert hc.keys == []



def test_missing_complete_flag_is_not_exact_or_empty_composer_proof():
    exact = host.ReadText(BRIEF_EXIT_NOTE_SCREEN, how="screen")
    empty = host.ReadText(
        "› Ask Codex to do anything\n\n  gpt-5.2-codex high · 91% context left\n", how="screen")

    assert say_composer.exact_exit_note(exact) is None
    assert not host._codex_holds_message(exact, EXIT_NOTE, {}, bare=True)
    assert not host._codex_empty_box(empty)


def test_incomplete_exact_idle_screen_never_gets_a_key_or_successful_receipt(scenario):  # noqa: F811
    hc = flexible(scenario("incomplete-exact-idle"), IncompleteReadMixin)
    hc.sol_orch["status"] = "idle"

    code, path = hc.dispatch()

    assert code != 0
    assert hc.calls == []
    assert hc.keys == []
    assert record(path)["state"] != "delivered"


def test_incomplete_empty_screen_after_key_is_not_submission_proof(scenario):  # noqa: F811
    hc = flexible(scenario("incomplete-after-key"), IncompleteAfterKeyMixin)
    hc.sol_orch["status"] = "idle"

    code, path = hc.dispatch()

    assert code != 0
    assert hc.keys == ["enter"]
    assert record(path)["state"] != "delivered"


def test_incomplete_exit_note_never_gets_a_key(scenario):  # noqa: F811
    hc = flexible(scenario("incomplete-exit-note"), IncompleteReadMixin, TabSubmittingHostMixin)
    hc.draft = EXIT_NOTE

    assert say_composer.release_exit_note(hc, hc.sol_orch) == "absent"
    assert hc.keys == []


def test_incomplete_empty_screen_after_exit_note_key_is_not_release_proof(scenario):  # noqa: F811
    hc = flexible(scenario("incomplete-exit-after-key"), IncompleteAfterKeyMixin, TabSubmittingHostMixin)
    hc.draft = EXIT_NOTE

    assert say_composer.release_exit_note(hc, hc.sol_orch) == "held"
    assert hc.keys == ["tab"]
