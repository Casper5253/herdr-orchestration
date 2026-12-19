from __future__ import annotations

import datetime
import hashlib
import json
import os
import re
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from hx import context, host, paths, usage

VERSION = 1
PROVIDER = "codex"
_SAFE_OUTBOX_ID = re.compile(r"[A-Za-z0-9_-]+")
_UNSENT_REASONS = frozenset({
    "blocked", "finished", "unavailable", "status_mismatch", "not_found",
    "machine_unknown", "invalid_params", "config", "stalled",
    "agent_blocked", "agent_prompt_stalled",
})
_FOOTER_HINT = re.compile(
    r"(?:(?:\u2190 for agents \xb7 )?\? for shortcuts"
    r"(?:\s+(?:\u26a0 \d+ warnings? \xb7 )?f2 to view)?|"
    r"(?:\u26a0 \d+ warnings? \xb7 )?f2 to view|tab to queue message|"
    r"esc to interrupt|\d+% (?:remaining|context left))",
    re.IGNORECASE,
)


@dataclass
class DeliveryResult:
    state: str
    outcome: str
    reason: str | None
    evidence: dict[str, Any]
    record: dict[str, Any]
    keys: list[str]


def _now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_text(text: str) -> str:
    return _sha256_bytes(text.encode("utf-8"))


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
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


def _delivery_root() -> Path:
    return paths.hx_dir() / "delivery"


def _safe_id(outbox_id: str) -> str:
    if _SAFE_OUTBOX_ID.fullmatch(outbox_id):
        return outbox_id
    return _sha256_text(outbox_id)


def _record_path(outbox_id: str) -> Path:
    return _delivery_root() / f"{_safe_id(outbox_id)}.json"


def load_record(outbox_id: str) -> dict[str, Any] | None:
    try:
        data = json.loads(_record_path(outbox_id).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def save_record(record: dict[str, Any]) -> None:
    outbox_id = str(record.get("outbox_id") or "")
    _atomic_write(_record_path(outbox_id), json.dumps(record, indent=2) + "\n")


def has_unresolved(outbox_id: str) -> bool:
    record = load_record(outbox_id)
    if not record or record.get("state") == "delivered":
        return False
    if record.get("unresolved") is True:
        return True
    attempts = record.get("attempts")
    return isinstance(attempts, list) and any(
        isinstance(item, dict) and item.get("state") in {"claimed", "unresolved", "awaiting_proof", "enter_claimed"}
        for item in attempts
    )


def _sender_binding(member: host.Member | dict[str, Any]) -> dict[str, Any] | None:
    team = str(member.get("team") or "")
    role = str(member.get("role") or "")
    name = str(member.get("name") or "")
    address = str(member.get("address") or "")
    created = member.get("created_ms")
    kind = str(member.get("kind") or "")
    if (not team or not role or not name or not address
            or isinstance(created, bool) or not isinstance(created, (int, float))):
        return None
    session = member.get("session_id")
    return {
        "team": team, "seat": role, "role": role, "name": name,
        "address": address, "created_ms": created, "provider": kind,
        "session_id": session if isinstance(session, str) else None,
    }


def _recipient_binding(member: host.Member | dict[str, Any] | None) -> dict[str, Any] | None:
    if member is None:
        return None
    team = str(member.get("team") or "")
    role = str(member.get("role") or "")
    name = str(member.get("name") or "")
    address = str(member.get("address") or "")
    created = member.get("created_ms")
    session_id = member.get("session_id")
    if (str(member.get("kind") or "") != PROVIDER or not team or not role
            or not name or not address or not isinstance(session_id, str)
            or not session_id or isinstance(created, bool)
            or not isinstance(created, (int, float))):
        return None
    return {
        "team": team, "seat": role, "role": role, "name": name,
        "address": address, "created_ms": created, "provider": PROVIDER,
        "session_id": session_id,
    }


def _member_snapshot(detected: host.Host, name: str) -> host.Member | None:
    try:
        member = detected.info(name)
    except Exception:
        return None
    return member if isinstance(member, dict) else None


def _identity_changed(expected: dict[str, Any], member: host.Member | None) -> str | None:
    if member is None:
        return "recipient missing"
    binding = _recipient_binding(member)
    if binding is None:
        return "recipient binding unreadable"
    if binding != expected:
        changed = [field for field in expected if binding.get(field) != expected.get(field)]
        return f"recipient binding changed ({', '.join(changed)}); draft preserved"
    return None


def _turn_status_changed(
    expected_turn: Any,
    expected_status: str,
    member: host.Member | None,
) -> str | None:
    if member is None:
        return "recipient missing before key; draft preserved"
    if member.get("turn") != expected_turn:
        return "recipient turn changed before key; draft preserved"
    if str(member.get("status") or "") != expected_status:
        return "recipient status changed before key; draft preserved"
    return None


def _pack_for_gate(record: dict[str, Any]) -> str:
    binding = record["recipient_binding"]
    intent = record["intent"]
    data = {
        "team": binding.get("team"), "seat": binding.get("seat"),
        "name": binding.get("name"), "address": binding.get("address"),
        "created_ms": binding.get("created_ms"), "provider": binding.get("provider"),
        "session_id": binding.get("session_id"),
        "envelope_sha256": intent.get("envelope_sha256"),
    }
    return json.dumps(data, sort_keys=True, separators=(",", ":"))


def _gate_path(record: dict[str, Any]) -> Path:
    key = _sha256_text(_pack_for_gate(record))
    return _delivery_root() / "payload-gates" / f"{key}.json"


def _acquire_gate(record: dict[str, Any]) -> str | None:
    path = _gate_path(record)
    path.parent.mkdir(parents=True, exist_ok=True)
    body = json.dumps({"version": VERSION, "outbox_id": record["outbox_id"]}, sort_keys=True) + "\n"
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        try:
            existing = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return "identical payload gate is unreadable; serialization cannot be proven"
        owner = str(existing.get("outbox_id") or "") if isinstance(existing, dict) else ""
        if owner == record["outbox_id"]:
            return None
        return f"identical payload delivery for this binding is unresolved under {owner or 'another id'}; serialized"
    except OSError as exc:
        return f"identical payload gate unavailable: {exc}"
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(body)
            handle.flush()
            os.fsync(handle.fileno())
    except OSError:
        try:
            path.unlink()
        except OSError:
            pass
        return "identical payload gate could not be written"
    return None


def _release_gate(record: dict[str, Any]) -> None:
    path = _gate_path(record)
    try:
        existing = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(existing, dict) and existing.get("outbox_id") == record["outbox_id"]:
            path.unlink()
    except (OSError, ValueError):
        pass


def _marker_path(event_key: str) -> Path:
    return _delivery_root() / "events" / f"{event_key}.json"


def _claim_event(record: dict[str, Any], event: dict[str, Any]) -> tuple[bool, str | None]:
    path = _marker_path(event["event_key"])
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "version": VERSION,
        "provider": PROVIDER,
        "event_key": event["event_key"],
        "event_id": event["event_key"],
        "outbox_id": record["outbox_id"],
        "session_id": record["recipient_binding"]["session_id"],
        "envelope_sha256": event["digest"],
        "source": event["path"],
        "line_offset": event["line_offset"],
        "observed_at": _now_iso(),
    }
    text = json.dumps(payload, indent=2) + "\n"
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        try:
            existing = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False, "provider event marker is unreadable"
        owner = str(existing.get("outbox_id") or "") if isinstance(existing, dict) else ""
        if owner == record["outbox_id"]:
            return True, None
        return False, f"matching provider event already consumed by {owner or 'another intent'}"
    except OSError as exc:
        return False, f"provider event marker unavailable: {exc}"
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
    except OSError:
        try:
            path.unlink()
        except OSError:
            pass
        return False, "provider event marker could not be written"
    return True, None

def _bound_paths(session_id: str, sessions_dir: Path | None) -> list[Path]:
    directory = Path(sessions_dir) if sessions_dir is not None else usage.default_codex_sessions_dir()
    try:
        candidates = context._codex_rollout_paths(directory, session_id)
    except Exception:
        return []
    return [Path(candidate) for candidate in candidates]


def _meta_id(data: bytes) -> str | None:
    meta_id = None
    try:
        lines = data.decode("utf-8", errors="replace").splitlines()
    except Exception:
        return None
    for line in lines:
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict) or event.get("type") != "session_meta":
            continue
        payload = event.get("payload")
        if isinstance(payload, dict) and isinstance(payload.get("id"), str):
            meta_id = payload["id"]
    return meta_id


def _capture_cursor(session_id: str, sessions_dir: Path | None) -> tuple[dict[str, Any] | None, str | None]:
    files: list[dict[str, Any]] = []
    for path in _bound_paths(session_id, sessions_dir):
        try:
            data = path.read_bytes()
        except OSError:
            continue
        if data and not data.endswith(b"\n"):
            return None, f"bound Codex provider log has a partial trailing record for session {session_id}; no input sent"
        if data:
            for line in data.decode("utf-8", errors="replace").splitlines():
                if not line.strip():
                    continue
                try:
                    event = json.loads(line)
                except ValueError:
                    return None, f"bound Codex provider log has an unreadable complete record for session {session_id}; no input sent"
                if not isinstance(event, dict):
                    return None, f"bound Codex provider log has an unreadable complete record for session {session_id}; no input sent"
        if _meta_id(data) != session_id:
            continue
        resolved = str(path.resolve())
        try:
            mtime_ns = path.stat().st_mtime_ns
        except OSError:
            mtime_ns = None
        files.append({
            "path": resolved,
            "offset": len(data),
            "size": len(data),
            "prefix_sha256": _sha256_bytes(data),
            "mtime_ns": mtime_ns,
        })
    if not files:
        return None, f"bound Codex provider log missing for session {session_id}; no input sent"
    return {
        "version": VERSION,
        "session_id": session_id,
        "captured_at": _now_iso(),
        "files": files,
    }, None


def _parse_iso(value: Any) -> datetime.datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else None


def _groups_for_file(
    session_id: str,
    path: str,
    data: bytes,
    offset: int,
) -> tuple[list[dict[str, Any]], str | None]:
    text_bytes = data[offset:]
    if text_bytes and not text_bytes.endswith(b"\n"):
        return [], "provider log has a partial trailing record; proof unreadable"
    try:
        text = text_bytes.decode("utf-8")
    except UnicodeDecodeError:
        return [], "provider log has an unreadable appended record"
    groups: list[dict[str, Any]] = []
    cursor = offset
    for line_index, raw_line in enumerate(text.splitlines(keepends=True)):
        line_offset = cursor
        cursor += len(raw_line.encode("utf-8"))
        line = raw_line.rstrip("\r\n")
        if not line:
            continue
        try:
            event = json.loads(line)
        except ValueError:
            return [], "provider log has an unreadable appended record"
        if not isinstance(event, dict):
            continue
        payload = event.get("payload")
        if not isinstance(payload, dict):
            continue
        etype = event.get("type")
        kind = None
        message: str | None = None
        if etype == "event_msg" and payload.get("type") == "user_message":
            if isinstance(payload.get("message"), str):
                kind = "event_msg"
                message = payload["message"]
        elif etype == "response_item" and payload.get("role") == "user":
            if payload.get("type") in (None, "message"):
                content = payload.get("content")
                if isinstance(content, str):
                    message = content
                elif isinstance(content, list):
                    parts = [part.get("text") for part in content
                             if isinstance(part, dict) and isinstance(part.get("text"), str)]
                    if parts:
                        message = "".join(parts)
                if message is not None:
                    kind = "response_item"
        if kind is None or message is None:
            continue
        digest = _sha256_text(message)
        timestamp = event.get("timestamp")
        if groups:
            last = groups[-1]
            same_digest = last["digest"] == digest
            not_same_kind = kind not in last["kinds"]
            near_line = line_index - last["last_line"] <= 2
            close_time = True
            if last["timestamp"] is not None and timestamp is not None:
                left = _parse_iso(last["timestamp"])
                right = _parse_iso(timestamp)
                if left is not None and right is not None:
                    close_time = abs((right - left).total_seconds()) <= 1.0
            if same_digest and not_same_kind and near_line and close_time:
                last["kinds"].append(kind)
                last["last_line"] = line_index
                if timestamp is not None:
                    last["timestamp"] = timestamp
                continue
        groups.append({
            "digest": digest, "kinds": [kind], "path": path,
            "start_line": line_index, "last_line": line_index,
            "line_offset": line_offset, "timestamp": timestamp,
        })
    logical: list[dict[str, Any]] = []
    for group in groups:
        key = _sha256_text(f"{session_id}|{group['path']}|{group['line_offset']}|{group['digest']}")
        logical.append({
            "event_key": key, "digest": group["digest"],
            "path": group["path"], "line_offset": group["line_offset"],
            "kinds": group["kinds"],
        })
    return logical, None


def _observe_provider(record: dict[str, Any], sessions_dir: Path | None = None) -> tuple[dict[str, Any] | None, str | None]:
    cursor = record.get("cursor")
    if not isinstance(cursor, dict) or not isinstance(cursor.get("files"), list):
        return None, "provider log cursor is missing or unreadable"
    binding = record.get("recipient_binding") or {}
    session_id = str(binding.get("session_id") or "")
    if not session_id:
        return None, "bound provider session is missing"
    saved_files = cursor["files"]
    saved_paths = {str(item.get("path") or "") for item in saved_files if isinstance(item, dict)}
    current_bound = set()
    for path in _bound_paths(session_id, sessions_dir):
        try:
            data = path.read_bytes()
        except OSError:
            continue
        if _meta_id(data) == session_id:
            current_bound.add(str(path.resolve()))
    for extra in sorted(current_bound - saved_paths):
        return None, f"bound provider log changed shape (new file {extra}); cursor ambiguous"
    logical_events: list[dict[str, Any]] = []
    for item in saved_files:
        if not isinstance(item, dict):
            return None, "provider log cursor entry is unreadable"
        path = Path(str(item.get("path") or ""))
        offset = item.get("offset")
        if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
            return None, "provider log cursor offset is unreadable"
        try:
            data = path.read_bytes()
        except OSError:
            return None, "bound provider log is missing or rotated; cursor cannot be verified"
        if len(data) < offset:
            return None, "bound provider log was truncated or rotated; cursor cannot be verified"
        if _meta_id(data) != session_id:
            return None, "bound provider log session binding changed; cursor cannot be verified"
        if _sha256_bytes(data[:offset]) != item.get("prefix_sha256"):
            return None, "bound provider log prefix changed; cursor cannot be verified"
        try:
            mtime_ns = path.stat().st_mtime_ns
        except OSError:
            return None, "bound provider log metadata is unreadable; cursor cannot be verified"
        if (len(data) == offset and item.get("mtime_ns") is not None
                and mtime_ns != item.get("mtime_ns")):
            return None, "bound provider log was rewritten or rotated in place; cursor cannot be verified"
        groups, error = _groups_for_file(session_id, str(path.resolve()), data, offset)
        if error:
            return None, error
        logical_events.extend(groups)
    target_digest = str((record.get("intent") or {}).get("envelope_sha256") or "")
    conflict: str | None = None
    for event in logical_events:
        if event["digest"] != target_digest:
            continue
        claimed, reason = _claim_event(record, event)
        if claimed:
            proof = {
                "provider": PROVIDER,
                "session_id": session_id,
                "event_key": event["event_key"],
                "event_id": event["event_key"],
                "input_role": "user",
                "envelope_sha256": event["digest"],
                "source": event["path"],
                "line_offset": event["line_offset"],
                "observed_at": _now_iso(),
                "outbox_id": record["outbox_id"],
            }
            return proof, None
        conflict = reason
    return None, conflict

def _event_has_proof(record: dict[str, Any], proof: dict[str, Any]) -> None:
    record["proof"] = proof
    record["state"] = "delivered"
    record["unresolved"] = False
    record["send_may_have_occurred"] = True
    record["replay_allowed"] = False
    record["reason"] = None
    record["updated_at"] = _now_iso()
    attempts = record.get("attempts")
    if isinstance(attempts, list) and attempts:
        last = attempts[-1]
        if isinstance(last, dict):
            last["state"] = "completed"
            last["completed_at"] = _now_iso()
            last["result"] = "delivered"
    _release_gate(record)


def _result_evidence(record: dict[str, Any], keys: list[str]) -> dict[str, Any]:
    proof = record.get("proof") if isinstance(record.get("proof"), dict) else {}
    attempts = record.get("attempts") if isinstance(record.get("attempts"), list) else []
    return {
        "provider": PROVIDER,
        "session_id": record["recipient_binding"]["session_id"],
        "envelope_sha256": record["intent"]["envelope_sha256"],
        "proof": proof,
        "attempts": len(attempts),
        "draft_evidence": record.get("draft_evidence"),
        "keys": keys,
        "replay_allowed": False,
    }


def _delivered_result(record: dict[str, Any], keys: list[str]) -> DeliveryResult:
    attempts = record.get("attempts") if isinstance(record.get("attempts"), list) else []
    last_status = str(attempts[-1].get("status") or "") if attempts and isinstance(attempts[-1], dict) else ""
    outcome = "steered" if last_status == "working" else "submitted"
    proof = record.get("proof") if isinstance(record.get("proof"), dict) else {}
    return DeliveryResult(
        state="delivered",
        outcome=outcome,
        reason=proof.get("outbox_id"),
        evidence=_result_evidence(record, keys),
        record=record,
        keys=list(keys),
    )


def _failed_result(
    record: dict[str, Any],
    reason: str,
    *,
    unresolved: bool,
    send_may_have_occurred: bool,
    keys: list[str],
) -> DeliveryResult:
    record["state"] = "failed"
    record["reason"] = reason
    record["unresolved"] = unresolved
    record["send_may_have_occurred"] = send_may_have_occurred
    record["replay_allowed"] = False
    record["updated_at"] = _now_iso()
    attempts = record.get("attempts")
    if unresolved and isinstance(attempts, list) and attempts and isinstance(attempts[-1], dict):
        if attempts[-1].get("state") != "refused":
            attempts[-1]["state"] = "unresolved"
            attempts[-1]["result"] = reason
    save_record(record)
    return DeliveryResult(
        state="failed", outcome="failed", reason=reason,
        evidence=_result_evidence(record, keys), record=record, keys=list(keys),
    )


def _footer_line_allowed(line: str) -> bool:
    stripped = line.strip()
    if not stripped:
        return True
    return _FOOTER_HINT.fullmatch(stripped) is not None


def _wrap_expected_match(rows: list[str], expected: str) -> bool:
    if "\n" not in expected:
        if any(row == "" for row in rows):
            return False
        return " ".join(rows) == expected
    return "\n".join(rows) == expected


def _wrapped_title_rows(lines: list[str], title: Any) -> int:
    """Consume only a status-title continuation corroborated by the terminal title."""
    if not isinstance(title, str) or " | " not in title or len(lines) < 3:
        return 0
    task_title = title.rsplit(" | ", 1)[0]
    task_title = re.sub(r"^[\u2800-\u28ff\u2713\u2714\u2022]\s+", "", task_title).strip()
    status_fields = lines[0].strip().split(" \xb7 ", 2)
    if len(status_fields) != 3 or not task_title.startswith(status_fields[2] + " "):
        return 0
    candidate = status_fields[2]
    for index, line in enumerate(lines[1:], 1):
        if not line.startswith("  ") or _footer_line_allowed(line):
            return 0
        candidate += " " + line.strip()
        if candidate == task_title:
            if (index + 1 < len(lines) and "? for shortcuts" in lines[index + 1]
                    and _footer_line_allowed(lines[index + 1])):
                return index
            return 0
        if not task_title.startswith(candidate + " "):
            return 0
    return 0


def _parse_screen(screen: Any, expected_envelope: str, *, title: Any = None) -> tuple[str, str | None]:
    has_complete = hasattr(screen, "complete")
    complete = getattr(screen, "complete", None)
    how = getattr(screen, "how", None)
    if has_complete and complete is not True:
        return "unusable", "screen read is incomplete or recent-window; no key pressed"
    if isinstance(how, str) and "recent" in how.lower():
        return "unusable", "screen read is incomplete or recent-window; no key pressed"
    text = str(screen or "")
    if "Queued follow-up inputs" in text:
        return "unusable", "queued follow-up inputs present; draft boundary ambiguous"
    lines = text.splitlines()
    prompt = None
    for index in range(len(lines) - 1, -1, -1):
        if lines[index].lstrip().startswith("\u203a"):
            prompt = index
            break
    if prompt is None:
        return "unusable", "no Codex composer identified; footer or history ambiguous"
    footer = None
    for index in range(prompt + 1, len(lines)):
        if host._CODEX_STATUS_LINE.search(lines[index]):
            footer = index
            break
    if footer is None:
        return "unusable", "Codex footer status line missing; footerless history ambiguous"
    continuation_count = _wrapped_title_rows(lines[footer:], title)
    for line in lines[footer + 1 + continuation_count:]:
        if not _footer_line_allowed(line):
            return "unusable", "content below Codex footer may be a pending prompt; no key pressed"
    first = lines[prompt].lstrip()
    if not first.startswith("\u203a"):
        return "unusable", "no Codex composer identified"
    rest = first[1:]
    if rest.startswith(" "):
        rest = rest[1:]
    rows = [rest]
    for line in lines[prompt + 1:footer]:
        if not line.strip():
            rows.append("")
        elif line.startswith("  "):
            rows.append(line[2:])
        else:
            return "unusable", "ambiguous Codex composer continuation row; draft preserved"
    if not any(rows) or (host._composer_empty(rows[0], "codex") and not any(rows[1:])):
        return "empty", None
    trailing = 0
    for row in reversed(rows):
        if row == "":
            trailing += 1
        else:
            break
    if trailing:
        return "ambiguous", (
            "ambiguous draft boundary: trailing blank padding rows cannot be distinguished "
            "from an input newline without draft cursor/newline proof; draft preserved"
        )
    if not _wrap_expected_match(rows, expected_envelope):
        return "foreign", "draft text differs from the intended owned envelope; draft preserved"
    return "draft", None


def _wait_settle(clock: Any, settle_seconds: float, poll_interval: float) -> None:
    target = clock.monotonic() + max(0.0, settle_seconds)
    while clock.monotonic() < target:
        remaining = target - clock.monotonic()
        step = min(poll_interval, remaining) if poll_interval > 0 else remaining
        if step <= 0:
            return
        clock.sleep(step)


def _poll_for_proof(
    detected: host.Host,
    name: str,
    record: dict[str, Any],
    *,
    clock: Any,
    deadline: float,
    poll_interval: float,
    sessions_dir: Path | None,
) -> tuple[dict[str, Any] | None, str | None]:
    expected_binding = record["recipient_binding"]
    while True:
        live = _member_snapshot(detected, name)
        changed = _identity_changed(expected_binding, live)
        if changed:
            return None, f"{changed} while awaiting provider proof"
        proof, error = _observe_provider(record, sessions_dir)
        if error:
            return None, error
        if proof:
            return proof, None
        if clock.monotonic() >= deadline:
            return None, "no matching Codex provider user input proof before deadline; attempt preserved; no replay"
        remaining = max(0.0, deadline - clock.monotonic())
        step = min(poll_interval, remaining) if poll_interval > 0 else remaining
        if step <= 0:
            return None, "no matching Codex provider user input proof before deadline; attempt preserved; no replay"
        clock.sleep(step)

def deliver(
    detected: host.Host,
    sender_member: host.Member,
    name: str,
    destination: host.Member,
    text: str,
    outbox_id: str,
    *,
    clock: Any = time,
    poll_seconds: float = 10.0,
    settle_seconds: float = 0.75,
    poll_interval: float = 0.25,
    sessions_dir: Path | None = None,
) -> DeliveryResult:
    outbox_id = str(outbox_id)
    existing = load_record(outbox_id)
    if existing is not None:
        if existing.get("state") == "delivered":
            return _delivered_result(existing, [])
        if has_unresolved(outbox_id):
            proof, error = _observe_provider(existing, sessions_dir)
            if proof:
                _event_has_proof(existing, proof)
                save_record(existing)
                return _delivered_result(existing, [])
            reason = error or "unresolved Codex attempt; no matching provider input proof; no replay"
            if error:
                existing["reason"] = error
                existing["updated_at"] = _now_iso()
                save_record(existing)
            return DeliveryResult(
                state="failed", outcome="failed", reason=reason,
                evidence=_result_evidence(existing, []), record=existing, keys=[],
            )
    sender_binding = _sender_binding(sender_member)
    recipient_binding = _recipient_binding(destination)
    if sender_binding is None or recipient_binding is None:
        safe_outbox = str(outbox_id)
        record = existing or {
            "version": VERSION, "outbox_id": safe_outbox, "provider": PROVIDER,
            "state": "queued", "sender_binding": sender_binding,
            "recipient_binding": recipient_binding,
            "intent": {"outbox_id": safe_outbox, "target": name,
                       "envelope_sha256": "", "envelope_bytes": 0, "created_at": _now_iso()},
            "cursor": None, "attempts": [], "proof": None,
            "unresolved": False, "send_may_have_occurred": False,
            "replay_allowed": False, "reason": None,
            "created_at": _now_iso(), "updated_at": _now_iso(),
        }
        record["state"] = "failed"
        record["unresolved"] = False
        record["send_may_have_occurred"] = False
        record["reason"] = "Codex delivery binding is unverified; no input sent"
        record["updated_at"] = _now_iso()
        if record.get("recipient_binding") and record.get("intent"):
            save_record(record)
        return DeliveryResult(
            state="failed", outcome="failed", reason=record["reason"],
            evidence={"provider": PROVIDER, "keys": [], "replay_allowed": False},
            record=record, keys=[],
        )
    envelope_text = f'<hc from="{sender_binding["address"]}">{text}</hc>'
    envelope_sha = _sha256_text(envelope_text)
    record = existing or {
        "version": VERSION,
        "outbox_id": outbox_id,
        "provider": PROVIDER,
        "state": "queued",
        "sender_binding": sender_binding,
        "recipient_binding": recipient_binding,
        "intent": {
            "outbox_id": outbox_id,
            "target": name,
            "envelope_sha256": envelope_sha,
            "envelope_bytes": len(envelope_text.encode("utf-8")),
            "created_at": _now_iso(),
        },
        "cursor": None,
        "attempts": [],
        "proof": None,
        "unresolved": False,
        "send_may_have_occurred": False,
        "replay_allowed": False,
        "reason": None,
        "created_at": _now_iso(),
        "updated_at": _now_iso(),
    }
    record["sender_binding"] = sender_binding
    record["recipient_binding"] = recipient_binding
    record["intent"] = {
        "outbox_id": outbox_id, "target": name,
        "envelope_sha256": envelope_sha,
        "envelope_bytes": len(envelope_text.encode("utf-8")),
        "created_at": _now_iso(),
    }
    record["state"] = "queued"
    record["attempts"] = []
    record["proof"] = None
    record["unresolved"] = False
    record["send_may_have_occurred"] = False
    record["replay_allowed"] = False
    record["reason"] = None
    record["draft_evidence"] = {"provider": PROVIDER, "capability": "unavailable"}
    record["updated_at"] = _now_iso()
    save_record(record)

    live = _member_snapshot(detected, name)
    changed = _identity_changed(recipient_binding, live)
    if changed:
        return _failed_result(record, changed, unresolved=False, send_may_have_occurred=False, keys=[])
    if live is None:
        return _failed_result(record, "recipient missing before send; no input sent",
                              unresolved=False, send_may_have_occurred=False, keys=[])
    status_before = str(live.get("status") or "")
    turn_before = live.get("turn")
    if (status_before not in {"idle", "done", "working"}
            or isinstance(turn_before, bool) or not isinstance(turn_before, int)):
        return _failed_result(
            record, "recipient status or turn is unreadable before send; no input sent",
            unresolved=False, send_may_have_occurred=False, keys=[],
        )
    cursor, error = _capture_cursor(recipient_binding["session_id"], sessions_dir)
    if error or cursor is None:
        return _failed_result(
            record, error or "bound Codex provider log missing; no input sent",
            unresolved=False, send_may_have_occurred=False, keys=[],
        )
    try:
        screen = detected.read(name, 120)
    except Exception as exc:
        return _failed_result(
            record, f"Codex screen could not be read before send: {type(exc).__name__}; no input sent",
            unresolved=False, send_may_have_occurred=False, keys=[],
        )
    screen_state, screen_reason = _parse_screen(screen, envelope_text, title=live.get("title"))
    if screen_state != "empty":
        reason = screen_reason or "composer is not empty before send; draft preserved"
        return _failed_result(record, reason, unresolved=False, send_may_have_occurred=False, keys=[])
    gate_error = _acquire_gate(record)
    if gate_error:
        return _failed_result(record, gate_error, unresolved=False,
                              send_may_have_occurred=False, keys=[])
    record["cursor"] = cursor
    record["state"] = "queued"
    record["updated_at"] = _now_iso()
    save_record(record)

    attempt: dict[str, Any] = {
        "id": uuid.uuid4().hex,
        "ordinal": len(record["attempts"]) + 1,
        "action": "send",
        "state": "claimed",
        "claimed_at": _now_iso(),
        "binding": recipient_binding,
        "turn": turn_before,
        "status": status_before,
        "envelope_sha256": envelope_sha,
    }
    record["attempts"].append(attempt)
    record["state"] = "submitted"
    record["unresolved"] = True
    record["send_may_have_occurred"] = True
    record["replay_allowed"] = False
    record["updated_at"] = _now_iso()
    save_record(record)

    # The final screen read and journal writes may have taken long enough
    # for the named seat to be replaced or its work state to change.
    live_before_send = _member_snapshot(detected, name)
    changed = (_identity_changed(recipient_binding, live_before_send)
               or _turn_status_changed(turn_before, status_before, live_before_send))
    if changed:
        attempt["state"] = "refused"
        attempt["result"] = changed
        _release_gate(record)
        return _failed_result(record, changed, unresolved=False,
                              send_may_have_occurred=False, keys=[])

    try:
        if status_before == "working":
            send_result = detected.send_checked(name, text, if_status="working")
        else:
            send_result = detected.send_checked(name, text)
    except host.SendNotAttempted as exc:
        attempt["state"] = "refused"
        attempt["result"] = str(exc)
        _release_gate(record)
        return _failed_result(
            record, f"Codex send not attempted: {exc}",
            unresolved=False, send_may_have_occurred=False, keys=[],
        )
    except Exception as exc:
        attempt["result"] = str(exc)
        return _failed_result(
            record, f"Codex transport raised {type(exc).__name__}; attempt preserved; no replay",
            unresolved=True, send_may_have_occurred=True, keys=[],
        )
    if (isinstance(send_result, dict)
            and (send_result.get("reason") in _UNSENT_REASONS
                 or send_result.get("reason") == "status_mismatch")):
        attempt["state"] = "refused"
        attempt["result"] = str(send_result.get("reason"))
        _release_gate(record)
        return _failed_result(
            record, f"Codex send refused: {send_result.get('reason')}; no input sent",
            unresolved=False, send_may_have_occurred=False, keys=[],
        )
    _wait_settle(clock, settle_seconds, poll_interval)
    _member_snapshot(detected, name)
    proof, error = _observe_provider(record, sessions_dir)
    if error:
        return _failed_result(record, error, unresolved=True,
                              send_may_have_occurred=True, keys=[])
    if proof:
        _event_has_proof(record, proof)
        save_record(record)
        return _delivered_result(record, [])

    try:
        screen = detected.read(name, 120)
    except Exception as exc:
        return _failed_result(
            record, f"Codex screen could not be read after paste: {type(exc).__name__}; draft preserved",
            unresolved=True, send_may_have_occurred=True, keys=[],
        )
    live_after = _member_snapshot(detected, name)
    screen_state, screen_reason = _parse_screen(screen, envelope_text, title=live_after.get("title") if live_after else None)
    if screen_state == "unusable":
        return _failed_result(record, screen_reason or "Codex screen is unusable; draft preserved",
                              unresolved=True, send_may_have_occurred=True, keys=[])
    if screen_state == "ambiguous":
        return _failed_result(record, screen_reason or "ambiguous Codex draft boundary; draft preserved",
                              unresolved=True, send_may_have_occurred=True, keys=[])
    if screen_state == "foreign":
        return _failed_result(record, screen_reason or "Codex draft differs from owned envelope; draft preserved",
                              unresolved=True, send_may_have_occurred=True, keys=[])
    if screen_state == "empty":
        deadline = clock.monotonic() + max(0.0, poll_seconds)
        proof, error = _poll_for_proof(
            detected, name, record, clock=clock, deadline=deadline,
            poll_interval=poll_interval, sessions_dir=sessions_dir,
        )
        if proof:
            _event_has_proof(record, proof)
            save_record(record)
            return _delivered_result(record, [])
        return _failed_result(
            record,
            error or "empty composer without matching Codex provider user input proof; no key pressed",
            unresolved=True, send_may_have_occurred=True, keys=[],
        )

    changed = _identity_changed(recipient_binding, live_after)
    if changed:
        return _failed_result(record, changed, unresolved=True,
                              send_may_have_occurred=True, keys=[])
    turn_error = _turn_status_changed(turn_before, status_before, live_after)
    if turn_error:
        return _failed_result(record, turn_error, unresolved=True,
                              send_may_have_occurred=True, keys=[])
    proof, error = _observe_provider(record, sessions_dir)
    if error:
        return _failed_result(record, error, unresolved=True,
                              send_may_have_occurred=True, keys=[])
    if proof:
        _event_has_proof(record, proof)
        save_record(record)
        return _delivered_result(record, [])

    # The host screen does not expose a complete input buffer or cursor proof.
    # Only a fresh provider event can resolve the attempt; never press a key
    # based on a rendered draft, even when it visually matches the envelope.
    deadline = clock.monotonic() + max(0.0, poll_seconds)
    proof, error = _poll_for_proof(
        detected, name, record, clock=clock, deadline=deadline,
        poll_interval=poll_interval, sessions_dir=sessions_dir,
    )
    if proof:
        _event_has_proof(record, proof)
        save_record(record)
        return _delivered_result(record, [])
    return _failed_result(
        record,
        error or "Codex draft proof unavailable; draft preserved; no key pressed",
        unresolved=True, send_may_have_occurred=True, keys=[],
    )


def reconcile(outbox_id: str, *, clock: Any = time, sessions_dir: Path | None = None) -> dict[str, Any] | None:
    record = load_record(outbox_id)
    if record is None:
        return None
    if record.get("state") == "delivered":
        return record
    if not has_unresolved(outbox_id):
        return record
    proof, error = _observe_provider(record, sessions_dir)
    if proof:
        _event_has_proof(record, proof)
        save_record(record)
        return record
    if error:
        record["reason"] = error
        record["updated_at"] = _now_iso()
        save_record(record)
    return record
