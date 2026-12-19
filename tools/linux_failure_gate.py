"""Exact Linux pytest failure-identity gate.

The evaluator consumes a complete pytest JUnit XML report plus machine-readable
run metadata and compares failure/error/skip identities with an explicit reviewed
baseline. It intentionally rejects equal-count substitutions, malformed or
truncated reports, collection errors, unexpected skips/deselections, duplicate
case IDs, stale expected identities, and inconsistent exit metadata.
"""

from __future__ import annotations

import argparse
from collections import Counter
import json
import os
import re
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

REQUIRED_META = ("exit_code", "revision", "collected", "deselected", "collection_errors")
_HEX40 = re.compile(r"[0-9a-f]{40}\Z")


def _ordered(values: list[str]) -> list[str]:
    return list(dict.fromkeys(values))


_COUNT_OUTCOMES = ("passed", "failed", "skipped", "error")
_TERMINAL_OPTIONAL = (
    "xfailed", "xpassed", "deselected",
    "subtests_passed", "subtests_failed", "subtests_skipped",
)


def _count_map(value: Any, name: str, *, optional: tuple[str, ...] = (),
               problems: list[str]) -> dict[str, int] | None:
    if not isinstance(value, dict):
        problems.append(f"pytest metadata {name} is not an object of nonnegative integer counts")
        return None
    allowed = set(_COUNT_OUTCOMES) | set(optional)
    unknown = sorted(set(value) - allowed)
    if unknown:
        problems.append(f"pytest metadata {name} has unknown count keys: " + ", ".join(unknown))
    missing = [key for key in _COUNT_OUTCOMES if key not in value]
    if missing:
        problems.append(f"pytest metadata {name} missing count keys: " + ", ".join(missing))
    result: dict[str, int] = {}
    valid = not unknown and not missing
    for key in allowed & set(value):
        item = value[key]
        if not isinstance(item, int) or isinstance(item, bool) or item < 0:
            problems.append(f"pytest metadata {name}.{key} is not a nonnegative integer")
            valid = False
        else:
            result[key] = item
    return result if valid else None


def _counter_names(counter: Counter) -> list[str]:
    return sorted(counter.elements())


WITNESS_PLUGIN = r'''"""Read-only same-session pytest witness for the Linux failure gate."""

import json
import os
from pathlib import Path

from _pytest.subtests import SubtestReport

_collected_nodeids = []
_subtest_reports = {"passed": 0, "failed": 0, "skipped": 0, "error": 0}


def pytest_collection_modifyitems(session, config, items):
    _collected_nodeids.extend(item.nodeid for item in items)


def pytest_runtest_logreport(report):
    if isinstance(report, SubtestReport):
        if report.passed:
            outcome = "passed"
        elif report.failed:
            outcome = "failed"
        elif report.skipped:
            outcome = "skipped"
        else:
            outcome = "error"
        _subtest_reports[outcome] += 1


def pytest_sessionfinish(session, exitstatus):
    path = os.environ.get("HX_LINUX_GATE_WITNESS_PATH")
    if path:
        Path(path).write_text(json.dumps({
            "collection_nodeids": list(_collected_nodeids),
            "subtest_reports": dict(_subtest_reports),
        }), encoding="utf-8")
'''

def _case_id(case: ET.Element) -> str:
    classname = str(case.get("classname") or "")
    name = str(case.get("name") or "")
    parts = [part for part in classname.split(".") if part]
    module_parts = 0
    if parts:
        for end in range(len(parts), 0, -1):
            candidate = Path(*parts[:end])
            if Path.cwd().joinpath(candidate).with_suffix(".py").exists():
                module_parts = end
                break
    if module_parts == 0:
        module_parts = min(2, len(parts))
    if module_parts:
        module = "/".join(parts[:module_parts]) + ".py"
        qualifiers = parts[module_parts:]
    elif parts:
        module = parts[0] + ".py"
        qualifiers = []
    else:
        module = "<unknown>"
        qualifiers = []
    return module + "::" + "::".join([*qualifiers, name])


def _entries(raw: Any, key: str, problems: list[str]) -> dict[str, dict[str, Any]]:
    value = raw.get(key, [])
    if not isinstance(value, list):
        problems.append(f"baseline {key} is not a list")
        return {}
    result: dict[str, dict[str, Any]] = {}
    for index, item in enumerate(value):
        if not isinstance(item, dict) or not isinstance(item.get("nodeid"), str) or not item["nodeid"]:
            problems.append(f"baseline {key}[{index}] has no exact nodeid")
            continue
        node = item["nodeid"]
        if node in result:
            problems.append(f"baseline {key} has duplicate identity {node}")
            continue
        if not item.get("reason") or not item.get("item"):
            problems.append(f"baseline {key} {node} has no reviewed reason and item")
        result[node] = item
    return result


def _validate_witness(meta: dict[str, Any], case_ids: list[str], row_counts: dict[str, int],
                      collected: Any, problems: list[str]) -> tuple[int, int]:
    """Validate same-session collection, outcome, and subtest proof when present.

    External legacy metadata may omit the witness. Runner-produced metadata either
    contains all three proof keys or an explicit witness error.
    """
    keys = ("collection_nodeids", "subtest_reports", "terminal_counts")
    present = any(key in meta for key in (*keys, "witness_error"))
    if not present:
        return 0, 0
    if meta.get("witness_error") is not None:
        problems.append(f"pytest collection witness is unavailable: {meta['witness_error']}")
    missing = [key for key in keys if key not in meta]
    if missing:
        problems.append("pytest metadata missing witness keys: " + ", ".join(missing))
        return 1, 0

    valid = meta.get("witness_error") is None
    raw_collection = meta.get("collection_nodeids")
    collection: list[str] = []
    if (not isinstance(raw_collection, list)
            or any(not isinstance(node, str) or not node for node in raw_collection)):
        problems.append("pytest metadata collection_nodeids is not a list of exact nodeid strings")
        valid = False
    else:
        collection = list(raw_collection)
        if len(set(collection)) != len(collection):
            problems.append("pytest collection witness has duplicate exact nodeids")
            valid = False
        if isinstance(collected, int) and not isinstance(collected, bool) and len(collection) != collected:
            problems.append(
                f"pytest collection witness has {len(collection)} identities but metadata collected {collected}")
            valid = False
        missing_rows = Counter(collection) - Counter(case_ids)
        extra_rows = Counter(case_ids) - Counter(collection)
        if missing_rows or extra_rows:
            parts = []
            if missing_rows:
                parts.append("missing testcase rows for " + ", ".join(_counter_names(missing_rows)))
            if extra_rows:
                parts.append("unexpected testcase rows " + ", ".join(_counter_names(extra_rows)))
            problems.append("collection identity mismatch: " + "; ".join(parts))
            valid = False

    subtests = _count_map(meta.get("subtest_reports"), "subtest_reports", problems=problems)
    if subtests is None:
        valid = False
        subtests = {key: 0 for key in _COUNT_OUTCOMES}
    terminal = _count_map(
        meta.get("terminal_counts"), "terminal_counts", optional=_TERMINAL_OPTIONAL, problems=problems)
    if terminal is None:
        valid = False
    else:
        for key in _COUNT_OUTCOMES:
            if terminal[key] != row_counts[key]:
                problems.append(
                    f"terminal outcome count {key}={terminal[key]} does not match testcase rows "
                    f"{key}={row_counts[key]}")
                valid = False
        for key in ("xfailed", "xpassed", "deselected"):
            if terminal.get(key, 0):
                problems.append(f"terminal outcome count {key}={terminal[key]} is not accepted by this gate")
                valid = False
        for key, subtest_key in (("subtests_passed", "passed"), ("subtests_failed", "failed"),
                                 ("subtests_skipped", "skipped")):
            shown = terminal.get(key, 0)
            if shown and shown != subtests.get(subtest_key, 0):
                problems.append(
                    f"terminal outcome count {key}={shown} does not match witness "
                    f"{subtest_key}={subtests.get(subtest_key, 0)}")
                valid = False

    subtests_passed = subtests.get("passed", 0)
    if any(subtests.get(key, 0) for key in ("failed", "skipped", "error")):
        problems.append("failed or skipped subtest reports cannot safely explain a JUnit aggregate surplus")
        valid = False
    return 1, subtests_passed


def evaluate(junit_path: Path | str, meta_path: Path | str, baseline_path: Path | str) -> dict[str, Any]:
    """Evaluate one complete pytest result. Never raises for bad input data."""
    junit_path = Path(junit_path)
    meta_path = Path(meta_path)
    baseline_path = Path(baseline_path)
    problems: list[str] = []
    failures: list[str] = []
    errors: list[str] = []
    skips: list[str] = []
    all_ids: list[str] = []
    expected_failures: dict[str, dict[str, Any]] = {}
    expected_skips: dict[str, dict[str, Any]] = {}
    minimum_testcases = 0
    meta: dict[str, Any] = {}

    try:
        baseline_raw = json.loads(baseline_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        baseline_raw = None
        problems.append(f"malformed or missing baseline manifest: {exc}")
    if isinstance(baseline_raw, dict):
        if baseline_raw.get("version") != 1:
            problems.append("baseline manifest version is not 1")
        expected_failures = _entries(baseline_raw, "expected_failures", problems)
        expected_skips = _entries(baseline_raw, "expected_skips", problems)
        minimum = baseline_raw.get("minimum_testcases", 0)
        if type(minimum) is not int or minimum < 0:
            problems.append("baseline minimum_testcases is not a nonnegative integer")
        else:
            minimum_testcases = minimum
    elif baseline_raw is not None:
        problems.append("baseline manifest is not a JSON object")

    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        meta = {}
        problems.append(f"malformed or missing pytest metadata: {exc}")
    if not isinstance(meta, dict):
        meta = {}
        problems.append("pytest metadata is not a JSON object")
    for key in REQUIRED_META:
        if key not in meta:
            problems.append(f"pytest metadata missing {key}")
    exit_code = meta.get("exit_code")
    revision = meta.get("revision")
    collected = meta.get("collected")
    deselected = meta.get("deselected")
    collection_errors = meta.get("collection_errors")
    if not isinstance(exit_code, int) or isinstance(exit_code, bool):
        problems.append("pytest metadata exit_code is not an integer")
        exit_code = -1
    if not isinstance(revision, str) or not _HEX40.fullmatch(revision):
        problems.append("pytest metadata revision is missing or not a 40-character lowercase hex commit")
    required_revision = baseline_raw.get("revision") if isinstance(baseline_raw, dict) else None
    if required_revision and revision != required_revision:
        problems.append(f"wrong revision {revision}; required {required_revision}")
    for key, value in (("collected", collected), ("deselected", deselected),
                       ("collection_errors", collection_errors)):
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            problems.append(f"pytest metadata {key} is not a nonnegative integer")
    if isinstance(deselected, int) and deselected:
        problems.append(f"pytest run had {deselected} deselected test(s)")
    if isinstance(collection_errors, int) and collection_errors:
        problems.append(f"pytest run had {collection_errors} collection error(s)")

    try:
        root = ET.parse(junit_path).getroot()
    except (OSError, ET.ParseError) as exc:
        root = None
        problems.append(f"malformed, missing, or truncated JUnit XML report: {exc}")
    cases: list[ET.Element] = []
    declared_tests_total = 0
    declared_tests_valid = True
    if root is not None:
        if root.tag == "testsuite":
            suites = [root]
        elif root.tag == "testsuites":
            suites = root.findall("testsuite")
        else:
            suites = []
            problems.append(f"JUnit XML root is {root.tag}, not testsuite")
        for suite in suites:
            suite_cases = suite.findall("testcase")
            cases.extend(suite_cases)
            try:
                declared_tests = int(suite.get("tests", ""))
                declared_tests_total += declared_tests
                if declared_tests < 0 or (len(suites) > 1 and declared_tests != len(suite_cases)):
                    problems.append(
                        f"JUnit testsuite tests declares {declared_tests} but contains {len(suite_cases)}")
                    declared_tests_valid = False
            except ValueError:
                problems.append("JUnit testsuite tests attribute is missing or invalid")
                declared_tests_valid = False
            actual_totals = {
                "failures": sum(case.find("failure") is not None for case in suite_cases),
                "errors": sum(case.find("error") is not None for case in suite_cases),
                "skipped": sum(case.find("skipped") is not None for case in suite_cases),
            }
            for field, actual in actual_totals.items():
                try:
                    declared = int(suite.get(field, ""))
                except ValueError:
                    problems.append(f"JUnit testsuite {field} attribute is missing or invalid")
                    continue
                if declared != actual:
                    problems.append(f"JUnit testsuite {field} declares {declared} but contains {actual}")
        if not cases:
            problems.append("JUnit XML contains no test cases; tests did not run or the report is incomplete")
        seen: set[str] = set()
        duplicates: list[str] = []
        for case in cases:
            node = _case_id(case)
            all_ids.append(node)
            if node in seen:
                duplicates.append(node)
            seen.add(node)
            if case.find("failure") is not None:
                failures.append(node)
            if case.find("error") is not None:
                errors.append(node)
            if case.find("skipped") is not None:
                skips.append(node)
        if duplicates:
            problems.append("duplicate ambiguous testcase identities: " + ", ".join(_ordered(duplicates)))
        if isinstance(collected, int) and collected >= 0 and len(cases) != collected:
            problems.append(f"JUnit report has {len(cases)} test cases but pytest collected {collected}")
        if len(cases) < minimum_testcases:
            problems.append(f"JUnit report has {len(cases)} cases, below reviewed minimum {minimum_testcases}")

    case_ids = list(all_ids)
    failures = _ordered(failures)
    errors = _ordered(errors)
    skips = _ordered(skips)
    all_ids = _ordered(all_ids)
    all_set = set(all_ids)
    failure_set = set(failures)
    skip_set = set(skips)
    expected_failure_set = set(expected_failures)
    expected_skip_set = set(expected_skips)

    row_counts = {
        "passed": len(case_ids) - len(failures) - len(errors) - len(skips),
        "failed": len(failures),
        "skipped": len(skips),
        "error": len(errors),
    }
    witness_present, subtests_passed = _validate_witness(
        meta, case_ids, row_counts, collected, problems)
    aggregate_surplus = declared_tests_total - len(cases)
    if declared_tests_valid:
        if witness_present:
            if aggregate_surplus != subtests_passed:
                problems.append(
                    f"passed subtest witness count {subtests_passed} does not explain "
                    f"JUnit testcase aggregate surplus {aggregate_surplus}")
        elif aggregate_surplus:
            problems.append(
                f"JUnit testsuite tests declares {declared_tests_total} but contains {len(cases)}")
    new_failures = [node for node in failures if node not in expected_failure_set]
    removed_failures = [node for node in expected_failures
                        if node in all_set and node not in failure_set]
    remaining_failures = [node for node in failures if node in expected_failure_set]
    stale_failures = [node for node in expected_failures if node not in all_set]
    new_skips = [node for node in skips if node not in expected_skip_set]
    removed_skips = [node for node in expected_skips if node in all_set and node not in skip_set]
    stale_skips = [node for node in expected_skips if node not in all_set]

    if new_failures:
        problems.append("new failure identities: " + ", ".join(new_failures))
    if errors:
        problems.append("pytest errors are not accepted: " + ", ".join(errors))
    if new_skips:
        problems.append("unexpected skip identities: " + ", ".join(new_skips))
    if stale_failures:
        problems.append("expected failure identities have no testcase in this report: " + ", ".join(stale_failures))
    if stale_skips:
        problems.append("expected skip identities have no testcase in this report: " + ", ".join(stale_skips))
    if exit_code not in (0, 1):
        problems.append(f"pytest exit code {exit_code} is unknown or incomplete")
    if (failures or errors) and exit_code == 0:
        problems.append("pytest exit code 0 is inconsistent with failed or errored testcases")
    if not failures and not errors and exit_code == 1:
        problems.append("pytest exit code 1 has no failed testcase identities in the JUnit report")

    return {
        "ok": not problems,
        "problems": problems,
        "new_failures": new_failures,
        "removed_failures": removed_failures,
        "remaining_failures": remaining_failures,
        "failures": failures,
        "errors": errors,
        "new_skips": new_skips,
        "removed_skips": removed_skips,
        "skips": skips,
        "testcases": len(all_ids),
        "subtest_aggregate_surplus": aggregate_surplus if witness_present and aggregate_surplus == subtests_passed else 0,
        "exit_code": exit_code,
        "revision": revision,
    }


def _collected_from_stdout(text: str) -> tuple[int, int]:
    match = re.search(r"collected\s+(\d+)\s+items?(?:\s*/\s*(\d+)\s+deselected)?", text)
    if match:
        return int(match.group(1)), int(match.group(2) or 0)
    return 0, 0


def _terminal_counts_from_stdout(text: str) -> dict[str, int]:
    counts = {key: 0 for key in _COUNT_OUTCOMES}
    counts.update({key: 0 for key in _TERMINAL_OPTIONAL})
    lines = re.findall(r"^=+\s*(.*?)\s*=+\s*$", text, flags=re.M)
    if not lines:
        return counts
    summary = re.sub(r"\s+in\s+[0-9.]+s(?:\s+\([^)]*\))?\s*$", "", lines[-1])
    pattern = re.compile(
        r"(\d+)\s+(subtests passed|subtests failed|subtests skipped|passed|failed|skipped|"
        r"errors?|xfailed|xpassed|deselected)\b")
    for count, label in pattern.findall(summary):
        key = label.replace(" ", "_")
        if key == "errors":
            key = "error"
        counts[key] = int(count)
    return counts


def run_pytest(output_dir: Path, baseline: Path, revision: str, pytest_args: list[str]) -> int:
    if pytest_args:
        print("Full-suite gate does not accept pytest selection or override arguments.", file=sys.stderr)
        return 1
    try:
        head = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=False)
        if head.returncode != 0 or head.stdout.strip() != revision or not _HEX40.fullmatch(revision):
            print("Gate revision does not match the current checkout.", file=sys.stderr)
            return 1
        tracked = subprocess.run(["git", "diff", "--quiet", "HEAD", "--"], capture_output=True, text=True, check=False)
        if tracked.returncode != 0:
            print("Gate checkout has modified tracked files.", file=sys.stderr)
            return 1
        output_dir.mkdir(parents=True, exist_ok=True)
        if any(output_dir.iterdir()):
            print("Gate output directory must be empty for a fresh result.", file=sys.stderr)
            return 1
    except OSError as exc:
        print(f"Gate setup failed: {exc}", file=sys.stderr)
        return 1
    junit = output_dir / "junit.xml"
    stdout_path = output_dir / "pytest.stdout.log"
    stderr_path = output_dir / "pytest.stderr.log"
    meta_path = output_dir / "meta.json"
    report_path = output_dir / "gate-report.json"
    witness_path = output_dir / "witness.json"
    plugin_path = output_dir / "q2143_gate_witness.py"
    plugin_path.write_text(WITNESS_PLUGIN, encoding="utf-8")
    command = [sys.executable, "-m", "pytest", "-p", "q2143_gate_witness", f"--junitxml={junit}"]
    env = os.environ.copy()
    env.pop("PYTEST_ADDOPTS", None)
    env["HX_LINUX_GATE_WITNESS_PATH"] = str(witness_path)
    pythonpath = str(output_dir.resolve())
    if env.get("PYTHONPATH"):
        pythonpath += os.pathsep + env["PYTHONPATH"]
    env["PYTHONPATH"] = pythonpath
    started = time.monotonic()
    completed = subprocess.run(command, capture_output=True, text=True, check=False, env=env)
    duration = time.monotonic() - started
    stdout_path.write_text(completed.stdout, encoding="utf-8")
    stderr_path.write_text(completed.stderr, encoding="utf-8")
    collected, deselected = _collected_from_stdout(completed.stdout)
    collection_errors = len(re.findall(r"^ERROR collecting", completed.stdout, flags=re.M))
    witness_error = None
    try:
        witness = json.loads(witness_path.read_text(encoding="utf-8"))
        if not isinstance(witness, dict):
            witness_error = "witness JSON is not an object"
            witness = {}
    except (OSError, ValueError) as exc:
        witness = {}
        witness_error = str(exc)
    meta = {
        "exit_code": completed.returncode,
        "revision": revision,
        "collected": collected,
        "deselected": deselected,
        "collection_errors": collection_errors,
        "duration_seconds": round(duration, 3),
        "command": command,
        "collection_nodeids": witness.get("collection_nodeids"),
        "subtest_reports": witness.get("subtest_reports"),
        "terminal_counts": _terminal_counts_from_stdout(completed.stdout),
    }
    if witness_error is not None:
        meta["witness_error"] = witness_error
    meta_path.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    report = evaluate(junit, meta_path, baseline)
    report_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))
    return 0 if report["ok"] else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command_name", required=True)
    eval_parser = sub.add_parser("evaluate", help="evaluate existing JUnit XML plus metadata")
    eval_parser.add_argument("--junit", required=True, type=Path)
    eval_parser.add_argument("--meta", required=True, type=Path)
    eval_parser.add_argument("--baseline", required=True, type=Path)
    run_parser = sub.add_parser("run", help="run pytest with the locked interpreter and evaluate its result")
    run_parser.add_argument("--baseline", required=True, type=Path)
    run_parser.add_argument("--output-dir", required=True, type=Path)
    run_parser.add_argument("--revision", required=True)
    run_parser.add_argument("pytest_args", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    if args.command_name == "evaluate":
        report = evaluate(args.junit, args.meta, args.baseline)
        print(json.dumps(report, indent=2))
        return 0 if report["ok"] else 1
    pytest_args = list(args.pytest_args)
    if pytest_args and pytest_args[0] == "--":
        pytest_args = pytest_args[1:]
    return run_pytest(args.output_dir, args.baseline, args.revision, pytest_args)


if __name__ == "__main__":
    raise SystemExit(main())
