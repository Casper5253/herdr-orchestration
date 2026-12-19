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


def _file_identity(info) -> tuple[int, int] | None:
    """Positive platform regular-file identity: device+inode. Missing or
    unsupported identity fails closed — a same-path replacement, even with
    byte-identical content, is a different file and must never validate."""
    try:
        dev = info.st_dev
        ino = info.st_ino
    except AttributeError:
        return None
    if not isinstance(dev, int) or not isinstance(ino, int) or ino == 0:
        return None
    return (dev, ino)


def _components_regular(root: Path, rel: str) -> bool:
    """Every path component between the exact root and the entry must be a
    real directory inside the root — no symlink, reparse or junction
    traversal at any depth."""
    try:
        current = root
        parts = rel.split("/")[:-1]
        for part in parts:
            current = current / part
            info = os.lstat(current)
            if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
                return False
        return True
    except OSError:
        return False


def _digest_regular_file(path: Path):
    """(sha256, size, dev, ino) for a genuine regular file, else None.

    The file is opened by path after lstat; identity is verified again on the
    open descriptor so a replacement racing the read never confuses the
    digest with the wrong file."""
    try:
        info = os.lstat(path)
        if not stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode):
            return None
        if info.st_size > MAX_FILE_BYTES:
            return None
        identity = _file_identity(info)
        if identity is None:
            return None
        digest = hashlib.sha256()
        fd = os.open(path, os.O_RDONLY)
        try:
            opened = os.fstat(fd)
            if _file_identity(opened) != identity:
                return None
            with os.fdopen(fd, "rb") as stream:
                fd = -1
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(chunk)
        finally:
            if fd >= 0:
                os.close(fd)
        after = os.lstat(path)
        if _file_identity(after) != identity or after.st_size != info.st_size:
            return None
        return digest.hexdigest(), info.st_size, identity[0], identity[1]
    except OSError:
        return None


def verified_seat(member: dict | None, owner: str) -> dict[str, Any] | None:
    """The immutable terminal identity a genuine acquisition can bind to.

    Only a host-verified IDLE opencode seat with positive owner/team/role/
    address/generation/session/turn evidence can anchor an acquisition — a
    seat busy with ongoing work has no pre-task baseline, and a manual, null
    or legacy identity is never acceptable."""
    if not isinstance(member, dict):
        return None
    if member.get("name") != owner:
        return None
    if member.get("kind") != "opencode":
        return None
    if member.get("status") != "idle":
        return None
    team = member.get("team")
    role = member.get("role")
    if not isinstance(team, str) or not team or not isinstance(role, str) or not role:
        return None
    if member.get("name") != f"{team}-{role}":
        return None
    address = member.get("address")
    generation = member.get("created_ms")
    session = member.get("session_id")
    turn = member.get("turn")
    cwd = member.get("cwd")
    if not address or not isinstance(address, str):
        return None
    if not isinstance(generation, (int, float)) or isinstance(generation, bool):
        return None
    if not session or not isinstance(session, str):
        return None
    if not isinstance(turn, int) or isinstance(turn, bool):
        return None
    if not isinstance(cwd, str) or not cwd:
        return None
    return {"address": address, "generation": generation, "session": session,
            "turn": turn, "team": team, "role": role, "cwd": cwd}


def _git_root(cwd: str) -> str | None:
    """The canonical git root of the seat's actual pane, or None."""
    try:
        rc, out, _err = checkpoint._run_git(["rev-parse", "--show-toplevel"], Path(cwd))
        if rc:
            return None
        top = out.splitlines()[0].strip() if out.strip() else ""
        if not top:
            return None
        return ledger._canonical_path(top)
    except Exception:
        return None


def _same_identity(staged: dict[str, Any], member: dict | None, owner: str) -> bool:
    fresh = verified_seat(member, owner)
    if fresh is None:
        return False
    return all(staged.get(key) == fresh[key]
               for key in ("address", "generation", "session", "turn", "team", "role", "cwd"))


def prepare(led: ledger.Ledger, task_id: str, owner: str,
            seat: dict[str, Any] | None,
            reseat=None) -> dict[str, Any] | None:
    """Scan and hash the pre-task untracked baseline outside the ledger lock.

    The actual pane git root is resolved from the verified seat's cwd and
    must be exactly the canonical shared ledger root — evidence from any
    other root is foreign. After the bounded scan the seat identity, turn,
    status and root are re-resolved; anything changed or unverifiable while
    staging means no eligible proof. Returns the complete immutable evidence
    document, or None — the caller then binds a durable ineligible marker so
    this acquisition can never be retroactively repaired."""
    identity = verified_seat(seat, owner)
    if identity is None or snapshot_path(led, task_id) is None:
        return None
    try:
        pane_root = _git_root(identity["cwd"])
        ledger_root = ledger._canonical_path(led.repo_root)
        if pane_root is None or pane_root != ledger_root:
            return None
        repo_root = led.repo_root.resolve()
        rels = _untracked_relative_paths(repo_root)
        if rels is None or len(rels) > MAX_ENTRIES:
            return None
        entries = []
        for rel in sorted(set(rels)):
            if not _safe_relative(rel):
                continue
            if not _components_regular(repo_root, rel):
                return None
            result = _digest_regular_file(repo_root / rel)
            if result is None:
                return None
            entries.append({"path": rel, "sha256": result[0], "size": result[1],
                            "dev": result[2], "ino": result[3]})
        # staging revalidation: the verified seat must be the same idle member
        # on the same root after the scan as before it
        if reseat is not None:
            try:
                fresh = reseat()
            except Exception:
                return None
            if not _same_identity(identity, fresh, owner):
                return None
            if _git_root(verified_seat(fresh, owner)["cwd"]) != ledger_root:
                return None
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
            "turn": identity["turn"],
            "team": identity["team"],
            "role": identity["role"],
            "repo": ledger_root,
            "pane_root": pane_root,
            "ledger": led._ledger_identity(),
            "staged_rev": task.get("rev", 0),
            "captured_at": ledger._utcnow().isoformat(),
            "owned_at_acquisition": list(task.get("files", []) or []),
            "entries": entries,
        }
    except Exception:
        return None


def acquisition_binding(evidence: dict[str, Any] | None, task_id: str, owner: str,
                        ineligible_reason: str) -> dict[str, Any]:
    """The immutable acquisition identity bound into authoritative ledger
    task state in the same transition as the assignment itself."""
    if evidence is None:
        return {
            "state": "ineligible",
            "reason": ineligible_reason,
            "task": task_id,
            "owner": owner,
            "bound_at": ledger._utcnow().isoformat(),
        }
    return {
        "state": "verified",
        "id": evidence["acquisition"],
        "task": task_id,
        "owner": owner,
        "address": evidence["address"],
        "generation": evidence["generation"],
        "session": evidence["session"],
        "turn": evidence["turn"],
        "team": evidence["team"],
        "role": evidence["role"],
        "repo": evidence["repo"],
        "pane_root": evidence["pane_root"],
        "ledger": evidence["ledger"],
        "staged_rev": evidence.get("staged_rev", 0),
        "bound_at": evidence["captured_at"],
    }


def commit(led: ledger.Ledger, task_id: str, owner: str,
           evidence: dict[str, Any] | None, ineligible_reason: str,
           task: dict[str, Any] | None = None) -> bool:
    """Bind the acquisition into the authoritative task state and persist the
    sidecar manifest, inside the assignment lock, before the save publishes
    anything. Exactly one binding ever exists for a task: verified proof or
    durable ineligible marker — never overwritten by a retry, re-claim or
    reopen. The sidecar is non-authoritative storage for the entry manifest
    only; when its persistence fails the binding is durably ineligible in the
    ledger itself, with no later reattempt. Returns False when no verified
    proof could be persisted."""
    if task is None:
        return False
    if task.get("acquisition") is not None:
        return False
    if evidence is None:
        task["acquisition"] = acquisition_binding(None, task_id, owner, ineligible_reason)
        return False
    binding = acquisition_binding(evidence, task_id, owner, ineligible_reason)
    try:
        path = snapshot_path(led, task_id)
        if path is None:
            raise OSError("no sidecar path")
        _snapshot_dir(led).mkdir(parents=True, exist_ok=True)
        ledger._atomic_write_json(path, evidence)
    except Exception:
        # manifest persistence failed: the durable ineligible binding still
        # commits inside the same ledger transition — no proof, no reattempt
        binding = acquisition_binding(None, task_id, owner, "manifest-persistence-failed")
        binding["id"] = evidence.get("acquisition")
        task["acquisition"] = binding
        return False
    task["acquisition"] = binding
    return True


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
                            ("generation", (int, float)), ("session", str), ("repo", str),
                            ("pane_root", str), ("ledger", str), ("acquisition", str),
                            ("team", str), ("role", str)):
            value = doc.get(field)
            if not isinstance(value, kind) or isinstance(value, bool):
                return None
        if not isinstance(doc.get("turn"), int) or isinstance(doc.get("turn"), bool):
            return None
        for entry in entries:
            if (not isinstance(entry.get("dev"), int) or not isinstance(entry.get("ino"), int)
                    or entry.get("ino") == 0):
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
    baseline for this finished task, bound to the immutable authoritative
    acquisition identity. The ledger task binding is authoritative; the
    sidecar is non-authoritative manifest storage linked by the exact
    acquisition nonce. Any doubt answers False."""
    try:
        binding = task.get("acquisition")
        if not isinstance(binding, dict) or binding.get("state") != "verified":
            return False
        nonce = binding.get("id")
        if not isinstance(nonce, str) or not nonce:
            return False
        if binding.get("task") != task.get("id") or binding.get("owner") != task.get("owner"):
            return False
        repo = ledger._canonical_path(led.repo_root)
        if binding.get("repo") != repo or binding.get("pane_root") != repo:
            return False
        if binding.get("ledger") != led._ledger_identity():
            return False
        if not isinstance(member, dict):
            return False
        if member.get("address") != binding.get("address"):
            return False
        if member.get("created_ms") != binding.get("generation"):
            return False
        session = member.get("session_id")
        if not session or session != binding.get("session"):
            return False
        if member.get("kind") != "opencode":
            return False
        # the sidecar manifest is evidence only when exactly linked to the
        # authoritative acquisition id; wrong, foreign or stale nonces fail
        doc = load(led, str(task.get("id") or ""))
        if doc is None:
            return False
        if doc.get("acquisition") != nonce:
            return False
        if doc.get("task") != task.get("id") or doc.get("owner") != task.get("owner"):
            return False
        if doc.get("repo") != repo or doc.get("pane_root") != repo:
            return False
        if doc.get("ledger") != led._ledger_identity():
            return False
        entries = {entry["path"]: entry for entry in doc["entries"]}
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
        for rel, entry in entries.items():
            path = root / rel
            if not _components_regular(root, rel):
                return False
            try:
                info = os.lstat(path)
            except OSError:
                return False
            if not stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode):
                return False
            # positive file identity: a same-path replacement — even with
            # byte-identical content — is a different file and never validates
            identity = _file_identity(info)
            if identity is None or identity != (entry.get("dev"), entry.get("ino")):
                return False
            result = _digest_regular_file(path)
            if result is None or result[0] != entry.get("sha256"):
                return False
        return True
    except Exception:
        return False
