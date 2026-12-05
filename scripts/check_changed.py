"""Run only the pytest files mapped to the modules a change touches.

The full hx gate is ``python -m pytest tests -q -p no:cacheprovider`` and takes
15 minutes for 1,960 tests. Most edits touch one or two modules, so this
selector maps each changed ``hx/*.py`` module to the test files that import it,
adds the incident regression files for the subsystems that have caused real
outages, and runs just those. An empty selection is a failure, because a run of
zero tests would otherwise pass vacuously.

Usage:
    python scripts/check_changed.py                 # uncommitted changes vs HEAD
    python scripts/check_changed.py --base origin/main
    python scripts/check_changed.py --list          # print the selection only

The full suite still runs once per exact tree before merge or release.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path

HX_PREFIX = "hx/"
TEST_PREFIX = "tests/"
PYTEST_RUNNER = ["-m", "pytest", "-q", "-p", "no:cacheprovider"]

# Test files that reproduce a real incident. They run whenever one of the named
# subsystems changes, even if the import scan would miss them.
INCIDENT_TESTS = {
    "say": [
        "test_say_receipts.py", "test_say.py", "test_say_devin.py",
        "test_say_expiry.py", "test_say_pace_hold.py", "test_say_pending_for.py",
        "test_q346_recheck2.py", "test_admission.py", "test_compaction_admission.py",
    ],
    "context": [
        "test_context.py", "test_context_devin.py", "test_context_session_reset.py",
        "test_context_default_model.py", "test_lead_context.py",
        "test_watch_compaction.py", "test_watch_compaction_fix1.py",
        "test_compaction_admission.py", "test_compaction_recheck.py",
    ],
    "host": [
        "test_host_hc.py", "test_host_contract.py", "test_host_identity.py",
        "test_host_tools.py", "test_host_boundary.py", "test_admission.py",
    ],
    "check": ["test_check.py"],
    "ocrun": [
        "test_ocrun.py", "test_ocrun_codex.py", "test_ocrun_devin.py",
        "test_ocrun_permissions.py", "test_ocrun_reporting.py",
        "test_ocrun_visible.py", "test_ocrun_windows_quoting.py",
    ],
}

# Files whose change invalidates every test's assumptions.
WHOLE_SUITE_TRIGGERS = ("tests/conftest.py", "pytest.ini", "pyproject.toml",
                        "setup.cfg", "tox.ini")


def _git(root: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args], cwd=str(root), capture_output=True, text=True,
        encoding="utf-8", errors="replace", check=False)
    if proc.returncode != 0:
        raise RuntimeError((proc.stderr or proc.stdout).strip()
                           or f"git {' '.join(args)} failed")
    return proc.stdout


def repo_root(start: Path | None = None) -> Path:
    return Path(_git(Path(start or Path.cwd()), "rev-parse", "--show-toplevel").strip()).resolve()


def changed_paths(root: Path, base: str) -> list[str]:
    """Paths that differ from ``base`` in the working tree, plus untracked files."""
    tracked = _git(root, "diff", "--name-only", "-z", base)
    untracked = _git(root, "ls-files", "--others", "--exclude-standard", "-z")
    paths = [p for p in (tracked.split("\0") + untracked.split("\0")) if p]
    return sorted(set(p.replace("\\", "/") for p in paths))


def _modules_imported(text: str) -> set[str]:
    found: set[str] = set()
    found.update(re.findall(r"\bhx\.([A-Za-z_]\w*)", text))
    for match in re.finditer(r"from\s+hx\s+import\s+\(([^)]*)\)", text, re.S):
        found.update(re.findall(r"[A-Za-z_]\w*", match.group(1)))
    for match in re.finditer(r"from\s+hx\s+import\s+([^\n]+)", text):
        found.update(re.findall(r"[A-Za-z_]\w*", match.group(1)))
    return found


def module_tests(root: Path) -> dict[str, set[str]]:
    """Map each hx module name to the test file names that import it."""
    mapping: dict[str, set[str]] = {}
    for path in sorted((root / "tests").glob("test_*.py")):
        text = path.read_text(encoding="utf-8", errors="replace")
        for module in _modules_imported(text):
            mapping.setdefault(module, set()).add(path.name)
    return mapping


def _module_name(path: str) -> str | None:
    if not path.startswith(HX_PREFIX) or not path.endswith(".py"):
        return None
    name = path[len(HX_PREFIX):-3].replace("/", ".")
    return name or None


def select_tests(root: Path, changed: list[str]) -> tuple[list[str], list[str]]:
    """Return (selected test paths, unmapped module names)."""
    mapping = module_tests(root)
    selected: set[str] = set()
    unmapped: set[str] = set()

    if any(path in WHOLE_SUITE_TRIGGERS for path in changed):
        return [str(p) for p in sorted((root / "tests").glob("test_*.py"))], []

    for path in changed:
        if path.startswith(TEST_PREFIX) and path.endswith(".py") and (
                path.split("/")[-1].startswith("test_")):
            selected.add(path)
            continue
        module = _module_name(path)
        if module is None:
            continue
        matched = set(mapping.get(module, set()))
        if module == "__init__":
            matched.update(p.name for p in (root / "tests").glob("test_*.py")
                           if "__version__" in p.read_text(encoding="utf-8", errors="replace"))
            matched.update({"test_cli.py", "test_install.py", "test_runtime.py"})
        incident = INCIDENT_TESTS.get(module, [])
        if module not in mapping and not incident:
            unmapped.add(module)
            continue
        selected.update(f"tests/{name}" for name in matched | set(incident))

    ordered = _order_by_duration(root, selected)
    return ordered, sorted(unmapped)


def _durations(root: Path) -> dict[str, float]:
    path = root / "tests" / "durations.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    files = data.get("files") if isinstance(data, dict) else None
    if not isinstance(files, dict):
        return {}
    return {name: float(info.get("seconds", 0.0))
            for name, info in files.items() if isinstance(info, dict)}


def _order_by_duration(root: Path, paths: set[str]) -> list[str]:
    seconds = _durations(root)
    return sorted(paths, key=lambda p: (-seconds.get(p, 0.0), p))


def _run_pytest(files: list[str], root: Path) -> tuple[int, int]:
    command = [sys.executable, *PYTEST_RUNNER, *files]
    collected: list[str] = []
    started = time.perf_counter()
    process = subprocess.Popen(
        command, cwd=str(root), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace", bufsize=1)
    assert process.stdout is not None
    for line in process.stdout:
        sys.stdout.write(line)
        sys.stdout.flush()
        collected.append(line)
    code = process.wait()
    elapsed = time.perf_counter() - started
    output = "".join(collected)
    passed = re.search(r"(\d+) passed", output)
    failed = re.search(r"(\d+) failed", output)
    errored = re.search(r"(\d+) error", output)
    count = int(passed.group(1)) if passed else 0
    total = count
    if failed:
        total += int(failed.group(1))
    if errored:
        total += int(errored.group(1))
    print(f"selector: {total} tests ran in {elapsed:.2f}s "
          f"({len(files)} test files, exit {code})")
    if code == 0 and count == 0:
        print("selector: pytest collected zero tests; treating as a failure",
              file=sys.stderr)
        return 5, 0
    return code, total


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="check_changed", description=__doc__.splitlines()[0])
    parser.add_argument("--base", default="HEAD",
                        help="git ref to compare against (default: HEAD, uncommitted changes)")
    parser.add_argument("--list", action="store_true", dest="list_only",
                        help="print the selection without running it")
    args = parser.parse_args(argv)

    try:
        root = repo_root()
        changed = changed_paths(root, args.base)
    except RuntimeError as exc:
        print(f"check_changed: {exc}", file=sys.stderr)
        return 2

    if not changed:
        print(f"check_changed: no changes against {args.base}", file=sys.stderr)
        return 2
    files, unmapped = select_tests(root, changed)
    if unmapped:
        print("check_changed: no tests mapped for changed modules: "
              + ", ".join(unmapped), file=sys.stderr)
        return 2
    if not files:
        print("check_changed: change touches no mapped tests; refusing to pass "
              "a run of zero tests", file=sys.stderr)
        return 2

    estimate = sum(_durations(root).get(path, 0.0) for path in files)
    print(f"check_changed: {len(files)} test files (about {estimate:.1f}s) "
          f"for {len(changed)} changed paths")
    for path in files:
        print(f"  {path}")
    if args.list_only:
        return 0
    code, _ = _run_pytest(files, root)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
