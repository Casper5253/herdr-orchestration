"""hx team stalls: one alert when a working teammate's screen freezes.

A worker is stalled when its status is `working` and its normalised screen
has not changed for `policy.stall_minutes` (default 30). The normalised
screen removes ANSI, spinner glyphs, and every run of digits, so a ticking
timer or token counter is not progress. Idle, done and blocked workers are
never stalled. The check is one shot: a scheduled task runs it every ten
minutes, and the alert goes to the lead once per stall. It reads the Herdr
app through `hc`, so it works from a scheduled task with no terminal
identity. Every run appends one status line to `stalls.log`; a failed alert
is logged with its reason.
"""

from __future__ import annotations

import copy
import datetime as dt
import hashlib
import json
import math
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Any

from hx import context, host, ledger, paths, say, say_intent, say_outbox, say_queue, usage

DEFAULT_STALL_MINUTES = 30
SCREEN_LINES = 240
STATE_VERSION = 1
INCIDENT_STATE_VERSION = 1
INCIDENT_ESCALATION_SECONDS = 15 * 60
INCIDENT_TERMINAL_OUTCOMES = frozenset({"delivered", "accepted", "uncertain", "sending"})
WATCH_INCIDENT_KINDS = frozenset({"finish", "blocked-command"})
WATCH_UNRESOLVED_STATUSES = frozenset({"idle", "done", "blocked", "error"})
LAST_LINE_CHARS = 160

SPINNER_GLYPHS = frozenset(
    "⠁⠂⠄⡀⢀⠠⠐⠈⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
    "⣾⣽⣻⢿⡿⣟⣯⣷"
    "◐◓◑◒◜◝◞◟"
    "✶✳✢✻✽"
    "⏳⌛"
)
_ANSI = re.compile(
    r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07]*(?:\x07|\x1b\\)|[@-_])"
)
_DIGITS = re.compile(r"[0-9]+")
# Devin animates two-cell Braille frames from the whole block (21 Nov freeze:
_BAR_GLYPHS = frozenset("⬝■□▪▫")


def _is_spinner(char: str) -> bool:
    return char in SPINNER_GLYPHS or char in _BAR_GLYPHS or "⠀" <= char <= "⣿"
_SPACES = re.compile(r"[ \t]+")


def normalise(screen: str) -> str:
    text = _ANSI.sub("", screen or "")
    text = "".join(char for char in text if not _is_spinner(char))
    text = _DIGITS.sub("#", text)
    lines = [_SPACES.sub(" ", line).rstrip() for line in text.splitlines()]
    while lines and not lines[-1]:
        lines.pop()
    return "\n".join(lines)


def digest(screen: str) -> str:
    return hashlib.sha256(normalise(screen).encode("utf-8")).hexdigest()


def last_line(screen: str) -> str:
    for line in reversed((screen or "").splitlines()):
        clean = _SPACES.sub(" ", _ANSI.sub("", line)).strip()
        if clean:
            return clean[:LAST_LINE_CHARS]
    return ""


def _threshold(policy: dict[str, Any]) -> float:
    value = policy.get("stall_minutes", DEFAULT_STALL_MINUTES)
    if isinstance(value, bool) or not isinstance(value, (int, float)) \
            or not math.isfinite(value) or value < 0:
        return float(DEFAULT_STALL_MINUTES)
    return float(value)


def _prefix(team: str | None, policy: dict[str, Any]) -> str:
    prefix = str(team if team is not None else usage.team_prefix(policy))
    return prefix if prefix.endswith("-") else prefix + "-"


def _live_prefix(detected: host.Host, team: str | None,
                 policy: dict[str, Any]) -> str:
    if team:
        return _prefix(team, policy)
    prefix = _prefix(None, policy)
    try:
        if detected.team(prefix):
            return prefix
    except Exception:
        return prefix
    try:
        members = detected.all_members()
    except Exception:
        return prefix
    lead_role = str(policy.get("lead_role", "lead"))
    teams = {
        str(member.get("team")) for member in members
        if member.get("role") == lead_role and member.get("team")
    }
    if len(teams) == 1:
        found = teams.pop()
        return found if found.endswith("-") else found + "-"
    return prefix


def _state_path() -> Path:
    return paths.hx_dir() / "team-stalls.json"


def _log_path() -> Path:
    return paths.hx_dir() / "stalls.log"


def _load_state(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"version": STATE_VERSION, "workers": {}}
    if not isinstance(data, dict):
        return {"version": STATE_VERSION, "workers": {}}
    workers = data.get("workers")
    urgent = data.get("urgent")
    messages = data.get("messages")
    return {"version": STATE_VERSION,
            "workers": workers if isinstance(workers, dict) else {},
            "urgent": urgent if isinstance(urgent, dict) else {},
            "messages": messages if isinstance(messages, dict) else {}}


def _save_state(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def _incident_state_path() -> Path:
    return paths.hx_dir() / "team-incidents.json"


def _incident_lock_path(path: Path) -> Path:
    return path.with_name(path.name + ".lock")


def _load_incident_state(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"version": INCIDENT_STATE_VERSION, "incidents": {}}
    except (OSError, ValueError) as exc:
        raise ValueError(f"team incident state is unreadable: {exc}") from exc
    if (not isinstance(data, dict) or data.get("version") != INCIDENT_STATE_VERSION
            or not isinstance(data.get("incidents"), dict)):
        raise ValueError("team incident state is malformed")
    return {"version": INCIDENT_STATE_VERSION,
            "incidents": copy.deepcopy(data["incidents"])}


def _save_incident_state(path: Path, state: dict[str, Any]) -> None:
    ledger._atomic_write_json(path, state)


def _mutate_incident_state(path: Path, mutate) -> Any:
    with ledger.LeaseLock(_incident_lock_path(path)):
        state = _load_incident_state(path)
        result = mutate(state)
        _save_incident_state(path, state)
        return result


def _incident_identity(kind: str, team: str, name: str, member: host.Member,
                       occurrence: str | None = None) -> dict[str, Any]:
    return {
        "kind": kind,
        "team": team,
        "worker": name,
        "address": str(member.get("address") or ""),
        "created_ms": member.get("created_ms"),
        "session_id": member.get("session_id"),
        "turn": member.get("turn"),
        "occurrence": occurrence,
    }


def _incident_key(identity: dict[str, Any]) -> str:
    canonical = json.dumps(identity, sort_keys=True, separators=(",", ":"), allow_nan=False)
    fingerprint = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:20]
    return f"{identity['kind']}:{identity['worker']}:{fingerprint}"


def _empty_notice() -> dict[str, Any]:
    return {"state": "unsent", "attempts": 0, "target": None,
            "target_identity": None, "reason": None,
            "started_at": None, "finished_at": None}


def open_incident(path: Path, *, kind: str, team: str, name: str,
                  member: host.Member, text: str, now: float,
                  occurrence: str | None = None, status: str | None = None,
                  evidence: str | None = None,
                  since: int | float | None = None) -> tuple[str, dict[str, Any], bool]:
    identity = _incident_identity(kind, team, name, member, occurrence)
    key = _incident_key(identity)

    def mutate(state: dict[str, Any]):
        incidents = state.setdefault("incidents", {})
        record = incidents.get(key)
        created = record is None
        if created:
            record = {
                "kind": kind,
                "team": team,
                "worker": name,
                "identity": copy.deepcopy(identity),
                "status": status,
                "evidence": evidence,
                "since": since,
                "text": text.replace("\n", " ").strip(),
                "opened_at": float(now),
                "last_seen_at": float(now),
                "resolved_at": None,
                "resolution": None,
                "notices": {
                    "director": _empty_notice(),
                    "chief": _empty_notice(),
                },
            }
            incidents[key] = record
        return key, copy.deepcopy(record), created

    return _mutate_incident_state(path, mutate)


def mark_incident_seen(path: Path, key: str, now: float) -> None:
    def mutate(state: dict[str, Any]) -> None:
        record = state["incidents"].get(key)
        if record is not None and record.get("resolved_at") is None:
            record["last_seen_at"] = float(now)
    _mutate_incident_state(path, mutate)


def resolve_incident(path: Path, key: str, now: float, reason: str) -> bool:
    def mutate(state: dict[str, Any]) -> bool:
        record = state["incidents"].get(key)
        if record is None or record.get("resolved_at") is not None:
            return False
        record["resolved_at"] = float(now)
        record["resolution"] = reason
        return True
    return _mutate_incident_state(path, mutate)


def _notice_target_identity(member: host.Member) -> dict[str, Any]:
    return {
        "name": member.get("name"),
        "team": member.get("team"),
        "role": member.get("role"),
        "kind": member.get("kind"),
        "address": member.get("address"),
        "created_ms": member.get("created_ms"),
        "session_id": member.get("session_id"),
        "turn": member.get("turn"),
        "pid": member.get("pid"),
    }


def claim_incident_notice(path: Path, key: str, notice_kind: str,
                          target: host.Member | None, now: float) -> dict[str, Any]:
    def mutate(state: dict[str, Any]) -> dict[str, Any]:
        record = state["incidents"].get(key)
        if record is None or record.get("resolved_at") is not None:
            return {"claim": False, "reason": "resolved", "changed": False}
        notice = record.setdefault("notices", {}).setdefault(notice_kind, _empty_notice())
        state_name = str(notice.get("state") or "unsent")
        if state_name in INCIDENT_TERMINAL_OUTCOMES:
            return {"claim": False, "reason": state_name, "changed": False,
                    "notice": copy.deepcopy(notice)}
        if target is None:
            changed = state_name != "pending" or notice.get("reason") != "recipient-unverified"
            notice.update({"state": "pending", "target": None,
                           "target_identity": None, "reason": "recipient-unverified",
                           "finished_at": float(now) if changed else notice.get("finished_at")})
            return {"claim": False, "reason": "recipient-unverified", "changed": changed,
                    "notice": copy.deepcopy(notice)}
        notice["attempts"] = int(notice.get("attempts") or 0) + 1
        notice.update({
            "state": "sending",
            "target": str(target["name"]),
            "target_identity": _notice_target_identity(target),
            "reason": None,
            "started_at": float(now),
            "finished_at": None,
        })
        return {"claim": True, "reason": None, "changed": True,
                "notice": copy.deepcopy(notice)}

    return _mutate_incident_state(path, mutate)


def finish_incident_notice(path: Path, key: str, notice_kind: str,
                           outcome: str, reason: str | None, now: float) -> bool:
    if outcome not in {"delivered", "pending", "accepted", "uncertain"}:
        outcome = "uncertain"

    def mutate(state: dict[str, Any]) -> bool:
        record = state["incidents"].get(key)
        if record is None:
            return False
        notice = record.get("notices", {}).get(notice_kind)
        if not isinstance(notice, dict) or notice.get("state") != "sending":
            return False
        notice["state"] = outcome
        notice["reason"] = reason
        notice["finished_at"] = float(now)
        return True

    return _mutate_incident_state(path, mutate)


def watch_director_role(policy: dict[str, Any]) -> str:
    coordinator = policy.get("coordinator")
    if isinstance(coordinator, dict) and coordinator.get("role"):
        return host._label(coordinator.get("role"))
    context_policy = policy.get("context")
    role = context_policy.get("lead_peer") if isinstance(context_policy, dict) else None
    return host._label(role)


def watch_chief_role(policy: dict[str, Any]) -> str:
    return host._label(policy.get("lead_role", "lead"))


def canonical_watch_recipient(members: dict[str, host.Member], team: str,
                              role: str) -> host.Member | None:
    role = host._label(role)
    if not role:
        return None
    expected = f"{team}-{role}"
    matches = [item for item in members.values()
               if isinstance(item, dict) and item.get("team") == team and item.get("role") == role]
    if len(matches) != 1:
        return None
    member = matches[0]
    if member.get("name") != expected or members.get(expected) is not member:
        return None
    if (member.get("name") != expected or member.get("team") != team
            or member.get("role") != role or not member.get("address")
            or not member.get("session_id")
            or type(member.get("created_ms")) is not int or member.get("created_ms") <= 0
            or type(member.get("pid")) is not int or member.get("pid") <= 0
            or member.get("kind") == "service"):
        return None
    return member


def incident_identity_matches(identity: dict[str, Any], member: host.Member | None) -> bool:
    if member is None:
        return False
    if str(member.get("address") or "") != str(identity.get("address") or ""):
        return False
    for key in ("created_ms", "session_id", "turn"):
        if member.get(key) != identity.get(key):
            return False
    return True


def send_member_notice(detected: host.Host, target: host.Member,
                       text: str) -> tuple[str, str | None]:
    try:
        result = detected.send_checked(str(target["name"]), text, expected_member=target)
    except host.SendNotAttempted as exc:
        return "pending", str(exc)
    except Exception as exc:
        return "uncertain", str(exc)
    if not isinstance(result, dict):
        return "uncertain", "malformed send result"
    if result.get("started") is False:
        return "pending", str(result.get("reason") or result.get("status") or "refused")
    return say._delivery_state(result)


def _escalation_text(record: dict[str, Any], now: float) -> str:
    opened = record.get("opened_at")
    elapsed = 0.0
    if isinstance(opened, (int, float)) and not isinstance(opened, bool):
        elapsed = max(0.0, (float(now) - float(opened)) / 60.0)
    text = (f"[hx] escalation: {record['worker']} {record['kind']} remains unresolved "
            f"after {elapsed:.0f}m. {record.get('text') or ''}")
    return _SPACES.sub(" ", text.replace("\n", " ")).strip()


def reconcile_incidents(path: Path, *, team: str, members: dict[str, host.Member],
                        policy: dict[str, Any], now: float,
                        kinds: frozenset[str], active, send, emit=None) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []

    def note(row: dict[str, Any]) -> None:
        rows.append(row)
        if emit is not None:
            emit(row)

    try:
        state = _load_incident_state(path)
    except (OSError, ValueError) as exc:
        note({"type": "incident-state-error", "reason": str(exc)})
        return rows

    for key, snapshot in sorted(state["incidents"].items()):
        if (not isinstance(snapshot, dict) or snapshot.get("team") != team
                or snapshot.get("kind") not in kinds or snapshot.get("resolved_at") is not None):
            continue
        condition, reason = active(snapshot)
        if condition == "resolved":
            try:
                resolved = resolve_incident(path, key, now, reason)
            except (OSError, ValueError, ledger.LockTimeout) as exc:
                note({"type": "incident-state-error", "incident": key, "reason": str(exc)})
                continue
            if resolved:
                note({"type": "incident-resolved", "incident": key,
                      "name": snapshot.get("worker"), "kind": snapshot.get("kind"),
                      "reason": reason,
                      "notices": copy.deepcopy(snapshot.get("notices") or {})})
            continue
        if condition != "active":
            continue
        try:
            mark_incident_seen(path, key, now)
        except (OSError, ValueError, ledger.LockTimeout) as exc:
            note({"type": "incident-state-error", "incident": key, "reason": str(exc)})
            continue
        opened_at = snapshot.get("opened_at")
        if not isinstance(opened_at, (int, float)) or isinstance(opened_at, bool):
            continue
        due_chief = float(now) - float(opened_at) >= INCIDENT_ESCALATION_SECONDS
        director_role = watch_director_role(policy)
        for notice_kind, role in (
                ("director", director_role),
                ("chief", watch_chief_role(policy))):
            if notice_kind == "chief" and not due_chief:
                continue
            if notice_kind == "chief" and role == director_role:
                target = None
            else:
                target = canonical_watch_recipient(members, team, role)
            try:
                claim = claim_incident_notice(path, key, notice_kind, target, now)
            except (OSError, ValueError, ledger.LockTimeout) as exc:
                note({"type": "incident-state-error", "incident": key, "reason": str(exc)})
                continue
            if claim.get("changed") and not claim.get("claim"):
                note({"type": "notice-pending", "incident": key,
                      "name": snapshot.get("worker"), "kind": snapshot.get("kind"),
                      "target_kind": notice_kind, "outcome": "pending",
                      "reason": claim.get("reason")})
            if not claim.get("claim") or target is None:
                continue
            text = str(snapshot.get("text") or "") if notice_kind == "director" else _escalation_text(snapshot, now)
            try:
                outcome, send_reason = send(target, text)
            except Exception as exc:
                outcome, send_reason = "uncertain", str(exc)
            if outcome not in {"delivered", "pending", "accepted", "uncertain"}:
                outcome, send_reason = "uncertain", send_reason or "delivery not confirmed"
            try:
                finish_incident_notice(path, key, notice_kind, outcome, send_reason, now)
            except (OSError, ValueError, ledger.LockTimeout) as exc:
                note({"type": "incident-state-error", "incident": key, "reason": str(exc)})
                continue
            event_type = ("incident-notice" if outcome == "delivered"
                          else "notice-pending" if outcome == "pending" else "notice-held")
            row = {"type": event_type, "incident": key,
                   "name": snapshot.get("worker"), "kind": snapshot.get("kind"),
                   "target_kind": notice_kind, "target": target["name"],
                   "outcome": outcome}
            if send_reason:
                row["reason"] = send_reason
            note(row)
    return rows


def _append_log(path: Path, entry: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, sort_keys=True) + "\n")


def _timestamp(clock: float) -> str:
    return dt.datetime.fromtimestamp(clock, dt.timezone.utc).isoformat()


def _run_record(started: float, status: str, team: str | None, dry_run: bool,
                rows: list[dict[str, Any]] | None = None,
                error: str | None = None) -> dict[str, Any]:
    record: dict[str, Any] = {
        "at": _timestamp(started), "event": "run", "status": status,
        "team": team, "dry_run": dry_run,
    }
    if rows is not None:
        named = [row for row in rows if "name" in row]
        record.update({
            "workers": len(named),
            "stalled": sum(1 for row in named if row.get("stalled")),
            "alerts": sum(1 for row in named
                          if row.get("alert") in ("sent", "would-alert")),
        })
    if error:
        record["error"] = error
    return record


def _alert_text(name: str, minutes: float, line: str) -> str:
    text = (f"[hx] stall: {name} has been working for {minutes:.0f}m "
            f"without a screen change. Last line: {line or '(none)'}")
    return _SPACES.sub(" ", text.replace("\n", " ")).strip()


URGENT_WAIT_SECONDS = 5 * 60


def _iso_epoch(value) -> float | None:
    parsed = context._timestamp(value)
    return parsed.timestamp() if parsed is not None else None


def _urgent_waiting_records(outbox_root: Path, clock: float) -> list[dict[str, Any]]:
    """Held urgent records whose sender-visible wait began at least five minutes ago."""
    rows = []
    try:
        paths_in = sorted(outbox_root.glob("*/*.json"))
    except OSError:
        return rows
    for path in paths_in:
        record = say_outbox._read_record(path)
        if not isinstance(record, dict) or record.get("now") is not True:
            continue
        if say_outbox._record_state(record) not in say_outbox.RETRYABLE_STATES:
            continue
        sender = record.get("sender")
        target = record.get("target")
        record_id = record.get("id")
        if (not isinstance(sender, str) or not sender or not isinstance(target, str) or not target
                or not isinstance(record_id, str) or record_id != path.stem
                or record.get("sender_key") != path.parent.name):
            continue
        waiting_raw = (record.get("waiting_since") or record.get("queued_at")
                       or say_outbox._history_first_held(record) or record.get("created_at"))
        waiting_at = _iso_epoch(waiting_raw)
        if waiting_at is None:
            continue
        waited = clock - waiting_at
        if waited >= URGENT_WAIT_SECONDS:
            rows.append({"id": record_id, "sender": sender, "target": target,
                         "waiting_at": waiting_at, "minutes": waited / 60.0,
                         "body": record.get("body"), "receipt": record.get("receipt"),
                         "note": record.get("note"), "text": record.get("text"),
                         "state": say_outbox._record_state(record)})
    return rows


def _valid_notice_record(path: Path, record: dict) -> bool:
    return bool(isinstance(record.get("sender"), str) and record.get("sender")
                and isinstance(record.get("target"), str) and record.get("target")
                and isinstance(record.get("id"), str) and record.get("id") == path.stem
                and record.get("sender_key") == path.parent.name)


def _iter_notice_records(outbox_root: Path):
    try:
        paths_in = sorted(outbox_root.glob("*/*.json"))
    except OSError:
        return
    for path in paths_in:
        record = say_outbox._read_record(path)
        if isinstance(record, dict) and _valid_notice_record(path, record):
            yield path, record


def _waiting_since(record: dict) -> float | None:
    return _iso_epoch(record.get("waiting_since") or record.get("queued_at")
                      or say_outbox._history_first_held(record) or record.get("created_at"))


def _receiver_proved_arrival(detected: host.Host, members: dict[str, host.Member], record: dict) -> bool:
    """Check the receiver's own evidence before telling a sender nothing arrived."""
    receiver = members.get(str(record.get("target") or ""))
    if receiver is None:
        return False
    try:
        from hx import say_proof, say_receipts
        observed = say_proof.observe(record, receiver)
        if observed in {"submitted", "queued"}:
            return True
        kind = str(receiver.get("kind") or "")
        if kind not in {"devin", "opencode"}:
            return False
        screen = str(detected.read(str(receiver["name"]), SCREEN_LINES))
        text = str(record.get("text") or "")
        return bool(text and (host._queue_holds(screen, kind, text)
                              or say_receipts._history_message_count(
                                  say_receipts._history_region(screen, kind), text) > 0))
    except Exception:
        return False


def _one_line(text: object, limit: int = 100) -> str:
    return _SPACES.sub(" ", str(text or "").replace("\n", " ")).strip()[:limit]


def _scan_waiting_messages(detected: host.Host, members: dict[str, host.Member], outbox_roots: list[Path],
                           message_state: dict[str, Any], clock: float, *, dry_run: bool,
                           persist_state=None) -> list[dict[str, Any]]:
    rows = []
    for root in outbox_roots:
        for path, record in _iter_notice_records(root):
            state = say_outbox._record_state(record)
            if state not in {"pending", "queued-busy", "uncertain", "accepted", "awaiting-input"}:
                continue
            scan_now = dt.datetime.fromtimestamp(clock, dt.timezone.utc)
            expiry_reason = (say_intent._record_expiry_reason(record, now=scan_now)
                             or say_intent._control_wait_expiry_reason(record, now=scan_now))
            if expiry_reason is not None and not _receiver_proved_arrival(detected, members, record):
                if not dry_run and say_outbox._claim(path) == "claimed":
                    try:
                        fresh = say_outbox._read_record(path)
                        if (fresh == record and say_outbox._record_state(fresh) == state):
                            say_outbox._write_state(
                                path, "expired", note=expiry_reason,
                                expiry_notice=say_outbox._expiry_notice(expiry_reason))
                    except OSError:
                        pass
                    finally:
                        say_outbox._release_claim(path)
                rows.append({"type": "expired", "id": record["id"], "sender": record["sender"],
                             "target": record["target"], "reason": expiry_reason,
                             "alert": "would-expire" if dry_run else "expired"})
                continue
            if record.get("now") is True and state in say_outbox.RETRYABLE_STATES:
                continue
            waiting_at = _waiting_since(record)
            if waiting_at is None or clock - waiting_at < URGENT_WAIT_SECONDS:
                continue
            key = str(record["id"])
            waited = (clock - waiting_at) / 60.0
            entry = message_state.get(key) if isinstance(message_state.get(key), dict) else {}
            row = {"type": "waiting-message", "id": key, "sender": record["sender"],
                   "target": record["target"], "minutes": round(waited, 1),
                   "alerted": bool(entry.get("alerted"))}
            if entry.get("alerted") or entry.get("outcome") == "sending":
                row["alert"] = "already"
            elif _receiver_proved_arrival(detected, members, record):
                row["alert"] = "not-needed"
                row["reason"] = "proven in the receiver's own evidence"
                if not dry_run:
                    message_state[key] = {"alerted": True, "alerted_at": clock,
                                          "sender": record["sender"], "target": record["target"],
                                          "outcome": "proven"}
                    row["alerted"] = True
            elif dry_run:
                row["alert"] = "would-alert"
            else:
                member = members.get(str(record["sender"]))
                if member is None or member.get("name") != record["sender"]:
                    row.update(alert="pending", send_reason="sender seat missing or ambiguous")
                else:
                    seen = " ".join(part for part in (
                        state,
                        str(record.get("receipt") or ""),
                        str(record.get("note") or "")) if part)
                    text = (f"[hx] message {key} to {record['target']} is still unproven after "
                            f"{int(waited)}m: {_one_line(record.get('body'), 90)}. Seen: {_one_line(seen, 90)}. "
                            "check the receiver's own history first; resend only after proof it did not arrive.")
                    message_state[key] = {"alerted": True, "alerted_at": clock,
                                          "sender": record["sender"], "target": record["target"],
                                          "outcome": "sending"}
                    if persist_state is not None:
                        persist_state()
                    outcome, reason = send_member_notice(detected, member, text)
                    row["alert"] = "sent" if outcome == "delivered" else outcome
                    if reason:
                        row["send_reason"] = reason
                    if outcome in {"delivered", "accepted", "uncertain"}:
                        message_state[key] = {"alerted": True, "alerted_at": clock,
                                              "sender": record["sender"], "target": record["target"],
                                              "outcome": outcome}
                        row["alerted"] = True
                    else:
                        message_state.pop(key, None)
                    if persist_state is not None:
                        persist_state()
            rows.append(row)
    return rows


def _expiry_notice_text(record: dict, notice: dict, *, sender_gone: bool) -> str:
    target = str(record.get("target") or "")
    role = target.rsplit("-", 1)[-1] if "-" in target else target
    body = _one_line(record.get("body") or record.get("text"), 90)
    reason = _one_line(notice.get("reason") or record.get("note") or "expired", 80)
    gone = f" sender {record.get('sender')} is gone, so this goes to the lead." if sender_gone else ""
    return (f"[hx] message {record.get('id')} to {target} was not delivered before expiry ({reason}): "
            f"{body}.{gone} send it again with `hx say {role}` if it is still needed.")


def _scan_expiry_notices(detected: host.Host, members: dict[str, host.Member], outbox_roots: list[Path],
                         clock: float, *, lead_name: str, dry_run: bool) -> list[dict[str, Any]]:
    rows = []
    for root in outbox_roots:
        for path, record in _iter_notice_records(root):
            if say_outbox._record_state(record) != "expired":
                continue
            notice = record.get("expiry_notice")
            if not isinstance(notice, dict):
                notice = {"state": "needed", "reason": record.get("note") or "expired"}
            key = str(record["id"])
            state_name = str(notice.get("state") or "needed")
            row = {"type": "expiry-notice", "id": key, "sender": record["sender"],
                   "target": record["target"], "alerted": state_name != "needed"}
            if state_name != "needed":
                row["alert"] = "already"
                rows.append(row)
                continue
            if dry_run:
                row["alert"] = "would-alert"
                rows.append(row)
                continue
            sender = members.get(str(record["sender"]))
            recipient = sender
            sender_gone = sender is None or sender.get("name") != record["sender"]
            if sender_gone:
                recipient = members.get(lead_name)
            if recipient is None:
                row.update(alert="pending", send_reason="sender and lead seats missing or ambiguous")
                rows.append(row)
                continue
            if say_outbox._claim(path) != "claimed":
                row.update(alert="pending", send_reason="notice state update in flight")
                rows.append(row)
                continue
            try:
                fresh = say_outbox._read_record(path)
                fresh_notice = (fresh or {}).get("expiry_notice") if isinstance(fresh, dict) else None
                if (fresh != record or (isinstance(fresh_notice, dict)
                        and fresh_notice.get("state") != "needed")):
                    row["alert"] = "already"
                    rows.append(row)
                    continue
                sending = dict(notice)
                sending.update({"state": "sending", "sending_at": clock})
                say_outbox._write_state(path, "expired", expiry_notice=sending)
                record = say_outbox._read_record(path) or record
                notice = record.get("expiry_notice") if isinstance(record.get("expiry_notice"), dict) else sending
            finally:
                say_outbox._release_claim(path)
            text = _expiry_notice_text(record, notice, sender_gone=sender_gone)
            outcome, reason = send_member_notice(detected, recipient, text)
            row["alert"] = "sent" if outcome == "delivered" else outcome
            row["notice_target"] = recipient["name"]
            if reason:
                row["send_reason"] = reason
            finished = dict(notice)
            if outcome in {"delivered", "accepted", "uncertain"}:
                finished.update({"state": "sent", "outcome": outcome, "sent_at": clock,
                                 "notice_target": recipient["name"]})
            else:
                finished.update({"state": "needed", "outcome": outcome,
                                 "last_attempt_at": clock})
            try:
                say_outbox._write_state(path, "expired", expiry_notice=finished)
                row["alerted"] = outcome in {"delivered", "accepted", "uncertain"}
            except OSError as exc:
                row["alert"] = "pending"
                row["send_reason"] = f"notice outcome could not be stored: {exc}"
            rows.append(row)
    return rows


def _scan_urgent_waits(detected: host.Host, members: dict[str, host.Member], outbox_roots: list[Path],
                       urgent_state: dict[str, Any], clock: float, *, dry_run: bool) -> list[dict[str, Any]]:
    rows = []
    waiting = [item for root in outbox_roots for item in _urgent_waiting_records(root, clock)]
    for item in waiting:
        key = item["id"]
        entry = urgent_state.get(key) if isinstance(urgent_state.get(key), dict) else {}
        row = {"type": "urgent-wait", "id": key, "sender": item["sender"],
               "target": item["target"], "minutes": round(item["minutes"], 1),
               "alerted": bool(entry.get("alerted"))}
        if entry.get("alerted"):
            row["alert"] = "already"
        elif _receiver_proved_arrival(detected, members, item):
            row["alert"] = "not-needed"
            row["reason"] = "proven in the receiver's own evidence"
            if not dry_run:
                urgent_state[key] = {"alerted": True, "alerted_at": clock,
                                     "sender": item["sender"], "target": item["target"],
                                     "outcome": "proven"}
                row["alerted"] = True
        elif dry_run:
            row["alert"] = "would-alert"
        else:
            member = members.get(item["sender"])
            if member is None or member.get("name") != item["sender"]:
                row.update(alert="pending", send_reason="sender seat missing or ambiguous")
            else:
                seen = " ".join(part for part in (
                    str(item.get("state") or ""), str(item.get("receipt") or ""),
                    str(item.get("note") or "")) if part)
                text = (f"[hx] urgent correction {key} to {item['target']} is still unproven after "
                        f"{int(item['minutes'])}m: {_one_line(item.get('body'), 90)}. Seen: {_one_line(seen, 90)}. "
                        "check the receiver's own history first; resend only after proof it did not arrive.")
                outcome, reason = send_member_notice(detected, member, text)
                row["alert"] = "sent" if outcome == "delivered" else outcome
                if reason:
                    row["send_reason"] = reason
                if outcome in {"delivered", "accepted", "uncertain"}:
                    urgent_state[key] = {"alerted": True, "alerted_at": clock,
                                         "sender": item["sender"], "target": item["target"],
                                         "outcome": outcome}
                    row["alerted"] = True
        rows.append(row)
    return rows


def check(
    detected: host.Host,
    *,
    team: str | None = None,
    policy: dict[str, Any] | None = None,
    now: float | None = None,
    state_path: Path | None = None,
    log_path: Path | None = None,
    incident_state_path: Path | None = None,
    outbox_root: Path | None = None,
    dry_run: bool = False,
) -> list[dict[str, Any]]:
    policy = usage.load_policy() if policy is None else policy
    prefix = _live_prefix(detected, team, policy)
    lead = usage.lead_name(policy, prefix)
    team_name = prefix.rstrip("-")
    threshold = _threshold(policy)
    clock = time.time() if now is None else float(now)
    state_file = Path(state_path) if state_path is not None else _state_path()
    log_file = Path(log_path) if log_path is not None else _log_path()
    incident_file = (Path(incident_state_path) if incident_state_path is not None
                     else _incident_state_path())
    previous_state = _load_state(state_file)
    previous = previous_state.get("workers") or {}
    urgent_state = dict(previous_state.get("urgent") or {})
    message_state = dict(previous_state.get("messages") or {})
    members = detected.team(prefix)
    workers: dict[str, Any] = {}
    rows: list[dict[str, Any]] = []
    digests: dict[str, str] = {}
    alerting: dict[str, tuple[dict[str, Any], dict[str, Any], float, str]] = {}

    for name, member in sorted(members.items()):
        if name == lead:
            continue
        status = str(member.get("status") or "unknown")
        note = "not working"
        try:
            screen = str(detected.read(name, SCREEN_LINES))
        except subprocess.TimeoutExpired:
            screen = None
            note = "read timed out"
            _append_log(log_file, {"at": _timestamp(clock),
                                   "event": "read_timeout", "worker": name})
        except Exception:
            screen = None
            note = "screen unreadable"
        last = last_line(screen or "")
        row: dict[str, Any] = {"name": name, "status": status, "last_line": last}
        if status != "working" or screen is None:
            row.update({"stalled": False, "minutes": 0.0, "alerted": False,
                        "note": note})
            rows.append(row)
            continue
        current = digest(screen)
        digests[name] = current
        entry = previous.get(name)
        session = member.get("session_id")
        created = member.get("created_ms")
        turn = member.get("turn")
        restarted = bool(entry) and (
            (entry.get("session_id") is not None and session is not None
             and entry.get("session_id") != session)
            or (entry.get("created_ms") is not None and created is not None
                and entry.get("created_ms") != created)
            or (entry.get("turn") is not None and turn is not None
                and entry.get("turn") != turn)
        )
        if entry is None or restarted or entry.get("hash") != current:
            entry = {"hash": current, "since": clock, "alerted": False,
                     "alerted_at": None, "status": status,
                     "session_id": session, "created_ms": created, "turn": turn}
            workers[name] = entry
            row.update({"stalled": False, "minutes": 0.0, "alerted": False,
                        "note": "restarted" if restarted else "new screen"})
            rows.append(row)
            continue
        entry.update({"status": status, "session_id": session,
                      "created_ms": created, "turn": turn})
        since = entry.get("since")
        minutes = 0.0
        if isinstance(since, (int, float)) and not isinstance(since, bool):
            minutes = max(0.0, (clock - float(since)) / 60.0)
        stalled = minutes >= threshold
        alert: str | None = None
        if stalled and not entry.get("alerted"):
            if dry_run:
                alert = "would-alert"
            else:
                try:
                    key, _incident, _created = open_incident(
                        incident_file, kind="stall", team=prefix.rstrip("-"),
                        name=name, member=member,
                        text=_alert_text(name, minutes, last), now=clock,
                        occurrence=f"{float(since)!r}:{current}", status=status,
                        evidence=current, since=float(since))
                    alerting[key] = (row, entry, minutes, last)
                    alert = "incident"
                except (OSError, ValueError, ledger.LockTimeout) as exc:
                    alert = "pending"
                    row["send_reason"] = str(exc)
        elif stalled:
            alert = "already"
        workers[name] = entry
        row.update({"stalled": stalled, "minutes": round(minutes, 1),
                    "alerted": bool(entry.get("alerted")), "alert": alert})
        rows.append(row)

    incident_rows: list[dict[str, Any]] = []
    if not dry_run:
        def incident_active(record: dict[str, Any]) -> tuple[str, str]:
            worker = str(record.get("worker") or "")
            member = members.get(worker)
            if member is None:
                return "resolved", "source-missing"
            identity = record.get("identity")
            if not isinstance(identity, dict) or not incident_identity_matches(identity, member):
                return "resolved", "source-changed"
            if record.get("kind") != "stall":
                source_status = str(member.get("status") or "")
                if source_status in WATCH_UNRESOLVED_STATUSES:
                    return "active", "active"
                if source_status == "unknown":
                    return "unknown", "source-unverified"
                return "resolved", "source-changed"
            if str(member.get("status") or "") != "working":
                return "resolved", "source-changed"
            if worker not in digests:
                return "unknown", "screen-unreadable"
            entry = workers.get(worker)
            if (entry is None or entry.get("since") != record.get("since")
                    or digests.get(worker) != record.get("evidence")):
                return "resolved", "source-changed"
            return "active", "active"

        incident_rows = reconcile_incidents(
            incident_file, team=team_name, members=members, policy=policy,
            now=clock, kinds=WATCH_INCIDENT_KINDS | {"stall"},
            active=incident_active,
            send=lambda target, text: send_member_notice(detected, target, text))

    outcomes = {row["incident"]: row for row in incident_rows
                if row.get("target_kind") == "director" and "incident" in row}
    try:
        incident_records = _load_incident_state(incident_file)["incidents"] if not dry_run else {}
    except (OSError, ValueError):
        incident_records = {}
    for key, (row, entry, minutes, last) in alerting.items():
        outcome_row = outcomes.get(key)
        if outcome_row:
            outcome = str(outcome_row.get("outcome") or "pending")
            reason = str(outcome_row.get("reason") or "no transport attempt")
        else:
            record = incident_records.get(key)
            notices = record.get("notices") if isinstance(record, dict) else {}
            notice = notices.get("director") if isinstance(notices, dict) else {}
            outcome = str(notice.get("state") or "pending") if isinstance(notice, dict) else "pending"
            reason = str(notice.get("reason") or "no transport attempt") if isinstance(notice, dict) else "no transport attempt"
            if outcome == "sending":
                outcome, reason = "uncertain", "transport interrupted before outcome"
            elif outcome not in {"delivered", "pending", "accepted", "uncertain"}:
                outcome, reason = "pending", "no transport attempt"
        if outcome == "delivered":
            entry["alerted"] = True
            entry["alerted_at"] = clock
            row.update({"alert": "sent", "alerted": True})
            row.pop("send_reason", None)
            _append_log(log_file, {
                "at": _timestamp(clock), "event": "alert",
                "worker": row["name"], "minutes": round(minutes, 1),
                "last_line": last,
            })
        else:
            if outcome in {"accepted", "uncertain"}:
                entry["alerted"] = True
                entry["alerted_at"] = clock
            row.update({"alert": outcome, "alerted": bool(entry.get("alerted")),
                        "send_reason": reason})
            _append_log(log_file, {
                "at": _timestamp(clock), "event": "send_failed",
                "worker": row["name"], "minutes": round(minutes, 1),
                "reason": reason, "last_line": last,
            })
    for incident_row in incident_rows:
        if incident_row.get("target_kind") == "chief":
            _append_log(log_file, {
                "at": _timestamp(clock), "event": "escalation",
                "worker": incident_row.get("name"),
                "outcome": incident_row.get("outcome"),
                "reason": incident_row.get("reason"),
            })
        elif incident_row.get("type") in {"incident-resolved", "incident-state-error"}:
            _append_log(log_file, {
                "at": _timestamp(clock), "event": str(incident_row.get("type")),
                "worker": incident_row.get("name"),
                "reason": incident_row.get("reason"),
            })

    roots = ([Path(outbox_root)] if outbox_root is not None
             else list(say_queue.roots(members)))
    def persist_notice_state():
        if not dry_run:
            _save_state(state_file, {"version": STATE_VERSION, "workers": workers, "urgent": urgent_state,
                                     "messages": message_state})

    rows.extend(_scan_urgent_waits(detected, members, roots, urgent_state, clock, dry_run=dry_run))
    rows.extend(_scan_waiting_messages(detected, members, roots, message_state, clock, dry_run=dry_run,
                                       persist_state=persist_notice_state))
    rows.extend(_scan_expiry_notices(detected, members, roots, clock, lead_name=lead, dry_run=dry_run))
    if not dry_run:
        persist_notice_state()
    if not rows:
        rows.append({"team": prefix, "workers": 0, "note": "no live workers"})
    return rows


def run(team: str | None = None, *, dry_run: bool = False,
        state_path: Path | None = None, log_path: Path | None = None,
        incident_state_path: Path | None = None) -> int:
    log_file = Path(log_path) if log_path is not None else _log_path()
    started = time.time()
    try:
        detected = host.HcHost()
        policy = usage.load_policy()
        rows = check(detected, team=team, policy=policy,
                     state_path=state_path, log_path=log_file,
                     incident_state_path=incident_state_path,
                     dry_run=dry_run)
        for row in rows:
            print(json.dumps(row))
        _append_log(log_file, _run_record(started, "ok", team, dry_run, rows))
        return 0
    except Exception as exc:
        _append_log(log_file, _run_record(
            started, "error", team, dry_run, error=str(exc)))
        print(json.dumps({"error": str(exc)}))
        return 1
