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

from hx import context, devin, host, say, usage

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


def _notice_source(member: host.Member, status: str) -> dict[str, Any]:
    return {
        "address": str(member.get("address") or ""),
        "created_ms": member.get("created_ms"),
        "session_id": member.get("session_id"),
        "status": status,
        "turn": _member_turn(member),
    }


def _notice_source_current(member: host.Member | None, source: dict[str, Any] | None) -> bool:
    if member is None or source is None:
        return False
    status = str(member.get("status") or "unknown")
    if status not in SETTLED | BUSY:
        status = "unknown"
    if status != source["status"]:
        return False
    if str(member.get("address") or "") != source["address"]:
        return False
    if _member_turn(member) != source["turn"]:
        return False
    for key in ("created_ms", "session_id"):
        if member.get(key) != source.get(key):
            return False
    return True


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
    lead = usage.lead_name(getattr(controller, "policy", None) or {}, prefix + "-")

    seen: dict[str, dict[str, Any]] = {}
    retried: set[str] = set()
    delivery_retried: set[str] = set()
    notices: list[dict[str, Any]] = []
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
                        event["_notice_source"] = _notice_source(member, status)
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
        if events:
            event_seen = True
            for event in events:
                source = event.pop("_notice_source", None)
                emit(json.dumps(event))
                notice = event.get("notice")
                if notice:
                    notices.append({"name": event["name"], "notice": notice,
                                    "source": source, "held": False})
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
        for item in notices[:]:
            if item["held"]:
                continue
            name, notice = item["name"], item["notice"]
            if not _notice_source_current(say._host_member(detected, name), item["source"]):
                item["held"] = True
                emit(json.dumps({"type": "notice-held", "name": name,
                                 "outcome": "stale-source",
                                 "reason": "source identity changed before retry"}))
                continue
            try:
                outcome, reason = say.notify(lead, notice)
            except Exception as exc:
                outcome, reason = "uncertain", str(exc)
            if outcome == "delivered":
                notices.remove(item)
            elif outcome == "pending":
                # ``say.notify`` uses pending only for a positive pre-send refusal.
                emit(json.dumps({"type": "notice-pending", "name": name,
                                 "outcome": outcome, "reason": reason}))
            else:
                item["held"] = True
                emit(json.dumps({"type": "notice-held", "name": name,
                                 "outcome": outcome, "reason": reason}))
        if event_seen and not any(not item["held"] for item in notices):
            return 1 if notices else 0
        if deadline is not None and clock() >= deadline:
            return 1 if notices else 0
        sleep(interval)
