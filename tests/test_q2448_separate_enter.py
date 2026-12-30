"""Q-2448: a message to Codex is two steps, the text and then Enter on its own."""

import json
import subprocess

import pytest

from hx import host, say
from test_q2018_busy_codex import TEXT as TEXT_OF_FAKE, record, scenario  # noqa: F401  a live v1 Codex seat

STATUS = "  gpt-6.3-astra medium · ~\\repo · Read brief\n"
FOOTER = "\n\n" + STATUS + "  tab to queue message · esc to interrupt\n"
EMPTY = "• Working (3m)\n\n› Ask Codex to do anything" + FOOTER
TEXT = "[team from dev-lead] Read C:/repo/.hx/briefs/Q-1.md and do exactly that."
SENDER = {"address": "t1", "name": "dev-lead"}


def wrapped(envelope, width=40):
    rows, line = [], ""
    for word in envelope.split(" "):
        while len(word) > width:
            word, rest = word[:width], word[width:]
            rows, line = rows + ([line] if line else []) + [word], ""
            word = rest
        if line and len(line) + 1 + len(word) > width:
            rows, line = rows + [line], word
        else:
            line = f"{line} {word}" if line else word
    return "› " + "\n  ".join(rows + [line])


def staged(text=TEXT, who="t1 dev-lead", before="", after="", footer=FOOTER):
    return "• Working (3m)\n\n" + wrapped(f'{before}<hc from="{who}">{text}</hc>{after}') + footer


def seat(**changes):
    return {"address": "t9", "created_ms": 5, "pid": 7, "kind": "codex", "team": "dev", "role": "sol-orch",
            "session_id": "s1", "status": "working", "turn": 3, **changes}


LIVE_TITLE = "⠹ Read Q-2441 session brief | herdr-orchestration"
LIVE_STATUS = "  GPT-6.3-Astra medium · ~\\Documents\\Projects\\herdr-orchestration · Read Q-2441\n"
LIVE_TEXT = ("[team from dev-lead] Long report ready. Read C:"
             "\\Users\\caspe\\Documents\\Projects\\herdr-"
             "orchestration\\.hx\\outbox\\dev__lead\\44dec48acd1841ab8206158bb7780674.json.")
LIVE_SENDER = {"address": "t10n", "name": "dev-lead"}
LIVE_SCREEN = (
    '› <hc from="t10n">[team from dev-lead] Long report ready. Read C:\n'
    "  \\Users\\caspe\\Documents\\Projects\\herdr-\n"
    "  orchestration\\.hx\\outbox\\dev__lead\\44dec48acd1841ab8206158bb7780674.json.</hc>\n"
    "\n" + LIVE_STATUS +
    "  session brief\n"
    "  tab to queue message\n"
)


class Pane(host.HcHost):
    def __init__(self, *screens, live=None):
        self.screens, self.live, self.keys = list(screens), live or seat(), []

    def read_address(self, address, lines=200):
        assert address == "t9"
        text = self.screens.pop(0) if len(self.screens) > 1 else self.screens[0]
        return host.ReadText(text, complete=True, how="screen")

    def _member_at(self, address):
        return self.live

    def _run(self, *args, **_):
        self.keys.append(args)
        return subprocess.CompletedProcess(args, 0, "", "")

    def submit(self, text=TEXT):
        self.submit_staged(seat(), SENDER, text)
        return self.keys


ONE_ENTER = [("keys", "t9", "enter")]


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch, request):
    if "scenario" not in request.fixturenames:
        monkeypatch.setattr(host.time, "sleep", lambda _: None)


@pytest.mark.parametrize("who", ["t1", "t1 dev-lead"])
def test_our_staged_message_gets_exactly_one_enter(who):
    assert Pane(staged(who=who)).submit() == ONE_ENTER


def test_a_scrolled_up_pane_gets_no_enter():
    assert Pane(staged(footer="\n\n" + STATUS + "  esc latest      ⚠ 2 warnings · f2 to view\n")).submit() == []


def test_an_empty_composer_is_no_proof_the_message_went_in():
    assert Pane(EMPTY, EMPTY, staged()).submit() == ONE_ENTER


def test_a_paste_that_arrives_in_parts_is_waited_out():
    assert Pane('› <hc from="t1 dev-lead">[team fr' + FOOTER, staged()).submit() == ONE_ENTER


def test_a_message_already_in_the_transcript_gets_no_enter():
    assert Pane(staged(footer="\n\n") + EMPTY).submit() == []


@pytest.mark.parametrize("screen", [
    staged(before="my own draft, do not send "),
    staged(after=" and my own words"),
    staged(who="t2 dev-sol1"),
    staged(text="Another message that ends in " + TEXT[-60:]),
    "› my own draft" + FOOTER,
    "› [Pasted Content 1228 chars]" + FOOTER,
    staged(footer="\n\n"),
    staged(footer="\n\n" + STATUS + "\n  Allow this command?\n  1. Yes\n  2. No\n"),
    staged(text=TEXT.replace("exactly that", "exactlythat")),
    staged(footer="\n\n" + STATUS + "  Allow this command? esc to interrupt\n  Yes - esc to interrupt\n"),
    staged(footer="\n\n  Switch model?\n  Yes\n" + FOOTER),
    "› 1. Yes, run it\n  2. No\n",
    "",
])
def test_anything_but_exactly_our_message_is_never_submitted(screen):
    assert Pane(screen).submit() == []


@pytest.mark.parametrize("change", [
    {"session_id": "s2"}, {"pid": 8}, {"created_ms": 6}, {"kind": "opencode"}, {"role": "sol1"},
    {"team": "other"}, {"status": "blocked"}, {"status": "error"}, {"pid": None}])
def test_a_pane_that_changed_hands_or_waits_on_a_prompt_gets_no_enter(change):
    assert Pane(staged(), live=seat(**change)).submit() == []


def test_a_new_codex_that_just_got_its_session_id_is_the_same_seat():
    pane = Pane(staged())
    pane.submit_staged(seat(session_id=None), SENDER, TEXT)
    assert pane.keys == ONE_ENTER


def test_a_failed_read_ends_quietly():
    pane = Pane(staged())
    pane.read_address = lambda *_: (_ for _ in ()).throw(RuntimeError("no screen"))
    assert pane.submit() == []


def test_an_old_copy_in_the_transcript_does_not_end_the_wait():
    old = staged(footer="\n\n") + EMPTY
    pane = Pane(old, staged(footer="\n\n") + staged())
    pane.submit_staged(seat(), SENDER, TEXT, old)
    assert pane.keys == ONE_ENTER


FOREIGN = '<hc from="t77 dev-other">[team from dev-lead] Continue with unit two.</hc>'


def test_another_seats_same_words_in_the_box_get_no_enter_and_no_receipt(scenario):  # noqa: F811
    hc = scenario("foreign-draft")
    hc.on_transport = lambda: setattr(hc, "draft", FOREIGN)
    code, path = hc.dispatch("Continue with unit two.")
    assert (hc.keys, code, record(path)["delivered"]) == ([], 1, False)


def test_another_seats_same_words_in_the_transcript_are_no_receipt(scenario):  # noqa: F811
    hc = scenario("foreign-history")
    hc.on_transport = lambda: setattr(hc, "history", f"› {FOREIGN}\n\n")
    code, path = hc.dispatch("Continue with unit two.")
    assert (hc.keys, code, record(path)["delivered"]) == ([], 1, False)


def test_a_seat_replaced_during_the_send_gets_no_enter(scenario):  # noqa: F811
    hc = scenario("replaced")

    def replace():
        hc.sol_orch.update(session_id="replacement", pid=999, created_ms=999)
        hc.draft = '<hc from="t24 dev-lead">[team from dev-lead] Continue with unit two.</hc>'

    hc.on_transport = replace
    code, path = hc.dispatch("Continue with unit two.")
    assert (hc.keys, code, record(path)["delivered"]) == ([], 1, False)


def test_a_seat_replaced_while_taking_back_our_queued_message_gets_no_enter(scenario):  # noqa: F811
    hc = scenario("queue")
    own = '<hc from="t24 dev-lead">[team from dev-lead] Preserve two words and continue.</hc>'
    hc.on_transport = lambda: setattr(
        hc, "queue", f"• Queued follow-up inputs\n  ↳ {own}\n    shift+← edit last queued message\n\n")
    run = hc._run

    def swap(*args, **kwargs):
        done = run(*args, **kwargs)
        if args[0] == "keys" and "shift+left" in args:
            hc.sol_orch.update(session_id="replacement", pid=999, created_ms=999)
        return done

    hc._run = swap
    code, path = hc.dispatch()
    assert "enter" not in hc.keys and code == 1 and not record(path)["delivered"]


def test_our_own_message_in_the_transcript_is_the_receipt(scenario):  # noqa: F811
    hc = scenario("own-history")
    hc.sol_orch["session_reason"] = None  # Screen-only adapter. Bound variant in test_q2603.
    own = '<hc from="t24 dev-lead">[team from dev-lead] Continue with unit two.</hc>'
    hc.on_transport = lambda: setattr(hc, "history", f"› {own}\n\n")
    code, path = hc.dispatch("Continue with unit two.")
    assert (hc.keys, code, record(path)["receipt"]) == ([], 0, "steered")


def test_hx_say_uses_the_separate_enter(scenario, monkeypatch):  # noqa: F811
    hc = scenario("submit")
    hc.sol_orch["session_reason"] = None  # Screen-only adapter. Bound variant in test_q2603.
    calls = []
    monkeypatch.setattr(type(hc), "submit_staged", lambda self, *args: calls.append(args), raising=False)
    hc.dispatch("Continue with unit two.")
    (before, sender, text, _), = calls
    assert (before["address"], sender["address"]) == ("t8m", "t24")
    assert text == hc.calls[0] == "[team from dev-lead] Continue with unit two."


def test_a_long_message_is_typed_as_a_pointer_to_its_record(scenario):  # noqa: F811
    hc = scenario("long")
    body = "STATUS: done. WHY: " + "every finding is written out here. " * 10 + "END"
    _, path = hc.dispatch(body)
    typed, = hc.calls
    assert len(typed) <= say.POINTER_MAX_CHARS and path.resolve().as_posix() in typed
    assert record(path)["body"] == body


@pytest.mark.parametrize("kind", ["codex", "claude"])
def test_a_replacements_turn_is_no_receipt_for_an_idle_seat(scenario, kind):  # noqa: F811
    hc = scenario(f"idle-replaced-{kind}")
    hc.sol_orch.update(status="idle")

    def run(*args, **_):
        if args[0] == "keys":
            hc.keys.extend(args[2:])
        else:
            hc.calls.append(args[2])
            hc.sol_orch.update(session_id="replacement", pid=999, created_ms=999, turn=8, status="working", kind=kind)
        return subprocess.CompletedProcess(args, 0, '{"started":true,"status":"idle","turn":7}')

    hc._run = run
    code, path = hc.dispatch("Continue with unit two.")
    assert len(hc.calls) == 1 and hc.keys == []
    assert not record(path)["delivered"]


def flat_send(hc, on_send, status="working"):
    """Drive the ordinary, non-steering path and the idle path with a chosen host reply."""
    hc.sol_orch.update(name="dev-codex", role="codex")
    run = hc._run

    def reply(*args, **kwargs):
        if args[0] != "send":
            return run(*args, **kwargs)
        hc.calls.append(args[2])
        on_send(args[2])
        return subprocess.CompletedProcess(args, 0, f'{{"started":false,"status":"{status}","turn":7}}')

    hc._run = reply
    hc.sol_orch["status"] = "idle"
    code = say.say("codex", "Continue with unit two.")
    (path,) = hc.outbox.glob("*.json")
    return code, record(path)


def test_an_approval_question_gets_no_enter_from_the_older_fallback(scenario):  # noqa: F811
    hc = scenario("modal")
    question = EMPTY.rstrip("\n") + "\n  Would you like to run this command?\n  1. Yes\n  2. No\n"

    def ask(_):
        hc.sol_orch["status"] = "idle"
        hc.read = lambda *a: host.ReadText(question, complete=True, how="screen")

    code, row = flat_send(hc, ask)
    assert (hc.keys, code, row["delivered"]) == ([], 1, False)


def test_a_replacements_turn_is_no_receipt_on_the_ordinary_path(scenario):  # noqa: F811
    hc = scenario("flat-replaced")
    code, row = flat_send(hc, lambda _: hc.sol_orch.update(
        session_id="replacement", pid=999, created_ms=999, turn=8))
    assert (hc.keys, code, row["delivered"]) == ([], 1, False)


@pytest.mark.parametrize("status", ["idle", "working"])
def test_somebody_elses_turn_is_no_receipt_for_ours(scenario, status):  # noqa: F811
    hc = scenario(f"unrelated-{status}")
    hc.sol_orch["status"] = status

    def other(_):
        hc.history = f"› {FOREIGN}\n\n"
        hc.sol_orch.update(turn=8, status="working")

    code, row = flat_send(hc, other, status)
    assert (hc.keys, code, row["delivered"]) == ([], 1, False)


@pytest.mark.parametrize("status", ["idle", "working"])
def test_our_message_on_screen_is_the_receipt_without_a_new_turn(scenario, status):  # noqa: F811
    """Q-2454: Codex took it, but its turn number had not moved yet."""
    hc = scenario(f"own-{status}")
    hc.sol_orch["session_reason"] = None  # Screen-only adapter. Bound variant in test_q2603.
    hc.sol_orch["status"] = status

    def took(text):
        hc.history = f'› <hc from="t24 dev-lead">{text}</hc>\n\n'
        hc.sol_orch["status"] = "working"

    code, row = flat_send(hc, took, status)
    assert (hc.keys, code, row["receipt"]) == ([], 0, "submitted")


OWN = '<hc from="t24 dev-lead">[team from dev-lead] Continue with unit two.</hc>'


@pytest.mark.parametrize("queue", [
    f"• Queued follow-up inputs\n  ↳ {OWN} creator words do not send\n    shift+← edit last queued message\n\n",
    f"• Example of a format\n  ↳ {OWN}\n  This is a quote, not a queue.\n\n",
    f"• Queued follow-up inputs\n  ↳ {OWN}\n    shift+← edit last queued message\n\n",
])
def test_a_queue_on_screen_is_no_receipt(scenario, queue):  # noqa: F811
    hc = scenario("queue-no-receipt")
    code, row = flat_send(hc, lambda _: setattr(hc, "queue", queue))
    assert (hc.keys, code, row["delivered"]) == ([], 1, False)


@pytest.mark.parametrize("queue", [
    f"• Queued follow-up inputs\n  ↳ {FOREIGN}\n    shift+← edit last queued message\n\n",
    f"• Queued follow-up inputs\n  ↳ {OWN} creator words\n    shift+← edit last queued message\n\n",
    f"• Example of a format\n  ↳ {OWN}\n    shift+← edit last queued message\n\n",
])
def test_only_our_own_exact_queued_message_is_taken_back(scenario, queue):  # noqa: F811
    hc = scenario("queue-foreign")
    hc.on_transport = lambda: setattr(hc, "queue", queue)
    code, path = hc.dispatch("Continue with unit two.")
    assert (hc.keys, code, record(path)["delivered"]) == ([], 1, False)


@pytest.mark.parametrize("change", [{"pid": 999}, {"created_ms": 999}, {"session_id": "other"}])
def test_a_changed_process_with_our_draft_gets_no_enter_on_the_idle_path(scenario, change):  # noqa: F811
    hc = scenario("idle-process")
    hc.sol_orch["status"] = "idle"

    def run(*args, **_):
        if args[0] == "keys":
            hc.keys.extend(args[2:])
            return subprocess.CompletedProcess(args, 0, "")
        hc.calls.append(args[2])
        hc.sol_orch.update(change)
        hc.draft = f'<hc from="t24 dev-lead">{args[2]}</hc>'
        return subprocess.CompletedProcess(args, 0, '{"started":false,"status":"idle","turn":7}')

    hc._run = run
    hc.read = lambda *_: host.ReadText(f"› {hc.draft}\n\n{STATUS}", complete=True, how="screen")
    code, path = hc.dispatch("Continue with unit two.")
    assert len(hc.calls) == 1
    assert (hc.keys, code, record(path)["delivered"]) == ([], 1, False)


def test_nothing_is_cleared_when_the_seat_changes_while_taking_a_message_back(scenario):  # noqa: F811
    from hx import say_receipts
    hc = scenario("clear")
    text = TEXT_OF_FAKE
    hc.queue = (f'• Queued follow-up inputs\n  ↳ <hc from="t24 dev-lead">{text}</hc>\n'
                "    shift+← edit last queued message\n\n")
    before, run = hc.sol_orch.copy(), hc._run

    def swap(*args, **kwargs):
        done = run(*args, **kwargs)
        hc.sol_orch["pid"] = 999
        return done

    screen, staged = say_receipts._read_composer(hc, "dev-sol-orch", "codex")
    assert say_receipts._codex_last_queued_is_ours(screen, text, hc.lead)
    hc._run = swap
    assert not say_receipts._codex_pop_followup(hc, before, "dev-sol-orch", screen, staged, text, hc.lead)
    assert hc.keys == ["shift+left"]


class SpinnerPane(Pane):
    def __init__(self, titles, *screens):
        super().__init__(*screens, live=seat(title=titles[0]))
        self.titles = list(titles)

    def _member_at(self, address):
        title = self.titles.pop(0) if len(self.titles) > 1 else self.titles[0]
        return seat(title=title)


def test_the_live_wrapped_title_screen_gets_its_one_enter():
    pane = Pane(LIVE_SCREEN, live=seat(title=LIVE_TITLE))
    pane.submit_staged(seat(), LIVE_SENDER, LIVE_TEXT)
    assert pane.keys == ONE_ENTER


def test_a_name_wrapped_over_two_rows_gets_its_one_enter():
    footer = ("\n\n  GPT-6.3-Astra medium · ~\\repo · Read Q-2441\n"
              "  session brief\n  over two rows\n  tab to queue message\n")
    pane = Pane(staged(footer=footer),
                live=seat(title="⠹ Read Q-2441 session brief over two rows | herdr-orchestration"))
    assert pane.submit() == ONE_ENTER


def test_a_question_under_the_status_line_gets_no_enter_without_a_wrapped_name():
    footer = "\n\n" + LIVE_STATUS + "  Would you like to run this command?\n  1. Yes\n  2. No\n"
    assert Pane(staged(footer=footer), live=seat()).submit() == []


def test_a_question_under_the_status_line_gets_no_enter_with_a_wrapped_name():
    footer = ("\n\n" + LIVE_STATUS + "  session brief\n"
              "  Would you like to run this command?\n  1. Yes\n  2. No\n")
    assert Pane(staged(footer=footer), live=seat(title=LIVE_TITLE)).submit() == []


def test_a_title_matching_only_the_questions_first_words_gets_no_enter():
    footer = "\n\n" + LIVE_STATUS + "  session brief? Run it\n"
    assert Pane(staged(footer=footer), live=seat(title=LIVE_TITLE)).submit() == []


def test_another_seats_title_gets_no_enter():
    pane = Pane(LIVE_SCREEN, live=seat(title="⠹ Read Q-2442 other brief | herdr-orchestration"))
    pane.submit_staged(seat(), LIVE_SENDER, LIVE_TEXT)
    assert pane.keys == []


@pytest.mark.parametrize("live", [seat(), seat(title=None), seat(title="")])
def test_no_title_gets_no_enter(live):
    pane = Pane(LIVE_SCREEN, live=live)
    pane.submit_staged(seat(), LIVE_SENDER, LIVE_TEXT)
    assert pane.keys == []


def test_a_title_cut_with_an_ellipsis_gets_no_enter():
    pane = Pane(LIVE_SCREEN, live=seat(title="⠹ Read Q-2441 session… | herdr-orchestration"))
    pane.submit_staged(seat(), LIVE_SENDER, LIVE_TEXT)
    assert pane.keys == []


def test_a_changing_spinner_still_matches_the_same_title():
    partial = '› <hc from="t10n">[team fr\n\n' + LIVE_STATUS + "  tab to queue message\n"
    pane = SpinnerPane(["⠹ Read Q-2441 session brief | herdr-orchestration",
                        "⠸ Read Q-2441 session brief | herdr-orchestration"],
                       partial, LIVE_SCREEN)
    pane.submit_staged(seat(), LIVE_SENDER, LIVE_TEXT)
    assert pane.keys == ONE_ENTER


def test_the_title_is_read_from_the_one_seat_detail_lookup():
    detail = {"address": "t2461", "labels": {"team": "dev", "role": "sol-orch"},
              "status": {"app": "codex", "state": "working"},
              "created_ms": 5, "pid": 7, "session_id": "s1", "turn": 3,
              "title": LIVE_TITLE}

    class Host(host.HcHost):
        def __init__(self):
            super().__init__()
            self.gets, self.keys_seen = 0, []

        def _run(self, *args, **kwargs):
            if args[0] == "get":
                self.gets += 1
                return subprocess.CompletedProcess(args, 0, json.dumps(detail), "")
            if args[0] == "read":
                return subprocess.CompletedProcess(
                    args, 0, json.dumps({"text": LIVE_SCREEN, "complete": True}), "")
            if args[0] == "keys":
                self.keys_seen.append(args[2:])
                return subprocess.CompletedProcess(args, 0, "", "")
            raise AssertionError(args)

    hc = Host()
    hc.submit_staged(seat(address="t2461", session_id=None), LIVE_SENDER, LIVE_TEXT)
    assert (hc.gets, hc.keys_seen) == (1, [("enter",)])

def test_a_truncated_title_matching_a_truncated_screen_row_gets_no_enter():
    footer = "\n\n" + LIVE_STATUS + "  session…\n  tab to queue message\n"
    pane = Pane(staged(footer=footer),
                live=seat(title="⠹ Read Q-2441 session… | herdr-orchestration"))
    assert pane.submit() == []


def test_a_punctuation_prefix_on_the_title_gets_no_enter():
    pane = Pane(LIVE_SCREEN, live=seat(title="! Read Q-2441 session brief | herdr-orchestration"))
    pane.submit_staged(seat(), LIVE_SENDER, LIVE_TEXT)
    assert pane.keys == []


NARROW_CODEX_FOOTER = (
    "\n\n"
    "  GPT-6.2 Sol medium ·\n"
    "  ~\\Documents\\Projects\\herdr-\n"
    "  orchestration\n"
    "               ⚠ 2 warnings · f2 to view\n"
)


def test_q3484_exact_staged_draft_in_narrow_codex_footer_gets_one_enter():
    assert Pane(staged(footer=NARROW_CODEX_FOOTER)).submit() == ONE_ENTER


def test_q3484_narrow_footer_mismatched_draft_gets_no_enter():
    assert Pane(staged(text="Another instruction entirely", footer=NARROW_CODEX_FOOTER)).submit() == []


def test_q3484_narrow_footer_without_a_visible_cursor_gets_no_enter():
    screen = "transcript without a composer prompt\n" + NARROW_CODEX_FOOTER
    assert Pane(screen).submit() == []


def test_q3484_narrow_footer_changed_process_gets_no_enter():
    assert Pane(staged(footer=NARROW_CODEX_FOOTER), live=seat(pid=999, created_ms=999)).submit() == []


def test_q3484_scrolled_up_esc_latest_gets_no_enter_even_with_exact_draft():
    footer = NARROW_CODEX_FOOTER.replace(
        "               ⚠ 2 warnings · f2 to view\n",
        "  esc latest                                    ⚠ 2 warnings · f2 to view\n")
    assert Pane(staged(footer=footer)).submit() == []


def test_q3484_narrow_footer_already_proven_input_gets_no_second_enter():
    assert Pane(staged(footer="\n\n") + EMPTY).submit() == []


def test_q3484_idle_exact_proof_accepts_the_narrow_footer_without_scrollback():
    from hx import say_receipts

    screen = host.ReadText(staged(footer=NARROW_CODEX_FOOTER), complete=True, how="screen")
    assert say_receipts._exact_codex_draft(screen, TEXT, SENDER) is True


def test_q3484_idle_exact_proof_never_enters_out_of_esc_latest_scrollback():
    from hx import say_receipts

    footer = NARROW_CODEX_FOOTER.replace(
        "               ⚠ 2 warnings · f2 to view\n",
        "  esc latest                                    ⚠ 2 warnings · f2 to view\n")
    screen = host.ReadText(staged(footer=footer), complete=True, how="screen")
    assert say_receipts._exact_codex_draft(screen, TEXT, SENDER) is False
