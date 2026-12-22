"""One pass of the stall watcher. Only the verified peer watches the lead."""
from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import Callable

from hx import context, host, ledger, usage


def _empty(screen: host.ReadText, kind: str) -> bool:
    if screen.complete is not True or host._composer_working(screen, kind):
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


def _identity(member: host.Member) -> tuple:
    return tuple(member.get(k) for k in ("name", "team", "role", "kind", "address", "created_ms"))


# Controller refusals can contain Git stderr, provider output or checkpoint text.
# Only fixed reason codes belong in the regular watch log.
_HOLD_REASONS = {
    "pane repository contains uncheckpointed edits": "pane-uncheckpointed",
    "agent has dirty files owned by an open task": "open-task-edits",
    "worktree contains edits outside": "worktree-ownership",
    "cannot verify worktree": "worktree-unverified",
    "cannot verify agent repository": "pane-unverified",
    "checkpoint validation failed": "checkpoint-invalid",
    "agent-authored checkpoint": "checkpoint-invalid",
    "watch compaction loop guard": "loop-guard",
    "task compaction loop guard": "loop-guard",
    "minimum compaction interval": "minimum-interval",
    "session is leased": "session-leased",
    "delivery in flight": "delivery-in-flight",
    "session telemetry unknown or stale": "telemetry-unavailable",
    "post-compaction telemetry": "telemetry-pending",
    "recent reset": "reset-pending",
    "cannot prove an empty composer": "composer-unverified",
    "agent has an unfinished task": "unfinished-task",
    "watch boundary": "boundary-changed",
    "watch target": "target-changed",
}
_last_opencode_hold = None

# Only a missing completion sample can be resolved by a later sample. In
# particular, a failed checkpoint acknowledgement still needs the operator.
_LATE_PROOF = {
    "compaction completion not verified in same session with lower fresh telemetry": "completion-unverified",
    "compaction turn did not end before timeout": "turn-timeout",
}


class _Boundary(context.Controller):
    """Bind the whole transaction to one observed terminal generation and turn."""

    def __init__(self, detected, owner, member, led, policy, get_owner):
        super().__init__(led, policy)
        self.hc = detected
        self.owner = dict(owner)
        self.get_owner = get_owner
        self.lead = usage.lead_name(policy, owner["team"] + "-")
        self.target = _identity(member)
        self.address = member["address"]
        self.initial = dict(member)
        self.turn = member["turn"]
        self.sid = context._session(member)
        self.pid = member.get("pid")
        self.watch_request = None
        self.sent = False
        self.handoff = None
        self.pending = None

    def _agent(self, name):
        # The roster already supplied the initial observation. All confirmations
        # and post-command samples resolve the target again through the host.
        current, self.initial = self.initial, None
        if current is None and isinstance(self.hc, host.HcHost):
            # One bound address, not a rescan of every pane between an empty
            # composer read and the first key. Keep the host's session checks.
            raw = self.hc._detail(self.address)
            if raw.get("state") != "live":
                raise ValueError("watch terminal is no longer live")
            current = host.hc_member(raw)
        elif current is None:
            current = self.hc.info(name)
        if (_identity(current) != self.target or context._session(current) != self.sid
                or name != current["name"]):
            raise ValueError("watch target changed")
        if not self.sent and (current["status"] not in context.READY or current["turn"] != self.turn):
            raise ValueError("watch boundary changed")
        return current

    def _is_lead(self, name):
        return name == self.lead

    def _check(self, member):
        screen = self.hc.read_address(member["address"], lines=24)
        if not _empty(screen, member["kind"]):
            raise ValueError("cannot prove an empty composer")
        # Both reads can take time. Resolve the target last, in case the peer
        # check overlapped a new turn on the target.
        if _identity(self.get_owner() or {}) != _identity(self.owner):
            raise ValueError("watch owner changed")
        current = self._agent(member["name"])
        if self.handoff:
            if self._fingerprint() != self.handoff or self._pending_recovery() != self.pending:
                raise ValueError("lead handoff changed")
        return current

    def _send_compaction(self, member, saved):
        # Recheck after checkpoint validation and lease reservation. A failed
        # preflight has not typed anything and must not leave an unknown hold.
        try:
            request = (self.ledger.get_session(self.sid) if member["kind"] == "opencode"
                       and not self._is_lead(member["name"]) else None)
            current = self._check(member)
        except Exception as exc:
            raise host.SendNotAttempted("watch boundary no longer proven") from exc
        self.sent = True
        accepted = super()._send_compaction(current, saved)
        if (accepted is True and request and request.get("phase") == "requested"
                and request.get("state") == "compacting" and self._same_opencode_process(current)):
            self.watch_request = dict(request, phase="unknown", state="compact-unknown")
        return accepted

    def _same_opencode_process(self, member):
        return (member.get("session_reason") == "v2 binding" and context._session(member) == self.sid
                and type(self.pid) is int and self.pid > 0 and member.get("pid") == self.pid)

    def _watch_receipt(self, operation):
        # Pin the whole request (including the token and baseline) across passes.
        # The controller keys leases by session and shares "guarded" with manual runs.
        data = [self.sid, self.pid, _identity(self.owner), operation]
        return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()

    def _mark_unknown(self):
        def mark(leases):
            operation = leases["sessions"].get(self.sid)
            if operation == self.watch_request:
                operation["watch_receipt"] = self._watch_receipt(operation)

        self.ledger.mutate_leases(mark)

    def _release_late(self, member, sample, log):
        """Release one proven hold. Generic recovery can also clear unrelated resets."""
        held = self.ledger.get_session(self.sid)
        if not isinstance(held, dict) or not self._same_opencode_process(member):
            return False
        operation = dict(held)
        receipt = operation.pop("watch_receipt", None)
        token = operation.get("token")
        name = member["name"]
        task = operation.get("task_id")
        requested = context._timestamp(operation.get("requested_at"))
        before = operation.get("before_utilisation")
        if (not receipt or receipt != self._watch_receipt(operation)
                or operation.get("agent") != name or not isinstance(token, str) or not token.strip()
                or operation.get("state") != "compact-unknown" or operation.get("phase") != "unknown"
                or operation.get("source") != ("guarded" if task else "watch")
                or operation.get("session_id", self.sid) != self.sid
                or not context._lease_identity_matches(operation, member)
                or not requested or not context._fresh(sample, self.sid, context._now(), after=requested)
                or type(before) not in (int, float) or isinstance(sample["utilisation"], bool)
                or sample["utilisation"] >= before):
            return False
        try:
            current = self._check(member)
        except ValueError:
            return False
        if not self._same_opencode_process(current):
            return False

        # Host reads stay outside the shared lock. Compare the entire record
        # again inside it and leave the guard (including failed=True) untouched.
        def release(leases):
            sessions = leases["sessions"]
            if sessions.get(self.sid) != held or ledger.delivery_hold(leases, name):
                return False
            for key, row in sessions.items():
                if key == self.sid:
                    continue
                if (not isinstance(row, dict) or row.get("agent") == name or row.get("address") == self.address
                        or row.get("session_id") == self.sid or row.get("token") == token):
                    return False
            guard = (ledger._load_json(self.guard_path) or {}).get(self.sid, {})
            task_guard = guard.get("tasks", {}).get(task or "watch", {})
            count = task_guard.get("count")
            if (task_guard.get("failed") is not True or type(count) is not int or count < 1
                    or guard.get("last_at") != operation.get("reserved_at")
                    or not context._fresh(sample, self.sid, context._now(), after=requested)
                    or context.reset_pending(name, self.sid, self.policy, path=self.resets_path)):
                return False
            del sessions[self.sid]
            return True

        if not self.ledger.mutate_leases(release):
            return False
        log(dict(type="context-recovered", seat=name, turn=self.turn, before=before,
                 after=sample["utilisation"], reason="late-lower-telemetry", disposition="released"))
        return True

    def _pending_recovery(self):
        return (ledger._load_json(self.recovery_path) or {}).get(self.lead)

    def _fingerprint(self):
        path = self.ledger.repo_root / ".hx" / "checkpoints" / "lead.md"
        return hashlib.sha256(path.read_bytes()).digest()

    def _held(self, member, log, stage, reason, decision=None):
        global _last_opencode_hold
        if (member["kind"] != "opencode" or self._is_lead(member["name"])
                or reason.startswith("below ")):
            return
        code = next((value for prefix, value in _HOLD_REASONS.items() if reason.startswith(prefix)),
                    "session-unverified" if not self.sid else "other")
        event = dict(type="context-held", seat=member["name"], turn=self.turn, stage=stage, reason=code)
        value = ((decision or {}).get("telemetry") or {}).get("utilisation")
        if value is not None:
            event["utilisation"] = value
        # A regular watcher polls one local OpenCode pane. Retain one observation only.
        key = (self.ledger.repo_root, self.target, self.sid, event)
        if key != _last_opencode_hold:
            log(dict(event))
            _last_opencode_hold = key

    def run(self, member, log):
        name = member["name"]
        peer = self._is_lead(name)
        if not self.sid:
            self._held(member, log, "binding", "")
            return
        if peer:
            self.handoff = self._fingerprint()
        decision = self.decide(name)
        if decision["action"] not in ("compact", "compact-needed"):
            if (not peer and member["kind"] == "opencode"
                    and decision.get("reason", "").startswith("session is leased")
                    and self._release_late(member, decision["telemetry"], log)):
                return
            self._held(member, log, "decision", decision.get("reason", ""), decision)
            return
        if peer:
            if decision["action"] != "compact-needed" or decision.get("peer") != self.owner["role"]:
                return
            self.pending = self._pending_recovery()
            if (not self.pending or self.pending.get("session_id") != self.sid
                    or self.pending.get("work_item") != decision["work_item"]):
                return
            if not decision["work_item"].startswith("handoff:"):
                self._validate_watch_checkpoint(self.ledger.repo_root / ".hx" / "checkpoints" / "lead.md")
        try:
            self._check(member)
        except ValueError as exc:
            self._held(member, log, "preflight", str(exc), decision)
            return
        if peer:
            result = self.compact_quick(name, source="peer-watch", expected_session=self.sid)
        else:
            result = self._watch_decision(name, decision)
        action = result["action"]
        if action not in ("compacted", "compact-unknown"):
            self._held(member, log, "compaction", result.get("reason", ""), result)
            return
        event = dict(type=action, seat=name, turn=self.turn,
                     before=result.get("before_utilisation", decision["telemetry"]["utilisation"]))
        if action == "compacted":
            event["after"] = result["telemetry"]["utilisation"]
            if result.get("proof"):
                event["proof"] = result["proof"]
        elif "observed_after" in result:
            event.update(type="compacted", proof="provider", after=result["observed_after"],
                         hold="compact-unknown")
        elif not peer and member["kind"] == "opencode":
            reason = result.get("reason", "")
            if self.watch_request and reason in _LATE_PROOF:
                self._mark_unknown()
            code = _LATE_PROOF.get(reason, "other")
            if reason == "host did not accept the compaction keys":
                code = "command-unverified"
            event.update(reason=code, disposition="held")
        log(event)
        if peer and action == "compacted":
            self.self_compacted(name, self.sid, decision["work_item"])


def watch_pass(ready: dict[str, int], log: Callable[[dict], None], *, peer_lead=False,
               detected=None, led=None, policy=None, verify=None) -> None:
    """Consider only idle addresses and turns seen by this pass of the stall watch."""
    if not ready:
        return
    hc = detected or host.detect()
    if not hc or not hasattr(hc, "read_address"):
        return

    def get_owner():
        try:
            member = hc.own()
        except host.IdentityError:
            if verify:
                verify(None)
            raise
        if verify:
            verify(member)
        return member

    owner = get_owner()
    if not owner or not owner.get("team") or not owner.get("address"):
        return
    policy = policy if policy is not None else usage.load_policy()
    lead = policy.get("lead_role", "lead")
    role = policy.get("context", {}).get("lead_peer") if peer_lead else lead
    if not role or owner["role"] != role:
        return
    led = led or ledger.default_ledger()
    if not (led.repo_root / ".hx").is_dir():
        return
    prefix = owner["team"] + "-"
    for name, member in hc.team(prefix).items():
        address = member["address"]
        if (member["team"] != owner["team"] or name != prefix + member["role"]
                or not host.TEAM_AGENT.fullmatch(name) or not address
                or address == owner["address"] or address not in ready
                or (member["role"] == lead) != peer_lead or member["kind"] == "service"
                or member["status"] not in context.READY or member.get("created_ms") is None
                or type(ready[address]) is not int or member["turn"] != ready[address]):
            continue
        try:
            _Boundary(hc, owner, member, led, policy, get_owner).run(member, log)
        except Exception as exc:
            # One unreadable seat cannot disable the heartbeat or the rest of the team.
            log(dict(type="context-error", seat=name, error=type(exc).__name__))


def run_peer(ready, log, *, lock_path, runtime_current, interval, heartbeat_min,
             restart=None) -> int:
    """Keep the original foreground process and kernel lock across activations."""
    with ledger._recovery_guard(lock_path) as acquired:
        if not acquired:
            reason = "peer-already-running"
        else:
            state = {"owner": None, "deadline": None}
            session = _peer_session
            while True:
                reason = session(ready, log, runtime_current, interval, heartbeat_min, state)
                if reason is None:
                    return 0
                if reason != "runtime-changed" or restart is None:
                    break
                # The previous pass, including any leased operation, has
                # unwound. Only now may the launcher import a new runtime.
                session = restart()
                if not callable(session):
                    break
        log(dict(type="context-inactive", mode="peer", reason=reason))
        return 1


class _PeerInactive(ValueError):
    """A failed peer check, distinct from a host ancestry failure."""


def _peer_session(ready, log, runtime_current, interval, heartbeat_min, state):
    """Run one runtime generation. Only owner identity and deadline survive."""
    hc = host.detect()
    if not hc or not hasattr(hc, "read_address"):
        return "owner-unverified"
    policy = usage.load_policy()
    role = policy.get("context", {}).get("lead_peer")
    led = ledger.default_ledger()
    if not (led.repo_root / ".hx").is_dir():
        return "missing-project"
    failure = None

    def verify(owner):
        nonlocal failure
        pinned = state["owner"]
        if not owner:
            failure = "owner-unverified"
        elif (not role or owner.get("role") != role or not owner.get("team")
              or not owner.get("address") or owner.get("created_ms") is None
              or owner.get("name") != owner["team"] + "-" + role
              or (pinned and pinned != _identity(owner))):
            failure = "owner-changed" if pinned else "owner-unverified"
        elif not failure and not runtime_current():
            failure = "runtime-changed"
        if failure:
            raise _PeerInactive(failure)
        state["owner"] = _identity(owner)

    try:
        verify(hc.own())
        if state["deadline"] is None:
            time.sleep(5)  # let a short-lived launcher exit before any dispatch
            verify(hc.own())
            state["deadline"] = time.monotonic() + heartbeat_min * 60
            log(dict(type="context-active", mode="peer", role=role))
        else:
            log(dict(type="context-restarted", mode="peer", role=role))
        while True:
            watch_pass(ready(), log, peer_lead=True, detected=hc, led=led,
                       policy=policy, verify=verify)
            # Even an empty pass or a refused preflight must recheck the owner.
            verify(hc.own())
            if time.monotonic() >= state["deadline"]:
                log(dict(type="heartbeat", mode="peer"))
                return None
            time.sleep(interval)
    except _PeerInactive:
        return failure
    except host.IdentityError:
        return "owner-unverified"
