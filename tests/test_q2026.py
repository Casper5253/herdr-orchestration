"""Q-2026 failing-first: child-kind guidance in the invalidParent advice.

The diagnostic in hx/briefs.py explains the parent relation but omits kind:
a task can hold a child only when the child kind is explicitly `subtask`,
a subtask cannot hold children, and when the starting item is itself a
subtask the new item is a sibling under its owning task. Reproduced with
synthetic fixtures only — no real Jotarium metadata lookup.
"""
from pathlib import Path

import pytest

from hx import briefs


def _brief(tmp_path: Path, name: str, ref: str | None) -> Path:
    path = tmp_path / ".hx" / "briefs" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        "Outside check: focused tests pass.",
        "Invariants: existing safeguards pass.",
        "Blast radius: hx/briefs.py.",
    ]
    if ref is not None:
        lines.insert(0, f"Jotarium: {ref}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def test_task_child_kind_guidance(tmp_path: Path) -> None:
    # an item that already owns a brief: the reuse diagnostic must carry kind
    _brief(tmp_path, "prior.md", "Jotarium: Q-437")
    reused = _brief(tmp_path, "round2.md", "Jotarium: Q-437")
    with pytest.raises(briefs.BriefError) as exc:
        briefs.validate_message(f"Read {reused}", reused.parent)
    message = str(exc.value)

    assert "kind: subtask" in message, (
        "the advice must say the child is created with explicit `kind: subtask`: "
        "a task can hold a child only then"
    )
    assert "subtask cannot hold children" in message
    assert "invalidParent" in message

    # starting from a subtask: the new item is a sibling under the owning task
    assert "sibling" in message, (
        "when the starting item is a subtask the advice must name the new item "
        "a sibling under its owning task"
    )
    assert "owning task" in message or "subtask's parent" in message


def test_missing_item_carries_the_same_kind_guidance(tmp_path: Path) -> None:
    missing = _brief(tmp_path, "missing.md", None)
    with pytest.raises(briefs.BriefError) as exc:
        briefs.validate_message(f"Read {missing}", missing.parent)
    message = str(exc.value)

    assert "kind: subtask" in message
    assert "subtask cannot hold children" in message
    assert "invalidParent" in message
    assert "sibling" in message
