"""Exclusive ownership of the v1 OpenCode seat."""

import datetime as dt
import json
import os
import re
from pathlib import Path

from hx import host, ledger, team_structure, usage


def _location(team: str) -> Path:
    if not host.HC_LABEL.fullmatch(team):
        raise ValueError("invalid team label")
    return team_structure.state_dir() / f"fly-{team}.jsonl"


def _last_event(path: Path) -> dict | None:
    last = None
    try:
        with path.open(encoding="utf-8") as rows:
            for line in rows:
                last = json.loads(line)
    except FileNotFoundError:
        pass
    if last is not None:
        if not isinstance(last, dict) or last.get("action") not in {"claim", "release"}:
            raise ValueError("invalid flying-seat log")
        if last["action"] == "claim" and not all(isinstance(last.get(key), str) and last[key]
                                                for key in ("holder", "task", "terminal")):
            raise ValueError("invalid flying-seat claim")
    return last


def _status(path: Path, seat: dict) -> dict:
    last = _last_event(path)
    if last is None:
        return {"holder": seat.get("flying_holder"), "task": seat.get("flying_task"), "terminal": None}
    if last["action"] == "release":
        return {"holder": None, "task": None, "terminal": None}
    return {key: last[key] for key in ("holder", "task", "terminal")}


def status(team: str, seat: dict) -> dict:
    path = _location(team)
    with ledger.LeaseLock(path.with_suffix(".lock")):
        return _status(path, seat)


def is_holder(sender: dict, ownership: dict) -> bool:
    return ownership["holder"] == sender["name"] and ownership["terminal"] in (None, sender["address"])


def change(action: str, sender: dict, seat: dict, task: str | None, lead_role: str,
           *, holder: dict | None = None) -> dict:
    team = sender["team"]
    if holder is not None and (action != "claim" or sender["role"] != lead_role):
        raise ValueError("only the team lead can claim for a named holder")
    assignee = sender if holder is None else holder
    path = _location(team)
    with ledger.LeaseLock(path.with_suffix(".lock")):
        held = _status(path, seat)
        if action == "claim":
            if assignee["role"] not in {lead_role, "astra", "sol1", "sol2"}:
                raise ValueError("only the lead, Astra or a pod lead can hold the flying seat")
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
        event = {"at": dt.datetime.now(dt.timezone.utc).isoformat(), "action": action,
                 "by": sender["name"], "holder": assignee["name"] if action == "claim" else held["holder"],
                 "task": task if action == "claim" else held["task"], "terminal": assignee["address"]}
        with path.open("a", encoding="utf-8") as rows:
            rows.write(json.dumps(event, ensure_ascii=True) + "\n")
            rows.flush()
            os.fsync(rows.fileno())
        return _status(path, seat)


def command(action: str, task: str | None = None, *, for_seat: str | None = None) -> int:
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
    holder = None
    if for_seat is not None:
        if sender["role"] != lead_role:
            raise ValueError("only the team lead can claim for a named holder")
        prefix = team + "-"
        holder = roster.get(for_seat if for_seat.startswith(prefix) else prefix + for_seat)
        if holder is None:
            raise ValueError(f"{for_seat} is not a live seat on team {team}")
    held = (status(team, seat) if action == "status" else
            change(action, sender, seat, task, lead_role, holder=holder))
    if held["holder"]:
        print(f"Flying seat held by {held['holder']} for {held['task'] or 'an unspecified task'}")
    else:
        print("Flying seat available")
    return 0
