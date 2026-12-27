
from __future__ import annotations

import ntpath
import subprocess

import pytest

from hx import spawn

WINDOWS_FLAGS = hasattr(subprocess, "CREATE_NO_WINDOW")
requires_windows_flags = pytest.mark.skipif(
    not WINDOWS_FLAGS, reason="console window flags exist on Windows only")


def recorded_run(monkeypatch):
    calls = []

    def fake(*args, **kwargs):
        calls.append(kwargs)
        return subprocess.CompletedProcess(args, 0)

    monkeypatch.setattr(spawn.subprocess, "run", fake)
    return calls


@requires_windows_flags
def test_no_console_adds_create_no_window_and_devnull_stdin(monkeypatch):
    monkeypatch.setattr(spawn, "_no_console", lambda: True)
    calls = recorded_run(monkeypatch)

    spawn.run(["hc", "ls", "--json"], capture_output=True, timeout=30)

    assert calls[0]["creationflags"] == subprocess.CREATE_NO_WINDOW
    assert calls[0]["stdin"] == subprocess.DEVNULL
    assert calls[0]["timeout"] == 30


def test_a_console_parent_leaves_kwargs_untouched(monkeypatch):
    monkeypatch.setattr(spawn, "_no_console", lambda: False)
    calls = recorded_run(monkeypatch)

    spawn.run(["hc", "ls", "--json"], capture_output=True)

    assert "creationflags" not in calls[0]
    assert "stdin" not in calls[0]


def test_off_windows_there_is_no_console_to_hide(monkeypatch):
    monkeypatch.setattr(spawn.os, "name", "posix")
    calls = recorded_run(monkeypatch)

    spawn.run(["hc", "ls", "--json"], capture_output=True)

    assert "creationflags" not in calls[0]
    assert "stdin" not in calls[0]


@requires_windows_flags
def test_callers_own_stdin_and_creationflags_win(monkeypatch):
    monkeypatch.setattr(spawn, "_no_console", lambda: True)
    calls = recorded_run(monkeypatch)

    spawn.run(["x"], stdin=None,
              creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)

    assert calls[0]["stdin"] is None
    assert calls[0]["creationflags"] == (
        subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW)


@requires_windows_flags
def test_check_output_and_popen_share_the_adjustment(monkeypatch):
    monkeypatch.setattr(spawn, "_no_console", lambda: True)
    out_calls = []
    monkeypatch.setattr(spawn.subprocess, "check_output",
                        lambda *a, **kw: out_calls.append(kw) or b"")
    popen_calls = []
    monkeypatch.setattr(spawn.subprocess, "Popen",
                        lambda *a, **kw: popen_calls.append(kw) or object())

    spawn.check_output(["git", "status"], stderr=subprocess.DEVNULL)
    spawn.Popen(["hc", "ls"], stdout=subprocess.PIPE)

    assert out_calls[0]["creationflags"] == subprocess.CREATE_NO_WINDOW
    assert out_calls[0]["stdin"] == subprocess.DEVNULL
    assert popen_calls[0]["creationflags"] == subprocess.CREATE_NO_WINDOW
    assert popen_calls[0]["stdin"] == subprocess.DEVNULL


def test_real_detection_matches_getconsolewindow():
    if spawn.os.name != "nt":
        pytest.skip("Windows-only check")
    import ctypes
    attached = bool(ctypes.windll.kernel32.GetConsoleWindow())
    assert spawn._no_console() is (not attached)
    kwargs = spawn._hidden_console({"capture_output": True})
    assert ("creationflags" in kwargs) is (not attached)


SYNTHETIC_DETACHED_PROCESS = 0x00000008
SYNTHETIC_CREATE_NO_WINDOW = 0x08000000
SYNTHETIC_CREATE_NEW_PROCESS_GROUP = 0x00000200


def hidden_windows(monkeypatch):
    monkeypatch.setattr(spawn, "_no_console", lambda: True)
    monkeypatch.setattr(spawn.subprocess, "DETACHED_PROCESS",
                        SYNTHETIC_DETACHED_PROCESS, raising=False)
    monkeypatch.setattr(spawn.subprocess, "CREATE_NO_WINDOW",
                        SYNTHETIC_CREATE_NO_WINDOW, raising=False)
    monkeypatch.setattr(spawn.os.path, "basename", ntpath.basename)


def recording_run(monkeypatch, *, result=None, error=None):
    calls = []

    def fake(*args, **kwargs):
        calls.append((args, dict(kwargs)))
        if error is not None:
            raise error
        return result if result is not None else subprocess.CompletedProcess(args, 0)

    monkeypatch.setattr(spawn.subprocess, "run", fake)
    return calls


@pytest.mark.parametrize("argv", [
    ["hc", "get", "t13m", "--json"],
    ("hc", "get", "t13m", "--json"),
    [r"C:\tools\hc.exe", "get", "t13m", "--json"],
    ["C:/tools/HC.EXE", "get", "t0", "--json"],
    ["/opt/bin/Hc", "get", "tzz9", "--json"],
])
def test_hidden_parent_captured_lookup_uses_detached_process(monkeypatch, argv):
    hidden_windows(monkeypatch)
    result = subprocess.CompletedProcess(argv, 0, stdout=b"out", stderr=b"err")
    calls = recording_run(monkeypatch, result=result)

    returned = spawn.run(argv, capture_output=True, timeout=7, text=True)

    assert returned is result
    assert len(calls) == 1
    args, kwargs = calls[0]
    assert args == (argv,)
    assert kwargs["creationflags"] == SYNTHETIC_DETACHED_PROCESS
    assert kwargs["creationflags"] != SYNTHETIC_CREATE_NO_WINDOW
    assert kwargs["stdin"] == subprocess.DEVNULL
    assert kwargs["capture_output"] is True
    assert kwargs["timeout"] == 7
    assert kwargs["text"] is True
    assert result.stdout == b"out" and result.stderr == b"err"


@pytest.mark.parametrize("argv", [
    "hc get t13m --json",
    ["hc", "get", "t13m"],
    ["hc", "get", "t13m", "--json", "extra"],
    ["hc", "show", "t13m", "--json"],
    ["hc", "get", "T13M", "--json"],
    ["hc", "get", "x13m", "--json"],
    ["hc", "get", "t13_m", "--json"],
    ["hc.bat", "get", "t13m", "--json"],
    ["xhc.exe", "get", "t13m", "--json"],
])
def test_nonmatching_lookup_shapes_keep_original_hidden_console(monkeypatch, argv):
    hidden_windows(monkeypatch)
    calls = recording_run(monkeypatch)

    spawn.run(argv, capture_output=True, timeout=3)

    _args, kwargs = calls[0]
    assert kwargs["creationflags"] == SYNTHETIC_CREATE_NO_WINDOW
    assert kwargs["stdin"] == subprocess.DEVNULL
    assert kwargs["capture_output"] is True
    assert kwargs["timeout"] == 3


@pytest.mark.parametrize("extra", [
    {},
    {"capture_output": False},
    {"capture_output": True, "shell": True},
    {"capture_output": True, "executable": "hc"},
])
def test_lookup_shape_exclusions_keep_original_hidden_console(monkeypatch, extra):
    hidden_windows(monkeypatch)
    calls = recording_run(monkeypatch)
    argv = ["hc", "get", "t13m", "--json"]

    spawn.run(argv, **extra)

    _args, kwargs = calls[0]
    assert kwargs["creationflags"] == SYNTHETIC_CREATE_NO_WINDOW
    assert kwargs["stdin"] == subprocess.DEVNULL
    for key, value in extra.items():
        assert kwargs[key] == value


@pytest.mark.parametrize("kwargs,expected_stdin", [
    ({"stdin": None}, None),
    ({"stdin": subprocess.PIPE}, subprocess.PIPE),
    ({"input": None}, "absent"),
    ({"input": b""}, "absent"),
])
def test_lookup_explicit_stdin_or_input_wins_in_fallback(monkeypatch, kwargs, expected_stdin):
    hidden_windows(monkeypatch)
    calls = recording_run(monkeypatch)
    argv = ["hc", "get", "t13m", "--json"]

    spawn.run(argv, capture_output=True, **kwargs)

    _args, observed = calls[0]
    assert observed["creationflags"] == SYNTHETIC_CREATE_NO_WINDOW
    if expected_stdin == "absent":
        assert "stdin" not in observed
    else:
        assert observed["stdin"] == expected_stdin
    for key, value in kwargs.items():
        assert observed[key] == value


def test_lookup_caller_creationflags_are_preserved_in_fallback(monkeypatch):
    hidden_windows(monkeypatch)
    calls = recording_run(monkeypatch)
    argv = ["hc", "get", "t13m", "--json"]

    spawn.run(argv, capture_output=True,
              creationflags=SYNTHETIC_CREATE_NEW_PROCESS_GROUP)

    _args, kwargs = calls[0]
    assert kwargs["creationflags"] == (
        SYNTHETIC_CREATE_NEW_PROCESS_GROUP | SYNTHETIC_CREATE_NO_WINDOW)
    assert kwargs["stdin"] == subprocess.DEVNULL


def test_extra_positional_argument_prevents_lookup_special_case(monkeypatch):
    hidden_windows(monkeypatch)
    calls = recording_run(monkeypatch)
    argv = ["hc", "get", "t13m", "--json"]

    spawn.run(argv, "extra", capture_output=True)

    _args, kwargs = calls[0]
    assert kwargs["creationflags"] == SYNTHETIC_CREATE_NO_WINDOW
    assert kwargs["stdin"] == subprocess.DEVNULL


def test_hidden_lookup_result_and_errors_propagate(monkeypatch):
    hidden_windows(monkeypatch)
    argv = ("hc.exe", "get", "t13m", "--json")
    result = subprocess.CompletedProcess(argv, 0, stdout=b"stdout", stderr=b"stderr")
    recording_run(monkeypatch, result=result)

    assert spawn.run(argv, capture_output=True, timeout=11) is result

    error = subprocess.TimeoutExpired(cmd=argv, timeout=11)
    recording_run(monkeypatch, error=error)
    with pytest.raises(subprocess.TimeoutExpired) as raised:
        spawn.run(argv, capture_output=True, timeout=11)
    assert raised.value is error


def test_check_output_and_popen_do_not_use_lookup_detached_process(monkeypatch):
    hidden_windows(monkeypatch)
    argv = ["hc", "get", "t13m", "--json"]
    out_calls = []
    popen_calls = []
    monkeypatch.setattr(spawn.subprocess, "check_output",
                        lambda *args, **kwargs: out_calls.append((args, dict(kwargs))) or b"out")
    monkeypatch.setattr(spawn.subprocess, "Popen",
                        lambda *args, **kwargs: popen_calls.append((args, dict(kwargs))) or object())

    assert spawn.check_output(argv, timeout=5) == b"out"
    spawn.Popen(argv, stdout=subprocess.PIPE)

    for _args, kwargs in (out_calls[0], popen_calls[0]):
        assert kwargs["creationflags"] == SYNTHETIC_CREATE_NO_WINDOW
        assert kwargs["creationflags"] != SYNTHETIC_DETACHED_PROCESS
        assert kwargs["stdin"] == subprocess.DEVNULL


def test_hidden_parent_console_leaves_exact_lookup_untouched(monkeypatch):
    calls = recording_run(monkeypatch)
    monkeypatch.setattr(spawn, "_no_console", lambda: False)
    argv = ["hc", "get", "t13m", "--json"]

    spawn.run(argv, capture_output=True)

    _args, kwargs = calls[0]
    assert "creationflags" not in kwargs
    assert "stdin" not in kwargs


def test_posix_leaves_exact_lookup_untouched(monkeypatch):
    calls = recording_run(monkeypatch)
    monkeypatch.setattr(spawn.os, "name", "posix")
    argv = ["hc", "get", "t13m", "--json"]

    spawn.run(argv, capture_output=True)

    _args, kwargs = calls[0]
    assert "creationflags" not in kwargs
    assert "stdin" not in kwargs
