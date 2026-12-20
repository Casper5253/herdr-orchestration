from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest

from hx import briefs

REAL_PAST_BRIEF = Path(__file__).parent / "fixtures" / "briefs" / "q1258-real-past.md"


def _brief(
    directory: Path,
    name: str,
    line: str | None,
    *,
    invariants: str | None = "Invariants: existing tests pass.",
    blast_radius: str | None = "Blast radius: hx/briefs.py.",
    extra: str = "",
) -> Path:
    path = directory / ".hx" / "briefs" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    body = (line + "\n") if line else "# Brief\n"
    body += "Outside check: the focused tests pass.\n"
    if invariants is not None:
        body += invariants + "\n"
    if blast_radius is not None:
        body += blast_radius + "\n"
    body += extra
    path.write_text(body, encoding="utf-8")
    return path


def _package(directory: Path, scripts: dict[str, str]) -> None:
    (directory / "package.json").write_text(
        json.dumps({"scripts": scripts}), encoding="utf-8"
    )


def test_a_unique_item_is_allowed(tmp_path: Path) -> None:
    _brief(tmp_path, "unique.md", "Jotarium: Q-379")
    briefs.validate_message(f"Read {tmp_path / '.hx' / 'briefs' / 'unique.md'}", tmp_path / ".hx" / "briefs")


def test_two_items_on_one_line_are_allowed(tmp_path: Path) -> None:
    _brief(tmp_path, "multi.md", "Jotarium: Q-379 and Q-436")
    briefs.validate_message(f"Read {tmp_path / '.hx' / 'briefs' / 'multi.md'}", tmp_path / ".hx" / "briefs")


def test_a_missing_item_names_the_fix(tmp_path: Path) -> None:
    path = _brief(tmp_path, "missing.md", None)
    with pytest.raises(briefs.BriefError, match="Create a unique child item for this round"):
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


def expected_child_step(subject: str, name: str) -> str:
    return (
        f"Create a unique child item for this round only after inspecting the actual kind and owning task of {subject}; "
        "do not infer either from a Q-number or arbitrary prose. "
        "Create the child with explicit `kind: subtask` under an actual task-level parent. "
        "A top-level item is not necessarily a task: never attach the child to an arbitrary top-level item. "
        "If the starting item is a subtask, create a sibling under its owning task; "
        "never attach a child to a subtask (Jotarium returns invalidParent). "
        "A subtask without a task parent is invalid: when no task parent exists, select or locate a valid existing task parent; "
        "only if the work is intended standalone, create a task rather than a parentless subtask. "
        f"Then write the unique child Q-ID in {name} as `Jotarium: Q-<new>`."
    )


def test_a_reused_item_names_the_exact_child_step(tmp_path: Path) -> None:
    _brief(tmp_path, "prior.md", "Jotarium: Q-437")
    path = _brief(tmp_path, "round2.md", "Jotarium: Q-437")
    with pytest.raises(briefs.BriefError) as exc:
        briefs.validate_message(f"Read {path}", path.parent)
    assert str(exc.value) == (
        f"Brief {path} reuses Jotarium Q-437, already used by prior.md. "
        + expected_child_step("Q-437", "round2.md")
        + " Use --force only for a control message."
    )


def test_a_missing_item_names_the_same_child_step(tmp_path: Path) -> None:
    path = _brief(tmp_path, "missing.md", None)
    with pytest.raises(briefs.BriefError) as exc:
        briefs.validate_message(f"Read {path}", path.parent)
    assert str(exc.value) == (
        f"Brief {path} names no Jotarium item. "
        + expected_child_step("the intended item", "missing.md")
        + " Use --force only for a control message."
    )


def test_a_missing_invariants_line_is_refused(tmp_path: Path) -> None:
    path = _brief(tmp_path, "no-invariants.md", "Jotarium: Q-500", invariants=None)

    with pytest.raises(briefs.BriefError) as exc:
        briefs.validate_message(f"Read {path}", path.parent)

    message = str(exc.value)
    assert "names no Invariants line" in message
    assert "add `Invariants: <what must not change>` to the brief" in message


def test_a_missing_blast_radius_line_is_refused(tmp_path: Path) -> None:
    path = _brief(tmp_path, "no-blast.md", "Jotarium: Q-501", blast_radius=None)

    with pytest.raises(briefs.BriefError) as exc:
        briefs.validate_message(f"Read {path}", path.parent)

    message = str(exc.value)
    assert "names no Blast radius line" in message
    assert "add `Blast radius: <files or areas this may touch>` to the brief" in message


def test_refactoring_without_golden_first_is_refused(tmp_path: Path) -> None:
    path = _brief(
        tmp_path,
        "refactor.md",
        "Jotarium: Q-502",
        extra="Use poteto-mode, Refactoring playbook.\n",
    )

    with pytest.raises(briefs.BriefError) as exc:
        briefs.validate_message(f"Read {path}", path.parent)

    message = str(exc.value)
    assert "names the Refactoring playbook but no Golden first line" in message
    assert "add `Golden first:" in message


def test_refactoring_with_golden_first_passes(tmp_path: Path) -> None:
    path = _brief(
        tmp_path,
        "refactor-golden.md",
        "Jotarium: Q-503",
        extra="Use poteto-mode, Refactoring playbook.\nGolden first: python -m pytest tests/test_brief_refs.py\n",
    )

    briefs.validate_message(f"Read {path}", path.parent)


def test_a_feature_brief_needs_no_golden_first(tmp_path: Path) -> None:
    path = _brief(
        tmp_path,
        "feature.md",
        "Jotarium: Q-504",
        extra="Use poteto-mode, Feature playbook.\n",
    )

    briefs.validate_message(f"Read {path}", path.parent)


def test_a_long_run_brief_without_a_progress_line_is_refused(tmp_path: Path) -> None:
    path = _brief(
        tmp_path,
        "long.md",
        "Jotarium: Q-700",
        extra="Long run: this sweep may take hours.\n",
    )

    with pytest.raises(briefs.BriefError) as exc:
        briefs.validate_message(f"Read {path}", path.parent)

    message = str(exc.value)
    assert "declares a Long run but names no Progress line pointing at PROGRESS.md" in message
    assert "add `Progress: <path to PROGRESS.md>`" in message


def test_a_long_run_brief_with_a_progress_line_passes(tmp_path: Path) -> None:
    path = _brief(
        tmp_path,
        "long-progress.md",
        "Jotarium: Q-701",
        extra="Long run: this sweep may take hours.\nProgress: docs/PROGRESS.md\n",
    )

    briefs.validate_message(f"Read {path}", path.parent)


def test_a_brief_without_the_long_run_marker_needs_no_progress_line(tmp_path: Path) -> None:
    path = _brief(tmp_path, "short.md", "Jotarium: Q-702")

    briefs.validate_message(f"Read {path}", path.parent)


def test_declared_progress_path_reads_the_first_progress_md_token() -> None:
    assert briefs.declared_progress_path("Progress: `research/PROGRESS.md`") == "research/PROGRESS.md"
    assert briefs.declared_progress_path("Progress: none yet") is None
    assert briefs.long_run("Long run: a big sweep") is True
    assert briefs.long_run("a normal brief") is False


def test_an_old_brief_without_the_new_lines_passes(tmp_path: Path) -> None:
    path = _brief(
        tmp_path,
        "old.md",
        "Jotarium: Q-505",
        invariants=None,
        blast_radius=None,
    )
    _mtime(path, briefs.BRIEF_LINES_CUTOVER - 1)

    briefs.validate_message(f"Read {path}", path.parent)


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

def test_the_real_q1591_npm_test_line_is_refused(tmp_path: Path) -> None:
    _package(tmp_path, {"typecheck": "tsc --noEmit", "build": "vite build"})
    path = _brief(
        tmp_path,
        "q1591.md",
        "Jotarium: Q-600",
        extra="Golden first: run `hx check -- npm test` before any edit.\n",
    )

    with pytest.raises(briefs.BriefError) as exc:
        briefs.validate_message(f"Read {path}", path.parent)

    message = str(exc.value)
    assert "runs npm run test" in message
    assert 'has no "test" script' in message
    assert "npx vitest run" in message
    assert "typecheck" in message


def test_a_named_run_script_that_exists_passes(tmp_path: Path) -> None:
    _package(tmp_path, {"typecheck": "tsc --noEmit"})
    path = _brief(
        tmp_path,
        "typecheck.md",
        "Jotarium: Q-601",
        extra="Run `npm run typecheck` before reporting.\n",
    )

    briefs.validate_message(f"Read {path}", path.parent)


def test_npx_vitest_run_is_never_flagged(tmp_path: Path) -> None:
    _package(tmp_path, {})
    path = _brief(
        tmp_path,
        "vitest.md",
        "Jotarium: Q-602",
        extra="Run `npx vitest run` for the suite.\n",
    )

    briefs.validate_message(f"Read {path}", path.parent)


def test_scriptless_npm_commands_are_not_errors(tmp_path: Path) -> None:
    _package(tmp_path, {})
    path = _brief(
        tmp_path,
        "builtins.md",
        "Jotarium: Q-603",
        extra=(
            "Run `npm install`, `npm ci`, `npm exec -- vitest run`, "
            "and `npm view jotarium`.\n"
        ),
    )

    briefs.validate_message(f"Read {path}", path.parent)


def test_a_brief_without_a_package_json_skips_the_script_check(tmp_path: Path) -> None:
    path = _brief(
        tmp_path,
        "no-package.md",
        "Jotarium: Q-604",
        extra="Run `npm test` and `npm run missing`.\n",
    )

    briefs.validate_message(f"Read {path}", path.parent)


def test_missing_run_and_bare_scripts_both_name_the_fix(tmp_path: Path) -> None:
    _package(tmp_path, {"build": "vite build"})
    path = _brief(
        tmp_path,
        "missing.md",
        "Jotarium: Q-605",
        extra="Run `npm run missing` and `npm deploy`.\n",
    )

    with pytest.raises(briefs.BriefError) as exc:
        briefs.validate_message(f"Read {path}", path.parent)

    message = str(exc.value)
    assert "runs npm run missing" in message
    assert "runs npm run deploy" in message


def test_the_scripts_hint_lists_at_most_eight(tmp_path: Path) -> None:
    _package(tmp_path, {f"script{i}": "true" for i in range(12)})
    path = _brief(
        tmp_path,
        "many.md",
        "Jotarium: Q-606",
        extra="Run `npm run missing`.\n",
    )

    with pytest.raises(briefs.BriefError) as exc:
        briefs.validate_message(f"Read {path}", path.parent)

    hint = str(exc.value).split("use one of: ", 1)[1].split(", or npx vitest run", 1)[0]
    assert len(hint.split(", ")) <= 8


def test_garbled_brief_pointer_is_refused_with_newest_briefs(tmp_path: Path) -> None:
    for idx, name in enumerate(["oldest.md", "third.md", "second.md", "newest.md"]):
        p = _brief(tmp_path, name, f"Jotarium: Q-{800 + idx}")
        _mtime(p, 1_700_000_000 + idx * 10)
    raw = r"C:\Users\x\repo\.hx\briefs$2.md"

    with pytest.raises(briefs.BriefError) as exc:
        briefs.validate_message(
            f"New brief: read {raw} and do exactly that.",
            tmp_path / ".hx" / "briefs",
        )

    message = str(exc.value)
    assert raw in message
    assert "To fix it, check the path; the newest briefs are: newest.md, second.md, third.md" in message
    assert "oldest.md" not in message


@pytest.mark.parametrize(
    "raw",
    [
        r"C:\Users\x\repo\.hx\briefs\.md",
        ".hx/briefs/.md",
        ".hx/briefs/absent.md",
        r".hx\briefs\absent.md",
    ],
)
def test_missing_or_empty_stem_brief_pointers_are_refused(tmp_path: Path, raw: str) -> None:
    _brief(tmp_path, "latest.md", "Jotarium: Q-810")

    with pytest.raises(briefs.BriefError) as exc:
        briefs.validate_message(f"New brief: read {raw} and do exactly that.", tmp_path / ".hx" / "briefs")

    message = str(exc.value)
    assert raw in message
    assert "To fix it, check the path; the newest briefs are: latest.md" in message


def test_missing_brief_in_another_repo_lists_that_folders_newest(tmp_path: Path) -> None:
    other = tmp_path / "other"
    _brief(other, "other-latest.md", "Jotarium: Q-820")
    _brief(tmp_path, "local.md", "Jotarium: Q-821")
    missing = other / ".hx" / "briefs" / "gone.md"

    with pytest.raises(briefs.BriefError) as exc:
        briefs.validate_message(f"Read {missing}", tmp_path / ".hx" / "briefs")

    message = str(exc.value)
    assert str(missing) in message
    assert "To fix it, check the path; the newest briefs are: other-latest.md" in message


def test_valid_relative_forward_and_backslash_pointers_pass(tmp_path: Path) -> None:
    _brief(tmp_path, "ok.md", "Jotarium: Q-830")
    directory = tmp_path / ".hx" / "briefs"
    briefs.validate_message("Read .hx/briefs/ok.md and do that.", directory)
    briefs.validate_message(r"Read .hx\briefs\ok.md and do that.", directory)


def test_mentioning_briefs_directory_without_a_file_is_ignored(tmp_path: Path) -> None:
    directory = tmp_path / ".hx" / "briefs"
    briefs.validate_message("Before the next dispatch, leave the .hx/briefs/ directory alone.", directory)
    briefs.validate_message("Check .hx/briefs/.", directory)
