"""Exclusive ownership of the v1 OpenCode seat."""

import copy
import datetime as dt
import json
import math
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


def _explicit_release_mode(event: dict) -> str | None:
    if "release_mode" not in event:
        return None
    mode = event.get("release_mode")
    if not isinstance(mode, str) or mode not in {"normal", "file"}:
        raise ValueError("invalid flying-seat release mode")
    return mode


def _allocation_release_mode(event: dict | None) -> str:
    if event is None:
        return "normal"
    return _explicit_release_mode(event) or "normal"


def _identity_matches(event: dict, allocation: dict, pairs: tuple[tuple[str, str], ...]) -> bool:
    for event_key, allocation_key in pairs:
        value = event.get(event_key)
        if value is not None and allocation.get(allocation_key) is not None and value != allocation.get(allocation_key):
            return False
    return True


def _validate_record_bindings(rows: list[dict]) -> None:
    allocations = {}
    allocation_positions = {}
    claims = {}
    claim_positions = {}
    for index, event in enumerate(rows):
        if event["action"] == "allocate":
            allocation_id = event.get("id")
            if isinstance(allocation_id, str) and allocation_id:
                if allocation_id in allocations:
                    raise ValueError("conflicting flying-seat allocation binding")
                allocations[allocation_id] = event
                allocation_positions[allocation_id] = index
        elif event["action"] == "claim":
            claim_id = event.get("id")
            if isinstance(claim_id, str) and claim_id:
                if claim_id in claims:
                    raise ValueError("conflicting flying-seat claim binding")
                claims[claim_id] = event
                claim_positions[claim_id] = index

    prior_allocations = []
    latest_allocation = None
    for event in rows:
        prior_allocations.append(latest_allocation)
        if event["action"] == "allocate":
            latest_allocation = event

    allocator_pairs = (
        ("allocator", "by"), ("allocator_role", "by_role"),
        ("allocator_terminal", "by_terminal"), ("allocator_session", "by_session"),
    )

    def complete_identity(event: dict, allocation: dict) -> bool:
        for event_key, allocation_key in allocator_pairs:
            value = event.get(event_key)
            expected = allocation.get(allocation_key)
            if value is None or expected is None or value != expected:
                return False
        return True

    def explicit_allocation(event: dict, index: int, kind: str) -> dict | None:
        allocation_id = event.get("allocation_id")
        if allocation_id is None:
            return None
        if not isinstance(allocation_id, str) or not allocation_id or allocation_id not in allocations:
            raise ValueError(f"invalid flying-seat {kind} allocation binding")
        if allocation_positions[allocation_id] >= index:
            raise ValueError(f"misplaced flying-seat {kind} allocation binding")
        return allocations[allocation_id]

    def require_file_allocation(event: dict, index: int, kind: str) -> dict:
        allocation = explicit_allocation(event, index, kind)
        if allocation is None:
            raise ValueError(f"incomplete flying-seat file-release {kind} association")
        if _explicit_release_mode(allocation) != "file" or _explicit_release_mode(event) != "file":
            raise ValueError(f"conflicting flying-seat file-release {kind} binding")
        if not complete_identity(event, allocation):
            raise ValueError(f"invalid flying-seat file-release {kind} allocator binding")
        return allocation

    for index, event in enumerate(rows):
        action = event["action"]
        if action == "allocate":
            if _explicit_release_mode(event) == "file" and not isinstance(event.get("id"), str):
                raise ValueError("incomplete flying-seat file-release allocation association")
            if _explicit_release_mode(event) == "file" and not event.get("id"):
                raise ValueError("incomplete flying-seat file-release allocation association")
        elif action == "claim":
            if _explicit_release_mode(event) == "file" and (
                    not isinstance(event.get("id"), str) or not event.get("id")):
                raise ValueError("invalid flying-seat file-release claim binding")
            allocation = explicit_allocation(event, index, "claim")
            mode = _explicit_release_mode(event)
            if allocation is not None:
                if not _identity_matches(event, allocation, allocator_pairs):
                    raise ValueError("invalid flying-seat allocation binding")
                if mode is not None and mode != _allocation_release_mode(allocation):
                    raise ValueError("conflicting flying-seat release-mode binding")
            if mode == "file":
                file_allocation = require_file_allocation(event, index, "claim")
                if file_allocation is not prior_allocations[index]:
                    raise ValueError("misplaced flying-seat file-release claim association")
            elif (allocation is not None and _explicit_release_mode(allocation) == "file") or (
                    prior_allocations[index] is not None
                    and _explicit_release_mode(prior_allocations[index]) == "file"):
                raise ValueError("incomplete flying-seat file-release claim association")

            end = len(rows)
            for later in range(index + 1, len(rows)):
                if rows[later]["action"] in {"claim", "release"}:
                    end = later
                    break
            if any(rows[later]["action"] == "allocate" for later in range(index + 1, end)):
                raise ValueError("conflicting flying-seat allocation binding")
        elif action == "release":
            allocation = explicit_allocation(event, index, "release")
            allocation_mode = _explicit_release_mode(allocation) if allocation is not None else None
            release_mode = _explicit_release_mode(event)
            if allocation is not None:
                if not _identity_matches(event, allocation, allocator_pairs):
                    raise ValueError("invalid flying-seat allocation binding")
            claim = None
            claim_mode = None
            claim_id = event.get("claim_id")
            if claim_id is not None:
                if not isinstance(claim_id, str) or not claim_id or claim_id not in claims:
                    raise ValueError("invalid flying-seat claim binding")
                if claim_positions[claim_id] >= index:
                    raise ValueError("misplaced flying-seat release claim binding")
                claim = claims[claim_id]
                claim_mode = _explicit_release_mode(claim)
                if (event.get("allocation_id") is not None and claim.get("allocation_id") is not None
                        and claim.get("allocation_id") != event.get("allocation_id")):
                    raise ValueError("conflicting flying-seat allocation binding")
            if release_mode == "file":
                if not isinstance(event.get("id"), str) or not event.get("id"):
                    raise ValueError("invalid flying-seat file-release release binding")
                file_allocation = require_file_allocation(event, index, "release")
                if claim is None or claim_mode != "file" or claim.get("allocation_id") != event.get("allocation_id"):
                    raise ValueError("incomplete flying-seat file-release release association")
                if _explicit_release_mode(file_allocation) != "file":
                    raise ValueError("conflicting flying-seat file-release release binding")
            elif allocation_mode == "file" or claim_mode == "file":
                raise ValueError("incomplete flying-seat file-release release association")
            if release_mode is not None and claim_mode is not None and release_mode != claim_mode:
                raise ValueError("conflicting flying-seat release-mode binding")


def _events(path: Path) -> list[dict]:
    rows = []
    try:
        with path.open(encoding="utf-8") as handle:
            for line in handle:
                event = json.loads(line)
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
        if action in {"allocate", "claim", "release"}:
            _explicit_release_mode(event)
    _validate_record_bindings(rows)
    return rows


def _latest(events: list[dict], action: str) -> dict | None:
    return next((event for event in reversed(events) if event["action"] == action), None)


def _latest_index(events: list[dict], action: str) -> int | None:
    return next((index for index in range(len(events) - 1, -1, -1)
                 if events[index]["action"] == action), None)


def _allocation_fields(event: dict | None) -> dict:
    if event is None:
        return {"allocation": None, "allocation_id": None, "allocator": None,
                "allocator_role": None, "allocator_terminal": None, "allocator_session": None,
                "release_mode": "normal"}
    return {
        "allocation": event.get("pod"),
        "allocation_id": event.get("id"),
        "allocator": event.get("by"),
        "allocator_role": event.get("by_role"),
        "allocator_terminal": event.get("by_terminal"),
        "allocator_session": event.get("by_session"),
        "release_mode": _allocation_release_mode(event),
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
    if (lifecycle.get("allocation_id") is not None
            and lifecycle.get("allocation_id") != allocation.get("allocation_id")):
        raise ValueError("conflicting flying-seat allocation binding")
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


def _notice_state(events: list[dict], kind: str, lifecycle: str | None) -> str:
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
    return {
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


def _proof_verdict(proof, intent: dict | None, verifier=None) -> tuple[bool, str | None]:
    """Verify proof through the shared authority; never trust bare claims.

    The verifier is deliberately external: Q-2018 owns provider evidence.  It
    receives the bound proof and intent and must return True or a mapping with
    ``verified=True``.  A bare notice id or self-asserted delivered state is
    only an identifier or claim, never delivery proof.
    """
    if isinstance(proof, str):
        return False, "bare notice id is not verified delivery proof; proof capability unavailable"
    if intent is None or proof is None or not isinstance(proof, dict):
        return False, None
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
    return matched, None if matched else "verified proof authority rejected the receipt"


def _proof_matches(proof, intent: dict | None, verifier=None) -> bool:
    matched, _error = _proof_verdict(proof, intent, verifier)
    return matched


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
    return terminal == sender.get("address")


def _same_allocator(sender: dict, allocation: dict) -> bool:
    return _recorded_sender(sender, allocation, "by")


def _allocation_closed(events: list[dict]) -> bool:
    allocation = _latest_index(events, "allocate")
    release = _latest_index(events, "release")
    return allocation is not None and release is not None and release > allocation


def _allocate_notice_text(pod: str, mode: str) -> str:
    text = f"ALLOCATE opencode {pod}"
    if mode == "file":
        text += " file-only release"
    return text


def allocate(sender: dict, seat: dict, pod: str, lead_role: str, *, notifier=None, proof=None,
             proof_verifier=None, serialize_notice: bool = False,
             file_only_release: bool | None = None) -> dict:
    if file_only_release is not None and type(file_only_release) is not bool:
        raise ValueError("file_only_release must be true, false, or omitted")
    requested_mode = "file" if file_only_release is True else "normal" if file_only_release is False else None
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
            active_mode = _allocation_release_mode(active)
            if requested_mode is not None and requested_mode != active_mode:
                raise ValueError(
                    f"active flying-seat allocation uses {active_mode} release mode; "
                    "release it and allocate a fresh lifecycle to change release mode"
                )
            lifecycle = str(active.get("id") or "")
            state = _notice_state(events, "allocate", lifecycle)
            rows = _notice_rows(events, "allocate", lifecycle)
            open_intent = _open_intent(rows, "allocate")
            if state == "done":
                return held
            if not lifecycle:
                # Q-2013 appended an allocation only after its notifier returned
                # delivered, so the lifecycle record itself is positive proof.
                return held
            if not _same_allocator(sender, active):
                raise ValueError(
                    f"flying-seat allocation is owned by {active.get('by')} at {active.get('by_terminal')}; "
                    "that verified allocator must reconcile it"
                )
            if state == "uncertain":
                proof_matched, proof_error = _proof_verdict(proof, open_intent, proof_verifier)
                if proof_matched:
                    _append(path, {"at": _now(), "action": "allocate-notice-delivered",
                                   "lifecycle": lifecycle, "notice": open_intent["id"],
                                   "reason": "matched proof"})
                    return held
                if proof_error:
                    raise ValueError(proof_error)
                notice = open_intent["id"] if open_intent else lifecycle
                raise ValueError(
                    f"allocation notice is uncertain; reconcile notice {notice} "
                    "with matched proof before retrying"
                )
            # `needed` means no intent exists, so no transport can have started
            # in this lifecycle. `retryable` is positive before-transport proof.
            target = f"sol{pod[-1]}"
            text = _allocate_notice_text(pod, active_mode)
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
                old_state = _notice_state(events, "allocate", str(active.get("id") or ""))
                if old_state == "uncertain":
                    raise ValueError("prior allocation notice is uncertain; reconcile it before reallocating")
            lifecycle = uuid4().hex
            mode = requested_mode or "normal"
            allocation = {
                "at": _now(), "action": "allocate", "id": lifecycle,
                "by": sender["name"], "by_terminal": sender.get("address"),
                "by_session": sender.get("session_id"), "by_role": sender.get("role"), "pod": pod,
                "by_created_ms": sender.get("created_ms"), "by_pid": sender.get("pid"),
                "release_mode": mode,
            }
            _append(path, allocation)
            events.append(allocation)
            if notifier is not None:
                target = f"sol{pod[-1]}"
                intent = _notice_intent("allocate", lifecycle, sender, target, _allocate_notice_text(pod, mode))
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
        "release_mode": fields["release_mode"],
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
        "release_mode": held.get("release_mode") or "normal",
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
            if held.get("release_mode") == "file":
                raise ValueError(_file_only_release_guidance(held))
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


def _file_only_release_guidance(held: dict) -> str:
    claim = held.get("claim_id") or "<exact claim ID>"
    return (f"file-only release requires hx fly release --inbox {claim} --outcome <outcome>; "
            "terminal release is disabled for this claim")


def _action_index_by_id(events: list[dict], action: str, row_id: str) -> int | None:
    return next((index for index, event in enumerate(events)
                 if event["action"] == action and event.get("id") == row_id), None)


def _independent_file_inbox_release(events: list[dict], held: dict, prior_release: dict,
                                    sender: dict, inbox) -> bool:
    """True only when an old unresolved notice is provably outside this file lifecycle."""
    if not isinstance(inbox, str) or not inbox or inbox != held.get("claim_id"):
        return False
    if held.get("release_mode") != "file" or not is_holder(sender, held):
        return False
    role = {"pod1": "sol1", "pod2": "sol2"}.get(held.get("allocation"))
    if not role or sender.get("role") != role:
        return False
    claim_id = held.get("claim_id")
    allocation_id = held.get("allocation_id")
    old_claim = prior_release.get("claim_id")
    old_allocation = prior_release.get("allocation_id")
    ids = (claim_id, allocation_id, old_claim, old_allocation)
    if not all(isinstance(value, str) and value for value in ids):
        return False
    if old_claim == claim_id or old_allocation == allocation_id:
        return False
    release_index = _action_index_by_id(events, "release", str(prior_release.get("id") or ""))
    allocation_index = _action_index_by_id(events, "allocate", allocation_id)
    claim_index = _action_index_by_id(events, "claim", claim_id)
    return (release_index is not None and allocation_index is not None and claim_index is not None
            and release_index < allocation_index < claim_index)


def _duplicate_file_inbox_release(events: list[dict], sender: dict, inbox) -> bool:
    if not isinstance(inbox, str) or not inbox:
        return False
    release = _latest(events, "release")
    return bool(release and release.get("notice_required") is False
                and release.get("release_mode") == "file"
                and release.get("claim_id") == inbox
                and isinstance(release.get("inbox"), str)
                and _same_release_holder(sender, release))


def release_with_notice(sender: dict, seat: dict, outcome: str, lead_role: str, *, notifier,
                        proof=None, proof_verifier=None, inbox: str | None = None) -> dict:
    if inbox is not None and proof is not None:
        raise ValueError("inbox mode cannot reconcile a prior terminal notice")
    path = _location(sender["team"])
    intent = None
    with ledger.LeaseLock(path.with_suffix(".lock")):
        events = _events(path)
        held = _ownership(events, seat)
        file_claim = bool(inbox is None and held.get("holder") and held.get("release_mode") == "file")
        prior_proof_only = False
        if file_claim:
            if proof is None:
                raise ValueError(_file_only_release_guidance(held))
            prior_proof_only = True
        if (inbox is not None and not held["holder"]
                and _duplicate_file_inbox_release(events, sender, inbox)):
            return held
        if inbox is not None and held["holder"] and (
                not isinstance(inbox, str) or not inbox or inbox != held.get("claim_id")):
            raise ValueError("inbox release requires the original claim ID")
        release, state = _unresolved_release_for(events, sender)
        if prior_proof_only and (release is None or state != "uncertain"):
            raise ValueError(_file_only_release_guidance(held))
        independent_prior = False
        if inbox is not None and release is not None:
            independent_prior = _independent_file_inbox_release(events, held, release, sender, inbox)
            if not independent_prior:
                raise ValueError("reconcile the existing terminal notice before using the inbox")
        if release is not None and not independent_prior:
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

        if prior_proof_only:
            raise ValueError(_file_only_release_guidance(held))
        if intent is None:
            if not held["holder"]:
                return held
            if not is_holder(sender, held) and sender["role"] != lead_role:
                raise ValueError(f"only {held['holder']} or the team lead can release it")
            release = _release_event(sender, held)
            if inbox is not None:
                if not isinstance(inbox, str) or not inbox or inbox != held.get("claim_id"):
                    raise ValueError("inbox release requires the original claim ID")
                role = {"pod1": "sol1", "pod2": "sol2"}.get(held.get("allocation"))
                if not role or not is_holder(sender, held) or sender.get("role") != role:
                    raise ValueError("only the current Sol holder can post an inbox release")
                # The fsynced release itself carries the notice. A crash cannot
                # leave a second terminal delivery waiting to be replayed.
                release["inbox"] = _release_notice_text(release, outcome)
                release["notice_required"] = False
                _append(path, release)
                return _status(path, seat)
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


def _verified_recovery_lead(sender: dict, roster: dict) -> dict:
    team = sender["team"]
    lead = roster.get(f"{team}-lead")
    if sender.get("name") != f"{team}-lead" or not host._same_bound_member(sender, lead):
        raise ValueError("only the verified current team lead can recover a file-only claim")
    for key in ("address", "session_id"):
        if sum(other.get(key) == lead[key] for other in roster.values()) != 1:
            raise ValueError("ambiguous flying-seat recovery lead")
    return lead


def _recovery_holder(sender: dict, roster: dict, held: dict) -> dict:
    team = sender["team"]
    lead = _verified_recovery_lead(sender, roster)

    role = {"pod1": "sol1", "pod2": "sol2"}.get(held.get("allocation"))
    holder = roster.get(held["holder"])
    if (not role or held["holder"] != f"{team}-{role}" or not holder
            or holder.get("name") != held["holder"] or holder.get("team") != team
            or holder.get("role") != role or holder.get("kind") != "codex"
            or holder.get("address") != held["terminal"] or not _positive_bound_member(holder)
            or holder.get("session_reason") != "v2 binding" or holder.get("status") != "idle"
            or type(holder.get("turn")) is not int or holder["turn"] < 0):
        raise ValueError("recovery requires the confirmed idle Sol at the original terminal")
    if any(other.get("session_id") == held["session"] and name != held["holder"]
           for name, other in roster.items()):
        raise ValueError("the original holder session is still bound to another team seat")
    for member in (lead, holder):
        if not member["session_id"].strip():
            raise ValueError("missing flying-seat recovery session")
        for key in ("address", "session_id"):
            if sum(other.get(key) == member[key] for other in roster.values()) != 1:
                raise ValueError("ambiguous flying-seat recovery participant")
    return holder


def _hc_team_roster(members: list[dict], team: str) -> dict[str, dict]:
    roster: dict[str, dict] = {}
    for member in members:
        if member.get("team") != team or member.get("kind") == "service":
            continue
        name = member.get("name")
        if name in roster:
            raise ValueError(f"duplicate role {name} on team {team}: {roster[name]['address']} and {member['address']}")
        roster[name] = member
    return roster


def _positive_finite_number(value) -> bool:
    return type(value) in (int, float) and math.isfinite(value) and value > 0


def _claim_timestamp_us(claim: dict) -> int:
    value = claim.get("at")
    if not isinstance(value, str) or not value:
        raise ValueError("the original claim timestamp is missing or malformed")
    text = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        parsed = dt.datetime.fromisoformat(text)
        offset = parsed.utcoffset() if parsed.tzinfo is not None else None
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("the original claim timestamp is missing or malformed") from exc
    if offset != dt.timedelta(0):
        raise ValueError("the original claim timestamp is missing or malformed")
    epoch = dt.datetime(1970, 1, 1, tzinfo=dt.timezone.utc)
    delta = parsed - epoch
    return ((delta.days * 86400 + delta.seconds) * 1000000) + delta.microseconds


def _finished_terminal_proof(detail: dict, terminal: str, session: str, claim: dict) -> dict | None:
    if not isinstance(detail, dict) or detail.get("state") != "finished":
        return None
    if (detail.get("address") != terminal
            or not _positive_finite_number(detail.get("finished_ms"))
            or not _positive_finite_number(detail.get("created_ms"))):
        raise ValueError("the original terminal is not a verified finished terminal")
    try:
        created_after_claim = detail["created_ms"] * 1000 > _claim_timestamp_us(claim)
    except (TypeError, OverflowError) as exc:
        raise ValueError("the original claim timestamp is uncomparable") from exc
    if created_after_claim:
        raise ValueError("the original terminal was created after the claim")
    if not host.HC_ADDRESS.fullmatch(terminal):
        raise ValueError("the original terminal address is malformed")
    binding_path = host._hc_state_dir() / "hc-bindings" / f"{terminal}.json"
    try:
        binding = json.loads(binding_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError("the finished original terminal binding is missing or malformed") from exc
    if (not isinstance(binding, dict) or binding.get("v") != 2
            or binding.get("terminal") != terminal
            or binding.get("terminal_created_ms") != detail.get("created_ms")
            or binding.get("provider") != "codex"
            or type(binding.get("provider_pid")) is not int or binding["provider_pid"] <= 0
            or binding.get("session_id") != session):
        raise ValueError("the finished original terminal binding does not prove the original session")
    return {
        "state": "finished",
        "address": terminal,
        "created_ms": detail["created_ms"],
        "finished_ms": detail["finished_ms"],
        "reason": detail.get("reason"),
        "exit_code": detail.get("exit_code"),
        "session": session,
        "detail": {key: detail.get(key) for key in (
            "state", "address", "created_ms", "finished_ms", "pid", "reason", "exit_code")},
        "binding": binding,
    }


def _original_terminal_proof(detected: host.Host, terminal: str, session: str,
                             claim: dict) -> tuple[str, dict | None]:
    try:
        detail = detected._detail(terminal)
    except host.TerminalNotFound:
        return "absent", None
    finished = _finished_terminal_proof(detail, terminal, session, claim)
    if finished is not None:
        return "finished", finished
    raise ValueError("the original claim terminal is still present")


def _is_finished_original_member(member: dict, finished_proof: dict | None) -> bool:
    if not finished_proof:
        return False
    return (member.get("address") == finished_proof["address"]
            and member.get("created_ms") == finished_proof["created_ms"]
            and member.get("session_id") in (None, finished_proof["session"]))


def _require_finished_member_identity(detected: host.Host, members: list[dict], terminal: str,
                                      expected_proof: tuple[str, dict | None], claim: dict) -> None:
    if expected_proof[0] != "finished" or not any(
            member.get("address") == terminal for member in members):
        return
    actual = _original_terminal_proof(detected, terminal, expected_proof[1]["session"], claim)
    if actual != expected_proof:
        raise ValueError("original terminal identity changed during recovery")


def _orphaned_claim_binding(sender: dict, roster: dict, members: list[dict],
                            binding_claims: dict[str, str], held: dict, claim: dict,
                            finished_proof: dict | None) -> None:
    team = sender["team"]
    _verified_recovery_lead(sender, roster)
    role = {"pod1": "sol1", "pod2": "sol2"}.get(held.get("allocation"))
    expected = f"{team}-{role}" if role else ""
    terminal = held.get("terminal")
    session = held.get("session")
    if (not role or held.get("holder") != expected or claim.get("by") != expected
            or claim.get("holder") != expected or claim.get("terminal") != terminal
            or claim.get("session") != session or not isinstance(terminal, str)
            or not host.HC_ADDRESS.fullmatch(terminal)
            or not isinstance(session, str) or not session.strip()):
        raise ValueError("recovery requires the exact current file-only claim ID and original binding")
    if any(member.get("address") == terminal and not _is_finished_original_member(member, finished_proof)
           for member in members):
        raise ValueError("the original claim terminal is still present")
    if any(member.get("session_id") == session and not _is_finished_original_member(member, finished_proof)
           for member in members):
        raise ValueError("the original holder session is still bound to another team seat")
    if any(address != terminal and claimed == session for address, claimed in binding_claims.items()):
        raise ValueError("the original holder session has stale or live binding evidence elsewhere")
    for key in ("address", "session_id"):
        values = [member.get(key) for member in members if member.get(key)]
        if len(values) != len(set(values)):
            raise ValueError("ambiguous flying-seat recovery participant")


def _member_identity_rows(members: list[dict]) -> list[tuple]:
    fields = ("name", "team", "role", "kind", "address", "created_ms", "session_id", "pid")
    return sorted((tuple(member.get(field) for field in fields) for member in members), key=repr)


def _orphaned_recovery_event(detected: host.Host, sender: dict, events: list[dict],
                             path, seat: dict, held: dict, claim: dict, outcome: str,
                             expected_proof: tuple[str, dict | None]) -> dict:
    terminal = held["terminal"]
    session = held["session"]
    members = detected.all_members()
    initial_roster = _hc_team_roster(members, sender["team"])
    binding_claims = host.hc_binding_session_claims(
        [str(member.get("address")) for member in members if member.get("address")])
    _require_finished_member_identity(detected, members, terminal, expected_proof, claim)
    _orphaned_claim_binding(
        sender, initial_roster, members, binding_claims, held, claim, expected_proof[1])
    first_proof = _original_terminal_proof(detected, terminal, session, claim)
    if first_proof != expected_proof:
        raise ValueError("original terminal identity changed during recovery")

    fresh_members = detected.all_members()
    fresh = _hc_team_roster(fresh_members, sender["team"])
    fresh_binding_claims = host.hc_binding_session_claims(
        [str(member.get("address")) for member in fresh_members if member.get("address")])
    if (_member_identity_rows(fresh_members) != _member_identity_rows(members)
            or fresh_binding_claims != binding_claims):
        raise ValueError("host terminal identity changed during recovery")
    _require_finished_member_identity(detected, fresh_members, terminal, first_proof, claim)
    _orphaned_claim_binding(
        sender, fresh, fresh_members, fresh_binding_claims, held, claim, first_proof[1])
    if not host._same_bound_member(sender, detected.own()):
        raise ValueError("team lead changed during recovery")

    final_proof = _original_terminal_proof(detected, terminal, session, claim)
    if final_proof != first_proof:
        raise ValueError("original terminal identity changed during recovery")
    final_members = detected.all_members()
    final_binding_claims = host.hc_binding_session_claims(
        [str(member.get("address")) for member in final_members if member.get("address")])
    final_roster = _hc_team_roster(final_members, sender["team"])
    _require_finished_member_identity(detected, final_members, terminal, final_proof, claim)
    _orphaned_claim_binding(
        sender, final_roster, final_members, final_binding_claims, held, claim, final_proof[1])
    if (_member_identity_rows(final_members) != _member_identity_rows(fresh_members)
            or final_binding_claims != fresh_binding_claims):
        raise ValueError("host terminal identity changed during recovery")
    if _events(path) != events:
        raise ValueError("flying-seat history changed during recovery")
    release = _release_event(sender, held)
    release.update(by_role=sender["role"], recovery="lead-inbox", notice_required=False,
                   original_terminal_absent=True,
                   inbox=_release_notice_text(release, f"lead recovery by {sender['name']} - {outcome}"))
    _append(path, release)
    return _ownership(events + [release], seat)


def _recover_file_claim(detected: host.Host, sender: dict, roster: dict, seat: dict,
                        claim_id: str, outcome: str) -> dict:
    """Close one file lifecycle without granting a replacement session holder rights."""
    if not isinstance(detected, host.HcHost) or sender.get("role") != "lead":
        raise ValueError("only the verified current team lead can recover a file-only claim")
    path = _location(sender["team"])
    with ledger.LeaseLock(path.with_suffix(".lock")):
        events = _events(path)
        held = _ownership(events, seat)
        claim = _latest(events, "claim")
        if (not claim_id or not held["holder"] or held.get("claim_id") != claim_id
                or held["release_mode"] != "file" or not claim or claim.get("by") != held["holder"]
                or not isinstance(held["session"], str) or not held["session"].strip()):
            raise ValueError("recovery requires the exact current file-only claim ID and original binding")

        try:
            first_detail = detected._detail(held["terminal"])
        except host.TerminalNotFound:
            return _orphaned_recovery_event(
                detected, sender, events, path, seat, held, claim, outcome, ("absent", None))
        finished_proof = _finished_terminal_proof(first_detail, held["terminal"], held["session"], claim)
        if finished_proof is not None:
            return _orphaned_recovery_event(
                detected, sender, events, path, seat, held, claim, outcome,
                ("finished", finished_proof))

        # A session may change between claim and recovery, never during recovery.
        original = _recovery_holder(sender, roster, held)
        fresh = detected.team(sender["team"] + "-")
        current = _recovery_holder(sender, fresh, held)
        if not host._same_bound_member(sender, detected.own()):
            raise ValueError("team lead changed during recovery")
        detail = detected._detail(held["terminal"])
        confirmed = host.hc_member(detail)
        if (detail.get("state") != "live" or confirmed["status"] != "idle"
                or confirmed["session_reason"] != "v2 binding"
                or not host._same_bound_member(original, current)
                or not host._same_bound_member(current, confirmed)
                or not original["turn"] == current["turn"] == confirmed["turn"]):
            raise ValueError("idle holder binding changed during recovery")

        release = _release_event(sender, held)
        release.update(by_role=sender["role"], recovery="lead-inbox", notice_required=False,
                       observed_holder_session=confirmed["session_id"], observed_holder_turn=confirmed["turn"],
                       inbox=_release_notice_text(release, f"lead recovery by {sender['name']} - {outcome}"))
        if _events(path) != events:
            raise ValueError("flying-seat history changed during recovery")
        _append(path, release)
        return _ownership(events + [release], seat)


def command(action: str, task: str | None = None, *, for_seat: str | None = None,
            outcome: str | None = None, proof: str | None = None, inbox: str | None = None,
            file_only_release: bool | None = None, recover_inbox: list[str] | None = None) -> int:
    detected = host.detect()
    sender = detected.own() if detected else None
    if not sender or not sender.get("team"):
        raise ValueError("hx fly needs a verified team terminal")
    team = sender["team"]
    if action == "inbox":
        if sender.get("role") not in {"lead", "astra"}:
            raise ValueError("the release inbox is for team leads")
        path = _location(team)
        with ledger.LeaseLock(path.with_suffix(".lock")):
            rows = _events(path)
        for row in rows:
            if (row["action"] == "release" and isinstance(row.get("inbox"), str)
                    and _release_target(row) == sender["role"]):
                print(json.dumps({key: row.get(key) for key in ("at", "id", "holder", "inbox")}))
        return 0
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
                        proof=proof, serialize_notice=True,
                        file_only_release=file_only_release)
    elif action == "release" and recover_inbox is not None:
        if len(recover_inbox) != 1:
            raise ValueError("specify exactly one --recover-inbox claim ID")
        if inbox is not None or proof is not None:
            raise ValueError("recovery cannot be combined with --inbox or --notice-proof")
        if lead_role != "lead":
            raise ValueError("recovery requires the host lead role to match team policy")
        held = _recover_file_claim(detected, copy.deepcopy(sender), copy.deepcopy(roster), seat,
                                   recover_inbox[0], outcome or "released")
    elif action == "release":
        held = release_with_notice(sender, seat, outcome or "completed", lead_role,
                                   notifier=_notify_release, proof=proof, inbox=inbox)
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
        if action == "claim":
            print(f"Claim ID: {held['claim_id']}")
    else:
        print("Flying seat available")
    return 0


def _notify_release(target: str, text: str) -> tuple[str, str | None]:
    from hx import say

    return say.notify(target, text)


def _positive_bound_member(member: dict | None) -> bool:
    return bool(member) and host._same_bound_member(member, copy.deepcopy(member))


def _allocate_notice_proof(path: Path, target: str, text: str, *, locked: bool = False) -> tuple[dict | None, dict | None, str | None]:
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
    same_lifecycle = [event for _index, event in intent_positions
                      if event.get("lifecycle") == lifecycle]
    if len(same_lifecycle) != 1:
        return None, None, "allocation notice lifecycle has ambiguous duplicate intents"
    for event in events[intent_index + 1:]:
        if (event["action"].startswith("allocate-notice-")
                and event.get("lifecycle") == lifecycle
                and event["action"] != "allocate-notice-unsent"):
            return None, None, "allocation notice already has a terminal or uncertain outcome"
    allocation_index = next((index for index in range(len(events) - 1, -1, -1)
                             if events[index]["action"] == "allocate"
                             and events[index].get("id") == lifecycle), None)
    if allocation_index is None:
        return None, None, "allocation lifecycle is missing"
    latest_allocation = _latest(events, "allocate")
    if latest_allocation is None or latest_allocation.get("id") != lifecycle:
        return None, None, "allocation lifecycle was replaced"
    for event in events[allocation_index + 1:]:
        if event["action"] in {"allocate", "claim", "release"}:
            return None, None, "allocation lifecycle is stale after claim, release, or reallocation"
    pod = str(latest_allocation.get("pod") or "")
    expected = f"sol{pod[-1]}" if pod in {"pod1", "pod2"} else ""
    expected_text = _allocate_notice_text(pod, _allocation_release_mode(latest_allocation))
    if target != expected or text != expected_text:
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


def _same_allocate_participants(detected: host.HcHost, team: str, sender: dict,
                                destination: dict, target: str) -> bool:
    from hx import say

    try:
        after_sender = copy.deepcopy(detected.own())
        roster = detected.team(team + "-")
        _name, after_destination = say.resolve(after_sender, target, roster)
    except Exception:
        return False
    return (host._same_bound_member(sender, after_sender)
            and host._same_bound_member(destination, after_destination))


def _notify_allocate_advisory(team: str, initial_destination: dict):
    """Notifier for the real allocate CLI, scoped only to allocation advisories."""
    path = _location(team)

    def notify(target: str, text: str) -> tuple[str, str | None]:
        from hx import say

        # The allocate CLI holds the lifecycle lock through durable outcome.
        intent, allocation, error = _allocate_notice_proof(path, target, text, locked=True)
        if error is not None:
            return "not-attempted", error
        detected, sender, destination, error = _allocate_participants(team, allocation, target)
        if error is not None:
            return "not-attempted", error
        if (not host._same_bound_member(initial_destination, destination)
                or initial_destination.get("turn") != destination.get("turn")
                or initial_destination.get("status") != destination.get("status")):
            return "not-attempted", "allocation recipient changed after CLI roster resolution"
        state, reason = say.notify_advisory(
            target, text, detected=detected, sender_member=sender,
            expected_destination=destination,
            before_send=lambda: _same_allocate_participants(detected, team, sender, destination, target))
        if state == "not-attempted":
            return "not-attempted", reason
        after_intent, _after_allocation, after_error = _allocate_notice_proof(
            path, target, text, locked=True)
        same_lifecycle = (after_error is None and after_intent is not None
                          and after_intent.get("id") == intent.get("id"))
        same_participants = _same_allocate_participants(detected, team, sender, destination, target)
        if state == "delivered" and same_lifecycle and same_participants:
            return "delivered", None
        if state == "delivered":
            return "uncertain", "allocation lifecycle or participant identity changed after transport"
        return "uncertain", reason or "allocation advisory transport was not confirmed"

    return notify
