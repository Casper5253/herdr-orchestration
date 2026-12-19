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


def write_junit(path: Path, cases: list[tuple[str, str | None]], *, suite_errors: int = 0,
                tests_total: int | None = None) -> None:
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
        f'<testsuite name="pytest" tests="{len(cases) if tests_total is None else tests_total}" failures="{failures}" '
        f'errors="{suite_errors or errors}" skipped="{skipped}">'
        + "".join(rows)
        + '</testsuite>',
        encoding="utf-8")


def write_meta(path: Path, *, exit_code: int = 1, revision: str = REV,
               collected: int = 1, deselected: int = 0, collection_errors: int = 0,
               proof: dict | None = None) -> None:
    data = {
        "exit_code": exit_code, "revision": revision, "collected": collected,
        "deselected": deselected, "collection_errors": collection_errors,
        "command": [".artifacts/cloud-env/Q-2143/bin/python", "-m", "pytest"],
    }
    if proof:
        data.update(proof)
    path.write_text(json.dumps(data), encoding="utf-8")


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



def test_junit_suite_totals_must_match_case_rows(tmp_path):
    junit, meta, baseline = (tmp_path / name for name in ("junit.xml", "meta.json", "baseline.json"))
    junit.write_text('<testsuite name="pytest" tests="2" failures="1" errors="0" skipped="0"><testcase classname="tests.test_a" name="test_passes"/></testsuite>', encoding="utf-8")
    write_meta(meta, exit_code=0, collected=1)
    write_baseline(baseline)
    assert gate.evaluate(junit, meta, baseline)["ok"] is False


def witness(nodeids: list[str], *, subtests_passed: int = 0, passed: int | None = None) -> dict:
    return {
        "collection_nodeids": nodeids,
        "subtest_reports": {"passed": subtests_passed, "failed": 0, "skipped": 0, "error": 0},
        "terminal_counts": {
            "passed": len(nodeids) if passed is None else passed,
            "failed": 0, "skipped": 0, "error": 0,
        },
    }


def write_proof_case(tmp_path: Path, *, tests_total: int, proof: dict) -> dict:
    junit, meta, baseline = (tmp_path / name for name in ("junit.xml", "meta.json", "baseline.json"))
    write_junit(junit, [("test_passes", None)], tests_total=tests_total)
    write_meta(meta, exit_code=0, collected=1, proof=proof)
    write_baseline(baseline)
    return gate.evaluate(junit, meta, baseline)


def test_passed_unittest_subtests_explain_the_suite_aggregate_only_with_exact_witness(tmp_path):
    report = write_proof_case(tmp_path, tests_total=4, proof=witness([PASS], subtests_passed=3, passed=1))
    assert report["ok"] is True
    assert report["testcases"] == 1
    assert report["subtest_aggregate_surplus"] == 3


def test_subtest_aggregate_surplus_rejects_wrong_witness_count(tmp_path):
    report = write_proof_case(tmp_path, tests_total=4, proof=witness([PASS], subtests_passed=2, passed=1))
    assert report["ok"] is False
    assert any("subtest" in problem for problem in report["problems"])


def test_witness_rejects_an_equal_count_testcase_identity_substitution(tmp_path):
    junit, meta, baseline = (tmp_path / name for name in ("junit.xml", "meta.json", "baseline.json"))
    write_junit(junit, [("test_passes", None), ("test_other_failure", None)])
    proof = witness([PASS, "tests/test_a.py::test_missing"], passed=2)
    write_meta(meta, exit_code=0, collected=2, proof=proof)
    write_baseline(baseline)
    report = gate.evaluate(junit, meta, baseline)
    assert report["ok"] is False
    assert any("collection identity" in problem for problem in report["problems"])


def test_witness_rejects_terminal_counts_that_do_not_match_testcase_rows(tmp_path):
    proof = witness([PASS], subtests_passed=3, passed=0)
    report = write_proof_case(tmp_path, tests_total=4, proof=proof)
    assert report["ok"] is False
    assert any("terminal outcome" in problem for problem in report["problems"])


def test_failed_or_skipped_subtests_are_not_an_accepted_aggregate_explanation(tmp_path):
    proof = witness([PASS], subtests_passed=3, passed=1)
    proof["subtest_reports"]["failed"] = 1
    report = write_proof_case(tmp_path, tests_total=4, proof=proof)
    assert report["ok"] is False
    assert any("failed or skipped subtest" in problem for problem in report["problems"])


def test_malformed_witness_proof_is_rejected(tmp_path):
    proof = witness([PASS], subtests_passed=3, passed=1)
    proof["collection_nodeids"] = PASS
    report = write_proof_case(tmp_path, tests_total=4, proof=proof)
    assert report["ok"] is False
    assert any("collection_nodeids" in problem for problem in report["problems"])


def test_full_gate_rejects_subset_arguments_before_running_pytest(tmp_path, monkeypatch):
    baseline = tmp_path / "baseline.json"
    write_baseline(baseline)
    calls = []

    def fake_run(command, **kwargs):
        calls.append(command)
        xml = Path(next(arg.split("=", 1)[1] for arg in command if arg.startswith("--junitxml=")))
        write_junit(xml, [("test_passes", None)])
        return gate.subprocess.CompletedProcess(command, 0, "collected 1 item\n", "")

    monkeypatch.setattr(gate.subprocess, "run", fake_run)
    assert gate.run_pytest(tmp_path / "run", baseline, REV, ["tests/test_a.py"]) == 1
    assert calls == []


def test_full_gate_rejects_wrong_checkout_revision_before_pytest(tmp_path, monkeypatch):
    baseline = tmp_path / "baseline.json"
    write_baseline(baseline)
    calls = []

    def fake_run(command, **kwargs):
        calls.append(command)
        if command[0] == "git":
            return gate.subprocess.CompletedProcess(command, 0, "b" * 40 + "\n", "")
        xml = Path(next(arg.split("=", 1)[1] for arg in command if arg.startswith("--junitxml=")))
        write_junit(xml, [("test_passes", None)])
        return gate.subprocess.CompletedProcess(command, 0, "collected 1 item\n", "")

    monkeypatch.setattr(gate.subprocess, "run", fake_run)
    assert gate.run_pytest(tmp_path / "run", baseline, REV, []) == 1
    assert len(calls) == 1 and calls[0][0] == "git"


def test_reviewed_testcase_floor_rejects_incomplete_external_report(tmp_path):
    junit, meta, baseline = (tmp_path / name for name in ("junit.xml", "meta.json", "baseline.json"))
    write_junit(junit, [("test_passes", None)])
    write_meta(meta, exit_code=0, collected=1)
    write_baseline(baseline)
    raw = json.loads(baseline.read_text(encoding="utf-8"))
    raw["minimum_testcases"] = 2
    baseline.write_text(json.dumps(raw), encoding="utf-8")
    assert gate.evaluate(junit, meta, baseline)["ok"] is False


def test_full_gate_runs_exact_clean_checkout_and_refuses_stale_output(tmp_path, monkeypatch):
    baseline = tmp_path / "baseline.json"
    write_baseline(baseline)
    calls = []
    monkeypatch.setenv("PYTEST_ADDOPTS", "-k filtered")

    def fake_run(command, **kwargs):
        calls.append(command)
        if command[:3] == ["git", "rev-parse", "HEAD"]:
            return gate.subprocess.CompletedProcess(command, 0, REV + "\n", "")
        if command[0] == "git":
            return gate.subprocess.CompletedProcess(command, 0, "", "")
        assert "PYTEST_ADDOPTS" not in kwargs["env"]
        assert len(command) == 6
        assert command[3:5] == ["-p", "q2143_gate_witness"]
        witness = Path(kwargs["env"]["HX_LINUX_GATE_WITNESS_PATH"])
        witness.write_text(json.dumps({
            "collection_nodeids": [PASS],
            "subtest_reports": {"passed": 0, "failed": 0, "skipped": 0, "error": 0},
        }), encoding="utf-8")
        xml = Path(command[-1].split("=", 1)[1])
        write_junit(xml, [("test_passes", None)])
        return gate.subprocess.CompletedProcess(
            command, 0, "collected 1 item\n===== 1 passed in 0.01s =====\n", "")

    monkeypatch.setattr(gate.subprocess, "run", fake_run)
    output = tmp_path / "run"
    assert gate.run_pytest(output, baseline, REV, []) == 0
    assert json.loads((output / "gate-report.json").read_text(encoding="utf-8"))["ok"] is True
    assert len(calls) == 3
    assert gate.run_pytest(output, baseline, REV, []) == 1
    assert len(calls) == 5


def test_full_gate_rejects_a_missing_collection_witness(tmp_path, monkeypatch):
    baseline = tmp_path / "baseline.json"
    write_baseline(baseline)

    def fake_run(command, **kwargs):
        if command[:3] == ["git", "rev-parse", "HEAD"]:
            return gate.subprocess.CompletedProcess(command, 0, REV + "\n", "")
        if command[0] == "git":
            return gate.subprocess.CompletedProcess(command, 0, "", "")
        xml = Path(command[-1].split("=", 1)[1])
        write_junit(xml, [("test_passes", None)])
        return gate.subprocess.CompletedProcess(
            command, 0, "collected 1 item\n===== 1 passed in 0.01s =====\n", "")

    monkeypatch.setattr(gate.subprocess, "run", fake_run)
    output = tmp_path / "run-missing-witness"
    assert gate.run_pytest(output, baseline, REV, []) == 1
    report = json.loads((output / "gate-report.json").read_text(encoding="utf-8"))
    assert any("witness" in problem for problem in report["problems"])


def test_legacy_multi_suite_counts_cannot_cancel_out_each_others_errors(tmp_path):
    junit, meta, baseline = (tmp_path / name for name in ("junit.xml", "meta.json", "baseline.json"))
    junit.write_text(
        '<testsuites><testsuite tests="0" failures="0" errors="0" skipped="0">'
        '<testcase classname="tests.test_a" name="test_one"/></testsuite>'
        '<testsuite tests="2" failures="0" errors="0" skipped="0">'
        '<testcase classname="tests.test_a" name="test_two"/></testsuite></testsuites>',
        encoding="utf-8",
    )
    write_meta(meta, exit_code=0, collected=2)
    write_baseline(baseline)
    assert gate.evaluate(junit, meta, baseline)["ok"] is False


def test_full_gate_records_a_non_object_witness_as_an_explicit_failure(tmp_path, monkeypatch):
    baseline = tmp_path / "baseline.json"
    write_baseline(baseline)

    def fake_run(command, **kwargs):
        if command[:3] == ["git", "rev-parse", "HEAD"]:
            return gate.subprocess.CompletedProcess(command, 0, REV + "\n", "")
        if command[0] == "git":
            return gate.subprocess.CompletedProcess(command, 0, "", "")
        Path(kwargs["env"]["HX_LINUX_GATE_WITNESS_PATH"]).write_text("[]", encoding="utf-8")
        write_junit(Path(command[-1].split("=", 1)[1]), [("test_passes", None)])
        return gate.subprocess.CompletedProcess(command, 0, "collected 1 item\n===== 1 passed in 0.01s =====\n", "")

    monkeypatch.setattr(gate.subprocess, "run", fake_run)
    output = tmp_path / "run-non-object-witness"
    assert gate.run_pytest(output, baseline, REV, []) == 1
    report = json.loads((output / "gate-report.json").read_text(encoding="utf-8"))
    assert any("witness" in problem for problem in report["problems"])
