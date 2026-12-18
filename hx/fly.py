"""Exclusive ownership of the v1 OpenCode seat."""

import datetime as dt
import json
import os
import re
from pathlib import Path
from uuid import uuid4

from hx import host, ledger, team_structure, usage

_ACTIONS = {"allocate", "claim", "release", "release-notify-claim", "release-notified", "release-notify-failed"}


def _location(team: str) -> Path:
    if not host.HC_LABEL.fullmatch(team):
        raise ValueError("invalid team label")
    return team_structure.state_dir() / f"fly-{team}.jsonl"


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
    return rows


def _ownership(events: list[dict], seat: dict) -> dict:
    lifecycle = next((event for event in reversed(events) if event["action"] in {"claim", "release"}), None)
    allocation = next((event["pod"] for event in reversed(events) if event["action"] == "allocate"), None)
    if lifecycle is None:
        return {"holder": seat.get("flying_holder"), "task": seat.get("flying_task"),
                "terminal": None, "allocation": allocation}
    if lifecycle["action"] == "release":
        return {"holder": None, "task": None, "terminal": None, "allocation": allocation}
    return {**{key: lifecycle[key] for key in ("holder", "task", "terminal")}, "allocation": allocation}


def _status(path: Path, seat: dict) -> dict:
    return _ownership(_events(path), seat)


def status(team: str, seat: dict) -> dict:
    path = _location(team)
    with ledger.LeaseLock(path.with_suffix(".lock")):
        return _status(path, seat)


def is_holder(sender: dict, ownership: dict) -> bool:
    return (ownership["holder"] == sender["name"] and ownership["terminal"] is not None
            and ownership["terminal"] == sender["address"])


def _append(path: Path, event: dict) -> None:
    with path.open("a", encoding="utf-8") as rows:
        rows.write(json.dumps(event, ensure_ascii=True) + "\n")
        rows.flush()
        os.fsync(rows.fileno())


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def allocate(sender: dict, seat: dict, pod: str, lead_role: str, *, notifier=None) -> dict:
    if sender["role"] not in {lead_role, "astra"}:
        raise ValueError("only the team lead (Opus or Astra) can allocate the flying seat")
    if pod not in {"pod1", "pod2"}:
        raise ValueError("fly allocation must be pod1 or pod2")
    path = _location(sender["team"])
    with ledger.LeaseLock(path.with_suffix(".lock")):
        held = _status(path, seat)
        if held["holder"] and held.get("allocation") != pod:
            raise ValueError(f"flying seat held by {held['holder']}; release it before reallocating")
        if held.get("allocation") != pod:
            if notifier is not None:
                target = f"sol{pod[-1]}"
                state, reason = notifier(target, f"ALLOCATE opencode {pod}")
                if state != "delivered":
                    raise ValueError(f"allocation notice to {target} was not delivered: {reason or state}")
            _append(path, {"at": _now(), "action": "allocate", "by": sender["name"], "pod": pod})
        held["allocation"] = pod
        return held


def change(action: str, sender: dict, seat: dict, task: str | None, lead_role: str,
           *, holder: dict | None = None) -> dict:
    team = sender["team"]
    if holder is not None:
        raise ValueError("the allocated Sol must claim the flying seat itself")
    assignee = sender
    path = _location(team)
    with ledger.LeaseLock(path.with_suffix(".lock")):
        held = _status(path, seat)
        if action == "claim":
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
            if held["holder"] and not is_holder(assignee, held):
                raise ValueError(f"flying seat held by {held['holder']} for {held['task'] or 'an unspecified task'}")
            if held["terminal"] and held["task"] == task:
                return held
            if held["holder"] and held["task"] and held["task"] != task:
                raise ValueError(f"release the flying seat from {held['task']} before claiming it for {task}")
        elif action == "release":
            if not held["holder"]:
                return held
            if not is_holder(sender, held) and sender["role"] != lead_role:
                raise ValueError(f"only {held['holder']} or the team lead can release it")
        else:
            raise ValueError("expected claim or release")
        event = {"at": _now(), "action": action,
                 "by": sender["name"], "holder": assignee["name"] if action == "claim" else held["holder"],
                 "task": task if action == "claim" else held["task"], "terminal": assignee["address"]}
        _append(path, event)
        return _status(path, seat)


def _release_notice_state(events: list[dict]) -> str:
    release_index = next((index for index in range(len(events) - 1, -1, -1)
                          if events[index]["action"] == "release"), None)
    if release_index is None:
        return "none"
    notices = [event for event in events[release_index + 1:]
               if event["action"] in {"release-notify-claim", "release-notified", "release-notify-failed"}]
    if not notices:
        return "needed"
    latest = notices[-1]["action"]
    if latest == "release-notified":
        return "done"
    if latest == "release-notify-failed":
        return "retry"
    return "uncertain"


def _notice_claim(path: Path, sender: dict, task: str) -> str:
    nonce = uuid4().hex
    with ledger.LeaseLock(path.with_suffix(".lock")):
        state = _release_notice_state(_events(path))
        if state == "done":
            return ""
        if state == "uncertain":
            raise ValueError("flying-seat release notice is uncertain; reconcile before retrying")
        _append(path, {"at": _now(), "action": "release-notify-claim", "by": sender["name"],
                       "task": task, "nonce": nonce})
    return nonce


def release_with_notice(sender: dict, seat: dict, outcome: str, lead_role: str, *, notifier) -> dict:
    path = _location(sender["team"])
    result = change("release", sender, seat, None, lead_role)
    events = _events(path)
    release = next((event for event in reversed(events) if event["action"] == "release"), None)
    if (release is None or release.get("holder") != sender["name"]
            or release.get("terminal") != sender["address"]):
        return result
    task = release.get("task") or "unknown-task"
    clean_outcome = " ".join(str(outcome or "completed").split()) or "completed"
    text = f"RELEASED opencode {task} {clean_outcome}"
    nonce = _notice_claim(path, sender, task)
    if not nonce:
        return result
    try:
        state, reason = notifier("astra", text)
    except BaseException:
        with ledger.LeaseLock(path.with_suffix(".lock")):
            _append(path, {"at": _now(), "action": "release-notify-failed", "task": task,
                           "nonce": nonce, "reason": "notifier raised"})
        raise
    action = "release-notified" if state == "delivered" else "release-notify-failed"
    with ledger.LeaseLock(path.with_suffix(".lock")):
        _append(path, {"at": _now(), "action": action, "task": task,
                       "nonce": nonce, "reason": reason or state})
    if state != "delivered":
        raise ValueError(f"release notice to Astra was not delivered: {reason or state}")
    return result


def command(action: str, task: str | None = None, *, for_seat: str | None = None,
            outcome: str | None = None) -> int:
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
        held = allocate(sender, seat, task, lead_role, notifier=_notify_release)
    elif action == "release":
        held = release_with_notice(sender, seat, outcome or "completed", lead_role,
                                   notifier=_notify_release)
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
