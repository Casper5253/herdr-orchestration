"""Pure extraction of visible seat prose and durable hx say statements.

The caller must prove team/seat/provider/session identity before invoking this
module and must provide structured event objects plus opaque source locators.
This file performs no host, filesystem, provider, Jotarium, board, or CLI I/O.
It is deliberately conservative: unknown structure is a diagnostic, mixed or
ambiguous content is omitted, and Devin Cloud stdout is never typed prose.

The sanitizer knows common fences, commands, patches, and simple code shapes,
but cannot universally distinguish disguised prose, code, credentials, or
private data. Hash-based direct event keys are meaningful only for one immutable
source generation; rewritten numbering must be treated as a new generation by
the future integrating reader.
"""

from __future__ import annotations

import copy
import datetime as dt
import hashlib
import json
import re
from typing import Any

VERSION = 1
PROVIDERS = {"claude", "codex", "opencode", "devin", "devin-cloud"}
MAX_TEXT = 64 * 1024
MAX_LABEL = 256

LABEL = re.compile(r"[a-z0-9][a-z0-9-]*")
OBJECT_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
PRIVATE_PATH = re.compile(r"(?:/home/[^/\s]+/|/root/|/Users/[^/\s]+/|[A-Za-z]:\\Users\\)", re.IGNORECASE)
SECRET = re.compile(
    r"(?i)(?:\b(?:api[ _-]?key|password|secret|token)\s*[:=]\s*\S+|"
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----|"
    r"\b(?:ghp|github_pat|sk_live|sk_test|pk_live|pk_test)[A-Za-z0-9_-]*|"
    r"\bBearer\s+[A-Za-z0-9._-]{12,})"
)
FENCE = re.compile(r"^ {0,3}```[^\n`]*\n.*?^ {0,3}```", re.MULTILINE | re.DOTALL)
COMMAND = re.compile(
    r"^\s*(?:[$>]\s+)?(?:git|npm|npx|pytest|python(?:3(?:\.\d+)?)?|pip|cd|ls|cat|echo|rm|cp|mv|sudo|bash|sh|powershell)(?:\s+\S.*)?$"
)
CODE = re.compile(
    r"^\s*(?:(?:def|class|function|const|let|var|import)\b|return\s+\S|from\s+\w+\s+import\b|"
    r"if\s*\(.*\)\s*\{|for\s*\(|(?:if|for|while)\s+.*:\s*$|print\s*\(|console\.log\s*\().*"
)
INDENTED = re.compile(r"^(?:\s{4,}|\t)\S")
INLINE_CODE = re.compile(r"`[^`\n]+`")


def issue(code: str, source: dict[str, Any] | None = None) -> dict[str, Any]:
    result: dict[str, Any] = {"code": code, "reason": code.replace("_", " ")}
    if source is not None:
        result["source"] = copy.deepcopy(source)
    return result


def clean_stamp(value: Any) -> str | None:
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        try:
            moment = dt.datetime.fromtimestamp(value / 1000, dt.timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
        return moment.isoformat(timespec="microseconds").replace("+00:00", "Z")
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        return None
    try:
        moment = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        return None
    try:
        moment = moment.astimezone(dt.timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None
    return moment.isoformat(timespec="microseconds").replace("+00:00", "Z")


def clean_iso_stamp(value: Any) -> str | None:
    return clean_stamp(value) if isinstance(value, str) else None


def safe_token(value: Any, *, hc_label: bool = False) -> str | None:
    if not isinstance(value, str) or not value.strip() or "\x00" in value or len(value) > MAX_LABEL:
        return None
    if any(char.isspace() or char in "/\\" for char in value):
        return None
    if hc_label and not LABEL.fullmatch(value):
        return None
    return value


def valid_identity(value: Any) -> dict[str, Any]:
    wanted = {"provider", "session_id", "team", "seat", "role", "terminal_generation"}
    if not isinstance(value, dict) or set(value) != wanted:
        raise ValueError("identity binding requires exactly the validated binding fields")
    provider = value.get("provider")
    if not isinstance(provider, str) or provider not in PROVIDERS:
        raise ValueError("unsupported identity provider")
    if safe_token(value.get("session_id")) is None or not OBJECT_ID.fullmatch(value["session_id"]):
        raise ValueError("unsafe or missing session id")
    for field in ("team", "seat", "role"):
        if safe_token(value.get(field), hc_label=True) is None:
            raise ValueError(f"invalid identity {field}")
    terminal = value.get("terminal_generation")
    if not isinstance(terminal, dict) or set(terminal) != {"address", "pid", "created_ms"}:
        raise ValueError("terminal generation must be exact")
    if safe_token(terminal.get("address")) is None:
        raise ValueError("invalid terminal address")
    for field in ("pid", "created_ms"):
        if isinstance(terminal.get(field), bool) or not isinstance(terminal.get(field), int) or terminal[field] <= 0:
            raise ValueError("terminal generation values must be positive integers")
    return copy.deepcopy(value)


def opaque_source(source: Any) -> dict[str, str] | None:
    if not isinstance(source, dict):
        return None
    path = source.get("path")
    locator = source.get("locator")
    if not isinstance(path, str) or not isinstance(locator, str) or not path.strip() or not locator.strip():
        return None
    if len(path) > 512 or len(locator) > 512 or "\x00" in path or "\x00" in locator:
        return None
    for label in (path, locator):
        if (not all(char.isprintable() for char in label)
                or label.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:[\\/]", label)
                or SECRET.search(label) or PRIVATE_PATH.search(label)
                or ".." in re.split(r"[/\\]+", label)):
            return None
    return {"path": path, "locator": locator}


def sanitize(text: str) -> tuple[str | None, str, list[str], str | None]:
    if len(text) > MAX_TEXT:
        return None, "complete", [], "oversize_content"
    if SECRET.search(text):
        return None, "complete", [], "sensitive_like_content"
    if PRIVATE_PATH.search(text):
        return None, "complete", [], "private_like_content"
    if text.count("```") % 2 or re.search(r"^ {0,3}~~~", text, re.MULTILINE):
        return None, "complete", [], "ambiguous_content"

    warnings: list[str] = []
    partial = False

    def fence_removed(_match: re.Match[str]) -> str:
        nonlocal partial
        partial = True
        if "code_removed" not in warnings:
            warnings.append("code_removed")
        return "\n[code omitted]\n"

    kept: list[str] = []
    for line in FENCE.sub(fence_removed, text).splitlines():
        stripped = line.strip()
        lower = stripped.lower()
        if lower.startswith(("diff --git", "--- a/", "+++ b/", "@@", "<tool", "tool_call", "function_call")) or stripped.startswith('{"command"'):
            return None, "complete", [], "ambiguous_content"
        if COMMAND.match(line) or CODE.match(line) or INDENTED.match(line):
            partial = True
            warning = "command_removed" if COMMAND.match(line) else "code_removed"
            if warning not in warnings:
                warnings.append(warning)
            continue
        kept.append(line)

    visible = "\n".join(kept)
    if INLINE_CODE.search(visible):
        partial = True
        if "code_removed" not in warnings:
            warnings.append("code_removed")
        visible = INLINE_CODE.sub("[code omitted]", visible)
    if "`" in visible:
        return None, "complete", [], "ambiguous_content"
    visible = re.sub(r"\n{3,}", "\n\n", visible).strip()
    if not visible:
        return None, "complete", [], "no_visible_prose"
    return visible, "partial" if partial else "complete", warnings, None


def payload_conflicts(payload: dict[str, Any], binding: dict[str, Any]) -> bool:
    for key in ("session_id", "sessionId", "sessionID"):
        if payload.get(key) is not None and payload.get(key) != binding["session_id"]:
            return True
    owner_keys = ("team", "seat", "provider")
    for key in owner_keys:
        if payload.get(key) is not None and payload.get(key) != binding[key]:
            return True
    if any(key in payload for key in owner_keys) and payload.get("role") is not None and payload.get("role") != binding["role"]:
        return True
    return False


def parse_claude(event: Any, binding: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(event, dict):
        return {"state": "bad", "code": "malformed_event"}
    event_type = event.get("type")
    if not isinstance(event_type, str):
        return {"state": "bad", "code": "malformed_event"}
    if event_type in {"user", "tool_result"}:
        return {"state": "exclude"}
    if event_type != "assistant":
        return {"state": "bad", "code": "unexpected_type"}
    if payload_conflicts(event, binding):
        return {"state": "bad", "code": "contradictory_metadata"}
    stamp = clean_iso_stamp(event.get("timestamp"))
    if stamp is None:
        return {"state": "bad", "code": "invalid_timestamp"}
    message = event.get("message")
    if not isinstance(message, dict) or message.get("role") not in (None, "assistant"):
        return {"state": "bad", "code": "contradictory_metadata"}
    if payload_conflicts(message, binding):
        return {"state": "bad", "code": "contradictory_metadata"}
    content = message.get("content")
    if not isinstance(content, list):
        return {"state": "bad", "code": "malformed_event"}
    parts: list[str] = []
    for block in content:
        if not isinstance(block, dict):
            return {"state": "bad", "code": "malformed_event"}
        if block.get("type") == "text" and isinstance(block.get("text"), str) and set(block) <= {"type", "text"}:
            parts.append(block["text"])
        else:
            return {"state": "bad", "code": "mixed_content"}
    if not parts:
        return {"state": "exclude"}
    return {"state": "ok", "text": "\n".join(parts), "timestamp": stamp, "schema": "claude_assistant_text"}


def parse_codex(event: Any, binding: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(event, dict):
        return {"state": "bad", "code": "malformed_event"}
    body = event.get("payload") if isinstance(event.get("payload"), dict) else {}
    if payload_conflicts(event, binding) or payload_conflicts(body, binding):
        return {"state": "bad", "code": "contradictory_metadata"}
    outer = event.get("type")
    if not isinstance(outer, str):
        return {"state": "bad", "code": "malformed_event"}
    if outer == "session_meta":
        if body.get("id") != binding["session_id"]:
            return {"state": "bad", "code": "contradictory_metadata"}
        return {"state": "exclude"}
    if outer == "event_msg" and body.get("type") == "user_message":
        return {"state": "exclude"}
    if outer != "response_item":
        return {"state": "bad", "code": "unexpected_type"}
    body_type = body.get("type")
    if not isinstance(body_type, str):
        return {"state": "bad", "code": "malformed_event"}
    if body_type in {"function_call", "custom_tool_call", "function_call_output", "reasoning"}:
        return {"state": "exclude"}
    if body_type != "message":
        return {"state": "bad", "code": "unexpected_type"}
    if body.get("role") == "user":
        return {"state": "exclude"}
    if body.get("role") != "assistant":
        return {"state": "bad", "code": "malformed_event"}
    stamp = clean_iso_stamp(event.get("timestamp"))
    if stamp is None:
        return {"state": "bad", "code": "invalid_timestamp"}
    content = body.get("content")
    if not isinstance(content, list):
        return {"state": "bad", "code": "malformed_event"}
    parts = []
    for block in content:
        if not isinstance(block, dict):
            return {"state": "bad", "code": "malformed_event"}
        if (block.get("type") == "output_text" and isinstance(block.get("text"), str)
                and set(block) <= {"type", "text", "annotations"} and block.get("annotations", []) == []):
            parts.append(block["text"])
        else:
            return {"state": "bad", "code": "mixed_content"}
    if not parts:
        return {"state": "exclude"}
    return {"state": "ok", "text": "\n".join(parts), "timestamp": stamp, "schema": "codex_assistant_message"}


def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate object key")
        result[key] = value
    return result


def object_data(value: Any) -> dict[str, Any] | None:
    if isinstance(value, dict):
        return copy.deepcopy(value)
    if not isinstance(value, str) or len(value) > 1024 * 1024:
        return None
    try:
        parsed = json.loads(value, object_pairs_hook=unique_object)
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def parse_opencode(event: Any, binding: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(event, dict):
        return {"state": "bad", "code": "malformed_event"}
    message = event.get("message")
    part = event.get("part")
    if not isinstance(message, dict) or not isinstance(part, dict):
        return {"state": "bad", "code": "malformed_event"}
    if (payload_conflicts(event, binding) or payload_conflicts(message, binding)
            or payload_conflicts(part, binding)):
        return {"state": "bad", "code": "contradictory_metadata"}
    if message.get("session_id") != binding["session_id"] or part.get("session_id") != binding["session_id"]:
        return {"state": "bad", "code": "contradictory_metadata"}
    message_id = safe_token(message.get("id"))
    if message_id is None or not OBJECT_ID.fullmatch(message_id) or part.get("message_id") != message_id:
        return {"state": "bad", "code": "contradictory_metadata"}
    message_data = object_data(message.get("data"))
    part_data = object_data(part.get("data"))
    if message_data is None or part_data is None:
        return {"state": "bad", "code": "malformed_event"}
    if payload_conflicts(message_data, binding) or payload_conflicts(part_data, binding):
        return {"state": "bad", "code": "contradictory_metadata"}
    nested_message_refs = [part_data.get(key) for key in ("messageID", "messageId") if key in part_data]
    if any(ref != message_id for ref in nested_message_refs):
        return {"state": "bad", "code": "contradictory_metadata"}
    if "id" in message_data and message_data.get("id") != message_id:
        return {"state": "bad", "code": "contradictory_metadata"}
    role = message_data.get("role")
    kind = part_data.get("type")
    if not isinstance(role, str) or not isinstance(kind, str):
        return {"state": "bad", "code": "malformed_event"}
    if role == "user" or kind in {"tool", "patch", "reasoning"}:
        return {"state": "exclude"}
    if role != "assistant":
        return {"state": "bad", "code": "malformed_event"}
    if kind != "text":
        return {"state": "bad", "code": "unexpected_type"}
    raw_stamp = part.get("time_created")
    stamp = clean_stamp(raw_stamp) if isinstance(raw_stamp, int) and not isinstance(raw_stamp, bool) else None
    if stamp is None:
        return {"state": "bad", "code": "invalid_timestamp"}
    text = part_data.get("text")
    raw_part_id = part_data.get("id")
    rowid = part.get("rowid")
    if raw_part_id is None and isinstance(rowid, int) and not isinstance(rowid, bool) and rowid > 0:
        part_id = f"row-{rowid}"
    else:
        part_id = safe_token(raw_part_id)
    if not isinstance(text, str) or part_id is None or not OBJECT_ID.fullmatch(part_id):
        return {"state": "bad", "code": "malformed_event"}
    return {
        "state": "ok",
        "text": text,
        "timestamp": stamp,
        "native": f"native:{message_id}:{part_id}",
        "schema": "opencode_assistant_text_part",
    }


def parse_devin(event: Any, binding: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(event, dict):
        return {"state": "bad", "code": "malformed_event"}
    if payload_conflicts(event, binding):
        return {"state": "bad", "code": "contradictory_metadata"}
    source_type = event.get("source")
    if not isinstance(source_type, str):
        return {"state": "bad", "code": "malformed_event"}
    if source_type in {"user", "tool", "observation"}:
        return {"state": "exclude"}
    if source_type != "agent":
        return {"state": "bad", "code": "unexpected_type"}
    calls = event.get("tool_calls")
    if calls is not None and not isinstance(calls, list):
        return {"state": "bad", "code": "malformed_event"}
    observation = event.get("observation")
    if observation is not None and not isinstance(observation, dict):
        return {"state": "bad", "code": "malformed_event"}
    results = observation.get("results") if isinstance(observation, dict) else None
    if results is not None and not isinstance(results, list):
        return {"state": "bad", "code": "malformed_event"}
    if calls or results:
        return {"state": "bad", "code": "mixed_content"}
    stamp = clean_iso_stamp(event.get("timestamp"))
    if stamp is None:
        return {"state": "bad", "code": "invalid_timestamp"}
    text = event.get("message")
    if not isinstance(text, str) or not text.strip():
        return {"state": "exclude"}
    return {"state": "ok", "text": text, "timestamp": stamp, "schema": "local_devin_agent_message"}


def parse_direct(provider: str, event: Any, binding: dict[str, Any]) -> dict[str, Any]:
    if provider == "claude":
        return parse_claude(event, binding)
    if provider == "codex":
        return parse_codex(event, binding)
    if provider == "opencode":
        return parse_opencode(event, binding)
    if provider == "devin":
        return parse_devin(event, binding)
    return {"state": "bad", "code": "cloud_visibility_unknown"}


def direct_row(record: Any, bindings: dict[tuple[str, str, str], dict[str, Any]]) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    if not isinstance(record, dict):
        return None, [issue("malformed_event")]
    source = opaque_source(record.get("source"))
    if source is None:
        return None, [issue("malformed_event")]
    required = {"provider", "session_id", "team", "seat", "role", "sequence", "terminal_generation", "source", "event"}
    if any(field not in record for field in required):
        return None, [issue("malformed_event", source)]
    key = (record.get("provider"), record.get("team"), record.get("session_id"))
    binding = bindings.get(key) if all(isinstance(part, str) for part in key) else None
    if binding is None or record.get("seat") != binding["seat"] or record.get("role") != binding["role"]:
        return None, [issue("identity_mismatch", source)]
    if record.get("terminal_generation") != binding["terminal_generation"]:
        return None, [issue("identity_mismatch", source)]
    sequence = record.get("sequence")
    if isinstance(sequence, bool) or not isinstance(sequence, int) or sequence <= 0:
        return None, [issue("malformed_event", source)]
    if binding["provider"] == "devin-cloud":
        return None, [issue("cloud_visibility_unknown", source)]

    parsed = parse_direct(binding["provider"], record.get("event"), binding)
    if parsed.get("state") == "exclude":
        return None, []
    if parsed.get("state") != "ok":
        return None, [issue(parsed.get("code", "malformed_event"), source)]
    visible, completeness, warnings, omission = sanitize(parsed["text"])
    if visible is None:
        return None, [issue(omission or "no_visible_prose", source)]

    if binding["provider"] == "opencode" and parsed.get("native"):
        token = parsed["native"]
    else:
        material = "\x1f".join((
            binding["provider"], binding["team"], binding["session_id"], parsed["timestamp"],
            str(sequence), visible, source["path"], source["locator"],
        ))
        token = hashlib.sha256(material.encode()).hexdigest()[:24]
    row = {
        "version": VERSION,
        "event_id": f"{binding['provider']}:{binding['team']}:{binding['session_id']}:{token}",
        "provider": binding["provider"],
        "session_id": binding["session_id"],
        "team": binding["team"],
        "seat": binding["seat"],
        "role": binding["role"],
        "terminal_generation": copy.deepcopy(binding["terminal_generation"]),
        "timestamp": parsed["timestamp"],
        "sequence": sequence,
        "kind": "assistant_text",
        "text": visible,
        "sender_session_binding": "exact",
        "completeness": completeness,
        "source": copy.deepcopy(source),
        "warnings": warnings,
        "provenance": {"channel": "direct_transcript", "schema": parsed["schema"]},
        "_raw_sha256": hashlib.sha256(parsed["text"].encode()).hexdigest(),
    }
    return row, []


def valid_writer_history(state: str, states: list[str]) -> bool:
    """Validate append-only history against hx say's successful terminal writes.

    Wall-clock values are evidence only; the serialized history sequence is the
    ordering authority. Cancellation is terminal for these confirmed states.
    Accepted reports have not entered transport, swept reports must have been
    accepted before print submission, and delivered rows must have submission.
    Acknowledgement, when present, follows submission.
    """
    if "cancelled" in states:
        return False
    if state == "accepted":
        return states[-1] == "accepted" and "submitted" not in states and "acknowledged" not in states
    if states.count("submitted") != 1:
        return False
    submitted_at = states.index("submitted")
    if "acknowledged" in states[:submitted_at]:
        return False
    suffix = states[submitted_at + 1:]
    if suffix not in ([], ["acknowledged"]):
        return False
    if state == "swept":
        try:
            accepted_at = states.index("accepted")
        except ValueError:
            return False
        if accepted_at >= submitted_at:
            return False
    return True


def outbox_row(record: Any, identities: list[dict[str, Any]]) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    if not isinstance(record, dict):
        return None, [issue("malformed_outbox")]
    message_id = safe_token(record.get("id"))
    sender = record.get("sender")
    key = record.get("sender_key")
    if message_id is None or not OBJECT_ID.fullmatch(message_id) or not isinstance(key, str) or "__" not in key:
        return None, [issue("malformed_outbox")]
    team, role = key.split("__", 1)
    if safe_token(team, hc_label=True) is None or safe_token(role, hc_label=True) is None or safe_token(sender, hc_label=True) is None:
        return None, [issue("malformed_outbox")]
    candidates = [
        item for item in identities
        if item["team"] == team and item["role"] == role and item["seat"] == sender
    ]
    logical = {(item["team"], item["seat"], item["role"], item["provider"]) for item in candidates}
    if not candidates or len(logical) != 1 or record.get("unverified_sender") is not None:
        return None, [issue("outbox_identity_mismatch")]
    binding = candidates[0]

    state = record.get("state")
    if not isinstance(state, str):
        return None, [issue("malformed_outbox")]
    if state not in {"delivered", "accepted", "swept"}:
        return None, [issue("unconfirmed_outbox_state")]
    if state == "delivered" and record.get("delivered") is not True:
        return None, [issue("contradictory_outbox_state")]
    if state != "delivered" and record.get("delivered") is not False:
        return None, [issue("contradictory_outbox_state")]
    body = record.get("body")
    text = record.get("text")
    if not isinstance(body, str) or not isinstance(text, str) or not body.strip() or not text.strip():
        return None, [issue("contradictory_outbox_text")]
    if body.startswith("[team"):
        header = body.split("]", 1)[0]
        if "]" not in body or not header.endswith(f"from {sender}"):
            return None, [issue("outbox_identity_mismatch")]
    expected = body if body.startswith("[team") else f"[team from {sender}] {body}"
    if text != expected:
        return None, [issue("contradictory_outbox_text")]
    if state in {"accepted", "swept"} and not body.startswith("[team report from"):
        return None, [issue("unconfirmed_outbox_state")]

    created = clean_iso_stamp(record.get("created_at"))
    updated = clean_iso_stamp(record.get("updated_at"))
    delivered_at = clean_iso_stamp(record.get("delivered_at"))
    target = record.get("target")
    if created is None or updated is None or updated < created or safe_token(target, hc_label=True) is None:
        return None, [issue("malformed_outbox")]
    if state == "delivered" and (delivered_at is None or delivered_at < created or delivered_at > updated):
        return None, [issue("contradictory_outbox_state")]
    if state != "delivered" and record.get("delivered_at") is not None:
        return None, [issue("contradictory_outbox_state")]
    history = record.get("history")
    if not isinstance(history, list) or not history:
        return None, [issue("malformed_outbox")]
    known_history = {"held", "queued-busy", "accepted", "submitted", "uncertain", "cancelled", "acknowledged"}
    if any(not isinstance(entry, dict) or not isinstance(entry.get("state"), str)
            or entry.get("state") not in known_history or clean_iso_stamp(entry.get("at")) is None for entry in history):
        return None, [issue("malformed_outbox")]
    history_states = [entry["state"] for entry in history]
    if not valid_writer_history(state, history_states):
        return None, [issue("contradictory_outbox_state")]

    visible, completeness, warnings, omission = sanitize(text)
    if visible is None:
        return None, [issue(omission or "no_visible_prose")]
    delivery = {"delivered": "delivered", "accepted": "accepted_report", "swept": "swept_report"}[state]
    row = {
        "version": VERSION,
        "event_id": f"hxsay:{team}:{key}:{message_id}",
        "provider": binding["provider"],
        "session_id": None,
        "team": binding["team"],
        "seat": binding["seat"],
        "role": binding["role"],
        "terminal_generation": None,
        "timestamp": created,
        "sequence": 0,
        "kind": "delivery_statement",
        "text": visible,
        "sender_session_binding": "unproven",
        "completeness": completeness,
        "source": {"path": "hx-outbox", "locator": f"{key}:{message_id}"},
        "warnings": warnings,
        "provenance": {
            "channel": "hx_say_outbox",
            "delivery": delivery,
            "target": target,
            "destination_session_id": record.get("session_id") if isinstance(record.get("session_id"), str) else None,
        },
        "_raw_sha256": hashlib.sha256(text.encode()).hexdigest(),
    }
    return row, []


def fingerprint(row: dict[str, Any], *, include_position: bool = True) -> str:
    value = copy.deepcopy(row)
    if not include_position:
        value.pop("source", None)
        value.pop("sequence", None)
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def locator(row: dict[str, Any]) -> tuple[Any, ...]:
    source = row["source"]
    return row["provider"], row["team"], row.get("session_id"), source["path"], source["locator"], row["kind"]


def delivery(row: dict[str, Any]) -> str | None:
    return (row.get("provenance") or {}).get("delivery")


def statement_without_delivery(row: dict[str, Any]) -> str:
    value = copy.deepcopy(row)
    if isinstance(value.get("provenance"), dict):
        value["provenance"].pop("delivery", None)
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def terminal_progress(first: dict[str, Any], second: dict[str, Any]) -> dict[str, Any] | None:
    states = {delivery(first), delivery(second)}
    if len(states) != 2 or "accepted_report" not in states:
        return None
    wanted = "delivered" if "delivered" in states else "swept_report" if "swept_report" in states else None
    if wanted is None:
        return None
    return first if delivery(first) == wanted else second


def position_key(row: dict[str, Any]) -> tuple[Any, ...]:
    source = row["source"]
    return row["sequence"], source["path"], source["locator"]


def compatible_claim(first: dict[str, Any], second: dict[str, Any]) -> bool:
    if first["event_id"] != second["event_id"] or first["sequence"] != second["sequence"]:
        return False
    if fingerprint(first, include_position=False) == fingerprint(second, include_position=False):
        return True
    return (first["kind"] == second["kind"] == "delivery_statement"
            and statement_without_delivery(first) == statement_without_delivery(second)
            and terminal_progress(first, second) is not None)


def compatible_claim_group(rows: list[dict[str, Any]]) -> bool:
    """Validate a whole immutable-locator group before using pairwise progression."""
    if rows and rows[0]["kind"] == "delivery_statement":
        states = {delivery(row) for row in rows}
        if "delivered" in states and "swept_report" in states:
            return False
    return all(
        compatible_claim(rows[index], rows[other])
        for index in range(len(rows))
        for other in range(index + 1, len(rows))
    )


def reconcile_event_group(rows: list[dict[str, Any]]) -> tuple[dict[str, Any] | None, int, bool]:
    if any(row["kind"] != rows[0]["kind"] for row in rows):
        return None, 0, True
    if rows[0]["kind"] == "delivery_statement":
        if len({statement_without_delivery(row) for row in rows}) != 1:
            return None, 0, True
        states = {delivery(row) for row in rows}
        if "delivered" in states and "swept_report" in states:
            return None, 0, True
        terminal = "delivered" if "delivered" in states else "swept_report" if "swept_report" in states else "accepted_report"
        candidates = [row for row in rows if delivery(row) == terminal]
        representative = min(candidates, key=position_key)
        return copy.deepcopy(representative), len(rows) - len(states), False

    if len({fingerprint(row, include_position=False) for row in rows}) != 1:
        return None, 0, True
    representative = min(rows, key=position_key)
    return copy.deepcopy(representative), len(rows) - 1, False


def merge_rows(rows_in: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int]:
    groups: dict[str, list[dict[str, Any]]] = {}
    for row in rows_in:
        groups.setdefault(row["event_id"], []).append(row)

    representatives: dict[str, dict[str, Any]] = {}
    bad_events: set[str] = set()
    duplicates = 0
    for event_id in sorted(groups):
        representative, duplicate_count, conflict = reconcile_event_group(groups[event_id])
        duplicates += duplicate_count
        if conflict or representative is None:
            bad_events.add(event_id)
        else:
            representatives[event_id] = representative

    claims: dict[tuple[Any, ...], list[dict[str, Any]]] = {}
    for row in rows_in:
        claims.setdefault(locator(row), []).append(row)
    bad_locators: set[tuple[Any, ...]] = set()
    affected_events: set[str] = set()
    for place in sorted(claims, key=repr):
        place_claims = claims[place]
        if not compatible_claim_group(place_claims):
            bad_locators.add(place)
            affected_events.update(row["event_id"] for row in place_claims)

    rows = [
        row for event_id, row in representatives.items()
        if event_id not in bad_events and event_id not in affected_events
    ]
    for row in rows:
        row.pop("_raw_sha256", None)
    rows.sort(key=lambda row: (row["timestamp"], row["provider"], row.get("session_id") or "", row["sequence"], row["event_id"]))
    problems = [issue("source_conflict") for _event in sorted(bad_events)]
    problems.extend(issue("source_conflict", {"path": place[3], "locator": place[4]}) for place in sorted(bad_locators, key=repr))
    return rows, problems, duplicates


def extract_seat_feed(records: list[dict[str, Any]], identities: list[dict[str, Any]], *, outbox_records: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Extract rows from validated direct event envelopes and hx outbox records."""
    checked = [valid_identity(item) for item in identities]
    bindings: dict[tuple[str, str, str], dict[str, Any]] = {}
    for item in checked:
        key = (item["provider"], item["team"], item["session_id"])
        if key in bindings:
            raise ValueError("duplicate identity binding")
        bindings[key] = item

    rows_in: list[dict[str, Any]] = []
    diagnostics: list[dict[str, Any]] = []
    for record in records or []:
        row, problems = direct_row(record, bindings)
        if row is not None:
            rows_in.append(row)
        diagnostics.extend(problems)
    for record in outbox_records or []:
        row, problems = outbox_row(record, checked)
        if row is not None:
            rows_in.append(row)
        diagnostics.extend(problems)

    rows, merge_problems, duplicates = merge_rows(rows_in)
    diagnostics.extend(merge_problems)
    diagnostics.sort(key=lambda item: json.dumps(item, sort_keys=True, separators=(",", ":")))
    coverage = []
    if any(item["provider"] == "devin-cloud" for item in checked):
        coverage.append({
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
