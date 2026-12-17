"""Seat policy shared by v1 roster checks, delivery and the board."""

import os
import re
import subprocess
from pathlib import Path
from collections.abc import Iterable
from typing import Any

from hx import cloud_worker, host


def v1_seats(policy: dict[str, Any], roles: Iterable[str]) -> dict[str, dict]:
    seats = policy.get("team_v1") or {}
    if {"astra", "sol1", "sol2", "cloud1", "cloud2"}.intersection(roles):
        return seats
    return {}


def state_dir() -> Path:
    return Path(os.environ.get("HX_STATE_DIR", Path.home() / ".herdr-team" / "state"))


def cloud_pane_problem(detected: host.Host, member: host.Member, spec: dict,
                      roster: dict[str, host.Member]) -> str | None:
    if not isinstance(detected, host.HcHost):
        return "cloud pane requires the Herdr app"
    address = member["address"]
    try:
        entry = next((row for row in cloud_worker.load_registry()["slots"]
                      if row["slot"].casefold() == spec["slot"].casefold()), {})
        if not cloud_worker._is_free(entry) or entry.get("status") == "unavailable":
            return f"slot {spec['slot']} requires a provisioned Free session"
        detail = detected._detail(address)
        foreground = detail.get("foreground") or {}
        argv = foreground.get("argv") or []
        if detail.get("state") != "live" or "--cloud" not in argv or host.argv_option(
                argv, "-r", "--resume") != entry["session_id"]:
            return f"pane must resume Free slot {spec['slot']}"
        parent = roster.get(f"{member['team']}-{spec['parent']}", {})
        if not parent or detail.get("parent") != parent.get("address"):
            return f"pane must be a child of {spec['parent']}"
        screen = detected.read_address(address, 12)
        if not any(re.match(r"^Cloud\s+\N{MIDDLE DOT}\s+Free\b", line.strip()) for line in screen.splitlines()):
            return "live pane does not show the Cloud Free footer"
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        return f"could not verify live Free slot {spec['slot']}"
    return None
