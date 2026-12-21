"""Reusable creator-provisioned Devin Cloud worker slots.

The registry is machine-local state, not repository state.  A slot name is the
stable identity; the session id behind it is replaceable when the creator
manually reprovisions a Free-mode cloud session.  These workers are only ever
resumed with ``devin --cloud -r``: this module has no new-session path and no
metered-session fallback.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import os
import re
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
            return dict(result, failure={"kind": "archive", "reason": "could not record completion; slot left busy"})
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
    return dict(result, failure=failure)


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


PUBLISH_CREATION_RACE_LIMITATION = (
    "Destination creation is checked immediately before publication, but git push without "
    "force-with-lease has no compare-and-swap operation. A concurrent writer can still create "
    "the destination at an ancestor after that check; the non-forced push may then fast-forward it. "
    "The immutable validated commit and digest still prevent unintended bytes from being published, "
    "but new-ref creation is not a transactional guarantee."
)

_PUBLISH_REPO_RE = re.compile(
    r"(?:https://github\.com/|git@github\.com:)([A-Za-z0-9._-]+)/([A-Za-z0-9._-]+?)(?:\.git)?$"
)
_PUBLISH_OID_RE = re.compile(r"[a-f0-9]{40}")
_PUBLISH_SHA256_RE = re.compile(r"[a-f0-9]{64}")


def _canonical_publish_repo(value: Any) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError("brief publication requires an explicit credential-free GitHub repository")
    match = _PUBLISH_REPO_RE.fullmatch(value.strip())
    if not match or any(part in {".", ".."} for part in match.groups()):
        raise ValueError("brief publication repository must be a credential-free GitHub URL")
    return f"https://github.com/{match[1]}/{match[2]}.git"


def _publish_git_result(cwd: Path, args: list[str], git_run=None) -> subprocess.CompletedProcess:
    try:
        if git_run is not None:
            result = git_run(cwd, list(args))
        else:
            result = spawn.run(
                ["git", *args], cwd=str(cwd), capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=30, check=False,
                env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"},
            )
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise ValueError(f"brief publication git command failed to start: {args[0]}") from exc
    if not isinstance(result, subprocess.CompletedProcess):
        raise ValueError("brief publication git runner returned invalid evidence")
    return result


def _publish_git_out(cwd: Path, args: list[str], git_run=None, *, what: str) -> str:
    result = _publish_git_result(cwd, args, git_run)
    if result.returncode != 0:
        raise ValueError(f"brief publication could not verify {what}")
    return str(result.stdout or "")


def _publish_git_bytes(cwd: Path, args: list[str], git_run=None, *, what: str) -> bytes:
    if git_run is not None:
        result = _publish_git_result(cwd, args, git_run)
    else:
        try:
            result = spawn.run(
                ["git", *args], cwd=str(cwd), capture_output=True, timeout=30, check=False,
                env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"},
            )
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            raise ValueError(f"brief publication git command failed to start: {args[0]}") from exc
    if result.returncode != 0:
        raise ValueError(f"brief publication could not verify {what}")
    data = result.stdout
    if isinstance(data, bytes):
        return data
    if isinstance(data, str):
        # Synthetic runners are text-oriented; production uses binary stdout above.
        return data.encode("utf-8")
    raise ValueError(f"brief publication git runner returned no {what} bytes")


def _single_line(output: str, what: str) -> str:
    rows = output.splitlines()
    if len(rows) != 1 or not rows[0].strip():
        raise ValueError(f"brief publication could not verify unique {what}")
    return rows[0].strip()


def _verified_publish_origin(root: Path, explicit_repo: str, git_run=None) -> str:
    canonical_explicit = _canonical_publish_repo(explicit_repo)
    if explicit_repo != canonical_explicit:
        raise ValueError("brief publication repository must use the canonical credential-free URL")
    variants = [
        ("effective fetch", ["remote", "get-url", "origin"]),
        ("effective push", ["remote", "get-url", "--push", "origin"]),
    ]
    canonicals = []
    for label, args in variants:
        raw = _single_line(_publish_git_out(root, args, git_run, what=f"origin {label} URL"), f"origin {label} URL")
        canonicals.append((label, _canonical_publish_repo(raw)))

    raw_fetch_result = _publish_git_result(root, ["config", "--get", "remote.origin.url"], git_run)
    if raw_fetch_result.returncode != 0:
        raise ValueError("brief publication origin configuration is unavailable")
    raw_fetch = _single_line(str(raw_fetch_result.stdout or ""), "origin fetch URL")
    canonicals.append(("configured fetch", _canonical_publish_repo(raw_fetch)))

    raw_push_result = _publish_git_result(root, ["config", "--get", "remote.origin.pushurl"], git_run)
    if raw_push_result.returncode == 0:
        raw_push = _single_line(str(raw_push_result.stdout or ""), "origin push URL")
    elif raw_push_result.returncode == 1 and not str(raw_push_result.stdout or "").strip():
        raw_push = raw_fetch
    else:
        raise ValueError("brief publication push URL configuration is unavailable")
    canonicals.append(("configured push", _canonical_publish_repo(raw_push)))

    if len({item for _, item in canonicals}) != 1 or canonicals[0][1] != canonical_explicit:
        raise ValueError("brief publication origin or effective push target is ambiguous, rewritten, or mismatched")

    rewrite_rules: list[str] = []
    for pattern in (r"^url\..*\.insteadof$", r"^url\..*\.pushinsteadof$"):
        matches = _publish_git_result(root, ["config", "--get-regexp", pattern], git_run)
        if matches.returncode == 1 and not str(matches.stdout or "").strip():
            continue
        if matches.returncode != 0:
            raise ValueError("brief publication URL rewrite configuration is unavailable")
        for line in str(matches.stdout or "").splitlines():
            _key, separator, value = line.partition(" ")
            if separator and value and any(url.startswith(value) for url in (raw_fetch, raw_push, canonical_explicit)):
                rewrite_rules.append(line)
    if rewrite_rules:
        raise ValueError("brief publication rejects an effective URL rewrite")
    return canonical_explicit


def _verified_pod_binding(slot: str, task_id: str, attachment_team, fly_status) -> dict:
    from hx import fly

    detected, own, roster, policy = attachment_team()
    if not isinstance(own, dict) or not own.get("team") or not own.get("role"):
        raise ValueError("brief publication needs a verified team pod terminal")
    seats = (policy.get("team_v1") or {}) if isinstance(policy, dict) else {}
    matches = [(role, spec) for role, spec in seats.items()
               if isinstance(spec, dict) and str(spec.get("slot", "")).casefold() == slot.casefold()]
    if len(matches) != 1:
        raise ValueError("brief publication slot binding is missing or ambiguous")
    _cloud_role, spec = matches[0]
    parent = spec.get("parent")
    if parent not in {"sol1", "sol2"}:
        raise ValueError("brief publication slot has no verified pod parent")
    if own.get("role") != parent:
        raise ValueError("only the current verified pod parent can publish this pod's brief")
    seat = roster.get(f"{own['team']}-opencode") if isinstance(roster, dict) else None
    if not isinstance(seat, dict):
        raise ValueError("authoritative task-to-pod binding is unavailable")
    ownership = fly_status(own["team"], seat)
    expected_pod = "pod1" if parent == "sol1" else "pod2"
    if not isinstance(ownership, dict) or ownership.get("task") != task_id:
        raise ValueError("authoritative task-to-pod binding does not name this task")
    if not all(ownership.get(key) for key in ("holder", "terminal", "session")):
        raise ValueError("authoritative task-to-pod binding is incomplete")
    if ownership.get("allocation") != expected_pod or not fly.is_holder(own, ownership):
        raise ValueError("current task ownership does not bind this pod parent as holder")
    return own


def _validate_brief_owner(text: str, own: dict) -> None:
    from hx import briefs

    owners = [line.owner for line in briefs.scan_report_lines(text)]
    owners.extend(briefs.scan_report_heading_owners(text))
    accepted = {own.get("role"), f"{own.get('team')}-{own.get('role')}"}
    if len(owners) != 1 or owners[0] not in accepted:
        raise ValueError("prepared brief report owner does not exactly match the verified pod parent")


def _remote_lookup(root: Path, ref: str, git_run=None) -> tuple[int, list[tuple[str, str]]]:
    result = _publish_git_result(root, ["ls-remote", "--exit-code", "origin", ref], git_run)
    rows: list[tuple[str, str]] = []
    for line in str(result.stdout or "").splitlines():
        parts = line.split("\t")
        if len(parts) == 2:
            rows.append((parts[0], parts[1]))
    return result.returncode, rows


def publish_brief(slot: str, repo: str, task_id: str, base_commit: str, sha256: str, *,
                  cwd: str | Path = ".", attachment_team=None, fly_status=None, git_run=None) -> dict[str, Any]:
    """Publish one reviewed prepared cloud brief, using only the validated immutable tip.

    Creation race limitation: destination existence is checked before push, but a non-forced
    git push has no new-ref compare-and-swap. A concurrent creation at an ancestor can therefore
    turn the push into a fast-forward; the exact immutable commit/digest are still the only bytes
    that can be published. This limitation is explicit and is not a new-ref transaction guarantee.
    """
    from hx import cloud_brief, team_structure, fly

    path = cloud_brief.brief_path(task_id)
    if not isinstance(base_commit, str) or not _PUBLISH_OID_RE.fullmatch(base_commit):
        raise ValueError("brief publication requires the exact reviewed base commit")
    if not isinstance(sha256, str) or not _PUBLISH_SHA256_RE.fullmatch(sha256):
        raise ValueError("brief publication requires the exact reviewed SHA256 digest")
    branch = f"cloud/brief-q{task_id[2:]}"
    ref = cloud_brief.branch_ref(branch)

    attachment_team = attachment_team or team_structure._attachment_team
    fly_status = fly_status or fly.status
    own = _verified_pod_binding(slot, task_id, attachment_team, fly_status)

    start = Path(cwd)
    root = Path(_single_line(
        _publish_git_out(start, ["rev-parse", "--show-toplevel"], git_run, what="repository root"),
        "repository root",
    )).resolve()
    canonical_repo = _verified_publish_origin(root, repo, git_run)

    current_branch = _single_line(
        _publish_git_out(root, ["rev-parse", "--abbrev-ref", "HEAD"], git_run, what="current branch"),
        "current branch",
    )
    if current_branch != branch:
        raise ValueError("brief publication requires the derived isolated brief branch")
    tip = _single_line(_publish_git_out(root, ["rev-parse", "HEAD"], git_run, what="current tip"), "current tip")
    if not _PUBLISH_OID_RE.fullmatch(tip):
        raise ValueError("brief publication current tip is not an exact commit")
    verified_base = _single_line(
        _publish_git_out(root, ["rev-parse", "--verify", f"{base_commit}^{{commit}}"], git_run, what="reviewed base"),
        "reviewed base",
    )
    if verified_base != base_commit:
        raise ValueError("brief publication reviewed base commit is unavailable")
    parents = _single_line(
        _publish_git_out(root, ["rev-list", "--parents", "-n", "1", tip], git_run, what="tip parent"),
        "tip parent",
    ).split()
    if parents != [tip, base_commit]:
        raise ValueError("brief publication tip must have exactly the reviewed base as its sole parent")

    status = _publish_git_out(
        root, ["status", "--porcelain=v1", "--untracked-files=all"], git_run, what="working tree status",
    )
    if status.strip():
        raise ValueError("brief publication requires a clean working tree and index")

    diff = _publish_git_out(
        root, ["diff-tree", "--no-commit-id", "--no-renames", "--name-status", "-r", tip],
        git_run, what="brief commit diff",
    )
    if diff.splitlines() != [f"A\t{path}"]:
        raise ValueError("brief publication requires exactly one added canonical brief file")
    tree = _single_line(
        _publish_git_out(root, ["ls-tree", tip, "--", path], git_run, what="brief file mode"),
        "brief file mode",
    )
    if not re.fullmatch(rf"100644 blob [a-f0-9]{{40}}\t{re.escape(path)}", tree):
        raise ValueError("published brief must be one regular non-symlink file")

    text = cloud_brief.read_committed(cloud_brief.PublishedBrief(task_id, "", "", tip), root)
    committed_bytes = _publish_git_bytes(root, ["show", f"{tip}:{path}"], git_run, what="committed brief")
    if hashlib.sha256(committed_bytes).hexdigest() != sha256:
        raise ValueError("reviewed SHA256 digest does not match the committed brief bytes")
    _validate_brief_owner(text, own)
    target = (root / path).resolve()
    if not target.is_file() or target.is_symlink() or target.read_bytes() != committed_bytes:
        raise ValueError("working brief bytes differ from the validated committed bytes")

    rc, rows = _remote_lookup(root, ref, git_run)
    if rc == 0 or rows:
        raise ValueError("destination brief ref already exists or resolves ambiguously")
    if rc != 2:
        raise ValueError("destination remote lookup evidence is unavailable")

    if _single_line(_publish_git_out(root, ["rev-parse", "HEAD"], git_run, what="current tip"), "current tip") != tip:
        raise ValueError("brief branch changed before publication")
    cloud_brief.read_committed(cloud_brief.PublishedBrief(task_id, "", "", tip), root)
    recheck = _publish_git_bytes(root, ["show", f"{tip}:{path}"], git_run, what="committed brief")
    if recheck != committed_bytes or hashlib.sha256(recheck).hexdigest() != sha256:
        raise ValueError("brief digest changed before publication")

    push = _publish_git_result(root, ["push", "origin", f"{tip}:{ref}"], git_run)
    if push.returncode != 0:
        raise ValueError("brief publication push failed without changing the validated source")
    rc, rows = _remote_lookup(root, ref, git_run)
    if rc != 0 or rows != [(tip, ref)]:
        raise ValueError("published brief remote evidence does not exactly match the validated tip")
    return {
        "published": True,
        "task": task_id,
        "repo": canonical_repo,
        "ref": ref,
        "commit": tip,
        "sha256": sha256,
    }


def publish_command(slot: str, repo: str, task_id: str, base_commit: str, sha256: str) -> int:
    result = publish_brief(slot, repo, task_id, base_commit, sha256)
    print(json.dumps(result, indent=2))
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
