"""hx team watch: one wake when a live teammate finishes work.

`hc wait --children` only follows terminals this one parented; team workers the
lead did not start (parent=null, like a manually opened codex) can never wake it.
This observer instead rescans the label-canonical roster every cycle and emits
one JSON line per event when a member goes from working (or an unknown status)
to idle, done, blocked, error, or exits the roster entirely. A member first seen
idle only sets a baseline: startup idle is never finished work.

On a transition into a ready status the watcher runs the guarded decide for that
worker once. When the decision is compact, a registered task is compacted with
`hx compact`; when it is compact-needed, a watcher-owned checkpoint compacts the
same session without inventing a ledger task. The lead and busy workers are
never touched. A successful compaction delivers that worker's pending messages.
Every action prints as one JSON line.
"""

from __future__ import annotations

import datetime as dt
import json
import time
from pathlib import Path
from typing import Any

from hx import context, devin, host, notice_summary, say, team_stalls, usage

SETTLED = frozenset({"idle", "done", "blocked", "error"})
BUSY = frozenset({"working", "unknown"})
COMPACT_ACTIONS = frozenset({"compact", "compact-needed"})
# Devin shows a command it could not run with this mark on its own line.
BLOCKED_COMMAND_MARK = "✗"
BLOCKED_SCREEN_LINES = 8
SCREEN_READ_LINES = 40


def blocked_command(screen: str) -> str | None:
    lines = [line.strip() for line in (screen or "").splitlines() if line.strip()]
    for line in reversed(lines[-BLOCKED_SCREEN_LINES:]):
        if line.startswith(BLOCKED_COMMAND_MARK):
            command = line[len(BLOCKED_COMMAND_MARK):].strip()
            return command or None
    return None


def _blocked_notice(detected: host.Host, name: str, member: host.Member,
                    lead: str) -> str | None:
    if str(member.get("kind") or "") != devin.PROVIDER:
        return None
    if say.has_report_since_brief(name, lead):
        return None
    try:
        screen = detected.read(name, SCREEN_READ_LINES)
    except Exception:
        return None
    command = blocked_command(str(screen))
    if command is None:
        return None
    return f"[hx] {name} stopped on a blocked command: {command}"


def _member_turn(member: host.Member) -> int | None:
    turn = member.get("turn")
    return turn if isinstance(turn, int) and not isinstance(turn, bool) else None


def _member_generation(member: host.Member) -> tuple[str, Any, Any]:
    return (str(member.get("address") or ""),
            member.get("created_ms"), member.get("session_id"))


def _decision(controller: context.Controller, name: str) -> dict[str, Any]:
    try:
        result = controller.decide(name)
    except Exception as exc:
        return {"disposition": "refused", "reason": str(exc)}
    return {
        key: result.get(key)
        for key in ("disposition", "action", "reason", "task_id", "session_id")
        if result.get(key) is not None
    }


def _compact(controller: context.Controller, name: str,
             decision: dict[str, Any]) -> dict[str, Any]:
    try:
        if decision.get("action") == "compact":
            return controller.compact(name)
        if decision.get("action") == "compact-needed":
            return controller.compact_watch(name)
    except Exception as exc:
        return {"action": "error", "agent": name, "reason": str(exc)}
    return {"action": "keep", "agent": name, "reason": "no compaction action"}


def _outcome(result: dict[str, Any]) -> dict[str, Any]:
    return {
        key: result.get(key)
        for key in ("action", "reason", "task_id", "session_id", "telemetry",
                    "watch_checkpoint")
        if result.get(key) is not None
    }


def _deliver_pending(detected: host.Host, name: str) -> dict[str, Any]:
    try:
        return say.retry_pending_for(detected, name)
    except Exception as exc:
        return {"error": str(exc)}


def _finish_notice(name: str, status: str, turn: Any) -> str:
    suffix = f" after turn {turn}" if isinstance(turn, int) and not isinstance(turn, bool) else ""
    return f"[hx] finished: {name} is {status}{suffix}."


def _open_watch_incident(path: Path, *, team: str, name: str,
                         member: host.Member, status: str, notice: str | None,
                         now: float) -> tuple[str | None, str | None]:
    text = notice if notice is not None else _finish_notice(name, status, _member_turn(member))
    kind = "blocked-command" if notice is not None else "finish"
    try:
        key, _record, _created = team_stalls.open_incident(
            path, kind=kind, team=team, name=name, member=member,
            text=text, now=now, status=status)
        return key, None
    except Exception as exc:
        return None, str(exc)


def _watch_incident_active(detected: host.Host, roster: dict[str, host.Member]):
    def active(record: dict[str, Any]) -> tuple[str, str]:
        worker = str(record.get("worker") or "")
        try:
            member = detected.info(worker)
        except Exception:
            if roster.get(worker) is not None:
                return "unknown", "source-unverified"
            return "resolved", "source-missing"
        if member is None:
            if roster.get(worker) is not None:
                return "unknown", "source-unverified"
            return "resolved", "source-missing"
        identity = record.get("identity")
        if not isinstance(identity, dict) or not team_stalls.incident_identity_matches(identity, member):
            return "resolved", "source-changed"
        source_status = str(member.get("status") or "")
        if source_status in team_stalls.WATCH_UNRESOLVED_STATUSES:
            return "active", "active"
        if source_status == "unknown":
            return "unknown", "source-unverified"
        return "resolved", "source-changed"
    return active


def _notify_watch_target(detected: host.Host, target: host.Member,
                         text: str) -> tuple[str, str | None]:
    current = say._host_member(detected, str(target["name"]))
    if (not host._same_bound_member(target, current)
            or current.get("turn") != target.get("turn")
            or current.get("status") != target.get("status")):
        return "pending", "receiver changed before conditional send"
    try:
        outcome, reason = say.notify(str(target["name"]), text, expected_destination=target)
    except Exception as exc:
        return "uncertain", str(exc)
    if outcome not in {"delivered", "pending", "accepted", "uncertain"}:
        return "uncertain", reason or "delivery not confirmed"
    return outcome, reason


def _incident_retrying(path: Path, team: str, now: float) -> bool:
    try:
        state = team_stalls._load_incident_state(path)
    except Exception:
        return True
    for record in state["incidents"].values():
        if (not isinstance(record, dict) or record.get("team") != team
                or record.get("kind") not in team_stalls.WATCH_INCIDENT_KINDS
                or record.get("resolved_at") is not None):
            continue
        notices = record.get("notices") if isinstance(record.get("notices"), dict) else {}
        director = notices.get("director") if isinstance(notices.get("director"), dict) else {}
        if str(director.get("state") or "unsent") in {"unsent", "pending", "sending"}:
            return True
        opened = record.get("opened_at")
        chief = notices.get("chief") if isinstance(notices.get("chief"), dict) else {}
        chief_state = str(chief.get("state") or "unsent")
        if (isinstance(opened, (int, float)) and not isinstance(opened, bool)
                and now - float(opened) >= team_stalls.INCIDENT_ESCALATION_SECONDS
                and chief_state in {"unsent", "pending", "sending"}):
            return True
    return False


def watch(
    team: str | None = None,
    *,
    interval: float = 1.0,
    timeout: float | None = None,
    detected: host.Host | None = None,
    controller: context.Controller | None = None,
    emit=None,
    sleep=time.sleep,
    clock=time.monotonic,
    wall_clock=time.time,
    incident_state_path: Path | None = None,
) -> int:
    if emit is None:
        emit = lambda line: print(line, flush=True)
    detected = detected if detected is not None else context._detect()
    controller = controller or context.Controller()
    try:
        own = detected.own()
    except Exception:
        own = None
    if team is None:
        if not own:
            raise ValueError("hx team watch needs a team identity or --team")
        team = str(own["team"])
    own_name = str(own["name"]) if own else None
    prefix = team.rstrip("-")
    policy = getattr(controller, "policy", None) or {}
    lead = usage.lead_name(policy, prefix + "-")
    incident_file = (Path(incident_state_path) if incident_state_path is not None
                     else team_stalls._incident_state_path())

    seen: dict[str, dict[str, Any]] = {}
    retried: set[str] = set()
    delivery_retried: set[str] = set()
    transport_failed = False
    event_seen = False
    deadline = clock() + timeout if timeout else None

    def emit_incident(row: dict[str, Any]) -> None:
        nonlocal transport_failed
        if row.get("type") == "incident-resolved":
            notices = row.get("notices") if isinstance(row.get("notices"), dict) else {}
            director = notices.get("director") if isinstance(notices.get("director"), dict) else {}
            if str(director.get("state") or "unsent") in {"unsent", "pending", "sending"}:
                transport_failed = True
                emit(json.dumps({"type": "notice-held", "name": row.get("name"),
                                 "outcome": "stale-source",
                                 "reason": "source identity changed before retry"}))
            return
        if row.get("type") == "incident-notice" and row.get("target_kind") == "director":
            return
        if row.get("type") == "notice-held":
            transport_failed = True
        emit(json.dumps(row))

    def same_lead():
        current = detected.own() or {}
        return current.get("name") == lead and _member_generation(current) == _member_generation(own)

    next_inspection = 0.0
    while True:
        summaries = []
        if own_name == lead and same_lead():
            summaries = notice_summary.read(prefix, wall_clock(), wake=True)
            if any(row["signals"] for row in summaries):
                for row in summaries:
                    emit(json.dumps(row))
                return 1 if transport_failed else 0
        members = detected.team(prefix) or {}
        # A native slash command can leave the host turn and status unchanged.
        # Inspect holds independently of completion events and delivery retries.
        inspect = clock() >= next_inspection and hasattr(controller, "ledger")
        if inspect:
            next_inspection = clock() + 15
        events: list[dict[str, Any]] = []
        pending: list[tuple[str, dict[str, Any]]] = []
        deferred_deliveries: list[tuple[dict[str, Any], str]] = []
        for name, member in members.items():
            if name == own_name or name == lead:
                continue
            status = str(member.get("status") or "unknown")
            if status not in SETTLED | BUSY:
                status = "unknown"
            if status == "unknown":
                continue
            if inspect and status in usage.READY and own and own_name == lead:
                try:
                    if context.release_idle_hold(
                            member, controller.ledger, detected=detected,
                            verify_owner=same_lead):
                        emit(json.dumps({"type": "context-recovered", "name": name,
                                         "reason": "idle-empty", "disposition": "released"}))
                except Exception as exc:
                    emit(json.dumps({"type": "context-error", "name": name,
                                     "error": type(exc).__name__}))
            delivery = None
            generation = _member_generation(member)
            previous = seen.get(name)
            first_in_generation = (previous is None
                                   or previous.get("generation") != generation)
            delivery_key = (name, generation)
            if (status in usage.READY and first_in_generation
                    and delivery_key not in delivery_retried):
                delivery_retried.add(delivery_key)
                delivery = _deliver_pending(detected, name)
            seen[name] = {"status": status, "turn": _member_turn(member),
                          "generation": generation}
            if first_in_generation:
                continue
            # A turn advance is observed completed work only when the member
            advanced = (
                isinstance(previous["turn"], int) and isinstance(seen[name]["turn"], int)
                and not isinstance(seen[name]["turn"], bool)
                and seen[name]["turn"] > previous["turn"]
            )
            if status == previous["status"] and not advanced:
                continue
            if status in SETTLED and (advanced or previous["status"] == "working"):
                event = {
                    "address": str(member.get("address") or ""),
                    "name": name,
                    "role": str(member.get("role") or ""),
                    "from": previous["status"],
                    "to": status,
                    "turn": seen[name]["turn"],
                    "at": dt.datetime.now(dt.timezone.utc).isoformat(),
                }
                if status in usage.READY:
                    notice = _blocked_notice(detected, name, member, lead)
                    if notice:
                        event["notice"] = notice
                    incident_key, incident_error = _open_watch_incident(
                        incident_file, team=prefix, name=name, member=member,
                        status=status, notice=notice, now=wall_clock())
                    if incident_key is not None:
                        event["incident"] = incident_key
                    elif incident_error:
                        transport_failed = True
                        event["incident_error"] = incident_error
                if delivery is not None:
                    event["delivery"] = delivery
                recovery_key = (name, generation)
                if status in usage.READY and recovery_key not in retried:
                    retried.add(recovery_key)
                    decision = _decision(controller, name)
                    event["decision"] = decision
                    if decision.get("action") in COMPACT_ACTIONS:
                        pending.append((name, decision))
                    else:
                        deferred_deliveries.append((event, name))
                events.append(event)
        for name in list(seen):
            if name in members or name == own_name:
                continue
            events.append({
                "address": "",
                "name": name,
                "role": name.rsplit("-", 1)[-1],
                "from": seen[name]["status"],
                "to": "exit",
                "turn": None,
                "at": dt.datetime.now(dt.timezone.utc).isoformat(),
            })
            del seen[name]
        now_wall = wall_clock()
        recipient_members = dict(members)
        for role in {team_stalls.watch_director_role(policy),
                     team_stalls.watch_chief_role(policy)}:
            if not role:
                continue
            recipient_name = f"{prefix}-{role}"
            fresh = say._host_member(detected, recipient_name)
            if fresh is None:
                recipient_members.pop(recipient_name, None)
            else:
                recipient_members[recipient_name] = fresh
        try:
            team_stalls.reconcile_incidents(
                incident_file, team=prefix, members=recipient_members,
                policy=policy, now=now_wall,
                kinds=team_stalls.WATCH_INCIDENT_KINDS,
                active=_watch_incident_active(detected, members),
                send=lambda target, text: _notify_watch_target(detected, target, text),
                emit=emit_incident)
        except Exception as exc:
            transport_failed = True
            emit(json.dumps({"type": "incident-state-error", "reason": str(exc)}))
        for event, name in deferred_deliveries:
            event["delivery"] = _deliver_pending(detected, name)
        if events:
            event_seen = True
            for event in events:
                emit(json.dumps(event))
            for name, decision in pending:
                recovery = {
                    "type": "recovery",
                    "name": name,
                    "at": dt.datetime.now(dt.timezone.utc).isoformat(),
                }
                result = _compact(controller, name, decision)
                recovery.update(_outcome(result))
                if result.get("action") == "compacted":
                    recovery["delivery"] = _deliver_pending(detected, name)
                emit(json.dumps(recovery))
        retrying = _incident_retrying(incident_file, prefix, now_wall)
        timed_out = deadline is not None and clock() >= deadline
        if (event_seen and not retrying) or timed_out:
            for row in summaries:
                emit(json.dumps(row))
            return 1 if transport_failed or retrying else 0
        sleep(interval)
