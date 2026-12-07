"""Start a background program without attaching it to the caller's streams."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys

from hx import spawn


def _is_store_python(path: str) -> bool:
    return any(part.casefold() == "windowsapps" for part in Path(path).parts)


def _python_executable(command: str) -> str:
    non_store_path = os.pathsep.join(
        entry for entry in os.get_exec_path() if not _is_store_python(entry)
    )
    preferred = shutil.which(command, path=non_store_path)
    if preferred and not _is_store_python(preferred):
        return preferred
    if sys.executable and not _is_store_python(sys.executable):
        return sys.executable
    return shutil.which(command) or command


def command(argv: list[str]) -> int:
    if argv[:1] == ["--"]:
        argv = argv[1:]
    if not argv:
        raise ValueError("usage: hx bg -- <command> [args...]")

    options = {}
    if sys.platform == "win32":
        from hx import windows_job

        if argv[0].casefold() in ("python", "python.exe"):
            argv = [_python_executable(argv[0]), *argv[1:]]
        job = os.environ.get(windows_job.RUN_JOB_ENV)
        if job:
            windows_job.join_current_process(job)
        options["creationflags"] = subprocess.CREATE_NO_WINDOW
    else:
        options["start_new_session"] = True

    process = spawn.Popen(
        argv,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
        **options,
    )
    print(process.pid, flush=True)
    return 0
