"""Free-memory watcher for command trees running under team seats.

Windows jobs cannot cover every program shape on this laptop: Store Python is
already jobbed and some of its children escape a parent job. This watcher
therefore measures the real process forest. Seat attribution uses the terminal
identity inherited in a process environment when that bond can be read, never
a time guess. Stopping is deliberately off unless HX_MEMORY_WATCH_STOP=1 is set.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass, replace
import json
import os
import re
import subprocess
import sys
import time
from typing import Any, Callable, Iterable

from hx import host, seat_memory, usage

FLOOR_BYTES = 4 * 1024**3
MIN_CULPRIT_BYTES = 256 * 1024**2
STOP_ENV = "HX_MEMORY_WATCH_STOP"
SEAT_UNKNOWN = "seat unknown"
PROCESS_TERMINATE = 0x0001
PROCESS_QUERY_INFORMATION = 0x0400
PROCESS_VM_READ = 0x0010
MAX_ENVIRONMENT_BYTES = 64 * 1024
MAX_ATTRIBUTION_PROBES = 12


@dataclass(frozen=True)
class WatchProcess:
    pid: int
    parent: int
    started_ms: int
    resident_bytes: int
    name: str = ""
    command_line: str = ""


@dataclass(frozen=True)
class CandidateTree:
    seat: str
    root_pid: int
    root_name: str
    command_line: str
    pids: tuple[int, ...]
    resident_bytes: int
    seat_proven: bool = True


class MemoryWatchError(RuntimeError):
    pass


class _SystemUnicodeString(ctypes.Structure):
    _fields_ = [
        ("Length", wintypes.USHORT),
        ("MaximumLength", wintypes.USHORT),
        ("Buffer", ctypes.c_void_p),
    ]


class _SystemProcessInformation(ctypes.Structure):
    _fields_ = [
        ("NextEntryOffset", wintypes.ULONG),
        ("NumberOfThreads", wintypes.ULONG),
        ("WorkingSetPrivateSize", ctypes.c_int64),
        ("HardFaultCount", wintypes.ULONG),
        ("NumberOfThreadsHighWatermark", wintypes.ULONG),
        ("CycleTime", ctypes.c_uint64),
        ("CreateTime", ctypes.c_int64),
        ("UserTime", ctypes.c_int64),
        ("KernelTime", ctypes.c_int64),
        ("ImageName", _SystemUnicodeString),
        ("BasePriority", ctypes.c_long),
        ("UniqueProcessId", ctypes.c_size_t),
        ("InheritedFromUniqueProcessId", ctypes.c_size_t),
        ("HandleCount", wintypes.ULONG),
        ("SessionId", wintypes.ULONG),
        ("UniqueProcessKey", ctypes.c_size_t),
        ("PeakVirtualSize", ctypes.c_size_t),
        ("VirtualSize", ctypes.c_size_t),
        ("PageFaultCount", wintypes.ULONG),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
    ]


SYSTEM_PROCESS_INFORMATION = 5
STATUS_INFO_LENGTH_MISMATCH = 0xC0000004
WINDOWS_EPOCH_TICKS = 116444736000000000


def _parse_cim_date(value: Any) -> int | None:
    if not isinstance(value, str):
        return None
    match = re.search(r"/Date\((\d+)", value)
    return int(match.group(1)) if match else None


def _rows_from_cim(data: Any) -> dict[int, WatchProcess]:
    rows = data if isinstance(data, list) else [data]
    result = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        pid = row.get("ProcessId")
        started = _parse_cim_date(row.get("CreationDate"))
        if type(pid) is not int or pid <= 0 or started is None:
            continue
        result[pid] = WatchProcess(
            pid=pid,
            parent=int(row.get("ParentProcessId") or 0),
            started_ms=started,
            resident_bytes=int(row.get("WorkingSetSize") or 0),
            name=str(row.get("Name") or ""),
            command_line=str(row.get("CommandLine") or ""),
        )
    return result


def windows_processes(runner: Callable[..., Any] = subprocess.run) -> dict[int, WatchProcess]:
    command = [
        "powershell", "-NoProfile", "-Command",
        "Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId,Name,CommandLine,WorkingSetSize,CreationDate | ConvertTo-Json -Compress",
    ]
    completed = runner(command, capture_output=True, text=True, timeout=15)
    if completed.returncode != 0 or not str(completed.stdout or "").strip():
        raise MemoryWatchError("Windows process inventory is unreadable")
    try:
        data = json.loads(completed.stdout)
    except ValueError as exc:
        raise MemoryWatchError("Windows process inventory is not valid JSON") from exc
    return _rows_from_cim(data)


def detailed_processes() -> dict[int, WatchProcess]:
    if sys.platform.startswith("win"):
        try:
            return native_windows_processes()
        except MemoryWatchError:
            return windows_processes()
    return {}


def _kernel32() -> Any:
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.CloseHandle.restype = wintypes.BOOL
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.GetProcessTimes.restype = wintypes.BOOL
    kernel.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
    kernel.TerminateProcess.restype = wintypes.BOOL
    kernel.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    kernel.ReadProcessMemory.restype = wintypes.BOOL
    kernel.ReadProcessMemory.argtypes = [
        wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t,
        ctypes.POINTER(ctypes.c_size_t),
    ]
    kernel.IsWow64Process.restype = wintypes.BOOL
    kernel.IsWow64Process.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.BOOL)]
    return kernel


def _ntdll() -> Any:
    dll = ctypes.WinDLL("ntdll", use_last_error=True)
    dll.NtQueryInformationProcess.restype = wintypes.LONG
    dll.NtQueryInformationProcess.argtypes = [
        wintypes.HANDLE, wintypes.ULONG, ctypes.c_void_p, wintypes.ULONG,
        ctypes.POINTER(wintypes.ULONG),
    ]
    dll.NtQuerySystemInformation.restype = wintypes.LONG
    dll.NtQuerySystemInformation.argtypes = [
        wintypes.ULONG, ctypes.c_void_p, wintypes.ULONG,
        ctypes.POINTER(wintypes.ULONG),
    ]
    return dll


def _read_process_memory(handle: Any, address: int, size: int) -> bytes:
    kernel = _kernel32()
    buf = ctypes.create_string_buffer(size)
    read = ctypes.c_size_t()
    if not kernel.ReadProcessMemory(handle, ctypes.c_void_p(address), buf, size, ctypes.byref(read)):
        raise ctypes.WinError(ctypes.get_last_error())
    return buf.raw[:read.value]


def _peb_address(handle: Any) -> int:
    dll = _ntdll()
    data = ctypes.create_string_buffer(48)
    read = wintypes.ULONG()
    status = dll.NtQueryInformationProcess(handle, 0, data, 48, ctypes.byref(read))
    if status != 0:
        raise OSError(f"NtQueryInformationProcess status {status & 0xffffffff:#x}")
    return int.from_bytes(data.raw[8:16], "little")


def _u64(buf: bytes, offset: int) -> int:
    return int.from_bytes(buf[offset:offset + 8], "little")


def _process_parameters_head(handle: Any) -> tuple[int, bytes]:
    peb = _peb_address(handle)
    peb_data = _read_process_memory(handle, peb, 0x100)
    params = _u64(peb_data, 0x20)
    return params, _read_process_memory(handle, params, 0x100)


def _open_x64_process(pid: int) -> tuple[Any, Any] | None:
    kernel = _kernel32()
    handle = kernel.OpenProcess(PROCESS_QUERY_INFORMATION | PROCESS_VM_READ, False, pid)
    if not handle:
        return None
    wow64 = wintypes.BOOL()
    if not kernel.IsWow64Process(handle, ctypes.byref(wow64)) or wow64.value:
        kernel.CloseHandle(handle)
        return None
    return kernel, handle


def _terminal_id_from_environment_block(block: bytes) -> str | None:
    key = "HC_TERMINAL_ID=".encode("utf-16-le")
    position = block.find(key)
    while position >= 0:
        aligned = position % 2 == 0
        bounded = position == 0 or block[position - 2:position] == b"\x00\x00"
        if aligned and bounded:
            start = position + len(key)
            end = start
            while end + 1 < len(block) and block[end:end + 2] != b"\x00\x00" and end - start < 512:
                end += 2
            try:
                value = block[start:end].decode("utf-16-le")
            except UnicodeDecodeError:
                value = ""
            if host.HC_ADDRESS.fullmatch(value):
                return value
        position = block.find(key, position + 2)
    return None


def windows_terminal_id(pid: int) -> str | None:
    """The HC_TERMINAL_ID inherited by one live x64 Windows process, or None."""
    if not sys.platform.startswith("win") or sys.maxsize <= 2**32:
        return None
    opened = _open_x64_process(pid)
    if opened is None:
        return None
    kernel, handle = opened
    try:
        params, head = _process_parameters_head(handle)
        environment = _u64(head, 0x80)
        if not environment:
            return None
        size_data = _read_process_memory(handle, params + 0x3F0, 8)
        environment_size = int.from_bytes(size_data, "little")
        if environment_size <= 0:
            return None
        block = _read_process_memory(handle, environment, min(environment_size, MAX_ENVIRONMENT_BYTES))
        return _terminal_id_from_environment_block(block)
    except (OSError, ValueError, ctypes.ArgumentError):
        return None
    finally:
        kernel.CloseHandle(handle)


def windows_command_line(pid: int) -> str | None:
    if not sys.platform.startswith("win") or sys.maxsize <= 2**32:
        return None
    opened = _open_x64_process(pid)
    if opened is None:
        return None
    kernel, handle = opened
    try:
        _params, head = _process_parameters_head(handle)
        length = int.from_bytes(head[0x70:0x72], "little")
        address = _u64(head, 0x78)
        if length <= 0 or length > 32768 or length % 2 or not address:
            return None
        return _read_process_memory(handle, address, length).decode("utf-16-le", errors="replace")
    except (OSError, ValueError, ctypes.ArgumentError):
        return None
    finally:
        kernel.CloseHandle(handle)


def native_windows_processes() -> dict[int, WatchProcess]:
    if sys.maxsize <= 2**32:
        raise MemoryWatchError("native Windows process inventory requires a 64-bit Python")
    size = 1024 * 1024
    buf = None
    needed = wintypes.ULONG()
    for _attempt in range(4):
        buf = ctypes.create_string_buffer(size)
        needed = wintypes.ULONG()
        status = _ntdll().NtQuerySystemInformation(
            SYSTEM_PROCESS_INFORMATION, buf, size, ctypes.byref(needed))
        if status == 0:
            break
        if status & 0xffffffff != STATUS_INFO_LENGTH_MISMATCH:
            raise MemoryWatchError(f"native Windows process inventory status {status & 0xffffffff:#x}")
        size = max(size * 2, needed.value + 64 * 1024)
    else:
        raise MemoryWatchError("native Windows process inventory did not fit its buffer")
    if buf is None or needed.value < ctypes.sizeof(_SystemProcessInformation):
        raise MemoryWatchError("native Windows process inventory is empty")

    rows = {}
    offset = 0
    struct_size = ctypes.sizeof(_SystemProcessInformation)
    while offset + struct_size <= needed.value:
        raw = buf.raw[offset:offset + struct_size]
        item = _SystemProcessInformation.from_buffer_copy(raw)
        pid = int(item.UniqueProcessId)
        if pid > 0:
            name = ""
            if item.ImageName.Buffer and 0 < item.ImageName.Length <= 1024:
                try:
                    name = ctypes.wstring_at(item.ImageName.Buffer, item.ImageName.Length // 2)
                except (ValueError, OSError, UnicodeError):
                    name = ""
            started = (int(item.CreateTime) - WINDOWS_EPOCH_TICKS) // 10000
            rows[pid] = WatchProcess(
                pid=pid,
                parent=int(item.InheritedFromUniqueProcessId),
                started_ms=started,
                resident_bytes=int(item.WorkingSetSize),
                name=name,
                command_line="",
            )
        next_offset = int(item.NextEntryOffset)
        if not next_offset:
            break
        following = offset + next_offset
        if following <= offset or following > needed.value:
            raise MemoryWatchError("native Windows process inventory is malformed")
        offset = following
    if not rows:
        raise MemoryWatchError("native Windows process inventory is empty")
    return {
        pid: replace(row, command_line=windows_command_line(pid) or "")
        for pid, row in rows.items()
    }


def _safe_terminal_id(reader: Callable[[int], str | None], pid: int) -> str | None:
    try:
        return reader(pid)
    except Exception:
        return None


def _parent_map(processes: dict[int, WatchProcess],
                logical_parents: dict[int, int] | None = None) -> dict[int, int]:
    parents = {pid: row.parent for pid, row in processes.items()}
    for child, parent in (logical_parents or {}).items():
        if child in processes and parent in processes and child != parent:
            parents[child] = parent
    return parents


def _tree_pids(processes: dict[int, WatchProcess], root: int, excluded_roots: set[int],
               parents: dict[int, int] | None = None) -> list[int]:
    parent_map = parents if parents is not None else {pid: row.parent for pid, row in processes.items()}
    children: dict[int, list[int]] = {}
    for pid, parent in parent_map.items():
        if pid in processes:
            children.setdefault(parent, []).append(pid)
    result = []
    stack = [root]
    seen = set()
    while stack:
        pid = stack.pop(0)
        if pid in seen or pid not in processes:
            continue
        seen.add(pid)
        result.append(pid)
        for child in sorted(children.get(pid, [])):
            if child not in excluded_roots or child == root:
                stack.append(child)
    return result


def valid_seats(seats: Iterable[dict[str, Any]], processes: dict[int, WatchProcess],
                *, terminal_id_reader: Callable[[int], str | None] = windows_terminal_id) -> list[dict[str, Any]]:
    valid = []
    for seat in seats:
        pid = seat.get("pid")
        created = seat.get("created_ms")
        row = processes.get(pid) if type(pid) is int else None
        if row is None or type(created) not in (int, float):
            continue
        if abs(row.started_ms - int(created)) <= 2000:
            valid.append(seat)
            continue
        address = str(seat.get("address") or "")
        if address and _safe_terminal_id(terminal_id_reader, pid) == address:
            valid.append(seat)
    return valid


SERVICE_NAMES = {
    "devin.exe", "claude.exe", "codex.exe", "opencode.exe",
    "codex-code-mode-host.exe", "node_repl.exe",
    "herdr-app.exe", "herdr-core.exe", "jotarium.exe",
    "code.exe", "chatgpt.exe", "copilot-runtime.exe",
    "codex-computer-use-swift.exe", "codex-windows-sandbox-service.exe",
}

TERMINAL_INFRASTRUCTURE_NAMES = {"openconsole.exe", "conhost.exe"}

BROWSER_NAMES = {
    "chrome.exe", "chrome_crashpad.exe", "msedge.exe", "msedgewebview2.exe",
    "firefox.exe", "plugin-container.exe", "brave.exe", "opera.exe", "arc.exe",
}

WINDOWS_CORE_NAMES = {
    "system", "registry", "memory compression", "smss.exe", "csrss.exe",
    "wininit.exe", "services.exe", "lsass.exe", "svchost.exe", "winlogon.exe",
    "fontdrvhost.exe", "dwm.exe", "sihost.exe", "taskhostw.exe", "runtimebroker.exe",
    "msmpeng.exe", "searchindexer.exe", "spoolsv.exe", "wmiprvse.exe",
    "securityhealthservice.exe", "securityhealthsystray.exe", "explorer.exe",
    "systemsettings.exe", "applicationframehost.exe", "shellexperiencehost.exe",
    "startmenuexperiencehost.exe", "searchhost.exe", "textinputhost.exe",
    "ctfmon.exe", "dllhost.exe", "audiodg.exe", "secure system",
    "taskmgr.exe", "shellhost.exe", "crossdeviceservice.exe", "crossdeviceresume.exe",
    "onedrive.exe", "onedrive.sync.service.exe", "microsoftstartfeedprovider.exe",
}

BACKGROUND_SERVICE_NAMES = {
    "nvcontainer.exe", "nvdisplay.container.exe", "nvidia share.exe",
    "nvsphelper64.exe", "nvidia web helper.exe", "oneapp.igcc.winservice.exe",
    "omencommandcenterbackground.exe", "hpsystemeventutilitybackground.exe",
    "hpsystemeventutilityhost.exe", "googledrivefs.exe", "surfshark.service.exe",
    "crashpad_handler.exe",
}


def _intrinsic_service(row: WatchProcess, root_pid: int) -> bool:
    if row.pid == root_pid:
        return True
    name = row.name.strip().lower()
    if name in SERVICE_NAMES:
        return True
    command = row.command_line.lower()
    return ("questlog" in command and "mcp" in command) or "jotarium.mjs" in command


def _excluded_by_platform(row: WatchProcess) -> bool:
    name = row.name.strip().lower()
    return (row.pid <= 4 or name in BROWSER_NAMES or name in WINDOWS_CORE_NAMES
            or name in TERMINAL_INFRASTRUCTURE_NAMES or name in BACKGROUND_SERVICE_NAMES)


def _protected_pids(valid: list[dict[str, Any]], processes: dict[int, WatchProcess],
                    parent_map: dict[int, int]) -> set[int]:
    protected = {pid for pid, row in processes.items()
                 if _intrinsic_service(row, 0) or _excluded_by_platform(row)}
    roots = {int(seat["pid"]) for seat in valid}
    for seat in valid:
        root = int(seat["pid"])
        tree = _tree_pids(processes, root, roots, parent_map)
        tree_set = set(tree)
        seat_protected = {pid for pid in tree if _intrinsic_service(processes[pid], root)}
        # Wrapper shells and scripts leading to the agent executable are part of
        # the seat. Their sibling commands are not.
        for pid in list(seat_protected):
            parent = parent_map.get(pid, 0)
            while parent in tree_set and parent not in seat_protected:
                seat_protected.add(parent)
                parent = parent_map.get(parent, 0)
        protected.update(seat_protected)
    return protected


def _candidate_branches(processes: dict[int, WatchProcess], parent_map: dict[int, int],
                        excluded: set[int]) -> list[tuple[int, list[int], int]]:
    children: dict[int, list[int]] = {}
    for pid, parent in parent_map.items():
        if pid in processes:
            children.setdefault(parent, []).append(pid)
    roots = []
    for pid in sorted(processes):
        if pid in excluded:
            continue
        parent = parent_map.get(pid, 0)
        if parent == pid or parent not in processes or parent in excluded:
            roots.append(pid)
    result = []
    claimed = set()
    for root in roots:
        if root in claimed:
            continue
        branch = []
        stack = [root]
        seen = set()
        while stack:
            pid = stack.pop(0)
            if pid in seen or pid in excluded or pid not in processes:
                continue
            seen.add(pid)
            branch.append(pid)
            for child in sorted(children.get(pid, [])):
                if child not in excluded:
                    stack.append(child)
        claimed.update(branch)
        total = sum(processes[pid].resident_bytes for pid in branch)
        result.append((root, branch, total))
    return result


def _seat_names_by_address(valid: Iterable[dict[str, Any]]) -> dict[str, str]:
    result = {}
    for seat in valid:
        address = str(seat.get("address") or "")
        if address:
            result[address] = str(seat.get("name") or seat.get("role") or address)
    return result


def _structural_seat_map(valid: list[dict[str, Any]], processes: dict[int, WatchProcess],
                         parent_map: dict[int, int], protected: set[int]) -> dict[int, set[str]]:
    roots = {int(seat["pid"]) for seat in valid}
    result: dict[int, set[str]] = {}
    for seat in valid:
        root = int(seat["pid"])
        name = str(seat.get("name") or seat.get("role") or seat.get("address") or root)
        for pid in _tree_pids(processes, root, roots, parent_map):
            if pid not in protected:
                result.setdefault(pid, set()).add(name)
    return result


def _attribute_seat(root: int, branch: list[int], processes: dict[int, WatchProcess],
                    addresses: dict[str, str], structural: dict[int, set[str]],
                    terminal_id_reader: Callable[[int], str | None]) -> tuple[str, bool]:
    structural_seats = {seat for pid in branch for seat in structural.get(pid, set())}
    if len(structural_seats) == 1:
        return next(iter(structural_seats)), True
    if structural_seats:
        return SEAT_UNKNOWN, False
    largest = sorted(branch, key=lambda pid: processes[pid].resident_bytes, reverse=True)
    ordered = [root] + [pid for pid in largest if pid != root]
    terminal_ids = set()
    for pid in ordered[:MAX_ATTRIBUTION_PROBES]:
        terminal_id = _safe_terminal_id(terminal_id_reader, pid)
        if terminal_id:
            terminal_ids.add(terminal_id)
    terminal_seats = {addresses[terminal_id] for terminal_id in terminal_ids if terminal_id in addresses}
    unknown_terminals = terminal_ids - set(addresses)
    if len(terminal_seats) == 1 and not unknown_terminals:
        return next(iter(terminal_seats)), True
    return SEAT_UNKNOWN, False


def find_culprits(seats: Iterable[dict[str, Any]], processes: dict[int, WatchProcess],
                  *, min_bytes: int = MIN_CULPRIT_BYTES,
                  logical_parents: dict[int, int] | None = None,
                  terminal_id_reader: Callable[[int], str | None] = windows_terminal_id) -> list[CandidateTree]:
    valid = valid_seats(seats, processes, terminal_id_reader=terminal_id_reader)
    parent_map = _parent_map(processes, logical_parents)
    protected = _protected_pids(valid, processes, parent_map)
    addresses = _seat_names_by_address(valid)
    structural = _structural_seat_map(valid, processes, parent_map, protected)
    result = []
    for root, branch, total in _candidate_branches(processes, parent_map, protected):
        if total < min_bytes:
            continue
        seat, proven = _attribute_seat(root, branch, processes, addresses, structural, terminal_id_reader)
        row = processes[root]
        result.append(CandidateTree(
            seat=seat, root_pid=root, root_name=row.name,
            command_line=row.command_line, pids=tuple(branch), resident_bytes=total,
            seat_proven=proven))
    return sorted(result, key=lambda item: item.resident_bytes, reverse=True)


def _gib(value: int | float) -> str:
    return f"{value / 1024**3:.2f} GiB"


_SECRET = re.compile(r"(?i)token|secret|passw|api[-_]?key|auth|bearer|credential")


def _command_label(command_line: str | None, name: str) -> str:
    """Enough to recognise the command. It ends before the first word that may announce a secret."""
    text = " ".join((command_line or name).split())
    found = _SECRET.search(text)
    text = text[:found.start()].rsplit(" ", 1)[0] + " ..." if found else text
    return text if len(text) <= 120 else text[:117] + "..."


def assess(free_bytes: int | None, seats: Iterable[dict[str, Any]],
           processes: dict[int, WatchProcess], *, floor_bytes: int = FLOOR_BYTES,
           min_bytes: int = MIN_CULPRIT_BYTES,
           logical_parents: dict[int, int] | None = None,
           terminal_id_reader: Callable[[int], str | None] = windows_terminal_id) -> dict[str, Any] | None:
    if free_bytes is None or free_bytes >= floor_bytes:
        return None
    culprits = find_culprits(
        seats, processes, min_bytes=min_bytes,
        logical_parents=logical_parents, terminal_id_reader=terminal_id_reader)
    if not culprits:
        return {
            "action": "no-proven-culprit",
            "culprit": None,
            "message": (f"memory watch warning for the team lead: free memory is {_gib(free_bytes)}, "
                        f"under the {_gib(floor_bytes)} floor, but no program tree outside seats, "
                        "browsers, and Windows is large enough to name; nothing was stopped"),
        }
    culprit = culprits[0]
    command = _command_label(culprit.command_line, culprit.root_name)
    return {
        "action": "warn",
        "culprit": culprit,
        "message": (f"memory watch warning for the team lead: free memory is {_gib(free_bytes)}, "
                    f"under the {_gib(floor_bytes)} floor; largest program tree outside seats, "
                    f"browsers, and Windows is {culprit.seat} pid {culprit.root_pid} {command}, "
                    f"{_gib(culprit.resident_bytes)} across {len(culprit.pids)} processes"),
    }


def windows_started_ms(pid: int) -> int | None:
    kernel = _kernel32()
    handle = kernel.OpenProcess(0x1000, False, pid)
    if not handle:
        return None
    try:
        times = [wintypes.FILETIME() for _ in range(4)]
        if not kernel.GetProcessTimes(handle, *[ctypes.byref(item) for item in times]):
            return None
        return (((times[0].dwHighDateTime << 32) | times[0].dwLowDateTime) - 116444736000000000) // 10000
    finally:
        kernel.CloseHandle(handle)


def windows_terminate(pid: int) -> None:
    kernel = _kernel32()
    handle = kernel.OpenProcess(PROCESS_TERMINATE, False, pid)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        if not kernel.TerminateProcess(handle, 1):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        kernel.CloseHandle(handle)


def terminate_candidate(candidate: CandidateTree, processes: dict[int, WatchProcess], *,
                        terminator: Callable[[int], None] = windows_terminate,
                        started_ms: Callable[[int], int | None] = windows_started_ms) -> list[int]:
    # Prove every pid before touching any of them. A stale or reused process
    # must produce no partial tree kill.
    for pid in candidate.pids:
        row = processes.get(pid)
        if row is None:
            continue
        actual = started_ms(pid)
        if actual is None or abs(actual - row.started_ms) > 2:
            raise MemoryWatchError(f"pid {pid} changed before it could be stopped; nothing was stopped")
    stopped = []
    for pid in reversed(candidate.pids):
        if pid in processes:
            terminator(pid)
            stopped.append(pid)
    return stopped


def stop_enabled(env: dict[str, str] | None = None) -> bool:
    values = os.environ if env is None else env
    return str(values.get(STOP_ENV, "")).strip().lower() in {"1", "true", "yes", "on"}


def evaluate_and_act(free_bytes: int | None, seats: Iterable[dict[str, Any]],
                     processes: dict[int, WatchProcess], *, floor_bytes: int = FLOOR_BYTES,
                     min_bytes: int = MIN_CULPRIT_BYTES, stop: bool = False,
                     terminator: Callable[[int], None] = windows_terminate,
                     started_ms: Callable[[int], int | None] = windows_started_ms,
                     logical_parents: dict[int, int] | None = None,
                     terminal_id_reader: Callable[[int], str | None] = windows_terminal_id) -> dict[str, Any] | None:
    result = assess(
        free_bytes, seats, processes, floor_bytes=floor_bytes, min_bytes=min_bytes,
        logical_parents=logical_parents, terminal_id_reader=terminal_id_reader)
    if result is None or result["culprit"] is None:
        return result
    culprit = result["culprit"]
    if not stop:
        result["message"] += f"; stopping is off, set {STOP_ENV}=1 to allow it"
        return result
    if not culprit.seat_proven:
        result["message"] += "; not stopped because the seat is unknown"
        return result
    stopped = terminate_candidate(culprit, processes, terminator=terminator, started_ms=started_ms)
    result["action"] = "stopped"
    result["stopped_pids"] = stopped
    result["message"] += f"; stopped {len(stopped)} processes in that command tree"
    return result


def notify_lead(detected: Any, members: Iterable[dict[str, Any]], text: str, *,
                send: Callable[[Any, dict[str, Any], str], tuple[str, str | None]] | None = None) -> str:
    """Send the warning to the one verified team lead, when live identity proves one."""
    leads = [member for member in members
             if member.get("role") == "lead" and member.get("kind") != "service" and member.get("name")]
    if len(leads) != 1:
        return "not sent: no unique live lead"
    if send is None:
        from hx import team_stalls
        send = team_stalls.send_member_notice
    outcome, reason = send(detected, leads[0], text)
    return outcome if not reason else f"{outcome}: {reason}"


def watch(team: str = "dev", *, interval: float = 2.0, timeout: float | None = None,
          once: bool = False, detected: Any | None = None, emit: Callable[[str], None] | None = None,
          sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic) -> int:
    emit = emit or (lambda line: print(line, flush=True))
    detected = detected or host.HcHost()
    started = clock()
    last_message = None
    last_sent = 0.0
    while True:
        members = []
        free_gb = usage.free_memory_gb()
        free_bytes = int(free_gb * 1024**3) if free_gb is not None else None
        try:
            members = list(detected.team(team).values())
            # Measure the seat trees every cycle even when no warning is due.
            seat_memory.seat_memory(members, seat_memory._snapshot())
            if free_bytes is not None and free_bytes < FLOOR_BYTES:
                processes = detailed_processes()
                logical_parents = (host._msys_process_parents() if any(
                    row.name.strip().lower() in host.MSYS_SHELLS for row in processes.values()) else {})
                result = evaluate_and_act(
                    free_bytes, members, processes,
                    logical_parents=logical_parents,
                    stop=stop_enabled(),
                )
            else:
                result = None
        except Exception as exc:
            result = {"action": "unknown", "message": f"memory watch could not prove the process inventory: {exc}"}
        if result is not None:
            now = clock()
            if result["message"] != last_message or now - last_sent >= 30:
                try:
                    notice = notify_lead(detected, members, result["message"])
                except Exception as exc:
                    notice = f"failed: {exc}"
                emit(result["message"] + f"; lead notice {notice}")
                last_message = result["message"]
                last_sent = now
        if once or (timeout is not None and clock() - started >= timeout):
            return 0
        sleep(interval)
