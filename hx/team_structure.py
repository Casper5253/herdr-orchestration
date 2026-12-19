"""Seat policy shared by v1 roster checks, delivery and the board."""

import json
import os
import re
import subprocess
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from hx import cloud_worker, host

CLOUD_PANE_KEYS = ("enter", "esc", "ctrl+u", "ctrl+o", "q")


def v1_seats(policy: dict[str, Any], roles: Iterable[str]) -> dict[str, dict]:
    seats = policy.get("team_v1") or {}
    if {"astra", "sol1", "sol2", "cloud1", "cloud2"}.intersection(roles):
        return seats
    return {}


def state_dir() -> Path:
    return Path(os.environ.get("HX_STATE_DIR", Path.home() / ".herdr-team" / "state"))


def cloud_pane_problem(detected: host.Host, member: host.Member, spec: dict,
                      roster: dict[str, host.Member]) -> str | None:
    if not isinstance(detected, host.HcHost):
        return "cloud pane requires the Herdr app"
    address = member["address"]
    try:
        entry = next((row for row in cloud_worker.load_registry()["slots"]
                      if row["slot"].casefold() == spec["slot"].casefold()), {})
        if not cloud_worker._is_free(entry) or entry.get("status") == "unavailable":
            return f"slot {spec['slot']} requires a provisioned Free session"
        detail = detected._detail(address)
        foreground = detail.get("foreground") or {}
        argv = foreground.get("argv") or []
        if detail.get("state") != "live" or "--cloud" not in argv or host.argv_option(
                argv, "-r", "--resume") != entry["session_id"]:
            return f"pane must resume Free slot {spec['slot']}"
        parent = roster.get(f"{member['team']}-{spec['parent']}", {})
        if not parent or detail.get("parent") != parent.get("address"):
            return f"pane must be a child of {spec['parent']}"
        screen = detected.read_address(address, 12)
        if not any(re.match(r"^Cloud\s+\N{MIDDLE DOT}\s+Free\b", line.strip()) for line in screen.splitlines()):
            return "live pane does not show the Cloud Free footer"
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        return f"could not verify live Free slot {spec['slot']}"
    return None


def _attachment_context(slot: str, role: str, own: host.Member, policy: dict) -> tuple[dict, dict]:
    spec = (policy.get("team_v1") or {}).get(role, {})
    if spec.get("slot", "").casefold() != slot.casefold():
        raise ValueError(f"{role} is not configured for slot {slot}")
    if own["role"] not in {policy.get("lead_role", "lead"), spec["parent"]}:
        raise ValueError(f"only the lead or {spec['parent']} can manage slot {slot}")
    entry = next((row for row in cloud_worker.load_registry(missing_ok=False)["slots"]
                  if row["slot"].casefold() == slot.casefold()), None)
    if entry is None:
        raise cloud_worker.WorkerSlotNotFound(f"cloud worker slot {slot} is not registered")
    return spec, entry


def _attachment_team() -> tuple[host.HcHost, host.Member, dict[str, host.Member], dict]:
    from hx import usage

    detected = host.detect()
    own = detected.own() if isinstance(detected, host.HcHost) else None
    if not own or not own.get("team"):
        raise ValueError("cloud pane attachment needs a verified Herdr app team terminal")
    return detected, own, detected.team(own["team"] + "-"), usage.load_policy()


def reserve_command(slot: str, role: str, as_json: bool = False) -> int:
    detected, own, roster, policy = _attachment_team()
    spec, entry = _attachment_context(slot, role, own, policy)
    if not cloud_worker.enabled(policy):
        raise ValueError("Devin cloud is disabled by policy")
    if roster.get(own["team"] + "-" + role):
        raise ValueError(f"{role} already has a live pane; attach it instead")
    if not roster.get(own["team"] + "-" + spec["parent"]):
        raise ValueError(f"{spec['parent']} must be live before reserving {slot}")
    finished = None
    if entry["status"] == "attached":
        try:
            previous = detected._detail(entry["holder_terminal"])
        except host.TerminalNotFound:
            finished = (entry["holder_terminal"], entry.get("attach_reservation"))
        else:
            if previous.get("state") == "finished" and previous.get("address") == entry["holder_terminal"]:
                finished = (entry["holder_terminal"], entry.get("attach_reservation"))
    reserved = cloud_worker.reserve_attachment(entry["slot"], own["team"] + "-" + role,
                                               finished_attachment=finished)
    payload = {"slot": reserved["slot"], "reservation": reserved["reservation"]}
    print(json.dumps(payload) if as_json else f"{slot} reserved ({payload['reservation']})")
    return 0


def attach_command(slot: str, terminal: str, reservation: str | None = None,
                   as_json: bool = False) -> int:
    detected, own, roster, policy = _attachment_team()
    member = next((member for member in roster.values() if member["address"] == terminal), None)
    if member is None or member.get("kind") != "devin":
        raise ValueError(f"{terminal} is not a live Devin pane on this team")
    spec, entry = _attachment_context(slot, member["role"], own, policy)
    if not cloud_worker.enabled(policy):
        raise ValueError("Devin cloud is disabled by policy")

    def validate_holder(address: str, expected: str | None) -> host.Member:
        if address != member["address"] or expected != member["name"]:
            raise cloud_worker.WorkerSlotRefusal("slot reservation belongs to another pane")
        problem = cloud_pane_problem(detected, member, spec, roster)
        if problem:
            raise cloud_worker.WorkerSlotRefusal(problem)
        return member

    slot = entry["slot"]
    if reservation is None and entry["status"] == "attaching":
        reservation = entry["reservation"]
    if reservation is None and entry["status"] == "available":
        validate_holder(terminal, member["name"])
        reservation = cloud_worker.reserve_attachment(slot, member["name"])["reservation"]
    if reservation:
        result = cloud_worker.finalize_attachment(slot, reservation, terminal, holder_validator=validate_holder)
    else:
        result = cloud_worker.migrate_legacy_attachment(slot, terminal, holder_validator=validate_holder)
    payload = cloud_worker.public_slot(result)
    print(json.dumps(payload) if as_json else f"{slot} attached to {terminal}")
    return 0


def cloud_keys_command(role: str, key: str) -> int:
    if key not in CLOUD_PANE_KEYS:
        raise ValueError(f"cloud pane key must be one of {', '.join(CLOUD_PANE_KEYS)}")
    detected, own, roster, policy = _attachment_team()
    slot = (policy.get("team_v1") or {}).get(role, {}).get("slot")
    if not slot:
        raise ValueError(f"{role} is not a v1 cloud pane")
    spec, entry = _attachment_context(slot, role, own, policy)
    if not cloud_worker.enabled(policy):
        raise ValueError("Devin cloud is disabled by policy")
    member = roster.get(f"{own['team']}-{role}")
    if (not member or member.get("kind") != "devin" or entry["status"] != "attached"
            or entry.get("holder_name") != member["name"] or entry.get("holder_terminal") != member["address"]):
        raise ValueError(f"{role} has no matching live attachment")
    if member.get("status") not in {"idle", "done", "working"}:
        raise ValueError(f"{role} is not ready for a pane key")
    if key != "esc" and member["status"] == "working":
        raise ValueError(f"{key} requires an idle cloud pane")
    problem = cloud_pane_problem(detected, member, spec, roster)
    if problem:
        raise ValueError(problem)
    if key in {"ctrl+o", "q"}:
        try:
            screen = detected.read_address(member["address"], 200)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            raise ValueError(f"could not verify {role} view mode") from exc
        lines = screen.rstrip().splitlines()
        latest_footer = next((line.strip() for line in reversed(lines[-3:])
                              if re.match(r"^Cloud\s+\N{MIDDLE DOT}\s+", line.strip())), "")
        if not re.match(r"^Cloud\s+\N{MIDDLE DOT}\s+Free\b", latest_footer):
            raise ValueError("live view does not show the Cloud Free footer")
        pager = bool(lines and re.fullmatch(
            r"\s*\d+/\d+\s+\N{MIDDLE DOT}\s+\d+%\s+j/k scroll\s+"
            r"\N{MIDDLE DOT}\s+g/G top/bot\s+\N{MIDDLE DOT}\s+q exit\s*",
            lines[-1],
        ))
        if key == "q" and not pager:
            raise ValueError("q requires an open pager")
        if key == "ctrl+o":
            draft = re.split(r"(?m)^\s*\N{MEDIUM RIGHT-POINTING ANGLE BRACKET ORNAMENT} ", screen)[-1]
            truncated = re.search(
                r"(?m)^\s*\[\.\.\. \d+ lines truncated \(ctrl\+o to expand\) \.\.\.\]\s*$",
                draft,
            )
            if pager or not truncated or draft == screen:
                raise ValueError("ctrl+o requires a truncated draft")
    if not detected.press(member, key):
        raise ValueError(f"{role} did not accept {key}")
    print(f"{role} received {key}")
    return 0
