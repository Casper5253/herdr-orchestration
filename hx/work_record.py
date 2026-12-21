"""Machine-local authoritative assignment records.

This module is deliberately a pure storage/state-transition core.  It does not
read hc, provider files, Jotarium, or user-wide state.  Future integration must
supply already-validated actor and evidence facts: transport writers supply the
outbox/ledger ids they durably wrote, host-facing callers supply fresh positive
terminal/session proof, and recovery callers supply explicit replacement or
loss events.  Active and report actors must be the assignment owner; active
proof requires positive durable delivery and must match the intended
terminal/session unless an evidenced replacement binding was recorded first.
Reports and closes require durable evidence whose
payload task matches the record.  A replacement binding starts without
inherited active proof; a separate positive proof event is required before
``active_verified``.

Records are small JSON documents below an injected store root.  A sibling
``work-records.lock`` serializes mutations using the repository's existing
pid-aware lock implementation.  Writes use a same-directory temporary file,
fsync, and atomic replace.  Corrupt input is never overwritten by a read or a
mutation attempt.
"""

from __future__ import annotations

import copy
import datetime as dt
import json
import math
import os
import re
import tempfile
from pathlib import Path
from typing import Any, Iterator

from hx import ledger


VERSION = 1

DISPATCH_STATES = frozenset({
    "intended", "held", "queued", "delivered", "refused", "expired",
    "cancelled", "uncertain", "not_applicable",
})
EXECUTION_STATES = frozenset({
    "intended", "not_started", "delivered_unverified", "active_verified",
    "active_unknown", "reported", "closed", "released", "failed", "cancelled",
    "orphaned", "unknown",
})
HEALTH_STATES = frozenset({
    "ok", "replacement_required", "evidence_corrupt", "binding_lost",
    "conflicting_evidence", "unknown",
})
TERMINAL_EXECUTION_STATES = frozenset({"closed", "released", "failed", "cancelled"})

EVENT_TYPES = frozenset({
    "assignment_intended", "brief_intended", "brief_held", "brief_queued",
    "brief_refused", "brief_delivered", "delivery_uncertain", "active_verified",
    "active_released", "report_accepted", "report_delivered", "report_visible",
    "assignment_closed", "assignment_completed", "assignment_failed",
    "assignment_released", "assignment_cancelled", "binding_replaced",
    "binding_lost", "reconciled_orphan",
})

_INITIAL_TYPES = frozenset({"assignment_intended", "brief_intended"})
_SAFE_TOKEN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_RECORD_ID = re.compile(r"^wr_[A-Za-z0-9][A-Za-z0-9_-]*$")


class WorkRecordError(ValueError):
    """Base class for work-record validation and storage failures."""


class InvalidEvent(WorkRecordError):
    """The caller supplied incomplete, inconsistent, or untrusted input."""


class GenerationConflict(WorkRecordError):
    """The expected generation did not match the current record generation."""


class TerminalRegression(WorkRecordError):
    """An event attempted to move a terminal assignment backward."""


class CorruptRecord(WorkRecordError):
    """Stored JSON is malformed or does not satisfy the record schema."""

    def __init__(self, path: Path, reason: str):
        self.path = path
        self.reason = reason
        super().__init__(f"corrupt work record {path}: {reason}")


class _StrictScan:
    """Context/iterator adapter converting scandir failures before pathlib hides them."""

    def __init__(self, scan: Any):
        self._scan = scan
        self._entries: Any = None

    @staticmethod
    def _typed(exc: OSError) -> InvalidEvent:
        return InvalidEvent("team record enumeration is unreadable")

    def __enter__(self) -> "_StrictScan":
        try:
            self._entries = self._scan.__enter__()
        except OSError as exc:
            raise self._typed(exc) from exc
        return self

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> Any:
        try:
            return self._scan.__exit__(exc_type, exc, traceback)
        except OSError as scan_exc:
            raise self._typed(scan_exc) from scan_exc

    def __iter__(self) -> "_StrictScan":
        return self

    def __next__(self) -> Any:
        try:
            return next(self._entries)
        except StopIteration:
            raise
        except OSError as exc:
            raise self._typed(exc) from exc


def _strict_enumeration_path(path: Path) -> Path:
    path_type = type(path)

    class StrictEnumerationPath(path_type):
        def _scandir(self) -> Any:
            try:
                scan = super()._scandir()
            except OSError as exc:
                raise InvalidEvent("team record enumeration is unreadable") from exc
            return _StrictScan(scan)

    return StrictEnumerationPath(path)


def _strict_json_float(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        raise ValueError("nonfinite JSON number")
    return value


def _reject_json_constant(value: str) -> None:
    raise ValueError(f"nonstandard JSON constant {value}")


def _json_equal(left: Any, right: Any) -> bool:
    """JSON-value equality: bool is distinct from number at every depth.

    JSON has one numeric type, so characterized int/float representation
    equality remains numeric.  Container structure and all other JSON types
    must match exactly.
    """
    if isinstance(left, bool) or isinstance(right, bool):
        return type(left) is type(right) and left == right
    number_types = (int, float)
    if isinstance(left, number_types) and isinstance(right, number_types):
        return left == right
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        if set(left) != set(right):
            return False
        return all(_json_equal(left[key], right[key]) for key in left)
    if isinstance(left, list):
        return len(left) == len(right) and all(
            _json_equal(left_item, right_item)
            for left_item, right_item in zip(left, right)
        )
    return left == right


def _json_copy(value: Any) -> Any:
    return copy.deepcopy(value)


def _nonblank(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise InvalidEvent(f"{field} must be a nonblank string")
    if any(ord(char) < 32 for char in value):
        raise InvalidEvent(f"{field} must not contain control characters")
    return value


def _safe_token(value: Any, field: str) -> str:
    value = _nonblank(value, field)
    if not _SAFE_TOKEN.fullmatch(value) or ".." in value:
        raise InvalidEvent(f"{field} is not a safe scope token")
    return value


def _timestamp(value: Any, field: str) -> str:
    value = _nonblank(value, field)
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise InvalidEvent(f"{field} must be an ISO timestamp") from exc
    if parsed.tzinfo is None:
        raise InvalidEvent(f"{field} must include a timezone")
    return value


def _positive_int(value: Any, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise InvalidEvent(f"{field} must be a positive integer")
    return value


def _canonical_repo_root(value: Any) -> str:
    raw = _nonblank(value, "scope.repo_root")
    if "\x00" in raw:
        raise InvalidEvent("scope.repo_root must not contain NUL")
    path = Path(raw)
    if not path.is_absolute() or ".." in path.parts:
        raise InvalidEvent("scope.repo_root must be absolute and must not traverse")
    return os.path.normcase(os.path.normpath(str(path)))


def _unique_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key {key!r}")
        result[key] = value
    return result


def _load_json_strict(path: Path) -> Any:
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return json.load(
                handle,
                object_pairs_hook=_unique_json_object,
                parse_constant=_reject_json_constant,
                parse_float=_strict_json_float,
            )
    except (OSError, json.JSONDecodeError, ValueError, RecursionError) as exc:
        raise CorruptRecord(path, str(exc)) from exc


def _validate_endpoint(value: Any, field: str) -> dict[str, Any] | None:
    if value is None:
        return None
    if not isinstance(value, dict):
        raise InvalidEvent(f"{field} must be an object")
    allowed = {"name", "role", "address", "session_id", "outbox_session_id"}
    unknown = set(value) - allowed
    if unknown:
        raise InvalidEvent(f"{field} has unknown fields: {sorted(unknown)}")
    result = {
        "name": _nonblank(value.get("name"), f"{field}.name"),
        "role": _nonblank(value.get("role"), f"{field}.role"),
    }
    for key in ("address", "session_id", "outbox_session_id"):
        item = value.get(key)
        if item is not None:
            result[key] = _nonblank(item, f"{field}.{key}")
    return result


def _validate_evidence_refs(value: Any) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise InvalidEvent("evidence_refs must be an object")
    result: dict[str, Any] = {}
    for key, item in value.items():
        key = _safe_token(key, "evidence reference key")
        if not isinstance(item, (str, int, float, bool)) and item is not None:
            raise InvalidEvent(f"evidence reference {key} must be a scalar")
        if isinstance(item, float) and not math.isfinite(item):
            raise InvalidEvent(f"evidence reference {key} must be finite")
        if isinstance(item, str):
            _nonblank(item, f"evidence reference {key}")
        result[key] = item
    return result


def _validate_payload(value: Any) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise InvalidEvent("payload must be an object")
    try:
        encoded = json.dumps(value, sort_keys=True, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise InvalidEvent("payload must be JSON serializable") from exc
    if json.loads(encoded, parse_float=_strict_json_float) != value:
        raise InvalidEvent("payload must use canonical JSON types and string keys")
    return _json_copy(value)


def validate_event(event: dict[str, Any]) -> dict[str, Any]:
    """Return a normalized copy of one caller-supplied transition event."""
    if not isinstance(event, dict):
        raise InvalidEvent("event must be an object")
    required = {"event_id", "type", "at", "actor", "record_id", "scope"}
    allowed = required | {"owner", "transport_target", "evidence_refs", "payload"}
    missing = required - set(event)
    unknown = set(event) - allowed
    if missing:
        raise InvalidEvent(f"event missing fields: {sorted(missing)}")
    if unknown:
        raise InvalidEvent(f"event has unknown fields: {sorted(unknown)}")

    event_id = _nonblank(event.get("event_id"), "event_id")
    if "/" in event_id or "\\" in event_id or ".." in event_id:
        raise InvalidEvent("event_id is not safe")
    event_type = _nonblank(event.get("type"), "type")
    if event_type not in EVENT_TYPES:
        raise InvalidEvent(f"unsupported event type {event_type!r}")
    record_id = _nonblank(event.get("record_id"), "record_id")
    if not _RECORD_ID.fullmatch(record_id):
        raise InvalidEvent("record_id must be a safe wr_<id> token")

    scope = event.get("scope")
    if not isinstance(scope, dict):
        raise InvalidEvent("scope must be an object")
    scope_allowed = {"team", "repo_root", "repo_key", "task_id", "assignment_generation", "jotarium_ref", "title"}
    scope_missing = {"team", "repo_root", "task_id", "assignment_generation"} - set(scope)
    scope_unknown = set(scope) - scope_allowed
    if scope_missing:
        raise InvalidEvent(f"scope missing fields: {sorted(scope_missing)}")
    if scope_unknown:
        raise InvalidEvent(f"scope has unknown fields: {sorted(scope_unknown)}")
    team = _safe_token(scope.get("team"), "scope.team")
    task_id = _safe_token(scope.get("task_id"), "scope.task_id")
    repo_root = _canonical_repo_root(scope.get("repo_root"))
    assignment_generation = _positive_int(scope.get("assignment_generation"), "scope.assignment_generation")
    normalized_scope: dict[str, Any] = {
        "team": team,
        "repo_root": repo_root,
        "task_id": task_id,
        "assignment_generation": assignment_generation,
    }
    for key in ("repo_key", "jotarium_ref", "title"):
        if scope.get(key) is not None:
            normalized_scope[key] = _nonblank(scope.get(key), f"scope.{key}")

    normalized = {
        "event_id": event_id,
        "type": event_type,
        "at": _timestamp(event.get("at"), "at"),
        "actor": _nonblank(event.get("actor"), "actor"),
        "record_id": record_id,
        "scope": normalized_scope,
        "owner": _validate_endpoint(event.get("owner"), "owner"),
        "transport_target": _validate_endpoint(event.get("transport_target"), "transport_target"),
        "evidence_refs": _validate_evidence_refs(event.get("evidence_refs")),
        "payload": _validate_payload(event.get("payload")),
    }
    if event_type in _INITIAL_TYPES and (normalized["owner"] is None or normalized["transport_target"] is None):
        raise InvalidEvent("initial assignment events require owner and transport_target")
    return normalized


def _canonical_event(event: dict[str, Any]) -> dict[str, Any]:
    return {
        "event_id": event["event_id"],
        "type": event["type"],
        "at": event["at"],
        "actor": event["actor"],
        "owner": event.get("owner"),
        "transport_target": event.get("transport_target"),
        "evidence_refs": event.get("evidence_refs") or {},
        "payload": event.get("payload") or {},
    }


def _validate_binding(value: Any, field: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise InvalidEvent(f"{field} must be an object")
    allowed = {"provider", "address", "pid", "terminal_created_ms", "session_id", "verified_at"}
    unknown = set(value) - allowed
    missing = allowed - set(value)
    if unknown or missing:
        raise InvalidEvent(f"{field} has unknown/missing fields: {sorted(unknown | missing)}")
    return {
        "provider": _nonblank(value.get("provider"), f"{field}.provider"),
        "address": _nonblank(value.get("address"), f"{field}.address"),
        "pid": _positive_int(value.get("pid"), f"{field}.pid"),
        "terminal_created_ms": _positive_int(value.get("terminal_created_ms"), f"{field}.terminal_created_ms"),
        "session_id": _nonblank(value.get("session_id"), f"{field}.session_id"),
        "verified_at": _timestamp(value.get("verified_at"), f"{field}.verified_at"),
    }


def _validate_positive_proof(record: dict[str, Any], event: dict[str, Any]) -> dict[str, Any]:
    proof = event.get("payload", {}).get("proof")
    if not isinstance(proof, dict):
        raise InvalidEvent("positive binding proof is required")
    unknown = set(proof) - {"positive", "task_id", "provider", "address", "pid", "terminal_created_ms", "session_id", "verified_at"}
    if unknown:
        raise InvalidEvent(f"proof has unknown fields: {sorted(unknown)}")
    if proof.get("positive") is not True:
        raise InvalidEvent("proof is not positive")
    if proof.get("task_id") != record["task_id"]:
        raise InvalidEvent("proof task does not match assignment task")
    binding = {key: proof.get(key) for key in ("provider", "address", "pid", "terminal_created_ms", "session_id", "verified_at")}
    return _validate_binding(binding, "proof")


def _binding_tuple(binding: dict[str, Any]) -> tuple[Any, ...]:
    return (
        binding.get("provider"), binding.get("address"), binding.get("pid"),
        binding.get("terminal_created_ms"), binding.get("session_id"),
    )


def _transport_session(target: dict[str, Any]) -> str | None:
    return target.get("session_id") or target.get("outbox_session_id")


def _validate_binding_matches_transport(record: dict[str, Any], binding: dict[str, Any], *, require: bool = True) -> None:
    target = record.get("transport_target") or {}
    address = target.get("address")
    session = _transport_session(target)
    if require and (not address or not session):
        raise InvalidEvent("transport target lacks exact terminal/session identity")
    if address and binding["address"] != address:
        raise InvalidEvent("binding does not match the intended transport target")
    if session and binding["session_id"] != session:
        raise InvalidEvent("binding does not match the intended transport target")


def _has_durable_evidence(refs: dict[str, Any]) -> bool:
    """At least one evidence reference carries an actual non-null scalar.

    Null is the absence of a durable reference; legitimate falsy scalars such
    as 0 and False still count as evidence because they are present values.
    """
    return any(value is not None for value in refs.values())


def _validate_matching_task_evidence(record: dict[str, Any], event: dict[str, Any], kind: str) -> None:
    if not _has_durable_evidence(event.get("evidence_refs") or {}):
        raise InvalidEvent(f"{kind} requires durable matching evidence")
    if event.get("payload", {}).get("task_id") != record["task_id"]:
        raise InvalidEvent(f"{kind} evidence does not match the assignment task")


def _validate_owner_actor(record: dict[str, Any], event: dict[str, Any], kind: str) -> None:
    owner = (record.get("owner") or {}).get("name")
    if event.get("actor") != owner:
        raise InvalidEvent(f"{kind} actor does not match the assignment owner")


def _transition_event(transition: dict[str, Any]) -> dict[str, Any]:
    return {
        "event_id": transition["event_id"],
        "type": transition["type"],
        "at": transition["at"],
        "actor": transition["actor"],
        "owner": transition.get("owner"),
        "transport_target": transition.get("transport_target"),
        "evidence_refs": transition.get("evidence_refs") or {},
        "payload": transition.get("payload") or {},
    }


def _replay_skeleton(record: dict[str, Any], first: dict[str, Any]) -> dict[str, Any]:
    return {
        "version": VERSION,
        "record_id": record["record_id"],
        "team": record["team"],
        "repo_root": record["repo_root"],
        "repo_key": record.get("repo_key"),
        "task_id": record["task_id"],
        "assignment_generation": record["assignment_generation"],
        "jotarium_ref": record.get("jotarium_ref"),
        "title": record.get("title"),
        "owner": _json_copy(first.get("owner")),
        "transport_target": _json_copy(first.get("transport_target")),
        "execution_binding": None,
        "binding_generation": 0,
        "dispatch_state": "intended",
        "execution_state": "intended",
        "health_state": "ok",
        "created_at": first["at"],
        "updated_at": first["at"],
        "closed_at": None,
        "evidence": {},
        "transitions": [],
        "conflicts": [],
        "unknowns": [],
        "generation": 0,
    }


def _validate_transition_shape(transition: dict[str, Any]) -> None:
    required = {"seq", "event_id", "type", "at", "actor", "owner", "transport_target", "evidence_refs", "payload"}
    if set(transition) != required:
        raise InvalidEvent("transition fields are incomplete or unknown")
    if transition["type"] not in EVENT_TYPES and transition["type"] != "evidence_conflict":
        raise InvalidEvent("unknown transition type")
    _timestamp(transition["at"], "transition.at")
    _nonblank(transition["actor"], "transition.actor")
    if transition.get("owner") is not None:
        _validate_endpoint(transition["owner"], "transition.owner")
    if transition.get("transport_target") is not None:
        _validate_endpoint(transition["transport_target"], "transition.transport_target")
    _validate_evidence_refs(transition.get("evidence_refs"))
    _validate_payload(transition.get("payload"))


def _stored_scope_for_validation(record: dict[str, Any]) -> dict[str, Any]:
    scope = {
        "team": record["team"],
        "repo_root": record["repo_root"],
        "task_id": record["task_id"],
        "assignment_generation": record["assignment_generation"],
    }
    for key in ("repo_key", "jotarium_ref", "title"):
        if record.get(key) is not None:
            scope[key] = record[key]
    return scope


def _validate_rejected_conflict_event(record: dict[str, Any], rejected: Any) -> dict[str, Any]:
    canonical_keys = {"event_id", "type", "at", "actor", "owner", "transport_target", "evidence_refs", "payload"}
    if not isinstance(rejected, dict) or set(rejected) != canonical_keys:
        raise InvalidEvent("rejected conflict event is not a full canonical event")
    validation_input = _json_copy(rejected)
    validation_input["record_id"] = record["record_id"]
    validation_input["scope"] = _stored_scope_for_validation(record)
    validated = validate_event(validation_input)
    canonical = _canonical_event(validated)
    if not _json_equal(canonical, rejected):
        raise InvalidEvent("rejected conflict event is not canonical for the stored scope")
    return canonical


def _replay_consistent(record: dict[str, Any], path: Path) -> None:
    def bad(reason: str) -> CorruptRecord:
        return CorruptRecord(path, reason)

    transitions = record["transitions"]
    if not transitions:
        raise bad("record has no authoritative transitions")
    first = transitions[0]
    if first["type"] not in _INITIAL_TYPES:
        raise bad("first authoritative transition is not an assignment intent")
    replayed = _replay_skeleton(record, first)
    try:
        for position, transition in enumerate(transitions):
            event = _transition_event(transition)
            if event["type"] == "evidence_conflict":
                payload = event.get("payload") or {}
                conflicting_id = payload.get("conflicting_event_id")
                rejected = payload.get("rejected_event")
                if not isinstance(conflicting_id, str) or not isinstance(rejected, dict):
                    raise InvalidEvent("malformed evidence conflict transition")
                prior = next(
                    (candidate for candidate in transitions[:position]
                     if candidate.get("event_id") == conflicting_id),
                    None,
                )
                if prior is None:
                    raise InvalidEvent("evidence conflict does not refer to an earlier transition")
                rejected_canonical = _validate_rejected_conflict_event(record, rejected)
                if rejected_canonical["event_id"] != conflicting_id:
                    raise InvalidEvent("rejected conflict event identity does not match its reference")
                prior_canonical = _transition_event(prior)
                if _json_equal(rejected_canonical, prior_canonical):
                    raise InvalidEvent("identical event cannot be recorded as a conflict")
                replayed["conflicts"].append({"event_id": conflicting_id, "event": _json_copy(rejected)})
                replayed["health_state"] = "conflicting_evidence"
                if replayed["execution_state"] == "active_verified":
                    replayed["execution_state"] = "unknown"
                    replayed["unknowns"].append({
                        "reason": "conflicting evidence after active proof",
                        "at": event["at"],
                        "event_id": conflicting_id,
                    })
            else:
                if replayed["execution_state"] in TERMINAL_EXECUTION_STATES:
                    raise InvalidEvent("fresh transition after terminal state")
                WorkRecordStore._merge_evidence(replayed, event.get("evidence_refs") or {})
                WorkRecordStore._mutate_state(replayed, event)
            replayed["generation"] += 1
            replayed["updated_at"] = event["at"]
    except (InvalidEvent, TypeError, KeyError) as exc:
        raise bad(f"transitions do not replay: {exc}") from exc

    compare = (
        "owner", "transport_target", "execution_binding", "binding_generation",
        "dispatch_state", "execution_state", "health_state", "created_at", "updated_at",
        "closed_at", "evidence", "conflicts", "unknowns", "generation",
    )
    inconsistent = [key for key in compare if not _json_equal(replayed.get(key), record.get(key))]
    if inconsistent:
        raise bad(f"projection does not replay from transitions: {inconsistent}")


def _validate_stored(record: Any, path: Path) -> dict[str, Any]:
    def bad(reason: str) -> CorruptRecord:
        return CorruptRecord(path, reason)

    if not isinstance(record, dict):
        raise bad("top level is not an object")
    required = {
        "version", "record_id", "team", "repo_root", "task_id", "assignment_generation",
        "owner", "transport_target", "execution_binding", "binding_generation",
        "dispatch_state", "execution_state", "health_state", "created_at", "updated_at",
        "closed_at", "evidence", "transitions", "conflicts", "unknowns", "generation",
    }
    missing = required - set(record)
    unknown = set(record) - (required | {"repo_key", "jotarium_ref", "title"})
    if missing:
        raise bad(f"missing fields {sorted(missing)}")
    if unknown:
        raise bad(f"unknown fields {sorted(unknown)}")
    try:
        if record["version"] != VERSION:
            raise bad("unsupported version")
        if not _RECORD_ID.fullmatch(str(record["record_id"])):
            raise bad("bad record id")
        if isinstance(record["generation"], bool) or not isinstance(record["generation"], int) or record["generation"] < 1:
            raise bad("generation is not positive")
        if (isinstance(record["binding_generation"], bool) or not isinstance(record["binding_generation"], int)
                or record["binding_generation"] < 0):
            raise bad("bad binding generation")
        _safe_token(record["team"], "team")
        _safe_token(record["task_id"], "task_id")
        if not isinstance(record["repo_root"], str) or record["repo_root"] != _canonical_repo_root(record["repo_root"]):
            raise bad("repo_root is not a canonical absolute path")
        if (isinstance(record["assignment_generation"], bool)
                or not isinstance(record["assignment_generation"], int)
                or record["assignment_generation"] <= 0):
            raise bad("bad assignment generation")
        for optional in ("repo_key", "jotarium_ref", "title"):
            if record.get(optional) is not None:
                _nonblank(record.get(optional), optional)
        if _validate_endpoint(record["owner"], "owner") is None:
            raise bad("owner is incomplete")
        if _validate_endpoint(record["transport_target"], "transport_target") is None:
            raise bad("transport target is incomplete")
        if record["execution_binding"] is not None:
            _validate_binding(record["execution_binding"], "execution_binding")
        _timestamp(record["created_at"], "created_at")
        _timestamp(record["updated_at"], "updated_at")
        if record["closed_at"] is not None:
            _timestamp(record["closed_at"], "closed_at")
        if record["dispatch_state"] not in DISPATCH_STATES:
            raise bad("bad dispatch state")
        if record["execution_state"] not in EXECUTION_STATES:
            raise bad("bad execution state")
        if record["health_state"] not in HEALTH_STATES:
            raise bad("bad health state")
        if not isinstance(record["transitions"], list) or not isinstance(record["conflicts"], list):
            raise bad("transitions/conflicts are not lists")
        if len(record["transitions"]) != record["generation"]:
            raise bad("generation does not match transition count")
        seen: set[str] = set()
        for index, transition in enumerate(record["transitions"], 1):
            if not isinstance(transition, dict):
                raise bad("transition is not an object")
            if transition.get("seq") != index:
                raise bad("transition sequence is not monotonic")
            event_id = transition.get("event_id")
            if not isinstance(event_id, str) or not event_id or event_id in seen:
                raise bad("duplicate or invalid transition event id")
            try:
                _validate_transition_shape(transition)
            except InvalidEvent as exc:
                raise bad(f"malformed transition: {exc}") from exc
            seen.add(event_id)
        if not isinstance(record["evidence"], dict):
            raise bad("evidence is not an object")
        _validate_evidence_refs(record["evidence"])
        if not all(isinstance(conflict, dict) for conflict in record["conflicts"]):
            raise bad("conflict entries are invalid")
        if not isinstance(record["unknowns"], list):
            raise bad("unknowns is not a list")
        if record["execution_state"] == "active_verified":
            if record["health_state"] != "ok" or record["execution_binding"] is None or record["binding_generation"] < 1:
                raise bad("active projection lacks consistent health and exact binding")
        if record["execution_binding"] is None and record["binding_generation"] != 0:
            raise bad("binding generation without binding")
        if record["execution_binding"] is not None and record["binding_generation"] < 1:
            raise bad("binding without positive generation")
        if record["execution_state"] in TERMINAL_EXECUTION_STATES and record["closed_at"] is None:
            raise bad("terminal state has no close timestamp")
        if record["execution_state"] not in TERMINAL_EXECUTION_STATES and record["closed_at"] is not None:
            raise bad("nonterminal state has a close timestamp")
        _replay_consistent(record, path)
    except CorruptRecord:
        raise
    except Exception as exc:
        raise bad(str(exc)) from exc
    return record


def _atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2, sort_keys=True, allow_nan=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
        try:
            directory_fd = os.open(path.parent, os.O_RDONLY)
        except OSError:
            return
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


def _validated_store_root(root: str | Path | None) -> Path:
    if root is None:
        raise InvalidEvent("an explicit store root is required")
    raw = Path(root)
    if not raw.is_absolute() or ".." in raw.parts:
        raise InvalidEvent("store root must be an absolute non-traversing path")
    absolute = Path(os.path.abspath(str(raw)))
    try:
        resolved = absolute.resolve(strict=False)
    except (OSError, RuntimeError) as exc:
        raise InvalidEvent(f"store root cannot be resolved safely: {exc}") from exc
    if resolved != absolute:
        raise InvalidEvent("store root must not traverse symlinks, junctions, or reparse points")
    return absolute


def _check_team_directory(path: Path) -> None:
    if path.is_symlink():
        raise InvalidEvent(f"team record directory must not be a link: {path}")
    if path.exists():
        if not path.is_dir():
            raise InvalidEvent(f"team record path is not a directory: {path}")
        if path.resolve() != path:
            raise InvalidEvent(f"team record directory must not traverse links: {path}")


def _check_record_file(path: Path) -> None:
    if path.is_symlink():
        raise CorruptRecord(path, "record path must not be a link")
    if path.exists():
        if not path.is_file():
            raise CorruptRecord(path, "record path is not a regular file")
        if path.resolve() != path:
            raise CorruptRecord(path, "record path must not traverse links")


def _public_projection(record: dict[str, Any]) -> dict[str, Any]:
    binding = record.get("execution_binding") or {}
    verified_active = record["execution_state"] == "active_verified" and record["health_state"] == "ok"
    return {
        "record_id": record["record_id"],
        "team": record["team"],
        "repo_root": record["repo_root"],
        "task_id": record["task_id"],
        "assignment_generation": record["assignment_generation"],
        "owner": (record.get("owner") or {}).get("name"),
        "transport_target": (record.get("transport_target") or {}).get("name"),
        "dispatch_state": record["dispatch_state"],
        "execution_state": record["execution_state"],
        "health_state": record["health_state"],
        "active": verified_active,
        "closed": record["execution_state"] in TERMINAL_EXECUTION_STATES,
        "binding_generation": record["binding_generation"],
        "session_id": binding.get("session_id"),
        "generation": record["generation"],
        "updated_at": record["updated_at"],
        "conflict_count": len(record.get("conflicts", [])),
    }


def _accepted_active_proof(record: dict[str, Any]) -> dict[str, Any] | None:
    """Derive the latest accepted active proof for the current binding generation.

    Transition sequence is the ordering authority.  Wall-clock values inside
    proofs are evidence timestamps only; no freshness or liveness is inferred.
    """
    current_tuple: tuple[Any, ...] | None = None
    generation = 0
    latest: dict[str, Any] | None = None
    for transition in record["transitions"]:
        event_type = transition["type"]
        payload = transition.get("payload") or {}
        if event_type == "brief_delivered":
            binding = payload.get("binding")
            if isinstance(binding, dict) and current_tuple is None:
                current_tuple = _binding_tuple(binding)
                generation = 1
        elif event_type == "active_verified":
            proof = payload.get("proof")
            if not isinstance(proof, dict):
                continue
            proof_tuple = _binding_tuple(proof)
            if current_tuple is None:
                current_tuple = proof_tuple
                generation = 1
            if proof_tuple == current_tuple:
                latest = {
                    "event_id": transition["event_id"],
                    "seq": transition["seq"],
                    "verified_at": proof["verified_at"],
                    "binding_generation": generation,
                    "tuple": proof_tuple,
                }
        elif event_type == "binding_replaced":
            proof = payload.get("proof")
            if not isinstance(proof, dict):
                continue
            proof_tuple = _binding_tuple(proof)
            if current_tuple is None or proof_tuple != current_tuple:
                generation += 1
                current_tuple = proof_tuple
                latest = None

    if record["execution_state"] != "active_verified" or record["health_state"] != "ok":
        return None
    binding = record.get("execution_binding")
    if not isinstance(binding, dict) or latest is None:
        return None
    if latest["binding_generation"] != record["binding_generation"]:
        return None
    if latest["tuple"] != _binding_tuple(binding):
        return None
    return {
        "event_id": latest["event_id"],
        "seq": latest["seq"],
        "verified_at": latest["verified_at"],
    }


def _internal_projection(record: dict[str, Any]) -> dict[str, Any]:
    projection = _public_projection(record)
    binding = record.get("execution_binding")
    if binding is None:
        current_binding = None
        binding_verified_at = None
    else:
        current_binding = {
            key: binding[key]
            for key in ("provider", "address", "pid", "terminal_created_ms", "session_id")
        }
        binding_verified_at = binding["verified_at"]
    projection.update({
        "current_binding": current_binding,
        "current_binding_verified_at": binding_verified_at,
        "active_proof": _accepted_active_proof(record),
    })
    return projection


class WorkRecordStore:
    """Store and mutate authoritative assignment records below an explicit ``root``."""

    def __init__(self, root: str | Path | None = None):
        self.root = _validated_store_root(root)
        self.lock_path = self.root / "work-records.lock"

    def _check_root(self) -> None:
        if self.root.is_symlink():
            raise InvalidEvent(f"store root must not be a link: {self.root}")
        try:
            resolved = self.root.resolve(strict=False)
        except (OSError, RuntimeError) as exc:
            raise InvalidEvent(f"store root cannot be resolved safely: {exc}") from exc
        if resolved != self.root:
            raise InvalidEvent(f"store root must not traverse links: {self.root}")
        if self.root.exists() and not self.root.is_dir():
            raise InvalidEvent(f"store root is not a directory: {self.root}")

    def _path(self, team: str, record_id: str) -> Path:
        self._check_root()
        team = _safe_token(team, "team")
        if not _RECORD_ID.fullmatch(record_id or ""):
            raise InvalidEvent("record_id must be a safe wr_<id> token")
        return self.root / team / f"{record_id}.json"

    def _read_path(self, path: Path, team: str, record_id: str) -> dict[str, Any] | None:
        _check_team_directory(path.parent)
        _check_record_file(path)
        if not path.exists():
            return None
        record = _validate_stored(_load_json_strict(path), path)
        if record["team"] != team or record["record_id"] != record_id:
            raise CorruptRecord(path, "record identity does not match its team/record path")
        return record

    def get(self, team: str, record_id: str) -> dict[str, Any] | None:
        path = self._path(team, record_id)
        return self._read_path(path, _safe_token(team, "team"), record_id)

    def iter_records(self, team: str) -> Iterator[dict[str, Any]]:
        self._check_root()
        team = _safe_token(team, "team")
        base = self.root / team
        _check_team_directory(base)
        if not base.exists():
            return
        try:
            paths = sorted(_strict_enumeration_path(base).glob("*.json"))
        except OSError as exc:
            raise InvalidEvent("team record enumeration is unreadable") from exc
        for path in paths:
            record_id = path.name[:-5]
            if _RECORD_ID.fullmatch(record_id):
                record = self._read_path(path, team, record_id)
                if record is None:
                    raise CorruptRecord(path, "listed record disappeared before reading")
                yield record

    def record_event(self, event: dict[str, Any], *, expected_generation: int | None = None) -> dict[str, Any]:
        incoming = validate_event(event)
        scope = incoming["scope"]
        path = self._path(scope["team"], incoming["record_id"])
        with ledger.LeaseLock(self.lock_path):
            current = self.get(scope["team"], incoming["record_id"])
            if current is None:
                if incoming["type"] not in _INITIAL_TYPES:
                    raise InvalidEvent("first event must be an assignment/brief intent")
                if expected_generation not in (None, 0):
                    raise GenerationConflict("new record generation is 0")
                self._ensure_unique_scope(scope, incoming["record_id"])
                current = self._new_record(incoming)
            else:
                self._check_scope(current, scope)

            duplicate = self._duplicate_transition(current, incoming)
            if duplicate:
                return _json_copy(current)
            if self._duplicate_conflict(current, incoming):
                return _json_copy(current)

            contradictory = self._contradicts_existing_event(current, incoming)
            if contradictory:
                if expected_generation is not None and expected_generation != current["generation"]:
                    raise GenerationConflict(
                        f"expected generation {expected_generation}, current {current['generation']}"
                    )
                updated = self._apply_conflict(current, incoming)
                _validate_stored(updated, path)
                _check_team_directory(path.parent)
                _check_record_file(path)
                _atomic_write_json(path, updated)
                return _json_copy(updated)

            if expected_generation is not None and expected_generation != current["generation"]:
                raise GenerationConflict(
                    f"expected generation {expected_generation}, current {current['generation']}"
                )
            if current["execution_state"] in TERMINAL_EXECUTION_STATES:
                raise TerminalRegression(f"record is terminal ({current['execution_state']})")

            updated = self._apply_event(current, incoming)
            _validate_stored(updated, path)
            _atomic_write_json(path, updated)
            return _json_copy(updated)

    def _new_record(self, event: dict[str, Any]) -> dict[str, Any]:
        scope = event["scope"]
        return {
            "version": VERSION,
            "record_id": event["record_id"],
            "team": scope["team"],
            "repo_root": scope["repo_root"],
            "repo_key": scope.get("repo_key"),
            "task_id": scope["task_id"],
            "assignment_generation": scope["assignment_generation"],
            "jotarium_ref": scope.get("jotarium_ref"),
            "title": scope.get("title"),
            "owner": event["owner"],
            "transport_target": event["transport_target"],
            "execution_binding": None,
            "binding_generation": 0,
            "dispatch_state": "intended",
            "execution_state": "intended",
            "health_state": "ok",
            "created_at": event["at"],
            "updated_at": event["at"],
            "closed_at": None,
            "evidence": {},
            "transitions": [],
            "conflicts": [],
            "unknowns": [],
            "generation": 0,
        }

    def _ensure_unique_scope(self, scope: dict[str, Any], record_id: str) -> None:
        for other in self.iter_records(scope["team"]):
            if other["record_id"] == record_id:
                continue
            if (other["repo_root"] == scope["repo_root"]
                    and other["task_id"] == scope["task_id"]
                    and other["assignment_generation"] == scope["assignment_generation"]):
                raise InvalidEvent(
                    f"duplicate assignment scope already held by {other['record_id']}"
                )

    def _check_scope(self, record: dict[str, Any], scope: dict[str, Any]) -> None:
        expected = {
            "team": record["team"],
            "repo_root": record["repo_root"],
            "task_id": record["task_id"],
            "assignment_generation": record["assignment_generation"],
        }
        actual = {
            "team": scope["team"],
            "repo_root": scope["repo_root"],
            "task_id": scope["task_id"],
            "assignment_generation": scope["assignment_generation"],
        }
        if actual != expected:
            raise InvalidEvent("event scope does not match record scope")

    def _duplicate_transition(self, record: dict[str, Any], event: dict[str, Any]) -> bool:
        canonical = _canonical_event(event)
        for transition in record["transitions"]:
            if transition.get("event_id") != event["event_id"]:
                continue
            stored = {key: transition.get(key) for key in canonical}
            return _json_equal(stored, canonical)
        return False

    def _contradicts_existing_event(self, record: dict[str, Any], event: dict[str, Any]) -> bool:
        return any(
            transition.get("event_id") == event["event_id"]
            for transition in record["transitions"]
        )

    def _duplicate_conflict(self, record: dict[str, Any], event: dict[str, Any]) -> bool:
        canonical = _canonical_event(event)
        return any(
            conflict.get("event_id") == event["event_id"] and _json_equal(conflict.get("event"), canonical)
            for conflict in record.get("conflicts", [])
        )

    @staticmethod
    def _merge_evidence(record: dict[str, Any], refs: dict[str, Any]) -> None:
        for key, value in refs.items():
            if key in record["evidence"] and not _json_equal(record["evidence"][key], value):
                raise InvalidEvent(f"evidence reference {key} is immutable")
            record["evidence"][key] = _json_copy(value)

    def _append_transition(self, record: dict[str, Any], event: dict[str, Any], *, event_type: str | None = None,
                           event_id: str | None = None, payload: dict[str, Any] | None = None) -> None:
        canonical = _canonical_event(event)
        transition = {
            "seq": len(record["transitions"]) + 1,
            "event_id": event_id or canonical["event_id"],
            "type": event_type or canonical["type"],
            "at": canonical["at"],
            "actor": canonical["actor"],
            "owner": _json_copy(canonical["owner"]),
            "transport_target": _json_copy(canonical["transport_target"]),
            "evidence_refs": _json_copy(canonical["evidence_refs"]),
            "payload": _json_copy(canonical["payload"] if payload is None else payload),
        }
        record["transitions"].append(transition)
        record["generation"] += 1
        record["updated_at"] = canonical["at"]

    def _apply_conflict(self, current: dict[str, Any], event: dict[str, Any]) -> dict[str, Any]:
        updated = _json_copy(current)
        seq = len(updated["transitions"]) + 1
        conflict_id = f"conflict:{event['event_id']}:{seq}"
        updated["conflicts"].append({
            "event_id": event["event_id"],
            "event": _canonical_event(event),
        })
        self._append_transition(
            updated,
            event,
            event_type="evidence_conflict",
            event_id=conflict_id,
            payload={"conflicting_event_id": event["event_id"], "rejected_event": _canonical_event(event)},
        )
        updated["health_state"] = "conflicting_evidence"
        if updated["execution_state"] == "active_verified":
            updated["execution_state"] = "unknown"
            updated["unknowns"].append({
                "reason": "conflicting evidence after active proof",
                "at": event["at"],
                "event_id": event["event_id"],
            })
        return updated

    @staticmethod
    def _set_binding_if_absent(record: dict[str, Any], binding: dict[str, Any]) -> None:
        current = record.get("execution_binding")
        if current is None:
            record["execution_binding"] = _json_copy(binding)
            record["binding_generation"] = 1
        elif _binding_tuple(current) != _binding_tuple(binding):
            raise InvalidEvent("binding change requires an explicit binding_replaced event")

    @staticmethod
    def _mutate_state(record: dict[str, Any], event: dict[str, Any]) -> None:
        event_type = event["type"]

        if event_type in _INITIAL_TYPES:
            if record["generation"] != 0:
                raise InvalidEvent("assignment intent cannot rewrite an existing record")
            record["dispatch_state"] = "intended"
            record["execution_state"] = "intended"
        elif event_type == "brief_held":
            if record["dispatch_state"] in {"delivered", "uncertain"}:
                raise InvalidEvent("stale hold cannot regress positive or uncertain delivery")
            record["dispatch_state"] = "held"
            if record["execution_state"] == "intended":
                record["execution_state"] = "not_started"
        elif event_type == "brief_queued":
            if record["dispatch_state"] in {"delivered", "uncertain"}:
                raise InvalidEvent("stale queue cannot regress positive or uncertain delivery")
            record["dispatch_state"] = "queued"
            if record["execution_state"] == "intended":
                record["execution_state"] = "not_started"
        elif event_type == "brief_refused":
            if record["dispatch_state"] in {"delivered", "uncertain"}:
                raise InvalidEvent("refusal cannot regress delivery state")
            record["dispatch_state"] = "refused"
            record["execution_state"] = "not_started"
        elif event_type == "brief_delivered":
            if not _has_durable_evidence(event.get("evidence_refs") or {}):
                raise InvalidEvent("delivery requires durable evidence on the delivery event")
            binding = event.get("payload", {}).get("binding")
            if binding is not None:
                validated_binding = _validate_binding(binding, "binding")
                if record.get("execution_binding") is None:
                    _validate_binding_matches_transport(record, validated_binding, require=False)
                WorkRecordStore._set_binding_if_absent(record, validated_binding)
            record["dispatch_state"] = "delivered"
            if record["execution_state"] in {"intended", "not_started", "active_unknown", "unknown"}:
                record["execution_state"] = "delivered_unverified"
        elif event_type == "delivery_uncertain":
            if record["dispatch_state"] == "delivered":
                raise InvalidEvent("uncertainty cannot regress positive delivery")
            record["dispatch_state"] = "uncertain"
            record["execution_state"] = "active_unknown"
        elif event_type == "active_verified":
            if record["dispatch_state"] != "delivered":
                raise InvalidEvent("active proof requires positive durable delivery")
            _validate_owner_actor(record, event, "active proof")
            if record["health_state"] in {"conflicting_evidence", "evidence_corrupt"}:
                raise InvalidEvent("conflicting or corrupt evidence cannot produce verified active state")
            proof = _validate_positive_proof(record, event)
            current_binding = record.get("execution_binding")
            if current_binding is not None and _binding_tuple(current_binding) != _binding_tuple(proof):
                raise InvalidEvent("active proof does not match current binding; record binding_replaced first")
            if current_binding is None:
                _validate_binding_matches_transport(record, proof)
                record["execution_binding"] = _json_copy(proof)
                record["binding_generation"] = 1
            record["execution_state"] = "active_verified"
            if record["health_state"] == "binding_lost":
                record["health_state"] = "ok"
        elif event_type == "active_released":
            _validate_matching_task_evidence(record, event, "active release")
            record["execution_state"] = "released"
            record["closed_at"] = event["at"]
        elif event_type in {"report_accepted", "report_delivered", "report_visible"}:
            _validate_matching_task_evidence(record, event, "report")
            _validate_owner_actor(record, event, "report")
            record["execution_state"] = "reported"
        elif event_type in {"assignment_closed", "assignment_completed"}:
            _validate_matching_task_evidence(record, event, "close")
            record["execution_state"] = "closed"
            record["closed_at"] = event["at"]
        elif event_type == "assignment_failed":
            _validate_matching_task_evidence(record, event, "failure close")
            record["execution_state"] = "failed"
            record["closed_at"] = event["at"]
        elif event_type == "assignment_released":
            _validate_matching_task_evidence(record, event, "release")
            record["execution_state"] = "released"
            record["closed_at"] = event["at"]
        elif event_type == "assignment_cancelled":
            _validate_matching_task_evidence(record, event, "cancellation")
            record["execution_state"] = "cancelled"
            record["closed_at"] = event["at"]
        elif event_type == "binding_replaced":
            if not event.get("evidence_refs"):
                raise InvalidEvent("replacement requires explicit durable evidence")
            proof = _validate_positive_proof(record, event)
            current_binding = record.get("execution_binding")
            if current_binding is None or _binding_tuple(current_binding) != _binding_tuple(proof):
                record["binding_generation"] += 1
                if record["dispatch_state"] == "uncertain":
                    record["execution_state"] = "active_unknown"
                elif record["dispatch_state"] == "delivered":
                    record["execution_state"] = "delivered_unverified"
                else:
                    record["execution_state"] = "not_started"
            record["execution_binding"] = _json_copy(proof)
            if record["health_state"] == "binding_lost":
                record["health_state"] = "ok"
        elif event_type == "binding_lost":
            record["execution_state"] = "unknown"
            record["health_state"] = "binding_lost"
        elif event_type == "reconciled_orphan":
            record["execution_state"] = "orphaned"
            if record["health_state"] == "ok":
                record["health_state"] = "unknown"
        else:  # pragma: no cover - validate_event rejects this first
            raise InvalidEvent(f"unsupported event type {event_type!r}")


    def _apply_event(self, current: dict[str, Any], event: dict[str, Any]) -> dict[str, Any]:
        updated = _json_copy(current)
        self._merge_evidence(updated, event.get("evidence_refs") or {})
        self._mutate_state(updated, event)
        self._append_transition(updated, event)
        return updated

    def project(self, record: dict[str, Any]) -> dict[str, Any]:
        """Return the deterministic consumer projection for one validated record."""
        record = _validate_stored(record, Path("<projection>"))
        return _public_projection(record)

    def internal_projection(self, record: dict[str, Any]) -> dict[str, Any]:
        """Return internal binding/proof inputs for a future freshness join.

        This is not public board JSON and is not a live-active decision.  The
        current binding tuple is stored evidence; ``active_proof`` is only the
        latest accepted proof transition applicable to that binding generation.
        A caller must supply independent fresh positive evidence before making
        any current-liveness claim.  The result is detached from ``record``.
        """
        record = _validate_stored(record, Path("<projection>"))
        return _internal_projection(record)

    def internal_projection_inventory(self, team: str, *, repo_root: str | None = None) -> dict[str, Any]:
        """Read one exact team scope tolerantly for future consumer projection.

        Valid rows use the same strict path identity and replay validation as
        ``get``.  Corrupt record files become bounded unknown-coverage
        diagnostics keyed only by their safe path-derived team/record names;
        independent valid records still enumerate deterministically.  Team,
        root, link, unreadable-scope, or unsafe record-filename failures raise
        instead of masquerading as empty inventory.
        This method never mutates, quarantines, repairs, or bypasses writer
        uniqueness checks.
        """
        self._check_root()
        team = _safe_token(team, "team")
        canonical_repo = _canonical_repo_root(repo_root) if repo_root is not None else None
        base = self.root / team
        try:
            _check_team_directory(base)
        except OSError as exc:
            raise InvalidEvent("team record inventory is unreadable") from exc
        try:
            names = sorted(os.listdir(base))
        except FileNotFoundError:
            names = []
        except OSError as exc:
            raise InvalidEvent("team record inventory is unreadable") from exc
        try:
            _check_team_directory(base)
        except OSError as exc:
            raise InvalidEvent("team record inventory is unreadable") from exc
        paths = []
        for name in names:
            if not name.endswith(".json"):
                continue
            record_file = base / name
            if not _RECORD_ID.fullmatch(name[:-5]):
                raise CorruptRecord(record_file, "record filename is not a safe work-record identity")
            paths.append(record_file)

        records: list[dict[str, Any]] = []
        diagnostics: list[dict[str, Any]] = []
        for path in paths:
            record_id = path.name[:-5]
            try:
                record = self._read_path(path, team, record_id)
            except CorruptRecord:
                record = None
            if record is None:
                diagnostics.append({
                    "team": team,
                    "record_id": record_id,
                    "coverage": "unknown",
                    "reason": "corrupt_record",
                })
                continue
            if canonical_repo is not None and record["repo_root"] != canonical_repo:
                continue
            records.append(_internal_projection(record))

        if records and diagnostics:
            coverage = "partial_unknown"
        elif records:
            coverage = "complete"
        elif diagnostics:
            coverage = "unknown"
        else:
            coverage = "empty"
        return {
            "team": team,
            "repo_root": canonical_repo,
            "coverage": coverage,
            "records": records,
            "diagnostics": diagnostics,
        }
