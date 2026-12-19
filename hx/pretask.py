"""Trusted pre-task snapshots of unrelated untracked pane-checkout entries.

At genuine task acquisition time the shared pane checkout may already contain
untracked files that have nothing to do with the task. Without evidence they
are indistinguishable from uncheckpointed edits, so the regular watcher holds
idle compactions forever. Capturing a bounded path+SHA256 manifest at the
trusted acquisition moment — before any worker command can run — lets the
watcher later prove the entries are exactly what they were, byte for byte.

The proof is deliberately fragile: any new, changed, removed, replaced or
unreadable entry, any overlap with task or open-work ownership, any sensitive
or non-regular path, any malformed or misbound snapshot invalidates it, and
the previous hold behaviour applies. Snapshots are never recaptured, never
retroactive and never store file content.
"""
from __future__ import annotations

import hashlib
import os
import re
import stat
from pathlib import Path
from typing import Any

from hx import checkpoint, ledger

VERSION = 1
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


def capture(led: ledger.Ledger, task_id: str, owner: str, *,
            session_id: str | None = None) -> bool:
    """Capture the pre-task untracked manifest once. Never raises, never
    overwrites existing proof, never captures outside genuine acquisition."""
    try:
        path = snapshot_path(led, task_id)
        if path is None or path.exists():
            return False
        repo_root = led.repo_root.resolve()
        rels = _untracked_relative_paths(repo_root)
        if rels is None or len(rels) > MAX_ENTRIES:
            return False
        entries = []
        for rel in sorted(set(rels)):
            if not _safe_relative(rel):
                continue
            target = repo_root / rel
            try:
                if target.resolve().parent != repo_root.resolve() and \
                        not str(target.resolve()).startswith(str(repo_root.resolve()) + os.sep):
                    return False
            except OSError:
                return False
            result = _digest_regular_file(target)
            if result is None:
                # Unreadable, non-regular or oversized entries make the whole
                # snapshot unreliable: record no eligible proof at all.
                return False
            entries.append({"path": rel, "sha256": result[0], "size": result[1]})
        task = {}
        try:
            task = led.get_task(task_id) or {}
        except Exception:
            task = {}
        doc = {
            "v": VERSION,
            "task": task_id,
            "owner": owner,
            "repo": ledger._canonical_path(repo_root),
            "ledger": led._ledger_identity(),
            "session": session_id or None,
            "assignment_rev": task.get("rev"),
            "captured_at": ledger._utcnow().isoformat(),
            "entries": entries,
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
        entries = doc.get("entries")
        if not isinstance(entries, list) or len(entries) > MAX_ENTRIES:
            return None
        for entry in entries:
            if (not isinstance(entry, dict)
                    or not isinstance(entry.get("path"), str)
                    or not isinstance(entry.get("sha256"), str)
                    or len(entry["sha256"]) != 64):
                return None
        if not isinstance(doc.get("task"), str) or not isinstance(doc.get("owner"), str):
            return None
        if not isinstance(doc.get("repo"), str) or not isinstance(doc.get("ledger"), str):
            return None
        return doc
    except Exception:
        return None


def validate(led: ledger.Ledger, task: dict[str, Any], untracked_rels: list[str],
             *, session_id: str | None = None) -> bool:
    """Prove the exact current untracked set is the byte-identical pre-task
    baseline for this finished task. Any doubt answers False."""
    try:
        doc = load(led, str(task.get("id") or ""))
        if doc is None:
            return False
        if doc["task"] != task.get("id") or doc["owner"] != task.get("owner"):
            return False
        repo = ledger._canonical_path(led.repo_root)
        if doc["repo"] != repo or doc["ledger"] != led._ledger_identity():
            return False
        if doc.get("session") and session_id and doc["session"] != session_id:
            return False
        entries = {entry["path"]: entry["sha256"] for entry in doc["entries"]}
        if len(entries) != len(doc["entries"]):
            return False
        # control state is never part of the comparison
        current = sorted(rel for rel in untracked_rels if rel.split("/")[0] != ".hx")
        if sorted(entries) != current:
            return False
        root = led.repo_root.resolve()
        canonical_entries = {ledger._canonical_path(root / rel) for rel in entries}
        owned = {ledger._canonical_path(p) for p in task.get("files", [])}
        if owned & canonical_entries:
            return False
        for other in led.list_tasks():
            if other.get("status") in ledger.Ledger.OPEN_STATUSES:
                open_owned = {ledger._canonical_path(p) for p in other.get("files", [])}
                if open_owned & canonical_entries:
                    return False
        for rel, expected in entries.items():
            target = root / rel
            result = _digest_regular_file(target)
            if result is None or result[0] != expected:
                return False
        return True
    except Exception:
        return False
