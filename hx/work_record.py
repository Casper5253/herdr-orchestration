"""Machine-local authoritative assignment records.

This module is deliberately a pure storage/state-transition core.  It does not
read hc, provider files, Jotarium, or user-wide state.  Future integration must
supply already-validated actor and evidence facts: transport writers supply the
outbox/ledger ids they durably wrote, host-facing callers supply fresh positive
terminal/session proof, and recovery callers supply explicit replacement or
loss events.  A replacement binding starts without inherited active proof; a
separate positive proof event is required before ``active_verified``.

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
        json.dumps(value, sort_keys=True)
    except (TypeError, ValueError) as exc:
        raise InvalidEvent("payload must be JSON serializable") from exc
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
    repo_root = _nonblank(scope.get("repo_root"), "scope.repo_root")
    if not Path(repo_root).is_absolute():
        raise InvalidEvent("scope.repo_root must be absolute")
    repo_root = os.path.normpath(repo_root)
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
    if missing:
        raise bad(f"missing fields {sorted(missing)}")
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
        if not isinstance(record["repo_root"], str) or not Path(record["repo_root"]).is_absolute():
            raise bad("repo_root is not an absolute path")
        if (isinstance(record["assignment_generation"], bool)
                or not isinstance(record["assignment_generation"], int)
                or record["assignment_generation"] <= 0):
            raise bad("bad assignment generation")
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
            if not isinstance(transition.get("type"), str) or not transition.get("type"):
                raise bad("transition type is invalid")
            _timestamp(transition.get("at"), "transition.at")
            _nonblank(transition.get("actor"), "transition.actor")
            seen.add(event_id)
        if not isinstance(record["evidence"], dict):
            raise bad("evidence is not an object")
        _validate_evidence_refs(record["evidence"])
        if not all(isinstance(conflict, dict) for conflict in record["conflicts"]):
            raise bad("conflict entries are invalid")
        if not isinstance(record["unknowns"], list):
            raise bad("unknowns is not a list")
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
            json.dump(data, handle, indent=2, sort_keys=True)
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


def default_store_root() -> Path:
    """Machine-local record root proposed for integration callers."""
    return Path.home() / ".herdr-team" / "state" / "work-records"


class WorkRecordStore:
    """Store and mutate authoritative assignment records below ``root``."""

    def __init__(self, root: str | Path | None = None):
        self.root = Path(root) if root is not None else default_store_root()
        self.lock_path = self.root / "work-records.lock"

    def _path(self, team: str, record_id: str) -> Path:
        team = _safe_token(team, "team")
        if not _RECORD_ID.fullmatch(record_id or ""):
            raise InvalidEvent("record_id must be a safe wr_<id> token")
        return self.root / team / f"{record_id}.json"

    def get(self, team: str, record_id: str) -> dict[str, Any] | None:
        path = self._path(team, record_id)
        if not path.exists():
            return None
        try:
            with open(path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, json.JSONDecodeError) as exc:
            raise CorruptRecord(path, str(exc)) from exc
        return _validate_stored(data, path)

    def iter_records(self, team: str | None = None) -> Iterator[dict[str, Any]]:
        base = self.root / team if team else self.root
        if team:
            _safe_token(team, "team")
        if not base.exists():
            return
        paths = sorted(base.glob("*.json")) if team else sorted(self.root.glob("*/*.json"))
        for path in paths:
            try:
                with open(path, "r", encoding="utf-8") as handle:
                    data = json.load(handle)
            except (OSError, json.JSONDecodeError) as exc:
                raise CorruptRecord(path, str(exc)) from exc
            yield _validate_stored(data, path)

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
            return stored == canonical
        return False

    def _contradicts_existing_event(self, record: dict[str, Any], event: dict[str, Any]) -> bool:
        return any(
            transition.get("event_id") == event["event_id"]
            for transition in record["transitions"]
        )

    def _duplicate_conflict(self, record: dict[str, Any], event: dict[str, Any]) -> bool:
        canonical = _canonical_event(event)
        return any(
            conflict.get("event_id") == event["event_id"] and conflict.get("event") == canonical
            for conflict in record.get("conflicts", [])
        )

    def _merge_evidence(self, record: dict[str, Any], refs: dict[str, Any]) -> None:
        for key, value in refs.items():
            if key in record["evidence"] and record["evidence"][key] != value:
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
        return updated

    def _set_binding_if_absent(self, record: dict[str, Any], binding: dict[str, Any]) -> None:
        current = record.get("execution_binding")
        if current is None:
            record["execution_binding"] = _json_copy(binding)
            record["binding_generation"] = 1
        elif _binding_tuple(current) != _binding_tuple(binding):
            raise InvalidEvent("binding change requires an explicit binding_replaced event")

    def _apply_event(self, current: dict[str, Any], event: dict[str, Any]) -> dict[str, Any]:
        updated = _json_copy(current)
        self._merge_evidence(updated, event.get("evidence_refs") or {})
        event_type = event["type"]

        if event_type in _INITIAL_TYPES:
            if updated["generation"] != 0:
                raise InvalidEvent("assignment intent cannot rewrite an existing record")
            updated["dispatch_state"] = "intended"
            updated["execution_state"] = "intended"
        elif event_type == "brief_held":
            updated["dispatch_state"] = "held"
            if updated["execution_state"] == "intended":
                updated["execution_state"] = "not_started"
        elif event_type == "brief_queued":
            updated["dispatch_state"] = "queued"
            if updated["execution_state"] == "intended":
                updated["execution_state"] = "not_started"
        elif event_type == "brief_refused":
            if updated["dispatch_state"] in {"delivered", "uncertain"}:
                raise InvalidEvent("refusal cannot regress delivery state")
            updated["dispatch_state"] = "refused"
            updated["execution_state"] = "not_started"
        elif event_type == "brief_delivered":
            binding = event.get("payload", {}).get("binding")
            if binding is not None:
                self._set_binding_if_absent(updated, _validate_binding(binding, "binding"))
            updated["dispatch_state"] = "delivered"
            if updated["execution_state"] in {"intended", "not_started", "active_unknown", "unknown"}:
                updated["execution_state"] = "delivered_unverified"
        elif event_type == "delivery_uncertain":
            if updated["dispatch_state"] == "delivered":
                raise InvalidEvent("uncertainty cannot regress positive delivery")
            updated["dispatch_state"] = "uncertain"
            updated["execution_state"] = "active_unknown"
        elif event_type == "active_verified":
            proof = _validate_positive_proof(updated, event)
            current_binding = updated.get("execution_binding")
            if current_binding is not None and _binding_tuple(current_binding) != _binding_tuple(proof):
                raise InvalidEvent("active proof does not match current binding; record binding_replaced first")
            if current_binding is None:
                updated["execution_binding"] = _json_copy(proof)
                updated["binding_generation"] = 1
            updated["execution_state"] = "active_verified"
        elif event_type == "active_released":
            updated["execution_state"] = "released"
            updated["closed_at"] = event["at"]
        elif event_type in {"report_accepted", "report_delivered", "report_visible"}:
            updated["execution_state"] = "reported"
        elif event_type in {"assignment_closed", "assignment_completed"}:
            updated["execution_state"] = "closed"
            updated["closed_at"] = event["at"]
        elif event_type == "assignment_failed":
            updated["execution_state"] = "failed"
            updated["closed_at"] = event["at"]
        elif event_type == "assignment_released":
            updated["execution_state"] = "released"
            updated["closed_at"] = event["at"]
        elif event_type == "assignment_cancelled":
            updated["execution_state"] = "cancelled"
            updated["closed_at"] = event["at"]
        elif event_type == "binding_replaced":
            proof = _validate_positive_proof(updated, event)
            current_binding = updated.get("execution_binding")
            if current_binding is None or _binding_tuple(current_binding) != _binding_tuple(proof):
                updated["binding_generation"] += 1
                if updated["dispatch_state"] == "uncertain":
                    updated["execution_state"] = "active_unknown"
                elif updated["dispatch_state"] == "delivered":
                    updated["execution_state"] = "delivered_unverified"
                else:
                    updated["execution_state"] = "not_started"
            updated["execution_binding"] = _json_copy(proof)
            if updated["health_state"] == "binding_lost":
                updated["health_state"] = "ok"
        elif event_type == "binding_lost":
            updated["execution_state"] = "unknown"
            updated["health_state"] = "binding_lost"
        elif event_type == "reconciled_orphan":
            updated["execution_state"] = "orphaned"
            if updated["health_state"] == "ok":
                updated["health_state"] = "unknown"
        else:  # pragma: no cover - validate_event rejects this first
            raise InvalidEvent(f"unsupported event type {event_type!r}")

        self._append_transition(updated, event)
        return updated

    def project(self, record: dict[str, Any]) -> dict[str, Any]:
        """Return the deterministic consumer projection for one validated record."""
        binding = record.get("execution_binding") or {}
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
            "active": record["execution_state"] == "active_verified",
            "closed": record["execution_state"] in TERMINAL_EXECUTION_STATES,
            "binding_generation": record["binding_generation"],
            "session_id": binding.get("session_id"),
            "generation": record["generation"],
            "updated_at": record["updated_at"],
            "conflict_count": len(record.get("conflicts", [])),
        }
