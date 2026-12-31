"""One private snapshot for the scheduled check, list and lead watch."""

from __future__ import annotations

import datetime as dt
import json
import math
from pathlib import Path

from hx import context, host, ledger, paths, say_intent, say_outbox

# The scheduled check runs every ten minutes. Flag a missed scan after two intervals.
STALE_SECONDS = 20 * 60
STATES = say_outbox.FINISHED_STATES | say_outbox.RETRYABLE_STATES | {"accepted", "awaiting-input", "uncertain"}


def _path(team: str, directory: Path | None = None) -> Path:
    if not host.HC_LABEL.fullmatch(team):
        raise ValueError("invalid notice team")
    return (directory or paths.hx_dir()) / f"team-notices-{team}.json"


def _records(roots, team):
    for root in roots:
        try:
            directories = sorted(root.iterdir())
        except FileNotFoundError:
            continue
        for directory in directories:
            if not directory.name.startswith((team + "__", team + "-")):
                continue
            if directory.resolve().parent != root.resolve():
                raise ValueError("sender directory outside outbox")
            for path in sorted(directory.iterdir()):
                if path.suffix.lower() != ".json":
                    continue
                if path.resolve().parent != directory.resolve():
                    raise ValueError(f"notice record outside sender directory {path.name}")
                record = say_outbox._read_record(path)
                if record is None:
                    raise ValueError(f"unreadable notice record {path.name}")
                key = record.get("sender_key")
                if key is None and directory.name.startswith(team + "-"):
                    role = directory.name[len(team) + 1:]
                    if "-" not in role and host.HC_LABEL.fullmatch(role):
                        key = team + "__" + role
                if (isinstance(key, str) and not key.startswith(team + "__")
                        and directory.name == key.replace("__", "-", 1)):
                    continue
                if (not isinstance(key, str) or not key.startswith(team + "__")
                        or record.get("sender") != key.replace("__", "-", 1)
                        or directory.name not in (key, key.replace("__", "-", 1))
                        or record.get("id") != path.stem
                        or not isinstance(record.get("target"), str) or not record["target"].strip()):
                    raise ValueError(f"invalid notice identity {path.name}")
                yield path, record


def _entry(path, record, now):
    state = say_outbox._record_state(record)
    if record.get("state", state) not in STATES:
        raise ValueError(f"invalid notice status {path.name}")
    if state in ("delivered", "swept"):
        return None
    created = context._timestamp(record.get("created_at") or record.get("updated_at"))
    if created is None:
        raise ValueError(f"invalid notice data {path.name}")
    reset = say_outbox._reset_pending(path, record)
    expires = context._timestamp(record.get("expires_at"))
    if record.get("expires_at") and expires is None:
        raise ValueError(f"invalid notice expiry {path.name}")
    expiry = (say_intent._record_expiry_reason(record, now=now)
              or say_intent._control_wait_expiry_reason(record, now=now))
    urgent = (record.get("now") is True and state in say_outbox.RETRYABLE_STATES
              and not reset and not expiry)
    reason = record.get("note") or record.get("reason")
    if state == "expired" and isinstance(record.get("expiry_notice"), dict):
        reason = record["expiry_notice"].get("reason") or reason
    if not reason:
        reason = next((e["note"] for e in reversed(say_outbox._history_entries(record))
                       if isinstance(e, dict) and e.get("note")), "")
    return dict(id=record["id"], sender=record["sender"], target=record["target"],
                created=created.timestamp(), state=state, reason=str(reason),
                detail=say_outbox._state_line(record), urgent=urgent,
                expires=expires.timestamp() if expires else None,
                hold="team reset" if reset else expiry, signaled=False)


def _groups(roots, team, clock):
    now = dt.datetime.fromtimestamp(clock, dt.timezone.utc)
    entries = {}
    for path, record in _records(roots, team):
        entry = _entry(path, record, now)
        if entry is None:
            continue
        if entry["id"] in entries and entries[entry["id"]] != entry:
            raise ValueError(f"conflicting notice ID {entry['id']}")
        entries[entry["id"]] = entry
    groups = {}
    for entry in sorted(entries.values(), key=lambda e: (-e["created"], e["id"])):
        groups.setdefault(entry["target"], []).append(entry)
    return [dict(target=target, entries=items) for target, items in groups.items()]


def _load(path):
    snapshot = json.loads(path.read_bytes())
    if not isinstance(snapshot, dict) or snapshot.get("version") != 1:
        raise ValueError("invalid notice summary")
    if not math.isfinite(snapshot["scanned_at"]) or not isinstance(snapshot["groups"], list):
        raise ValueError("invalid notice timestamp or groups")
    seen = set()
    targets = set()
    for group in snapshot["groups"]:
        if (not isinstance(group["target"], str) or group["target"] in targets
                or not isinstance(group["entries"], list) or not group["entries"]):
            raise ValueError("invalid notice group")
        targets.add(group["target"])
        for entry in group["entries"]:
            if (entry["id"] in seen or entry["target"] != group["target"]
                    or entry["state"] not in STATES or not math.isfinite(entry["created"])
                    or type(entry["urgent"]) is not bool
                    or (entry["urgent"] and entry["state"] not in say_outbox.RETRYABLE_STATES)
                    or type(entry["signaled"]) is not bool
                    or (entry["expires"] is not None and not math.isfinite(entry["expires"]))
                    or not all(isinstance(entry[k], str)
                               for k in ("id", "state", "reason", "sender", "detail"))):
                raise ValueError("invalid notice entry")
            seen.add(entry["id"])
    return snapshot


def _save(path, snapshot):
    # Keep each receiver on one physical line, even with multiline reasons.
    groups = ",\n".join(json.dumps(group, allow_nan=False) for group in snapshot["groups"])
    header = json.dumps(dict(version=1, scanned_at=snapshot["scanned_at"]), allow_nan=False)
    say_outbox._atomic_write(path, header[:-1] + ', "groups": [\n' + groups + "\n]}\n")


def scan(directory, team, roots, clock, *, dry_run):
    path = _path(team, directory)

    def collect():
        groups = _groups(roots, team, clock)
        count = sum(len(group["entries"]) for group in groups)
        if not dry_run:
            try:
                previous = _load(path)
                signaled = {entry["id"] for group in previous["groups"]
                            for entry in group["entries"] if entry["signaled"]}
            except FileNotFoundError:
                signaled = set()
            for group in groups:
                for entry in group["entries"]:
                    entry["signaled"] = entry["id"] in signaled
            _save(path, dict(version=1, scanned_at=clock, groups=groups))
        return dict(type="notice-summary", receivers=len(groups), messages=count,
                    dry_run=dry_run)

    if dry_run:
        return collect()
    path.parent.mkdir(parents=True, exist_ok=True)
    with ledger.LeaseLock(path.with_suffix(".lock")):
        return collect()


def _fresh(snapshot, clock):
    return {entry["id"] for group in snapshot["groups"] for entry in group["entries"]
            if entry["urgent"] and not entry["signaled"]
            and (entry["expires"] is None or entry["expires"] > clock)
            and 0 <= clock - entry["created"] < say_intent.CONTROL_WAIT_SECONDS}


def _rows(snapshot, clock, sender, signals):
    status = "current" if 0 <= clock - snapshot["scanned_at"] < STALE_SECONDS else "stale"
    rows = []
    for group in snapshot["groups"]:
        entries = [e for e in group["entries"] if sender is None or e["sender"] == sender]
        if not entries:
            continue
        rows.append(dict(type="notice-summary", target=group["target"], status=status,
                         scanned_at=snapshot["scanned_at"], entries=entries,
                         signals=[e["id"] for e in entries if e["id"] in signals]))
    if not rows and status == "stale":
        rows.append(dict(type="notice-summary", status=status, scanned_at=snapshot["scanned_at"], signals=[]))
    return rows


def read(team, clock, *, sender=None, wake=False):
    """Claim fresh signals once, sharing the scan lock only when a claim is needed."""
    try:
        path = _path(team)
        snapshot = _load(path)
        signals = set()
        if wake and _fresh(snapshot, clock):
            with ledger.LeaseLock(path.with_suffix(".lock")):
                snapshot = _load(path)
                signals = _fresh(snapshot, clock)
                if signals:
                    for group in snapshot["groups"]:
                        for entry in group["entries"]:
                            if entry["id"] in signals:
                                entry["signaled"] = True
                    _save(path, snapshot)
        return _rows(snapshot, clock, sender, signals)
    except (OSError, ValueError, TypeError, KeyError, ledger.LockTimeout) as exc:
        return [dict(type="notice-summary", status="unknown", reason=str(exc), signals=[])]
