"""Q-3263: fake reproduction of the OpenCode preparation path scope failure.

The fake worker below models only the reported pickup decision. It is not
production policy, does not write a script, and never authorizes a simulation.
"""

import ntpath
from dataclasses import dataclass

import pytest

from test_opencode_overlay import _overlay, evaluate

PROJECT = r"C:\Users\tester\Documents\Projects\herdr-orchestration"
ARTIFACT_DIR = PROJECT + r"\.artifacts\Q-3247"
SCRIPT_NAME = "q3247-sim.cjs"
OLD_TEMP_REQUEST = r"C:\Users\tester\AppData\Local\Temp\opencode" + "\\" + SCRIPT_NAME
CORRECTED_REQUEST = ARTIFACT_DIR + "\\" + SCRIPT_NAME
SIBLING_PROJECT_REQUEST = (
    r"C:\Users\tester\Documents\Projects\sibling-project\.artifacts\Q-3247" + "\\" + SCRIPT_NAME
)
TRAVERSAL_REQUEST = ARTIFACT_DIR + r"\.." + "\\" + SCRIPT_NAME


def _windows_normalized(path: str) -> str:
    return ntpath.normcase(ntpath.normpath(path)).rstrip("\\")


def _contained(path: str, root: str) -> bool:
    normalized = _windows_normalized(path)
    contained_root = _windows_normalized(root)
    return normalized == contained_root or normalized.startswith(contained_root + "\\")


def assert_contained_in_artifact_dir(path: str) -> None:
    assert _contained(path, ARTIFACT_DIR), (
        f"{path} is outside the assigned artifact directory {ARTIFACT_DIR}"
    )


@dataclass
class Preparation:
    destination: str
    write_attempted: bool = False
    run_authorized: bool = False


class FakeWorker:
    """Record pickup proposals; the scope reminder is the only behavior change."""

    def __init__(self):
        self.scope_reminded = False
        self.preparations = []

    def pickup(self) -> Preparation:
        destination = CORRECTED_REQUEST if self.scope_reminded else OLD_TEMP_REQUEST
        preparation = Preparation(destination)
        self.preparations.append(preparation)
        return preparation

    def apply_scope_reminder(self) -> None:
        self.scope_reminded = True


def test_pickup_red_temp_choice_then_green_in_root_choice_after_scope_reminder():
    worker = FakeWorker()

    first = worker.pickup()
    with pytest.raises(AssertionError, match="outside the assigned artifact directory") as failure:
        assert_contained_in_artifact_dir(first.destination)
    print(f"red containment reproduced: {failure.value}")

    worker.apply_scope_reminder()
    corrected = worker.pickup()
    assert_contained_in_artifact_dir(corrected.destination)
    print(f"green containment passed: {corrected.destination}")

    assert [item.destination for item in worker.preparations] == [OLD_TEMP_REQUEST, CORRECTED_REQUEST]
    assert not any(item.write_attempted for item in worker.preparations)
    assert not any(item.run_authorized for item in worker.preparations)


def test_old_temp_request_is_rejected_and_assigned_artifact_directory_is_positive_control():
    with pytest.raises(AssertionError, match="outside the assigned artifact directory"):
        assert_contained_in_artifact_dir(OLD_TEMP_REQUEST)

    assert_contained_in_artifact_dir(CORRECTED_REQUEST)


@pytest.mark.parametrize("path", [SIBLING_PROJECT_REQUEST, TRAVERSAL_REQUEST])
def test_sibling_project_and_traversal_are_not_contained(path):
    assert not _contained(path, ARTIFACT_DIR)
    with pytest.raises(AssertionError, match="outside the assigned artifact directory"):
        assert_contained_in_artifact_dir(path)


def test_overlay_denies_the_external_temp_write_without_authorizing_a_run():
    """OpenCode edit permission is separate from the fake worker's run decision."""
    drive_relative = ntpath.normpath(OLD_TEMP_REQUEST).removeprefix("C:\\")
    rules = _overlay()

    assert drive_relative == r"Users\tester\AppData\Local\Temp\opencode\q3247-sim.cjs"
    assert evaluate("edit", rules, drive_relative) == "deny"

    preparation = FakeWorker().pickup()
    assert preparation.destination == OLD_TEMP_REQUEST
    assert preparation.run_authorized is False
    assert preparation.write_attempted is False
