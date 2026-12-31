
from __future__ import annotations

import copy
import datetime as dt
import hashlib
import json
import math
import os
import re
import sqlite3
import subprocess
import time
import uuid
from itertools import chain
from pathlib import Path
from typing import Any

from hx import checkpoint, devin as devin_mod, host, ledger, opencode_db, reset_proof, team_structure, usage


class _RetainContext(ValueError):
    disposition = "keep"


class _DeferredContext(ValueError):
    disposition = "defer"


class _UnknownContext(ValueError):
    disposition = "unknown"


def _reasoned(exc: ValueError, code: str, remedy: str | None = None) -> ValueError:
    exc.reason_code = code
    if remedy:
        exc.remedy = remedy
    return exc


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _timestamp(value: Any) -> dt.datetime | None:
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else None
    except (ValueError, TypeError, AttributeError):
        return None


# Untracked files here are scratch or hx's own mail, never unsaved work.
_SCRATCH_DIRS = (".artifacts/", ".hx/outbox/")
RESET_COMMANDS = reset_proof.CLEAR_COMMANDS
POLL_INTERVAL_SECONDS = 0.25
COMPACTION_POLL_SECONDS = 10.0
COMPACTION_OPERATION_TIMEOUT_SECONDS = 900.0

COMPACTION_PROOF_TABLE = {
    "codex": {
        "proof": "bound rollout compacted event followed by lower fresh token_count telemetry",
        "fullness": "the next token_count after compaction",
    },
    "claude": {
        "proof": "same-session lower fresh statusline context telemetry",
        "fullness": "the next statusline context sample after compaction",
    },
    "devin": {
        "proof": "lower fresh telemetry or a completion marker after observed compaction or a dated transcript summary",
        "fullness": "the next inference prompt_tokens after compaction",
    },
    "opencode": {
        "proof": "same-session lower fresh message token telemetry",
        "fullness": "the next assistant message token sample after compaction",
    },
}


class _CompactionStillRunning(Exception):
    pass


def _compaction_screen_signal(kind: Any, screen: Any) -> str | None:
    """The newest compaction signal on a provider screen, when the provider has a proven one."""
    if kind != "devin" or not isinstance(screen, str) or not screen:
        return None
    complete = screen.rfind("Context compacted")
    working = screen.rfind("Compacting")
    if complete >= 0 and complete > working:
        return "complete"
    if working >= 0:
        return "working"
    return None


def _devin_transcript_summary_after(agent: host.Member, requested: dt.datetime | None) -> dt.datetime | None:
    """The continuation summary Devin writes for a compaction, bound by time."""
    if requested is None or agent.get("kind") != "devin":
        return None
    try:
        doc = json.loads(_devin_transcript_path(agent).read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError):
        return None
    steps = doc.get("steps") if isinstance(doc, dict) else None
    if not isinstance(steps, list):
        return None
    best = None
    for step in steps:
        if not isinstance(step, dict) or step.get("source") != "system":
            continue
        message = step.get("message")
        if not isinstance(message, str) or not message.startswith(
                "You are continuing work from a previous conversation thread"):
            continue
        stamp = _timestamp(step.get("timestamp"))
        if stamp is not None and stamp > requested and (best is None or stamp < best):
            best = stamp
    return best


def _compaction_completion_proof(agent: host.Member, sid: str, before: dict[str, Any],
                                 after: dict[str, Any], started: dt.datetime,
                                 screen: Any, saw_working: bool = False) -> dict[str, Any] | None:
    """Proof that the provider finished compaction, before any recovery message is typed."""
    kind = agent.get("kind")
    signal = _compaction_screen_signal(kind, screen)
    if agent.get("status") not in READY or signal == "working":
        return None
    before_value = before.get("utilisation")
    if (_fresh(after, sid, _now(), after=started)
            and isinstance(before_value, (int, float)) and not isinstance(before_value, bool)
            and after["utilisation"] < before_value):
        if kind == "codex":
            marker = getattr(after, "compacted_at", None)
            if marker is None or not started < marker <= _timestamp(after["sampled_at"]):
                return None
            return {"proof": COMPACTION_PROOF_TABLE["codex"]["proof"], "telemetry_pending": False}
        return {"proof": "same-session lower fresh telemetry", "telemetry_pending": False}
    if signal == "complete":
        # An earlier compaction can still stand on the screen, and Devin writes its transcript only
        # at the next turn (30 Dec: twelve minutes of work, then "unknown"). So the marker counts
        # when this wait saw the compaction running first, or when the dated summary is there.
        if _devin_transcript_summary_after(agent, started) is not None:
            return {"proof": "devin screen completion marker and transcript continuation summary",
                    "telemetry_pending": True}
        if saw_working:
            return {"proof": "devin screen: seen compacting, then compacted", "telemetry_pending": True}
    return None


def _recovery_identity(pending: dict[str, Any]) -> str:
    identity = pending.get("id")
    if identity:
        return str(identity)
    seed = "\x1f".join(str(pending.get(key, "")) for key in ("session_id", "work_item", "at"))
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()


def default_resets_path(leases_path: Path | None = None) -> Path:
    env = os.environ.get("HX_CONTEXT_RESETS_PATH")
    if env:
        return Path(env)
    if leases_path is not None:
        return Path(leases_path).parent / "context-resets.json"
    state_dir = Path(os.environ.get("HX_STATE_DIR", Path.home() / ".herdr-team" / "state"))
    return state_dir / "context-resets.json"


def _load_resets(path: Path) -> dict[str, Any]:
    data = ledger._load_json(path)
    return data if isinstance(data, dict) else {}


def write_reset(path: Path, name: str, session_id: str, *, now: dt.datetime | None = None) -> dict[str, Any]:
    record = {"agent": name, "session_id": session_id, "reset_at": (now or _now()).isoformat()}
    with ledger.LeaseLock(path.with_suffix(".lock")):
        data = _load_resets(path)
        data[name] = record
        ledger._atomic_write_json(path, data)
    return record


def reset_pending(name: str, session_id: str, policy: dict[str, Any], *,
                  path: Path | None = None, now: dt.datetime | None = None) -> bool:
    """A recorded reset still awaiting the first sample from the new session.

    The provider session id stays at the pre-reset value until the pane's first
    message, so pressure read from that session is stale for the reset worker.
    The clearance expires after ``context.reset_grace_min`` and never applies
    once a different session id is observed. Unknown or unreadable state leaves
    the pressure hold in place.
    """
    try:
        record = _load_resets(path or default_resets_path()).get(name)
        if not isinstance(record, dict) or not session_id or record.get("session_id") != session_id:
            return False
        reset_at = _timestamp(record.get("reset_at"))
        grace = (policy.get("context") or {}).get("reset_grace_min", 10)
        if (reset_at is None or not isinstance(grace, (int, float))
                or not math.isfinite(grace) or grace < 0):
            return False
        return 0 <= ((now or _now()) - reset_at).total_seconds() <= grace * 60
    except (OSError, ValueError, TypeError):
        return False


def _reset_member_matches(agent: host.Member, name: str) -> bool:
    team, role = host._split_name(str(name or ""), team=str(agent.get("team") or ""),
                                  role=str(agent.get("role") or ""))
    return bool(
        team and role and agent.get("name") == name and agent.get("team") == team
        and agent.get("role") == role and agent.get("address")
    )


def _empty_ready_pane(agent: host.Member) -> bool:
    """Positive visual proof that a pane is idle with no staged input."""
    kind = str(agent.get("kind") or "")
    if agent.get("status") not in READY or kind not in reset_proof.CLEAR_COMMANDS:
        return False
    try:
        screen = _herdr_read(str(agent.get("name") or ""), lines=80)
    except (OSError, RuntimeError, subprocess.SubprocessError, ValueError):
        return False
    if getattr(screen, "complete", None) is not True:
        return False
    return reset_proof.has_empty_composer(screen, kind)


def _reset_recovery_ready_pane(agent: host.Member) -> bool:
    """Readiness evidence accepted for retiring an already-recorded reset hold."""
    kind = str(agent.get("kind") or "")
    if agent.get("status") not in READY or kind not in reset_proof.CLEAR_COMMANDS:
        return False
    try:
        screen = _herdr_read(str(agent.get("name") or ""), lines=80)
    except (OSError, RuntimeError, subprocess.SubprocessError, ValueError):
        return False
    if getattr(screen, "complete", None) is not True:
        return False
    if kind == "opencode":
        return reset_proof.has_empty_composer(screen, kind)
    return reset_proof.is_fresh_screen(screen, kind)


def _current_reset_record(name: str, session_id: str, policy: dict[str, Any],
                          path: Path, not_before: dt.datetime | None) -> bool:
    try:
        record = _load_resets(path).get(name)
        if not isinstance(record, dict) or record.get("session_id") != session_id:
            return False
        reset_at = _timestamp(record.get("reset_at"))
        grace = (policy.get("context") or {}).get("reset_grace_min", 10)
        if (reset_at is None or not_before is None or not isinstance(grace, (int, float))
                or not math.isfinite(grace) or grace < 0):
            return False
        if not 0 <= (_now() - reset_at).total_seconds() <= grace * 60:
            return False
        return reset_at >= not_before
    except (OSError, ValueError, TypeError):
        return False


def _valid_operation_token(value: Any) -> bool:
    if not isinstance(value, str) or not value:
        return False
    try:
        uuid.UUID(value)
    except (ValueError, TypeError, AttributeError):
        return False
    return True


def _reset_identity_state(agent: host.Member) -> tuple[Any, ...]:
    return (
        _session(agent), agent.get("turn"), agent.get("status"),
        agent.get("address"), agent.get("team"), agent.get("role"),
        agent.get("created_ms"), agent.get("pid"), agent.get("session_reason"),
    )


def _same_reset_seat(before: host.Member, current: host.Member) -> bool:
    name = str(before.get("name") or "")
    if current.get("status") not in READY or not _reset_member_matches(current, name):
        return False
    for key in ("team", "role", "kind", "address"):
        if not before.get(key) or before.get(key) != current.get(key):
            return False
    for key in ("created_ms", "pid", "session_reason"):
        before_value = before.get(key)
        current_value = current.get(key)
        if (before_value is not None or current_value is not None) and before_value != current_value:
            return False
    return True


def _fresh_reset_screen(name: str, before: host.Member, current: host.Member) -> bool:
    if not _same_reset_seat(before, current):
        return False
    try:
        screen = _herdr_read(name, lines=200)
    except (OSError, RuntimeError, subprocess.SubprocessError, ValueError, TypeError):
        return False
    if getattr(screen, "complete", None) is not True:
        return False
    return reset_proof.is_fresh_screen(screen, str(before.get("kind") or ""))


def _different_window(entry: dict[str, Any], agent: host.Member) -> bool:
    """A session change alone cannot retire a lock recorded on another window."""
    return (entry.get("address", agent.get("address")) != agent.get("address")
            or entry.get("terminal_created_ms", agent.get("created_ms")) != agent.get("created_ms")
            or (str(entry.get("session_id")).startswith("devin-pane:")
                and entry["session_id"] != f"devin-pane:{agent.get('address')}"))


def clear_verified_reset_hold(agent: host.Member, led: ledger.Ledger,
                              policy: dict[str, Any]) -> bool:
    """Clear one reset-unknown hold only after positive replacement/readiness proof.

    A changed provider session is the same proof ``reset`` already accepts.  When
    OpenCode keeps the pre-reset session id until its first message, accepted
    reset keys (or an explicit ``hx boundary --reset-sent`` record) plus an idle,
    empty composer are the bounded proof.  Anything ambiguous leaves the lease in
    place.  The final mutation compares the whole lease so a concurrent claimant
    is never overwritten.
    """
    name = str(agent.get("name") or "")
    if not _reset_member_matches(agent, name):
        return False
    hold = f"reset:{name}"

    current = led._load_leases().get("sessions", {}).get(hold)
    entry = copy.deepcopy(current) if isinstance(current, dict) else None
    initial_state = _reset_identity_state(agent)
    if not isinstance(entry, dict) or entry.get("state") != "reset-unknown":
        return False
    if entry.get("agent") != name or _different_window(entry, agent):
        return False
    held_sid = str(entry.get("session_id") or "")
    live_sid = _session(agent)
    if not held_sid or not live_sid:
        return False

    proof = None
    if live_sid != held_sid:
        proof = "replacement session"
    else:
        resets_path = default_resets_path(led.leases_path)
        accepted_at = _timestamp(entry.get("accepted_at"))
        grace = (policy.get("context") or {}).get("reset_grace_min", 10)
        requested = _timestamp(entry.get("requested_at"))
        accepted_recent = bool(
            entry.get("command_accepted") is True and _valid_operation_token(entry.get("token"))
            and accepted_at is not None
            and isinstance(grace, (int, float)) and math.isfinite(grace) and grace >= 0
            and 0 <= (_now() - accepted_at).total_seconds() <= grace * 60
            and (requested is None or accepted_at >= requested)
        )
        recorded = accepted_recent or _current_reset_record(
            name, held_sid, policy, resets_path, requested)
        if recorded and _reset_recovery_ready_pane(agent):
            proof = "recorded reset and empty ready pane"
    if proof is None:
        return False
    try:
        rechecked = agent_info(name)
    except (OSError, RuntimeError, ValueError, TypeError, subprocess.SubprocessError):
        return False
    if (not _reset_member_matches(rechecked, name)
            or _reset_identity_state(rechecked) != initial_state):
        return False

    def clear(leases: dict[str, Any]) -> bool:
        sessions = leases.setdefault("sessions", {})
        if sessions.get(hold) != entry:
            return False
        del sessions[hold]
        return True

    return bool(led.mutate_leases(clear))


def _seat_identity(agent: host.Member) -> dict[str, Any]:
    return {
        "team": agent.get("team"),
        "role": agent.get("role"),
        "provider_kind": agent.get("kind"),
        "address": agent.get("address"),
        "terminal_created_ms": agent.get("created_ms"),
    }


def _valid_seat_identity(identity: dict[str, Any]) -> bool:
    created = identity.get("terminal_created_ms")
    return bool(
        identity.get("team") and identity.get("role") and identity.get("provider_kind")
        and identity.get("address")
        and isinstance(created, (int, float)) and not isinstance(created, bool)
    )


def _positive_provider_session(agent: host.Member) -> str:
    sid = _session(agent)
    reason = str(agent.get("session_reason") or "")
    positive_reason = (
        reason == "v2 binding"
        or reason.startswith("v1 binding accepted")
        or reason == "agent_session"
    )
    return sid if sid and positive_reason else ""


def _replacement_member_fingerprint(agent: host.Member) -> tuple[Any, ...]:
    identity = _seat_identity(agent)
    return (
        agent.get("name"), identity["team"], identity["role"], identity["provider_kind"],
        identity["address"], identity["terminal_created_ms"], _positive_provider_session(agent),
    )


def _roster_verified_replacement(agent: host.Member, held_sessions: set[str],
                                 finished: dict[str, dict[str, Any]]) -> bool:
    """Require a unique live seat and either a bound session or a proven finished window."""
    name = str(agent.get("name") or "")
    if not _reset_member_matches(agent, name) or not (finished or _positive_provider_session(agent)):
        return False
    identity = _seat_identity(agent)
    if not _valid_seat_identity(identity):
        return False
    try:
        hc = _detect()
        members = hc.all_members()
        if not isinstance(members, list) or not all(isinstance(row, dict) for row in members):
            return False
        if finished:
            if not isinstance(hc, host.HcHost):
                return False
            for entry in finished.values():
                if (any(row.get("address") == entry["address"] for row in members)
                        or not hc.finished_window(entry["address"], entry["terminal_created_ms"],
                                                  identity["address"])):
                    return False
    except (OSError, RuntimeError, ValueError, TypeError, subprocess.SubprocessError):
        return False
    if any(_session(row) in held_sessions for row in members):
        return False
    named = [row for row in members if row.get("name") == name]
    if len(named) != 1:
        return False
    if _replacement_member_fingerprint(named[0]) != _replacement_member_fingerprint(agent):
        return False
    address = identity["address"]
    same_terminal = [row for row in members if row.get("address") == address]
    return len(same_terminal) == 1 and same_terminal[0].get("name") == name


def _valid_recorded_identity(lease: dict[str, Any]) -> bool:
    requested = _timestamp(lease.get("requested_at") or lease.get("reserved_at"))
    return (requested is not None and _valid_seat_identity(lease)
            and lease["terminal_created_ms"] <= requested.timestamp() * 1000)


def _lease_identity_matches(lease: dict[str, Any], agent: host.Member) -> bool:
    identity = _seat_identity(agent)
    return (_valid_recorded_identity(lease) and _valid_seat_identity(identity)
            and all(lease.get(key) == value for key, value in identity.items()))


def empty_composer(screen: host.ReadText, kind: str) -> bool:
    if getattr(screen, "complete", None) is not True or host._composer_working(screen, kind):
        return False
    if re.search(r"queued follow-up inputs|esc to interrupt|esc to cancel", screen, re.I):
        return False
    if kind == "claude":
        # The idle prompt is a single empty row between the final two rules.
        rows = [line.strip() for line in screen.rstrip().splitlines()]
        rules = [i for i, row in enumerate(rows) if re.fullmatch("─{3,}", row)]
        return (len(rules) >= 2 and rows[rules[-2]+1:rules[-1]] == ["❯"]
                and len(rows) - rules[-1] <= 3
                and not any("❯" in row for row in rows[rules[-1]+1:]))
    if kind == "codex" and host._below_codex_status(screen):
        return False
    staged = host._composer_text(screen, kind, allow_full_devin=True)
    return staged is not None and host._composer_empty(staged, kind)


# Leave a native slash command time to start even if the host misses its turn.
# Age makes an unknown result eligible for inspection, never for expiry.
IDLE_PROOF_DELAY = 60
_DEVIN_COMPACTING = re.compile(r"\s*[\u2800-\u28ff]+\s+Compacting\b")
# The rotating tips of Devin 3000.18, read from the program itself. Unknown text still holds the seat.
_DEVIN_TIPS = (
    'Use Shift+Tab to cycle permission modes, and /plan and /ask to switch profiles',
    'Type @ to mention files and add them as context',
    'Press Ctrl+O to view the full thinking trace',
    'Use /clear to start a fresh conversation',
    'Use /help to see all available slash commands',
    'Use /bug to report a bug to the Devin CLI developers',
    'Press Ctrl+L to clear the screen, Ctrl+Shift+L to redraw',
    'See all keyboard shortcuts: /shortcuts',
    'Type while the agent works to queue messages; press Enter on an empty input to send them now',
    'See usage and cost: /session-stats',
    'Set "show_hints": false in your config to hide these tips',
    'Alt+Enter for multiline prompts',
    'Run in Devin Cloud: /cloud',
    'Choose a different Fusion pairing: /fusion',
)
_DEVIN_NOTICE = re.compile(
    "(?:" + "|".join(map(re.escape, _DEVIN_TIPS))
    + r"|Press \S+ to (?:cycle thinking levels|cycle Fusion lead models|switch between available models"
      r"|rate a response \(thumbs up/down\)))?"
    r" ?(?:Update v\S+ available!)?")


def _hold_owner(name: str, policy: dict) -> str:
    prefix = usage.team_prefix(policy)
    spec = (policy.get("team_v1") or {}).get(name.removeprefix(prefix), {})
    return prefix + (spec.get("parent") or policy.get("lead_role", "lead"))


def _seat_blocker(sessions: dict[str, Any], key: str, agent: host.Member,
                  operation_task: str | None = None) -> str | None:
    """Name the second reservation that keeps release_idle_hold from freeing this seat."""
    for other, row in sessions.items():
        if other == key or not isinstance(row, dict) or row.get("agent") != agent.get("name"):
            continue
        # Only a plain held row is a task's own reservation. A row with a token is another
        # context operation, and releasing its task would not free it.
        if (row.get("state") == "held" and "token" not in row
                and row.get("task_id") and row.get("project")):
            if operation_task and row.get("task_id") == operation_task:
                continue
            # The project field is the ledger path, <repo>/.hx/ledger.json.
            return (f"task {row['task_id']} still reserves this seat; close it, or run hx task release "
                    f"{row['task_id']} in {Path(row['project']).parent.parent}, then recover again")
        return f"another reservation ({other}) still holds this seat"
    return None


def release_idle_hold(agent: host.Member, led: ledger.Ledger, *, detected=None,
                      session_id=None, token=None, verify_owner=None) -> bool:
    """Retire an unknown operation, without attesting success or sending keys."""
    name = agent.get("name")
    if (agent.get("status") not in READY or type(agent.get("turn")) is not int
            or not _reset_member_matches(agent, name)):
        return False
    sessions = led._load_leases()["sessions"]
    if not any(isinstance(row, dict) and row.get("agent") == name
               and row.get("state") in {"reset-unknown", "compact-unknown"}
               for row in sessions.values()):
        return False
    sid = _session(agent)
    if not sid or (session_id and session_id != sid):
        return False
    reset = f"reset:{name}"
    key = reset if reset in sessions else sid
    entry = sessions.get(key)
    if (not isinstance(entry, dict) or entry.get("agent") != name
            or entry.get("session_id", key) != sid or not _valid_operation_token(entry.get("token"))
            or (token and entry["token"] != token)):
        return False
    if key == reset:
        if entry.get("state") != "reset-unknown" or entry.get("reset_of") != name:
            return False
    elif (entry.get("state") != "compact-unknown" or entry.get("phase") != "unknown"
          or "watch_receipt" in entry):
        # The OpenCode watch binds a separate process, owner and guard receipt.
        return False
    requested = _timestamp(entry.get("requested_at"))
    if not requested or (_now() - requested).total_seconds() < IDLE_PROOF_DELAY:
        return False
    identity = _seat_identity(agent)
    pane_session = agent["kind"] == "devin" and sid == f"devin-pane:{agent['address']}"
    if not pane_session and not _positive_provider_session(agent):
        return False
    if not _lease_identity_matches(entry, agent):
        # Pre-upgrade resets carry only Devin's pane id. Never infer identity
        # across a newer terminal generation or override a partial mismatch.
        if not (key == reset and pane_session and not identity.keys() & entry.keys()
                and _valid_seat_identity(identity)
                and agent["created_ms"] <= requested.timestamp() * 1000):
            return False

    before = _reset_identity_state(agent)
    try:
        hc = detected or _detect()
        screen = hc.read_address(agent["address"], lines=0 if agent["kind"] == "codex" else 24)
        if not empty_composer(screen, agent["kind"]):
            return False
        if agent["kind"] == "devin":
            # Never mistake a prompt in scrollback for an idle live footer.
            rows = screen.rstrip().splitlines()
            # /compact shows an idle status and an empty prompt while it runs.
            if any(_DEVIN_COMPACTING.match(row) for row in rows):
                return False
            # Devin adds a tip and an update notice under its footer, and wraps
            # both in a narrow pane. Read what follows the last rule as one text.
            rule = max((i for i, row in enumerate(rows)
                        if host._DEVIN_FOOTER_RULE.fullmatch(row.strip())), default=None)
            if rule is None or not _DEVIN_NOTICE.fullmatch(" ".join(" ".join(rows[rule + 2:]).split())):
                return False
            rows = rows[:rule + 2]
            if (len(rows) < 3 or not host._DEVIN_STATUS_LINE.fullmatch(rows[-1].strip())
                    or not host._DEVIN_FOOTER_RULE.fullmatch(rows[-2].strip())
                    or "Guide Devin while it works" in rows[-3]):
                return False
        if verify_owner and not verify_owner():
            return False
        current = hc.info(name)
        if (not _reset_member_matches(current, name) or _seat_identity(current) != identity
                or _reset_identity_state(current) != before):
            return False
    except (AttributeError, OSError, RuntimeError, ValueError, TypeError, subprocess.SubprocessError):
        return False

    def release(leases):
        rows = leases["sessions"]
        if rows.get(key) != entry or ledger.delivery_hold(leases, name):
            return False
        for other, row in rows.items():
            if other != key and (not isinstance(row, dict) or row.get("agent") == name
                                 or row.get("address") == identity["address"]
                                 or row.get("session_id", other) == sid
                                 or row.get("token") == entry["token"]):
                return False
        del rows[key]
        return True

    return led.mutate_leases(release)


def _obsolete_compact_candidates(
    agent: host.Member,
    sessions: dict[str, Any],
    *,
    session_id: str | None = None,
    token: str | None = None,
) -> dict[str, dict[str, Any]]:
    """Well-formed exact compact-unknown leases provably belonging to this terminal generation."""
    name = str(agent.get("name") or "")
    live_sid = _positive_provider_session(agent)
    if not live_sid:
        return {}
    found: dict[str, dict[str, Any]] = {}
    for key, lease in sessions.items():
        if not isinstance(lease, dict) or lease.get("agent") != name:
            continue
        if lease.get("state") != "compact-unknown" or lease.get("phase") != "unknown":
            continue
        if not isinstance(lease.get("token"), str) or not lease.get("token"):
            continue
        held_sid = str(lease.get("session_id") or "")
        if not held_sid or held_sid == live_sid or key != held_sid:
            continue
        if session_id and held_sid != session_id:
            continue
        if token and str(lease.get("token") or "") != token:
            continue
        if _timestamp(lease.get("requested_at") or lease.get("reserved_at")) is None:
            continue
        if not _lease_identity_matches(lease, agent):
            continue
        found[key] = copy.deepcopy(lease)
    return found


def _finished_window_candidates(agent: host.Member, sessions: dict[str, Any],
                                session_id: str | None, token: str | None) -> dict[str, dict[str, Any]]:
    name = agent.get("name")
    found = {}
    for key, entry in sessions.items():
        if not isinstance(entry, dict) or entry.get("agent") != name:
            continue
        address = entry.get("address")
        if not isinstance(address, str) or not address or address == agent.get("address"):
            continue
        if entry.get("state") == "reset-unknown":
            if key != f"reset:{name}" or entry.get("reset_of") != name:
                continue
            held = entry.get("session_id")
        elif (entry.get("state") == "compact-unknown" and entry.get("phase") == "unknown"
              and entry.get("session_id", key) == key):
            # Quick and guarded compactions store the session only as the map key.
            held = key
        else:
            continue
        if (not isinstance(held, str) or not held or (session_id and held != session_id)
                or not _valid_operation_token(entry.get("token")) or (token and entry["token"] != token)
                or (held.startswith("devin-pane:") and held != f"devin-pane:{address}")):
            continue
        if (_valid_recorded_identity(entry) and entry["terminal_created_ms"] > 0
                and entry["team"] == agent.get("team") and entry["role"] == agent.get("role")):
            found[key] = entry
    return found


def release_verified_compact_replacement(
    agent: host.Member,
    led: ledger.Ledger,
    *,
    session_id: str | None = None,
    token: str | None = None,
) -> list[tuple[str, dict[str, Any]]]:
    """Recheck host proof outside the lock, then compare the entire operation under lock."""
    with led._leases_lock():
        peek = copy.deepcopy(led._load_leases().get("sessions", {}))
    finished = _finished_window_candidates(agent, peek, session_id, token)
    candidates = finished or _obsolete_compact_candidates(
        agent, peek, session_id=session_id, token=token)
    held_sessions = {entry.get("session_id", key) for key, entry in candidates.items()}
    if not candidates or not _roster_verified_replacement(agent, held_sessions, finished):
        return []
    initial = _replacement_member_fingerprint(agent)
    name = str(agent.get("name") or "")
    try:
        rechecked = agent_info(name)
    except (OSError, RuntimeError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        return []
    if (_replacement_member_fingerprint(rechecked) != initial
            or not _roster_verified_replacement(rechecked, held_sessions, finished)):
        return []

    def clear(leases: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
        sessions = leases.setdefault("sessions", {})
        if any(sessions.get(key) != expected for key, expected in candidates.items()):
            return []
        audit = leases.setdefault("compact_recovery_audit", [])
        if not isinstance(audit, list):
            return []
        removed = []
        replacement = {
            "session_id": _session(agent),
            "team": agent.get("team"),
            "role": agent.get("role"),
            "kind": agent.get("kind"),
            "address": agent.get("address"),
            "terminal_created_ms": agent.get("created_ms"),
        }
        for key, expected in candidates.items():
            removed.append((key, copy.deepcopy(expected)))
            audit.append({
                "released_at": _now().isoformat(),
                "release": "verified-session-replacement",
                "proof": "finished-window" if finished else "recorded-seat",
                "operation_session": expected.get("session_id", key),
                "replacement": copy.deepcopy(replacement),
                "operation": copy.deepcopy(expected),
            })
            del sessions[key]
        return removed

    return list(led.mutate_leases(clear))


def _reset_command(policy: dict[str, Any], kind: Any) -> str | None:
    commands = dict(RESET_COMMANDS)
    overrides = (policy.get("context") or {}).get("reset_commands")
    if isinstance(overrides, dict):
        commands.update(overrides)
    command = commands.get(kind)
    return str(command) if command else None


def _reset_target_name(policy: dict[str, Any], name: str) -> str:
    """Accept a worker role alias, but resolve it before any reset state is keyed."""
    prefix = usage.team_prefix(policy)
    if name.startswith(prefix) and usage.TEAM_AGENT.fullmatch(name):
        return name
    if re.fullmatch(r"[a-z0-9]+", name or ""):
        candidate = prefix + name
        if usage.TEAM_AGENT.fullmatch(candidate):
            return candidate
    return name


def _canonical_cloud_role_state(policy: dict[str, Any], role: str) -> str:
    """`none`, `cloud`, or `ambiguous` for a configured v1 cloud seat.

    Canonical ownership comes from the parent seat's configured ``cloud``
    reference, cross-checked with the cloud seat's own slot/parent/kind spec.
    A contradiction is not evidence that the pane is local: it is ambiguous
    cloud evidence and must fail closed.
    """
    seats = policy.get("team_v1")
    if not isinstance(seats, dict):
        return "none"
    owners: list[str] = []
    for owner, owner_spec in seats.items():
        if isinstance(owner_spec, dict) and owner_spec.get("cloud") == role:
            owners.append(str(owner))
    spec = seats.get(role)
    spec = spec if isinstance(spec, dict) else {}
    looks_like_cloud_spec = bool(
        spec.get("kind") == "devin" and role.startswith("cloud")
        and (spec.get("slot") or spec.get("parent"))
    )
    if not owners and not looks_like_cloud_spec:
        return "none"
    if len(owners) != 1:
        return "ambiguous"
    if (spec.get("kind") != "devin" or not isinstance(spec.get("slot"), str)
            or not spec.get("slot") or spec.get("parent") != owners[0]):
        return "ambiguous"
    return "cloud"


def _cloud_reset_refusal(name: str) -> RuntimeError:
    return RuntimeError(
        f"hx reset is refused for Devin cloud seat {name}: lead-owned recovery is to "
        "close the affected pane and rerun the v1 launcher to resume the existing "
        "provisioned Free slot"
    )


def _devin_cloud_reset_problem(
    agent: host.Member, policy: dict[str, Any], name: str,
) -> RuntimeError | None:
    # A configured cloud seat must remain protected even when the current
    # provider telemetry is missing or contradicts its canonical role.
    role = name.removeprefix(usage.team_prefix(policy))
    canonical = _canonical_cloud_role_state(policy, role)
    mode = str(agent.get("process_mode") or "unknown")
    fingerprint = agent.get("devin_resume_fingerprint")
    positive_cloud = mode == "cloud" or bool(fingerprint)
    if positive_cloud or canonical != "none":
        return _cloud_reset_refusal(name)
    return None


def _detect() -> host.Host:
    detected = host.detect()
    if detected is None:
        raise RuntimeError("hx needs a team host: run it inside a Herdr pane or the Herdr app")
    return detected


def _send_checked(name: str, text: str, *, wait: bool = False,
                  until: tuple[str, ...] = (), timeout_ms: int | None = None) -> host.SendResult:
    return _detect().send_checked(name, text, wait=wait, until=until, timeout_ms=timeout_ms)


def _send_slash(member: host.Member, command: str) -> bool:
    return _detect().send_slash(member, command)


def agent_info(name: str) -> host.Member:
    return _detect().info(name)


# Herdr reports a finished turn as "done" and an untouched one as "idle"; both are ready for input.
READY = usage.READY


def _boundary_threshold(settings: dict, kind: str | None, fallback: float) -> float:
    thresholds = settings.get("boundary_thresholds")
    if not isinstance(thresholds, dict) or kind not in thresholds:
        return fallback
    value = thresholds[kind]
    if type(value) not in (int, float) or not 0 < value <= 1:
        raise ValueError("invalid provider boundary threshold")
    return value


def _session(agent: host.Member) -> str:
    sid = agent.get("session_id") or ""
    if not sid and agent.get("kind") == "claude" and agent.get("address"):
        sid = _claude_session_for_pane(str(agent["address"]))
    if not sid and agent.get("kind") == "devin":
        # Devin exposes no provider session through the host; the pane is the only stable identity.
        pane = str(agent.get("address") or agent.get("name") or "")
        if pane:
            sid = f"devin-pane:{pane}"
    return sid


def _claude_session_for_pane(pane_id: str) -> str:
    state_dir = Path(os.environ.get("HX_STATE_DIR", Path.home() / ".herdr-team" / "state"))
    best: tuple[str, str] | None = None
    for path in state_dir.glob("claude-status-*.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if data.get("herdr_pane_id") == pane_id and data.get("session_id"):
            stamp = str(data.get("timestamp") or "")
            if best is None or stamp > best[0]:
                best = (stamp, str(data["session_id"]))
    return best[1] if best else ""


def _herdr_read(name: str, lines: int = 200) -> str:
    return _detect().read(name, lines)


def _squash(text: str) -> str:
    # TUIs hard-wrap long replies (OpenCode splits "re-" / "review"), so compare without whitespace.
    return "".join(text.split())


# Devin pane footer: "Context: 157k / 262k tokens (59%)" wide, "44k / 262k (16%)" narrow.
_DEVIN_USAGE = re.compile(
    r"(\d+(?:\.\d+)?)\s*([kKmM])?\s*/\s*(\d+(?:\.\d+)?)\s*([kKmM])?\s*"
    r"(?:tokens?\b)?\s*\(\s*(\d+(?:\.\d+)?)\s*%\s*\)"
)

_DEVIN_UNIT = {"k": 1e3, "m": 1e6}


def _devin_footer_member(line: str) -> bool:
    """A line of the Devin footer status block; anything else ends the block.

    The block is the status chrome Devin draws at the bottom: usage lines
    (Context marker with the model prefix, or the narrow bare form), the
    model/mode line, the Pro quota line, update nags, separators and blanks.
    Task output above it — including a Context example — is never footer.
    """
    if not line:
        return True
    if "Context:" in line:
        prefix = line.rsplit("Context:", 1)[0].strip()
        return not prefix or bool(re.match(r"^SWE-2\b", prefix))
    return bool(
        _DEVIN_USAGE.fullmatch(line)
        or re.match(r"^SWE-2\b.*[·|]", line)
        or re.match(r"^Pro\s*[·|]", line)
        or re.match(r"^Update\s+v?[\d.]", line)
        or re.fullmatch(r"[─—\-=\s]+", line)
    )


def _devin_footer_lines(pane_text: str) -> list[str]:
    block: list[str] = []
    for raw in reversed((pane_text or "").rstrip().splitlines()):
        line = raw.strip()
        if not _devin_footer_member(line):
            break
        block.append(line)
    return block


def _devin_footer_label(pane_text: str) -> str | None:
    label = None
    for line in _devin_footer_lines(pane_text):
        prefix, marker, usage = line.partition("Context:")
        if marker or _DEVIN_USAGE.fullmatch(line):
            if "Context:" in usage or _parse_devin_footer(line) is None:
                return None
        prefix = prefix.strip()
        if not re.match(r"^SWE-2\b", prefix):
            continue
        parts = re.split(r"[·|]", prefix, maxsplit=1)
        if len(parts) != 2 or not parts[1].strip():
            return None
        candidate = parts[0].strip()
        if label is not None and candidate != label:
            return None
        label = candidate
    return label


def _parse_devin_footer(pane_text: str) -> tuple[float, float] | None:
    """(used, total) tokens from the last footer usage line; None when absent or inconsistent.

    Only the contiguous footer status block at the bottom counts: a Context
    line in task output above the block is prose, not telemetry. A footer
    line that fails its own percentage check is a present-but-broken footer:
    unknown, never an older line.
    """
    for line in _devin_footer_lines(pane_text):
        if "Context:" in line:
            _prefix, rest = line.rsplit("Context:", 1)
            match = _DEVIN_USAGE.fullmatch(rest.strip())
            if match is None:
                return None
        else:
            match = _DEVIN_USAGE.fullmatch(line)
            if match is None:
                continue
        used = float(match[1]) * _DEVIN_UNIT.get((match[2] or "").lower(), 1.0)
        total = float(match[3]) * _DEVIN_UNIT.get((match[4] or "").lower(), 1.0)
        if total <= 0 or used < 0:
            return None
        # The footer shows its own percentage; a mismatch means the line is not what it looked like.
        if abs(used / total * 100 - float(match[5])) > 1.5:
            return None
        return used, total
    return None


def _has_acknowledgement(value: Any, expected: str) -> bool:
    if isinstance(value, str):
        return _squash(expected) in _squash(value)
    if isinstance(value, dict):
        return any(_has_acknowledgement(item, expected) for item in value.values())
    if isinstance(value, list):
        return any(_has_acknowledgement(item, expected) for item in value)
    return False


def _has_blocking_session_lease(
    sessions: dict[str, Any],
    sid: str,
    name: str,
    task: dict[str, Any],
    project: str,
) -> bool:
    for key, lease in sessions.items():
        if key == sid:
            return True
        if not isinstance(lease, dict) or lease.get("agent") != name:
            continue
        if "token" in lease:
            held_sid = str(lease.get("session_id") or key)
            if held_sid and held_sid != sid:
                continue
        is_current_task_hold = (
            key == name
            and lease.get("state") == "held"
            and "token" not in lease
            and lease.get("task_id") == task.get("id")
            and lease.get("project") == project
            and task.get("owner") == name
            and task.get("status") in ledger.Ledger.OPEN_STATUSES
        )
        if not is_current_task_hold:
            return True
    return False


def _sample(session_id: str, tokens: Any, limit: Any, sampled_at: str) -> dict[str, Any]:
    try:
        fraction = float(tokens) / float(limit)
        if float(tokens) < 0 or float(limit) <= 0 or not math.isfinite(fraction):
            raise ValueError("invalid context counters")
    except (ValueError, TypeError, ZeroDivisionError):
        return {"session_id": session_id, "utilisation": None, "sampled_at": sampled_at}
    return {"session_id": session_id, "utilisation": fraction, "sampled_at": sampled_at}


def _codex_rollout_paths(sessions_dir: Path, session_id: str) -> list[Path]:
    try:
        return sorted(sessions_dir.rglob(f"*{session_id}*.jsonl"))
    except OSError:
        return []


class _ObservedSample(dict):
    rollout: dict[str, Any] | None = None
    compacted_at: dt.datetime | None = None


def _codex_rollout_observation(session_id: str,
                               sessions_dir: Path | None = None) -> dict[str, Any]:
    """One pass over the rollouts bound to a Codex session.

    A file is bound only by its own ``session_meta`` id — a filename that
    merely contains the session id, or a meta for another session, is unbound
    and skipped. Each bound file reports its session cwd, the newest
    ``token_count`` sample, and the newest record of each model kind:
    ``thread_settings_applied``, the provider-applied model a change writes,
    and ``turn_context``, the per-turn equivalent. Lines that are not JSON
    objects, ``null`` included, carry no evidence. Model records keep a
    ``(timestamp, order)`` key so the newest across files is deterministic.
    """
    sessions = sessions_dir or usage.default_codex_sessions_dir()
    files: list[dict[str, Any]] = []
    order = 0
    for path in _codex_rollout_paths(sessions, session_id):
        try:
            entry, order = _scan_codex_rollout(path, session_id, order)
        except OSError:
            continue
        if entry is not None:
            files.append(entry)
    return {"session_id": session_id, "files": files}


def _scan_codex_rollout(path: Path, session_id: str,
                        order: int) -> tuple[dict[str, Any] | None, int]:
    # Keep one physical line at a time, retaining splitlines' Unicode separators.
    # Publish the file's observations and tie-break order only after a complete read.
    with path.open(encoding="utf-8") as stream:
        # Release the physical line before decoding its JSON, even for wide text.
        lines = chain.from_iterable(map(str.splitlines, stream))
        meta: dict[str, Any] | None = None
        sample: dict[str, Any] | None = None
        compacted_at = None
        awaiting_compaction_count = False
        turn_started_at = None
        applied: dict[str, Any] | None = None
        fallback: dict[str, Any] | None = None
        for line in lines:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if not isinstance(event, dict):
                continue
            payload = event.get("payload")
            if not isinstance(payload, dict):
                continue
            etype = event.get("type")
            if etype == "session_meta":
                # Binding needs only these two fields. Instructions can be large.
                meta = {"id": payload.get("id"), "cwd": payload.get("cwd")}
                continue
            if etype == "compacted":
                # The nested usage is for the summarization call. The old
                # window is gone, and the new one has not been measured yet.
                awaiting_compaction_count = True
                compacted_at = _timestamp(event.get("timestamp"))
                sample = _sample(session_id, None, None, event.get("timestamp"))
                continue
            if etype == "event_msg" and payload.get("type") == "task_started":
                turn_started_at = event.get("timestamp") or turn_started_at
                continue
            if etype == "event_msg" and payload.get("type") == "token_count":
                info = payload.get("info")
                if isinstance(info, dict):
                    last = info.get("last_token_usage")
                    tokens = None
                    if isinstance(last, dict):
                        tokens = last.get("input_tokens")
                        if (awaiting_compaction_count and tokens == 0
                                and last.get("output_tokens") == 0):
                            # Codex publishes the new window estimate as a total only.
                            tokens = last.get("total_tokens", tokens)
                    count = _sample(
                        session_id, tokens, info.get("model_context_window"),
                        event.get("timestamp"))
                    if not awaiting_compaction_count or count["utilisation"] is not None:
                        sample = count
                        awaiting_compaction_count = False
                continue
            model = record = None
            if (etype == "event_msg"
                    and payload.get("type") == "thread_settings_applied"):
                settings = payload.get("thread_settings")
                model = settings.get("model") if isinstance(settings, dict) else None
                record = "thread_settings_applied"
            elif etype == "turn_context":
                model = payload.get("model")
                record = "turn_context"
            if record and isinstance(model, str) and model:
                order += 1
                stamp = event.get("timestamp")
                keyed = {"key": (str(stamp) if stamp else "", order),
                         "model": model,
                         "timestamp": str(stamp) if stamp else None,
                         "record": record,
                         "source": f"{path} ({record})"}
                if record == "thread_settings_applied":
                    if applied is None or keyed["key"] > applied["key"]:
                        applied = keyed
                elif fallback is None or keyed["key"] > fallback["key"]:
                    fallback = keyed
    if not isinstance(meta, dict) or meta.get("id") != session_id:
        return None, order
    return {"path": path, "cwd": meta.get("cwd"), "sample": sample, "compacted_at": compacted_at,
            "turn_started_at": turn_started_at, "applied": applied, "fallback": fallback}, order


def _codex_sample(agent: host.Member, session_id: str,
                  observation: dict[str, Any]) -> dict[str, Any]:
    sample = _ObservedSample(
        session_id=session_id, utilisation=None, sampled_at=None)
    agent_cwd = ledger._canonical_path(str(agent.get("cwd") or ""))
    newest_at = None
    for entry in observation["files"]:
        candidate = entry["sample"]
        if not candidate or ledger._canonical_path(str(entry.get("cwd") or "")) != agent_cwd:
            continue
        sampled_at = _timestamp(candidate["sampled_at"])
        if newest_at is None or (sampled_at is not None and sampled_at > newest_at):
            sample.update(candidate)
            sample.compacted_at = entry.get("compacted_at")
            if entry.get("turn_started_at"):
                sample["turn_started_at"] = entry.get("turn_started_at")
            newest_at = sampled_at
    sample.rollout = observation
    return sample


def _codex_applied_from(observation: dict[str, Any]) -> dict[str, Any] | None:
    """The newest applied-model record in a rollout observation.

    ``thread_settings_applied`` is the record a model change writes — the
    settings the provider applied, never the configured ones — so the newest
    is the live model. Without it, the newest ``turn_context`` model is the
    equivalent per-turn record.
    """
    best: dict[str, dict[str, Any] | None] = {
        "thread_settings_applied": None, "turn_context": None}
    for entry in observation["files"]:
        for record in (entry["applied"], entry["fallback"]):
            if record is None:
                continue
            current = best[record["record"]]
            if current is None or record["key"] > current["key"]:
                best[record["record"]] = record
    found = best["thread_settings_applied"] or best["turn_context"]
    if found is None:
        return None
    return {key: found[key] for key in ("model", "timestamp", "record", "source")}


def _codex_applied_model(session_id: str,
                         sessions_dir: Path | None = None) -> dict[str, Any] | None:
    """The model the bound Codex session actually runs, read from its rollout.

    Anything else is no evidence: a file naming the session whose
    ``session_meta`` id says otherwise — or that carries no ``session_meta``
    at all — is not the bound session, and no applied record is None.
    """
    if not session_id:
        return None
    return _codex_applied_from(_codex_rollout_observation(session_id, sessions_dir))


def _codex_model_status(session_id: str, policy: dict[str, Any],
                        observation: dict[str, Any] | None = None) -> dict[str, Any]:
    selected = (policy.get("codex") or {}).get("strong_model")
    if observation is not None and observation.get("session_id") != session_id:
        observation = None
    applied = (_codex_applied_from(observation) if observation is not None
               else _codex_applied_model(session_id)) if session_id else None
    observed = applied["model"] if applied else None
    if observed is None or selected is None:
        status = "unknown"
    else:
        status = "ok" if observed == selected else "drift"
    return {"status": status, "selected": selected, "observed": observed,
            "source": applied["source"] if applied else None}


_DEVIN_NATIVE_CONTEXT_WINDOWS = {"swe-2-1-xhigh": 262144, "swe-2-1-max": 262144}


def _devin_transcript_path(agent: host.Member) -> Path:
    return devin_mod.state_dir() / str(agent.get("name") or "") / "transcript.json"


def _devin_transcript_sample(agent: host.Member, policy: dict[str, Any], sid: str,
                             footer_text: str) -> dict[str, Any] | None:
    path = _devin_transcript_path(agent)
    if not path.exists():
        return None
    unknown = {"session_id": sid, "utilisation": None, "sampled_at": None,
               "source": "transcript", "at_least": True}
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        mtime_ms = path.stat().st_mtime * 1000
    except (OSError, ValueError, UnicodeError):
        return unknown
    created_ms = agent.get("created_ms")
    if (isinstance(created_ms, (int, float)) and not isinstance(created_ms, bool)
            and mtime_ms <= float(created_ms)):
        return None
    steps = doc.get("steps") if isinstance(doc, dict) else None
    if not isinstance(steps, list):
        return unknown
    latest = None
    for step in reversed(steps):
        if not isinstance(step, dict):
            continue
        metrics = step.get("metrics")
        if not isinstance(metrics, dict):
            continue
        prompt = metrics.get("prompt_tokens")
        if isinstance(prompt, (int, float)) and not isinstance(prompt, bool) and prompt >= 0:
            latest = (step, float(prompt))
            break
    if latest is None:
        return None
    step, prompt = latest
    agent_doc = doc.get("agent") if isinstance(doc, dict) else None
    model = devin_mod.model_id(agent_doc.get("model_name") if isinstance(agent_doc, dict) else None)
    footer_usage = _parse_devin_footer(footer_text)
    window = _DEVIN_NATIVE_CONTEXT_WINDOWS.get(model) if model else None
    at_least = False
    if window is None and footer_usage:
        window = footer_usage[1]
    if window is None and model:
        window = policy.get("context_limits", {}).get(model)
        at_least = window is not None
    if window is None:
        return unknown
    sampled_at = step.get("timestamp") if isinstance(step.get("timestamp"), str) else None
    if _timestamp(sampled_at) is None:
        try:
            sampled_at = dt.datetime.fromtimestamp(path.stat().st_mtime, dt.timezone.utc).isoformat()
        except OSError:
            sampled_at = None
    sample = _sample(sid, prompt, window, sampled_at)
    sample["source"] = "transcript"
    sample["at_least"] = at_least
    return sample


def telemetry(agent: host.Member, policy: dict[str, Any]) -> dict[str, Any]:
    """Read only the provider session named by the host; never pick newest globally."""
    sid = _session(agent)
    unknown = {"session_id": sid, "utilisation": None, "sampled_at": None}
    if not sid:
        return unknown
    try:
        if agent.get("kind") == "codex":
            return _codex_sample(agent, sid, _codex_rollout_observation(sid))
        elif agent.get("kind") == "claude":
            state_dir = Path(os.environ.get("HX_STATE_DIR", Path.home() / ".herdr-team" / "state"))
            path = state_dir / f"claude-status-{sid}.json"
            data = json.loads(path.read_text(encoding="utf-8"))
            if data.get("session_id") == sid:
                timestamp = data.get("timestamp") or dt.datetime.fromtimestamp(path.stat().st_mtime, dt.timezone.utc).isoformat()
                return _sample(sid, (data.get("context_window") or {}).get("used_percentage"), 100, timestamp)
        elif agent.get("kind") == "devin":
            try:
                footer = _herdr_read(str(agent.get("name") or ""), lines=8)
            except (OSError, subprocess.SubprocessError):
                return unknown
            transcript = _devin_transcript_sample(agent, policy, sid, footer)
            if transcript is not None:
                return transcript
            parsed = _parse_devin_footer(footer)
            if parsed is not None:
                sample = _sample(sid, parsed[0], parsed[1], _now().isoformat())
                sample["source"] = "footer"
                sample["at_least"] = True
                return sample
            return unknown
        elif agent.get("kind") == "opencode":
            shared_db = usage.default_opencode_db_path()
            role = str(agent.get("role") or "")
            builder = team_structure.builder_seats(policy).get(role, {})
            if builder.get("kind") == "opencode":
                candidates = [opencode_db.seat_db_path(role, shared_db, policy=policy)]
            elif opencode_db.isolated_db_paths():
                candidates = opencode_db.session_db_paths(sid, shared_db)
            else:
                candidates = [shared_db]
            for db_path in candidates:
                try:
                    with sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True) as conn:
                        rows = conn.execute("SELECT time_created, data FROM message WHERE session_id = ? ORDER BY time_created DESC", (sid,))
                        turn_started_created = None
                        for created, raw in rows:
                            data = json.loads(raw)
                            if data.get("role") == "user" and turn_started_created is None:
                                turn_started_created = created
                            if data.get("role") != "assistant":
                                continue
                            tokens = data.get("tokens") or {}
                            if (tokens.get("input") == 0 and (tokens.get("cache") or {}).get("read", 0) == 0
                                    and not data.get("finish") and not (data.get("time") or {}).get("completed")):
                                continue
                            model = data.get("modelID")
                            limit = policy.get("context_limits", {}).get(model)
                            timestamp = dt.datetime.fromtimestamp(created / 1000, dt.timezone.utc).isoformat()
                            sample = _sample(sid, tokens.get("input") + (tokens.get("cache") or {}).get("read", 0), limit, timestamp)
                            if turn_started_created is not None:
                                sample["turn_started_at"] = dt.datetime.fromtimestamp(turn_started_created / 1000, dt.timezone.utc).isoformat()
                            return sample
                except (OSError, sqlite3.Error):
                    continue
    except (OSError, ValueError, TypeError, sqlite3.Error):
        pass
    return unknown


def session_telemetry(agent: host.Member, policy: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    sid = _session(agent)
    if not sid:
        return sid, {"session_id": sid, "utilisation": None, "sampled_at": None}
    bound = {**agent, "session_id": sid}
    return sid, telemetry(bound, policy)


def _fresh(sample: dict[str, Any], sid: str, now: dt.datetime, after: dt.datetime | None = None) -> bool:
    timestamp = _timestamp(sample.get("sampled_at"))
    value = sample.get("utilisation")
    turn_started = _timestamp(sample.get("turn_started_at"))
    return bool(
        sid and sample.get("session_id") == sid and timestamp
        and (turn_started is None or timestamp >= turn_started)
        and timestamp <= now
        and (after is None or timestamp > after)
        and isinstance(value, (int, float)) and math.isfinite(value) and value >= 0
    )


def _positive(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) and number > 0 else None


def _lead_telemetry(sid: str, policy: dict[str, Any]) -> dict[str, Any]:
    unknown = {"session_id": sid, "utilisation": None, "sampled_at": None}
    if not sid:
        return unknown
    state_dir = Path(os.environ.get("HX_STATE_DIR", Path.home() / ".herdr-team" / "state"))
    path = state_dir / f"claude-status-{usage._safe_session_id(sid)}.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("session_id") != sid:
            return unknown
        window = data.get("context_window") or {}
        fallback = policy.get("context_limits", {}).get("claude-lead", 400000)
        current = window.get("current_usage")
        if current is not None:
            limit = _positive(window.get("context_window_size")) or fallback
            counters = [float(current["input_tokens"]),
                        float(current.get("cache_creation_input_tokens", 0)),
                        float(current.get("cache_read_input_tokens", 0))]
            if any(value < 0 or not math.isfinite(value) for value in counters):
                return unknown
            tokens = sum(counters)
        else:
            reported = _positive(window.get("context_window_size"))
            if reported is None and "context_window_size" not in window:
                return unknown
            limit = reported or fallback
            tokens = float(window.get("used_percentage")) * limit / 100
        timestamp = data.get("timestamp") or dt.datetime.fromtimestamp(path.stat().st_mtime, dt.timezone.utc).isoformat()
        return _sample(sid, tokens, limit, timestamp)
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        return unknown


def _compact_steps(name: str, task_id: str) -> list[str]:
    return [
        f"hx checkpoint write {task_id} --owner {name} --objective '<current objective>' --decisions '<decisions>' --errors '<exact errors or none>' --tests '<tests and results>' --next '<next action>'",
        f"Run hx compact {name} --task {task_id}. It types the provider's /compact "
        "as keys through the one guarded path — the screen must prove no pending "
        "prompt before each Enter — presses Enter again when the command menu "
        "keeps it staged, proves the same session at lower utilisation, and "
        "re-briefs the worker from the checkpoint.",
    ]


def write_lead_checkpoint(led: ledger.Ledger, **sections: str) -> Path:
    path = led.repo_root / ".hx" / "checkpoints" / "lead.md"
    saved = checkpoint._read_authored_sections(path)
    for field, heading in (("objective", "Objective"), ("decisions", "Decisions"),
                           ("errors", "Exact errors"), ("tests", "Tests"),
                           ("next_action", "Next action"), ("references", "References")):
        sections[field] = sections.get(field) or saved.get(heading, "")
    checkpoint._write_checkpoint(
        path, {"id": "lead"}, **sections,
        git_status=[], diff_stat=[], committed=[], ledger_rev=0,
    )
    return path


class Controller:
    def __init__(self, led: ledger.Ledger | None = None, policy: dict[str, Any] | None = None):
        self.ledger = led if led is not None else ledger.default_ledger()
        self.policy = policy if policy is not None else usage.load_policy()
        self.guard_path = Path(os.environ.get("HX_COMPACT_GUARD_PATH", self.ledger.leases_path.parent / "compact-guard.json"))
        self.recovery_path = self.ledger.leases_path.parent / "lead-recovery.json"
        self.resets_path = default_resets_path(self.ledger.leases_path)
        self.boundary_path = self.ledger.repo_root / ".hx" / "context-boundaries.jsonl"

    def record_reset(self, name: str, session_id: str | None = None) -> dict[str, Any]:
        agent = self._agent(name)
        return write_reset(self.resets_path, name, session_id or _session(agent))

    def reset(self, name: str, session_id: str | None = None) -> dict[str, Any]:
        name = _reset_target_name(self.policy, name)
        agent = self._agent(name)
        cloud_refusal = _devin_cloud_reset_problem(agent, self.policy, name)
        if cloud_refusal is not None:
            raise cloud_refusal
        if self._is_lead(name):
            raise ValueError("hx reset targets a worker; the Claude lead self-compacts")
        if agent.get("status") not in READY:
            raise ValueError("agent is not idle; wait for its turn to finish before resetting")
        command = _reset_command(self.policy, agent.get("kind"))
        if not command:
            raise ValueError(
                f"no reset command is configured for {agent.get('kind')}; "
                f"send the reset yourself and record it with hx boundary {name} --reset-sent")
        sid = session_id or _session(agent)
        owner = _hold_owner(name, self.policy)
        hold = f"reset:{name}"
        token = str(uuid.uuid4())

        def reserve(leases: dict[str, Any]) -> dict[str, Any]:
            sessions = leases.setdefault("sessions", {})
            entry = sessions.get(hold)
            if isinstance(entry, dict):
                observed = _session(agent)
                if (entry.get("state") == "reset-unknown" and observed and not _different_window(entry, agent)
                        and observed != entry.get("session_id")):
                    del sessions[hold]
                    return {"action": "verified", "session_id": observed,
                            "from_sid": entry.get("session_id")}
                return {"action": "blocked",
                        "reason": f"a reset for {name} is still unverified; "
                                  f"its reservation blocks another send (owner {entry.get('owner') or owner})"}
            verdict = ledger.key_stream_reason(leases, name, sid)
            if verdict is not None:
                return {"action": "blocked", "reason": verdict[1]}
            sessions[hold] = {
                "agent": name, "state": "resetting", "reset_of": name,
                "owner": owner, **_seat_identity(agent),
                "session_id": sid, "requested_at": _now().isoformat(),
                "token": token}
            return {"action": "reserved"}

        verdict = self.ledger.mutate_leases(reserve)
        if verdict["action"] == "verified":
            return {"action": "reset-verified", "command": command,
                    "new_session_id": verdict["session_id"],
                    **write_reset(self.resets_path, name, verdict.get("from_sid") or sid)}
        if verdict["action"] == "blocked":
            raise RuntimeError(verdict["reason"])
        if not _empty_ready_pane(agent):
            def unreserve(leases: dict[str, Any]) -> None:
                entry = leases.get("sessions", {}).get(hold)
                if isinstance(entry, dict) and entry.get("token") == token:
                    leases.get("sessions", {}).pop(hold, None)
            self.ledger.mutate_leases(unreserve)
            raise RuntimeError(f"composer not empty or unproven; no reset keys sent (owner {owner})")
        refused = None
        try:
            accepted = _send_slash(agent, command)
        except host.SendNotAttempted as exc:
            refused = str(exc)
            accepted = False
        except Exception:
            accepted = False
        if accepted:
            # The lease still proves whether the reset is safe to use; this record
            # only prevents the pre-reset session's stale pressure measurement
            # from hiding an otherwise proven empty replacement composer.
            try:
                write_reset(self.resets_path, name, sid)
            except (OSError, ledger.LockTimeout):
                pass
        if not accepted:
            def fail(leases: dict[str, Any]) -> None:
                entry = leases.get("sessions", {}).get(hold)
                if isinstance(entry, dict) and entry.get("token") == token:
                    entry["state"] = "reset-unknown"
            self.ledger.mutate_leases(fail)
            reason = refused or "host did not accept the reset keys"
            raise RuntimeError(f"{reason} (owner {owner})")
        deadline = time.monotonic() + float(
            self.policy.get("context", {}).get("verification_timeout_seconds", 10))
        new_sid = ""
        fresh_screen = False
        while time.monotonic() < deadline:
            current = self._agent(name)
            observed = _session(current)
            if observed and observed != sid:
                new_sid = observed
                break
            if observed == sid and _fresh_reset_screen(name, agent, current):
                rechecked = self._agent(name)
                if _session(rechecked) == sid and _same_reset_seat(agent, rechecked):
                    fresh_screen = True
                    break
            time.sleep(POLL_INTERVAL_SECONDS)

        def finish(leases: dict[str, Any]) -> None:
            sessions = leases.setdefault("sessions", {})
            entry = sessions.get(hold)
            owned = isinstance(entry, dict) and entry.get("token") == token
            if new_sid or fresh_screen:
                if owned:
                    sessions.pop(hold, None)
            elif owned:
                entry["state"] = "reset-unknown"
                entry["command_accepted"] = True
                entry["accepted_at"] = _now().isoformat()

        self.ledger.mutate_leases(finish)
        if not new_sid and not fresh_screen:
            raise RuntimeError(
                "reset keys went out but no new provider session or fresh empty screen was observed; "
                f"outcome unknown (owner {owner})")
        result = {"action": "reset-verified", "command": command,
                  **write_reset(self.resets_path, name, sid)}
        if new_sid:
            result["new_session_id"] = new_sid
        else:
            result["proof"] = "fresh-screen"
        return result

    def boundary(self, name: str, task_id: str | None = None, *,
                 work_item: str | None = None, session_id: str | None = None,
                 source: str = "boundary") -> dict[str, Any]:
        result = {**self.decide(name, task_id, session_id=session_id, work_item=work_item),
                  "source": source, "recorded_at": _now().isoformat(), "event_id": str(uuid.uuid4())}
        sample = result.get("telemetry")
        if sample is not None:
            sample = dict(sample)
            value = sample.get("utilisation")
            if not isinstance(value, (int, float)) or not math.isfinite(value):
                sample["utilisation"] = None
            result["telemetry"] = sample
        self.boundary_path.parent.mkdir(parents=True, exist_ok=True)
        with ledger.LeaseLock(self.boundary_path.with_suffix(".lock")):
            with self.boundary_path.open("a", encoding="utf-8") as output:
                output.write(json.dumps(result, allow_nan=False) + "\n")
                output.flush()
                os.fsync(output.fileno())
        return result

    def _lead_work_item(self, task_id: str | None, work_item: str | None) -> str:
        if work_item or task_id:
            return work_item or task_id
        path = self.ledger.repo_root / ".hx" / "checkpoints" / "lead.md"
        try:
            text = path.read_text(encoding="utf-8-sig")
            objective = checkpoint._extract_section(text, "Objective")
            if not objective and self.policy.get("context", {}).get("lead_peer"):
                # The live lead also writes a short plain-text handoff.
                flight = re.search(r"(?im)^In flight:\s*(\S[^\n]*)", text)
                if (flight and not re.match(r"[A-Za-z ]+:", flight[1])
                        and all(re.search(rf"(?im)^{label}:[ \t]*\S", text) for label in ("Live", "Seats"))):
                    return "handoff:" + hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
        except OSError:
            objective = None
        if not objective:
            raise ValueError("lead work item unknown; pass --work-item <item> or --task <id>, or write the lead checkpoint objective")
        return "objective:" + hashlib.sha256(objective.encode("utf-8")).hexdigest()[:16]

    @staticmethod
    def _has_session_lease(sessions: dict[str, Any], sid: str, name: str) -> bool:
        for key, lease in sessions.items():
            if key == sid:
                return True
            if isinstance(lease, dict) and lease.get("agent") == name:
                return True
        return False

    @staticmethod
    def _stale_after_compaction(sample: dict[str, Any], guard: dict[str, Any]) -> bool:
        """The sample predates the last successful compaction, so it cannot drive a new one."""
        proof = _timestamp(guard.get("last_compacted_sample"))
        sampled = _timestamp(sample.get("sampled_at"))
        return bool(proof and sampled and sampled < proof)

    def _agent(self, name: str) -> host.Member:
        prefix = usage.team_prefix(self.policy)
        if not (name.startswith(prefix) and usage.TEAM_AGENT.fullmatch(name)):
            raise ValueError("agent is outside the configured team")
        return agent_info(name)

    def _is_lead(self, name: str) -> bool:
        return name == usage.lead_name(self.policy, usage.team_prefix(self.policy))

    def _task(self, name: str, task_id: str | None, allow_in_progress: bool = False) -> dict[str, Any]:
        tasks = [t for t in self.ledger.list_tasks() if t.get("owner") == name]
        unfinished_tasks = [t for t in tasks if t.get("status") not in ledger.Ledger.CLOSED_STATUSES]
        if unfinished_tasks and not allow_in_progress:
            raise _reasoned(ValueError("agent has an unfinished task"), "task-unfinished", "close or reassign the stale hx task, or finish it before compacting")
        if len(unfinished_tasks) > 1:
            raise _reasoned(ValueError("agent has multiple unfinished tasks"), "multiple-unfinished-tasks", "close or reassign every open hx task except the current one")
        if not tasks:
            raise _reasoned(ValueError("no task registered for agent"), "task-unregistered", "register the current work with hx task add and write its checkpoint")
        task = unfinished_tasks[0] if unfinished_tasks else max(tasks, key=lambda t: t.get("updated", ""))
        if task_id and task["id"] != task_id:
            raise _reasoned(ValueError("task is not the current task or most recent boundary for agent"), "task-not-current", "name the current task or finish the old boundary before compacting")
        return task

    def _dirty_paths(self, workdir: Path, scratch: bool = False) -> set[str]:
        rc, dirty, error = checkpoint._run_git(
            ["status", "--porcelain", "-z", "--untracked-files=all"], workdir)
        if rc:
            raise ValueError("cannot verify worktree: " + error)
        paths: set[str] = set()
        entries = iter(dirty.split("\0"))
        for entry in entries:
            if not entry:
                continue
            if len(entry) < 4:
                raise ValueError("cannot verify malformed worktree status")
            if not scratch and entry.startswith("?? ") and entry[3:].startswith(_SCRATCH_DIRS):
                continue
            paths.add(ledger._canonical_path(workdir / entry[3:]))
            if "R" in entry[:2] or "C" in entry[:2]:
                original = next(entries, "")
                if not original:
                    raise ValueError("cannot verify incomplete worktree rename")
                paths.add(ledger._canonical_path(workdir / original))
        return paths

    def _check_worktrees(self, agent: host.Member, task: dict[str, Any]) -> None:
        """Unsaved edits block a compaction only where this agent's own work lives.

        That is the whole worktree of its task, and in the repository its pane happens
        to stand in, the files of its own open task. Other edits there belong to others.
        """
        workdir = Path(task.get("worktree") or self.ledger.repo_root)
        owned = {ledger._canonical_path(path) for path in task.get("files", [])}
        dirty = self._dirty_paths(workdir) - owned
        if dirty and task.get("worktree"):
            raise _reasoned(ValueError("worktree contains edits outside checkpoint task ownership"), "worktree-ownership", "move the unowned edit into the correct task or clean the isolated worktree")
        if not agent.get("cwd"):
            raise _reasoned(ValueError("cannot verify agent repository without pane cwd"), "pane-cwd-unknown", "restore the pane cwd binding, then rerun hx context decide")
        pane_cwd = Path(agent["cwd"])
        if ledger._canonical_path(pane_cwd) == ledger._canonical_path(workdir):
            return
        rc, root, error = checkpoint._run_git(["rev-parse", "--show-toplevel"], pane_cwd)
        if rc or not root.strip():
            raise _reasoned(ValueError("cannot verify agent repository: " + error), "pane-repository-unverified", "repair git in the pane repository, then rerun hx context decide")
        pane_root = Path(root.strip())
        if ledger._canonical_path(pane_root) == ledger._canonical_path(workdir):
            return
        # Scratch counts here: only files of the agent's own open task can block below.
        pane_dirty = self._dirty_paths(pane_root, scratch=True)
        if not pane_dirty:
            return
        pane_ledger_path = pane_root / ".hx" / "ledger.json"
        if pane_ledger_path.exists():
            pane_ledger = ledger.Ledger(
                repo_root=pane_root, ledger_path=pane_ledger_path,
                lock_path=pane_root / ".hx" / "ledger.lock",
                leases_path=self.ledger.leases_path)
            open_owned = {
                ledger._canonical_path(path)
                for active in pane_ledger.list_tasks()
                if active.get("owner") == task["owner"]
                and active.get("status") in ledger.Ledger.OPEN_STATUSES
                for path in active.get("files", [])
            }
            if pane_dirty & open_owned:
                raise _reasoned(ValueError("agent has dirty files owned by an open task in pane repository"), "pane-open-task-dirty", "finish or checkpoint the open task that owns the dirty files")

    def _decide_lead(self, result: dict[str, Any], agent: host.Member, session_id: str | None,
                     task_id: str | None, work_item: str | None) -> dict[str, Any]:
        name = result["agent"]
        kind = agent.get("kind")
        # The lead seat can be any family; every provider recovers with /compact.
        if kind not in ("claude", "codex", "opencode", "devin"):
            raise _reasoned(ValueError(f"no verified in-place recovery for a {kind} lead"), "lead-recovery-unverified", "use a lead provider with a verified in-place compaction recovery")
        sid = _session(agent) or session_id or ""
        sample = (_lead_telemetry(sid, self.policy) if kind == "claude"
                  else session_telemetry(agent, self.policy)[1])
        result.update(session_id=sid, telemetry=sample, agent_kind=kind)
        if kind == "codex":
            result["model"] = _codex_model_status(
                sid, self.policy, getattr(sample, "rollout", None))
        result.setdefault("task_id", "lead")
        if not sid:
            raise _reasoned(ValueError("provider session id unavailable; pass --session <session-id>"), "provider-session-missing", "repair the provider session binding or pass the correct session id")
        settings = self.policy.get("context", {})
        if settings.get("lead_peer") and agent.get("status") not in READY:
            raise _reasoned(_DeferredContext("lead is not idle"), "agent-busy", "wait for the current turn to finish, then rerun hx context decide")
        if not _fresh(sample, sid, _now()):
            raise _reasoned(_UnknownContext("session telemetry unknown or stale"), "telemetry-stale", "run one bounded turn or repair the provider session telemetry binding, then rerun hx context decide")
        item = self._lead_work_item(task_id, work_item)
        result["work_item"] = item
        with self.ledger._leases_lock():
            guard = (ledger._load_json(self.guard_path) or {}).get(name, {})
            task_guard = guard.get("tasks", {}).get(item, {})
            if task_guard.get("failed") or task_guard.get("count", 0) >= self.policy.get("context", {}).get("max_per_task", 2):
                raise _reasoned(ValueError("task compaction loop guard"), "task-compaction-loop-guard", "inspect the failed compaction guard and clear it only after the cause is fixed")
            last = _timestamp(guard.get("last_at"))
            if last and (_now() - last).total_seconds() < self.policy.get("context", {}).get("min_interval_min", 20) * 60:
                raise _reasoned(_DeferredContext("minimum compaction interval"), "compaction-cooldown", "wait for the compaction guard interval or inspect the guard record")
        threshold = _boundary_threshold(settings, kind, settings.get(
            "claude_lead_threshold" if kind == "claude" else "pressure_threshold", 0.6))
        if sample["utilisation"] < threshold:
            raise _RetainContext("below lead recovery threshold")
        # The pending record carries the session and utilisation the
        with self.ledger._leases_lock():
            verdict = ledger.key_stream_reason(self.ledger._load_leases(), name, sid)
            if verdict is not None:
                raise _reasoned(_DeferredContext(verdict[1]), "key-stream-held", "wait for the held key stream operation or recover it before retrying")
            pending = ledger._load_json(self.recovery_path) or {}
            existing = pending.get(name)
            keep_id = (
                existing.get("id")
                if isinstance(existing, dict)
                and existing.get("session_id") == sid
                and existing.get("work_item") == item
                else None
            )
            pending[name] = {"id": keep_id or uuid.uuid4().hex, "session_id": sid,
                             "utilisation": sample["utilisation"], "work_item": item,
                             "at": _now().isoformat()}
            ledger._atomic_write_json(self.recovery_path, pending)
        if settings.get("lead_peer"):
            result.update(action="compact-needed", reason="idle lead above peer compaction threshold",
                          peer=settings["lead_peer"])
            return result
        quoted_name = "'" + name.replace("'", "''") + "'"
        quoted_sid = "'" + sid.replace("'", "''") + "'"
        quoted_item = "'" + item.replace("'", "''") + "'"
        command = f"Start-Sleep 60; hx compact {quoted_name} --quick"
        background = "Start-Process powershell.exe -WindowStyle Hidden -ArgumentList '-NoProfile', '-Command', '" + command.replace("'", "''") + "'"
        result.update(action="self-compact", reason=f"{kind} lead above threshold; /compact at the next turn boundary", steps=[
            f"hx checkpoint write lead --owner {quoted_name} --objective '<current objective>' --decisions '<decisions>' --errors '<exact errors or none>' --tests '<tests and results>' --next '<next action>'",
            background,
            "End the turn so the background guarded /compact can reach the idle pane.",
            f"After compaction resumes, confirm with hx context self-compacted {quoted_name} --session {quoted_sid} --work-item {quoted_item}",
        ])
        return result

    def self_compacted(self, name: str, session_id: str, work_item: str | None = None) -> dict[str, Any]:
        agent = self._agent(name)
        kind = agent.get("kind")
        if not self._is_lead(name) or kind not in ("claude", "codex", "opencode", "devin"):
            raise ValueError("self-compacted requires a lead with an in-place recovery")
        live_sid = _session(agent)
        pending = (ledger._load_json(self.recovery_path) or {}).get(name)
        if not isinstance(pending, dict):
            raise ValueError("no compaction recovery is pending for this lead")
        held_sid = str(pending.get("session_id") or "")
        if (not held_sid or not session_id or session_id != held_sid
                or (live_sid and live_sid != held_sid)):
            raise ValueError("--session must name the same provider session the compaction ran in")
        item = pending.get("work_item")
        if not isinstance(item, str) or not item:
            raise ValueError("the pending compaction record carries no work item")
        if work_item is not None and work_item != item:
            raise ValueError("--work-item does not match the pending compaction")
        before = pending.get("utilisation")
        sample = (_lead_telemetry(held_sid, self.policy) if kind == "claude"
                  else telemetry({**agent, "session_id": held_sid}, self.policy))
        if (not isinstance(before, (int, float)) or isinstance(before, bool)
                or not _fresh(sample, held_sid, _now(), after=_timestamp(pending.get("at")))
                or not sample["utilisation"] < before):
            raise ValueError("same-session compaction unproven: no fresh lower utilisation")
        identity = _recovery_identity(pending)
        with self.ledger._leases_lock():
            remaining = ledger._load_json(self.recovery_path) or {}
            current = remaining.get(name)
            if not isinstance(current, dict) or _recovery_identity(current) != identity:
                raise ValueError("the pending compaction changed during confirmation")
            guards = ledger._load_json(self.guard_path) or {}
            guard = guards.setdefault(name, {"tasks": {}})
            task_guard = guard.setdefault("tasks", {}).setdefault(item, {"count": 0})
            if guard.get("recovery_id") != identity:
                task_guard["count"] += 1
                guard["recovery_id"] = identity
                guard["last_at"] = _now().isoformat()
                ledger._atomic_write_json(self.guard_path, guards)
            remaining.pop(name, None)
            ledger._atomic_write_json(self.recovery_path, remaining)
        return {"action": "self-compacted", "agent": name, "session_id": session_id, "task_id": "lead", "work_item": item}

    def decide(self, name: str, task_id: str | None = None, related: bool = False,
               session_id: str | None = None, work_item: str | None = None) -> dict[str, Any]:
        result = self._decide(name, task_id, related, session_id, work_item)
        result.setdefault("disposition", "recovery-needed" if result["action"] != "keep" else "keep")
        result["readiness"] = "ready" if result["disposition"] == "keep" else "held"
        return result

    def _decide(self, name: str, task_id: str | None, related: bool,
                session_id: str | None, work_item: str | None) -> dict[str, Any]:
        result: dict[str, Any] = {"action": "keep", "agent": name}
        if task_id:
            result["task_id"] = task_id
        try:
            agent = self._agent(name)
            if self._is_lead(name):
                return self._decide_lead(result, agent, session_id, task_id, work_item)
            sid, sample = session_telemetry(agent, self.policy)
            result.update(session_id=sid, telemetry=sample, agent_kind=agent.get("kind"))
            result["_seat_identity"] = _seat_identity(agent)
            if agent.get("kind") == "codex":
                result["model"] = _codex_model_status(
                    sid, self.policy, getattr(sample, "rollout", None))
            if agent.get("status") not in READY:
                raise _reasoned(_DeferredContext("agent is not idle"), "agent-busy",
                                "wait for the current turn to finish, then rerun hx context decide")
            if agent.get("turn") == 0:
                raise _reasoned(_RetainContext("empty, no turn yet"), "empty-seat")
            if not _fresh(sample, sid, _now()):
                raise _reasoned(_UnknownContext("session telemetry unknown or stale"), "telemetry-stale", "run one bounded turn or repair the provider session telemetry binding, then rerun hx context decide")
            if reset_pending(name, sid, self.policy, path=self.resets_path):
                result["reset_pending"] = True
                raise _RetainContext("recent reset; awaiting the new session's first sample")
            context_policy = self.policy.get("context", {})
            boundary = _boundary_threshold(context_policy, agent.get("kind"),
                                           context_policy.get("boundary_threshold", 0.40))
            pressure = sample["utilisation"] >= context_policy.get("pressure_threshold", 0.75)
            owned_tasks = [t for t in self.ledger.list_tasks() if t.get("owner") == name]
            release_verified_compact_replacement(agent, self.ledger)
            if not owned_tasks and not task_id:
                guard = (ledger._load_json(self.guard_path) or {}).get(sid, {})
                if not isinstance(guard, dict):
                    guard = {}
                if self._stale_after_compaction(sample, guard):
                    raise _reasoned(_DeferredContext("post-compaction telemetry not fresh yet"), "post-compaction-sample-pending", "wait for the first provider measurement after compaction, then rerun hx context decide")
                with self.ledger._leases_lock():
                    leases = self.ledger._load_leases()
                    if ledger.delivery_hold(leases, name):
                        raise _reasoned(ValueError("delivery in flight"), "delivery-in-flight", "wait for the reserved delivery to finish, then rerun hx context decide")
                    if self._has_session_lease(leases.get("sessions", {}), sid, name):
                        raise _reasoned(ValueError("session is leased; recovery required for compact-unknown"), "compact-unknown-lease", "run hx context recover for the leased session before trying another compaction")
                if sample["utilisation"] < boundary:
                    raise _RetainContext("below boundary threshold")
                result.update(action="compact-needed", reason="no hx task is registered; native compaction recommended after registering the work and checkpointing", steps=[
                    "Have the lead register the current work with hx task add and assign its actual files to this owner.",
                    f"Write hx checkpoint write <task-id> with the current objective, decisions, errors, tests and next action, then run hx compact {name} --task <task-id>.",
                ])
                return result
            if not pressure and sample["utilisation"] < boundary:
                with self.ledger._leases_lock():
                    leases = self.ledger._load_leases()
                    if ledger.delivery_hold(leases, name):
                        raise _reasoned(ValueError("delivery in flight"), "delivery-in-flight", "wait for the reserved delivery to finish, then rerun hx context decide")
                    if self._has_session_lease(leases.get("sessions", {}), sid, name):
                        raise _reasoned(ValueError("session is leased; recovery required for compact-unknown"), "compact-unknown-lease", "run hx context recover for the leased session before trying another compaction")
                    guard = (ledger._load_json(self.guard_path) or {}).get(sid, {})
                    if isinstance(guard, dict) and self._stale_after_compaction(sample, guard):
                        raise _reasoned(_DeferredContext("post-compaction telemetry not fresh yet"), "post-compaction-sample-pending", "wait for the first provider measurement after compaction, then rerun hx context decide")
                raise _RetainContext("below boundary threshold")
            open_tasks = [t for t in self.ledger.list_tasks()
                          if t.get("owner") == name and t.get("status") in ledger.Ledger.OPEN_STATUSES]
            for open_task in open_tasks:
                worktree = open_task.get("worktree")
                if worktree and agent.get("cwd"):
                    worktree_key = ledger._canonical_path(Path(worktree))
                    cwd_key = ledger._canonical_path(Path(agent["cwd"]))
                    root = worktree_key.rstrip("/\\")
                    inside = cwd_key == root or cwd_key.startswith(root + "/")
                    # Seats stand in the main checkout and work in a worktree, so the folder
                    # alone cannot tell; a caller that names the task vouches for it.
                    if not inside and open_task["id"] != task_id:
                        raise _reasoned(ValueError(f"open task {open_task['id']} is not the seat's present work"),
                                        "open-task-not-present",
                                        f"close it if it is stale; if it is the present work, name it: --task {open_task['id']}")
            task = self._task(name, task_id, allow_in_progress=pressure)
            result["task_id"] = task["id"]
            mid_task = task.get("status") in ledger.Ledger.OPEN_STATUSES
            result.update(pressure=pressure, mid_task=mid_task)
            self._check_worktrees(agent, task)
            with self.ledger._leases_lock():
                leases = self.ledger._load_leases()
                guards = ledger._load_json(self.guard_path) or {}
                if ledger.delivery_hold(leases, name):
                    raise _reasoned(ValueError("delivery in flight"), "delivery-in-flight", "wait for the reserved delivery to finish, then rerun hx context decide")
                if _has_blocking_session_lease(
                    leases.get("sessions", {}),
                    sid,
                    name,
                    task,
                    project=self.ledger._ledger_identity(),
                ):
                    raise _reasoned(ValueError("session is leased; recovery required for compact-unknown"), "compact-unknown-lease", "run hx context recover for the leased session before trying another compaction")
                guard = guards.get(sid, {})
                if self._stale_after_compaction(sample, guard):
                    raise _reasoned(_DeferredContext("post-compaction telemetry not fresh yet"), "post-compaction-sample-pending", "wait for the first provider measurement after compaction, then rerun hx context decide")
                task_guard = guard.get("tasks", {}).get(task["id"], {})
                if task_guard.get("failed") or task_guard.get("count", 0) >= self.policy.get("context", {}).get("max_per_task", 2):
                    raise _reasoned(ValueError("task compaction loop guard"), "task-compaction-loop-guard", "inspect the failed compaction guard and clear it only after the cause is fixed")
                last = _timestamp(guard.get("last_at"))
                if last and (_now() - last).total_seconds() < self.policy.get("context", {}).get("min_interval_min", 20) * 60:
                    raise _reasoned(_DeferredContext("minimum compaction interval"), "compaction-cooldown", "wait for the compaction guard interval or inspect the guard record")
            if not pressure and sample["utilisation"] < boundary:
                raise _RetainContext("below boundary threshold")
            if related and not pressure:
                raise _RetainContext("next task continues the same work; retain warm context")
            if pressure:
                result.update(action="compact",
                              reason="idle under context pressure during active task" if mid_task else "idle under context pressure",
                              steps=_compact_steps(name, task["id"]))
                return result
            if sample["utilisation"] < boundary:
                raise _RetainContext("below boundary threshold")
            result.update(action="compact", reason="idle at task boundary above threshold",
                          steps=_compact_steps(name, task["id"]))
        except (ValueError, OSError, KeyError, RuntimeError, ledger.LockTimeout, subprocess.SubprocessError) as exc:
            result["reason"] = str(exc)
            result["disposition"] = getattr(exc, "disposition", "refused")
            result["reason_code"] = getattr(exc, "reason_code", "uncoded")
            if getattr(exc, "remedy", None):
                result["remedy"] = exc.remedy
        return result

    def _compaction_screen(self, name: str) -> str:
        try:
            return _herdr_read(name, lines=30)
        except Exception:
            return ""

    def _compaction_wait_budgets(self) -> tuple[float, float]:
        settings = self.policy.get("context", {})
        operation = float(settings.get(
            "compact_operation_timeout_seconds", COMPACTION_OPERATION_TIMEOUT_SECONDS))
        command = float(settings.get("compact_wait_seconds", operation))
        return max(0.0, min(command, operation)), max(0.0, operation)

    def _wait_for_compaction(self, name: str, sid: str, before: dict[str, Any],
                             started: dt.datetime, saw_working: bool = False,
                             ) -> tuple[host.Member, dict[str, Any], dict[str, Any]]:
        command_wait, operation_wait = self._compaction_wait_budgets()
        begin = time.monotonic()
        return_deadline = begin + command_wait
        operation_deadline = begin + operation_wait
        idle_deadline = begin + IDLE_PROOF_DELAY
        while True:
            current = self._agent(name)
            if _session(current) != sid:
                raise ValueError("compaction completion not verified in same session with lower fresh telemetry")
            screen = self._compaction_screen(name)
            signal = _compaction_screen_signal(current.get("kind"), screen)
            after = telemetry(current, self.policy)
            saw_working = saw_working or signal == "working"
            proof = _compaction_completion_proof(current, sid, before, after, started, screen, saw_working)
            if proof is not None:
                return current, after, proof
            now = time.monotonic()
            if now >= operation_deadline:
                raise ValueError("compaction did not finish before the operation timeout")
            if now >= return_deadline:
                if saw_working and signal in {"working", "complete"}:
                    raise _CompactionStillRunning("compaction still running")
                raise ValueError("compaction completion not verified in same session with lower fresh telemetry")
            if (current.get("status") in READY and now >= idle_deadline
                    and signal != "working"):
                raise ValueError("compaction completion not verified in same session with lower fresh telemetry")
            time.sleep(COMPACTION_POLL_SECONDS)

    def _restore_compaction(self, name: str, sid: str, token: str, path: Path,
                            text: str, before: dict[str, Any], started: dt.datetime,
                            after: dict[str, Any], proof: dict[str, Any],
                            decision: dict[str, Any]) -> dict[str, Any]:
        next_action = checkpoint._extract_section(text, "Next action")
        lead = usage.lead_name(self.policy, usage.team_prefix(self.policy))
        message = f"[team from {lead}] Context compacted. Read {path}; reply with {token} followed by the checkpoint Next action only."
        ack_deadline = time.monotonic() + 300
        current = self._agent(name)
        if _session(current) != sid or current.get("status") not in READY:
            raise ValueError("session changed or agent became busy before checkpoint recovery")
        sent = _send_checked(name, message, wait=True, until=("idle", "done"), timeout_ms=300000)
        interrupted = not sent["ended"] and sent["reason"] == "message"
        if not sent["ended"] and not interrupted:
            raise RuntimeError(sent["reason"] or "host did not confirm the acknowledgement turn ended")
        current = self._agent(name)
        reply = _herdr_read(name)
        # The host's wait also ends when any message reaches the caller (30 Dec, live). That says
        # nothing about the seat, so keep looking for its own acknowledgement until the same limit.
        while (interrupted and time.monotonic() < ack_deadline
               and _session(current) == sid and current.get("status") not in ("blocked", "error")
               and not (current.get("status") in READY
                        and _has_acknowledgement(reply, f"{token} {next_action}"))):
            time.sleep(COMPACTION_POLL_SECONDS)
            current = self._agent(name)
            reply = _herdr_read(name)
        if _session(current) != sid or current.get("status") not in READY or not _has_acknowledgement(reply, f"{token} {next_action}"):
            raise ValueError("checkpoint next action acknowledgement not verified")
        if proof.get("telemetry_pending"):
            verify_deadline = time.monotonic() + float(
                self.policy.get("context", {}).get("verification_timeout_seconds", 10))
            while True:
                current = self._agent(name)
                after = telemetry(current, self.policy)
                stamp = _timestamp(after.get("sampled_at"))
                if (_session(current) == sid and stamp is not None and stamp >= started
                        and after.get("session_id") == sid
                        and after["utilisation"] < before["utilisation"]):
                    break
                if _session(current) != sid or time.monotonic() >= verify_deadline:
                    raise ValueError("post-acknowledgement telemetry never measured the compacted window")
                time.sleep(COMPACTION_POLL_SECONDS)
        self._finish(sid, token, None, False,
                     proof_sampled_at=after.get("sampled_at"))
        return {**decision, "action": "compacted", "telemetry": after,
                "before_utilisation": before["utilisation"],
                "proof": proof["proof"],
                "fullness": "known only after the next inference turn" if proof.get("telemetry_pending")
                else "fresh same-session telemetry"}

    def _mark_compaction_waiting(self, sid: str, token: str) -> None:
        def mark(leases: dict[str, Any]) -> None:
            lease = leases.get("sessions", {}).get(sid)
            if isinstance(lease, dict) and lease.get("token") == token:
                lease["phase"] = "waiting"
                lease["saw_compacting"] = True
                lease["waiting_since"] = _now().isoformat()
        self.ledger.mutate_leases(mark)

    def _waiting_compaction(self, name: str, task_id: str | None) -> tuple[host.Member, str, dict[str, Any]] | None:
        with self.ledger._leases_lock():
            sessions = copy.deepcopy(self.ledger._load_leases().get("sessions", {}))
        if not any(isinstance(row, dict) and row.get("agent") == name
                   and row.get("state") == "compacting"
                   and row.get("phase") == "waiting"
                   for row in sessions.values()):
            return None
        agent = self._agent(name)
        live_sid = _session(agent)
        if not live_sid:
            return None
        for key, lease in sessions.items():
            if not isinstance(lease, dict) or lease.get("agent") != name:
                continue
            if lease.get("state") != "compacting" or lease.get("phase") != "waiting":
                continue
            if not lease.get("token") or str(lease.get("session_id") or key) != live_sid:
                continue
            if task_id and lease.get("task_id") != task_id:
                continue
            if not _lease_identity_matches(lease, agent):
                continue
            # Only one caller can take over a wait. A requested operation still has a caller.
            def resume(leases):
                current = leases.get("sessions", {}).get(key)
                if current != lease:
                    return False
                current["phase"] = "requested"
                return True

            if self.ledger.mutate_leases(resume):
                return agent, live_sid, lease
        return None

    def _continue_compaction(self, agent: host.Member, sid: str,
                             lease: dict[str, Any]) -> dict[str, Any]:
        name = str(agent.get("name") or "")
        task_id = str(lease.get("task_id") or "")
        token = str(lease.get("token") or "")
        validation = checkpoint.validate_checkpoint(task_id, ledger=self.ledger)
        if not validation["ok"]:
            raise ValueError("checkpoint validation failed: " + "; ".join(validation["errors"]))
        path = Path(validation["checkpoint"])
        text = path.read_text(encoding="utf-8")
        before = {"utilisation": lease.get("before_utilisation"),
                  "sampled_at": lease.get("before_sampled_at")}
        started = _timestamp(lease.get("requested_at"))
        if started is None or not isinstance(before["utilisation"], (int, float)):
            raise ValueError("the waiting compaction record is incomplete")
        decision = {"action": "compact", "agent": name, "task_id": task_id,
                    "session_id": sid, "resumed": True}
        _current, after, proof = self._wait_for_compaction(
            name, sid, before, started, saw_working=lease.get("saw_compacting") is True)
        return self._restore_compaction(
            name, sid, token, path, text, before, started, after, proof, decision)

    def _finish(self, sid: str, token: str, state: str | None, failed: bool,
                proof_sampled_at: str | None = None) -> None:
        def finish(leases: dict[str, Any]) -> None:
            lease = leases.get("sessions", {}).get(sid)
            if not lease or lease.get("token") != token:
                raise RuntimeError("session lease lost; manual reconciliation required")
            guards = ledger._load_json(self.guard_path) or {}
            guards[sid]["tasks"][lease["task_id"]]["failed"] = failed
            if not state and not failed:
                guards[sid]["last_compacted_sample"] = (
                    proof_sampled_at or lease.get("before_sampled_at"))
            ledger._atomic_write_json(self.guard_path, guards)
            if state:
                lease["state"] = state
                lease["phase"] = "unknown" if state == "compact-unknown" else lease.get("phase")
            else:
                del leases["sessions"][sid]

        self.ledger.mutate_leases(finish)

    def _release_unsent(self, sid: str, token: str, before: dict[str, Any]) -> None:
        """Nothing was typed, so the attempt neither failed nor starts the cooldown."""
        def release(leases: dict[str, Any]) -> None:
            lease = leases.get("sessions", {}).get(sid)
            if not lease or lease.get("token") != token:
                raise RuntimeError("session lease lost; manual reconciliation required")
            guards = ledger._load_json(self.guard_path) or {}
            guard = guards[sid]
            guard["last_at"] = before["last_at"]
            guard["tasks"][lease["task_id"]]["count"] = before["count"]
            ledger._atomic_write_json(self.guard_path, guards)
            del leases["sessions"][sid]

        self.ledger.mutate_leases(release)

    def _send_compaction(self, member: host.Member, saved: tuple[Path, str] | None) -> bool:
        if saved:
            try:
                unchanged = saved[0].read_text(encoding="utf-8") == saved[1]
            except (OSError, UnicodeError):
                unchanged = False
            if not unchanged:
                raise host.SendNotAttempted("checkpoint changed before dispatch")
        return _send_slash(member, "/compact")

    def compact(self, name: str, task_id: str | None = None, related: bool = False) -> dict[str, Any]:
        waiting = self._waiting_compaction(name, task_id)
        if waiting is not None:
            agent, waiting_sid, waiting_lease = waiting
            try:
                return self._continue_compaction(agent, waiting_sid, waiting_lease)
            except _CompactionStillRunning as exc:
                self._mark_compaction_waiting(waiting_sid, str(waiting_lease.get("token") or ""))
                return {"action": "compact-running", "agent": name, "task_id": waiting_lease.get("task_id"),
                        "session_id": waiting_sid, "reason": str(exc), "resumed": True}
            except Exception as exc:
                self._finish(waiting_sid, waiting_lease["token"], "compact-unknown", True)
                return {"action": "compact-unknown", "agent": name, "task_id": waiting_lease.get("task_id"),
                        "session_id": waiting_sid, "reason": str(exc), "resumed": True}
        decision = self.decide(name, task_id, related)
        if decision["action"] != "compact":
            return decision
        sid, task_id = decision["session_id"], decision["task_id"]
        owner = _hold_owner(name, self.policy)
        lease_identity = decision.get("_seat_identity")
        if not isinstance(lease_identity, dict):
            lease_identity = _seat_identity(self._agent(name))
        token = str(uuid.uuid4())
        started = _now()

        def reserve(ledger_data: dict[str, Any], leases: dict[str, Any]) -> dict[str, Any]:
            sessions = leases.setdefault("sessions", {})
            verdict = ledger.key_stream_reason(leases, name, sid)
            if verdict is not None:
                return {"action": "keep", "reason": verdict[1]}
            task = ledger_data["tasks"].get(task_id)
            if task is None or task.get("owner") != name:
                return {"action": "keep", "reason": "task changed before reservation"}
            if _has_blocking_session_lease(
                sessions,
                sid,
                name,
                task,
                project=self.ledger._ledger_identity(),
            ):
                return {"action": "keep", "reason": "session already leased"}
            if decision.get("mid_task"):
                if not decision.get("pressure") or task.get("status") not in ledger.Ledger.OPEN_STATUSES:
                    return {"action": "keep", "reason": "pressure task changed before reservation"}
            elif task.get("status") not in {"done", "failed"}:
                return {"action": "keep", "reason": "task changed before reservation"}
            if any(t.get("owner") == name and t.get("id") != task_id
                   and t.get("status") not in {"done", "failed"}
                   for t in ledger_data["tasks"].values()):
                return {"action": "keep", "reason": "agent acquired unfinished work"}
            guards = ledger._load_json(self.guard_path) or {}
            guard = guards.setdefault(sid, {"tasks": {}})
            task_guard = guard.setdefault("tasks", {}).setdefault(task_id, {"count": 0})
            last = _timestamp(guard.get("last_at"))
            if (task_guard.get("failed") or task_guard["count"] >= self.policy.get("context", {}).get("max_per_task", 2)
                    or (last and (started - last).total_seconds() < self.policy.get("context", {}).get("min_interval_min", 20) * 60)):
                return {"action": "keep", "reason": "compaction guard changed before reservation"}
            sessions[sid] = {"agent": name, "task_id": task_id, "token": token,
                             "owner": owner, "state": "compacting", "phase": "reserved",
                             "source": "guarded", "reserved_at": started.isoformat(),
                             "requested_at": started.isoformat(),
                             **lease_identity}
            prior = {"last_at": guard.get("last_at"), "count": task_guard["count"]}
            guard["last_at"] = started.isoformat()
            task_guard["count"] += 1
            ledger._atomic_write_json(self.guard_path, guards)
            return {"action": "reserved", "task": task, "guard_before": prior}

        try:
            reservation = self.ledger.mutate_leases_with_repo(reserve)
        except ledger.LockTimeout as exc:
            return {**decision, "action": "keep", "reason": str(exc)}
        if reservation["action"] != "reserved":
            return reservation
        task = reservation["task"]
        submitted = False
        try:
            validation = checkpoint.validate_checkpoint(task_id, ledger=self.ledger)
            if not validation["ok"]:
                raise ValueError("checkpoint validation failed: " + "; ".join(validation["errors"]))
            path = Path(validation["checkpoint"])
            text = path.read_text(encoding="utf-8")
            for section in ("Decisions", "Exact errors", "Next action"):
                if not checkpoint._extract_section(text, section):
                    raise ValueError(f"agent-authored checkpoint section empty: {section}")
            current = self._agent(name)
            if _session(current) != sid or current.get("status") not in READY:
                raise ValueError("session changed or agent became busy before send")
            self._check_worktrees(current, task)
            current_task = self.ledger.get_task(task_id)
            if current_task["rev"] != task["rev"]:
                raise ValueError("task changed during checkpoint validation")
            before = telemetry(current, self.policy)
            if not _fresh(before, sid, _now()):
                raise ValueError("pre-request telemetry unknown or stale")
            started = _now()

            def mark_requested(leases: dict[str, Any]) -> None:
                lease = leases.get("sessions", {}).get(sid)
                if not lease or lease.get("token") != token:
                    raise ValueError("session lease lost before send")
                lease["phase"] = "requested"
                lease["requested_at"] = started.isoformat()
                lease["before_utilisation"] = before["utilisation"]
                lease["before_sampled_at"] = before["sampled_at"]

            self.ledger.mutate_leases(mark_requested)
            current = self._agent(name)
            if _session(current) != sid or current.get("status") not in READY:
                raise ValueError("session changed or agent became busy immediately before send")
            submitted = True
            # Slash commands run only as typed keys; `hc send` wraps them so the
            sent_turn = current.get("turn")
            if not self._send_compaction(current, (path, text)):
                # A pane that went working inside the composer check proves the
                current = self._agent(name)
                turn = current.get("turn")
                turn_started = _session(current) == sid and (
                    current.get("status") not in READY
                    or (isinstance(sent_turn, int) and not isinstance(sent_turn, bool)
                        and isinstance(turn, int) and not isinstance(turn, bool)
                        and turn > sent_turn))
                if not turn_started:
                    raise RuntimeError("host did not accept the compaction keys")
            _current, after, proof = self._wait_for_compaction(name, sid, before, started)
            return self._restore_compaction(
                name, sid, token, path, text, before, started, after, proof, decision)
        except _CompactionStillRunning as exc:
            self._mark_compaction_waiting(sid, token)
            return {**decision, "action": "compact-running", "reason": str(exc), "owner": owner}
        except host.SendNotAttempted as exc:
            self._release_unsent(sid, token, reservation["guard_before"])
            return {**decision, "action": "keep", "reason": str(exc)}
        except BaseException as exc:
            if submitted:
                self._finish(sid, token, "compact-unknown", True)
            else:
                self._release_unsent(sid, token, reservation["guard_before"])
            if isinstance(exc, Exception):
                return {**decision, "action": "compact-unknown" if submitted else "keep",
                        "reason": str(exc), "owner": owner}
            raise

    def _finish_quick(self, sid: str, token: str, state: str | None, *,
                      watch_guard: bool = False, compacted: bool = False,
                      proof_sampled_at: str | None = None) -> None:
        def finish(leases: dict[str, Any]) -> None:
            lease = leases.get("sessions", {}).get(sid)
            if not lease or lease.get("token") != token:
                raise RuntimeError("session lease lost; manual reconciliation required")
            if compacted:
                guards = ledger._load_json(self.guard_path) or {}
                guard = guards.setdefault(sid, {"tasks": {}})
                guard["last_compacted_sample"] = (
                    proof_sampled_at or lease.get("before_sampled_at"))
                if watch_guard:
                    task_guard = guard.setdefault("tasks", {}).setdefault("watch", {"count": 0})
                    task_guard["failed"] = False
                ledger._atomic_write_json(self.guard_path, guards)
            elif watch_guard and state:
                guards = ledger._load_json(self.guard_path) or {}
                guard = guards.setdefault(sid, {"tasks": {}})
                task_guard = guard.setdefault("tasks", {}).setdefault("watch", {"count": 0})
                task_guard["failed"] = True
                ledger._atomic_write_json(self.guard_path, guards)
            if state:
                lease["state"] = state
                lease["phase"] = "unknown"
            else:
                del leases["sessions"][sid]

        self.ledger.mutate_leases(finish)

    def compact_quick(self, name: str, *, checkpoint_path: Path | None = None,
                      source: str = "quick", watch_guard: bool = False,
                      expected_session: str | None = None) -> dict[str, Any]:
        result: dict[str, Any] = {"action": "keep", "agent": name, "source": source}
        try:
            agent = self._agent(name)
            if agent.get("status") not in READY:
                raise ValueError("agent is not idle")
            sid, sample = session_telemetry(agent, self.policy)
            if expected_session and sid != expected_session:
                raise ValueError("watch checkpoint session changed")
            if source == "peer-watch" and agent.get("kind") == "claude":
                sample = _lead_telemetry(sid, self.policy)
            result.update(session_id=sid, telemetry=sample, agent_kind=agent.get("kind"))
            if not sid or not _fresh(sample, sid, _now()):
                raise ValueError("session telemetry unknown or stale")
            if watch_guard or source == "peer-watch":
                settings = self.policy.get("context", {})
                if sample["utilisation"] < _boundary_threshold(
                        settings, agent.get("kind"), settings.get("pressure_threshold", .75)):
                    raise _RetainContext("below current watch threshold")
            if watch_guard:
                with self.ledger._leases_lock():
                    guards = ledger._load_json(self.guard_path) or {}
                    guard = guards.get(sid, {})
                    if not isinstance(guard, dict):
                        guard = {}
                    task_guard = (guard.get("tasks") or {}).get("watch", {})
                    if (task_guard.get("failed") or task_guard.get("count", 0)
                            >= self.policy.get("context", {}).get("max_per_task", 2)):
                        raise ValueError("watch compaction loop guard")
                    last = _timestamp(guard.get("last_at"))
                    if last and (_now() - last).total_seconds() < self.policy.get("context", {}).get("min_interval_min", 20) * 60:
                        raise _reasoned(_DeferredContext("minimum compaction interval"), "compaction-cooldown", "wait for the compaction guard interval or inspect the guard record")
        except (ValueError, OSError, KeyError, RuntimeError, subprocess.SubprocessError) as exc:
            result["reason"] = str(exc)
            return result
        saved = None
        if checkpoint_path is not None:
            text = self._validate_watch_checkpoint(checkpoint_path)
            if expected_session and f"session_id: {sid}" not in text.splitlines():
                return {**result, "reason": "watcher checkpoint belongs to a different session"}
            saved = checkpoint_path, text

        token = str(uuid.uuid4())
        release_verified_compact_replacement(agent, self.ledger)
        reserved_at = _now()
        owner = _hold_owner(name, self.policy)

        def reserve(leases: dict[str, Any]) -> dict[str, Any]:
            sessions = leases.setdefault("sessions", {})
            verdict = ledger.key_stream_reason(leases, name, sid)
            if verdict is not None:
                return {"action": "keep", "reason": verdict[1]}
            sessions[sid] = {
                "agent": name, "task_id": None, "token": token,
                "owner": owner, "state": "compacting", "phase": "reserved", "source": source,
                "reserved_at": reserved_at.isoformat(),
                "requested_at": reserved_at.isoformat(),
                "before_utilisation": sample["utilisation"],
                "before_sampled_at": sample["sampled_at"],
                **_seat_identity(agent),
            }
            return {"action": "reserved"}

        def reserve_with_repo(ledger_data: dict[str, Any],
                              leases: dict[str, Any]) -> dict[str, Any]:
            if any(t.get("owner") == name for t in ledger_data.get("tasks", {}).values()):
                return {"action": "keep",
                        "reason": "an hx task appeared before the watcher compaction"}
            guards = ledger._load_json(self.guard_path) or {}
            guard = guards.get(sid, {})
            if not isinstance(guard, dict):
                guard = {}
            task_guard = (guard.get("tasks") or {}).get("watch", {})
            if (task_guard.get("failed") or task_guard.get("count", 0)
                    >= self.policy.get("context", {}).get("max_per_task", 2)):
                return {"action": "keep", "reason": "watch compaction loop guard"}
            last = _timestamp(guard.get("last_at"))
            if last and (_now() - last).total_seconds() < self.policy.get("context", {}).get("min_interval_min", 20) * 60:
                return {"action": "keep", "reason": "minimum compaction interval"}
            if self._stale_after_compaction(sample, guard):
                return {"action": "keep", "reason": "post-compaction telemetry not fresh yet"}
            reserved = reserve(leases)
            if reserved.get("action") != "reserved":
                return reserved
            task_guard = guard.setdefault("tasks", {}).setdefault("watch", {"count": 0})
            task_guard["count"] += 1
            guard["last_at"] = reserved_at.isoformat()
            guards[sid] = guard
            ledger._atomic_write_json(self.guard_path, guards)
            return reserved

        try:
            reservation = (self.ledger.mutate_leases_with_repo(reserve_with_repo)
                           if watch_guard else self.ledger.mutate_leases(reserve))
        except ledger.LockTimeout as exc:
            return {**result, "reason": str(exc)}
        if reservation["action"] != "reserved":
            return {**result, **reservation}
        submitted = False
        requested = _now()
        try:
            current = self._agent(name)
            if _session(current) != sid or current.get("status") not in READY:
                raise ValueError("session changed or agent became busy before send")

            def mark_requested(leases: dict[str, Any]) -> None:
                lease = leases.get("sessions", {}).get(sid)
                if not lease or lease.get("token") != token:
                    raise ValueError("session lease lost before send")
                lease["phase"] = "requested"
                lease["requested_at"] = requested.isoformat()

            self.ledger.mutate_leases(mark_requested)
            current = self._agent(name)
            if _session(current) != sid or current.get("status") not in READY:
                raise ValueError("session changed or agent became busy immediately before send")
            submitted = True
            sent_turn = current.get("turn")
            started = self._send_compaction(current, saved)
            settings = self.policy.get("context", {})
            wait = float(settings.get("compact_wait_seconds", 300))
            deadline = time.monotonic() + wait
            idle_deadline = time.monotonic() + IDLE_PROOF_DELAY
            # A native slash command can leave the host turn unchanged. Once
            # the immediate receipt or ordinary wait fails, only re-read under
            # this reservation. Never type again or reopen an old unknown lease.
            grace = (float(settings.get("watch_recheck_seconds", min(wait, 60)))
                     if source in ("watch", "peer-watch") else 0)
            # The first live lower reading was available around a minute
            # later. Sample at 5, 20 and 60 seconds, capped by the budget.
            delays = (min(end, grace) - start for start, end in ((0, 5), (5, 20), (20, 60))
                      if grace > start)
            delayed = False
            while True:
                current = self._agent(name)
                if _session(current) != sid:
                    raise ValueError("session changed during quick compaction")
                turn = current.get("turn")
                started = (started or current.get("status") not in READY
                           or (type(sent_turn) is int and type(turn) is int and turn > sent_turn))
                if not started and not grace:
                    raise RuntimeError("host did not accept the compaction keys")
                after = (_lead_telemetry(sid, self.policy)
                         if source == "peer-watch" and agent.get("kind") == "claude"
                         else telemetry(current, self.policy))
                observed_while_working = False
                if (_fresh(after, sid, _now(), after=requested)
                        and after["utilisation"] < sample["utilisation"]):
                    marker = getattr(after, "compacted_at", None)
                    observed = (source == "watch" and agent.get("kind") == "codex" and marker is not None
                                and requested < marker <= _timestamp(after["sampled_at"]))
                    if current.get("status") in READY and (started or observed):
                        if delayed:
                            result["proof"] = "delayed"
                        break
                    observed_while_working = observed and current.get("status") == "working"
                # A ready host without a fresh measurement must not consume
                # five minutes plus the watch rechecks before becoming unknown.
                if (started and not delayed and not observed_while_working and time.monotonic() < deadline
                        and (current.get("status") not in READY or time.monotonic() < idle_deadline)):
                    time.sleep(POLL_INTERVAL_SECONDS)
                    continue
                delay = next(delays, None)
                if delay is None:
                    if observed_while_working:
                        # The provider proves the drop, but delivery must remain
                        # held until idle is independently verified.
                        result["observed_after"] = after["utilisation"]
                        result["before_utilisation"] = sample["utilisation"]
                    raise RuntimeError("compaction completion not verified in same session with lower fresh telemetry")
                time.sleep(delay)
                delayed = True
            self._finish_quick(sid, token, None, watch_guard=watch_guard, compacted=True,
                               proof_sampled_at=after.get("sampled_at"))
            return {**result, "action": "compacted", "telemetry": after,
                    "before_utilisation": sample["utilisation"]}
        except host.SendNotAttempted as exc:
            self._finish_quick(sid, token, None, watch_guard=watch_guard)
            return {**result, "action": "keep", "reason": str(exc)}
        except BaseException as exc:
            try:
                self._finish_quick(sid, token, "compact-unknown" if submitted else None,
                                   watch_guard=watch_guard)
            except Exception:
                if isinstance(exc, Exception):
                    raise
            if isinstance(exc, Exception):
                return {**result, "action": "compact-unknown" if submitted else "keep",
                        "reason": str(exc), "owner": owner}
            raise

    def _write_watch_checkpoint(self, name: str, sid: str,
                                sample: dict[str, Any]) -> Path:
        directory = self.ledger.repo_root / ".hx" / "watch-checkpoints"
        path = directory / f"{name}.md"
        value = sample.get("utilisation")
        percent = (f"{float(value):.0%}"
                   if isinstance(value, (int, float)) and not isinstance(value, bool)
                   else "unknown")
        text = "\n".join([
            f"# Watcher checkpoint: {name}",
            f"session_id: {sid}",
            f"utilisation: {value}",
            f"sampled_at: {sample.get('sampled_at')}",
            "task: none registered",
            "",
            "## Objective",
            f"Recover the idle worker {name} without inventing an hx task; keep its provider session and resume pending messages.",
            "",
            "## Owner",
            name,
            "",
            "## Status",
            "watcher-recovery",
            "",
            "## Files changed",
            "No files changed; this is a watcher-owned checkpoint, not a task checkpoint.",
            "",
            "## Decisions",
            "Run the provider compact command in the same session because the decision is compact-needed and no hx task is registered.",
            "",
            "## Exact errors",
            "None.",
            "",
            "## Tests",
            f"Wait for fresh same-session telemetry below {percent} before declaring success.",
            "",
            "## Next action",
            "Resume the worker and deliver its pending messages.",
            "",
            "## References",
            "Watcher-owned checkpoint; no ledger task was created.",
            "",
        ])
        directory.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
        return path

    def _validate_watch_checkpoint(self, path: Path) -> str:
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as exc:
            raise ValueError(f"watcher checkpoint unreadable: {exc}") from exc
        for section in checkpoint.SECTIONS:
            if checkpoint._extract_section(text, section) is None:
                raise ValueError(f"watcher checkpoint missing section: {section}")
        for section in checkpoint.AGENT_SECTIONS:
            if not checkpoint._extract_section(text, section):
                raise ValueError(f"watcher checkpoint section empty: {section}")
        return text

    def compact_watch(self, name: str) -> dict[str, Any]:
        if self._is_lead(name):
            return {"action": "keep", "agent": name,
                    "reason": "watcher never compacts the lead"}
        return self._watch_decision(name, self.decide(name))

    def _watch_decision(self, name: str, decision: dict[str, Any]) -> dict[str, Any]:
        if decision.get("action") == "compact":
            return self.compact(name)
        if decision.get("action") != "compact-needed":
            return decision
        sample = decision.get("telemetry") or {}
        value = sample.get("utilisation")
        settings = self.policy.get("context", {})
        threshold = _boundary_threshold(settings, decision.get("agent_kind"),
                                        settings.get("pressure_threshold", .75))
        if (not isinstance(value, (int, float)) or isinstance(value, bool)
                or value < threshold):
            return {**decision, "action": "keep",
                    "reason": "below the pressure threshold; no task boundary"}
        sid = str(decision.get("session_id") or "")
        if not sid:
            return {**decision, "action": "keep",
                    "reason": "watcher checkpoint needs a session id"}
        path = self._write_watch_checkpoint(name, sid, sample)
        result = self.compact_quick(name, checkpoint_path=path, source="watch",
                                    watch_guard=True, expected_session=sid)
        return {**decision, **result, "watch_checkpoint": str(path)}

    def recover(self, name: str, session_id: str | None = None, token: str | None = None) -> dict[str, Any]:
        try:
            agent = self._agent(name)
        except host.IdentityError:
            return {"action": "keep", "reason": "current seat identity is not positively verified"}
        live_sid = _session(agent)
        replacement_releases = release_verified_compact_replacement(
            agent, self.ledger, session_id=session_id, token=token)
        if replacement_releases:
            key, lease = replacement_releases[0]
            return {"action": "recovered", "session_id": live_sid,
                    "operation_session": str(lease.get("session_id") or key),
                    "reason": "obsolete session operation released for a verified replacement"}
        if release_idle_hold(agent, self.ledger, session_id=session_id, token=token):
            return {"action": "recovered", "session_id": live_sid,
                    "reason": "idle empty seat verified; operation outcome remains unknown"}
        sample = telemetry(agent, self.policy)
        now = _now()
        if clear_verified_reset_hold(agent, self.ledger, self.policy):
            return {"action": "recovered", "session_id": live_sid,
                    "reason": "reset reservation released"}
        # Stale telemetry can belong to a live idle session. With no live
        held_samples: dict[str, dict[str, Any]] = {}
        if not live_sid:
            peek = self.ledger._load_leases().get("sessions", {})
            for peek_key, entry in peek.items():
                if (isinstance(entry, dict) and entry.get("agent") == name
                        and (entry.get("state") == "reset-unknown"
                             or ("token" in entry
                                 and entry.get("state") in ledger.COMPACTION_STATES))):
                    held = str(entry.get("session_id") or peek_key)
                    if held and held not in held_samples:
                        held_samples[held] = telemetry(
                            {**agent, "session_id": held}, self.policy)

        def recover(leases: dict[str, Any]) -> dict[str, Any]:
            sessions = leases.get("sessions", {})
            candidates = [
                (key, entry) for key, entry in sessions.items()
                if isinstance(entry, dict) and entry.get("agent") == name
                and "token" in entry and entry.get("state") in ledger.COMPACTION_STATES
            ]
            if session_id:
                candidates = [
                    (key, entry) for key, entry in candidates
                    if key == session_id or str(entry.get("session_id") or key) == session_id
                ]
            if token:
                candidates = [
                    (key, entry) for key, entry in candidates
                    if str(entry.get("token") or "") == token
                ]
            candidates.sort(
                key=lambda item: 0 if str(item[1].get("session_id") or item[0]) == live_sid else 1)
            for key, lease in candidates:
                held_sid = str(lease.get("session_id") or key)
                if _different_window(lease, agent) or (live_sid and held_sid and held_sid != live_sid):
                    return {"action": "keep",
                            "reason": "obsolete session replacement is not positively verified"}
                if not live_sid:
                    return {"action": "keep",
                            "reason": "live session unknown and the held session may still be active"}
                if agent.get("kind") == "devin" and lease.get("state") == "compact-unknown":
                    return {"action": "keep", "reason": _seat_blocker(sessions, key, agent, lease.get("task_id"))
                            or "recovery requires an idle empty Devin pane"}
                if lease.get("state") == "compact-unknown" or lease.get("phase") in (None, "requested"):
                    requested = _timestamp(lease.get("requested_at") or lease.get("reserved_at"))
                    if (not requested or agent.get("status") not in READY
                            or not _fresh(sample, held_sid or live_sid, now, after=requested)):
                        return {"action": "keep", "reason": "recovery requires same-session idle and post-request telemetry"}
                    before = lease.get("before_utilisation")
                    if (isinstance(before, (int, float)) and not isinstance(before, bool)
                            and sample.get("utilisation") >= before):
                        return {"action": "keep", "reason": "no lower telemetry after the request"}
                    del sessions[key]
                    return {"action": "recovered", "session_id": held_sid or live_sid,
                            "reason": "reservation released; task remains in no-retry guard"}
                if lease.get("phase") == "reserved":
                    reserved = _timestamp(lease.get("reserved_at") or lease.get("requested_at"))
                    if (not reserved or agent.get("status") not in READY
                            or not _fresh(sample, held_sid or live_sid, now, after=reserved)):
                        return {"action": "keep", "reason": "reserved operation requires fresh same-session idle proof"}
                    del sessions[key]
                    return {"action": "recovered", "session_id": held_sid or live_sid,
                            "reason": "reservation released before keys"}
            reset_hold = sessions.get(f"reset:{name}")
            if isinstance(reset_hold, dict) and reset_hold.get("state") == "reset-unknown":
                if _different_window(reset_hold, agent):
                    return {"action": "keep", "reason": "previous window is not verified finished"}
                held_sid = reset_hold.get("session_id")
                if agent.get("kind") == "devin" and live_sid == held_sid:
                    return {"action": "keep", "reason": _seat_blocker(sessions, f"reset:{name}", agent)
                            or "recovery requires an idle empty Devin pane"}
                held_sample = held_samples.get(str(held_sid or ""))
                requested = _timestamp(reset_hold.get("requested_at"))
                idle_proof = agent.get("status") in READY and (
                    (bool(live_sid) and requested is not None
                     and _fresh(sample, live_sid, now, after=requested))
                    or (not live_sid and held_sample is not None
                        and held_sample.get("utilisation") is None
                        and held_sample.get("sampled_at") is None))
                if (live_sid and live_sid != held_sid) or idle_proof:
                    del sessions[f"reset:{name}"]
                    return {"action": "recovered", "session_id": live_sid,
                            "reason": "reset reservation released"}
                return {"action": "keep", "reason": "reset outcome still unverified"}
            return {"action": "keep", "reason": "no matching unknown outcome"}

        try:
            return self.ledger.mutate_leases(recover)
        except ledger.LockTimeout as exc:
            return {"action": "keep", "reason": str(exc)}
