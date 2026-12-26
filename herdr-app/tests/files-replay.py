"""Run one Windows replay. Job accounting counts child processes, including Git shims."""
import ctypes as ct
from ctypes import wintypes as w
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time

root = Path(__file__).resolve().parents[1]
source = Path(sys.argv[1]).resolve(strict=True)
kernel = ct.WinDLL("kernel32", use_last_error=True)
kernel.CreateJobObjectW.restype = w.HANDLE
kernel.AssignProcessToJobObject.argtypes = [w.HANDLE, w.HANDLE]
kernel.QueryInformationJobObject.argtypes = [w.HANDLE, ct.c_int, ct.c_void_p, w.DWORD, ct.c_void_p]
kernel.CloseHandle.argtypes = [w.HANDLE]


class Accounting(ct.Structure):
    _fields_ = [(name, ct.c_int64) for name in ("user", "kernel", "period_user", "period_kernel")] + [
        (name, w.DWORD) for name in ("faults", "total", "active", "terminated")
    ]


def count(job):
    row = Accounting()
    for _ in range(120):
        if not kernel.QueryInformationJobObject(job, 1, ct.byref(row), ct.sizeof(row), None):
            raise ct.WinError(ct.get_last_error())
        if row.active == 1:
            return row.total
        time.sleep(0.025)
    raise RuntimeError(f"unsettled job: {row.active} active of {row.total} starts")


with tempfile.TemporaryDirectory(prefix="files-replay-", dir=root) as scratch:
    assert Path(scratch).resolve().parent == root
    with subprocess.Popen(["node", "tests/files-replay.mjs", source, scratch], cwd=root,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as host:
        try:
            assert host.stdout.readline().strip() == "ready"
            job = kernel.CreateJobObjectW(None, None)
            if not job or not kernel.AssignProcessToJobObject(job, int(host._handle)):
                raise ct.WinError(ct.get_last_error())
            try:
                for stage in ("warm", "measured"):
                    print("go", file=host.stdin, flush=True)
                    assert host.stdout.readline().strip() == stage
                    if stage == "warm":
                        before = count(job)
                starts = count(job) - before
                print("verify", file=host.stdin, flush=True)
                result = json.loads(host.stdout.readline())
                assert host.wait(timeout=5) == 0
                calls = result.pop("calls")
                assert starts >= len(calls) > 0
                print(json.dumps(dict(result, os_starts=starts, requests={k: calls.count(k) for k in set(calls)})))
            finally:
                kernel.CloseHandle(job)
        finally:
            host.stdin.close()