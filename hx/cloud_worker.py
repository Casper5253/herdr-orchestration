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
import sys
from pathlib import Path
from typing import Any, Callable

from hx import devin, ledger, ocrun, paths

STATUSES = frozenset({"available", "busy", "unavailable"})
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


def load_registry(path: Path | None = None) -> dict[str, Any]:
    path = path or registry_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"slots": []}
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid Devin cloud worker registry {path}: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("slots"), list):
        raise ValueError(f"invalid Devin cloud worker registry {path}: top level must be {{'slots': [...]}}")
    for entry in data["slots"]:
        if not isinstance(entry, dict) or not isinstance(entry.get("slot"), str) or not entry["slot"]:
            raise ValueError(f"invalid Devin cloud worker registry {path}: every slot needs a non-empty slot name")
        status = entry.get("status")
        if status not in STATUSES:
            raise ValueError(f"invalid Devin cloud worker registry {path}: slot {entry['slot']} has bad status {status!r}")
    return data


def mutate_registry(mutator: Callable[[dict[str, Any]], Any], path: Path | None = None) -> Any:
    path = path or registry_path()
    with ledger.LeaseLock(_lock_path(path)):
        data = load_registry(path)
        result = mutator(data)
        ledger._atomic_write_json(path, data)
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


def claim_slot(slot: str, task_id: str, path: Path | None = None) -> dict[str, Any]:
    def claim(data: dict[str, Any]) -> dict[str, Any]:
        entry = _require_slot(data, slot)
        status = entry.get("status")
        if status != "available":
            raise WorkerSlotRefusal(f"cloud worker slot {slot} is {status}")
        entry["status"] = "busy"
        entry["current_task"] = task_id
        _touch(entry)
        return dict(entry)

    return mutate_registry(claim, path)


def claim_available_slot(task_id: str, repo: str | None = None, path: Path | None = None) -> dict[str, Any] | None:
    def claim(data: dict[str, Any]) -> dict[str, Any] | None:
        candidates = [
            entry for entry in data["slots"]
            if entry.get("status") == "available"
            and (not repo or not entry.get("repo") or entry.get("repo") == repo)
        ]
        if not candidates:
            return None
        entry = candidates[0]
        entry["status"] = "busy"
        entry["current_task"] = task_id
        _touch(entry)
        return dict(entry)

    return mutate_registry(claim, path)


def release_busy_slot(slot: str, task_id: str | None = None, path: Path | None = None) -> None:
    def release(data: dict[str, Any]) -> None:
        entry = _find_slot(data, slot)
        if entry is None or entry.get("status") != "busy":
            return None
        if task_id is not None and entry.get("current_task") != task_id:
            return None
        entry["status"] = "available"
        entry["current_task"] = None
        _touch(entry)
        return None

    mutate_registry(release, path)


def set_session(slot: str, session_id: str, path: Path | None = None) -> dict[str, Any]:
    if not session_id or not session_id.strip():
        raise ValueError("cloud worker set requires a non-empty session id")

    def replace(data: dict[str, Any]) -> dict[str, Any]:
        entry = _require_slot(data, slot)
        entry["session_id"] = session_id.strip()
        entry["status"] = "available"
        entry["current_task"] = None
        entry.pop("unavailable_reason", None)
        _touch(entry)
        return dict(entry)

    return mutate_registry(replace, path)


def replacement_request(slot: str, session_id: str, reason: str) -> str:
    return (
        f"Creator: please manually replace Devin cloud worker slot {slot}; "
        f"session {session_id} is unusable ({reason}). Reprovision a Free-mode cloud session, "
        f"then run: hx cloud worker set {slot} --session <new-session-id>"
    )


def build_worker_command(bin_path: Path, session_id: str, prompt: str) -> list[str]:
    # Deliberately no --model: the creator-provisioned session keeps its Free mode.
    return [str(bin_path), "--cloud", "-r", session_id, "-p", prompt]


def parse_worker_result(text: str) -> dict[str, Any] | None:
    for line in text.splitlines():
        if not line.startswith("CLOUD-RESULT "):
            continue
        rest = line[len("CLOUD-RESULT "):]
        matches = list(re.finditer(r"([A-Za-z_][A-Za-z0-9_]*)=", rest))
        if not matches:
            continue
        values: dict[str, str] = {}
        for index, match in enumerate(matches):
            end = matches[index + 1].start() if index + 1 < len(matches) else len(rest)
            values[match.group(1)] = rest[match.end():end].strip()
        branch = values.get("branch") or ""
        commit = values.get("commit") or ""
        if not branch or not commit or branch.startswith("<") or commit.startswith("<"):
            continue
        result: dict[str, Any] = dict(values)
        if "session" in values:
            result["session_id"] = None if values["session"].lower() == "unknown" else values["session"]
        if "tests" in values:
            result["test_summary"] = values["tests"]
        return result
    return None


def _first_line(text: str) -> str:
    for line in text.splitlines():
        if line.strip():
            return line.strip()[:240]
    return "no diagnostic output"


def cli_error_text(stdout: str, stderr: str) -> str:
    """Devin CLI diagnostics, excluding the cloud session transcript on stdout."""
    lines = [stderr.strip()] if stderr.strip() else []
    for line in stdout.splitlines():
        if re.match(r"^\s*(?:agent\s+)?(?:error|fatal)(?:\s*:|\b)", line, re.IGNORECASE):
            lines.append(line.strip())
    return "\n".join(line for line in lines if line)


def unusable_reason(text: str) -> str | None:
    lowered = text.lower()
    session_markers = (
        "session not found", "no such session", "unknown session", "invalid session",
        "session expired", "session is expired", "session has expired", "expired session",
        "session no longer exists",
    )
    billing_markers = (
        "out_of_quota", "out of quota", "billing_restricted", "billing restricted",
        "billing error", "billing refusal", "insufficient credits", "quota exceeded",
        "quota refusal", "usage limit", "payment required",
    )
    auth_markers = (
        "not logged in", "login required", "authentication required", "not authenticated",
        "authentication failed", "authentication error",
        "unauthorized", "invalid token", "auth error", "auth failed", "http 401", "http 403",
    )
    for label, markers in (
        ("session not found or expired", session_markers),
        ("billing or quota refusal", billing_markers),
        ("authentication failure", auth_markers),
    ):
        if any(marker in lowered for marker in markers):
            return f"{label}: {_first_line(text)}"
    return None


def transient_network_error(text: str) -> bool:
    lowered = text.lower()
    markers = (
        "network", "connection reset", "connection refused", "connection aborted",
        "dns", "temporary failure", "timed out", "timeout", "bad gateway",
        "service unavailable", "temporarily unavailable", "502", "503", "504",
        "websocket", "eof", "disconnected",
    )
    return any(marker in lowered for marker in markers)


def _finish_slot(
    slot: str,
    session_id: str,
    status: str,
    *,
    reason: str | None = None,
    path: Path | None = None,
) -> None:
    def finish(data: dict[str, Any]) -> None:
        entry = _find_slot(data, slot)
        if entry is None or str(entry.get("session_id") or "") != session_id:
            return None
        entry["status"] = status
        entry["current_task"] = None
        if status == "available":
            entry.pop("unavailable_reason", None)
        if reason is not None:
            entry["unavailable_reason"] = reason
        _touch(entry)
        return None

    mutate_registry(finish, path)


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
    claim: bool = True,
    path: Path | None = None,
) -> dict[str, Any]:
    from hx.usage import load_policy

    prompt_path = Path(prompt_file)
    prompt = prompt_path.read_text(encoding="utf-8")
    policy = policy if policy is not None else load_policy()
    bin_path = devin.devin_bin(policy)
    if bin_path is None:
        raise RuntimeError("devin CLI not found (policy.devin.bin)")
    if claim:
        entry = claim_slot(slot, task_id, path)
    else:
        entry = _require_slot(load_registry(path), slot)
    session_id = str(entry.get("session_id") or "")
    if not session_id:
        _finish_slot(slot, session_id, "unavailable", reason="missing session id", path=path)
        raise WorkerSlotRefusal(f"cloud worker slot {slot} has no session id")

    cwd = Path(cwd or Path.cwd()).resolve()
    _idle, max_runtime = ocrun.activity_limits(policy, timeout)
    command = build_worker_command(bin_path, session_id, prompt)
    attempts = 1
    exit_code, out, err, timed_out, terminated = ocrun.execute(
        command,
        cwd,
        max_runtime,
        env=ocrun._one_off_env(f"cloud-worker-{slot}", devin.run_env()),
    )
    output = "\n".join(part for part in (out, err) if part)
    error_output = cli_error_text(out, err)
    diagnostic = error_output or output
    parsed = parse_worker_result(output)
    reason = unusable_reason(error_output)
    if reason and (exit_code != 0 or parsed is None):
        _finish_slot(slot, session_id, "unavailable", reason=reason, path=path)
        record_replacement_request(cwd, slot, session_id, reason)
        request = replacement_request(slot, session_id, reason)
        return {
            "ok": False, "slot": slot, "session_id": session_id, "task_id": task_id,
            "attempts": attempts, "command": command, "failure": {"kind": "unusable", "reason": reason},
            "replacement_request": request,
        }

    if exit_code == 0 and parsed is not None:
        _finish_slot(slot, session_id, "available", path=path)
        return {
            "ok": True, "slot": slot, "session_id": session_id, "task_id": task_id,
            "attempts": attempts, "command": command, "result": parsed, "failure": None,
        }

    if timed_out:
        reason = "termination-unconfirmed; slot left busy" if not terminated else "timeout; slot left busy"
        failure = {"kind": "tool", "reason": reason}
    elif exit_code not in (None, 0):
        if transient_network_error(error_output):
            # No prompt is ever resent: a re-send can start the same task twice.
            # No non-prompt reattach support is established here, so the lead owns recovery.
            failure = {"kind": "disconnected", "reason": f"disconnected; slot left busy: {_first_line(diagnostic)}"}
        else:
            failure = {"kind": "exit", "reason": f"devin exited {exit_code}: {_first_line(diagnostic)}"}
            _finish_slot(slot, session_id, "available", path=path)
    else:
        failure = {"kind": "no-result", "reason": "missing CLOUD-RESULT line in output"}
        _finish_slot(slot, session_id, "available", path=path)
    return {
        "ok": False, "slot": slot, "session_id": session_id, "task_id": task_id,
        "attempts": attempts, "command": command, "failure": failure,
    }


def run_job(slot: str, prompt_file: str, task_id: str, queued_job: str | None = None) -> int:
    result = send(slot, prompt_file, task_id, claim=False)
    if result["ok"] and queued_job:
        source = Path(queued_job)
        archive = source.parent / "started" / source.name
        archive.parent.mkdir(parents=True, exist_ok=True)
        if archive.exists():
            result["ok"] = False
            result["failure"] = {"kind": "policy", "reason": f"{source.name} already started"}
        else:
            source.rename(archive)
    print(json.dumps(result, indent=2))
    return 0 if result["ok"] else 1


def list_command(as_json: bool = False) -> int:
    data = load_registry()
    slots = [
        {
            "slot": entry.get("slot"),
            "status": entry.get("status"),
            "current_task": entry.get("current_task"),
            "last_activity": entry.get("last_activity"),
            "billing_mode": entry.get("billing_mode"),
            "session_id": entry.get("session_id"),
        }
        for entry in data["slots"]
    ]
    if as_json:
        print(json.dumps({"slots": slots}, indent=2))
        return 0
    if not slots:
        print("Devin cloud workers: (none registered)")
        return 0
    print("Devin cloud workers:")
    for entry in slots:
        print(
            f"  {entry['slot']} status={entry['status']} "
            f"current_task={entry['current_task'] or '-'} "
            f"last_activity={entry['last_activity'] or '-'} "
            f"billing_mode={entry['billing_mode'] or '-'} "
            f"session_id={entry['session_id'] or '-'}"
        )
    return 0


def send_command(slot: str, prompt_file: str, task_id: str) -> int:
    result = send(slot, prompt_file, task_id)
    if result.get("replacement_request"):
        print(result["replacement_request"])
    print(json.dumps(result, indent=2))
    return 0 if result["ok"] else 1


def set_command(slot: str, session_id: str) -> int:
    entry = set_session(slot, session_id)
    print(json.dumps(entry, indent=2))
    return 0


def worker_prompt(prompt: str, repo: str, branch: str) -> str:
    return prompt.rstrip() + devin.CLOUD_PROMPT_SUFFIX.format(repo=repo, branch=branch)


def background_command(slot: str, prompt_file: Path, task_id: str, queued_job: Path) -> list[str]:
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
    ]
