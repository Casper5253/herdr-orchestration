"""Per-command Windows memory jobs for heavy commands started through hx check.

A shared job cannot be order-independent on this laptop: Store Python already
belongs to a packaging job, and Windows refuses to nest it into a nonempty
unrelated job. Each heavy command therefore receives its own empty job before
it resumes. The job gives that command tree a hard allocation ceiling and
per-command peak attribution without depending on what any neighbour runs.
System-wide free memory is the separate responsibility of hx.memory_watch.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import re
import subprocess
import sys
from typing import Any, Callable

MEMORY_LIMIT_GIB = 6.0
MEMORY_LIMIT_BYTES = int(MEMORY_LIMIT_GIB * 1024**3)
JOB_OBJECT_LIMIT_JOB_MEMORY = 0x00000200
JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
PROCESS_SET_QUOTA = 0x0100
PROCESS_TERMINATE = 0x0001
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
CREATE_SUSPENDED = 0x00000004
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value


class MemoryLimitError(RuntimeError):
    pass


@dataclass(frozen=True)
class MemoryStart:
    process: Any
    job: Any
    pid: int

    def close(self) -> None:
        self.job.close()


class _LargeInteger(ctypes.Structure):
    _fields_ = [("QuadPart", ctypes.c_int64)]


class _BasicLimitInformation(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", _LargeInteger),
        ("PerJobUserTimeLimit", _LargeInteger),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    ]


class _IoCounters(ctypes.Structure):
    _fields_ = [(name, ctypes.c_uint64) for name in (
        "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
        "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]


class _ExtendedLimitInformation(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _BasicLimitInformation),
        ("IoInfo", _IoCounters),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


class Win32MemoryJobDriver:
    def __init__(self) -> None:
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self._create_job = self._api("CreateJobObjectW", wintypes.HANDLE, ctypes.c_void_p, wintypes.LPCWSTR)
        self._set_info = self._api("SetInformationJobObject", wintypes.BOOL, wintypes.HANDLE,
                                   ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
        self._query_info = self._api("QueryInformationJobObject", wintypes.BOOL, wintypes.HANDLE,
                                     ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD))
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

    def create_or_open_job(self, name: str | None) -> int:
        handle = self._checked(self._create_job(None, name))
        if handle == INVALID_HANDLE_VALUE:
            raise ctypes.WinError(ctypes.get_last_error())
        return handle

    def set_job_memory_limit(self, handle: int, bytes_limit: int) -> None:
        info = _ExtendedLimitInformation()
        info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_JOB_MEMORY
        info.JobMemoryLimit = bytes_limit
        self._checked(self._set_info(handle, JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
                                     ctypes.byref(info), ctypes.sizeof(info)))

    def peak_job_memory(self, handle: int) -> int | None:
        info = _ExtendedLimitInformation()
        needed = wintypes.DWORD()
        try:
            self._checked(self._query_info(handle, JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
                                           ctypes.byref(info), ctypes.sizeof(info), ctypes.byref(needed)))
        except OSError:
            return None
        return int(info.PeakJobMemoryUsed)

    def open_process(self, pid: int, access: int) -> int:
        return self._checked(self._open_process(access, False, pid))

    def assign(self, job: int, process: int) -> None:
        self._checked(self._assign(job, process))

    def is_in_job(self, job: int, process: int) -> bool:
        result = wintypes.BOOL()
        self._checked(self._in_job(process, job, ctypes.byref(result)))
        return bool(result.value)

    def close_handle(self, handle: int) -> None:
        self._checked(self._close(handle))


class CommandMemoryJob:
    def __init__(self, driver: Any, handle: int, bytes_limit: int) -> None:
        self.driver = driver
        self.handle = handle
        self.bytes_limit = bytes_limit
        self._closed = False

    def close(self) -> None:
        if not self._closed:
            self.driver.close_handle(self.handle)
            self._closed = True

    def peak_memory(self) -> int | None:
        peak = getattr(self.driver, "peak_job_memory", None)
        return peak(self.handle) if callable(peak) else None

    def assign_pid(self, pid: int) -> None:
        process = self.driver.open_process(
            pid, PROCESS_SET_QUOTA | PROCESS_TERMINATE | PROCESS_QUERY_LIMITED_INFORMATION)
        try:
            self.driver.assign(self.handle, process)
            if not self.driver.is_in_job(self.handle, process):
                raise MemoryLimitError("Windows readback did not place the command in its memory job")
        finally:
            self.driver.close_handle(process)


def _error_text(exc: BaseException) -> str:
    winerror = getattr(exc, "winerror", None)
    return f"Windows error {winerror}: {exc}" if winerror is not None else str(exc)


def format_limit(bytes_limit: int) -> str:
    return f"memory limit {bytes_limit / 1024**3:.3g} GiB per command"


def limit_name() -> str:
    return format_limit(MEMORY_LIMIT_BYTES)


def ensure_memory_job(*, driver: Any | None = None,
                      bytes_limit: int = MEMORY_LIMIT_BYTES) -> CommandMemoryJob:
    if sys.platform != "win32" and driver is None:
        raise MemoryLimitError(f"{format_limit(bytes_limit)}: Windows job memory is unavailable on this platform")
    driver = driver or Win32MemoryJobDriver()
    try:
        handle = driver.create_or_open_job(None)
    except Exception as exc:
        raise MemoryLimitError(f"{format_limit(bytes_limit)}: cannot open the command job: {_error_text(exc)}") from exc
    try:
        driver.set_job_memory_limit(handle, bytes_limit)
    except Exception as exc:
        try:
            driver.close_handle(handle)
        except Exception:
            pass
        raise MemoryLimitError(f"{format_limit(bytes_limit)}: cannot set the command job limit: {_error_text(exc)}") from exc
    return CommandMemoryJob(driver, handle, bytes_limit)


class RlimitMemoryJob:
    """Non-Windows compatibility limit: per-process, not a command-tree job."""

    def __init__(self, bytes_limit: int) -> None:
        self.bytes_limit = bytes_limit

    def close(self) -> None:
        pass

    def peak_memory(self) -> None:
        return None


def _start_rlimit_limited(command: list[str], *, popen: Callable[..., Any],
                          bytes_limit: int, **kwargs: Any) -> MemoryStart:
    try:
        import resource
    except ImportError as exc:
        raise MemoryLimitError(f"{format_limit(bytes_limit)}: no memory-limit mechanism is available on this platform") from exc
    if not hasattr(resource, "RLIMIT_AS"):
        raise MemoryLimitError(f"{format_limit(bytes_limit)}: RLIMIT_AS is unavailable on this platform")
    caller_preexec = kwargs.pop("preexec_fn", None)

    def apply_limit() -> None:
        resource.setrlimit(resource.RLIMIT_AS, (bytes_limit, bytes_limit))
        if caller_preexec is not None:
            caller_preexec()

    try:
        process = popen(command, preexec_fn=apply_limit, **kwargs)
    except Exception as exc:
        raise MemoryLimitError(f"{format_limit(bytes_limit)}: command could not start under the per-process compatibility limit: {_error_text(exc)}") from exc
    return MemoryStart(process=process, job=RlimitMemoryJob(bytes_limit), pid=process.pid)


def resume_created_process(process: Any) -> None:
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


def start_memory_limited(command: list[str], *, driver: Any | None = None,
                         popen: Callable[..., Any] = subprocess.Popen,
                         resumer: Callable[[Any], None] = resume_created_process,
                         bytes_limit: int = MEMORY_LIMIT_BYTES,
                         **kwargs: Any) -> MemoryStart:
    if not command or any(not isinstance(part, str) or not part for part in command):
        raise ValueError("command must be a non-empty list of strings")
    if sys.platform != "win32" and driver is None:
        return _start_rlimit_limited(command, popen=popen, bytes_limit=bytes_limit, **kwargs)
    job = ensure_memory_job(driver=driver, bytes_limit=bytes_limit)
    process = None
    resumed = False
    try:
        flags = int(kwargs.pop("creationflags", 0) or 0)
        process = popen(command, creationflags=flags | CREATE_SUSPENDED, **kwargs)
        try:
            job.assign_pid(process.pid)
        except Exception as exc:
            raise MemoryLimitError(f"{format_limit(bytes_limit)}: command could not enter its memory job: {_error_text(exc)}") from exc
        try:
            resumer(process)
            resumed = True
        except Exception as exc:
            raise MemoryLimitError(f"{format_limit(bytes_limit)}: command could not be resumed safely: {_error_text(exc)}") from exc
        return MemoryStart(process=process, job=job, pid=process.pid)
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


MEMORY_FAILURE = re.compile(r"MemoryError|Array buffer allocation failed|OutOfMemory|out of memory|insufficient memory", re.IGNORECASE)


def memory_pressure_note(job: CommandMemoryJob, exit_code: int, output_text: str = "") -> str | None:
    if MEMORY_FAILURE.search(output_text):
        return f"{format_limit(job.bytes_limit)}: command could not allocate inside its memory limit"
    peak = job.peak_memory()
    if peak is None or peak < int(job.bytes_limit * 0.95):
        return None
    if exit_code != 0:
        return f"{format_limit(job.bytes_limit)}: command could not allocate inside its memory limit"
    return f"{format_limit(job.bytes_limit)}: command reached its memory limit; allocation failures inside it are caused by this limit"
