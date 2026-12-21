"""Pure adapter from captured source facts to the offline handoff checker shape.

`build_snapshot(source, clock=..., freshness_seconds=...)` is deterministic and
side-effect free: it reads no files, environment, terminals, network or wall
clock, mutates nothing and returns a checker-compatible dictionary plus a
`rejections` list.  `clock` and all dates must be timezone-aware ISO strings or
`datetime` instances.

Source schemas actually inspected in this repository:

* roster/terminal rows are `hx.host.Member`-like captures.  The adapter accepts
  genuine `name`, `address` (or raw hc `pane_id`), `status` (or raw
  `agent_status`), exact integer `turn`, optional lifecycle `state`/
  `lifecycle`, optional numeric `created_ms`, `session_id` and integer `pid`.  Presence of a row is roster evidence only;
  idle/turn are never completion evidence.
* outbox/receipt records have delivery states, timestamps and private `body` /
  `text`.  They can prove transport only and are not accepted as completion
  authority.  This adapter therefore does not consume report paths, receipt
  states, message bodies or report content.
* no inspected live schema supplies authoritative current assignment identity,
  owner, assignment generation, terminal turn binding or explicit task success.
  Those facts require the explicit capture records below.

Explicit new capture inputs are JSON-like objects in `source`:

```
{
  "captured_at": ISO_TIME,
  "roster": [Member-like rows],
  "assignments": [{
    "task_id", "worker", "owner", "lead", "assignment_id", "generation",
    "state", "assigned_at", "captured_at", "terminal_name",
    "terminal_address", "terminal_created_ms", "terminal_turn",
    conditional "terminal_session_id"/"terminal_pid" when roster supplies them,
    optional "claimed" and parked metadata; successor evidence is not supported
  }],
  "completions": [{
    "state": "confirmed" or "success", "task_id", "worker", "owner",
    "assignment_id", "generation", "turn", "reported_at", "captured_at",
    "terminal_name", "terminal_address", "terminal_created_ms",
    "terminal_turn", conditional "terminal_session_id"/"terminal_pid"
  }]
}
```

The gaps are deliberate: current live roster/outbox evidence cannot by itself
assert current assignment or completion.  Idle, turn advancement, report path,
sent/staged receipt, missing active task or absence of a record never becomes
completion.  Rejected records produce fixed reason codes and safe identity
references only; malformed private text is never copied.
"""

from __future__ import annotations

import datetime as dt
import json
import math
from typing import Any


_ASSIGNMENT_REQUIRED = (
    "task_id", "worker", "assignment_id", "generation", "state", "assigned_at", "captured_at",
    "terminal_name", "terminal_address", "terminal_created_ms", "terminal_turn",
)
_COMPLETION_REQUIRED = (
    "task_id", "worker", "owner", "assignment_id", "generation", "turn",
    "reported_at", "captured_at", "terminal_name", "terminal_address",
    "terminal_created_ms", "terminal_turn",
)


def _parse_time(value: Any) -> dt.datetime | None:
    if isinstance(value, dt.datetime):
        parsed = value
    elif isinstance(value, str):
        try:
            parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    return parsed if parsed.tzinfo is not None and parsed.utcoffset() is not None else None


def _iso(value: dt.datetime) -> str:
    return value.astimezone(dt.timezone.utc).isoformat()


def _token(value: Any) -> bool:
    return isinstance(value, str) and bool(value) and not any(char.isspace() for char in value)


def _int(value: Any) -> bool:
    return type(value) is int and value >= 0


def _number(value: Any) -> bool:
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def _positive_number(value: Any) -> bool:
    return type(value) in (int, float) and math.isfinite(value) and value > 0


def _canonical(value: Any) -> str | None:
    try:
        return json.dumps(value, sort_keys=True, separators=(",", ":"))
    except (TypeError, ValueError):
        return None


def _role(identity: Any) -> str | None:
    if not isinstance(identity, str) or not identity:
        return None
    return identity.rsplit("-", 1)[-1]


def _rejection(rows: list[dict[str, Any]], code: str, scope: str, *, index: Any = None,
               worker: Any = None, task_id: Any = None, assignment_id: Any = None) -> None:
    row: dict[str, Any] = {"code": code, "scope": scope}
    if type(index) is int and index >= 0:
        row["index"] = index
    for key, value in (("worker", worker), ("task_id", task_id), ("assignment_id", assignment_id)):
        if _token(value):
            row[key] = value
    rows.append(row)


def _terminal_parts(row: dict[str, Any]) -> tuple[Any, Any]:
    return row.get("name"), row.get("address", row.get("pane_id"))


def _incarnation_extras_match(raw: dict[str, Any], terminal: dict[str, Any]) -> bool:
    for capture_key, roster_key in (("terminal_session_id", "session_id"), ("terminal_pid", "pid")):
        expected = terminal.get(roster_key)
        supplied = raw.get(capture_key)
        if expected is None:
            if supplied is not None:
                return False
        elif supplied != expected:
            return False
    return True


def _valid_status(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    lowered = value.lower()
    return lowered if lowered in {"idle", "working", "done", "blocked", "error", "unknown"} else None


def _lifecycle_status_contradiction(lifecycle: str | None, status: str) -> bool:
    return lifecycle == "active" and status in {"idle", "done"}


def _normalize_roster_row(raw: Any) -> tuple[dict[str, Any] | None, str | None]:
    if not isinstance(raw, dict):
        return None, "malformed-roster-row"
    name = raw.get("name")
    address_present = "address" in raw
    pane_present = "pane_id" in raw
    address = raw.get("address")
    pane_id = raw.get("pane_id")
    if address_present and not _token(address):
        return None, "malformed-roster-row"
    if pane_present and not _token(pane_id):
        return None, "malformed-roster-row"
    if address_present and pane_present and address != pane_id:
        return None, "terminal-address-contradiction"
    address = address if address_present else pane_id
    if not (_token(name) and _token(address) and _int(raw.get("turn"))):
        return None, "malformed-roster-row"

    status_forms = []
    for key in ("status", "agent_status"):
        if key in raw:
            valid = _valid_status(raw.get(key))
            if valid is None:
                return None, "malformed-roster-row"
            status_forms.append(valid)
    if not status_forms:
        return None, "malformed-roster-row"
    if len(set(status_forms)) != 1:
        return None, "terminal-status-contradiction"
    status = status_forms[0]

    lifecycle_forms = []
    for key in ("state", "lifecycle"):
        if key in raw:
            lifecycle = raw.get(key)
            if not isinstance(lifecycle, str) or not lifecycle or any(char.isspace() for char in lifecycle):
                return None, "invalid-terminal-lifecycle"
            lifecycle = lifecycle.lower()
            if lifecycle in {"dead", "closed", "exited", "missing"}:
                return None, "invalid-terminal-lifecycle"
            if lifecycle not in {"live", "open", "active"}:
                return None, "invalid-terminal-lifecycle"
            lifecycle_forms.append(lifecycle)
    if len(set(lifecycle_forms)) > 1:
        return None, "terminal-lifecycle-contradiction"

    row: dict[str, Any] = {
        "name": name,
        "address": address,
        "status": status,
        "turn": raw.get("turn"),
        "created_ms": raw.get("created_ms"),
    }
    if lifecycle_forms:
        row["lifecycle"] = lifecycle_forms[0]
    if row["created_ms"] is not None and not _positive_number(row["created_ms"]):
        return None, "malformed-roster-row"
    session = raw.get("session_id")
    if session is not None:
        if not _token(session):
            return None, "malformed-roster-row"
        row["session_id"] = session
    pid = raw.get("pid")
    if pid is not None:
        if type(pid) is not int or pid <= 0:
            return None, "malformed-roster-row"
        row["pid"] = pid
    return row, None


def _identity_graph(rows: list[dict[str, Any]]) -> tuple[dict[str, dict[str, Any]], set[str], list[set[str]]]:
    parent: dict[str, str] = {}

    def find(alias: str) -> str:
        parent.setdefault(alias, alias)
        while parent[alias] != alias:
            parent[alias] = parent[parent[alias]]
            alias = parent[alias]
        return alias

    def union(left: str, right: str) -> None:
        left_root, right_root = find(left), find(right)
        if left_root != right_root:
            parent[right_root] = left_root

    entries = []
    for row in rows:
        aliases = [row["name"]] if row["name"] != row["address"] else [row["name"]]
        if row["address"] not in aliases:
            aliases.append(row["address"])
        for alias in aliases:
            parent.setdefault(alias, alias)
        for alias in aliases[1:]:
            union(aliases[0], alias)
        entries.append((row, aliases))

    components: dict[str, dict[str, Any]] = {}
    for row, aliases in entries:
        component = components.setdefault(find(aliases[0]), {"aliases": set(), "rows": {}})
        component["aliases"].update(aliases)
        component["rows"][_canonical(row)] = row

    unique: dict[str, dict[str, Any]] = {}
    bad: set[str] = set()
    bad_components: list[set[str]] = []
    for component in components.values():
        aliases = set(component["aliases"])
        rows_by_key = component["rows"]
        if len(rows_by_key) != 1:
            bad.update(aliases)
            bad_components.append(aliases)
            continue
        row = next(iter(rows_by_key.values()))
        canonical = row["name"]
        record = {"canonical": canonical, "row": row}
        for alias in aliases:
            unique[alias] = record
    return unique, bad, bad_components


def _fresh(value: dt.datetime, clock: dt.datetime, freshness: float) -> bool:
    age = (clock - value).total_seconds()
    return 0 <= age <= freshness


def _creation_after(created_ms: Any, moment: dt.datetime) -> bool:
    return _positive_number(created_ms) and created_ms > moment.timestamp() * 1000


def _bad_alias_reason(bad_aliases: dict[str, str], *aliases: Any) -> str | None:
    matched = [bad_aliases[alias] for alias in aliases if alias in bad_aliases]
    if not matched:
        return None
    if "conflicting-roster-identity" in matched:
        return "conflicting-roster-identity"
    return matched[0]


def _validate_assignment(raw: Any, index: int, terminals: dict[str, dict[str, Any]], bad_aliases: dict[str, str],
                         capture: dt.datetime, clock: dt.datetime, freshness: float,
                         rejections: list[dict[str, Any]]) -> dict[str, Any] | None:
    if not isinstance(raw, dict) or any(key not in raw for key in _ASSIGNMENT_REQUIRED):
        _rejection(rejections, "malformed-assignment-record", "assignment", index=index)
        return None
    if (not all(_token(raw.get(key)) for key in ("task_id", "worker", "assignment_id", "terminal_name", "terminal_address"))
            or not _int(raw.get("generation")) or not isinstance(raw.get("state"), str) or raw.get("state") not in {"active", "completed", "parked"}
            or not _int(raw.get("terminal_turn")) or not _positive_number(raw.get("terminal_created_ms"))
            or ("claimed" in raw and not isinstance(raw.get("claimed"), bool))):
        _rejection(rejections, "malformed-assignment-record", "assignment", index=index,
                   worker=raw.get("worker"), task_id=raw.get("task_id"), assignment_id=raw.get("assignment_id"))
        return None
    if raw.get("owner") is None and raw.get("state") != "parked":
        _rejection(rejections, "malformed-assignment-record", "assignment", index=index,
                   worker=raw.get("worker"), task_id=raw.get("task_id"), assignment_id=raw.get("assignment_id"))
        return None
    if raw.get("owner") is not None and not _token(raw.get("owner")):
        _rejection(rejections, "malformed-assignment-record", "assignment", index=index,
                   worker=raw.get("worker"), task_id=raw.get("task_id"), assignment_id=raw.get("assignment_id"))
        return None
    if raw.get("lead") is not None and not _token(raw.get("lead")):
        _rejection(rejections, "malformed-assignment-record", "assignment", index=index,
                   worker=raw.get("worker"), task_id=raw.get("task_id"), assignment_id=raw.get("assignment_id"))
        return None
    if raw.get("successor") is not None:
        _rejection(rejections, "unsupported-successor-evidence", "assignment", index=index,
                   worker=raw.get("worker"), task_id=raw.get("task_id"), assignment_id=raw.get("assignment_id"))
        return None
    parked = raw.get("parked")
    if parked is not None and (not isinstance(parked, dict) or not isinstance(parked.get("current"), bool)):
        _rejection(rejections, "malformed-parked-evidence", "assignment", index=index,
                   worker=raw.get("worker"), task_id=raw.get("task_id"), assignment_id=raw.get("assignment_id"))
        return None
    if raw["state"] != "parked" and isinstance(parked, dict) and parked.get("current") is True:
        _rejection(rejections, "parked-status-contradicted", "assignment", index=index,
                   worker=raw.get("worker"), task_id=raw.get("task_id"), assignment_id=raw.get("assignment_id"))
        return None
    assigned = _parse_time(raw.get("assigned_at"))
    captured = _parse_time(raw.get("captured_at"))
    if assigned is None or captured is None:
        _rejection(rejections, "malformed-assignment-record", "assignment", index=index,
                   worker=raw.get("worker"), task_id=raw.get("task_id"), assignment_id=raw.get("assignment_id"))
        return None
    if _creation_after(raw.get("terminal_created_ms"), assigned):
        _rejection(rejections, "future-terminal-incarnation", "assignment", index=index,
                   worker=raw.get("worker"), task_id=raw.get("task_id"), assignment_id=raw.get("assignment_id"))
        return None
    if captured > clock:
        code = "future-assignment-capture"
    elif not _fresh(captured, clock, freshness):
        code = "stale-assignment-capture"
    elif captured < assigned:
        code = "assignment-capture-before-assignment"
    elif captured > capture:
        code = "assignment-capture-after-source-capture"
    else:
        code = None
    if code:
        _rejection(rejections, code, "assignment", index=index, worker=raw.get("worker"),
                   task_id=raw.get("task_id"), assignment_id=raw.get("assignment_id"))
        return None
    alias_problem = _bad_alias_reason(bad_aliases, raw["worker"], raw["terminal_name"], raw["terminal_address"])
    if alias_problem:
        _rejection(rejections, alias_problem, "assignment", index=index,
                   worker=raw.get("worker"), task_id=raw.get("task_id"), assignment_id=raw.get("assignment_id"))
        return None
    resolved = terminals.get(raw["worker"])
    resolved_name = terminals.get(raw["terminal_name"])
    resolved_address = terminals.get(raw["terminal_address"])
    if resolved is None or resolved_name is None or resolved_address is None:
        _rejection(rejections, "missing-terminal-evidence", "assignment", index=index,
                   worker=raw.get("worker"), task_id=raw.get("task_id"), assignment_id=raw.get("assignment_id"))
        return None
    canonical = resolved["canonical"]
    if resolved_name["canonical"] != canonical or resolved_address["canonical"] != canonical:
        _rejection(rejections, "terminal-identity-mismatch", "assignment", index=index,
                   worker=canonical, task_id=raw.get("task_id"), assignment_id=raw.get("assignment_id"))
        return None
    terminal = resolved["row"]
    if (raw["terminal_name"] != terminal["name"] or raw["terminal_address"] != terminal["address"]
            or raw["terminal_created_ms"] != terminal.get("created_ms")
            or raw["terminal_turn"] != terminal["turn"]
            or not _incarnation_extras_match(raw, terminal)):
        _rejection(rejections, "terminal-incarnation-mismatch", "assignment", index=index,
                   worker=canonical, task_id=raw.get("task_id"), assignment_id=raw.get("assignment_id"))
        return None
    role = _role(canonical)
    expected = {"cloud1": "sol1", "cloud2": "sol2"}.get(role)
    if role not in {"cloud1", "cloud2", "opencode", "deepseek"}:
        _rejection(rejections, "unsupported-worker-role", "assignment", index=index,
                   worker=canonical, task_id=raw.get("task_id"), assignment_id=raw.get("assignment_id"))
        return None
    if expected is not None and _role(raw.get("owner")) != expected:
        _rejection(rejections, "ownership-mismatch", "assignment", index=index,
                   worker=canonical, task_id=raw.get("task_id"), assignment_id=raw.get("assignment_id"))
        return None
    if role in {"opencode", "deepseek"} and raw["state"] != "parked" and raw.get("claimed") is not True:
        _rejection(rejections, "missing-current-claim", "assignment", index=index,
                   worker=canonical, task_id=raw.get("task_id"), assignment_id=raw.get("assignment_id"))
        return None

    row: dict[str, Any] = {
        "task_id": raw["task_id"],
        "worker": canonical,
        "owner": raw.get("owner"),
        "lead": raw.get("lead"),
        "assignment_id": raw["assignment_id"],
        "generation": raw["generation"],
        "state": raw["state"],
        "completion": None,
        "successor": None,
        "parked": ({"current": parked["current"]} if isinstance(parked, dict) else None),
    }
    if "claimed" in raw:
        row["claimed"] = raw["claimed"]
    identity = {
        "row": row,
        "worker": canonical,
        "assigned_at": assigned,
        "captured_at": captured,
        "terminal": dict(terminal),
        "index": index,
    }
    key_data = dict(row)
    key_data.update({
        "assigned_at": _iso(assigned),
        "terminal": terminal,
    })
    identity["key"] = _canonical(key_data)
    return identity


def _validate_completion(raw: Any, index: int, terminals: dict[str, dict[str, Any]], bad_aliases: dict[str, str],
                         capture: dt.datetime, clock: dt.datetime, freshness: float,
                         rejections: list[dict[str, Any]]) -> dict[str, Any] | None:
    if not isinstance(raw, dict) or any(key not in raw for key in _COMPLETION_REQUIRED):
        _rejection(rejections, "malformed-completion-record", "completion", index=index)
        return None
    if (not all(_token(raw.get(key)) for key in ("task_id", "worker", "owner", "assignment_id", "terminal_name", "terminal_address"))
            or not _int(raw.get("generation")) or not _int(raw.get("turn")) or not _int(raw.get("terminal_turn"))
            or raw.get("turn") != raw.get("terminal_turn") or not _positive_number(raw.get("terminal_created_ms"))):
        _rejection(rejections, "malformed-completion-record", "completion", index=index,
                   worker=raw.get("worker"), task_id=raw.get("task_id"), assignment_id=raw.get("assignment_id"))
        return None
    reported = _parse_time(raw.get("reported_at"))
    captured = _parse_time(raw.get("captured_at"))
    if reported is None or captured is None:
        _rejection(rejections, "malformed-completion-record", "completion", index=index,
                   worker=raw.get("worker"), task_id=raw.get("task_id"), assignment_id=raw.get("assignment_id"))
        return None
    if _creation_after(raw.get("terminal_created_ms"), reported):
        _rejection(rejections, "future-terminal-incarnation", "completion", index=index,
                   worker=raw.get("worker"), task_id=raw.get("task_id"), assignment_id=raw.get("assignment_id"))
        return None
    if reported > clock or captured > clock:
        code = "future-completion"
    elif not _fresh(reported, clock, freshness):
        code = "stale-completion"
    elif not _fresh(captured, clock, freshness):
        code = "stale-completion-capture"
    elif captured < reported:
        code = "completion-capture-before-report"
    elif captured > capture:
        code = "completion-capture-after-source-capture"
    else:
        code = None
    if code:
        _rejection(rejections, code, "completion", index=index, worker=raw.get("worker"),
                   task_id=raw.get("task_id"), assignment_id=raw.get("assignment_id"))
        return None
    if "state" in raw and raw.get("state") is not None and not isinstance(raw.get("state"), str):
        _rejection(rejections, "malformed-completion-record", "completion", index=index,
                   worker=raw.get("worker"), task_id=raw.get("task_id"), assignment_id=raw.get("assignment_id"))
        return None
    if not isinstance(raw.get("state"), str) or raw.get("state") not in {"confirmed", "success"}:
        _rejection(rejections, "completion-not-confirmed-success", "completion", index=index,
                   worker=raw.get("worker"), task_id=raw.get("task_id"), assignment_id=raw.get("assignment_id"))
        return None
    alias_problem = _bad_alias_reason(bad_aliases, raw["worker"], raw["terminal_name"], raw["terminal_address"])
    if alias_problem:
        _rejection(rejections, alias_problem, "completion", index=index,
                   worker=raw.get("worker"), task_id=raw.get("task_id"), assignment_id=raw.get("assignment_id"))
        return None
    resolved = terminals.get(raw["worker"])
    resolved_name = terminals.get(raw["terminal_name"])
    resolved_address = terminals.get(raw["terminal_address"])
    if resolved is None or resolved_name is None or resolved_address is None:
        _rejection(rejections, "missing-terminal-evidence", "completion", index=index,
                   worker=raw.get("worker"), task_id=raw.get("task_id"), assignment_id=raw.get("assignment_id"))
        return None
    canonical_worker = resolved["canonical"]
    if resolved_name["canonical"] != canonical_worker or resolved_address["canonical"] != canonical_worker:
        _rejection(rejections, "terminal-identity-mismatch", "completion", index=index,
                   worker=canonical_worker, task_id=raw.get("task_id"), assignment_id=raw.get("assignment_id"))
        return None
    terminal = resolved["row"]
    if (raw["terminal_name"] != terminal["name"] or raw["terminal_address"] != terminal["address"]
            or raw["terminal_created_ms"] != terminal.get("created_ms")
            or raw["terminal_turn"] != terminal["turn"]
            or not _incarnation_extras_match(raw, terminal)):
        _rejection(rejections, "terminal-incarnation-mismatch", "completion", index=index,
                   worker=canonical_worker, task_id=raw.get("task_id"), assignment_id=raw.get("assignment_id"))
        return None
    normalized = {
        "state": raw["state"],
        "task_id": raw["task_id"],
        "worker": canonical_worker,
        "owner": raw["owner"],
        "assignment_id": raw["assignment_id"],
        "generation": raw["generation"],
        "turn": raw["turn"],
        "reported_at": _iso(reported),
        "captured_at": _iso(captured),
        "terminal_name": raw["terminal_name"],
        "terminal_address": raw["terminal_address"],
        "terminal_created_ms": raw["terminal_created_ms"],
        "terminal_turn": raw["terminal_turn"],
    }
    for optional in ("terminal_session_id", "terminal_pid"):
        if optional in raw:
            normalized[optional] = raw[optional]
    key_data = dict(normalized)
    key_data.pop("captured_at", None)
    key_data["state"] = "confirmed"
    return {
        "raw": normalized,
        "worker": canonical_worker,
        "reported_at": reported,
        "captured_at": captured,
        "index": index,
        "key": _canonical(key_data),
    }


def _match_completion(completion: dict[str, Any], assignment: dict[str, Any] | None,
                      rejections: list[dict[str, Any]]) -> bool | str:
    raw = completion["raw"]
    refs = {"index": completion["index"], "worker": completion["worker"],
            "task_id": raw.get("task_id"), "assignment_id": raw.get("assignment_id")}
    if assignment is None:
        _rejection(rejections, "completion-without-current-assignment", "completion", **refs)
        return False
    row = assignment["row"]
    checks = (
        ("task_id", "completion-task-mismatch"),
        ("worker", "completion-worker-mismatch"),
        ("assignment_id", "completion-assignment-id-mismatch"),
        ("generation", "completion-generation-mismatch"),
    )
    for key, code in checks:
        left_key = "worker" if key == "worker" else key
        if raw.get(key) != row.get(left_key):
            _rejection(rejections, code, "completion", **refs)
            return False
    if raw.get("owner") != row.get("owner"):
        _rejection(rejections, "completion-owner-mismatch", "completion", **refs)
        return False
    terminal = assignment["terminal"]
    if (raw["terminal_name"] != terminal["name"] or raw["terminal_address"] != terminal["address"]
            or raw["terminal_created_ms"] != terminal.get("created_ms")
            or not _incarnation_extras_match(raw, terminal)):
        _rejection(rejections, "completion-incarnation-mismatch", "completion", **refs)
        return False
    if raw["turn"] != terminal["turn"] or raw["terminal_turn"] != terminal["turn"]:
        _rejection(rejections, "completion-turn-mismatch", "completion", **refs)
        return False
    if completion["reported_at"] <= assignment["assigned_at"]:
        _rejection(rejections, "completion-before-assignment", "completion", **refs)
        return False
    if row["state"] != "completed":
        _rejection(rejections, "completion-contradicts-assignment-state", "completion", **refs)
        return "contradictory"
    return True


def _raw_completion_identity_key(raw: Any, assignment: dict[str, Any], terminals: dict[str, dict[str, Any]]) -> str | None:
    """Canonical identity/content key when raw evidence fully names this assignment."""
    if not isinstance(raw, dict) or not _token(raw.get("worker")):
        return None
    resolved = terminals.get(raw["worker"])
    if resolved is None:
        return None
    worker = resolved["canonical"]
    row = assignment["row"]
    terminal = assignment["terminal"]
    if worker != row["worker"]:
        return None
    comparisons = (
        (raw.get("task_id"), row["task_id"]),
        (raw.get("owner"), row.get("owner")),
        (raw.get("assignment_id"), row["assignment_id"]),
        (raw.get("generation"), row["generation"]),
        (raw.get("terminal_name"), terminal["name"]),
        (raw.get("terminal_address"), terminal["address"]),
        (raw.get("terminal_created_ms"), terminal.get("created_ms")),
        (raw.get("terminal_turn"), terminal["turn"]),
        (raw.get("turn"), terminal["turn"]),
    )
    if any(left != right for left, right in comparisons) or not _incarnation_extras_match(raw, terminal):
        return None
    fields = (
        "state", "task_id", "owner", "assignment_id", "generation", "turn", "reported_at",
        "captured_at", "terminal_name", "terminal_address", "terminal_created_ms", "terminal_turn",
        "terminal_session_id", "terminal_pid",
    )
    key_data = {key: raw.get(key) for key in fields}
    key_data.pop("captured_at", None)
    if isinstance(key_data.get("state"), str) and key_data.get("state") in {"confirmed", "success"}:
        key_data["state"] = "confirmed"
    key_data["worker"] = worker
    return _canonical(key_data)


def _fallback_terminal_projection(raw: Any) -> dict[str, Any] | None:
    """Safe non-authoritative inventory for an identifiable rejected terminal row."""
    if not isinstance(raw, dict) or not _token(raw.get("name")):
        return None
    row: dict[str, Any] = {"name": raw["name"]}
    address_present = "address" in raw
    pane_present = "pane_id" in raw
    address = raw.get("address")
    pane_id = raw.get("pane_id")
    if address_present and pane_present:
        if _token(address) and _token(pane_id) and address == pane_id:
            row["address"] = address
    elif address_present and _token(address):
        row["address"] = address
    elif pane_present and _token(pane_id):
        row["address"] = pane_id

    status_values = []
    status_bad = False
    for key in ("status", "agent_status"):
        if key in raw:
            valid = _valid_status(raw.get(key))
            if valid is None:
                status_bad = True
            else:
                status_values.append(valid)
    row["status"] = status_values[0] if not status_bad and status_values and len(set(status_values)) == 1 else "unknown"
    if _int(raw.get("turn")):
        row["turn"] = raw["turn"]
    return row


def _empty(clock: dt.datetime | None) -> dict[str, Any]:
    return {
        "snapshot_time": _iso(clock) if clock is not None else None,
        "terminals": [],
        "assignments": [],
        "rejections": [],
    }


def build_snapshot(source: dict[str, Any], *, clock: Any, freshness_seconds: Any) -> dict[str, Any]:
    """Project supplied capture facts into a deterministic checker snapshot."""
    clock_time = _parse_time(clock)
    result = _empty(clock_time)
    rejections = result["rejections"]
    if clock_time is None:
        _rejection(rejections, "malformed-clock", "capture")
        return result
    if isinstance(freshness_seconds, bool) or not isinstance(freshness_seconds, (int, float)) or not math.isfinite(freshness_seconds) or freshness_seconds < 0:
        _rejection(rejections, "malformed-freshness-bound", "capture")
        return result
    freshness = float(freshness_seconds)
    if not isinstance(source, dict):
        _rejection(rejections, "malformed-capture", "capture")
        return result
    captured = _parse_time(source.get("captured_at"))
    roster_raw = source.get("roster")
    assignments_raw = source.get("assignments")
    completions_raw = source.get("completions")
    if captured is None or not isinstance(roster_raw, list) or not isinstance(assignments_raw, list) or not isinstance(completions_raw, list):
        _rejection(rejections, "malformed-capture", "capture")
        return result
    if captured > clock_time:
        _rejection(rejections, "future-capture", "capture")
        return result
    if not _fresh(captured, clock_time, freshness):
        _rejection(rejections, "stale-capture", "capture")
        return result

    normalized_roster = []
    fallback_terminal_rows = []
    malformed_roster_aliases: dict[str, str] = {}
    for index, raw in enumerate(roster_raw):
        row, row_error = _normalize_roster_row(raw)
        if row is not None and _lifecycle_status_contradiction(row.get("lifecycle"), row["status"]):
            _rejection(rejections, "terminal-lifecycle-status-contradiction", "roster", index=index, worker=row["name"])
        if row is not None and _creation_after(row.get("created_ms"), captured):
            row, row_error = None, "future-terminal-incarnation"
        if row is None:
            _rejection(rejections, row_error or "malformed-roster-row", "roster", index=index,
                       worker=raw.get("name") if isinstance(raw, dict) else None)
            fallback = _fallback_terminal_projection(raw)
            if fallback is not None:
                fallback_terminal_rows.append(fallback)
            if isinstance(raw, dict):
                for value in (raw.get("name"), raw.get("address"), raw.get("pane_id")):
                    if _token(value):
                        malformed_roster_aliases.setdefault(value, row_error or "malformed-roster-row")
        else:
            normalized_roster.append(row)
    terminals, conflicting_aliases, bad_components = _identity_graph(normalized_roster)
    bad_aliases = dict(malformed_roster_aliases)
    for alias in conflicting_aliases:
        bad_aliases[alias] = "conflicting-roster-identity"
    for aliases in bad_components:
        _rejection(rejections, "conflicting-roster-identity", "roster", worker=sorted(aliases)[0])

    terminal_projections = []
    seen_terminal_keys = set()
    for row in normalized_roster:
        key = _canonical(row)
        if key in seen_terminal_keys:
            continue
        seen_terminal_keys.add(key)
        if row["name"] in bad_aliases or row["address"] in bad_aliases or row["name"] in terminals or row["address"] in terminals:
            projection = {"name": row["name"], "address": row["address"], "status": row["status"], "turn": row["turn"]}
            if "lifecycle" in row:
                projection["state"] = row["lifecycle"]
            terminal_projections.append(projection)
    terminal_projections.extend(fallback_terminal_rows)
    deduped_projections = {}
    for row in terminal_projections:
        deduped_projections[_canonical(row)] = row
    terminal_projections = list(deduped_projections.values())
    terminal_projections.sort(key=lambda row: (row.get("name", ""), row.get("address", ""), row.get("status", ""), row.get("turn", -1)))
    result["terminals"] = terminal_projections

    valid_assignments = []
    tainted_assignment_workers = set()
    for index, raw in enumerate(assignments_raw):
        item = _validate_assignment(raw, index, terminals, bad_aliases, captured, clock_time, freshness, rejections)
        if item is not None and item["key"] is not None:
            valid_assignments.append(item)
        elif isinstance(raw, dict) and _token(raw.get("worker")):
            resolved_taint = terminals.get(raw["worker"])
            tainted_assignment_workers.add(resolved_taint["canonical"] if resolved_taint else raw["worker"])
    grouped: dict[str, dict[str, dict[str, Any]]] = {}
    for item in valid_assignments:
        if item["worker"] not in tainted_assignment_workers:
            grouped.setdefault(item["worker"], {})[item["key"]] = item
    assignments: dict[str, dict[str, Any]] = {}
    for worker in sorted(grouped):
        unique = list(grouped[worker].values())
        if len(unique) != 1:
            for item in unique:
                _rejection(rejections, "conflicting-current-assignments", "assignment", index=item["index"],
                           worker=worker, task_id=item["row"].get("task_id"), assignment_id=item["row"].get("assignment_id"))
            continue
        assignments[worker] = unique[0]

    valid_completions = []
    for index, raw in enumerate(completions_raw):
        item = _validate_completion(raw, index, terminals, bad_aliases, captured, clock_time, freshness, rejections)
        if item is not None and item["key"] is not None:
            valid_completions.append(item)

    matched: dict[str, dict[str, dict[str, Any]]] = {}
    contradicted_workers = set()
    completion_seen = set()
    for raw in completions_raw:
        if isinstance(raw, dict) and _token(raw.get("worker")):
            resolved_completion_worker = terminals.get(raw["worker"])
            completion_seen.add(resolved_completion_worker["canonical"] if resolved_completion_worker else raw["worker"])
    for item in valid_completions:
        assignment = assignments.get(item["worker"])
        match = _match_completion(item, assignment, rejections)
        if match == "contradictory":
            contradicted_workers.add(item["worker"])
        elif match is True:
            assert assignment is not None
            matched.setdefault(item["worker"], {})[item["key"]] = item
    for worker in sorted(contradicted_workers):
        matched.pop(worker, None)
        assignments.pop(worker, None)

    for worker in sorted(matched):
        assignment = assignments[worker]
        same_identity_keys = {
            key for key in (_raw_completion_identity_key(raw, assignment, terminals) for raw in completions_raw)
            if key is not None
        }
        if len(matched[worker]) != 1 or len(same_identity_keys) != 1:
            first = next(iter(matched[worker].values()))
            _rejection(rejections, "conflicting-current-completions", "completion", index=first["index"],
                       worker=worker, task_id=first["raw"].get("task_id"), assignment_id=first["raw"].get("assignment_id"))
            continue
        item = next(iter(matched[worker].values()))
        raw = item["raw"]
        assignments[worker]["row"]["completion"] = {
            "state": "confirmed",
            "task_id": raw["task_id"],
            "worker": worker,
            "assignment_id": raw["assignment_id"],
            "generation": raw["generation"],
            "turn": raw["turn"],
            "reported_at": _iso(item["reported_at"]),
        }

    for worker in sorted(assignments):
        item = assignments[worker]
        if item["row"]["state"] == "completed" and item["row"]["completion"] is None and worker not in completion_seen:
            _rejection(rejections, "missing-completion-evidence", "assignment", index=item["index"],
                       worker=worker, task_id=item["row"].get("task_id"), assignment_id=item["row"].get("assignment_id"))

    rows = [assignments[worker]["row"] for worker in sorted(assignments)]
    rows.sort(key=lambda row: (row["worker"], row["task_id"], row["assignment_id"]))
    result["assignments"] = rows
    rejections.sort(key=lambda row: json.dumps(row, sort_keys=True, separators=(",", ":")))
    return result
