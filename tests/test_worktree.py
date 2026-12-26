from __future__ import annotations

import errno
import os
import shutil
import stat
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


@pytest.fixture(scope="module")
def make_repo(tmp_path_factory):
    repo = tmp_path_factory.mktemp("worktree-seed") / "proj"
    repo.mkdir(parents=True)
    _git(repo, "init")
    _git(repo, "config", "user.email", "worktree@example.com")
    _git(repo, "config", "user.name", "worktree")
    (repo / "tracked.txt").write_text("original\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "seed")

    def copy_repo(root: Path) -> Path:
        # Keep each worktree registry and its files private to one test.
        return shutil.copytree(repo, root / "proj")

    return copy_repo


def _is_hc_ls(argv: object) -> bool:
    return (
        isinstance(argv, (list, tuple))
        and len(argv) >= 3
        and os.path.basename(str(argv[0])).lower() in ("hc", "hc.exe")
        and argv[1] == "ls"
    )


@pytest.fixture(autouse=True)
def _isolated_worktrees(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HX_WORKTREES_ROOT", str(tmp_path / "worktrees"))
    real_run = worktree.spawn.run

    def run(argv, **kwargs):
        if _is_hc_ls(argv):
            return subprocess.CompletedProcess(argv, 0, '{"terminals": []}', "")
        return real_run(argv, **kwargs)

    monkeypatch.setattr(worktree.spawn, "run", run)


def test_add_computes_the_only_allowed_path_and_links_dependencies(make_repo, tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    (repo / "node_modules").mkdir()
    (repo / "node_modules" / "pkg.txt").write_text("packages\n", encoding="utf-8")

    path = worktree.add(str(repo), "q1", links=["node_modules"])

    assert path == tmp_path / "worktrees" / "proj" / "q1"
    assert path.is_dir()
    assert _git(path, "symbolic-ref", "--short", "HEAD") == "q1"
    (path / "node_modules" / "through-link.txt").write_text("x\n", encoding="utf-8")
    assert (repo / "node_modules" / "through-link.txt").is_file()


def test_add_rejects_a_task_that_escapes_the_computed_folder(make_repo, tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    with pytest.raises(worktree.WorktreeError):
        worktree.add(str(repo), "../q1")
    with pytest.raises(worktree.WorktreeError):
        worktree.add(str(repo), "q/1")


def test_add_refuses_an_existing_worktree(make_repo, tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    worktree.add(str(repo), "q1")
    with pytest.raises(worktree.WorktreeError):
        worktree.add(str(repo), "q1")


def test_add_uses_the_requested_branch_and_start_point(make_repo, tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    _git(repo, "tag", "base")
    (repo / "tracked.txt").write_text("second\n", encoding="utf-8")
    _git(repo, "commit", "-am", "second")

    path = worktree.add(str(repo), "q1", from_ref="base", branch="feat/q1")

    assert _git(path, "symbolic-ref", "--short", "HEAD") == "feat/q1"
    assert (path / "tracked.txt").read_text(encoding="utf-8") == "original\n"


def test_add_accepts_a_repo_name_from_the_projects_root(
    make_repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    projects = tmp_path / "Projects"
    projects.mkdir()
    repo = make_repo(projects)
    monkeypatch.setattr(worktree, "projects_root", lambda: projects)

    path = worktree.add("proj", "q1")

    assert path == tmp_path / "worktrees" / "proj" / "q1"
    assert repo.is_dir()


def test_remove_unlinks_links_without_touching_their_targets(make_repo, tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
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


def test_remove_commits_tracked_edits_on_the_branch(make_repo, tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    path = worktree.add(str(repo), "q1")
    (path / "tracked.txt").write_text("edited\n", encoding="utf-8")
    (path / "untracked.txt").write_text("not saved\n", encoding="utf-8")

    worktree.remove(str(path))

    assert not path.exists()
    assert _git(repo, "show", "q1:tracked.txt") == "edited"
    assert _git(repo, "log", "-1", "--format=%s", "q1").startswith("wip:")
    assert str(path) not in _git(repo, "worktree", "list")


def test_remove_creates_a_wip_branch_when_detached(make_repo, tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    path = worktree.add(str(repo), "q2")
    _git(path, "checkout", "--detach")
    (path / "tracked.txt").write_text("detached edit\n", encoding="utf-8")

    result = worktree.remove(str(path))

    assert result["wip_branch"] == "wip/q2"
    assert _git(repo, "show", "wip/q2:tracked.txt") == "detached edit"


def test_remove_resolves_a_task_with_a_repo(make_repo, tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    path = worktree.add(str(repo), "q1")

    worktree.remove("q1", repo=str(repo))

    assert not path.exists()


def test_cli_add_prints_the_computed_path(make_repo, tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    repo = make_repo(tmp_path)
    expected = tmp_path / "worktrees" / "proj" / "q1"

    assert cli.main(["worktree", "add", str(repo), "q1"]) == 0

    assert capsys.readouterr().out.strip() == str(expected)
    assert expected.is_dir()
    assert cli.main(["worktree", "remove", str(expected)]) == 0
    assert not expected.exists()


def test_remove_refuses_a_worktree_a_live_terminal_is_using(
    make_repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = make_repo(tmp_path)
    path = worktree.add(str(repo), "q1")
    monkeypatch.setattr(worktree, "_hc_terminals", lambda: [
        {"address": "t9", "name": "dev-codex", "state": "live", "cwd": str(path / "sub")},
    ])

    with pytest.raises(worktree.WorktreeError) as refused:
        worktree.remove(str(path))

    message = str(refused.value)
    assert "dev-codex" in message
    assert "t9" in message
    assert "hc kill t9" in message
    assert (path / "tracked.txt").read_text(encoding="utf-8") == "original\n"
    assert (path / ".git").is_file()
    assert _git(path, "status", "--porcelain") == ""
    assert path in worktree.registered_worktrees(repo)


def test_remove_leaves_the_worktree_registered_when_the_delete_is_refused(
    make_repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = make_repo(tmp_path)
    path = worktree.add(str(repo), "q1")

    def refuse(_source: object, _target: object) -> None:
        raise PermissionError(13, "Access is denied")

    monkeypatch.setattr(os, "replace", refuse)

    with pytest.raises(worktree.WorktreeError) as failed:
        worktree.remove(str(path))

    assert "nothing was deleted" in str(failed.value)
    assert (path / "tracked.txt").read_text(encoding="utf-8") == "original\n"
    assert (path / ".git").is_file()
    assert _git(path, "status", "--porcelain", "--untracked-files=no") == ""
    assert path in worktree.registered_worktrees(repo)
    assert not (path.parent / f".{path.name}.removing").exists()


def test_remove_refuses_when_it_cannot_list_terminals(
    make_repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = make_repo(tmp_path)
    path = worktree.add(str(repo), "q1")
    real_run = worktree.spawn.run

    def nonzero(argv, **kwargs):
        if _is_hc_ls(argv):
            return subprocess.CompletedProcess(argv, 3, "", "boom: hc died")
        return real_run(argv, **kwargs)

    monkeypatch.setattr(worktree.spawn, "run", nonzero)
    with pytest.raises(worktree.WorktreeError) as refused:
        worktree.remove(str(path))

    message = str(refused.value)
    assert "hc ls --json" in message
    assert "3" in message
    assert "boom" in message
    assert (path / "tracked.txt").is_file()

    def bad_json(argv, **kwargs):
        if _is_hc_ls(argv):
            return subprocess.CompletedProcess(argv, 0, "not json", "")
        return real_run(argv, **kwargs)

    monkeypatch.setattr(worktree.spawn, "run", bad_json)
    with pytest.raises(worktree.WorktreeError) as refused:
        worktree.remove(str(path))
    assert "invalid JSON" in str(refused.value)
    assert path.is_dir()


def test_remove_counts_a_terminal_cwd_below_a_junction_inside_the_worktree(
    make_repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = make_repo(tmp_path)
    path = worktree.add(str(repo), "q1")
    outside = tmp_path / "outside"
    outside.mkdir()
    fresh_check._link_directory(path / "node_modules", outside)
    monkeypatch.setattr(worktree, "_hc_terminals", lambda: [
        {"address": "t9", "name": "dev-codex", "state": "live",
         "cwd": str(path / "node_modules" / "deep")},
    ])

    with pytest.raises(worktree.WorktreeError) as refused:
        worktree.remove(str(path))

    assert "dev-codex" in str(refused.value)
    assert (path / "tracked.txt").is_file()


def test_remove_reports_partial_cleanup_without_rolling_back(
    make_repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = make_repo(tmp_path)
    path = worktree.add(str(repo), "q1")
    staging = path.parent / f".{path.name}.removing"

    def partial_delete(target: object, onerror: object) -> None:
        target_path = Path(target)
        (target_path / "tracked.txt").unlink()
        (target_path / ".git").unlink()
        raise PermissionError(13, "Access is denied")

    monkeypatch.setattr(worktree.shutil, "rmtree", partial_delete)

    with pytest.raises(worktree.WorktreeError) as failed:
        worktree.remove(str(path))

    message = str(failed.value)
    assert "failed cleanup" in message
    assert str(staging) in message
    assert "moved back" not in message
    assert not os.path.lexists(path)
    assert staging.is_dir()
    assert not (staging / "tracked.txt").exists()
    assert path not in worktree.registered_worktrees(repo)


def test_remove_restores_the_worktree_when_unregister_fails(
    make_repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = make_repo(tmp_path)
    path = worktree.add(str(repo), "q1")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep\n", encoding="utf-8")
    fresh_check._link_directory(path / "node_modules", outside)
    real_run = worktree.spawn.run

    def bad_prune(argv, **kwargs):
        if isinstance(argv, (list, tuple)) and "prune" in argv:
            return subprocess.CompletedProcess(argv, 1, "", "fatal: prune failed")
        return real_run(argv, **kwargs)

    monkeypatch.setattr(worktree.spawn, "run", bad_prune)

    with pytest.raises(worktree.WorktreeError) as failed:
        worktree.remove(str(path))

    message = str(failed.value)
    assert "fatal: prune failed" in message
    assert "moved back" in message
    assert (path / "tracked.txt").read_text(encoding="utf-8") == "original\n"
    assert (path / "node_modules" / "keep.txt").read_text(encoding="utf-8") == "keep\n"
    assert (path / ".git").is_file()
    assert _git(path, "status", "--porcelain", "--untracked-files=no") == ""
    assert path in worktree.registered_worktrees(repo)
    assert not (path.parent / f".{path.name}.removing").exists()


def test_remove_restores_a_locked_worktree_prune_cannot_unregister(
    make_repo, tmp_path: Path,
) -> None:
    repo = make_repo(tmp_path)
    path = worktree.add(str(repo), "q1")
    _git(repo, "worktree", "lock", str(path))

    with pytest.raises(worktree.WorktreeError) as failed:
        worktree.remove(str(path))

    message = str(failed.value)
    assert "still registered" in message
    assert "moved back" in message
    assert (path / "tracked.txt").read_text(encoding="utf-8") == "original\n"
    assert (path / ".git").is_file()
    assert path in worktree.registered_worktrees(repo)
    assert not (path.parent / f".{path.name}.removing").exists()


def test_remove_reports_junction_restore_failure_when_unregister_fails(
    make_repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = make_repo(tmp_path)
    path = worktree.add(str(repo), "q1")
    outside = tmp_path / "outside"
    outside.mkdir()
    fresh_check._link_directory(path / "node_modules", outside)
    staging = path.parent / f".{path.name}.removing"
    real_run = worktree.spawn.run

    def bad_prune(argv, **kwargs):
        if isinstance(argv, (list, tuple)) and "prune" in argv:
            return subprocess.CompletedProcess(argv, 1, "", "fatal: prune failed")
        return real_run(argv, **kwargs)

    def refuse_link(*_args, **_kwargs) -> None:
        raise OSError("junction restore denied")

    monkeypatch.setattr(worktree.spawn, "run", bad_prune)
    if worktree.os.name == "nt":
        monkeypatch.setattr(fresh_check, "_link_directory", refuse_link)
    else:
        monkeypatch.setattr(worktree.os, "symlink", refuse_link)

    with pytest.raises(worktree.WorktreeError) as failed:
        worktree.remove(str(path))

    message = str(failed.value)
    assert "junction restore denied" in message
    assert "restore failed" in message
    assert str(staging) in message
    assert "moved back" not in message
    assert (path / "tracked.txt").is_file()
    assert (path / ".git").is_file()


def test_remove_reports_restore_collision_when_unregister_fails(
    make_repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = make_repo(tmp_path)
    path = worktree.add(str(repo), "q1")
    staging = path.parent / f".{path.name}.removing"
    real_run = worktree.spawn.run

    def bad_prune(argv, **kwargs):
        if isinstance(argv, (list, tuple)) and "prune" in argv:
            path.mkdir()
            (path / "collision.txt").write_text("occupied\n", encoding="utf-8")
            return subprocess.CompletedProcess(argv, 1, "", "fatal: prune failed")
        return real_run(argv, **kwargs)

    monkeypatch.setattr(worktree.spawn, "run", bad_prune)

    with pytest.raises(worktree.WorktreeError) as failed:
        worktree.remove(str(path))

    message = str(failed.value)
    assert "fatal: prune failed" in message
    assert "restore failed" in message
    assert "already exists" in message
    assert str(staging) in message
    assert "moved back" not in message
    assert (staging / "tracked.txt").is_file()
    assert (path / "collision.txt").is_file()


def test_remove_refuses_a_malformed_terminal_row(
    make_repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = make_repo(tmp_path)
    path = worktree.add(str(repo), "q1")
    real_run = worktree.spawn.run

    def malformed(argv, **kwargs):
        if _is_hc_ls(argv):
            return subprocess.CompletedProcess(argv, 0, '{"terminals": ["bad row"]}', "")
        return real_run(argv, **kwargs)

    monkeypatch.setattr(worktree.spawn, "run", malformed)

    with pytest.raises(worktree.WorktreeError) as refused:
        worktree.remove(str(path))

    message = str(refused.value)
    assert "terminal" in message
    assert "row" in message
    assert (path / "tracked.txt").read_text(encoding="utf-8") == "original\n"
    assert (path / ".git").is_file()
    assert path in worktree.registered_worktrees(repo)


def test_remove_reports_damaged_git_metadata_without_restoring(
    make_repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = make_repo(tmp_path)
    real_run = worktree.spawn.run

    def remove_admin(git_dir: Path) -> None:
        shutil.rmtree(git_dir)

    def remove_index(git_dir: Path) -> None:
        (git_dir / "index").unlink()

    def run_case(task: str, damage, returncode: int, stderr: str):
        path = worktree.add(str(repo), task)
        git_dir = Path(_git(path, "rev-parse", "--absolute-git-dir")).resolve()
        staging = path.parent / f".{path.name}.removing"

        def damaging_prune(argv, **kwargs):
            if isinstance(argv, (list, tuple)) and "prune" in argv:
                damage(git_dir)
                return subprocess.CompletedProcess(argv, returncode, "", stderr)
            return real_run(argv, **kwargs)

        monkeypatch.setattr(worktree.spawn, "run", damaging_prune)
        with pytest.raises(worktree.WorktreeError) as failed:
            worktree.remove(str(path))
        monkeypatch.setattr(worktree.spawn, "run", real_run)
        return str(failed.value), path, staging, git_dir, stderr

    cases = [
        run_case("q1", remove_admin, 1, "fatal: prune failed"),
        run_case("q2", remove_index, 0, ""),
    ]

    for message, path, staging, git_dir, stderr in cases:
        if stderr:
            assert stderr in message
        assert "metadata" in message
        assert str(git_dir) in message
        assert str(staging) in message
        assert "moved back" not in message
        assert not os.path.lexists(path)
        assert (staging / "tracked.txt").is_file()


def test_remove_restores_the_exact_link_target_text(
    make_repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = make_repo(tmp_path)
    path = worktree.add(str(repo), "q1")
    if os.name == "nt":
        real_target = tmp_path / "real-target"
        real_target.mkdir()
        alias_target = tmp_path / "alias-target"
        fresh_check._link_directory(alias_target, real_target)
        linked = path / "linked"
        fresh_check._link_directory(linked, alias_target)
    else:
        real_target = path / "real-target"
        real_target.mkdir()
        alias_target = path / "alias-target"
        os.symlink("real-target", alias_target, target_is_directory=True)
        linked = path / "linked"
        os.symlink("alias-target", linked, target_is_directory=True)
    original = os.readlink(linked)
    assert original != os.path.realpath(linked)
    real_run = worktree.spawn.run

    def bad_prune(argv, **kwargs):
        if isinstance(argv, (list, tuple)) and "prune" in argv:
            return subprocess.CompletedProcess(argv, 1, "", "fatal: prune failed")
        return real_run(argv, **kwargs)

    monkeypatch.setattr(worktree.spawn, "run", bad_prune)

    with pytest.raises(worktree.WorktreeError) as failed:
        worktree.remove(str(path))

    assert "moved back" in str(failed.value)
    assert os.readlink(linked) == original


def test_remove_restores_dangling_directory_symlink(
    make_repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = make_repo(tmp_path)
    path = worktree.add(str(repo), "q1")
    linked = path / "linked"
    try:
        os.symlink("missing-directory", linked, target_is_directory=True)
    except OSError as exc:
        if getattr(exc, "winerror", None) == 1314 or exc.errno in (errno.EACCES, errno.EPERM):
            pytest.skip(f"account cannot create directory symlinks: {exc}")
        raise
    original = os.readlink(linked)
    real_run = worktree.spawn.run

    def bad_prune(argv, **kwargs):
        if isinstance(argv, (list, tuple)) and "prune" in argv:
            return subprocess.CompletedProcess(argv, 1, "", "fatal: prune failed")
        return real_run(argv, **kwargs)

    monkeypatch.setattr(worktree.spawn, "run", bad_prune)

    with pytest.raises(worktree.WorktreeError, match="moved back"):
        worktree.remove(str(path))

    restored = linked.lstat()
    assert stat.S_ISLNK(restored.st_mode)
    assert os.readlink(linked) == original
    if os.name == "nt":
        assert restored.st_file_attributes & stat.FILE_ATTRIBUTE_DIRECTORY
