from __future__ import annotations

import datetime
import hashlib
import math
import re
from pathlib import Path

from hx import briefs, context, host, jotarium, ledger
from hx.say_outbox import (
    RETRYABLE_STATES,
    _all_records,
    _briefs_directory_for_record_path,
    _cached_sender_entries,
    _is_local_brief_pointer,
    _record_project_root,
    _record_state,
    _task_from_brief_pointer,
)
from hx.say_routing import (
    _is_brief_pointer_message,
    _record_targets_lead,
)

# An uncertain send gets one bounded chance to start late, then at most one
RESUBMIT_WAIT_SECONDS = 15.0
BRIEF_POINTER_MAX_AGE_S = 24 * 3600.0
LEAD_REPORT_MAX_AGE_S = 2 * 3600.0
JOTARIUM_DONE_STATUSES = frozenset({"done", "cancelled", "canceled"})

_BRIEF_POINTER_FILE = re.compile(
    r"[\\/]?\.hx[\\/]briefs[\\/][A-Za-z0-9._-]+\.md(?![A-Za-z0-9._-])",
    re.IGNORECASE,
)


def _jotarium_status(ref: str) -> str | None:
    try:
        data = jotarium.JotariumClient().query("getItem", {"ref": ref})
        item = data.get("item") if isinstance(data, dict) else None
        status = item.get("status") if isinstance(item, dict) else None
    except Exception:
        return None
    if isinstance(status, str) and status.strip():
        return status.strip().lower()
    return None


def _cached_status_lookup():
    cache: dict[str, str | None] = {}

    def lookup(ref: str) -> str | None:
        if ref not in cache:
            cache[ref] = _jotarium_status(ref)
        return cache[ref]

    return lookup


def _jotarium_ref(record: dict, body: str, project_root: Path | None) -> str | None:
    raw = record.get("task_id")
    if isinstance(raw, str) and re.fullmatch(r"[PFQ]-\d+", raw.strip(), re.IGNORECASE):
        return raw.strip().upper()
    return _task_from_brief_pointer(body, project_root)


def _retry_expiry_reason(
    path: Path,
    record: dict,
    *,
    lead_target: bool | None = None,
    team: str = "",
    policy: dict | None = None,
    now: datetime.datetime | None = None,
    status_lookup=None,
) -> str | None:
    current = now or datetime.datetime.now(datetime.timezone.utc)
    body = record.get("body", record.get("text"))
    if not isinstance(body, str) or not body:
        return None
    if lead_target is None:
        lead_target = _record_targets_lead(record, team=team, policy=policy)
    created = context._timestamp(record.get("created_at"))
    if lead_target and body.lstrip().lower().startswith("[team report"):
        if created is not None and (current - created).total_seconds() > LEAD_REPORT_MAX_AGE_S:
            return "lead report older than 2h"
    pointer = _is_brief_pointer_message(body)
    if pointer and created is not None and (current - created).total_seconds() > BRIEF_POINTER_MAX_AGE_S:
        return "brief pointer older than 24h"
    if pointer or (_record_state(record) == "queued-busy" and record.get("task_id")):
        ref = _jotarium_ref(record, body, _record_project_root(path))
        if ref:
            status = (status_lookup or _jotarium_status)(ref)
            if status in JOTARIUM_DONE_STATUSES:
                return f"Jotarium {ref} is {status}"
    return None


def _task_closed(task_id: object) -> bool:
    if not isinstance(task_id, str) or not task_id:
        return False
    try:
        task = ledger.default_ledger().get_task(task_id)
    except Exception:
        return False
    return task.get("status") in ledger.Ledger.CLOSED_STATUSES


# Used when policy.json is missing or unreadable, so worker briefs never become
DEFAULT_WORK_TTL_SECONDS = 86400.0
DEFAULT_PENDING_MAX_AGE_S = 1800.0


def _say_duration(policy: dict, key: str, default: float) -> float:
    say_policy = policy.get("say")
    raw = say_policy.get(key) if isinstance(say_policy, dict) else None
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return default
    # Pending age rejects negative integers before isfinite can overflow on conversion.
    valid = (raw > 0 and math.isfinite(raw) if key == "pending_max_age_s"
             else math.isfinite(raw) and raw > 0)
    return float(raw) if valid else default


def _work_ttl_seconds(policy: dict) -> float:
    return _say_duration(policy, "work_ttl_seconds", DEFAULT_WORK_TTL_SECONDS)


def _resubmit_wait_seconds(policy: dict) -> float:
    return _say_duration(policy, "resubmit_wait_seconds", RESUBMIT_WAIT_SECONDS)


def _pending_max_age_s(policy: dict) -> float:
    return _say_duration(policy, "pending_max_age_s", DEFAULT_PENDING_MAX_AGE_S)


def _pending_age_expiry_reason(
    record: dict,
    policy: dict,
    *,
    now: datetime.datetime | None = None,
) -> str | None:
    created = context._timestamp(record.get("created_at"))
    if created is None:
        return None
    current = now or datetime.datetime.now(datetime.timezone.utc)
    age_s = (current - created).total_seconds()
    if age_s < _pending_max_age_s(policy):
        return None
    return f"age {int(age_s)}s"


def _record_expiry_reason(record: dict, *, now: datetime.datetime | None = None) -> str | None:
    expires_at = record.get("expires_at")
    if expires_at is None:
        return None
    expires = context._timestamp(expires_at)
    if expires is None:
        return None
    current = now or datetime.datetime.now(datetime.timezone.utc)
    if expires <= current:
        return f"expired {expires.isoformat()}"
    return None


def _classify_sweep(
    path: Path,
    record: dict,
    state: str,
    *,
    lead_target: bool | None = None,
    team: str = "",
    policy: dict | None = None,
    now: datetime.datetime | None = None,
    status_lookup=None,
    scan_cache: dict | None = None,
    scan_root: Path | None = None,
) -> tuple[str, str]:
    """The read-only sweep decision for one unresolved outbox record."""
    if lead_target is None:
        lead_target = _record_targets_lead(record, team=team, policy=policy)
    reason = _retry_expiry_reason(
        path, record, lead_target=lead_target, team=team, policy=policy,
        now=now, status_lookup=status_lookup)
    queued_after_hold = state == "queued-busy" and record.get("queued_after_hold")
    if reason is None and queued_after_hold:
        reason = _record_expiry_reason(record, now=now)
    if reason is None and (state == "pending" or queued_after_hold):
        reason = _pending_age_expiry_reason(record, policy or {}, now=now)
    if reason is None and not lead_target and state == "uncertain":
        reason = _record_expiry_reason(record, now=now)
        if reason is None and _task_closed(record.get("task_id")):
            reason = f"task {record.get('task_id')} is closed"
    if reason is not None:
        return "expire", reason
    if state == "queued-busy" and status_lookup:
        ref = _jotarium_ref(record, record.get("body") or "", _record_project_root(path))
        if ref and not status_lookup(ref):
            return "keep", f"Jotarium {ref} status unavailable"
    if not lead_target and state in {"pending", "queued-busy", "uncertain"}:
        directory = _briefs_directory_for_record_path(path)
        replacement = _newer_delivered_equivalent(
            record, scan_cache=scan_cache, scan_root=scan_root)
        if replacement is not None:
            problem = _brief_identity_problem(record, directory, require_proof=True)
            if problem is None:
                return "expire", f"equivalent delivered by {replacement.get('id')}; no send"
            return "keep", problem
        competes = _newer_delivered_textual_match(
            record, scan_cache=scan_cache, scan_root=scan_root) is not None
        problem = _brief_identity_problem(record, directory, require_proof=competes)
        if problem is not None:
            return "keep", problem
    if state in RETRYABLE_STATES:
        return "resend", state
    return "keep", state


def _expiry_output(reason: str, lead_report: str | None) -> str:
    if lead_report is not None and reason.startswith("age "):
        return f"{reason}\n{lead_report}"
    return reason


def _ordinary_followup(body: object) -> bool:
    return (isinstance(body, str) and bool(body.strip()) and not _is_brief_pointer_message(body)
            and not body.lstrip().lower().startswith("[team report"))


def _valid_brief_fingerprints(value: object) -> bool:
    return (isinstance(value, list) and bool(value)
            and all(isinstance(item, str) and re.fullmatch(r"[0-9a-f]{64}", item) for item in value))


def _intent_revision(record: dict) -> tuple:
    result = [
        (field, str(record.get(field)).strip())
        for field in ("revision", "brief_revision", "reference")
        if record.get(field) is not None
    ]
    fingerprints = record.get("brief_fingerprints")
    if _valid_brief_fingerprints(fingerprints):
        result.append(("brief_fingerprints", tuple(fingerprints)))
    return tuple(result)


def _normalised_intent_reference(record: dict) -> tuple[str, str] | None:
    body = record.get("body", record.get("text"))
    if not isinstance(body, str) or not body.strip() or body.lstrip().lower().startswith("[team report"):
        return None
    text = body.replace("\r\n", "\n").replace("\r", "\n")
    pieces = []
    last = 0
    for match in _BRIEF_POINTER_FILE.finditer(text):
        left = match.start()
        while left > 0 and text[left - 1] not in " \t\n`'\"<>()[]{}":
            left -= 1
        if left < last:
            left = last
        pieces.append(text[last:left])
        pieces.append(text[left:match.end()].replace("\\", "/").casefold())
        last = match.end()
    pieces.append(text[last:])
    return ("text", "".join(pieces))


def _base_identity_match(older: dict, newer: dict) -> bool:
    """Same logical sender, target, session and task, strictly ordered, without
    requiring the surrounding instruction text to match."""
    if older.get("id") is not None and older.get("id") == newer.get("id"):
        return False
    if older.get("control") or newer.get("control") or older.get("unverified_sender") or newer.get("unverified_sender"):
        return False
    if not older.get("sender") or older.get("sender") != newer.get("sender"):
        return False
    old_key, new_key = older.get("sender_key"), newer.get("sender_key")
    if old_key and new_key and old_key != new_key:
        return False
    old_target = str(older.get("target") or "").strip().casefold()
    new_target = str(newer.get("target") or "").strip().casefold()
    old_session = str(older.get("session_id") or "").strip()
    new_session = str(newer.get("session_id") or "").strip()
    old_task = str(older.get("task_id") or "").strip().upper()
    new_task = str(newer.get("task_id") or "").strip().upper()
    if (not old_target or old_target != new_target or not old_session or old_session != new_session
            or not old_task or old_task != new_task):
        return False
    old_created = context._timestamp(older.get("created_at"))
    new_created = context._timestamp(newer.get("created_at"))
    return old_created is not None and new_created is not None and old_created < new_created


def _base_intent_match(older: dict, newer: dict) -> bool:
    if not _base_identity_match(older, newer):
        return False
    before = _normalised_intent_reference(older)
    after = _normalised_intent_reference(newer)
    if not before or before != after:
        return False
    return True


def _acknowledged_start(record: dict) -> bool:
    """The seat verifiably started a turn on this delivered record: the transport
    wrote the acknowledged marker only when the send result proved the start."""
    history = record.get("history")
    if not isinstance(history, list):
        return False
    return any(isinstance(entry, dict) and entry.get("state") == "acknowledged" for entry in history)


def _plain_int(value: object) -> int | None:
    return value if type(value) is int else None


def _receipt_sent_turn(record: dict) -> int | None:
    evidence = record.get("receipt_evidence")
    if not isinstance(evidence, dict):
        return None
    return _plain_int(evidence.get("sent_turn"))


def _receipt_session_id(record: dict) -> str | None:
    evidence = record.get("receipt_evidence")
    for source in (evidence if isinstance(evidence, dict) else {}, record):
        session_id = source.get("session_id")
        if isinstance(session_id, str) and session_id:
            return session_id
    proof = record.get("proof")
    recipient = proof.get("recipient") if isinstance(proof, dict) else None
    if isinstance(recipient, dict):
        session_id = recipient.get("session_id")
        if isinstance(session_id, str) and session_id:
            return session_id
    return None


def _held_receipt(record: dict) -> bool:
    if record.get("receipt") in {"queued", "staged"}:
        return True
    note = record.get("note")
    return isinstance(note, str) and "held by receiver" in note


def _started_turn_after_held_receipt(record: dict, live: dict) -> bool:
    """Whether the same bound receiver advanced past the turn captured for this send.

    This is only metadata for one already-held send. It never treats an empty or
    unreadable composer as evidence; the caller must still rule out a visible
    unsubmitted copy before closing the record.
    """
    if record.get("state") not in {"uncertain", "accepted", "awaiting-input"}:
        return False
    if record.get("unverified_sender") or not _held_receipt(record):
        return False
    if not isinstance(live, dict) or live.get("name") != record.get("target"):
        return False
    if live.get("session_reason") != "v2 binding":
        return False
    session_id = _receipt_session_id(record)
    if not session_id or live.get("session_id") != session_id:
        return False
    sent_turn = _receipt_sent_turn(record)
    live_turn = _plain_int(live.get("turn"))
    if sent_turn is None or live_turn is None or live_turn <= sent_turn:
        return False
    proof = record.get("proof")
    recipient = proof.get("recipient") if isinstance(proof, dict) else None
    if isinstance(recipient, dict) and not host._same_bound_member(recipient, live):
        return False
    return True


def _equivalent_delivered_intent(older: dict, newer: dict) -> bool:
    if _record_state(newer) != "delivered" or newer.get("delivered") is not True:
        return False
    old_body = older.get("body", older.get("text"))
    new_body = newer.get("body", newer.get("text"))
    old_local = _is_local_brief_pointer(old_body)
    new_local = _is_local_brief_pointer(new_body)
    if not _base_intent_match(older, newer):
        # Q-3140: a strictly newer brief pointer the seat verifiably started
        # supersedes the older queued instruction for the same brief content,
        # even when the surrounding dispatch text differs. The equal proven
        # fingerprints bind the brief identity and the acknowledgement proves
        # the newer instruction reached the seat. Without acknowledgement the
        # receipt is unproven and the older record must stand.
        old_fingerprints = older.get("brief_fingerprints")
        new_fingerprints = newer.get("brief_fingerprints")
        if not (old_local and new_local
                and _valid_brief_fingerprints(old_fingerprints)
                and _valid_brief_fingerprints(new_fingerprints)
                and old_fingerprints == new_fingerprints
                and _acknowledged_start(newer)
                and _base_identity_match(older, newer)):
            return False
    if _intent_revision(older) != _intent_revision(newer):
        return False
    if old_local or new_local:
        if not (old_local and new_local):
            return False
        old_fingerprints = older.get("brief_fingerprints")
        new_fingerprints = newer.get("brief_fingerprints")
        if not (_valid_brief_fingerprints(old_fingerprints)
                and _valid_brief_fingerprints(new_fingerprints)):
            return False
        if old_fingerprints != new_fingerprints:
            return False
    return True


def _brief_identity_problem(record: dict, directory: Path | None, *,
                            require_proof: bool = False) -> str | None:
    body = record.get("body", record.get("text"))
    if not _is_local_brief_pointer(body):
        return None
    expected = record.get("brief_fingerprints")
    if not _valid_brief_fingerprints(expected):
        return "brief fingerprint missing; reconcile before resend" if require_proof else None
    try:
        pointers = briefs.dispatch_paths(body, directory)
    except (briefs.BriefError, OSError, ValueError):
        return "brief pointer unreadable; reconcile before resend"
    if len(pointers) != len(expected):
        return "brief identity changed; reconcile before resend"
    current = []
    try:
        for pointer in pointers:
            current.append(hashlib.sha256(pointer.read_bytes()).hexdigest())
    except OSError:
        return "brief content unreadable; reconcile before resend"
    if tuple(current) != tuple(expected):
        return "brief content changed; reconcile before resend"
    return None


def _sibling_records(
    key: str,
    scan_cache: dict | None,
    scan_root: Path | None,
    newer_than,
) -> list[dict]:
    if scan_cache is None:
        return _all_records(key, newer_than=newer_than)
    entries = _cached_sender_entries(key, scan_cache, scan_root)
    return [record for _path, record in entries if record is not None]


def _intent_candidates(record: dict, sender_key: str | None,
                       scan_cache: dict | None, scan_root: Path | None) -> list[dict]:
    key = sender_key or record.get("sender_key")
    if not isinstance(key, str) or not key:
        return []
    try:
        return _sibling_records(key, scan_cache, scan_root, record.get("created_at"))
    except (OSError, ValueError):
        return []


def _newer_delivered_textual_match(record: dict, sender_key: str | None = None, *,
                                   scan_cache: dict | None = None, scan_root: Path | None = None) -> dict | None:
    siblings = _intent_candidates(record, sender_key, scan_cache, scan_root)
    return next((sibling for sibling in siblings
                 if _record_state(sibling) == "delivered" and sibling.get("delivered") is True
                 and _base_intent_match(record, sibling)), None)


def _newer_delivered_equivalent(record: dict, sender_key: str | None = None, *,
                               scan_cache: dict | None = None, scan_root: Path | None = None) -> dict | None:
    siblings = _intent_candidates(record, sender_key, scan_cache, scan_root)
    return next((sibling for sibling in siblings if _equivalent_delivered_intent(record, sibling)), None)


def _replaces_followup(older: dict, newer: dict) -> bool:
    if _equivalent_delivered_intent(older, newer):
        return True
    if (not isinstance(newer.get("topic"), str) or not newer["topic"].strip()
            or older.get("topic") != newer["topic"]
            or older.get("control") or newer.get("control")
            or older.get("unverified_sender") or newer.get("unverified_sender")
            or not _ordinary_followup(older.get("body", older.get("text")))
            or not _ordinary_followup(newer.get("body", newer.get("text")))):
        return False
    if any(older.get(key) != newer.get(key) for key in ("sender", "target", "session_id", "task_id")):
        return False
    before = context._timestamp(older.get("created_at"))
    after = context._timestamp(newer.get("created_at"))
    return before is not None and after is not None and before < after


def _obsolete_state(
    path: Path,
    sender_key: str,
    record: dict,
    destination: host.Member,
    policy: dict,
) -> tuple[str, str] | None:
    """The worker-record transition this delivery must take, or None to send.

    Lead reports are classified by the resolved destination role before this
    runs. For worker records an explicit expiry wins; a missing expiry falls
    back to `created_at` plus the policy work TTL. An expiry that cannot be
    proven becomes `uncertain`, because reconciliation is safer than either
    terminal cancellation or a blind send.
    """
    expires_at = record.get("expires_at")
    expires = context._timestamp(expires_at) if expires_at is not None else None
    unknown = None
    if expires_at is not None and expires is None:
        unknown = "invalid expires_at; reconcile before resend"
    elif expires is None:
        created = context._timestamp(record.get("created_at"))
        ttl = _work_ttl_seconds(policy)
        if created is None:
            if ttl is not None:
                unknown = "missing or invalid created_at; reconcile before resend"
        elif ttl is not None:
            expires = created + datetime.timedelta(seconds=ttl)
    if expires is not None and expires <= datetime.datetime.now(datetime.timezone.utc):
        return "cancelled", f"expired {expires.isoformat()}"
    task_id = record.get("task_id")
    if _task_closed(task_id):
        return "cancelled", f"task {task_id} is closed"
    old_session = str(record.get("session_id") or "")
    new_session = str(destination.get("session_id") or "")
    if old_session and new_session and old_session != new_session:
        return "cancelled", f"destination session changed from {old_session} to {new_session}"
    record_id = str(record.get("id") or path.stem)
    target = str(record.get("target") or "")
    briefs_directory = _briefs_directory_for_record_path(path)
    for sibling in _all_records(sender_key, newer_than=record.get("created_at")):
        if _record_state(sibling) in ("cancelled", "expired", "failed"):
            continue
        explicit = sibling.get("supersedes") == record_id and sibling.get("target") == target
        if explicit:
            return "cancelled", f"superseded by {sibling.get('id')}"
        if _replaces_followup(record, sibling):
            if _equivalent_delivered_intent(record, sibling):
                problem = _brief_identity_problem(record, briefs_directory, require_proof=True)
                if problem is not None:
                    return "uncertain", problem
            return "cancelled", f"superseded by {sibling.get('id')}"
    if unknown is not None:
        return "uncertain", unknown
    competes = _newer_delivered_textual_match(record, sender_key) is not None
    problem = _brief_identity_problem(record, briefs_directory, require_proof=competes)
    if problem is not None:
        return "uncertain", problem
    return None
