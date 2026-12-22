"""Synthetic Q-2416 live Cloud footer structure probes."""

import pytest

from hx import team_structure

CLOUD = "Cloud \N{MIDDLE DOT} Free (powered by SWE-2.1)"
TRACE_TIP = "Press Ctrl+O to view the full thinking trace"
RATING = "Press alt+↑/alt+↓ to rate a response (thumbs up/down)"
UPDATE = "Update v3000.18.2 available!"


def lines(*rows):
    return "\n".join(rows)


@pytest.mark.parametrize("screen", [
    lines(CLOUD, RATING, UPDATE),
    lines(CLOUD, "Press alt+↑/alt+↓ to rate a response (thumbs", "up/down)", UPDATE),
    lines(CLOUD + "                                     " + TRACE_TIP,
          "Press alt+↑/alt+↓ to rate a response (thumbs", "up/down)", UPDATE),
    lines(CLOUD, TRACE_TIP, RATING, UPDATE),
    lines(CLOUD, RATING, TRACE_TIP, UPDATE),
    lines(CLOUD + "                                     Press Ctrl+P to open command palette", RATING, UPDATE),
    lines(CLOUD + "                                     Press Ctrl+P to open command", "palette", RATING, UPDATE),
    lines(CLOUD + "                                     Press Ctrl+O to view the full", "thinking trace", RATING, UPDATE),
    lines(CLOUD, "Press Ctrl+P to open command", "palette", UPDATE),
    lines(CLOUD, "Press Ctrl+O to view the full", "thinking trace", UPDATE),
    lines(CLOUD, "Press Ctrl+O to view the full thinking", "trace", UPDATE),
    lines(CLOUD, "Press Ctrl+O to view the", "full thinking trace", UPDATE),
    lines(CLOUD, "Press Ctrl+O to view", "the full thinking trace", UPDATE),
    lines(CLOUD, "Press Ctrl+K to clear", UPDATE),
    lines(CLOUD, UPDATE),
])
def test_live_v3000_free_footer_structure_is_free(screen):
    assert team_structure.cloud_footer_state(screen) == "free"


def test_live_footer_below_the_composer_rule_is_real_screen_structure():
    screen = lines(
        "chat output",
        "❭ Ask Devin to build features, fix bugs, or work on your code",
        "────────────────────────────────────────────────────────────────────────────────",
        CLOUD,
        "Press alt+↑/alt+↓ to rate a response (thumbs",
        "up/down)",
        UPDATE,
    )
    assert team_structure.cloud_footer_state(screen) == "free"


@pytest.mark.parametrize(("screen", "state"), [
    (lines("Cloud \N{MIDDLE DOT} Pro", RATING, UPDATE), "nonfree"),
    (lines("Cloud \N{MIDDLE DOT} Metered", RATING, UPDATE), "nonfree"),
    (lines(CLOUD + " / Metered", RATING, UPDATE), "unknown"),
    (lines("Cloud \N{MIDDLE DOT}", RATING, UPDATE), "unknown"),
    (lines(CLOUD + " unexpected rotating text", RATING, UPDATE), "unknown"),
    (lines(CLOUD + " Press Ctrl+P to open command palette / Metered", RATING, UPDATE), "unknown"),
    (lines(CLOUD, "Press Ctrl+P to open command palette / Pro", UPDATE), "unknown"),
    (lines(CLOUD + " Press Ctrl+P to open command palette Metered", RATING, UPDATE), "unknown"),
    (lines(CLOUD + " Press Ctrl+P to open Pro / Metered plan", RATING, UPDATE), "unknown"),
    (lines(CLOUD, "Press P to view", "Metered mode", UPDATE), "unknown"),
    (lines(CLOUD, "Press P to view", "other output", UPDATE), "unknown"),
    (lines(CLOUD, "Press Ctrl+P to view", "other output", UPDATE), "unknown"),
    (lines(CLOUD, "Press Ctrl+K to clear", "Metered", UPDATE), "unknown"),
    (lines(CLOUD, TRACE_TIP, "Metered", UPDATE), "unknown"),
    (lines(CLOUD, TRACE_TIP, "Pro", UPDATE), "unknown"),
    (lines(CLOUD, "PressCtrl+Ptoopenpalette", UPDATE), "unknown"),
    (lines(CLOUD, "Press alt+↑/alt+↓ to rate a response (thumbs up/down", UPDATE), "unknown"),
])
def test_nonfree_mixed_malformed_or_adversarial_footer_modes_fail_closed(screen, state):
    assert team_structure.cloud_footer_state(screen) == state


@pytest.mark.parametrize("screen", [
    lines(CLOUD, RATING, UPDATE, "unexpected trailing text"),
    lines(CLOUD, RATING, "unexpected trailing text", UPDATE),
    lines("❭ " + CLOUD, RATING, UPDATE),
    lines("assistant output", CLOUD, RATING, UPDATE, "later output"),
    lines("assistant output", CLOUD, RATING, UPDATE),
    lines("assistant output", "❭ typed composer text", CLOUD, RATING, UPDATE),
])
def test_false_free_or_unknown_trailing_text_is_not_live_footer_proof(screen):
    assert team_structure.cloud_footer_state(screen) != "free"


def test_stale_free_text_above_ordinary_output_is_absent_not_proof():
    screen = lines(
        "prior output", CLOUD, RATING, UPDATE,
        "later output", "still later", "latest output", "bottom",
    )
    assert team_structure.cloud_footer_state(screen) == "absent"
