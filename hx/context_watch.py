"""One pass of the stall watcher. Only the verified peer watches the lead."""
from __future__ import annotations

import hashlib
import re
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


class _Boundary(context.Controller):
    """Bind the whole transaction to one observed terminal generation and turn."""

    def __init__(self, detected, owner, member, led, policy):
        super().__init__(led, policy)
        self.hc = detected
        self.owner = dict(owner)
        self.lead = usage.lead_name(policy, owner["team"] + "-")
        self.target = _identity(member)
        self.address = member["address"]
        self.initial = dict(member)
        self.turn = member["turn"]
        self.sid = context._session(member)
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
        if _identity(self.hc.own() or {}) != _identity(self.owner):
            raise ValueError("watch owner changed")
        screen = self.hc.read_address(member["address"], lines=24)
        if not _empty(screen, member["kind"]):
            raise ValueError("cannot prove an empty composer")
        current = self._agent(member["name"])
        if self.handoff:
            if self._fingerprint() != self.handoff or self._pending_recovery() != self.pending:
                raise ValueError("lead handoff changed")
        return current

    def _send_compaction(self, member, saved):
        # Recheck after checkpoint validation and lease reservation. A failed
        # preflight has not typed anything and must not leave an unknown hold.
        try:
            current = self._check(member)
        except Exception as exc:
            raise host.SendNotAttempted("watch boundary no longer proven") from exc
        self.sent = True
        return super()._send_compaction(current, saved)

    def _pending_recovery(self):
        return (ledger._load_json(self.recovery_path) or {}).get(self.lead)

    def _fingerprint(self):
        path = self.ledger.repo_root / ".hx" / "checkpoints" / "lead.md"
        return hashlib.sha256(path.read_bytes()).digest()

    def run(self, member, log):
        name = member["name"]
        peer = self._is_lead(name)
        if not self.sid:
            return
        if peer:
            self.handoff = self._fingerprint()
        decision = self.decide(name)
        if decision["action"] not in ("compact", "compact-needed"):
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
        except ValueError:
            return
        if peer:
            result = self.compact_quick(name, source="peer-watch", expected_session=self.sid)
        else:
            result = self._watch_decision(name, decision)
        action = result["action"]
        if action not in ("compacted", "compact-unknown"):
            return
        event = dict(type=action, seat=name, turn=self.turn,
                     before=result.get("before_utilisation", decision["telemetry"]["utilisation"]))
        if action == "compacted":
            event["after"] = result["telemetry"]["utilisation"]
        log(event)
        if peer and action == "compacted":
            self.self_compacted(name, self.sid, decision["work_item"])


def watch_pass(ready: dict[str, int], log: Callable[[dict], None], *, peer_lead=False,
               detected=None, led=None, policy=None) -> None:
    """Consider only idle addresses and turns seen by this pass of the stall watch."""
    if not ready:
        return
    hc = detected or host.detect()
    if not hc or not hasattr(hc, "read_address"):
        return
    owner = hc.own()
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
            _Boundary(hc, owner, member, led, policy).run(member, log)
        except Exception as exc:
            # One unreadable seat cannot disable the heartbeat or the rest of the team.
            log(dict(type="context-error", seat=name, error=type(exc).__name__))
