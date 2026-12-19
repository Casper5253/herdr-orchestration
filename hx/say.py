from __future__ import annotations

import datetime
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import time
import uuid
from collections.abc import Callable
from pathlib import Path

from hx import briefs, cloud_brief, context, devin, fly, handoff_check, host, jotarium, ledger, pace, paths, report_coverage, seat_memory, team_structure, usage

CLAIM_STALE_SECONDS = 120
DELIVERY_WAIT_SECONDS = 2.0
# Live probe on 9 Nov: a 103-char message arrived automatically; 1120-1312 char
UNCONFIRMED_LONG_CHARS = 1000
# The pointer must stay inside the transport bound that the probe showed works.
POINTER_MAX_CHARS = 280
_SAME_TURN_COMPOSERS = frozenset({"opencode", "devin"})
SUBMIT_POLL_SECONDS = 10.0  # a busy receiver's turn advances at its next provider turn
KEY_SETTLE_SECONDS = 0.75
POLL_INTERVAL_SECONDS = 0.25
# An uncertain send gets one bounded chance to start late, then at most one
RESUBMIT_WAIT_SECONDS = 15.0
UNSENT_REASONS = frozenset({
    "blocked", "finished", "unavailable", "status_mismatch", "not_found",
    "machine_unknown", "invalid_params", "config", "stalled",
    "agent_blocked", "agent_prompt_stalled",
})

RETRYABLE_STATES = frozenset({"pending", "queued-busy"})
KEPT_FOR_LEAD = "kept for the lead, do not retry"
BRIEF_POINTER_MAX_AGE_S = 24 * 3600.0
LEAD_REPORT_MAX_AGE_S = 2 * 3600.0
JOTARIUM_DONE_STATUSES = frozenset({"done", "cancelled", "canceled"})

def resolve(sender: host.Member, target: str, members: dict[str, host.Member] | None = None) -> tuple[str, host.Member]:
    """Teammate name and Member for a role or full name, unless it is not on the sender's team.

    Authorization comes from the sender's authoritative team label, never from
    reparsing the joined display name: role `foo-bar` in team `dev` must not
    resolve to team `dev-foo`.
    """
    team = str(sender["team"])
    if not host.HC_LABEL.fullmatch(team):
        raise ValueError("sender has no valid team label")
    prefix = team + "-"
    name = target if target.startswith(prefix) else prefix + target
    if members is None:
        members = usage.team_agents(prefix)
    member = members.get(name)
    if member is None:
        live = ", ".join(sorted(members)) or "none"
        raise ValueError(f"{target} is not a live agent on team {team}; live teammates: {live}")
    return name, member


def with_header(sender: str, message: str) -> str:
    if not message.startswith("[team"):
        return f"[team from {sender}] {message}"
    header = message.split("]", 1)[0]
    if not header.endswith(f"from {sender}"):
        raise ValueError(f"message header {header}] must name the sender {sender}")
    return message


def _under_pressure(name: str) -> bool:
    try:
        policy = usage.load_policy()
        agent = context.agent_info(name)
        if name == usage.lead_name(policy, usage.team_prefix(policy)):
            return False
        session_id, sample = context.session_telemetry(agent, policy)
        value = sample.get("utilisation")
        threshold = policy.get("context", {}).get("pressure_threshold", 0.75)
        if (not context._fresh(sample, session_id, context._now())
                or not isinstance(value, (int, float)) or not math.isfinite(value)
                or not isinstance(threshold, (int, float)) or not math.isfinite(threshold)
                or value < threshold):
            return False
        if context.reset_pending(name, session_id, policy):
            return False
        print(
            f"Held: {name} context utilisation is {value:.2f} ({value:.0%}), "
            f"at or above the {threshold:.0%} pressure threshold. "
            f"Run `hx boundary {name}` for recovery steps, or `hx compact {name}` after updating its registered task checkpoint. "
            "Use --force only to send an intentional recovery/control message.",
            file=sys.stderr,
        )
        return True
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError, OverflowError, subprocess.SubprocessError):
        # Unknown or unavailable telemetry must not block team communication.
        return False


_BRIEF_POINTER = re.compile(r"\.hx[\\/]briefs[\\/]", re.IGNORECASE)
_BRIEF_POINTER_FILE = re.compile(
    r"[\\/]?\.hx[\\/]briefs[\\/][A-Za-z0-9._-]+\.md(?![A-Za-z0-9._-])",
    re.IGNORECASE,
)


def _over_pace(name: str, body: str) -> bool:
    if pace.pool_for_worker(name) == "cloud" or not _BRIEF_POINTER.search(body or ""):
        return False
    try:
        policy = usage.load_policy()
        if not (policy.get("pace") or {}).get("hold_briefs", True):
            return False
        report = pace.build(usage.usage_snapshot(policy), policy)
        if pace.status_for(report, name) != "ahead":
            return False
        room = [pool for pool, entry in (report.get("pools") or {}).items()
                if entry.get("status") in ("underused", "free")]
        print(
            f"Held: {name} draws on a pool that is ahead of pace ({pace.reason_for(report, name)}). "
            f"Pools with room: {', '.join(room) or 'none'}. Give the brief to one of them, "
            "or wait for the reset. Use --force only when this pool is the only one that fits.",
            file=sys.stderr,
        )
        return True
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError, OverflowError, subprocess.SubprocessError):
        return False


def _denied_line_for(destination: host.Member) -> str:
    """The deny line for a Devin pane target, or "" for anything else.

    A denied call cancels a Devin pane's turn and panes get no run preamble,
    so the pane's own deny list rides on the message. The kind comes from the
    validated Member; any failure reading the config leaves the message unchanged.
    """
    try:
        if destination["kind"] != devin.PROVIDER:
            return ""
        return devin.pane_denied_line(destination["name"])
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError, subprocess.SubprocessError):
        return ""


def _cloud_prompt_policy_applies(
    detected: host.Host,
    destination: host.Member,
    policy: dict,
    roster: dict[str, host.Member] | None,
) -> bool:
    """Whether a message destination is a verified, configured, attached Free cloud pane.

    Role text alone never qualifies: the pane must be a Devin pane whose live
    registry attachment matches its terminal, name and resumed-session
    fingerprint (the existing attachment check), it must be a configured v1
    cloud1/cloud2 seat, and the existing parent and Cloud Free footer checks
    must pass. Any missing or unverifiable piece returns False.
    """
    if not isinstance(detected, host.HcHost):
        return False
    role = destination.get("role")
    if role not in {"cloud1", "cloud2"}:
        return False
    spec = (policy.get("team_v1") or {}).get(role)
    if (not isinstance(spec, dict) or spec.get("kind") != devin.PROVIDER
            or not spec.get("slot") or not spec.get("parent")):
        return False
    if destination.get("kind") != devin.PROVIDER:
        return False
    if not isinstance(roster, dict) or not roster:
        return False
    try:
        if not devin.verified_attached_free_cloud_pane(destination):
            return False
        return team_structure.cloud_pane_problem(detected, destination, spec, roster) is None
    except Exception:
        return False


def _prompt_policy_line(
    detected: host.Host,
    destination: host.Member,
    policy: dict,
    roster: dict[str, host.Member] | None,
) -> str:
    if _cloud_prompt_policy_applies(detected, destination, policy, roster):
        line = devin.cloud_pane_denied_line()
        if line:
            return line
    return _denied_line_for(destination)


def _bound_cloud_control(sender: host.Member, destination: host.Member | None,
                         body: str, current: dict) -> tuple[str, str, dict]:
    task = cloud_brief.control_task(body)
    if not task:
        raise ValueError("short cloud controls must use Control: continue|status|pause|stop|resume Q-ID")
    if current.get("task_id") not in (None, task):
        raise ValueError("cloud control task does not match the outbox record")
    binding = cloud_brief.pane_binding(destination)
    if not binding or destination.get("status") != "working":
        raise ValueError("cloud control requires the verified working task session and turn")
    records = [record for record in _all_records(_sender_key(sender))
               if record.get("id") != current.get("id") and record.get("target") == destination["name"]]
    published = [record for record in records
                 if cloud_brief.is_pointer(str(record.get("body") or ""))
                 and _record_state(record) == "delivered"]
    latest = max(published, key=lambda record: str(record.get("created_at") or ""), default=None)
    if not latest or latest.get("task_id") != task:
        raise ValueError("cloud control requires a delivered published brief for the current task")
    receipt_id = str(latest.get("id") or "")
    if not re.fullmatch(r"[a-f0-9]{32}", receipt_id):
        raise ValueError("cloud control requires a durable published brief receipt identity")
    if ("cloud_control_receipt" in current or "cloud_control_binding" in current) and (
            current.get("cloud_control_receipt") != receipt_id or current.get("cloud_control_binding") != binding):
        raise ValueError("cloud control was bound to a different published brief receipt or turn")
    evidence = latest.get("receipt_evidence") or {}
    if (evidence.get("cloud_task_binding") != binding
            or evidence.get("cloud_policy_digest") != cloud_brief.policy_digest()):
        raise ValueError("cloud control requires the same verified task session and full policy")
    if any(str(record.get("created_at") or "") > str(latest.get("created_at") or "")
           and (_record_state(record) in {"uncertain", "accepted"}
                or (_record_state(record) == "delivered" and not cloud_brief.control_task(str(record.get("body") or ""))))
           for record in records):
        raise ValueError("cloud control has a later unresolved or different task delivery")
    if _jotarium_status(task) != "in_progress":
        raise ValueError("cloud control requires an in-progress Jotarium task")
    return task, receipt_id, binding


def _host_member(detected: host.Host, name: str) -> host.Member | None:
    try:
        return detected.info(name)
    except Exception:
        return None


def _host_status(detected: host.Host, name: str) -> str:
    member = _host_member(detected, name)
    return str(member["status"]) if member else "unknown"


def _turn_advanced(member: host.Member, sent_turn: int | None) -> bool:
    turn = member.get("turn")
    return (isinstance(sent_turn, int) and not isinstance(sent_turn, bool)
            and isinstance(turn, int) and not isinstance(turn, bool) and turn > sent_turn)


def _await_advance(detected: host.Host, name: str, sent_turn: int | None, seconds: float) -> bool:
    """Submission evidence: the receiver's turn number advanced past ours.

    `hc get` reports no progress counter finer than `turn`. Status alone is
    never proof — a stale or unrelated working status would mark an
    unsubmitted message delivered and prevent retry.
    """
    deadline = time.monotonic() + seconds
    while True:
        member = _host_member(detected, name)
        if member is None:
            return False
        if _turn_advanced(member, sent_turn):
            return True
        if member["status"] in ("blocked", "error"):
            return False
        if time.monotonic() >= deadline:
            return False
        time.sleep(POLL_INTERVAL_SECONDS)


def _wait_started(detected: host.Host, name: str, sent_turn: int | None, seconds: float) -> str:
    """The start signal within the bound: "turn", "working", or "".

    A working pane is not proof that this message started, but it is proof the
    pane is busy and must not take a submit-key press.
    """
    deadline = time.monotonic() + seconds
    while True:
        member = _host_member(detected, name)
        if member is None:
            return ""
        if _turn_advanced(member, sent_turn):
            return "turn"
        if member["status"] == "working":
            return "working"
        if member["status"] in ("blocked", "error"):
            return ""
        if time.monotonic() >= deadline:
            return ""
        time.sleep(POLL_INTERVAL_SECONDS)


def _queue_visible(screen: str, kind: str) -> bool:
    """A provider queue shows unsent messages; Enter would send those, not ours."""
    if kind == "devin":
        return bool((host._queued_text(screen, "devin") or "").strip())
    if kind == "opencode":
        return any(re.search(r"(?<!\w)QUEUED(?!\w)", block) and block.strip()
                   for block in re.split(r"\n\s*\n", screen or ""))
    return "Queued follow-up inputs" in (screen or "")


def _read_composer(detected: host.Host, name: str, kind: str, *, require_complete: bool = False) -> tuple[str, str | None]:
    try:
        screen = detected.read(name, 60)
    except Exception:
        return "", None
    # hc marks a live screen read incomplete (no full history), but the
    if (getattr(screen, "complete", None) is False
            and (require_complete or getattr(screen, "how", None) not in ("screen", "history"))):
        return str(screen), None
    return str(screen), host._composer_text(str(screen), kind, allow_full_devin=True)


def _history_region(screen: str, kind: str) -> str:
    if kind == "opencode":
        lines = (screen or "").splitlines()
        status = next((index for index in range(len(lines) - 1, -1, -1)
                       if lines[index].strip().lstrip("\u2503").strip().startswith("Build")),
                      None)
        if status is None:
            return ""
        top = status - 1
        while top >= 0 and lines[top].lstrip().startswith("\u2503"):
            top -= 1
        region = "\n".join(lines[:top + 1])
        blocks = re.split(r"\n\s*\n", region)
        kept = [block for block in blocks
                if not re.search(r"(?<!\w)QUEUED(?!\w)", block)]
        return "\n\n".join(kept)
    if kind == "devin":
        lines = (screen or "").splitlines()
        if not lines:
            return ""
        rule = next((index for index in range(len(lines) - 1, -1, -1)
                     if host._DEVIN_FOOTER_RULE.fullmatch(lines[index].strip())), None)
        if rule is None:
            return screen or ""
        bottom = lines[rule].strip()
        top = None
        if len(bottom) >= 3 and len(set(bottom)) == 1:
            for index in range(rule - 1, -1, -1):
                line = lines[index].strip()
                if len(line) == len(bottom) and host._DEVIN_COMPOSER_TOP.fullmatch(line):
                    top = index
                    break
        if top is None:
            return ""
        region = lines[:top]
        for index in range(len(region) - 1, -1, -1):
            if host._DEVIN_QUEUE_BANNER.match(region[index].strip()):
                region = region[:index]
                break
        return "\n".join(region)
    return ""


def _history_message_count(region: str, sent: str) -> int:
    """Visible user-message occurrences of exactly this send in a history region.

    The comparison is deliberately structural. A bare block whose whole text is
    the send counts, and so does the host envelope around that same text. A
    longer assistant block that quotes the send does not count, nor does the
    body without its sender header. Wrapping whitespace is ignored because the
    terminal rewraps user rows.
    """
    target = re.sub(r"\s+", "", sent or "")
    if len(target) < 16:
        return 0
    count = 0
    for block in re.split(r"\n\s*\n", region or ""):
        compact = re.sub(r"\s+", "", block)
        if compact == target:
            count += 1
            continue
        envelope = re.fullmatch(r'<hcfrom="[^"]+">(.*)</hc>', compact)
        if envelope is not None and envelope.group(1) == target:
            count += 1
    return count


def _screen_history_shows_message(screen: str, kind: str, sent: str, before: str = "") -> bool:
    """A new user-message occurrence after this send, never pre-send history.

    Codex has no provider-specific history check here: without a record-specific
    timestamped source, a visible old prompt cannot prove this record arrived.
    """
    if kind not in ("opencode", "devin") or not before:
        return False
    after = _history_message_count(_history_region(screen, kind), sent)
    prior = _history_message_count(_history_region(before, kind), sent)
    return after > prior


def _post_send_confirmed(
    screen: str,
    before_screen: str,
    kind: str,
    text: str,
    observed: host.Member | None,
    status_before: str,
    result: host.SendResult | None,
) -> bool:
    return _screen_history_shows_message(screen, kind, text, before_screen)


def _flush_queued_send(
    detected: host.Host,
    member: host.Member,
    name: str,
    kind: str,
    text: str,
    screen: str,
) -> tuple[str, str | None]:
    """Our send sits in the provider's visible queue: press its submit key once.

    Devin holds sends in a `N queued` list while the agent works and Enter on
    the empty composer sends them. `submitted` needs the queue to let go of
    the text; anything less stays retryable, never receipted.
    """
    # A working receiver drains its own queue when the turn ends; pressing
    if member["status"] == "working":
        return "queued", None
    if member["status"] not in ("idle", "done"):
        return "pending", f"send queued; receiver {member['status']}"
    key, _ = host._submit_key(screen, kind)
    try:
        pressed = detected.press(member, key)
    except Exception:
        pressed = False
    if not pressed:
        return "pending", f"send queued; {key} press failed"
    time.sleep(KEY_SETTLE_SECONDS)
    screen, staged = _read_composer(detected, name, kind)
    if staged is None:
        return "uncertain", f"send queued; no composer identified after {key}"
    if host._queue_holds(screen, kind, text):
        return "pending", f"send still queued after {key}"
    if not host._composer_empty(staged, kind):
        return "pending", f"send staged in composer after {key}"
    return "submitted", None


def _codex_input_key(text: str) -> str:
    compact = re.sub(r"\s+", "", text)
    envelope = re.fullmatch(r'<hcfrom="[^"]+">(.*)</hc>', compact)
    return envelope[1] if envelope else compact


def _codex_transcript_inputs(screen: str) -> list[str]:
    lines = screen.splitlines()
    status = next((i for i in reversed(range(len(lines))) if host._CODEX_STATUS_LINE.search(lines[i])), 0)
    blocks = re.split(r"\n\s*\n", "\n".join(lines[:status]))
    prompts = [block.strip()[1:] for block in blocks if block.strip().startswith("\u203a")]
    return [_codex_input_key(prompt) for prompt in prompts[:-1]]


def _codex_followups(screen: str) -> list[str]:
    queue = screen.rpartition("Queued follow-up inputs")[2].partition("edit last queued message")
    if not queue[1]:
        return []
    rows = re.split(r"(?m)^\s*\u21b3\s*", queue[0])[1:]
    if rows:
        rows[-1] = rows[-1].rsplit("\n", 1)[0]
    return [_codex_input_key(row) for row in rows]


def _codex_pop_followup(detected: host.Host, member: host.Member, name: str,
                        screen: str, staged: str | None, key: str) -> bool:
    queue = _codex_followups(screen)
    if (not queue or queue[-1] != key or queue.count(key) != 1 or staged is None
            or not host._composer_empty(staged, "codex")):
        return False
    live = _host_member(detected, name)
    if not live or live["address"] != member["address"] or live["status"] != "working":
        return False
    if not detected.press(live, "shift+left"):
        return False
    after, draft = _read_composer(detected, name, "codex")
    return draft is not None and _codex_input_key(draft) == key and _codex_followups(after) == queue[:-1]


def _steering_receipt(detected: host.Host, member: host.Member, name: str,
                      text: str, before: str) -> tuple[str, str | None]:
    key = _codex_input_key(text)
    previous = _codex_transcript_inputs(before).count(key)
    already_queued = key in _codex_followups(before)
    deadline = time.monotonic() + SUBMIT_POLL_SECONDS
    entered = False
    while True:
        screen, staged = _read_composer(detected, name, "codex")
        live = _host_member(detected, name)
        if not live or live["address"] != member["address"]:
            return "uncertain", "receiver changed during steer"
        if _codex_transcript_inputs(screen).count(key) > previous:
            return "steered", None
        if not entered and live["status"] == "working":
            exact_draft = staged is not None and _codex_input_key(staged) == key
            if exact_draft or (not already_queued
                               and _codex_pop_followup(detected, live, name, screen, staged, key)):
                entered = True
                if not detected.press(live, "enter"):
                    return "uncertain", "steer Enter press failed"
        if time.monotonic() >= deadline:
            return "uncertain", "no same-turn submission evidence"
        time.sleep(POLL_INTERVAL_SECONDS)


def _exact_codex_draft(screen: str, text: str, sender: host.Member) -> bool:
    """Match the full Herdr envelope, preserving spaces within each visible row."""
    if not text or "\n" in text or "Queued follow-up inputs" in screen or host._below_codex_status(screen):
        return False
    lines = screen.splitlines()
    status = next((i for i in reversed(range(len(lines))) if host._CODEX_STATUS_LINE.search(lines[i])), None)
    if status is None:
        return False
    rows = []
    for line in reversed(lines[:status]):
        if not line.strip() and not rows:
            continue
        if line.startswith("\u203a "):
            rows.append(line[2:])
            break
        if not line.startswith("  ") or not line[2:].strip():
            return False
        rows.append(line[2:])
    else:
        return False
    composed = " ".join(reversed(rows))
    address = str(sender["address"])
    return bool(address and composed in {
        f'<hc from="{address}">{text}</hc>',
        f'<hc from="{address} {sender["name"]}">{text}</hc>',
    })


def _same_codex_terminal(before: host.Member, after: host.Member | None) -> bool:
    return bool(after and after["kind"] == "codex"
                and all(before.get(field) == after.get(field)
                        for field in ("address", "created_ms", "session_id")))


def _idle_codex_receipt(
    detected: host.HcHost,
    name: str,
    before: host.Member | None,
    sender: host.Member,
    text: str,
    previous_screen: str,
    result: host.SendResult,
    claim_enter: Callable[[], None] | None,
) -> tuple[str, str | None]:
    if not before or before["status"] not in {"idle", "done"}:
        return "uncertain", "unverified idle receiver"
    screen, staged = _read_composer(detected, name, "codex")
    live = _host_member(detected, name)
    if (_same_codex_terminal(before, live) and _turn_advanced(live, before.get("turn"))
            and staged is not None and host._composer_empty(staged, "codex")):
        return "submitted", None
    if not claim_enter or not before.get("session_id") or staged is None or not _exact_codex_draft(screen, text, sender):
        return "uncertain", "no exact idle draft submission evidence"
    if (not _same_codex_terminal(before, live) or live["status"] != before["status"]
            or type(before.get("turn")) is not int or live.get("turn") != before["turn"]
            or result["turn"] != before["turn"]):
        return "uncertain", "idle receiver changed before Enter"
    # Keep the delivery and record claims through the single attempt. Store its
    # intent first so a crash or ambiguous transport response cannot replay it.
    claim_enter()
    screen, staged = _read_composer(detected, name, "codex")
    confirmed = _host_member(detected, name)
    if (staged is None or not _exact_codex_draft(screen, text, sender)
            or not _same_codex_terminal(before, confirmed) or confirmed["status"] != before["status"]
            or confirmed.get("turn") != before["turn"]):
        return "uncertain", "idle draft changed before Enter"
    try:
        if not detected.press(confirmed, "enter"):
            return "uncertain", "idle draft Enter could not be confirmed"
    except (OSError, ValueError, subprocess.SubprocessError):
        return "uncertain", "idle draft Enter could not be confirmed"

    key = _codex_input_key(text)
    previous = _codex_transcript_inputs(previous_screen).count(key)
    deadline = time.monotonic() + SUBMIT_POLL_SECONDS
    while True:
        screen, staged = _read_composer(detected, name, "codex")
        observed = _host_member(detected, name)
        if not _same_codex_terminal(before, observed):
            break
        if staged is not None and host._composer_empty(staged, "codex") and (
            _turn_advanced(observed, before["turn"])
            or _codex_transcript_inputs(screen).count(key) > previous
        ):
            return "submitted", None
        if time.monotonic() >= deadline:
            break
        time.sleep(POLL_INTERVAL_SECONDS)
    return "uncertain", "no submission evidence after idle draft Enter"


def _submission_evidence(
    detected: host.Host,
    name: str,
    result: host.SendResult,
    text: str,
    sent_ms: int,
    status_before: str,
    evidence: dict[str, object],
    before_screen: str = "",
    steer: bool = False,
    observe_only: bool = False,
) -> tuple[str, str | None]:
    member = _host_member(detected, name)
    evidence["sent_turn"] = result["turn"]
    evidence["samples"] = []
    if member is None:
        return "uncertain", "no composer identified"
    kind = str(member["kind"])
    if kind not in host._COMPOSER_KINDS:
        if not _await_advance(detected, name, result["turn"], SUBMIT_POLL_SECONDS):
            return "uncertain", "no submission evidence"
        return ("queued" if result["status"] == "working" else "submitted"), None
    same_turn = kind in _SAME_TURN_COMPOSERS
    if steer:
        return _steering_receipt(detected, member, name, text, before_screen)
    queued_before = (status_before if status_before != "unknown" else result["status"]) == "working"
    deadline = time.monotonic() + SUBMIT_POLL_SECONDS
    while True:
        screen, staged = _read_composer(detected, name, kind)
        paste_summary = False
        observed = _host_member(detected, name)
        sample = {"at_ms": int(time.time() * 1000), "session_id": observed.get("session_id") if observed else None,
                  "turn": observed.get("turn") if observed else None,
                  "status": observed.get("status") if observed else "missing",
                  "composer": "unknown" if staged is None else
                  "empty" if host._composer_empty(staged, kind) else "staged"}
        evidence["samples"].append(sample)
        # A busy OpenCode pane keeps its turn; its plugin's message ack is the proof.
        if (kind == "opencode"
                and host.chat_ack_received(str(member["address"]), text, since_ms=sent_ms)):
            return "submitted", None
        if staged is None:
            return "uncertain", "no composer identified"
        if not host._composer_empty(staged, kind):
            # OpenCode shows a `[Pasted ~N lines]` chip instead of a long pasted
            paste_summary = kind == "opencode" and host._opencode_paste_summary(staged)
            if same_turn and not paste_summary:
                wrapped = re.fullmatch(r'<hc from="[^"]+">(.*)</hc>', staged)
                body = wrapped[1] if wrapped else staged
                if "".join(body.split()) != "".join(text.split()):
                    provider = {"devin": "Devin", "opencode": "OpenCode"}[kind]
                    return "uncertain", f"staged {provider} text differs from send"
            if not paste_summary:
                if _post_send_confirmed(screen, before_screen, kind, text, observed, status_before, result):
                    return "submitted", None
                break
        if observed is None or observed["address"] != member["address"]:
            return "uncertain", "receiver changed during submission check"
        if _turn_advanced(observed, result["turn"]):
            return ("queued" if queued_before else "submitted"), None
        if host._queue_holds(screen, kind, text):
            if observe_only:
                return "uncertain", "send still queued; no new turn"
            return _flush_queued_send(detected, observed, name, kind, text, screen)
        # A message folded into a running turn never advances the turn.
        if _screen_history_shows_message(screen, kind, text, before_screen):
            return "submitted", None
        # The host saw this send start, and the worker changed from settled to
        if ((same_turn or kind == "codex") and status_before in host.SETTLED
                and not paste_summary
                and result["started"] is True
                and observed["status"] not in ("blocked", "error")
                and (observed["status"] == "working" or host._composer_working(screen, kind))):
            return "submitted", None
        if time.monotonic() >= deadline:
            if paste_summary:
                return "pending", "paste still staged; busy is not submission evidence"
            return "uncertain", "empty composer without submission evidence"
        time.sleep(POLL_INTERVAL_SECONDS)
    if observe_only:
        return "uncertain", "no passive submission evidence"
    key, word = host._submit_key(screen, kind)
    observed = _host_member(detected, name)
    if member["status"] not in ("idle", "done", "working"):
        if _post_send_confirmed(screen, before_screen, kind, text, observed, status_before, result):
            return "submitted", None
        return "pending", f"paste staged; receiver {member['status']}"
    try:
        pressed = detected.press(member, key)
    except Exception:
        pressed = False
    if not pressed:
        if _post_send_confirmed(screen, before_screen, kind, text, observed, status_before, result):
            return "submitted", None
        return "pending", f"paste staged; {key} press failed"
    time.sleep(KEY_SETTLE_SECONDS)
    screen, staged = _read_composer(detected, name, kind)
    observed = _host_member(detected, name)
    if staged is None:
        return "uncertain", f"no composer identified after {key}"
    if not host._composer_empty(staged, kind):
        if _post_send_confirmed(screen, before_screen, kind, text, observed, status_before, result):
            return "submitted", None
        return "pending", f"paste still staged after {key}"
    if same_turn and (queued_before or host._queue_holds(screen, kind, text)):
        return "queued", None
    return word, None


def _resume_uncertain(
    detected: host.Host,
    address: str,
    name: str,
    sent_turn: int | None,
    seconds: float,
    evidence: dict[str, object],
) -> tuple[str, str | None, str] | None:
    member = _host_member(detected, name)
    if member is None or str(member["address"]) != address:
        return None
    kind = str(member["kind"])
    if kind not in host._COMPOSER_KINDS:
        return None
    started = _wait_started(detected, name, sent_turn, seconds)
    if started == "turn":
        evidence["resume"] = {"started": "turn", "keys": 0}
        return "delivered", None, "submitted"
    if started:
        evidence["resume"] = {"started": started, "keys": 0}
        return None
    screen, staged = _read_composer(detected, name, kind)
    if staged is None or not host._composer_empty(staged, kind):
        evidence["resume"] = {"started": "", "keys": 0, "held": staged is not None}
        return None
    if host._composer_working(screen, kind):
        evidence["resume"] = {"started": "screen", "keys": 0}
        return None
    if _queue_visible(screen, kind):
        evidence["resume"] = {"started": "", "keys": 0, "queued": True}
        return None
    member = _host_member(detected, name)
    if (member is None or str(member["address"]) != address
            or member["status"] not in ("idle", "done")):
        return None
    key, _ = host._submit_key(screen, kind)
    try:
        pressed = detected.press(member, key)
    except Exception:
        pressed = False
    evidence["resume"] = {"started": "", "keys": int(bool(pressed)), "key": key}
    if not pressed:
        return None
    time.sleep(KEY_SETTLE_SECONDS)
    started = _wait_started(detected, name, sent_turn, seconds)
    evidence["resume"]["started"] = started
    if started:
        return "delivered", "resubmitted once", "submitted"
    return "uncertain", "lost-unstarted", "lost-unstarted"


_OUTCOME_WORDS = {
    "delivered": "submitted",
    "swept": "delivered",
    "queued-busy": "queued-busy",
    "pending": "pending",
    "accepted": "kept",
    "uncertain": "uncertain",
    "failed": "failed",
    "cancelled": "cancelled",
}

_HISTORY_WORDS = {
    "pending": "held",
    "queued-busy": "queued-busy",
    "accepted": "accepted",
    "swept": "submitted",
    "delivered": "submitted",
    "uncertain": "uncertain",
    "failed": "cancelled",
    "cancelled": "cancelled",
    "expired": "cancelled",
}


def _now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def _sender_key(member: host.Member) -> str:
    """A path-safe outbox key built only from validated team and role labels.

    The separator is not allowed in a label, so tuples that join to the same
    display name (`dev-foo`+`bar` and `dev`+`foo-bar`) get distinct keys.
    """
    team = str(member["team"])
    role = str(member["role"])
    if not host.HC_LABEL.fullmatch(team) or not host.HC_LABEL.fullmatch(role):
        raise ValueError("sender has no valid team and role labels for an outbox key")
    return f"{team}__{role}"


def _outbox_dir(sender_key: str, *, legacy: bool = False) -> Path:
    team, sep, role = sender_key.partition("__")
    if not sep or not host.HC_LABEL.fullmatch(team) or not host.HC_LABEL.fullmatch(role):
        raise ValueError("invalid outbox sender key")
    base = (paths.hx_dir() / "outbox").resolve()
    directory = (base / (f"{team}-{role}" if legacy else sender_key)).resolve()
    if directory.parent != base:
        raise ValueError("outbox path escapes its sender directory")
    return directory


def _atomic_write(path: Path, text: str) -> None:
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass


def _task_from_brief_pointer(body: str, project_root: Path | None = None) -> str | None:
    if cloud_brief.is_pointer(body or ""):
        try:
            published = cloud_brief.parse(body)
            return published.task if published else None
        except ValueError:
            return None
    if not _BRIEF_POINTER.search(body or ""):
        return None
    directory = (project_root / ".hx" / "briefs") if project_root is not None else None
    try:
        pointers = briefs.dispatch_paths(body, directory)
    except (OSError, ValueError):
        return None
    for path in reversed(pointers):
        try:
            refs = briefs.refs_for(path)
        except (OSError, ValueError):
            refs = []
        if refs:
            return refs[-1]
        match = re.fullmatch(r"([PFQ])[-_](\d+)", path.stem, re.IGNORECASE)
        if match:
            return f"{match.group(1).upper()}-{int(match.group(2))}"
    return None


def _record_project_root(path: Path) -> Path | None:
    try:
        parents = path.resolve().parents
    except OSError:
        return None
    for index in range(len(parents) - 2):
        if parents[index].name.lower() == "outbox" and parents[index + 1].name.lower() == ".hx":
            return parents[index + 2]
    return None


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


def _jotarium_status(ref: str) -> str | None:
    try:
        data = jotarium.JotariumClient().query("getItem", {"ref": ref})
        item = data.get("item") if isinstance(data, dict) else None
        status = item.get("status") if isinstance(item, dict) else None
    except Exception:
        return None
    if isinstance(status, str) and status.strip():
        return status.strip().lower()
    return None


def _cached_status_lookup():
    cache: dict[str, str | None] = {}

    def lookup(ref: str) -> str | None:
        if ref not in cache:
            cache[ref] = _jotarium_status(ref)
        return cache[ref]

    return lookup


def _jotarium_ref(record: dict, body: str, project_root: Path | None) -> str | None:
    raw = record.get("task_id")
    if isinstance(raw, str) and re.fullmatch(r"[PFQ]-\d+", raw.strip(), re.IGNORECASE):
        return raw.strip().upper()
    return _task_from_brief_pointer(body, project_root)


def _retry_expiry_reason(
    path: Path,
    record: dict,
    *,
    lead_target: bool | None = None,
    team: str = "",
    policy: dict | None = None,
    now: datetime.datetime | None = None,
    status_lookup=None,
) -> str | None:
    current = now or datetime.datetime.now(datetime.timezone.utc)
    body = record.get("body", record.get("text"))
    if not isinstance(body, str) or not body:
        return None
    if lead_target is None:
        lead_target = _record_targets_lead(record, team=team, policy=policy)
    created = context._timestamp(record.get("created_at"))
    if lead_target and body.lstrip().lower().startswith("[team report"):
        if created is not None and (current - created).total_seconds() > LEAD_REPORT_MAX_AGE_S:
            return "lead report older than 2h"
    if _is_brief_pointer_message(body):
        if created is not None and (current - created).total_seconds() > BRIEF_POINTER_MAX_AGE_S:
            return "brief pointer older than 24h"
        ref = _jotarium_ref(record, body, _record_project_root(path))
        if ref:
            status = (status_lookup or _jotarium_status)(ref)
            if status in JOTARIUM_DONE_STATUSES:
                return f"Jotarium {ref} is {status}"
    return None


def _write_outbox(sender_key: str, sender: str, target: str, body: str, text: str,
                  *, task_id: str | None = None, session_id: str | None = None,
                  expires_at: str | None = None, supersedes: str | None = None,
                  control: bool = False, unverified_sender: str | None = None,
                  now: bool = False, auto_supersede: bool = False,
                  message_id: str | None = None, cloud_repo: str | None = None) -> Path:
    directory = _outbox_dir(sender_key)
    directory.mkdir(parents=True, exist_ok=True)
    message_id = message_id or uuid.uuid4().hex
    created_at = _now()
    brief_fingerprints = _local_brief_fingerprints(body, _briefs_directory_for_outbox(directory))
    if task_id is None:
        task_id = _task_from_brief_pointer(body) or (cloud_brief.control_task(body) if control else None)
    record = {
        "id": message_id,
        "sender": sender,
        "sender_key": sender_key,
        "target": target,
        "body": body,
        "text": text,
        "created_at": created_at,
        "updated_at": created_at,
        "state": "pending",
        "history": [{"state": "held", "at": created_at}],
        "delivered": False,
        "delivered_at": None,
        "task_id": task_id,
        "session_id": session_id,
        "expires_at": expires_at,
        **({"brief_fingerprints": brief_fingerprints} if brief_fingerprints else {}),
        "supersedes": supersedes,
        **({"now": True} if now else {}),
        **({"auto_supersede": True} if auto_supersede else {}),
        **({"cloud_repo": cloud_repo} if cloud_repo else {}),
        "control": bool(control),
        "unverified_sender": unverified_sender,
    }
    path = directory / f"{message_id}.json"
    _atomic_write(path, json.dumps(record, indent=2) + "\n")
    return path


def _read_record(path: Path) -> dict | None:
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return record if isinstance(record, dict) else None


def _record_state(record: dict) -> str:
    state = record.get("state")
    if state in ("pending", "queued-busy", "accepted", "swept", "delivered",
                 "uncertain", "failed", "cancelled", "expired"):
        return state
    return "delivered" if record.get("delivered") else "pending"


def _history_entries(record: dict) -> list:
    history = record.get("history")
    return history if isinstance(history, list) else []


def _history_last(record: dict) -> tuple[str, str | None]:
    for entry in reversed(_history_entries(record)):
        if isinstance(entry, dict) and entry.get("state"):
            return str(entry["state"]), entry.get("at")
    return _HISTORY_WORDS.get(_record_state(record), "held"), (
        record.get("updated_at") or record.get("created_at"))


def _history_first_held(record: dict) -> str | None:
    for entry in _history_entries(record):
        if (isinstance(entry, dict) and entry.get("state") in ("held", "queued-busy")
                and entry.get("at")):
            return str(entry["at"])
    return record.get("created_at") or record.get("updated_at")


def _history_line(record: dict) -> str:
    parts: list[str] = []
    for entry in _history_entries(record):
        if not isinstance(entry, dict) or not entry.get("state"):
            continue
        part = f"{entry['state']} {entry.get('at') or 'unknown time'}"
        if entry.get("note"):
            part += f" ({entry['note']})"
        parts.append(part)
    return ", ".join(parts)


def _state_line(record: dict) -> str:
    last, at = _history_last(record)
    line = f"{last} since {at}; first held {_history_first_held(record)}"
    history = _history_line(record)
    return f"{line}; history: {history}" if history else line


def _write_state(path: Path, state: str, *, history_extra: str | None = None,
                 **fields: object) -> None:
    record = _read_record(path)
    if record is None:
        return
    history = _history_entries(record)
    if not history:
        prior = _HISTORY_WORDS.get(_record_state(record))
        if prior is not None:
            history.append({
                "state": prior,
                "at": record.get("created_at") or record.get("updated_at") or _now(),
            })
    record.update(fields)
    record["state"] = state
    record["delivered"] = state == "delivered"
    record["updated_at"] = _now()
    if state == "delivered":
        record["delivered_at"] = record["updated_at"]
    mapped = _HISTORY_WORDS.get(state)
    if mapped is not None and (not history or history[-1].get("state") != mapped):
        entry = {"state": mapped, "at": record["updated_at"]}
        if fields.get("note") is not None:
            entry["note"] = fields["note"]
        history.append(entry)
    if history_extra and (not history or history[-1].get("state") != history_extra):
        history.append({"state": history_extra, "at": record["updated_at"]})
    record["history"] = history
    _atomic_write(path, json.dumps(record, indent=2) + "\n")


def _sender_directories(sender_key: str, outbox_root: Path | None = None) -> tuple[Path, Path]:
    if outbox_root is None:
        return _outbox_dir(sender_key), _outbox_dir(sender_key, legacy=True)
    team, sep, role = sender_key.partition("__")
    if not sep or not host.HC_LABEL.fullmatch(team) or not host.HC_LABEL.fullmatch(role):
        raise ValueError("invalid outbox sender key")
    base = outbox_root.resolve()
    current = (base / sender_key).resolve()
    legacy = (base / f"{team}-{role}").resolve()
    if current.parent != base or legacy.parent != base:
        raise ValueError("outbox path escapes its sender directory")
    return current, legacy


def _scan_sender_entries(
    sender_key: str,
    outbox_root: Path | None = None,
) -> list[tuple[Path, dict | None]]:
    entries = []
    for directory in set(_sender_directories(sender_key, outbox_root)):
        for path in directory.glob("*.json"):
            entries.append((path, _read_record(path)))
    return entries


def _sender_scan_key(sender_key: str, outbox_root: Path | None) -> tuple:
    directories = sorted(str(path) for path in _sender_directories(sender_key, outbox_root))
    return sender_key, tuple(directories)


def _cached_sender_entries(
    sender_key: str,
    scan_cache: dict,
    outbox_root: Path | None,
) -> list[tuple[Path, dict | None]]:
    key = _sender_scan_key(sender_key, outbox_root)
    if key not in scan_cache:
        scan_cache[key] = _scan_sender_entries(sender_key, outbox_root)
    return scan_cache[key]


def records_for(
    sender: str,
    *,
    _entries: list[tuple[Path, dict | None]] | None = None,
) -> list[tuple[str, Path, dict | None]]:
    entries = []
    scanned = _entries if _entries is not None else _scan_sender_entries(sender)
    for path, record in scanned:
        if record is not None and _record_state(record) in (
                "delivered", "swept", "failed", "cancelled", "expired"):
            continue
        stamp = str(record.get("created_at") or "") if record else ""
        try:
            stamp = stamp or f"{path.stat().st_mtime:020.6f}"
        except OSError:
            stamp = f"{stamp}~"
        entries.append((stamp, path.name, path, record))
    entries.sort()
    return [(path, record, record and _record_state(record) or "corrupt")
            for _, _, path, record in entries]


def _all_records(sender_key: str) -> list[dict]:
    return [record for _path, record in _scan_sender_entries(sender_key) if record is not None]


def _report_advisory(sender: host.Member, lead: host.Member, body: str) -> str:
    header = f"[team report from {sender['name']}]"
    if not body.startswith(header):
        return ""
    try:
        lead_key = _sender_key(lead)
        received_briefs = []
        for record in _all_records(lead_key):
            brief_body = record.get("body")
            if (record.get("sender") != lead["name"]
                    or record.get("sender_key") not in (None, lead_key)
                    or record.get("target") not in (sender["name"], sender["role"])
                    or _record_state(record) != "delivered"
                    or not isinstance(brief_body, str)
                    or not _BRIEF_POINTER.search(brief_body)):
                continue
            stamp = context._timestamp(record.get("delivered_at") or record.get("updated_at"))
            if stamp is not None:
                received_briefs.append((stamp, brief_body))
        if not received_briefs:
            return ""
        _, latest = max(received_briefs)
        pointers = briefs.pointer_paths(latest)
        if len(pointers) != 1:
            return ""
        brief_text = pointers[0].read_text(encoding="utf-8-sig")
        return report_coverage.advisory(brief_text, body[len(header):])
    except (OSError, ValueError, RuntimeError):
        return ""


def _task_closed(task_id: object) -> bool:
    if not isinstance(task_id, str) or not task_id:
        return False
    try:
        task = ledger.default_ledger().get_task(task_id)
    except Exception:
        return False
    return task.get("status") in ledger.Ledger.CLOSED_STATUSES


def _policy() -> dict:
    try:
        return usage.load_policy()
    except (OSError, ValueError, TypeError):
        return {}


def _is_lead(destination: host.Member, policy: dict) -> bool:
    return str(destination.get("role") or "") == str(policy.get("lead_role", "lead"))


# Used when policy.json is missing or unreadable, so worker briefs never become
DEFAULT_WORK_TTL_SECONDS = 86400.0
DEFAULT_PENDING_MAX_AGE_S = 1800.0


def _work_ttl_seconds(policy: dict) -> float:
    say_policy = policy.get("say")
    raw = say_policy.get("work_ttl_seconds") if isinstance(say_policy, dict) else None
    if (isinstance(raw, (int, float)) and not isinstance(raw, bool)
            and math.isfinite(raw) and raw > 0):
        return float(raw)
    return DEFAULT_WORK_TTL_SECONDS


def _resubmit_wait_seconds(policy: dict) -> float:
    say_policy = policy.get("say")
    raw = say_policy.get("resubmit_wait_seconds") if isinstance(say_policy, dict) else None
    if (isinstance(raw, (int, float)) and not isinstance(raw, bool)
            and math.isfinite(raw) and raw > 0):
        return float(raw)
    return RESUBMIT_WAIT_SECONDS


def _pending_max_age_s(policy: dict) -> float:
    say_policy = policy.get("say")
    raw = say_policy.get("pending_max_age_s") if isinstance(say_policy, dict) else None
    if (isinstance(raw, (int, float)) and not isinstance(raw, bool)
            and raw > 0 and math.isfinite(raw)):
        return float(raw)
    return DEFAULT_PENDING_MAX_AGE_S


def _pending_age_expiry_reason(
    record: dict,
    policy: dict,
    *,
    now: datetime.datetime | None = None,
) -> str | None:
    created = context._timestamp(record.get("created_at"))
    if created is None:
        return None
    current = now or datetime.datetime.now(datetime.timezone.utc)
    age_s = (current - created).total_seconds()
    if age_s < _pending_max_age_s(policy):
        return None
    return f"age {int(age_s)}s"


def _record_expiry_reason(record: dict, *, now: datetime.datetime | None = None) -> str | None:
    expires_at = record.get("expires_at")
    if expires_at is None:
        return None
    expires = context._timestamp(expires_at)
    if expires is None:
        return None
    current = now or datetime.datetime.now(datetime.timezone.utc)
    if expires <= current:
        return f"expired {expires.isoformat()}"
    return None


def _classify_sweep(
    path: Path,
    record: dict,
    state: str,
    *,
    lead_target: bool | None = None,
    team: str = "",
    policy: dict | None = None,
    now: datetime.datetime | None = None,
    status_lookup=None,
    scan_cache: dict | None = None,
    scan_root: Path | None = None,
) -> tuple[str, str]:
    """The read-only sweep decision for one unresolved outbox record."""
    if lead_target is None:
        lead_target = _record_targets_lead(record, team=team, policy=policy)
    reason = _retry_expiry_reason(
        path, record, lead_target=lead_target, team=team, policy=policy,
        now=now, status_lookup=status_lookup)
    if reason is None and state in RETRYABLE_STATES and state != "queued-busy":
        reason = _pending_age_expiry_reason(record, policy or {}, now=now)
    if reason is None and not lead_target and state == "uncertain":
        reason = _record_expiry_reason(record, now=now)
        if reason is None and _task_closed(record.get("task_id")):
            reason = f"task {record.get('task_id')} is closed"
    if reason is not None:
        return "expire", reason
    if not lead_target and state in {"pending", "queued-busy", "uncertain"}:
        directory = _briefs_directory_for_record_path(path)
        replacement = _newer_delivered_equivalent(
            record, scan_cache=scan_cache, scan_root=scan_root)
        if replacement is not None:
            problem = _brief_identity_problem(record, directory, require_proof=True)
            if problem is None:
                return "expire", f"equivalent delivered by {replacement.get('id')}; no send"
            return "keep", problem
        competes = _newer_delivered_textual_match(
            record, scan_cache=scan_cache, scan_root=scan_root) is not None
        problem = _brief_identity_problem(record, directory, require_proof=competes)
        if problem is not None:
            return "keep", problem
    if state in RETRYABLE_STATES:
        return "resend", state
    return "keep", state


def _expiry_output(reason: str, lead_report: str | None) -> str:
    if lead_report is not None and reason.startswith("age "):
        return f"{reason}\n{lead_report}"
    return reason


def _ordinary_followup(body: object) -> bool:
    return (isinstance(body, str) and bool(body.strip()) and not _is_brief_pointer_message(body)
            and not body.lstrip().lower().startswith("[team report"))



def _briefs_directory_for_outbox(outbox: Path) -> Path | None:
    if outbox.name == "outbox":
        return outbox.parent / ".hx" / "briefs"
    if outbox.parent.name == "outbox" and outbox.parent.parent.name == ".hx":
        return outbox.parent.parent.parent / ".hx" / "briefs"
    return None


def _briefs_directory_for_record_path(path: Path) -> Path | None:
    root = _record_project_root(path)
    return (root / ".hx" / "briefs") if root is not None else None


def _is_local_brief_pointer(body: object) -> bool:
    if not isinstance(body, str) or cloud_brief.is_pointer(body):
        return False
    try:
        return briefs.has_dispatch_pointer(body)
    except (TypeError, ValueError, OSError):
        return False


def _local_brief_fingerprints(body: object, directory: Path | None = None) -> list[str] | None:
    if not _is_local_brief_pointer(body):
        return None
    try:
        pointers = briefs.dispatch_paths(body, directory)
    except (briefs.BriefError, OSError, ValueError):
        return None
    if not pointers:
        return None
    try:
        return [hashlib.sha256(pointer.read_bytes()).hexdigest() for pointer in pointers]
    except OSError:
        return None


def _valid_brief_fingerprints(value: object) -> bool:
    return (isinstance(value, list) and bool(value)
            and all(isinstance(item, str) and re.fullmatch(r"[0-9a-f]{64}", item) for item in value))


def _intent_revision(record: dict) -> tuple:
    result = [
        (field, str(record.get(field)).strip())
        for field in ("revision", "brief_revision", "reference")
        if record.get(field) is not None
    ]
    fingerprints = record.get("brief_fingerprints")
    if _valid_brief_fingerprints(fingerprints):
        result.append(("brief_fingerprints", tuple(fingerprints)))
    return tuple(result)


def _normalised_intent_reference(record: dict) -> tuple[str, str] | None:
    body = record.get("body", record.get("text"))
    if not isinstance(body, str) or not body.strip() or body.lstrip().lower().startswith("[team report"):
        return None
    text = body.replace("\r\n", "\n").replace("\r", "\n")
    pieces = []
    last = 0
    for match in _BRIEF_POINTER_FILE.finditer(text):
        left = match.start()
        while left > 0 and text[left - 1] not in " \t\n`'\"<>()[]{}":
            left -= 1
        if left < last:
            left = last
        pieces.append(text[last:left])
        pieces.append(text[left:match.end()].replace("\\", "/").casefold())
        last = match.end()
    pieces.append(text[last:])
    return ("text", "".join(pieces))


def _base_intent_match(older: dict, newer: dict) -> bool:
    if older.get("id") is not None and older.get("id") == newer.get("id"):
        return False
    if older.get("control") or newer.get("control") or older.get("unverified_sender") or newer.get("unverified_sender"):
        return False
    if not older.get("sender") or older.get("sender") != newer.get("sender"):
        return False
    old_key, new_key = older.get("sender_key"), newer.get("sender_key")
    if old_key and new_key and old_key != new_key:
        return False
    old_target = str(older.get("target") or "").strip().casefold()
    new_target = str(newer.get("target") or "").strip().casefold()
    old_session = str(older.get("session_id") or "").strip()
    new_session = str(newer.get("session_id") or "").strip()
    old_task = str(older.get("task_id") or "").strip().upper()
    new_task = str(newer.get("task_id") or "").strip().upper()
    if (not old_target or old_target != new_target or not old_session or old_session != new_session
            or not old_task or old_task != new_task):
        return False
    before = _normalised_intent_reference(older)
    after = _normalised_intent_reference(newer)
    if not before or before != after:
        return False
    old_created = context._timestamp(older.get("created_at"))
    new_created = context._timestamp(newer.get("created_at"))
    return old_created is not None and new_created is not None and old_created < new_created


def _equivalent_delivered_intent(older: dict, newer: dict) -> bool:
    if _record_state(newer) != "delivered" or newer.get("delivered") is not True:
        return False
    if not _base_intent_match(older, newer):
        return False
    if _intent_revision(older) != _intent_revision(newer):
        return False
    old_body = older.get("body", older.get("text"))
    new_body = newer.get("body", newer.get("text"))
    old_local = _is_local_brief_pointer(old_body)
    new_local = _is_local_brief_pointer(new_body)
    if old_local or new_local:
        if not (old_local and new_local):
            return False
        old_fingerprints = older.get("brief_fingerprints")
        new_fingerprints = newer.get("brief_fingerprints")
        if not (_valid_brief_fingerprints(old_fingerprints)
                and _valid_brief_fingerprints(new_fingerprints)):
            return False
        if old_fingerprints != new_fingerprints:
            return False
    return True


def _brief_identity_problem(record: dict, directory: Path | None, *,
                            require_proof: bool = False) -> str | None:
    body = record.get("body", record.get("text"))
    if not _is_local_brief_pointer(body):
        return None
    expected = record.get("brief_fingerprints")
    if not _valid_brief_fingerprints(expected):
        return "brief fingerprint missing; reconcile before resend" if require_proof else None
    try:
        pointers = briefs.dispatch_paths(body, directory)
    except (briefs.BriefError, OSError, ValueError):
        return "brief pointer unreadable; reconcile before resend"
    if len(pointers) != len(expected):
        return "brief identity changed; reconcile before resend"
    current = []
    try:
        for pointer in pointers:
            current.append(hashlib.sha256(pointer.read_bytes()).hexdigest())
    except OSError:
        return "brief content unreadable; reconcile before resend"
    if tuple(current) != tuple(expected):
        return "brief content changed; reconcile before resend"
    return None


def _sibling_records(
    key: str,
    scan_cache: dict | None,
    scan_root: Path | None,
) -> list[dict]:
    if scan_cache is None:
        return _all_records(key)
    entries = _cached_sender_entries(key, scan_cache, scan_root)
    return [record for _path, record in entries if record is not None]


def _newer_delivered_textual_match(
    record: dict,
    sender_key: str | None = None,
    *,
    scan_cache: dict | None = None,
    scan_root: Path | None = None,
) -> dict | None:
    key = sender_key or record.get("sender_key")
    if not isinstance(key, str) or not key:
        return None
    try:
        siblings = _sibling_records(key, scan_cache, scan_root)
    except (OSError, ValueError):
        return None
    return next((sibling for sibling in siblings
                 if _record_state(sibling) == "delivered" and sibling.get("delivered") is True
                 and _base_intent_match(record, sibling)), None)


def _newer_delivered_equivalent(
    record: dict,
    sender_key: str | None = None,
    *,
    scan_cache: dict | None = None,
    scan_root: Path | None = None,
) -> dict | None:
    key = sender_key or record.get("sender_key")
    if not isinstance(key, str) or not key:
        return None
    try:
        siblings = _sibling_records(key, scan_cache, scan_root)
    except (OSError, ValueError):
        return None
    return next((sibling for sibling in siblings if _equivalent_delivered_intent(record, sibling)), None)


def _replaces_followup(older: dict, newer: dict) -> bool:
    if _equivalent_delivered_intent(older, newer):
        return True
    if (not newer.get("auto_supersede") or newer.get("unverified_sender")
            or not _ordinary_followup(older.get("body", older.get("text")))
            or not _ordinary_followup(newer.get("body", newer.get("text")))):
        return False
    if any(older.get(key) != newer.get(key) for key in ("sender", "target", "session_id", "task_id")):
        return False
    before = context._timestamp(older.get("created_at"))
    after = context._timestamp(newer.get("created_at"))
    return before is not None and after is not None and before < after


def _obsolete_state(
    path: Path,
    sender_key: str,
    record: dict,
    destination: host.Member,
    policy: dict,
) -> tuple[str, str] | None:
    """The worker-record transition this delivery must take, or None to send.

    Lead reports are classified by the resolved destination role before this
    runs. For worker records an explicit expiry wins; a missing expiry falls
    back to `created_at` plus the policy work TTL. An expiry that cannot be
    proven becomes `uncertain`, because reconciliation is safer than either
    terminal cancellation or a blind send.
    """
    expires_at = record.get("expires_at")
    expires = context._timestamp(expires_at) if expires_at is not None else None
    unknown = None
    if expires_at is not None and expires is None:
        unknown = "invalid expires_at; reconcile before resend"
    elif expires is None:
        created = context._timestamp(record.get("created_at"))
        ttl = _work_ttl_seconds(policy)
        if created is None:
            if ttl is not None:
                unknown = "missing or invalid created_at; reconcile before resend"
        elif ttl is not None:
            expires = created + datetime.timedelta(seconds=ttl)
    if expires is not None and expires <= datetime.datetime.now(datetime.timezone.utc):
        return "cancelled", f"expired {expires.isoformat()}"
    task_id = record.get("task_id")
    if _task_closed(task_id):
        return "cancelled", f"task {task_id} is closed"
    old_session = str(record.get("session_id") or "")
    new_session = str(destination.get("session_id") or "")
    if old_session and new_session and old_session != new_session:
        return "cancelled", f"destination session changed from {old_session} to {new_session}"
    record_id = str(record.get("id") or path.stem)
    target = str(record.get("target") or "")
    briefs_directory = _briefs_directory_for_record_path(path)
    for sibling in _all_records(sender_key):
        if _record_state(sibling) in ("cancelled", "expired", "failed"):
            continue
        explicit = sibling.get("supersedes") == record_id and sibling.get("target") == target
        if explicit:
            return "cancelled", f"superseded by {sibling.get('id')}"
        if _replaces_followup(record, sibling):
            if _equivalent_delivered_intent(record, sibling):
                problem = _brief_identity_problem(record, briefs_directory, require_proof=True)
                if problem is not None:
                    return "uncertain", problem
            return "cancelled", f"superseded by {sibling.get('id')}"
    if unknown is not None:
        return "uncertain", unknown
    competes = _newer_delivered_textual_match(record, sender_key) is not None
    problem = _brief_identity_problem(record, briefs_directory, require_proof=competes)
    if problem is not None:
        return "uncertain", problem
    return None


def _claim_path(path: Path) -> Path:
    return path.with_name(f"{path.name}.claim")


def _release_claim(path: Path) -> None:
    try:
        _claim_path(path).unlink()
    except OSError:
        pass


def _claim(path: Path) -> str:
    claim = _claim_path(path)
    try:
        fd = os.open(claim, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        try:
            age = time.time() - claim.stat().st_mtime
        except OSError:
            age = CLAIM_STALE_SECONDS + 1
        if age <= CLAIM_STALE_SECONDS:
            return "busy"
        # An accepted lead report already saw its one transport attempt; a dead
        # sweep claim must leave it acceptable to the next print sweep.
        record = _read_record(path)
        if record is not None and _record_state(record) == "accepted":
            _release_claim(path)
            return "stale"
        # The claimant may have delivered before dying; never replay it.
        _write_state(path, "uncertain", note="stale delivery claim")
        _release_claim(path)
        return "stale"
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps({"pid": os.getpid(), "at": _now()}))
            handle.flush()
            os.fsync(handle.fileno())
    except Exception:
        _release_claim(path)
        raise
    return "claimed"


def _expire_record_under_claim(
    path: Path,
    *,
    team: str,
    policy: dict,
    status_lookup=None,
) -> tuple[str, str | None]:
    """Expire one record only after re-reading it under the delivery claim."""
    claimed = _claim(path)
    if claimed != "claimed":
        return claimed, None
    try:
        record = _read_record(path)
        if record is None:
            return "unreadable", None
        state = _record_state(record)
        if state in ("delivered", "swept", "failed", "cancelled", "expired"):
            return "terminal", None
        action, reason = _classify_sweep(
            path, record, state, team=team, policy=policy, status_lookup=status_lookup)
        if action != "expire":
            return "kept", None
        _write_state(path, "expired", note=reason)
        return "expired", reason
    finally:
        _release_claim(path)


def _delivery_state(result: host.SendResult) -> tuple[str, str | None]:
    """Transport acceptance is separate from the agent-work signal.

    A turn in the response means the text went in. An explicit host refusal
    means a retry is safe. Anything else is uncertain and needs reconciliation,
    never a blind replay.
    """
    reason = result["reason"]
    if reason in UNSENT_REASONS:
        return "pending", str(reason)
    turn = result["turn"]
    if isinstance(turn, int) and not isinstance(turn, bool):
        return "delivered", None
    if result["started"] is True and result["status"] not in ("blocked", "error"):
        return "delivered", None
    return "uncertain", str(reason or "delivery not confirmed")


def _pointer_message(sender: str, path: Path, *, marker: str | None = None) -> str | None:
    try:
        record = path.resolve()
    except OSError:
        return None
    text = (f"{marker} Read {record}." if marker
            else with_header(sender, f"Long report ready. Read {record}."))
    return text if len(text) <= POINTER_MAX_CHARS else None


def _admit_delivery(
    name: str, holder: str, destination: host.Member, *, control: bool = False,
) -> tuple[bool, str]:
    try:
        led = ledger.default_ledger()
        if not control:
            context.clear_verified_reset_hold(destination, led, _policy())
            context.release_verified_compact_replacement(destination, led)
        return led.admit_delivery(
            name,
            holder,
            session_id=context._session(destination),
            wait_seconds=DELIVERY_WAIT_SECONDS,
            control=control,
        )
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, ledger.LockTimeout) as exc:
        return False, f"admission unavailable: {exc}"


def _release_delivery(agent: str, holder: str) -> None:
    try:
        ledger.default_ledger().release_delivery(agent, holder)
    except Exception:
        pass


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
            screen = detected.read(name, lines=30)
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
    team = str(destination.get("team") or "")
    specs = policy.get("team_v1") or {}
    parent = str((specs.get(role) or {}).get("parent") or "")
    if parent:
        return parent
    if role == "astra-deep":
        return "astra"
    if role == "opencode" and team:
        try:
            ownership = fly.status(team, destination)
        except (OSError, ValueError, ledger.LockTimeout):
            return None
        holder = str(ownership.get("holder") or "")
        prefix = team + "-"
        return holder[len(prefix):] if holder.startswith(prefix) else holder or None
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
    receiver = {
        "name": str(destination.get("name") or ""),
        "role": str(destination.get("role") or ""),
        "kind": str(destination.get("kind") or ""),
        "model": destination.get("model"),
        "cwd": destination.get("cwd"),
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
    if first in {"MERGE", "PUSH", "GOLIVE", "ACTIVATE"}:
        return "merge"
    if first == "RELEASED":
        return "release"
    if first == "RAM":
        return "ram"
    if first == "DEFECT":
        return "defect"
    return "ordinary"


def _route_error(sender: host.Member, destination: host.Member, correct: str) -> str:
    return (f"v1 ownership route refused: {sender['role']} cannot message {destination['role']} directly; "
            f"use {correct}")


def _opencode_ownership(sender: host.Member, roster: dict[str, host.Member],
                        destination: host.Member) -> tuple[dict | None, str | None]:
    seat = roster.get(f"{sender['team']}-opencode")
    if seat is None and destination.get("role") == "opencode":
        seat = destination
    if seat is None:
        return None, "flying seat ownership unavailable"
    try:
        return fly.status(sender["team"], seat), None
    except (OSError, ValueError, ledger.LockTimeout):
        return None, "flying seat ownership unavailable"


def _v1_route_refusal(sender: host.Member, destination: host.Member, message: str,
                      policy: dict, roster: dict[str, host.Member]) -> str | None:
    """Creator-owned v1 communication matrix, keyed by verified Member identity.

    Message text can narrow an otherwise reserved purpose, but never widens a
    route. Unknown legacy flat-roster roles keep their pre-v1 behavior.
    """
    specs = team_structure.v1_seats(policy, (member.get("role") for member in roster.values()))
    if not specs:
        return None
    lead_role = str(policy.get("lead_role", "lead"))
    source = str(sender.get("role") or "")
    target = str(destination.get("role") or "")
    known = {lead_role, "astra", "sol1", "sol2", "cloud1", "cloud2", "opencode", "astra-deep"}
    if source not in known or target not in known:
        return None
    if source == target:
        return _route_error(sender, destination, "another seat")
    if _purpose(message, sender) == "spoofed":
        return _route_error(sender, destination, "a message header naming the verified sender")

    if target == "opencode":
        ownership, problem = _opencode_ownership(sender, roster, destination)
        if problem or ownership is None:
            return "v1 ownership route refused: flying seat ownership unavailable"
        if fly.is_holder(sender, ownership):
            return None
        holder = ownership.get("holder")
        if holder:
            holder_role = holder.rsplit("-", 1)[-1]
            return _route_error(sender, destination, f"the claiming Sol `{holder_role}`")
        return _route_error(sender, destination,
                            "the flying seat lifecycle: `hx fly allocate <pod>` then the allocated Sol's `hx fly claim <Q>`")
    if source == "opencode":
        ownership, problem = _opencode_ownership(sender, roster, destination)
        if problem or ownership is None:
            return "v1 ownership route refused: flying seat ownership unavailable"
        holder = str(ownership.get("holder") or "")
        if not holder:
            return _route_error(sender, destination, "no one; unclaimed DeepSeek waits")
        if target == holder.rsplit("-", 1)[-1]:
            claim_task = str(ownership.get("task") or "").upper()
            refs = {ref.upper() for ref in re.findall(r"\b[PFQ]-\d+\b", str(message or ""), re.IGNORECASE)}
            if refs and claim_task not in refs:
                return _route_error(sender, destination,
                                    f"the current claim {claim_task or 'without a task'}; start a new claim for this report")
            return None
        return _route_error(sender, destination, f"the claiming Sol `{holder.rsplit('-', 1)[-1]}`")

    if source in {"cloud1", "cloud2"}:
        parent = str((specs.get(source) or {}).get("parent") or ("sol1" if source == "cloud1" else "sol2"))
        if target == parent:
            return None
        return _route_error(sender, destination, f"`hx say {parent}`")

    if source == "astra-deep" or target == "astra-deep":
        # Creator, 19 Dec (Q-2119): the lead routes deep Astra; Astra keeps the pods.
        if {source, target} in ({"astra", "astra-deep"}, {lead_role, "astra-deep"}):
            return None
        return _route_error(sender, destination, "`hx say astra`")

    if source == lead_role:
        if target in {"astra", "sol1", "sol2"}:
            return None
        return _route_error(sender, destination, "the owning Sol instead of a worker")
    if source == "astra":
        if target in {lead_role, "sol1", "sol2"}:
            return None
        return _route_error(sender, destination, "the owning Sol instead of a worker")

    purpose = _purpose(message, sender)
    if source == "sol1":
        if target == "cloud1":
            return None
        if target == "astra" and purpose in {"report", "merge", "release", "ram"}:
            return None
        if target == "sol2" and purpose == "defect":
            return None
        correct = "`hx say astra` for reports/merge or `DEFECT ...` to sol2"
    elif source == "sol2":
        if target == "cloud2":
            return None
        if target == lead_role and purpose == "merge":
            return None
        if target == lead_role and purpose == "release":
            seat = roster.get(f"{sender['team']}-opencode")
            if seat is not None:
                try:
                    if fly.release_route(sender, seat) == lead_role:
                        return None
                except (OSError, ValueError, ledger.LockTimeout):
                    pass
        if target == "astra" and purpose in {"report", "merge", "release", "ram"}:
            return None
        correct = "`hx say astra` for reports/merge requests, RELEASED/RAM; `hx say lead` for reserved merge or recorded Pod2 RELEASED"
    else:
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
    if role == "opencode":
        try:
            ownership = fly.status(sender["team"], destination)
        except (OSError, ValueError, ledger.LockTimeout):
            return "failed", "flying seat ownership unavailable"
        if not fly.is_holder(sender, ownership):
            if ownership.get("holder"):
                return "failed", f"flying seat held by {ownership['holder']}; only the claiming Sol may use it"
            return "failed", "flying seat unclaimed; use hx fly allocate <pod> then the allocated Sol's hx fly claim <Q>"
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
            and destination.get("role") in {str(policy.get("lead_role", "lead")), "astra", "astra-deep", "sol1", "sol2"}
            and bool(team_structure.v1_seats(policy, (m.get("role") for m in (roster or {}).values()))))


def _steering_refusal(detected: host.Host, sender: host.Member, destination: host.Member,
                      policy: dict, unverified: bool) -> str | None:
    if unverified or not _is_lead(sender, policy):
        return "--now requires the verified team lead"
    if not isinstance(detected, host.HcHost) or destination["kind"] != "codex":
        return "--now requires a Codex seat in the Herdr app"
    return None


def _superseded_record(sender_key: str, sender: str, target: str, record_id: str
                       ) -> tuple[Path, dict] | None:
    if not re.fullmatch(r"[0-9a-f]{32}", record_id):
        return None
    paths = {_outbox_dir(sender_key) / f"{record_id}.json",
             _outbox_dir(sender_key, legacy=True) / f"{record_id}.json"}
    matches = [(path, record) for path in paths if (record := _read_record(path))
               and record.get("id") == record_id and record.get("sender") == sender
               and record.get("target") == target]
    return matches[0] if len(matches) == 1 else None


def _cancel_superseded(sender_key: str, sender: str, target: str, old_id: str, new_id: str,
                       *, automatic: dict | None = None) -> None:
    old = _superseded_record(sender_key, sender, target, old_id)
    if not old or old_id == new_id:
        return
    path, _ = old
    if _claim(path) != "claimed":
        return
    try:
        record = _read_record(path)
        if (record and _record_state(record) in RETRYABLE_STATES
                and not str(record.get("body") or "").startswith("[team report")
                and (automatic is None or _replaces_followup(record, automatic))):
            _write_state(path, "cancelled", note=f"superseded by {new_id}")
    finally:
        _release_claim(path)


def _drop_codex_followup(detected: host.Host, sender: host.Member, destination: host.Member,
                         name: str, replacement: dict) -> str | None:
    old = _superseded_record(_sender_key(sender), sender["name"], name, replacement["supersedes"])
    if not old:
        return None
    path, record = old
    if _record_state(record) not in {"delivered", "uncertain"}:
        return None
    if record.get("session_id") and record["session_id"] != destination.get("session_id"):
        return None
    text = record.get("text")
    if not isinstance(text, str) or not text:
        return None
    key = _codex_input_key(text)
    screen, staged = _read_composer(detected, name, "codex")
    if key not in _codex_followups(screen):
        return None
    if _claim(path) != "claimed":
        return "superseded follow-up delivery is in flight"
    try:
        if not _codex_pop_followup(detected, destination, name, screen, staged, key):
            return "superseded follow-up is not the last uniquely identified Codex queue entry"
        if not detected.press(destination, "ctrl+u"):
            return "could not clear superseded Codex draft"
        screen, staged = _read_composer(detected, name, "codex")
        if staged is None or not host._composer_empty(staged, "codex") or key in _codex_followups(screen):
            return "could not verify removal of superseded Codex follow-up"
        _write_state(path, "cancelled", note=f"superseded by {replacement['id']}")
    finally:
        _release_claim(path)
    return None


OPENCODE_WARNING_REFUSAL_KIND = "opencode-warning-hides-composer"


def _refuse_opencode_warning(path: Path, screen: str, kind: str, staged: str | None,
                             where: str) -> tuple[str, str, tuple[str, str]] | None:
    if kind != "opencode" or not host.opencode_max_listeners_warning(screen):
        return None
    if staged is not None and not host.opencode_warning_hides_composer(screen):
        return None
    reason = (
        f"{OPENCODE_WARNING_REFUSAL_KIND}: OpenCode MaxListenersExceededWarning hides the composer; "
        "no message was sent and no Enter/Tab or recovery key was pressed; "
        "owner safe recovery: inspect and restart the leaking OpenCode pane, confirm an empty composer, "
        "then retry or send a new message; do not force."
    )
    _write_state(path, "failed", note=f"refused: {reason}", refusal_kind=OPENCODE_WARNING_REFUSAL_KIND,
                 refusal_reason=reason, no_send=True)
    return "failed", reason, (where, "refused")


def _deliver(
    detected: host.Host,
    sender_member: host.Member,
    target: str,
    body: str,
    path: Path,
    *,
    force: bool = False,
    control: bool | None = None,
    retry: bool = False,
    roster: dict[str, host.Member] | None = None,
    ram: dict | None = None,
) -> tuple[str, str | None, tuple[str, str]]:
    sender = sender_member["name"]
    try:
        name, destination = resolve(sender_member, target, roster)
        where = str(destination["address"]) or name
    except ValueError:
        where = target
    claimed = _claim(path)
    if claimed == "busy":
        return "pending", "delivery in flight", (where, "pending")
    if claimed == "stale":
        return "uncertain", "stale delivery claim", (where, "uncertain")
    release = True
    transport_started = False
    lead_report_intent = False
    delivery_agent: str | None = None
    delivery_holder: str | None = None
    try:
        current = _read_record(path)
        if current is None:
            return "uncertain", "record unreadable under claim", (where, "uncertain")
        current_state = _record_state(current)
        if current_state == "expired":
            return "expired", None, (where, "expired")
        if current_state not in RETRYABLE_STATES:
            return current_state, current.get("note"), (where, _OUTCOME_WORDS.get(current_state, "uncertain"))
        try:
            text = with_header(sender, body)
        except ValueError as exc:
            _write_state(path, "failed", note=f"undeliverable: {exc}")
            return "failed", f"undeliverable: {exc}", (target, "failed")
        policy = _policy()
        marker = current.get("unverified_sender")
        explicit_now = current.get("now") is True
        resolution_error = None
        try:
            if retry and policy.get("team_v1") and isinstance(detected, host.HcHost):
                roster = detected.team(sender_member["team"] + "-")
                if team_structure.v1_seats(policy, (member.get("role") for member in roster.values())):
                    ram = seat_memory.record("say", sender_member["team"], list(roster.values()))
            name, destination = resolve(sender_member, target, roster)
            work = not _is_lead(destination, policy)
        except ValueError as exc:
            resolution_error = exc
            lead_role = str(policy.get("lead_role", "lead"))
            lead_name = f"{sender_member['team']}-{lead_role}"
            name = lead_name if target == lead_role else target
            work = name != lead_name
        created = context._timestamp(current.get("created_at")) if retry else None
        lead_report = None if work else (f"{marker} {text}" if marker else text)
        status_lookup = _cached_status_lookup()
        if retry:
            action, expiry_reason = _classify_sweep(
                path, current, current_state, lead_target=not work,
                policy=policy, status_lookup=status_lookup)
            if action == "expire":
                _write_state(path, "expired", note=expiry_reason)
                output = _expiry_output(expiry_reason, lead_report)
                return "expired", output, (name, "expired")
        if retry and current_state != "queued-busy":
            if work and (created is None or created > datetime.datetime.now(datetime.timezone.utc)):
                note = "missing or invalid created_at; reconcile before resend"
                _write_state(path, "uncertain", note=note)
                return "uncertain", note, (where, "uncertain")
        if resolution_error is not None:
            note = f"undeliverable: {resolution_error}"
            _write_state(path, "failed", note=note)
            return "failed", note, (target, "failed")
        where = str(destination["address"]) or name
        sender_key = _sender_key(sender_member)
        if work:
            transition = _obsolete_state(path, sender_key, current, destination, policy)
            if transition is not None:
                state, note = transition
                _write_state(path, state, note=note)
                return state, note, (where, _OUTCOME_WORDS.get(state, "uncertain"))
        route_refusal = _v1_route_refusal(sender_member, destination, body, policy, roster or {})
        if route_refusal:
            note = f"refused: {route_refusal}"
            _write_state(path, "failed", note=note)
            return "failed", note, (where, "failed")
        if (destination.get("role") == "opencode"
                and team_structure.v1_seats(policy, (member.get("role") for member in (roster or {}).values()))):
            ownership, problem = _opencode_ownership(sender_member, roster or {}, destination)
            record_task = str(current.get("task_id") or "")
            claim_task = str((ownership or {}).get("task") or "")
            if problem or ownership is None:
                note = "refused: flying seat ownership unavailable"
                _write_state(path, "failed", note=note)
                return "failed", note, (where, "failed")
            if not record_task or claim_task.casefold() != record_task.casefold():
                note = (f"refused: flying seat claim is for {claim_task or 'no task'}, "
                        f"not {record_task or 'an unbound message'}; claim the exact task before replay")
                _write_state(path, "failed", note=note)
                return "failed", note, (where, "failed")
        try:
            _validate_report_owner(body, destination, policy, roster)
        except briefs.BriefError as exc:
            note = f"refused: {exc}"
            _write_state(path, "failed", note=note)
            return "failed", note, (where, "failed")
        lead_seat = _v1_codex_lead(detected, destination, policy, roster)
        brief = _is_brief_pointer_message(body)
        steering = explicit_now or (lead_seat and not brief and not marker)
        if explicit_now:
            refusal = _steering_refusal(detected, sender_member, destination, policy, bool(marker))
            if refusal:
                _write_state(path, "failed", note=refusal)
                return "failed", refusal, (where, "failed")
        if marker and work:
            _write_state(path, "failed", note="unverified sender may only report to the lead")
            return "failed", "unverified sender may only report to the lead", (where, "failed")
        admission = _v1_admission(sender_member, destination, body, policy, roster or {},
                                  (ram or {}).get("free_gb"), control=bool(force or control or current.get("control")))
        if admission:
            state, note = admission
            _write_state(path, state, note=note)
            return state, note, (where, state)
        if work and not force and not current.get("control"):
            try:
                _validate_brief_for_receiver(body, destination, policy, detected, emit_notes=retry, roster=roster)
            except briefs.BriefError as exc:
                _write_state(path, "failed", note=f"refused: {exc}")
                return "failed", f"refused: {exc}", (where, "failed")
        transition = _obsolete_state(path, sender_key, current, destination, policy) if work else None
        if lead_seat and not work and _ordinary_followup(body):
            replacement = next((record for record in _all_records(sender_key)
                                if _replaces_followup(current, record)
                                and _record_state(record) not in {"cancelled", "expired", "failed"}), None)
            if replacement:
                transition = "cancelled", f"superseded by {replacement['id']}"
        if transition is not None:
            state, note = transition
            _write_state(path, state, note=note)
            return state, note, (where, _OUTCOME_WORDS.get(state, "uncertain"))
        reason = None
        spec = (policy.get("team_v1") or {}).get(destination.get("role"), {})
        if work and roster and spec.get("slot"):
            if destination.get("kind") != devin.PROVIDER:
                reason = "cloud role is not a Devin pane"
            else:
                reason = team_structure.cloud_pane_problem(detected, destination, spec, roster)
        elif (work and not force and not current.get("control")
              and destination.get("kind") == devin.PROVIDER):
            usability = devin.devin_usable(policy)
            reason = None if usability["usable"] else usability["reason"]
        if reason:
            note = f"refused: {reason}"
            _write_state(path, "failed", note=note)
            return "failed", note, (where, "failed")
        published_cloud = False
        published_policy_digest = None
        compact_task = None
        attached_cloud = bool(spec.get("slot") and destination.get("kind") == devin.PROVIDER
                              and _cloud_prompt_policy_applies(detected, destination, policy, roster))
        cloud_line = None
        try:
            if body.startswith("Cloud brief "):
                published = cloud_brief.parse(body)
                if published is None:
                    raise ValueError("invalid published cloud brief pointer")
                if (not attached_cloud or sender_member.get("role") not in {policy.get("lead_role", "lead"), spec.get("parent")}):
                    raise ValueError("published cloud brief requires the verified Free attached pane and owning Sol or lead")
                if len(text) > POINTER_MAX_CHARS or marker:
                    raise ValueError("published cloud brief pointer exceeds the safe message size")
                if current.get("task_id") != published.task:
                    raise ValueError("published cloud brief task does not match the outbox record")
                brief_text = cloud_brief.verify(published, current.get("cloud_repo") or destination["cwd"])
                owner = _expected_report_owner(destination, policy, roster)
                if not owner:
                    raise ValueError("published cloud brief report owner unavailable")
                owner_error = _report_owner_text_error(brief_text, published.path, destination, owner)
                if owner_error:
                    raise ValueError(owner_error)
                published_policy_digest = cloud_brief.policy_digest()
                published_cloud = True
            elif spec.get("slot") and destination.get("kind") == devin.PROVIDER:
                if cloud_brief.too_long(body):
                    raise ValueError("cloud message too long; prepare and publish a brief, then use hx cloud worker send --published-ref")
                if attached_cloud:
                    if (force or control or current.get("control")) and not brief:
                        if retry and not current.get("cloud_control_receipt"):
                            raise ValueError("pending cloud control has no original published brief receipt binding")
                        compact_task, receipt_id, binding = _bound_cloud_control(sender_member, destination, body, current)
                        if not current.get("cloud_control_receipt"):
                            pin = {"cloud_control_receipt": receipt_id, "cloud_control_binding": binding,
                                   "task_id": compact_task}
                            _write_state(path, current_state, **pin)
                            current.update(pin)
                        cloud_line = cloud_brief.control_policy()
                    else:
                        cloud_line = devin.cloud_pane_denied_line() or _denied_line_for(destination)
                wire = f"{text} {cloud_line or ''}"
                if cloud_brief.too_long(wire):
                    raise ValueError("cloud message too long including boundary policy; prepare and publish a brief, then use hx cloud worker send --published-ref")
        except (ValueError, KeyError) as exc:
            note = f"refused: {exc}"
            _write_state(path, "failed", note=note)
            return "failed", note, (where, "failed")
        if not force and not steering and _under_pressure(name):
            return "pending", "pressure", (where, "pending")
        if work and not force and not steering and not current.get("control") and _over_pace(name, body):
            _write_state(path, "failed", note="refused: pool ahead of pace")
            return "failed", "refused: pool ahead of pace", (where, "failed")
        composer_kind = None
        screen = ""
        staged = None
        if (not isinstance(detected, host.HerdrHost)
                and destination["kind"] in host._COMPOSER_KINDS):
            composer_kind = str(destination["kind"])
            screen, staged = _read_composer(detected, name, composer_kind)
        screen_state = host.pane_state(screen, composer_kind) if composer_kind else "unknown"
        ordinary_worker_delivery = work and not force and not current.get("control")
        if not steering and (ordinary_worker_delivery or (lead_seat and brief)):
            worker_status = str(destination["status"])
            busy = (screen_state == "busy"
                    or (worker_status == "working" and screen_state != "idle"))
            if busy:
                hold = "worker working; queued until idle"
                _write_state(path, "queued-busy", note=hold, body=body, target=name,
                             text=text, session_id=destination.get("session_id"),
                             queued_at=_now())
                return "queued-busy", hold, (where, "queued-busy")
            if worker_status == "unknown":
                hold = "worker state unreadable"
                _write_state(path, "uncertain", note=hold)
                return "uncertain", hold, (where, "uncertain")
        line = "" if published_cloud else cloud_line
        if line is None:
            line = _prompt_policy_line(detected, destination, policy, roster)
        if line:
            text += " " + line
        if marker:
            text = f"{marker} {text}"
        pointer = (
            isinstance(detected, host.HcHost)
            and destination["kind"] == "codex"
            and len(body) > UNCONFIRMED_LONG_CHARS
        )
        if pointer:
            short = _pointer_message(sender, path, marker=marker)
            if short is None:
                _write_state(path, "pending", note="pointer too long")
                return "pending", "pointer too long", (where, "pending")
            text = short
        if not work and (advisory := _report_advisory(sender_member, destination, body)):
            text += f"\n{advisory}"
        _write_state(path, "pending", body=body, target=name, text=text,
                     pointer=pointer, session_id=destination.get("session_id"),
                     **({"task_id": compact_task} if compact_task else {}))
        if destination["status"] == "blocked":
            return "pending", "blocked", (where, "pending")
        if work:
            transition = _obsolete_state(
                path, _sender_key(sender_member), current, destination, policy)
            if transition is not None:
                state, note = transition
                _write_state(path, state, note=note)
                return state, note, (where, _OUTCOME_WORDS.get(state, "uncertain"))
        message_control = steering or force or (not retry and bool(
            (current.get("control") if control is None else control) or not work))
        holder = str(current.get("id") or path.stem)
        admitted, reason = _admit_delivery(name, holder, destination, control=message_control)
        # A control message must still arrive when the ledger itself is unreadable.
        unavailable = (reason or "").startswith("admission unavailable")
        if not admitted and not (message_control and unavailable):
            _write_state(path, "pending", note=reason or "compaction active")
            return "pending", reason or "compaction active", (where, "pending")
        if admitted:
            delivery_agent, delivery_holder = name, holder
        status_before = "unknown"
        before_screen = screen
        if composer_kind is not None:
            kind = composer_kind
            refused = _refuse_opencode_warning(path, screen, kind, staged, where)
            if refused is not None:
                return refused
            if staged is None:
                _write_state(path, "uncertain", note="no composer identified")
                return "uncertain", "no composer identified", (where, "uncertain")
            if not host._composer_empty(staged, kind):
                held = "queued-busy" if current_state == "queued-busy" else "pending"
                _write_state(path, held, note="composer not empty")
                return held, "composer not empty", (where, _OUTCOME_WORDS.get(held, "pending"))
            if kind in _SAME_TURN_COMPOSERS or kind == "codex":
                status_before = _host_status(detected, name)
                if kind in _SAME_TURN_COMPOSERS and screen_state == "idle":
                    status_before = "idle"
                if kind in _SAME_TURN_COMPOSERS and host._composer_working(screen, kind):
                    status_before = "working"
        if retry and current_state != "queued-busy":
            action, expiry_reason = _classify_sweep(
                path, current, current_state, lead_target=not work,
                policy=policy, status_lookup=status_lookup)
            if action == "expire":
                _write_state(path, "expired", note=expiry_reason)
                output = _expiry_output(expiry_reason, lead_report)
                return "expired", output, (name, "expired")
        # Q-1746: a report to the lead is at-least-once. Mark the intent to
        # send before the transport, so an interruption after this point is
        # sweepable; a transport that provably never started rewinds it below.
        lead_report_intent = not work and body.startswith("[team report")
        if lead_report_intent:
            _write_state(path, "accepted", note=KEPT_FOR_LEAD)
        if composer_kind in ("opencode", "devin"):
            before_screen, before_staged = _read_composer(detected, name, composer_kind)
            refused = _refuse_opencode_warning(path, before_screen, composer_kind, before_staged, where)
            if refused is not None:
                return refused
            if before_staged is None:
                _write_state(path, "uncertain", note="no composer identified")
                return "uncertain", "no composer identified", (where, "uncertain")
            if not host._composer_empty(before_staged, composer_kind):
                held = "queued-busy" if current_state == "queued-busy" else "pending"
                _write_state(path, held, note="composer not empty")
                return held, "composer not empty", (where, _OUTCOME_WORDS.get(held, "pending"))
        if steering and status_before not in {"working", "idle", "done"}:
            _write_state(path, "pending", note="Codex state unreadable before steer")
            return "pending", "Codex state unreadable before steer", (where, "pending")
        steer_busy = steering and status_before == "working"
        if lead_seat and brief and not explicit_now and status_before == "working":
            hold = "worker working; queued until idle"
            _write_state(path, "queued-busy", note=hold, queued_at=_now())
            return "queued-busy", hold, (where, "queued-busy")
        if steering and current.get("supersedes"):
            reason = _drop_codex_followup(detected, sender_member, destination, name, current)
            if reason:
                _write_state(path, "pending", note=reason)
                return "pending", reason, (where, "pending")
            before_screen, before_staged = _read_composer(detected, name, "codex")
            if before_staged is None or not host._composer_empty(before_staged, "codex"):
                _write_state(path, "pending", note="composer not empty after supersession")
                return "pending", "composer not empty after supersession", (where, "pending")
        idle_codex = (isinstance(detected, host.HcHost) and composer_kind == "codex"
                      and status_before in {"idle", "done"})
        idle_report = idle_codex and lead_seat and body.startswith("[team report")
        initial_recipient = _host_member(detected, name) if idle_codex else None
        if initial_recipient is not None:
            initial_recipient = initial_recipient.copy()
        cloud_seat = (policy.get("team_v1") or {}).get(destination.get("role"), {})
        cloud_parent = (isinstance(detected, host.HcHost) and cloud_seat.get("slot")
                        and sender_member.get("role") == cloud_seat.get("parent")
                        and status_before in {"idle", "done"} and not body.startswith("[team report"))
        parent_at_dispatch = _host_member(detected, sender) if cloud_parent else None
        initial_cloud_binding = None
        if published_cloud or compact_task:
            live_cloud = _host_member(detected, name)
            if (not live_cloud or not _cloud_prompt_policy_applies(detected, live_cloud, policy, roster)
                    or live_cloud.get("address") != destination.get("address")
                    or live_cloud.get("devin_resume_fingerprint") != destination.get("devin_resume_fingerprint")
                    or live_cloud.get("created_ms") != destination.get("created_ms")
                    or live_cloud.get("session_id") != destination.get("session_id")):
                note = "refused: cloud attachment changed before transport"
                _write_state(path, "failed", note=note)
                return "failed", note, (where, "failed")
            initial_cloud_binding = cloud_brief.pane_binding(live_cloud)
            if compact_task:
                try:
                    _bound_cloud_control(sender_member, live_cloud, body, current)
                except ValueError as exc:
                    note = f"refused: {exc}"
                    _write_state(path, "failed", note=note)
                    return "failed", note, (where, "failed")
        if work:
            transition = _obsolete_state(path, sender_key, current, destination, policy)
            if transition is not None:
                state, note = transition
                _write_state(path, state, note=note)
                return state, note, (where, _OUTCOME_WORDS.get(state, "uncertain"))
        sent_ms = int(time.time() * 1000)
        transport_started = True
        try:
            result = (detected.send_checked(name, text, if_status="working") if steer_busy
                      else detected.send_checked(name, text))
        except host.SendNotAttempted as exc:
            transport_started = False
            # Provably never sent (vanished target, missing hc): pending again.
            try:
                _write_state(path, "pending", note=str(exc))
            except OSError:
                pass
            return "pending", str(exc), (where, "pending")
        except Exception:
            # The send may have happened. Keep the claim so a later retry sees
            release = False
            if not lead_report_intent:
                try:
                    _write_state(path, "uncertain", note="send raised")
                except OSError:
                    pass
            raise
        state, reason = _delivery_state(result)
        outcome = _OUTCOME_WORDS.get(state, "uncertain")
        receipt_evidence: dict[str, object] = {
            "sent_turn": result.get("turn"), "session_id": destination.get("session_id"), "samples": []}
        check = None
        if idle_codex and state != "pending":
            if initial_recipient and initial_recipient["address"] != destination["address"]:
                initial_recipient = None
            def claim_enter() -> None:
                _write_state(path, "accepted" if idle_report or lead_report_intent else "uncertain",
                             note="idle draft Enter attempted; do not retry", idle_enter_attempted=True)

            outcome, reason = _idle_codex_receipt(
                detected, name, initial_recipient, sender_member, text, before_screen,
                result, claim_enter if admitted and not marker else None,
            )
            if not idle_report and reason == "no exact idle draft submission evidence" and state == "delivered":
                outcome, reason = _submission_evidence(
                    detected, name, result, text, sent_ms, status_before, receipt_evidence, before_screen,
                    observe_only=True,
                )
            state = "delivered" if outcome == "submitted" else "uncertain"
        if (idle_report and initial_recipient and initial_recipient["status"] in {"idle", "done"}
                and state == "uncertain"):
            source_role = sender_member.get("role")
            check = {
                "recipient": name,
                "address": where,
                "created_ms": initial_recipient.get("created_ms"),
                "turn": initial_recipient.get("turn"),
                "sent_at": sent_ms / 1000,
                "sender": sender,
                "source": "cloud finish" if source_role in {"cloud1", "cloud2"} else "local report",
                "flag_to": "astra" if roster and f"{sender_member['team']}-astra" in roster
                           else str(policy.get("lead_role", "lead")),
            }
            state, outcome, reason = "accepted", "kept", reason or "checking for a new turn, do not retry"
        elif state == "delivered" and not idle_codex:
            # The standalone CLI reports the provider response inline.
            if not isinstance(detected, host.HerdrHost):
                outcome, receipt_reason = _submission_evidence(
                    detected, name, result, text, sent_ms, status_before,
                    receipt_evidence, before_screen, steer=steer_busy)
                if outcome == "pending":
                    state = "pending"
                    reason = receipt_reason or "paste still staged"
                elif outcome == "uncertain":
                    state = "uncertain"
                    reason = receipt_reason or "sent; no submission evidence"
        note = reason
        if state == "uncertain" and not steering and not idle_codex and not isinstance(detected, host.HerdrHost):
            resumed = _resume_uncertain(
                detected, where, name, result["turn"],
                _resubmit_wait_seconds(policy), receipt_evidence)
            if resumed is not None:
                state, note, outcome = resumed
                reason = None if outcome == "lost-unstarted" else note
                if outcome == "lost-unstarted":
                    print(f"lost-unstarted: {name} did not start a turn; "
                          f"run `hc read {where}`", file=sys.stderr)
        # Q-1726/Q-1737: a lead report whose transport may have accepted the
        # text is accepted once; only the lead print sweep may surface it. It
        # is never sent again. A plain lead message keeps the prior uncertain
        # behaviour because the sweep does not read plain messages.
        if state == "uncertain" and not work and body.startswith("[team report"):
            state = "accepted"
            note = KEPT_FOR_LEAD
            reason = KEPT_FOR_LEAD
            outcome = "kept"
        if published_cloud and state == "delivered" and initial_cloud_binding:
            bound = cloud_brief.pane_binding(_host_member(detected, name))
            sent_turn = result.get("turn")
            if (bound and type(sent_turn) is int and bound["turn"] in {sent_turn, sent_turn + 1}
                    and all(bound.get(field) == value for field, value in initial_cloud_binding.items()
                            if field != "turn")):
                receipt_evidence["cloud_task_binding"] = bound
                receipt_evidence["cloud_policy_digest"] = published_policy_digest
        # Keep the claim until the outcome is durable: releasing it first lets a
        try:
            _write_state(path, state, note=note, receipt=outcome,
                         receipt_evidence=receipt_evidence,
                         history_extra="acknowledged"
                         if state == "delivered" and result.get("started") is True
                         else None)
        except OSError:
            if lead_report_intent:
                # The intent write is already accepted; a failed outcome marker
                # must not turn a maybe-delivered report into a lost one.
                return "accepted", KEPT_FOR_LEAD, (where, "kept")
            try:
                _write_state(path, "uncertain", note="outcome write failed")
            except OSError:
                # No durable state and no durable outcome: retain the claim so
                release = False
                return "uncertain", "outcome write failed; claim retained", (where, "uncertain")
            return "uncertain", "outcome write failed", (where, "uncertain")
        if (parent_at_dispatch and parent_at_dispatch["address"] == sender_member["address"]
                and state == "delivered" and type(result["turn"]) is int):
            check = {
                "parent_at_dispatch": {field: parent_at_dispatch.get(field)
                                       for field in ("address", "created_ms", "turn", "status")},
                "child": name, "child_address": where, "child_created_ms": destination.get("created_ms"),
                "child_turn": result["turn"], "sender": name, "recipient": sender, "sent_at": sent_ms / 1000,
                "source": "cloud finish", "flag_to": "astra" if roster and f"{sender_member['team']}-astra" in roster
                                                     else str(policy.get("lead_role", "lead")),
            }
        if check is not None:
            try:
                handoff_check.launch(path, check)
            except OSError as exc:
                print(f"handoff check could not start for {path.stem}: {exc}", file=sys.stderr)
        return state, reason, (where, outcome)
    except BaseException:
        if transport_started and release:
            if lead_report_intent:
                release = True
            else:
                release = False
                try:
                    _write_state(path, "uncertain", note="interrupted before durable receipt")
                except OSError:
                    pass
        raise
    finally:
        if delivery_agent is not None and delivery_holder is not None:
            _release_delivery(delivery_agent, delivery_holder)
        if release:
            _release_claim(path)


def has_report_since_brief(worker: str, lead: str) -> bool:
    worker_role = worker.rsplit("-", 1)[-1]
    lead_role = lead.rsplit("-", 1)[-1]
    briefs: list[datetime.datetime] = []
    reports: list[datetime.datetime] = []
    base = paths.hx_dir() / "outbox"
    if not base.is_dir():
        return True
    for directory in base.iterdir():
        if not directory.is_dir():
            continue
        for path in directory.glob("*.json"):
            record = _read_record(path)
            if record is None:
                continue
            state = _record_state(record)
            if state not in ("delivered", "swept"):
                continue
            stamp = context._timestamp(record.get("delivered_at") or record.get("updated_at"))
            if stamp is None:
                continue
            sender = str(record.get("sender") or "")
            target = str(record.get("target") or "")
            if sender == worker and target in (lead, lead_role):
                reports.append(stamp)
            elif sender in (lead, lead_role) and target in (worker, worker_role):
                briefs.append(stamp)
    if not briefs:
        return True
    return bool(reports) and max(reports) >= max(briefs)


def notify(target: str, text: str) -> tuple[str, str | None]:
    detected = host.detect()
    if detected is None:
        raise ValueError("hx notice runs only in a team host")
    sender_member = detected.own()
    if not sender_member:
        raise ValueError("hx notice has no live sender identity")
    return _notify_as(detected, sender_member, target, text)


def _notify_as(detected: host.Host, sender_member: host.Member, target: str, text: str,
               *, claim_enter: Callable[[], None] | None = None) -> tuple[str, str | None]:
    if not text or "\n" in text:
        raise ValueError("a notice is one line")
    name, destination = resolve(sender_member, target, detected.team(sender_member["team"] + "-"))
    if destination["status"] == "blocked":
        return "pending", "blocked"
    holder = "notice-" + uuid.uuid4().hex
    admitted, reason = _admit_delivery(name, holder, destination, control=True)
    unavailable = (reason or "").startswith("admission unavailable")
    if not admitted and not unavailable:
        return "pending", reason or "compaction active"
    try:
        if claim_enter and isinstance(detected, host.HcHost) and destination["kind"] == "codex":
            if not admitted:
                return "pending", reason or "advisory held without delivery admission"
            return _notify_handoff_advisory(detected, name, destination, text)
        return _delivery_state(detected.send_checked(name, text))
    finally:
        if admitted:
            _release_delivery(name, holder)


def _notify_handoff_advisory(detected: host.HcHost, name: str, destination: host.Member,
                             text: str) -> tuple[str, str | None]:
    """Send the one-shot handoff advisory only through conditional idle transport.

    The advisory is allowed zero automatic transport attempts when the receiver
    is busy, its composer cannot be proven empty, or seat evidence is stale.
    Unlike an ordinary report receipt, there is no rendered-draft Enter repair:
    that key cannot be made race-safe for a nonessential notice.
    """
    initial = _host_member(detected, name)
    if (not host._same_bound_member(destination, initial)
            or initial.get("turn") != destination.get("turn")
            or initial.get("status") != destination.get("status")):
        return "pending", "receiver identity, status or turn changed before the advisory; held without transport"
    screen, staged = _read_composer(detected, name, "codex", require_complete=True)
    live = _host_member(detected, name)
    if (not host._same_bound_member(initial, live)
            or live["status"] != initial["status"] or live.get("turn") != initial.get("turn")):
        return "pending", "receiver changed while the advisory composer was checked; held without transport"
    if live["status"] not in {"idle", "done"}:
        return "pending", f"receiver {live['status']}; advisory held without transport"
    if not live.get("session_id"):
        return "pending", "receiver session is unknown; advisory held without transport"
    if type(live.get("turn")) is not int:
        return "pending", "receiver turn is unknown; advisory held without transport"
    if staged is None:
        return "pending", "composer could not be read completely; advisory held without transport"
    if staged != "":
        return "pending", "composer is occupied; advisory held without transport"
    if host._below_codex_status(screen):
        return "pending", "popup or footer content owns the composer; advisory held without transport"
    try:
        result = detected.send_checked(name, text, if_status=live["status"], expected_member=live)
    except host.SendNotAttempted as exc:
        return "pending", f"advisory not sent: {exc}"
    except Exception as exc:
        return "uncertain", f"advisory transport result is unknown: {exc}"
    after = _host_member(detected, name)
    if not host._same_bound_member(initial, after):
        return "uncertain", "receiver identity changed during advisory transport"
    state, reason = _delivery_state(result)
    if state == "pending":
        return "pending", f"advisory not sent: {reason or 'conditional status mismatch'}"
    if state == "delivered" and type(result["turn"]) is int:
        after_screen, after_staged = _read_composer(detected, name, "codex", require_complete=True)
        confirmed = _host_member(detected, name)
        if (host._same_bound_member(initial, confirmed)
                and _turn_advanced(confirmed, initial["turn"])
                and after_staged is not None and host._composer_empty(after_staged, "codex")
                and not host._below_codex_status(after_screen)):
            return "delivered", None
    if state == "delivered":
        return "uncertain", "advisory transport lacked observed receiver turn and empty composer evidence"
    return "uncertain", reason or "advisory transport was not confirmed"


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
    key = _sender_key(sender_member)
    paths_to_check = [_outbox_dir(key) / f"{message_id}.json",
                      _outbox_dir(key, legacy=True) / f"{message_id}.json"]
    path = next((candidate for candidate in paths_to_check if candidate.exists()), None)
    if path is None:
        print(f"No outbox record {message_id} for {sender_member['name']}", file=sys.stderr)
        return 1
    record = _read_record(path)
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
    policy = _policy()
    try:
        _, destination = resolve(sender_member, target)
        lead_report = _is_lead(destination, policy)
    except ValueError:
        lead_role = str(policy.get("lead_role", "lead"))
        lead_report = target in (lead_role, f"{sender_member['team']}-{lead_role}")
    if lead_report:
        print(f"{message_id} -> {target}: lead reports cannot be cancelled", file=sys.stderr)
        return 1
    claimed = _claim(path)
    if claimed == "busy":
        print(f"{message_id} -> {target}: delivery in flight", file=sys.stderr)
        return 1
    if claimed == "stale":
        print(f"{message_id} -> {target}: stale delivery claim", file=sys.stderr)
        return 1
    try:
        current = _read_record(path)
        if current is None:
            print(f"{message_id}: record is unreadable", file=sys.stderr)
            return 1
        state = _record_state(current)
        if state not in RETRYABLE_STATES:
            print(f"{message_id} -> {target}: {state} records cannot be cancelled", file=sys.stderr)
            return 1
        _write_state(path, "cancelled", note="cancelled by sender")
    finally:
        _release_claim(path)
    print(f"{message_id} -> {target}: cancelled")
    return 0


def retry_pending(*, record_id: str | None = None, list_only: bool = False, dry_run: bool = False,
                  force: bool = False) -> int:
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
    key = _sender_key(sender_member)
    scan_cache: dict = {}
    scan_root = (paths.hx_dir() / "outbox").resolve()
    records = records_for(key, _entries=_cached_sender_entries(key, scan_cache, scan_root))
    if record_id is not None:
        records = [(path, record, state) for path, record, state in records
                   if str((record or {}).get("id") or path.stem) == record_id]
        if len(records) != 1:
            print(f"Expected one pending record {record_id} for {sender}, found {len(records)}.")
            return 1
    policy = _policy()
    is_lead = _is_lead(sender_member, policy)
    counts = {"expire": 0, "keep": 0, "resend": 0}
    status_lookup = _cached_status_lookup()
    if not records:
        inbound = 0
        if is_lead:
            if list_only or dry_run:
                inbound = _list_inbound_reports_for_lead(
                    sender_member, dry_run=dry_run, counts=counts if dry_run else None)
            else:
                inbound = _drain_reports_for_lead(detected, sender_member)
        if inbound == 0 and not dry_run:
            print(f"No pending messages for {sender}.")
        if dry_run:
            print(f"Dry run: expire {counts['expire']} keep {counts['keep']} resend {counts['resend']}")
        return 0
    unresolved = 0
    kept_uncertain: list[tuple[str, str, dict]] = []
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
        lead_target = _record_targets_lead(
            record, team=str(sender_member.get("team") or ""), policy=policy)
        action, detail = _classify_sweep(
            path, record, state, lead_target=lead_target, policy=policy,
            status_lookup=status_lookup, scan_cache=scan_cache, scan_root=scan_root)
        if action == "expire" and dry_run:
            print(f"Would expire {message_id} -> {target}: {detail}")
            counts["expire"] += 1
            continue
        if action == "keep" and state in RETRYABLE_STATES and dry_run:
            print(f"Would keep {message_id} -> {target}: {detail}")
            counts["keep"] += 1
            continue
        if action == "keep" and state in RETRYABLE_STATES and list_only:
            print(f"Held {message_id} -> {target}: {detail}")
            continue
        if state == "uncertain":
            if dry_run:
                print(f"Would keep {message_id} -> {target}: uncertain delivery, reconcile before resend")
                counts["keep"] += 1
                continue
            if not list_only and action == "expire":
                expired, expiry_reason = _expire_record_under_claim(
                    path, team=str(sender_member.get("team") or ""), policy=policy,
                    status_lookup=status_lookup)
                if expired == "expired":
                    print(f"Expired {message_id} -> {target}: {expiry_reason}")
                    continue
            kept_uncertain.append((message_id, target, record))
            unresolved += 1
            continue
        if state == "accepted":
            if dry_run:
                print(f"Would keep {message_id} -> {target}: accepted; the lead sweep reads it")
                counts["keep"] += 1
                continue
            if not list_only:
                expired, expiry_reason = _expire_record_under_claim(
                    path, team=str(sender_member.get("team") or ""), policy=policy,
                    status_lookup=status_lookup)
                if expired == "expired":
                    print(f"Expired {message_id} -> {target}: {expiry_reason}")
                    continue
            print(f"Kept {message_id} -> {target}: the lead sweep reads it; not resending")
            continue
        pending_line = f"Pending {message_id} -> {target}: {_state_line(record)}"
        if dry_run:
            print(f"Would resend {message_id} -> {target}: {_state_line(record)}")
            counts["resend"] += 1
            continue
        if list_only:
            print(pending_line)
            continue
        outcome, reason, (where, word) = _deliver(
            detected, sender_member, target, body, path, retry=True, force=force)
        if outcome == "expired":
            if reason is not None:
                print(f"Expired {message_id} -> {where}: {reason}")
            continue
        if state != "queued-busy":
            print(pending_line)
        suffix = f" ({reason})" if reason and outcome != "delivered" else ""
        print(f"{message_id} -> {where}: {word}{suffix}")
        if outcome not in ("delivered", "cancelled"):
            unresolved += 1
    if kept_uncertain:
        if list_only:
            for message_id, target, record in kept_uncertain:
                print(f"Unresolved {message_id} -> {target}: {_state_line(record)}; "
                      f"uncertain delivery, reconcile before resend")
        print(f"{len(kept_uncertain)} older uncertain records kept; "
              f"hx say --pending --list to show them")
    if is_lead:
        if list_only or dry_run:
            _list_inbound_reports_for_lead(
                sender_member, dry_run=dry_run, counts=counts if dry_run else None)
        else:
            _drain_reports_for_lead(detected, sender_member)
    if dry_run:
        print(f"Dry run: expire {counts['expire']} keep {counts['keep']} resend {counts['resend']}")
        return 0 if unresolved == 0 else 1
    return 0 if unresolved == 0 else 1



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
    policy = _policy()
    status_lookup = _cached_status_lookup()
    scan_cache: dict = {}
    stream = output if output is not None else sys.stdout
    current = now or datetime.datetime.now(datetime.timezone.utc)
    try:
        paths_list = sorted(base.glob("*/*.json"))
    except OSError:
        paths_list = []
    for path in paths_list:
        record = _read_record(path)
        if record is None:
            counts["keep"] += 1
            continue
        state = _record_state(record)
        if state in ("delivered", "swept", "failed", "cancelled", "expired"):
            continue
        body = record.get("body", record.get("text"))
        target = str(record.get("target") or "")
        sender = str(record.get("sender") or "")
        if not isinstance(body, str) or not body or not target or not sender:
            counts["keep"] += 1
            continue
        sender_key = str(record.get("sender_key") or "")
        team = sender_key.partition("__")[0] if "__" in sender_key else (
            sender.rsplit("-", 1)[0] if "-" in sender else "")
        lead_target = _record_targets_lead(record, team=team, policy=policy)
        action, detail = _classify_sweep(
            path, record, state, lead_target=lead_target, policy=policy,
            now=current, status_lookup=status_lookup,
            scan_cache=scan_cache, scan_root=base)
        if action == "expire":
            counts["expire"] += 1
        elif action == "resend":
            counts["resend"] += 1
        else:
            counts["keep"] += 1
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
    if (current - created).total_seconds() > LEAD_REPORT_MAX_AGE_S:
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


def _drain_reports_for_lead(detected: host.Host, lead_member: host.Member) -> int:
    """Print each accepted inbound report once, then resolve it.

    A report whose transport may have accepted the text is held as ``accepted``
    under the sender's key. Only the lead's own --pending sweep reads it: the
    record is claimed, printed with a flush, and then marked ``swept``. An
    accepted report older than two hours is expired instead of being printed
    again. A stale sweep claim leaves an accepted fresh record printable.
    """
    delivered = 0
    for path, _ in _lead_inbound_reports(lead_member):
        claimed = "busy"
        for _ in range(2):
            claimed = _claim(path)
            if claimed != "stale":
                break
        if claimed != "claimed":
            continue
        try:
            record = _read_record(path)
            if record is None or _record_state(record) != "accepted":
                continue
            message_id = str(record.get("id") or path.stem)
            sender = str(record.get("sender") or "")
            expiry_reason = _lead_report_expiry_reason(record)
            if expiry_reason is not None:
                _write_state(path, "expired", note=expiry_reason)
                print(f"Expired {message_id} -> {lead_member['name']}: {expiry_reason}", flush=True)
                continue
            try:
                print(f"Pending report {message_id} from {sender}:", flush=True)
                print(str(record.get("body") or record.get("text")), flush=True)
                sys.stdout.flush()
            except (BrokenPipeError, OSError):
                continue
            _write_state(path, "swept", note="printed to the lead",
                         receipt="delivered", history_extra="acknowledged")
            delivered += 1
        finally:
            _release_claim(path)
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
        for path in sorted(directory.glob("*.json")):
            record = _read_record(path)
            if record is None or _record_state(record) != "accepted":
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
        resolved, _ = resolve(sender_member, record_target)
    except ValueError:
        resolved = record_target
    return resolved == worker or record_target == worker


def retry_pending_for(detected: host.Host, worker: str) -> dict[str, int]:
    sender_member = detected.own()
    if not sender_member:
        raise ValueError("hx say has no live sender identity; pending records were kept")
    sender = sender_member["name"]
    key = _sender_key(sender_member)
    counts = {"considered": 0, "delivered": 0, "cancelled": 0,
              "expired": 0, "pending": 0, "queued-busy": 0, "uncertain": 0,
              "failed": 0, "unresolved": 0}
    for path, record, state in records_for(key):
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
        if state == "uncertain":
            counts["unresolved"] += 1
            continue
        outcome, _, _ = _deliver(detected, sender_member, target, body, path, retry=True)
        if outcome in counts:
            counts[outcome] += 1
        else:
            counts["unresolved"] += 1
    return counts


def _flush_queued_busy_for(detected: host.Host, sender_member: host.Member,
                           worker: str) -> None:
    try:
        sender = sender_member["name"]
        for path, record, state in records_for(_sender_key(sender_member)):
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


def say(target: str | None, message: str, *, force: bool = False,
        control: bool = False, task: str | None = None, ttl: float | None = None,
        supersedes: str | None = None, delivery_id: str | None = None, now: bool = False,
        cloud_repo: str | None = None) -> int:
    if os.environ.get("HX_OCRUN_SENDER"):
        raise ValueError("one-off workers report through their final message; hx say cannot use the caller identity")
    if not target:
        raise ValueError("hx say needs a teammate role or name, or --pending")
    if cloud_repo is not None and not cloud_brief.is_pointer(message):
        raise ValueError("cloud repository evidence requires a published cloud brief pointer")
    if delivery_id is not None and not re.fullmatch(r"[0-9a-f]{32}", delivery_id):
        raise ValueError("invalid durable delivery id")
    if ttl is not None and not (math.isfinite(ttl) and ttl > 0):
        raise ValueError("--ttl must be a positive, finite number of seconds")
    detected = host.detect()
    if detected is None:
        raise ValueError("hx say runs only in a team host (an agent named <team>-<role>)")
    identity_failure = None
    try:
        sender_member = detected.own()
    except host.IdentityError as exc:
        if not isinstance(detected, host.HcHost) or exc.claimed is None:
            raise
        sender_member = exc.claimed
        _, destination = resolve(sender_member, target)
        if not _is_lead(destination, _policy()):
            raise
        identity_failure = exc
    if not sender_member:
        raise ValueError("hx say runs only in a team host (an agent named <team>-<role>)")
    sender = sender_member["name"]
    policy = _policy()
    roster = None
    ram = None
    if policy.get("team_v1") and isinstance(detected, host.HcHost):
        roster = detected.team(sender_member["team"] + "-")
        if team_structure.v1_seats(policy, (member.get("role") for member in roster.values())):
            ram = seat_memory.record("say", sender_member["team"], list(roster.values()))
    name, destination = resolve(sender_member, target, roster)
    if now and (refusal := _steering_refusal(detected, sender_member, destination, policy,
                                           identity_failure is not None)):
        raise ValueError(refusal)
    text = with_header(sender, message)
    marker = None
    if identity_failure is not None:
        marker = (f"[unverified sender: claims {sender} {sender_member['address']}; "
                  "ancestry check failed]")
        print(f"Warning: {marker} {identity_failure}", file=sys.stderr)
        try:
            chain = host.process_chain()
        except Exception as exc:
            chain = []
            print(f"Warning: could not capture parent chain: {exc}", file=sys.stderr)
        try:
            entry = {
                "timestamp": _now(), "claimed_terminal": sender_member["address"],
                "pid": identity_failure.terminal_pid, "parent_chain": chain,
            }
            log = paths.hx_dir() / "identity-failures.jsonl"
            log.parent.mkdir(parents=True, exist_ok=True)
            with log.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(entry) + "\n")
        except (OSError, subprocess.SubprocessError) as exc:
            print(f"Warning: could not log identity failure: {exc}", file=sys.stderr)
        text = f"{marker} {text}"
    key = _sender_key(sender_member)
    lead_seat = _v1_codex_lead(detected, destination, policy, roster)
    auto_supersede = lead_seat and marker is None and _ordinary_followup(message)
    _validate_report_owner(message, destination, policy, roster)
    if not force and not _is_lead(destination, policy):
        _validate_brief_for_receiver(message, destination, policy, detected, roster=roster)
    lifetime = ttl
    if lifetime is None and not _is_lead(destination, policy):
        lifetime = _work_ttl_seconds(policy)
    expires_at = (
        (datetime.datetime.now(datetime.timezone.utc)
         + datetime.timedelta(seconds=lifetime)).isoformat()
        if lifetime is not None else None)
    path = None
    if delivery_id is not None:
        if identity_failure is not None or not _is_lead(destination, policy):
            raise ValueError("durable mail delivery requires a verified team sender and lead")
        # Muse serializes a journal's handoff under its poll lock.
        directory = _outbox_dir(key)
        team = key.partition("__")[0]
        matches = list(directory.parent.glob(f"{team}__*/{delivery_id}.json"))
        if len(matches) > 1:
            raise ValueError("ambiguous durable delivery id")
        if matches:
            path = matches[0]
            saved = _read_record(path)
            if not saved or saved.get("body") != message or saved.get("id") != delivery_id:
                raise ValueError("durable delivery does not match its outbox record")
            if _record_state(saved) == "delivered":
                return 0
            if _record_state(saved) != "pending" or path.parent != directory:
                return 1
    if (task is None and destination.get("role") == "opencode" and roster
            and team_structure.v1_seats(policy, (member.get("role") for member in roster.values()))):
        ownership, problem = _opencode_ownership(sender_member, roster, destination)
        if (ownership is not None and fly.is_holder(sender_member, ownership)
                and _task_from_brief_pointer(message) is None):
            task = ownership.get("task")
    if path is None:
        path = _write_outbox(key, sender, name, message, text,
                             task_id=task, session_id=destination.get("session_id"),
                             expires_at=expires_at, supersedes=supersedes,
                             control=bool(control or force), unverified_sender=marker,
                             message_id=delivery_id, now=now, auto_supersede=auto_supersede,
                             cloud_repo=cloud_repo)
    if supersedes:
        _cancel_superseded(_sender_key(sender_member), sender, name, supersedes, path.stem)
    if auto_supersede and (replacement := _read_record(path)):
        for old_path, old, state in records_for(key):
            if state in RETRYABLE_STATES and old and _replaces_followup(old, replacement):
                _cancel_superseded(key, sender, name, old_path.stem, path.stem, automatic=replacement)
    if not now and not lead_seat and not _is_lead(destination, policy):
        _flush_queued_busy_for(detected, sender_member, name)
    outcome, reason, (where, word) = _deliver(
        detected, sender_member, target, message, path, force=force, control=control, roster=roster, ram=ram)
    suffix = f" ({reason})" if reason and outcome != "delivered" else ""
    print(f"{path.stem} -> {where}: {word}{suffix}")
    kept_for_lead = outcome == "accepted" and reason == KEPT_FOR_LEAD
    return 0 if outcome in ("delivered", "queued-busy") or kept_for_lead else 1
