"""hx.worktree: one computed home for worktrees, and a clean way out.

A worktree path is never chosen by hand: ``add`` always computes
``~/.worktrees/<repo-folder>/<task>`` so parallel implementers cannot create
siblings beside the project. ``remove`` unlinks every junction or symlink
inside before moving the checkout aside, because a forced recursive delete that
follows a ``node_modules`` junction would remove the main checkout's packages.
Successful git unregistration after the move aside is the commit point: deletion
starts only after it, an unregistration failure with intact Git metadata restores
the checkout, and damaged metadata is reported with the staging path instead of
being called a restore. Tracked edits become a WIP commit first, so removing a
worktree never loses work, and nothing is archived.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import stat
import subprocess
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from hx import fresh_check, spawn, usage


class WorktreeError(RuntimeError):
    pass


@dataclass(frozen=True)
class LinkSnapshot:
    relative: Path
    target: str
    directory: bool
    junction: bool


@dataclass(frozen=True)
class GitMetadataEntry:
    relative: str
    kind: str
    fingerprint: str


@dataclass(frozen=True)
class PreparedRemoval:
    path: Path
    main: Path | None
    git_dir: Path | None
    git_dir_snapshot: frozenset[GitMetadataEntry] | None
    links: tuple[LinkSnapshot, ...]
    wip_branch: str | None


@dataclass(frozen=True)
class UnregisterOutcome:
    error: str | None
    metadata_exists: bool
    metadata_intact: bool


@dataclass(frozen=True)
class CommittedRemoval:
    path: Path
    staging: Path
    links: tuple[LinkSnapshot, ...]
    wip_branch: str | None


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


def _norm_parts(path: Path) -> tuple[str, ...]:
    return Path(os.path.normcase(os.path.normpath(os.path.abspath(str(path))))).parts


def _within(candidate: Path, root: Path) -> bool:
    child, parent = _norm_parts(candidate), _norm_parts(root)
    return child[:len(parent)] == parent


def _hc_terminals() -> list[dict[str, Any]]:
    try:
        completed = spawn.run(
            ["hc", "ls", "--json"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
    except FileNotFoundError as exc:
        raise WorktreeError("cannot check terminals: hc was not found on PATH") from exc
    except subprocess.TimeoutExpired as exc:
        raise WorktreeError("cannot check terminals: hc ls --json timed out") from exc
    except (OSError, subprocess.SubprocessError) as exc:
        raise WorktreeError(f"cannot check terminals: hc ls --json failed ({exc})") from exc
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "").strip()
        suffix = f": {detail}" if detail else ""
        raise WorktreeError(
            f"cannot check terminals: hc ls --json exited {completed.returncode}{suffix}")
    try:
        data = json.loads(completed.stdout)
    except ValueError as exc:
        raise WorktreeError("cannot check terminals: hc ls --json returned invalid JSON") from exc
    terminals = data.get("terminals") if isinstance(data, dict) else None
    if not isinstance(terminals, list):
        raise WorktreeError("cannot check terminals: hc ls --json returned no terminal list")
    checked: list[dict[str, Any]] = []
    for index, terminal in enumerate(terminals):
        if not isinstance(terminal, dict):
            raise WorktreeError(
                f"cannot check terminals: terminal row {index} is malformed: not an object")
        address = terminal.get("address")
        if not isinstance(address, str) or not address:
            raise WorktreeError(
                f"cannot check terminals: terminal row {index} is malformed: missing address")
        state = terminal.get("state")
        if state is not None and not isinstance(state, str):
            raise WorktreeError(
                f"cannot check terminals: terminal row {index} is malformed: invalid state")
        if state in (None, "live"):
            cwd = terminal.get("cwd")
            if not isinstance(cwd, str) or not cwd.strip():
                raise WorktreeError(
                    f"cannot check terminals: terminal row {index} is malformed: missing cwd")
        checked.append(terminal)
    return checked


def live_terminal_users(path: Path) -> list[dict[str, Any]]:
    users: list[dict[str, Any]] = []
    for terminal in _hc_terminals():
        address = terminal.get("address")
        if not isinstance(address, str) or not address:
            continue
        if terminal.get("state") not in (None, "live"):
            continue
        cwd = terminal.get("cwd")
        if isinstance(cwd, str) and cwd.strip() and _within(Path(cwd), path):
            users.append(terminal)
    return users


def _in_use_message(path: Path, users: list[dict[str, Any]]) -> str:
    described = ", ".join(
        f"{user.get('name')} ({user.get('address')})" if user.get("name")
        else str(user.get("address"))
        for user in users
    )
    stops = ", ".join(f"hc kill {user.get('address')}" for user in users)
    return f"worktree {path} is in use by {described}; stop it first with: {stops}"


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


def _scan_links(root: Path) -> list[LinkSnapshot]:
    links: list[LinkSnapshot] = []
    stack = [root]
    while stack:
        directory = stack.pop()
        try:
            with os.scandir(directory) as entries:
                for entry in entries:
                    path = Path(entry.path)
                    if entry.name == ".git":
                        continue
                    try:
                        info = path.lstat()
                    except OSError as exc:
                        raise WorktreeError(f"cannot inspect {path}: {exc}") from exc
                    symlink = stat.S_ISLNK(info.st_mode)
                    attributes = getattr(info, "st_file_attributes", 0)
                    reparse = bool(attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)
                    if symlink or reparse:
                        junction = reparse and not symlink
                        is_directory = bool(attributes & stat.FILE_ATTRIBUTE_DIRECTORY)
                        if junction and not is_directory:
                            raise WorktreeError(f"cannot restore unsupported reparse point: {path}")
                        try:
                            target = os.readlink(path)
                        except OSError as exc:
                            raise WorktreeError(f"cannot read link target {path}: {exc}") from exc
                        links.append(LinkSnapshot(path.relative_to(root), target, is_directory, junction))
                    elif entry.is_dir(follow_symlinks=False):
                        stack.append(path)
        except OSError as exc:
            raise WorktreeError(f"cannot inspect links under {directory}: {exc}") from exc
    return links


def _unlink_inventory(root: Path, inventory: Iterable[LinkSnapshot],
                      unlinked: list[LinkSnapshot]) -> None:
    for link in inventory:
        _unlink(root / link.relative)
        unlinked.append(link)


def unlink_links(root: Path) -> list[LinkSnapshot]:
    inventory = _scan_links(root)
    removed: list[LinkSnapshot] = []
    _unlink_inventory(root, inventory, removed)
    return removed


def _remove_tree(path: Path) -> None:
    if os.path.lexists(path):
        shutil.rmtree(path, onerror=fresh_check._remove_readonly_file)


def _move_aside(path: Path) -> Path:
    staging = path.with_name(f".{path.name}.removing")
    counter = 2
    while os.path.lexists(staging):
        staging = path.with_name(f".{path.name}.removing-{counter}")
        counter += 1
    os.replace(path, staging)
    return staging


def _junction_create_target(target: str) -> str:
    if os.name == "nt" and target.startswith("\\\\?\\UNC\\"):
        return "\\\\" + target[len("\\\\?\\UNC\\"):]
    if os.name == "nt" and target.startswith("\\\\?\\"):
        return target[len("\\\\?\\"):]
    return target


def _recreate_link(root: Path, link: LinkSnapshot) -> None:
    path = root / link.relative
    if link.junction:
        fresh_check._link_directory(path, Path(_junction_create_target(link.target)))
    else:
        os.symlink(link.target, str(path), target_is_directory=link.directory)


def _restore_links(root: Path, links: list[LinkSnapshot]) -> list[str]:
    errors: list[str] = []
    for link in links:
        path = root / link.relative
        if os.path.lexists(path):
            errors.append(f"could not recreate {path}: already exists")
            continue
        try:
            _recreate_link(root, link)
        except OSError as exc:
            errors.append(f"could not recreate {path}: {exc}")
    return errors


def _restore_original(path: Path, staging: Path | None,
                      links: list[LinkSnapshot]) -> str | None:
    if staging is not None:
        if os.path.lexists(path):
            return f"could not move {staging} back to {path}: {path} already exists"
        try:
            os.replace(staging, path)
        except OSError as exc:
            return f"could not move {staging} back to {path}: {exc}"
    elif not os.path.lexists(path):
        return f"the worktree path {path} is missing before a staging copy was made"
    errors = _restore_links(path, links)
    if errors:
        return "; ".join(errors)
    return None


def _precommit_error(path: Path, staging: Path | None, links: list[LinkSnapshot],
                     failure: Exception) -> WorktreeError:
    restore_failure = _restore_original(path, staging, links)
    staging_text = f"; staging path: {staging}" if staging is not None else ""
    if restore_failure is not None:
        return WorktreeError(
            f"could not remove {path}: {failure}; restore failed: {restore_failure}{staging_text}")
    if staging is None:
        return WorktreeError(
            f"could not remove {path}: {failure}; nothing was deleted and the worktree was restored")
    return WorktreeError(
        f"could not remove {path}: {failure}; nothing was deleted and the worktree was moved back")


def _metadata_file_fingerprint(path: Path) -> str:
    digest = hashlib.sha256()
    try:
        with path.open("rb") as handle:
            while True:
                chunk = handle.read(1024 * 1024)
                if not chunk:
                    break
                digest.update(chunk)
    except OSError as exc:
        raise WorktreeError(f"cannot inspect git metadata {path}: {exc}") from exc
    return digest.hexdigest()


def _git_metadata_snapshot(root: Path) -> frozenset[GitMetadataEntry]:
    entries: list[GitMetadataEntry] = []
    stack = [root]
    while stack:
        directory = stack.pop()
        try:
            with os.scandir(directory) as iterator:
                for entry in iterator:
                    path = Path(entry.path)
                    relative = path.relative_to(root).as_posix()
                    if entry.is_dir(follow_symlinks=False):
                        entries.append(GitMetadataEntry(relative, "directory", ""))
                        stack.append(path)
                    elif entry.is_file(follow_symlinks=False):
                        entries.append(GitMetadataEntry(
                            relative, "file", _metadata_file_fingerprint(path)))
                    elif entry.is_symlink():
                        entries.append(GitMetadataEntry(relative, "link", os.readlink(path)))
                    else:
                        fingerprint = str(entry.stat(follow_symlinks=False).st_mode)
                        entries.append(GitMetadataEntry(relative, "other", fingerprint))
        except OSError as exc:
            raise WorktreeError(f"cannot inspect git metadata {directory}: {exc}") from exc
    return frozenset(entries)


def _git_metadata_intact(root: Path, snapshot: frozenset[GitMetadataEntry]) -> bool:
    try:
        return _git_metadata_snapshot(root) == snapshot
    except WorktreeError:
        return False


def _unregister_worktree(prepared: PreparedRemoval) -> UnregisterOutcome | None:
    if prepared.main is None:
        return None
    error = None
    try:
        _git(prepared.main, "worktree", "prune")
    except (OSError, subprocess.SubprocessError, WorktreeError) as exc:
        error = str(exc)
    if prepared.git_dir is None or prepared.git_dir_snapshot is None:
        return UnregisterOutcome(error, False, False)
    metadata_exists = os.path.lexists(prepared.git_dir)
    metadata_intact = metadata_exists and _git_metadata_intact(
        prepared.git_dir, prepared.git_dir_snapshot)
    return UnregisterOutcome(error, metadata_exists, metadata_intact)


def _git_holdings(prepared: PreparedRemoval, outcome: UnregisterOutcome) -> str:
    if prepared.git_dir is None:
        metadata = "git metadata location is unknown"
    elif not outcome.metadata_exists:
        metadata = f"git metadata is missing from {prepared.git_dir}"
    elif outcome.metadata_intact:
        metadata = f"git metadata is intact at {prepared.git_dir}"
    else:
        metadata = f"git metadata is partial or changed at {prepared.git_dir}"
    try:
        registered = prepared.main is not None and prepared.path in registered_worktrees(prepared.main)
        listing = "git still lists the worktree" if registered else "git no longer lists the worktree"
    except (OSError, subprocess.SubprocessError, WorktreeError) as exc:
        listing = f"git worktree list could not be read: {exc}"
    return f"{listing}; {metadata}"


def _damaged_unregister_error(prepared: PreparedRemoval, staging: Path,
                              outcome: UnregisterOutcome) -> WorktreeError:
    cause = outcome.error or "git worktree prune did not finish unregistering"
    return WorktreeError(
        f"could not remove {prepared.path}: {cause}; checkout remains at staging path: {staging}; "
        f"{_git_holdings(prepared, outcome)}")


def _commit_removal(prepared: PreparedRemoval) -> CommittedRemoval:
    links: list[LinkSnapshot] = []
    try:
        _unlink_inventory(prepared.path, prepared.links, links)
        staging = _move_aside(prepared.path)
    except (OSError, WorktreeError) as exc:
        raise _precommit_error(prepared.path, None, links, exc) from exc
    outcome = _unregister_worktree(prepared)
    if outcome is not None and (outcome.error is not None or outcome.metadata_exists):
        if outcome.metadata_intact:
            detail = outcome.error or f"git worktree prune left {prepared.path} still registered"
            raise _precommit_error(prepared.path, staging, links, WorktreeError(detail))
        raise _damaged_unregister_error(prepared, staging, outcome)
    return CommittedRemoval(
        path=prepared.path,
        staging=staging,
        links=tuple(links),
        wip_branch=prepared.wip_branch,
    )


def _cleanup_committed_removal(removal: CommittedRemoval) -> dict[str, Any]:
    try:
        _remove_tree(removal.staging)
    except OSError as exc:
        raise WorktreeError(
            f"removed {removal.path}, but failed cleanup: {exc}; leftover files are at {removal.staging}"
        ) from exc
    if os.path.lexists(removal.staging):
        raise WorktreeError(
            f"removed {removal.path}, but failed cleanup: leftover files are at {removal.staging}")
    return {
        "path": str(removal.path),
        "links_unlinked": [str(removal.path / link.relative) for link in removal.links],
        "wip_branch": removal.wip_branch,
    }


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


def _prepare_removal(path: Path) -> PreparedRemoval:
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
    users = live_terminal_users(path)
    if users:
        raise WorktreeError(_in_use_message(path, users))
    git_dir = None
    if main is not None:
        git_dir = Path(_git(path, "rev-parse", "--absolute-git-dir")).resolve()
    branch = _commit_wip(path, path.name) if registered else None
    git_dir_snapshot = _git_metadata_snapshot(git_dir) if git_dir is not None else None
    links = tuple(_scan_links(path))
    return PreparedRemoval(
        path=path, main=main, git_dir=git_dir, git_dir_snapshot=git_dir_snapshot,
        links=links, wip_branch=branch)


def remove(path_or_task: str, repo: str | None = None) -> dict[str, Any]:
    path = resolve_worktree(path_or_task, repo)
    if _is_link(path):
        _unlink(path)
        return {"path": str(path), "links_unlinked": [str(path)], "wip_branch": None}
    prepared = _prepare_removal(path)
    committed = _commit_removal(prepared)
    return _cleanup_committed_removal(committed)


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
        "remove", help="Unlink links, commit WIP edits, unregister, then delete the folder.")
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
