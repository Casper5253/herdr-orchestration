"""One Jotarium item per brief, enforced at the hx say boundary."""
from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from hx import briefs

REAL_PAST_BRIEF = Path(__file__).parent / "fixtures" / "briefs" / "q1258-real-past.md"


def _brief(directory: Path, name: str, line: str | None) -> Path:
    path = directory / ".hx" / "briefs" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    text = (line + "\n") if line else "# Brief\n"
    path.write_text(text + "Outside check: the focused tests pass.\n", encoding="utf-8")
    return path


def test_a_unique_item_is_allowed(tmp_path: Path) -> None:
    _brief(tmp_path, "unique.md", "Jotarium: Q-379")
    briefs.validate_message(f"Read {tmp_path / '.hx' / 'briefs' / 'unique.md'}", tmp_path / ".hx" / "briefs")


def test_two_items_on_one_line_are_allowed(tmp_path: Path) -> None:
    _brief(tmp_path, "multi.md", "Jotarium: Q-379 and Q-436")
    briefs.validate_message(f"Read {tmp_path / '.hx' / 'briefs' / 'multi.md'}", tmp_path / ".hx" / "briefs")


def test_a_missing_item_names_the_fix(tmp_path: Path) -> None:
    path = _brief(tmp_path, "missing.md", None)
    with pytest.raises(briefs.BriefError, match="Create a child item for this round"):
        briefs.validate_message(f"Read {path}", path.parent)


def test_a_reused_item_names_the_other_brief(tmp_path: Path) -> None:
    _brief(tmp_path, "prior.md", "Jotarium: Q-437")
    path = _brief(tmp_path, "round2.md", "Jotarium: Q-437")
    with pytest.raises(briefs.BriefError, match="already used by prior.md"):
        briefs.validate_message(f"Read {path}", path.parent)


def test_a_missing_brief_file_is_refused(tmp_path: Path) -> None:
    with pytest.raises(briefs.BriefError, match="brief file not found"):
        briefs.validate_message(f"Read {tmp_path / '.hx' / 'briefs' / 'absent.md'}", tmp_path / ".hx" / "briefs")


def test_a_message_without_a_brief_pointer_is_ignored(tmp_path: Path) -> None:
    briefs.validate_message("Please review the changes", tmp_path / ".hx" / "briefs")


def test_pointer_detection_handles_windows_paths_and_duplicates(tmp_path: Path) -> None:
    path = _brief(tmp_path, "one.md", "Jotarium: Q-1")
    found = briefs.pointer_paths(f"{path} and {path}", path.parent)
    assert found == [path.resolve()]


def test_the_header_may_end_an_intro_line_and_examples_do_not_count(tmp_path: Path) -> None:
    path = tmp_path / ".hx" / "briefs" / "example.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "Load the skill. Jotarium: Q-379 and Q-436.\n\n"
        "The fix text mentions Jotarium: Q-123 and the old Q-437 case.\n",
        encoding="utf-8",
    )
    assert briefs.refs_for(path) == ["Q-379", "Q-436"]


def test_a_reused_item_names_the_exact_child_step(tmp_path: Path) -> None:
    _brief(tmp_path, "prior.md", "Jotarium: Q-437")
    path = _brief(tmp_path, "round2.md", "Jotarium: Q-437")
    with pytest.raises(briefs.BriefError) as exc:
        briefs.validate_message(f"Read {path}", path.parent)
    message = str(exc.value)
    assert "Create a child item for this round" in message
    assert "subtask cannot hold children" in message
    assert "invalidParent" in message
    assert "subtask's parent" in message
    assert "if Q-437 is a top-level item, create the child under Q-437" in message


def test_a_missing_item_names_the_same_child_step(tmp_path: Path) -> None:
    path = _brief(tmp_path, "missing.md", None)
    with pytest.raises(briefs.BriefError) as exc:
        briefs.validate_message(f"Read {path}", path.parent)
    message = str(exc.value)
    assert "Create a child item for this round" in message
    assert "subtask cannot hold children" in message
    assert "invalidParent" in message


def _real_past_brief(tmp_path: Path) -> Path:
    path = tmp_path / ".hx" / "briefs" / "q1258-real-past.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(REAL_PAST_BRIEF, path)
    return path


def _mtime(path: Path, value: float) -> None:
    os.utime(path, (value, value))


def test_a_real_past_brief_without_outside_check_is_refused_after_cutover(tmp_path: Path) -> None:
    path = _real_past_brief(tmp_path)
    after = briefs.OUTSIDE_CHECK_CUTOVER + 1
    _mtime(path, after)

    with pytest.raises(briefs.BriefError) as exc:
        briefs.validate_message(f"Read {path}", path.parent)

    message = str(exc.value)
    assert "names no Outside check" in message
    assert "add `Outside check: <what outside the agents proves it>` to the Goal" in message


def test_a_real_past_brief_with_outside_check_passes_after_cutover(tmp_path: Path) -> None:
    path = _real_past_brief(tmp_path)
    text = path.read_text(encoding="utf-8")
    path.write_text(
        text.replace(
            "## Goal\n",
            "## Goal\nOutside check: the targeted property tests and typecheck pass.\n",
            1,
        ),
        encoding="utf-8",
    )
    after = briefs.OUTSIDE_CHECK_CUTOVER + 1
    _mtime(path, after)

    briefs.validate_message(f"Read {path}", path.parent)


def test_a_real_past_brief_before_cutover_does_not_block_a_resend(tmp_path: Path) -> None:
    path = _real_past_brief(tmp_path)
    before = briefs.OUTSIDE_CHECK_CUTOVER - 1
    _mtime(path, before)

    briefs.validate_message(f"Read {path}", path.parent)
