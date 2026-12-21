"""Read-only fallback when a Codex lead cannot receive a terminal handoff.

Windows uses a verified lstat/open/fstat identity scanner because Python does
not expose directory-fd traversal there.  It rejects links and reparse points
before opening and refuses mismatched opened-file identity.  Before any payload
read, the open handle itself is resolved with GetFinalPathNameByHandleW and
compared with the exact authorized canonical parent and filename after
explicit extended-DOS/UNC normalization.  This closes the redirect-and-restore
parent race for volumes that return a stable drive or UNC final path.  Device
namespaces, volume-GUID-only paths, relative or dotted handle paths, missing
reparse metadata, and zero/unavailable file indices fail closed through
UnsupportedLeadInboxPlatform or a skipped mismatched entry rather than an
unverified read.  Subst-volume aliases and multiply hardlinked files may be
conservatively skipped when Windows cannot return the opened spelling.
POSIX-capable hosts keep descriptor-anchored no-follow traversal."""
import argparse
import errno
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
import sys
import time

_TASK_RE = re.compile(r"Q-[0-9]+")
_RECEIPT_NAME_RE = re.compile(r"[a-f0-9]{32}\.json")
_ROLES = ("sol1", "sol2", "astra-deep")
_TARGETS = ("dev-lead", "dev-astra")
_STATES = ("pending", "uncertain", "failed", "queued-busy")
_DIR_FLAGS = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
_FILE_FLAGS = (os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
               | getattr(os, "O_NONBLOCK", 0))
_PORTABLE_FILE_FLAGS = (os.O_RDONLY | getattr(os, "O_BINARY", 0)
                          | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))


class UnsupportedLeadInboxPlatform(RuntimeError):
    """The platform cannot provide the metadata needed for safe pickup."""


class _RaceMismatch(Exception):
    """Opened-file identity differed from the verified path identity."""


class _OpenedPathMismatch(Exception):
    """The opened handle resolved outside the authorized exact path."""


def _descriptor_scanner_supported():
    return (os.open in getattr(os, "supports_dir_fd", set())
            and os.listdir in getattr(os, "supports_fd", set())
            and hasattr(os, "O_DIRECTORY")
            and hasattr(os, "O_NOFOLLOW")
            and hasattr(os, "O_NONBLOCK"))


def _validate_tasks(tasks):
    if isinstance(tasks, (str, bytes)):
        raise ValueError("task IDs must be a sequence of Q-numbers")
    try:
        values = tuple(tasks)
    except TypeError as exc:
        raise ValueError("task IDs must be a sequence of Q-numbers") from exc
    for task in values:
        if not isinstance(task, str) or not _TASK_RE.fullmatch(task):
            raise ValueError("task IDs must be Q-numbers")
    return values


def _canonical_root(root):
    try:
        resolved = Path(root).resolve(strict=True)
    except (TypeError, OSError, RuntimeError) as exc:
        raise ValueError("root must resolve to a canonical directory") from exc
    if not resolved.is_dir():
        raise ValueError("root must resolve to a canonical directory")
    return resolved


def _validate_since(since):
    if isinstance(since, bool) or not isinstance(since, (int, float)) or not math.isfinite(since):
        raise ValueError("lookback boundary must be a finite timestamp")
    return float(since)


def _validate_hours(hours):
    if isinstance(hours, bool) or not isinstance(hours, int) or hours < 1:
        raise ValueError("lookback must be a positive integer number of hours")
    return hours


class _IneligibleFile(Exception):
    """Path exists but is not an approved regular file object."""


def _open_dir_at(dirfd, parts):
    fd = os.dup(dirfd)
    try:
        for part in parts:
            next_fd = os.open(part, _DIR_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = next_fd
        return fd
    except OSError as exc:
        os.close(fd)
        if exc.errno == errno.ELOOP:
            raise _IneligibleFile() from exc
        raise
    except Exception:
        os.close(fd)
        raise


def _open_root_secure(root):
    anchor_fd = os.open(root.anchor, _DIR_FLAGS)
    try:
        return _open_dir_at(anchor_fd, root.parts[1:])
    finally:
        os.close(anchor_fd)


def _read_regular_at(dirfd, name, *, since=None):
    try:
        fd = os.open(name, _FILE_FLAGS, dir_fd=dirfd)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise _IneligibleFile() from exc
        raise
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise _IneligibleFile()
        data = None
        if since is None or info.st_mtime >= since:
            with os.fdopen(fd, "rb", closefd=False) as stream:
                data = stream.read()
        return data, info
    finally:
        os.close(fd)


def _read_regular_path(rootfd, parts):
    dirfd = _open_dir_at(rootfd, parts[:-1])
    try:
        return _read_regular_at(dirfd, parts[-1])
    finally:
        os.close(dirfd)


def _resolve_open_file_path(fd):
    """Resolve the exact path of an open Windows handle, or None off Windows."""
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes
        import msvcrt
    except ImportError as exc:
        raise UnsupportedLeadInboxPlatform("Windows handle identity is unavailable") from exc

    try:
        os_handle = msvcrt.get_osfhandle(fd)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        final_path = kernel32.GetFinalPathNameByHandleW
    except (AttributeError, OSError) as exc:
        raise UnsupportedLeadInboxPlatform("Windows handle identity is unavailable") from exc

    final_path.argtypes = [wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD]
    final_path.restype = wintypes.DWORD
    size = 1024
    while size <= 1024 * 1024:
        buffer = ctypes.create_unicode_buffer(size)
        needed = final_path(os_handle, buffer, size, 0)
        if needed == 0:
            raise UnsupportedLeadInboxPlatform("Windows handle identity lookup failed")
        if needed < size:
            return buffer.value
        size = needed + 1
    raise UnsupportedLeadInboxPlatform("Windows handle identity is too long")


def _normalized_handle_identity(value):
    """Return an unambiguous comparable absolute path identity.

    Windows drive and UNC forms are compared case-insensitively after removing
    only the standard extended-length prefix.  Device namespaces, volume GUIDs,
    relative paths and dot components are rejected as uncertain identities.
    POSIX-shaped paths are normalized syntactically for the Linux capability
    injection tests; production Windows identity never depends on sys.platform.
    """
    text = str(value)
    if not text or "\x00" in text:
        raise ValueError("empty handle path")
    unified = text.replace("/", "\\")
    if unified.startswith("\\\\.\\"):
        raise ValueError("unsupported device namespace")
    if unified.startswith("\\\\?\\UNC\\"):
        unified = "\\\\" + unified[8:]
    elif unified.startswith("\\\\?\\"):
        unified = unified[4:]

    if unified.startswith("\\\\"):
        pieces = unified[2:].split("\\")
        pieces = [piece for piece in pieces if piece]
        if len(pieces) < 3:
            raise ValueError("incomplete UNC handle path")
        server, share, tail = pieces[0], pieces[1], pieces[2:]
        root = "\\\\" + server.lower() + "\\" + share.lower() + "\\"
    elif len(unified) >= 3 and unified[1:3] == ":\\" and unified[0].isalpha():
        pieces = unified[3:].split("\\")
        tail = [piece for piece in pieces if piece]
        root = unified[:3].lower()
    elif text.startswith("/"):
        normalized = os.path.normpath(text)
        if normalized.startswith("/../") or normalized == "/..":
            raise ValueError("uncertain POSIX handle path")
        return normalized
    else:
        raise ValueError("relative or ambiguous handle path")

    if any(piece in ("", ".", "..") for piece in tail):
        raise ValueError("uncertain handle path component")
    return root + "\\".join(piece.lower() for piece in tail)


def _opened_handle_matches_expected(fd, path):
    try:
        resolved = _resolve_open_file_path(fd)
    except UnsupportedLeadInboxPlatform:
        raise
    except (OSError, RuntimeError) as exc:
        raise UnsupportedLeadInboxPlatform("Windows handle identity lookup failed") from exc
    if resolved is None:
        if os.name == "nt":
            raise UnsupportedLeadInboxPlatform("Windows handle identity is unavailable")
        return True
    try:
        expected = _normalized_handle_identity(path)
        actual = _normalized_handle_identity(resolved)
    except (OSError, TypeError, ValueError) as exc:
        raise _OpenedPathMismatch() from exc
    return actual == expected


def _require_portable_metadata(info):
    if sys.platform == "win32" and not hasattr(info, "st_file_attributes"):
        raise UnsupportedLeadInboxPlatform("Windows reparse metadata is unavailable")


def _is_reparse_or_link(info):
    mode = getattr(info, "st_mode", 0)
    if stat.S_ISLNK(mode):
        return True
    attributes = getattr(info, "st_file_attributes", 0) or 0
    if attributes & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0):
        return True
    return bool(getattr(info, "st_reparse_tag", 0))


def _portable_lstat(path):
    try:
        info = os.lstat(path)
    except RuntimeError as exc:
        raise _IneligibleFile() from exc
    _require_portable_metadata(info)
    if _is_reparse_or_link(info):
        raise _IneligibleFile()
    return info


def _require_exact_entry(directory, name):
    if name not in os.listdir(directory):
        raise FileNotFoundError()


def _verify_portable_dir(root, parts):
    identities = list(_verify_portable_root(root))
    current = Path(root)
    for part in parts:
        _require_exact_entry(current, part)
        current = current / part
        info = _portable_lstat(current)
        if not stat.S_ISDIR(info.st_mode):
            raise NotADirectoryError()
        identities.append(info)
    return current, tuple(identities)


def _verify_portable_root(root):
    identities = []
    current = Path(root.anchor)
    for part in root.parts[1:]:
        _require_exact_entry(current, part)
        current = current / part
        info = _portable_lstat(current)
        if not stat.S_ISDIR(info.st_mode):
            raise NotADirectoryError()
        identities.append(info)
    return tuple(identities)


def _same_file_identity(first, second):
    try:
        if not os.path.samestat(first, second):
            return False
    except (AttributeError, OSError, TypeError, ValueError):
        return False
    first_ino = getattr(first, "st_ino", 0)
    second_ino = getattr(second, "st_ino", 0)
    if first_ino or second_ino:
        return first_ino == second_ino
    if sys.platform == "win32":
        raise UnsupportedLeadInboxPlatform("Windows file indices are unavailable")
    compare = ("st_mode", "st_size", "st_mtime_ns", "st_mtime")
    return all(getattr(first, name, None) == getattr(second, name, None) for name in compare)


def _same_directory_chain(first, second):
    return (len(first) == len(second)
            and all(_same_file_identity(before, after) for before, after in zip(first, second)))


def _read_portable_file(root, parts, *, since=None):
    directory, directory_chain = _verify_portable_dir(root, parts[:-1])
    path = directory / parts[-1]
    _require_exact_entry(directory, parts[-1])
    before = _portable_lstat(path)
    if not stat.S_ISREG(before.st_mode):
        raise _IneligibleFile()
    fd = os.open(path, _PORTABLE_FILE_FLAGS)
    try:
        opened = os.fstat(fd)
        if _is_reparse_or_link(opened) or not stat.S_ISREG(opened.st_mode):
            raise _IneligibleFile()
        after = _portable_lstat(path)
        try:
            _after_directory, after_chain = _verify_portable_dir(root, parts[:-1])
        except (FileNotFoundError, NotADirectoryError, OSError, _IneligibleFile) as exc:
            raise _RaceMismatch() from exc
        if not (_same_file_identity(before, after)
                and _same_file_identity(before, opened)
                and _same_directory_chain(directory_chain, after_chain)):
            raise _RaceMismatch()
        try:
            if not _opened_handle_matches_expected(fd, path):
                raise _OpenedPathMismatch()
        except _OpenedPathMismatch as exc:
            raise _RaceMismatch() from exc
        data = None
        if since is None or opened.st_mtime >= since:
            with os.fdopen(fd, "rb", closefd=False) as stream:
                data = stream.read()
        return data, opened
    finally:
        os.close(fd)


def _scan_portable(root, tasks, since):
    result = _Scan()
    for task in tasks:
        for name in ("REPORT.md", "PROGRESS.md"):
            relative = f".artifacts/{task}/{name}"
            try:
                data, _info = _read_portable_file(root, (".artifacts", task, name))
            except (FileNotFoundError, NotADirectoryError, _IneligibleFile):
                continue
            except (OSError, _RaceMismatch):
                result.transient.add(relative)
                continue
            result.rows[relative] = hashlib.sha256(data).hexdigest()

    for role in _ROLES:
        folder_relative = f".hx/outbox/dev__{role}"
        try:
            folder, _folder_chain = _verify_portable_dir(root, (".hx", "outbox", "dev__" + role))
        except (FileNotFoundError, NotADirectoryError, _IneligibleFile):
            continue
        except OSError:
            result.opaque_dirs.add(folder_relative)
            continue
        try:
            names = sorted(os.listdir(folder))
        except OSError:
            result.opaque_dirs.add(folder_relative)
            continue
        for name in names:
            if not _RECEIPT_NAME_RE.fullmatch(name):
                continue
            key = name[:-5]
            relative = f"{folder_relative}/{name}"
            try:
                data, info = _read_portable_file(
                    root, (".hx", "outbox", "dev__" + role, name), since=since)
            except (FileNotFoundError, NotADirectoryError, _IneligibleFile):
                continue
            except (OSError, _RaceMismatch):
                result.transient.add(relative)
                continue
            if data is None:
                continue
            try:
                state = _accepted_receipt(_strict_json(data), key, role)
            except (OSError, ValueError, UnicodeError, RecursionError):
                result.transient.add(relative)
                continue
            if state is not None:
                result.rows[relative] = state
    return result


def _strict_json(data):
    text = data.decode("utf-8-sig")

    def object_without_duplicates(pairs):
        result = {}
        for key, value in pairs:
            if not isinstance(key, str) or key in result:
                raise ValueError("duplicate object key")
            result[key] = value
        return result

    def reject_constant(_value):
        raise ValueError("nonstandard JSON constant")

    return json.loads(text, object_pairs_hook=object_without_duplicates,
                      parse_constant=reject_constant)


def _accepted_receipt(data, key, role):
    if not isinstance(data, dict):
        return None
    if data.get("sender") != "dev-" + role or data.get("target") not in _TARGETS:
        return None
    if "sender_key" in data and data.get("sender_key") != "dev__" + role:
        return None
    if data.get("id") != key:
        return None
    state = data.get("state")
    return state if state in _STATES else None


class _Scan:
    def __init__(self):
        self.rows = {}
        self.transient = set()
        self.opaque_dirs = set()


def _scan(rootfd, tasks, since):
    result = _Scan()
    for task in tasks:
        for name in ("REPORT.md", "PROGRESS.md"):
            relative = f".artifacts/{task}/{name}"
            try:
                data, _info = _read_regular_path(rootfd, (".artifacts", task, name))
            except (FileNotFoundError, NotADirectoryError, _IneligibleFile):
                continue
            except OSError:
                result.transient.add(relative)
                continue
            result.rows[relative] = hashlib.sha256(data).hexdigest()

    for role in _ROLES:
        folder_relative = f".hx/outbox/dev__{role}"
        try:
            folderfd = _open_dir_at(rootfd, (".hx", "outbox", "dev__" + role))
        except (FileNotFoundError, NotADirectoryError, _IneligibleFile):
            continue
        except OSError:
            result.opaque_dirs.add(folder_relative)
            continue
        try:
            try:
                names = sorted(os.listdir(folderfd))
            except OSError:
                result.opaque_dirs.add(folder_relative)
                continue
            for name in names:
                if not _RECEIPT_NAME_RE.fullmatch(name):
                    continue
                key = name[:-5]
                relative = f"{folder_relative}/{name}"
                try:
                    data, info = _read_regular_at(folderfd, name, since=since)
                except (FileNotFoundError, _IneligibleFile):
                    continue
                except OSError:
                    result.transient.add(relative)
                    continue
                if data is None:
                    continue
                try:
                    state = _accepted_receipt(_strict_json(data), key, role)
                except (OSError, ValueError, UnicodeError, RecursionError):
                    result.transient.add(relative)
                    continue
                if state is not None:
                    result.rows[relative] = state
        finally:
            os.close(folderfd)
    return result


def snapshot(root, tasks, since):
    """Return permitted report/progress fingerprints and unresolved receipt states."""
    root = _canonical_root(root)
    tasks = _validate_tasks(tasks)
    since = _validate_since(since)
    if not _descriptor_scanner_supported():
        return dict(_scan_portable(root, tasks, since).rows)
    try:
        rootfd = _open_root_secure(root)
    except OSError:
        return {}
    try:
        return dict(_scan(rootfd, tasks, since).rows)
    finally:
        os.close(rootfd)


def _under_directory(path, directory):
    return path == directory or path.startswith(directory + "/")


def _watch_pass(root, tasks, hours, now, previous):
    """One polling pass.

    Dedup keeps the last accepted value only for paths still eligible or whose
    current observation is transient (for example a partly written or
    unreadable replacement).  Actual disappearance, expiry, resolution, or an
    unrelated valid receipt drops the remembered path, so a later reappearance
    is reported as new.  Memory therefore stays tied to currently eligible or
    transiently obscured items for at most the positive lookback window rather than accumulating history.
    """
    hours = _validate_hours(hours)
    if isinstance(now, bool) or not isinstance(now, (int, float)) or not math.isfinite(now):
        raise ValueError("clock value must be a finite timestamp")
    tasks = _validate_tasks(tasks)
    since = float(now) - hours * 3600
    try:
        root = _canonical_root(root)
    except ValueError as exc:
        cause = exc.__cause__
        if isinstance(cause, PermissionError):
            root = None
            scan = _Scan()
            scan.opaque_dirs.update((".artifacts", ".hx/outbox"))
        elif isinstance(cause, (FileNotFoundError, NotADirectoryError, RuntimeError)):
            root = None
            scan = _Scan()
        else:
            raise
    else:
        if not _descriptor_scanner_supported():
            scan = _scan_portable(root, tasks, since)
        else:
            try:
                rootfd = _open_root_secure(root)
            except OSError:
                scan = _Scan()
                scan.opaque_dirs.update((".artifacts", ".hx/outbox"))
            else:
                try:
                    scan = _scan(rootfd, tasks, since)
                finally:
                    os.close(rootfd)

    lines = []
    for path, value in scan.rows.items():
        remembered = previous.get(path)
        remembered_value = remembered[0] if isinstance(remembered, tuple) else remembered
        if remembered_value != value:
            lines.append(f"{value[:12]} {path}")
    for path, value in scan.rows.items():
        previous[path] = (value, float(now))
    for path in list(previous):
        if path in scan.rows:
            continue
        remembered = previous.get(path)
        remembered_at = remembered[1] if isinstance(remembered, tuple) else None
        if (not isinstance(remembered_at, (int, float))
                or float(now) - float(remembered_at) > hours * 3600):
            previous.pop(path, None)
            continue
        if path in scan.transient:
            continue
        if any(_under_directory(path, directory) for directory in scan.opaque_dirs):
            continue
        previous.pop(path, None)
    return lines


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tasks", nargs="+")
    parser.add_argument("--watch", action="store_true")
    parser.add_argument("--hours", type=int, default=12)
    args = parser.parse_args()
    if args.hours < 1 or any(not _TASK_RE.fullmatch(t) for t in args.tasks):
        parser.error("Use Q-number task IDs and a positive lookback")
    root = Path.cwd().resolve()
    if not (root / ".hx").is_dir():
        parser.error("Run from the team checkout containing .hx")
    previous = {}
    while True:
        try:
            lines = _watch_pass(root, args.tasks, args.hours, time.time(), previous)
        except UnsupportedLeadInboxPlatform:
            parser.exit(2, "lead-inbox is unsupported on this platform\n")
        for line in lines:
            print(line, flush=True)
        if not args.watch:
            break
        time.sleep(10)


if __name__ == "__main__":
    main()
