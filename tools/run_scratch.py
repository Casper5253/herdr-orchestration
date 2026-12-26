"""A disposable directory owned by one run, including abrupt producer exit.

The small owner process creates the directory, sends its path, then blocks on
a private pipe. Only the producer has the write end. EOF means it finished or
died. No sweep, PID lookup, inherited clock or discovery of other runs.
"""
from __future__ import annotations

import os
from pathlib import Path
import secrets
import stat
import subprocess
import sys
import tempfile
import time


def _link(info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def _check_path(path: Path) -> None:
    for folder in (*reversed(path.parents), path):
        if _link(folder.lstat()):
            raise ValueError("scratch path crosses a link or junction")


def _parent(path: Path) -> Path:
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("expected an absolute scratch parent")
    for folder in (*reversed(path.parents), path):
        try:
            info = folder.lstat()
        except FileNotFoundError:
            folder.mkdir(exist_ok=True)
            info = folder.lstat()
        if _link(info) or not stat.S_ISDIR(info.st_mode):
            raise ValueError("scratch parent must be an ordinary directory")
    return path


def _remove(path: Path) -> None:
    info = path.lstat()
    if _link(info):
        # Windows junctions are directory entries. Remove only the entry.
        if os.name == "nt" and info.st_file_attributes & stat.FILE_ATTRIBUTE_DIRECTORY:
            path.rmdir()
        else:
            path.unlink()
    elif stat.S_ISDIR(info.st_mode):
        for child in path.iterdir():
            _remove(child)
        path.rmdir()
    else:
        try:
            path.unlink()
        except PermissionError:
            # Git test repos contain read-only objects. Do not chmod a hard link.
            if os.name != "nt" or info.st_nlink != 1 or info.st_mode & stat.S_IWRITE:
                raise
            path.chmod(stat.S_IWRITE)
            path.unlink()


class _Owned:
    def __init__(self, parent: Path):
        self.root = Path(tempfile.mkdtemp(prefix="r-", dir=_parent(parent)))
        self.identity = self.root.lstat()
        self.marker = self.root / ".owner"
        self.key = secrets.token_bytes(32)
        with self.marker.open("xb") as file:
            file.write(self.key)

    def close(self) -> None:
        for attempt in range(10):
            _check_path(self.root)
            mark = self.marker.lstat()
            if (not os.path.samestat(self.identity, self.root.lstat())
                    or _link(mark) or not stat.S_ISREG(mark.st_mode) or mark.st_nlink != 1
                    or mark.st_size != len(self.key) or self.marker.read_bytes() != self.key):
                raise ValueError("scratch ownership changed; retaining directory")
            try:
                for item in self.root.iterdir():
                    if item != self.marker:
                        _remove(item)
            except OSError:
                if attempt == 9:
                    raise
                time.sleep(min(0.05 * 2**attempt, 1))
                continue
            self.marker.unlink()
            self.root.rmdir()
            return


def _hold(parent: Path) -> None:
    owned = _Owned(parent)
    try:
        sys.stdout.buffer.write(os.fsencode(owned.root) + b"\n")
        sys.stdout.buffer.flush()
        sys.stdin.buffer.read()
    finally:
        owned.close()


class RunScratch:
    """Close explicitly on success/failure. Kernel pipe closure covers a kill."""

    def __init__(self, parent: Path):
        self.owner = subprocess.Popen(
            [sys.executable, "-I", "-B", os.path.abspath(__file__), str(parent.absolute())],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        try:
            raw = self.owner.stdout.readline().rstrip(b"\r\n")
            if not raw:
                raise RuntimeError("could not start scratch owner")
            self.root = Path(os.fsdecode(raw))
        except BaseException:
            self.close()
            raise
        finally:
            self.owner.stdout.close()

    def close(self) -> None:
        self.owner.stdin.close()
        if self.owner.wait() != 0:
            raise RuntimeError("scratch owner refused or could not finish cleanup")


if __name__ == "__main__":
    _hold(Path(sys.argv[1]))
