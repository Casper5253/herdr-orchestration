"""Seat policy shared by v1 roster checks, delivery and the board."""

import json
import os
import re
import subprocess
import time
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from hx import cloud_worker, host

CLOUD_PANE_KEYS = ("enter", "esc", "ctrl+u", "ctrl+o", "q")
CLOUD_FOOTER_ATTEMPTS = 6
CLOUD_FOOTER_RETRY_SECONDS = 0.5
_CLOUD_FOOTER_LINE = re.compile(r"^Cloud\s+\N{MIDDLE DOT}\s*(.*)$")
_CLOUD_FOOTER_MODE = re.compile(r"^([A-Za-z][\w-]*)\b")
_CLOUD_RATING_TIP = "Press alt+↑/alt+↓ to rate a response (thumbs up/down)"
_CLOUD_TRACE_TIP = "Press Ctrl+O to view the full thinking trace"
_CLOUD_UPDATE_LINE = re.compile(r"^Update v\d+(?:\.\d+){2,} available!$")
_CLOUD_PAGER_LINE = re.compile(
    r"\s*\d+/\d+\s+\N{MIDDLE DOT}\s+\d+%\s+j/k scroll\s+"
    r"\N{MIDDLE DOT}\s+g/G top/bot\s+\N{MIDDLE DOT}\s+q exit\s*",
)
_CLOUD_FOOTER_RULE = re.compile(r"^\s*[─—―-]{10,}\s*$")
_CLOUD_FOOTER_WINDOW = 10
_CLOUD_FREE_BILLING = re.compile(
    r"Free(?:\s+\(powered by [A-Za-z0-9._-]+\))?",
    re.IGNORECASE,
)
_CLOUD_ROTATING_TIP = re.compile(
    r"(?:Alt\+Enter for multiline prompts|ctrl\+v to paste image in clipboard|"
    r"Press alt\+m to switch between available models|"
    r"Press alt\+↑/alt\+↓ to rate a response \(thumbs up/down\)|"
    r"Press Ctrl\+O to view the full thinking trace|"
    r"ctrl\+o details(?:\s+\N{MIDDLE DOT}\s+alt\+t thinking)?|alt\+t thinking)",
    re.IGNORECASE,
)


def _without_spaces(text: str) -> str:
    return re.sub(r"\s+", "", text)


_CLOUD_RATING_COMPACT = _without_spaces(_CLOUD_RATING_TIP)


def _rating_tip_span(rows: list[str], pos: int) -> int:
    for width in (1, 2):
        if pos + width <= len(rows):
            text = "".join(row.strip() for row in rows[pos:pos + width])
            if _without_spaces(text) == _CLOUD_RATING_COMPACT:
                return width
    return 0


def _possible_footer_tail_line(row: str) -> bool:
    stripped = row.strip()
    if not stripped or stripped == _CLOUD_TRACE_TIP or _CLOUD_UPDATE_LINE.fullmatch(stripped):
        return True
    compact = _without_spaces(stripped)
    return bool(compact) and (
        _CLOUD_RATING_COMPACT.startswith(compact) or _CLOUD_RATING_COMPACT.endswith(compact)
    )


def _valid_footer_tail(rows: list[str]) -> bool:
    pos = 0
    rating = False
    trace = False
    while pos < len(rows):
        row = rows[pos].strip()
        if not row:
            pos += 1
            continue
        if _CLOUD_UPDATE_LINE.fullmatch(row):
            pos += 1
            break
        span = _rating_tip_span(rows, pos)
        if span:
            if rating:
                return False
            rating = True
            pos += span
            continue
        if row == _CLOUD_TRACE_TIP:
            if trace:
                return False
            trace = True
            pos += 1
            continue
        return False
    while pos < len(rows):
        row = rows[pos].strip()
        if not row:
            pos += 1
            continue
        if row == _CLOUD_TRACE_TIP and not trace:
            trace = True
            pos += 1
            continue
        return False
    return True


def _has_footer_anchor(rows: list[str], pos: int) -> bool:
    previous = pos - 1
    while previous >= 0 and not rows[previous].strip():
        previous -= 1
    return previous < 0 or bool(_CLOUD_FOOTER_RULE.fullmatch(rows[previous].strip()))


def v1_seats(policy: dict[str, Any], roles: Iterable[str]) -> dict[str, dict]:
    seats = policy.get("team_v1") or {}
    if {"astra", "sol1", "sol2", "cloud1", "cloud2"}.intersection(roles):
        return seats
    return {}


def state_dir() -> Path:
    return Path(os.environ.get("HX_STATE_DIR", Path.home() / ".herdr-team" / "state"))


def cloud_footer_state(screen: str) -> str:
    rows = screen.rstrip().splitlines()
    end = len(rows)
    if end and _CLOUD_PAGER_LINE.fullmatch(rows[-1]):
        end -= 1
    for pos in range(end - 1, max(-1, end - _CLOUD_FOOTER_WINDOW), -1):
        row = rows[pos].strip()
        footer = _CLOUD_FOOTER_LINE.match(row)
        if footer is not None:
            if not _valid_footer_tail(rows[pos + 1:end]):
                return "unknown"
            body = footer.group(1).strip()
            mode = _CLOUD_FOOTER_MODE.match(body)
            latest = mode.group(1).casefold() if mode else "unknown"
            if latest == "free":
                billing = _CLOUD_FREE_BILLING.match(body)
                suffix = body[billing.end():].strip() if billing else None
                if (billing is None or (suffix and not _CLOUD_ROTATING_TIP.fullmatch(suffix))
                        or not _has_footer_anchor(rows, pos)):
                    latest = "unknown"
            if latest == "free":
                return "free"
            if latest == "unknown":
                return "unknown"
            return "nonfree"
        if not _possible_footer_tail_line(row):
            break
    return "absent"


def cloud_footer_problem(screen: str) -> str | None:
    state = cloud_footer_state(screen)
    if state == "free":
        return None
    if state == "absent":
        return "live pane does not yet show the Cloud Free footer"
    if state == "nonfree":
        return "live view does not show the Cloud Free footer; latest footer is not Free"
    return "live pane footer is unreadable; Cloud Free footer unproven"


def _cloud_pane_identity_problem(detail: dict[str, Any], member: host.Member) -> str | None:
    fresh = host.hc_member(detail)
    if fresh["kind"] != "devin" or host._foreground_kind(detail.get("foreground")) != "devin":
        return "cloud pane provider identity is missing or changed"
    if not fresh["address"] or fresh["address"] != member["address"]:
        return "cloud pane terminal identity is missing or changed"
    if (fresh["created_ms"] is None or member.get("created_ms") is None
            or fresh["created_ms"] != member.get("created_ms")):
        return "cloud pane terminal generation is missing or changed"
    fresh_session = fresh.get("session_id")
    member_session = member.get("session_id")
    if (fresh_session is not None or member_session is not None) and fresh_session != member_session:
        return "cloud pane session identity is missing or changed"
    if not fresh["team"] or not fresh["role"] or fresh["name"] != member["name"]:
        return "cloud pane member identity is missing or changed"
    return None


def cloud_pane_binding_problem(detected: host.Host, member: host.Member, spec: dict,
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
        identity = _cloud_pane_identity_problem(detail, member)
        if identity:
            return identity
        foreground = detail.get("foreground")
        foreground = foreground if isinstance(foreground, dict) else {}
        argv = foreground.get("argv")
        argv = argv if isinstance(argv, list) else []
        if detail.get("state") != "live" or "--cloud" not in argv or host.argv_option(
                argv, "-r", "--resume") != entry["session_id"]:
            return f"pane must resume Free slot {spec['slot']}"
        parent = roster.get(f"{member['team']}-{spec['parent']}", {})
        if not parent or detail.get("parent") != parent.get("address"):
            return f"pane must be a child of {spec['parent']}"
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        return f"could not verify live Free slot {spec['slot']}"
    return None


def cloud_pane_problem(detected: host.Host, member: host.Member, spec: dict,
                      roster: dict[str, host.Member]) -> str | None:
    problem = cloud_pane_binding_problem(detected, member, spec, roster)
    if problem:
        return problem
    try:
        screen = detected.read_address(member["address"], 12)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        return f"could not verify live Free slot {spec['slot']}"
    if not isinstance(screen, str):
        return "live pane footer is unreadable; Cloud Free footer unproven"
    return cloud_footer_problem(screen)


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

    def reservation_current() -> bool:
        if reservation is None:
            return True
        try:
            current = next((row for row in cloud_worker.load_registry(missing_ok=False)["slots"]
                            if row["slot"].casefold() == slot.casefold()), None)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
            return False
        if current is None:
            return False
        if current.get("status") == "attaching":
            return (current.get("reservation") == reservation
                    and current.get("holder_name") == member["name"]
                    and not current.get("holder_terminal"))
        return (current.get("status") == "attached"
                and current.get("attach_reservation") == reservation
                and current.get("holder_name") == member["name"]
                and current.get("holder_terminal") == member["address"])

    def validate_holder(address: str, expected: str | None) -> host.Member:
        if address != member["address"] or expected != member["name"]:
            raise cloud_worker.WorkerSlotRefusal("slot reservation belongs to another pane")
        for attempt in range(CLOUD_FOOTER_ATTEMPTS):
            if not reservation_current():
                raise cloud_worker.WorkerSlotRefusal(
                    "slot reservation changed before the Cloud Free footer was ready")
            problem = cloud_pane_binding_problem(detected, member, spec, roster)
            if problem:
                raise cloud_worker.WorkerSlotRefusal(problem)
            try:
                screen = detected.read_address(member["address"], 12)
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
                raise cloud_worker.WorkerSlotRefusal(
                    f"could not verify live Free slot {spec['slot']}") from exc
            if not isinstance(screen, str):
                raise cloud_worker.WorkerSlotRefusal(
                    "live pane footer is unreadable; Cloud Free footer unproven")
            state = cloud_footer_state(screen)
            if state == "free":
                if not reservation_current():
                    raise cloud_worker.WorkerSlotRefusal(
                        "slot reservation changed before the Cloud Free footer was ready")
                problem = cloud_pane_binding_problem(detected, member, spec, roster)
                if problem:
                    raise cloud_worker.WorkerSlotRefusal(problem)
                return member
            problem = cloud_footer_problem(screen)
            if state != "absent" or attempt + 1 == CLOUD_FOOTER_ATTEMPTS:
                raise cloud_worker.WorkerSlotRefusal(problem or "Cloud Free footer unproven")
            time.sleep(CLOUD_FOOTER_RETRY_SECONDS)
        raise AssertionError("bounded cloud footer retry ended without a result")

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
        if cloud_footer_state(screen) != "free":
            raise ValueError("live view does not show the Cloud Free footer")
        pager = bool(lines and _CLOUD_PAGER_LINE.fullmatch(lines[-1]))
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
