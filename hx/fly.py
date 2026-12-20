"""Exclusive ownership of the v1 OpenCode seat."""

import copy
import datetime as dt
from dataclasses import dataclass
import json
import os
import re
from pathlib import Path
from uuid import uuid4

from hx import host, ledger, team_structure, usage

_NOTICE_KINDS = {"allocate", "release"}
_ACTIONS = {
    "allocate", "claim", "release",
    # Q-2013 names are retained so an existing log remains readable.  They are
    # legacy uncertain state, never positive proof that a retry is safe.
    "release-notify-claim", "release-notified", "release-notify-failed",
}
for _kind in _NOTICE_KINDS:
    _ACTIONS.update({
        f"{_kind}-notice-intent",
        f"{_kind}-notice-unsent",
        f"{_kind}-notice-delivered",
        f"{_kind}-notice-uncertain",
    })

_ATTEMPT_ACTION = "allocate-transport-attempt"
_RECEIPT_ACTION = "allocate-transport-receipt"
_ACTIONS.update({_ATTEMPT_ACTION, _RECEIPT_ACTION})
_RECEIPT_AUTHORITY = "hc-conditional-codex-advisory-v1"
_RECEIPT_TRANSPORT = "hc.send_checked"
_RECEIPT_PROOF_SCHEMA = "hx-fly-notice-receipt-ref/1"
_RECEIPT_REFERENCE = re.compile(r"notice-receipt:([a-f0-9]{32})")
_RECEIPT_KEYS = frozenset({
    "at", "action", "id", "lifecycle", "notice", "team", "target", "text",
    "sender_team", "sender_name", "sender_role", "sender_address", "sender_session",
    "sender_created_ms", "sender_pid",
    "recipient_team", "recipient_name", "recipient_role", "recipient_kind",
    "recipient_address", "recipient_session", "recipient_created_ms", "recipient_pid",
    "recipient_turn_before", "recipient_turn_after",
    "recipient_status_before", "recipient_status_after",
    "authority", "transport", "attempt",
})
_ATTEMPT_KEYS = _RECEIPT_KEYS - {"recipient_turn_after", "recipient_status_after", "attempt"}

# These are the host's explicit before-transport refusals.  A bare "pending" or
# an unknown reason is not enough: only these reasons prove no keys were sent.
_POSITIVE_UNSENT_REASONS = frozenset({
    "blocked", "finished", "unavailable", "status_mismatch", "not_found",
    "machine_unknown", "invalid_params", "config", "stalled",
    "agent_blocked", "agent_prompt_stalled",
})


def _location(team: str) -> Path:
    if not host.HC_LABEL.fullmatch(team):
        raise ValueError("invalid team label")
    return team_structure.state_dir() / f"fly-{team}.jsonl"


def _object_without_duplicate_keys(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key in flying-seat log")
        result[key] = value
    return result


def _events(path: Path) -> list[dict]:
    rows = []
    try:
        with path.open(encoding="utf-8") as handle:
            for line in handle:
                event = json.loads(line, object_pairs_hook=_object_without_duplicate_keys)
                if not isinstance(event, dict) or event.get("action") not in _ACTIONS:
                    raise ValueError("invalid flying-seat log")
                rows.append(event)
    except FileNotFoundError:
        pass
    for event in rows:
        action = event["action"]
        if action == "allocate" and event.get("pod") not in {"pod1", "pod2"}:
            raise ValueError("invalid flying-seat allocation")
        if action == "claim" and not all(isinstance(event.get(key), str) and event[key]
                                        for key in ("holder", "task", "terminal")):
            raise ValueError("invalid flying-seat claim")
    return rows


def _latest(events: list[dict], action: str) -> dict | None:
    return next((event for event in reversed(events) if event["action"] == action), None)


def _latest_index(events: list[dict], action: str) -> int | None:
    return next((index for index in range(len(events) - 1, -1, -1)
                 if events[index]["action"] == action), None)


def _allocation_fields(event: dict | None) -> dict:
    if event is None:
        return {"allocation": None, "allocation_id": None, "allocator": None,
                "allocator_role": None, "allocator_terminal": None, "allocator_session": None}
    return {
        "allocation": event.get("pod"),
        "allocation_id": event.get("id"),
        "allocator": event.get("by"),
        "allocator_role": event.get("by_role"),
        "allocator_terminal": event.get("by_terminal"),
        "allocator_session": event.get("by_session"),
    }


def _ownership(events: list[dict], seat: dict) -> dict:
    lifecycle = next((event for event in reversed(events) if event["action"] in {"claim", "release"}), None)
    allocation_event = _latest(events, "allocate")
    allocation_index = _latest_index(events, "allocate")
    release_index = _latest_index(events, "release")
    if allocation_index is not None and release_index is not None and release_index > allocation_index:
        allocation_event = None
    allocation = _allocation_fields(allocation_event)
    if lifecycle is None:
        return {"holder": seat.get("flying_holder"), "task": seat.get("flying_task"),
                "terminal": None, "claim_id": None, "release_id": None, **allocation}
    if lifecycle["action"] == "release":
        return {"holder": None, "task": None, "terminal": None,
                "claim_id": lifecycle.get("claim_id"), "release_id": lifecycle.get("id"), **allocation}
    return {
        **{key: lifecycle[key] for key in ("holder", "task", "terminal")},
        "session": lifecycle.get("session"),
        "claim_id": lifecycle.get("id"),
        "release_id": None,
        **allocation,
    }


def _status(path: Path, seat: dict) -> dict:
    return _ownership(_events(path), seat)


def status(team: str, seat: dict) -> dict:
    path = _location(team)
    with ledger.LeaseLock(path.with_suffix(".lock")):
        return _status(path, seat)


def is_holder(sender: dict, ownership: dict) -> bool:
    if not (ownership["holder"] == sender["name"] and ownership["terminal"] is not None
            and ownership["terminal"] == sender["address"]):
        return False
    session = ownership.get("session")
    return session is not None and session == sender.get("session_id")


def _append(path: Path, event: dict) -> None:
    with path.open("a", encoding="utf-8") as rows:
        rows.write(json.dumps(event, ensure_ascii=True) + "\n")
        rows.flush()
        os.fsync(rows.fileno())


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def _notice_rows(events: list[dict], kind: str, lifecycle: str | None) -> list[dict]:
    if not lifecycle:
        return []
    prefix = f"{kind}-notice-"
    return [event for event in events
            if event["action"].startswith(prefix) and event.get("lifecycle") == lifecycle]


def _legacy_release_rows(events: list[dict]) -> list[dict]:
    names = {"release-notify-claim", "release-notified", "release-notify-failed"}
    return [event for event in events if event["action"] in names]


_NOTICE_EVIDENCE_ACTIONS = {
    _ATTEMPT_ACTION, _RECEIPT_ACTION,
    "allocate-notice-unsent", "allocate-notice-delivered", "allocate-notice-uncertain",
}
_NOTICE_TIMELINE_ACTIONS = _NOTICE_EVIDENCE_ACTIONS | {"allocate-notice-intent"}
_NOTICE_BOUNDARY_ACTIONS = {"allocate", "claim", "release"}

# Q-2269 allocation notice transition table.  This is the single authority for
# classification, pretransport admission, and receipt reconciliation:
#
#   intended  --attempt-->  attempted
#   intended  --unsent--->  retryable      (positive before-transport refusal)
#   intended  --delivered>  delivered      (legacy no-transport-evidence history)
#   retryable --attempt-->  attempted
#   retryable --unsent--->  retryable      (repeated positive pretransport refusal)
#   retryable --delivered>  delivered      (legacy/no-attempt history only)
#   attempted --receipt-->  received       (exactly tied to the open attempt)
#   attempted --unsent--->  retryable      (positive no-transport for that attempt)
#   received  --delivered>  delivered      (modern receipt-backed outcome)
#   any open  --uncertain>  uncertain      (terminal hold)
#
# Every other ordering, duplicate, missing/extra binding, transport row after a
# terminal outcome, attempt without an intervening positive unsent, or boundary
# before delivery is contradictory and fails closed.  The reducer never treats
# malformed modern rows as legacy merely because an exact row is absent.
_ALLOCATE_NOTICE_TRANSITIONS = {
    "intended": {
        "attempt": "attempted", "unsent": "retryable",
        "delivered": "delivered", "uncertain": "uncertain",
    },
    "retryable": {
        "attempt": "attempted", "unsent": "retryable",
        "delivered": "delivered", "uncertain": "uncertain",
    },
    "attempted": {
        "receipt": "received", "unsent": "retryable", "uncertain": "uncertain",
    },
    "received": {"delivered": "delivered", "uncertain": "uncertain"},
}


@dataclass(frozen=True)
class AllocateNoticeAuthority:
    """Typed fixed-shape result of the allocation-notice transition reducer."""

    state: str
    phase: str
    rows: tuple[dict, ...]
    intent: dict | None
    allocation: dict | None
    allocation_index: int | None
    intent_index: int | None
    error: str | None
    legacy: bool = False
    receipt_open: bool = False


def _authority(state: str, phase: str, rows: list[dict] | tuple[dict, ...] = (), *,
               intent: dict | None = None, allocation: dict | None = None,
               allocation_index: int | None = None, intent_index: int | None = None,
               error: str | None = None, legacy: bool = False,
               receipt_open: bool = False) -> AllocateNoticeAuthority:
    return AllocateNoticeAuthority(
        state=state, phase=phase, rows=tuple(rows), intent=intent,
        allocation=allocation, allocation_index=allocation_index,
        intent_index=intent_index, error=error, legacy=legacy,
        receipt_open=receipt_open,
    )


def _notice_action_kind(action: str) -> str | None:
    if action == _ATTEMPT_ACTION:
        return "attempt"
    if action == _RECEIPT_ACTION:
        return "receipt"
    if action == "allocate-notice-unsent":
        return "unsent"
    if action == "allocate-notice-delivered":
        return "delivered"
    if action == "allocate-notice-uncertain":
        return "uncertain"
    return None


def _positive_foreign_transport(row: dict, lifecycle: str, notice: str) -> bool:
    """Whether both positive bindings demonstrably belong to another notice."""
    row_lifecycle = row.get("lifecycle")
    row_notice = row.get("notice")
    return bool(
        _valid_receipt_id(row_lifecycle) and row_lifecycle != lifecycle
        and _valid_receipt_id(row_notice) and row_notice != notice
    )


def _transport_row_relevant(row: dict, lifecycle: str, notice: str) -> bool:
    if row.get("lifecycle") == lifecycle or row.get("notice") == notice:
        return True
    return not _positive_foreign_transport(row, lifecycle, notice)


def _expect_transport_shape(row: dict, intent: dict, allocation: dict, *, receipt: bool) -> str | None:
    expected_keys = _RECEIPT_KEYS if receipt else _ATTEMPT_KEYS
    if set(row) != expected_keys:
        return "authoritative notice transport evidence is malformed"
    if (not _valid_iso_timestamp(row.get("at"))
            or not _valid_receipt_id(row.get("id"))
            or row.get("lifecycle") != intent.get("lifecycle")
            or row.get("notice") != intent.get("id")
            or row.get("team") != intent.get("team")
            or row.get("target") != intent.get("target")
            or row.get("text") != intent.get("text")
            or row.get("authority") != _RECEIPT_AUTHORITY
            or row.get("transport") != _RECEIPT_TRANSPORT):
        return "notice transport evidence does not match the current lifecycle or authority"
    pod = str(allocation.get("pod") or "")
    expected_target = f"sol{pod[-1]}" if pod in {"pod1", "pod2"} else ""
    expected_recipient = f"{intent.get('team')}-{expected_target}"
    if (row.get("sender_team") != intent.get("team")
            or row.get("sender_name") != intent.get("by")
            or row.get("sender_role") != intent.get("by_role")
            or row.get("sender_address") != intent.get("by_terminal")
            or row.get("sender_session") != intent.get("by_session")
            or row.get("sender_created_ms") != intent.get("by_created_ms")
            or row.get("sender_pid") != intent.get("by_pid")
            or row.get("recipient_team") != intent.get("team")
            or row.get("recipient_name") != expected_recipient
            or row.get("recipient_role") != expected_target
            or row.get("recipient_kind") != "codex"
            or not _positive_receipt_identity(row, "sender")
            or not _positive_receipt_identity(row, "recipient")):
        return "notice transport evidence sender or recipient binding does not match its lifecycle"
    turn_before = row.get("recipient_turn_before")
    if (type(turn_before) is not int or turn_before < 0
            or row.get("recipient_status_before") not in {"idle", "done"}):
        return "notice transport evidence lacks exact receiver turn and status evidence"
    if receipt:
        turn_after = row.get("recipient_turn_after")
        if (type(turn_after) is not int or turn_after <= turn_before
                or row.get("recipient_status_after") not in host.STATUSES
                or not _valid_receipt_id(row.get("attempt"))):
            return "notice receipt lacks exact receiver-turn advancement or attempt identity"
    return None


def _validate_allocation_intent(intent: dict, allocation: dict, team: str | None = None) -> str | None:
    pod = str(allocation.get("pod") or "")
    expected_target = f"sol{pod[-1]}" if pod in {"pod1", "pod2"} else ""
    if (intent.get("target") != expected_target
            or intent.get("text") != f"ALLOCATE opencode {pod}"):
        return "allocation notice target or text conflicts with its lifecycle"
    if team is not None and intent.get("team") != team:
        return "allocation notice team conflicts with its lifecycle log"
    allocator_fields = ("by", "by_terminal", "by_session", "by_created_ms", "by_pid")
    if any(intent.get(field) != allocation.get(field) for field in allocator_fields):
        return "allocation notice allocator conflicts with its lifecycle"
    if (intent.get("by_role") is not None
            and intent.get("by_role") != allocation.get("by_role")):
        return "allocation notice allocator role conflicts with its lifecycle"
    return None


def _allocation_validation(events: list[dict], lifecycle: str) -> tuple[int | None, dict | None, str | None]:
    if not _valid_receipt_id(lifecycle):
        return None, None, "allocation notice lifecycle is invalid"
    positions = [(index, event) for index, event in enumerate(events)
                 if event["action"] == "allocate" and event.get("id") == lifecycle]
    if len(positions) != 1:
        return None, None, "allocation lifecycle is missing or ambiguous"
    index, allocation = positions[0]
    latest_allocation = _latest(events, "allocate")
    if latest_allocation is None or latest_allocation.get("id") != lifecycle:
        return None, None, "allocation lifecycle was replaced"
    return index, allocation, None


def _allocate_notice_authority(events: list[dict], lifecycle: str, team: str | None = None) -> AllocateNoticeAuthority:
    """Reduce the current allocation notice through the explicit transition table.

    Evidence after the unique current allocation is never discarded merely for
    carrying a bad lifecycle.  A transport row is ignored as unrelated only when
    both its lifecycle and notice are positive, valid, different identities.
    """
    allocation_index, allocation, error = _allocation_validation(events, lifecycle)
    if error is not None:
        return _authority("uncertain", "contradictory", error=error)

    exact_intents = [(index, event) for index, event in enumerate(events)
                     if event["action"] == "allocate-notice-intent"
                     and event.get("lifecycle") == lifecycle]
    if len(exact_intents) > 1:
        return _authority("uncertain", "contradictory", allocation=allocation,
                          allocation_index=allocation_index,
                          error="allocation notice intent is missing or ambiguous")

    # An intent cannot exist before transport in another lifecycle when it is
    # physically inside this allocation's exclusive lifetime.  Missing or wrong
    # lifecycle on such modern evidence is therefore contradictory rather than
    # proof that the lifecycle was never notified.
    window = events[allocation_index + 1:]
    if not exact_intents:
        related = []
        for row in window:
            action = row["action"]
            if action in {"claim", "release", "allocate"}:
                related.append(row)
            elif action == "allocate-notice-intent":
                related.append(row)
            elif action in _NOTICE_EVIDENCE_ACTIONS:
                if row.get("lifecycle") == lifecycle or not (
                        _valid_receipt_id(row.get("lifecycle"))
                        and row.get("lifecycle") != lifecycle
                        and _valid_receipt_id(row.get("notice"))):
                    related.append(row)
        if not related:
            return _authority("needed", "allocated", allocation=allocation,
                              allocation_index=allocation_index)
        return _authority("uncertain", "contradictory", related, allocation=allocation,
                          allocation_index=allocation_index,
                          error="allocation notice intent is missing or ambiguous")

    intent_index, intent = exact_intents[0]
    notice = intent.get("id")
    if not _valid_receipt_id(notice):
        return _authority("uncertain", "contradictory", allocation=allocation,
                          allocation_index=allocation_index, intent=intent,
                          intent_index=intent_index,
                          error="allocation notice identity is invalid")
    if not allocation_index < intent_index:
        return _authority("uncertain", "contradictory", allocation=allocation,
                          allocation_index=allocation_index, intent=intent,
                          intent_index=intent_index,
                          error="allocation notice causal ordering is invalid")
    intent_error = _validate_allocation_intent(intent, allocation, team)
    if intent_error is not None:
        return _authority("uncertain", "contradictory", allocation=allocation,
                          allocation_index=allocation_index, intent=intent,
                          intent_index=intent_index, error=intent_error)

    rows: list[dict] = []
    for index in range(allocation_index + 1, len(events)):
        row = events[index]
        action = row["action"]
        if index == intent_index or action in _NOTICE_BOUNDARY_ACTIONS:
            rows.append(row)
        elif action in _NOTICE_EVIDENCE_ACTIONS and _transport_row_relevant(row, lifecycle, notice):
            rows.append(row)
        elif action == "allocate-notice-intent":
            rows.append(row)

    # Identity collisions before this allocation cannot be dismissed as history
    # when they reuse the exact lifecycle or notice now under authority.
    for row in events[:allocation_index]:
        if row["action"] in _NOTICE_TIMELINE_ACTIONS and (
                row.get("lifecycle") == lifecycle or row.get("notice") == notice
                or (row["action"] == "allocate-notice-intent" and row.get("id") == notice)):
            return _authority("uncertain", "contradictory", rows, intent=intent,
                              allocation=allocation, allocation_index=allocation_index,
                              intent_index=intent_index,
                              error="allocation notice identity conflicts with prior history")

    phase = "intended"
    reduced: list[dict] = []
    seen_intent = False
    terminal = False
    lifecycle_closed = False
    transport_seen = False
    latest_attempt: dict | None = None
    receipt: dict | None = None
    attempt_ids: set[str] = set()
    reducible_error = None

    def fail(message: str) -> None:
        nonlocal reducible_error
        if reducible_error is None:
            reducible_error = message

    def transport_id_is_unique(row: dict) -> bool:
        return sum(
            1 for event in events
            if event["action"] in {_ATTEMPT_ACTION, _RECEIPT_ACTION}
            and event.get("id") == row.get("id")
        ) == 1

    for row in rows:
        action = row["action"]
        if action in _NOTICE_BOUNDARY_ACTIONS:
            if action == "allocate":
                fail("allocation lifecycle is missing or ambiguous")
            elif phase != "delivered":
                fail("allocation notice is stale after claim, release, or reallocation")
            else:
                lifecycle_closed = True
            continue
        if row is intent:
            if seen_intent or terminal or lifecycle_closed or reduced:
                fail("allocation notice intent is conflicting or ambiguous")
            seen_intent = True
            reduced.append(row)
            continue
        kind = _notice_action_kind(action)
        if kind is None:
            if action == "allocate-notice-intent":
                fail("allocation notice intent is conflicting or ambiguous")
            continue
        if not seen_intent:
            fail("allocation evidence precedes its notice intent")
        if terminal:
            fail("allocation terminal outcome conflicts with later evidence")
        if lifecycle_closed:
            fail("allocation notice evidence is stale after claim, release, or reallocation")
        if row.get("lifecycle") != lifecycle:
            fail("related allocation evidence has conflicting lifecycle binding")
        if action in {_ATTEMPT_ACTION, _RECEIPT_ACTION}:
            if row.get("notice") != notice:
                fail("related allocation transport has conflicting notice binding")
        elif "notice" in row:
            if row.get("notice") != notice:
                fail("related allocation outcome has conflicting notice binding")
        elif not (kind == "unsent" and not transport_seen):
            fail("transport-era allocation outcome lacks exact notice binding")
        if reducible_error is not None:
            reduced.append(row)
            continue

        next_phase = _ALLOCATE_NOTICE_TRANSITIONS.get(phase, {}).get(kind)
        if next_phase is None:
            fail(f"allocation {kind} evidence is not a legal next transition")
        elif kind == "attempt":
            shape_error = _expect_transport_shape(row, intent, allocation, receipt=False)
            if shape_error is not None:
                fail(shape_error)
            elif row["id"] in attempt_ids or not transport_id_is_unique(row):
                fail("allocation transport attempt identity is reused")
            else:
                attempt_ids.add(row["id"])
                latest_attempt = row
                transport_seen = True
                phase = next_phase
        elif kind == "receipt":
            if latest_attempt is None or row.get("attempt") != latest_attempt.get("id"):
                fail("allocation receipt is not tied to the open transport attempt")
            if not transport_id_is_unique(row):
                fail("allocation receipt identity is reused")
            shape_error = _expect_transport_shape(row, intent, allocation, receipt=True)
            if shape_error is not None:
                fail(shape_error)
            elif not _same_receipt_identity(latest_attempt, row, "sender") or not _same_receipt_identity(latest_attempt, row, "recipient"):
                fail("notice receipt sender or recipient binding does not match its transport attempt")
            elif (latest_attempt.get("recipient_turn_before") != row.get("recipient_turn_before")
                    or latest_attempt.get("recipient_status_before") != row.get("recipient_status_before")):
                fail("notice receipt receiver turn or status does not match its transport attempt")
            else:
                receipt = row
                transport_seen = True
                phase = next_phase
        elif kind == "unsent":
            phase = next_phase
        elif kind == "uncertain":
            phase = next_phase
            terminal = True
        elif kind == "delivered":
            if phase == "received" or not transport_seen:
                # Pre-receipt schema history: the implementation only appended
                # this outcome after its notifier returned delivered.  It is
                # legacy authority, not proof evidence for a modern receipt.
                phase = next_phase
                terminal = True
            else:
                fail("allocation delivered outcome is not a legal next transition")
        reduced.append(row)

    if reducible_error is not None:
        return _authority("uncertain", "contradictory", reduced, intent=intent,
                          allocation=allocation, allocation_index=allocation_index,
                          intent_index=intent_index, error=reducible_error)
    if phase == "retryable":
        state = "retryable"
    elif phase == "delivered":
        state = "done"
    elif phase in {"intended", "attempted", "uncertain"}:
        state = "uncertain"
    elif phase == "received":
        state = "uncertain"
    else:
        state = "uncertain"
    return _authority(state, phase, reduced, intent=intent, allocation=allocation,
                      allocation_index=allocation_index, intent_index=intent_index,
                      legacy=not transport_seen, receipt_open=phase == "received" and receipt is not None)


def _legacy_positive_allocation(events: list[dict], allocation_index: int) -> bool:
    """True only for the unambiguous Q-2013 no-id positive allocation shape."""
    allocation = events[allocation_index]
    if "id" in allocation:
        return False
    modern_fields = {"by_role", "by_session", "by_created_ms", "by_pid"}
    if any(field in allocation for field in modern_fields):
        return False
    return not any(event["action"] in _NOTICE_TIMELINE_ACTIONS
                   for event in events[allocation_index + 1:])


def _notice_state(events: list[dict], kind: str, lifecycle: str | None) -> str:
    if kind == "allocate":
        if lifecycle is None:
            return "needed"
        return _allocate_notice_authority(events, lifecycle).state
    rows = _notice_rows(events, kind, lifecycle)
    if rows:
        if any(event["action"] == f"{kind}-notice-delivered" for event in rows):
            return "done"
        latest = rows[-1]["action"]
        if latest == f"{kind}-notice-unsent":
            return "retryable"
        return "uncertain"
    if kind == "release" and _legacy_release_rows(events):
        legacy = _legacy_release_rows(events)
        release_count = sum(1 for event in events if event["action"] == "release")
        if release_count == 1:
            if any(event["action"] == "release-notified" for event in legacy):
                return "done"
            latest = legacy[-1]
            if (latest["action"] == "release-notify-failed"
                    and _positive_unsent("pending", str(latest.get("reason") or ""))):
                return "retryable"
            # The old failed state conflated positive no-attempt with uncertainty.
            return "uncertain"
    return "needed"


def _open_intent(rows: list[dict], kind: str) -> dict | None:
    return next((event for event in reversed(rows)
                 if event["action"] == f"{kind}-notice-intent"), None)


def _notice_intent(kind: str, lifecycle: str, sender: dict, target: str, text: str) -> dict:
    event = {
        "at": _now(),
        "action": f"{kind}-notice-intent",
        "id": uuid4().hex,
        "lifecycle": lifecycle,
        "by": sender["name"],
        "by_terminal": sender.get("address"),
        "by_session": sender.get("session_id"),
        "by_created_ms": sender.get("created_ms"),
        "by_pid": sender.get("pid"),
        "target": target,
        "text": text,
    }
    if kind == "allocate":
        event["team"] = sender["team"]
        event["by_role"] = sender.get("role")
    return event


def _positive_unsent(state: str | None, reason: str | None) -> bool:
    if state in {"refused", "unsent", "not-attempted"}:
        return True
    clean = str(reason or "")
    try:
        from hx import say

        unsent_reasons = say.UNSENT_REASONS
    except (ImportError, AttributeError):
        unsent_reasons = _POSITIVE_UNSENT_REASONS
    if state == "pending" and clean in unsent_reasons:
        return True
    if state == "pending" and (
            clean in {"delivery in flight", "compaction active"}
            or clean.startswith("compaction ")
            or clean.startswith("reset ")
            or clean.startswith("cannot verify an empty idle composer")):
        return True
    return state == "failed" and clean.startswith("not attempted")


def _outcome_action(kind: str, state: str | None, reason: str | None) -> str:
    if state == "delivered":
        return f"{kind}-notice-delivered"
    if _positive_unsent(state, reason):
        return f"{kind}-notice-unsent"
    return f"{kind}-notice-uncertain"


def _append_notice_outcome(path: Path, intent: dict, outcome: str, reason: str | None, *, locked: bool = False) -> None:
    kind = intent["action"].split("-notice-", 1)[0]
    event = {"at": _now(), "action": f"{kind}-notice-{outcome}",
             "lifecycle": intent["lifecycle"], "notice": intent["id"],
             "reason": reason or outcome}
    if locked:
        _append(path, event)
    else:
        with ledger.LeaseLock(path.with_suffix(".lock")):
            _append(path, event)


def _send_notice(path: Path, intent: dict, notifier, *, locked: bool = False) -> None:
    kind = intent["action"].split("-notice-", 1)[0]
    try:
        state, reason = notifier(intent["target"], intent["text"])
    except BaseException:
        try:
            _append_notice_outcome(path, intent, "uncertain", "notifier raised", locked=locked)
        finally:
            raise
    outcome = _outcome_action(kind, state, reason).rsplit("-", 1)[-1]
    _append_notice_outcome(path, intent, outcome, reason, locked=locked)
    if state == "delivered":
        return
    if outcome == "unsent":
        raise ValueError(f"{kind} notice to {intent['target']} was refused before transport: {reason or state}")
    raise ValueError(
        f"{kind} notice to {intent['target']} is uncertain: {reason or state}; "
        f"reconcile notice {intent['id']} with matched proof before retrying"
    )


def _receipt_reference_proof(proof):
    if isinstance(proof, str):
        match = _RECEIPT_REFERENCE.fullmatch(proof)
        if match is None:
            return None
        return {"schema": _RECEIPT_PROOF_SCHEMA, "notice": match.group(1)}
    if isinstance(proof, dict) and proof.get("schema") == _RECEIPT_PROOF_SCHEMA:
        return proof
    return None


def _valid_receipt_id(value) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{32}", value) is not None


def _proof_verdict(proof, intent: dict | None, verifier=None) -> tuple[bool, str | None]:
    """Verify proof through the shared authority; never trust bare claims.

    A typed ``notice-receipt:<notice-id>`` reference only names durable evidence;
    the authority must reread and validate that evidence.  A bare notice id or
    self-asserted delivered state is only an identifier or claim, never proof.
    """
    if isinstance(proof, str):
        referenced = _receipt_reference_proof(proof)
        if referenced is None:
            return False, "bare notice id is not verified delivery proof"
        proof = referenced
    if intent is None or proof is None or not isinstance(proof, dict):
        return False, None
    referenced = _receipt_reference_proof(proof)
    if referenced is not None:
        bound = set(proof) == {"schema", "notice"} and _valid_receipt_id(proof.get("notice"))
    else:
        notice = proof.get("notice") or proof.get("notice_id")
        lifecycle = proof.get("lifecycle") or proof.get("lifecycle_id")
        bound = notice == intent["id"] and lifecycle == intent["lifecycle"]
        if proof.get("target") is not None and proof.get("target") != intent.get("target"):
            bound = False
        if proof.get("text") is not None and proof.get("text") != intent.get("text"):
            bound = False
    if not bound:
        return False, None
    if verifier is None:
        verifier = getattr(host, "verify_notice_receipt", None)
    if verifier is None:
        return False, "proof capability unavailable: no verified notice receipt authority"
    try:
        verified = verifier(proof, intent)
    except (OSError, ValueError, TypeError, RuntimeError) as exc:
        return False, f"proof capability unavailable: {exc}"
    matched = verified is True or (isinstance(verified, dict) and verified.get("verified") is True)
    if matched:
        return True, None
    reason = verified.get("reason") if isinstance(verified, dict) else None
    if isinstance(reason, str) and reason.strip():
        return False, reason
    return False, "verified proof authority rejected the receipt"


def _proof_matches(proof, intent: dict | None, verifier=None) -> bool:
    matched, _error = _proof_verdict(proof, intent, verifier)
    return matched


def _receipt_reject(reason: str) -> dict:
    return {"verified": False, "reason": reason}


def _valid_iso_timestamp(value) -> bool:
    if not isinstance(value, str) or not value:
        return False
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return False
    return parsed.tzinfo is not None


def _positive_receipt_identity(row: dict, prefix: str) -> bool:
    address = row.get(f"{prefix}_address")
    session = row.get(f"{prefix}_session")
    created = row.get(f"{prefix}_created_ms")
    pid = row.get(f"{prefix}_pid")
    return bool(
        isinstance(address, str) and address.strip()
        and isinstance(session, str) and session.strip()
        and type(created) is int and created > 0
        and type(pid) is int and pid > 0
    )


def _same_receipt_identity(first: dict, second: dict, prefix: str) -> bool:
    fields = (
        "team", "name", "role", "address", "session", "created_ms", "pid",
    )
    return all(
        first.get(f"{prefix}_{field}") == second.get(f"{prefix}_{field}")
        for field in fields
    )


def _verify_notice_receipt(proof, intent: dict | None):
    """Verify one durable allocate receipt against the current lifecycle log.

    The proof is only a typed reference.  This function rereads the authoritative
    lifecycle log, requires exactly one structurally valid receipt, and rejects
    stale, duplicated, contradictory, or self-asserted evidence.  Allocation
    callers invoke it while holding that lifecycle's lock.
    """
    if (not isinstance(proof, dict) or set(proof) != {"schema", "notice"}
            or proof.get("schema") != _RECEIPT_PROOF_SCHEMA
            or not _valid_receipt_id(proof.get("notice"))):
        return _receipt_reject("unsupported notice receipt proof")
    if not isinstance(intent, dict) or intent.get("action") != "allocate-notice-intent":
        return _receipt_reject("notice receipt authority only supports current allocate notices")
    team = intent.get("team")
    if not isinstance(team, str) or not host.HC_LABEL.fullmatch(team):
        return _receipt_reject("cannot establish exact team for the notice lifecycle")
    try:
        events = _events(_location(team))
    except (OSError, ValueError) as exc:
        return _receipt_reject(f"cannot establish delivered proof because the lifecycle log is unreadable or corrupt: {exc}")

    notice = proof["notice"]
    intent_positions = [(index, row) for index, row in enumerate(events)
                        if row["action"] == "allocate-notice-intent" and row.get("id") == notice]
    if len(intent_positions) != 1 or intent_positions[0][1] != intent:
        return _receipt_reject("notice lifecycle changed or conflicting intents make the receipt ambiguous")
    intent_index, recorded_intent = intent_positions[0]
    lifecycle = recorded_intent.get("lifecycle")
    if not _valid_receipt_id(lifecycle):
        return _receipt_reject("cannot establish the current notice lifecycle generation")
    authority = _allocate_notice_authority(events, lifecycle, team)
    if authority.error is not None:
        return _receipt_reject(f"cannot establish exact notice lifecycle authority: {authority.error}")
    if authority.intent is not recorded_intent or authority.intent_index != intent_index:
        return _receipt_reject("notice receipt does not belong to the unique current notice authority")
    if not authority.receipt_open:
        return _receipt_reject(
            "cannot establish delivered proof from target generation, transport attempt, "
            "and receipt evidence: no authoritative receipt for the current notice"
        )
    allocation_index = authority.allocation_index
    allocation = authority.allocation
    for event in events[allocation_index + 1:]:
        if event["action"] in {"allocate", "claim", "release"}:
            return _receipt_reject("notice receipt is stale after claim, release, or reallocation")

    pod = str(allocation.get("pod") or "")
    expected_target = f"sol{pod[-1]}" if pod in {"pod1", "pod2"} else ""
    expected_text = f"ALLOCATE opencode {pod}"
    if (recorded_intent.get("target") != expected_target
            or recorded_intent.get("text") != expected_text):
        return _receipt_reject("notice receipt target or text does not match its allocation lifecycle")
    if (recorded_intent.get("team") != team
            or recorded_intent.get("by") != allocation.get("by")
            or recorded_intent.get("by_role") != allocation.get("by_role")
            or recorded_intent.get("by_terminal") != allocation.get("by_terminal")
            or recorded_intent.get("by_session") != allocation.get("by_session")
            or recorded_intent.get("by_created_ms") != allocation.get("by_created_ms")
            or recorded_intent.get("by_pid") != allocation.get("by_pid")):
        return _receipt_reject("notice allocator identity does not match its allocation lifecycle")

    lifecycle_receipts = [row for row in events
                          if row["action"] == _RECEIPT_ACTION and row.get("lifecycle") == lifecycle]
    if len(lifecycle_receipts) > 1 or (lifecycle_receipts and lifecycle_receipts[0].get("notice") != notice):
        return _receipt_reject("conflicting receipts in the notice lifecycle make delivery unproven")
    if any(row["action"] == _ATTEMPT_ACTION and row.get("lifecycle") == lifecycle
           and row.get("notice") != notice for row in events):
        return _receipt_reject("conflicting transport attempts in the notice lifecycle make delivery unproven")
    candidates = [(index, row) for index, row in enumerate(events)
                  if row["action"] == _RECEIPT_ACTION and row.get("notice") == notice]
    if not candidates:
        return _receipt_reject(
            "cannot establish delivered proof from target generation, transport attempt, "
            "and receipt evidence: no authoritative receipt for the current notice"
        )
    if len(candidates) != 1:
        return _receipt_reject("duplicated or ambiguous notice receipts make delivery unproven")
    receipt_index, receipt = candidates[0]
    if any(index > receipt_index and event["action"] == _ATTEMPT_ACTION
           and event.get("lifecycle") == lifecycle and event.get("notice") == notice
           for index, event in enumerate(events)):
        return _receipt_reject("notice receipt conflicts with a later transport attempt")
    outcome_actions = {"allocate-notice-delivered", "allocate-notice-uncertain"}
    if any(event["action"] in outcome_actions
           and (event.get("lifecycle") == lifecycle or event.get("notice") == notice)
           for event in events):
        return _receipt_reject("notice receipt conflicts with existing outcome evidence")
    if receipt_index <= intent_index:
        return _receipt_reject("notice receipt ordering contradicts the lifecycle log")
    if set(receipt) != _RECEIPT_KEYS:
        return _receipt_reject("authoritative notice receipt is malformed")
    if (not _valid_iso_timestamp(receipt.get("at"))
            or not _valid_receipt_id(receipt.get("id"))
            or not _valid_receipt_id(receipt.get("lifecycle"))
            or not _valid_receipt_id(receipt.get("notice"))):
        return _receipt_reject("authoritative notice receipt has invalid identity or timestamp evidence")
    if sum(1 for row in events if row["action"] == _RECEIPT_ACTION and row.get("id") == receipt.get("id")) != 1:
        return _receipt_reject("notice receipt identity is duplicated")
    if (receipt.get("lifecycle") != lifecycle or receipt.get("notice") != recorded_intent.get("id")
            or receipt.get("team") != team
            or receipt.get("target") != recorded_intent.get("target")
            or receipt.get("text") != recorded_intent.get("text")):
        return _receipt_reject("notice receipt does not match the current notice lifecycle, target, or text")

    if (receipt.get("sender_team") != team
            or receipt.get("sender_name") != recorded_intent.get("by")
            or receipt.get("sender_role") != recorded_intent.get("by_role")
            or receipt.get("sender_address") != recorded_intent.get("by_terminal")
            or receipt.get("sender_session") != recorded_intent.get("by_session")
            or receipt.get("sender_created_ms") != recorded_intent.get("by_created_ms")
            or receipt.get("sender_pid") != recorded_intent.get("by_pid")
            or not isinstance(receipt.get("sender_name"), str) or not receipt.get("sender_name", "").strip()
            or not isinstance(receipt.get("sender_role"), str) or not receipt.get("sender_role", "").strip()
            or not _positive_receipt_identity(receipt, "sender")):
        return _receipt_reject("notice receipt sender identity, generation, session, or PID does not match")

    attempt_id = receipt.get("attempt")
    if not _valid_receipt_id(attempt_id):
        return _receipt_reject("notice receipt does not identify its exact transport attempt")
    attempt_rows = [(index, row) for index, row in enumerate(events)
                    if row["action"] == _ATTEMPT_ACTION and row.get("id") == attempt_id]
    if len(attempt_rows) != 1:
        return _receipt_reject("notice receipt transport attempt is missing or ambiguous")
    attempt_index, attempt = attempt_rows[0]
    if not allocation_index < intent_index < attempt_index < receipt_index:
        return _receipt_reject("notice causal ordering contradicts the lifecycle log")
    if any(index > attempt_index and event["action"] == "allocate-notice-unsent"
           and (event.get("lifecycle") == lifecycle or event.get("notice") == notice)
           for index, event in enumerate(events)):
        return _receipt_reject("notice receipt conflicts with a later no-transport outcome")
    attempt_positions = [index for index, event in enumerate(events)
                         if event["action"] == _ATTEMPT_ACTION
                         and event.get("lifecycle") == lifecycle
                         and event.get("notice") == notice
                         and index <= attempt_index]
    for position in attempt_positions[:-1]:
        next_attempt = next(index for index in attempt_positions if index > position)
        if not any(position < index < next_attempt
                   and event["action"] == "allocate-notice-unsent"
                   and event.get("lifecycle") == lifecycle
                   and event.get("notice") == notice
                   for index, event in enumerate(events)):
            return _receipt_reject("prior transport attempt lacks positive no-transport evidence")
    if set(attempt) != _ATTEMPT_KEYS:
        return _receipt_reject("authoritative notice transport attempt is malformed")
    if (not _valid_iso_timestamp(attempt.get("at"))
            or not _valid_receipt_id(attempt.get("lifecycle"))
            or not _valid_receipt_id(attempt.get("notice"))
            or attempt.get("lifecycle") != lifecycle
            or attempt.get("notice") != notice
            or attempt.get("team") != team
            or attempt.get("target") != recorded_intent.get("target")
            or attempt.get("text") != recorded_intent.get("text")
            or attempt.get("authority") != _RECEIPT_AUTHORITY
            or attempt.get("transport") != _RECEIPT_TRANSPORT):
        return _receipt_reject("notice transport attempt does not match the current lifecycle or authority")
    if not _same_receipt_identity(attempt, receipt, "sender") or not _same_receipt_identity(attempt, receipt, "recipient"):
        return _receipt_reject("notice receipt sender or recipient binding does not match its transport attempt")
    if (attempt.get("recipient_turn_before") != receipt.get("recipient_turn_before")
            or attempt.get("recipient_status_before") != receipt.get("recipient_status_before")):
        return _receipt_reject("notice receipt receiver turn or status does not match its transport attempt")
    if (attempt.get("sender_name") != recorded_intent.get("by")
            or attempt.get("sender_role") != recorded_intent.get("by_role")
            or attempt.get("sender_address") != recorded_intent.get("by_terminal")
            or attempt.get("sender_session") != recorded_intent.get("by_session")
            or attempt.get("sender_created_ms") != recorded_intent.get("by_created_ms")
            or attempt.get("sender_pid") != recorded_intent.get("by_pid")):
        return _receipt_reject("notice transport attempt sender does not match the notice lifecycle")

    expected_recipient = f"{team}-{expected_target}"
    if (receipt.get("recipient_team") != team
            or receipt.get("recipient_name") != expected_recipient
            or receipt.get("recipient_role") != expected_target
            or receipt.get("recipient_kind") != "codex"
            or attempt.get("recipient_team") != team
            or attempt.get("recipient_name") != expected_recipient
            or attempt.get("recipient_role") != expected_target
            or attempt.get("recipient_kind") != "codex"
            or not _positive_receipt_identity(receipt, "recipient")
            or not _positive_receipt_identity(attempt, "recipient")
            or not _positive_receipt_identity(attempt, "sender")):
        return _receipt_reject("notice receipt recipient identity, generation, session, or PID does not match")
    turn_before = receipt.get("recipient_turn_before")
    turn_after = receipt.get("recipient_turn_after")
    if (type(turn_before) is not int or type(turn_after) is not int
            or turn_before < 0 or turn_after <= turn_before
            or receipt.get("recipient_status_before") not in {"idle", "done"}
            or receipt.get("recipient_status_after") not in host.STATUSES
            or receipt.get("authority") != _RECEIPT_AUTHORITY
            or receipt.get("transport") != _RECEIPT_TRANSPORT):
        return _receipt_reject("notice receipt lacks exact conditional transport and receiver-turn evidence")
    return {"verified": True, "receipt": receipt["id"]}


def _recorded_sender(sender: dict, event: dict, prefix: str) -> bool:
    if sender["name"] != event.get(prefix):
        return False
    terminal = event.get(f"{prefix}_terminal")
    if terminal is not None and terminal != sender.get("address"):
        return False
    session = event.get(f"{prefix}_session")
    if session is not None and session != sender.get("session_id"):
        return False
    if session is None:
        return False
    role = event.get(f"{prefix}_role")
    if role is not None and role != sender.get("role"):
        return False
    return terminal == sender.get("address")


def _same_allocator(sender: dict, allocation: dict) -> bool:
    return _recorded_sender(sender, allocation, "by")


def _same_allocator_generation(sender: dict, allocation: dict) -> bool:
    created = allocation.get("by_created_ms")
    pid = allocation.get("by_pid")
    if created is None and pid is None:
        return True
    current_created = sender.get("created_ms")
    current_pid = sender.get("pid")
    return bool(
        type(created) is int and created > 0
        and type(pid) is int and pid > 0
        and type(current_created) is int and type(current_pid) is int
        and current_created == created and current_pid == pid
    )


def _allocation_closed(events: list[dict]) -> bool:
    allocation = _latest_index(events, "allocate")
    release = _latest_index(events, "release")
    return allocation is not None and release is not None and release > allocation


def _append_allocate_delivery(path: Path, lifecycle: str, notice: str) -> None:
    _append(path, {"at": _now(), "action": "allocate-notice-delivered",
                   "lifecycle": lifecycle, "notice": notice,
                   "reason": "matched proof"})


def allocate(sender: dict, seat: dict, pod: str, lead_role: str, *, notifier=None, proof=None,
             proof_verifier=None, serialize_notice: bool = False) -> dict:
    if sender["role"] not in {lead_role, "astra"}:
        raise ValueError("only the team lead (Opus or Astra) can allocate the flying seat")
    if not sender.get("session_id"):
        raise ValueError("fly allocate needs verified provider session evidence")
    if pod not in {"pod1", "pod2"}:
        raise ValueError("fly allocation must be pod1 or pod2")
    path = _location(sender["team"])
    intent = None
    with ledger.LeaseLock(path.with_suffix(".lock")):
        events = _events(path)
        held = _ownership(events, seat)
        allocation_event = _latest(events, "allocate")
        active = allocation_event if allocation_event is not None and not _allocation_closed(events) else None
        if held["holder"] and (active is None or active.get("pod") != pod):
            raise ValueError(f"flying seat held by {held['holder']}; release it before reallocating")

        if active is not None and active.get("pod") == pod:
            if "id" not in active:
                allocation_index = _latest_index(events, "allocate")
                if allocation_index is not None and _legacy_positive_allocation(events, allocation_index):
                    # Q-2013 appended an allocation only after its notifier returned
                    # delivered, so that exact historical record itself is positive proof.
                    return held
                raise ValueError("allocation notice is uncertain: malformed modern allocation lifecycle")
            lifecycle = str(active.get("id") or "")
            authority = _allocate_notice_authority(events, lifecycle, sender["team"])
            state = authority.state
            open_intent = authority.intent
            if state == "done":
                return held
            if not _same_allocator(sender, active) or not _same_allocator_generation(sender, active):
                raise ValueError(
                    f"flying-seat allocation is owned by {active.get('by')} at {active.get('by_terminal')}; "
                    "that verified allocator must reconcile it"
                )
            if state == "uncertain":
                proof_matched, proof_error = _proof_verdict(proof, open_intent, proof_verifier)
                if proof_matched:
                    _append_allocate_delivery(path, lifecycle, open_intent["id"])
                    return held
                if proof_error:
                    raise ValueError(proof_error)
                notice = open_intent["id"] if open_intent else lifecycle
                if proof is None:
                    raise ValueError(
                        f"allocation notice is uncertain; reconcile notice {notice} "
                        f"with matched proof before retrying: --notice-proof notice-receipt:{notice}. "
                        "If no authoritative receipt exists, cannot establish target generation, "
                        "transport attempt, or delivered proof"
                    )
                raise ValueError(
                    f"allocation notice is uncertain; reconcile notice {notice} "
                    "with matched proof before retrying"
                )
            if state == "retryable" and proof is not None:
                proof_matched, proof_error = _proof_verdict(proof, open_intent, proof_verifier)
                if proof_matched:
                    _append_allocate_delivery(path, lifecycle, open_intent["id"])
                    return held
                if proof_error:
                    raise ValueError(proof_error)
                raise ValueError(
                    "notice proof did not match the retryable allocation notice; "
                    "refusing transport replay"
                )
            # `needed` means no intent exists, so no transport can have started
            # in this lifecycle. `retryable` is positive before-transport proof.
            target = f"sol{pod[-1]}"
            text = f"ALLOCATE opencode {pod}"
            if open_intent is not None and state == "retryable":
                target = str(open_intent.get("target") or target)
                text = str(open_intent.get("text") or text)
                if notifier is not None:
                    intent = dict(open_intent)
                    intent["target"] = target
                    intent["text"] = text
            elif notifier is not None:
                intent = _notice_intent("allocate", lifecycle, sender, target, text)
                _append(path, intent)
        else:
            if active is not None:
                if "id" not in active:
                    allocation_index = _latest_index(events, "allocate")
                    old_state = ("done" if allocation_index is not None
                                 and _legacy_positive_allocation(events, allocation_index)
                                 else "uncertain")
                else:
                    old_state = _allocate_notice_authority(
                        events, str(active.get("id") or ""), sender["team"]).state
                if old_state == "uncertain":
                    raise ValueError("prior allocation notice is uncertain; reconcile it before reallocating")
            lifecycle = uuid4().hex
            allocation = {
                "at": _now(), "action": "allocate", "id": lifecycle,
                "by": sender["name"], "by_terminal": sender.get("address"),
                "by_session": sender.get("session_id"), "by_role": sender.get("role"), "pod": pod,
                "by_created_ms": sender.get("created_ms"), "by_pid": sender.get("pid"),
            }
            _append(path, allocation)
            events.append(allocation)
            if notifier is not None:
                target = f"sol{pod[-1]}"
                intent = _notice_intent("allocate", lifecycle, sender, target, f"ALLOCATE opencode {pod}")
                _append(path, intent)
        held["allocation"] = pod
        if serialize_notice and intent is not None and notifier is not None:
            _send_notice(path, intent, notifier, locked=True)
            intent = None

    if intent is not None and notifier is not None:
        _send_notice(path, intent, notifier)
    return status(sender["team"], seat)


def _claim_event(sender: dict, task: str, allocation_event: dict | None) -> dict:
    fields = _allocation_fields(allocation_event)
    return {
        "at": _now(), "action": "claim", "id": uuid4().hex,
        "by": sender["name"], "holder": sender["name"], "task": task,
        "terminal": sender["address"], "session": sender.get("session_id"),
        "allocation_id": fields["allocation_id"],
        "allocator": fields["allocator"], "allocator_role": fields["allocator_role"],
        "allocator_terminal": fields["allocator_terminal"], "allocator_session": fields["allocator_session"],
    }


def _release_event(sender: dict, held: dict) -> dict:
    return {
        "at": _now(), "action": "release", "id": uuid4().hex,
        "by": sender["name"], "holder": held["holder"], "task": held["task"],
        "terminal": sender["address"], "session": sender.get("session_id"),
        "holder_terminal": held.get("terminal"), "holder_session": held.get("session"),
        "claim_id": held.get("claim_id"), "allocation_id": held.get("allocation_id"),
        "allocator": held.get("allocator"), "allocator_role": held.get("allocator_role"),
        "allocator_terminal": held.get("allocator_terminal"), "allocator_session": held.get("allocator_session"),
    }


def change(action: str, sender: dict, seat: dict, task: str | None, lead_role: str,
           *, holder: dict | None = None) -> dict:
    team = sender["team"]
    if holder is not None:
        raise ValueError("the allocated Sol must claim the flying seat itself")
    assignee = sender
    path = _location(team)
    with ledger.LeaseLock(path.with_suffix(".lock")):
        events = _events(path)
        held = _ownership(events, seat)
        if action == "claim":
            if not assignee.get("session_id"):
                raise ValueError("fly claim needs verified provider session evidence")
            allocation = held.get("allocation")
            if allocation not in {"pod1", "pod2"}:
                raise ValueError("flying seat is unallocated; the team lead must run hx fly allocate pod1|pod2")
            expected = "sol1" if allocation == "pod1" else "sol2"
            if assignee["role"] != expected:
                raise ValueError(f"flying seat allocated to {allocation}; only {expected} can claim it")
            if assignee["team"] != team or not assignee["address"]:
                raise ValueError("the holder must be a live seat on the same team")
            if not task or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,79}", task):
                raise ValueError("fly claim needs a task reference")
            legacy_reclaim = (
                held["holder"] == assignee["name"]
                and held.get("terminal") == assignee.get("address")
                and not held.get("session")
                and held.get("task") == task
                and bool(assignee.get("session_id"))
            )
            if held["holder"] and not is_holder(assignee, held) and not legacy_reclaim:
                raise ValueError(f"flying seat held by {held['holder']} for {held['task'] or 'an unspecified task'}")
            if held["terminal"] and held["task"] == task and is_holder(assignee, held):
                return held
            if held["holder"] and held["task"] and held["task"] != task:
                raise ValueError(f"release the flying seat from {held['task']} before claiming it for {task}")
            event = _claim_event(assignee, task, _latest(events, "allocate"))
        elif action == "release":
            if not held["holder"]:
                return held
            if not is_holder(sender, held) and sender["role"] != lead_role:
                raise ValueError(f"only {held['holder']} or the team lead can release it")
            event = _release_event(sender, held)
        else:
            raise ValueError("expected claim or release")
        _append(path, event)
        return _ownership(events + [event], seat)


def _unresolved_release_for(events: list[dict], sender: dict) -> tuple[dict | None, str | None]:
    latest_claim = _latest_index(events, "claim")
    for index in range(len(events) - 1, -1, -1):
        event = events[index]
        if event["action"] != "release" or event.get("holder") != sender.get("name"):
            continue
        if event.get("notice_required") is False:
            continue
        lifecycle = str(event.get("id") or "")
        if not lifecycle and latest_claim is not None and latest_claim > index:
            # The legacy format permitted a later claim after this release. It
            # is historical ownership evidence, never authority to replay a notice.
            continue
        state = _notice_state(events, "release", lifecycle)
        if state != "done":
            return event, state
    return None, None


def release_route(sender: dict, seat: dict) -> str | None:
    """Return the recorded release recipient when this exact holder may report a release."""
    path = _location(sender["team"])
    with ledger.LeaseLock(path.with_suffix(".lock")):
        events = _events(path)
        held = _ownership(events, seat)
        allocation = _latest(events, "allocate")
        release = _latest(events, "release")
        release_index = _latest_index(events, "release")
        claim_index = _latest_index(events, "claim")
        allocation_index = _latest_index(events, "allocate")
        if (release is not None and release_index is not None
                and (claim_index is None or release_index > claim_index)
                and (allocation_index is None or release_index > allocation_index)
                and _same_release_holder(sender, release)):
            return _release_target(release)
        if (is_holder(sender, held) and allocation is not None
                and (held.get("session") is None or held.get("session") == sender.get("session_id"))):
            role = str(allocation.get("by_role") or "")
            return role if role in {"lead", "astra"} else "astra"
        return None


def _release_target(release: dict) -> str:
    allocator = str(release.get("allocator_role") or "")
    return allocator if allocator in {"lead", "astra"} else "astra"


def _same_release_holder(sender: dict, release: dict) -> bool:
    if sender["name"] != release.get("holder"):
        return False
    terminal = release.get("holder_terminal") or release.get("terminal")
    if terminal != sender.get("address"):
        return False
    session = release.get("holder_session")
    return session is not None and session == sender.get("session_id")


def _can_recover_release_identity(sender: dict, release: dict, state: str) -> bool:
    if state not in {"needed", "retryable"} or not sender.get("session_id"):
        return False
    if release.get("holder_session") or sender["name"] != release.get("holder"):
        return False
    terminal = release.get("holder_terminal") or release.get("terminal")
    return terminal == sender.get("address")


def _release_notice_text(release: dict, outcome: str) -> str:
    task = release.get("task") or "unknown-task"
    clean_outcome = " ".join(str(outcome or "completed").split()) or "completed"
    return f"RELEASED opencode {task} {clean_outcome}"


def release_with_notice(sender: dict, seat: dict, outcome: str, lead_role: str, *, notifier,
                        proof=None, proof_verifier=None) -> dict:
    path = _location(sender["team"])
    intent = None
    with ledger.LeaseLock(path.with_suffix(".lock")):
        events = _events(path)
        held = _ownership(events, seat)
        release, state = _unresolved_release_for(events, sender)
        if release is not None:
            lifecycle = str(release.get("id") or "")
            if not lifecycle:
                raise ValueError("legacy flying-seat release needs reconciliation before reuse")
            if (not _same_release_holder(sender, release)
                    and not _can_recover_release_identity(sender, release, state)):
                raise ValueError(
                    f"release notice is owned by {release.get('holder')} at "
                    f"{release.get('holder_terminal') or release.get('terminal')}; "
                    "that verified holder must reconcile it"
                )
            rows = _notice_rows(events, "release", lifecycle)
            open_intent = _open_intent(rows, "release")
            if state == "uncertain":
                proof_matched, proof_error = _proof_verdict(proof, open_intent, proof_verifier)
                if proof_matched:
                    _append(path, {"at": _now(), "action": "release-notice-delivered",
                                   "lifecycle": lifecycle, "notice": open_intent["id"],
                                   "reason": "matched proof"})
                    return _ownership(events, seat)
                if proof_error:
                    raise ValueError(proof_error)
                notice = open_intent["id"] if open_intent else lifecycle
                raise ValueError(
                    f"release notice is uncertain; reconcile notice {notice} "
                    "with matched proof before retrying"
                )
            target = _release_target(release)
            text = _release_notice_text(release, outcome)
            if open_intent is not None:
                target = str(open_intent.get("target") or target)
                text = str(open_intent.get("text") or text)
            intent = _notice_intent("release", lifecycle, sender, target, text)
            _append(path, intent)

        if intent is None:
            if not held["holder"]:
                return held
            if not is_holder(sender, held) and sender["role"] != lead_role:
                raise ValueError(f"only {held['holder']} or the team lead can release it")
            release = _release_event(sender, held)
            if (sender["role"] == lead_role and sender["name"] == held["holder"]
                    and sender["address"] == held.get("terminal")
                    and not held.get("claim_id") and not held.get("session")):
                # A pre-v1 lead released its own seat directly; no pod-holder
                # notice exists to reconcile, and no delivery is claimed.
                release["notice_required"] = False
            _append(path, release)
            events.append(release)
            if is_holder(sender, held):
                target = _release_target(release)
                text = _release_notice_text(release, outcome)
                intent = _notice_intent("release", str(release["id"]), sender, target, text)
                _append(path, intent)

    if intent is not None:
        _send_notice(path, intent, notifier)
    return status(sender["team"], seat)


def command(action: str, task: str | None = None, *, for_seat: str | None = None,
            outcome: str | None = None, proof: str | None = None) -> int:
    detected = host.detect()
    sender = detected.own() if detected else None
    if not sender or not sender.get("team"):
        raise ValueError("hx fly needs a verified team terminal")
    team = sender["team"]
    roster = detected.team(team + "-")
    policy = usage.load_policy()
    if not team_structure.v1_seats(policy, (m["role"] for m in roster.values())):
        raise ValueError("hx fly requires the v1 team")
    seat = roster.get(team + "-opencode", {})
    if not seat:
        raise ValueError("no live OpenCode flying seat")
    lead_role = str(policy.get("lead_role", "lead"))
    if action == "allocate":
        if task not in {"pod1", "pod2"}:
            raise ValueError("hx fly allocate needs pod1 or pod2")
        sol = roster.get(f"{team}-sol{task[-1]}")
        if sol is None:
            raise ValueError(f"allocated pod has no live sol{task[-1]} seat")
        held = allocate(sender, seat, task, lead_role,
                        notifier=_notify_allocate_advisory(team, copy.deepcopy(sol)),
                        proof=proof, serialize_notice=True)
    elif action == "release":
        held = release_with_notice(sender, seat, outcome or "completed", lead_role,
                                   notifier=_notify_release, proof=proof)
    else:
        holder = None
        if for_seat is not None:
            raise ValueError("the allocated Sol must claim the flying seat itself")
        held = (status(team, seat) if action == "status" else
                change(action, sender, seat, task, lead_role, holder=holder))
    if action == "allocate":
        print(f"Flying seat allocated to {task}")
    elif held["holder"]:
        print(f"Flying seat held by {held['holder']} for {held['task'] or 'an unspecified task'}")
    else:
        print("Flying seat available")
    return 0


def _notify_release(target: str, text: str) -> tuple[str, str | None]:
    from hx import say

    return say.notify(target, text)


def _positive_bound_member(member: dict | None) -> bool:
    return bool(member) and host._same_bound_member(member, copy.deepcopy(member))


def _allocate_notice_proof(path: Path, target: str, text: str, *, locked: bool = False,
                           require_transport_transition: bool = False) -> tuple[dict | None, dict | None, str | None]:
    """Return the one open allocate intent only while its lifecycle is current."""
    if locked:
        events = _events(path)
    else:
        with ledger.LeaseLock(path.with_suffix(".lock")):
            events = _events(path)
    intent_positions = [(index, event) for index, event in enumerate(events)
                        if event["action"] == "allocate-notice-intent"]
    if not intent_positions:
        return None, None, "allocation notice intent is missing"
    intent_index, intent = intent_positions[-1]
    if intent.get("target") != target or intent.get("text") != text:
        return None, None, "a newer allocation notice intent owns transport"
    lifecycle = str(intent.get("lifecycle") or "")
    if not lifecycle:
        return None, None, "allocation notice lifecycle is empty"
    path_team = path.stem.removeprefix("fly-")
    authority = _allocate_notice_authority(events, lifecycle, path_team)
    if authority.error is not None:
        return None, None, authority.error
    if authority.intent is not intent or authority.intent_index != intent_index:
        return None, None, "allocation notice intent is not the unique current authority"
    if require_transport_transition and authority.phase not in {"intended", "retryable"}:
        return None, None, "allocation notice state does not permit a next transport attempt"
    allocation_index = authority.allocation_index
    for event in events[intent_index + 1:]:
        if (event["action"].startswith("allocate-notice-")
                and event.get("lifecycle") == lifecycle
                and event["action"] != "allocate-notice-unsent"):
            return None, None, "allocation notice already has a terminal or uncertain outcome"
    latest_allocation = _latest(events, "allocate")
    if latest_allocation is None or latest_allocation.get("id") != lifecycle:
        return None, None, "allocation lifecycle was replaced"
    for event in events[allocation_index + 1:]:
        if event["action"] in {"allocate", "claim", "release"}:
            return None, None, "allocation lifecycle is stale after claim, release, or reallocation"
    pod = str(latest_allocation.get("pod") or "")
    expected = f"sol{pod[-1]}" if pod in {"pod1", "pod2"} else ""
    if target != expected or text != f"ALLOCATE opencode {pod}":
        return None, None, "allocation notice target or text no longer matches its lifecycle"
    if (intent.get("by") != latest_allocation.get("by")
            or intent.get("by_terminal") != latest_allocation.get("by_terminal")
            or intent.get("by_session") != latest_allocation.get("by_session")
            or intent.get("by_created_ms") != latest_allocation.get("by_created_ms")
            or intent.get("by_pid") != latest_allocation.get("by_pid")):
        return None, None, "allocation notice allocator does not match its lifecycle"
    return intent, latest_allocation, None


def _allocate_participants(team: str, allocation: dict, target: str):
    from hx import say

    try:
        detected = host.detect()
        sender = copy.deepcopy(detected.own()) if detected is not None else None
    except Exception as exc:
        return None, None, None, f"allocation advisory host evidence is unavailable: {exc}"
    if not isinstance(detected, host.HcHost):
        return None, None, None, "allocation advisory requires positive Hc host evidence"
    if not sender or not _positive_bound_member(sender):
        return None, None, None, "allocator terminal generation, PID, address, or session is unverified"
    if (sender.get("created_ms") != allocation.get("by_created_ms")
            or sender.get("pid") != allocation.get("by_pid")):
        return None, None, None, "current allocator terminal generation or PID does not match the allocation lifecycle owner"
    if not _same_allocator(sender, allocation):
        return None, None, None, "current allocator does not match the allocation lifecycle owner"
    try:
        roster = detected.team(team + "-")
        _name, destination = say.resolve(sender, target, roster)
    except Exception as exc:
        return None, None, None, f"allocation advisory target binding is unavailable: {exc}"
    destination = copy.deepcopy(destination)
    if destination.get("kind") != "codex" or not _positive_bound_member(destination):
        return None, None, None, "allocation advisory receiver terminal generation, PID, address, or session is unverified"
    return detected, sender, destination, None


def _current_allocate_participants(detected: host.HcHost, team: str, sender: dict,
                                   destination: dict, target: str):
    from hx import say

    try:
        after_sender = copy.deepcopy(detected.own())
        roster = detected.team(team + "-")
        _name, after_destination = say.resolve(after_sender, target, roster)
    except Exception:
        return None, None
    if not (host._same_bound_member(sender, after_sender)
            and host._same_bound_member(destination, after_destination)):
        return None, None
    return after_sender, copy.deepcopy(after_destination)


def _same_allocate_participants(detected: host.HcHost, team: str, sender: dict,
                                destination: dict, target: str) -> bool:
    _after_sender, after_destination = _current_allocate_participants(
        detected, team, sender, destination, target)
    return after_destination is not None


def _transport_evidence(action: str, intent: dict, sender: dict, destination: dict) -> dict:
    return {
        "at": _now(),
        "action": action,
        "id": uuid4().hex,
        "lifecycle": intent["lifecycle"],
        "notice": intent["id"],
        "team": intent["team"],
        "target": intent["target"],
        "text": intent["text"],
        "sender_team": sender["team"],
        "sender_name": sender["name"],
        "sender_role": sender["role"],
        "sender_address": sender["address"],
        "sender_session": sender["session_id"],
        "sender_created_ms": sender["created_ms"],
        "sender_pid": sender["pid"],
        "recipient_team": destination["team"],
        "recipient_name": destination["name"],
        "recipient_role": destination["role"],
        "recipient_kind": destination["kind"],
        "recipient_address": destination["address"],
        "recipient_session": destination["session_id"],
        "recipient_created_ms": destination["created_ms"],
        "recipient_pid": destination["pid"],
        "recipient_turn_before": destination.get("turn"),
        "recipient_status_before": destination.get("status"),
        "authority": _RECEIPT_AUTHORITY,
        "transport": _RECEIPT_TRANSPORT,
    }


def _transport_attempt(intent: dict, sender: dict, destination: dict) -> dict:
    return _transport_evidence(_ATTEMPT_ACTION, intent, sender, destination)


def _transport_receipt(intent: dict, sender: dict, destination: dict, after_destination: dict, attempt: dict) -> dict:
    receipt = _transport_evidence(_RECEIPT_ACTION, intent, sender, destination)
    receipt.update({
        "recipient_turn_after": after_destination.get("turn"),
        "recipient_status_after": after_destination.get("status"),
        "attempt": attempt["id"],
    })
    return receipt


def _receipt_evidence_complete(receipt: dict) -> bool:
    before = receipt.get("recipient_turn_before")
    after = receipt.get("recipient_turn_after")
    return bool(
        _positive_receipt_identity(receipt, "sender")
        and _positive_receipt_identity(receipt, "recipient")
        and type(before) is int and type(after) is int and before >= 0 and after > before
        and receipt.get("recipient_status_before") in {"idle", "done"}
        and receipt.get("recipient_status_after") in host.STATUSES
    )


def _notify_allocate_advisory(team: str, initial_destination: dict):
    """Notifier for the real allocate CLI, scoped only to allocation advisories."""
    path = _location(team)

    def notify(target: str, text: str) -> tuple[str, str | None]:
        from hx import say

        # The allocate CLI holds the lifecycle lock through durable outcome.
        intent, allocation, error = _allocate_notice_proof(
            path, target, text, locked=True, require_transport_transition=True)
        if error is not None:
            return "not-attempted", error
        detected, sender, destination, error = _allocate_participants(team, allocation, target)
        if error is not None:
            return "not-attempted", error
        if (not host._same_bound_member(initial_destination, destination)
                or initial_destination.get("turn") != destination.get("turn")
                or initial_destination.get("status") != destination.get("status")):
            return "not-attempted", "allocation recipient changed after CLI roster resolution"
        attempt = None

        def before_conditional_send() -> bool:
            nonlocal attempt
            if not _same_allocate_participants(detected, team, sender, destination, target):
                return False
            candidate = _transport_attempt(intent, sender, destination)
            if (not _positive_receipt_identity(candidate, "sender")
                    or not _positive_receipt_identity(candidate, "recipient")):
                return False
            _append(path, candidate)
            attempt = candidate
            return True

        state, reason = say.notify_advisory(
            target, text, detected=detected, sender_member=sender,
            expected_destination=destination,
            before_send=before_conditional_send)
        if state == "not-attempted":
            return "not-attempted", reason
        after_intent, _after_allocation, after_error = _allocate_notice_proof(
            path, target, text, locked=True)
        same_lifecycle = (after_error is None and after_intent is not None
                          and after_intent.get("id") == intent.get("id"))
        _after_sender, after_destination = _current_allocate_participants(
            detected, team, sender, destination, target)
        same_participants = after_destination is not None
        if state == "delivered" and same_lifecycle and same_participants:
            if attempt is None:
                return "uncertain", "allocation transport lacked a durable attempt record"
            receipt = _transport_receipt(intent, sender, destination, after_destination, attempt)
            if not _receipt_evidence_complete(receipt):
                return "uncertain", "allocation receipt evidence was incomplete after transport"
            _append(path, receipt)
            return "delivered", None
        if state == "delivered":
            return "uncertain", "allocation lifecycle or participant identity changed after transport"
        return "uncertain", reason or "allocation advisory transport was not confirmed"

    return notify
