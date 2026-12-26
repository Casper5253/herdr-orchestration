"""Windows only. Run the trusted copy under Python -I -S -B.

    own_scratch.py new Q-1234
    own_scratch.py clean Q-1234 <receipt>

Only new allocates names. Neither command accepts a path or runs a payload.
"""
import ctypes as c
from ctypes import wintypes as w
from contextlib import ExitStack
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import time

REPO = Path("C:/Users/caspe/Documents/Projects/herdr-orchestration")
POOL = Path(".artifacts/own-scratch")
MARKER = ".own-scratch"
HC = r"C:\Users\caspe\AppData\Local\Programs\herdr-core\hc.exe"
GIT = r"C:\Program Files\Git\cmd\git.exe"


class Refused(Exception):
    pass


def require(ok, why):
    if not ok:
        raise Refused(why)


def run(*args):
    # No inherited Git redirection, optional index writes or command lookup in cwd.
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    return subprocess.run(args, cwd=Path(args[0]).parent, env=env, timeout=8,
                          capture_output=True, check=True).stdout


def untracked():
    # Check the whole reserved namespace, including case aliases and staged additions.
    paths = run(GIT, "--no-optional-locks", "-c", "core.fsmonitor=false",
                "-C", str(REPO), "ls-files", "-z", "--cached", "--",
                ":(icase,literal)" + POOL.as_posix())
    require(not paths, "tracked scratch namespace")


class Process(c.Structure):
    _fields_ = [("size", w.DWORD), ("usage", w.DWORD), ("pid", w.DWORD),
                ("heap", c.c_size_t), ("module", w.DWORD), ("threads", w.DWORD),
                ("parent", w.DWORD), ("priority", w.LONG), ("flags", w.DWORD),
                ("image", w.WCHAR * 260)]


class Info(c.Structure):
    _pack_ = 4
    _fields_ = [("attr", w.DWORD), ("created", c.c_ulonglong), ("read", c.c_ulonglong),
                ("write", c.c_ulonglong), ("volume", w.DWORD), ("size_hi", w.DWORD),
                ("size_lo", w.DWORD), ("links", w.DWORD), ("hi", w.DWORD), ("lo", w.DWORD)]

    def identity(self):
        return [self.volume, self.hi, self.lo, self.created]


def api(name, result, *args):
    fn = getattr(c.WinDLL("kernel32", use_last_error=True), name)
    fn.argtypes, fn.restype = args, result
    return fn


handle, dword, ptr = w.HANDLE, w.DWORD, c.c_void_p
snapshot = api("CreateToolhelp32Snapshot", handle, dword, dword)
first = api("Process32FirstW", w.BOOL, handle, ptr)
following = api("Process32NextW", w.BOOL, handle, ptr)
close = api("CloseHandle", w.BOOL, handle)
create = api("CreateFileW", handle, w.LPCWSTR, dword, dword, ptr, dword, dword, handle)
info = api("GetFileInformationByHandle", w.BOOL, handle, ptr)
name_of = api("GetFinalPathNameByHandleW", dword, handle, w.LPWSTR, dword, dword)
attributes = api("GetFileAttributesW", dword, w.LPCWSTR)
dispose = api("SetFileInformationByHandle", w.BOOL, handle, dword, ptr, dword)
INVALID = handle(-1).value
DELETE, ATTR, READ, WRITE = 0x10000, 0x80, 0x80000000, 0x40000000
BACKUP_SEMANTICS, OPEN_REPARSE_POINT = 0x02000000, 0x00200000
DIRECTORY, REPARSE, READONLY = 16, 1024, 1


def seat():
    terminal = os.environ.get("HC_TERMINAL_ID", "")
    require(re.fullmatch(r"t[a-z0-9]+", terminal), "missing Herdr terminal")
    data = json.loads(run(HC, "get", terminal, "--json"))
    labels = data.get("labels") or {}
    require(data.get("address") == terminal and data.get("state") == "live"
            and labels.get("team") == "dev" and labels.get("role")
            and data.get("created_ms") and data.get("pid"), "unverified terminal")
    # Same ancestry test as hx.host. Refuse even a real ID inherited from a peer.
    snap = snapshot(2, 0)
    require(snap != INVALID, "process table unavailable")
    try:
        p = Process(size=c.sizeof(Process))
        parents = {}
        more = first(snap, c.byref(p))
        while more:
            parents[p.pid] = p.parent
            more = following(snap, c.byref(p))
    finally:
        close(snap)
    pid = os.getpid()
    while pid in parents:
        if pid == data["pid"]:
            return f"{terminal}/{data['created_ms']}/dev-{labels['role']}"
        pid = parents.pop(pid)
    raise Refused("terminal is not an ancestor")


@dataclass
class Entry:
    path: Path
    fd: int
    meta: Info

    def close(self):
        if self.fd:
            close(self.fd)
            self.fd = 0

    def remove(self):
        # FileDispositionInfo acts on the exact object checked, without a path lookup.
        flag = w.BOOL(True)
        if not dispose(self.fd, 4, c.byref(flag), c.sizeof(flag)):
            raise c.WinError(c.get_last_error())
        self.close()


def pin(stack, path, access, share, *, fresh=False):
    require(len(str(path)) < 260, "path too long")
    fd = create(str(path), access | ATTR, share, None, 1 if fresh else 3,
                BACKUP_SEMANTICS | OPEN_REPARSE_POINT, None)
    if fd == INVALID:
        raise c.WinError(c.get_last_error())
    entry = Entry(path, fd, Info())
    stack.callback(entry.close)
    if not info(fd, c.byref(entry.meta)):
        raise c.WinError(c.get_last_error())
    require(not entry.meta.attr & REPARSE, "link or junction")
    require(entry.meta.links == 1, "multiple hard links")
    buf = c.create_unicode_buffer(512)
    n = name_of(fd, buf, len(buf), 0)
    require(0 < n < len(buf) and buf.value == "\\\\?\\" + str(path), "noncanonical name")
    return entry


def anchor(stack, issuing):
    pool = REPO / POOL
    for part in (*reversed(pool.parents), pool):
        if issuing and part.is_relative_to(REPO) and part != REPO:
            try:
                part.mkdir()
            except FileExistsError:
                pass
        folder = pin(stack, part, 0, 1)
        require(folder.meta.attr & DIRECTORY, "invalid parent")
        if part.is_relative_to(REPO) and part != REPO:
            # Even a .git file can name a different worktree.
            require(attributes(str(part / ".git")) == 0xffffffff and c.get_last_error() == 2,
                    "nested or inaccessible repository")
    return folder.meta.identity()


def inspect_tree(stack, root, marker):
    order = [root, marker]
    todo = [root]
    while todo:
        item = todo.pop()
        require(item.meta.created >= root.meta.created, "predates allocation")
        require(not item.meta.attr & READONLY, "read-only entry")
        if item.meta.attr & DIRECTORY:
            with os.scandir(item.path) as children:
                for child in children:
                    name = child.name
                    if name.casefold() == MARKER:
                        require(item is root and name == MARKER, "nested allocation")
                        continue
                    require(name.casefold() != ".git" and name == name.rstrip(" .")
                            and not Path(name).is_reserved()
                            and not re.search(r'[~:*?"<>|\\/\x00-\x1f]', name), "unsafe name")
                    # File handles are exclusive. Allow listing directories while pinned.
                    directory = child.is_dir(follow_symlinks=False)
                    sub = pin(stack, item.path / name, DELETE, 1 if directory else 0)
                    require(directory == bool(sub.meta.attr & DIRECTORY), "entry changed type")
                    order.append(sub)
                    todo.append(sub)
    return order


def journal(stack, path, fresh):
    import msvcrt
    entry = pin(stack, path, READ | WRITE, 0, fresh=fresh)
    require(not entry.meta.attr & DIRECTORY and entry.meta.size_hi == 0
            and entry.meta.size_lo <= 4096, "invalid audit record")
    fd = msvcrt.open_osfhandle(entry.fd, os.O_RDWR | os.O_BINARY)
    entry.fd = 0  # ownership transferred to the CRT
    return stack.enter_context(os.fdopen(fd, "r+b", buffering=0))


def record(log, row):
    line = (json.dumps(row, separators=(",", ":")) + "\n").encode()
    require(log.write(line) == len(line), "short log write")
    os.fsync(log.fileno())


def execute(args):
    match args:
        case ["new", task]:
            issuing, receipt = True, secrets.token_hex(16)
        case ["clean", task, receipt]:
            require(re.fullmatch("[0-9a-f]{32}", receipt), "invalid receipt")
            issuing = False
        case _:
            raise Refused("expected new Q-N or clean Q-N RECEIPT")
    require(re.fullmatch(r"Q-[1-9][0-9]{0,8}", task), "invalid task")
    owner = seat()
    # The receipt never names the folder and is never written to the audit file.
    key = hashlib.sha256(f"{owner}\n{task}\n{receipt}".encode()).hexdigest()[:32]
    root = REPO / POOL / ("r-" + key)
    with ExitStack() as stack:
        parent = anchor(stack, issuing)
        if issuing:
            untracked()
        log = journal(stack, root.with_suffix(".jsonl"), issuing)
        if issuing:
            root.mkdir()
        top = pin(stack, root, DELETE, 1)
        require(top.meta.attr & DIRECTORY, "invalid root")
        marker = pin(stack, root / MARKER, DELETE, 0, fresh=issuing)
        require(not marker.meta.attr & (DIRECTORY | READONLY)
                and marker.meta.size_hi == marker.meta.size_lo == 0, "invalid marker")
        # Windows FILETIME measures 100 ns intervals since 1601.
        batch = dict(owner=owner, task=task, root=root.name, parent=parent,
                     identity=top.meta.identity(), marker=marker.meta.identity(),
                     issued_ns=(top.meta.created - 116444736000000000) * 100)
        if issuing:
            record(log, batch)
            return dict(path=str(root), receipt=receipt)

        issued = json.loads(log.readline())
        require(issued == batch and not log.read(1), "changed or used allocation")
        entries = inspect_tree(stack, top, marker)
        untracked()
        files = [e for e in entries if not e.meta.attr & DIRECTORY]
        totals = dict(files=len(files), directories=len(entries)-len(files),
                      bytes=sum((e.meta.size_hi << 32) + e.meta.size_lo for e in files))
        record(log, dict(started_ns=time.time_ns(), **totals))
        removed = 0
        try:
            for entry in reversed(entries):
                entry.remove()
                removed += 1
        finally:
            record(log, dict(finished_ns=time.time_ns(), removed=removed, complete=removed == len(entries)))
        return dict(root=root.name, removed=removed, **totals)


def main(args):
    try:
        require(sys.flags.isolated and sys.flags.no_site and sys.flags.dont_write_bytecode,
                "run with -I -S -B")
        print(json.dumps(execute(args)))
        return 0
    except (Refused, OSError, ValueError, subprocess.SubprocessError) as error:
        # Never echo supplied arguments, environment, paths or child process output.
        reason = str(error) if isinstance(error, Refused) else type(error).__name__
        if isinstance(error, PermissionError):
            reason = "busy or inaccessible entry"
        elif isinstance(error, FileNotFoundError):
            reason = "allocation or required resource unavailable"
        print(f"refused: {reason}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
