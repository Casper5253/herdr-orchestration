"""Q-3254: reset proof must distinguish an empty prompt from a human draft."""

import importlib.util
from pathlib import Path

import pytest

from hx import reset_proof

SPEC = importlib.util.spec_from_file_location(
    "team_reset", Path(__file__).parents[1] / "tools" / "team_reset.py")
team_reset = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(team_reset)

CODEX_DRAFT = (
    ">_ OpenAI Codex (v0.180.0)\n"
    "› Please Ask the lead for help\n"
    "  GPT-6.2 Sol medium"
)
DEVIN_DRAFT = (
    "✓ Started new session\n"
    "❭ Please Ask the lead for help\n"
    "──────────────\n"
    "SWE-2.1 XHigh"
)
OPENCODE_DRAFT = (
    'Ask anything… "Fix broken tests"\n'
    "  ┃ Please review this draft\n"
    "  ┃ Build · DeepSeek"
)


@pytest.mark.parametrize("kind,screen", [
    ("codex", CODEX_DRAFT),
    ("devin", DEVIN_DRAFT),
    ("opencode", OPENCODE_DRAFT),
])
def test_q3254_reported_draft_screens_are_not_fresh_for_shared_reset_proof(kind, screen):
    assert reset_proof.is_fresh_screen(screen, kind) is False


@pytest.mark.parametrize("kind,screen", [
    ("codex", CODEX_DRAFT),
    ("devin", DEVIN_DRAFT),
    ("opencode", OPENCODE_DRAFT),
])
def test_q3254_reported_draft_screens_are_not_fresh_for_team_reset(kind, screen):
    assert team_reset.is_fresh(screen, kind) is False


@pytest.mark.parametrize("kind,screen", [
    ("codex", ">_ OpenAI Codex (v0.180.0)\n› Ask Codex to do anything\n  GPT-6.2 Sol medium"),
    ("codex", "old\n>_ OpenAI Codex (v0.180.0)\n› Ask Codex to do anything\n"),
    ("devin", "✓ Started new session\n❭ Ask Devin to build features, fix bugs, or work on your code\n──────────────\nSWE-2.1 XHigh"),
    ("devin", "old\n ✓ Started new session\n❭ Ask Devin to build features, fix bugs…\n"),
    ("devin", "✓ Started new session\n❭ Ask Devin to build features, fix bugs…\n──────────────\nSWE-2.1 XHigh"),
    ("opencode", '┃\n┃  Ask anything… "Fix broken tests"\n┃\n┃  Build · DeepSeek\n╹' + '▀' * 79),
    ("opencode", 'Ask anything… "Fix broken tests"\nBuild · DeepSeek'),
])
def test_valid_empty_prompt_screens_stay_fresh(kind, screen):
    assert reset_proof.is_fresh_screen(screen, kind) is True


def test_realistic_opencode_home_screen_stays_fresh():
    screen = (Path(__file__).parent / "fixtures" / "q572" / "opencode-home.txt").read_text(encoding="utf-8")
    assert reset_proof.is_fresh_screen(screen, "opencode") is True


@pytest.mark.parametrize("kind,screen", [
    ("codex", ">_ OpenAI Codex (v0.180.0)\n› fix it\n• Done\n› Ask Codex to do anything\n  GPT-6.2 Sol medium"),
    ("devin", "✓ Started new session\n❭ old task\nDone.\n❭ Ask Devin to build features, fix bugs, or work on your code\n──────────────\nSWE-2.1 XHigh"),
    ("opencode", "Done.\n┃\n┃\n┃\n┃  Build · DeepSeek\n╹" + "▀" * 79),
])
def test_active_empty_composers_are_preflight_evidence_without_being_fresh(kind, screen):
    assert reset_proof.has_empty_composer(screen, kind) is True
    assert reset_proof.is_fresh_screen(screen, kind) is False


@pytest.mark.parametrize("kind,screen", [
    ("codex", CODEX_DRAFT),
    ("devin", DEVIN_DRAFT),
    ("opencode", OPENCODE_DRAFT),
])
def test_reported_draft_screens_are_not_empty_composers(kind, screen):
    assert reset_proof.has_empty_composer(screen, kind) is False


@pytest.mark.parametrize("kind,screen", [
    ("codex", "› \n"),
    ("devin", "❭ \n"),
])
def test_bare_prompt_glyphs_are_not_positive_empty_composer_proof(kind, screen):
    assert reset_proof.has_empty_composer(screen, kind) is False


def test_codex_scrollback_chrome_is_not_positive_empty_composer_proof():
    screen = "esc latest\n› Ask Codex to do anything\n"
    assert reset_proof.has_empty_composer(screen, "codex") is False


@pytest.mark.parametrize("fixture", [
    "q904-opencode-busy-before.txt",
    "q904-opencode-busy-after.txt",
])
def test_busy_opencode_screens_are_not_fresh(fixture):
    screen = (Path(__file__).parent / "fixtures" / fixture).read_text(encoding="utf-8")
    assert reset_proof.is_fresh_screen(screen, "opencode") is False


@pytest.mark.parametrize("kind,screen", [
    ("codex", ">_ OpenAI Codex (v0.180.0)\n› Please Ask the lead\n  for help\n  GPT-6.2 Sol medium"),
    ("codex", ">_ OpenAI Codex (v0.180.0)\n› Ask Codex to do anything\n  but please also review this\n  GPT-6.2 Sol medium"),
    ("devin", "✓ Started new session\n❭ Ask Devin to build features, fix bugs, or work on your code\n  and review this too\n──────────────\nSWE-2.1 XHigh"),
    ("devin", "✓ Started new session\n❭ Ask Devin to build features\n──────────────\nSWE-2.1 XHigh"),
    ("opencode", '┃\n┃  Ask anything… "Fix broken tests" please review this\n┃\n┃  Build · DeepSeek\n╹' + '▀' * 79),
])
def test_continuation_lines_and_placeholder_prefixes_are_drafts_not_empty_prompts(kind, screen):
    assert reset_proof.is_fresh_screen(screen, kind) is False


@pytest.mark.parametrize("kind,screen", [
    ("codex", ">_ OpenAI Codex (v0.180.0)\n› Ask Codex to do anything\n› Ask Codex to do anything\n"),
    ("devin", "✓ Started new session\n❭ Ask Devin to build features\n❭ Ask Devin to build features\n"),
    ("opencode", 'Ask anything… "Fix broken tests"\nAsk anything… "Fix broken tests"\nBuild · DeepSeek'),
])
def test_duplicate_prompts_are_ambiguous_not_fresh(kind, screen):
    assert reset_proof.is_fresh_screen(screen, kind) is False


@pytest.mark.parametrize("kind,screen", [
    ("codex", "› Ask Codex to do anything\n"),
    ("codex", ">_ OpenAI Codex (v0.180.0)\n"),
    ("devin", "❭ Ask Devin to build features\n"),
    ("devin", "✓ Started new session\n"),
    ("opencode", "Build · DeepSeek"),
    ("opencode", ""),
    ("unknown", "› Ask Codex to do anything\n"),
])
def test_missing_uncertain_or_unknown_proof_is_not_fresh(kind, screen):
    assert reset_proof.is_fresh_screen(screen, kind) is False


def test_opencode_after_a_finished_turn_is_empty_but_not_fresh():
    """Both live OpenCode seats on 28 December: idle, empty box, last turn still on screen."""
    screen = (
        "     All four granted runs passed.\n"
        "     ▣  Build · DeepSeek V4.1 Flash 1214 · 3m 52s\n"
        "  ┃\n  ┃\n  ┃\n  ┃  Build · DeepSeek V4.1 Flash 1214 OpenCode Go\n"
        "  ╹▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀▀\n"
        "   C:\\Users\\someone\\repo      110.5K (11%) · $0.04  ctrl+p commands\n"
    )
    assert reset_proof.has_empty_composer(screen, "opencode")
    assert not reset_proof.is_fresh_screen(screen, "opencode")
    draft = screen.replace("  ┃\n  ┃\n  ┃\n", "  ┃\n  ┃  Please review this draft\n  ┃\n")
    assert not reset_proof.has_empty_composer(draft, "opencode")
