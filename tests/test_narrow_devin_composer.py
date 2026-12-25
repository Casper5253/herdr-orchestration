"""25 Dec: Cloud 1 sat in a narrow pane and every brief was held as 'composer not empty'."""
from hx import host


def test_a_placeholder_cut_off_by_a_narrow_pane_is_an_empty_composer():
    assert host._composer_empty("Ask Devin to build features, fix bugs…", "devin")


def test_a_real_draft_still_holds_the_message():
    for draft in ("Ask Devin to build a clock…", "Ask Devin…", "Ask Devin to build features, fix bugs", "wait…"):
        assert not host._composer_empty(draft, "devin"), draft
