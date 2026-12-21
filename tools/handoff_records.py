"""Pure producer of synthetic current handoff capture records.

`build_handoff_records(data, clock=..., freshness_seconds=...)` validates explicit
synthetic input and returns `{"source": ..., "rejections": ...}`.  The `source`
dictionary has the exact shape consumed by `tools.handoff_snapshot.build_snapshot`;
the producer itself reads no files, environment, terminals, network or wall clock,
executes no commands, mutates nothing and never checks whether a file exists.

Input root:

```
{
  "captured_at": ISO_TIME,
  "roster": [Member-like roster rows],
  "assignments": [current assignment records],
  "completions": [lead-verified completion records]
}
```

Roster rows are copied only from the adapter-supported public fields `name`,
`address`, `pane_id`, `status`, `agent_status`, `state`, `lifecycle`, `turn`,
`created_ms`, `session_id` and `pid`.  Roster semantics remain the adapter's
responsibility; this producer does not infer completion from idle or turn state.

A current assignment record must explicitly supply:

```
task_id, worker, owner, assignment_id, generation, state,
assigned_at, captured_at, terminal_name, terminal_address,
terminal_created_ms, dispatch_turn, observed_turn
```

`lead` is optional, `state` is `active`, `completed` or `parked`, `claimed` is an
optional boolean, and optional terminal incarnation fields are
`terminal_session_id` and `terminal_pid`.  `dispatch_turn` is the delivered
dispatch turn; `observed_turn` is an upstream attestation that the same terminal
incarnation was currently observed at that exact turn.  The producer projects only
`observed_turn` as adapter `terminal_turn`; it never substitutes the dispatch turn,
current idle state or roster value for missing historical proof.

A completion record must explicitly supply matching identity and incarnation plus:

```
approval: {
  "kind": "lead-verified-success",
  "verifier": TOKEN,
  "evidence_ref": TOKEN
},
reported_at, captured_at, completion_turn, observed_turn
```

The approval object is the explicit trusted input contract: upstream callers must
already have verified that `verifier` had authority and that `evidence_ref` binds
successful acceptance to this exact assignment, generation, task, worker,
incarnation and turn.  The verifier must exactly name the assignment owner or
explicit overseeing lead; worker/self or unrelated verifier tokens are rejected
without inferring authority from role suffixes, aliases, evidence strings or
status.  This module cannot authenticate that attestation and does not claim
live approval proof.  Free-form text, report paths, transport delivery,
a bare role label, passing checks or ledger state are not success authority.  The
ignored input keys `transport_state`, `report_path`, `body`, `text` and `receipt`
may be present only to demonstrate that they are not promoted; they are never
copied.  An optional explicit completion `state` must be compatible `success` or
`confirmed`; failed, blocked, uncertain, unsupported or malformed outcomes are
contradictory even when an approval object is present.  `completion_turn` is the
independently supplied accepted/report turn and `observed_turn` attests current
observation.  They must agree because the existing
adapter schema binds completion evidence to one current turn; a later or earlier
observation is rejected rather than silently choosing one.

Exact semantically identical recaptures may deduplicate, excluding only the capture
timestamp of the recapture itself.  Conflicting current evidence for one worker is
omitted with a fixed diagnostic.  Rejections contain only fixed reason codes and
safe identity fields, never private payloads.
"""

from __future__ import annotations

import copy
import datetime as dt
import json
import math
from typing import Any


_APPROVAL_KIND = "lead-verified-success"
_ROSTER_KEYS = (
    "name", "address", "pane_id", "status", "agent_status", "state", "lifecycle",
    "turn", "created_ms", "session_id", "pid",
)
_ASSIGNMENT_REQUIRED = (
    "task_id", "worker", "owner", "assignment_id", "generation", "state",
    "assigned_at", "captured_at", "terminal_name", "terminal_address",
    "terminal_created_ms", "dispatch_turn", "observed_turn",
)
_ASSIGNMENT_OPTIONAL = ("lead", "claimed", "parked", "terminal_session_id", "terminal_pid")
_COMPLETION_REQUIRED = (
    "task_id", "worker", "owner", "assignment_id", "generation", "approval",
    "reported_at", "captured_at", "terminal_name", "terminal_address",
    "terminal_created_ms", "completion_turn", "observed_turn",
)
_COMPLETION_OPTIONAL = ("terminal_session_id", "terminal_pid")
_COMPLETION_IGNORED = ("transport_state", "report_path", "body", "text", "receipt")
_MISSING = object()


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


def _positive_number(value: Any) -> bool:
    return type(value) in (int, float) and math.isfinite(value) and value > 0


def _canonical(value: Any) -> str | None:
    try:
        return json.dumps(value, sort_keys=True, separators=(",", ":"))
    except (TypeError, ValueError):
        return None


def _rejection(rows: list[dict[str, Any]], code: str, scope: str, *, index: Any = None,
               worker: Any = None, task_id: Any = None, assignment_id: Any = None) -> None:
    row: dict[str, Any] = {"code": code, "scope": scope}
    if type(index) is int and index >= 0:
        row["index"] = index
    for key, value in (("worker", worker), ("task_id", task_id), ("assignment_id", assignment_id)):
        if _token(value):
            row[key] = value
    rows.append(row)


def _fresh(value: dt.datetime, clock: dt.datetime, freshness: float) -> bool:
    age = (clock - value).total_seconds()
    return 0 <= age <= freshness


def _creation_after(created_ms: Any, moment: dt.datetime) -> bool:
    return _positive_number(created_ms) and created_ms > moment.timestamp() * 1000


def _safe_refs(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {}
    return {"worker": raw.get("worker"), "task_id": raw.get("task_id"), "assignment_id": raw.get("assignment_id")}


def _copy_roster(roster_raw: list[Any], rejections: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows = []
    for index, raw in enumerate(roster_raw):
        if not isinstance(raw, dict):
            _rejection(rejections, "malformed-roster-row", "roster", index=index)
            continue
        rows.append({key: copy.deepcopy(raw[key]) for key in _ROSTER_KEYS if key in raw})
    return rows


def _roster_alias_resolver(roster: list[dict[str, Any]]):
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

    for row in roster:
        aliases = []
        for key in ("name", "address", "pane_id"):
            value = row.get(key)
            if _token(value) and value not in aliases:
                aliases.append(value)
        for alias in aliases:
            parent.setdefault(alias, alias)
        for alias in aliases[1:]:
            union(aliases[0], alias)

    def resolve(value: Any) -> Any:
        return find(value) if _token(value) and value in parent else value

    return resolve


def _partial_identity_targets(raw: Any, resolve_worker: Any, reference_items: list[dict[str, Any]]) -> set[Any]:
    """Conservative seat references explicitly present in a rejected partial row."""
    if not isinstance(raw, dict):
        return set()
    targets = set()
    for key in ("worker", "terminal_name", "terminal_address"):
        value = raw.get(key)
        if _token(value):
            targets.add(resolve_worker(value))
    task_id = raw.get("task_id")
    owner = raw.get("owner")
    assignment_id = raw.get("assignment_id")
    for item in reference_items:
        out = item["out"]
        target = item.get("worker_key", item["worker"])
        if _token(assignment_id) and out.get("assignment_id") == assignment_id:
            targets.add(target)
        if (_token(task_id) and _token(owner)
                and out.get("task_id") == task_id and out.get("owner") == owner):
            targets.add(target)
    return targets


def _validate_approval(raw: Any, index: int, refs: dict[str, Any], rejections: list[dict[str, Any]]) -> bool:
    if raw is None or not isinstance(raw, dict):
        _rejection(rejections, "missing-completion-approval", "completion", index=index, **refs)
        return False
    if set(raw) != {"kind", "verifier", "evidence_ref"} or raw.get("kind") != _APPROVAL_KIND:
        _rejection(rejections, "invalid-completion-approval", "completion", index=index, **refs)
        return False
    if not _token(raw.get("verifier")) or not _token(raw.get("evidence_ref")):
        _rejection(rejections, "invalid-completion-approval", "completion", index=index, **refs)
        return False
    return True


def _validate_assignment(raw: Any, index: int, capture: dt.datetime, clock: dt.datetime,
                         freshness: float, rejections: list[dict[str, Any]]) -> dict[str, Any] | None:
    refs = _safe_refs(raw)
    if not isinstance(raw, dict) or any(key not in raw for key in _ASSIGNMENT_REQUIRED):
        _rejection(rejections, "malformed-assignment-record", "assignment", index=index, **refs)
        return None
    if (not all(_token(raw.get(key)) for key in ("task_id", "worker", "assignment_id", "terminal_name", "terminal_address"))
            or not _int(raw.get("generation")) or not isinstance(raw.get("state"), str) or raw.get("state") not in {"active", "completed", "parked"}
            or not _int(raw.get("dispatch_turn")) or not _int(raw.get("observed_turn"))
            or not _positive_number(raw.get("terminal_created_ms"))
            or ("claimed" in raw and not isinstance(raw.get("claimed"), bool))):
        _rejection(rejections, "malformed-assignment-record", "assignment", index=index, **refs)
        return None
    if raw.get("owner") is None and raw.get("state") != "parked":
        _rejection(rejections, "malformed-assignment-record", "assignment", index=index, **refs)
        return None
    if raw.get("owner") is not None and not _token(raw.get("owner")):
        _rejection(rejections, "malformed-assignment-record", "assignment", index=index, **refs)
        return None
    if raw.get("lead") is not None and not _token(raw.get("lead")):
        _rejection(rejections, "malformed-assignment-record", "assignment", index=index, **refs)
        return None
    for key in ("terminal_session_id",):
        if key in raw and not _token(raw.get(key)):
            _rejection(rejections, "malformed-assignment-record", "assignment", index=index, **refs)
            return None
    if "terminal_pid" in raw and (type(raw.get("terminal_pid")) is not int or raw.get("terminal_pid") <= 0):
        _rejection(rejections, "malformed-assignment-record", "assignment", index=index, **refs)
        return None
    parked = raw.get("parked")
    if parked is not None and (not isinstance(parked, dict) or not isinstance(parked.get("current"), bool)):
        _rejection(rejections, "malformed-parked-evidence", "assignment", index=index, **refs)
        return None
    if raw["state"] != "parked" and isinstance(parked, dict) and parked.get("current") is True:
        _rejection(rejections, "parked-status-contradicted", "assignment", index=index, **refs)
        return None
    if raw["observed_turn"] < raw["dispatch_turn"]:
        _rejection(rejections, "assignment-turn-order-inconsistent", "assignment", index=index, **refs)
        return None
    assigned = _parse_time(raw.get("assigned_at"))
    captured = _parse_time(raw.get("captured_at"))
    if assigned is None or captured is None:
        _rejection(rejections, "malformed-assignment-record", "assignment", index=index, **refs)
        return None
    if _creation_after(raw.get("terminal_created_ms"), assigned):
        _rejection(rejections, "future-terminal-incarnation", "assignment", index=index, **refs)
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
        _rejection(rejections, code, "assignment", index=index, **refs)
        return None

    out = {
        "task_id": raw["task_id"],
        "worker": raw["worker"],
        "owner": raw.get("owner"),
        "lead": raw.get("lead"),
        "assignment_id": raw["assignment_id"],
        "generation": raw["generation"],
        "state": raw["state"],
        "assigned_at": _iso(assigned),
        "captured_at": _iso(captured),
        "terminal_name": raw["terminal_name"],
        "terminal_address": raw["terminal_address"],
        "terminal_created_ms": raw["terminal_created_ms"],
        "terminal_turn": raw["observed_turn"],
    }
    if "claimed" in raw:
        out["claimed"] = raw["claimed"]
    if isinstance(parked, dict):
        out["parked"] = {"current": parked["current"]}
    for key in ("terminal_session_id", "terminal_pid"):
        if key in raw:
            out[key] = raw[key]
    key_data = dict(out)
    key_data.pop("captured_at", None)
    key_data["dispatch_turn"] = raw["dispatch_turn"]
    return {
        "out": out,
        "worker": raw["worker"],
        "key": _canonical(key_data),
        "key_data": key_data,
        "match": (raw["task_id"], raw["worker"], raw.get("owner"), raw["assignment_id"], raw["generation"]),
        "binding": (raw["terminal_name"], raw["terminal_address"], raw["terminal_created_ms"],
                    raw.get("terminal_session_id", _MISSING), raw.get("terminal_pid", _MISSING)),
        "dispatch_turn": raw["dispatch_turn"],
        "observed_turn": raw["observed_turn"],
        "assigned_at": assigned,
        "index": index,
    }


def _validate_completion(raw: Any, index: int, capture: dt.datetime, clock: dt.datetime,
                         freshness: float, rejections: list[dict[str, Any]]) -> dict[str, Any] | None:
    refs = _safe_refs(raw)
    if not isinstance(raw, dict) or any(key not in raw for key in _COMPLETION_REQUIRED):
        if isinstance(raw, dict) and "approval" not in raw and all(key in raw for key in _COMPLETION_REQUIRED if key != "approval"):
            _rejection(rejections, "missing-completion-approval", "completion", index=index, **refs)
        else:
            _rejection(rejections, "malformed-completion-record", "completion", index=index, **refs)
        return None
    if (not all(_token(raw.get(key)) for key in ("task_id", "worker", "owner", "assignment_id", "terminal_name", "terminal_address"))
            or not _int(raw.get("generation")) or not _int(raw.get("completion_turn")) or not _int(raw.get("observed_turn"))
            or not _positive_number(raw.get("terminal_created_ms"))):
        _rejection(rejections, "malformed-completion-record", "completion", index=index, **refs)
        return None
    for key in ("terminal_session_id",):
        if key in raw and not _token(raw.get(key)):
            _rejection(rejections, "malformed-completion-record", "completion", index=index, **refs)
            return None
    if "terminal_pid" in raw and (type(raw.get("terminal_pid")) is not int or raw.get("terminal_pid") <= 0):
        _rejection(rejections, "malformed-completion-record", "completion", index=index, **refs)
        return None
    if "state" in raw:
        outcome = raw.get("state")
        if not isinstance(outcome, str):
            _rejection(rejections, "malformed-completion-record", "completion", index=index, **refs)
            return None
        if outcome not in {"success", "confirmed"}:
            _rejection(rejections, "completion-outcome-contradiction", "completion", index=index, **refs)
            return None
    if raw["completion_turn"] != raw["observed_turn"]:
        _rejection(rejections, "completion-observation-mismatch", "completion", index=index, **refs)
        return None
    if not _validate_approval(raw.get("approval"), index, refs, rejections):
        return None
    reported = _parse_time(raw.get("reported_at"))
    captured = _parse_time(raw.get("captured_at"))
    if reported is None or captured is None:
        _rejection(rejections, "malformed-completion-record", "completion", index=index, **refs)
        return None
    if _creation_after(raw.get("terminal_created_ms"), reported):
        _rejection(rejections, "future-terminal-incarnation", "completion", index=index, **refs)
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
        _rejection(rejections, code, "completion", index=index, **refs)
        return None

    out = {
        "state": "confirmed",
        "task_id": raw["task_id"],
        "worker": raw["worker"],
        "owner": raw["owner"],
        "assignment_id": raw["assignment_id"],
        "generation": raw["generation"],
        "turn": raw["completion_turn"],
        "reported_at": _iso(reported),
        "captured_at": _iso(captured),
        "terminal_name": raw["terminal_name"],
        "terminal_address": raw["terminal_address"],
        "terminal_created_ms": raw["terminal_created_ms"],
        "terminal_turn": raw["observed_turn"],
    }
    for key in ("terminal_session_id", "terminal_pid"):
        if key in raw:
            out[key] = raw[key]
    key_data = dict(out)
    key_data.pop("captured_at", None)
    key_data["approval"] = raw["approval"]
    return {
        "out": out,
        "worker": raw["worker"],
        "key": _canonical(key_data),
        "key_data": key_data,
        "match": (raw["task_id"], raw["worker"], raw["owner"], raw["assignment_id"], raw["generation"]),
        "binding": (raw["terminal_name"], raw["terminal_address"], raw["terminal_created_ms"],
                    raw.get("terminal_session_id", _MISSING), raw.get("terminal_pid", _MISSING)),
        "completion_turn": raw["completion_turn"],
        "observed_turn": raw["observed_turn"],
        "reported_at": reported,
        "verifier": raw["approval"]["verifier"],
        "index": index,
    }


def _dedupe_current(items: list[dict[str, Any]], scope: str, rejections: list[dict[str, Any]]) -> list[dict[str, Any]]:
    grouped: dict[str, dict[str, dict[str, Any]]] = {}
    for item in items:
        grouped.setdefault(item.get("worker_key", item["worker"]), {})[item["key"]] = item
    kept = []
    code = "conflicting-current-assignments" if scope == "assignment" else "conflicting-current-completions"
    for worker in sorted(grouped):
        unique = list(grouped[worker].values())
        if len(unique) == 1:
            kept.append(unique[0])
            continue
        first = unique[0]
        refs = {"worker": worker, "task_id": first["out"].get("task_id"), "assignment_id": first["out"].get("assignment_id")}
        _rejection(rejections, code, scope, index=first["index"], **refs)
    return kept


def _cross_validate(assignments: list[dict[str, Any]], completions: list[dict[str, Any]],
                    rejections: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_match = {item["match"]: item for item in assignments}
    workers = {item.get("worker_key", item["worker"]) for item in assignments}
    kept = []
    for item in completions:
        refs = {"worker": item["worker"], "task_id": item["out"].get("task_id"), "assignment_id": item["out"].get("assignment_id")}
        assignment = by_match.get(item["match"])
        if assignment is None:
            code = "completion-identity-mismatch" if item.get("worker_key", item["worker"]) in workers else "completion-without-current-assignment"
            _rejection(rejections, code, "completion", index=item["index"], **refs)
            continue
        authorities = {assignment["out"].get("owner")}
        if _token(assignment["out"].get("lead")):
            authorities.add(assignment["out"]["lead"])
        if item["verifier"] not in authorities:
            _rejection(rejections, "completion-verifier-mismatch", "completion", index=item["index"], **refs)
            continue
        if item["binding"] != assignment["binding"]:
            _rejection(rejections, "completion-incarnation-mismatch", "completion", index=item["index"], **refs)
            continue
        if item["completion_turn"] < assignment["dispatch_turn"]:
            _rejection(rejections, "completion-turn-before-dispatch", "completion", index=item["index"], **refs)
            continue
        if item["observed_turn"] != assignment["observed_turn"]:
            _rejection(rejections, "completion-current-observation-mismatch", "completion", index=item["index"], **refs)
            continue
        if item["reported_at"] <= assignment["assigned_at"]:
            _rejection(rejections, "completion-before-assignment", "completion", index=item["index"], **refs)
            continue
        kept.append(item)
    return kept


def build_handoff_records(data: dict[str, Any], *, clock: Any, freshness_seconds: Any) -> dict[str, Any]:
    """Validate explicit synthetic records and project the adapter source shape."""
    result = {"source": {"captured_at": None, "roster": [], "assignments": [], "completions": []}, "rejections": []}
    rejections = result["rejections"]
    clock_time = _parse_time(clock)
    if clock_time is None:
        _rejection(rejections, "malformed-clock", "capture")
        return result
    if isinstance(freshness_seconds, bool) or not isinstance(freshness_seconds, (int, float)) or not math.isfinite(freshness_seconds) or freshness_seconds < 0:
        _rejection(rejections, "malformed-freshness-bound", "capture")
        return result
    freshness = float(freshness_seconds)
    if not isinstance(data, dict) or any(key not in data for key in ("captured_at", "roster", "assignments", "completions")):
        _rejection(rejections, "malformed-capture", "capture")
        return result
    captured = _parse_time(data.get("captured_at"))
    roster_raw = data.get("roster")
    assignments_raw = data.get("assignments")
    completions_raw = data.get("completions")
    if captured is None or not isinstance(roster_raw, list) or not isinstance(assignments_raw, list) or not isinstance(completions_raw, list):
        _rejection(rejections, "malformed-capture", "capture")
        return result

    result["source"]["captured_at"] = _iso(captured)
    result["source"]["roster"] = _copy_roster(roster_raw, rejections)
    resolve_worker = _roster_alias_resolver(result["source"]["roster"])
    if captured > clock_time:
        _rejection(rejections, "future-capture", "capture")
        return _finish(result)
    if not _fresh(captured, clock_time, freshness):
        _rejection(rejections, "stale-capture", "capture")
        return _finish(result)

    assignment_items = []
    malformed_assignment_rows = []
    for index, raw in enumerate(assignments_raw):
        item = _validate_assignment(raw, index, captured, clock_time, freshness, rejections)
        if item is not None and item["key"] is not None:
            worker_key = resolve_worker(item["worker"])
            item["worker_key"] = worker_key
            item["key_data"]["worker"] = worker_key
            item["key"] = _canonical(item["key_data"])
            task_id, _worker, owner, assignment_id, generation = item["match"]
            item["match"] = (task_id, worker_key, owner, assignment_id, generation)
            assignment_items.append(item)
        else:
            malformed_assignment_rows.append(raw)

    completion_items = []
    malformed_completion_rows = []
    for index, raw in enumerate(completions_raw):
        item = _validate_completion(raw, index, captured, clock_time, freshness, rejections)
        if item is not None and item["key"] is not None:
            worker_key = resolve_worker(item["worker"])
            item["worker_key"] = worker_key
            item["key_data"]["worker"] = worker_key
            item["key"] = _canonical(item["key_data"])
            task_id, _worker, owner, assignment_id, generation = item["match"]
            item["match"] = (task_id, worker_key, owner, assignment_id, generation)
            completion_items.append(item)
        else:
            malformed_completion_rows.append(raw)

    reference_items = assignment_items + completion_items
    tainted_assignment_workers = set()
    for raw in malformed_assignment_rows:
        tainted_assignment_workers.update(_partial_identity_targets(raw, resolve_worker, reference_items))
    tainted_completion_workers = set()
    for raw in malformed_completion_rows:
        tainted_completion_workers.update(_partial_identity_targets(raw, resolve_worker, reference_items))

    assignment_items = [item for item in assignment_items if item["worker_key"] not in tainted_assignment_workers]
    assignment_items = _dedupe_current(assignment_items, "assignment", rejections)
    completion_items = [item for item in completion_items if item["worker_key"] not in tainted_completion_workers]
    completion_items = _dedupe_current(completion_items, "completion", rejections)
    completion_items = _cross_validate(assignment_items, completion_items, rejections)

    result["source"]["assignments"] = [copy.deepcopy(item["out"]) for item in assignment_items]
    result["source"]["completions"] = [copy.deepcopy(item["out"]) for item in completion_items]
    return _finish(result)


def _finish(result: dict[str, Any]) -> dict[str, Any]:
    result["rejections"].sort(key=lambda row: json.dumps(row, sort_keys=True, separators=(",", ":")))
    return result
