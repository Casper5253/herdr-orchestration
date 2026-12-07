"""Own the full lifetime of a Windows headless worker."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from contextlib import contextmanager, suppress
import os
import subprocess
import sys
from threading import Lock, Thread
from typing import Any, Iterator
from uuid import uuid4

from hx import spawn


# Hold the worker at the pipe until the parent has assigned this process to
# the job. A parent that dies before assignment sends EOF instead of a start.
_BOOTSTRAP = """
import subprocess
import sys

if sys.stdin.read(1) != '1':
    sys.exit(1)
try:
    code = subprocess.call(sys.argv[1:], stdin=subprocess.DEVNULL,
                           creationflags=subprocess.CREATE_NO_WINDOW)
except OSError as exc:
    print(exc, file=sys.stderr)
    sys.exit(1)
sys.exit(code - 2**32 if code >= 2**31 else code)
"""

_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
_JOB_OBJECT_ASSIGN_PROCESS = 0x0001
_JOB_OBJECT_QUERY = 0x0004
_PROCESS_SET_QUOTA = 0x0100
_PROCESS_TERMINATE = 0x0001
RUN_JOB_ENV = "HX_RUN_JOB"


class _BasicLimits(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    ]


class _ExtendedLimits(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _BasicLimits),
        ("IoInfo", ctypes.c_uint64 * 6),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


def _api(dll, name, result, *args):
    function = getattr(dll, name)
    function.restype = result
    function.argtypes = args
    return function


def _checked(value):
    if not value:
        raise ctypes.WinError(ctypes.get_last_error())
    return value


class _Job:
    def __init__(self) -> None:
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        create = _api(kernel, "CreateJobObjectW", wintypes.HANDLE, ctypes.c_void_p, wintypes.LPCWSTR)
        configure = _api(kernel, "SetInformationJobObject", wintypes.BOOL, wintypes.HANDLE,
                         ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
        self._open_process = _api(kernel, "OpenProcess", wintypes.HANDLE, wintypes.DWORD,
                                  wintypes.BOOL, wintypes.DWORD)
        self._assign = _api(kernel, "AssignProcessToJobObject", wintypes.BOOL,
                            wintypes.HANDLE, wintypes.HANDLE)
        self._close = _api(kernel, "CloseHandle", wintypes.BOOL, wintypes.HANDLE)

        self._lock = Lock()
        self.name = f"Local\\hx-run-{uuid4().hex}"
        self._handle = _checked(create(None, self.name))
        try:
            limits = _ExtendedLimits()
            limits.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            _checked(configure(self._handle, _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
                               ctypes.byref(limits), ctypes.sizeof(limits)))
        except BaseException:
            self.close()
            raise

    def assign(self, pid: int) -> None:
        process = _checked(self._open_process(_PROCESS_SET_QUOTA | _PROCESS_TERMINATE, False, pid))
        try:
            _checked(self._assign(self._handle, process))
        finally:
            self._close(process)

    def close(self) -> None:
        with self._lock:
            if self._handle is not None:
                _checked(self._close(self._handle))
                self._handle = None


def join_current_process(name: str) -> None:
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    open_job = _api(kernel, "OpenJobObjectW", wintypes.HANDLE, wintypes.DWORD,
                    wintypes.BOOL, wintypes.LPCWSTR)
    current_process = _api(kernel, "GetCurrentProcess", wintypes.HANDLE)
    contains = _api(kernel, "IsProcessInJob", wintypes.BOOL, wintypes.HANDLE,
                    wintypes.HANDLE, ctypes.POINTER(wintypes.BOOL))
    assign = _api(kernel, "AssignProcessToJobObject", wintypes.BOOL,
                  wintypes.HANDLE, wintypes.HANDLE)
    close = _api(kernel, "CloseHandle", wintypes.BOOL, wintypes.HANDLE)

    job = _checked(open_job(_JOB_OBJECT_ASSIGN_PROCESS | _JOB_OBJECT_QUERY, False, name))
    try:
        process = current_process()
        belongs = wintypes.BOOL()
        _checked(contains(process, job, ctypes.byref(belongs)))
        if not belongs.value:
            _checked(assign(job, process))
    finally:
        _checked(close(job))


def _reap_descendants(proc: subprocess.Popen[str], job: _Job) -> None:
    # A descendant may still hold one of the capture pipes after the worker exits.
    proc.wait()
    job.close()


@contextmanager
def launch(
    cmd: list[str], *, env: dict[str, str] | None = None, **kwargs: Any
) -> Iterator[tuple[subprocess.Popen[str], _Job]]:
    job = _Job()
    try:
        proc = spawn.Popen(
            [sys.executable, "-I", "-c", _BOOTSTRAP, *cmd],
            stdin=subprocess.PIPE,
            creationflags=subprocess.CREATE_NO_WINDOW,
            env={**(os.environ if env is None else env), RUN_JOB_ENV: job.name},
            **kwargs,
        )
        try:
            job.assign(proc.pid)
            Thread(target=_reap_descendants, args=(proc, job), daemon=True).start()
            assert proc.stdin is not None
            proc.stdin.write("1")
            proc.stdin.flush()
            yield proc, job
        finally:
            job.close()
            for pipe in (proc.stdin, proc.stdout, proc.stderr):
                if pipe is not None:
                    pipe.close()
            with suppress(subprocess.TimeoutExpired):
                proc.wait(timeout=2.0)
    finally:
        job.close()
