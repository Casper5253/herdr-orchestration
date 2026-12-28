"""Session-bound receipts. Only the original send may submit a staged Codex paste."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import stat
import subprocess
import time
from pathlib import Path

from hx import host, say_outbox, say_receipts, usage

_ID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
_FIELDS = ("name", "team", "role", "kind", "address", "pid", "created_ms", "session_id")
_READ_ERRORS = (OSError, ValueError, RuntimeError, subprocess.SubprocessError)


def _log_probe(kind, sid):
    # Never resolve a path supplied by an outbox record.
    if not isinstance(sid, str) or not _ID.fullmatch(sid):
        return None, "invalid session id"
    if kind == "codex":
        root = usage.default_codex_sessions_dir()
    elif kind == "claude":
        root = Path(os.environ.get("HX_CLAUDE_PROJECTS_DIR", Path.home() / ".claude" / "projects"))
    else:
        return None, "provider has no session log"
    try:
        resolved_root = root.resolve()
        try:
            root_stat = root.stat()
        except FileNotFoundError:
            return None, "absent"
        if not stat.S_ISDIR(root_stat.st_mode):
            return None, "unreadable"
        if kind == "codex":
            files = sorted(root.rglob(f"*{sid}*.jsonl"))
        else:
            files = list(root.glob(f"*/{sid}.jsonl"))
    except _READ_ERRORS:
        return None, "unreadable"
    if not files:
        return None, "absent"
    if len(files) != 1:
        return None, "ambiguous"
    try:
        if files[0].resolve().is_relative_to(resolved_root):
            return files[0], "present"
    except _READ_ERRORS:
        return None, "unreadable"
    return None, "ambiguous"


def _log(kind, sid):
    return _log_probe(kind, sid)[0]


def _user_text(content, kind):
    if isinstance(content, str) and kind == "text":
        return content
    if isinstance(content, list) and len(content) == 1:
        part = content[0]
        if isinstance(part, dict) and part.get("type") == kind:
            return part.get("text")
    return None


def _input(row, kind, sid):
    """Return a representation and its exact user input, never assistant/tool output."""
    tag = row.get("type")
    if kind == "claude":
        if row.get("sessionId") != sid or row.get("isSidechain"):
            return None, None
        if tag == "queue-operation" and row.get("operation") == "enqueue":
            return "queue", row.get("content")
        message = row.get("message")
        if tag == "user" and isinstance(message, dict) and message.get("role") == "user":
            return "user", _user_text(message.get("content"), "text")
    payload = row.get("payload")
    if kind == "codex" and isinstance(payload, dict):
        if tag == "event_msg" and payload.get("type") == "user_message":
            return "event", payload.get("message")
        if tag == "response_item" and payload.get("type") == "message" and payload.get("role") == "user":
            return "user", _user_text(payload.get("content"), "input_text")
    return None, None


def _instant(value):
    stamp = dt.datetime.fromisoformat(value)
    if not stamp.tzinfo:
        raise ValueError("unbound time")
    return stamp


def _scan(path, member, matches, cursor=None, window=None, *, before_key=False, verify_prefix=True):
    """Bind the byte boundary and count both aliases of each Codex input once."""
    kind, sid = member["kind"], member["session_id"]
    counts = dict(event=0, user=0, queue=0)
    with path.open("rb") as stream:
        stat = os.fstat(stream.fileno())
        identity = [stat.st_dev, stat.st_ino]
        if not stat.st_ino:
            return None
        if cursor:
            if identity != cursor["file"] or stat.st_size < cursor["offset"]:
                return None
            if not before_key and stat.st_size == cursor["offset"]:
                return None
        # The digest catches copy-truncate and regrowth on the same inode.
        prefix = hashlib.sha256()
        if cursor:
            remaining = cursor["offset"]
            if type(remaining) is not int or remaining < 0:
                return None
            if verify_prefix:
                while remaining:
                    chunk = stream.read(min(remaining, 1024 * 1024))
                    if not chunk:
                        return None
                    prefix.update(chunk)
                    remaining -= len(chunk)
                if prefix.hexdigest() != cursor["prefix"]:
                    return None
            else:
                stream.seek(remaining)
            previous = cursor["counts"]
            if any(type(previous[k]) is not int or previous[k] < 0 for k in counts):
                return None
            counts.update(previous)
        bound = bool(cursor) or kind == "claude"
        while stream.tell() < stat.st_size:
            raw = stream.readline()
            if not raw.endswith(b"\n"):
                return None
            if not cursor:
                prefix.update(raw)
            row = json.loads(raw)
            if not isinstance(row, dict):
                return None
            if kind == "codex" and row.get("type") == "session_meta":
                if bound or (row.get("payload") or {}).get("id") != sid:
                    return None
                bound = True
            if not bound:
                return None
            rep, text = _input(row, kind, sid)
            if rep and isinstance(text, str) and matches(text):
                if window:
                    stamp = _instant(row["timestamp"])
                    if not window[0] <= stamp < window[1]:
                        # A delayed alias of an older input is ambiguous.
                        return None
                counts[rep] += 1
        if bound:
            digest = cursor["prefix"] if cursor else prefix.hexdigest()
            return dict(file=identity, offset=stream.tell(), prefix=digest, counts=counts)
    return None


def capture(path, member, sender, text):
    envelopes = host._codex_envelopes(text, sender)
    binding = {key: member.get(key) for key in _FIELDS}
    proof = dict(id=path.stem, recipient=binding, sender=sender["name"], address=sender["address"],
                 wire=hashlib.sha256(text.encode()).hexdigest(), cursor=None)
    try:
        log, log_state = _log_probe(member["kind"], member["session_id"])
        if log and envelopes:
            proof["cursor"] = _scan(log, member, envelopes.__contains__)
        if proof["cursor"] is None:
            proof["log_state"] = log_state
    except (*_READ_ERRORS, TypeError, AttributeError):
        pass
    return proof


def same_seat(member, live):
    return bool(live and live.get("session_reason") == "v2 binding"
                and host._same_bound_member(member, live))


def same_first_session_seat(member, live):
    """The same terminal process across a first-prompt session id rollover."""
    fields = ("name", "team", "role", "kind", "address", "pid", "created_ms")
    return bool(live and live.get("session_reason") == "v2 binding"
                and isinstance(member.get("session_id"), str) and _ID.fullmatch(member["session_id"])
                and isinstance(live.get("session_id"), str) and _ID.fullmatch(live["session_id"])
                and all(type(row.get(field)) is int and row[field] > 0
                        for row in (member, live) for field in ("created_ms", "pid"))
                and all(member.get(field) == live.get(field) for field in fields))


def _submitted(scan):
    counts = scan["counts"]
    return max(counts["event"], counts["user"])


def observe(record, live, log=None, *, before_key=False, verify_prefix=True):
    proof = record.get("proof")
    try:
        if (not proof or proof["id"] != record["id"]
                or proof["sender"] != record["sender"] or proof.get("carried_by") != record.get("carried_by")
                or proof["recipient"]["name"] != record["target"]
                or proof["recipient"]["session_id"] != record["session_id"]
                or hashlib.sha256(record["text"].encode()).hexdigest() != proof["wire"]):
            return None
        cursor = proof.get("cursor")
        seat = same_seat(proof["recipient"], live) or (
            not cursor and proof["recipient"].get("kind") == "codex"
            and same_first_session_seat(proof["recipient"], live))
        if not seat:
            return None
        envelopes = host._codex_envelopes(
            record["text"], dict(address=proof["address"], name=proof.get("carried_by") or proof["sender"]))
        log = log or _log(live["kind"], live["session_id"])
        if not cursor:
            if proof["recipient"].get("kind") != "codex" or proof.get("log_state") != "absent":
                return None
            after = log and _scan(log, live, envelopes.__contains__)
            if after and _submitted(after) == 1 and not after["counts"]["queue"]:
                return "submitted"
            return None
        after = log and _scan(log, live, envelopes.__contains__, cursor,
                              before_key=before_key, verify_prefix=verify_prefix)
        if after and _submitted(after) > _submitted(cursor):
            return "submitted"
        if after and after["counts"]["queue"] > cursor["counts"]["queue"]:
            return "queued"
        # Missing or damaged evidence and a late alias must all veto Enter.
        if before_key and after and after["counts"] == cursor["counts"]:
            return "absent"
    except (*_READ_ERRORS, TypeError, KeyError, AttributeError):
        pass
    return None


def _enter_once(detected, path, record, sender, member, deadline, *, before=None, logless=False):
    """Consume the key under the transport claim, then recheck before pressing."""
    if say_outbox._read_record(path) != record:
        return
    marks = {"enter_used": True}
    if logless:
        marks["logless_enter"] = True
    say_outbox._write_state(path, record["state"], **marks)
    saved = say_outbox._read_record(path)
    expected = dict(record)
    expected.update(marks)
    if saved:
        expected["updated_at"] = saved["updated_at"]
    if not saved or saved != expected:
        return
    record.update(saved)
    screen = detected.read_address(member["address"], 0)
    live = detected._member_at(member["address"])
    text = record["text"]
    seat = same_seat(member, live) or (logless and same_first_session_seat(member, live))
    if logless:
        try:
            log_state = _log_probe(live["kind"], live["session_id"])[1] if live else "unreadable"
        except _READ_ERRORS:
            log_state = "unreadable"
        proof = (bool(live) and live.get("status") in {"idle", "done"} and live.get("focused") is False
                 and host._codex_empty_box(before) and log_state == "absent")
    else:
        proof = (bool(live) and live.get("status") in {"working", "idle", "done"}
                 and observe(record, live, before_key=True) == "absent")
    if (seat and proof
            and getattr(screen, "complete", None) is True
            and host._codex_holds_message(screen, text, sender, title=live.get("title"))
            and not say_receipts._codex_last_queued_is_ours(screen, text, sender)
            and time.monotonic() <= deadline):
        detected.press(live, "enter")


def wait(detected, path, record, sender, before, steering):
    member = record["proof"]["recipient"]
    text = record["text"]
    start = time.monotonic()
    queued = False
    try:
        log = _log(member["kind"], member["session_id"])
    except _READ_ERRORS:
        log = None
    codex = member["kind"] == "codex"
    for attempt in range(9):
        if attempt:
            # Give a streaming Codex time to display the paste. Reserve the last
            # observation for a receipt even if the draft appeared late.
            time.sleep(host.CODEX_ENTER_PAUSE if codex else 0.5)
        staged = False
        live = say_receipts._host_member(detected, member["name"])
        if live is None:
            continue
        if not same_seat(member, live):
            return "uncertain", "receiver changed during steer"
        can_enter = codex and 0 < attempt < 8 and not record.get("enter_used")
        result = observe(record, live, log, before_key=can_enter) if log else None
        if result == "submitted":
            return ("steered" if steering else "submitted"), None
        queued = result == "queued"
        if (not queued and codex and before
                and not say_receipts._codex_last_queued_is_ours(before, text, sender)):
            try:
                screen = detected.read_address(member["address"], 0)
                if getattr(screen, "complete", None) is True:
                    queued = say_receipts._codex_last_queued_is_ours(screen, text, sender)
                    staged = not queued and host._codex_holds_message(
                        screen, text, sender, title=live.get("title"))
                    if (record.get("enter_used") and not queued and live.get("status") in {"idle", "done"}
                            and host._codex_empty_box(screen)):
                        return ("steered" if steering else "submitted"), None
                    if staged and result == "absent":
                        _enter_once(detected, path, record, sender, member, start + host.CODEX_ENTER_DEADLINE)
            except _READ_ERRORS:
                pass
    if live is None:
        return "uncertain", "receiver observation missing during steer"
    if queued:
        return "queued", "held by receiver; do not retry"
    if staged:
        return "staged", f"message still in {member['name']} composer; do not retry"
    return "uncertain", "submission not proven; do not retry"


def conflict(path, member, text, *, legacy=False):
    """Do not assign one input to two outstanding identical sends."""
    for other, row in say_outbox.directory_entries(path.parent, since=None if legacy else float("inf")):
        if other == path:
            continue
        if (row and row.get("target") == member["name"] and row.get("session_id") == member["session_id"]
                and row.get("text") == text
                and (legacy or row.get("state") in {"uncertain", "accepted", "awaiting-input"})):
            return other.stem
    return None


def historical(path, record, live):
    """Pre-cursor records require a unique, timestamped, fully named hc envelope."""
    try:
        if ("proof" in record or not record.get("session_id") or not record.get("text")
                or live.get("session_reason") != "v2 binding" or live.get("session_id") != record["session_id"]
                or conflict(path, live, record["text"], legacy=True)):
            return False
        log = _log(live["kind"], live["session_id"])
        if not log:
            return False
        start = _instant(record["created_at"])
        now = dt.datetime.now(dt.timezone.utc)
        end = min(_instant(record["expires_at"]), now) if record.get("expires_at") else now
        # Older records did not store the sender terminal. Require the exact
        # team header and hc framing, never a body substring or a pane echo.
        sender = re.escape(record["sender"])
        text = record["text"]
        if not re.match(rf"^\[team(?: report)? from {sender}\]", text):
            return False
        match = re.compile(rf'<hc from="t[a-z0-9]+(?: {sender})?">{re.escape(text)}</hc>')

        scan = _scan(log, live, match.fullmatch, window=(start, end))
        return bool(scan and _submitted(scan) == 1)
    except (*_READ_ERRORS, KeyError, TypeError, AttributeError):
        return False


def late(detected, path, record, *, dry_run=False, legacy=False):
    """Try one passive observation. Never call the transport or extend a deadline."""
    if (record.get("state") not in {"uncertain", "accepted", "awaiting-input"} or record.get("id") != path.stem
            or record.get("unverified_sender") or (record.get("batch_id") and not record.get("proof"))
            or (not legacy and not record.get("proof"))):
        return False
    try:
        if record.get("proof") and record.get("expires_at") and _instant(record["expires_at"]) <= dt.datetime.now(dt.timezone.utc):
            return False
    except (ValueError, TypeError):
        return False
    live = say_receipts._host_member(detected, record["target"])
    if not live or live.get("name") != record["target"] or not same_seat(live, live):
        return False
    if observe(record, live) != "submitted" and not (legacy and historical(path, record, live)):
        return False
    if dry_run:
        return same_seat(live, say_receipts._host_member(detected, record["target"]))
    claim = say_outbox._claim(path)
    if claim == "stale":
        claim = say_outbox._claim(path)
    if claim != "claimed":
        return False
    try:
        if (say_outbox._read_record(path) != record or
                not same_seat(live, say_receipts._host_member(detected, record["target"]))):
            return False
        say_outbox._write_state(path, "delivered", receipt="submitted",
                                note="exact user input in original session")
        return True
    finally:
        say_outbox._release_claim(path)
