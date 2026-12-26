from __future__ import annotations

import os
from pathlib import Path

import pytest

from hx import briefs, vocabulary


@pytest.fixture
def pages(tmp_path: Path) -> Path:
    root = tmp_path / "game-vocabulary"
    (root / "references").mkdir(parents=True)
    (root / "SKILL.md").write_text(
        "# Game vocabulary\n\n## How to use it\nName terms; always.\n\n"
        "## Game feel\nCoyote time; jump buffering; screen shake / trauma; TAA (temporal anti-aliasing).\n",
        encoding="utf-8",
    )
    (root / "references" / "story.md").write_text("# Story\n\n### fail forward\nMeans: x\n", encoding="utf-8")
    return root


GAME = "Load the poteto-mode and game-vocabulary skills.\n# A new jump\n"


def check(text: str, pages: Path) -> str | None:
    return vocabulary.terms_error(Path("b.md"), text, pages)


def test_creative_work_without_words_is_refused_with_the_fix(pages: Path) -> None:
    message = check("# Fencewalk gets a new stop\n", pages)
    assert message and "names no Terms line" in message and "references/" in message


def test_three_known_words_from_list_or_pages_pass(pages: Path) -> None:
    assert check(GAME + "Terms: coyote time (80 ms), trauma, fail forward\n", pages) is None


def test_invented_words_are_named_in_the_refusal(pages: Path) -> None:
    message = check(GAME + "Terms: coyote time, niceness, wow factor\n", pages)
    assert message and "niceness" in message and "names 1 known" in message


def test_how_to_use_prose_is_not_vocabulary(pages: Path) -> None:
    assert "always" not in vocabulary.words(pages)


def test_none_needs_a_reason(pages: Path) -> None:
    assert check(GAME + "Terms: none, only moves files\n", pages) is None
    assert check(GAME + "Terms: none\n", pages) is not None


def test_other_work_is_left_alone(pages: Path) -> None:
    assert check("# Faster message delivery\nSeen in the kintsugi worktree.\n", pages) is None


def test_the_send_command_refuses_a_real_brief_after_the_cutover(
    tmp_path: Path, pages: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(vocabulary.terms_error, "__defaults__", (pages,))
    directory = tmp_path / ".hx" / "briefs"
    directory.mkdir(parents=True)
    brief = directory / "jump.md"
    brief.write_text(
        GAME + "Jotarium: Q-379\nOutside check: play it.\nInvariants: rules\nBlast radius: one file\n",
        encoding="utf-8",
    )
    after, before = briefs.TERMS_CUTOVER + 1, briefs.TERMS_CUTOVER - 1
    os.utime(brief, (after, after))
    with pytest.raises(briefs.BriefError, match="names no Terms line"):
        briefs.validate_message(f"Read {brief}", directory)
    os.utime(brief, (before, before))
    briefs.validate_message(f"Read {brief}", directory)
