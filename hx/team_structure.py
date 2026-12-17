"""Seat policy shared by v1 roster checks, delivery and the board."""

import os
from pathlib import Path
from collections.abc import Iterable
from typing import Any


def v1_seats(policy: dict[str, Any], roles: Iterable[str]) -> dict[str, dict]:
    seats = policy.get("team_v1") or {}
    if {"astra", "sol1", "sol2", "cloud1", "cloud2"}.intersection(roles):
        return seats
    return {}


def state_dir() -> Path:
    return Path(os.environ.get("HX_STATE_DIR", Path.home() / ".herdr-team" / "state"))
