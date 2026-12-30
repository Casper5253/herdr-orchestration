from __future__ import annotations

import subprocess
import types
from pathlib import Path

import pytest

from hx import doctor


def _git(repo: Path, *args: str) -> str:
    completed = subprocess.run(
        ["git", *args], cwd=str(repo), capture_output=True, text=True,
        encoding="utf-8", errors="replace", check=True,
    )
    return completed.stdout.strip()


def _project(root: Path, name: str = "proj") -> Path:
    repo = root / name
    repo.mkdir(parents=True)
    _git(repo, "init")
    _git(repo, "config", "user.email", "doctor@example.com")
    _git(repo, "config", "user.name", "doctor")
    (repo / "file.txt").write_text("x\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "seed")
    return repo


def _policy(root: Path, extra: tuple[str, ...] = ()) -> dict:
    return {"projects": {"root": str(root), "extra_folders": list(extra)}}


def _setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    projects = tmp_path / "Projects"
    projects.mkdir()
    monkeypatch.setenv("HX_WORKTREES_ROOT", str(tmp_path / "worktrees"))
    return projects


def _neutralise_other_checks(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(doctor, "_check_workers", lambda policy, roots: {})
    monkeypatch.setattr(doctor, "_check_members",
                        lambda policy, roots, now: {"status": "ok", "members": {}})
    monkeypatch.setattr(doctor, "_scan_prose", lambda policy, roots: [])
    monkeypatch.setattr(doctor, "_installed_files", lambda roots: [])
    monkeypatch.setattr(doctor, "runtime",
                        types.SimpleNamespace(status=lambda repo: {"mode": "test", "status": "ok"}))
    monkeypatch.setattr(doctor, "_skill_eval_check",
                        lambda policy, roots: {"status": "ok", "missing": []})
    monkeypatch.setattr(doctor, "_skill_shadow_check",
                        lambda roots: {"status": "ok", "skills": []})
    monkeypatch.setattr(doctor, "_policy_references_check",
                        lambda policy, roots: {"status": "ok", "findings": [], "missing": []})
    monkeypatch.setattr(doctor, "_creator_names_check", lambda roots: {"status": "ok"})


def test_doctor_passes_a_clean_projects_tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    projects = _setup(tmp_path, monkeypatch)
    repo = _project(projects)
    (projects / "Extra").mkdir()
    (projects / "Extra" / "notes.txt").write_text("x\n", encoding="utf-8")
    managed = tmp_path / "worktrees" / "proj" / "q1"
    managed.parent.mkdir(parents=True)
    _git(repo, "worktree", "add", str(managed), "--detach")

    check = doctor._projects_check(_policy(projects, ("Extra",)))

    assert check["status"] == "ok"
    assert check["offenders"] == []


def test_doctor_flags_a_stray_folder_an_archive_and_a_sibling_worktree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    projects = _setup(tmp_path, monkeypatch)
    repo = _project(projects)
    (projects / "Extra").mkdir()
    (projects / "stray").mkdir()
    (projects / "stray" / "leftover.txt").write_text("x\n", encoding="utf-8")
    (projects / "_archive").mkdir()
    sibling = projects / "proj-worktrees" / "rc-1"
    sibling.parent.mkdir(parents=True)
    _git(repo, "worktree", "add", str(sibling), "--detach")

    check = doctor._projects_check(_policy(projects, ("Extra",)))

    rows = {row["path"]: row for row in check["offenders"]}
    assert check["status"] == "drift"
    assert "not a project folder" in rows[str(projects / "stray")]["reasons"]
    assert "archive folder" in rows[str(projects / "_archive")]["reasons"]
    assert "registered worktree outside ~/.worktrees" in rows[str(sibling)]["reasons"]
    assert rows[str(sibling)]["fix"].startswith("hx worktree remove")
    assert str(projects / "stray") in rows[str(projects / "stray")]["fix"]


def test_doctor_flags_the_archive_folder_beside_projects(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    projects = _setup(tmp_path, monkeypatch)
    _project(projects)
    (tmp_path / "Archive").mkdir()

    check = doctor._projects_check(_policy(projects))

    assert check["status"] == "drift"
    assert str(tmp_path / "Archive") in {row["path"] for row in check["offenders"]}


def test_doctor_ignores_a_projects_root_policy_does_not_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup(tmp_path, monkeypatch)
    check = doctor._projects_check({})
    assert check["status"] == "unknown"
    assert check["offenders"] == []


def test_doctor_wires_projects_drift_into_its_exit_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    projects = _setup(tmp_path, monkeypatch)
    _project(projects)
    (projects / "stray").mkdir()
    policy = _policy(projects)
    _neutralise_other_checks(monkeypatch)

    report = doctor.doctor(policy, {"home": tmp_path})

    assert report["projects"]["status"] == "drift"
    assert report["drift"] is True
    assert "not a project folder" in doctor._summary(report)
    monkeypatch.setattr(doctor, "doctor", lambda: report)
    assert doctor.main([]) == 1


def test_doctor_never_hands_out_a_delete_command_for_a_folder():
    advice = doctor._stray_folder_advice(Path("C:/Users/x/Documents/Projects/Briefs"))
    assert "ask the creator" in advice
    source = Path(doctor.__file__).read_text(encoding="utf-8")
    for command in ("Remove-Item", "rm -rf", "rmtree", "rmdir"):
        assert command not in advice
        assert f"f'{command}" not in source and f'f"{command}' not in source
