#!/usr/bin/env python3
"""Offline advisory handoff checker for synthetic team snapshots.

This tool is deliberately read-only and single-purpose.  It does not query hc,
terminals, providers, Jotarium, ledgers, environment variables or the network;
it performs no dispatch and no writes.  The caller must construct an offline JSON
snapshot.  The result is advisory plain text, not proof of live state.

Input contract (one JSON object):

    {
      "snapshot_time": "2026-12-21T10:00:00+00:00",
      "terminals": [
        {"address": "pane-1", "name": "dev-cloud1", "state": "live",
         "status": {"app": "cloud1", "state": "idle"}, "turn": 7,
         "parent": {"name": "dev-lead"}}
      ],
      "assignments": [
        {"task_id": "Q-100", "worker": "dev-cloud1", "owner": "dev-sol1",
         "lead": "dev-astra", "assignment_id": "a-100", "generation": 2,
         "state": "completed",
         "completion": {"state": "confirmed", "task_id": "Q-100",
                        "worker": "dev-cloud1", "assignment_id": "a-100",
                        "generation": 2, "turn": 7,
                        "reported_at": "2026-12-21T09:59:30+00:00"},
         "successor": null, "parked": null}
      ]
    }

Assignment rows describe current facts only, at most one distinct row per
worker.  `owner` is the accountable pod lead and `lead` is the optional
overseeing lead.  Cloud1/Cloud2 ownership must be Sol1/Sol2 respectively;
OpenCode active/completed rows require `claimed: true` as an explicit current
claim.  `state` is `active`, `completed` or `parked`; a malformed state on an
otherwise identifiable row is `UNKNOWN`, never a handoff.  Terminal rows for
Cloud1, Cloud2 and OpenCode are in scope even when no assignment row exists:
the checker reports missing current assignment evidence as `UNKNOWN` rather
than a clean board.  Lead and pod-lead terminal rows are unrelated seats and
are ignored.  Terminal identity prefers `name`, then `address`; exact duplicate
terminal rows are deduplicated and conflicting identity rows are ambiguous.

Generation and turn markers must be exact nonnegative JSON integers.  Booleans,
floats, null, lists, objects and negative values are malformed even when Python
equality would otherwise collapse them to the valid integer.  Completion evidence
is current only when it is explicitly `confirmed`, exactly matches task/worker/
assignment/generation and current terminal turn, and `reported_at` is within
the staleness threshold of `snapshot_time`.  A successor
state of `queued` or `accepted` is an explicit current fact supplied by the
caller.  Transport-like states (`sent`, `staged`, `pending`, `uncertain`,
`unconfirmed`) are never pickup evidence.  Parked rows require
`parked: {"current": true, ...}`; unclaimed OpenCode rows may omit owner/lead.
Current parked evidence on an active or completed row is contradictory and
never overrides that task evidence; malformed parked evidence is `UNKNOWN`.

Output is one uppercase status line per distinct worker, sorted by worker:
`HANDOFF`, `SUCCESSOR`, `ACTIVE`, `PARKED` or `UNKNOWN`, followed only by
identity fields and static action/reason text.  Extra input fields, including
report bodies and message payloads, are ignored and never printed.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import sys
from pathlib import Path
from typing import Any


class InputError(ValueError):
    """The supplied offline snapshot is structurally invalid."""


_ACTIVE_TOKENS = {"active", "busy", "running", "thinking", "working"}
_IDLE_TOKENS = {"complete", "completed", "done", "finished", "idle"}
_DEAD_TOKENS = {"closed", "dead", "exited", "missing"}
_TRANSPORT_SUCCESSOR_STATES = {"sent", "staged", "pending", "uncertain", "unconfirmed"}
_ROLE_OWNERS = {"cloud1": "sol1", "cloud2": "sol2"}


def _parse_time(value: Any) -> dt.datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed


def _token(value: Any, field: str, *, required: bool = True) -> str | None:
    if value is None and not required:
        return None
    if not isinstance(value, str) or not value or any(char.isspace() for char in value):
        raise InputError(f"{field} must be a nonempty whitespace-free string")
    if len(value) > 160:
        raise InputError(f"{field} is too long")
    return value


def _role(value: str | None) -> str | None:
    if value is None:
        return None
    lowered = value.lower()
    return lowered[4:] if lowered.startswith("dev-") else lowered


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def _exact_nonnegative_int(value: Any) -> bool:
    return type(value) is int and value >= 0


def _validate_row(row: Any, index: int) -> dict[str, Any]:
    if not isinstance(row, dict):
        raise InputError(f"assignments[{index}] must be an object")
    row = dict(row)
    for key in ("task_id", "worker", "assignment_id"):
        _token(row.get(key), f"assignments[{index}].{key}")
    generation = row.get("generation")
    if not _exact_nonnegative_int(generation):
        raise InputError(f"assignments[{index}].generation must be a nonnegative integer")
    state = row.get("state")
    state_valid = isinstance(state, str) and state in {"active", "completed", "parked"}
    if not state_valid:
        row["_malformed_state"] = True
    owner_required = state_valid and not (state == "parked" and row.get("owner") is None)
    _token(row.get("owner"), f"assignments[{index}].owner", required=owner_required)
    _token(row.get("lead"), f"assignments[{index}].lead", required=False)
    if "claimed" in row and not isinstance(row["claimed"], bool):
        raise InputError(f"assignments[{index}].claimed must be boolean")
    return row


def _validate_snapshot(data: Any) -> tuple[dt.datetime, list[dict[str, Any]], list[dict[str, Any]]]:
    if not isinstance(data, dict):
        raise InputError("snapshot root must be an object")
    snapshot_time = _parse_time(data.get("snapshot_time"))
    if snapshot_time is None:
        raise InputError("snapshot_time must be an ISO timestamp with a timezone")
    terminals = data.get("terminals")
    assignments = data.get("assignments")
    if not isinstance(terminals, list) or not isinstance(assignments, list):
        raise InputError("terminals and assignments must be lists")
    for index, terminal in enumerate(terminals):
        if not isinstance(terminal, dict):
            raise InputError(f"terminals[{index}] must be an object")
    rows = [_validate_row(row, index) for index, row in enumerate(assignments)]
    return snapshot_time, terminals, rows


def _status_token(terminal: dict[str, Any]) -> str | None:
    status = terminal.get("status")
    raw: Any = None
    if isinstance(status, dict):
        raw = status.get("state", status.get("status"))
    elif isinstance(status, str):
        raw = status
    if isinstance(raw, str):
        return raw.lower()
    return None


def _terminal_condition(terminal: dict[str, Any]) -> str:
    tokens = set()
    state = terminal.get("state")
    if isinstance(state, str):
        tokens.add(state.lower())
    app = _status_token(terminal)
    if app:
        tokens.add(app)
    if tokens & _DEAD_TOKENS:
        return "unknown"
    if tokens & _ACTIVE_TOKENS and tokens & _IDLE_TOKENS:
        return "unknown"
    if tokens & _ACTIVE_TOKENS:
        return "active"
    if tokens & _IDLE_TOKENS:
        return "idle"
    return "unknown"


def _matching_terminal(terminals: list[dict[str, Any]], worker: str) -> tuple[dict[str, Any] | None, str | None]:
    matches = [
        terminal for terminal in terminals
        if terminal.get("name") == worker or terminal.get("address") == worker
    ]
    unique = {_canonical(match): match for match in matches}
    if not unique:
        return None, "missing-terminal"
    if len(unique) > 1:
        return None, "ambiguous-terminal-rows"
    return next(iter(unique.values())), None


def _line(status: str, row: dict[str, Any] | None, worker: str, fields: list[tuple[str, str]]) -> str:
    parts = [status, f"worker={worker}"]
    if row is not None:
        if row.get("owner") is not None:
            parts.append(f"owner={row['owner']}")
        if row.get("lead") is not None:
            parts.append(f"lead={row['lead']}")
    parts.extend(f"{key}={value}" for key, value in fields)
    return " ".join(parts)


def _unknown(row: dict[str, Any], reason: str) -> str:
    return _line("UNKNOWN", row, row["worker"], [("task", row["task_id"]), ("reason", reason)])


def _completion_problem(
    row: dict[str, Any],
    terminal: dict[str, Any],
    snapshot_time: dt.datetime,
    stale_seconds: float,
) -> str | None:
    comp = row.get("completion")
    if comp is None:
        return "missing-completion-evidence"
    if not isinstance(comp, dict):
        return "malformed-completion-evidence"
    if comp.get("state") != "confirmed":
        return "completion-unconfirmed"
    identity_keys = ("task_id", "worker", "assignment_id")
    if any(comp.get(key) != row.get(key) for key in identity_keys):
        return "completion-identity-mismatch"
    if not _exact_nonnegative_int(comp.get("generation")) or comp.get("generation") != row.get("generation"):
        return "completion-identity-mismatch"
    terminal_turn = terminal.get("turn")
    if not _exact_nonnegative_int(terminal_turn) or not _exact_nonnegative_int(comp.get("turn")):
        return "completion-turn-mismatch"
    if comp.get("turn") != terminal_turn:
        return "completion-turn-mismatch"
    reported = _parse_time(comp.get("reported_at"))
    if reported is None:
        return "completion-stale"
    age = (snapshot_time - reported).total_seconds()
    if age < 0 or age > stale_seconds:
        return "completion-stale"
    return None


def _ownership_problem(row: dict[str, Any]) -> str | None:
    worker_role = _role(row["worker"])
    expected = _ROLE_OWNERS.get(worker_role or "")
    if expected is not None and _role(row.get("owner")) != expected:
        return "ownership-mismatch"
    if worker_role in {"opencode", "deepseek"} and row["state"] != "parked" and row.get("claimed") is not True:
        return "missing-current-claim"
    return None


def _successor_lines(row: dict[str, Any]) -> list[str]:
    successor = row.get("successor")
    base = [("completed", row["task_id"])]
    if successor is None:
        return [_line("HANDOFF", row, row["worker"], base + [("action", "assign next approved queued work or ask owner to select next unit")])]
    if not isinstance(successor, dict):
        return [_unknown(row, "invalid-successor-evidence")]
    successor_task = successor.get("task_id")
    successor_state = successor.get("state")
    if not isinstance(successor_task, str) or not successor_task or any(char.isspace() for char in successor_task):
        return [_unknown(row, "invalid-successor-evidence")]
    if successor_task == row["task_id"]:
        return [_unknown(row, "invalid-successor-evidence")]
    if not isinstance(successor_state, str):
        return [_unknown(row, "invalid-successor-evidence")]
    detail = base + [("successor", successor_task)]
    if successor_state == "queued":
        return [_line("SUCCESSOR", row, row["worker"], detail + [("state", "queued"), ("action", "owner confirm and dispatch through the established tool")])]
    if successor_state == "accepted":
        return [_line("SUCCESSOR", row, row["worker"], detail + [("state", "accepted"), ("action", "await pickup or current work; do not treat as unassigned")])]
    if successor_state in _TRANSPORT_SUCCESSOR_STATES:
        return [_unknown(row, "successor-transport-unconfirmed-inspect-receipt-recipient-before-retry")]
    return [_unknown(row, "invalid-successor-evidence")]


def _parked_marker(row: dict[str, Any]) -> str:
    parked = row.get("parked")
    if parked is None:
        return "none"
    if not isinstance(parked, dict) or "current" not in parked or not isinstance(parked.get("current"), bool):
        return "malformed"
    return "current" if parked["current"] else "not-current"


def _evaluate_row(
    row: dict[str, Any],
    terminals: list[dict[str, Any]],
    snapshot_time: dt.datetime,
    stale_seconds: float,
) -> list[str]:
    if row.get("_malformed_state") is True:
        return [_unknown(row, "malformed-assignment-state")]
    ownership = _ownership_problem(row)
    if ownership:
        return [_unknown(row, ownership)]
    parked_marker = _parked_marker(row)
    if row["state"] != "parked":
        if parked_marker == "current":
            return [_unknown(row, "parked-status-contradicted")]
        if parked_marker == "malformed":
            return [_unknown(row, "malformed-parked-evidence")]
    terminal, terminal_problem = _matching_terminal(terminals, row["worker"])
    if terminal_problem:
        return [_unknown(row, terminal_problem)]
    assert terminal is not None
    condition = _terminal_condition(terminal)
    if condition == "unknown":
        return [_unknown(row, "terminal-state-unknown")]

    if row["state"] == "active":
        completion = row.get("completion")
        if isinstance(completion, dict) and completion.get("state") == "confirmed":
            return [_unknown(row, "contradictory-active-completion-evidence")]
        if condition != "active":
            return [_unknown(row, "active-assignment-but-pane-not-working")]
        return [_line("ACTIVE", row, row["worker"], [("task", row["task_id"]), ("reason", "current-assignment-active")])]

    if row["state"] == "parked":
        parked = row.get("parked")
        if not isinstance(parked, dict) or parked.get("current") is not True:
            return [_unknown(row, "missing-current-parked-evidence")]
        if row.get("completion") is not None or row.get("successor") is not None or condition == "active":
            return [_unknown(row, "parked-status-contradicted")]
        return [_line("PARKED", None, row["worker"], [("reason", "deliberately-parked-no-action")])]

    if condition != "idle":
        return [_unknown(row, "completed-assignment-but-pane-not-idle")]
    completion_problem = _completion_problem(row, terminal, snapshot_time, stale_seconds)
    if completion_problem:
        return [_unknown(row, completion_problem)]
    return _successor_lines(row)


def _terminal_identity(terminal: dict[str, Any]) -> str | None:
    for key in ("name", "address"):
        value = terminal.get(key)
        if isinstance(value, str) and value and not any(char.isspace() for char in value):
            return value
    return None


def _in_scope_terminal_worker(identity: str) -> bool:
    return _role(identity) in {"cloud1", "cloud2", "opencode", "deepseek"}


def _inferred_owner(identity: str) -> str | None:
    role = _role(identity)
    if role == "cloud1":
        return "dev-sol1"
    if role == "cloud2":
        return "dev-sol2"
    return None


def _terminal_groups(terminals: list[dict[str, Any]]) -> dict[str, dict[str, dict[str, Any]]]:
    groups: dict[str, dict[str, dict[str, Any]]] = {}
    for terminal in terminals:
        identity = _terminal_identity(terminal)
        if identity is None or not _in_scope_terminal_worker(identity):
            continue
        groups.setdefault(identity, {})[_canonical(terminal)] = terminal
    return groups


def _terminal_covered_by_row(terminal: dict[str, Any], worker: str) -> bool:
    return terminal.get("name") == worker or terminal.get("address") == worker


def _missing_assignment_line(worker: str, reason: str) -> str:
    owner = _inferred_owner(worker)
    row = {"owner": owner, "lead": None} if owner else None
    return _line("UNKNOWN", row, worker, [("reason", reason)])


def evaluate_snapshot(data: dict[str, Any], stale_seconds: float = 3600) -> list[str]:
    """Evaluate a synthetic offline snapshot and return deterministic plain lines."""
    if isinstance(stale_seconds, bool) or not isinstance(stale_seconds, (int, float)) or not math.isfinite(stale_seconds) or stale_seconds < 0:
        raise InputError("stale_seconds must be a nonnegative number")
    snapshot_time, terminals, rows = _validate_snapshot(data)
    grouped: dict[str, dict[str, dict[str, Any]]] = {}
    for row in rows:
        grouped.setdefault(row["worker"], {})[_canonical(row)] = row

    terminal_groups = _terminal_groups(terminals)
    covered_terminal_workers: set[str] = set()
    for row in rows:
        for worker, entries in terminal_groups.items():
            if any(_terminal_covered_by_row(terminal, row["worker"]) for terminal in entries.values()):
                covered_terminal_workers.add(worker)

    missing_workers = {
        worker: entries for worker, entries in terminal_groups.items()
        if worker not in covered_terminal_workers
    }
    lines: list[str] = []
    for worker in sorted(set(grouped) | set(missing_workers)):
        if worker in grouped:
            unique_rows = list(grouped[worker].values())
            if len(unique_rows) > 1:
                tasks = "+".join(sorted({row["task_id"] for row in unique_rows}))
                lines.append(_line("UNKNOWN", None, worker, [("task", tasks), ("reason", "conflicting-current-records")]))
                continue
            lines.extend(_evaluate_row(unique_rows[0], terminals, snapshot_time, float(stale_seconds)))
            continue
        entries = missing_workers[worker]
        if len(entries) > 1:
            lines.append(_missing_assignment_line(worker, "ambiguous-terminal-rows"))
        else:
            lines.append(_missing_assignment_line(worker, "missing-current-assignment-evidence"))
    return lines or ["OK no-actionable-handoffs"]


def load_snapshot(path: str) -> dict[str, Any]:
    try:
        if path == "-":
            text = sys.stdin.read()
        else:
            text = Path(path).read_text(encoding="utf-8")
    except OSError as exc:
        raise InputError(f"cannot read snapshot: {exc.strerror or exc}") from exc
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise InputError(f"snapshot is not valid JSON at line {exc.lineno} column {exc.colno}") from exc


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Evaluate one explicit offline synthetic handoff snapshot; no dispatch, no writes, no live state access.",
        epilog="Required root keys: snapshot_time, terminals, assignments. See module docstring for the exact input contract and limits.",
    )
    parser.add_argument("snapshot", help="offline JSON snapshot path, or '-' for stdin")
    parser.add_argument("--stale-seconds", type=float, default=3600.0, help="maximum completion report age (default: 3600)")
    args = parser.parse_args(argv)
    try:
        lines = evaluate_snapshot(load_snapshot(args.snapshot), stale_seconds=args.stale_seconds)
    except InputError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    for line in lines:
        print(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
