"""Coordinator identity and its one-week legacy alias window.

The coordinator role is ``sol-orch``; its display name is ``<team>-sol-orch``.
The old ``astra`` / ``dev-astra`` input resolves to that same live identity while
a durable activation state file proves an unexpired one-week window. Missing,
unreadable, malformed, mismatched or expired state never enables the alias.
"""

from __future__ import annotations

import datetime as dt
import json
import math
import os
import re
import tempfile
from pathlib import Path
from typing import Any

DEFAULT_ROLE = "sol-orch"
DEFAULT_ALIASES = ("astra",)
DEFAULT_WINDOW_SECONDS = 7 * 24 * 60 * 60
STATE_KIND = "hx-coordinator-alias"
STATE_NAME = "coordinator-alias.json"
_LABEL = re.compile(r"^[a-z0-9][a-z0-9-]*\Z")


def _config(policy: dict[str, Any] | None) -> dict[str, Any]:
    value = (policy or {}).get("coordinator")
    return value if isinstance(value, dict) else {}


def coordinator_role(policy: dict[str, Any] | None) -> str:
    role = str(_config(policy).get("role") or DEFAULT_ROLE)
    return role if _LABEL.fullmatch(role) else DEFAULT_ROLE


def coordinator_aliases(policy: dict[str, Any] | None) -> tuple[str, ...]:
    raw = _config(policy).get("aliases")
    if not isinstance(raw, list):
        return DEFAULT_ALIASES
    aliases = tuple(str(alias) for alias in raw
                    if isinstance(alias, str) and _LABEL.fullmatch(alias)
                    and alias != coordinator_role(policy))
    return aliases


def alias_window_seconds(policy: dict[str, Any] | None) -> int | None:
    raw = _config(policy).get("alias_window_seconds", DEFAULT_WINDOW_SECONDS)
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    if not math.isfinite(raw) or raw <= 0 or int(raw) != raw:
        return None
    return int(raw)


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _parse_instant(value: Any) -> dt.datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = dt.datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.astimezone(dt.timezone.utc) if parsed.tzinfo is not None else None


def state_path(path: Path | str | None = None) -> Path:
    if path is not None:
        return Path(path)
    override = os.environ.get("HX_COORDINATOR_ALIAS_PATH")
    if override:
        return Path(override)
    root = Path(os.environ.get("HX_STATE_DIR", Path.home() / ".herdr-team" / "state"))
    return root / STATE_NAME


def _read_state(path: Path) -> tuple[dict[str, Any] | None, str]:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None, "not-activated"
    except OSError:
        return None, "unreadable"
    try:
        data = json.loads(text)
    except ValueError:
        return None, "unreadable"
    return (data, "ok") if isinstance(data, dict) else (None, "unreadable")


def _write_state(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(data, handle, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        try:
            os.unlink(temporary)
        except OSError:
            pass


def alias_status(team: str, *, policy: dict[str, Any] | None = None,
                 now: dt.datetime | None = None, path: Path | str | None = None,
                 alias: str | None = None) -> dict[str, Any]:
    role = coordinator_role(policy)
    display = f"{team}-{role}"
    window = alias_window_seconds(policy)
    aliases = coordinator_aliases(policy)
    current = now or _now()
    if current.tzinfo is None:
        current = current.replace(tzinfo=dt.timezone.utc)
    current = current.astimezone(dt.timezone.utc)
    status: dict[str, Any] = {
        "team": team, "canonical_role": role, "canonical_name": display,
        "replacement": role, "display": display, "aliases": list(aliases),
        "active": False, "state": "not-activated", "activated_at": None,
        "expires_at": None, "notice": "",
    }
    if window is None:
        status["state"] = "config-invalid"
        status["notice"] = f"{role} alias window configuration is invalid; use {display}"
        return status
    if not team or not _LABEL.fullmatch(team):
        status["state"] = "invalid-team"
        status["notice"] = f"invalid team label; use {role}"
        return status
    data, state = _read_state(state_path(path))
    if state != "ok" or data is None:
        status["state"] = state
        status["notice"] = (
            f"{alias or (aliases[0] if aliases else 'astra')} is retired and replaced by "
            f"{display}; the one-week compatibility alias is not active "
            f"({state} activation evidence)")
        return status
    if (data.get("kind") != STATE_KIND or data.get("team") != team
            or data.get("canonical_role") != role
            or isinstance(data.get("window_seconds"), bool)
            or data.get("window_seconds") != window):
        status["state"] = "invalid"
        status["notice"] = (
            f"{alias or (aliases[0] if aliases else 'astra')} alias state is invalid for "
            f"{display}; fail closed and use {display}")
        return status
    recorded_aliases = data.get("aliases")
    if (not isinstance(recorded_aliases, list)
            or not all(isinstance(item, str) and _LABEL.fullmatch(item) for item in recorded_aliases)
            or not set(aliases).issubset(set(recorded_aliases))):
        status["state"] = "invalid"
        status["notice"] = f"alias activation does not cover the configured {role} aliases; use {display}"
        return status
    activated = _parse_instant(data.get("activated_at"))
    expires = _parse_instant(data.get("expires_at"))
    if (activated is None or expires is None or expires <= activated
            or abs((expires - activated).total_seconds() - window) > 1):
        status["state"] = "invalid"
        status["notice"] = f"alias activation timestamps are invalid; fail closed and use {display}"
        return status
    status["activated_at"] = activated.isoformat()
    status["expires_at"] = expires.isoformat()
    if current < activated:
        status["state"] = "before-start"
        status["notice"] = (
            f"{alias or (aliases[0] if aliases else 'astra')} alias for {display} starts at "
            f"{activated.isoformat()}; not active before activation")
        return status
    if current >= expires:
        status["state"] = "expired"
        status["notice"] = (
            f"{alias or (aliases[0] if aliases else 'astra')} alias for {display} expired at "
            f"{expires.isoformat()}; use {role}")
        return status
    status["active"] = True
    status["state"] = "active"
    status["notice"] = (
        f"{alias or (aliases[0] if aliases else 'astra')} is now {display}; "
        f"this compatibility alias expires at {expires.isoformat()}")
    return status


def activate_alias(team: str, *, policy: dict[str, Any] | None = None,
                   now: dt.datetime | None = None, path: Path | str | None = None,
                   activated_by: str | None = None) -> dict[str, Any]:
    role = coordinator_role(policy)
    window = alias_window_seconds(policy)
    aliases = coordinator_aliases(policy)
    if not team or not _LABEL.fullmatch(team):
        raise ValueError("alias activation needs a valid team label")
    if window is None:
        raise ValueError(f"coordinator alias window configuration is invalid for {role}")
    seats = (policy or {}).get("team_v1")
    if not isinstance(seats, dict) or role not in seats:
        raise ValueError(f"policy team_v1 does not define the canonical coordinator role {role}")
    duplicates = [alias for alias in aliases if alias in seats]
    if duplicates:
        raise ValueError(
            f"policy team_v1 still defines legacy alias identity {duplicates[0]}; "
            f"remove the duplicate and keep only {role}")
    current = now or _now()
    if current.tzinfo is None:
        current = current.replace(tzinfo=dt.timezone.utc)
    current = current.astimezone(dt.timezone.utc)
    target = state_path(path)
    existing, state = _read_state(target)
    if state != "not-activated":
        if state != "ok" or not isinstance(existing, dict):
            raise ValueError(
                f"existing alias activation evidence is {state} for {team}-{role}; "
                f"refusing to overwrite it; use {role} directly")
        probe = alias_status(team, policy=policy, now=current, path=target)
        if probe["active"]:
            return probe
        raise ValueError(
            f"existing alias activation evidence is {probe['state']} for {team}-{role}; "
            f"refusing to rewrite the original window; use {role} directly: {probe['notice']}")
    expires = current + dt.timedelta(seconds=window)
    data = {
        "kind": STATE_KIND,
        "team": team,
        "canonical_role": role,
        "aliases": list(aliases),
        "window_seconds": window,
        "activated_at": current.isoformat(),
        "expires_at": expires.isoformat(),
        "activated_by": activated_by,
    }
    _write_state(target, data)
    result = alias_status(team, policy=policy, now=current, path=target)
    if not result["active"]:
        raise ValueError(f"alias activation did not verify active for {team}-{role}: {result['notice']}")
    return result


def resolve_target(team: str, target: str, *, policy: dict[str, Any] | None = None,
                   now: dt.datetime | None = None, path: Path | str | None = None) -> tuple[str, str | None]:
    """Return the canonical role for an old coordinator alias, or the target unchanged."""
    role = coordinator_role(policy)
    prefix = f"{team}-"
    if target == role or target == f"{team}-{role}":
        return target, None
    if target.startswith(prefix):
        candidate = target[len(prefix):]
        canonical = role
        legacy = candidate
    elif prefix not in target and "-" not in target:
        candidate = target
        canonical = role
        legacy = target
    else:
        return target, None
    if legacy not in coordinator_aliases(policy):
        return target, None
    status = alias_status(team, policy=policy, now=now, path=path, alias=legacy)
    if not status["active"]:
        raise ValueError(status["notice"])
    return canonical, status["notice"]
