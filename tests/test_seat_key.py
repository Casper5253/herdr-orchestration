import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location("seat_key", Path(__file__).parents[1] / "team/seat_key.py")
k = importlib.util.module_from_spec(spec)
spec.loader.exec_module(k)

MODEL = """  Approaching rate limits
  Switch to gpt-6-luna for lower credit usage?
{0} 1. Switch to gpt-6-luna                   Fast and affordable model for easier tasks.
{1} 2. Keep current model
{2} 3. Keep current model (never show again)  Hide future rate limit reminders about
                                            switching models
  enter select · esc back"""
ASK = """  Would you like to run the following command?
  $ git push --force
› 1. Yes, proceed (y)
  2. No, and tell Codex what to do differently (esc)
  Press enter to confirm or esc to cancel"""
EMPTY = "› <hc from=\"t10n\">[team from dev-lead] old</hc>\n• Done.\n› Ask Codex to do anything\n  GPT-6.2-Sol medium"
STUCK = "• Done.\n› <hc from=\"t11j\">[team from dev-astra] New brief</hc>\n  GPT-6.2-Sol medium"
DRAFT = "• Done.\n› please also look at the\n  GPT-6.2-Sol medium"


def test_the_model_question_reports_the_option_under_the_cursor():
    assert k.model_choice(MODEL.format("›", " ", " ")) == "switch"
    assert k.model_choice(MODEL.format(" ", "›", " ")) == "keep"
    assert k.model_choice(MODEL.format(" ", " ", "›")) == "other"
    assert k.model_choice(ASK) is None


def test_submit_only_presses_enter_on_an_unsent_team_message():
    k.check_submit(STUCK, "codex")
    for screen in (EMPTY, DRAFT, ASK, STUCK + "\n" + ASK, MODEL.format("›", " ", " ")):
        with pytest.raises(k.Refused):
            k.check_submit(screen, "codex")


def test_compact_needs_an_idle_seat_and_an_empty_composer():
    k.check_compact(EMPTY, "codex", "idle")
    k.check_compact("❭ Ask Devin to build features, fix bugs, or work on your code", "devin", "done")
    for screen, status in ((EMPTY, "working"), (EMPTY, "blocked"), (DRAFT, "idle"), (STUCK, "idle"), (ASK, "idle")):
        with pytest.raises(k.Refused):
            k.check_compact(screen, "codex", status)


def test_compact_sends_only_the_exact_command():
    k.check_compact("› /compact", "codex", "idle", typed=True)
    for text in ("› /", "› /compact now", "› compact"):
        with pytest.raises(k.Refused):
            k.check_compact(text, "codex", "idle", typed=True)


def test_never_the_lead_another_team_or_an_ambiguous_seat():
    seat = lambda a, role, team="dev", agent="codex": {
        "address": a, "name": f"dev-{role}", "agent": agent, "labels": {"team": team, "role": role}}
    live = [seat("t1", "lead"), seat("t2", "sol1"), seat("t3", "sol2", "other"), seat("t4", "x"), seat("t5", "x"),
            seat("t6", "opencode1", agent="opencode")]
    assert k.find("sol1", live) == ("t2", "sol1", "codex")
    for name in ("lead", "t1", "sol2", "x", "opencode1", "nobody"):
        with pytest.raises(k.Refused):
            k.find(name, live)


def test_state_reads_both_shapes_hc_returns():
    assert k.state({"status": {"app": "codex", "state": "idle"}}) == k.state({"status": "idle"}) == "idle"
    assert k.state({}) is None
