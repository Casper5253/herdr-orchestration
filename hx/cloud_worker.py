"""Reusable creator-provisioned Devin Cloud worker slots.

The registry is machine-local state, not repository state.  A slot name is the
stable identity; the session id behind it is replaceable when the creator
manually reprovisions a Free-mode cloud session.  These workers are only ever
resumed with ``devin --cloud -r``: this module has no new-session path and no
metered-session fallback.
"""

from __future__ import annotations

import datetime
import json
import os
import re
import stat
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Callable

from hx import devin, host, ledger, ocrun, paths, spawn

STATUSES = frozenset({"available", "busy", "attaching", "attached", "unavailable"})
REGISTRY_ENV = "HX_DEVIN_CLOUD_WORKERS"


class WorkerSlotRefusal(RuntimeError):
    """Raised when a named slot cannot accept work."""


class WorkerSlotNotFound(RuntimeError):
    """Raised when a named slot is not in the registry."""


def _utcnow() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def registry_path() -> Path:
    override = os.environ.get(REGISTRY_ENV)
    if override:
        return Path(override).expanduser()
    return Path.home() / ".herdr-team" / "devin-cloud-workers.json"


def _lock_path(path: Path) -> Path:
    return path.with_name(path.name + ".lock")


def _valid_terminal(value: Any) -> bool:
    return isinstance(value, str) and bool(value) and not value.startswith("-") and not any(map(str.isspace, value))


def _valid_holder_name(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip()) and not any(map(str.isspace, value.strip()))


def load_registry(path: Path | None = None, *, missing_ok: bool = True) -> dict[str, Any]:
    path = path or registry_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        if not missing_ok:
            raise
        return {"slots": []}
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid Devin cloud worker registry {path}: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("slots"), list):
        raise ValueError(f"invalid Devin cloud worker registry {path}: top level must be {{'slots': [...]}}")
    names, sessions = set(), set()
    for entry in data["slots"]:
        if not isinstance(entry, dict) or not isinstance(entry.get("slot"), str) or not entry["slot"]:
            raise ValueError(f"invalid Devin cloud worker registry {path}: every slot needs a non-empty slot name")
        name, session = entry["slot"], entry.get("session_id")
        if name in names or (session and (not isinstance(session, str) or session in sessions)):
            raise ValueError(f"invalid Devin cloud worker registry {path}: duplicate slot or invalid session id")
        names.add(name)
        if session:
            sessions.add(session)
        status = entry.get("status")
        if not isinstance(status, str) or status not in STATUSES:
            raise ValueError(f"invalid Devin cloud worker registry {path}: slot {entry['slot']} has bad status {status!r}")
        if status == "attached" and not _valid_terminal(entry.get("holder_terminal")):
            raise ValueError(f"invalid Devin cloud worker registry {path}: attached slot {entry['slot']} needs a holder terminal")
    return data


def mutate_registry(mutator: Callable[[dict[str, Any]], Any], path: Path | None = None) -> Any:
    path = (path or registry_path()).resolve()
    with ledger.LeaseLock(_lock_path(path)):
        data = load_registry(path, missing_ok=False)
        result = mutator(data)
        for attempt in range(5):
            try:
                ledger._atomic_write_json(path, data)
                break
            except PermissionError:
                if os.name != "nt" or attempt == 4:
                    raise
                time.sleep(.025)
        return result


def _find_slot(data: dict[str, Any], slot: str) -> dict[str, Any] | None:
    for entry in data["slots"]:
        if entry.get("slot") == slot:
            return entry
    return None


def _require_slot(data: dict[str, Any], slot: str) -> dict[str, Any]:
    entry = _find_slot(data, slot)
    if entry is None:
        raise WorkerSlotNotFound(f"cloud worker slot {slot} is not registered")
    return entry


def _touch(entry: dict[str, Any]) -> None:
    entry["last_activity"] = _utcnow().isoformat()


def enabled(policy: dict[str, Any]) -> bool:
    return bool(devin.settings(policy).get("enabled") and devin.cloud_settings(policy).get("enabled"))


def _valid_session(session: Any) -> bool:
    return isinstance(session, str) and bool(session) and not session.startswith("-") and not any(map(str.isspace, session))


def _is_free(entry: dict[str, Any]) -> bool:
    return str(entry.get("billing_mode", "")).casefold() == "free" and _valid_session(entry.get("session_id"))


def can_claim(entry: dict[str, Any], repo: str | None = None) -> bool:
    return (
        entry["status"] == "available"
        and _is_free(entry)
        and (not repo or not entry.get("repo") or entry["repo"] == repo)
    )


def busy_tasks(slots: list[dict[str, Any]]) -> set[str]:
    return {
        entry["current_task"].casefold()
        for entry in slots
        if entry["status"] == "busy" and isinstance(entry.get("current_task"), str)
    }


def _reserve(entry: dict[str, Any], task_id: str) -> dict[str, Any]:
    if task_id.casefold().startswith("pane:"):
        raise WorkerSlotRefusal("pane: task IDs are reserved for legacy pane attachments")
    entry.update(status="busy", current_task=task_id, reservation=uuid.uuid4().hex, dispatched=False)
    _touch(entry)
    return dict(entry)


def claim_slot(slot: str, task_id: str, path: Path | None = None) -> dict[str, Any]:
    def claim(data: dict[str, Any]) -> dict[str, Any]:
        expire_pending(data["slots"])
        entry = _require_slot(data, slot)
        if entry["status"] != "available":
            raise WorkerSlotRefusal(f"cloud worker slot {slot} is {entry['status']}")
        if not can_claim(entry):
            raise WorkerSlotRefusal(f"cloud worker slot {slot} needs a provisioned Free session")
        if task_id.casefold() in busy_tasks(data["slots"]):
            raise WorkerSlotRefusal(f"cloud worker task {task_id} is already reserved")
        return _reserve(entry, task_id)

    return mutate_registry(claim, path)


def _archive_path(source: Path) -> Path:
    return source.parent / "started" / source.name


def claim_available_slot(
    task_id: str, repo: str, queued_job: Path, path: Path | None = None,
) -> dict[str, Any] | None:
    def claim(data: dict[str, Any]) -> dict[str, Any] | None:
        expire_pending(data["slots"])
        if (
            task_id.casefold() in busy_tasks(data["slots"])
            or not queued_job.is_file()
            or _archive_path(queued_job).exists()
        ):
            return None
        for entry in data["slots"]:
            if can_claim(entry, repo):
                return _reserve(entry, task_id)
        return None

    return mutate_registry(claim, path)


def _owned(entry: dict[str, Any] | None, reservation: str) -> bool:
    return bool(entry and entry["status"] == "busy" and entry.get("reservation") == reservation
                and legacy_attachment_holder(entry) is None)


def _clear_claim(entry: dict[str, Any], status: str, reason: str | None = None) -> None:
    entry.update(status=status, current_task=None)
    for key in (
        "reservation", "dispatched", "unavailable_reason", "holder_terminal",
        "holder_name", "attached_at", "attach_reservation",
    ):
        entry.pop(key, None)
    if reason:
        entry["unavailable_reason"] = reason
    _touch(entry)


def _pending_expired(entry: dict[str, Any], now: datetime.datetime) -> bool:
    if not entry.get("reservation") or entry.get("dispatched") is not False:
        return False
    try:
        last = datetime.datetime.fromisoformat(entry["last_activity"])
        return (now - last).total_seconds() >= devin.SLOT_GRACE_S
    except (KeyError, TypeError, ValueError):
        return False


def expire_pending(slots: list[dict[str, Any]]) -> None:
    now = _utcnow()
    for entry in slots:
        if (entry["status"] == "busy" and legacy_attachment_holder(entry) is None
                and _pending_expired(entry, now)):
            _clear_claim(entry, "available")


def release_busy_slot(slot: str, reservation: str, path: Path | None = None) -> None:
    def release(data: dict[str, Any]) -> None:
        entry = _find_slot(data, slot)
        if entry is not None and _owned(entry, reservation) and not entry.get("dispatched"):
            _clear_claim(entry, "available")

    mutate_registry(release, path)


def _begin_send(slot: str, reservation: str, task_id: str, path: Path | None) -> dict[str, Any]:
    def begin(data: dict[str, Any]) -> dict[str, Any]:
        entry = _require_slot(data, slot)
        if (not _owned(entry, reservation) or entry.get("dispatched")
                or entry.get("current_task") != task_id or _pending_expired(entry, _utcnow())):
            raise WorkerSlotRefusal(f"cloud worker slot {slot} no longer has an unused reservation")
        if not _is_free(entry):
            raise WorkerSlotRefusal(f"cloud worker slot {slot} needs a provisioned Free session")
        entry["dispatched"] = True
        _touch(entry)
        return dict(entry)

    return mutate_registry(begin, path)


def set_session(slot: str, session_id: str, path: Path | None = None) -> dict[str, Any]:
    new_id = session_id.strip()
    if not _valid_session(new_id):
        raise ValueError("cloud worker set requires a valid session id")

    def replace(data: dict[str, Any]) -> dict[str, Any]:
        entry = _require_slot(data, slot)
        if entry["status"] in {"attaching", "attached"}:
            raise WorkerSlotRefusal(f"cloud worker slot {slot} is {entry['status']} to a Herdr pane")
        if entry["status"] != "available" and entry.get("session_id") == new_id:
            raise WorkerSlotRefusal(f"cloud worker slot {slot} needs a different session id")
        if any(other is not entry and other.get("session_id") == new_id for other in data["slots"]):
            raise WorkerSlotRefusal("session id is already registered to another slot")
        entry["session_id"] = new_id
        _clear_claim(entry, "available")
        return dict(entry)

    return mutate_registry(replace, path)


def validate_holder_terminal(
    holder_terminal: str,
    holder_name: str | None = None,
    hc_host: host.HcHost | None = None,
) -> dict[str, Any]:
    if not _valid_terminal(holder_terminal):
        raise ValueError("holder terminal must be a non-empty terminal id")
    hc_host = hc_host or host.HcHost()
    try:
        detail = hc_host._detail(holder_terminal)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise WorkerSlotRefusal(f"could not validate cloud worker holder terminal: {exc}") from exc
    if detail.get("state") != "live":
        raise WorkerSlotRefusal("cloud worker holder terminal is not live")
    member = host.hc_member(detail)
    if member.get("kind") != "devin":
        raise WorkerSlotRefusal("cloud worker holder terminal is not a live Devin pane")
    if holder_name and member.get("name") != holder_name:
        raise WorkerSlotRefusal(
            f"cloud worker holder terminal belongs to {member.get('name') or 'no team member'}, not {holder_name}"
        )
    return member


def _validated_holder(
    holder_terminal: str,
    holder_name: str | None,
    validator: Callable[[str, str | None], dict[str, Any]],
) -> dict[str, Any]:
    if not _valid_terminal(holder_terminal):
        raise ValueError("holder terminal must be a non-empty terminal id")
    try:
        member = validator(holder_terminal, holder_name)
    except WorkerSlotRefusal:
        raise
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        raise WorkerSlotRefusal(f"could not validate cloud worker holder terminal: {exc}") from exc
    if not isinstance(member, dict) or member.get("address") != holder_terminal:
        raise WorkerSlotRefusal("cloud worker holder validation did not prove the holder terminal")
    if holder_name and member.get("name") != holder_name:
        raise WorkerSlotRefusal(f"cloud worker holder terminal does not belong to {holder_name}")
    return member


def reserve_attachment(slot: str, holder_name: str, path: Path | None = None, *,
                       finished_attachment: tuple[str, str | None] | None = None) -> dict[str, Any]:
    if not isinstance(holder_name, str):
        raise ValueError("attach reservation requires a holder pane name")
    holder_name = holder_name.strip()
    if not _valid_holder_name(holder_name):
        raise ValueError("attach reservation requires a holder pane name")

    def reserve(data: dict[str, Any]) -> dict[str, Any]:
        expire_pending(data["slots"])
        entry = _require_slot(data, slot)
        holder = (entry.get("holder_terminal"), entry.get("attach_reservation"))
        reclaiming = entry["status"] == "attached" and finished_attachment == holder
        if entry["status"] != "available" and not reclaiming:
            raise WorkerSlotRefusal(f"cloud worker slot {slot} is {entry['status']}")
        if not _is_free(entry):
            raise WorkerSlotRefusal(f"cloud worker slot {slot} needs a provisioned Free session")
        for key in ("holder_terminal", "attached_at", "attach_reservation", "unavailable_reason"):
            entry.pop(key, None)
        entry.update(
            status="attaching",
            current_task=None,
            reservation=uuid.uuid4().hex,
            holder_name=holder_name,
        )
        _touch(entry)
        return dict(entry)

    return mutate_registry(reserve, path)


def _pending_attachment(entry: dict[str, Any], reservation: str | None = None) -> str | None:
    if entry.get("status") != "attaching" or entry.get("holder_terminal") or not entry.get("reservation"):
        return None
    if reservation is not None and entry.get("reservation") != reservation:
        return None
    holder = entry.get("holder_name")
    return str(holder) if _valid_holder_name(holder) else None


def finalize_attachment(
    slot: str,
    reservation: str,
    holder_terminal: str,
    *,
    holder_validator: Callable[[str, str | None], dict[str, Any]] = validate_holder_terminal,
    path: Path | None = None,
) -> dict[str, Any]:
    registry = (path or registry_path()).resolve()
    initial = _require_slot(load_registry(registry, missing_ok=False), slot)
    expected = _pending_attachment(initial, reservation)
    if expected is None:
        if initial.get("status") == "attached" and initial.get("attach_reservation") == reservation:
            expected = str(initial.get("holder_name") or "") or None
        if expected is None:
            raise WorkerSlotRefusal(f"cloud worker slot {slot} no longer has an unused attachment reservation")
    _validated_holder(holder_terminal, expected, holder_validator)

    expected_session = initial.get("session_id")

    def finish(data: dict[str, Any]) -> dict[str, Any]:
        entry = _require_slot(data, slot)
        if not _is_free(entry) or entry.get("session_id") != expected_session:
            raise WorkerSlotRefusal(f"cloud worker slot {slot} no longer has the provisioned Free session")
        if entry.get("status") == "attached" and entry.get("attach_reservation") == reservation:
            if entry.get("holder_terminal") != holder_terminal or entry.get("holder_name") != expected:
                raise WorkerSlotRefusal(f"cloud worker slot {slot} is attached to a different holder")
            return dict(entry)
        if _pending_attachment(entry, reservation) != expected:
            raise WorkerSlotRefusal(f"cloud worker slot {slot} no longer has an unused attachment reservation")
        entry.update(
            status="attached",
            current_task=None,
            holder_terminal=holder_terminal,
            holder_name=expected,
            attached_at=_utcnow().isoformat(),
            attach_reservation=reservation,
        )
        entry.pop("reservation", None)
        entry.pop("dispatched", None)
        entry.pop("unavailable_reason", None)
        _touch(entry)
        return dict(entry)

    return mutate_registry(finish, registry)


def release_attachment_reservation(slot: str, reservation: str, path: Path | None = None) -> bool:
    def release(data: dict[str, Any]) -> bool:
        entry = _find_slot(data, slot)
        if entry is None or _pending_attachment(entry, reservation) is None:
            return False
        _clear_claim(entry, "available")
        return True

    return mutate_registry(release, path)


_LEGACY_ATTACHMENT = re.compile(r"^pane:(dev-cloud[12])$")


def legacy_attachment_holder(entry: dict[str, Any]) -> str | None:
    if entry.get("status") != "busy" or entry.get("holder_terminal"):
        return None
    match = _LEGACY_ATTACHMENT.fullmatch(str(entry.get("current_task") or ""))
    return match.group(1) if match else None


def migrate_legacy_attachment(
    slot: str,
    holder_terminal: str,
    *,
    holder_validator: Callable[[str, str | None], dict[str, Any]] = validate_holder_terminal,
    path: Path | None = None,
) -> dict[str, Any]:
    registry = (path or registry_path()).resolve()
    initial = _require_slot(load_registry(registry, missing_ok=False), slot)
    expected = legacy_attachment_holder(initial)
    if expected is None and initial.get("status") == "attached" and initial.get("holder_terminal") == holder_terminal:
        holder = initial.get("holder_name")
        expected = str(holder) if _valid_holder_name(holder) else None
    if expected is None:
        raise WorkerSlotRefusal(f"cloud worker slot {slot} has no legacy pane attachment to migrate")
    _validated_holder(holder_terminal, expected, holder_validator)

    def migrate(data: dict[str, Any]) -> dict[str, Any]:
        entry = _require_slot(data, slot)
        if entry.get("session_id") != initial.get("session_id"):
            raise WorkerSlotRefusal(f"cloud worker slot {slot} session changed during migration")
        current = legacy_attachment_holder(entry)
        if current != expected or entry.get("reservation") != initial.get("reservation"):
            if (
                entry.get("status") == "attached"
                and entry.get("holder_terminal") == holder_terminal
                and entry.get("holder_name") == expected
            ):
                return dict(entry)
            raise WorkerSlotRefusal(f"cloud worker slot {slot} legacy attachment changed during migration")
        if not _is_free(entry):
            raise WorkerSlotRefusal(f"cloud worker slot {slot} needs a provisioned Free session")
        entry.update(
            status="attached",
            current_task=None,
            holder_terminal=holder_terminal,
            holder_name=expected,
            attached_at=_utcnow().isoformat(),
            attach_reservation="legacy-migration",
        )
        entry.pop("reservation", None)
        entry.pop("dispatched", None)
        entry.pop("unavailable_reason", None)
        _touch(entry)
        return dict(entry)

    return mutate_registry(migrate, registry)


def replacement_request(slot: str, session_id: str, reason: str) -> str:
    return (
        f"Creator: please manually replace Devin cloud worker slot {slot}; "
        f"session {session_id} is unusable ({reason}). Reprovision a Free-mode cloud session, "
        f"then run: hx cloud worker set {slot} --session <new-session-id>"
    )


def build_worker_command(bin_path: Path, session_id: str, prompt: str) -> list[str]:
    # Deliberately no --model: the creator-provisioned session keeps its Free mode.
    return [str(bin_path), "--cloud", "-r", session_id, "-p", prompt]


def build_resume_command(bin_path: Path, session_id: str) -> list[str]:
    # Bare optional `--print` is safe only because execution closes stdin.
    return [str(bin_path), "--cloud", "-r", session_id, "-p"]


def no_input_resume_supported(bin_path: Path, *, runner=None) -> bool:
    runner = runner or spawn.run
    try:
        completed = runner(
            [str(bin_path), "--help"], capture_output=True, text=True, timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    if completed.returncode != 0:
        return False
    text = f"{completed.stdout}\n{completed.stderr}"
    return (re.search(r"--print\s+\[PROMPT\]", text, re.IGNORECASE) is not None
            and "print response and exit" in text.lower())


def parse_worker_result(text: str) -> dict[str, Any] | None:
    for line in reversed(text.splitlines()):
        if not line.startswith("CLOUD-RESULT "):
            continue
        rest = line[len("CLOUD-RESULT "):]
        matches = list(re.finditer(r"([A-Za-z_][A-Za-z0-9_]*)=", rest))
        if not matches:
            return None
        values: dict[str, str] = {}
        for index, match in enumerate(matches):
            end = matches[index + 1].start() if index + 1 < len(matches) else len(rest)
            values[match.group(1)] = rest[match.end():end].strip()
        branch = values.get("branch") or ""
        commit = values.get("commit") or ""
        if not branch or not commit or branch.startswith("<") or commit.startswith("<"):
            return None
        result: dict[str, Any] = dict(values)
        if "session" in values:
            result["session_id"] = None if values["session"].lower() == "unknown" else values["session"]
        if "tests" in values:
            result["test_summary"] = values["tests"]
        return result
    return None


def matching_worker_result(text: str, task_id: str, session_id: str) -> dict[str, Any] | None:
    parsed = parse_worker_result(text)
    if parsed is None:
        return None
    if parsed.get("session_id") not in (None, session_id):
        return None
    if parsed.get("branch") != worker_branch(task_id):
        return None
    return parsed


def cli_error_text(stdout: str, stderr: str) -> str:
    """Take CLI errors from stderr and provider-prefixed lines on stdout."""
    output = [line for line in stdout.splitlines() if line.strip()]
    if any(not re.match(r"^Agent error:", line, re.I) for line in output):
        # A transcript means the prompt may have reached the remote session.
        # Preserve the task hold even if a provider error followed it.
        return ""
    return "\n".join([*stderr.splitlines(), *output])


_UNUSABLE = (
    ("session not found or expired", (
        "session not found or expired", "session not found", "no such session", "unknown session",
        "invalid session", "session expired", "session is expired", "session has expired",
        "expired session", "session no longer exists",
    )),
    ("billing or quota refusal", (
        "out_of_quota", "out of quota", "billing_restricted", "billing restricted", "billing error",
        "your organization has a billing error", "insufficient credits", "quota exceeded", "payment required",
    )),
    ("authentication failure", (
        "not logged in", "login required", "authentication required", "not authenticated",
        "authentication failed", "authentication error", "unauthorized", "invalid token", "http 401", "http 403",
    )),
)


def unusable_reason(text: str) -> str | None:
    for line in text.splitlines():
        line = re.sub(r"^(?:(?:agent )?(?:error|fatal):\s*)+", "", line.strip().lower())
        for label, markers in _UNUSABLE:
            for marker in markers:
                suffix = r"(?:$|[\s:.,;])" if "_" in marker else r"(?:$|[:.,;])"
                if re.match(re.escape(marker) + suffix, line):
                    return f"{label}: {marker}"
    return None


def transient_network_error(text: str) -> bool:
    lowered = text.lower()
    markers = (
        "network", "connection reset", "connection refused", "connection aborted",
        "dns", "temporary failure", "timed out", "timeout", "bad gateway",
        "service unavailable", "temporarily unavailable", "502", "503", "504",
        "websocket", "eof", "disconnected", "closed by server",
    )
    return any(marker in lowered for marker in markers)


_CLOUD_STDOUT_ANSI = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07]*(?:\x07|\x1b\\)|[@-_])")


def _thinking_line(stdout: str) -> bool:
    for line in stdout.splitlines():
        clean = _CLOUD_STDOUT_ANSI.sub("", line)
        clean = re.sub(r"^[^A-Za-z]+", "", clean).lower()
        if re.match(r"^thinking(?:\s*(?:[·|()]|\d|$))", clean):
            return True
    return False


def server_closed_while_thinking(stdout: str, stderr: str) -> bool:
    """Exact reconnect evidence: the server closed the attach while Devin was Thinking."""
    diagnostic = f"{stdout}\n{stderr}".lower()
    return "closed by server" in diagnostic and _thinking_line(stdout)


def _same_free_slot_claim(
    slot: str, reservation: str, task_id: str, session_id: str, path: Path
) -> tuple[bool, str | None]:
    try:
        entry = _require_slot(load_registry(path, missing_ok=False), slot)
    except (OSError, ValueError, RuntimeError) as exc:
        return False, str(exc)
    if not _is_free(entry):
        return False, "slot no longer holds a provisioned Free session"
    if entry.get("session_id") != session_id:
        return False, "slot session changed"
    if not _owned(entry, reservation) or entry.get("current_task") != task_id or entry.get("dispatched") is not True:
        return False, "slot claim changed"
    return True, None


def _finish_slot(
    slot: str, reservation: str, status: str, *,
    reason: str | None = None, queued_job: Path | None = None, path: Path | None = None,
) -> bool:
    def finish(data: dict[str, Any]) -> bool:
        entry = _find_slot(data, slot)
        if entry is None or not _owned(entry, reservation):
            return False
        if queued_job is not None:
            archive = _archive_path(queued_job)
            archive.parent.mkdir(parents=True, exist_ok=True)
            if archive.exists():
                raise FileExistsError(f"{queued_job.name} already started")
            queued_job.rename(archive)
        _clear_claim(entry, status, reason)
        return True

    return mutate_registry(finish, path)


def record_replacement_request(root: Path, slot: str, session_id: str, reason: str) -> dict[str, Any]:
    target = Path(root) / ".hx" / "cloud-worker-requests.jsonl"
    record = {
        "slot": slot,
        "session_id": session_id,
        "reason": reason,
        "at": _utcnow().isoformat(),
    }
    target.parent.mkdir(parents=True, exist_ok=True)
    lock = target.with_name(target.name + ".lock")
    with ledger.LeaseLock(lock):
        with target.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, separators=(",", ":")) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
    return record


def _diagnostics_privacy_supported() -> bool:
    """Stdlib cannot establish private (ACL-protected) creation on Windows;
    mode bits are not an ACL proof there, so diagnostics fail closed."""
    return os.name != "nt"


def _redirected(path: Path) -> bool:
    """True for a symlink or any reparse point, including Windows junctions."""
    if os.path.islink(path):
        return True
    if os.name == "nt":
        try:
            return bool(os.lstat(path).st_reparse_tag)
        except (AttributeError, OSError):
            return False
    return False


def write_send_diagnostics(
    registry: Path,
    slot: str,
    task_id: str,
    attempts: list[dict[str, Any]],
) -> Path:
    """Write a bounded, human-readable diagnostic for a failed send.

    ``attempts`` carries only fixed allowlisted facts produced by
    ``_attempt_facts``. No raw output, prompt text, environment, session
    identifiers, caller-controlled slot/task metadata or exception strings
    may ever reach this file or its opaque fixed-length filename. Where
    private creation cannot be established the write fails closed instead.
    """
    if not _diagnostics_privacy_supported():
        raise OSError("private diagnostic creation unavailable on this platform")
    cloud_runs = registry.parent / "cloud-runs"
    if cloud_runs.exists() or os.path.lexists(cloud_runs):
        if _redirected(cloud_runs) or not cloud_runs.is_dir():
            raise OSError("cloud-runs log area is redirected; refusing to write")
        info = cloud_runs.stat()
        if info.st_uid != os.geteuid() or (stat.S_IMODE(info.st_mode) & 0o077):
            raise OSError("cloud-runs log area is not private; refusing to write")
    else:
        cloud_runs.mkdir(mode=0o700, parents=True)
    lines = [
        "# hx cloud worker send diagnostics",
        f"# written: {_utcnow().isoformat()}",
        f"# resume_attempted: {len(attempts) > 1}",
        "",
    ]
    for attempt in attempts:
        lines.append(f"attempt {attempt['number']} ({attempt['kind']}):")
        for key in ("exit_code", "timed_out", "terminated", "thinking",
                    "server_closed_while_thinking", "transient_network",
                    "unusable", "cloud_result"):
            lines.append(f"  {key}: {attempt[key]}")
        lines.append("")
    text = "\n".join(lines)
    for _ in range(100):
        target = cloud_runs / f"{uuid.uuid4().hex}.log"
        try:
            fd = os.open(str(target), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            continue
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        return target
    raise FileExistsError("could not allocate a cloud worker diagnostics log")


def _attempt_facts(
    number: int,
    kind: str,
    out: str,
    err: str,
    exit_code: int | None,
    timed_out: bool,
    terminated: bool,
    task_id: str,
    session_id: str,
) -> dict[str, Any]:
    """Serialize only fixed, allowlisted diagnostic facts about one attempt.

    The classifiers reduce untrusted output to fixed labels and booleans;
    raw text never enters the returned mapping.
    """
    diagnostic = cli_error_text(out, err)
    if matching_worker_result(out, task_id, session_id) is not None:
        marker = "matching"
    elif parse_worker_result(out) is not None:
        marker = "present-not-matching"
    else:
        marker = "missing"
    return {
        "number": number,
        "kind": kind,
        "exit_code": exit_code,
        "timed_out": bool(timed_out),
        "terminated": bool(terminated),
        "thinking": bool(_thinking_line(out)),
        "server_closed_while_thinking": bool(server_closed_while_thinking(out, err)),
        "transient_network": bool(transient_network_error(diagnostic or err)),
        "unusable": unusable_reason(diagnostic) or "none",
        "cloud_result": marker,
    }


def send(
    slot: str,
    prompt_file: Path | str,
    task_id: str,
    *,
    policy: dict[str, Any] | None = None,
    cwd: Path | None = None,
    timeout: float | None = None,
    reservation: str | None = None,
    path: Path | None = None,
    queued_job: Path | None = None,
) -> dict[str, Any]:
    from hx.usage import load_policy

    path = (path or registry_path()).resolve()
    try:
        prompt = Path(prompt_file).read_text(encoding="utf-8")
        policy = policy if policy is not None else load_policy()
        if not enabled(policy):
            raise WorkerSlotRefusal("Devin cloud is disabled by policy")
        bin_path = devin.devin_bin(policy)
        if bin_path is None:
            raise RuntimeError("devin CLI not found (policy.devin.bin)")
        cwd = Path(cwd or Path.cwd()).resolve()
        _idle, max_runtime = ocrun.activity_limits(policy, timeout)
        env = ocrun._one_off_env(f"cloud-worker-{slot}", devin.run_env())
        if reservation is None:
            reservation = claim_slot(slot, task_id, path)["reservation"]
        entry = _begin_send(slot, reservation, task_id, path)
    except (OSError, ValueError, RuntimeError):
        if reservation is not None:
            release_busy_slot(slot, reservation, path)
        raise

    session_id = entry["session_id"]
    command = build_worker_command(bin_path, session_id, prompt)
    result = dict(ok=False, slot=slot, session_id=session_id, task_id=task_id, attempts=1)
    exit_code, out, err, timed_out, terminated = ocrun.execute(
        command, cwd, max_runtime, env=env,
    )
    attempts = [_attempt_facts(1, "initial", out, err, exit_code, timed_out, terminated,
                               task_id, session_id)]
    reconnect = None
    ambiguous_acceptance = (not timed_out and exit_code not in (None, 0)
                            and matching_worker_result(out, task_id, session_id) is None
                            and server_closed_while_thinking(out, err))
    if ambiguous_acceptance:
        same, why = _same_free_slot_claim(slot, reservation, task_id, session_id, path)
        supported = False
        if same:
            supported = no_input_resume_supported(bin_path)
            if supported:
                same, why = _same_free_slot_claim(slot, reservation, task_id, session_id, path)
        if same and supported:
            # One bounded no-input reattach. Ownership of the same Free slot
            # proves authority only; the prompt itself is never repeated.
            exit_code, out, err, timed_out, terminated = ocrun.execute(
                build_resume_command(bin_path, session_id), cwd, max_runtime, env=env,
                close_stdin=True,
            )
            attempts.append(_attempt_facts(2, "no-input-resume", out, err, exit_code,
                                           timed_out, terminated, task_id, session_id))
            result["attempts"] = 2
            reconnect = {"attempted": True, "session_id": session_id, "input": "none"}
        else:
            reconnect = {
                "attempted": False,
                "reason": (why if not same else
                           "no verified no-input non-interactive resume; prompt not replayed"),
            }
    if reconnect is not None:
        result["reconnect"] = reconnect

    def attach_diagnostics(outcome: dict[str, Any]) -> dict[str, Any]:
        try:
            target = write_send_diagnostics(path, slot, task_id, attempts)
        except OSError:
            outcome["diagnostics_error"] = "could not write send diagnostics"
        else:
            outcome["diagnostics"] = str(target)
        return outcome

    parsed = matching_worker_result(out, task_id, session_id)
    diagnostic = cli_error_text(out, err)
    reason = unusable_reason(diagnostic)
    if timed_out:
        reason = "timeout" if terminated else "termination unconfirmed"
        failure = {"kind": "tool", "reason": f"{reason}; slot left busy"}
    elif exit_code == 0 and parsed is not None:
        try:
            if _finish_slot(slot, reservation, "available", queued_job=queued_job, path=path):
                return dict(result, ok=True, result=parsed, failure=None)
        except OSError:
            return attach_diagnostics(dict(result, failure={
                "kind": "archive", "reason": "could not record completion; slot left busy"}))
        failure = {"kind": "superseded", "reason": "slot was replaced before completion"}
    elif reason and exit_code not in (None, 0):
        if _finish_slot(slot, reservation, "unavailable", reason=reason, path=path):
            result["replacement_request"] = replacement_request(slot, session_id, reason)
            try:
                record_replacement_request(cwd, slot, session_id, reason)
            except OSError:
                result["replacement_log_error"] = "could not append request log; doctor reads the slot reason"
        failure = {"kind": "unusable", "reason": reason}
    elif ambiguous_acceptance:
        if same:
            ownership = (f"slot {slot} and task {task_id} remain held. "
                         "Inspect the existing Free cloud session before completing or replacing the slot")
        else:
            ownership = f"slot ownership could not be proven before inspection ({why})"
        failure = {
            "kind": "uncertain",
            "reason": (
                "connection closed while Devin was Thinking; prompt acceptance is uncertain. "
                f"no prompt was replayed; {ownership}; "
                "do not resend the prompt or start a new session."
            ),
        }
    elif transient_network_error(diagnostic or err):
        failure = {"kind": "disconnected", "reason": "disconnected; slot left busy"}
    elif exit_code not in (None, 0):
        failure = {"kind": "exit", "reason": f"devin exited {exit_code}; slot left busy"}
    else:
        failure = {"kind": "no-result", "reason": "missing CLOUD-RESULT; slot left busy"}
    return attach_diagnostics(dict(result, failure=failure))


def run_job(slot: str, prompt_file: str, task_id: str, queued_job: str, reservation: str, registry: str) -> int:
    result = send(slot, prompt_file, task_id, reservation=reservation, path=Path(registry),
                  queued_job=Path(queued_job))
    print(json.dumps(result, indent=2))
    return 0 if result["ok"] else 1


def public_slot(entry: dict[str, Any]) -> dict[str, Any]:
    held = entry.get("status") in {"attaching", "attached"}
    return {
        "slot": entry.get("slot"),
        "status": entry.get("status"),
        "current_task": entry.get("current_task"),
        "last_activity": entry.get("last_activity"),
        "billing_mode": entry.get("billing_mode"),
        "session_id": None if held else entry.get("session_id"),
        "holder_name": entry.get("holder_name") if held else None,
        "holder_terminal": entry.get("holder_terminal") if held else None,
    }


def list_command(as_json: bool = False) -> int:
    data = load_registry()
    slots = [public_slot(entry) for entry in data["slots"]]
    if as_json:
        print(json.dumps({"slots": slots}, indent=2))
        return 0
    if not slots:
        print("Devin cloud workers: (none registered)")
        return 0
    print("Devin cloud workers:")
    for entry in slots:
        line = (
            f"  {entry['slot']} status={entry['status']} "
            f"current_task={entry['current_task'] or '-'} "
            f"last_activity={entry['last_activity'] or '-'} "
            f"billing_mode={entry['billing_mode'] or '-'} "
            f"session_id={entry['session_id'] or '-'}"
        )
        if entry["status"] in {"attaching", "attached"}:
            line += f" holder={entry['holder_name'] or '-'} holder_terminal={entry['holder_terminal'] or '-'}"
        print(line)
    return 0


def send_command(slot: str, prompt_file: str, task_id: str, *, published_ref: str | None = None,
                 prepare: bool = False) -> int:
    from hx import cloud_brief

    if prepare:
        if published_ref is not None:
            raise ValueError("prepare and published-ref cannot be used together")
        target = cloud_brief.prepare(prompt_file, task_id)
        print(f"Prepared {target}; review, commit, and publish before sending.")
        return 0
    if published_ref is not None:
        from hx import say, team_structure

        detected, own, roster, policy = team_structure._attachment_team()
        role = next((role for role, spec in (policy.get("team_v1") or {}).items()
                     if spec.get("slot", "").casefold() == slot.casefold()), None)
        if role is None:
            raise ValueError("published brief requires a configured attached cloud slot")
        spec, entry = team_structure._attachment_context(slot, role, own, policy)
        if not enabled(policy):
            raise ValueError("Devin cloud is disabled by policy")
        member = roster.get(f"{own['team']}-{role}")
        if (not member or member.get("kind") != devin.PROVIDER or entry.get("status") != "attached"
                or entry.get("holder_name") != member["name"] or entry.get("holder_terminal") != member["address"]):
            raise ValueError("published brief requires a matching live attachment")
        problem = team_structure.cloud_pane_problem(detected, member, spec, roster)
        if problem:
            raise ValueError(problem)
        source = Path(prompt_file).resolve()
        root = cloud_brief.repository_root(source.parent)
        expected = (root / cloud_brief.brief_path(task_id)).resolve()
        if not expected.is_relative_to(root) or source != expected:
            raise ValueError("prompt-file must be the prepared task brief in the target repository")
        ref = cloud_brief.branch_ref(published_ref)
        brief = cloud_brief.PublishedBrief(task_id, cloud_brief.origin_url(root), ref,
                                             cloud_brief.remote_commit(root, ref))
        if expected.read_text(encoding="utf-8") != cloud_brief.read_committed(brief, root):
            raise ValueError("local prepared brief differs from the published commit")
        return say.say(role, brief.message(), task=task_id, cloud_repo=str(root))
    result = send(slot, prompt_file, task_id)
    if result.get("replacement_request"):
        print(result["replacement_request"])
    print(json.dumps(result, indent=2))
    return 0 if result["ok"] else 1


def set_command(slot: str, session_id: str) -> int:
    entry = set_session(slot, session_id)
    print(json.dumps(entry, indent=2))
    return 0


def worker_branch(task_id: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", task_id.strip()).strip("-.") or "job"
    return f"cloud/{slug}"


def worker_prompt(prompt: str, repo: str, branch: str) -> str:
    return prompt.rstrip() + devin.CLOUD_PROMPT_SUFFIX.format(repo=repo, branch=branch)


def background_command(
    slot: str, prompt_file: Path, task_id: str, queued_job: Path, reservation: str, registry: Path,
) -> list[str]:
    python = sys.executable
    return [
        python,
        "-I",
        "-B",
        "-c",
        "import sys; sys.path.insert(0, sys.argv[1]); from hx.cloud_worker import run_job; "
        "raise SystemExit(run_job(*sys.argv[2:]))",
        str(paths.package_root()),
        slot,
        str(prompt_file),
        task_id,
        str(queued_job),
        reservation,
        str(registry),
    ]
