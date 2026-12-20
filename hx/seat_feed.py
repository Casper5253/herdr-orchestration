"""Pure, read-only extraction of user-visible seat prose and hx say statements.

This module accepts structured synthetic/provider records and explicit validated
identity inputs.  It does not open transcripts, scan provider directories, read
hc/host state, touch Jotarium, or infer identity from filenames.  Callers must
first prove team/seat/provider/session identity and pass only opaque source
locators plus already available event objects.

Known limits: the sanitizer recognizes fenced blocks, common shell commands,
patch/diff markers and simple code-line shapes, but cannot universally separate
arbitrarily disguised prose from code, and credential/private-data recognition is
only heuristic defense-in-depth.  Mixed or ambiguous content is omitted
rather than converted into feed prose.  Hash-based event keys are stable for an
immutable source generation; callers must treat rewritten transcript line
numbering as a new source generation and surface conflicts rather than silently
joining them.

Whitelisted direct shapes:

* Claude: top-level ``type=assistant`` with a timezone-aware ``timestamp`` and
  ``message.content`` consisting solely of ``{"type": "text", "text": ...}``
  blocks.  User, tool-result, tool-use, thinking and mixed-content events are
  not feed rows.
* Codex: top-level ``type=response_item`` whose payload is ``type=message``,
  ``role=assistant`` and whose content consists solely of ``output_text``
  blocks.  Session metadata, user messages, calls, outputs and reasoning are
  not feed rows.
* OpenCode: one structured message/part pair for the bound session, with
  matching message ids, parent message role ``assistant``, part type ``text``
  and epoch-millisecond ``time_created``.  User, reasoning, tool and patch
  parts are not feed rows.
* Local Devin: one agent step with a timezone-aware timestamp, nonempty
  ``message`` and no tool calls or observation results.

All other direct types are omitted with diagnostics.  ``devin-cloud`` has no
whitelisted direct shape because no durable typed local prose source is known.

Outbox rows are a separate statement channel.  A row is considered only when
its ``sender_key`` is the exact ``team__role`` key for a validated logical seat,
``sender`` is that seat name, the outgoing ``text`` exactly matches the original
body after hx say header validation, and the record is delivered or is an
accepted/swept lead report.  The destination-side ``session_id`` is retained
only as labelled provenance and is never sender-session evidence.
"""

from __future__ import annotations

import copy
import datetime as _dt
import hashlib
import json
import re
from typing import Any

VERSION = 1
SUPPORTED_PROVIDERS = {"claude", "codex", "opencode", "devin", "devin-cloud"}
_TERMINAL_KEYS = {"address", "pid", "created_ms"}
_OUTBOX_STATES = {"delivered", "accepted", "swept"}
_OUTBOX_HISTORY_STATES = {"held", "queued-busy", "accepted", "submitted", "uncertain", "cancelled", "acknowledged"}
_MAX_TEXT_CHARS = 64 * 1024
_MAX_JSON_CHARS = 1024 * 1024
_MAX_COMPONENT_CHARS = 256
_MAX_SOURCE_CHARS = 512
_SAFE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
_HC_LABEL = re.compile(r"[a-z0-9][a-z0-9-]*")

_SECRET_PATTERNS = (
    re.compile(r"(?i)\b(?:api[_-]?key|password|secret|token)\s*[:=]\s*\S+"),
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"),
    re.compile(r"\b(?:ghp|github_pat|sk_live|sk_test|pk_live|pk_test)[A-Za-z0-9_\-]*"),
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._\-]{12,}"),
)
_PRIVATE_PATH = re.compile(r"(?:/home/[^/\s]+/|/Users/[^/\s]+/|[A-Za-z]:\\Users\\)", re.IGNORECASE)
_FENCED_CODE = re.compile(r"^ {0,3}```[^\n`]*\n.*?^ {0,3}```", re.DOTALL | re.MULTILINE)
_COMMAND_LINE = re.compile(
    r"^\s*(?:[$>]\s+)?(?:git|npm|npx|pytest|python(?:3(?:\.\d+)?)?|pip|cd|ls|cat|echo|rm|cp|mv|sudo|bash|sh|powershell)(?:\s+\S.*)?$",
)
_CODE_LINE = re.compile(
    r"^\s*(?:(?:def|class|function|const|let|var|import)\b|return\s+\S|from\s+\w+\s+import\b|"
    r"if\s*\(.*\)\s*\{|for\s*\(|(?:if|for|while)\s+.*:\s*$|print\s*\(|console\.log\s*\().*"
)
_INDENTED_CODE = re.compile(r"^(?:\s{4,}|\t)\S")
_INLINE_CODE = re.compile(r"`[^`\n]+`")


def _copy(value: Any) -> Any:
    return copy.deepcopy(value)


def _nonblank(value: Any) -> str | None:
    return value if isinstance(value, str) and value.strip() and "\x00" not in value else None


def _unique_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON object key")
        result[key] = value
    return result


def _json_object(value: Any) -> dict[str, Any] | None:
    if isinstance(value, dict):
        return _copy(value)
    if not isinstance(value, str) or len(value) > _MAX_JSON_CHARS:
        return None
    try:
        parsed = json.loads(value, object_pairs_hook=_unique_json_object)
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _diagnostic(code: str, source: dict[str, Any] | None = None, reason: str | None = None) -> dict[str, Any]:
    item: dict[str, Any] = {"code": code, "reason": reason or code.replace("_", " ")}
    if source is not None:
        item["source"] = _copy(source)
    return item


def _timestamp(value: Any) -> str | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
        try:
            parsed = _dt.datetime.fromtimestamp(float(value) / 1000.0, _dt.timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
        return parsed.isoformat(timespec="microseconds").replace("+00:00", "Z")
    raw = _nonblank(value)
    if raw is None:
        return None
    try:
        parsed = _dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(_dt.timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _safe_component(value: Any) -> str | None:
    raw = _nonblank(value)
    if raw is None or len(raw) > _MAX_COMPONENT_CHARS or any(char.isspace() or char in "/\\" for char in raw):
        return None
    return raw


def _validate_binding(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError("identity binding must be an object")
    required = {"provider", "session_id", "team", "seat", "role", "terminal_generation"}
    if set(value) != required:
        raise ValueError("identity binding fields are incomplete or unknown")
    provider = value.get("provider")
    if provider not in SUPPORTED_PROVIDERS:
        raise ValueError("identity provider is unsupported")
    for field in ("session_id", "team", "seat", "role"):
        if _nonblank(value.get(field)) is None:
            raise ValueError(f"identity {field} must be a nonblank string")
    if _safe_component(value.get("session_id")) is None:
        raise ValueError("identity session_id must be a safe opaque component")
    for field in ("team", "seat", "role"):
        if not _HC_LABEL.fullmatch(value[field]):
            raise ValueError(f"identity {field} must be a valid hc label")
    terminal = value.get("terminal_generation")
    if not isinstance(terminal, dict) or set(terminal) != _TERMINAL_KEYS:
        raise ValueError("terminal generation must contain address, pid and created_ms")
    if _nonblank(terminal.get("address")) is None:
        raise ValueError("terminal address must be nonblank")
    for field in ("pid", "created_ms"):
        item = terminal.get(field)
        if isinstance(item, bool) or not isinstance(item, int) or item <= 0:
            raise ValueError(f"terminal {field} must be a positive integer")
    return _copy(value)


def _sanitize_prose(text: str) -> tuple[str | None, str, list[str], str | None]:
    """Return visible prose, completeness, warnings, and an omission code."""
    if len(text) > _MAX_TEXT_CHARS:
        return None, "complete", [], "oversize_content"
    for pattern in _SECRET_PATTERNS:
        if pattern.search(text):
            return None, "complete", [], "sensitive_like_content"
    if _PRIVATE_PATH.search(text):
        return None, "complete", [], "private_like_content"

    if text.count("```") % 2 or re.search(r"^ {0,3}~~~", text, re.MULTILINE):
        return None, "complete", [], "ambiguous_mixed_content"
    warnings: list[str] = []
    partial = False

    def _replace_fence(match: re.Match[str]) -> str:
        nonlocal partial
        partial = True
        if "code_removed" not in warnings:
            warnings.append("code_removed")
        return "\n[code omitted]\n"

    cleaned = _FENCED_CODE.sub(_replace_fence, text)
    output: list[str] = []
    for line in cleaned.splitlines():
        stripped = line.strip()
        lowered = stripped.lower()
        if (
            lowered.startswith(("diff --git", "--- a/", "+++ b/", "@@", "<tool", "tool_call", "function_call"))
            or stripped.startswith('{"command"')
        ):
            return None, "complete", [], "ambiguous_mixed_content"
        if _COMMAND_LINE.match(line) or _CODE_LINE.match(line) or _INDENTED_CODE.match(line):
            partial = True
            warning = "command_removed" if _COMMAND_LINE.match(line) else "code_removed"
            if warning not in warnings:
                warnings.append(warning)
            continue
        output.append(line)

    cleaned = "\n".join(output)
    if _INLINE_CODE.search(cleaned):
        partial = True
        if "code_removed" not in warnings:
            warnings.append("code_removed")
        cleaned = _INLINE_CODE.sub("[code omitted]", cleaned)
    if "`" in cleaned:
        return None, "complete", [], "ambiguous_mixed_content"
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    if not cleaned:
        return None, "complete", [], "no_visible_prose"
    return cleaned, "partial" if partial else "complete", warnings, None


def _opaque_source(source: dict[str, Any]) -> bool:
    path = source.get("path")
    locator = source.get("locator")
    if (not isinstance(path, str) or not isinstance(locator, str)
            or len(path) > _MAX_SOURCE_CHARS or len(locator) > _MAX_SOURCE_CHARS):
        return False
    for label in (path, locator):
        if (label.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:[\\/]", label)
                or _PRIVATE_PATH.search(label) or any(part == ".." for part in re.split(r"[/\\]+", label))):
            return False
    return True


def _payload_session_conflict(payload: dict[str, Any], binding: dict[str, Any]) -> bool:
    if any(
        payload.get(key) is not None and payload.get(key) != binding["session_id"]
        for key in ("session_id", "sessionId")
    ):
        return True
    return any(
        payload.get(field) is not None and payload.get(field) != binding[field]
        for field in ("team", "seat", "provider")
    )


def _parse_claude(payload: Any, binding: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {"status": "diagnostic", "code": "malformed_event"}
    if payload.get("type") in {"user", "tool_result"}:
        return {"status": "skip"}
    if payload.get("type") != "assistant":
        return {"status": "diagnostic", "code": "unexpected_event_type"}
    if _payload_session_conflict(payload, binding):
        return {"status": "diagnostic", "code": "contradictory_metadata"}
    timestamp = _timestamp(payload.get("timestamp"))
    if timestamp is None:
        return {"status": "diagnostic", "code": "invalid_timestamp"}
    message = payload.get("message")
    if isinstance(message, dict) and message.get("role") not in (None, "assistant"):
        return {"status": "diagnostic", "code": "contradictory_metadata"}
    content = message.get("content") if isinstance(message, dict) else None
    if not isinstance(content, list):
        return {"status": "diagnostic", "code": "malformed_event"}
    texts: list[str] = []
    nonvisible = False
    for block in content:
        if not isinstance(block, dict):
            return {"status": "diagnostic", "code": "malformed_event"}
        if (block.get("type") == "text" and isinstance(block.get("text"), str)
                and set(block) <= {"type", "text"}):
            texts.append(block["text"])
        else:
            nonvisible = True
    if nonvisible:
        return {"status": "diagnostic", "code": "mixed_or_nonvisible_content"}
    if not texts:
        return {"status": "skip"}
    return {"status": "row", "text": "\n".join(texts), "timestamp": timestamp, "schema": "claude_assistant_text"}


def _parse_codex(payload: Any, binding: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {"status": "diagnostic", "code": "malformed_event"}
    outer_type = payload.get("type")
    body = payload.get("payload") if isinstance(payload.get("payload"), dict) else {}
    if _payload_session_conflict(payload, binding) or _payload_session_conflict(body, binding):
        return {"status": "diagnostic", "code": "contradictory_metadata"}
    if outer_type == "session_meta":
        if body.get("id") != binding["session_id"]:
            return {"status": "diagnostic", "code": "contradictory_metadata"}
        return {"status": "skip"}
    if outer_type == "event_msg" and body.get("type") == "user_message":
        return {"status": "skip"}
    if outer_type != "response_item":
        return {"status": "diagnostic", "code": "unexpected_event_type"}
    if body.get("type") in {"function_call", "custom_tool_call", "function_call_output", "reasoning"}:
        return {"status": "skip"}
    if body.get("type") != "message":
        return {"status": "diagnostic", "code": "unexpected_event_type"}
    if body.get("role") == "user":
        return {"status": "skip"}
    if body.get("role") != "assistant":
        return {"status": "diagnostic", "code": "malformed_event"}
    timestamp = _timestamp(payload.get("timestamp"))
    if timestamp is None:
        return {"status": "diagnostic", "code": "invalid_timestamp"}
    content = body.get("content")
    if not isinstance(content, list):
        return {"status": "diagnostic", "code": "malformed_event"}
    texts: list[str] = []
    nonvisible = False
    for block in content:
        if not isinstance(block, dict):
            return {"status": "diagnostic", "code": "malformed_event"}
        if (block.get("type") == "output_text" and isinstance(block.get("text"), str)
                and set(block) <= {"type", "text", "annotations"}
                and block.get("annotations", []) == []):
            texts.append(block["text"])
        else:
            nonvisible = True
    if nonvisible:
        return {"status": "diagnostic", "code": "mixed_or_nonvisible_content"}
    if not texts:
        return {"status": "skip"}
    return {"status": "row", "text": "\n".join(texts), "timestamp": timestamp, "schema": "codex_assistant_message"}


def _parse_opencode(payload: Any, binding: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {"status": "diagnostic", "code": "malformed_event"}
    message = payload.get("message")
    part_row = payload.get("part")
    if not isinstance(message, dict) or not isinstance(part_row, dict):
        return {"status": "diagnostic", "code": "malformed_event"}
    if message.get("session_id") != binding["session_id"] or part_row.get("session_id") != binding["session_id"]:
        return {"status": "diagnostic", "code": "contradictory_metadata"}
    message_id = _safe_component(message.get("id"))
    if message_id is None or part_row.get("message_id") != message_id:
        return {"status": "diagnostic", "code": "contradictory_metadata"}
    message_data = _json_object(message.get("data"))
    part_data = _json_object(part_row.get("data"))
    if message_data is None or part_data is None:
        return {"status": "diagnostic", "code": "malformed_event"}
    role = message_data.get("role")
    part_type = part_data.get("type")
    if role == "user" or part_type in {"tool", "patch", "reasoning"}:
        return {"status": "skip"}
    if role != "assistant":
        return {"status": "diagnostic", "code": "malformed_event"}
    if part_type != "text":
        return {"status": "diagnostic", "code": "unexpected_event_type"}
    raw_time = part_row.get("time_created")
    timestamp = _timestamp(raw_time) if isinstance(raw_time, int) and not isinstance(raw_time, bool) else None
    text = part_data.get("text")
    part_id = _safe_component(part_data.get("id"))
    rowid = part_row.get("rowid")
    if part_id is None and isinstance(rowid, int) and not isinstance(rowid, bool) and rowid > 0:
        part_id = f"row:{rowid}"
    if timestamp is None:
        return {"status": "diagnostic", "code": "invalid_timestamp"}
    if not isinstance(text, str) or part_id is None:
        return {"status": "diagnostic", "code": "malformed_event"}
    return {
        "status": "row",
        "text": text,
        "timestamp": timestamp,
        "native_id": f"{len(message_id)}:{message_id}:{len(part_id)}:{part_id}",
        "schema": "opencode_assistant_text_part",
    }


def _parse_devin(payload: Any, binding: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {"status": "diagnostic", "code": "malformed_event"}
    if _payload_session_conflict(payload, binding):
        return {"status": "diagnostic", "code": "contradictory_metadata"}
    if payload.get("source") in {"user", "tool", "observation"}:
        return {"status": "skip"}
    if payload.get("source") != "agent":
        return {"status": "diagnostic", "code": "unexpected_event_type"}
    observation = payload.get("observation")
    results = observation.get("results") if isinstance(observation, dict) else None
    if payload.get("tool_calls") or results:
        return {"status": "diagnostic", "code": "mixed_or_nonvisible_content"}
    timestamp = _timestamp(payload.get("timestamp"))
    text = payload.get("message")
    if timestamp is None:
        return {"status": "diagnostic", "code": "invalid_timestamp"}
    if not isinstance(text, str) or not text.strip():
        return {"status": "skip"}
    return {"status": "row", "text": text, "timestamp": timestamp, "schema": "local_devin_agent_message"}


def _parse_direct_payload(provider: str, payload: Any, binding: dict[str, Any]) -> dict[str, Any]:
    if provider == "claude":
        return _parse_claude(payload, binding)
    if provider == "codex":
        return _parse_codex(payload, binding)
    if provider == "opencode":
        return _parse_opencode(payload, binding)
    if provider == "devin":
        return _parse_devin(payload, binding)
    return {"status": "diagnostic", "code": "cloud_visibility_unknown"}


def _stable_direct_id(provider: str, team: str, session: str, timestamp: str,
                      sequence: int, text: str, native_id: str | None,
                      source: dict[str, Any]) -> str:
    if provider == "opencode" and native_id:
        token = native_id
    else:
        material = "\x1f".join((
            provider, team, session, timestamp, str(sequence), text,
            str(source.get("path")), str(source.get("locator")),
        ))
        token = hashlib.sha256(material.encode("utf-8")).hexdigest()[:24]
    return f"{provider}:{team}:{session}:{token}"


def _direct_row(record: Any, bindings: dict[tuple[str, str, str], dict[str, Any]]) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    if not isinstance(record, dict):
        return None, [_diagnostic("malformed_event")]
    source = record.get("source") if isinstance(record.get("source"), dict) else None
    if source is None or _nonblank(source.get("path")) is None or _nonblank(source.get("locator")) is None:
        return None, [_diagnostic("malformed_event")]
    if not _opaque_source(source):
        return None, [_diagnostic("private_like_source", reason="source label is not an opaque relative locator")]
    envelope_required = {"provider", "session_id", "team", "seat", "role", "sequence", "source", "event"}
    if any(field not in record for field in envelope_required):
        return None, [_diagnostic("malformed_event", source)]
    provider = record.get("provider")
    session = record.get("session_id")
    team = record.get("team")
    key = (provider, team, session) if all(isinstance(item, str) for item in (provider, team, session)) else None
    binding = bindings.get(key) if key else None
    if binding is None:
        return None, [_diagnostic("identity_mismatch", source)]
    if (record.get("seat") != binding["seat"] or record.get("role") != binding["role"]):
        return None, [_diagnostic("identity_mismatch", source)]
    terminal = record.get("terminal_generation")
    if terminal is not None and terminal != binding["terminal_generation"]:
        return None, [_diagnostic("identity_mismatch", source)]
    sequence = record.get("sequence")
    if isinstance(sequence, bool) or not isinstance(sequence, int) or sequence <= 0:
        return None, [_diagnostic("malformed_event", source)]
    if binding["provider"] == "devin-cloud":
        return None, [_diagnostic("cloud_visibility_unknown", source, "unstructured cloud output is not typed prose")]

    parsed = _parse_direct_payload(binding["provider"], record.get("event"), binding)
    status = parsed.get("status")
    if status == "skip":
        return None, []
    if status != "row":
        return None, [_diagnostic(parsed.get("code", "malformed_event"), source)]

    text, completeness, warnings, omission = _sanitize_prose(parsed["text"])
    if text is None:
        return None, [_diagnostic(omission or "no_visible_prose", source)]
    event_id = _stable_direct_id(
        binding["provider"], binding["team"], binding["session_id"], parsed["timestamp"],
        sequence, text, parsed.get("native_id"), source,
    )
    row = {
        "version": VERSION,
        "event_id": event_id,
        "provider": binding["provider"],
        "session_id": binding["session_id"],
        "team": binding["team"],
        "seat": binding["seat"],
        "role": binding["role"],
        "terminal_generation": _copy(binding["terminal_generation"]),
        "timestamp": parsed["timestamp"],
        "sequence": sequence,
        "kind": "assistant_text",
        "text": text,
        "sender_session_binding": "exact",
        "completeness": completeness,
        "source": _copy(source),
        "warnings": warnings,
        "provenance": {"channel": "direct_transcript", "schema": parsed["schema"]},
        "_source_content_sha256": hashlib.sha256(parsed["text"].encode("utf-8")).hexdigest(),
    }
    return row, []


def _validate_outbox_id(value: Any) -> str | None:
    raw = _nonblank(value)
    if raw is None or len(raw) > _MAX_COMPONENT_CHARS or not _SAFE_ID.fullmatch(raw):
        return None
    return raw


def _outbox_row(record: Any, bindings: list[dict[str, Any]]) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    if not isinstance(record, dict):
        return None, [_diagnostic("malformed_outbox_record")]
    record_id = _validate_outbox_id(record.get("id"))
    sender = record.get("sender")
    sender_key = record.get("sender_key")
    if record_id is None or sender_key is None or not isinstance(sender_key, str) or "__" not in sender_key:
        return None, [_diagnostic("malformed_outbox_record")]
    team, key_role = sender_key.split("__", 1)
    if (not _HC_LABEL.fullmatch(team) or not _HC_LABEL.fullmatch(key_role)
            or not isinstance(sender, str) or not _HC_LABEL.fullmatch(sender)):
        return None, [_diagnostic("malformed_outbox_record")]
    candidates = [
        binding for binding in bindings
        if binding["team"] == team
        and binding["seat"] == sender
        and binding["role"] == key_role
    ]
    logical = {
        (binding["team"], binding["seat"], binding["role"], binding["provider"])
        for binding in candidates
    }
    if len(candidates) < 1 or len(logical) != 1:
        return None, [_diagnostic("outbox_identity_mismatch")]
    binding = candidates[0]
    if record.get("unverified_sender") is not None:
        return None, [_diagnostic("outbox_identity_mismatch")]
    state = record.get("state")
    body = record.get("body")
    text = record.get("text")
    if state not in _OUTBOX_STATES:
        return None, [_diagnostic("unconfirmed_outbox_state")]
    if state == "delivered" and record.get("delivered") is not True:
        return None, [_diagnostic("contradictory_outbox_state")]
    if state != "delivered" and record.get("delivered") is True:
        return None, [_diagnostic("contradictory_outbox_state")]
    if not isinstance(body, str) or not isinstance(text, str) or not body.strip() or not text.strip():
        return None, [_diagnostic("contradictory_outbox_text")]
    if body.startswith("[team"):
        header = body.split("]", 1)[0]
        if "]" not in body or not header.endswith(f"from {sender}"):
            return None, [_diagnostic("outbox_identity_mismatch")]
    expected_text = body if body.startswith("[team") else f"[team from {sender}] {body}"
    if text != expected_text:
        return None, [_diagnostic("contradictory_outbox_text")]
    if state in {"accepted", "swept"} and not body.startswith("[team report from"):
        return None, [_diagnostic("unconfirmed_outbox_state")]
    history = record.get("history")
    if not isinstance(history, list) or not history:
        return None, [_diagnostic("malformed_outbox_record")]
    for entry in history:
        if (not isinstance(entry, dict) or entry.get("state") not in _OUTBOX_HISTORY_STATES
                or _timestamp(entry.get("at")) is None):
            return None, [_diagnostic("malformed_outbox_record")]
    created = _timestamp(record.get("created_at"))
    updated = _timestamp(record.get("updated_at"))
    target = _nonblank(record.get("target"))
    if created is None or updated is None or target is None or not _HC_LABEL.fullmatch(target):
        return None, [_diagnostic("malformed_outbox_record")]
    if updated < created:
        return None, [_diagnostic("contradictory_outbox_state")]
    delivered_at = _timestamp(record.get("delivered_at"))
    if state == "delivered" and (delivered_at is None or delivered_at < created or delivered_at > updated):
        return None, [_diagnostic("contradictory_outbox_state")]
    clean, completeness, warnings, omission = _sanitize_prose(text)
    if clean is None:
        return None, [_diagnostic(omission or "no_visible_prose")]
    delivery = "delivered" if state == "delivered" else "accepted_report" if state == "accepted" else "swept_report"
    row = {
        "version": VERSION,
        "event_id": f"hxsay:{team}:{sender_key}:{record_id}",
        "provider": binding["provider"],
        "session_id": None,
        "team": binding["team"],
        "seat": binding["seat"],
        "role": binding["role"],
        "terminal_generation": None,
        "timestamp": created,
        "sequence": 0,
        "kind": "delivery_statement",
        "text": clean,
        "sender_session_binding": "unproven",
        "completeness": completeness,
        "source": {"path": "hx-outbox", "locator": f"{sender_key}:{record_id}"},
        "warnings": warnings,
        "_source_content_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "provenance": {
            "channel": "hx_say_outbox",
            "delivery": delivery,
            "target": target,
            "destination_session_id": record.get("session_id") if isinstance(record.get("session_id"), str) else None,
        },
    }
    return row, []


def _row_fingerprint(row: dict[str, Any]) -> str:
    return json.dumps(row, sort_keys=True, separators=(",", ":"))


def _locator_key(row: dict[str, Any]) -> tuple[Any, ...]:
    source = row.get("source") or {}
    return (
        row.get("provider"), row.get("team"), row.get("session_id"),
        source.get("path"), source.get("locator"), row.get("kind"),
    )


def _content_shape(row: dict[str, Any]) -> str:
    shaped = _copy(row)
    shaped.pop("source", None)
    shaped.pop("sequence", None)
    return json.dumps(shaped, sort_keys=True, separators=(",", ":"))


def _progressed_delivery(existing: dict[str, Any], row: dict[str, Any]) -> dict[str, Any] | None:
    first = (existing.get("provenance") or {}).get("delivery")
    second = (row.get("provenance") or {}).get("delivery")
    pair = {first, second}
    if "accepted_report" not in pair or len(pair) != 2:
        return None
    terminal = "delivered" if "delivered" in pair else "swept_report" if "swept_report" in pair else None
    if terminal is None:
        return None
    return row if second == terminal else existing


def _statement_shape(row: dict[str, Any]) -> str:
    shaped = _copy(row)
    provenance = shaped.get("provenance")
    if isinstance(provenance, dict):
        provenance.pop("delivery", None)
    return json.dumps(shaped, sort_keys=True, separators=(",", ":"))


def _merge_rows(candidates: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int]:
    by_event: dict[str, dict[str, Any]] = {}
    by_locator: dict[tuple[Any, ...], dict[str, Any]] = {}
    conflict_events: set[str] = set()
    conflict_locators: set[tuple[Any, ...]] = set()
    duplicates = 0
    for row in candidates:
        fingerprint = _row_fingerprint(row)
        event_id = row["event_id"]
        locator = _locator_key(row)
        existing = by_event.get(event_id)
        if existing is not None:
            if _row_fingerprint(existing) == fingerprint or _content_shape(existing) == _content_shape(row):
                duplicates += 1
                continue
            if (existing.get("kind") == row.get("kind") == "delivery_statement"
                    and _statement_shape(existing) == _statement_shape(row)):
                progressed = _progressed_delivery(existing, row)
                if progressed is not None:
                    by_event[event_id] = progressed
                    by_locator[locator] = progressed
                    continue
            conflict_events.add(event_id)
        prior = by_locator.get(locator)
        if (prior is not None and
                (prior.get("sequence") != row.get("sequence") or _content_shape(prior) != _content_shape(row))):
            conflict_locators.add(locator)
        by_event.setdefault(event_id, row)
        by_locator.setdefault(locator, row)

    rows = [
        row for row in by_event.values()
        if row["event_id"] not in conflict_events and _locator_key(row) not in conflict_locators
    ]
    for row in rows:
        row.pop("_source_content_sha256", None)
    diagnostics = []
    for event_id in sorted(conflict_events):
        diagnostics.append(_diagnostic("conflicting_source_content", reason="same event identity has differing content"))
    for locator in sorted(conflict_locators, key=repr):
        diagnostics.append(_diagnostic(
            "conflicting_source_content",
            {"path": locator[3], "locator": locator[4]},
            "same source locator has differing content",
        ))
    rows.sort(key=lambda row: (
        row["timestamp"], row["provider"], row.get("session_id") or "",
        row["sequence"], row["event_id"],
    ))
    return rows, diagnostics, duplicates


def extract_seat_feed(records: list[dict[str, Any]], identities: list[dict[str, Any]],
                      *, outbox_records: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Extract deterministic feed rows from structured records.

    ``records`` are direct provider event envelopes.  ``identities`` are explicit
    positive seat/session bindings; replacement sessions are separate bindings.
    ``outbox_records`` are durable hx say records and never use their recorded
    destination session as sender-session proof.
    """
    validated = [_validate_binding(item) for item in identities]
    binding_map: dict[tuple[str, str, str], dict[str, Any]] = {}
    for binding in validated:
        key = (binding["provider"], binding["team"], binding["session_id"])
        if key in binding_map:
            raise ValueError("duplicate identity binding")
        binding_map[key] = binding

    candidates: list[dict[str, Any]] = []
    diagnostics: list[dict[str, Any]] = []
    for record in records or []:
        row, issues = _direct_row(record, binding_map)
        if row is not None:
            candidates.append(row)
        diagnostics.extend(issues)
    for record in outbox_records or []:
        row, issues = _outbox_row(record, validated)
        if row is not None:
            candidates.append(row)
        diagnostics.extend(issues)

    rows, merge_diagnostics, duplicates = _merge_rows(candidates)
    diagnostics.extend(merge_diagnostics)
    diagnostics.sort(key=lambda item: json.dumps(item, sort_keys=True, separators=(",", ":")))
    coverage = []
    if any(binding["provider"] == "devin-cloud" for binding in validated):
        coverage.append({
            "channel": "direct_transcript",
            "provider": "devin-cloud",
            "state": "unknown",
            "reason": "no durable typed local prose source",
        })
    return {
        "version": VERSION,
        "rows": rows,
        "diagnostics": diagnostics,
        "coverage": coverage,
        "duplicates": duplicates,
    }
