"""Trusted pre-task snapshots of unrelated untracked pane-checkout entries.

At genuine verified task acquisition the shared pane checkout may already
contain untracked files that have nothing to do with the task. One immutable
acquisition identity — verified terminal address, generation and session,
exact task, owner, canonical root and ledger identity — is bound to a bounded
path+SHA256 manifest captured atomically with the assignment itself, before
any worker command can start. When evidence cannot be verified a durable
ineligible marker is committed instead, so a retry, re-claim or reopen can
never retroactively manufacture proof for that acquisition.

The proof is deliberately fragile: any new, changed, removed, replaced or
unreadable entry, any overlap with current, original or cumulative ownership
(canonical path-segment ancestor/descendant, never string prefixes), any
sensitive or non-regular path, any malformed, missing or misbound snapshot
and any terminal identity change invalidates it, and the dirty hold applies.
"""
from __future__ import annotations

import hashlib
import os
import re
import stat
import uuid
from pathlib import Path
from typing import Any

from hx import checkpoint, ledger

VERSION = 2
MAX_ENTRIES = 256
MAX_FILE_BYTES = 64 * 1024 * 1024

_SAFE_TASK = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,79}\Z")
_SENSITIVE_SEGMENT = re.compile(
    r"\.env($|\.)|\.ssh\Z|id_rsa|id_ed25519|credentials|auth\.json", re.IGNORECASE)
_SENSITIVE_SUFFIX = re.compile(r"\.(pem|key|p12|pfx)$", re.IGNORECASE)


def _snapshot_dir(led: ledger.Ledger) -> Path:
    return led.repo_root / ".hx" / "pre-task-snapshots"


def snapshot_path(led: ledger.Ledger, task_id: str) -> Path | None:
    if not _SAFE_TASK.fullmatch(task_id or ""):
        return None
    return _snapshot_dir(led) / f"{task_id}.json"


def _safe_relative(rel: str) -> bool:
    if not rel or "\\" in rel or rel.startswith("/") or "\x00" in rel:
        return False
    parts = rel.split("/")
    if any(part in ("", ".", "..") for part in parts):
        return False
    if parts[0] == ".hx":
        return False
    return not any(_SENSITIVE_SEGMENT.search(part) for part in parts) and not _SENSITIVE_SUFFIX.search(rel)


def _untracked_relative_paths(repo_root: Path) -> list[str] | None:
    rc, out, _error = checkpoint._run_git(
        ["status", "--porcelain", "-z", "--untracked-files=all"], repo_root)
    if rc:
        return None
    rels: list[str] = []
    entries = iter(out.split("\0"))
    for entry in entries:
        if not entry:
            continue
        if len(entry) < 4:
            return None
        if "R" in entry[:2] or "C" in entry[:2]:
            original = next(entries, "")
            if not original:
                return None
        if entry[:2] == "??":
            rels.append(entry[3:])
    return rels


def _digest_regular_file(path: Path) -> tuple[str, int] | None:
    try:
        info = os.lstat(path)
        if not stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode):
            return None
        if info.st_size > MAX_FILE_BYTES:
            return None
        digest = hashlib.sha256()
        with open(path, "rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest(), info.st_size
    except OSError:
        return None


def verified_seat(member: dict | None, owner: str) -> dict[str, Any] | None:
    """The immutable terminal identity a genuine acquisition can bind to.

    Anything missing or mismatched means no eligible proof: never a manual,
    null or legacy identity."""
    if not isinstance(member, dict):
        return None
    if member.get("name") != owner:
        return None
    address = member.get("address")
    generation = member.get("created_ms")
    session = member.get("session_id")
    if not address or not isinstance(address, str):
        return None
    if not isinstance(generation, int) or isinstance(generation, bool):
        return None
    if not session or not isinstance(session, str):
        return None
    return {"address": address, "generation": generation, "session": session}


def prepare(led: ledger.Ledger, task_id: str, owner: str,
            seat: dict[str, Any] | None) -> dict[str, Any] | None:
    """Scan and hash the pre-task untracked baseline outside the ledger lock.

    Returns the complete immutable evidence document, or None when anything
    is unverifiable — the caller then commits a durable ineligible marker so
    this acquisition can never be retroactively repaired."""
    identity = verified_seat(seat, owner)
    if identity is None or snapshot_path(led, task_id) is None:
        return None
    try:
        repo_root = led.repo_root.resolve()
        rels = _untracked_relative_paths(repo_root)
        if rels is None or len(rels) > MAX_ENTRIES:
            return None
        entries = []
        for rel in sorted(set(rels)):
            if not _safe_relative(rel):
                continue
            result = _digest_regular_file(repo_root / rel)
            if result is None:
                return None
            entries.append({"path": rel, "sha256": result[0], "size": result[1]})
        task: dict[str, Any] = {}
        try:
            task = led.get_task(task_id) or {}
        except Exception:
            task = {}
        return {
            "v": VERSION,
            "eligible": True,
            "acquisition": uuid.uuid4().hex,
            "task": task_id,
            "owner": owner,
            "address": identity["address"],
            "generation": identity["generation"],
            "session": identity["session"],
            "repo": ledger._canonical_path(repo_root),
            "ledger": led._ledger_identity(),
            "captured_at": ledger._utcnow().isoformat(),
            "owned_at_acquisition": list(task.get("files", []) or []),
            "entries": entries,
        }
    except Exception:
        return None


def commit(led: ledger.Ledger, task_id: str, owner: str,
           evidence: dict[str, Any] | None, ineligible_reason: str) -> bool:
    """Commit the acquisition record atomically inside the assignment lock.

    Exactly one record ever exists for an acquisition: the verified proof or
    a durable ineligible marker. Never overwritten by a retry, re-claim or
    reopen. Called with the dual lock held so no worker can observe the
    assignment before its evidence is decided."""
    try:
        path = snapshot_path(led, task_id)
        if path is None or path.exists():
            return False
        doc = evidence if evidence is not None else {
            "v": VERSION,
            "eligible": False,
            "task": task_id,
            "owner": owner,
            "reason": ineligible_reason,
            "captured_at": ledger._utcnow().isoformat(),
        }
        _snapshot_dir(led).mkdir(parents=True, exist_ok=True)
        ledger._atomic_write_json(path, doc)
        return True
    except Exception:
        return False


def load(led: ledger.Ledger, task_id: str) -> dict[str, Any] | None:
    try:
        path = snapshot_path(led, task_id)
        if path is None or not path.exists():
            return None
        import json
        doc = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(doc, dict) or doc.get("v") != VERSION:
            return None
        if doc.get("eligible") is not True:
            return None
        entries = doc.get("entries")
        if not isinstance(entries, list) or len(entries) > MAX_ENTRIES:
            return None
        for entry in entries:
            if (not isinstance(entry, dict)
                    or not isinstance(entry.get("path"), str)
                    or not isinstance(entry.get("sha256"), str)
                    or len(entry["sha256"]) != 64):
                return None
        for field, kind in (("task", str), ("owner", str), ("address", str),
                            ("generation", int), ("session", str), ("repo", str),
                            ("ledger", str), ("acquisition", str)):
            if not isinstance(doc.get(field), kind) or isinstance(doc.get(field), bool):
                return None
        if not isinstance(doc.get("owned_at_acquisition"), list):
            return None
        return doc
    except Exception:
        return None


def _canon(path: Any) -> str:
    return ledger._canonical_path(str(path))


def _segments(canon: str) -> tuple:
    return tuple(part for part in canon.replace("\\", "/").split("/") if part)


def _paths_overlap(first: str, second: str) -> bool:
    """Canonical path-segment ancestor/descendant comparison: exact match or
    either path inside the other. Never a string-prefix match, so /a/sub and
    /a/subother correctly do not collide."""
    one, two = _segments(first), _segments(second)
    if not one or not two:
        return False
    shortest = min(len(one), len(two))
    return one[:shortest] == two[:shortest]


def validate(led: ledger.Ledger, task: dict[str, Any], untracked_rels: list[str],
             *, member: dict | None = None) -> bool:
    """Prove the exact current untracked set is the byte-identical pre-task
    baseline for this finished task, bound to the immutable acquisition
    identity. Any doubt answers False."""
    try:
        doc = load(led, str(task.get("id") or ""))
        if doc is None:
            return False
        if doc["task"] != task.get("id") or doc["owner"] != task.get("owner"):
            return False
        repo = ledger._canonical_path(led.repo_root)
        if doc["repo"] != repo or doc["ledger"] != led._ledger_identity():
            return False
        if not isinstance(member, dict):
            return False
        if member.get("address") != doc["address"]:
            return False
        if member.get("created_ms") != doc["generation"]:
            return False
        session = member.get("session_id")
        if not session or session != doc["session"]:
            return False
        entries = {entry["path"]: entry["sha256"] for entry in doc["entries"]}
        if len(entries) != len(doc["entries"]):
            return False
        # control state is never part of the comparison
        current = sorted(rel for rel in untracked_rels if rel.split("/")[0] != ".hx")
        if sorted(entries) != current:
            return False
        root = led.repo_root.resolve()
        canonical_entries = [ledger._canonical_path(root / rel) for rel in entries]
        # ownership is cumulative across the whole task lifetime: original
        # acquisition ownership, every later addition, and nothing ever drops
        # out when a path is removed before close
        owned: list[str] = list(task.get("files", []) or [])
        owned.extend(str(p) for p in doc.get("owned_at_acquisition") or [])
        owned.extend(str(p) for p in task.get("files_cumulative") or [])
        owned_canon = {_canon(p) for p in owned}
        for entry_canon in canonical_entries:
            if any(_paths_overlap(entry_canon, owned_path) for owned_path in owned_canon):
                return False
        for other in led.list_tasks():
            if other.get("status") in ledger.Ledger.OPEN_STATUSES:
                for p in other.get("files", []) or []:
                    if any(_paths_overlap(entry_canon, _canon(p)) for entry_canon in canonical_entries):
                        return False
        for rel, expected in entries.items():
            result = _digest_regular_file(root / rel)
            if result is None or result[0] != expected:
                return False
        return True
    except Exception:
        return False
