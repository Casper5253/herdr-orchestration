from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from hx import __main__ as cli
from hx import fresh_check, worktree


def _git(repo: Path, *args: str) -> str:
    completed = subprocess.run(
        ["git", *args], cwd=str(repo), capture_output=True, text=True,
        encoding="utf-8", errors="replace", check=True,
    )
    return completed.stdout.strip()


def _repo(root: Path, name: str = "proj") -> Path:
    repo = root / name
    repo.mkdir(parents=True)
    _git(repo, "init")
    _git(repo, "config", "user.email", "worktree@example.com")
    _git(repo, "config", "user.name", "worktree")
    (repo / "tracked.txt").write_text("original\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "seed")
    return repo


@pytest.fixture(autouse=True)
def _isolated_worktrees(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HX_WORKTREES_ROOT", str(tmp_path / "worktrees"))


def test_add_computes_the_only_allowed_path_and_links_dependencies(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    (repo / "node_modules").mkdir()
    (repo / "node_modules" / "pkg.txt").write_text("packages\n", encoding="utf-8")

    path = worktree.add(str(repo), "q1", links=["node_modules"])

    assert path == tmp_path / "worktrees" / "proj" / "q1"
    assert path.is_dir()
    assert _git(path, "symbolic-ref", "--short", "HEAD") == "q1"
    (path / "node_modules" / "through-link.txt").write_text("x\n", encoding="utf-8")
    assert (repo / "node_modules" / "through-link.txt").is_file()


def test_add_rejects_a_task_that_escapes_the_computed_folder(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    with pytest.raises(worktree.WorktreeError):
        worktree.add(str(repo), "../q1")
    with pytest.raises(worktree.WorktreeError):
        worktree.add(str(repo), "q/1")


def test_add_refuses_an_existing_worktree(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    worktree.add(str(repo), "q1")
    with pytest.raises(worktree.WorktreeError):
        worktree.add(str(repo), "q1")


def test_add_uses_the_requested_branch_and_start_point(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _git(repo, "tag", "base")
    (repo / "tracked.txt").write_text("second\n", encoding="utf-8")
    _git(repo, "commit", "-am", "second")

    path = worktree.add(str(repo), "q1", from_ref="base", branch="feat/q1")

    assert _git(path, "symbolic-ref", "--short", "HEAD") == "feat/q1"
    assert (path / "tracked.txt").read_text(encoding="utf-8") == "original\n"


def test_add_accepts_a_repo_name_from_the_projects_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    projects = tmp_path / "Projects"
    projects.mkdir()
    repo = _repo(projects)
    monkeypatch.setattr(worktree, "projects_root", lambda: projects)

    path = worktree.add("proj", "q1")

    assert path == tmp_path / "worktrees" / "proj" / "q1"
    assert repo.is_dir()


def test_remove_unlinks_links_without_touching_their_targets(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    (repo / "node_modules").mkdir()
    (repo / "node_modules" / "pkg.txt").write_text("packages\n", encoding="utf-8")
    path = worktree.add(str(repo), "q1", links=["node_modules"])
    (path / "node_modules" / "cache.txt").write_text("cache\n", encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep\n", encoding="utf-8")
    fresh_check._link_directory(path / "linked", outside)

    result = worktree.remove(str(path))

    assert not path.exists()
    assert (repo / "node_modules" / "pkg.txt").read_text(encoding="utf-8") == "packages\n"
    assert (repo / "node_modules" / "cache.txt").read_text(encoding="utf-8") == "cache\n"
    assert (outside / "keep.txt").read_text(encoding="utf-8") == "keep\n"
    assert str(path / "node_modules") in result["links_unlinked"]
    assert str(path / "linked") in result["links_unlinked"]
    assert str(path) not in _git(repo, "worktree", "list")


def test_remove_commits_tracked_edits_on_the_branch(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    path = worktree.add(str(repo), "q1")
    (path / "tracked.txt").write_text("edited\n", encoding="utf-8")
    (path / "untracked.txt").write_text("not saved\n", encoding="utf-8")

    worktree.remove(str(path))

    assert not path.exists()
    assert _git(repo, "show", "q1:tracked.txt") == "edited"
    assert _git(repo, "log", "-1", "--format=%s", "q1").startswith("wip:")
    assert str(path) not in _git(repo, "worktree", "list")


def test_remove_creates_a_wip_branch_when_detached(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    path = worktree.add(str(repo), "q2")
    _git(path, "checkout", "--detach")
    (path / "tracked.txt").write_text("detached edit\n", encoding="utf-8")

    result = worktree.remove(str(path))

    assert result["wip_branch"] == "wip/q2"
    assert _git(repo, "show", "wip/q2:tracked.txt") == "detached edit"


def test_remove_resolves_a_task_with_a_repo(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    path = worktree.add(str(repo), "q1")

    worktree.remove("q1", repo=str(repo))

    assert not path.exists()


def test_cli_add_prints_the_computed_path(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    repo = _repo(tmp_path)
    expected = tmp_path / "worktrees" / "proj" / "q1"

    assert cli.main(["worktree", "add", str(repo), "q1"]) == 0

    assert capsys.readouterr().out.strip() == str(expected)
    assert expected.is_dir()
    assert cli.main(["worktree", "remove", str(expected)]) == 0
    assert not expected.exists()
