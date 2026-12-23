from __future__ import annotations

import json
from typing import Any

from hx import host, ledger, say_outbox, say_queue, say_receipts, usage

EXIT_FREE = 0
EXIT_NOT_FREE = 3
WAITING_STATES = frozenset({"pending", "queued-busy", "uncertain"})


def _empty_result(role: str) -> dict[str, Any]:
    return {
        "free": False,
        "role": role,
        "name": None,
        "reason": None,
        "address": None,
        "pid": None,
        "session": None,
        "status": None,
    }


def _refuse(result: dict[str, Any], reason: str) -> dict[str, Any]:
    result["free"] = False
    result["reason"] = reason
    return result


def _team_directories(root, team: str):
    for directory in sorted([*root.glob(f"{team}__*"), *root.glob(f"{team}-*")]):
        prefix = team + ("__" if directory.name.startswith(team + "__") else "-")
        role = directory.name.removeprefix(prefix)
        if not host.HC_LABEL.fullmatch(role):
            continue
        if directory.resolve() != directory or not directory.is_dir():
            continue
        yield directory


def _staged_message(record: dict[str, Any]) -> bool:
    if record.get("receipt") == "staged":
        return True
    note = record.get("note")
    if isinstance(note, str) and "staged" in note.lower():
        return True
    history = record.get("history")
    if isinstance(history, list):
        return any(isinstance(entry, dict) and entry.get("state") == "staged" for entry in history)
    return False


def _record_blocks_seat(record: dict[str, Any], member: host.Member,
                        roster: dict[str, host.Member]) -> str | None:
    target = record.get("target")
    if target not in (member["name"], member["role"]):
        return None
    state = say_outbox._record_state(record)
    staged = _staged_message(record)
    recorded_session = record.get("session_id")
    current_session = member.get("session_id")
    if recorded_session and current_session and recorded_session != current_session:
        return None
    if state == "uncertain":
        return "staged message" if staged else "uncertain message"
    if state not in WAITING_STATES:
        return None
    if say_queue._expired(record):
        return None
    if target in roster and say_queue.gone(record, roster):
        return None
    return "staged message" if staged else "queued brief waiting"


def _waiting_reason(team: str, member: host.Member,
                    roster: dict[str, host.Member]) -> str | None:
    for root in say_queue.roots(roster):
        index = say_queue.Index(root, team)
        for directory in _team_directories(root, team):
            seen = set()
            for path, record in index.queued(directory):
                seen.add(path)
                reason = _record_blocks_seat(record, member, roster)
                if reason:
                    return reason
            for path, record in say_outbox.directory_entries(directory):
                if path in seen or record is None:
                    continue
                if say_outbox._record_state(record) not in {"pending", "uncertain"}:
                    continue
                reason = _record_blocks_seat(record, member, roster)
                if reason:
                    return reason
    return None


def _lease_reason(name: str, session: str | None) -> str | None:
    try:
        leases = ledger.default_ledger()._load_leases()
    except (OSError, ValueError, TypeError):
        return "hx lease state unreadable"
    try:
        if ledger.key_stream_reason(leases, name, session) is not None:
            return "hx lease"
        sessions = leases.get("sessions", {})
        if isinstance(sessions, dict):
            for entry in sessions.values():
                if (isinstance(entry, dict) and entry.get("agent") == name
                        and entry.get("state") == "held"):
                    return "hx lease"
    except (AttributeError, TypeError, ValueError):
        return "hx lease state unreadable"
    return None


def inspect(role: str, *, detected: host.Host | None = None) -> dict[str, Any]:
    result = _empty_result(role)
    try:
        policy = usage.load_policy()
        prefix = usage.team_prefix(policy)
    except Exception:
        return _refuse(result, "cannot resolve team")
    team = prefix.removesuffix("-")
    if role.startswith(prefix):
        name = role
        role_token = role[len(prefix):]
    else:
        name = prefix + role
        role_token = role
    result["role"] = role_token
    result["name"] = name
    detected = detected or host.detect()
    if detected is None:
        return _refuse(result, "host unavailable")
    try:
        roster = detected.team(prefix)
    except Exception:
        return _refuse(result, "cannot read host")
    member = roster.get(name)
    if member is None:
        return _refuse(result, "seat not found")
    address = member.get("address")
    pid = member.get("pid")
    session = member.get("session_id")
    status = str(member.get("status") or "unknown")
    result["address"] = address or None
    result["pid"] = pid if isinstance(pid, int) and not isinstance(pid, bool) else None
    result["session"] = session or None
    result["status"] = status
    if not address or result["pid"] is None:
        return _refuse(result, "cannot read terminal")
    if status == "working":
        return _refuse(result, "working")
    if status == "blocked":
        return _refuse(result, "blocked")
    if status not in host.SETTLED:
        return _refuse(result, f"status {status}")
    kind = str(member.get("kind") or "")
    if kind not in host._COMPOSER_KINDS:
        return _refuse(result, "cannot read provider")
    try:
        screen, staged = say_receipts._read_composer(detected, name, kind)
    except Exception:
        return _refuse(result, "cannot read screen")
    if staged is None:
        return _refuse(result, "cannot read screen")
    if host._composer_working(screen, kind):
        return _refuse(result, "working")
    if not host._composer_empty(staged, kind):
        return _refuse(result, "composer has text")
    lease = _lease_reason(name, result["session"])
    if lease:
        return _refuse(result, lease)
    try:
        waiting = _waiting_reason(team, member, roster)
    except Exception:
        return _refuse(result, "cannot read queue")
    if waiting:
        return _refuse(result, waiting)
    result["free"] = True
    return result


def format_plain(result: dict[str, Any]) -> str:
    name = result.get("name") or result.get("role") or "seat"
    if result.get("free"):
        session = result.get("session") or "none"
        return f"free {name} address={result.get('address')} pid={result.get('pid')} session={session}"
    return f"not free {name}: {result.get('reason')}"


def command(role: str, *, as_json: bool = False) -> int:
    result = inspect(role)
    if as_json:
        print(json.dumps(result, sort_keys=True))
    else:
        print(format_plain(result))
    return EXIT_FREE if result["free"] else EXIT_NOT_FREE
