"""hx.spawn: the one helper every hx subprocess goes through.

On Windows a console-mode child inherits its parent's console. A parent that
has none — pythonw.exe, a scheduled task running a GUI binary — makes the
child allocate a fresh console window: the flashing windows seen when
`hx team stalls` ran under pythonw (Q-854), one per `hc` call, where a
blocked one could hold the run. Every subprocess entry point in hx routes
through here so `CREATE_NO_WINDOW` and a NUL stdin apply exactly when the
parent has no console to give; a child started with no stdin argument would
otherwise inherit an invalid handle. With a console, or off Windows, these
are plain subprocess calls.
"""

from __future__ import annotations

import os
import re
import subprocess
from typing import Any


def _no_console() -> bool:
    """True when this process has no console a child could inherit.

    Only Windows distinguishes: GetConsoleWindow() answers the attached
    console's handle, NULL for pythonw.exe and other GUI parents. POSIX has
    no per-process console window, so there is never anything to hide.
    """
    if os.name != "nt":
        return False
    try:
        import ctypes
        return not ctypes.windll.kernel32.GetConsoleWindow()
    except Exception:
        return False


def _hidden_console(kwargs: dict[str, Any]) -> dict[str, Any]:
    """Popen kwargs plus the no-console adjustments, when there is no console.

    CREATE_NO_WINDOW keeps the child from allocating a fresh window;
    stdin=DEVNULL keeps it off an invalid inherited handle, a common block
    under pythonw. A caller's own stdin and creationflags always win.
    """
    if not _no_console():
        return kwargs
    return _with_hidden_flags(kwargs)


def _with_hidden_flags(kwargs: dict[str, Any]) -> dict[str, Any]:
    flags = kwargs.get("creationflags") or 0
    kwargs["creationflags"] = flags | subprocess.CREATE_NO_WINDOW
    if "stdin" not in kwargs and "input" not in kwargs:
        kwargs["stdin"] = subprocess.DEVNULL
    return kwargs


def run(*args: Any, **kwargs: Any) -> subprocess.CompletedProcess:
    if _no_console():
        # A captured terminal lookup needs its pipes, never a new console.
        argv = args[0] if len(args) == 1 else None
        if (isinstance(argv, (list, tuple)) and len(argv) == 4
                and isinstance(argv[0], str) and os.path.basename(argv[0]).casefold() in ("hc", "hc.exe")
                and argv[1] == "get" and isinstance(argv[2], str)
                and re.fullmatch(r"t[a-z0-9]+", argv[2]) and argv[3] == "--json"
                and kwargs.get("capture_output") is True and not kwargs.get("shell")
                and "stdin" not in kwargs and "input" not in kwargs
                and not kwargs.get("creationflags") and not kwargs.get("executable")):
            kwargs.update(creationflags=subprocess.DETACHED_PROCESS, stdin=subprocess.DEVNULL)
        else:
            kwargs = _with_hidden_flags(kwargs)
    return subprocess.run(*args, **kwargs)


def check_output(*args: Any, **kwargs: Any) -> bytes:
    return subprocess.check_output(*args, **_hidden_console(kwargs))


def Popen(*args: Any, **kwargs: Any) -> subprocess.Popen:
    return subprocess.Popen(*args, **_hidden_console(kwargs))
