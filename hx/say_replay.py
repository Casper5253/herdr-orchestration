from __future__ import annotations

import datetime
import json
import os
import re
import sys
import time
from pathlib import Path

from hx import context, host, notice_summary, paths, say_intent, say_outbox, say_proof, say_routing


class ProvablyUnsentReason(str):
    """A transport failure after which replaying the record cannot duplicate it."""


_IN_FLIGHT = ("delivery in flight", "older message delivery in flight")
_WAIT_SECONDS = 45
_POLL_SECONDS = 3


def deliver_with_wait(_deliver, detected, sender, target, body, path, *, force=False,
                      control=None, destination=None, roster=None, ram=None, retry=False,
                      ordered_retry=False):
    """Wait outside both claims. Each attempt rechecks the record under its original claim."""
    deadline = time.monotonic() + _WAIT_SECONDS
    if retry and isinstance(detected, host.HcHost):
        roster = detected.team(sender["team"] + "-")
        try:
            _, destination = say_routing.resolve(sender, target, roster)
        except ValueError:
            destination = None
    pinned = destination.copy() if destination and isinstance(detected, host.HcHost) else None
    result = _deliver(detected, sender, target, body, path, retry=retry, force=force,
                      control=control, roster=roster, ram=ram, allow_batch=not retry,
                      ordered_retry=ordered_retry)
    moved = 0
    while result[0] == "pending":
        if result[1] in _IN_FLIGHT:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(_POLL_SECONDS, remaining))
            if time.monotonic() >= deadline:
                break
        elif result[1] == host.RECEIVER_MOVED_ON and moved < 2 and time.monotonic() < deadline:
            moved += 1
        else:
            break
        result = _deliver(detected, sender, target, body, path, retry=True, force=force,
                          control=control, allow_batch=not retry and not moved, pinned=pinned, poll=True,
                          ordered_retry=ordered_retry)
    return result


def print_result(message_id, where, word, outcome, reason, *, show_retry=True):
    suffix = f" ({reason})" if reason and outcome != "delivered" else ""
    print(f"{message_id} -> {where}: {word}{suffix}")
    if show_retry and outcome == "pending" and (
            reason in _IN_FLIGHT or isinstance(reason, ProvablyUnsentReason)):
        print(f"hx say --pending {message_id}")


def _expire_record_under_claim(
    path: Path,
    *,
    team: str,
    policy: dict,
    status_lookup=None,
    shallow: bool = False,
) -> tuple[str, str | None]:
    """Expire one record only after re-reading it under the delivery claim."""
    claimed = say_outbox._claim(path)
    if claimed != "claimed":
        return claimed, None
    try:
        record = say_outbox._read_record(path)
        if record is None:
            return "unreadable", None
        state = say_outbox._record_state(record)
        if state in ("delivered", "swept", "failed", "cancelled", "expired"):
            return "terminal", None
        if shallow:
            action = "expire" if (say_intent._record_expiry_reason(record)
                                  or say_intent._control_wait_expiry_reason(record)) else "keep"
            reason = (say_intent._record_expiry_reason(record)
                      or say_intent._control_wait_expiry_reason(record))
        else:
            action, reason = say_intent._classify_sweep(
                path, record, state, team=team, policy=policy, status_lookup=status_lookup)
        if action != "expire":
            return "kept", None
        say_outbox._write_state(path, "expired", note=reason, expiry_notice=say_outbox._expiry_notice(reason))
        return "expired", reason
    finally:
        say_outbox._release_claim(path)


def cancel(message_id: str) -> int:
    """Withdraw one held worker record from this sender's outbox.

    The record is claimed before the state transition so a concurrent delivery
    either finishes first (and is refused as no longer held) or observes the
    terminal cancelled state before transport.
    """
    if not re.fullmatch(r"[0-9a-f]{32}", message_id):
        print(f"Invalid outbox id {message_id}", file=sys.stderr)
        return 1
    detected = host.detect()
    if detected is None:
        raise ValueError("hx say runs only in a team host (an agent named <team>-<role>)")
    sender_member = detected.own()
    if not sender_member:
        raise ValueError("hx say has no live sender identity; records were kept")
    key = say_outbox._sender_key(sender_member)
    paths_to_check = [say_outbox._outbox_dir(key) / f"{message_id}.json",
                      say_outbox._outbox_dir(key, legacy=True) / f"{message_id}.json"]
    path = next((candidate for candidate in paths_to_check if candidate.exists()), None)
    if path is None:
        if archived := say_outbox.archived_record(key, message_id):
            record = archived[1]
            state = say_outbox._record_state(record)
            print(f"{message_id} -> {record.get('target')}: {state} records cannot be cancelled", file=sys.stderr)
            return 1
        print(f"No outbox record {message_id} for {sender_member['name']}", file=sys.stderr)
        return 1
    record = say_outbox._read_record(path)
    if record is None:
        print(f"{message_id}: record is unreadable", file=sys.stderr)
        return 1
    target = str(record.get("target") or "")
    if record.get("sender") != sender_member["name"]:
        print(f"{message_id} -> {target}: record sender does not match {sender_member['name']}", file=sys.stderr)
        return 1
    record_key = record.get("sender_key")
    if ((record_key is not None and record_key != key)
            or (record_key is None and "-" in sender_member["role"])):
        print(f"{message_id} -> {target}: ambiguous legacy sender identity", file=sys.stderr)
        return 1
    policy = say_routing._policy()
    try:
        _, destination = say_routing.resolve(sender_member, target)
        lead_report = say_routing._is_lead(destination, policy)
    except ValueError:
        lead_role = str(policy.get("lead_role", "lead"))
        lead_report = target in (lead_role, f"{sender_member['team']}-{lead_role}")
    if lead_report:
        print(f"{message_id} -> {target}: lead reports cannot be cancelled", file=sys.stderr)
        return 1
    claimed = say_outbox._claim(path)
    if claimed == "busy":
        print(f"{message_id} -> {target}: delivery in flight", file=sys.stderr)
        return 1
    if claimed == "stale":
        print(f"{message_id} -> {target}: stale delivery claim", file=sys.stderr)
        return 1
    try:
        current = say_outbox._read_record(path)
        if current is None:
            print(f"{message_id}: record is unreadable", file=sys.stderr)
            return 1
        state = say_outbox._record_state(current)
        if state not in say_outbox.RETRYABLE_STATES:
            print(f"{message_id} -> {target}: {state} records cannot be cancelled", file=sys.stderr)
            return 1
        say_outbox._write_state(path, "cancelled", note="cancelled by sender")
    finally:
        say_outbox._release_claim(path)
    print(f"{message_id} -> {target}: cancelled")
    return 0


@say_outbox.command_reads()
def retry_pending(*, record_id: str | None = None, list_only: bool = False, dry_run: bool = False,
                  force: bool = False, _deliver) -> int:
    if force and (not record_id or list_only or dry_run):
        raise ValueError("--pending --force requires one exact pending ID and a send operation")
    if os.environ.get("HX_OCRUN_SENDER"):
        raise ValueError("one-off workers report through their final message; hx say cannot use the caller identity")
    detected = host.detect()
    if detected is None:
        raise ValueError("hx say runs only in a team host (an agent named <team>-<role>)")
    sender_member = detected.own()
    if not sender_member:
        raise ValueError("hx say has no live sender identity; pending records were kept")
    sender = sender_member["name"]
    if list_only and record_id is None:
        lead = say_routing._is_lead(sender_member, say_routing._policy())
        rows = notice_summary.read(sender_member["team"], time.time(), sender=None if lead else sender)
        for row in rows:
            print(json.dumps(row))
        if not rows:
            print("No outstanding messages in the last scan.")
        return int(any(row["status"] != "current" or
                       any(e["state"] == "uncertain" for e in row["entries"]) for row in rows))
    key = say_outbox._sender_key(sender_member)
    scan_cache: dict = {}
    scan_root = (paths.hx_dir() / "outbox").resolve()
    entries = say_outbox._cached_sender_entries(key, scan_cache, scan_root)
    records = say_outbox.records_for(key, _entries=entries)
    if record_id is not None:
        records = [(path, record, state) for path, record, state in records
                   if str((record or {}).get("id") or path.stem) == record_id]
        if not records and list_only:
            finished = [record for path, record in entries if path.stem == record_id and record
                        and record.get("id") == record_id and record.get("sender") == sender
                        and record.get("sender_key") == key
                        and say_outbox._record_state(record) in say_outbox.FINISHED_STATES]
            if len(finished) == 1:
                record = finished[0]
                print(f"{record_id} -> {record.get('target')}: {say_outbox._record_state(record)} "
                      f"({say_outbox._state_line(record)})")
                return 0
        if not records and (archived := say_outbox.archived_record(key, record_id)):
            path, record = archived
            print(f"{record_id} -> {record.get('target')}: {say_outbox._record_state(record)} (archived at {path})")
            return 0 if list_only or dry_run else 1
        if len(records) != 1:
            print(f"Expected one pending record {record_id} for {sender}, found {len(records)}.")
            return 1
    policy = say_routing._policy()
    is_lead = say_routing._is_lead(sender_member, policy)
    counts = {"expire": 0, "keep": 0, "resend": 0}
    status_lookup = say_intent._cached_status_lookup()
    unresolved = 0
    kept_uncertain: list[tuple[str, str, dict]] = []
    tried_queued = set()
    for path, record, state in records:
        if record is None or state == "corrupt":
            print(f"Unresolved {path.name}: corrupt record, kept for reconciliation")
            unresolved += 1
            continue
        message_id = str(record.get("id") or path.stem)
        target = str(record.get("target") or "")
        body = record.get("body", record.get("text"))
        if record.get("sender") != sender:
            print(f"Unresolved {message_id}: record sender does not match {sender}")
            unresolved += 1
            continue
        record_key = record.get("sender_key")
        if ((record_key is not None and record_key != key)
                or (record_key is None and "-" in sender_member["role"])):
            print(f"Unresolved {message_id}: ambiguous legacy sender identity")
            unresolved += 1
            continue
        if not isinstance(body, str) or not body or not target:
            print(f"Unresolved {message_id}: record has no sender-validated target and body")
            unresolved += 1
            continue
        lead_target = say_routing._record_targets_lead(
            record, team=str(sender_member.get("team") or ""), policy=policy)
        action, detail = say_intent._classify_sweep(
            path, record, state, lead_target=lead_target, policy=policy,
            status_lookup=status_lookup, scan_cache=scan_cache, scan_root=scan_root)
        if not list_only and say_proof.late(detected, path, record, dry_run=dry_run):
            print(f"{'Would confirm' if dry_run else 'Confirmed'} {message_id} -> {target}: submitted")
            continue
        if action == "expire" and dry_run:
            print(f"Would expire {message_id} -> {target}: {detail}")
            counts["expire"] += 1
            continue
        if action == "keep" and state in say_outbox.RETRYABLE_STATES and dry_run:
            print(f"Would keep {message_id} -> {target}: {detail}")
            counts["keep"] += 1
            continue
        if action == "keep" and state in say_outbox.RETRYABLE_STATES and list_only:
            print(f"Held {message_id} -> {target}: {say_outbox._state_line(record)}; {detail}")
            continue
        if state == "awaiting-input":
            if action == "expire" and not list_only:
                expired, expiry_reason = _expire_record_under_claim(
                    path, team=str(sender_member.get("team") or ""), policy=policy,
                    status_lookup=status_lookup)
                if expired == "expired":
                    print(f"Expired {message_id} -> {target}: {expiry_reason}")
                    continue
            print(f"Watching {message_id} -> {target}: {say_outbox._state_line(record)}; awaiting session input, do not retry")
            counts["keep"] += 1
            unresolved += 1
            continue
        if state in ("uncertain", "accepted"):
            if record.get("receipt") == "staged" and action != "expire":
                print(f"Staged {message_id} -> {target}: {say_outbox._state_line(record)}; last seen in composer, do not retry")
                counts["keep"] += 1
                unresolved += 1
                continue
            if record.get("receipt") == "queued" and action != "expire":
                print(f"Queued {message_id} -> {target}: {say_outbox._state_line(record)}; awaiting submission, do not retry")
                counts["keep"] += 1
                continue
            if dry_run:
                reason = ("uncertain delivery, reconcile before resend" if state == "uncertain"
                          else "accepted; the lead sweep reads it")
                print(f"Would keep {message_id} -> {target}: {reason}")
                counts["keep"] += 1
                continue
            if not list_only and (state == "accepted" or action == "expire"):
                expired, expiry_reason = _expire_record_under_claim(
                    path, team=str(sender_member.get("team") or ""), policy=policy,
                    status_lookup=status_lookup)
                if expired == "expired":
                    print(f"Expired {message_id} -> {target}: {expiry_reason}")
                    continue
            if state == "uncertain":
                kept_uncertain.append((message_id, target, record))
                unresolved += 1
            else:
                print(f"Kept {message_id} -> {target}: {say_outbox._state_line(record)}; the lead sweep reads it; not resending")
            continue
        pending_line = f"Pending {message_id} -> {target}: {say_outbox._state_line(record)}"
        if dry_run:
            print(f"Would resend {message_id} -> {target}: {say_outbox._state_line(record)}")
            counts["resend"] += 1
            continue
        if list_only:
            print(pending_line)
            continue
        if state == "queued-busy" and target in tried_queued:
            print(f"Held {message_id} -> {target}: older queued delivery")
            unresolved += 1
            continue
        if record_id is not None:
            outcome, reason, (where, word) = deliver_with_wait(
                _deliver, detected, sender_member, target, body, path, retry=True, force=force,
                ordered_retry=True)
        else:
            outcome, reason, (where, word) = _deliver(
                detected, sender_member, target, body, path, retry=True, force=force)
        if state == "queued-busy" and outcome not in ("expired", "cancelled"):
            tried_queued.add(target)
        if outcome == "expired":
            if reason is not None:
                print(f"Expired {message_id} -> {where}: {reason}")
            continue
        if state != "queued-busy":
            print(pending_line)
        print_result(message_id, where, word, outcome, reason, show_retry=record_id is not None)
        if outcome not in ("delivered", "cancelled"):
            unresolved += 1
    if kept_uncertain:
        if list_only:
            for message_id, target, record in kept_uncertain:
                print(f"Unresolved {message_id} -> {target}: {say_outbox._state_line(record)}; "
                      f"uncertain delivery, reconcile before resend")
        print(f"{len(kept_uncertain)} older uncertain records kept; "
              f"hx say --pending --list to show them")
    inbound = 0
    if is_lead and not list_only:
        if dry_run:
            inbound = _list_inbound_reports_for_lead(
                sender_member, dry_run=dry_run, counts=counts if dry_run else None)
        else:
            inbound = _drain_reports_for_lead(detected, sender_member)
    if not records and inbound == 0 and not dry_run:
        print(f"No pending messages for {sender}.")
    if dry_run:
        print(f"Dry run: expire {counts['expire']} keep {counts['keep']} resend {counts['resend']}")
    return 0 if unresolved == 0 else 1


@say_outbox.command_reads()
def dry_run_outbox(
    outbox_root: Path | str | None = None,
    *,
    now: datetime.datetime | None = None,
    output=None,
) -> dict[str, int]:
    """Classify every unresolved record in an outbox without changing anything."""
    base = Path(outbox_root) if outbox_root is not None else (paths.hx_dir() / "outbox")
    base = base.resolve()
    counts = {"expire": 0, "keep": 0, "resend": 0}
    policy = say_routing._policy()
    status_lookup = say_intent._cached_status_lookup()
    scan_cache: dict = {}
    stream = output if output is not None else sys.stdout
    current = now or datetime.datetime.now(datetime.timezone.utc)
    try:
        paths_list = sorted(base.glob("*/*.json"))
    except OSError:
        paths_list = []
    for path in paths_list:
        record = say_outbox.scanned_record(path)
        if record is None:
            counts["keep"] += 1
            continue
        state = say_outbox._record_state(record)
        if state in ("delivered", "swept", "failed", "cancelled", "expired"):
            continue
        body = record.get("body", record.get("text"))
        target = str(record.get("target") or "")
        sender = str(record.get("sender") or "")
        if not isinstance(body, str) or not body or not target or not sender:
            counts["keep"] += 1
            continue
        lead_target = say_routing._record_targets_lead(record, policy=policy)
        action, detail = say_intent._classify_sweep(
            path, record, state, lead_target=lead_target, policy=policy,
            now=current, status_lookup=status_lookup,
            scan_cache=scan_cache, scan_root=base)
        counts[action] += 1
        print(f"{action} {path.stem} -> {target}: {detail}", file=stream)
    print(f"Summary: expire {counts['expire']} keep {counts['keep']} resend {counts['resend']}", file=stream)
    return counts


def _lead_report_expiry_reason(record: dict, *, now: datetime.datetime | None = None) -> str | None:
    body = record.get("body", record.get("text"))
    if not isinstance(body, str) or not body.lstrip().lower().startswith("[team report"):
        return None
    created = context._timestamp(record.get("created_at"))
    if created is None:
        return None
    current = now or datetime.datetime.now(datetime.timezone.utc)
    if (current - created).total_seconds() > say_intent.LEAD_REPORT_MAX_AGE_S:
        return "lead report older than 2h"
    return None


def _list_inbound_reports_for_lead(
    lead_member: host.Member,
    *,
    dry_run: bool = False,
    counts: dict[str, int] | None = None,
) -> int:
    """Show accepted inbound reports without sweeping or printing their bodies."""
    reports = _lead_inbound_reports(lead_member)
    for path, record in reports:
        message_id = str(record.get("id") or path.stem)
        sender = str(record.get("sender") or "")
        reason = _lead_report_expiry_reason(record)
        if reason is not None:
            print(f"Inbound {message_id} from {sender}: accepted {_format_age(record)} ago; would expire: {reason}")
            if counts is not None:
                counts["expire"] += 1
        else:
            print(f"Inbound {message_id} from {sender}: accepted {_format_age(record)} ago")
            if counts is not None:
                counts["keep"] += 1
    return len(reports)


def _sweepable_report_state(record: dict) -> bool:
    state = say_outbox._record_state(record)
    if state == "accepted":
        return True
    return (state == "uncertain" and record.get("receipt") == "queued"
            and any(entry.get("state") == "accepted"
                    for entry in say_outbox._history_entries(record)))


def _drain_reports_for_lead(detected: host.Host, lead_member: host.Member) -> int:
    """Print each accepted inbound report once, then resolve it.

    A report whose transport may have accepted the text is held as ``accepted``
    under the sender's key. Only the lead's own --pending sweep reads it: the
    record is claimed, printed with a flush, and then marked ``swept``. An
    accepted report older than two hours is expired instead of being printed
    again. A stale sweep claim leaves an accepted fresh record printable.
    """
    delivered = 0
    for path, report in _lead_inbound_reports(lead_member):
        if say_proof.late(detected, path, report):
            continue
        claimed = "busy"
        for _ in range(2):
            claimed = say_outbox._claim(path)
            if claimed != "stale":
                break
        if claimed != "claimed":
            continue
        try:
            record = say_outbox._read_record(path)
            if record is None or not _sweepable_report_state(record):
                continue
            message_id = str(record.get("id") or path.stem)
            sender = str(record.get("sender") or "")
            expiry_reason = _lead_report_expiry_reason(record)
            if expiry_reason is not None:
                say_outbox._write_state(path, "expired", note=expiry_reason, expiry_notice=say_outbox._expiry_notice(expiry_reason))
                print(f"Expired {message_id} -> {lead_member['name']}: {expiry_reason}", flush=True)
                continue
            try:
                print(f"Pending report {message_id} from {sender}:", flush=True)
                print(str(record.get("body") or record.get("text")), flush=True)
                sys.stdout.flush()
            except (BrokenPipeError, OSError):
                continue
            say_outbox._write_state(path, "swept", note="printed to the lead",
                                    receipt="delivered", history_extra="acknowledged")
            delivered += 1
        finally:
            say_outbox._release_claim(path)
    return delivered


def _lead_inbound_reports(lead_member: host.Member) -> list[tuple[Path, dict]]:
    """List accepted reports addressed to this lead from its own team."""
    lead_name = str(lead_member["name"])
    lead_role = str(lead_member["role"])
    lead_team = str(lead_member["team"])
    base = (paths.hx_dir() / "outbox").resolve()
    try:
        directories = sorted(path for path in base.iterdir() if path.is_dir())
    except OSError:
        return []
    reports: list[tuple[Path, dict]] = []
    for directory in directories:
        name = directory.name
        if not (name.startswith(f"{lead_team}__") or name.startswith(f"{lead_team}-")):
            continue
        for path, record in sorted(say_outbox.directory_entries(directory)):
            if record is None or not _sweepable_report_state(record):
                continue
            sender = str(record.get("sender") or "")
            target = str(record.get("target") or "")
            if not sender or sender == lead_name or target not in (lead_name, lead_role):
                continue
            sender_key = record.get("sender_key")
            if (isinstance(sender_key, str) and sender_key
                    and sender_key.partition("__")[0] != lead_team):
                continue
            body = record.get("body", record.get("text"))
            if not isinstance(body, str) or not body.startswith("[team report"):
                continue
            reports.append((path, record))
    return reports


def _format_age(record: dict) -> str:
    at = context._timestamp(record.get("updated_at") or record.get("created_at"))
    if at is None:
        return "unknown age"
    seconds = max(0, int(
        (datetime.datetime.now(datetime.timezone.utc) - at).total_seconds()))
    days, seconds = divmod(seconds, 86400)
    hours, seconds = divmod(seconds, 3600)
    minutes = seconds // 60
    if days:
        return f"{days}d {hours}h"
    if hours:
        return f"{hours}h {minutes}m"
    if minutes:
        return f"{minutes}m"
    return f"{seconds}s"


def _worker_targets(sender_member: host.Member, record_target: str, worker: str) -> bool:
    try:
        resolved, _ = say_routing.resolve(sender_member, record_target)
    except ValueError:
        resolved = record_target
    return resolved == worker or record_target == worker


@say_outbox.command_reads()
def retry_pending_for(detected: host.Host, worker: str, *, _deliver) -> dict[str, int]:
    sender_member = detected.own()
    if not sender_member:
        raise ValueError("hx say has no live sender identity; pending records were kept")
    sender = sender_member["name"]
    key = say_outbox._sender_key(sender_member)
    counts = {"considered": 0, "delivered": 0, "cancelled": 0,
              "expired": 0, "pending": 0, "queued-busy": 0, "uncertain": 0,
              "failed": 0, "unresolved": 0}
    for path, record, state in say_outbox.records_for(key):
        if record is None or state == "corrupt":
            counts["unresolved"] += 1
            continue
        target = str(record.get("target") or "")
        if not _worker_targets(sender_member, target, worker):
            continue
        counts["considered"] += 1
        body = record.get("body", record.get("text"))
        if record.get("sender") != sender:
            counts["unresolved"] += 1
            continue
        record_key = record.get("sender_key")
        if ((record_key is not None and record_key != key)
                or (record_key is None and "-" in sender_member["role"])):
            counts["unresolved"] += 1
            continue
        if not isinstance(body, str) or not body or not target:
            counts["unresolved"] += 1
            continue
        if say_proof.late(detected, path, record):
            counts["delivered"] += 1
            continue
        if state in {"uncertain", "awaiting-input"}:
            counts["unresolved"] += 1
            continue
        outcome, _, _ = _deliver(detected, sender_member, target, body, path, retry=True)
        if outcome in counts:
            counts[outcome] += 1
        else:
            counts["unresolved"] += 1
        if outcome in {"pending", "queued-busy", "uncertain", "unresolved"}:
            break
    return counts


def _flush_queued_busy_for(detected: host.Host, sender_member: host.Member,
                           worker: str, *, _deliver) -> None:
    try:
        sender = sender_member["name"]
        for path, record, state in say_outbox.records_for(say_outbox._sender_key(sender_member)):
            if state != "queued-busy" or record is None:
                continue
            if record.get("sender") != sender:
                continue
            if not _worker_targets(sender_member, str(record.get("target") or ""), worker):
                continue
            body = record.get("body", record.get("text"))
            if not isinstance(body, str) or not body:
                continue
            _deliver(detected, sender_member, worker, body, path, retry=True)
    except Exception:
        return


def _missing_reason(record, roster):
    target = record["target"]
    live = roster.get(target)
    if live is None:
        return "seat no longer exists"
    if (record.get("session_id") and live.get("session_reason") == "v2 binding"
            and live.get("session_id") and live["session_id"] != record["session_id"]):
        return "original seat session no longer exists"
    return None


def _reconcile_one(detected, lead, roster, path, record, dry_run):
    if (not record or record.get("id") != path.stem or not re.fullmatch("[0-9a-f]{32}", path.stem)
            or not isinstance(record.get("target"), str) or not record["target"].startswith(lead["team"] + "-")
            or not host.HC_LABEL.fullmatch(record["target"][len(lead["team"]) + 1:])
            or not record.get("text") or record.get("unverified_sender")
            or (record.get("batch_id") and not record.get("proof"))):
        return "keep", "incomplete or ambiguous identity"
    if say_outbox._claim_path(path).exists():
        return "keep", "claim outstanding"
    # Proof needs the original live session, so a replaced seat never has any.
    # Decide that first: it saves reading a whole session log per old record.
    reason = _missing_reason(record, roster)
    if not reason and say_proof.late(detected, path, record, dry_run=dry_run, legacy=True):
        return "submitted", "exact user input in original session"
    if not reason:
        if record.get("receipt") == "queued":
            return "queued", "held by receiver, submission still open"
        return "keep", "submission not proven, check this ID"
    if dry_run:
        return "expire", reason
    if say_outbox._claim(path) != "claimed":
        return "keep", "claim outstanding"
    try:
        # Never expire on a failed lookup, or a stale snapshot of the roster.
        fresh = detected.team(lead["team"] + "-")
        if (not host._same_terminal(lead, fresh.get(lead["name"]))
                or _missing_reason(record, fresh) != reason or say_outbox._read_record(path) != record):
            return "keep", "roster or record changed"
        say_outbox._write_state(path, "expired", note=reason, expiry_notice=say_outbox._expiry_notice(reason))
        return "expire", reason
    finally:
        say_outbox._release_claim(path)


def _lead_roster(operation):
    detected = host.detect()
    if os.environ.get("HX_OCRUN_SENDER") or not isinstance(detected, host.HcHost):
        raise ValueError(f"{operation} requires the hc team lead")
    lead = detected.own()
    if not lead or not say_routing._is_lead(lead, say_routing._policy()):
        raise ValueError(f"{operation} requires the team lead")
    say_outbox._sender_key(lead)
    team = lead["team"]
    roster = detected.team(team + "-")
    if not host._same_terminal(lead, roster.get(lead["name"])):
        raise ValueError("lead identity missing from roster")
    return detected, lead, roster


def _team_records(team, state, *, index=None):
    """Include disappeared senders, but never trust a joined display name alone."""
    root = index.root if index else (paths.hx_dir() / "outbox").resolve()
    for directory in sorted([*root.glob(f"{team}__*"), *root.glob(f"{team}-*")]):
        prefix = team + ("__" if directory.name.startswith(team + "__") else "-")
        role = directory.name.removeprefix(prefix)
        if not host.HC_LABEL.fullmatch(role) or directory.resolve() != directory or not directory.is_dir():
            continue
        if index:
            entries = index.queued(directory)
        else:
            entries = ((p, say_outbox.scanned_record(p)) for p in sorted(directory.glob("*.json"))
                       if p.resolve() == p)
        for path, record in entries:
            if record and state is not None and say_outbox._record_state(record) != state:
                continue
            key = (record or {}).get("sender_key")
            valid = (record and record.get("sender") == f"{team}-{role}"
                     and (key == f"{team}__{role}" or (key is None and "-" not in role)))
            yield path, record, bool(valid)


def _invalid_queued_reason(path: Path, record: dict | None, valid: bool, team: str) -> str | None:
    if record is None:
        return "record is unreadable"
    if not valid:
        return "sender identity does not match the outbox directory"
    if record.get("id") != path.stem:
        return "record id does not match its filename"
    if not re.fullmatch("[0-9a-f]{32}", path.stem):
        return "outbox filename is not a durable hex id"
    target = record.get("target")
    if not isinstance(target, str) or not target.startswith(team + "-"):
        return "target is outside this team"
    if not host.HC_LABEL.fullmatch(target[len(team)+1:]):
        return "target role is not a valid hc label"
    if not isinstance(record.get("body"), str) or not record["body"]:
        return "record has no message body"
    if context._timestamp(record.get("created_at")) is None:
        return "record has no valid created_at"
    if record.get("unverified_sender"):
        return "sender identity is unverified"
    if record.get("batch_id") or record.get("batch_messages"):
        return "batch member is owned by its batch leader"
    return None


@say_outbox.command_reads()
def drain_queued(*, _deliver) -> int:
    """One watch tick. Only a terminal disposition can let a younger brief pass."""
    from hx import say_queue

    detected, lead, roster = _lead_roster("queue delivery")
    team = lead["team"]
    indexes = [say_queue.Index(root, team) for root in say_queue.roots(roster)]
    queue = []
    for index in indexes:
        for path, record, valid in _team_records(team, None, index=index):
            target = record.get("target") if record else None
            created = context._timestamp(record.get("created_at")) if record else None
            invalid_reason = _invalid_queued_reason(path, record, valid, team)
            if invalid_reason is not None:
                index.hold(path, None, invalid_reason)
                continue
            if say_outbox._record_state(record) == "awaiting-input":
                from hx import say_composer
                with paths.in_project(index.root.parent.parent):
                    say_composer.watch(detected, path, record, roster)
            else:
                queue.append((created, path, record, index))

    unexpired = []
    for created, path, record, index in queue:
        outcome, expiry_reason = "kept", None
        if (say_intent._record_expiry_reason(record)
                or say_intent._control_wait_expiry_reason(record)):
            with paths.in_project(index.root.parent.parent):
                outcome, expiry_reason = _expire_record_under_claim(
                    path, team=team, policy=say_routing._policy(),
                    status_lookup=say_intent._cached_status_lookup(), shallow=True)
        if outcome == "expired":
            print(f"Expired {path.stem} -> {record['target']}: {expiry_reason}")
            continue
        unexpired.append((created, path, record, index))
    queue = unexpired

    expired = say_queue.expire_gone(detected, lead, roster, queue)
    seen = set()
    for _, path, record, index in sorted(queue):
        target, sender = record["target"], record["sender"]
        if path in expired or target in seen:
            continue
        seen.add(target)
        member, receiver = roster.get(sender), roster.get(target)
        role_changed = bool(member) and member["role"] != sender[len(team)+1:]
        if (not member or (role_changed and not record.get("now"))
                or not receiver or member["team"] != team or receiver["team"] != team
                or receiver["status"] not in host.SETTLED
                or not host._same_bound_member(receiver, receiver) or say_queue.gone(record, roster)):
            continue
        with paths.in_project(index.root.parent.parent):
            if index.unchanged(path, record, detected, member, receiver):
                continue
            pinned = receiver.copy()
            sender_member = member.copy()
            for _ in range(3):
                state, reason, (_, word) = _deliver(
                    detected, sender_member, target, record["body"], path, retry=True,
                    roster=roster, allow_batch=False, carrier=lead, queued=record, pinned=pinned)
                if state != "pending" or reason != host.RECEIVER_MOVED_ON:
                    break
        if state in {"queued-busy", "pending"}:
            index.hold(path, pinned, reason or word)
            continue
        print(f"{path.stem} from {sender} -> {target}: {word}" + (f" ({reason})" if reason else ""))
        if state in {"expired", "cancelled"}:
            seen.remove(target)
    for index in indexes:
        index.archive()
        index.save()
    return 0


@say_outbox.command_reads()
def reconcile(*, dry_run: bool) -> int:
    """Lead-only inventory. No retry, lead sweep, key press or delivery."""
    detected, lead, roster = _lead_roster("receipt reconciliation")
    counts = dict(submitted=0, expire=0, queued=0, keep=0)
    labels = (dict(submitted="Would confirm", expire="Would expire", queued="Queued", keep="Would keep")
              if dry_run else dict(submitted="Confirmed", expire="Expired", queued="Queued", keep="Kept"))
    for path, record, valid in _team_records(lead["team"], "uncertain"):
        if not valid:
            action, reason = "keep", "corrupt or mismatched sender"
        else:
            action, reason = _reconcile_one(detected, lead, roster, path, record, dry_run)
        counts[action] += 1
        print(f"{labels[action]} {path.stem} -> {(record or {}).get('target')}: {reason}")
    print(("Dry run" if dry_run else "Reconciled") + " " +
          " ".join(f"{key} {count}" for key, count in counts.items()))
    return 0
