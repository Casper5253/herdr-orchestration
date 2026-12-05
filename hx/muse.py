"""hx.muse: the Muse Mail bridge (Q-1154).

The team mailbox is the transport and the lead is the router. ``hx muse poll``
reads new mail over IMAP, keeps only mail from the configured Muse address whose
provider reports DMARC or aligned DKIM pass, caps the size, strips quoted
history, redacts secrets, journals every message outside any repo, and hands the
text to the lead as data. ``hx muse watch`` holds one lock in the muse state dir
and polls every five minutes; the team launcher owns it as a lead-terminal child.
``hx muse send`` sends one plain-text message on
one thread per Jotarium ref. Each message body starts with a data-only envelope.
Credentials live only in the Windows user environment and never reach the
journal, a log or a printed line.

Data shape:

  config = {
    "address": str,             # From address of the team mailbox
    "muse_address": str,        # the only allowed sender
    "max_sends_per_hour": int,  # default 6
    "max_message_bytes": int,   # default 131072
    "authserv_id": str,         # default mx.google.com
    "imap_host": str, "imap_port": int,
    "smtp_host": str, "smtp_port": int,
  }

  envelope = {
    "ref": "Q-1154", "kind": "question" | "answer" | "status" | "artifact" |
             "decision-needed",
    "author": str, "artifact_count": int,
  }

  journal record (JSON per line, append-only) = {
    "at": iso8601, "entry": hex, "kind": "inbound" | "outbound",
    "message_id": str | None, "status": str, "sender": str, "recipient": str,
    "subject": str, "thread": "Q-1154" | None, "body": str,
    "bytes": int, "reason": str | None, "mailbox_key": str | None,
    "envelope": envelope | None, "envelope_error": str | None,
    "in_reply_to": str | None, "references": str | None,
    "message_kind": str | None,  # normalized kind for accepted inbound mail
  }

Inbound status is "pending", "delivered", "quarantined" or "delivery-failed"; outbound is
"sending" reserves a quota slot and thread position before SMTP. "sent" confirms
completion for the same entry.
Polling tracks accepted Message-IDs and the IMAP identity of each handled item.
"""

from __future__ import annotations

import argparse
import dataclasses
import datetime as dt
import email
import email.utils
import errno
import hashlib
import imaplib
import json
import math
import os
import re
import smtplib
import ssl
import subprocess
import time
import uuid
from contextlib import contextmanager
from email import policy
from email.message import EmailMessage
from pathlib import Path
from typing import Any, BinaryIO, Callable, Iterator

from hx import ledger, spawn

JOURNAL_NAME = "journal.jsonl"
CONFIG_NAME = "config.json"
ENV_CONFIG = "HX_MUSE_CONFIG"
ENV_USER = "HX_MUSE_MAIL_USER"
ENV_PASSWORD = "HX_MUSE_MAIL_APP_PASSWORD"

REF_RE = re.compile(r"\b([PFQ]-\d+)\b")
BRACKETED_REF_RE = re.compile(r"\[([PFQ]-\d+)\]")
REF_VALUE_RE = re.compile(r"[PFQ]-[1-9]\d*")
AUTH_TOKEN_RE = re.compile(r'\s+|\\.|[();=]|"(?:\\.|[^"\\])*"|[^\s();="\\]+')
IMAP_SIZE_RE = re.compile(rb"\bRFC822\.SIZE (\d+)\b")
MESSAGE_ID_RE = re.compile(r"<[^<>\s@]+@[^<>\s@]+>")
_SECRET_ASSIGN_RE = re.compile(
    r"(?i)(?<!\w)(?P<name>[*\w-]*(?:token|secret|api[_-]?key|passw(?:or)?d|credential)[*\w-]*)"
    r"\s*[:=]\s*\S+"
)
_AUTH_RE = re.compile(r"(?i)(?<!\w)(?P<name>authorization)\s*[:=]\s*[^\n]*")
QUOTE_END_RE = re.compile(r"(?i)^on\b.*\bwrote:$|^-{2,}\s*original message\s*-{2,}$")
AUTHOR_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._@-]{0,79}")
LEGACY_TASK_WATCH_PATTERN = (
    r"(?i)(?:^|\s)-m\s+hx\s+muse\s+watch(?:\s|$)"
    r"|(?:^|[\s\\/])hx(?:\.cmd|\.exe)?\s+muse\s+watch(?:\s|$)"
)
JOURNAL_BODY_LIMIT = 8000
SUMMARY_CHARS = 280
RATE_WINDOW_SECONDS = 3600.0
WATCH_INTERVAL_SECONDS = 300.0
# Skip the next default poll even when it starts a little late.
PENDING_RETRY_SECONDS = 2 * WATCH_INTERVAL_SECONDS
WATCH_LOCK_NAME = "watch.lock"
POLL_STATUS_NAME = "last-poll.json"
LOCK_BYTE = 65536
ENVELOPE_MARKER = "hx-muse-envelope: v1"
ENVELOPE_PREFIX = "hx-muse-envelope:"
ENVELOPE_KINDS = ("question", "answer", "status", "artifact", "decision-needed")
ENVELOPE_FIELDS = ("ref", "kind", "author", "artifacts")
ENVELOPE_ID_FIELDS = ("message-id", "in-reply-to")
ENVELOPE_HEADER_LIMIT = 2048
POLL_COUNTS = ("fetched", "delivered", "quarantined", "skipped", "failed", "dropped")


@dataclasses.dataclass(frozen=True)
class Config:
    address: str
    muse_address: str
    max_sends_per_hour: int = 6
    max_message_bytes: int = 131_072
    imap_host: str = "imap.gmail.com"
    imap_port: int = 993
    smtp_host: str = "smtp.gmail.com"
    smtp_port: int = 465
    authserv_id: str = "mx.google.com"


@dataclasses.dataclass(frozen=True)
class Inbound:
    message_id: str
    sender: str
    subject: str
    body: str
    auth: tuple[str, ...] | str = ()
    size: int = 0
    uid: bytes = b""
    mailbox_key: str = ""
    content_error: str = ""
    in_reply_to: str = ""
    references: str = ""
    has_older_unfetched_mail: bool = False


@dataclasses.dataclass(frozen=True)
class Envelope:
    ref: str
    kind: str
    author: str
    artifact_count: int
    message_id: str
    in_reply_to: str | None = None


@dataclasses.dataclass(frozen=True)
class ParsedEnvelope:
    envelope: Envelope | None
    body: str
    error: str | None


@dataclasses.dataclass(frozen=True)
class LegacyTask:
    name: str
    path: str
    remove_command: str


@dataclasses.dataclass(frozen=True)
class LegacyTaskScan:
    tasks: tuple[LegacyTask, ...]
    error: str | None = None


def state_dir() -> Path:
    base = Path(os.environ.get("HX_STATE_DIR", Path.home() / ".herdr-team" / "state"))
    return base / "muse"


def config_path() -> Path:
    override = os.environ.get(ENV_CONFIG)
    return Path(override) if override else state_dir() / CONFIG_NAME


def journal_path(state: Path | None = None) -> Path:
    return (state or state_dir()) / JOURNAL_NAME


def _state_dir_for(journal: Path | None = None, state: Path | None = None) -> Path:
    if state is not None:
        return Path(state)
    if journal is not None:
        return Path(journal).parent
    return state_dir()


def poll_status_path(state: Path) -> Path:
    return Path(state) / POLL_STATUS_NAME


def _write_json_atomic(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def _read_json_object(path: Path) -> dict[str, Any] | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def load_config(path: Path | None = None) -> Config:
    target = path or config_path()
    if not target.exists():
        raise ValueError(
            f"hx muse config missing at {target}; write {{address, muse_address}} there "
            f"or point {ENV_CONFIG} at it (see docs/MUSE_MAIL.md)"
        )
    try:
        raw = json.loads(target.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"hx muse config {target} is not valid JSON: {exc}") from exc
    if not isinstance(raw, dict):
        raise ValueError(f"hx muse config {target} must be a JSON object")
    address = str(raw.get("address") or "").strip()
    muse_address = str(raw.get("muse_address") or "").strip()
    if not address or not muse_address:
        raise ValueError(f"hx muse config {target} needs address and muse_address")
    try:
        limits = {name: int(raw.get(name, default)) for name, default in (
            ("max_sends_per_hour", 6), ("max_message_bytes", 131_072),
            ("imap_port", 993), ("smtp_port", 465),
        )}
    except (TypeError, ValueError, OverflowError):
        raise ValueError("hx muse limits and ports must be integers") from None
    if limits["max_sends_per_hour"] < 0 or limits["max_message_bytes"] <= 0:
        raise ValueError("hx muse send limit must be nonnegative and message size must be positive")
    return Config(
        address=address,
        muse_address=muse_address,
        imap_host=str(raw.get("imap_host") or "imap.gmail.com"),
        smtp_host=str(raw.get("smtp_host") or "smtp.gmail.com"),
        authserv_id=str(raw.get("authserv_id") or "mx.google.com").strip().lower(),
        **limits,
    )


def credentials() -> tuple[str, str]:
    user = (os.environ.get(ENV_USER) or "").strip()
    password = os.environ.get(ENV_PASSWORD) or ""
    if not user or not password:
        raise ValueError(
            f"hx muse needs {ENV_USER} and {ENV_PASSWORD} in your user environment; "
            f"see docs/MUSE_MAIL.md for the app password steps"
        )
    return user, password


def read_journal(path: Path | None = None) -> list[dict[str, Any]]:
    target = path or journal_path()
    if not target.exists():
        return []
    records: list[dict[str, Any]] = []
    for line in target.read_text(encoding="utf-8", errors="replace").split("\n"):
        line = line.strip()
        if not line:
            continue
        try:
            loaded = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(loaded, dict):
            records.append(loaded)
    return records


def append_journal(record: dict[str, Any], path: Path | None = None) -> Path:
    target = path or journal_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    line = (json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8")
    with ledger.LeaseLock(target.with_name(target.name + ".append.lock")):
        with target.open("a+b") as handle:
            if handle.tell():
                handle.seek(-1, os.SEEK_END)
                if handle.read(1) != b"\n":
                    line = b"\n" + line
            handle.write(line)
            handle.flush()
            os.fsync(handle.fileno())
    return target


class WatcherActiveError(RuntimeError):
    pass


def _try_file_lock(handle: BinaryIO) -> bool:
    try:
        if os.name == "nt":
            import msvcrt
            # Keep the lock byte beyond the PID metadata so status can read it.
            handle.seek(LOCK_BYTE)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        if exc.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
            return False
        raise
    return True


def inspect_watch_lock(path: Path) -> dict[str, Any]:
    target = Path(path)
    result: dict[str, Any] = {
        "path": str(target),
        "held": False,
        "state": "free",
        "pid": None,
        "reason": None,
    }
    try:
        with target.open("r+b") as handle:
            if _try_file_lock(handle):
                return result
            payload = _read_json_object(target) or {}
    except FileNotFoundError:
        return result
    except OSError:
        result.update(state="corrupt", reason="lock is unreadable")
        return result
    pid = payload.get("pid")
    result.update(held=True, state="held", pid=pid if type(pid) is int and pid > 0 else None)
    return result


def _watcher_active_error(path: Path, operation: str, info: dict[str, Any]) -> WatcherActiveError:
    pid = info.get("pid")
    owner = f" (pid {pid})" if pid else ""
    return WatcherActiveError(f"hx muse {operation} already running{owner}; lock {path}")


class WatchLock:
    def __init__(self, path: Path, operation: str = "watch") -> None:
        self.path = Path(path)
        self.operation = operation
        self.handle: BinaryIO | None = None

    def __enter__(self) -> "WatchLock":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = self.path.open("a+b")
        try:
            if not _try_file_lock(handle):
                raise _watcher_active_error(self.path, self.operation, inspect_watch_lock(self.path))
            handle.seek(0)
            handle.truncate()
            handle.write(json.dumps({"pid": os.getpid()}).encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
        except BaseException:
            handle.close()
            raise
        self.handle = handle
        return self

    def __exit__(self, *_exc: Any) -> None:
        if self.handle is not None:
            self.handle.close()
            self.handle = None


def redact(text: str, *secrets: str) -> str:
    out = text or ""
    for secret in secrets:
        if secret:
            out = out.replace(secret, "[redacted]")
    out = _AUTH_RE.sub(lambda m: f"{m.group('name')}: [redacted]", out)
    return _SECRET_ASSIGN_RE.sub(lambda m: f"{m.group('name')}: [redacted]", out)


def strip_quoted(body: str) -> str:
    lines = (body or "").splitlines()
    kept: list[str] = []
    for index, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith(">"):
            continue
        if QUOTE_END_RE.match(stripped):
            break
        if stripped.lower().startswith("on "):
            for following in lines[index + 1:index + 4]:
                if not following.strip():
                    break
                stripped += " " + following.strip()
                if QUOTE_END_RE.match(stripped):
                    return "\n".join(kept).strip()
        kept.append(line)
    return "\n".join(kept).strip()


def thread_ref(subject: str) -> str | None:
    match = REF_RE.search(subject or "")
    return match.group(1) if match else None


def _envelope_parts_error(ref: str, kind: str, author: str, artifact_count: int) -> str | None:
    if not isinstance(ref, str) or len(ref) > 32 or not REF_VALUE_RE.fullmatch(ref):
        return "invalid ref"
    if not isinstance(kind, str) or kind not in ENVELOPE_KINDS:
        return "unknown kind"
    if not isinstance(author, str) or not AUTHOR_RE.fullmatch(author):
        return "invalid author"
    if type(artifact_count) is not int or not 0 <= artifact_count <= 999_999_999:
        return "invalid artifact count"
    return None


def make_envelope(ref: str, kind: str, author: str, artifact_count: int,
                  message_id: str, in_reply_to: str | None = None) -> Envelope:
    error = _envelope_parts_error(ref, kind, author, artifact_count)
    if error:
        raise ValueError(f"hx muse envelope {error}")
    if len(message_id) > 768 or not MESSAGE_ID_RE.fullmatch(message_id):
        raise ValueError("hx muse envelope invalid message id")
    if in_reply_to is not None and (len(in_reply_to) > 768 or not MESSAGE_ID_RE.fullmatch(in_reply_to)):
        raise ValueError("hx muse envelope invalid in-reply-to id")
    return Envelope(ref, kind, author, artifact_count, message_id, in_reply_to)


def render_envelope(envelope: Envelope, body: str) -> str:
    lines = [
        ENVELOPE_MARKER,
        f"ref: {envelope.ref}",
        f"kind: {envelope.kind}",
        f"author: {envelope.author}",
        f"artifacts: {envelope.artifact_count}",
        f"message-id: {envelope.message_id}",
    ]
    if envelope.in_reply_to is not None:
        lines.append(f"in-reply-to: {envelope.in_reply_to}")
    return "\n".join([*lines, "", body])


def parse_envelope(text: str) -> ParsedEnvelope:
    source = text or ""
    if not source.startswith(ENVELOPE_PREFIX):
        return ParsedEnvelope(None, source, None)
    header, separator, body = source.replace("\r\n", "\n").partition("\n\n")
    if len(header.encode("utf-8", "replace")) > ENVELOPE_HEADER_LIMIT:
        return ParsedEnvelope(None, source, "envelope header too large")
    marker, *header_lines = header.split("\n")
    if marker != ENVELOPE_MARKER:
        return ParsedEnvelope(None, source, "unsupported envelope version")
    if not separator:
        return ParsedEnvelope(None, source, "unterminated envelope")
    fields: dict[str, str] = {}
    for line in header_lines:
        if ":" not in line:
            return ParsedEnvelope(None, source, "malformed envelope line")
        name, value = line.split(":", 1)
        name = name.lower()
        value = value.strip()
        if not name or not value:
            return ParsedEnvelope(None, source, "malformed envelope line")
        if name not in (*ENVELOPE_FIELDS, *ENVELOPE_ID_FIELDS):
            return ParsedEnvelope(None, source, "unknown envelope field")
        if name in fields:
            return ParsedEnvelope(None, source, "duplicate envelope field")
        fields[name] = value
    missing = [name for name in ENVELOPE_FIELDS if name not in fields]
    if missing:
        return ParsedEnvelope(None, source, f"missing envelope field {missing[0]}")
    if not re.fullmatch(r"[0-9]{1,9}", fields["artifacts"]):
        return ParsedEnvelope(None, source, "invalid artifact count")
    artifact_count = int(fields["artifacts"])
    error = _envelope_parts_error(fields["ref"], fields["kind"], fields["author"], artifact_count)
    if error:
        return ParsedEnvelope(None, source, error)
    if "message-id" not in fields:
        return ParsedEnvelope(None, source, "missing envelope field message-id")
    try:
        envelope = make_envelope(fields["ref"], fields["kind"], fields["author"], artifact_count,
                                 fields["message-id"], fields.get("in-reply-to"))
    except ValueError as exc:
        return ParsedEnvelope(None, source, str(exc))
    return ParsedEnvelope(envelope, body.rstrip("\n"), None)


def _auth_clauses(value: str) -> list[list[str]]:
    value = value.lower()
    tokens = AUTH_TOKEN_RE.findall(value)
    if "".join(tokens) != value:
        return []
    clauses: list[list[str]] = [[]]
    depth = 0
    for token in tokens:
        if token == "(":
            depth += 1
        elif token == ")":
            depth -= 1
            if depth < 0:
                return []
        elif depth == 0 and not token.isspace():
            if token == ";":
                clauses.append([])
            else:
                clauses[-1].append(token)
    return clauses if depth == 0 else []


def auth_passes(config: Config, headers: tuple[str, ...] | str) -> bool:
    trusted = []
    for value in (headers,) if isinstance(headers, str) else headers:
        # Count even a malformed result that claims the provider ID as ambiguous.
        clauses = _auth_clauses(value)
        prefix = clauses or _auth_clauses(value.partition(";")[0])
        service = prefix[0][0].strip('"') if prefix and prefix[0] else ""
        if service == config.authserv_id.lower():
            trusted.append(clauses)
    if len(trusted) != 1 or not trusted[0]:
        return False
    service, *results = trusted[0]
    if len(service) > 2 or (len(service) == 2 and not re.fullmatch(r"[0-9]+", service[1])):
        return False
    domain = config.muse_address.lower().rpartition("@")[2]
    for result in results:
        method = result[:3]
        if method == ["dmarc", "=", "pass"]:
            return True
        if method != ["dkim", "=", "pass"]:
            continue
        properties = result[3:]
        if len(properties) % 3 or any(token != "=" for token in properties[1::3]):
            continue
        domains = [value.strip('"') for name, value in zip(properties[::3], properties[2::3])
                   if name == "header.d"]
        if len(domains) == 1 and re.fullmatch(r"(?:[a-z0-9-]+\.)*" + re.escape(domain), domains[0]):
            return True
    return False


def sender_allowed(config: Config, sender: str) -> bool:
    _, address = email.utils.parseaddr(sender or "")
    return bool(address) and address.strip().lower() == config.muse_address.lower()


def verdict(config: Config, mail: Inbound) -> tuple[str, str | None]:
    if mail.size > config.max_message_bytes:
        return "quarantined", f"too large ({mail.size} bytes over {config.max_message_bytes})"
    if mail.content_error:
        return "quarantined", mail.content_error
    if not sender_allowed(config, mail.sender):
        return "quarantined", "sender not allowed"
    if not auth_passes(config, mail.auth):
        return "quarantined", "no trusted DMARC or aligned DKIM pass"
    if not MESSAGE_ID_RE.fullmatch(mail.message_id.strip()):
        return "quarantined", "missing, invalid or repeated Message-ID"
    return "ok", None


def _at(record: dict[str, Any]) -> dt.datetime | None:
    try:
        parsed = dt.datetime.fromisoformat(str(record.get("at") or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=dt.timezone.utc)


def _sends_in_window(records: list[dict[str, Any]], moment: dt.datetime) -> int:
    return len({
        record.get("message_id") or record["entry"]
        for record in records
        if record.get("kind") == "outbound" and record.get("status") in {"sending", "sent"}
        and (stamp := _at(record)) is not None
        and 0 <= (moment - stamp).total_seconds() < RATE_WINDOW_SECONDS
    })


def _record(at: dt.datetime | None = None, **fields: Any) -> dict[str, Any]:
    record: dict[str, Any] = {
        "at": (at or dt.datetime.now(dt.timezone.utc)).isoformat(timespec="seconds"),
        "entry": uuid.uuid4().hex,
        "kind": None,
        "message_id": None,
        "status": None,
        "sender": "",
        "recipient": "",
        "subject": "",
        "thread": None,
        "body": "",
        "bytes": 0,
        "reason": None,
    }
    record.update(fields)
    return record


def _lead_text(record: dict[str, Any], journal: Path) -> str:
    summary = " ".join(str(record.get("body") or "").split())
    if len(summary) > SUMMARY_CHARS:
        summary = summary[: SUMMARY_CHARS - 3] + "..."
    ref = record.get("thread") or "no ref"
    kind = record.get("message_kind")
    # Older pending entries must reproduce their existing outbox text exactly.
    kind_label = f" ({kind})" if kind in ENVELOPE_KINDS else ""
    return (
        f"[muse] {ref}{kind_label} {record.get('subject') or '(no subject)'}: {summary} "
        f"| journal {journal} entry {record.get('entry')}"
    )


def _say_lead(text: str, entry: str) -> Any:
    from hx import say as say_mod
    return say_mod.say("lead", text, delivery_id=entry)


def _record_poll_status(
    state: Path,
    *,
    result: dict[str, Any] | None = None,
) -> str | None:
    record: dict[str, Any] = {
        "at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "ok": result is not None,
    }
    if result is not None:
        for key in POLL_COUNTS:
            record[key] = result[key]
    try:
        _write_json_atomic(poll_status_path(state), record)
    except OSError as exc:
        return str(exc)
    return None


def _read_poll_status(state: Path) -> dict[str, Any] | None:
    raw = _read_json_object(poll_status_path(state))
    if raw is None or type(raw.get("ok")) is not bool or (stamp := _at(raw)) is None:
        return None
    result = {"at": stamp.isoformat(timespec="seconds"), "ok": raw["ok"]}
    if raw["ok"]:
        for key in POLL_COUNTS:
            value = raw.get(key)
            result[key] = value if type(value) is int and value >= 0 else 0
    return result


def _retry_path(target: Path) -> Path:
    return target.with_name(target.name + ".retry.json")


def _record_retry(target: Path, mailbox_key: str | None) -> None:
    """Remember a failed handoff so the next poll does not retry it at once."""
    if not mailbox_key:
        return
    path = _retry_path(target)
    data = _read_json_object(path) or {}
    retries = dict(data.get("retries") or {}) if isinstance(data.get("retries"), dict) else {}
    retries[mailbox_key] = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    try:
        _write_json_atomic(path, {"retries": retries})
    except OSError:
        pass


def _retry_skips(target: Path) -> set[str]:
    """Mailbox keys of pending mail failed too recently to retry this poll."""
    now = dt.datetime.now(dt.timezone.utc)
    path = _retry_path(target)
    data = _read_json_object(path) or {}
    retries = data.get("retries") if isinstance(data.get("retries"), dict) else {}
    skips: set[str] = set()
    keep: dict[str, str] = {}
    for key, value in retries.items():
        stamp = _at({"at": value}) if isinstance(value, str) else None
        if isinstance(key, str) and stamp and (now - stamp).total_seconds() < PENDING_RETRY_SECONDS:
            skips.add(key)
            keep[key] = value
    if keep != retries:
        try:
            _write_json_atomic(path, {"retries": keep})
        except OSError:
            pass
    return skips


def poll(
    *,
    config: Config | None = None,
    credentials_: tuple[str, str] | None = None,
    mailbox: Any | None = None,
    deliver: Callable[[str], Any] | None = None,
    journal: Path | None = None,
    state: Path | None = None,
    limit: int = 20,
) -> dict[str, Any]:
    target = journal or journal_path(state)
    state_path = _state_dir_for(journal, state)
    password = credentials_[1] if credentials_ else os.environ.get(ENV_PASSWORD, "")
    with WatchLock(target.with_name(target.name + ".poll.lock"), "poll"):
        try:
            result = _poll(
                config=config,
                credentials_=credentials_,
                mailbox=mailbox,
                deliver=deliver,
                journal=target,
                limit=limit,
            )
        except Exception:
            _record_poll_status(state_path)
            raise
        status_error = _record_poll_status(state_path, result=result)
    if status_error:
        result["status_error"] = redact(status_error, password)[:200]
    return result


def _poll(
    *,
    config: Config | None = None,
    credentials_: tuple[str, str] | None = None,
    mailbox: Any | None = None,
    deliver: Callable[[str], Any] | None = None,
    journal: Path | None = None,
    limit: int = 20,
) -> dict[str, Any]:
    cfg = config or load_config()
    user, password = credentials_ or credentials()
    box = mailbox or ImapMailbox(cfg, user, password)
    target = journal or journal_path()
    with box:
        messages, total = box.fetch(max(0, limit), _retry_skips(target))
        return _process_mail(cfg, box, messages, total, deliver, target, password)


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8", "replace")).hexdigest()


def _index_reply_thread(threads: dict[str, set[str]], record: dict[str, Any]) -> None:
    if (record.get("kind"), record.get("status")) not in (
        ("outbound", "sending"), ("outbound", "sent"),
        ("inbound", "pending"), ("inbound", "delivered"), ("inbound", "delivery-failed"),
    ):
        return
    ref, message_id = record.get("thread"), record.get("message_id")
    if (isinstance(ref, str) and len(ref) <= 32 and REF_VALUE_RE.fullmatch(ref)
            and isinstance(message_id, str) and MESSAGE_ID_RE.fullmatch(message_id)
            and "[redacted]" not in message_id):
        threads.setdefault(message_id, set()).add(ref)


def _process_mail(
    cfg: Config, box: ImapMailbox, messages: list[Inbound], total: int,
    send_to_lead: Callable[[str], Any] | None, target: Path, password: str,
) -> dict[str, Any]:
    history = read_journal(target)
    threads: dict[str, set[str]] = {}
    for row in history:
        _index_reply_thread(threads, row)
    records = [row for row in history if row.get("kind") == "inbound"]
    seen = {record.get("message_key") or _digest(record["message_id"])
            for record in records if record.get("status") in {"delivered", "delivery-failed"}
            and record.get("message_id")}
    handled = {record["mailbox_key"] for record in records
               if record.get("mailbox_key") and record.get("status") != "pending"}
    pending = {record["message_key"]: record for record in records
               if record.get("message_key") and record.get("status") == "pending"}
    attempted = set()
    result: dict[str, Any] = {
        "fetched": total,
        "delivered": 0,
        "quarantined": 0,
        "skipped": 0,
        "failed": 0,
        "dropped": total - len(messages),
        "journal": str(target),
        "records": [],
    }
    for mail in messages:
        message_id = (mail.message_id or "").strip()
        message_key = _digest(message_id) if message_id else None
        status, reason = verdict(cfg, mail)
        if mail.mailbox_key in handled or (status == "ok" and message_key in seen):
            box.acknowledge(mail)
            result["skipped"] += 1
            continue
        if status == "ok" and message_key in attempted:
            continue
        clean_body = redact(strip_quoted(mail.body), password) if status == "ok" else ""
        parsed = parse_envelope(clean_body) if status == "ok" else ParsedEnvelope(None, "", None)
        subject = " ".join(redact(mail.subject, password).split())
        safe_id = redact(message_id, password)
        in_reply_to = redact(mail.in_reply_to, password)
        references = redact(mail.references, password)
        if parsed.envelope and parsed.envelope.message_id != safe_id:
            parsed = ParsedEnvelope(None, clean_body, "envelope message id does not match mail header")
        if (parsed.envelope and parsed.envelope.in_reply_to is not None
                and parsed.envelope.in_reply_to != in_reply_to):
            parsed = ParsedEnvelope(None, clean_body, "envelope reply id does not match mail header")
        refs = {
            ref for ref in BRACKETED_REF_RE.findall(subject)
            if len(ref) <= 32 and REF_VALUE_RE.fullmatch(ref)
        }
        reply_refs: set[str] = set()
        if status == "ok":
            parents = {
                parent for parent in (in_reply_to + " " + references).split()
                if parent != safe_id and MESSAGE_ID_RE.fullmatch(parent)
            }
            if mail.has_older_unfetched_mail and parents.difference(threads):
                # The oldest lane can supply a missing parent on a later poll.
                # Leave the reply unseen so its first delivery has that context.
                continue
            for parent in parents:
                reply_refs.update(threads.get(parent, ()))
        refs.update(reply_refs)
        if parsed.envelope:
            refs.add(parsed.envelope.ref)
            if len(refs) > 1:
                parsed = ParsedEnvelope(None, clean_body, "envelope ref conflicts with thread refs")
        ref = next(iter(refs)) if len(refs) == 1 else None
        message_kind = parsed.envelope.kind if parsed.envelope else ("answer" if ref and reply_refs else "status")
        body = parsed.body[:JOURNAL_BODY_LIMIT]
        previous = pending.get(message_key) if status == "ok" else None
        record = _record(
            kind="inbound",
            message_id=safe_id or None,
            message_key=message_key,
            mailbox_key=mail.mailbox_key or None,
            status="quarantined" if status != "ok" else "pending",
            sender=redact(mail.sender, password)[:SUMMARY_CHARS],
            recipient=redact(cfg.address, password),
            subject=subject[:SUMMARY_CHARS],
            thread=ref,
            message_kind=message_kind if status == "ok" else None,
            body=body,
            bytes=mail.size or len(body.encode("utf-8", "replace")),
            reason=reason,
            envelope=dataclasses.asdict(parsed.envelope) if parsed.envelope else None,
            envelope_error=parsed.error,
            in_reply_to=in_reply_to[:1000] or None,
            references=references[:2000] or None,
        )
        if previous is None:
            append_journal(record, target)
        else:
            record = {**previous, "mailbox_key": mail.mailbox_key or None}
        result["records"].append({"entry": record["entry"], "status": record["status"],
                                  "message_id": record["message_id"], "reason": reason})
        if record["status"] == "quarantined":
            result["quarantined"] += 1
            box.acknowledge(mail)
            continue
        attempted.add(message_key)
        _index_reply_thread(threads, record)
        try:
            text = _lead_text(record, target)
            receipt = (_say_lead(text, record["entry"]) if send_to_lead is None else send_to_lead(text))
            if receipt not in (0, None):
                raise RuntimeError("lead delivery did not confirm")
        except Exception as exc:
            if send_to_lead is None:
                _record_retry(target, mail.mailbox_key)
                result["failed"] += 1
                result["records"][-1]["reason"] = "lead handoff pending"
                continue
            final = dict(
                record, status="delivery-failed",
                reason=redact(str(exc), password)[:200],
            )
            result["failed"] += 1
        else:
            final = dict(record, status="delivered")
            result["delivered"] += 1
        append_journal(final, target)
        result["records"][-1].update(status=final["status"], reason=final["reason"])
        seen.add(message_key)
        box.acknowledge(mail)
    return result


@contextmanager
def _send_lock(journal: Path) -> Iterator[None]:
    # Use a separate path from the old exclusive-create lock for upgrades.
    path = journal.with_name(journal.name + ".send-os.lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + 6
    with path.open("a+b") as handle:
        while not _try_file_lock(handle):
            if time.monotonic() >= deadline:
                raise RuntimeError("hx muse send busy; retry when the current send finishes")
            time.sleep(0.05)
        yield


def send(
    subject: str,
    body: str,
    *,
    to: str = "muse",
    config: Config | None = None,
    credentials_: tuple[str, str] | None = None,
    sender: Any | None = None,
    journal: Path | None = None,
    now: dt.datetime | None = None,
    kind: str = "status",
    author: str = "lead",
    artifact_count: int = 0,
) -> dict[str, Any]:
    if to != "muse":
        raise ValueError("hx muse send --to muse is the only target; the other side is the Muse address")
    if "\n" in subject or "\r" in subject:
        raise ValueError("hx muse send subject must be one line")
    ref = thread_ref(subject)
    if not ref:
        raise ValueError("hx muse send needs a Jotarium ref in the subject, such as [Q-1154]")
    if len(set(REF_RE.findall(subject))) > 1:
        raise ValueError("hx muse send needs exactly one Jotarium ref in the subject")
    if error := _envelope_parts_error(ref, kind, author, artifact_count):
        raise ValueError(f"hx muse envelope {error}")
    cfg = config or load_config()
    user, password = credentials_ or credentials()
    target = journal or journal_path()
    clean = redact(body, password).strip()
    subject = redact(subject, password)
    if thread_ref(subject) != ref or redact(author, password) != author:
        raise ValueError("hx muse thread metadata contains a secret")
    if password and (password in cfg.address or password in cfg.muse_address):
        raise ValueError("hx muse mailbox addresses contain the app password")
    if not clean:
        raise ValueError("hx muse send body is empty after redaction")
    domain = (cfg.address.rsplit("@", 1)[-1] or "hx-muse.local").strip("> ")
    message = EmailMessage()
    message["From"] = cfg.address
    message["To"] = cfg.muse_address
    message["Message-ID"] = f"<hx-{uuid.uuid4().hex}@{domain}>"
    with _send_lock(target):
        moment = now or dt.datetime.now(dt.timezone.utc)
        message["Date"] = email.utils.format_datetime(moment)
        records = read_journal(target)
        recent = _sends_in_window(records, moment)
        if recent >= cfg.max_sends_per_hour:
            raise ValueError(
                f"hx muse rate limit: {cfg.max_sends_per_hour} sends per hour; "
                f"{recent} slots used in the last hour"
            )
        # A confirmation updates the reserved position without moving it later
        # in the chain if a reply arrived while SMTP was finishing.
        thread = {
            row["message_id"]: row for row in records
            if row.get("thread") == ref
            and (row.get("kind"), row.get("status")) in {
                ("inbound", "delivered"), ("outbound", "sending"), ("outbound", "sent"),
            }
            and isinstance(row.get("message_id"), str)
            and MESSAGE_ID_RE.fullmatch(row["message_id"])
            and len(row["message_id"]) <= 768
            and redact(row["message_id"], password) == row["message_id"]
            and "[redacted]" not in row["message_id"]
        }
        previous_id = next(reversed(thread), None)
        if previous_id is not None:
            original = next((row["subject"] for row in thread.values()
                             if thread_ref(row.get("subject")) == ref), subject)
            subject = "Re: " + re.sub(r"^(?:re:\s*)+", "", " ".join(redact(original, password).split()),
                                       flags=re.IGNORECASE)
            parent = thread[previous_id]
            history = redact(str(parent.get("references") or parent.get("in_reply_to") or ""), password)
            chain = list(dict.fromkeys(
                value for value in history.split()
                if MESSAGE_ID_RE.fullmatch(value) and "[redacted]" not in value and value != previous_id
            ))
            while chain and len(" ".join([*chain, previous_id])) > 1800:
                chain.pop(0)
            message["In-Reply-To"] = previous_id
            message["References"] = " ".join([*chain, previous_id])
        message["Subject"] = subject
        envelope = make_envelope(ref, kind, author, artifact_count, str(message["Message-ID"]), previous_id)
        wire_body = render_envelope(envelope, clean)
        size = len(wire_body.encode("utf-8"))
        if size > cfg.max_message_bytes:
            raise ValueError(f"hx muse send body is {size} bytes over {cfg.max_message_bytes}")
        message.set_content(wire_body)
        reservation = _record(
            at=moment,
            kind="outbound",
            message_id=message["Message-ID"],
            status="sending",
            subject=subject,
            thread=ref,
            in_reply_to=message["In-Reply-To"],
            references=message["References"],
        )
        append_journal(reservation, target)
        try:
            (sender or SmtpSender(cfg, user, password)).send(message)
        except Exception:
            raise RuntimeError("SMTP send failed") from None
        record = dict(
            reservation,
            status="sent",
            sender=cfg.address,
            recipient=cfg.muse_address,
            body=clean[:JOURNAL_BODY_LIMIT],
            bytes=size,
            envelope=dataclasses.asdict(envelope),
            envelope_error=None,
        )
        append_journal(record, target)
    return {
        "message_id": message["Message-ID"],
        "thread": ref,
        "kind": envelope.kind,
        "author": envelope.author,
        "artifact_count": envelope.artifact_count,
        "to": cfg.muse_address,
        "bytes": size,
        "reply_to": message["In-Reply-To"],
        "journal": str(target),
        "entry": record["entry"],
    }


def status(*, config: Config | None = None, journal: Path | None = None,
           now: dt.datetime | None = None, state: Path | None = None,
           legacy_scan: LegacyTaskScan | None = None) -> dict[str, Any]:
    target = journal or journal_path(state)
    state_path = _state_dir_for(journal, state)
    user = (os.environ.get(ENV_USER) or "").strip()
    password = os.environ.get(ENV_PASSWORD) or ""
    cfg: Config | None
    error: str | None = None
    try:
        cfg = config or load_config()
    except (OSError, ValueError) as exc:
        cfg = None
        error = redact(str(exc), password)
    records = read_journal(target)
    moment = now or dt.datetime.now(dt.timezone.utc)
    counts: dict[str, int] = {}
    for record in records:
        kind, state_name = record.get("kind"), record.get("status")
        if not (kind == "inbound" and state_name in ("pending", "delivered", "delivery-failed", "quarantined")
                or kind == "outbound" and state_name in ("sending", "sent")):
            continue
        key = f"{kind}:{state_name}"
        counts[key] = counts.get(key, 0) + 1
    watcher = inspect_watch_lock(state_path / WATCH_LOCK_NAME)
    watcher["path"] = redact(watcher["path"], password)
    scan = legacy_scan if legacy_scan is not None else legacy_logon_tasks()
    legacy_error = redact(scan.error, password) if scan.error else None
    return {
        "config": redact(str(config_path()), password),
        "config_ok": cfg is not None,
        "config_error": error,
        "address": redact(cfg.address, password) if cfg else None,
        "muse_address": redact(cfg.muse_address, password) if cfg else None,
        "credentials": "set" if user and password else "missing",
        "journal": redact(str(target), password),
        "journal_exists": target.exists(),
        "entries": len(records),
        "counts": counts,
        "sends_last_hour": _sends_in_window(records, moment),
        "max_sends_per_hour": cfg.max_sends_per_hour if cfg else None,
        "last_poll": _read_poll_status(state_path),
        "watcher": watcher,
        "legacy_tasks": [dataclasses.asdict(task) for task in scan.tasks],
        "legacy_task_error": legacy_error,
    }


def render_poll(result: dict[str, Any]) -> str:
    lines = [
        f"hx muse poll: fetched {result['fetched']}, delivered {result['delivered']}, "
        f"quarantined {result['quarantined']}, skipped {result['skipped']}, "
        f"failed {result['failed']}, dropped {result['dropped']}",
    ]
    for record in result["records"]:
        suffix = f" ({record['reason']})" if record.get("reason") else ""
        lines.append(f"  {record['status']} {record['entry']}{suffix}")
    lines.append(f"journal {result['journal']}")
    return "\n".join(lines)


def render_send(result: dict[str, Any]) -> str:
    return (
        f"hx muse send: sent {result['bytes']} bytes to {result['to']} "
        f"on thread {result['thread']} ({result['message_id']})"
    )


def render_status(result: dict[str, Any]) -> str:
    lines = ["hx muse status"]
    if result["config_ok"]:
        lines.append(f"config {result['config']}")
        lines.append(f"address {result['address']}  muse {result['muse_address']}")
    else:
        lines.append(f"config missing or invalid at {result['config']}")
        if result["config_error"]:
            lines.append(f"  {result['config_error']}")
    lines.append(f"credentials {result['credentials']}")
    lines.append(
        f"journal {result['journal']} ({result['entries']} entries, exists {result['journal_exists']})"
    )
    for key in sorted(result["counts"]):
        lines.append(f"  {key} {result['counts'][key]}")
    limit = result["max_sends_per_hour"]
    lines.append(
        f"sends last hour {result['sends_last_hour']}"
        + (f" of {limit}" if limit is not None else "")
    )
    last_poll = result.get("last_poll")
    if not last_poll:
        lines.append("last poll never")
    elif last_poll.get("ok"):
        counts = ", ".join(
            f"{key} {last_poll.get(key, 0)}"
            for key in POLL_COUNTS
        )
        lines.append(f"last poll {last_poll.get('at')} ({counts})")
    else:
        lines.append(f"last poll {last_poll['at']} failed")
    watcher = result.get("watcher") or {}
    if watcher.get("held"):
        owner = f" by pid {watcher['pid']}" if watcher.get("pid") else ""
        lines.append(f"watcher lock held{owner}")
    elif watcher.get("state") == "corrupt":
        lines.append("watcher lock unreadable")
    else:
        lines.append("watcher lock free")
    legacy_tasks = result.get("legacy_tasks") or []
    if legacy_tasks:
        lines.append("legacy logon task installed; hx will not remove it")
        for task in legacy_tasks:
            task_path = task.get("path") or "\\"
            lines.append(
                f"  {task['name']} at {task_path}; "
                f"remove it with: {task['remove_command']}"
            )
    elif result.get("legacy_task_error"):
        lines.append(f"legacy logon task unknown ({result['legacy_task_error']})")
    return "\n".join(lines)


def watch(
    *,
    config: Config | None = None,
    credentials_: tuple[str, str] | None = None,
    mailbox: Any | None = None,
    deliver: Callable[[str], Any] | None = None,
    journal: Path | None = None,
    state: Path | None = None,
    limit: int = 20,
    interval_seconds: float = WATCH_INTERVAL_SECONDS,
    iterations: int | None = None,
    sleep: Callable[[float], Any] = time.sleep,
    poll_once: Callable[[], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    if not math.isfinite(interval_seconds) or interval_seconds <= 0:
        raise ValueError("hx muse watch interval must be positive and finite")
    if iterations is not None and iterations < 1:
        raise ValueError("hx muse watch iterations must be positive")
    target = journal or journal_path(state)
    state_path = _state_dir_for(journal, state)
    password = credentials_[1] if credentials_ else os.environ.get(ENV_PASSWORD, "")
    runs: list[dict[str, Any]] = []
    with WatchLock(state_path / WATCH_LOCK_NAME):
        while iterations is None or len(runs) < iterations:
            started = time.monotonic()
            try:
                if poll_once is not None:
                    outcome = poll_once()
                else:
                    outcome = poll(
                        config=config,
                        credentials_=credentials_,
                        mailbox=mailbox,
                        deliver=deliver,
                        journal=target,
                        state=state_path,
                        limit=limit,
                    )
                if iterations is not None:
                    runs.append({"ok": True, "result": outcome})
            except Exception as exc:
                if iterations is not None:
                    runs.append({"ok": False, "error": redact(str(exc), password)[:500]})
            if iterations is not None and len(runs) >= iterations:
                break
            sleep(max(0.0, interval_seconds - (time.monotonic() - started)))
    return {
        "polled": len(runs),
        "runs": runs,
        "interval_seconds": interval_seconds,
        "lock": str(state_path / WATCH_LOCK_NAME),
    }


def render_watch(result: dict[str, Any]) -> str:
    lines = [f"hx muse watch: polled {result['polled']} time(s), interval {result['interval_seconds']} seconds"]
    for index, run in enumerate(result["runs"], 1):
        if run["ok"]:
            outcome = run["result"]
            lines.append(
                f"  poll {index}: fetched {outcome.get('fetched', 0)}, delivered {outcome.get('delivered', 0)}, "
                f"quarantined {outcome.get('quarantined', 0)}, skipped {outcome.get('skipped', 0)}, "
                f"failed {outcome.get('failed', 0)}"
            )
        else:
            lines.append(f"  poll {index}: failed: {run['error']}")
    lines.append(f"lock {result['lock']}")
    return "\n".join(lines)


def _ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _remove_task_command(name: str, path: str) -> str:
    command = f"Unregister-ScheduledTask -TaskName {_ps_quote(name)}"
    if path:
        command += f" -TaskPath {_ps_quote(path)}"
    return command + " -Confirm:$false"


LEGACY_TASK_QUERY = r"""
$matched = @()
Get-ScheduledTask -ErrorAction SilentlyContinue | ForEach-Object {
    foreach ($action in @($_.Actions)) {
        $command = ((@($action.Execute, $action.Arguments) | Where-Object { $_ }) -join ' ')
        if ($command -match '__MUSE_WATCH_PATTERN__') {
            $matched += [pscustomobject]@{ name = $_.TaskName; path = $_.TaskPath }
            break
        }
    }
}
ConvertTo-Json -Compress -InputObject $matched
""".replace("__MUSE_WATCH_PATTERN__", LEGACY_TASK_WATCH_PATTERN)


def legacy_logon_tasks(runner: Callable[..., Any] | None = None) -> LegacyTaskScan:
    """Scheduled tasks that still run the removed watcher; detection only, never removal."""
    if os.name != "nt":
        return LegacyTaskScan(())
    try:
        completed = (runner or spawn.run)(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", LEGACY_TASK_QUERY],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=20,
        )
    except (OSError, TypeError, ValueError, subprocess.SubprocessError) as exc:
        return LegacyTaskScan((), str(exc)[:200])
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or f"exit {completed.returncode}").strip()
        return LegacyTaskScan((), detail[:200])
    try:
        rows = json.loads(completed.stdout or "[]")
    except (TypeError, ValueError) as exc:
        return LegacyTaskScan((), f"unreadable task query result: {exc}")
    if isinstance(rows, dict):
        rows = [rows]
    if not isinstance(rows, list):
        return LegacyTaskScan((), "unreadable task query result")
    tasks = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        name = str(row.get("name") or "")
        path = str(row.get("path") or "\\")
        if name:
            tasks.append(LegacyTask(name, path, _remove_task_command(name, path)))
    return LegacyTaskScan(tuple(tasks))


class ImapMailbox:
    """The only place that logs in to the mailbox; credentials never leave it."""

    def __init__(self, config: Config, user: str, password: str) -> None:
        self._config = config
        self._user = user
        self._password = password

    def __enter__(self) -> ImapMailbox:
        self._connection = None
        try:
            self._connection = imaplib.IMAP4_SSL(
                self._config.imap_host, self._config.imap_port, ssl_context=ssl.create_default_context(),
                timeout=30,
            )
            self._connection.login(self._user, self._password)
            self._require_ok(self._connection.select("INBOX"))
            _, validity = self._connection.response("UIDVALIDITY")
            if not validity or not validity[0] or not validity[0].isdigit():
                raise RuntimeError("IMAP did not report UIDVALIDITY")
            self._namespace = f"{self._config.imap_host}/{self._user}/{validity[0].decode('ascii')}"
        except Exception:
            self.__exit__(None, None, None)
            raise RuntimeError("IMAP login or mailbox selection failed") from None
        return self

    def __exit__(self, *_exc: Any) -> None:
        if self._connection is not None:
            try:
                self._connection.logout()
            except Exception:
                pass

    @staticmethod
    def _require_ok(result):
        status, data = result
        if status != "OK":
            raise RuntimeError("IMAP command failed")
        return data

    def _uid(self, command: str, *args):
        try:
            return self._require_ok(self._connection.uid(command, *args))
        except Exception:
            raise RuntimeError(f"IMAP {command} failed") from None

    def fetch(self, limit: int, skip_keys: set[str] | None = None) -> tuple[list[Inbound], int]:
        data = self._uid("SEARCH", None, "UNSEEN")
        numbers = (data[0] or b"").split()
        for uid in numbers:
            if not uid.isdigit():
                raise RuntimeError("IMAP returned an invalid UID")
        skip = skip_keys or set()
        eligible = [
            uid for uid in numbers
            if _digest(f"{self._namespace}/{uid.decode('ascii')}") not in skip
        ]
        # Within a batch, process UIDs ascending so reply threading sees its
        # parent. Across polls, reserve part of the limit for the oldest
        # unseen and spend the rest on the newest: a fresh reply is never
        # behind the backlog, and an old message still progresses. Recently
        # failed pending mail is skipped for a backoff window, so it cannot
        # hold a slot forever.
        reserve = limit // 4 if limit > 4 else (1 if limit > 1 else 0)
        newest_count = max(0, limit - reserve)
        selected = set(eligible[:reserve])
        if newest_count:
            selected.update(eligible[-newest_count:])
        oldest_unfetched = min(
            (int(uid) for uid in eligible if uid not in selected),
            default=None,
        ) if reserve else None
        found = []
        max_bytes = self._config.max_message_bytes
        for uid in sorted(selected, key=lambda value: int(value)):
            mailbox_key = _digest(f"{self._namespace}/{uid.decode('ascii')}")
            raw = self._uid("FETCH", uid, f"(RFC822.SIZE BODY.PEEK[]<0.{max_bytes + 1}>)")
            literal = next((part for part in raw if isinstance(part, tuple)), None)
            if literal is None:
                continue
            metadata = b" ".join(part[0] if isinstance(part, tuple) else part
                                 for part in raw if isinstance(part, (tuple, bytes)))
            size_match = IMAP_SIZE_RE.search(metadata)
            if not size_match:
                raise RuntimeError("IMAP did not report message size")
            size = int(size_match[1])
            if size > max_bytes:
                found.append(Inbound("", "", "", "", size=size, uid=uid, mailbox_key=mailbox_key))
                continue
            if len(literal[1]) != size:
                raise RuntimeError("IMAP returned an incomplete message")
            mail = _parse_mail(literal[1], uid, mailbox_key)
            if oldest_unfetched is not None and oldest_unfetched < int(uid):
                mail = dataclasses.replace(mail, has_older_unfetched_mail=True)
            found.append(mail)
        return found, len(numbers)

    def acknowledge(self, mail: Inbound) -> None:
        self._uid("STORE", mail.uid, "+FLAGS.SILENT", "\\Seen")


class SmtpSender:
    def __init__(self, config: Config, user: str, password: str) -> None:
        self._config = config
        self._user = user
        self._password = password

    def send(self, message: EmailMessage) -> None:
        with smtplib.SMTP_SSL(self._config.smtp_host, self._config.smtp_port, timeout=30,
                              context=ssl.create_default_context()) as client:
            client.login(self._user, self._password)
            client.send_message(message)


def _parse_mail(raw: bytes, uid: bytes, mailbox_key: str) -> Inbound:
    try:
        message = email.message_from_bytes(raw, policy=policy.default)
        from_headers = message.get_all("From", [])
        sender = ""
        if len(from_headers) == 1 and not from_headers[0].defects and len(from_headers[0].addresses) == 1:
            sender = str(from_headers[0].addresses[0])
        ids = message.get_all("Message-ID", [])
        body = _plain_body(message)
        in_reply_headers = message.get_all("In-Reply-To", [])
        reference_headers = message.get_all("References", [])
        return Inbound(
            message_id=str(ids[0]).strip() if len(ids) == 1 and not ids[0].defects else "",
            sender=sender,
            subject=str(message.get("Subject", "")),
            body=body,
            auth=tuple(str(value) for value in message.get_all("Authentication-Results", [])),
            size=len(raw),
            uid=uid,
            mailbox_key=mailbox_key,
            content_error="" if body.strip() else "no plain-text body",
            in_reply_to=(str(in_reply_headers[0]).strip()
                         if len(in_reply_headers) == 1 and not in_reply_headers[0].defects else ""),
            references=(str(reference_headers[0]).strip()
                        if len(reference_headers) == 1 and not reference_headers[0].defects else ""),
        )
    except (RecursionError, ValueError, TypeError, IndexError, email.errors.MessageError):
        return Inbound("", "", "", "", size=len(raw), uid=uid, mailbox_key=mailbox_key,
                       content_error="malformed MIME message")


def _plain_body(message: EmailMessage) -> str:
    part = message.get_body(preferencelist=("plain",))
    if part is None or part.get_filename():
        return ""
    try:
        return part.get_content()
    except (LookupError, UnicodeDecodeError):
        payload = part.get_payload(decode=True) or b""
        return payload.decode("utf-8", "replace")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="hx muse", description="Muse Mail bridge: poll Muse mail and send as the lead."
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    poll_p = sub.add_parser("poll", help="fetch new Muse mail and hand it to the lead")
    poll_p.add_argument("--limit", type=int, default=20)
    poll_p.add_argument("--json", action="store_true", dest="as_json")
    send_p = sub.add_parser("send", help="send one plain-text message to Muse")
    send_p.add_argument("--to", default="muse")
    send_p.add_argument("--subject", required=True)
    send_p.add_argument("--body-file", required=True)
    send_p.add_argument("--kind", choices=ENVELOPE_KINDS, default="status")
    send_p.add_argument("--author", default="lead")
    send_p.add_argument("--artifact-count", type=int, default=0)
    send_p.add_argument("--json", action="store_true", dest="as_json")
    watch_p = sub.add_parser("watch", help="poll Muse mail every five minutes")
    watch_p.add_argument("--limit", type=int, default=20)
    watch_p.add_argument("--interval-seconds", type=float, default=WATCH_INTERVAL_SECONDS)
    watch_p.add_argument("--once", action="store_true")
    watch_p.add_argument("--json", action="store_true", dest="as_json")
    status_p = sub.add_parser("status", help="show config, journal, watcher and rate-limit state")
    status_p.add_argument("--json", action="store_true", dest="as_json")
    args = parser.parse_args(argv)
    if args.cmd == "poll":
        result = poll(limit=args.limit)
        print(json.dumps(result, indent=2) if args.as_json else render_poll(result))
        return 0
    if args.cmd == "send":
        body = Path(args.body_file).read_text(encoding="utf-8-sig")
        result = send(
            args.subject,
            body,
            to=args.to,
            kind=args.kind,
            author=args.author,
            artifact_count=args.artifact_count,
        )
        print(json.dumps(result, indent=2) if args.as_json else render_send(result))
        return 0
    if args.cmd == "watch":
        result = watch(
            limit=args.limit,
            interval_seconds=args.interval_seconds,
            iterations=1 if args.once else None,
        )
        print(json.dumps(result, indent=2) if args.as_json else render_watch(result))
        return 0
    result = status()
    print(json.dumps(result, indent=2) if args.as_json else render_status(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
