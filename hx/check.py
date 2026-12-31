
from __future__ import annotations

import argparse
import datetime as dt
import errno
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO, Sequence

from hx import memory_limit, spawn, usage

TAIL_LINES = 40
RECEIPT_VERSION = 2
_RECEIPT_DIR = Path(".hx") / "receipts"
_UNTRACKED_STATE_EXCLUDES = (":(exclude,top,literal).hx",
                             ":(exclude,top,literal).artifacts")
_BRIEFS = ":(top,literal).hx/briefs"


_HEAVY_LOCK_NAME = "hx-check.lock"
_MIN_FREE_MEMORY_GB = 4.0
_HARD_FLOOR_GIB = 1.2
_MEMORY_TIMEOUT_SECONDS = 600.0
_MEMORY_POLL_SECONDS = 15.0
_HEAVY_LOCK_BYTE = 1 << 30


@dataclass(frozen=True)
class WaitStats:
    lock_wait_s: float = 0.0
    memory_wait_s: float = 0.0
    memory_wait_timed_out: bool = False


class CheckError(RuntimeError):
    pass


def _git(cwd: Path, *args: str, env: dict[str, str] | None = None,
         input: str | None = None) -> str:
    try:
        completed = spawn.run(
            ["git", *args], cwd=str(cwd), capture_output=True, text=True,
            encoding="utf-8", errors="replace", check=False, env=env,
            input=input,
        )
    except OSError as exc:
        raise CheckError(f"git is not available: {exc}") from exc
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout).strip()
        raise CheckError(detail or f"git {' '.join(args)} failed")
    return completed.stdout.strip()


def repo_root(cwd: Path | None = None) -> Path:
    start = Path(cwd) if cwd is not None else Path.cwd()
    return Path(_git(start, "rev-parse", "--show-toplevel")).resolve()


def worktree_status(root: Path) -> str:
    return _git(root, "status", "--porcelain", "--untracked-files=no") or _git(
        root, "ls-files", "--others", "--exclude-standard", "--directory",
        "--", ".", *_UNTRACKED_STATE_EXCLUDES,
    ) or _git(root, "ls-files", "--others", "--", _BRIEFS)


def working_tree(root: Path) -> str:
    real_index = Path(_git(root, "rev-parse", "--git-path", "index"))
    if not real_index.is_absolute():
        real_index = root / real_index
    with tempfile.TemporaryDirectory(prefix="hx-check-") as temp_dir:
        temp_index = Path(temp_dir) / "index"
        if real_index.is_file():
            shutil.copyfile(real_index, temp_index)
        env = os.environ.copy()
        env["GIT_INDEX_FILE"] = str(temp_index)
        _git(root, "add", "-u", env=env)
        untracked = _git(root, "ls-files", "--others", "--exclude-standard", "-z",
                         "--", ".", *_UNTRACKED_STATE_EXCLUDES)
        untracked += _git(root, "ls-files", "--others", "-z",
                          "--", _BRIEFS)
        paths = [path for path in untracked.split(chr(0)) if path]
        if paths:
            _git(root, "add", "-f", "--pathspec-from-file=-", "--pathspec-file-nul",
                 env=env, input=chr(0).join(paths))
        return _git(root, "write-tree", env=env)


def resolve_commit(root: Path, ref: str) -> str:
    return _git(root, "rev-parse", "--verify", f"{ref}^{{commit}}")


def commit_tree(root: Path, commit: str) -> str:
    return _git(root, "rev-parse", f"{commit}^{{tree}}")


def _iso(timestamp: float) -> str:
    return dt.datetime.fromtimestamp(timestamp, dt.timezone.utc).isoformat()


def _command_text(command: Sequence[str]) -> str:
    return " ".join(str(part) for part in command)


def _same_command(recorded: str, wanted: str) -> bool:
    return " ".join(recorded.split()) == " ".join(wanted.split())


def _slug(command: Sequence[str]) -> str:
    text = _command_text(command).lower()
    slug = re.sub(r"[^a-z0-9]+", "-", text).strip("-")[:48].strip("-") or "check"
    digest = hashlib.sha256("\0".join(command).encode("utf-8")).hexdigest()[:8]
    return f"{slug}-{digest}"


def receipt_path(root: Path, revision: str, command: Sequence[str]) -> Path:
    return root / _RECEIPT_DIR / f"{revision}-{_slug(command)}.json"


def _write_receipt(root: Path, receipt: dict[str, Any]) -> Path:
    revision = receipt["tree"] if receipt.get("dirty") else receipt["commit"]
    path = receipt_path(root, revision, receipt["command"])
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(f"{path.suffix}.{os.getpid()}.tmp")
    temporary.write_text(
        json.dumps(receipt, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(temporary, path)
    return path


def _receipt(root: Path, cwd: Path, base_commit: str, tree: str,
             dirty: bool, command: Sequence[str], started: float,
             ended: float, exit_code: int, tail: list[str],
             waits: WaitStats) -> dict[str, Any]:
    return {
        "version": RECEIPT_VERSION,
        "repo": str(root),
        "cwd": str(cwd),
        "commit": base_commit,
        "base_commit": base_commit,
        "tree": tree,
        "dirty": dirty,
        "command": [str(part) for part in command],
        "command_text": _command_text(command),
        "started_at": _iso(started),
        "ended_at": _iso(ended),
        "duration_seconds": round(ended - started, 3),
        "exit_code": exit_code,
        "passed": exit_code == 0,
        "output_tail": tail,
        "lock_wait_s": round(waits.lock_wait_s, 3),
        "memory_wait_s": round(waits.memory_wait_s, 3),
        "memory_wait_timed_out": waits.memory_wait_timed_out,
    }


def _write_output(stream: Any, text: str) -> None:
    try:
        stream.write(text)
    except UnicodeEncodeError:
        encoding = stream.encoding
        stream.write(text.encode(encoding, errors="replace").decode(encoding))



def heavy_lock_path() -> Path:
    override = os.environ.get("HX_HEAVY_LOCK_PATH")
    if override:
        return Path(override)
    if os.name != "nt":
        return Path("/tmp") / _HEAVY_LOCK_NAME

    import ctypes

    directory = ctypes.create_unicode_buffer(260)
    if ctypes.windll.shell32.SHGetFolderPathW(None, 0x23, None, 0, directory):
        raise CheckError("could not resolve the Windows common application data folder")
    return Path(directory.value) / "Herdr" / _HEAVY_LOCK_NAME


def _process_started(pid: int) -> int | None:
    if os.name != "nt" or not 0 < pid <= 0xFFFFFFFF:
        return None

    import ctypes
    from ctypes import wintypes

    kernel = ctypes.windll.kernel32
    open_process = kernel.OpenProcess
    open_process.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    open_process.restype = wintypes.HANDLE
    handle = open_process(0x1000, False, pid)
    if not handle:
        return None
    try:
        times = [wintypes.FILETIME() for _ in range(4)]
        if not kernel.GetProcessTimes(wintypes.HANDLE(handle), *(ctypes.byref(t) for t in times)):
            return None
        created = times[0]
        return (created.dwHighDateTime << 32) | created.dwLowDateTime
    finally:
        kernel.CloseHandle(wintypes.HANDLE(handle))


def _read_lock(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    pid = data.get("pid")
    if type(pid) is not int or pid <= 0:
        return None
    if os.name == "nt":
        started = _process_started(pid)
        if started is None or started != data.get("process_started"):
            return None
    return data


def _open_lock_file(path: str, flags: int) -> int:
    return os.open(path, flags | getattr(os, "O_NOFOLLOW", 0), 0o600)


def _try_heavy_lock(handle: BinaryIO) -> bool:
    try:
        if os.name == "nt":
            import msvcrt

            # Keep the locked byte past the diagnostic JSON so status can read it.
            handle.seek(_HEAVY_LOCK_BYTE)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        if exc.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
            return False
        raise
    return True


def lock_holder(path: Path | None = None) -> dict[str, Any] | None:
    """None means unlocked. An empty record means locked with no verified owner."""
    target = Path(path) if path is not None else heavy_lock_path()
    try:
        with open(target, "r+b", buffering=0, opener=_open_lock_file) as handle:
            if not _try_heavy_lock(handle):
                return _read_lock(target) or {}
    except FileNotFoundError:
        pass
    return None


class _HeavyLock:
    def __init__(self, handle: BinaryIO) -> None:
        self._handle = handle

    def release(self) -> None:
        # Closing releases the OS lock. The file stays in place for all waiters.
        self._handle.close()


def acquire_heavy_lock(path: Path | None = None, *, command: Sequence[str] = (),
                       repo: Path | str | None = None, poll: float = 2.0,
                       on_wait: Any = None) -> _HeavyLock:
    target = Path(path) if path is not None else heavy_lock_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    announced = False
    handle = open(target, "a+b", buffering=0, opener=_open_lock_file)
    try:
        while not _try_heavy_lock(handle):
            if not announced and on_wait is not None:
                on_wait(_read_lock(target))
                announced = True
            time.sleep(poll)
        pid = os.getpid()
        payload = json.dumps({
            "pid": pid,
            "process_started": _process_started(pid),
            "command": _command_text(command),
            "repo": str(repo) if repo is not None else str(Path.cwd()),
            "started_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        }).encode("utf-8")
        handle.truncate(0)
        handle.seek(0)
        if handle.write(payload) != len(payload):
            raise OSError("incomplete heavy-run holder record")
        os.fsync(handle.fileno())
        return _HeavyLock(handle)
    except BaseException:
        handle.close()
        raise


def _announce_holder(info: dict[str, Any] | None,
                     label: str = "hx check") -> None:
    if not info:
        print(f"{label}: waiting for the heavy-run lock (holder unreadable)",
              file=sys.stderr)
        return
    print(
        f"{label}: waiting for the heavy-run lock held by "
        f"{info.get('command') or 'unknown command'} in "
        f"{info.get('repo') or 'unknown repo'} "
        f"(pid {info.get('pid')}, started {info.get('started_at') or 'unknown'})",
        file=sys.stderr,
    )


def _min_free_memory_gb() -> float:
    try:
        value = float(usage.load_policy().get("check_min_free_memory_gb"))
    except Exception:
        return _MIN_FREE_MEMORY_GB
    return value if math.isfinite(value) and value >= 0 else _MIN_FREE_MEMORY_GB


def _free_memory_gib(reader: Callable[[], float | None] | None = None) -> float | None:
    try:
        value = usage.free_memory_gb() if reader is None else reader()
        if type(value) in (float, int) and math.isfinite(value) and value >= 0:
            return float(value)
    except Exception:
        # A failed system query is unknown. Its exception can contain private paths.
        pass
    return None


def _memory_problem(free: float | None, required: float, *, kind: str = "minimum") -> str | None:
    if free is None:
        return "free RAM is unknown"
    if free < required:
        return f"only {free} GiB free, below the {required} GiB {kind}"
    return None


def wait_for_memory(*, threshold_gb: float | None = None,
                    timeout: float = _MEMORY_TIMEOUT_SECONDS,
                    poll: float = _MEMORY_POLL_SECONDS,
                    reader: Any = None, now: Any = None, sleep: Any = None,
                    stream: Any = None, label: str = "hx check") -> bool:
    """Wait for the policy target. A timeout still requires a fresh floor check."""
    threshold = _min_free_memory_gb() if threshold_gb is None else threshold_gb
    clock = time.monotonic if now is None else now
    pause = time.sleep if sleep is None else sleep
    err = sys.stderr if stream is None else stream
    minutes = int(round(timeout / 60))
    started = clock()
    announced = False
    while True:
        free = _free_memory_gib(reader)
        reason = _memory_problem(free, threshold, kind="wait target")
        remaining = timeout - (clock() - started)
        if remaining <= 0 and (announced or reason):
            reading = "free RAM unknown" if free is None else f"{free} GiB free"
            print(f"{label}: warning, wait for {threshold} GiB timed out after {minutes} minutes "
                  f"({reading}). Rechecking the {_HARD_FLOOR_GIB} GiB floor", file=err)
            return False
        if not reason:
            if announced:
                print(f"{label}: {free} GiB free after waiting", file=err)
            return True
        if not announced:
            print(f"{label}: {reason}. Waiting up to {minutes} minutes for memory",
                  file=err)
            announced = True
        pause(min(poll, remaining))


def status(lock: Path | None = None) -> int:
    info = lock_holder(lock)
    free = _free_memory_gib()
    target = _min_free_memory_gb()
    problem = _memory_problem(free, _HARD_FLOOR_GIB)
    memory = problem or f"{free} GiB free, {_HARD_FLOOR_GIB} GiB required"
    if info is not None:
        if not info:
            print(f"hx check: busy (holder unreadable), {memory}")
            return 1
        print(
            "hx check: busy, "
            f"{info.get('command') or 'unknown command'} in "
            f"{info.get('repo') or 'unknown repo'} "
            f"(pid {info.get('pid')}, started {info.get('started_at') or 'unknown'}), {memory}"
        )
        return 1
    if problem:
        print(f"hx check: refused, {problem}")
        return 1
    if free is not None and free < target:
        print(f"hx check: lock free. RAM warning, {free} GiB available, "
              f"{target} GiB wait target, {_HARD_FLOOR_GIB} GiB launch floor")
        return 0
    print(f"hx check: free, {memory}")
    return 0


def run_locked(command: Sequence[str], *, cwd: Path | None = None,
               stream: Any = None, lock_path: Path | None = None,
               memory_threshold_gb: float | None = None,
               memory_reader: Any = None, record: bool = True,
               label: str = "hx check", now: Any = None,
               sleep: Any = None) -> int:
    clock = time.monotonic if now is None else now
    start_dir = Path(cwd) if cwd is not None else Path.cwd()
    try:
        root: Path | None = repo_root(start_dir)
    except CheckError:
        root = None
    lock_started = clock()
    held = acquire_heavy_lock(lock_path, command=command, repo=root or start_dir,
                              on_wait=lambda info: _announce_holder(info, label))
    try:
        lock_wait_s = clock() - lock_started
        memory_started = clock()
        threshold = _min_free_memory_gb() if memory_threshold_gb is None else memory_threshold_gb
        timed_out = not wait_for_memory(threshold_gb=threshold, reader=memory_reader,
                                        label=label, now=now, sleep=sleep)
        memory_wait_s = clock() - memory_started
        # Only an expired wait relaxes the target. Neither a timeout nor a
        # lower policy setting can waive the hard floor.
        required = _HARD_FLOOR_GIB if timed_out else max(_HARD_FLOOR_GIB, threshold)

        def admit(*, announce: bool = True) -> float | None:
            free = _free_memory_gib(memory_reader)
            problem = _memory_problem(free, required)
            if problem:
                print(f"{label}: refused, {problem}", file=sys.stderr)
                return None
            if announce:
                print(f"{label}: admitted with {free} GiB free, {required} GiB required", file=sys.stderr)
            return free

        # Refuse before any potentially expensive tree preparation.
        if admit(announce=False) is None:
            return 1
        waits = WaitStats(lock_wait_s, memory_wait_s, memory_wait_timed_out=timed_out)
        return run(command, cwd=cwd, stream=stream, waits=waits, record=record,
                   label=label, recheck_memory=admit)
    finally:
        held.release()


def _execute(command: Sequence[str], *, cwd: Path | None = None,
             stream: Any = None,
             label: str = "hx check") -> tuple[int, list[str]]:
    argv = [str(part) for part in command]
    if not argv:
        print(f"{label}: no command given", file=sys.stderr)
        return 2, []
    start_dir = Path(cwd) if cwd is not None else Path.cwd()
    output = sys.stdout if stream is None else stream
    tail: list[str] = []
    limited = None
    try:
        try:
            limited = memory_limit.start_memory_limited(
                argv, cwd=str(start_dir), stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                errors="replace", bufsize=1, popen=spawn.Popen,
            )
            process = limited.process
        except memory_limit.MemoryLimitError as exc:
            message = f"{label}: refused, {exc}"
            print(message, file=sys.stderr)
            return 126, [message]
        except OSError as exc:
            message = f"{label}: could not run {argv[0]}: {exc}"
            print(message, file=sys.stderr)
            return 127, [message]

        assert process.stdout is not None
        with process.stdout:
            try:
                for line in process.stdout:
                    _write_output(output, line)
                    output.flush()
                    tail.append(line.rstrip("\n"))
                    if len(tail) > TAIL_LINES:
                        tail.pop(0)
                code = process.wait()
                note = memory_limit.memory_pressure_note(limited.job, code, "\n".join(tail))
                if note:
                    print(f"{label}: {note}", file=sys.stderr)
                    tail.append(note)
                return code, tail
            except BaseException:
                # Keep consuming the pipe until the real child finishes. Closing it
                # early can break the child, and unread output can block its exit.
                while True:
                    try:
                        for _ in process.stdout:
                            pass
                        break
                    except KeyboardInterrupt:
                        continue
                    except OSError:
                        break
                while True:
                    try:
                        process.wait()
                        break
                    except KeyboardInterrupt:
                        continue
                raise
    finally:
        if limited is not None:
            limited.close()


def run(command: Sequence[str], *, cwd: Path | None = None,
        stream: Any = None, waits: WaitStats | None = None,
        record: bool = True, label: str = "hx check",
        recheck_memory: Callable[[], float | None] | None = None) -> int:
    argv = [str(part) for part in command]
    if not argv:
        return _execute(command, cwd=cwd, stream=stream, label=label)[0]
    waits = WaitStats() if waits is None else waits
    start_dir = Path(cwd) if cwd is not None else Path.cwd()
    output = sys.stdout if stream is None else stream
    if record:
        try:
            root = repo_root(start_dir)
            commit = _git(root, "rev-parse", "HEAD")
            head_tree = commit_tree(root, commit)
            tree = working_tree(root) if worktree_status(root) else head_tree
            dirty = tree != head_tree
        except CheckError as exc:
            print(f"{label}: {exc}", file=sys.stderr)
            return 1

    # Snapshotting and executable lookup can take time. Both entry points
    # recheck under the same lock here. Keep the original argv for receipts.
    launch = [shutil.which(argv[0]) or argv[0], *argv[1:]]
    free = recheck_memory() if recheck_memory is not None else None
    if recheck_memory is not None and free is None:
        return 1
    started = time.time()
    exit_code, tail = _execute(launch, cwd=cwd, stream=stream, label=label)
    if not record:
        return exit_code
    ended = time.time()
    receipt = _receipt(
        root, start_dir, commit, tree, dirty, argv, started, ended, exit_code,
        tail, waits)
    if free is not None:
        receipt.update(free_memory_gib=free, memory_disposition="admitted")
    path = _write_receipt(root, receipt)
    _write_output(output, f"{label}: receipt {path}\n")
    return exit_code


def _load_receipts(root: Path) -> list[dict[str, Any]]:
    directory = root / _RECEIPT_DIR
    receipts: list[dict[str, Any]] = []
    if not directory.is_dir():
        return receipts
    for path in sorted(directory.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict):
            receipts.append(data)
    return receipts


def _recorded_command(receipt: dict[str, Any]) -> str:
    text = receipt.get("command_text")
    if isinstance(text, str):
        return text
    command = receipt.get("command")
    return _command_text(command) if isinstance(command, list) else ""


def verify(commit_ref: str, command: str | None = None, *,
           cwd: Path | None = None) -> int:
    start_dir = Path(cwd) if cwd is not None else Path.cwd()
    try:
        root = repo_root(start_dir)
        commit = resolve_commit(root, commit_ref)
        tree = commit_tree(root, commit)
    except CheckError as exc:
        print(f"hx check: {exc}", file=sys.stderr)
        return 1

    wanted = command.strip() if command else None
    receipts = _load_receipts(root)
    matches = [
        receipt for receipt in receipts
        if receipt.get("tree") == tree
        and (wanted is None
             or _same_command(_recorded_command(receipt), wanted))
    ]

    passing = [receipt for receipt in matches if receipt.get("exit_code") == 0]
    if passing:
        chosen = max(passing, key=lambda receipt: str(receipt.get("ended_at") or ""))
        print(json.dumps(chosen, indent=2, sort_keys=True))
        return 0

    what = f"commit {commit[:12]}"
    if wanted is not None:
        what += f" and command {wanted}"
    if matches:
        chosen = max(matches, key=lambda receipt: str(receipt.get("ended_at") or ""))
        print(json.dumps(chosen, indent=2, sort_keys=True))
        print(f"hx check: no passing receipt for {what}; "
              f"latest exit code {chosen.get('exit_code')}", file=sys.stderr)
        return 1

    same_command = [
        receipt for receipt in receipts
        if wanted is None or _same_command(_recorded_command(receipt), wanted)
    ]
    if same_command:
        chosen = max(same_command, key=lambda receipt: str(receipt.get("ended_at") or ""))
        print(json.dumps(chosen, indent=2, sort_keys=True))
        print(f"hx check: trees differ for {what}: "
              f"commit tree {tree[:12]}, receipt tree "
              f"{str(chosen.get('tree') or '')[:12]}", file=sys.stderr)
    else:
        print(f"hx check: no receipt for {what}", file=sys.stderr)
    return 1


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] == "verify":
        parser = argparse.ArgumentParser(
            prog="hx check verify",
            description="Exit 0 only when a passing receipt exists for the exact tree and command.")
        parser.add_argument(
            "commit", help="Commit or HEAD whose tree the receipt must match.")
        parser.add_argument("--command", help="Exact command text recorded in the receipt.")
        parsed = parser.parse_args(args[1:])
        return verify(parsed.commit, parsed.command)
    if args and args[0] == "--status":
        return status()
    if args and args[0] == "--":
        command = args[1:]
        if not command:
            print("hx check: no command after --", file=sys.stderr)
            return 2
        return run_locked(command)
    print("usage: hx check -- <command ...>\n"
          "       hx check --status\n"
          "       hx check verify <commit-or-HEAD> [--command <command>]",
          file=sys.stderr)
    return 2


def heavy_main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] == "--status":
        return status()
    if args and args[0] == "--":
        command = args[1:]
        if not command:
            print("hx heavy: no command after --", file=sys.stderr)
            return 2
        return run_locked(command, record=False, label="hx heavy")
    print("usage: hx heavy -- <command ...>\n"
          "       hx heavy --status",
          file=sys.stderr)
    return 2
