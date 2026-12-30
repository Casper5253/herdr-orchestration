from __future__ import annotations

import datetime
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import time
import uuid
from collections.abc import Callable
from pathlib import Path

from hx import briefs, cloud_brief, context, coordinator, devin, handoff_check, host, jotarium, ledger, pace, paths, report_coverage, say_intent, say_outbox, say_proof, say_receipts, say_replay, say_routing, seat_memory, team_structure, usage
from hx.say_intent import (
    BRIEF_POINTER_MAX_AGE_S,
    DEFAULT_PENDING_MAX_AGE_S,
    DEFAULT_WORK_TTL_SECONDS,
    JOTARIUM_DONE_STATUSES,
    LEAD_REPORT_MAX_AGE_S,
    RESUBMIT_WAIT_SECONDS,
    _BRIEF_POINTER_FILE,
)
from hx.say_routing import (
    _ROUTE_PURPOSES,
    _TEAM_HEADER,
)
from hx.say_outbox import (
    CLAIM_STALE_SECONDS,
    RETRYABLE_STATES,
    _BRIEF_POINTER,
    _HISTORY_WORDS,
    _OUTCOME_WORDS,
)
from hx.say_receipts import (
    KEY_SETTLE_SECONDS,
    POLL_INTERVAL_SECONDS,
    SUBMIT_POLL_SECONDS,
    _SAME_TURN_COMPOSERS,
)

DELIVERY_WAIT_SECONDS = 2.0
BOUND_RECEIPT_WAIT_SECONDS = 12.0
# Live probe on 9 Nov: a 103-char message arrived automatically; 1120-1312 char
UNCONFIRMED_LONG_CHARS = 1000
# The pointer must stay inside the transport bound that the probe showed works.
POINTER_MAX_CHARS = 280
# Longer messages reach Codex as a pointer to their record. A Codex that is
# streaming takes a paste in slowly: on 22 Dec 1,399 characters were still
# partly unread after 20 s, and the next messages piled up behind them.
CODEX_TYPED_MAX_CHARS = 300
UNSENT_REASONS = frozenset({
    "blocked", "finished", "unavailable", "status_mismatch", "not_found",
    "machine_unknown", "invalid_params", "config", "stalled",
    "agent_blocked", "agent_prompt_stalled",
})

KEPT_FOR_LEAD = "kept for the lead, do not retry"

def resolve(sender: host.Member, target: str, members: dict[str, host.Member] | None = None) -> tuple[str, host.Member]:
    return say_routing.resolve(sender, target, members)


def with_header(sender: str, message: str) -> str:
    if not message.startswith("[team"):
        return f"[team from {sender}] {message}"
    header = message.split("]", 1)[0]
    if not header.endswith(f"from {sender}"):
        raise ValueError(f"message header {header}] must name the sender {sender}")
    return message


def _under_pressure(name: str) -> bool:
    try:
        policy = usage.load_policy()
        agent = context.agent_info(name)
        if name == usage.lead_name(policy, usage.team_prefix(policy)):
            return False
        session_id, sample = context.session_telemetry(agent, policy)
        value = sample.get("utilisation")
        threshold = policy.get("context", {}).get("pressure_threshold", 0.75)
        if (not context._fresh(sample, session_id, context._now())
                or not isinstance(value, (int, float)) or not math.isfinite(value)
                or not isinstance(threshold, (int, float)) or not math.isfinite(threshold)
                or value < threshold):
            return False
        if context.reset_pending(name, session_id, policy):
            return False
        print(
            f"Held: {name} context utilisation is {value:.2f} ({value:.0%}), "
            f"at or above the {threshold:.0%} pressure threshold. "
            f"Run `hx boundary {name}` for recovery steps, or `hx compact {name}` after updating its registered task checkpoint. "
            "Use --force only to send an intentional recovery/control message.",
            file=sys.stderr,
        )
        return True
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError, OverflowError, subprocess.SubprocessError):
        # Unknown or unavailable telemetry must not block team communication.
        return False


_ALWAYS_PASS_PACE_MESSAGE = re.compile(
    r"(?:\bSTATUS\s*:|\[team report\b|\breport from\b|\bcorrection\b|\bControl\s*:)",
    re.IGNORECASE,
)


def _over_pace(name: str, body: str) -> bool:
    text = body or ""
    if (pace.pool_for_worker(name) == "cloud" or not _BRIEF_POINTER.search(text)
            or _ALWAYS_PASS_PACE_MESSAGE.search(text)):
        return False
    try:
        policy = usage.load_policy()
        if not (policy.get("pace") or {}).get("hold_briefs", True):
            return False
        report = pace.build(usage.usage_snapshot(policy), policy)
        if pace.status_for(report, name) != "hold":
            return False
        room = [pool for pool, entry in (report.get("pools") or {}).items()
                if entry.get("status") in ("go", "free")]
        print(
            f"Held: {name} draws on a pool at its pace ceiling ({pace.reason_for(report, name)}). "
            f"Pools with room: {', '.join(room) or 'none'}. Give the brief to one of them, "
            "or wait for the next share or reset. Use --force only when this pool is the only one that fits.",
            file=sys.stderr,
        )
        return True
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError, OverflowError, subprocess.SubprocessError):
        return False


def _denied_line_for(destination: host.Member) -> str:
    """The standing-rules pointer for a local Devin pane target, or "" for anything else.

    A denied call cancels a Devin pane's turn and panes get no run preamble. The
    pointer is safe only while it names a current file generated from the pane's
    enforcing config, so generation failures propagate and the send is refused.
    """
    if destination["kind"] != devin.PROVIDER:
        return ""
    return devin.pane_denied_line(destination["name"])


def _cloud_prompt_policy_applies(
    detected: host.Host,
    destination: host.Member,
    policy: dict,
    roster: dict[str, host.Member] | None,
) -> bool:
    """Whether a message destination is a verified, configured, attached Free cloud pane.

    Role text alone never qualifies: the pane must be a Devin pane whose live
    registry attachment matches its terminal, name and resumed-session
    fingerprint (the existing attachment check), it must be a configured v1
    cloud1/cloud2 seat, and the existing parent and Cloud Free footer checks
    must pass. Any missing or unverifiable piece returns False.
    """
    if not isinstance(detected, host.HcHost):
        return False
    role = destination.get("role")
    if role not in {"cloud1", "cloud2"}:
        return False
    spec = (policy.get("team_v1") or {}).get(role)
    if (not isinstance(spec, dict) or spec.get("kind") != devin.PROVIDER
            or not spec.get("slot") or not spec.get("parent")):
        return False
    if destination.get("kind") != devin.PROVIDER:
        return False
    if not isinstance(roster, dict) or not roster:
        return False
    try:
        if not devin.verified_attached_free_cloud_pane(destination):
            return False
        return team_structure.cloud_pane_problem(detected, destination, spec, roster) is None
    except Exception:
        return False


def _prompt_policy_line(
    detected: host.Host,
    destination: host.Member,
    policy: dict,
    roster: dict[str, host.Member] | None,
) -> str:
    if _cloud_prompt_policy_applies(detected, destination, policy, roster):
        return ""
    return _denied_line_for(destination)


def _bound_cloud_control(sender: host.Member, destination: host.Member | None,
                         body: str, current: dict) -> tuple[str, str, dict]:
    task = cloud_brief.control_task(body)
    if not task:
        raise ValueError("short cloud controls must use Control: continue|status|pause|stop|resume Q-ID")
    if current.get("task_id") not in (None, task):
        raise ValueError("cloud control task does not match the outbox record")
    binding = cloud_brief.pane_binding(destination)
    if not binding or destination.get("status") != "working":
        raise ValueError("cloud control requires the verified working task session and turn")
    records = [record for record in _all_records(_sender_key(sender))
               if record.get("id") != current.get("id") and record.get("target") == destination["name"]]
    published = [record for record in records
                 if cloud_brief.is_pointer(str(record.get("body") or ""))
                 and _record_state(record) == "delivered"]
    latest = max(published, key=lambda record: str(record.get("created_at") or ""), default=None)
    if not latest or latest.get("task_id") != task:
        raise ValueError("cloud control requires a delivered published brief for the current task")
    receipt_id = str(latest.get("id") or "")
    if not re.fullmatch(r"[a-f0-9]{32}", receipt_id):
        raise ValueError("cloud control requires a durable published brief receipt identity")
    if ("cloud_control_receipt" in current or "cloud_control_binding" in current) and (
            current.get("cloud_control_receipt") != receipt_id or current.get("cloud_control_binding") != binding):
        raise ValueError("cloud control was bound to a different published brief receipt or turn")
    evidence = latest.get("receipt_evidence") or {}
    if (evidence.get("cloud_task_binding") != binding
            or evidence.get("cloud_policy_digest") != cloud_brief.policy_digest()):
        raise ValueError("cloud control requires the same verified task session and full policy")
    if any(str(record.get("created_at") or "") > str(latest.get("created_at") or "")
           and (_record_state(record) in {"uncertain", "accepted", "awaiting-input"}
                or (_record_state(record) == "delivered" and not cloud_brief.control_task(str(record.get("body") or ""))))
           for record in records):
        raise ValueError("cloud control has a later unresolved or different task delivery")
    if _jotarium_status(task) != "in_progress":
        raise ValueError("cloud control requires an in-progress Jotarium task")
    return task, receipt_id, binding


def _host_member(detected: host.Host, name: str) -> host.Member | None:
    return say_receipts._host_member(detected, name)


def _host_status(detected: host.Host, name: str) -> str:
    return say_receipts._host_status(detected, name)


def _turn_advanced(member: host.Member, sent_turn: int | None) -> bool:
    return say_receipts._turn_advanced(member, sent_turn)


def _await_advance(detected: host.Host, name: str, sent_turn: int | None, seconds: float) -> bool:
    return say_receipts._await_advance(detected, name, sent_turn, seconds)


def _wait_started(detected: host.Host, name: str, sent_turn: int | None, seconds: float) -> str:
    return say_receipts._wait_started(detected, name, sent_turn, seconds)


def _poll_turn(detected: host.Host, name: str, sent_turn: int | None, seconds: float,
               *, stop_on_working: bool) -> str:
    return say_receipts._poll_turn(
        detected, name, sent_turn, seconds, stop_on_working=stop_on_working)


def _queue_visible(screen: str, kind: str) -> bool:
    return say_receipts._queue_visible(screen, kind)


def _read_composer(detected: host.Host, name: str, kind: str, *, require_complete: bool = False) -> tuple[str, str | None]:
    return say_receipts._read_composer(
        detected, name, kind, require_complete=require_complete)


def _history_region(screen: str, kind: str) -> str:
    return say_receipts._history_region(screen, kind)


def _history_message_count(region: str, sent: str) -> int:
    return say_receipts._history_message_count(region, sent)


def _screen_history_shows_message(screen: str, kind: str, sent: str, before: str = "") -> bool:
    return say_receipts._screen_history_shows_message(screen, kind, sent, before)


def _flush_queued_send(
    detected: host.Host,
    member: host.Member,
    name: str,
    kind: str,
    text: str,
    screen: str,
) -> tuple[str, str | None]:
    return say_receipts._flush_queued_send(detected, member, name, kind, text, screen)


def _codex_input_key(text: str) -> str:
    return say_receipts._codex_input_key(text)


def _codex_transcript_inputs(screen: str) -> list[str]:
    return say_receipts._codex_transcript_inputs(screen)


def _codex_followups(screen: str) -> list[str]:
    return say_receipts._codex_followups(screen)


def _codex_pop_followup(detected: host.Host, member: host.Member, name: str,
                        screen: str, staged: str | None, text: str, sender: host.Member) -> bool:
    return say_receipts._codex_pop_followup(
        detected, member, name, screen, staged, text, sender)


def _steering_receipt(detected: host.Host, member: host.Member, name: str,
                      text: str, before: str, sender: host.Member) -> tuple[str, str | None]:
    return say_receipts._steering_receipt(detected, member, name, text, before, sender)


def _exact_codex_draft(screen: str, text: str, sender: host.Member) -> bool:
    return say_receipts._exact_codex_draft(screen, text, sender)


def _same_codex_terminal(before: host.Member, after: host.Member | None) -> bool:
    return say_receipts._same_codex_terminal(before, after)


def _idle_codex_receipt(
    detected: host.HcHost,
    name: str,
    before: host.Member | None,
    sender: host.Member,
    text: str,
    previous_screen: str,
    result: host.SendResult,
    claim_enter: Callable[[], None] | None,
) -> tuple[str, str | None]:
    return say_receipts._idle_codex_receipt(
        detected, name, before, sender, text, previous_screen, result, claim_enter)


def _submission_evidence(
    detected: host.Host,
    name: str,
    result: host.SendResult,
    text: str,
    sent_ms: int,
    status_before: str,
    evidence: dict[str, object],
    before_screen: str = "",
    steer: bool = False,
    observe_only: bool = False,
    sender: host.Member | None = None,
    receiver: host.Member | None = None,
) -> tuple[str, str | None]:
    return say_receipts._submission_evidence(
        detected, name, result, text, sent_ms, status_before, evidence,
        before_screen, steer, observe_only, sender, receiver)


def _resume_uncertain(
    detected: host.Host,
    address: str,
    name: str,
    sent_turn: int | None,
    seconds: float,
    evidence: dict[str, object],
) -> tuple[str, str | None, str] | None:
    return say_receipts._resume_uncertain(
        detected, address, name, sent_turn, seconds, evidence)


def _now() -> str:
    return say_outbox._now()


def _sender_key(member: host.Member) -> str:
    return say_outbox._sender_key(member)


def _outbox_dir(sender_key: str, *, legacy: bool = False) -> Path:
    return say_outbox._outbox_dir(sender_key, legacy=legacy)


def _atomic_write(path: Path, text: str) -> None:
    return say_outbox._atomic_write(path, text)


def _task_from_brief_pointer(body: str, project_root: Path | None = None) -> str | None:
    return say_outbox._task_from_brief_pointer(body, project_root)


def _record_project_root(path: Path) -> Path | None:
    return say_outbox._record_project_root(path)


def _record_targets_lead(record: dict, *, team: str = "", policy: dict | None = None) -> bool:
    return say_routing._record_targets_lead(record, team=team, policy=policy)


def _is_brief_pointer_message(body: str) -> bool:
    return say_routing._is_brief_pointer_message(body)


def _jotarium_status(ref: str) -> str | None:
    return say_intent._jotarium_status(ref)


def _cached_status_lookup():
    return say_intent._cached_status_lookup()


def _jotarium_ref(record: dict, body: str, project_root: Path | None) -> str | None:
    return say_intent._jotarium_ref(record, body, project_root)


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
    return say_intent._retry_expiry_reason(
        path, record, lead_target=lead_target, team=team, policy=policy,
        now=now, status_lookup=status_lookup)


def _write_outbox(sender_key: str, sender: str, target: str, body: str, text: str,
                  *, task_id: str | None = None, session_id: str | None = None,
                  expires_at: str | None = None, supersedes: str | None = None,
                  control: bool = False, forced: bool = False, control_declared: bool = False,
                  unverified_sender: str | None = None,
                  now: bool = False, topic: str | None = None,
                  message_id: str | None = None, cloud_repo: str | None = None,
                  preparing: Path | None = None) -> Path:
    return say_outbox._write_outbox(
        sender_key, sender, target, body, text, task_id=task_id, session_id=session_id,
        expires_at=expires_at, supersedes=supersedes, control=control,
        forced=forced, control_declared=control_declared,
        unverified_sender=unverified_sender, now=now, topic=topic,
        message_id=message_id, cloud_repo=cloud_repo, preparing=preparing)


def _read_record(path: Path) -> dict | None:
    return say_outbox._read_record(path)


def _record_state(record: dict) -> str:
    return say_outbox._record_state(record)


def _history_entries(record: dict) -> list:
    return say_outbox._history_entries(record)


def _history_last(record: dict) -> tuple[str, str | None]:
    return say_outbox._history_last(record)


def _history_first_held(record: dict) -> str | None:
    return say_outbox._history_first_held(record)


def _history_line(record: dict) -> str:
    return say_outbox._history_line(record)


def _state_line(record: dict) -> str:
    return say_outbox._state_line(record)


def _write_state(path: Path, state: str, *, history_extra: str | None = None,
                 **fields: object) -> None:
    return say_outbox._write_state(path, state, history_extra=history_extra, **fields)


def _sender_directories(sender_key: str, outbox_root: Path | None = None) -> tuple[Path, Path]:
    return say_outbox._sender_directories(sender_key, outbox_root)


def _scan_sender_entries(
    sender_key: str,
    outbox_root: Path | None = None,
) -> list[tuple[Path, dict | None]]:
    return say_outbox._scan_sender_entries(sender_key, outbox_root)


def _cached_sender_entries(
    sender_key: str,
    scan_cache: dict,
    outbox_root: Path | None,
) -> list[tuple[Path, dict | None]]:
    return say_outbox._cached_sender_entries(sender_key, scan_cache, outbox_root)


def records_for(
    sender: str,
    *,
    _entries: list[tuple[Path, dict | None]] | None = None,
) -> list[tuple[str, Path, dict | None]]:
    return say_outbox.records_for(sender, _entries=_entries)


def _all_records(sender_key: str) -> list[dict]:
    return say_outbox._all_records(sender_key)


def _report_advisory(sender: host.Member, lead: host.Member, body: str) -> str:
    header = f"[team report from {sender['name']}]"
    if not body.startswith(header):
        return ""
    try:
        lead_key = _sender_key(lead)
        received_briefs = []
        for record in _all_records(lead_key):
            brief_body = record.get("body")
            if (record.get("sender") != lead["name"]
                    or record.get("sender_key") not in (None, lead_key)
                    or record.get("target") not in (sender["name"], sender["role"])
                    or _record_state(record) != "delivered"
                    or not isinstance(brief_body, str)
                    or not _BRIEF_POINTER.search(brief_body)):
                continue
            stamp = context._timestamp(record.get("delivered_at") or record.get("updated_at"))
            if stamp is not None:
                received_briefs.append((stamp, brief_body))
        if not received_briefs:
            return ""
        _, latest = max(received_briefs)
        pointers = briefs.pointer_paths(latest)
        if len(pointers) != 1:
            return ""
        brief_text = pointers[0].read_text(encoding="utf-8-sig")
        return report_coverage.advisory(brief_text, body[len(header):])
    except (OSError, ValueError, RuntimeError):
        return ""


def _task_closed(task_id: object) -> bool:
    return say_intent._task_closed(task_id)


def _policy() -> dict:
    return say_routing._policy()


def _is_lead(destination: host.Member, policy: dict) -> bool:
    return say_routing._is_lead(destination, policy)


def _say_duration(policy: dict, key: str, default: float) -> float:
    return say_intent._say_duration(policy, key, default)


def _work_ttl_seconds(policy: dict) -> float:
    return say_intent._work_ttl_seconds(policy)


def _resubmit_wait_seconds(policy: dict) -> float:
    return say_intent._resubmit_wait_seconds(policy)


def _pending_max_age_s(policy: dict) -> float:
    return say_intent._pending_max_age_s(policy)


def _pending_age_expiry_reason(
    record: dict,
    policy: dict,
    *,
    now: datetime.datetime | None = None,
) -> str | None:
    return say_intent._pending_age_expiry_reason(record, policy, now=now)


def _record_expiry_reason(record: dict, *, now: datetime.datetime | None = None) -> str | None:
    return say_intent._record_expiry_reason(record, now=now)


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
    return say_intent._classify_sweep(
        path, record, state, lead_target=lead_target, team=team, policy=policy,
        now=now, status_lookup=status_lookup, scan_cache=scan_cache, scan_root=scan_root)


def _expiry_output(reason: str, lead_report: str | None) -> str:
    return say_intent._expiry_output(reason, lead_report)


def _ordinary_followup(body: object) -> bool:
    return say_intent._ordinary_followup(body)



def _briefs_directory_for_outbox(outbox: Path) -> Path | None:
    return say_outbox._briefs_directory_for_outbox(outbox)


def _briefs_directory_for_record_path(path: Path) -> Path | None:
    return say_outbox._briefs_directory_for_record_path(path)


def _is_local_brief_pointer(body: object) -> bool:
    return say_outbox._is_local_brief_pointer(body)


def _local_brief_fingerprints(body: object, directory: Path | None = None) -> list[str] | None:
    return say_outbox._local_brief_fingerprints(body, directory)


def _valid_brief_fingerprints(value: object) -> bool:
    return say_intent._valid_brief_fingerprints(value)


def _intent_revision(record: dict) -> tuple:
    return say_intent._intent_revision(record)


def _normalised_intent_reference(record: dict) -> tuple[str, str] | None:
    return say_intent._normalised_intent_reference(record)


def _base_intent_match(older: dict, newer: dict) -> bool:
    return say_intent._base_intent_match(older, newer)


def _equivalent_delivered_intent(older: dict, newer: dict) -> bool:
    return say_intent._equivalent_delivered_intent(older, newer)


def _brief_identity_problem(record: dict, directory: Path | None, *,
                            require_proof: bool = False) -> str | None:
    return say_intent._brief_identity_problem(record, directory, require_proof=require_proof)


def _sibling_records(
    key: str,
    scan_cache: dict | None,
    scan_root: Path | None,
) -> list[dict]:
    return say_intent._sibling_records(key, scan_cache, scan_root)


def _intent_candidates(record: dict, sender_key: str | None,
                       scan_cache: dict | None, scan_root: Path | None) -> list[dict]:
    return say_intent._intent_candidates(record, sender_key, scan_cache, scan_root)


def _newer_delivered_textual_match(record: dict, sender_key: str | None = None, *,
                                   scan_cache: dict | None = None, scan_root: Path | None = None) -> dict | None:
    return say_intent._newer_delivered_textual_match(
        record, sender_key, scan_cache=scan_cache, scan_root=scan_root)


def _newer_delivered_equivalent(record: dict, sender_key: str | None = None, *,
                               scan_cache: dict | None = None, scan_root: Path | None = None) -> dict | None:
    return say_intent._newer_delivered_equivalent(
        record, sender_key, scan_cache=scan_cache, scan_root=scan_root)


def _replaces_followup(older: dict, newer: dict) -> bool:
    return say_intent._replaces_followup(older, newer)


def _obsolete_state(
    path: Path,
    sender_key: str,
    record: dict,
    destination: host.Member,
    policy: dict,
) -> tuple[str, str] | None:
    return say_intent._obsolete_state(path, sender_key, record, destination, policy)


def _claim_path(path: Path) -> Path:
    return say_outbox._claim_path(path)


def _release_claim(path: Path) -> None:
    return say_outbox._release_claim(path)


def _claim(path: Path) -> str:
    return say_outbox._claim(path)


def _expire_record_under_claim(
    path: Path,
    *,
    team: str,
    policy: dict,
    status_lookup=None,
) -> tuple[str, str | None]:
    return say_replay._expire_record_under_claim(
        path, team=team, policy=policy, status_lookup=status_lookup)


def _delivery_state(result: host.SendResult) -> tuple[str, str | None]:
    """Transport acceptance is separate from the agent-work signal.

    A turn in the response means the text went in. An explicit host refusal
    means a retry is safe. Anything else is uncertain and needs reconciliation,
    never a blind replay.
    """
    reason = result["reason"]
    if reason in UNSENT_REASONS:
        return "pending", str(reason)
    turn = result["turn"]
    if isinstance(turn, int) and not isinstance(turn, bool):
        return "delivered", None
    if result["started"] is True and result["status"] not in ("blocked", "error"):
        return "delivered", None
    return "uncertain", str(reason or "delivery not confirmed")


def _pointer_message(sender: str, path: Path, *, marker: str | None = None,
                     title: str = "") -> str | None:
    try:
        record = path.resolve()
    except OSError:
        return None
    # Codex renders "\." as ".", so a backslash path never matches its own receipt on screen.
    where = record.as_posix()
    text = (f"{marker} Read {where}." if marker
            else with_header(sender, f"Long report ready {record.stem}. Read {where}."))
    if len(text) > POINTER_MAX_CHARS:
        return None
    if title and not marker:
        title = " ".join(title.split())
        title = re.sub(r"^\[team(?: report)? from [^\]]+\]\s*", "", title)
        allowance = POINTER_MAX_CHARS - len(text) - 3
        if allowance > 0 and title:
            ready = f"Long report ready {record.stem}."
            text = text.replace(ready, f"{ready[:-1]}: {title[:allowance]}.", 1)
    return text


def _admit_delivery(
    name: str, holder: str, destination: host.Member, *, control: bool = False,
    poll: bool = False,
) -> tuple[bool, str]:
    try:
        led = ledger.default_ledger()
        if not control:
            context.release_idle_hold(destination, led)
            context.clear_verified_reset_hold(destination, led, _policy())
            context.release_verified_compact_replacement(destination, led)
        return led.admit_delivery(
            name,
            holder,
            session_id=context._session(destination),
            wait_seconds=0 if poll else DELIVERY_WAIT_SECONDS,
            control=control,
        )
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, ledger.LockTimeout) as exc:
        return False, f"admission unavailable: {exc}"


def _release_delivery(agent: str, holder: str) -> None:
    try:
        ledger.default_ledger().release_delivery(agent, holder)
    except Exception:
        pass


def _configured_receiver_model(destination: host.Member, policy: dict) -> str | None:
    return say_routing._configured_receiver_model(destination, policy)


def _codex_footer_model(screen: str) -> str | None:
    return say_routing._codex_footer_model(screen)


def _observed_receiver_model(detected: host.Host, destination: host.Member, policy: dict) -> str | None:
    return say_routing._observed_receiver_model(detected, destination, policy)


def _expected_report_owner(destination: host.Member, policy: dict,
                           roster: dict[str, host.Member] | None = None) -> str | None:
    return say_routing._expected_report_owner(destination, policy, roster)


def _report_owner_text_error(text: str, label: str | Path, destination: host.Member,
                             expected: str) -> str | None:
    return say_routing._report_owner_text_error(text, label, destination, expected)


def _report_owner_error(message: str, destination: host.Member, policy: dict,
                        roster: dict[str, host.Member] | None = None) -> str | None:
    return say_routing._report_owner_error(message, destination, policy, roster)


def _validate_report_owner(message: str, destination: host.Member, policy: dict,
                           roster: dict[str, host.Member] | None = None) -> None:
    return say_routing._validate_report_owner(message, destination, policy, roster)


def _validate_brief_for_receiver(
    message: str,
    destination: host.Member,
    policy: dict,
    detected: host.Host,
    *,
    emit_notes: bool = True,
    roster: dict[str, host.Member] | None = None,
) -> None:
    return say_routing._validate_brief_for_receiver(
        message, destination, policy, detected, emit_notes=emit_notes, roster=roster)


def _purpose(message: str, sender: host.Member | None = None) -> str:
    return say_routing._purpose(message, sender)


def _route_error(sender: host.Member, destination: host.Member, correct: str) -> str:
    return say_routing._route_error(sender, destination, correct)


def _v1_route_refusal(sender: host.Member, destination: host.Member, message: str,
                      policy: dict, roster: dict[str, host.Member],
                      *, accepted: bool = False) -> str | None:
    return say_routing._v1_route_refusal(
        sender, destination, message, policy, roster, accepted=accepted)


def _v1_admission(sender: host.Member, destination: host.Member, message: str,
                  policy: dict, roster: dict[str, host.Member], free_gb: float | None,
                  *, control: bool = False) -> tuple[str, str] | None:
    return say_routing._v1_admission(
        sender, destination, message, policy, roster, free_gb, control=control)


def _v1_codex_lead(detected: host.Host, destination: host.Member, policy: dict,
                   roster: dict[str, host.Member] | None) -> bool:
    return say_routing._v1_codex_lead(detected, destination, policy, roster)


def _steering_refusal(detected: host.Host, sender: host.Member, destination: host.Member,
                      policy: dict, unverified: bool) -> str | None:
    return say_routing._steering_refusal(detected, sender, destination, policy, unverified)


def _superseded_record(sender_key: str, sender: str, target: str, record_id: str
                       ) -> tuple[Path, dict] | None:
    if not re.fullmatch(r"[0-9a-f]{32}", record_id):
        return None
    paths = {_outbox_dir(sender_key) / f"{record_id}.json",
             _outbox_dir(sender_key, legacy=True) / f"{record_id}.json"}
    matches = [(path, record) for path in paths if (record := say_outbox.scanned_record(path))
               and record.get("id") == record_id and record.get("sender") == sender
               and record.get("target") == target]
    if not matches and (archived := say_outbox.archived_record(sender_key, record_id)):
        if archived[1].get("sender") == sender and archived[1].get("target") == target:
            return archived
    return matches[0] if len(matches) == 1 else None


def _cancel_superseded(sender_key: str, sender: str, target: str, old_id: str, new_id: str,
                       *, automatic: dict | None = None) -> None:
    old = _superseded_record(sender_key, sender, target, old_id)
    if not old or old_id == new_id or _record_state(old[1]) not in RETRYABLE_STATES:
        return
    path, _ = old
    if _claim(path) != "claimed":
        return
    try:
        record = _read_record(path)
        if (record and _record_state(record) in RETRYABLE_STATES
                and not str(record.get("body") or "").startswith("[team report")
                and (automatic is None or _replaces_followup(record, automatic))):
            _write_state(path, "cancelled", note=f"superseded by {new_id}")
    finally:
        _release_claim(path)


def _drop_codex_followup(detected: host.Host, sender: host.Member, destination: host.Member,
                         name: str, replacement: dict) -> str | None:
    old = _superseded_record(_sender_key(sender), sender["name"], name, replacement["supersedes"])
    if not old:
        return None
    path, record = old
    if path.parent.parent.name != "outbox" or _record_state(record) not in {"delivered", "uncertain"}:
        return None
    if record.get("session_id") and record["session_id"] != destination.get("session_id"):
        return None
    text = record.get("text")
    if not isinstance(text, str) or not text:
        return None
    key = _codex_input_key(text)
    screen, staged = _read_composer(detected, name, "codex")
    if key not in _codex_followups(screen):
        return None
    if _claim(path) != "claimed":
        return "superseded follow-up delivery is in flight"
    try:
        if not _codex_pop_followup(detected, destination, name, screen, staged, text, sender):
            return "superseded follow-up is not the last uniquely identified Codex queue entry"
        if not detected.press(destination, "ctrl+u"):
            return "could not clear superseded Codex draft"
        screen, staged = _read_composer(detected, name, "codex")
        if (staged is None or getattr(screen, "complete", None) is not True
                or not host._composer_empty(staged, "codex") or key in _codex_followups(screen)):
            return "could not verify removal of superseded Codex follow-up"
        _write_state(path, "cancelled", note=f"superseded by {replacement['id']}")
    finally:
        _release_claim(path)
    return None


OPENCODE_WARNING_REFUSAL_KIND = "opencode-warning-hides-composer"


def _write_terminal_state(path: Path, state: str, note: str | None) -> None:
    if state == "expired":
        _write_state(path, state, note=note, expiry_notice=say_outbox._expiry_notice(note))
    else:
        _write_state(path, state, note=note)


def _composer_refusal(path: Path, where: str, kind: str, screen: str, staged: str | None,
                      current_state: str) -> tuple[str, str | None, tuple[str, str]] | None:
    if kind == "codex" and host._CODEX_SCROLL_HINT.search(screen):
        reason = "Codex is scrolled up. No message was sent. Return to the bottom before sending again."
        _write_state(path, "failed", note=reason, no_send=True)
        return "failed", reason, (where, "refused")
    if (kind == "opencode" and host.opencode_max_listeners_warning(screen)
            and (staged is None or host.opencode_warning_hides_composer(screen))):
        reason = (
            f"{OPENCODE_WARNING_REFUSAL_KIND}: OpenCode MaxListenersExceededWarning hides the composer; "
            "no message was sent and no Enter/Tab or recovery key was pressed; "
            "owner safe recovery: inspect and restart the leaking OpenCode pane, confirm an empty composer, "
            "then retry or send a new message; do not force."
        )
        _write_state(path, "failed", note=f"refused: {reason}", refusal_kind=OPENCODE_WARNING_REFUSAL_KIND,
                     refusal_reason=reason, no_send=True, history_extra="cancelled")
        return "failed", reason, (where, "refused")
    if staged is None:
        return _record_outcome(path, where, "uncertain", "no composer identified")
    if getattr(screen, "complete", None) is not True:
        return _record_outcome(path, where, "uncertain", "composer read incomplete")
    if not host._composer_empty(staged, kind):
        held = "queued-busy" if current_state == "queued-busy" else "pending"
        _write_state(path, held, note="composer not empty")
        return held, "composer not empty", (where, _OUTCOME_WORDS.get(held, "pending"))
    return None


def _record_outcome(path: Path, where: str, state: str,
                    note: str | None) -> tuple[str, str | None, tuple[str, str]]:
    """Persist a simple delivery outcome whose display word is the state itself."""
    _write_terminal_state(path, state, note)
    return state, note, (where, state)


def _batchable(record: dict, sender: host.Member) -> bool:
    body = record.get("body")
    return (record.get("sender") == sender["name"]
            and record.get("sender_key") == _sender_key(sender)
            and not any(record.get(field) for field in
                        ("supersedes", "now", "control", "forced", "unverified_sender", "batch_messages"))
            and _ordinary_followup(body) and _purpose(body, sender) == "ordinary")


def _ordered_claim_blocks(path: Path) -> bool:
    """A fresh claim blocks unless its owner is dead or its work deadline passed."""
    claim = _claim_path(path)
    try:
        age = time.time() - claim.stat().st_mtime
    except OSError:
        return True
    if not math.isfinite(age) or age < 0:
        return True
    from hx import say_composer
    if age > say_composer.CLAIM_WORK_SECONDS:
        return False
    try:
        owner = json.loads(claim.read_text(encoding="utf-8")).get("pid")
    except (OSError, ValueError, AttributeError):
        return True
    if type(owner) is not int or owner <= 0:
        return True
    try:
        return bool(ledger._pid_alive(owner))
    except Exception:
        return True


def _ordered_retry_blocker(path: Path, current: dict, sender: host.Member,
                           policy: dict, work: bool) -> tuple[str | None, list[str]]:
    """An older compatible ordinary instruction owns the next retry slot."""
    skipped: list[str] = []
    if not _batchable(current, sender):
        return None, skipped
    current_order = (str(current.get("created_at") or ""), path.name)
    for other_path, _ in _scan_sender_entries(_sender_key(sender)):
        if other_path == path:
            continue
        record = _read_record(other_path)
        if not record or not _batchable(record, sender):
            continue
        if any(record.get(field) != current.get(field) for field in ("target", "session_id", "task_id")):
            continue
        order = (str(record.get("created_at") or ""), other_path.name)
        if order >= current_order:
            continue
        if _claim_path(other_path).exists():
            if _ordered_claim_blocks(other_path):
                return other_path.stem, skipped
            skipped.append(other_path.stem)
            continue
        state = _record_state(record)
        if state in RETRYABLE_STATES:
            action, _reason = _classify_sweep(other_path, record, state,
                                              lead_target=not work, policy=policy)
            if action == "resend":
                return other_path.stem, skipped
    return None, skipped


def _claim_batch(path, current, sender, destination, policy, roster, ram, detected, work, claimed):
    """Claim compatible ordinary messages, individually rechecking delivery gates."""
    if not _batchable(current, sender):
        return []
    key = _sender_key(sender)
    messages = [(path, current)]
    current_order = (current["created_at"], path.name)
    for other_path, record, state in records_for(key):
        if other_path == path or not record or state not in RETRYABLE_STATES:
            continue
        if not _batchable(record, sender) or any(record.get(field) != current.get(field)
                                               for field in ("target", "session_id", "task_id")):
            continue
        order = (str(record.get("created_at") or ""), other_path.name)
        claim = _claim(other_path)
        if claim == "busy" and order < current_order:
            return None
        if claim != "claimed":
            continue
        claimed.append(other_path)
        record = _read_record(other_path)
        if (not record or _record_state(record) not in RETRYABLE_STATES
                or not _batchable(record, sender)
                or any(record.get(field) != current.get(field)
                       for field in ("target", "session_id", "task_id"))):
            continue
        if not context._timestamp(record.get("created_at")):
            continue
        body = record["body"]
        action, _ = _classify_sweep(other_path, record, _record_state(record),
                                    lead_target=not work, policy=policy)
        if action != "resend":
            continue
        if work and _obsolete_state(other_path, key, record, destination, policy):
            continue
        if _v1_route_refusal(sender, destination, body, policy, roster or {}):
            continue
        if _v1_admission(sender, destination, body, policy, roster or {}, (ram or {}).get("free_gb")):
            continue
        try:
            with_header(sender["name"], body)
            _validate_report_owner(body, destination, policy, roster)
            if work:
                _validate_brief_for_receiver(body, destination, policy, detected, roster=roster)
        except (ValueError, briefs.BriefError):
            continue
        messages.append((other_path, record))
    return sorted(messages, key=lambda item: (item[1]["created_at"], item[0].name))


def _queued_identity(member: host.Member) -> dict:
    # A turn and status change is expected. A terminal or session change is not.
    return {key: member.get(key) for key in (*host._TERMINAL_FIELDS, "session_id", "devin_resume_fingerprint")}


def _queue_held_report(path: Path, sender: host.Member, receiver: host.Member,
                       body: str, reason: str | None) -> bool:
    """Hand the original, provably unsent report to the idle queue under its claim."""
    if (reason not in (*say_replay._IN_FLIGHT, "composer not empty")
            or not body.startswith(f"[team report from {sender['name']}]")
            or not host._same_bound_member(sender, sender)
            or receiver.get("kind") not in {"claude", "codex"}
            or not say_proof.same_seat(receiver, receiver)
            or _claim(path) != "claimed"):
        return False
    try:
        record = _read_record(path)
        history = say_outbox._history_entries(record or {})
        if (not record or record.get("state") != "pending" or record.get("note") != reason
                or record.get("id") != path.stem or record.get("body") != body
                or record.get("sender_key") != _sender_key(sender) or record.get("sender") != sender["name"]
                or record.get("target") != receiver["name"] or record.get("session_id") != receiver["session_id"]
                or any(record.get(k) for k in ("receipt", "proof", "delivered", "delivered_at", "control",
                                               "now", "unverified_sender", "batch_id", "batch_messages"))
                or len(history) != 1 or not isinstance(history[0], dict) or history[0].get("state") != "held"):
            return False
        _write_state(path, "queued-busy", note=reason, queued_at=_now(), queued_after_hold=True,
                     queued_receiver=_queued_identity(receiver), queued_sender=_queued_identity(sender))
        return True
    finally:
        _release_claim(path)


_PENDING_PREVIEW_STATES = frozenset({"pending", "queued-busy", "uncertain", "accepted", "awaiting-input"})


def _preview_shared_with_pending(
    path: Path,
    record: dict,
    preview: str,
    text: str,
    sender: host.Member,
    message_id: str,
) -> bool:
    envelopes = host._codex_envelopes(text, sender)
    blocks = [rows for rows in host._codex_queued_preview_blocks(preview)
              if any(host._codex_preview_matches(rows, envelope) for envelope in envelopes)]
    if not blocks:
        return True
    sender_key = record.get("sender_key")
    try:
        directories = (say_outbox._sender_directories(sender_key)
                       if isinstance(sender_key, str) and sender_key
                       else (path.parent,))
        entries = []
        for directory in dict.fromkeys(directories):
            entries.extend(say_outbox.directory_entries(directory))
    except (OSError, ValueError, subprocess.SubprocessError):
        return True
    target = record.get("target")
    for other_path, other in entries:
        if other_path == path or not isinstance(other, dict):
            continue
        if other.get("id") == message_id or other.get("target") != target:
            continue
        if _record_state(other) not in _PENDING_PREVIEW_STATES:
            continue
        other_text = other.get("text")
        if not isinstance(other_text, str) or not other_text:
            continue
        other_envelopes = host._codex_envelopes(other_text, sender)
        if any(host._codex_preview_matches(rows, envelope)
               for rows in blocks for envelope in other_envelopes):
            return True
    return False


def _wait_bound_codex(
    detected: host.Host,
    path: Path,
    record: dict,
    sender: host.Member,
    before: str,
    steering: bool,
    receipt_deadline: float | None = None,
    sent_turn: int | None = None,
) -> tuple[str, str | None]:
    member = record["proof"]["recipient"]
    text = record["text"]
    message_id = path.stem
    start = time.monotonic()
    deadline = receipt_deadline if receipt_deadline is not None else start + BOUND_RECEIPT_WAIT_SECONDS
    transport_start = deadline - BOUND_RECEIPT_WAIT_SECONDS
    enter_deadline = transport_start + host.CODEX_ENTER_DEADLINE
    queued = False
    staged = False
    saw_live = False
    fresh_queue_seen = False
    queue_readings = 0
    screen_read_margin = POLL_INTERVAL_SECONDS
    preview_before = host._codex_queued_preview_count(
        before, text, sender, message_id=message_id)
    codex = member["kind"] == "codex"
    cursorless = member["kind"] == "codex" and not (record.get("proof") or {}).get("cursor")
    first_exact_screen_at = None
    logless_file_proof = False
    empty_before = host._codex_empty_box(before)
    attempt = 0
    live = None
    log_state = "unreadable"
    while True:
        now = time.monotonic()
        if now >= deadline:
            break
        if attempt:
            fast = now < transport_start + SUBMIT_POLL_SECONDS
            pause = (POLL_INTERVAL_SECONDS if fast else 1.0) if codex else 0.5
            time.sleep(min(pause, deadline - now))
            if time.monotonic() >= deadline:
                break
        staged = False
        live = say_receipts._host_member(detected, member["name"], bound=member)
        if live is None:
            if time.monotonic() >= deadline:
                break
            attempt += 1
            continue
        saw_live = True
        seat = say_proof.same_seat(member, live) or (
            cursorless and say_proof.same_first_session_seat(member, live))
        if not seat:
            return "uncertain", "receiver changed during steer"
        can_enter = (codex and time.monotonic() >= start + host.CODEX_ENTER_PAUSE
                     and not record.get("enter_used") and time.monotonic() <= enter_deadline)
        try:
            log, log_state = say_proof._log_probe(live["kind"], live["session_id"])
        except say_proof._READ_ERRORS:
            log, log_state = None, "unreadable"
        result = (say_proof.observe(record, live, log, before_key=can_enter,
                                    verify_prefix=False) if log else None)
        if result in {"submitted", "queued"}:
            verified = say_proof.observe(record, live, log, before_key=can_enter)
            if verified == result:
                if result == "submitted" and not cursorless:
                    return ("steered" if steering else "submitted"), None
            result = verified
            logless_file_proof = logless_file_proof or (cursorless and result == "submitted")
        queued = result == "queued"
        fresh_queue_seen = fresh_queue_seen or queued
        if (not queued and codex and before
                and not say_receipts._codex_last_queued_is_ours(before, text, sender)):
            try:
                # Requesting history scrolls idle Codex and can consume the
                # Enter window. The queue and composer are on the live screen.
                if time.monotonic() + screen_read_margin > deadline:
                    screen = None
                else:
                    read_started = time.monotonic()
                    screen = detected.read_address(member["address"], 0)
                    screen_read_margin = max(screen_read_margin, time.monotonic() - read_started)
                if screen and getattr(screen, "complete", None) is True:
                    preview = str(screen)
                    preview_after = host._codex_queued_preview_count(
                        preview, text, sender, message_id=message_id)
                    if preview_after > preview_before:
                        if host._codex_queued_preview_ends_before_id(
                                preview, text, sender, message_id=message_id):
                            if preview_after != preview_before + 1:
                                return "uncertain", "preview count rose by more than one; do not retry"
                            if _preview_shared_with_pending(
                                    path, record, preview, text, sender, message_id):
                                return "uncertain", "preview matches another pending message; do not retry"
                        queued = True
                    queued = queued or say_receipts._codex_last_queued_is_ours(preview, text, sender)
                    fresh_queue_seen = fresh_queue_seen or queued
                    staged = not queued and not fresh_queue_seen and host._codex_holds_message(
                        screen, text, sender, title=live.get("title"))
                    logless_screen_ready = (log_state == "absent" and empty_before
                                            and live.get("status") in {"idle", "done"}
                                            and live.get("focused") is False)
                    if staged:
                        if cursorless and not logless_screen_ready:
                            first_exact_screen_at = None
                        elif first_exact_screen_at is None:
                            first_exact_screen_at = time.monotonic()
                    else:
                        first_exact_screen_at = None
                    empty_after = host._codex_empty_box(screen)
                    if record.get("enter_used") and not queued and empty_after:
                        if not record.get("logless_enter"):
                            if live.get("status") in {"idle", "done"}:
                                return ("steered" if steering else "submitted"), None
                        elif say_receipts._turn_advanced(live, sent_turn) or logless_file_proof:
                            return ("steered" if steering else "submitted"), None
                    if staged and can_enter:
                        if result == "absent":
                            say_proof._enter_once(detected, path, record, sender, member, enter_deadline)
                        elif (cursorless and logless_screen_ready
                                and first_exact_screen_at is not None
                                and time.monotonic() - first_exact_screen_at >= host.CODEX_ENTER_PAUSE):
                            say_proof._enter_once(detected, path, record, sender, member, enter_deadline,
                                                  before=before, logless=True)
                else:
                    first_exact_screen_at = None
            except say_proof._READ_ERRORS:
                pass
        if queued:
            queue_readings += 1
            if queue_readings >= 2:
                return "queued", "held by receiver; do not retry"
        else:
            queue_readings = 0
        if time.monotonic() >= deadline:
            break
        attempt += 1
    if live is None or not saw_live:
        return "uncertain", "receiver observation missing during steer"
    if queued:
        return "queued", "held by receiver; do not retry"
    if staged:
        if cursorless:
            if log_state == "absent":
                details = ["no session log for this seat"]
                if live.get("status") not in {"idle", "done"}:
                    details.append("seat is not idle or done")
                if live.get("focused") is not False:
                    details.append("seat focus is not proven unfocused")
                if not empty_before:
                    details.append("empty composer before paste is not proven")
                if first_exact_screen_at is None:
                    details.append("two eligible exact screens were not proven")
                if record.get("enter_used"):
                    details.append("final Enter recheck failed")
            else:
                details = [{
                    "present": "session log has no usable cursor",
                    "ambiguous": "session log is ambiguous",
                    "unreadable": "session log is unreadable",
                }.get(log_state, f"session log state is {log_state}")]
            return "staged", f"message still in {member['name']} composer; {'; '.join(details)}; do not retry"
        return "staged", f"message still in {member['name']} composer; do not retry"
    return "uncertain", "submission not proven; do not retry"


def _deliver(
    detected: host.Host,
    sender_member: host.Member,
    target: str,
    body: str,
    path: Path,
    *,
    force: bool = False,
    control: bool | None = None,
    retry: bool = False,
    roster: dict[str, host.Member] | None = None,
    ram: dict | None = None,
    allow_batch: bool = True,
    pinned: host.Member | None = None,
    poll: bool = False,
    carrier: host.Member | None = None,
    queued: dict | None = None,
    ordered_retry: bool = False,
) -> tuple[str, str | None, tuple[str, str]]:
    """`pinned` is the seat a first look chose; a replacement never gets its message."""
    sender = sender_member["name"]
    transport_sender = carrier or sender_member
    try:
        name, destination = resolve(sender_member, target, roster)
        where = str(destination["address"]) or name
    except ValueError:
        where = target
    claim_start = time.monotonic()
    claimed = _claim(path)
    if claimed == "busy":
        return "pending", "delivery in flight", (where, "pending")
    if claimed == "stale":
        return "uncertain", "stale delivery claim", (where, "uncertain")
    release = True
    transport_started = False
    deadline = deadline_token = None
    intent = None
    lead_report_intent = False
    delivery_agent: str | None = None
    delivery_holder: str | None = None
    batch_claims: list[Path] = []
    batch_paths: list[Path] = []
    ordered_retry_skipped: list[str] = []
    try:
        current = _read_record(path)
        if current is None:
            return "uncertain", "record unreadable under claim", (where, "uncertain")
        current_state = _record_state(current)
        forced = bool(force or current.get("forced") is True)
        real_control = say_outbox._control_message(current)
        legacy_control = current.get("control") is True and not real_control
        if current_state == "expired":
            return "expired", None, (where, "expired")
        if current_state not in RETRYABLE_STATES:
            return current_state, current.get("note"), (where, _OUTCOME_WORDS.get(current_state, "uncertain"))
        if force and current.get("forced") is not True:
            _write_state(path, current_state, forced=True)
            current = _read_record(path) or dict(current, forced=True)
        held = "queued-busy" if current_state == "queued-busy" else "pending"
        if carrier and (queued is None or any(
                current.get(key) != queued.get(key) for key in (
                    "id", "sender_key", "target", "task_id", "created_at", "session_id",
                    "queued_receiver", "queued_sender", "control", "forced", "now", "unverified_sender",
                    "batch_id", "batch_messages"))):
            return held, "queue changed under claim", (where, held)
        if current_state == "queued-busy" and (
                current.get("sender") != sender or current.get("body") != body
                or ("queued_sender" in current and current["queued_sender"] != _queued_identity(sender_member))):
            return held, f"queued sender {sender} changed", (where, held)
        try:
            text = with_header(sender, body)
            original_text = text
        except ValueError as exc:
            _write_state(path, "failed", note=f"undeliverable: {exc}")
            return "failed", f"undeliverable: {exc}", (target, "failed")
        policy = _policy()
        marker = current.get("unverified_sender")
        explicit_now = current.get("now") is True
        resolution_error = None
        try:
            if retry and (carrier or policy.get("team_v1")) and isinstance(detected, host.HcHost):
                if carrier or roster is None:
                    roster = detected.team(sender_member["team"] + "-")
                if team_structure.v1_seats(policy, (member.get("role") for member in roster.values())):
                    ram = seat_memory.record("say", sender_member["team"], list(roster.values()))
            name, destination = resolve(sender_member, target, roster)
            if carrier:
                destination = destination.copy()
                if (name != current["target"] or destination["team"] != sender_member["team"]
                        or destination["status"] not in host.SETTLED):
                    return held, "receiver no longer ready", (where, held)
                if (not host._same_bound_member(destination, destination)
                        or current.get("session_id") != destination["session_id"]):
                    return held, "missing or changed receiver session", (where, held)
            if (current_state == "queued-busy" and current.get("queued_receiver") is not None
                    and current["queued_receiver"] != _queued_identity(destination)):
                return held, "queued receiver changed", (where, held)
            if pinned and not host._same_bound_member(pinned, destination):
                return _record_outcome(path, where, held, "receiver changed before conditional send")
            work = not _is_lead(destination, policy)
        except ValueError as exc:
            resolution_error = exc
            lead_role = str(policy.get("lead_role", "lead"))
            lead_name = f"{sender_member['team']}-{lead_role}"
            name = lead_name if target == lead_role else target
            work = name != lead_name
        created = context._timestamp(current.get("created_at")) if retry else None
        lead_report = None if work else (f"{marker} {text}" if marker else text)
        status_lookup = _cached_status_lookup()
        if retry:
            action, expiry_reason = _classify_sweep(
                path, current, current_state, lead_target=not work,
                policy=policy, status_lookup=status_lookup)
            if action == "expire":
                _write_state(path, "expired", note=expiry_reason,
                            expiry_notice=say_outbox._expiry_notice(expiry_reason))
                output = _expiry_output(expiry_reason, lead_report)
                return "expired", output, (name, "expired")
        waiting_control = retry and real_control and action == "keep" and not force
        if retry and legacy_control and not force:
            note = "legacy forced-control label; waiting for expiry"
            _write_state(path, held, note=note)
            return held, note, (where, held)
        if retry and current_state != "queued-busy":
            if work and (created is None or created > datetime.datetime.now(datetime.timezone.utc)):
                note = "missing or invalid created_at; reconcile before resend"
                return _record_outcome(path, where, "uncertain", note)
        if resolution_error is not None:
            note = f"undeliverable: {resolution_error}"
            if carrier:
                return held, note, (where, held)
            return _record_outcome(path, target, "failed", note)
        where = str(destination["address"]) or name
        sender_key = _sender_key(sender_member)
        try:
            _validate_report_owner(body, destination, policy, roster)
        except briefs.BriefError as exc:
            note = f"refused: {exc}"
            return _record_outcome(path, where, "failed", note)
        if work:
            transition = _obsolete_state(path, sender_key, current, destination, policy)
            if transition is not None:
                state, note = transition
                _write_terminal_state(path, state, note)
                return state, note, (where, _OUTCOME_WORDS.get(state, "uncertain"))
        if explicit_now:
            refusal = _steering_refusal(detected, sender_member, destination, policy, bool(marker))
            if refusal:
                return _record_outcome(path, where, "failed", refusal)
        route_refusal = _v1_route_refusal(
            sender_member, destination, body, policy, roster or {}, accepted=retry)
        if route_refusal:
            note = f"refused: {route_refusal}"
            return _record_outcome(path, where, "failed", note)
        if (not work
                and sender_member.get("role") == str(policy.get("lead_role", "lead"))
                and destination.get("role") == sender_member.get("role")
                and destination.get("address") == sender_member.get("address")
                and str(body).lstrip().startswith("[muse]")):
            _write_state(path, "uncertain", text=text, note="lead print intent; do not retry")
            print(body)
            _write_state(path, "delivered", text=text, note="printed to lead",
                         receipt="submitted")
            return "delivered", None, (where, "submitted")
        if retry and current_state == "queued-busy" and action == "keep":
            return held, expiry_reason, (where, held)
        lead_seat = _v1_codex_lead(detected, destination, policy, roster)
        brief = _is_brief_pointer_message(body)
        if (work and isinstance(detected, host.HcHost) and destination.get("kind") == "codex"
                and destination.get("session_reason") == "v2 binding" and not marker
                and type(destination.get("turn")) is int and not real_control
                and not explicit_now and (not carrier or host._same_terminal(sender_member, carrier))
                and (destination["status"] in host.SETTLED or brief)):
            from hx import say_composer
            deadline = claim_start + say_composer.CLAIM_WORK_SECONDS
            deadline_token = host.delivery_deadline.set(deadline)
        steering = explicit_now or (lead_seat and not brief and not marker)
        if explicit_now:
            refusal = _steering_refusal(detected, sender_member, destination, policy, bool(marker))
            if refusal:
                return _record_outcome(path, where, "failed", refusal)
        if marker and work:
            return _record_outcome(path, where, "failed", "unverified sender may only report to the lead")
        admission = _v1_admission(sender_member, destination, body, policy, roster or {},
                                  (ram or {}).get("free_gb"), control=bool(steering or real_control))
        if admission:
            state, note = admission
            return _record_outcome(path, where, held if state == "pending" else state, note)
        if work and not real_control:
            try:
                _validate_brief_for_receiver(body, destination, policy, detected,
                                             emit_notes=retry and not carrier, roster=roster)
            except briefs.BriefError as exc:
                _write_state(path, "failed", note=f"refused: {exc}")
                return "failed", f"refused: {exc}", (where, "failed")
        transition = _obsolete_state(path, sender_key, current, destination, policy) if work else None
        if lead_seat and not work and _ordinary_followup(body):
            siblings = say_outbox._all_records(sender_key, newer_than=current.get("created_at"))
            replacement = next((record for record in siblings
                                if _replaces_followup(current, record)
                                and _record_state(record) not in {"cancelled", "expired", "failed"}), None)
            if replacement:
                transition = "cancelled", f"superseded by {replacement['id']}"
        if transition is not None:
            state, note = transition
            _write_terminal_state(path, state, note)
            return state, note, (where, _OUTCOME_WORDS.get(state, "uncertain"))
        reason = None
        spec = (policy.get("team_v1") or {}).get(destination.get("role"), {})
        if work and roster and spec.get("slot"):
            if destination.get("kind") != devin.PROVIDER:
                reason = "cloud role is not a Devin pane"
            else:
                reason = team_structure.cloud_pane_problem(detected, destination, spec, roster)
        elif (work and not real_control
              and destination.get("kind") == devin.PROVIDER):
            usability = devin.devin_usable(policy)
            reason = None if usability["usable"] else usability["reason"]
        if reason:
            note = f"refused: {reason}"
            return _record_outcome(path, where, "failed", note)
        published_cloud = False
        published_policy_digest = None
        compact_task = None
        attached_cloud = bool(spec.get("slot") and destination.get("kind") == devin.PROVIDER
                              and _cloud_prompt_policy_applies(detected, destination, policy, roster))
        cloud_line = None
        try:
            if body.startswith("Cloud brief "):
                published = cloud_brief.parse(body)
                if published is None:
                    raise ValueError("invalid published cloud brief pointer")
                if (not attached_cloud or sender_member.get("role") not in {policy.get("lead_role", "lead"), spec.get("parent")}):
                    raise ValueError("published cloud brief requires the verified Free attached pane and owning Sol or lead")
                if len(text) > POINTER_MAX_CHARS or marker:
                    raise ValueError("published cloud brief pointer exceeds the safe message size")
                if current.get("task_id") != published.task:
                    raise ValueError("published cloud brief task does not match the outbox record")
                brief_text = cloud_brief.verify(published, current.get("cloud_repo") or destination["cwd"])
                owner = _expected_report_owner(destination, policy, roster)
                if not owner:
                    raise ValueError("published cloud brief report owner unavailable")
                owner_error = _report_owner_text_error(brief_text, published.path, destination, owner)
                if owner_error:
                    raise ValueError(owner_error)
                published_policy_digest = cloud_brief.policy_digest()
                published_cloud = True
            elif spec.get("slot") and destination.get("kind") == devin.PROVIDER:
                if cloud_brief.too_long(body):
                    raise ValueError("cloud message too long; prepare and publish a brief, then use hx cloud worker send --published-ref")
                if attached_cloud:
                    if real_control and not brief:
                        if retry and not current.get("cloud_control_receipt"):
                            raise ValueError("pending cloud control has no original published brief receipt binding")
                        compact_task, receipt_id, binding = _bound_cloud_control(sender_member, destination, body, current)
                        if not current.get("cloud_control_receipt"):
                            pin = {"cloud_control_receipt": receipt_id, "cloud_control_binding": binding,
                                   "task_id": compact_task}
                            _write_state(path, current_state, **pin)
                            current.update(pin)
                        cloud_line = cloud_brief.control_policy()
                    else:
                        raise ValueError("cloud work requires a published brief carrying the cloud policy")
                wire = text if not cloud_line else f"{text} {cloud_line}"
                if cloud_brief.too_long(wire):
                    raise ValueError("cloud message too long including boundary policy; prepare and publish a brief, then use hx cloud worker send --published-ref")
        except (ValueError, KeyError) as exc:
            note = f"refused: {exc}"
            return _record_outcome(path, where, "failed", note)
        if not forced and not steering and _under_pressure(name):
            return "pending", "pressure", (where, "pending")
        if work and not forced and not steering and not real_control and _over_pace(name, body):
            return _record_outcome(path, where, "failed", "refused: pool at pace ceiling")
        if waiting_control:
            note = expiry_reason or "real control waiting; expires without automatic delivery"
            _write_state(path, held, note=note)
            return held, note, (where, held)
        composer_kind = None
        screen = ""
        staged = None
        if (not isinstance(detected, host.HerdrHost)
                and destination["kind"] in host._COMPOSER_KINDS):
            composer_kind = str(destination["kind"])
            if deadline is not None:
                screen, staged = say_receipts._read_composer(detected, name, composer_kind, bound=destination)
            else:
                screen, staged = _read_composer(detected, name, composer_kind)
        if composer_kind == "codex" and lead_seat and staged:
            from hx import say_composer
            if say_composer.release_exit_note(detected, destination, screen) == "released":
                if deadline is not None:
                    screen, staged = say_receipts._read_composer(detected, name, composer_kind, bound=destination)
                else:
                    screen, staged = _read_composer(detected, name, composer_kind)
        screen_state = host.pane_state(screen, composer_kind) if composer_kind else "unknown"
        ordinary_worker_delivery = work and not real_control
        if not steering and (ordinary_worker_delivery or (lead_seat and brief)):
            worker_status = str(destination["status"])
            busy = (screen_state == "busy"
                    or (worker_status == "working" and screen_state != "idle"))
            if busy:
                hold = "worker working; queued until idle"
                _write_state(path, "queued-busy", note=hold, body=body, target=name,
                             text=text, session_id=destination.get("session_id"),
                             queued_receiver=_queued_identity(destination),
                             queued_sender=_queued_identity(sender_member),
                             queued_at=_now())
                return "queued-busy", hold, (where, "queued-busy")
            if worker_status == "unknown":
                hold = "worker state unreadable"
                return _record_outcome(path, where, "uncertain", hold)
        try:
            line = "" if published_cloud else cloud_line
            if line is None:
                line = _prompt_policy_line(detected, destination, policy, roster)
        except (ValueError, KeyError) as exc:
            note = f"refused: {exc}"
            return _record_outcome(path, where, "failed", note)
        if line:
            text += " " + line
        if marker:
            text = f"{marker} {text}"
        pointer = (
            isinstance(detected, host.HcHost)
            and destination["kind"] == "codex"
            # Without paste-burst detection Codex drops line breaks, so several lines go as a file.
            and (len(body) > CODEX_TYPED_MAX_CHARS or "\n" in body.strip())
        )
        if pointer:
            short = _pointer_message(sender, path, marker=marker, title=body.splitlines()[0])
            if short is None:
                return _record_outcome(path, where, "pending", "pointer too long")
            text = short
        if not work and (advisory := _report_advisory(sender_member, destination, body)):
            text += (" " if destination["kind"] == "codex" else "\n") + advisory
        if carrier and current.get("text") not in (original_text, text):
            return held, "queued text or sender header changed", (where, held)
        _write_state(path, held, body=body, target=name, text=text,
                     pointer=pointer, session_id=destination.get("session_id"),
                     **({"task_id": compact_task} if compact_task else {}))
        if destination["status"] == "blocked":
            return "pending", "blocked", (where, "pending")
        if work:
            transition = _obsolete_state(
                path, _sender_key(sender_member), current, destination, policy)
            if transition is not None:
                state, note = transition
                _write_terminal_state(path, state, note)
                return state, note, (where, _OUTCOME_WORDS.get(state, "uncertain"))
        message_control = steering or (not retry and (real_control or not work))
        holder = str(current.get("id") or path.stem)
        admitted, reason = _admit_delivery(name, holder, destination, control=message_control, poll=poll)
        bound = (isinstance(detected, host.HcHost) and not marker
                 and destination["kind"] in {"codex", "claude"}
                 and destination.get("session_reason") == "v2 binding")
        # A screen-only control can bypass compaction, never a bound delivery.
        unavailable = (reason or "").startswith("admission unavailable")
        if not admitted and not (message_control and unavailable and not bound):
            return _record_outcome(path, where, held, reason or "compaction active")
        if admitted:
            delivery_agent, delivery_holder = name, holder
        status_before = "unknown"
        before_screen = screen
        if composer_kind is not None:
            kind = composer_kind
            refused = _composer_refusal(path, where, kind, screen, staged, current_state)
            if refused is not None:
                return refused
            if kind in _SAME_TURN_COMPOSERS or kind == "codex":
                status_before = (destination["status"] if bound and deadline is not None
                                 else _host_status(detected, name))
                if kind in _SAME_TURN_COMPOSERS and screen_state == "idle":
                    status_before = "idle"
                if kind in _SAME_TURN_COMPOSERS and host._composer_working(screen, kind):
                    status_before = "working"
        if retry and current_state != "queued-busy":
            action, expiry_reason = _classify_sweep(
                path, current, current_state, lead_target=not work,
                policy=policy, status_lookup=status_lookup)
            if action == "expire":
                _write_state(path, "expired", note=expiry_reason,
                            expiry_notice=say_outbox._expiry_notice(expiry_reason))
                output = _expiry_output(expiry_reason, lead_report)
                return "expired", output, (name, "expired")
        # Q-1746: a report to the lead is at-least-once. Mark the intent to
        # send before the transport, so an interruption after this point is
        # sweepable; a transport that provably never started rewinds it below.
        lead_report_intent = not work and body.startswith("[team report")
        if lead_report_intent and not bound:
            _write_state(path, "accepted", note=KEPT_FOR_LEAD)
        if not carrier and composer_kind in ("opencode", "devin"):
            before_screen, before_staged = _read_composer(detected, name, composer_kind)
            refused = _composer_refusal(path, where, composer_kind, before_screen, before_staged, current_state)
            if refused is not None:
                return refused
        ordinary_error_input = (status_before == "error" and composer_kind == "codex"
                                and lead_seat and not explicit_now and not real_control
                                and host._codex_empty_box(screen))
        if (steering and status_before not in {"working", "idle", "done"}
                and not ordinary_error_input):
            return _record_outcome(path, where, "pending", "Codex state unreadable before steer")
        steer_busy = steering and status_before == "working"
        if (steer_busy and destination.get("kind") in {"codex", "claude"}
                and destination.get("session_reason") and not bound):
            return _record_outcome(path, where, "pending", "busy steer requires a v2 binding")
        if lead_seat and brief and not explicit_now and status_before == "working":
            hold = "worker working; queued until idle"
            _write_state(path, "queued-busy", note=hold, queued_at=_now(),
                         queued_receiver=_queued_identity(destination),
                         queued_sender=_queued_identity(sender_member))
            return "queued-busy", hold, (where, "queued-busy")
        if steering and current.get("supersedes"):
            reason = _drop_codex_followup(detected, sender_member, destination, name, current)
            if reason:
                return _record_outcome(path, where, "pending", reason)
            before_screen, before_staged = _read_composer(detected, name, "codex")
            if (before_staged is None or getattr(before_screen, "complete", None) is not True
                    or not host._composer_empty(before_staged, "codex")):
                return _record_outcome(path, where, "pending", "composer not empty after supersession")
        idle_codex = (isinstance(detected, host.HcHost) and composer_kind == "codex"
                      and status_before in {"idle", "done"})
        idle_report = idle_codex and lead_seat and body.startswith("[team report")
        initial_recipient = _host_member(detected, name) if idle_codex and deadline is None else None
        if initial_recipient is not None:
            initial_recipient = initial_recipient.copy()
        cloud_seat = (policy.get("team_v1") or {}).get(destination.get("role"), {})
        cloud_parent = (isinstance(detected, host.HcHost) and cloud_seat.get("slot")
                        and sender_member.get("role") == cloud_seat.get("parent")
                        and status_before in {"idle", "done"} and not body.startswith("[team report"))
        parent_at_dispatch = _host_member(detected, sender) if cloud_parent else None
        initial_cloud_binding = None
        if published_cloud or compact_task:
            live_cloud = _host_member(detected, name)
            if (not live_cloud or not _cloud_prompt_policy_applies(detected, live_cloud, policy, roster)
                    or live_cloud.get("address") != destination.get("address")
                    or live_cloud.get("devin_resume_fingerprint") != destination.get("devin_resume_fingerprint")
                    or live_cloud.get("created_ms") != destination.get("created_ms")
                    or live_cloud.get("session_id") != destination.get("session_id")):
                note = "refused: cloud attachment changed before transport"
                return _record_outcome(path, where, "failed", note)
            initial_cloud_binding = cloud_brief.pane_binding(live_cloud)
            if compact_task:
                try:
                    _bound_cloud_control(sender_member, live_cloud, body, current)
                except ValueError as exc:
                    note = f"refused: {exc}"
                    return _record_outcome(path, where, "failed", note)
        if work:
            transition = _obsolete_state(path, sender_key, current, destination, policy)
            if transition is not None:
                state, note = transition
                _write_terminal_state(path, state, note)
                return state, note, (where, _OUTCOME_WORDS.get(state, "uncertain"))
        if lead_seat and steering and not forced and not real_control and not line and not marker:
            if ordered_retry:
                blocker, ordered_retry_skipped = _ordered_retry_blocker(
                    path, current, sender_member, policy, work)
                if blocker is not None:
                    return _record_outcome(path, where, held, f"older instruction {blocker} delivery unresolved")
            if allow_batch:
                messages = _claim_batch(path, current, sender_member, destination, policy,
                                        roster, ram, detected, work, batch_claims)
                if messages is None:
                    return _record_outcome(path, where, "pending", "older message delivery in flight")
                if len(messages) > 1:
                    bodies = [record["body"] for _, record in messages]
                    combined = " ".join(with_header(sender, body) for body in bodies)
                    if len(combined) > CODEX_TYPED_MAX_CHARS:
                        combined = _pointer_message(sender, path, title=f"{len(bodies)} queued messages. Read batch_messages in order. " + bodies[0])
                        if combined is None or "batch_messages" not in combined:
                            return _record_outcome(path, where, "pending", "batch pointer too long")
                    if combined is not None:
                        text = combined
                        batch_paths = [other_path for other_path, _ in messages if other_path != path]
                        _write_state(path, "uncertain", text=text, batch_messages=bodies,
                                     note="batch transport intent; do not retry")
                        for other_path in batch_paths:
                            _write_state(other_path, "uncertain", batch_id=path.stem,
                                         note="batch transport intent; do not retry")
        if bound:
            if not host._same_bound_member(destination, destination):
                return _record_outcome(path, where, held, "missing terminal generation")
            prior = say_proof.conflict(path, destination, text)
            if prior:
                return _record_outcome(path, where, "failed", f"identical open send {prior}; do not retry")
            proof = say_proof.capture(path, destination, transport_sender, text)
            if carrier:
                proof.update(sender=sender, carried_by=carrier["name"])
        if carrier or bound:
            if not host._same_terminal(transport_sender, detected.own()):
                return _record_outcome(path, where, held, "sender changed before transport")
        if carrier:
            if not host._same_terminal(sender_member, _host_member(detected, sender)):
                return held, f"sender {sender} changed before transport", (where, held)
            if composer_kind:
                before_screen, staged = _read_composer(detected, name, composer_kind)
                refused = _composer_refusal(path, where, composer_kind, before_screen, staged, current_state)
                if refused is not None:
                    return refused
                if host.pane_state(before_screen, composer_kind) == "busy":
                    return held, "worker busy on second look", (where, held)
            if not bound:
                _write_state(path, "uncertain", carried_by=carrier["name"], note="transport intent; do not retry")
        if bound:
            # A crash at any subsequent instruction cannot authorize another send.
            follow = bool(deadline is not None and proof["cursor"] and not batch_paths)
            if follow:
                say_composer.arm(proof, sender_member, destination, before_screen)
            intent_state = "awaiting-input" if follow else "accepted" if lead_report_intent else "uncertain"
            _write_state(path, intent_state,
                         text=text, session_id=destination["session_id"], proof=proof,
                         **({"carried_by": carrier["name"]} if carrier else {}),
                         note="transport intent; do not retry")
            # Each original ID owns a receipt for the same combined wire input.
            # A later sweep may visit the records separately or in either order.
            for other_path in batch_paths:
                _write_state(other_path, "uncertain", text=text, session_id=destination["session_id"],
                             proof=dict(proof, id=other_path.stem), batch_id=path.stem,
                             note="batch transport intent; do not retry")
            intent = _read_record(path)
            if not intent or intent.get("proof") != proof:
                return "uncertain", "intent lost; do not retry", (where, "uncertain")
        sent_ms = int(time.time() * 1000)
        transport_started_at = time.monotonic()
        transport_started = True
        try:
            options = {"if_status": "working"} if steer_busy else {}
            if bound or pinned or (current.get("queued_receiver") and isinstance(detected, host.HcHost)
                                   and host._same_bound_member(destination, destination)):
                options["expected_member"] = destination
            if attached_cloud:
                options["plain"] = True
            result = detected.send_checked(name, text, **options)
        except host.SendNotAttempted as exc:
            transport_started = False
            # Provably never sent (vanished target, missing hc): pending again.
            note = str(exc)
            try:
                _write_state(path, held, note=note, batch_messages=None,
                             **({"carried_by": None, "proof": None} if carrier else {}))
                for other_path in batch_paths:
                    _write_state(other_path, "pending", note=note, batch_id=None)
            except OSError:
                pass
            return "pending", say_replay.ProvablyUnsentReason(note), (where, "pending")
        except OSError as exc:
            if not (isinstance(detected, host.HcHost) and destination["kind"] == "codex"):
                raise
            note = (f"transport result is uncertain: {exc}; do not retry. "
                    "Inspect receiver history first, then use `hx say --pending --list` to reconcile.")
            try:
                _write_state(path, "uncertain", note=note)
            except OSError:
                pass
            return "uncertain", note, (where, "uncertain")
        except Exception:
            if intent:
                raise
            # The send may have happened. Keep the claim so a later retry sees
            release = False
            if not lead_report_intent:
                try:
                    _write_state(path, "uncertain", note="send raised")
                except OSError:
                    pass
            raise
        state, reason = _delivery_state(result)
        visual_submit = None
        if (not bound and state != "pending" and destination["kind"] == "codex" and not marker
                and isinstance(detected, host.HcHost)):
            visual_submit = detected.submit_staged(destination, transport_sender, text, before_screen)
        outcome = _OUTCOME_WORDS.get(state, "uncertain")
        receipt_evidence: dict[str, object] = {
            "sent_turn": result.get("turn"), "session_id": destination.get("session_id"), "samples": []}
        check = None
        if bound and state != "pending":
            if follow:
                time.sleep(max(0, min(deadline, transport_started_at + host.CODEX_ENTER_PAUSE) - time.monotonic()))
                if say_composer.advance(detected, path, intent, transport_sender, destination, deadline):
                    outcome, reason = "submitted", None
                else:
                    outcome, reason = "awaiting-input", "watching original session, do not retry"
            elif destination.get("kind") == "codex":
                outcome, reason = _wait_bound_codex(
                    detected, path, intent, transport_sender, before_screen, steer_busy,
                    receipt_deadline=deadline if deadline is not None else transport_started_at + BOUND_RECEIPT_WAIT_SECONDS,
                    sent_turn=result.get("turn"))
            else:
                outcome, reason = say_proof.wait(
                    detected, path, intent, transport_sender, before_screen, steer_busy)
            state = "delivered" if outcome in {"steered", "submitted"} else "uncertain"
            if outcome == "awaiting-input":
                state = outcome
        elif idle_codex and state != "pending":
            if initial_recipient and initial_recipient["address"] != destination["address"]:
                initial_recipient = None
            def claim_enter() -> None:
                _write_state(path, "accepted" if idle_report or lead_report_intent else "uncertain",
                             note="idle draft Enter attempted; do not retry", idle_enter_attempted=True)

            outcome, reason = _idle_codex_receipt(
                detected, name, initial_recipient, transport_sender, text, before_screen,
                result, claim_enter if admitted and not marker and visual_submit is None else None,
            )
            if not idle_report and reason == "no exact idle draft submission evidence" and state == "delivered":
                outcome, reason = _submission_evidence(
                    detected, name, result, text, sent_ms, status_before, receipt_evidence, before_screen,
                    observe_only=True, sender=transport_sender, receiver=destination,
                )
            state = "delivered" if outcome == "submitted" else "uncertain"
        if (idle_report and outcome not in {"queued", "staged"} and initial_recipient and initial_recipient["status"] in {"idle", "done"}
                and state == "uncertain"):
            source_role = sender_member.get("role")
            check = {
                "recipient": name,
                "address": where,
                "created_ms": initial_recipient.get("created_ms"),
                "turn": initial_recipient.get("turn"),
                "sent_at": sent_ms / 1000,
                "sender": sender,
                "source": "cloud finish" if source_role in {"cloud1", "cloud2"} else "local report",
                "flag_to": (coordinator.coordinator_role(policy)
                            if roster and f"{sender_member['team']}-{coordinator.coordinator_role(policy)}" in roster
                            else str(policy.get("lead_role", "lead"))),
            }
            state, outcome, reason = "accepted", "kept", reason or "checking for a new turn, do not retry"
        elif state == "delivered" and not idle_codex and not bound:
            # The standalone CLI reports the provider response inline.
            if not isinstance(detected, host.HerdrHost):
                outcome, receipt_reason = _submission_evidence(
                    detected, name, result, text, sent_ms, status_before,
                    receipt_evidence, before_screen, steer=steer_busy,
                    sender=transport_sender, receiver=destination)
                if outcome == "pending":
                    state = "pending"
                    reason = receipt_reason or "paste still staged"
                elif outcome == "uncertain":
                    state = "uncertain"
                    reason = receipt_reason or "sent; no submission evidence"
        if visual_submit == "submitted" and state == "uncertain":
            state, outcome, reason = "delivered", "submitted", None
        note = reason
        # The Codex path already handled its one Enter. An empty composer
        # or a new turn says nothing about our message.
        hc_codex = isinstance(detected, host.HcHost) and destination["kind"] == "codex"
        if (state == "uncertain" and not bound and not steering and not idle_codex and not hc_codex
                and not isinstance(detected, host.HerdrHost)):
            resumed = _resume_uncertain(
                detected, where, name, result["turn"],
                _resubmit_wait_seconds(policy), receipt_evidence)
            if resumed is not None:
                state, note, outcome = resumed
                reason = None if outcome == "lost-unstarted" else note
                if outcome == "lost-unstarted":
                    print(f"lost-unstarted: {name} did not start a turn; "
                          f"run `hc read {where}`", file=sys.stderr)
        # Q-1726/Q-1737: a lead report whose transport may have accepted the
        # text is accepted once; only the lead print sweep may surface it. It
        # is never sent again. A plain lead message keeps the prior uncertain
        # behaviour because the sweep does not read plain messages.
        if state == "uncertain" and outcome != "staged" and lead_report_intent:
            state = "accepted"
            reason = KEPT_FOR_LEAD
            if outcome != "queued":
                note = KEPT_FOR_LEAD
                outcome = "kept"
        if published_cloud and state == "delivered" and initial_cloud_binding:
            cloud_binding = cloud_brief.pane_binding(_host_member(detected, name))
            sent_turn = result.get("turn")
            if (cloud_binding and type(sent_turn) is int and cloud_binding["turn"] in {sent_turn, sent_turn + 1}
                    and all(cloud_binding.get(field) == value for field, value in initial_cloud_binding.items()
                            if field != "turn")):
                receipt_evidence["cloud_task_binding"] = cloud_binding
                receipt_evidence["cloud_policy_digest"] = published_policy_digest
        batch_reset: dict = {}
        if batch_paths and state != "delivered":
            if _delivery_state(result)[0] == "pending":
                # The host refused the text, so every message is still unsent.
                state, outcome = "pending", "pending"
                batch_reset = {"batch_messages": None, "batch_id": None}
            elif outcome not in {"queued", "staged"}:
                state, outcome = "uncertain", "uncertain"
            note = reason or "batch delivery unconfirmed; do not retry"
        if carrier and state == "pending":
            state = outcome = held if _delivery_state(result)[0] == "pending" else "uncertain"
            if state == held:
                batch_reset.update(carried_by=None, proof=None)
        if intent and _read_record(path) != intent:
            return "uncertain", "record changed; do not retry", (where, "uncertain")
        # Keep the claim until the outcome is durable.
        try:
            _write_state(path, state, note=note, receipt=outcome,
                         receipt_evidence=receipt_evidence,
                         history_extra="acknowledged"
                         if state == "delivered" and result.get("started") is True
                         else None, **batch_reset)
        except OSError:
            if lead_report_intent:
                # The intent write is already accepted; a failed outcome marker
                # must not turn a maybe-delivered report into a lost one.
                return "accepted", KEPT_FOR_LEAD, (where, "kept")
            try:
                _write_state(path, "uncertain", note="outcome write failed")
            except OSError:
                # No durable state and no durable outcome: retain the claim so
                release = False
                return "uncertain", "outcome write failed; claim retained", (where, "uncertain")
            return "uncertain", "outcome write failed", (where, "uncertain")
        if ordered_retry_skipped and state not in RETRYABLE_STATES:
            for skipped in ordered_retry_skipped:
                print(f"Skipping older instruction {skipped}: delivery claim unresolved")
        for other_path in batch_paths:
            _write_state(other_path, state, note=note, receipt=outcome,
                         receipt_evidence=receipt_evidence, **batch_reset)
        if (parent_at_dispatch and parent_at_dispatch["address"] == sender_member["address"]
                and state == "delivered" and type(result["turn"]) is int):
            check = {
                "parent_at_dispatch": {field: parent_at_dispatch.get(field)
                                       for field in ("address", "created_ms", "turn", "status")},
                "child": name, "child_address": where, "child_created_ms": destination.get("created_ms"),
                "child_turn": result["turn"], "sender": name, "recipient": sender, "sent_at": sent_ms / 1000,
                "source": "cloud finish",
                "flag_to": (coordinator.coordinator_role(policy)
                            if roster and f"{sender_member['team']}-{coordinator.coordinator_role(policy)}" in roster
                            else str(policy.get("lead_role", "lead"))),
            }
        if check is not None:
            try:
                handoff_check.launch(path, check)
            except OSError as exc:
                print(f"handoff check could not start for {path.stem}: {exc}", file=sys.stderr)
        if bound and state == "uncertain" and "do not retry" not in (reason or ""):
            reason = f"{reason or 'submission not proven'}; do not retry"
        return state, reason, (where, "submitted" if bound and outcome == "steered" else outcome)
    except BaseException:
        if transport_started and release and not intent:
            if lead_report_intent:
                release = True
            else:
                release = False
                try:
                    _write_state(path, "uncertain", note="interrupted before durable receipt")
                except OSError:
                    pass
        raise
    finally:
        if deadline_token is not None:
            host.delivery_deadline.reset(deadline_token)
        for other_path in batch_claims:
            _release_claim(other_path)
        if delivery_agent is not None and delivery_holder is not None:
            _release_delivery(delivery_agent, delivery_holder)
        if release:
            _release_claim(path)


def has_report_since_brief(worker: str, lead: str) -> bool:
    worker_role = worker.rsplit("-", 1)[-1]
    lead_role = lead.rsplit("-", 1)[-1]
    briefs: list[datetime.datetime] = []
    reports: list[datetime.datetime] = []
    base = paths.hx_dir() / "outbox"
    if not base.is_dir():
        return True
    for directory in base.iterdir():
        if not directory.is_dir():
            continue
        for path, record in say_outbox.directory_entries(directory):
            if record is None:
                continue
            state = _record_state(record)
            if state not in ("delivered", "swept"):
                continue
            stamp = context._timestamp(record.get("delivered_at") or record.get("updated_at"))
            if stamp is None:
                continue
            sender = str(record.get("sender") or "")
            target = str(record.get("target") or "")
            if sender == worker and target in (lead, lead_role):
                reports.append(stamp)
            elif sender in (lead, lead_role) and target in (worker, worker_role):
                briefs.append(stamp)
    if not briefs:
        return True
    return bool(reports) and max(reports) >= max(briefs)


def notify(target: str, text: str, *,
           expected_destination: host.Member | None = None) -> tuple[str, str | None]:
    detected = host.detect()
    if detected is None:
        raise ValueError("hx notice runs only in a team host")
    sender_member = detected.own()
    if not sender_member:
        raise ValueError("hx notice has no live sender identity")
    return _notify_as(detected, sender_member, target, text,
                      expected_destination=expected_destination)


def _notify_as(detected: host.Host, sender_member: host.Member, target: str, text: str,
               *, claim_enter: Callable[[], None] | None = None,
               safe_advisory: bool = False,
               expected_destination: host.Member | None = None,
               before_advisory_send: Callable[[], bool] | None = None) -> tuple[str, str | None]:
    if not text or "\n" in text:
        raise ValueError("a notice is one line")
    name, destination = resolve(sender_member, target, detected.team(sender_member["team"] + "-"))
    if expected_destination is not None and (
            not host._same_bound_member(expected_destination, destination)
            or expected_destination.get("turn") != destination.get("turn")
            or expected_destination.get("status") != destination.get("status")):
        return "pending", "advisory destination changed before transport"
    if destination["status"] == "blocked":
        return "pending", "blocked"
    use_advisory = claim_enter is not None or safe_advisory
    if use_advisory and (not isinstance(detected, host.HcHost) or destination["kind"] != "codex"):
        return "pending", "advisory receiver is not a positively bound Hc Codex pane"
    holder = "notice-" + uuid.uuid4().hex
    admitted, reason = _admit_delivery(name, holder, destination, control=True)
    unavailable = (reason or "").startswith("admission unavailable")
    if not admitted and not unavailable:
        return "pending", reason or "compaction active"
    try:
        if use_advisory and isinstance(detected, host.HcHost) and destination["kind"] == "codex":
            if not admitted:
                return "pending", reason or "advisory held without delivery admission"
            return _notify_handoff_advisory(detected, name, destination, text, before_send=before_advisory_send)
        if expected_destination is None:
            return _delivery_state(detected.send_checked(name, text))
        # A name can move to another seat between the check above and the send.
        try:
            return _delivery_state(detected.send_checked(
                name, text, expected_member=expected_destination))
        except host.SendNotAttempted as exc:
            return "pending", f"notice not sent: {exc}"
    finally:
        if admitted:
            _release_delivery(name, holder)


def _notify_handoff_advisory(detected: host.HcHost, name: str, destination: host.Member,
                             text: str, *, before_send: Callable[[], bool] | None = None) -> tuple[str, str | None]:
    """Send the one-shot handoff advisory only through conditional idle transport.

    The advisory is allowed zero automatic transport attempts when the receiver
    is busy, its composer cannot be proven empty, or seat evidence is stale.
    Unlike an ordinary report receipt, there is no rendered-draft Enter repair:
    that key cannot be made race-safe for a nonessential notice.
    """
    initial = _host_member(detected, name)
    if (not host._same_bound_member(destination, initial)
            or initial.get("turn") != destination.get("turn")
            or initial.get("status") != destination.get("status")):
        return "pending", "receiver identity, status or turn changed before the advisory; held without transport"
    screen, staged = _read_composer(detected, name, "codex", require_complete=True)
    live = _host_member(detected, name)
    if (not host._same_bound_member(initial, live)
            or live["status"] != initial["status"] or live.get("turn") != initial.get("turn")):
        return "pending", "receiver changed while the advisory composer was checked; held without transport"
    if live["status"] not in {"idle", "done"}:
        return "pending", f"receiver {live['status']}; advisory held without transport"
    if not live.get("session_id"):
        return "pending", "receiver session is unknown; advisory held without transport"
    if type(live.get("turn")) is not int:
        return "pending", "receiver turn is unknown; advisory held without transport"
    if staged is None or getattr(screen, "complete", None) is not True:
        return "pending", "composer could not be read completely; advisory held without transport"
    if staged != "" and not (host._composer_empty(staged, "codex") and host._codex_placeholder_only(screen)):
        return "pending", "composer is occupied; advisory held without transport"
    if host._below_codex_status(screen):
        return "pending", "popup or footer content owns the composer; advisory held without transport"
    if before_send is not None and not before_send():
        return "pending", "advisory participants changed before transport"
    try:
        result = detected.send_checked(name, text, if_status=live["status"], expected_member=live)
    except host.SendNotAttempted as exc:
        return "pending", f"advisory not sent: {exc}"
    except Exception as exc:
        return "uncertain", f"advisory transport result is unknown: {exc}"
    after = _host_member(detected, name)
    if not host._same_bound_member(initial, after):
        return "uncertain", "receiver identity changed during advisory transport"
    state, reason = _delivery_state(result)
    if state == "pending":
        return "pending", f"advisory not sent: {reason or 'conditional status mismatch'}"
    if state == "delivered" and type(result["turn"]) is int:
        after_screen, after_staged = _read_composer(detected, name, "codex", require_complete=True)
        confirmed = _host_member(detected, name)
        if (host._same_bound_member(initial, confirmed)
                and _turn_advanced(confirmed, initial["turn"])
                and after_staged is not None and getattr(after_screen, "complete", None) is True
                and host._composer_empty(after_staged, "codex")
                and not host._below_codex_status(after_screen)):
            return "delivered", None
    if state == "delivered":
        return "uncertain", "advisory transport lacked observed receiver turn and empty composer evidence"
    return "uncertain", reason or "advisory transport was not confirmed"


def notify_advisory(target: str, text: str, *, detected: host.Host | None = None,
                    sender_member: host.Member | None = None,
                    expected_destination: host.Member | None = None,
                    before_send: Callable[[], bool] | None = None) -> tuple[str, str | None]:
    """Send a nonessential advisory through the explicit safe admission path.

    In this path ``pending`` is only produced before transport: admission was
    refused, the receiver was ineligible, or conditional sending was not
    attempted.  Preserve that trusted classification distinctly for durable
    callers instead of asking them to infer it from reason text.
    """
    detected = detected or host.detect()
    if detected is None:
        raise ValueError("hx advisory notice runs only in a team host")
    sender_member = sender_member or detected.own()
    if not sender_member:
        raise ValueError("hx advisory notice has no live sender identity")
    state, reason = _notify_as(detected, sender_member, target, text, safe_advisory=True,
                               expected_destination=expected_destination, before_advisory_send=before_send)
    if state == "pending":
        return "not-attempted", reason or "advisory not attempted"
    return state, reason


def cancel(message_id: str) -> int:
    return say_replay.cancel(message_id)


def retry_pending(*, record_id: str | None = None, list_only: bool = False, dry_run: bool = False,
                  force: bool = False) -> int:
    return say_replay.retry_pending(
        record_id=record_id, list_only=list_only, dry_run=dry_run, force=force,
        _deliver=_deliver)



def dry_run_outbox(
    outbox_root: Path | str | None = None,
    *,
    now: datetime.datetime | None = None,
    output=None,
) -> dict[str, int]:
    return say_replay.dry_run_outbox(outbox_root, now=now, output=output)


def _lead_report_expiry_reason(record: dict, *, now: datetime.datetime | None = None) -> str | None:
    return say_replay._lead_report_expiry_reason(record, now=now)


def _list_inbound_reports_for_lead(
    lead_member: host.Member,
    *,
    dry_run: bool = False,
    counts: dict[str, int] | None = None,
) -> int:
    return say_replay._list_inbound_reports_for_lead(
        lead_member, dry_run=dry_run, counts=counts)


def _drain_reports_for_lead(detected: host.Host, lead_member: host.Member) -> int:
    return say_replay._drain_reports_for_lead(detected, lead_member)


def _lead_inbound_reports(lead_member: host.Member) -> list[tuple[Path, dict]]:
    return say_replay._lead_inbound_reports(lead_member)


def _format_age(record: dict) -> str:
    return say_replay._format_age(record)


def _worker_targets(sender_member: host.Member, record_target: str, worker: str) -> bool:
    return say_replay._worker_targets(sender_member, record_target, worker)


def retry_pending_for(detected: host.Host, worker: str) -> dict[str, int]:
    return say_replay.retry_pending_for(detected, worker, _deliver=_deliver)


def _flush_queued_busy_for(detected: host.Host, sender_member: host.Member,
                           worker: str) -> None:
    return say_replay._flush_queued_busy_for(
        detected, sender_member, worker, _deliver=_deliver)


def _project_folder_preflight(message: str) -> None:
    """Refuse project-folder defects before any marker, outbox effect or delivery.

    The durable ``.preparing`` marker must still precede identity lookup for a
    valid brief (a sender can die there), so this receiver-independent check is
    deliberately even earlier.
    """
    try:
        pointers = briefs.dispatch_paths(message)
    except briefs.BriefError:
        return
    errors: list[str] = []
    for path in pointers:
        try:
            errors.extend(briefs.project_folder_errors(path, briefs._brief_text(path)))
        except briefs.BriefError:
            continue
    if errors:
        raise briefs.BriefError(" ".join(errors) + " Use --force only for a control message.")


@say_outbox.command_reads()
def say(target: str | None, message: str, *, force: bool = False,
        control: bool = False, task: str | None = None, ttl: float | None = None,
        supersedes: str | None = None, delivery_id: str | None = None, now: bool = False,
        cloud_repo: str | None = None, topic: str | None = None) -> int:
    if topic is not None and not topic.strip():
        raise ValueError("--topic must be nonempty")
    if os.environ.get("HX_OCRUN_SENDER"):
        raise ValueError("one-off workers report through their final message; hx say cannot use the caller identity")
    if not target:
        raise ValueError("hx say needs a teammate role or name, or --pending")
    if cloud_repo is not None and not cloud_brief.is_pointer(message):
        raise ValueError("cloud repository evidence requires a published cloud brief pointer")
    if delivery_id is not None and not re.fullmatch(r"[0-9a-f]{32}", delivery_id):
        raise ValueError("invalid durable delivery id")
    if ttl is not None and not (math.isfinite(ttl) and ttl > 0):
        raise ValueError("--ttl must be a positive, finite number of seconds")
    detected = host.detect()
    if detected is None:
        raise ValueError("hx say runs only in a team host (an agent named <team>-<role>)")
    if _is_brief_pointer_message(message):
        _project_folder_preflight(message)
    preparing = (say_outbox.prepare_brief(target, message)
                 if isinstance(detected, host.HcHost) and not delivery_id and _is_brief_pointer_message(message)
                 else None)
    identity_failure = None
    try:
        sender_member = detected.own()
    except host.IdentityError as exc:
        if not isinstance(detected, host.HcHost) or exc.claimed is None:
            raise
        sender_member = exc.claimed
        _, destination = resolve(sender_member, target)
        if not _is_lead(destination, _policy()):
            raise
        identity_failure = exc
    if not sender_member:
        raise ValueError("hx say runs only in a team host (an agent named <team>-<role>)")
    sender = sender_member["name"]
    policy = _policy()
    roster = None
    ram = None
    if policy.get("team_v1") and isinstance(detected, host.HcHost):
        roster = detected.team(sender_member["team"] + "-")
        if team_structure.v1_seats(policy, (member.get("role") for member in roster.values())):
            ram = seat_memory.record("say", sender_member["team"], list(roster.values()))
    name, destination = resolve(sender_member, target, roster)
    if now and (refusal := _steering_refusal(detected, sender_member, destination, policy,
                                           identity_failure is not None)):
        raise ValueError(refusal)
    text = with_header(sender, message)
    marker = None
    if identity_failure is not None:
        marker = (f"[unverified sender: claims {sender} {sender_member['address']}; "
                  "ancestry check failed]")
        print(f"Warning: {marker} {identity_failure}", file=sys.stderr)
        try:
            chain = host.process_chain()
        except Exception as exc:
            chain = []
            print(f"Warning: could not capture parent chain: {exc}", file=sys.stderr)
        try:
            entry = {
                "timestamp": _now(), "claimed_terminal": sender_member["address"],
                "pid": identity_failure.terminal_pid, "parent_chain": chain,
            }
            log = paths.hx_dir() / "identity-failures.jsonl"
            log.parent.mkdir(parents=True, exist_ok=True)
            with log.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(entry) + "\n")
        except (OSError, subprocess.SubprocessError) as exc:
            print(f"Warning: could not log identity failure: {exc}", file=sys.stderr)
        text = f"{marker} {text}"
    key = _sender_key(sender_member)
    lead_seat = _v1_codex_lead(detected, destination, policy, roster)
    _validate_report_owner(message, destination, policy, roster)
    if not (control or now or say_outbox._control_text(message)) and not _is_lead(destination, policy):
        _validate_brief_for_receiver(message, destination, policy, detected, roster=roster)
    lifetime = ttl
    if lifetime is None and not _is_lead(destination, policy):
        lifetime = _work_ttl_seconds(policy)
    expires_at = (
        (datetime.datetime.now(datetime.timezone.utc)
         + datetime.timedelta(seconds=lifetime)).isoformat()
        if lifetime is not None else None)
    path = None
    if delivery_id is not None:
        if identity_failure is not None or not _is_lead(destination, policy):
            raise ValueError("durable mail delivery requires a verified team sender and lead")
        # Muse serializes a journal's handoff under its poll lock.
        directory = _outbox_dir(key)
        team = key.partition("__")[0]
        matches = list(directory.parent.glob(f"{team}__*/{delivery_id}.json"))
        archive = directory.parent.with_name("outbox-archive")
        if archive.is_dir() and archive.resolve() == archive:
            matches.extend(p for p in archive.glob(f"{team}__*/{delivery_id}.json") if p.resolve() == p)
        if len(matches) > 1:
            raise ValueError("ambiguous durable delivery id")
        if matches:
            path = matches[0]
            saved = say_outbox.scanned_record(path)
            if not saved or saved.get("body") != message or saved.get("id") != delivery_id:
                raise ValueError("durable delivery does not match its outbox record")
            if _record_state(saved) == "delivered":
                return 0
            if (path.parent == directory and saved.get("sender") == sender and saved.get("target") == name
                    and say_proof.late(detected, path, saved)):
                return 0
            if _record_state(saved) != "pending" or path.parent != directory:
                return 1
    if path is None:
        path = _write_outbox(key, sender, name, message, text,
                             task_id=task, session_id=destination.get("session_id"),
                             expires_at=expires_at, supersedes=supersedes,
                             control=bool(control or now or say_outbox._control_text(message)),
                             forced=force, control_declared=control,
                             unverified_sender=marker,
                             message_id=delivery_id, now=now, topic=topic,
                             cloud_repo=cloud_repo, preparing=preparing)
    if supersedes:
        _cancel_superseded(_sender_key(sender_member), sender, name, supersedes, path.stem)
    if topic and marker is None and (replacement := _read_record(path)):
        for old_path, old, state in records_for(key):
            if state in RETRYABLE_STATES and old and _replaces_followup(old, replacement):
                _cancel_superseded(key, sender, name, old_path.stem, path.stem, automatic=replacement)
    if not now and not lead_seat and not _is_lead(destination, policy):
        _flush_queued_busy_for(detected, sender_member, name)
    outcome, reason, (where, word) = say_replay.deliver_with_wait(
        _deliver, detected, sender_member, target, message, path, destination=destination,
        force=force, control=control, roster=roster, ram=ram)
    if (outcome == "pending" and isinstance(detected, host.HcHost)
            and _queue_held_report(path, sender_member, destination, message, reason)):
        outcome = word = "queued-busy"
    say_replay.print_result(path.stem, where, word, outcome, reason)
    kept_for_lead = outcome == "accepted" and reason == KEPT_FOR_LEAD
    return 0 if outcome in ("delivered", "queued-busy") or kept_for_lead else 1
