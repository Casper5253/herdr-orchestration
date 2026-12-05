"""Run a local command in a disposable checkout of an exact Git commit."""

from __future__ import annotations

import argparse
import os
import shutil
import stat
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from uuid import uuid4


_LINKS = ("node_modules", ".venv")
_GIT_CHECKOUT_ENV = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_PREFIX")


def add_parser(subparsers: argparse._SubParsersAction) -> None:
    parser = subparsers.add_parser(
        "fresh-check", help="Run a command in a disposable checkout of a commit."
    )
    parser.add_argument("--rev", default="HEAD")
    parser.add_argument("--link", action="append", choices=_LINKS, default=[])
    parser.add_argument("argv", nargs=argparse.REMAINDER, metavar="-- COMMAND ...")

    def run(args: argparse.Namespace) -> int:
        if len(args.argv) < 2 or args.argv[0] != "--":
            parser.error("expected -- followed by a command")
        return command(args.rev, args.link, args.argv[1:])

    parser.set_defaults(func=run)


def _checkout_env() -> dict[str, str]:
    env = os.environ.copy()
    for name in _GIT_CHECKOUT_ENV:
        env.pop(name, None)
    return env


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args], cwd=cwd, env=_checkout_env(), text=True,
        encoding="utf-8", errors="replace", capture_output=True,
        check=True,
    )


def _reserve_worktree(source: Path) -> Path:
    # Prefer the shortest parent on the source drive and reserve the name atomically.
    last_error = None
    for ancestor in reversed(source.parents):
        parent = ancestor / "hxfc"
        if parent == source or parent in source.parents:
            continue
        try:
            if parent.resolve() != parent:
                continue
            parent.mkdir(exist_ok=True)
            worktree = parent / uuid4().hex[:8]
            worktree.mkdir()
            return worktree
        except OSError as exc:
            last_error = exc
    raise OSError("no writable short checkout path") from last_error


def _link_directory(link: Path, target: Path) -> None:
    if os.name == "nt":
        from _winapi import CreateJunction

        CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)


def _unlink_directory(link: Path) -> None:
    try:
        if os.name == "nt":
            link.rmdir()
        else:
            link.unlink()
    except FileNotFoundError:
        pass


def _retry_windows_removal(remove: Callable[[], None]) -> None:
    for attempt in range(4):
        try:
            remove()
            return
        except OSError as exc:
            if attempt == 3 or getattr(exc, "winerror", None) not in {5, 32, 33, 145}:
                raise
            time.sleep(0.2 * (attempt + 1))


def _remove_readonly_file(func, path: str, exc_info) -> None:
    error = exc_info[1]
    if func is not os.unlink or getattr(error, "winerror", None) != 5:
        raise error
    info = os.lstat(path)
    attributes = info.st_file_attributes
    if (
        not stat.S_ISREG(info.st_mode)
        or attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
        or not attributes & stat.FILE_ATTRIBUTE_READONLY
    ):
        raise error
    os.chmod(path, stat.S_IWRITE)
    os.unlink(path)


def _remove_directory(worktree: Path, links: list[Path]) -> None:
    try:
        info = worktree.lstat()
    except FileNotFoundError:
        return
    if stat.S_ISLNK(info.st_mode) or (
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    ):
        raise OSError(f"checkout root was replaced by a link: {worktree}")
    for link in reversed(links):
        _unlink_directory(link)
    # Python 3.11 rmtree removes nested junctions without traversing them.
    shutil.rmtree(worktree, onerror=_remove_readonly_file)


def _cleanup(source: Path, worktree: Path, links: list[Path], registered: bool) -> None:
    _retry_windows_removal(lambda: _remove_directory(worktree, links))
    if os.path.lexists(worktree):
        raise OSError(f"checkout directory still exists: {worktree}")
    if registered:
        # Remove Git metadata only after the owned directory is gone.
        _git(source, "worktree", "remove", "--", str(worktree))


def _error(exc: OSError | subprocess.CalledProcessError) -> str:
    if isinstance(exc, subprocess.CalledProcessError):
        return (exc.stderr or "").strip() or str(exc)
    return str(exc)


def command(rev: str, names: list[str], argv: list[str]) -> int:
    started = time.monotonic()
    try:
        source = Path(_git(Path.cwd(), "rev-parse", "--show-toplevel").stdout.strip()).resolve()
        commit = _git(
            source, "rev-parse", "--verify", "--end-of-options", f"{rev}^{{commit}}"
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError) as exc:
        print(f"hx fresh-check: {_error(exc)}", file=sys.stderr)
        return 1
    links: list[Path] = []
    worktree = None
    registered = False
    exit_code = 1
    try:
        targets = {name: source / name for name in names}
        for target in targets.values():
            if not target.is_dir():
                raise NotADirectoryError(f"link source is not a directory: {target}")
        worktree = _reserve_worktree(source)
        _git(source, "worktree", "add", "--detach", str(worktree), commit)
        registered = True
        for name, target in targets.items():
            link = worktree / name
            _link_directory(link, target.resolve())
            links.append(link)
        if os.name == "nt":
            executable = Path(argv[0])
            if executable.name != argv[0]:
                argv = [str(worktree / executable), *argv[1:]]
            else:
                argv = [shutil.which(argv[0]) or argv[0], *argv[1:]]
        exit_code = subprocess.run(argv, cwd=worktree, env=_checkout_env()).returncode
    except KeyboardInterrupt:
        exit_code = 130
    except (OSError, subprocess.CalledProcessError) as exc:
        print(f"hx fresh-check: {_error(exc)}", file=sys.stderr)
    finally:
        if worktree is not None:
            try:
                # Git can leave an attached checkout if its post-checkout hook fails.
                _cleanup(source, worktree, links, registered or (worktree / ".git").is_file())
            except (OSError, subprocess.CalledProcessError) as exc:
                print(f"hx fresh-check: cleanup incomplete for {worktree}: {_error(exc)}", file=sys.stderr)
        print(f"fresh-check {commit} exit {exit_code} in {time.monotonic() - started:.2f}s", flush=True)
    return exit_code
