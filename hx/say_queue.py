"""Cross-project discovery and change detection for the lead's queue watch."""
from __future__ import annotations

import datetime
import json
import os
import re
import stat
from contextlib import ExitStack, redirect_stderr
from io import StringIO
from pathlib import Path

from hx import context, host, ledger, paths, say_intent, say_outbox, say_routing, usage


def roots(roster):
    projects = {paths.project_root().resolve()}
    for member in roster.values():
        cwd = Path(member.get("cwd") or "")
        if not cwd.is_absolute() or cwd.drive.startswith("\\\\") or not cwd.is_dir():
            continue
        # A seat may work below the Git root used by hx say.
        for parent in (cwd, *cwd.parents):
            if (parent / ".hx" / "outbox").is_dir():
                projects.add(parent.resolve())
                break
            if (parent / ".git").exists():
                break
    for project in sorted(projects):
        root = project / ".hx" / "outbox"
        if root.is_dir() and root.resolve() == root:
            yield root


class Index:
    """Only skip unchanged non-queue files. Always reread queued work and claim before mutation."""
    def __init__(self, root, team):
        self.root = root
        self.path = root.parent / f"drain-{team}.json"
        self.previous = say_outbox._read_record(self.path) or {}
        self.current = {}

    def queued(self, directory):
        with os.scandir(directory) as entries:
            for entry in entries:
                if not entry.name.lower().endswith(".json") or not entry.is_file(follow_symlinks=False):
                    continue
                try:
                    info = entry.stat(follow_symlinks=False)
                except FileNotFoundError:
                    continue
                if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                    continue
                key = directory.name + "/" + entry.name
                stamp = [info.st_mtime_ns, info.st_size]
                if self.previous.get(key) == stamp:
                    self.current[key] = stamp
                    continue
                path = Path(entry.path)
                record = say_outbox._read_record(path)
                if not record:
                    continue
                if say_outbox._record_state(record) != "queued-busy":
                    self.current[key] = stamp
                elif path.resolve() == path:
                    yield path, record

    def save(self):
        if self.previous != self.current:
            say_outbox._atomic_write(self.path, json.dumps(self.current, separators=(",", ":")))

    def hold(self, path, receiver, reason):
        key = path.parent.name + "/" + path.name
        info = path.stat()
        seat = receiver or {}
        self.current[key] = dict(session=seat.get("session_id"), turn=seat.get("turn"),
                                 stamp=[info.st_mtime_ns, info.st_size], reason=reason)
        previous = self.previous.get(key)
        if not isinstance(previous, dict) or previous.get("reason") != reason:
            print(f"Held {path.stem} -> {seat.get('name', '?')}: {reason}")

    def unchanged(self, path, record, detected, receiver):
        key = path.parent.name + "/" + path.name
        old = self.previous.get(key)
        if not isinstance(old, dict) or not isinstance(old.get("reason"), str):
            return False
        info = path.stat()
        if (old.get("stamp") != [info.st_mtime_ns, info.st_size]
                or old.get("session") != receiver.get("session_id") or old.get("turn") != receiver.get("turn")
                or _expired(record)
                or not _still_held(old["reason"], path, detected, receiver)):
            return False
        self.current[key] = old
        return True


def _expired(record):
    if record.get("expires_at") is not None:
        return bool(say_intent._record_expiry_reason(record))
    ttl = say_intent._work_ttl_seconds(say_routing._policy())
    age = datetime.datetime.now(datetime.timezone.utc) - context._timestamp(record["created_at"])
    return age.total_seconds() >= ttl


def _still_held(reason, path, detected, receiver):
    """Probe only the previous blocker. A cleared hold must pass the entire delivery path again."""
    from hx import say

    name, kind = receiver["name"], receiver["kind"]
    if reason == "pressure":
        with redirect_stderr(StringIO()):
            return say._under_pressure(name)
    if match := re.fullmatch(r"Jotarium ([PFQ]-\d+) status unavailable", reason):
        return not say_intent._jotarium_status(match[1])
    if reason in {"composer not empty", "worker busy on second look", "worker working; queued until idle"}:
        screen, staged = say._read_composer(detected, name, kind)
        if reason == "composer not empty":
            return staged is None or not host._composer_empty(staged, kind)
        return host.pane_state(screen, kind) == "busy"
    if reason.startswith(("compaction ", "reset ", "delivery in flight", "admission unavailable")):
        if say_outbox._claim_path(path).exists():
            return True
        try:
            verdict = ledger.key_stream_reason(ledger.default_ledger()._load_leases(), name,
                                                context._session(receiver))
            return verdict is not None and verdict[1] == reason
        except (ValueError, OSError):
            return reason.startswith("admission unavailable")
    if "GB free; heavy brief held" in reason:
        free = usage.free_memory_gb()
        return free is not None and free < 2.0
    # A transport race is not evidence that the next roster is still stale.
    return reason == "queued text or sender header changed"


def gone(record, roster):
    """Missing live evidence is not evidence that a session was replaced."""
    for side, field in (("sender", "sender"), ("receiver", "target")):
        name = record[field]
        live = roster.get(name)
        if not live:
            return f"missing {side} {name}"
        saved = record.get("queued_" + side) or {}
        if not isinstance(saved, dict):
            continue
        if side == "receiver":
            if not host._same_bound_member(live, live):
                continue
            if not record.get("session_id"):
                return "no original receiver session recorded"
            if record["session_id"] != live["session_id"]:
                return "original receiver session no longer exists"
        for key in (*host._TERMINAL_FIELDS, "session_id", "devin_resume_fingerprint"):
            if saved.get(key) and live.get(key) and saved[key] != live[key]:
                return f"original {side} {name} session no longer exists"
    return None


def expire_gone(detected, lead, roster, queue):
    """Recheck all obsolete identities with one fresh roster under their individual claims."""
    expired = set()
    with ExitStack() as stack:
        claimed = []
        for _, path, record, _ in queue:
            reason = gone(record, roster)
            if reason and say_outbox._claim(path) == "claimed":
                stack.callback(say_outbox._release_claim, path)
                claimed.append((path, record, reason))
        if not claimed:
            return expired
        fresh = detected.team(lead["team"] + "-")
        if not host._same_terminal(lead, fresh.get(lead["name"])):
            raise ValueError("lead identity changed during queue expiry")
        for path, record, reason in claimed:
            if gone(record, fresh) != reason or say_outbox._read_record(path) != record:
                continue
            say_outbox._write_state(path, "expired", note=reason)
            expired.add(path)
            print(f"Expired {path.stem} -> {record['target']}: {reason}")
    return expired
