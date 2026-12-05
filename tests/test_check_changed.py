"""The changed-test selector maps modules to the tests that must run."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_SCRIPT = ROOT / "scripts" / "check_changed.py"
_spec = importlib.util.spec_from_file_location("check_changed", _SCRIPT)
check_changed = importlib.util.module_from_spec(_spec)
assert _spec.loader is not None
_spec.loader.exec_module(check_changed)


def test_say_change_selects_imports_and_incident_regressions():
    files, unmapped = check_changed.select_tests(ROOT, ["hx/say.py"])

    assert unmapped == []
    assert "tests/test_say.py" in files
    assert "tests/test_say_receipts.py" in files
    assert "tests/test_q346_recheck2.py" in files
    assert "tests/test_admission.py" in files
    assert "tests/test_compaction_admission.py" in files


def test_check_change_selects_its_own_tests():
    files, unmapped = check_changed.select_tests(ROOT, ["hx/check.py"])

    assert unmapped == []
    assert "tests/test_check.py" in files


def test_changed_test_file_selects_itself():
    files, _ = check_changed.select_tests(ROOT, ["tests/test_balance.py"])

    assert files == ["tests/test_balance.py"]


def test_conftest_change_selects_the_whole_suite():
    files, _ = check_changed.select_tests(ROOT, ["tests/conftest.py"])

    assert len(files) == len(list((ROOT / "tests").glob("test_*.py")))


def test_unknown_module_is_reported_not_silently_dropped():
    files, unmapped = check_changed.select_tests(ROOT, ["hx/not_a_module.py"])

    assert files == []
    assert unmapped == ["not_a_module"]


def test_empty_change_set_fails_instead_of_passing(monkeypatch, capsys):
    monkeypatch.setattr(check_changed, "repo_root", lambda: ROOT)
    monkeypatch.setattr(check_changed, "changed_paths", lambda root, base: [])

    assert check_changed.main([]) == 2
    assert "no changes" in capsys.readouterr().err


def test_change_with_no_mapped_tests_fails(monkeypatch, capsys):
    monkeypatch.setattr(check_changed, "repo_root", lambda: ROOT)
    monkeypatch.setattr(check_changed, "changed_paths", lambda root, base: ["docs/readme.md"])

    assert check_changed.main([]) == 2
    assert "zero tests" in capsys.readouterr().err


def test_list_only_prints_without_running(monkeypatch, capsys):
    monkeypatch.setattr(check_changed, "repo_root", lambda: ROOT)
    monkeypatch.setattr(check_changed, "changed_paths", lambda root, base: ["hx/check.py"])
    monkeypatch.setattr(check_changed, "_run_pytest",
                        lambda files, root: pytest.fail("must not run pytest"))

    assert check_changed.main(["--list"]) == 0
    assert "tests/test_check.py" in capsys.readouterr().out


def test_repo_root_runs_real_git_from_this_checkout():
    root = check_changed.repo_root(Path(__file__).resolve().parent)
    assert root.is_dir()
    assert (root / "hx").is_dir()
