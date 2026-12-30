from __future__ import annotations

import re
import sys
from pathlib import Path

from hx import briefs, cloud_brief, context, coordinator, devin, host, team_structure, usage

def resolve(sender: host.Member, target: str, members: dict[str, host.Member] | None = None) -> tuple[str, host.Member]:
    """Teammate name and Member for a role or full name, unless it is not on the sender's team.

    Authorization comes from the sender's authoritative team label, never from
    reparsing the joined display name: role `foo-bar` in team `dev` must not
    resolve to team `dev-foo`. Old coordinator input resolves to the same live
    dev-sol-orch identity only during the durable one-week compatibility window.
    """
    team = str(sender["team"])
    if not host.HC_LABEL.fullmatch(team):
        raise ValueError("sender has no valid team label")
    canonical_target, notice = coordinator.resolve_target(team, target, policy=_policy())
    if notice:
        print(f"Note: {notice}", file=sys.stderr)
    target = canonical_target
    prefix = team + "-"
    name = target if target.startswith(prefix) else prefix + target
    if members is None:
        members = usage.team_agents(prefix)
    member = members.get(name)
    if member is None:
        live = ", ".join(sorted(members)) or "none"
        raise ValueError(f"{target} is not a live agent on team {team}; live teammates: {live}")
    return name, member


def _record_targets_lead(record: dict, *, team: str = "", policy: dict | None = None) -> bool:
    target = str(record.get("target") or "")
    if not target:
        return False
    lead_role = str((policy or _policy()).get("lead_role", "lead"))
    if not team:
        sender_key = str(record.get("sender_key") or "")
        if "__" in sender_key:
            team = sender_key.partition("__")[0]
        else:
            sender = str(record.get("sender") or "")
            team = sender.rsplit("-", 1)[0] if "-" in sender else ""
    return target in (lead_role, f"{team}-{lead_role}") if team else target == lead_role


def _is_brief_pointer_message(body: str) -> bool:
    if not isinstance(body, str):
        return False
    return cloud_brief.is_pointer(body) or (briefs.has_dispatch_pointer(body)
                                         and not body.lstrip().lower().startswith("[team report"))


def _policy() -> dict:
    try:
        return usage.load_policy()
    except (OSError, ValueError, TypeError):
        return {}


def _is_lead(destination: host.Member, policy: dict) -> bool:
    return str(destination.get("role") or "") == str(policy.get("lead_role", "lead"))


def _configured_receiver_model(destination: host.Member, policy: dict) -> str | None:
    direct = destination.get("model") or destination.get("launch_model")
    if isinstance(direct, str) and direct.strip():
        return direct.strip()
    role = str(destination.get("role") or "")
    if str(destination.get("kind") or "") == "opencode" and role == "opencode":
        value = policy.get("persistent_opencode_model")
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _codex_footer_model(screen: str) -> str | None:
    for line in reversed(screen.splitlines()):
        if not host._CODEX_STATUS_LINE.search(line):
            continue
        match = re.search(r"\b(gpt-[a-z0-9][a-z0-9.-]*)\b", line, re.IGNORECASE)
        if match:
            return match.group(1)
    return None


def _observed_receiver_model(detected: host.Host, destination: host.Member, policy: dict) -> str | None:
    configured = _configured_receiver_model(destination, policy)
    if configured:
        return configured
    kind = str(destination.get("kind") or "")
    name = str(destination.get("name") or "")
    if kind == "codex":
        sid = destination.get("session_id")
        if sid:
            try:
                applied = context._codex_applied_model(str(sid))
            except Exception:
                applied = None
            model = applied.get("model") if isinstance(applied, dict) else None
            if isinstance(model, str) and model.strip():
                return model.strip()
        try:
            screen = detected.read(name, lines=0)
        except Exception:
            return None
        return _codex_footer_model(str(screen))
    if kind == devin.PROVIDER:
        try:
            return devin.pane_model(name, reader=detected.read)
        except Exception:
            return None
    return None




def _expected_report_owner(destination: host.Member, policy: dict,
                           roster: dict[str, host.Member] | None = None) -> str | None:
    if not roster or not team_structure.v1_seats(policy, (member.get("role") for member in roster.values())):
        return None
    role = str(destination.get("role") or "")
    specs = policy.get("team_v1") or {}
    parent = str((specs.get(role) or {}).get("parent") or "")
    if parent:
        return parent
    if role == "astra-deep":
        return coordinator.coordinator_role(policy)
    return None


def _report_owner_text_error(text: str, label: str | Path, destination: host.Member,
                             expected: str) -> str | None:
    accepted = {expected, f"{destination.get('team')}-{expected}"}
    owners = [line.owner for line in briefs.scan_report_lines(text)]
    owners.extend(briefs.scan_report_heading_owners(text))
    distinct = sorted(set(owners))
    if len(distinct) > 1:
        return (f"Brief {label} has conflicting Report owners {', '.join(distinct)}; "
                f"expected only Report: hx say {expected}.")
    if not owners:
        return (f"Brief {label} names no Report owner for receiver {destination.get('role')}. "
                f"To fix it, add `Report: hx say {expected}`.")
    actual = owners[0]
    if actual not in accepted:
        return (f"Brief {label} Report owner mismatch: expected Report: hx say {expected}, "
                f"actual Report: hx say {actual}. To fix it, change the Report line to "
                f"`Report: hx say {expected}` or send the brief to the worker owned by {actual}.")
    return None


def _report_owner_error(message: str, destination: host.Member, policy: dict,
                        roster: dict[str, host.Member] | None = None) -> str | None:
    expected = _expected_report_owner(destination, policy, roster)
    if not expected:
        return None
    try:
        pointers = briefs.dispatch_paths(message)
    except briefs.BriefError:
        return None
    for path in pointers:
        try:
            text = briefs._brief_text(path)
        except briefs.BriefError:
            continue
        error = _report_owner_text_error(text, path, destination, expected)
        if error:
            return error
    return None

def _validate_report_owner(message: str, destination: host.Member, policy: dict,
                           roster: dict[str, host.Member] | None = None) -> None:
    error = _report_owner_error(message, destination, policy, roster)
    if error:
        raise briefs.BriefError(error)


def _validate_brief_for_receiver(
    message: str,
    destination: host.Member,
    policy: dict,
    detected: host.Host,
    *,
    emit_notes: bool = True,
    roster: dict[str, host.Member] | None = None,
) -> None:
    role = str(destination.get("role") or "")
    receiver = {
        "name": str(destination.get("name") or ""),
        "role": role,
        "kind": str(destination.get("kind") or ""),
        "model": destination.get("model"),
        "cwd": destination.get("cwd"),
        "local_builder": role in team_structure.builder_seats(policy),
    }
    notes: list[str] = []
    _validate_report_owner(message, destination, policy, roster)
    briefs.validate_message(
        message,
        receiver=receiver,
        model_lookup=lambda: _observed_receiver_model(detected, destination, policy),
        notes_out=notes,
    )
    if emit_notes:
        for note in notes:
            print(f"Warning: {note}", file=sys.stderr)


_TEAM_HEADER = re.compile(r"^\[team( report)? from ([A-Za-z0-9_-]+)\]\s*(.*)$", re.DOTALL)
_ROUTE_PURPOSES = {
    "MERGE": "merge", "PUSH": "merge", "GOLIVE": "merge", "ACTIVATE": "merge",
    "BLOCKED": "blocked", "REPORT": "report", "RELEASE": "release",
    "RELEASED": "release", "RAM": "ram", "DEFECT": "defect",
}


def _purpose(message: str, sender: host.Member | None = None) -> str:
    stripped = str(message or "").strip()
    header = _TEAM_HEADER.match(stripped)
    if header:
        if sender is not None and header.group(2) != sender.get("name"):
            return "spoofed"
        if header.group(1):
            return "report"
        stripped = header.group(3).strip()
    elif stripped.lower().startswith("[team report"):
        return "report"
    first = stripped.split(None, 1)[0].upper().rstrip(":") if stripped else ""
    return _ROUTE_PURPOSES.get(first, "ordinary")


def _route_error(sender: host.Member, destination: host.Member, correct: str) -> str:
    return (f"v1 ownership route refused: {sender['role']} cannot message {destination['role']} directly; "
            f"use {correct}")


def _v1_route_refusal(sender: host.Member, destination: host.Member, message: str,
                      policy: dict, roster: dict[str, host.Member],
                      *, accepted: bool = False) -> str | None:
    """Creator-owned v1 communication matrix, keyed by verified Member identity.

    Message text can narrow an otherwise reserved purpose, but never widens a
    route. Unknown legacy flat-roster roles keep their pre-v1 behavior.
    """
    specs = team_structure.v1_seats(policy, (member.get("role") for member in roster.values()))
    if not specs:
        return None
    lead_role = str(policy.get("lead_role", "lead"))
    coordinator_role = coordinator.coordinator_role(policy)
    source = str(sender.get("role") or "")
    target = str(destination.get("role") or "")
    if "astra" in {source, target}:
        return _route_error(
            sender, destination,
            f"the canonical coordinator `{coordinator_role}`; legacy astra must be relabeled by the lead")
    if "opencode" in {source, target}:
        return _route_error(
            sender, destination,
            "a pod OpenCode builder (opencode1 or opencode2) or its owning Sol; "
            "the flying dev-opencode seat is retired")
    if target == lead_role and (
            source == "muse"
            or (source == lead_role and str(message).lstrip().startswith("[muse]"))):
        return None
    known = {lead_role, coordinator_role, "sol1", "sol2", "cloud1", "cloud2", "astra-deep"} | set(specs)
    if source not in known or target not in known:
        return None
    if source == target:
        return _route_error(sender, destination, "another seat")
    purpose = _purpose(message, sender)
    if purpose == "spoofed":
        return _route_error(sender, destination, "a message header naming the verified sender")

    source_parent = str((specs.get(source) or {}).get("parent") or "")
    if source_parent:
        if target == source_parent:
            return None
        return _route_error(sender, destination, f"`hx say {source_parent}`")
    target_parent = str((specs.get(target) or {}).get("parent") or "")
    if target_parent:
        if source == target_parent:
            return None
        return _route_error(sender, destination, f"the owning Sol `{target_parent}`")

    if source == "astra-deep" or target == "astra-deep":
        # Creator, 19 Dec (Q-2119): the lead routes deep Astra; the coordinator keeps the pods.
        if {source, target} in ({coordinator_role, "astra-deep"}, {lead_role, "astra-deep"}):
            return None
        return _route_error(sender, destination, f"`hx say {coordinator_role}`")

    if source in {lead_role, coordinator_role}:
        if target in {lead_role, coordinator_role, "sol1", "sol2"}:
            return None
        return _route_error(sender, destination, "the owning Sol instead of a worker")

    # Creator, 24 Dec: the pods report to the director. The lead hears from a pod
    # directly only while no coordinator seat is live to receive the report. A report
    # already accepted for the lead is still delivered when the coordinator returns.
    coordinator_live = not accepted and any(member.get("role") == coordinator_role for member in roster.values())
    if source in {"sol1", "sol2"} and (
            target == coordinator_role or (target == lead_role and not coordinator_live)):
        if purpose in {"blocked", "defect", "release"}:
            return None
        if purpose == "report":
            # The coordinator owns general reports. A direct lead handoff must
            # identify a task or status, or explicitly use the REPORT verb.
            header = _TEAM_HEADER.match(message.strip())
            body = header.group(3) if header else message
            if target == coordinator_role or re.match(
                    r"(?:(?:REPORT|BLOCKED|DEFECT|RELEASED?)\b|STATUS:|Q-\d+\b)", body.strip(), re.I):
                return None

    if source == "sol1":
        if target == "cloud1" or (target == "sol2" and purpose == "defect"):
            return None
        correct = f"`hx say {coordinator_role}` for reports/merge or `DEFECT ...` to sol2"
    elif source == "sol2":
        if target == "cloud2" or (target == lead_role and purpose == "merge"):
            return None
        correct = (f"`hx say {coordinator_role}` for reports/merge requests, RAM; "
                   "`hx say lead` for reserved merge")
    else:
        return None
    if target == coordinator_role and purpose in {"merge", "ram"}:
        return None
    return _route_error(sender, destination, correct)


def _v1_admission(sender: host.Member, destination: host.Member, message: str,
                  policy: dict, roster: dict[str, host.Member], free_gb: float | None,
                  *, control: bool = False) -> tuple[str, str] | None:
    specs = team_structure.v1_seats(policy, (member.get("role") for member in roster.values()))
    if not specs or _is_lead(destination, policy):
        return None
    pointer = _is_brief_pointer_message(message)
    role = destination.get("role")
    if free_gb is None or free_gb >= 2.0 or specs.get(role, {}).get("slot"):
        return None
    texts = [message]
    if pointer:
        for path in briefs.dispatch_paths(message):
            try:
                texts.append(briefs._brief_text(path))
            except briefs.BriefError:
                continue
    if not any(re.search(r"(?im)^\s*Heavy\s*:\s*yes\s*$", text) for text in texts):
        return None
    cloud = (specs.get(role, {}).get("cloud")
             or specs.get(sender.get("role"), {}).get("cloud") or "cloud2")
    return "pending", f"{free_gb:.2f} GB free; heavy brief held. Send it to {cloud} (Free cloud worker)"


def _v1_codex_lead(detected: host.Host, destination: host.Member, policy: dict,
                   roster: dict[str, host.Member] | None) -> bool:
    return (isinstance(detected, host.HcHost) and destination.get("kind") == "codex"
            and destination.get("role") in {
                str(policy.get("lead_role", "lead")), coordinator.coordinator_role(policy),
                "astra-deep", "sol1", "sol2"}
            and bool(team_structure.v1_seats(policy, (m.get("role") for m in (roster or {}).values()))))


def _correction_owner(destination: host.Member, policy: dict) -> str | None:
    """The one team-v1 correction-owner table, keyed by the corrected seat."""
    seats = policy.get("team_v1")
    if not isinstance(seats, dict):
        return None
    coordinator_name = coordinator.coordinator_role(policy)
    lead = str(policy.get("lead_role", "lead"))
    target = str(destination.get("role") or "")
    if target in {"sol1", "sol2", "astra-deep"}:
        return coordinator_name
    if target == coordinator_name:
        return lead
    parent = (seats.get(target) or {}).get("parent") if isinstance(seats.get(target), dict) else None
    if isinstance(parent, str) and parent:
        return parent
    return lead if target in seats else None


def _steering_refusal(detected: host.Host, sender: host.Member, destination: host.Member,
                      policy: dict, unverified: bool) -> str | None:
    if unverified:
        return "--now requires the verified correction owner"
    owner = _correction_owner(destination, policy)
    if owner is None:
        owner = str(policy.get("lead_role", "lead"))
    if sender.get("role") != owner:
        actual = sender.get("role") or sender.get("name")
        return (f"unauthorized correction: {actual} cannot use --now for "
                f"{destination.get('role') or destination['name']}; owner is {owner}")
    if not isinstance(detected, host.HcHost) or destination["kind"] not in {"codex", "devin"}:
        return "--now requires a Codex or Devin seat in the Herdr app"
    return None
