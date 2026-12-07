"""hx.worktree: one computed home for worktrees, and a clean way out.

A worktree path is never chosen by hand: ``add`` always computes
``~/.worktrees/<repo-folder>/<task>`` so parallel implementers cannot create
siblings beside the project. ``remove`` unlinks every junction or symlink
inside before deleting, because a forced recursive delete that follows a
``node_modules`` junction would remove the main checkout's packages. Tracked
edits become a WIP commit first, so removing a worktree never loses work, and
nothing is archived.
"""

from __future__ import annotations

import argparse
import os
import shutil
import stat
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from hx import fresh_check, spawn, usage


class WorktreeError(RuntimeError):
    pass


def worktrees_root() -> Path:
    env = os.environ.get("HX_WORKTREES_ROOT")
    if env:
        return Path(env).expanduser().resolve()
    return (Path.home() / ".worktrees").resolve()


def _policy() -> dict[str, Any]:
    try:
        return usage.load_policy()
    except Exception:
        return {}


def projects_root() -> Path:
    root = (_policy().get("projects") or {}).get("root")
    if isinstance(root, str) and root.strip():
        return Path(root).expanduser().resolve()
    return (Path.home() / "Documents" / "Projects").resolve()


def _git(cwd: Path, *args: str, check: bool = True) -> str:
    completed = spawn.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=fresh_check._checkout_env(),
    )
    if check and completed.returncode != 0:
        detail = (completed.stderr or completed.stdout).strip()
        raise WorktreeError(detail or f"git {' '.join(args)} failed")
    return completed.stdout.strip()


def main_checkout(path: Path) -> Path:
    start = Path(path).expanduser()
    if not start.is_dir():
        raise WorktreeError(f"repo not found: {path}")
    top = _git(start, "rev-parse", "--show-toplevel")
    start = Path(top).resolve()
    for line in _git(start, "worktree", "list", "--porcelain").splitlines():
        if line.startswith("worktree "):
            return Path(line[len("worktree "):]).resolve()
    raise WorktreeError(f"cannot find the main checkout of {path}")


def resolve_repo(repo: str) -> Path:
    candidate = Path(repo).expanduser()
    if candidate.is_dir():
        return main_checkout(candidate)
    candidate = projects_root() / repo
    if candidate.is_dir():
        return main_checkout(candidate)
    raise WorktreeError(f"repo not found: {repo}")


def registered_worktrees(repo: Path) -> list[Path]:
    paths: list[Path] = []
    for line in _git(repo, "worktree", "list", "--porcelain").splitlines():
        if line.startswith("worktree "):
            paths.append(Path(line[len("worktree "):]).resolve())
    return paths


def is_managed(path: Path) -> bool:
    try:
        Path(path).resolve().relative_to(worktrees_root())
        return True
    except (OSError, ValueError):
        return False


def _safe_segment(name: str, what: str) -> str:
    if not name or name in {".", ".."} or "/" in name or "\\" in name:
        raise WorktreeError(f"{what} must be a single path segment: {name!r}")
    return name


def _same_path(left: Path, right: Path) -> bool:
    return os.path.normcase(os.path.abspath(str(left))) == os.path.normcase(os.path.abspath(str(right)))


def _is_link(path: Path) -> bool:
    try:
        info = path.lstat()
    except OSError:
        return False
    if stat.S_ISLNK(info.st_mode):
        return True
    return bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _unlink(path: Path) -> None:
    try:
        if os.name == "nt" and path.is_dir():
            os.rmdir(path)
        else:
            path.unlink()
    except FileNotFoundError:
        pass


def unlink_links(root: Path) -> list[Path]:
    removed: list[Path] = []
    stack = [root]
    while stack:
        directory = stack.pop()
        try:
            with os.scandir(directory) as entries:
                for entry in entries:
                    path = Path(entry.path)
                    if entry.name == ".git":
                        continue
                    if _is_link(path):
                        _unlink(path)
                        removed.append(path)
                    elif entry.is_dir(follow_symlinks=False):
                        stack.append(path)
        except OSError:
            continue
    return removed


def _remove_tree(path: Path) -> None:
    if os.path.lexists(path):
        shutil.rmtree(path, onerror=fresh_check._remove_readonly_file)


def _branch_exists(path: Path, name: str) -> bool:
    return bool(_git(path, "rev-parse", "--verify", "--quiet", f"refs/heads/{name}", check=False))


def _wip_branch(path: Path, task: str) -> str:
    base = f"wip/{task}"
    candidate = base
    counter = 2
    while _branch_exists(path, candidate):
        candidate = f"{base}-{counter}"
        counter += 1
    return candidate


def _commit_wip(path: Path, task: str) -> str | None:
    if not _git(path, "status", "--porcelain", "--untracked-files=no"):
        return None
    _git(path, "add", "-u")
    branch = _git(path, "symbolic-ref", "--quiet", "--short", "HEAD", check=False) or None
    if branch is None:
        branch = _wip_branch(path, task)
        _git(path, "checkout", "-b", branch)
    _git(path, "commit", "-m", f"wip: {task} uncommitted edits saved before worktree removal")
    return branch


def add(repo_name: str, task: str, *, from_ref: str = "HEAD",
        branch: str | None = None, links: Iterable[str] = ()) -> Path:
    repo = resolve_repo(repo_name)
    task = _safe_segment(task, "task")
    root = worktrees_root() / repo.name
    root.mkdir(parents=True, exist_ok=True)
    path = root / task
    if os.path.lexists(path):
        raise WorktreeError(f"worktree already exists: {path}")
    branch = branch or task
    _git(repo, "worktree", "add", "-b", branch, str(path), from_ref)
    created: list[Path] = []
    try:
        for name in links:
            name = _safe_segment(name, "link")
            target = repo / name
            if not target.is_dir():
                raise WorktreeError(f"link source is not a directory: {target}")
            link = path / name
            if os.path.lexists(link):
                raise WorktreeError(f"link target already exists: {link}")
            fresh_check._link_directory(link, target.resolve())
            created.append(link)
    except Exception:
        for link in reversed(created):
            _unlink(link)
        _git(repo, "worktree", "remove", "--force", str(path), check=False)
        _remove_tree(path)
        _git(repo, "worktree", "prune", check=False)
        raise
    return path


def resolve_worktree(path_or_task: str, repo: str | None = None) -> Path:
    candidate = Path(path_or_task).expanduser()
    if candidate.is_dir():
        return candidate.resolve()
    if repo is not None:
        main = resolve_repo(repo)
        candidate = worktrees_root() / main.name / path_or_task
        if candidate.is_dir():
            return candidate.resolve()
    matches = [path for path in worktrees_root().glob(f"*/{path_or_task}") if path.is_dir()]
    if len(matches) == 1:
        return matches[0].resolve()
    if not matches:
        raise WorktreeError(f"worktree not found: {path_or_task}")
    listed = ", ".join(str(match) for match in matches)
    raise WorktreeError(f"ambiguous worktree {path_or_task!r}: {listed}")


def remove(path_or_task: str, repo: str | None = None) -> dict[str, Any]:
    path = resolve_worktree(path_or_task, repo)
    if _is_link(path):
        _unlink(path)
        return {"path": str(path), "links_unlinked": [str(path)], "wip_branch": None}
    if (path / ".git").is_dir():
        raise WorktreeError(f"refusing to remove a main checkout: {path}")
    registered = (path / ".git").is_file()
    main = None
    if registered:
        try:
            candidate = main_checkout(path)
        except WorktreeError:
            candidate = None
        if candidate is not None and not _same_path(candidate, path):
            if any(_same_path(entry, path) for entry in registered_worktrees(candidate)):
                main = candidate
    if main is None and not is_managed(path):
        raise WorktreeError(f"not a registered git worktree: {path}")
    task = path.name
    links = unlink_links(path)
    branch = _commit_wip(path, task) if registered else None
    if main is not None:
        completed = spawn.run(
            ["git", "-C", str(main), "worktree", "remove", "--force", str(path)],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            env=fresh_check._checkout_env(),
        )
        if completed.returncode != 0:
            _remove_tree(path)
        _git(main, "worktree", "prune", check=False)
    else:
        _remove_tree(path)
    if os.path.lexists(path):
        _remove_tree(path)
    return {"path": str(path), "links_unlinked": [str(link) for link in links],
            "wip_branch": branch}


def add_parser(subparsers: argparse._SubParsersAction) -> None:
    parser = subparsers.add_parser(
        "worktree",
        help="Worktrees live in ~/.worktrees and are removed without archiving.",
    )
    sub = parser.add_subparsers(dest="worktree_command", required=True)

    add_parser = sub.add_parser(
        "add", help="Create ~/.worktrees/<repo>/<task> on a new branch.")
    add_parser.add_argument("repo")
    add_parser.add_argument("task")
    add_parser.add_argument("--from", dest="from_ref", default="HEAD",
                            help="commit or branch to start from (default HEAD)")
    add_parser.add_argument("--branch", help="branch name (default: the task)")
    add_parser.add_argument("--link", action="append", default=[], metavar="FOLDER",
                            help="link a folder from the main checkout, such as node_modules or .venv")
    add_parser.set_defaults(func=_command_add)

    remove_parser = sub.add_parser(
        "remove", help="Unlink links, commit WIP edits, delete the folder and prune.")
    remove_parser.add_argument("path_or_task")
    remove_parser.add_argument("--repo", help="repo name or path when passing a task")
    remove_parser.set_defaults(func=_command_remove)


def _command_add(args: argparse.Namespace) -> int:
    print(add(args.repo, args.task, from_ref=args.from_ref,
              branch=args.branch, links=args.link))
    return 0


def _command_remove(args: argparse.Namespace) -> int:
    result = remove(args.path_or_task, repo=args.repo)
    print(result["path"])
    if result["wip_branch"]:
        print(f"wip commit on {result['wip_branch']}")
    return 0
