"""One shared Windows CPU-rate job for process trees the team starts.

The launcher uses this helper as the terminal-root process for managed seats.
It never sets kill-on-job-close: closing a handle must not end any process.
"""

from __future__ import annotations

import argparse
import ctypes
from ctypes import wintypes
from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from typing import Any, Callable

TEAM_JOB_NAME = r"Local\HerdrTeamCpuLimit"
CPU_PERCENT = 70
CPU_RATE_ENABLE = 0x1
CPU_RATE_HARD_CAP = 0x4
JOB_OBJECT_CPU_RATE_CONTROL_INFORMATION = 15
JOB_OBJECT_QUERY = 0x0004
PROCESS_SET_QUOTA = 0x0100
PROCESS_TERMINATE = 0x0001
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
PROCESS_SUSPEND_RESUME = 0x0800
CREATE_SUSPENDED = 0x00000004
CREATE_BREAKAWAY_FROM_JOB = 0x01000000
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

EXCLUDED_PROCESS_NAMES = {
    "code.exe",
    "cursor.exe",
    "explorer.exe",
    "herdr-app.exe",
    "herdr-core.exe",
    "jotarium.exe",
}


@dataclass(frozen=True)
class ProcessRow:
    pid: int
    parent_pid: int
    name: str


@dataclass(frozen=True)
class MembershipRow:
    pid: int
    parent_pid: int
    name: str
    root_pid: int
    status: str
    why: str


@dataclass(frozen=True)
class AssignmentResult:
    pid: int
    status: str
    error: int | None
    why: str


@dataclass(frozen=True)
class StartResult:
    process: Any
    pid: int
    status: str
    warning: str | None
    job_name: str
    record_path: Path | None
    breakaway: bool | None = None
    job: Any | None = None

    def close_job(self) -> None:
        if self.job is not None:
            self.job.close()


class _CpuRateInformation(ctypes.Structure):
    _fields_ = [("ControlFlags", wintypes.DWORD), ("CpuRate", wintypes.DWORD)]


class Win32JobDriver:
    """Thin kernel32 boundary. Everything above this speaks in pids and statuses."""

    def __init__(self) -> None:
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self._create_job = self._api("CreateJobObjectW", wintypes.HANDLE, ctypes.c_void_p, wintypes.LPCWSTR)
        self._open_job = self._api("OpenJobObjectW", wintypes.HANDLE, wintypes.DWORD,
                                   wintypes.BOOL, wintypes.LPCWSTR)
        self._set_info = self._api("SetInformationJobObject", wintypes.BOOL, wintypes.HANDLE,
                                   ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
        self._query_info = self._api("QueryInformationJobObject", wintypes.BOOL, wintypes.HANDLE,
                                     ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p)
        self._open_process = self._api("OpenProcess", wintypes.HANDLE, wintypes.DWORD,
                                       wintypes.BOOL, wintypes.DWORD)
        self._assign = self._api("AssignProcessToJobObject", wintypes.BOOL,
                                 wintypes.HANDLE, wintypes.HANDLE)
        self._in_job = self._api("IsProcessInJob", wintypes.BOOL, wintypes.HANDLE,
                                 wintypes.HANDLE, ctypes.POINTER(wintypes.BOOL))
        self._close = self._api("CloseHandle", wintypes.BOOL, wintypes.HANDLE)

    def _api(self, name: str, restype: Any, *args: Any) -> Any:
        function = getattr(self.kernel, name)
        function.restype = restype
        function.argtypes = args
        return function

    def _checked(self, value: Any) -> Any:
        if not value:
            raise ctypes.WinError(ctypes.get_last_error())
        return value

    def create_or_open_job(self, name: str) -> int:
        handle = self._checked(self._create_job(None, name))
        if handle == INVALID_HANDLE_VALUE:
            raise ctypes.WinError(ctypes.get_last_error())
        return handle

    def open_existing_job(self, name: str, access: int = JOB_OBJECT_QUERY) -> int:
        handle = self._checked(self._open_job(access, False, name))
        if handle == INVALID_HANDLE_VALUE:
            raise ctypes.WinError(ctypes.get_last_error())
        return handle

    def set_cpu_rate(self, handle: int, units: int) -> None:
        info = _CpuRateInformation(CPU_RATE_ENABLE | CPU_RATE_HARD_CAP, units)
        self._checked(self._set_info(handle, JOB_OBJECT_CPU_RATE_CONTROL_INFORMATION,
                                     ctypes.byref(info), ctypes.sizeof(info)))

    def own_job_cpu_rate(self) -> tuple[int, int] | None:
        info = _CpuRateInformation()
        try:
            self._checked(self._query_info(None, JOB_OBJECT_CPU_RATE_CONTROL_INFORMATION,
                                           ctypes.byref(info), ctypes.sizeof(info), None))
        except OSError:
            return None
        return int(info.ControlFlags), int(info.CpuRate)

    def open_process(self, pid: int, access: int) -> int:
        return self._checked(self._open_process(access, False, pid))

    def assign(self, job: int, process: int) -> None:
        self._checked(self._assign(job, process))

    def is_in_job(self, job: int, process: int) -> bool:
        result = wintypes.BOOL()
        self._checked(self._in_job(process, job, ctypes.byref(result)))
        return bool(result.value)

    def is_in_any_job(self, process: int) -> bool:
        result = wintypes.BOOL()
        self._checked(self._in_job(process, None, ctypes.byref(result)))
        return bool(result.value)

    def close_handle(self, handle: int) -> None:
        self._checked(self._close(handle))


class SharedJob:
    def __init__(self, driver: Any, handle: int, name: str, percent: int) -> None:
        self.driver = driver
        self.handle = handle
        self.name = name
        self.percent = percent
        self._closed = False

    def close(self) -> None:
        if not self._closed:
            self.driver.close_handle(self.handle)
            self._closed = True

    def membership(self, pid: int) -> AssignmentResult:
        try:
            process = self.driver.open_process(pid, PROCESS_QUERY_LIMITED_INFORMATION)
        except OSError as exc:
            return AssignmentResult(pid, "unknown", _error_number(exc), "process cannot be opened for membership query")
        try:
            inside = self.driver.is_in_job(self.handle, process)
            return AssignmentResult(pid, "inside" if inside else "outside", None,
                                    "Windows readback from IsProcessInJob")
        except OSError as exc:
            return AssignmentResult(pid, "unknown", _error_number(exc), "Windows membership query failed")
        finally:
            self.driver.close_handle(process)

    def in_any_job(self, pid: int) -> bool | None:
        try:
            process = self.driver.open_process(pid, PROCESS_QUERY_LIMITED_INFORMATION)
        except OSError:
            return None
        try:
            return self.driver.is_in_any_job(process)
        except OSError:
            return None
        finally:
            self.driver.close_handle(process)

    def assign_pid(self, pid: int) -> AssignmentResult:
        error = None
        try:
            process = self.driver.open_process(pid, PROCESS_SET_QUOTA | PROCESS_TERMINATE)
        except OSError as exc:
            return AssignmentResult(pid, "unknown", _error_number(exc), "existing process cannot be opened for assignment")
        try:
            try:
                self.driver.assign(self.handle, process)
            except OSError as exc:
                error = _error_number(exc)
        finally:
            self.driver.close_handle(process)
        membership = self.membership(pid)
        why = "assigned to the shared job" if error is None and membership.status == "inside" else \
            "existing process was not moved; Windows assignment error or incompatible job chain"
        return AssignmentResult(pid, membership.status, error or membership.error, why)


def ensure_shared_job(*, driver: Any | None = None, name: str = TEAM_JOB_NAME,
                      percent: int = CPU_PERCENT) -> SharedJob:
    if percent < 1 or percent > 100:
        raise ValueError("CPU percent must be between 1 and 100")
    driver = driver or Win32JobDriver()
    handle = driver.create_or_open_job(name)
    try:
        driver.set_cpu_rate(handle, percent * 100)
    except BaseException:
        driver.close_handle(handle)
        raise
    return SharedJob(driver, handle, name, percent)


_KEEPER = r"""
import ctypes
from ctypes import wintypes
import sys
import time

name = sys.argv[1]
kernel = ctypes.WinDLL('kernel32', use_last_error=True)

def api(function, restype, *args):
    function.restype = restype
    function.argtypes = args
    return function

create_mutex = api(kernel.CreateMutexW, wintypes.HANDLE, ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR)
open_job = api(kernel.OpenJobObjectW, wintypes.HANDLE, wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR)
query_job = api(kernel.QueryInformationJobObject, wintypes.BOOL, wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD))
current_process = api(kernel.GetCurrentProcess, wintypes.HANDLE)
in_job = api(kernel.IsProcessInJob, wintypes.BOOL, wintypes.HANDLE, wintypes.HANDLE, ctypes.POINTER(wintypes.BOOL))
close_handle = api(kernel.CloseHandle, wintypes.BOOL, wintypes.HANDLE)

class Accounting(ctypes.Structure):
    _fields_ = [
        ('TotalUserTime', ctypes.c_uint64),
        ('TotalKernelTime', ctypes.c_uint64),
        ('ThisPeriodTotalUserTime', ctypes.c_uint64),
        ('ThisPeriodTotalKernelTime', ctypes.c_uint64),
        ('TotalPageFaultCount', wintypes.DWORD),
        ('TotalProcesses', wintypes.DWORD),
        ('ActiveProcesses', wintypes.DWORD),
        ('TotalTerminatedProcesses', wintypes.DWORD),
    ]

mutex = create_mutex(None, True, r'Local\HerdrTeamCpuLimitKeeper')
if not mutex or ctypes.get_last_error() == 183:
    raise SystemExit(0)
job = open_job(4, False, name)
if not job:
    kernel.CloseHandle(mutex)
    raise SystemExit(0)
sys.stdout.write('1')
sys.stdout.flush()
try:
    own = wintypes.BOOL()
    own_member = bool(in_job(current_process(), job, ctypes.byref(own)) and own.value)
    while True:
        info = Accounting()
        needed = wintypes.DWORD()
        if not query_job(job, 1, ctypes.byref(info), ctypes.sizeof(info), ctypes.byref(needed)):
            break
        active = int(info.ActiveProcesses) - (1 if own_member else 0)
        if active <= 0:
            break
        time.sleep(0.5)
finally:
    kernel.CloseHandle(job)
    kernel.CloseHandle(mutex)
"""


def _start_keeper(job_name: str, popen: Callable[..., Any]) -> None:
    flags = 0
    for name in ("CREATE_NO_WINDOW", "DETACHED_PROCESS"):
        flags |= getattr(subprocess, name, 0)
    keeper = popen([sys.executable, "-I", "-c", _KEEPER, job_name],
                   stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                   stderr=subprocess.DEVNULL, creationflags=flags)
    stream = getattr(keeper, "stdout", None)
    if stream is not None:
        stream.read(1)


def _error_number(exc: BaseException) -> int | None:
    return getattr(exc, "winerror", None) or getattr(exc, "errno", None)


def _error_text(exc: BaseException) -> str:
    winerror = getattr(exc, "winerror", None)
    return f"Windows error {winerror}: {exc}" if winerror is not None else str(exc)


def resume_created_process(process: Any) -> None:
    """Resume the real child once, or raise before it can be left paused."""
    if sys.platform != "win32":
        return
    ntdll = ctypes.WinDLL("ntdll")
    resume = ntdll.NtResumeProcess
    resume.restype = ctypes.c_long
    resume.argtypes = [wintypes.HANDLE]
    handle = getattr(process, "_handle", None)
    if handle is None:
        raise OSError("created process handle is unavailable for NtResumeProcess")
    status = int(resume(wintypes.HANDLE(int(handle))))
    if status != 0:
        raise OSError(f"NtResumeProcess failed with NTSTATUS 0x{status & 0xffffffff:08x}")


def write_start_record(state_dir: Path, record: dict[str, Any], record_path: Path | None = None) -> Path:
    state_dir.mkdir(parents=True, exist_ok=True)
    path = record_path or state_dir / f"{record['pid']}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(json.dumps(record, indent=2), encoding="utf-8")
    temporary.replace(path)
    return path


def process_start_ms(pid: int) -> int | None:
    if sys.platform != "win32":
        return None
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
    process = kernel.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not process:
        return None
    try:
        times = [wintypes.FILETIME() for _ in range(4)]
        if not kernel.GetProcessTimes(process, *[ctypes.byref(item) for item in times]):
            return None
        raw = (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime
        return (raw - 116444736000000000) // 10000
    finally:
        kernel.CloseHandle(process)


def start_in_shared_job(command: list[str], state_dir: Path, *, driver: Any | None = None,
                        popen: Callable[..., Any] = subprocess.Popen,
                        job_name: str = TEAM_JOB_NAME,
                        record_path: Path | None = None,
                        resumer: Callable[[Any], None] = resume_created_process) -> StartResult:
    if not command or any(not isinstance(part, str) or not part for part in command):
        raise ValueError("command must be a non-empty list of strings")
    warning = None
    status = "outside"
    breakaway = None
    job = None
    written_record_path = None

    def record_dict() -> dict[str, Any]:
        return {
            "version": 2,
            "pid": process.pid,
            "job_name": job_name,
            "command": command,
            "started_at": time.time(),
            "status": status,
            "warning": warning,
            "breakaway": breakaway,
            "process_created_ms": process_start_ms(process.pid),
        }

    try:
        job = ensure_shared_job(driver=driver, name=job_name)
    except Exception as exc:
        warning = f"CPU limit unavailable; starting unlimited outside the shared job: {_error_text(exc)}"
        status = "unlimited"
        process = popen(command)
    else:
        process = None
        resumed = False
        try:
            breakaway_error = None
            try:
                process = popen(command, creationflags=CREATE_SUSPENDED | CREATE_BREAKAWAY_FROM_JOB)
                breakaway = True
            except OSError as exc:
                breakaway_error = exc
                process = popen(command, creationflags=CREATE_SUSPENDED)
                breakaway = False

            already_jobbed = job.in_any_job(process.pid)
            assignment = job.assign_pid(process.pid)
            status = "unlimited" if assignment.status == "outside" else assignment.status
            warnings = []
            if breakaway_error is not None:
                warnings.append(f"CREATE_BREAKAWAY_FROM_JOB refused; started paused inside the terminal job: {_error_text(breakaway_error)}")
            if assignment.error is not None:
                if status == "unlimited":
                    warnings.append("CPU limit assignment failed; resumed without the shared CPU limit: "
                                    f"Windows error {assignment.error}")
                else:
                    warnings.append("CPU limit assignment failed; shared job membership is not proven: "
                                    f"Windows error {assignment.error}")
            elif status == "unknown":
                warnings.append("CPU limit membership is unknown after assignment; the program still starts")
            elif status == "unlimited":
                warnings.append("CPU limit assignment did not enter the shared job; the program starts unlimited")
            elif status == "inside" and already_jobbed:
                rate = None
                own_rate = getattr(job.driver, "own_job_cpu_rate", None)
                if callable(own_rate):
                    rate = own_rate()
                if rate is not None and rate[0] & CPU_RATE_ENABLE and rate[1]:
                    warnings.append("a surrounding job has its own CPU cap; the limits can multiply")
            warning = "; ".join(warnings) or None
            written_record_path = write_start_record(state_dir, record_dict(), record_path)
            resumer(process)
            resumed = True
        except Exception:
            if process is not None and not resumed:
                try:
                    process.terminate()
                except Exception:
                    pass
                try:
                    process.wait(timeout=5)
                except Exception:
                    pass
            job.close()
            raise
    if written_record_path is None:
        written_record_path = write_start_record(state_dir, record_dict(), record_path)
    return StartResult(process=process, pid=process.pid, status=status, warning=warning,
                       job_name=job_name, record_path=written_record_path, breakaway=breakaway,
                       job=job)


def assign_existing_process(pid: int, job: SharedJob) -> AssignmentResult:
    return job.assign_pid(pid)


def is_excluded_process(name: str) -> bool:
    return name.strip().lower() in EXCLUDED_PROCESS_NAMES


def tree_rows(rows: dict[int, ProcessRow], root_pid: int) -> list[ProcessRow]:
    children: dict[int, list[int]] = {}
    for row in rows.values():
        children.setdefault(row.parent_pid, []).append(row.pid)
    result = []
    stack = [root_pid]
    seen = set()
    while stack:
        pid = stack.pop(0)
        if pid in seen or pid not in rows:
            continue
        seen.add(pid)
        result.append(rows[pid])
        stack.extend(sorted(children.get(pid, [])))
    return result


def recorded_tree_rows(rows: dict[int, ProcessRow], root_pid: int) -> list[ProcessRow]:
    found = []
    for row in sorted(rows.values(), key=lambda item: item.pid):
        pid = row.pid
        seen = set()
        while pid and pid not in seen:
            if pid == root_pid:
                found.append(row)
                break
            seen.add(pid)
            parent = rows.get(pid)
            pid = parent.parent_pid if parent is not None else 0
    return found


def list_tree_memberships(rows: dict[int, ProcessRow], root_pid: int,
                          probe: Callable[[int], str]) -> list[MembershipRow]:
    result = []
    for row in recorded_tree_rows(rows, root_pid):
        try:
            status = probe(row.pid)
        except Exception as exc:
            status = "unknown"
            why = f"membership query failed: {exc}"
        else:
            why = "Windows readback" if status in {"inside", "outside"} else "membership could not be read"
        if status not in {"inside", "outside", "unknown"}:
            status = "unknown"
            why = "membership probe returned an unrecognized state"
        result.append(MembershipRow(row.pid, row.parent_pid, row.name, root_pid, status, why))
    return result


def team_terminal_roots(terminals: list[dict[str, Any]], team: str) -> dict[int, dict[str, str]]:
    roots: dict[int, dict[str, str]] = {}
    for terminal in terminals:
        labels = terminal.get("labels") if isinstance(terminal, dict) else None
        pid = terminal.get("pid") if isinstance(terminal, dict) else None
        if not isinstance(labels, dict) or labels.get("team") != team:
            continue
        role = labels.get("role")
        address = terminal.get("address")
        if type(pid) is not int or pid <= 0 or not isinstance(role, str) or not isinstance(address, str):
            continue
        roots[pid] = {"address": address, "role": role}
    return roots


def _membership_dict(row: ProcessRow, probe: Callable[[int], str], why_prefix: str) -> dict[str, Any]:
    try:
        status = probe(row.pid)
    except Exception as exc:
        status = "unknown"
        why = f"membership query failed: {exc}"
    else:
        why = "Windows readback" if status in {"inside", "outside"} else "membership could not be read"
    if status not in {"inside", "outside", "unknown"}:
        status = "unknown"
        why = "membership probe returned an unrecognized state"
    return {
        "pid": row.pid,
        "parent_pid": row.parent_pid,
        "name": row.name,
        "status": status,
        "why": f"{why_prefix}; {why}",
    }


def build_inventory(rows: dict[int, ProcessRow], terminals: list[dict[str, Any]], team: str,
                    probe: Callable[[int], str]) -> dict[str, Any]:
    roots = team_terminal_roots(terminals, team)
    team_rows: list[dict[str, Any]] = []
    seen = set()
    for root, owner in sorted(roots.items()):
        for row in tree_rows(rows, root):
            if row.pid in seen:
                continue
            seen.add(row.pid)
            item = _membership_dict(row, probe, f"team {team} role {owner['role']} root {root}")
            item["root_pid"] = root
            item["role"] = owner["role"]
            item["terminal"] = owner["address"]
            team_rows.append(item)
    excluded = [
        _membership_dict(row, probe, "named exclusion outside team control")
        for row in sorted(rows.values(), key=lambda item: item.pid)
        if is_excluded_process(row.name)
    ]
    return {"team": team_rows, "excluded": excluded, "team_roots": roots}


def read_hc_terminals(runner: Callable[..., Any] = subprocess.run) -> list[dict[str, Any]]:
    def call(command: list[str]) -> dict[str, Any]:
        try:
            completed = runner(command, capture_output=True, timeout=5)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise RuntimeError(f"{' '.join(command)} unreadable: {exc}") from exc
        if completed.returncode != 0:
            raise RuntimeError(f"{' '.join(command)} exited {completed.returncode}")
        try:
            output = completed.stdout
            if isinstance(output, bytes):
                output = output.decode("utf-8")
            data = json.loads(output)
        except (TypeError, ValueError) as exc:
            raise RuntimeError(f"{' '.join(command)} returned invalid JSON") from exc
        if not isinstance(data, dict):
            raise RuntimeError(f"{' '.join(command)} returned a non-object")
        return data

    listing = call(["hc", "ls", "--json"])
    terminals = listing.get("terminals")
    if not isinstance(terminals, list) or any(not isinstance(row, dict) for row in terminals):
        raise RuntimeError("hc ls --json returned no valid terminal list")
    detailed = []
    for row in terminals:
        address = row.get("address")
        if row.get("state") != "live" or not isinstance(address, str):
            continue
        detail = call(["hc", "get", address, "--json"])
        if detail.get("state") in (None, "live"):
            detailed.append(detail)
    return detailed


def read_start_records(state_dir: Path) -> tuple[list[dict[str, Any]], list[str]]:
    records = []
    invalid = []
    if not state_dir.exists():
        return records, invalid
    for path in sorted(state_dir.glob("*.json")):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(record.get("pid"), int) or not isinstance(record.get("command"), list):
                raise ValueError("missing pid or command")
            records.append(record)
        except (OSError, ValueError, json.JSONDecodeError):
            invalid.append(path.name)
    return records, invalid


def record_root_identity(record: dict[str, Any], row_root: ProcessRow) -> tuple[str, str]:
    expected_created = record.get("process_created_ms")
    if type(expected_created) is not int:
        return "unproven", "missing saved creation time"
    current_created = process_start_ms(row_root.pid)
    if current_created is None:
        return "unproven", "current creation time unreadable"
    if current_created != expected_created:
        return "stale", "saved creation time does not match the current process"
    return "proven", "verified creation time"


def process_snapshot() -> dict[int, ProcessRow]:
    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    kernel.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    snapshot = kernel.CreateToolhelp32Snapshot(0x2, 0)
    if not snapshot or snapshot == INVALID_HANDLE_VALUE:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(entry)
        rows = {}
        if kernel.Process32FirstW(snapshot, ctypes.byref(entry)):
            while True:
                rows[entry.th32ProcessID] = ProcessRow(
                    entry.th32ProcessID, entry.th32ParentProcessID, entry.szExeFile)
                if not kernel.Process32NextW(snapshot, ctypes.byref(entry)):
                    break
        return rows
    finally:
        kernel.CloseHandle(snapshot)


def list_team_and_records(state_dir: Path, *, team: str = "dev", driver: Any | None = None,
                          runner: Callable[..., Any] = subprocess.run,
                          job_name: str = TEAM_JOB_NAME) -> dict[str, Any]:
    records, invalid = read_start_records(state_dir)
    rows = process_snapshot()
    inventory_error = None
    try:
        terminals = read_hc_terminals(runner)
    except RuntimeError as exc:
        terminals = []
        inventory_error = str(exc)
    driver = driver or Win32JobDriver()
    job = None
    job_status = "available"
    job_error = None
    try:
        handle = driver.open_existing_job(job_name, JOB_OBJECT_QUERY)
        job = SharedJob(driver, handle, job_name, CPU_PERCENT)
    except OSError as exc:
        job_error = _error_number(exc)
        job_status = "absent" if job_error == 2 else "inaccessible"
    try:
        probe = (lambda pid: job.membership(pid).status) if job is not None else (lambda pid: "unknown")
        inventory = build_inventory(rows, terminals, team, probe)
        recorded = []
        unresolved = []
        covered = {row["pid"] for row in inventory["team"]}
        for record in records:
            root = record["pid"]
            if root in covered:
                continue
            row_root = rows.get(root)
            if row_root is not None:
                identity, identity_why = record_root_identity(record, row_root)
                if identity == "stale":
                    continue
                if identity == "unproven":
                    for row in list_tree_memberships(rows, root, lambda pid: "unknown"):
                        item = asdict(row)
                        item["why"] = (f"unproven origin: {identity_why}; job membership cannot "
                                       "prove the recorded start identity")
                        unresolved.append(item)
                    continue
            members = list_tree_memberships(rows, root, probe)
            if row_root is None and not members:
                continue
            for row in members:
                item = asdict(row)
                if row_root is not None:
                    item["why"] = f"started through cpu_limit record with verified creation time; {item['why']}"
                else:
                    item["why"] = ("started through cpu_limit record before the recorded root exited; "
                                   f"surviving descendant chain; {item['why']}")
                recorded.append(item)
        return {
            "job_name": job_name,
            "cpu_percent": CPU_PERCENT,
            "job_status": job_status,
            "job_error": job_error,
            "inventory_error": inventory_error,
            "invalid_records": invalid,
            **inventory,
            "recorded": recorded,
            "unresolved": unresolved,
        }
    finally:
        if job is not None:
            job.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="cpu_limit.py")
    parser.add_argument("--state", type=Path, default=Path(".hx") / "cpu-limit")
    commands = parser.add_subparsers(dest="command", required=True)
    start = commands.add_parser("start", help="start a command inside the shared job when possible")
    start.add_argument("--record", type=Path, help="write the start record at this exact path")
    start.add_argument("argv", nargs=argparse.REMAINDER)
    commands.add_parser("list", help="read-only team, recorded-start and exclusion membership list")
    assign = commands.add_parser("assign", help="best-effort assignment of one existing pid")
    assign.add_argument("pid", type=int)
    args = parser.parse_args(argv)

    if args.command == "start":
        command = list(args.argv)
        if command and command[0] == "--":
            command = command[1:]
        if args.record is None:
            result = start_in_shared_job(command, args.state)
        else:
            result = start_in_shared_job(command, args.state, record_path=args.record)
        if result.warning:
            print(f"cpu_limit: {result.warning}", file=sys.stderr, flush=True)
        console_ctrl_ignored = False
        if sys.platform == "win32":
            kernel = ctypes.WinDLL("kernel32")
            kernel.SetConsoleCtrlHandler.restype = wintypes.BOOL
            handler_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.DWORD)

            def ignore_ctrl_c(ctrl_type):
                return bool(ctrl_type == 0)

            ctrl_handler = handler_type(ignore_ctrl_c)
            kernel.SetConsoleCtrlHandler.argtypes = [ctypes.c_void_p, wintypes.BOOL]
            console_ctrl_ignored = bool(kernel.SetConsoleCtrlHandler(ctrl_handler, True))
        try:
            code = result.process.wait()
            if result.status in {"inside", "unknown"}:
                try:
                    _start_keeper(result.job_name, subprocess.Popen)
                except Exception as exc:
                    print(f"cpu_limit: CPU limit keeper did not start after the agent exited: {_error_text(exc)}", file=sys.stderr, flush=True)
            return code
        finally:
            if console_ctrl_ignored:
                kernel.SetConsoleCtrlHandler(ctrl_handler, False)
            result.close_job()
    if args.command == "list":
        print(json.dumps(list_team_and_records(args.state), indent=2))
        return 0
    job = ensure_shared_job()
    try:
        print(json.dumps(asdict(assign_existing_process(args.pid, job)), indent=2))
    finally:
        job.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
