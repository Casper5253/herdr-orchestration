"""Process-tree resident memory for the v1 team."""

import datetime as dt
import json
import os
import sys
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from time import time

from hx import host, ledger, team_structure, usage


@dataclass(frozen=True)
class Process:
    parent: int
    started: float
    resident_bytes: int


def _windows_processes() -> dict[int, Process]:
    import ctypes as c
    from ctypes import wintypes as w

    class Counters(c.Structure):
        _fields_ = [("size", w.DWORD), ("faults", w.DWORD)] + [
            (name, c.c_size_t) for name in (
                "peak", "working_set", "peak_paged", "paged", "peak_nonpaged",
                "nonpaged", "pagefile", "peak_pagefile",
            )
        ]

    kernel = c.WinDLL("kernel32")
    kernel.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
    kernel.OpenProcess.restype = w.HANDLE
    kernel.CloseHandle.argtypes = [w.HANDLE]
    kernel.GetProcessTimes.argtypes = [w.HANDLE] + [c.POINTER(w.FILETIME)] * 4
    kernel.K32GetProcessMemoryInfo.argtypes = [w.HANDLE, c.POINTER(Counters), w.DWORD]
    processes = {}
    snapshot_at = time()
    for pid, parent in host._windows_process_parents().items():
        handle = kernel.OpenProcess(0x1000, False, pid)
        if not handle:
            continue
        try:
            created, exited, system, user = (w.FILETIME() for _ in range(4))
            counters = Counters()
            counters.size = c.sizeof(counters)
            if not kernel.GetProcessTimes(handle, c.byref(created), c.byref(exited),
                                          c.byref(system), c.byref(user)):
                continue
            ticks = (created.dwHighDateTime << 32) + created.dwLowDateTime
            started = (ticks - 116444736000000000) / 10000000
            if started <= snapshot_at and kernel.K32GetProcessMemoryInfo(
                    handle, c.byref(counters), counters.size):
                processes[pid] = Process(parent, started, counters.working_set)
        finally:
            kernel.CloseHandle(handle)
    return processes


def _linux_processes() -> dict[int, Process]:
    try:
        boot = next(int(line.split()[1]) for line in Path("/proc/stat").read_text().splitlines()
                    if line.startswith("btime "))
        page_size = os.sysconf("SC_PAGE_SIZE")
        ticks = os.sysconf("SC_CLK_TCK")
    except (OSError, StopIteration, ValueError):
        return {}
    processes = {}
    for entry in Path("/proc").iterdir():
        if not entry.name.isdecimal():
            continue
        try:
            fields = (entry / "stat").read_text().rpartition(")")[2].split()
            processes[int(entry.name)] = Process(
                int(fields[1]), boot + int(fields[19]) / ticks, int(fields[21]) * page_size)
        except (OSError, ValueError, IndexError):
            continue
    return processes


def _snapshot() -> dict[int, Process]:
    try:
        if sys.platform.startswith("win"):
            return _windows_processes()
        if sys.platform.startswith("linux"):
            return _linux_processes()
    except (OSError, AttributeError):
        pass
    return {}


def seat_memory(seats: list[dict], processes: dict[int, Process]) -> dict[str, int | None]:
    children = defaultdict(list)
    for pid, process in processes.items():
        parent = processes.get(process.parent)
        if parent and process.started > parent.started:
            children[process.parent].append(pid)

    roots = {seat.get("pid") for seat in seats}
    totals = {}
    for seat in seats:
        pid = seat.get("pid")
        root = processes.get(pid)
        created_ms = seat.get("created_ms")
        if root is None or (isinstance(created_ms, (int, float)) and root.started < created_ms / 1000 - 2):
            totals[seat["name"]] = None
            continue
        total = root.resident_bytes
        pending = list(children[pid])
        while pending:
            child = pending.pop()
            if child not in roots:
                total += processes[child].resident_bytes
                pending.extend(children[child])
        totals[seat["name"]] = total
    return totals


def record(source: str, team: str, seats: list[dict]) -> dict:
    sample = {
        "at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "source": source,
        "team": team,
        "free_gb": usage.free_memory_gb(),
        "seat_bytes": seat_memory(seats, _snapshot()),
    }
    path = team_structure.state_dir() / "seat-memory.jsonl"
    try:
        with ledger.LeaseLock(path.with_suffix(".lock")):
            with path.open("a", encoding="utf-8") as rows:
                rows.write(json.dumps(sample) + "\n")
    except (OSError, ledger.LockTimeout):
        print("hx: could not append seat RAM telemetry", file=sys.stderr)
    return sample
