from __future__ import annotations

from contextlib import contextmanager
import os
from pathlib import Path
import subprocess
import sys
from threading import Event, Thread

import pytest

from hx import bg, ocrun

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows background launch")
ROOT = Path(__file__).resolve().parents[1]
BG_COMMAND = [
    sys.executable, "-m", "hx", "bg", "--", "python", "-c",
    "import sys,time; print('child stdout'); print('child stderr', file=sys.stderr); time.sleep(20)",
]


def test_bg_prefers_a_python_exe_outside_windowsapps(tmp_path, monkeypatch):
    store = tmp_path / "WindowsApps"
    desktop = tmp_path / "CPython"
    for directory in (store, desktop):
        directory.mkdir()
        (directory / "python.exe").touch()
    monkeypatch.setenv("PATH", os.pathsep.join((str(store), str(desktop))))
    monkeypatch.chdir(tmp_path)

    assert Path(bg._python_executable("python")) == desktop / "python.exe"


def _windows() -> dict[int, tuple[int, str]]:
    import ctypes
    from ctypes import wintypes

    user = ctypes.WinDLL("user32", use_last_error=True)
    callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user.EnumWindows.argtypes = (callback, wintypes.LPARAM)
    user.IsWindowVisible.argtypes = (wintypes.HWND,)
    user.GetClassNameW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
    user.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
    found = {}

    @callback
    def record(hwnd, _):
        if user.IsWindowVisible(hwnd):
            owner = wintypes.DWORD()
            name = ctypes.create_unicode_buffer(256)
            user.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
            user.GetClassNameW(hwnd, name, len(name))
            found[hwnd] = owner.value, name.value
        return True

    if not user.EnumWindows(record, 0):
        raise ctypes.WinError(ctypes.get_last_error())
    return found


@contextmanager
def _watch_windows():
    before = _windows()
    during = {}
    stop = Event()

    def sample():
        while not stop.is_set():
            during.update(_windows())
            stop.wait(0.025)

    monitor = Thread(target=sample)
    monitor.start()
    try:
        yield before, during
    finally:
        stop.set()
        monitor.join()


def test_bg_cli_starts_hidden_without_inheriting_capture_pipes():
    import _winapi

    env = dict(os.environ)
    env.pop("HX_RUN_JOB", None)
    with _watch_windows() as (before, during):
        result = subprocess.run(BG_COMMAND, cwd=ROOT, env=env, capture_output=True,
                                text=True, check=True, timeout=10,
                                creationflags=subprocess.CREATE_NO_WINDOW)
        pid = int(result.stdout.strip())
        process = _winapi.OpenProcess(0x100001, False, pid)
        try:
            assert _winapi.WaitForSingleObject(process, 1000) == _winapi.WAIT_TIMEOUT
            assert result.stderr == ""
        finally:
            _winapi.TerminateProcess(process, 1)
            _winapi.WaitForSingleObject(process, 2000)
            _winapi.CloseHandle(process)
    after = _windows()
    added = {hwnd: value for hwnd, value in (during | after).items() if hwnd not in before}
    print(f"pid={pid} before={sorted(before)} during={sorted(during)} after={sorted(after)} new={added}")
    assert not any(
        owner == pid or class_name in {"ConsoleWindowClass", "CASCADIA_HOSTING_WINDOW_CLASS"}
        for owner, class_name in added.values()
    )


def test_bg_started_by_headless_worker_is_reaped():
    import _winapi

    worker = """
import os
import subprocess
import sys

assert os.environ["HX_RUN_JOB"].startswith("Local\\\\hx-run-")
pid = subprocess.check_output(sys.argv[1:], text=True)
print(pid.strip(), flush=True)
"""
    code, out, err, timed_out, terminated = ocrun.execute(
        [sys.executable, "-c", worker, *BG_COMMAND], ROOT, 10,
    )
    assert (code, err, timed_out, terminated) == (0, "", False, True)
    pid = int(out.strip())
    try:
        process = _winapi.OpenProcess(0x100001, False, pid)
    except OSError as exc:
        assert exc.winerror == 87
        print(f"job closed and pid={pid} was gone")
    else:
        try:
            status = _winapi.WaitForSingleObject(process, 2000)
            if status == _winapi.WAIT_TIMEOUT:
                _winapi.TerminateProcess(process, 1)
            assert status == _winapi.WAIT_OBJECT_0
            print(f"job closed and pid={pid} exited")
        finally:
            _winapi.CloseHandle(process)
