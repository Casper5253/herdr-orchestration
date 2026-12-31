from __future__ import annotations

import datetime
import hashlib
import json
import os
import re
import time
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

from hx import briefs, cloud_brief, host, ledger, paths

CLAIM_STALE_SECONDS = 120
RETRYABLE_STATES = frozenset({"pending", "queued-busy"})
FINISHED_STATES = frozenset({"delivered", "swept", "failed", "cancelled", "expired"})
_BRIEF_POINTER = re.compile(r"\.hx[\\/]briefs[\\/]", re.IGNORECASE)
_CONTROL_TEXT = re.compile(r"^\s*Control\s*:", re.IGNORECASE)

_OUTCOME_WORDS = {
    "delivered": "submitted",
    "swept": "delivered",
    "queued-busy": "queued-busy",
    "awaiting-input": "awaiting-input",
    "pending": "pending",
    "accepted": "kept",
    "uncertain": "uncertain",
    "failed": "failed",
    "cancelled": "cancelled",
}

_HISTORY_WORDS = {
    "pending": "held",
    "queued-busy": "queued-busy",
    "awaiting-input": "awaiting-input",
    "accepted": "accepted",
    "swept": "submitted",
    "delivered": "submitted",
    "uncertain": "uncertain",
    "failed": "failed",
    "cancelled": "cancelled",
    "expired": "expired",
}

def _now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def _sender_key(member: host.Member) -> str:
    """A path-safe outbox key built only from validated team and role labels.

    The separator is not allowed in a label, so tuples that join to the same
    display name (`dev-foo`+`bar` and `dev`+`foo-bar`) get distinct keys.
    """
    team = str(member["team"])
    role = str(member["role"])
    if not host.HC_LABEL.fullmatch(team) or not host.HC_LABEL.fullmatch(role):
        raise ValueError("sender has no valid team and role labels for an outbox key")
    return f"{team}__{role}"


def _outbox_dir(sender_key: str, *, legacy: bool = False) -> Path:
    team, sep, role = sender_key.partition("__")
    if not sep or not host.HC_LABEL.fullmatch(team) or not host.HC_LABEL.fullmatch(role):
        raise ValueError("invalid outbox sender key")
    base = (paths.hx_dir() / "outbox").resolve()
    directory = (base / (f"{team}-{role}" if legacy else sender_key)).resolve()
    if directory.parent != base:
        raise ValueError("outbox path escapes its sender directory")
    return directory


def archived_record(sender_key: str, message_id: str) -> tuple[Path, dict] | None:
    """Look up a finished record by exact ID. Never enumerate history during a send."""
    if not re.fullmatch(r"[0-9a-f]{32}", message_id):
        return None
    root = paths.hx_dir() / "outbox-archive"
    if not root.is_dir() or root.resolve() != root:
        return None
    team, _, role = sender_key.partition("__")
    matches = []
    for directory in _sender_directories(sender_key, root):
        path = directory / f"{message_id}.json"
        if path.resolve() != path or not path.is_file():
            continue
        record = scanned_record(path)
        if (record and record.get("id") == message_id and record.get("sender") == f"{team}-{role}"
                and (record.get("sender_key") == sender_key or (record.get("sender_key") is None and "-" not in role))
                and _record_state(record) in FINISHED_STATES):
            matches.append((path, record))
    return matches[0] if len(matches) == 1 else None


def _atomic_write(path: Path, text: str) -> None:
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


def _task_from_brief_pointer(body: str, project_root: Path | None = None) -> str | None:
    if cloud_brief.is_pointer(body or ""):
        try:
            published = cloud_brief.parse(body)
            return published.task if published else None
        except ValueError:
            return None
    if not _BRIEF_POINTER.search(body or ""):
        return None
    directory = (project_root / ".hx" / "briefs") if project_root is not None else None
    try:
        pointers = briefs.dispatch_paths(body, directory)
    except (OSError, ValueError):
        return None
    for path in reversed(pointers):
        try:
            refs = briefs.refs_for(path)
        except (OSError, ValueError):
            refs = []
        if refs:
            return refs[-1]
        match = re.fullmatch(r"([PFQ])[-_](\d+)", path.stem, re.IGNORECASE)
        if match:
            return f"{match.group(1).upper()}-{int(match.group(2))}"
    return None


def _record_project_root(path: Path) -> Path | None:
    try:
        parents = path.resolve().parents
    except OSError:
        return None
    for index in range(len(parents) - 2):
        if parents[index].name.lower() == "outbox" and parents[index + 1].name.lower() == ".hx":
            return parents[index + 2]
    return None


def prepare_brief(target: str, body: str) -> Path:
    """Keep interrupted lookups inspectable outside all replayable sender directories."""
    directory = paths.hx_dir() / "outbox" / ".preparing"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / (uuid.uuid4().hex + ".request")
    request = dict(id=path.stem, target=target, body=body, state="preparing", created_at=_now())
    _atomic_write(path, json.dumps(request) + "\n")
    return path


def _control_text(body: object) -> bool:
    return isinstance(body, str) and bool(_CONTROL_TEXT.match(body))


def _control_message(record: dict) -> bool:
    """Whether a stored control label means real steering, not a legacy forced send."""
    if record.get("control") is not True:
        return False
    return bool(record.get("now") is True or record.get("control_declared") is True
                or _control_text(record.get("body"))
                or record.get("cloud_control_receipt") or record.get("cloud_control_binding"))


def _expiry_notice(reason: str | None) -> dict:
    return {"state": "needed", "reason": reason or "expired", "at": _now()}


def _reset_path(path: Path) -> Path:
    return path.with_suffix(".reset")


def _reset_pending(path: Path, record: dict) -> bool:
    return bool(record.get("notice_reset") or _reset_path(path).exists())


def _settle_reset_notice(path: Path, record: dict) -> None:
    """Apply a reset under the record claim without rewriting a later receipt."""
    state = _record_state(record)
    if state in RETRYABLE_STATES or (state not in FINISHED_STATES
                                     and record.get("receipt") in ("queued", "staged", "awaiting-input")):
        state = "cancelled"
    if state in {"cancelled", "uncertain", "expired", "accepted"} and not record.get("notice_reset"):
        _write_state(path, state, history_extra="team reset",
                     notice_reset="target closed or cleared by team reset")
    _reset_path(path).unlink(missing_ok=True)


def _reset_mail(path: Path, record: dict) -> None:
    """A busy writer owns the JSON. Leave a durable request beside its immutable ID."""
    if _claim(path) != "claimed":
        _atomic_write(_reset_path(path), "target closed or cleared by team reset\n")
        return
    try:
        current = _read_record(path)
        if current and current.get("target") == record.get("target"):
            _settle_reset_notice(path, current)
    finally:
        _release_claim(path)


def _notice_gate(root: Path):
    # Serialize reset with the last eligibility check and the input operation.
    return ledger.LeaseLock(root / ".notice-dispatch.lock")


def _write_outbox(sender_key: str, sender: str, target: str, body: str, text: str,
                  *, task_id: str | None = None, session_id: str | None = None,
                  expires_at: str | None = None, supersedes: str | None = None,
                  control: bool = False, forced: bool = False, control_declared: bool = False,
                  unverified_sender: str | None = None,
                  now: bool = False, topic: str | None = None,
                  message_id: str | None = None, cloud_repo: str | None = None,
                  preparing: Path | None = None) -> Path:
    directory = _outbox_dir(sender_key)
    directory.mkdir(parents=True, exist_ok=True)
    message_id = preparing.stem if preparing else message_id or uuid.uuid4().hex
    created_at = _now()
    brief_fingerprints = _local_brief_fingerprints(body, _briefs_directory_for_outbox(directory))
    if task_id is None:
        task_id = _task_from_brief_pointer(body) or (cloud_brief.control_task(body) if control else None)
    record = {
        "id": message_id,
        "sender": sender,
        "sender_key": sender_key,
        "target": target,
        "body": body,
        "text": text,
        "created_at": created_at,
        "updated_at": created_at,
        "state": "pending",
        "history": [{"state": "held", "at": created_at}],
        "delivered": False,
        "delivered_at": None,
        "task_id": task_id,
        "session_id": session_id,
        "expires_at": expires_at,
        **({"brief_fingerprints": brief_fingerprints} if brief_fingerprints else {}),
        "supersedes": supersedes,
        **({"now": True} if now else {}),
        **({"waiting_since": created_at} if now else {}),
        **({"topic": topic} if topic else {}),
        **({"cloud_repo": cloud_repo} if cloud_repo else {}),
        "control": bool(control),
        "forced": bool(forced),
        **({"control_declared": True} if control_declared else {}),
        "unverified_sender": unverified_sender,
    }
    path = directory / f"{message_id}.json"
    _atomic_write(preparing or path, json.dumps(record, indent=2) + "\n")
    if preparing:
        preparing.replace(path)
    return path


def _read_record(path: Path) -> dict | None:
    try:
        with open(path, "rb") as handle:
            record = json.loads(handle.read().decode("utf-8"))
    except (OSError, ValueError):
        return None
    return record if isinstance(record, dict) else None


def _record_state(record: dict) -> str:
    state = record.get("state")
    if state == "accepted" and record.get("receipt") == "awaiting-input":
        return "awaiting-input"
    if state in ("pending", "queued-busy", "accepted", "swept", "delivered",
                 "uncertain", "awaiting-input", "failed", "cancelled", "expired"):
        return state
    return "delivered" if record.get("delivered") else "pending"


def _history_entries(record: dict) -> list:
    history = record.get("history")
    return history if isinstance(history, list) else []


def _history_last(record: dict) -> tuple[str, str | None]:
    for entry in reversed(_history_entries(record)):
        if isinstance(entry, dict) and entry.get("state"):
            return str(entry["state"]), entry.get("at")
    return _HISTORY_WORDS.get(_record_state(record), "held"), (
        record.get("updated_at") or record.get("created_at"))


def _history_first_held(record: dict) -> str | None:
    for entry in _history_entries(record):
        if (isinstance(entry, dict) and entry.get("state") in ("held", "queued-busy")
                and entry.get("at")):
            return str(entry["at"])
    return record.get("created_at") or record.get("updated_at")


def _history_line(record: dict) -> str:
    parts: list[str] = []
    for entry in _history_entries(record):
        if not isinstance(entry, dict) or not entry.get("state"):
            continue
        part = f"{entry['state']} {entry.get('at') or 'unknown time'}"
        if entry.get("note"):
            part += f" ({entry['note']})"
        parts.append(part)
    return ", ".join(parts)


def _next_step(record: dict) -> str:
    state = _record_state(record)
    receipt = record.get("receipt")
    if state == "queued-busy":
        return "delivered when the receiver is idle, oldest first"
    if state == "pending":
        return "retried after its current hold clears"
    if state == "awaiting-input":
        return "the original session is watched; nothing is resent"
    if state == "accepted":
        return "the lead sweep reads it; nothing is resent"
    if state == "uncertain" and receipt == "staged":
        return "check the receiver composer and history; no automatic key or resend"
    if state == "uncertain" and receipt == "queued":
        return "the receiver queue is checked; nothing is resent"
    if state == "uncertain":
        return "reconcile the receiver history before any resend"
    return "no automatic send"


def _state_line(record: dict) -> str:
    last, at = _history_last(record)
    line = f"{last} since {at}; first held {_history_first_held(record)}"
    history = _history_line(record)
    if history:
        line = f"{line}; history: {history}"
    waiting = record.get("note")
    if not waiting:
        for entry in reversed(_history_entries(record)):
            if isinstance(entry, dict) and entry.get("note"):
                waiting = entry["note"]
                break
    waiting = waiting or _record_state(record)
    return f"{line}; waiting for {waiting}; next: {_next_step(record)}"


def _write_state(path: Path, state: str, *, history_extra: str | None = None,
                 **fields: object) -> None:
    record = _read_record(path)
    if record is None:
        return
    history = _history_entries(record)
    if not history:
        prior = _HISTORY_WORDS.get(_record_state(record))
        if prior is not None:
            history.append({
                "state": prior,
                "at": record.get("created_at") or record.get("updated_at") or _now(),
            })
    # The transport intent and the first inconclusive receipt share a state.
    # Record that outcome once, even when the state word does not change.
    first_uncertain_receipt = (state == "uncertain" and fields.get("receipt") == "uncertain"
                               and record.get("receipt") != "uncertain")
    prior_queued_at = record.get("queued_at")
    prior_waiting_since = record.get("waiting_since")
    record.update(fields)
    if prior_queued_at is not None:
        record["queued_at"] = prior_queued_at
    if record.get("now") is True and state in RETRYABLE_STATES:
        record["waiting_since"] = (prior_waiting_since or record.get("waiting_since")
                                   or prior_queued_at or record.get("created_at"))
    # Older senders treat unknown states as pending. They must also keep
    # an in-flight Codex paste out of replay during a rolling update.
    if state == "awaiting-input":
        record.update(state="accepted", receipt=state)
    else:
        if record.get("receipt") == "awaiting-input":
            record.pop("receipt")
        record["state"] = state
    record["delivered"] = state == "delivered"
    record["updated_at"] = _now()
    if state == "delivered":
        record["delivered_at"] = record["updated_at"]
    mapped = (fields["receipt"] if state == "uncertain" and fields.get("receipt") in ("queued", "staged")
              else _HISTORY_WORDS.get(state))
    if mapped is not None and (
            not history or history[-1].get("state") != mapped or first_uncertain_receipt):
        entry = {"state": mapped, "at": record["updated_at"]}
        if fields.get("note") is not None:
            entry["note"] = fields["note"]
        history.append(entry)
    if history_extra and (not history or history[-1].get("state") != history_extra):
        history.append({"state": history_extra, "at": record["updated_at"]})
    record["history"] = history
    _atomic_write(path, json.dumps(record, indent=2) + "\n")


def _sender_directories(sender_key: str, outbox_root: Path | None = None) -> tuple[Path, Path]:
    if outbox_root is None:
        return _outbox_dir(sender_key), _outbox_dir(sender_key, legacy=True)
    team, sep, role = sender_key.partition("__")
    if not sep or not host.HC_LABEL.fullmatch(team) or not host.HC_LABEL.fullmatch(role):
        raise ValueError("invalid outbox sender key")
    base = outbox_root.resolve()
    current = (base / sender_key).resolve()
    legacy = (base / f"{team}-{role}").resolve()
    if current.parent != base or legacy.parent != base:
        raise ValueError("outbox path escapes its sender directory")
    return current, legacy


_reads = ContextVar("outbox_reads", default=None)


@contextmanager
def command_reads():
    """Share sibling reads within a command. Claims still use _read_record directly."""
    token = _reads.set({})
    try:
        with paths.in_project(paths.project_root()):
            yield
    finally:
        _reads.reset(token)


def scan_entry(filename, info):
    cache = _reads.get()
    stamp = info.st_mtime_ns, info.st_size
    cached = cache.get(filename) if cache is not None else None
    if cached is None or cached[0] != stamp:
        path = Path(filename)
        cached = stamp, (path, _read_record(path))
        if cache is not None:
            cache[filename] = cached
    return cached[1]


def scanned_record(path: Path) -> dict | None:
    try:
        return scan_entry(str(path), path.stat())[1]
    except OSError:
        return None


def directory_entries(directory, *, since=None):
    # Writers replace files atomically. Rescan names and stamps for every
    # supersession check so a sibling arriving mid-delivery is still seen.
    if not directory.is_dir():
        return
    index = {}
    team, sep, _ = directory.name.partition("__")
    if since is not None and sep and host.HC_LABEL.fullmatch(team):
        index = scanned_record(directory.parent.parent / f"drain-{team}.json") or {}
    with os.scandir(directory) as entries:
        for entry in entries:
            if not entry.name.lower().endswith(".json"):
                continue
            try:
                info = entry.stat()
            except FileNotFoundError:
                continue
            # Only order-dependent scans can discard older finished records.
            # Direct lookups, claims and historical proof always see the file.
            if index:
                old = index.get(directory.name + "/" + entry.name)
                if (isinstance(old, list) and len(old) == 4 and old[:2] == [info.st_mtime_ns, info.st_size]
                        and isinstance(old[2], (int, float)) and isinstance(old[3], (int, float))
                        and old[3] < since):
                    continue
            yield scan_entry(entry.path, info)


def _scan_sender_entries(
    sender_key: str,
    outbox_root: Path | None = None,
    *, since=None,
) -> list[tuple[Path, dict | None]]:
    entries = []
    for directory in set(_sender_directories(sender_key, outbox_root)):
        entries.extend(directory_entries(directory, since=since))
    return entries


def _cached_sender_entries(
    sender_key: str,
    scan_cache: dict,
    outbox_root: Path | None,
) -> list[tuple[Path, dict | None]]:
    directories = sorted(str(path) for path in _sender_directories(sender_key, outbox_root))
    key = sender_key, tuple(directories)
    if key not in scan_cache:
        scan_cache[key] = _scan_sender_entries(sender_key, outbox_root)
    return scan_cache[key]


def records_for(
    sender: str,
    *,
    _entries: list[tuple[Path, dict | None]] | None = None,
) -> list[tuple[str, Path, dict | None]]:
    entries = []
    scanned = _entries if _entries is not None else _scan_sender_entries(sender, since=float("inf"))
    for path, record in scanned:
        if record is not None and _record_state(record) in FINISHED_STATES:
            continue
        stamp = str(record.get("created_at") or "") if record else ""
        try:
            stamp = stamp or f"{path.stat().st_mtime:020.6f}"
        except OSError:
            stamp = f"{stamp}~"
        entries.append((stamp, path.name, path, record))
    entries.sort()
    return [(path, record, record and _record_state(record) or "corrupt")
            for _, _, path, record in entries]


def _all_records(sender_key: str, *, newer_than=None) -> list[dict]:
    from hx import context

    created = context._timestamp(newer_than)
    entries = _scan_sender_entries(sender_key, since=created.timestamp() if created else None)
    return [record for _path, record in entries if record is not None]


def _briefs_directory_for_outbox(outbox: Path) -> Path | None:
    if outbox.name == "outbox":
        return outbox.parent / ".hx" / "briefs"
    if outbox.parent.name == "outbox" and outbox.parent.parent.name == ".hx":
        return outbox.parent.parent.parent / ".hx" / "briefs"
    return None


def _briefs_directory_for_record_path(path: Path) -> Path | None:
    root = _record_project_root(path)
    return (root / ".hx" / "briefs") if root is not None else None


def _is_local_brief_pointer(body: object) -> bool:
    if not isinstance(body, str) or cloud_brief.is_pointer(body):
        return False
    try:
        return briefs.has_dispatch_pointer(body)
    except (TypeError, ValueError, OSError):
        return False


def _local_brief_fingerprints(body: object, directory: Path | None = None) -> list[str] | None:
    if not _is_local_brief_pointer(body):
        return None
    try:
        pointers = briefs.dispatch_paths(body, directory)
    except (briefs.BriefError, OSError, ValueError):
        return None
    if not pointers:
        return None
    try:
        return [hashlib.sha256(pointer.read_bytes()).hexdigest() for pointer in pointers]
    except OSError:
        return None


def _claim_path(path: Path) -> Path:
    return path.with_name(f"{path.name}.claim")


def _release_claim(path: Path) -> None:
    try:
        _claim_path(path).unlink()
    except OSError:
        pass


def _claim(path: Path) -> str:
    claim = _claim_path(path)
    try:
        fd = os.open(claim, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        try:
            age = time.time() - claim.stat().st_mtime
        except OSError:
            age = CLAIM_STALE_SECONDS + 1
        if age <= CLAIM_STALE_SECONDS:
            return "busy"
        record = _read_record(path)
        # A bound observation may run past the lease. Never steal the writer's
        # claim while its process is still alive, or rewind a completed intent.
        if record and record.get("proof"):
            try:
                owner = json.loads(claim.read_text(encoding="utf-8")).get("pid")
                if type(owner) is int and ledger._pid_alive(owner):
                    return "busy"
            except (OSError, ValueError, AttributeError):
                pass
        if record is not None and _record_state(record) not in RETRYABLE_STATES:
            _release_claim(path)
            return "stale"
        # The claimant may have delivered before dying; never replay it.
        _write_state(path, "uncertain", note="stale delivery claim")
        _release_claim(path)
        return "stale"
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps({"pid": os.getpid(), "at": _now()}))
            handle.flush()
            os.fsync(handle.fileno())
        # A normal queue retry can acquire the first claim after a reset.
        if _reset_path(path).exists():
            current = _read_record(path)
            if current is None:
                raise OSError("cannot reconcile reset with unreadable outbox record")
            _settle_reset_notice(path, current)
    except Exception:
        _release_claim(path)
        raise
    return "claimed"
