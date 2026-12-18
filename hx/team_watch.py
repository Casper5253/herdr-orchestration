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
from typing import Any

from hx import context, devin, host, ledger, say, usage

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


def _cloud_pod_owner(policy: dict[str, Any], team: str, member: host.Member) -> str | None:
    if str(member.get("kind") or "") != devin.PROVIDER:
        return None
    role = str(member.get("role") or "")
    spec = (policy.get("team_v1") or {}).get(role)
    if not isinstance(spec, dict):
        return None
    parent = str(spec.get("parent") or "")
    if not parent or parent == role:
        return None
    return f"{team}-{parent}"


def _cloud_finished_notice(event: dict[str, Any]) -> str:
    turn = event.get("turn")
    suffix = f" turn {turn}" if isinstance(turn, int) else ""
    return f"[hx] {event['name']} finished{suffix} with status {event['to']}"


def _open_owned_tasks(controller: context.Controller, owners: set[str]) -> list[dict[str, Any]]:
    ledger_obj = getattr(controller, "ledger", None)
    if ledger_obj is None or not hasattr(ledger_obj, "list_tasks"):
        return []
    try:
        tasks = ledger_obj.list_tasks()
    except Exception:
        return []
    owned = []
    for task in tasks:
        owner = str(task.get("owner") or "")
        if owner in owners and task.get("status") in ledger.Ledger.OPEN_STATUSES:
            owned.append({
                "id": str(task.get("id") or ""),
                "owner": owner,
                "title": str(task.get("title") or ""),
                "status": str(task.get("status") or ""),
            })
    return sorted(owned, key=lambda task: (task["owner"], task["id"]))


def _all_idle_stuck(
    controller: context.Controller,
    members: dict[str, host.Member],
    *,
    own_name: str | None,
    lead: str,
) -> list[dict[str, Any]]:
    watched = {
        name: member for name, member in members.items()
        if name not in {own_name, lead}
    }
    if not watched or any(str(member.get("status") or "") not in usage.READY for member in watched.values()):
        return []
    return _open_owned_tasks(controller, set(watched))


def _held_lead_reports(
    members: dict[str, host.Member], team: str, lead: str, policy: dict[str, Any]
) -> list[dict[str, str]]:
    member = members.get(lead) or {
        "name": lead,
        "team": team,
        "role": str(policy.get("lead_role", "lead")),
    }
    try:
        reports = say._lead_inbound_reports(member)
    except Exception:
        return []
    held = []
    for path, record in reports:
        held.append({
            "id": str(record.get("id") or path.stem),
            "sender": str(record.get("sender") or ""),
        })
    return held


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
    team = prefix
    lead = usage.lead_name(getattr(controller, "policy", None) or {}, prefix + "-")

    seen: dict[str, dict[str, Any]] = {}
    retried: set[str] = set()
    delivery_retried: set[str] = set()
    notices: list[tuple[str, str, str]] = []
    all_idle_alerted: tuple[tuple[str, str], ...] | None = None
    held_report_alerted: tuple[str, ...] | None = None
    event_seen = False
    deadline = clock() + timeout if timeout else None
    while True:
        members = detected.team(prefix) or {}
        events: list[dict[str, Any]] = []
        pending: list[tuple[str, dict[str, Any]]] = []
        for name, member in members.items():
            if name == own_name or name == lead:
                continue
            status = str(member.get("status") or "unknown")
            if status not in SETTLED | BUSY:
                status = "unknown"
            if status == "unknown":
                continue
            delivery = None
            if status in usage.READY and name not in seen and name not in delivery_retried:
                delivery_retried.add(name)
                delivery = _deliver_pending(detected, name)
            previous = seen.get(name)
            seen[name] = {"status": status, "turn": _member_turn(member)}
            if previous is None:
                if (status in usage.READY and isinstance(delivery, dict)
                        and delivery.get("pending", 0) > 0):
                    decision = _decision(controller, name)
                    event = {
                        "type": "startup-pending",
                        "address": str(member.get("address") or ""),
                        "name": name,
                        "role": str(member.get("role") or ""),
                        "status": status,
                        "turn": seen[name]["turn"],
                        "at": dt.datetime.now(dt.timezone.utc).isoformat(),
                        "delivery": delivery,
                        "decision": decision,
                    }
                    events.append(event)
                    if decision.get("action") in COMPACT_ACTIONS:
                        retried.add(name)
                        pending.append((name, decision))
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
                if status in usage.READY:
                    owner = _cloud_pod_owner(getattr(controller, "policy", None) or {}, team, member)
                    if owner:
                        event["owner_wake"] = {"target": owner}
                if delivery is not None:
                    event["delivery"] = delivery
                if status in usage.READY and name not in retried:
                    retried.add(name)
                    decision = _decision(controller, name)
                    event["decision"] = decision
                    if decision.get("action") in COMPACT_ACTIONS:
                        pending.append((name, decision))
                    else:
                        event["delivery"] = _deliver_pending(detected, name)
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
        stuck_tasks = _all_idle_stuck(controller, members, own_name=own_name, lead=lead)
        if stuck_tasks:
            fingerprint = tuple((task["owner"], task["id"]) for task in stuck_tasks)
            if fingerprint != all_idle_alerted:
                all_idle_alerted = fingerprint
                wakes = []
                for owner in sorted({task["owner"] for task in stuck_tasks}):
                    owned = [task for task in stuck_tasks if task["owner"] == owner]
                    summary = ", ".join(task["id"] for task in owned)
                    wakes.append({
                        "target": owner,
                        "text": f"[hx] all teammates are idle but {owner} still owns open work: {summary}",
                    })
                events.append({
                    "type": "all-idle-stuck",
                    "name": "team",
                    "role": "team",
                    "tasks": stuck_tasks,
                    "wake_targets": wakes,
                    "at": dt.datetime.now(dt.timezone.utc).isoformat(),
                })
        else:
            all_idle_alerted = None
        held_reports = _held_lead_reports(
            members, team, lead, getattr(controller, "policy", None) or {})
        if held_reports:
            report_fingerprint = tuple(report["id"] for report in held_reports)
            if report_fingerprint != held_report_alerted:
                held_report_alerted = report_fingerprint
                events.append({
                    "type": "held-report",
                    "name": lead,
                    "role": str((getattr(controller, "policy", None) or {}).get("lead_role", "lead")),
                    "reports": held_reports,
                    "at": dt.datetime.now(dt.timezone.utc).isoformat(),
                })
        else:
            held_report_alerted = None
        if events:
            event_seen = True
            for event in events:
                emit(json.dumps(event))
                notice = event.get("notice")
                if notice:
                    notices.append((lead, event["name"], notice))
                owner_wake = event.get("owner_wake")
                if isinstance(owner_wake, dict) and owner_wake.get("target"):
                    notices.append((str(owner_wake["target"]), event["name"], _cloud_finished_notice(event)))
                for wake in event.get("wake_targets") or []:
                    if isinstance(wake, dict) and wake.get("target") and wake.get("text"):
                        notices.append((str(wake["target"]), event["name"], str(wake["text"])))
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
        for target, name, notice in notices[:]:
            try:
                outcome, reason = say.notify(target, notice)
            except Exception as exc:
                outcome, reason = "pending", str(exc)
            if outcome == "delivered":
                notices.remove((target, name, notice))
            else:
                emit(json.dumps({"type": "notice-pending", "name": name, "target": target,
                                 "outcome": outcome, "reason": reason}))
        if event_seen and not notices:
            return 0
        if deadline is not None and clock() >= deadline:
            return 1 if notices else 0
        sleep(interval)
