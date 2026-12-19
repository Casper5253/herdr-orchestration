"""Q-2143: the Linux failure-identity gate compares exact identities, never counts."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tools import linux_failure_gate as gate


REV = "a" * 40
FAIL = "tests/test_a.py::test_expected_failure"
PASS = "tests/test_a.py::test_passes"
OTHER = "tests/test_a.py::test_other_failure"
SKIP = "tests/test_a.py::test_expected_skip"


def write_junit(path: Path, cases: list[tuple[str, str | None]], *, suite_errors: int = 0) -> None:
    failures = sum(kind == "failure" for _name, kind in cases)
    errors = sum(kind == "error" for _name, kind in cases)
    skipped = sum(kind == "skipped" for _name, kind in cases)
    rows = []
    for name, kind in cases:
        rows.append(f'<testcase classname="tests.test_a" name="{name}" time="0.001">')
        if kind:
            rows.append(f'<{kind} message="{kind}"/>')
        rows.append('</testcase>')
    path.write_text(
        f'<testsuite name="pytest" tests="{len(cases)}" failures="{failures}" '
        f'errors="{suite_errors or errors}" skipped="{skipped}">'
        + "".join(rows)
        + '</testsuite>',
        encoding="utf-8")


def write_meta(path: Path, *, exit_code: int = 1, revision: str = REV,
               collected: int = 1, deselected: int = 0, collection_errors: int = 0) -> None:
    path.write_text(json.dumps({
        "exit_code": exit_code, "revision": revision, "collected": collected,
        "deselected": deselected, "collection_errors": collection_errors,
        "command": [".artifacts/cloud-env/Q-2143/bin/python", "-m", "pytest"],
    }), encoding="utf-8")


def write_baseline(path: Path, *, failures: list[str] | None = None,
                   skips: list[str] | None = None, revision: str | None = None) -> None:
    data = {
        "version": 1,
        "expected_failures": [
            {"nodeid": node, "reason": "reviewed fixture", "item": "Q-2143",
             "classification": "fixture"}
            for node in failures or []],
        "expected_skips": [
            {"nodeid": node, "reason": "reviewed skip", "item": "Q-2143"}
            for node in skips or []],
    }
    if revision is not None:
        data["revision"] = revision
    path.write_text(json.dumps(data), encoding="utf-8")


def evaluate(tmp_path: Path, cases: list[tuple[str, str | None]], *,
             failures: list[str] | None = None, skips: list[str] | None = None,
             exit_code: int = 1, revision: str = REV, baseline_revision: str | None = None,
             collected: int | None = None, deselected: int = 0,
             collection_errors: int = 0, suite_errors: int = 0) -> dict:
    tmp_path.mkdir(parents=True, exist_ok=True)
    junit = tmp_path / "junit.xml"
    meta = tmp_path / "meta.json"
    baseline = tmp_path / "baseline.json"
    write_junit(junit, cases, suite_errors=suite_errors)
    write_meta(meta, exit_code=exit_code, revision=revision,
               collected=len(cases) if collected is None else collected,
               deselected=deselected, collection_errors=collection_errors)
    write_baseline(baseline, failures=failures, skips=skips, revision=baseline_revision)
    return gate.evaluate(junit, meta, baseline)


def test_no_growth_with_an_exactly_expected_failure_passes(tmp_path: Path) -> None:
    report = evaluate(tmp_path, [("test_expected_failure", "failure")], failures=[FAIL])
    assert report["ok"] is True
    assert report["remaining_failures"] == [FAIL]
    assert report["new_failures"] == []
    assert report["removed_failures"] == []


def test_a_reduced_failure_is_reported_without_rejecting(tmp_path: Path) -> None:
    report = evaluate(tmp_path, [("test_expected_failure", None)], failures=[FAIL], exit_code=0)
    assert report["ok"] is True
    assert report["removed_failures"] == [FAIL]
    assert report["remaining_failures"] == []


def test_a_new_failure_is_rejected_even_when_the_count_does_not_grow(tmp_path: Path) -> None:
    report = evaluate(
        tmp_path,
        [("test_expected_failure", None), ("test_other_failure", "failure")],
        failures=[FAIL], exit_code=1)
    assert report["ok"] is False
    assert report["new_failures"] == [OTHER]
    assert any("new failure" in problem for problem in report["problems"])


def test_failure_growth_is_rejected(tmp_path: Path) -> None:
    report = evaluate(
        tmp_path,
        [("test_expected_failure", "failure"), ("test_other_failure", "failure")],
        failures=[FAIL], exit_code=1)
    assert report["ok"] is False
    assert report["new_failures"] == [OTHER]


def test_errors_are_rejected_even_at_the_same_result_count(tmp_path: Path) -> None:
    report = evaluate(tmp_path, [("test_expected_failure", "error")], failures=[FAIL], exit_code=1)
    assert report["ok"] is False
    assert report["errors"] == [FAIL]


def test_malformed_report_is_rejected(tmp_path: Path) -> None:
    junit = tmp_path / "junit.xml"
    meta = tmp_path / "meta.json"
    baseline = tmp_path / "baseline.json"
    junit.write_text("<testsuite><testcase>", encoding="utf-8")
    write_meta(meta)
    write_baseline(baseline, failures=[])
    report = gate.evaluate(junit, meta, baseline)
    assert report["ok"] is False
    assert any("malformed" in problem for problem in report["problems"])


def test_empty_report_is_never_a_pass(tmp_path: Path) -> None:
    report = evaluate(tmp_path, [], failures=[], exit_code=0, collected=0)
    assert report["ok"] is False
    assert any("no test cases" in problem for problem in report["problems"])


def test_duplicate_ambiguous_testcase_ids_are_rejected(tmp_path: Path) -> None:
    report = evaluate(
        tmp_path,
        [("test_expected_failure", "failure"), ("test_expected_failure", "failure")],
        failures=[FAIL], exit_code=1)
    assert report["ok"] is False
    assert any("duplicate" in problem for problem in report["problems"])


def test_expected_skip_is_allowed_and_unexpected_skip_is_rejected(tmp_path: Path) -> None:
    expected = evaluate(tmp_path / "expected", [("test_expected_skip", "skipped")], skips=[SKIP], exit_code=0)
    assert expected["ok"] is True
    unexpected = evaluate(tmp_path / "unexpected", [("test_expected_skip", "skipped")], skips=[], exit_code=0)
    assert unexpected["ok"] is False
    assert unexpected["new_skips"] == [SKIP]


def test_deselection_and_collection_errors_are_rejected(tmp_path: Path) -> None:
    deselected = evaluate(tmp_path / "deselected", [("test_passes", None)], failures=[], exit_code=0, deselected=1)
    assert deselected["ok"] is False
    collection = evaluate(
        tmp_path / "collection", [("test_passes", None)], failures=[], exit_code=1,
        collection_errors=1, suite_errors=1)
    assert collection["ok"] is False


def test_wrong_required_revision_is_rejected(tmp_path: Path) -> None:
    report = evaluate(
        tmp_path, [("test_passes", None)], failures=[], exit_code=0,
        revision="b" * 40, baseline_revision=REV)
    assert report["ok"] is False
    assert any("revision" in problem for problem in report["problems"])


def test_a_stale_expected_failure_identity_is_rejected(tmp_path: Path) -> None:
    report = evaluate(tmp_path, [("test_passes", None)], failures=[FAIL], exit_code=0)
    assert report["ok"] is False
    assert any("no testcase" in problem for problem in report["problems"])


def test_exit_metadata_inconsistent_with_failures_is_rejected(tmp_path: Path) -> None:
    report = evaluate(tmp_path, [("test_expected_failure", "failure")], failures=[FAIL], exit_code=0)
    assert report["ok"] is False
    assert any("exit code" in problem for problem in report["problems"])

