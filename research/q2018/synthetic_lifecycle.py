"""Fake-host Q-2018 supervisor lifecycle implementation.

This module is deliberately scratch-only: no production imports, live host calls,
transport, keys, provider input, or global process state. State is durable JSON
under one caller-supplied scratch directory and every externally visible action
is serialized by one team-scoped OS file exclusion.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
from pathlib import Path
import sys
import time
from typing import Any, Callable

if os.name == "nt":
    import msvcrt
else:
    import fcntl

RAM_FLOOR_BYTES = 1_288_490_189
DEFAULT_WORK_TTL_MS = 86_400_000
MAX_RESULT_RECHECKS = 2
POSITIVE_NO_SEND = {
    "blocked", "finished", "unavailable", "status_mismatch", "not_found",
    "machine_unknown", "invalid_params", "config", "stalled", "agent_blocked",
    "agent_prompt_stalled", "compaction active", "delivery in flight",
}
TERMINAL_NOTICE_STATES = {"delivered", "accepted", "uncertain"}
RETRYABLE_NOTICE_STATES = {"ready", "pending-pre-send", "not-sent"}
OWNER_ROUTES = {
    "cloud1": "sol1", "cloud2": "sol2",
    "sol1": "astra", "sol2": "astra",
    "astra": "lead", "astra-deep": "lead",
}


def canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def atomic_write_json(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def read_json(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("supervisor state is not an object")
    return data


def generation_of(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "team": row.get("team"), "role": row.get("role"), "address": row.get("address"),
        "created_ms": row.get("created_ms"), "provider_session": row.get("provider_session"),
    }


def same_generation(left: dict[str, Any], right: dict[str, Any]) -> bool:
    return generation_of(left) == generation_of(right)


def dispatch_identity(dispatch: dict[str, Any] | None) -> tuple[Any, Any]:
    dispatch = dispatch or {}
    return dispatch.get("task_id"), dispatch.get("outbox_id")


def notice_id(source: dict[str, Any]) -> str:
    logical = {key: source.get(key) for key in (
        "team", "role", "address", "created_ms", "provider_session", "task_id",
        "dispatch_outbox_id", "turn", "normalized_state", "notice_kind", "stable_cause_id",
    )}
    return hashlib.sha256(canonical(logical).encode("utf-8")).hexdigest()


def ram_allows(free_bytes: int, budgets_reservations: int = 0, *higher_gates: int) -> bool:
    required = max([RAM_FLOOR_BYTES, *higher_gates])
    return free_bytes - budgets_reservations >= required


class TeamExclusion:
    """OS-backed non-TTL exclusion; closing or process death releases it."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.fd: int | None = None

    def acquire(self) -> bool:
        if self.fd is not None:
            return True
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            if os.name == "nt":
                os.write(fd, b"\0")
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (BlockingIOError, OSError):
            os.close(fd)
            return False
        self.fd = fd
        return True

    def release(self) -> None:
        if self.fd is None:
            return
        fd, self.fd = self.fd, None
        try:
            if os.name == "nt":
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)

    def __enter__(self):
        if not self.acquire():
            raise BlockingIOError("team supervisor exclusion is held")
        return self

    def __exit__(self, *_exc):
        self.release()


class FakeTransport:
    def __init__(self):
        self.calls: list[dict[str, Any]] = []
        self.results: list[tuple[str, str | None, str | None]] = []
        self.raise_after_send = False

    def send(self, notice: dict[str, Any]) -> tuple[str, str | None, str | None]:
        self.calls.append(copy.deepcopy(notice))
        if self.raise_after_send:
            raise RuntimeError("synthetic post-send crash")
        if self.results:
            return self.results.pop(0)
        return "delivered", None, "fake-outbox-" + notice["id"][:12]


class Supervisor:
    def __init__(self, root: Path, team: str = "dev", *, alive: Callable[[int], bool] | None = None):
        self.root = Path(root)
        self.team = team
        self.state_path = self.root / "supervisor-state.json"
        self.lock = TeamExclusion(self.root / f"{team}-supervisor.lock")
        self.alive = alive or self._pid_alive
        self.pid = os.getpid()
        self.fencing_token: int | None = None

    @staticmethod
    def _pid_alive(pid: int) -> bool:
        if pid <= 0:
            return False
        if os.name == "nt":
            # Windows os.kill(pid, 0) terminates the process. Without a verified
            # Windows liveness reader, absence of proof must block takeover.
            return True
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        except OSError:
            return False
        return True

    def _empty(self) -> dict[str, Any]:
        return {
            "v": 1, "team": self.team, "fencing_token": 0,
            "authority": {"state": "absent"}, "stream": {"state": "absent"},
            "seats": {}, "notices": {}, "parks": {}, "escalations": [], "alerts": [],
        }

    def _load(self) -> dict[str, Any]:
        try:
            state = read_json(self.state_path)
        except FileNotFoundError:
            return self._empty()
        if state.get("team") != self.team:
            raise ValueError("supervisor state belongs to another team")
        return state

    def _save(self, state: dict[str, Any]) -> None:
        atomic_write_json(self.state_path, state)

    def transact(self, fn: Callable[[dict[str, Any]], Any]) -> Any:
        with self.lock:
            state = self._load()
            if not self._valid_authority(state):
                return None
            result = fn(state)
            self._save(state)
            return result

    def claim_authority(self, pid: int | None = None, now_ms: int = 0) -> bool:
        pid = self.pid if pid is None else pid
        try:
            with self.lock:
                state = self._load()
                authority = state.get("authority") or {}
                old_pid = authority.get("pid")
                if authority.get("state") == "active" and old_pid != pid and self.alive(int(old_pid or -1)):
                    alert = {"type": "authority-blocked", "holder_pid": old_pid, "at_ms": now_ms}
                    if alert not in state["alerts"]:
                        state["alerts"].append(alert)
                    self._save(state)
                    return False
                orphaned = False
                for notice in state["notices"].values():
                    if notice.get("state") == "claimed":
                        notice["state"] = "uncertain"
                        notice["recovery_suppressed"] = True
                        notice.setdefault("attempts", []).append({
                            "at_ms": now_ms, "result": "uncertain",
                            "reason": "orphaned claim reconciled after holder loss",
                        })
                        orphaned = True
                if state["stream"].get("epoch") is not None:
                    state["stream"].update(state="degraded", degraded_reason="authority-change",
                                           degraded_at_ms=now_ms)
                state["fencing_token"] = int(state.get("fencing_token") or 0) + 1
                state["authority"] = {
                    "state": "active", "pid": pid, "fencing_token": state["fencing_token"],
                    "heartbeat_ms": now_ms,
                }
                if orphaned:
                    state.setdefault("alerts", []).append({
                        "type": "orphaned-claims-uncertain", "at_ms": now_ms,
                        "fencing_token": state["fencing_token"],
                    })
                self._save(state)
                self.fencing_token = int(state["fencing_token"])
                return True
        except (OSError, ValueError, json.JSONDecodeError):
            return False

    def close(self, now_ms: int = 0) -> None:
        def close_state(state):
            state["authority"]["state"] = "closed"
            state["authority"]["closed_ms"] = now_ms
        self.transact(close_state)

    def _valid_authority(self, state: dict[str, Any]) -> bool:
        authority = state.get("authority") or {}
        return (authority.get("state") == "active"
                and authority.get("fencing_token") == state.get("fencing_token")
                and self.fencing_token == state.get("fencing_token"))

    def connect_snapshot(self, epoch: str, snapshot_seq: int, roster: list[dict[str, Any]], now_ms: int) -> None:
        """Install a fresh stream epoch/snapshot. Idle is a baseline, never completion."""
        def install(state):
            if not epoch or epoch == state["stream"].get("epoch"):
                return
            seats = state["seats"]
            present = {row.get("role") for row in roster if row.get("team") == self.team}
            for role in list(seats):
                if role not in present:
                    seats[role]["observed_state"] = "missing"
                    seats[role]["work_evidence"]["working_turn"] = None
            for row in roster:
                role = row.get("role")
                if row.get("team") != self.team or not role:
                    continue
                key = str(role)
                gen = generation_of(row)
                old = seats.get(key)
                if (old is None or old.get("generation") != gen
                        or dispatch_identity(old.get("dispatch")) != dispatch_identity(row.get("dispatch"))):
                    seats[key] = {
                        "generation": gen, "provider_kind": row.get("provider_kind") or row.get("kind"),
                        "turn": row.get("turn"), "observed_state": row.get("state") or row.get("status"),
                        "dispatch": row.get("dispatch"), "result": {"state": "none", "read_only_rechecks": 0},
                        "work_evidence": {
                            "baseline_epoch": epoch, "baseline_seq": snapshot_seq,
                            "working_turn": row.get("turn") if row.get("state") == "working" else None,
                        },
                    }
                else:
                    old["turn"] = row.get("turn")
                    old["observed_state"] = row.get("state") or row.get("status")
                    old["work_evidence"]["baseline_epoch"] = epoch
                    old["work_evidence"]["baseline_seq"] = snapshot_seq
                    old["work_evidence"]["working_turn"] = (
                        row.get("turn") if (row.get("state") or row.get("status")) == "working" else None
                    )
            state["stream"] = {
                "state": "ready", "epoch": epoch, "snapshot_seq": snapshot_seq,
                "last_processed_seq": snapshot_seq, "last_heartbeat_ms": now_ms,
                "last_event_fingerprint": None, "seen_event_fingerprints": {},
            }
        self.transact(install)

    def degrade(self, reason: str, now_ms: int = 0) -> None:
        def mark(state):
            state["stream"].update({"state": "degraded", "degraded_reason": reason,
                                    "degraded_at_ms": now_ms})
        self.transact(mark)

    def check_heartbeat(self, now_ms: int) -> bool:
        state = self.snapshot()
        if not self._valid_authority(state):
            return False
        stream = state.get("stream") or {}
        if stream.get("state") == "ready" and now_ms - int(stream.get("last_heartbeat_ms") or 0) > 45_000:
            self.degrade("heartbeat-loss", now_ms)
            return False
        return stream.get("state") == "ready"

    def process_events(self, epoch: str, events: list[dict[str, Any]], now_ms: int,
                       roster: list[dict[str, Any]] | None = None) -> list[str]:
        """Process one epoch batch. Returns durable notice IDs created/updated."""
        created: list[str] = []

        def apply(state):
            stream = state["stream"]
            if stream.get("state") != "ready" or stream.get("epoch") != epoch:
                return
            fence = int(stream.get("snapshot_seq") or 0)
            last = int(stream.get("last_processed_seq") or fence)
            for event in events:
                seq = int(event.get("seq") or 0)
                typ = event.get("type")
                if typ == "heartbeat":
                    stream["last_heartbeat_ms"] = now_ms
                    continue
                if typ in {"missed", "disconnect"}:
                    stream.update({"state": "degraded", "degraded_reason": typ, "degraded_at_ms": now_ms})
                    return
                if seq <= fence:
                    continue
                fingerprint = canonical(event)
                seen = stream.setdefault("seen_event_fingerprints", {})
                if seen.get(str(seq)) == fingerprint:
                    continue
                if str(seq) in seen or seq < last or (
                        seq == last and fingerprint != stream.get("last_event_fingerprint")):
                    stream.update({"state": "degraded", "degraded_reason": "invalid-order",
                                   "degraded_at_ms": now_ms})
                    return
                stream["last_processed_seq"] = seq
                last = seq
                stream["last_event_fingerprint"] = fingerprint
                seen[str(seq)] = fingerprint
                stream["last_heartbeat_ms"] = now_ms
                if typ == "exit":
                    row = event.get("terminal") or event
                    role = row.get("role")
                    if role in state["seats"] and same_generation(state["seats"][role]["generation"], row):
                        state["seats"][role]["observed_state"] = "exit"
                        state["seats"][role]["work_evidence"]["proof_expires_ms"] = now_ms
                    continue
                if typ != "status":
                    continue
                nid = self._apply_status(state, event, epoch, seq, now_ms, roster or [])
                if nid and nid not in created:
                    created.append(nid)
        self.transact(apply)
        return created

    def _apply_status(self, state: dict[str, Any], event: dict[str, Any], epoch: str,
                      seq: int, now_ms: int, roster: list[dict[str, Any]]) -> str | None:
        row = event.get("terminal") or event
        role = str(row.get("role") or "")
        if row.get("team") != self.team or not role:
            return None
        gen = generation_of(row)
        if not all(gen.get(key) is not None for key in ("team", "role", "address", "created_ms", "provider_session")):
            return None
        seat = state["seats"].get(role)
        if (seat is None or seat.get("generation") != gen
                or dispatch_identity(seat.get("dispatch")) != dispatch_identity(row.get("dispatch"))):
            seat = {
                "generation": gen, "provider_kind": row.get("provider_kind") or row.get("kind"),
                "turn": row.get("turn"), "observed_state": row.get("state"),
                "dispatch": row.get("dispatch"), "result": {"state": "none", "read_only_rechecks": 0},
                "work_evidence": {
                    "baseline_epoch": epoch, "baseline_seq": seq,
                    "working_turn": row.get("turn") if row.get("state") == "working" else None,
                },
            }
            state["seats"][role] = seat
            return None
        old_status = seat.get("observed_state")
        old_turn = seat.get("turn")
        new_status = str(row.get("state") or "unknown")
        new_turn = row.get("turn")
        seat["observed_state"] = new_status
        seat["turn"] = new_turn
        evidence = seat.setdefault("work_evidence", {})
        if new_status == "working":
            evidence["working_turn"] = new_turn
            return None
        working_known = old_status == "working" or evidence.get("working_turn") is not None
        advanced = isinstance(old_turn, int) and isinstance(new_turn, int) and new_turn > old_turn
        sleep_attention = new_status == "sleep" and working_known
        settled_attention = (new_status in {"idle", "done"} and working_known
                             and (advanced or old_status == "working"))
        if not (sleep_attention or settled_attention):
            return None
        if seat.get("result", {}).get("state") == "done":
            return None
        seat["result"].update({"state": "pending-result", "attention_seq": seq,
                               "attention_epoch": epoch, "owner_escalated": False})
        evidence["attention_turn"] = new_turn
        evidence.setdefault("proof_expires_ms", self._proof_expiry(seat, now_ms))
        return None

    def _dispatch_times(self, seat: dict[str, Any], now_ms: int) -> tuple[int, int]:
        dispatch = seat.get("dispatch") or {}
        created = int(dispatch.get("created_ms") or now_ms)
        deadline = int(dispatch.get("work_deadline_ms") or created + DEFAULT_WORK_TTL_MS)
        return created, deadline

    def _proof_expiry(self, seat: dict[str, Any], now_ms: int) -> int:
        _created, deadline = self._dispatch_times(seat, now_ms)
        return min(deadline, now_ms + 30_000)

    def _route(self, role: str) -> str | None:
        return OWNER_ROUTES.get(role)

    def _target_generation(self, role: str, roster: list[dict[str, Any]]) -> dict[str, Any] | None:
        target_role = self._route(role)
        if role == "opencode":
            source = next((row for row in roster
                           if row.get("team") == self.team and row.get("role") == "opencode"), None)
            target_role = (source or {}).get("flying_holder") or (source or {}).get("holder_role")
        if target_role is None or target_role == role:
            return None
        matches = [row for row in roster if row.get("team") == self.team
                   and row.get("role") == target_role]
        if len(matches) != 1:
            return None
        target = generation_of(matches[0])
        if any(value is None for value in target.values()):
            return None
        return target | {"name": matches[0].get("name")}

    def _effective_expired(self, seat: dict[str, Any], now_ms: int) -> bool:
        _created, deadline = self._dispatch_times(seat, now_ms)
        proof = int((seat.get("work_evidence") or {}).get("proof_expires_ms") or deadline)
        return now_ms >= min(deadline, proof)

    def _ensure_notice(self, state: dict[str, Any], seat: dict[str, Any], row: dict[str, Any],
                       kind: str, cause: str | None, now_ms: int,
                       roster: list[dict[str, Any]]) -> str | None:
        gen = seat["generation"]
        dispatch = seat.get("dispatch") or {}
        source = {
            **gen, "task_id": dispatch.get("task_id"), "dispatch_outbox_id": dispatch.get("outbox_id"),
            "turn": seat.get("turn"), "normalized_state": seat.get("observed_state"),
            "notice_kind": kind, "stable_cause_id": cause,
        }
        nid = notice_id(source)
        if nid in state["notices"]:
            notice = state["notices"][nid]
            notice["observation"] = {"stream_epoch": state["stream"].get("epoch"),
                                     "event_seq": state["stream"].get("last_processed_seq")}
            return nid
        target = self._target_generation(str(gen.get("role") or ""), roster)
        if target is None:
            state["alerts"].append({"type": "no-canonical-owner", "role": gen.get("role"), "at_ms": now_ms})
            return None
        _created, deadline = self._dispatch_times(seat, now_ms)
        state["notices"][nid] = {
            "v": 1, "id": nid, "source": source,
            "observation": {"stream_epoch": state["stream"].get("epoch"),
                            "event_seq": state["stream"].get("last_processed_seq")},
            "destination": target, "state": "ready", "outbox_id": None,
            "original_deadline_ms": deadline,
            "proof_expires_ms": (seat.get("work_evidence") or {}).get("proof_expires_ms"),
            "attempts": [], "created_ms": now_ms, "updated_ms": now_ms,
        }
        return nid

    def process_notices(self, roster: list[dict[str, Any]], transport: FakeTransport,
                        now_ms: int, *, free_ram_bytes: int = RAM_FLOOR_BYTES,
                        budgets_reservations: int = 0) -> list[str]:
        """Serialize validation, transport initiation and outcome persistence."""
        acted: list[str] = []
        with self.lock:
            state = self._load()
            if not self._valid_authority(state) or state.get("stream", {}).get("state") != "ready":
                return []
            if not ram_allows(free_ram_bytes, budgets_reservations):
                if {"type": "ram-floor", "at_ms": now_ms} not in state["alerts"]:
                    state["alerts"].append({"type": "ram-floor", "at_ms": now_ms})
                self._save(state)
                return []
            for nid, notice in list(state["notices"].items()):
                if notice.get("state") not in RETRYABLE_NOTICE_STATES:
                    continue
                role = str(notice["source"].get("role") or "")
                seat = state["seats"].get(role)
                park = state["parks"].get(role) or {}
                if park.get("parked"):
                    continue
                source = notice["source"]
                current_rows = [row for row in roster if row.get("team") == self.team
                                and row.get("role") == role]
                live = current_rows[0] if len(current_rows) == 1 else None
                dispatch = (seat or {}).get("dispatch") or {}
                live_dispatch = (live or {}).get("dispatch") or {}
                if (seat is None or live is None
                        or not same_generation(seat["generation"], source)
                        or not same_generation(live, source)
                        or not source.get("task_id") or not source.get("dispatch_outbox_id")
                        or dispatch.get("task_id") != source["task_id"]
                        or dispatch.get("outbox_id") != source["dispatch_outbox_id"]
                        or live_dispatch.get("task_id") != source["task_id"]
                        or live_dispatch.get("outbox_id") != source["dispatch_outbox_id"]
                        or seat.get("turn") != source["turn"] or live.get("turn") != source["turn"]
                        or seat.get("observed_state") != source["normalized_state"]
                        or (live.get("state") or live.get("status")) != source["normalized_state"]
                        or seat.get("result", {}).get("state") != "pending-result"):
                    notice["state"] = "stale-source"
                    notice["updated_ms"] = now_ms
                    continue
                if now_ms >= min(int(notice.get("original_deadline_ms") or 0),
                                 int(notice.get("proof_expires_ms") or notice.get("original_deadline_ms") or 0)):
                    notice["state"] = "expired"
                    notice["updated_ms"] = now_ms
                    continue
                target = self._target_generation(role, roster)
                if target != notice.get("destination"):
                    notice["state"] = "stale-owner"
                    notice["updated_ms"] = now_ms
                    continue
                notice["state"] = "claimed"
                notice["attempts"].append({"at_ms": now_ms, "result": "claimed",
                                           "fencing_token": state["fencing_token"]})
                notice["updated_ms"] = now_ms
                self._save(state)
                try:
                    outcome, reason, outbox_id = transport.send(notice)
                except Exception as exc:
                    outcome, reason, outbox_id = "uncertain", str(exc), None
                state = self._load()
                current = state["notices"].get(nid)
                if current is None or current.get("state") != "claimed":
                    self._save(state)
                    continue
                if outcome in TERMINAL_NOTICE_STATES:
                    current["state"] = outcome
                elif outcome == "pending" and reason in POSITIVE_NO_SEND:
                    current["state"] = "pending-pre-send"
                elif outcome in {"not-sent", "refused"} and reason in POSITIVE_NO_SEND:
                    current["state"] = "not-sent"
                else:
                    current["state"] = "uncertain"
                current["outbox_id"] = outbox_id or current.get("outbox_id")
                current["attempts"].append({"at_ms": now_ms, "result": outcome, "reason": reason,
                                            "fencing_token": state["fencing_token"]})
                current["updated_ms"] = now_ms
                acted.append(nid)
                self._save(state)
            self._save(state)
        return acted

    def recheck_result(self, role: str, result: dict[str, Any], now_ms: int,
                       roster: list[dict[str, Any]] | None = None) -> str:
        """Reconcile only exact same-generation/task/dispatch/turn result proof."""
        def apply(state):
            seat = state["seats"].get(role)
            if seat is None or seat.get("observed_state") in {"missing", "exit"}:
                return "missing"
            if state.get("stream", {}).get("state") != "ready":
                return "held"
            pending = seat.get("result") or {}
            if pending.get("state") != "pending-result":
                return str(pending.get("state") or "none")
            exact = (
                same_generation(seat["generation"], result.get("generation") or result)
                and result.get("task_id") == (seat.get("dispatch") or {}).get("task_id")
                and result.get("dispatch_outbox_id") == (seat.get("dispatch") or {}).get("outbox_id")
                and result.get("turn") == seat.get("turn")
                and (result.get("receipt") or result.get("verified_owner_reconciliation") is True)
                and result.get("verified_owner_reconciliation") is not False
            )
            if exact:
                seat["result"].update({"state": "done", "result_receipt": result.get("receipt"),
                                       "done_ms": now_ms})
                return "done"
            count = int(pending.get("read_only_rechecks") or 0) + 1
            pending["read_only_rechecks"] = count
            if count >= MAX_RESULT_RECHECKS and not pending.get("owner_escalated"):
                pending["owner_escalated"] = True
                escalation_notice = self._ensure_notice(
                    state, seat, {}, "unresolved-result-escalation", "pending-result",
                    now_ms, roster or [])
                state["escalations"].append({
                    "role": role, "generation": seat["generation"], "task_id": (seat.get("dispatch") or {}).get("task_id"),
                    "turn": seat.get("turn"), "owner": self._route(role), "at_ms": now_ms,
                    "reason": "pending result unresolved after bounded read-only rechecks",
                    "notice_id": escalation_notice,
                })
            seat["result"] = pending
            return "pending"
        return str(self.transact(apply))

    def set_park(self, role: str, parked: bool, actor: dict[str, Any], reason: str,
                 generation: dict[str, Any], now_ms: int) -> bool:
        actor_role = actor.get("role")
        owner = self._route(role)
        if actor.get("verified") is not True or actor_role not in {owner, "lead"}:
            return False
        def apply(state):
            state["parks"][role] = {
                "v": 1, "team": self.team, "role": role, "parked": bool(parked),
                "changed_by": actor_role, "reason": reason,
                "generation_at_change": generation, "at_ms": now_ms,
            }
            if not parked and role in state["seats"]:
                state["seats"][role]["work_evidence"] = {
                    "baseline_epoch": state["stream"].get("epoch"),
                    "baseline_seq": state["stream"].get("last_processed_seq"),
                    "working_turn": None,
                }
            return True
        return self.transact(apply) is True

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            return copy.deepcopy(self._load())
