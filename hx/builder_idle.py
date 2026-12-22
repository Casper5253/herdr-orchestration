"""Evidence-only builder idle assessment, observation adaptation and defect tracking.

Q-2511 pure draft. This module is pure: no file, host, provider, credential, network
or Jotarium access anywhere. Every input is injected; every output is data. Nothing
here sends notifications or persists state — durable delivery and escalation belong
to the combined live gate through the Q-2506 incident machinery.

Correction notes against the first pure candidate:
- defect resolution is cause-specific: a builder resuming unrelated work never
  resolves a defect whose cause is independent of that work;
- uncertain delivery evidence is never proof of failure: only positive failure
  evidence (a provable pre-transport refusal, a verified admission/attach block, or
  a positively unsent stuck message) establishes accessibility; uncertain-only
  evidence is honest unknown;
- occurrence keys are durable-shape and separate from the instantaneous observation:
  they anchor on episode evidence (idle start proof or caller episode) and stay
  stable while the same episode continues, including sustained unknown episodes
  whose continuity is justified by fresh evidence of the member's presence;
- identity is team-qualified everywhere: rows, keys and defects are team:role bound;
- working time is never recomputed here: callers pass the per-seat row produced by
  ``busy_minutes.aggregate`` plus the matching coverage row from
  ``busy_minutes.load_evidence``; unknown or incomplete coverage yields unknown
  (None) minutes, never zero.
"""
from __future__ import annotations

import datetime as dt
from typing import Any, TypedDict

IDLE_THRESHOLD_SECONDS = 10 * 60
DEFAULT_EVIDENCE_MAX_AGE_SECONDS = 2 * 60
IDLE_CAUSES = frozenset({"accessibility", "routing", "no-work", "unknown"})
BUILDER_KINDS = frozenset({"opencode", "devin"})
POSITIVE_REFUSAL_PREFIX = "refused"


class ReceiptInput(TypedDict, total=False):
    """One pre-redacted delivery receipt for the adapter.

    ``state`` is the durable outbox state (``delivered``/``pending``/``uncertain``/
    ``failed``/...). ``at`` is the aware ISO timestamp of that state transition.
    ``reason`` is outcome metadata (never message text); a reason starting with
    ``refused`` is positive pre-transport failure evidence. ``target`` must bind
    the receipt to the exact team-qualified member name. ``session_id`` is the
    destination session binding present in live outbox records: a receipt whose
    session does not match the member's current session is evidence about a
    replaced generation and never proves anything about the current one.
    ``id`` is the unique message id from live outbox records and is mandatory:
    evidence without message identity cannot be superseded or per-message
    resolved and is dropped. ``supersedes`` mirrors the live field. The contract
    is SNAPSHOT semantics — one current state per message — but the adapter
    defends against history-shaped input by resolving each id to its newest
    transition before any reasoning. ``evidence_pointer`` is a content-free path
    reference. Raw message text or rules content never appears.
    """

    state: str
    at: Any
    reason: str | None
    target: str | None
    session_id: str | None
    id: str | None
    supersedes: str | None
    evidence_pointer: str | None


class MemberInput(TypedDict, total=False):
    """Host member evidence: team/role/name/address/session_id/turn/status/pid/created_ms."""

    team: str
    role: str
    name: str
    kind: str
    status: str
    session_id: str | None
    address: str
    turn: Any
    created_ms: Any
    pid: Any


def _instant(value: Any) -> dt.datetime | None:
    if isinstance(value, dt.datetime):
        parsed = value
    elif isinstance(value, str) and value.strip():
        try:
            parsed = dt.datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(dt.timezone.utc)


def _seconds_between(start: dt.datetime, end: dt.datetime) -> float:
    return max(0.0, (end - start).total_seconds())


def _policy_seats(policy: dict[str, Any] | None) -> dict[str, Any]:
    seats = (policy or {}).get("team_v1")
    return seats if isinstance(seats, dict) else {}


def builder_roles(policy: dict[str, Any] | None) -> tuple[str, ...]:
    """Configured builder seat roles from policy, never a fixed hidden list.

    The retired flying ``opencode`` role is excluded even if present; pod OpenCode
    builders, cloud Devins and local Devin builders are all kind-covered.
    """
    seats = _policy_seats(policy)
    roles = []
    for role, spec in seats.items():
        if not isinstance(spec, dict):
            continue
        kind = str(spec.get("kind") or "")
        if kind in BUILDER_KINDS and role != "opencode":
            roles.append(str(role))
    return tuple(sorted(roles))


def classify_idle(observation: dict[str, Any]) -> tuple[str, str]:
    """Classify only from explicit positive evidence; never guess from status alone.

    Uncertain delivery evidence is explicitly not failure proof: a positive failure
    (refusal, verified admission/attach block, positively unsent stuck message)
    establishes accessibility, while uncertain-only evidence is honest unknown.
    """
    if observation.get("refusal") or observation.get("stuck"):
        return "accessibility", "message positively refused or positively unsent"
    if observation.get("admission_blocked") or observation.get("attach_blocked"):
        return "accessibility", "verified admission or attach block"
    if observation.get("uncertain"):
        return "unknown", "delivery evidence uncertain; not proof of failure"
    if observation.get("reachable") is not True:
        return "unknown", "reachability evidence missing or stale"
    queued = observation.get("queued_eligible")
    if type(queued) is not bool:
        return "unknown", "eligible queued-work evidence missing"
    if queued:
        if observation.get("assigned") is False or observation.get("unassigned") is True:
            return "routing", "reachable and eligible queued work is unassigned"
        if observation.get("assigned") is True:
            # Assigned-but-idle is not no-work: the builder has work and is not
            # doing it. Evidence here cannot say whether that is stuck intake,
            # a missed wake or legitimate between-turns pause — honest unknown.
            return "unknown", "assigned eligible work present but builder idle; cause not provable"
        return "unknown", "assignment evidence missing"
    return "no-work", "reachable with no eligible queued work"


def _split_minutes(split_row: Any) -> float | None:
    """Minutes from a busy_minutes.aggregate seat row, or None when not numeric."""
    if not isinstance(split_row, dict):
        return None
    minutes = split_row.get("minutes")
    if isinstance(minutes, bool) or not isinstance(minutes, (int, float)) or minutes < 0:
        return None
    return round(float(minutes), 3)


COVERAGE_COMPLETE = "complete"


def _coverage_unknown(coverage_row: Any) -> str | None:
    """Reason string unless coverage is positively complete, else None.

    Allowlisted, never denylisted: only the exact ``complete`` state publishes
    minutes. Missing, unknown, incomplete, malformed or invented states all yield
    unknown time — a bad state must never publish zero or fabricated minutes.
    """
    if not isinstance(coverage_row, dict):
        return "coverage evidence missing"
    state = str(coverage_row.get("state") or "")
    if state == COVERAGE_COMPLETE:
        return None
    reason = str(coverage_row.get("reason") or "")
    return reason or f"coverage not complete ({state or 'missing state'})"


def occurrence_key(team: str, role: str, cause: str, anchor: str | None) -> str | None:
    """Durable-shape occurrence key, separate from the instantaneous observation.

    The key identifies the idle *episode*, not the cause: it binds identity and
    the episode anchor (idle-start proof or caller episode evidence) only, so one
    sustained episode keeps one key — and one director notice — even when the
    classification transitions unknown -> routing -> accessibility. Cause-specific
    defects key separately. Returns None when no anchor evidence exists; the
    tracker may then pin first-seen evidence as the anchor for a sustained
    episode. ``cause`` is accepted for interface stability and must be valid.
    """
    if not anchor or not cause or cause not in IDLE_CAUSES | {"working", "unknown"}:
        return None
    return f"{team}:{role}:{anchor}"


def assess_builder(team: str, role: str, observation: Any, now: dt.datetime, *,
                   threshold_seconds: int = IDLE_THRESHOLD_SECONDS,
                   evidence_max_age_seconds: int = DEFAULT_EVIDENCE_MAX_AGE_SECONDS) -> dict[str, Any]:
    """Assess one builder at an instant, returning a minimal board-safe row.

    ``working_minutes`` is None whenever coverage evidence is missing, unknown or
    incomplete — unknown time is never reported as zero. Rows carry no message
    text, no rules content and no credentials.
    """
    current = _instant(now)
    if current is None:
        raise ValueError("assessment time must be timezone-aware")
    base: dict[str, Any] = {
        "team": team, "role": role, "name": f"{team}-{role}",
        "working_minutes": None, "idle_seconds": 0.0, "idle_since": None,
        "cause": "unknown", "cause_detail": "observation missing", "verified": False,
        "positive": False, "evidence_at": None, "evidence_pointer": None,
        "director_notice": False, "defect_key": None, "occurrence_key": None,
    }
    if not isinstance(observation, dict):
        return base
    base["evidence_pointer"] = observation.get("evidence_pointer")
    idle_since = _instant(observation.get("idle_since"))
    if idle_since is not None and idle_since <= current:
        base["idle_since"] = idle_since.isoformat()
        base["idle_seconds"] = round(_seconds_between(idle_since, current), 3)
    coverage_reason = _coverage_unknown(observation.get("coverage"))
    if coverage_reason is None:
        base["working_minutes"] = _split_minutes(observation.get("split_row"))
    else:
        base["coverage_unknown"] = coverage_reason
    evidence_at = _instant(observation.get("evidence_at"))
    stale_reason = None
    if evidence_at is None or _seconds_between(evidence_at, current) > evidence_max_age_seconds:
        stale_reason = "evidence missing, malformed, or stale"
    elif evidence_at > current:
        stale_reason = "evidence timestamp is in the future"
    if stale_reason is not None:
        base["cause_detail"] = stale_reason
        base["evidence_at"] = evidence_at.isoformat() if evidence_at else None
        if base["idle_seconds"] >= threshold_seconds:
            base["director_notice"] = True
        return base
    base["evidence_at"] = evidence_at.isoformat()
    status = str(observation.get("status") or "").lower()
    if status == "working" or bool(observation.get("working")):
        base["cause"] = "working"
        base["cause_detail"] = "currently working"
        base["verified"] = True
        base["positive"] = True
        return base
    if idle_since is None or idle_since > current:
        base["cause_detail"] = "idle start missing or malformed"
        return base
    cause, detail = classify_idle(observation)
    positive = cause in {"accessibility", "routing"} or (
        cause == "no-work" and observation.get("reachable") is True)
    base.update({"cause": cause, "cause_detail": detail,
                 "verified": cause != "unknown", "positive": bool(positive)})
    anchor = observation.get("episode") or base["idle_since"]
    base["occurrence_key"] = occurrence_key(team, role, cause, str(anchor) if anchor else None)
    if base["idle_seconds"] >= threshold_seconds:
        base["director_notice"] = True
        if cause in {"accessibility", "routing"} and positive:
            base["defect_key"] = f"{team}:{role}:{cause}"
    return base


def _cause_recovered(cause: str, row: dict[str, Any], observation: Any) -> bool:
    """Cause-specific recovery: only evidence clearing this defect's own cause counts."""
    if not isinstance(observation, dict):
        return False
    current_cause = row.get("cause")
    verified_now = bool(row.get("verified")) and row.get("positive")
    if cause == "accessibility":
        # Recovery is positive fresh proof of reachability: a verified working
        # turn (transport is evidently live) or a clean reachable classification,
        # either way without any failure or uncertainty flags still present.
        return (current_cause in {"no-work", "routing", "working"} and verified_now
                and not observation.get("refusal") and not observation.get("stuck")
                and not observation.get("uncertain")
                and not observation.get("admission_blocked") and not observation.get("attach_blocked"))
    if cause == "routing":
        # Recovery is queue-state evidence, never a bare status change: the
        # eligible work is assigned or no longer queued. Working on something
        # unrelated proves nothing about the queue, so it does not resolve.
        if not verified_now:
            return False
        return bool(observation.get("assigned") is True or observation.get("queued_eligible") is False)
    return False


class BuilderIdleTracker:
    """Stateful-in-memory dedupe for director notices and repeated verified causes.

    This is the pure-draft shape only: process memory, no durable sends. The
    combined live gate replaces notice delivery with Q-2506 durable incidents;
    the occurrence keys produced here are stable-shape so episodes map one-to-one
    onto incident keys. Defect recurrence counts only positive-evidence episodes.
    """

    def __init__(self, team: str, policy: dict[str, Any] | None = None, *,
                 threshold_seconds: int = IDLE_THRESHOLD_SECONDS,
                 evidence_max_age_seconds: int = DEFAULT_EVIDENCE_MAX_AGE_SECONDS,
                 existing_defects: dict[str, dict[str, Any]] | None = None):
        self.team = str(team)
        self.policy = policy or {}
        self.threshold_seconds = threshold_seconds
        self.evidence_max_age_seconds = evidence_max_age_seconds
        self.notice_sent: set[str] = set()
        self.defects: dict[str, dict[str, Any]] = {
            str(key): dict(value) for key, value in (existing_defects or {}).items()
        }
        self.pinned_anchors: dict[str, str] = {}
        self.history: list[dict[str, Any]] = []

    def _stable_key(self, team: str, role: str, cause: str,
                    row: dict[str, Any], episode: str | None, now: dt.datetime) -> str | None:
        key = occurrence_key(team, role, cause, episode)
        if key is not None:
            return key
        # No caller anchor: sustained episodes keep the first pinned anchor while
        # continuity is justified by evidence (fresh rows still flowing). The pin
        # is evidence-derived only — never wall-clock — so a restart replaying the
        # same evidence reproduces the same key. Without evidence anchoring there
        # is no restart-stable key and none is minted.
        pin_id = f"{team}:{role}"
        if row["cause_detail"] in ("evidence missing, malformed, or stale",):
            return None
        if not row.get("evidence_at"):
            return None
        if pin_id not in self.pinned_anchors:
            self.pinned_anchors[pin_id] = row["evidence_at"]
        return occurrence_key(team, role, cause, self.pinned_anchors[pin_id])

    def observe(self, now: dt.datetime, observations: dict[str, dict[str, Any]]) -> dict[str, Any]:
        current = _instant(now)
        if current is None:
            raise ValueError("observation time must be timezone-aware")
        rows: dict[str, Any] = {}
        open_pins = set()
        for role in builder_roles(self.policy):
            observation = observations.get(role) if isinstance(observations, dict) else None
            row = assess_builder(self.team, role, observation, current,
                                 threshold_seconds=self.threshold_seconds,
                                 evidence_max_age_seconds=self.evidence_max_age_seconds)
            episode = None
            if isinstance(observation, dict):
                episode = str(observation.get("episode") or row["idle_since"] or "") or None
            stable = self._stable_key(self.team, role, row["cause"], row, episode, current)
            if stable is not None:
                row["occurrence_key"] = stable
                open_pins.add(stable)
            if row["director_notice"] and stable and stable not in self.notice_sent:
                self.notice_sent.add(stable)
                row["notify_director"] = True
            else:
                row["notify_director"] = False
            defect_key = row["defect_key"]
            if row["director_notice"] and defect_key and row["positive"]:
                defect = self.defects.setdefault(defect_key, {
                    "key": defect_key, "team": self.team, "role": role, "cause": row["cause"],
                    "first_seen": current.isoformat(), "last_seen": current.isoformat(),
                    "recurrences": 0, "last_episode": None, "status": "open", "linked_item": None,
                })
                if defect.get("status") == "resolved":
                    defect.update({
                        "status": "open", "first_seen": current.isoformat(),
                        "last_episode": None, "resolved_at": None,
                    })
                if defect.get("last_episode") != stable:
                    defect["last_episode"] = stable
                    defect["recurrences"] = int(defect.get("recurrences") or 0) + 1
                defect["last_seen"] = current.isoformat()
                row["defect"] = dict(defect)
            for defect in self.defects.values():
                if (defect.get("role") == role and defect.get("team") == self.team
                        and defect.get("status") == "open"
                        and _cause_recovered(str(defect.get("cause") or ""), row, observation)):
                    defect["status"] = "resolved"
                    defect["resolved_at"] = current.isoformat()
            rows[role] = row
        # Anchors pinned for episodes that no longer appear are released, so a
        # genuinely new episode never inherits a stale one.
        for pin_id in list(self.pinned_anchors):
            team_role_cause = pin_id
            if not any((key or "").startswith(team_role_cause + ":") for key in open_pins):
                del self.pinned_anchors[pin_id]
        snapshot = {
            "at": current.isoformat(), "team": self.team,
            "threshold_seconds": self.threshold_seconds,
            "builders": rows, "defects": [dict(value) for value in self.defects.values()],
        }
        self.history.append(snapshot)
        return snapshot


def build_observation(team: str, role: str, *, now: dt.datetime,
                      member: MemberInput | None = None,
                      receipts: list[ReceiptInput] | None = None,
                      queue: dict[str, Any] | None = None,
                      coverage: dict[str, Any] | None = None,
                      split_row: dict[str, Any] | None = None,
                      idle_since: Any = None,
                      episode: str | None = None,
                      freshness_seconds: int = 15 * 60) -> dict[str, Any]:
    """Pure adapter from verified evidence to one assess_builder observation.

    Only timestamped, team/role-bound evidence establishes anything:

    - ``member`` must match team, role and the exact team-qualified name; a
      mismatched or unbound member yields absence-of-evidence. A member-reported
      ``working`` status is emitted only when the member carries a session
      identity — working without session proof is honest unknown, never positive.
    - each receipt must bind the exact member ``name`` AND the member's current
      ``session_id`` and carry an aware parseable ``at`` timestamp; unbound,
      foreign-generation, untimed or future receipts are ignored, not interpreted.
    - ``reachable`` is set True only on positive fresh proof: a delivered receipt
      within freshness, or a verified working member. It is omitted entirely
      without proof — absence never implies either direction.
    - ``refusal`` requires positive failure that is CURRENT: a ``failed`` receipt
      whose reason begins with ``refused``, younger than the freshness window,
      and not superseded by any newer delivery to the same member. A stale or
      superseded refusal is history, not accessibility evidence.
    - ``stuck`` is a positively unsent ``pending`` receipt older than freshness:
      a still-pending record is itself current unresolved proof and is not
      superseded by later deliveries — the message remains provably unsent.
    - ``uncertain`` is recorded from unresolved ``uncertain`` receipts but never
      upgrades to failure.
    - ``idle_since`` is never derived here: callers pass watcher transition
      evidence explicitly; unrelated events are never reused.
    - ``queue`` facts require their own bound freshness: an aware ``at``
      timestamp within the freshness window (and matching ``team`` when the
      caller supplies one); absent or stale queue evidence yields no queue
      facts — honest unknown.
    - ``coverage`` must bind the exact seat (``seat`` == role); foreign coverage
      is dropped. Only the allowlisted ``complete`` state publishes minutes —
      enforced again in assessment.
    - No file, host, provider, credential, network or Jotarium access; no reading
      or interpretation of message text or rules content.
    """
    current = _instant(now)
    if current is None:
        raise ValueError("observation time must be timezone-aware")
    name = f"{team}-{role}"
    out: dict[str, Any] = {"status": "unknown"}
    bound_member = False
    member_session = None
    if isinstance(member, dict):
        if (member.get("team") == team and member.get("role") == role
                and member.get("name") == name):
            bound_member = True
            member_session = str(member.get("session_id") or "") or None
            status = str(member.get("status") or "").lower()
            if status == "working" and not member_session:
                # Working without session identity is unproven: never emit it as
                # a verified-working status downstream.
                out["status"] = "unknown"
            elif status:
                out["status"] = status
    if idle_since is not None:
        parsed_idle = _instant(idle_since)
        if parsed_idle is not None and parsed_idle <= current:
            # Anchor generation binding: an idle start preceding the member's
            # current session creation belongs to a replaced generation.
            created_ms = (member or {}).get("created_ms") if bound_member else None
            foreign_anchor = False
            if isinstance(created_ms, (int, float)) and not isinstance(created_ms, bool):
                created_at = dt.datetime.fromtimestamp(created_ms / 1000, tz=dt.timezone.utc)
                if parsed_idle < created_at:
                    foreign_anchor = True
            if not foreign_anchor:
                out["idle_since"] = parsed_idle.isoformat()
    if episode:
        out["episode"] = str(episode)
    newest: dt.datetime | None = None

    def touch(stamp: dt.datetime | None) -> None:
        nonlocal newest
        if stamp is not None and (newest is None or stamp > newest):
            newest = stamp

    def fresh(stamp: dt.datetime) -> bool:
        return _seconds_between(stamp, current) <= freshness_seconds

    delivered: list[dt.datetime] = []
    failures: list[dt.datetime] = []
    stuck = False
    uncertain = False
    pointer = None
    resolved: dict[str, dict[str, Any]] = {}
    if isinstance(receipts, list):
        for receipt in receipts:
            if not isinstance(receipt, dict):
                continue
            if str(receipt.get("target") or "") != name:
                continue
            receipt_id = str(receipt.get("id") or "")
            if not receipt_id:
                # No unique message identity: cannot supersede or resolve.
                continue
            receipt_session = str(receipt.get("session_id") or "") or None
            if member_session is None or receipt_session != member_session:
                # Unbindable or evidence about a replaced/foreign generation.
                continue
            stamp = _instant(receipt.get("at"))
            if stamp is None or stamp > current:
                continue
            # Per-id resolution: snapshot contract defended against history —
            # only the newest transition of each message is evidence of its
            # current state, so a pending/uncertain never survives its own
            # later delivered transition.
            existing = resolved.get(receipt_id)
            if existing is not None and existing["stamp"] >= stamp:
                continue
            resolved[receipt_id] = {"stamp": stamp, "receipt": receipt}
    for entry in resolved.values():
        stamp = entry["stamp"]
        receipt = entry["receipt"]
        touch(stamp)
        if pointer is None and receipt.get("evidence_pointer"):
            pointer = str(receipt.get("evidence_pointer"))
        state = str(receipt.get("state") or "")
        if state == "delivered":
            delivered.append(stamp)
        elif state == "failed":
            reason = str(receipt.get("reason") or "")
            if reason.startswith(POSITIVE_REFUSAL_PREFIX):
                failures.append(stamp)
        elif state == "pending" and not fresh(stamp):
            # Still-pending (newest transition of its message) and older than
            # freshness: current unresolved proof of a positively unsent message.
            stuck = True
        elif state == "uncertain" and fresh(stamp):
            uncertain = True
    # Supersession is same-message only: per-id resolution already means a
    # failure present here IS the newest transition of its own message, so it
    # is current unless stale. Deliveries of unrelated messages never cancel it.
    current_failures = [stamp for stamp in failures if fresh(stamp)]
    if current_failures:
        out["refusal"] = True
    if stuck:
        out["stuck"] = True
    if uncertain and not (current_failures or stuck):
        out["uncertain"] = True
    newest_delivered = max(delivered) if delivered else None
    delivered_fresh = newest_delivered is not None and fresh(newest_delivered)
    working_verified = (bound_member and out.get("status") == "working"
                        and member_session is not None)
    if delivered_fresh or working_verified:
        out["reachable"] = True
    if isinstance(queue, dict):
        queue_at = _instant(queue.get("at"))
        queue_team = queue.get("team")
        queue_bound = (queue_at is not None and queue_at <= current and fresh(queue_at)
                       and queue_team == team)
        if queue_bound:
            open_eligible = queue.get("open_eligible")
            assigned = queue.get("assigned_to_builder")
            if type(open_eligible) is int and open_eligible >= 0:
                out["queued_eligible"] = open_eligible > 0
            if type(assigned) is int and assigned >= 0:
                out["assigned"] = assigned > 0
                if type(open_eligible) is int and open_eligible > 0 and assigned == 0:
                    out["unassigned"] = True
    coverage_out = None
    if isinstance(coverage, dict) and coverage.get("seat") == role:
        coverage_out = {"state": coverage.get("state"), "reason": coverage.get("reason"),
                        "as_of": coverage.get("as_of")}
        out["coverage"] = coverage_out
    # Split rows are published only with caller-proven provenance: the seat key
    # of the aggregate output must be annotated on the row and match, and the
    # aggregation window (``as_of``) must be present and consistent with the
    # coverage annotation when both carry one. Anything less is unknown minutes.
    if isinstance(split_row, dict) and split_row.get("seat") == role:
        split_asof = split_row.get("as_of")
        coverage_asof = (coverage_out or {}).get("as_of")
        window_consistent = bool(split_asof) and (not coverage_asof or coverage_asof == split_asof)
        if window_consistent:
            out["split_row"] = {"minutes": split_row.get("minutes")}
    if pointer:
        out["evidence_pointer"] = pointer
    if bound_member:
        # The member read itself is evidence gathered at observation time; it is
        # what makes an adapter-produced observation current rather than stale.
        touch(current)
    if newest is not None:
        out["evidence_at"] = newest.isoformat()
    return out
