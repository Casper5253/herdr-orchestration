
from __future__ import annotations

import os
import subprocess
from pathlib import Path

from hx import spawn


def package_root() -> Path:
    return Path(__file__).resolve().parent.parent


def project_root() -> Path:
    env = os.environ.get("HX_PROJECT_ROOT")
    if env:
        return Path(env).resolve()
    try:
        out = spawn.check_output(
            ["git", "rev-parse", "--show-toplevel"],
            cwd=str(Path.cwd()),
            stderr=subprocess.DEVNULL,
            timeout=10,
        )
        root = out.decode("utf-8").strip()
        if root:
            return Path(root)
    except Exception:
        pass
    return Path.cwd()


def hx_dir() -> Path:
    return project_root() / ".hx"
