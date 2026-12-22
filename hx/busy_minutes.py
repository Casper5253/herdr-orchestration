"""Read-only daily busy-seat-minute aggregation.

The aggregator consumes only durable interval evidence. It never treats a
queued message, current status, assignment time or file timestamp as work.
Provider readers expose only timestamps and identities; message text stays in
the transcript.
"""

from __future__ import annotations

import datetime as dt
import json
import math
import os
import re
import sqlite3
import subprocess
from pathlib import Path
from typing import Any, Iterable
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from hx import ledger, reconcile, team_structure

TIER_ORDER = ("leads", "pod_leads", "workers")
TIER_TARGETS = {"leads": 20, "pod_leads": 20, "workers": 60}
ROLE_TIERS = {
    "lead": "leads",
    "astra": "leads",
    "astra-deep": "leads",
    "sol1": "pod_leads",
    "sol2": "pod_leads",
    "cloud1": "workers",
    "cloud2": "workers",
    "opencode": "workers",
    "ocrun": "workers",
}
ROLE_KINDS = {
    "lead": "claude",
    "astra": "codex",
    "astra-deep": "codex",
    "sol1": "codex",
    "sol2": "codex",
    "cloud1": "devin-cloud",
    "cloud2": "devin-cloud",
    "opencode": "opencode",
    "ocrun": "ocrun",
}
def _configured_builder_kinds(policy: dict[str, Any] | None = None) -> dict[str, str]:
    if policy is None:
        try:
            from hx import usage
            policy = usage.load_policy()
        except Exception:
            return {}
    return {
        role: str(spec["kind"])
        for role, spec in team_structure.builder_seats(policy).items()
    }


def _role_tiers(policy: dict[str, Any] | None = None) -> dict[str, str]:
    tiers = dict(ROLE_TIERS)
    for role in _configured_builder_kinds(policy):
        tiers[role] = "workers"
    return tiers


def _role_kinds(policy: dict[str, Any] | None = None) -> dict[str, str]:
    kinds = dict(ROLE_KINDS)
    kinds.update(_configured_builder_kinds(policy))
    return kinds


SOURCE_SEMANTICS = {
    "claude": "user transcript input starts a turn; the last non-tool assistant transcript event before the next input or transcript end is the end",
    "codex": "user_message or user response_item starts a turn; the last assistant response_item before the next input or transcript end is the end",
    "opencode": "user time.created starts a turn; assistant time.completed is the end",
    "devin": "local CLI user steps start a turn; the last agent step without tool calls before the next input or transcript end is the end",
    "devin-cloud": "no durable local timestamped turn start/end source is available",
    "ocrun": "the outcome timestamp is the end and its measured latency_s is the duration",
}


def parse_instant(value: Any) -> dt.datetime | None:
    if isinstance(value, dt.datetime):
        return value.astimezone(dt.timezone.utc) if value.tzinfo else None
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = dt.datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.astimezone(dt.timezone.utc) if parsed.tzinfo else None


def iso(value: dt.datetime) -> str:
    return value.astimezone(dt.timezone.utc).isoformat()


def _percent(minutes: float, denominator: float) -> int | float | None:
    if denominator <= 0:
        return None
    value = round(minutes * 100.0 / denominator, 1)
    return int(value) if value == int(value) else value


def _window(as_of: dt.datetime, timezone_name: str) -> tuple[dt.datetime, dt.datetime, dt.datetime, dt.tzinfo]:
    try:
        zone = dt.timezone.utc if timezone_name == "UTC" else ZoneInfo(timezone_name)
    except ZoneInfoNotFoundError as exc:
        raise ValueError(f"unknown reporting timezone: {timezone_name}") from exc
    local = as_of.astimezone(zone)
    start_local = dt.datetime.combine(local.date(), dt.time(), tzinfo=zone)
    end_local = start_local + dt.timedelta(days=1)
    start = start_local.astimezone(dt.timezone.utc)
    full_end = end_local.astimezone(dt.timezone.utc)
    end = min(full_end, as_of.astimezone(dt.timezone.utc))
    return start, end, full_end, zone


def _union_minutes(rows: list[tuple[dt.datetime, dt.datetime]]) -> float:
    if not rows:
        return 0.0
    ordered = sorted(rows)
    total = 0.0
    cur_start, cur_end = ordered[0]
    for start, end in ordered[1:]:
        if start <= cur_end:
            cur_end = max(cur_end, end)
        else:
            total += (cur_end - cur_start).total_seconds() / 60.0
            cur_start, cur_end = start, end
    total += (cur_end - cur_start).total_seconds() / 60.0
    return total


def _minute_value(seconds: float) -> int | float:
    minutes = seconds / 60.0
    rounded = round(minutes, 3)
    return int(rounded) if rounded == int(rounded) else rounded


def _safe_reason(value: Any) -> str:
    text = str(value or "coverage unknown")
    text = re.sub(r"(?:[A-Za-z]:)?(?:~)?[\\/][^\s;]*", "[path]", text)
    text = re.sub(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b", "[id]", text)
    return re.sub(r"\b[0-9a-fA-F]{32,}\b", "[id]", text)


def _public_seat_name(value: Any) -> str:
    seat = str(value or "")
    return seat if seat in _role_tiers() or seat.startswith("<") else "<unclassified>"


def _coverage_entry(row: dict[str, Any]) -> dict[str, str]:
    return {
        "seat": _public_seat_name(row.get("seat")),
        "state": str(row.get("state") or "unknown"),
        "reason": _safe_reason(row.get("reason") or row.get("state") or "coverage unknown"),
    }


def aggregate(
    intervals: Iterable[dict[str, Any]],
    roster: dict[str, dict[str, Any]],
    *,
    as_of: dt.datetime,
    timezone_name: str,
    coverage: Iterable[dict[str, Any]] = (),
) -> dict[str, Any]:
    """Aggregate clipped, identity-checked intervals into a daily split."""
    as_of = as_of.astimezone(dt.timezone.utc)
    start, end, full_end, zone = _window(as_of, timezone_name)
    roster = {str(role): dict(spec) for role, spec in (roster or {}).items()}
    coverage_rows = [_coverage_entry(row) for row in coverage or []]
    coverage_by_seat: dict[str, list[dict[str, str]]] = {}
    for row in coverage_rows:
        if row["seat"]:
            coverage_by_seat.setdefault(row["seat"], []).append(row)
    issues: dict[str, list[str]] = {}
    grouped: dict[str, dict[str, list[tuple[dt.datetime, dt.datetime]]]] = {}
    seat_meta: dict[str, dict[str, Any]] = {}
    unclassified: dict[str, list[tuple[dt.datetime, dt.datetime]]] = {}
    seen_identities: set[tuple[Any, ...]] = set()

    def issue(seat: str, reason: str) -> None:
        if reason not in issues.setdefault(seat, []):
            issues[seat].append(_safe_reason(reason))

    for row in intervals or []:
        if not isinstance(row, dict) or row.get("kind") == "outbox":
            continue
        seat = str(row.get("seat") or row.get("role") or "")
        if not seat:
            issue("<unknown>", "interval has no seat identity")
            continue
        spec = roster.get(seat)
        if spec is None and seat == "ocrun":
            spec = {"tier": "workers", "kind": "ocrun"}
        if spec is None:
            spec = {"tier": ROLE_TIERS.get(seat), "kind": ROLE_KINDS.get(seat)}
        tier = spec.get("tier") or ROLE_TIERS.get(seat)
        first = parse_instant(row.get("start"))
        last = parse_instant(row.get("end"))
        if first is None:
            issue(seat, "interval is missing a trustworthy start")
            continue
        if row.get("end") is None or row.get("incomplete"):
            issue(seat, str(row.get("incomplete") or "missing end"))
            continue
        if last is None:
            issue(seat, "interval is missing a trustworthy end")
            continue
        if last < first:
            issue(seat, "interval end precedes its start")
            continue
        expected_session = spec.get("session_id")
        actual_session = row.get("session_id")
        if expected_session and actual_session and actual_session != expected_session:
            issue(seat, "interval belongs to a replacement session")
            continue
        if expected_session and not actual_session:
            issue(seat, "interval session identity is unproven")
            continue
        identity = row.get("identity") or row.get("dedupe_key")
        dedupe = (seat, identity, actual_session, iso(first), iso(last)) if identity else None
        if dedupe and dedupe in seen_identities:
            continue
        if dedupe:
            seen_identities.add(dedupe)
        clipped_start = max(first, start)
        clipped_end = min(last, end)
        if clipped_end <= clipped_start:
            continue
        pair = (clipped_start, clipped_end)
        if tier not in TIER_ORDER:
            unclassified.setdefault(seat, []).append(pair)
            continue
        # Mirrored ocrun rows share an identity, while distinct overlapping runs
        # must still be additive before their public rows are summed.
        group = str(identity or actual_session or seat) if seat == "ocrun" else seat
        grouped.setdefault(seat, {}).setdefault(group, []).append(pair)
        seat_meta[seat] = {"tier": tier, "kind": str(spec.get("kind") or ROLE_KINDS.get(seat) or "unknown")}

    seats: dict[str, dict[str, Any]] = {}
    totals = {tier: 0.0 for tier in TIER_ORDER}
    for seat in sorted(set(roster) | set(seat_meta)):
        spec = roster.get(seat) or {"tier": ROLE_TIERS.get(seat), "kind": ROLE_KINDS.get(seat)}
        tier = spec.get("tier") or ROLE_TIERS.get(seat)
        if tier not in TIER_ORDER:
            continue
        minutes_seconds = 0.0
        for rows in grouped.get(seat, {}).values():
            minutes_seconds += _union_minutes(rows) * 60.0
        minutes = _minute_value(minutes_seconds)
        seats[seat] = {
            "tier": tier,
            "kind": str(spec.get("kind") or ROLE_KINDS.get(seat) or "unknown"),
            "minutes": minutes,
            "intervals": sum(len(rows) for rows in grouped.get(seat, {}).values()),
        }
        totals[tier] += float(minutes)

    unclassified_minutes = 0.0
    for rows in unclassified.values():
        unclassified_minutes += _union_minutes(rows)
    unclassified_minutes = round(unclassified_minutes, 3)
    if unclassified_minutes:
        issue("<unclassified>", "unclassified identity has measured minutes")

    incomplete: list[dict[str, str]] = []
    expected = sorted(roster)
    for seat in expected:
        rows = coverage_by_seat.get(seat, [])
        seat_issues = issues.get(seat, [])
        noncomplete = [row for row in rows if row["state"] != "complete"]
        if rows and not noncomplete and not seat_issues:
            continue
        reasons = [row["reason"] for row in noncomplete]
        if not rows:
            reasons.append("no coverage proof for seat")
        reasons.extend(seat_issues)
        incomplete.append({"seat": seat, "reason": "; ".join(dict.fromkeys(reasons))})
    for seat, reasons in sorted(issues.items()):
        if seat in roster:
            continue
        public_seat = _public_seat_name(seat)
        incomplete.append({"seat": public_seat, "reason": "; ".join(reasons)})
    if not roster and not seats:
        status = "empty"
    else:
        if not roster:
            incomplete.append({"seat": "<roster>", "reason": "flat roster cannot prove interactive seat coverage"})
        status = "incomplete" if incomplete else "complete"
    observed = round(sum(totals.values()), 3)
    observed = int(observed) if observed == int(observed) else observed
    tiers: dict[str, dict[str, Any]] = {}
    for tier in TIER_ORDER:
        minutes = round(totals[tier], 3)
        minutes = int(minutes) if minutes == int(minutes) else minutes
        tiers[tier] = {
            "minutes": minutes,
            "target_percent": TIER_TARGETS[tier],
            "percent_observed": _percent(float(minutes), float(observed)),
            "comparison": "valid" if status == "complete" and observed else "not-comparable",
        }
    return {
        "version": 1,
        "timezone": str(zone),
        "as_of": iso(as_of),
        "window": {"start": iso(start), "end": iso(end), "date": str(as_of.astimezone(zone).date()), "day_end_clipped": end < full_end},
        "seats": seats,
        "tiers": tiers,
        "observed_minutes": observed,
        "unclassified_minutes": int(unclassified_minutes) if unclassified_minutes == int(unclassified_minutes) else unclassified_minutes,
        "coverage": {
            "status": status,
            "complete": status == "complete",
            "expected_seats": len(expected),
            "reliable_seats": len(expected) - sum(1 for row in incomplete if row["seat"] in roster),
            "incomplete": incomplete,
            "zero_reliable": status == "complete" and observed == 0,
        },
        "source_semantics": dict(SOURCE_SEMANTICS),
    }


_SESSION_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,199}")


def _valid_session_id(value: Any) -> bool:
    return isinstance(value, str) and _SESSION_ID.fullmatch(value) is not None


def _safe_evidence_file(root: Path, path: Path) -> bool:
    """A regular file inside root, with no symlink component below root."""
    try:
        root = Path(root)
        path = Path(path)
        if root.is_symlink() or path.is_symlink() or not path.is_file():
            return False
        root_absolute = Path(os.path.abspath(root))
        path_absolute = Path(os.path.abspath(path))
        probe = root_absolute
        while True:
            if probe.is_symlink():
                return False
            if probe.parent == probe:
                break
            probe = probe.parent
        root_resolved = root.resolve()
        resolved = path.resolve()
        resolved.relative_to(root_resolved)
        relative = path_absolute.relative_to(root_absolute)
        current = root_absolute
        for part in relative.parts[:-1]:
            current = current / part
            if current.is_symlink():
                return False
        return True
    except (OSError, ValueError):
        return False


_CODEX_ROLLOUT_NAME = re.compile(
    r"^rollout-\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2}-(.+)\.jsonl$")


def _codex_rollout_session(path: Path) -> str | None:
    match = _CODEX_ROLLOUT_NAME.fullmatch(Path(path).name)
    return match.group(1) if match else None


def _matching_evidence_files(root: Path, pattern: str) -> list[Path]:
    root = Path(root)
    if not root.is_dir():
        return []
    try:
        return sorted(path for path in root.glob(pattern) if _safe_evidence_file(root, path))
    except (OSError, ValueError):
        return []


def _epoch_ms(value: Any) -> dt.datetime | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        return dt.datetime.fromtimestamp(float(value) / 1000.0, dt.timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


def opencode_intervals(db_path: Path, session_id: str) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Durable OpenCode turns: user created -> assistant time.completed."""
    rows: list[dict[str, Any]] = []
    issues: list[dict[str, str]] = []
    if not _valid_session_id(session_id):
        return [], [{"seat": "opencode", "reason": "malformed or unproven opencode session identity"}]
    if Path(db_path).is_symlink():
        return [], [{"seat": "opencode", "reason": "opencode source is an untrusted link"}]
    try:
        conn = sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=ro", uri=True)
    except (OSError, sqlite3.Error) as exc:
        return [], [{"seat": "opencode", "reason": f"opencode source unreadable: {type(exc).__name__}"}]
    try:
        try:
            bound_rows = conn.execute("SELECT id FROM session WHERE id=?", (session_id,)).fetchall()
            records = conn.execute(
                "SELECT id, time_created, data FROM message WHERE session_id=? ORDER BY time_created, id",
                (session_id,),
            ).fetchall()
        except sqlite3.Error as exc:
            return [], [{"seat": "opencode", "reason": f"opencode source unreadable: {type(exc).__name__}"}]
        if len(bound_rows) != 1:
            reason = "ambiguous duplicate opencode session evidence" if bound_rows else "missing bound opencode session evidence"
            return [], [{"seat": "opencode", "reason": reason}]
        current_start = None
        for _id, created_raw, raw in records:
            try:
                data = json.loads(raw)
            except (TypeError, ValueError):
                issues.append({"seat": "opencode", "reason": "malformed opencode message row"})
                continue
            times = data.get("time") if isinstance(data.get("time"), dict) else {}
            created = _epoch_ms(times.get("created")) or _epoch_ms(created_raw)
            if created is None:
                issues.append({"seat": "opencode", "reason": "opencode message has no aware created timestamp"})
                continue
            if data.get("role") == "user":
                if current_start is None:
                    current_start = created
                continue
            if data.get("role") != "assistant":
                continue
            completed = _epoch_ms(times.get("completed"))
            if completed is not None and current_start is None:
                issue_text = "opencode completion has no durable start"
                if not any(row["reason"] == issue_text for row in issues):
                    issues.append({"seat": "opencode", "reason": issue_text})
                continue
            if current_start is not None and completed is not None:
                rows.append({
                    "seat": "opencode", "source": "opencode", "session_id": session_id,
                    "identity": f"{session_id}:{_id}",
                    "start": iso(current_start), "end": iso(completed),
                })
                current_start = None
        if current_start is not None:
            issues.append({"seat": "opencode", "reason": "opencode turn has no durable completed timestamp"})
    finally:
        conn.close()
    return rows, issues


def _file_readable(path: Path) -> bool:
    try:
        with Path(path).open("rb") as handle:
            handle.read(1)
        return True
    except OSError:
        return False


def _jsonl(path: Path):
    try:
        with Path(path).open(encoding="utf-8", errors="replace") as handle:
            for sequence, line in enumerate(handle):
                try:
                    row = json.loads(line)
                except ValueError:
                    yield sequence, {"_malformed": True}
                    continue
                if isinstance(row, dict):
                    yield sequence, row
                else:
                    yield sequence, {"_malformed": True}
    except OSError:
        return


def _text(value: Any) -> str:
    return "".join(reconcile._strings(value))


def codex_file_session(path: Path) -> str | None:
    found: str | None = None
    for _sequence, event in _jsonl(path):
        if event.get("type") != "session_meta":
            continue
        payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
        session = payload.get("id")
        session = str(session) if session else None
        if found is None:
            found = session
        elif session != found:
            return None
    return found


class TurnPairer:
    """Pair durable user starts with final agent ends in one transcript."""

    def __init__(self, seat: str, source: str, session_id: str,
                 rows: list[dict[str, Any]], issues: list[dict[str, str]],
                 missing_end: str, missing_start: str) -> None:
        self.seat = seat
        self.source = source
        self.session_id = session_id
        self.rows = rows
        self.issues = issues
        self.missing_end = missing_end
        self.missing_start = missing_start
        self.start_at = None
        self.end_at = None
        self.end_sequence = 0
        self.trailing_activity_sequence = -1
        self.turn = 0

    def _issue_once(self, reason: str) -> None:
        if not any(row["reason"] == reason for row in self.issues):
            self.issues.append({"seat": self.seat, "reason": reason})

    def user(self, stamp: dt.datetime) -> None:
        if self.start_at is not None and self.end_at is not None:
            self.finish()
            self.start_at = stamp
        elif self.start_at is None:
            self.start_at = stamp

    def end(self, stamp: dt.datetime, sequence: int) -> None:
        if self.start_at is None:
            self._issue_once(self.missing_start)
            return
        self.end_at = stamp
        self.end_sequence = sequence

    def activity(self, sequence: int) -> None:
        if self.start_at is not None:
            self.trailing_activity_sequence = max(self.trailing_activity_sequence, sequence)

    def finish(self) -> None:
        if self.start_at is None:
            return
        if self.end_at is None or self.trailing_activity_sequence > self.end_sequence:
            self._issue_once(self.missing_end)
        else:
            self.turn += 1
            self.rows.append({
                "seat": self.seat, "source": self.source, "session_id": self.session_id,
                "identity": f"{self.session_id}:{self.turn}:{self.end_sequence}",
                "start": iso(self.start_at), "end": iso(self.end_at),
            })
        self.start_at = None
        self.end_at = None
        self.end_sequence = 0
        self.trailing_activity_sequence = -1


def codex_intervals(path: Path, session_id: str) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    rows: list[dict[str, Any]] = []
    issues: list[dict[str, str]] = []
    if not _file_readable(path):
        return [], [{"seat": "codex", "reason": "codex transcript unreadable"}]
    bound = False
    contradictory = False
    events: list[tuple[int, dt.datetime, str, str]] = []
    for sequence, event in _jsonl(path):
        if event.get("_malformed"):
            issues.append({"seat": "codex", "reason": "malformed codex transcript row"})
            continue
        stamp = parse_instant(event.get("timestamp"))
        payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
        if event.get("type") == "session_meta":
            meta_session = str(payload.get("id") or "")
            if meta_session != session_id:
                contradictory = True
            bound = True
            continue
        if stamp is None:
            continue
        text = ""
        kind = ""
        if event.get("type") == "event_msg" and payload.get("type") == "user_message":
            kind, text = "user", str(payload.get("message") or "")
        elif event.get("type") == "response_item" and payload.get("type") == "message":
            if payload.get("role") == "user":
                kind, text = "user", _text(payload.get("content"))
            elif payload.get("role") == "assistant":
                kind = "assistant"
        elif event.get("type") == "response_item":
            kind = "activity"
        if kind:
            events.append((sequence, stamp, kind, " ".join(text.split())))
    if contradictory:
        return [], [{"seat": "codex", "reason": "contradictory codex session metadata"}]
    if not bound:
        return [], [{"seat": "codex", "reason": "codex transcript lacks session metadata"}]
    deduped: list[tuple[int, dt.datetime, str, str]] = []
    for event in events:
        sequence, stamp, kind, text = event
        if kind == "user" and deduped:
            pseq, pstamptime, pkind, ptext = deduped[-1]
            if (pkind == "user" and text == ptext and sequence - pseq <= 2
                    and abs((stamp - pstamptime).total_seconds()) <= 1):
                continue
        deduped.append(event)
    pairer = TurnPairer(
        "codex", "codex", session_id, rows, issues,
        "codex turn has no assistant end event",
        "codex assistant end has no durable start")
    for sequence, stamp, kind, _text_value in deduped:
        if kind == "user":
            pairer.user(stamp)
        elif kind == "assistant":
            pairer.end(stamp, sequence)
        elif kind == "activity":
            pairer.activity(sequence)
    pairer.finish()
    return rows, issues


def claude_intervals(path: Path, session_id: str) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    if Path(path).stem != session_id:
        return [], []
    rows: list[dict[str, Any]] = []
    issues: list[dict[str, str]] = []
    if not _file_readable(path):
        return [], [{"seat": "lead", "reason": "claude transcript unreadable"}]
    pairer = TurnPairer(
        "lead", "claude", session_id, rows, issues,
        "claude turn has no final assistant end event",
        "claude assistant end has no durable start")
    for sequence, event in _jsonl(path):
        if event.get("_malformed"):
            issues.append({"seat": "lead", "reason": "malformed claude transcript row"})
            continue
        stamp = parse_instant(event.get("timestamp"))
        if stamp is None:
            continue
        content = (event.get("message") or {}).get("content")
        if event.get("type") == "user":
            text = ""
            if isinstance(content, str):
                text = content
            elif isinstance(content, list):
                if any(isinstance(block, dict) and block.get("type") == "tool_result" for block in content):
                    pairer.activity(sequence)
                text = "".join(block.get("text") or "" for block in content
                               if isinstance(block, dict) and block.get("type") == "text")
            if text:
                pairer.user(stamp)
        elif event.get("type") == "assistant":
            blocks = content if isinstance(content, list) else []
            if any(isinstance(block, dict) and block.get("type") == "tool_use" for block in blocks):
                pairer.activity(sequence)
            else:
                pairer.end(stamp, sequence)
    pairer.finish()
    return rows, issues


def _json_object_without_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate object key")
        result[key] = value
    return result


def devin_intervals(path: Path, session_id: str) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"), object_pairs_hook=_json_object_without_duplicates)
    except (OSError, ValueError):
        return [], [{"seat": "devin", "reason": "devin transcript unreadable"}]
    if not isinstance(data, dict) or str(data.get("session_id") or "") != session_id:
        return [], [{"seat": "devin", "reason": "devin transcript session binding missing or contradictory"}]
    rows: list[dict[str, Any]] = []
    issues: list[dict[str, str]] = []
    pairer = TurnPairer(
        "devin", "devin", session_id, rows, issues,
        "devin turn has no final agent end step",
        "devin agent end has no durable start")
    steps = data.get("steps") if isinstance(data.get("steps"), list) else []
    for sequence, step in enumerate(steps):
        if not isinstance(step, dict):
            continue
        stamp = parse_instant(step.get("timestamp"))
        if stamp is None:
            continue
        if step.get("source") == "user":
            pairer.user(stamp)
        elif step.get("source") == "agent" and step.get("tool_calls"):
            pairer.activity(sequence)
        elif step.get("source") == "agent":
            pairer.end(stamp, sequence)
    pairer.finish()
    return rows, issues


_TEAM_LABEL = re.compile(r"[a-z0-9][a-z0-9-]*\Z")
_PROVIDER_ALIASES = {
    "claude-code": "claude",
    "claude": "claude",
    "codex": "codex",
    "opencode": "opencode",
    "devin": "devin",
}


def valid_team_label(value: Any) -> bool:
    return isinstance(value, str) and _TEAM_LABEL.fullmatch(value) is not None


def _actual_provider(worker: dict[str, Any]) -> str:
    raw = str(worker.get("kind") or worker.get("agent") or "")
    return _PROVIDER_ALIASES.get(raw, "")


def _provider_matches(role: str, worker: dict[str, Any], kinds: dict[str, str] | None = None) -> bool:
    expected = (kinds or _role_kinds()).get(role, "")
    actual = _actual_provider(worker)
    if expected == "devin-cloud":
        return actual == "devin"
    return bool(expected and actual == expected)


def valid_logical_identity(value: Any) -> bool:
    """A logical host identity whose raw name, labels and provider corroborate."""
    if not isinstance(value, dict):
        return False
    team = value.get("team")
    role = value.get("role")
    name = value.get("name")
    address = value.get("address")
    kinds = _role_kinds()
    if not valid_team_label(team) or not isinstance(role, str) or role not in _role_tiers():
        return False
    if not isinstance(name, str) or name != f"{team}-{role}":
        return False
    if not isinstance(address, str) or not address:
        return False
    return _provider_matches(role, value, kinds)


def valid_member_identity(value: Any) -> bool:
    """A complete fresh terminal identity including process-generation proof."""
    if not valid_logical_identity(value):
        return False
    pid = value.get("pid")
    created_ms = value.get("created_ms")
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    if (not isinstance(created_ms, (int, float)) or isinstance(created_ms, bool)
            or not math.isfinite(created_ms) or created_ms <= 0):
        return False
    return True


def roster_from_workers(
    workers: Iterable[dict[str, Any]],
    flying: dict[str, Any] | None = None,
    *,
    team: str | None = None,
) -> dict[str, dict[str, Any]]:
    # The v1 seats exist even when currently offline. A missing live row cannot
    # prove that the seat did no work earlier in the reporting day.
    tiers = _role_tiers()
    kinds = _role_kinds()
    static_roles = ("lead", "astra", "astra-deep", "sol1", "sol2", "cloud1", "cloud2")
    policy_roles = tuple(role for role in kinds if role not in ROLE_KINDS)
    roster: dict[str, dict[str, Any]] = {
        role: {"tier": tiers[role], "kind": kinds[role], "session_id": None}
        for role in (*static_roles, *policy_roles)
    }
    opencode_known_unclaimed = flying is not None and not flying.get("holder") and not flying.get("unknown")
    if not opencode_known_unclaimed:
        roster["opencode"] = {"tier": "workers", "kind": "opencode", "session_id": None}
    trusted_team = str(team or "")
    if not valid_team_label(trusted_team):
        return roster

    eligible: dict[str, list[dict[str, Any]]] = {}
    session_users: dict[str, list[str]] = {}
    for worker in workers or []:
        if not isinstance(worker, dict) or str(worker.get("team") or "") != trusted_team:
            continue
        role = str(worker.get("role") or "")
        name = str(worker.get("name") or "")
        if not role and name.endswith("-astra-deep"):
            role = "astra-deep"
        if role not in tiers or role == "ocrun":
            continue
        if role == "opencode" and opencode_known_unclaimed:
            continue
        if name != f"{trusted_team}-{role}":
            continue
        if not _provider_matches(role, worker, kinds):
            continue
        session = worker.get("session_id")
        if session is not None and not _valid_session_id(session):
            continue
        row = {
            "tier": tiers[role],
            "kind": kinds[role],
            "session_id": session if isinstance(session, str) else None,
            "name": name,
            "cwd": str(worker.get("cwd") or ""),
            "address": str(worker.get("address") or ""),
        }
        eligible.setdefault(role, []).append(row)
        if row["session_id"]:
            session_users.setdefault(row["session_id"], []).append(role)

    duplicate_sessions = {session for session, roles in session_users.items() if len(set(roles)) > 1 or len(roles) > 1}
    for role, rows in eligible.items():
        if len(rows) != 1:
            continue
        row = rows[0]
        if row["session_id"] in duplicate_sessions:
            row["session_id"] = None
        if role in roster:
            roster[role] = row
    return roster



def hc_provider(raw: dict[str, Any]) -> str:
    status = raw.get("status") if isinstance(raw.get("status"), dict) else {}
    app = str(status.get("app") or raw.get("agent") or "")
    if app in _PROVIDER_ALIASES:
        return app
    foreground = raw.get("foreground")
    if isinstance(foreground, dict):
        name = foreground.get("name")
        if not isinstance(name, str) or not name:
            argv = foreground.get("argv")
            name = argv[0] if isinstance(argv, list) and argv and isinstance(argv[0], str) else ""
        base = re.split(r"[\\/]", str(name))[-1].strip().lower()
        if base in _PROVIDER_ALIASES:
            return base
        if base.endswith(".exe") and base[:-4] in _PROVIDER_ALIASES:
            return base[:-4]
    return app


def terminal_identity_view(raw: dict[str, Any]) -> dict[str, Any]:
    labels = raw.get("labels") if isinstance(raw.get("labels"), dict) else {}
    return {
        "name": raw.get("name"),
        "team": labels.get("team"),
        "role": labels.get("role"),
        "kind": hc_provider(raw),
        "address": raw.get("address"),
        "pid": raw.get("pid"),
        "created_ms": raw.get("created_ms"),
    }


def _terminal_identity_scalar(raw: dict[str, Any], key: str) -> Any:
    if key in {"team", "role"}:
        labels = raw.get("labels") if isinstance(raw.get("labels"), dict) else {}
        return labels.get(key)
    if key == "provider":
        return hc_provider(raw)
    return raw.get(key)


def terminal_identity_consistent(row: dict[str, Any], detail: dict[str, Any]) -> bool:
    for key in ("name", "address", "pid", "created_ms", "team", "role", "provider"):
        listed = _terminal_identity_scalar(row, key)
        fresh = _terminal_identity_scalar(detail, key)
        if listed not in (None, "") and fresh not in (None, "") and listed != fresh:
            return False
    return True


def terminal_detail_authorizes_binding(row: dict[str, Any], detail: Any, trusted_team: str) -> bool:
    """Fresh terminal detail may authorize a binding read only after exact corroboration."""
    if not isinstance(detail, dict):
        return False
    detail_labels = detail.get("labels") if isinstance(detail.get("labels"), dict) else {}
    row_labels = row.get("labels") if isinstance(row.get("labels"), dict) else {}
    if detail_labels.get("service") or row_labels.get("service"):
        return False
    view = terminal_identity_view(detail)
    if view.get("team") != trusted_team:
        return False
    if not valid_member_identity(view):
        return False
    if str(detail.get("address") or "") != str(row.get("address") or ""):
        return False
    return terminal_identity_consistent(row, detail)


def _routing_logs(roots: Iterable[Path]) -> list[Path]:
    found = []
    for root in roots or []:
        root = Path(root)
        base = root if root.name != ".hx" else root.parent
        candidates = [root / ".hx" / "routing.jsonl"] if root.name != ".hx" else [root / "routing.jsonl"]
        found.extend(path for path in candidates if _safe_evidence_file(base, path))
    return found


def ocrun_intervals(roots: Iterable[Path], allowed_cwds: Iterable[Path] | None = None) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    rows: list[dict[str, Any]] = []
    issues: list[dict[str, str]] = []
    logs = _routing_logs(roots)
    if not logs:
        return [], [{"seat": "ocrun", "reason": "no readable routing log for ocrun evidence"}]
    readable = False
    seen: set[str] = set()
    allowed = []
    if allowed_cwds is not None:
        for value in allowed_cwds:
            try:
                allowed.append(Path(value).resolve())
            except (OSError, ValueError):
                continue
    for path in logs:
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
            readable = True
        except OSError:
            issues.append({"seat": "ocrun", "reason": "routing log unreadable"})
            continue
        for line in lines:
            try:
                row = json.loads(line)
            except ValueError:
                issues.append({"seat": "ocrun", "reason": "malformed routing log row"})
                continue
            if not isinstance(row, dict) or row.get("kind") != "outcome":
                continue
            end = parse_instant(row.get("ts"))
            latency = row.get("latency_s")
            if end is None or isinstance(latency, bool) or not isinstance(latency, (int, float)) or latency < 0:
                issues.append({"seat": "ocrun", "reason": "ocrun outcome lacks a durable end or measured duration"})
                continue
            if allowed_cwds is not None:
                try:
                    row_cwd = Path(str(row.get("cwd") or "")).resolve()
                except (OSError, ValueError):
                    row_cwd = Path("__untrusted__")
                if not any(row_cwd == root or row_cwd.is_relative_to(root) for root in allowed):
                    reason = "ocrun outcome has no verified same-team project attribution"
                    if not any(row["reason"] == reason for row in issues):
                        issues.append({"seat": "ocrun", "reason": reason})
                    continue
            identity = str(row.get("decision_id") or row.get("session_id") or
                           f"{row.get('worker')}:{row.get('ts')}:{latency}")
            if identity in seen:
                continue
            seen.add(identity)
            start = end - dt.timedelta(seconds=float(latency))
            rows.append({
                "seat": "ocrun", "source": "ocrun", "identity": identity,
                "session_id": row.get("session_id"),
                "start": iso(start), "end": iso(end),
            })
    if not readable:
        issues.append({"seat": "ocrun", "reason": "routing log unreadable"})
    return rows, issues


def _resolved_existing_path(value: Any) -> Path | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return Path(value).resolve()
    except (OSError, ValueError):
        return None


def _trusted_cwds(roster: dict[str, dict[str, Any]]) -> list[Path]:
    found: list[Path] = []
    seen: set[str] = set()
    for spec in (roster or {}).values():
        if not isinstance(spec, dict):
            continue
        path = _resolved_existing_path(spec.get("cwd"))
        if path is None:
            continue
        key = os.path.normcase(str(path))
        if key not in seen:
            seen.add(key)
            found.append(path)
    return found


def _routing_base(root: Path) -> Path:
    root = Path(root)
    return root.parent if root.name == ".hx" else root


def _trusted_routing_roots(roots: Iterable[Path], roster: dict[str, dict[str, Any]]) -> list[Path]:
    trusted_cwds = _trusted_cwds(roster)
    if not trusted_cwds:
        return []
    trusted: list[Path] = []
    seen: set[str] = set()
    for root in roots or []:
        base = _resolved_existing_path(str(_routing_base(Path(root))))
        if base is None:
            continue
        if not any(cwd == base or cwd.is_relative_to(base) for cwd in trusted_cwds):
            continue
        key = os.path.normcase(str(base))
        if key not in seen:
            seen.add(key)
            trusted.append(Path(root))
    return trusted


def default_evidence_roots(roster: dict[str, dict[str, Any]] | None = None) -> list[Path]:
    """Trusted project roots derived from verified same-team seats, never a sweep."""
    return _trusted_cwds(roster or {})


def _trusted_hc_members(adapter: Any, team: str, host_module: Any) -> list[dict[str, Any]] | None:
    """Selectively read HC members without binding foreign terminals.

    Returns None when the injected adapter does not expose HC's raw read seams;
    fake adapters may instead supply already host-validated members.
    """
    run = getattr(adapter, "_run", None)
    detail_reader = getattr(adapter, "_detail", None)
    if not callable(run) or not callable(detail_reader):
        return None
    completed = run("ls", "--json")
    try:
        listing = json.loads(completed.stdout)
    except (TypeError, ValueError, AttributeError) as exc:
        raise ValueError("hc returned no valid terminal list") from exc
    terminals = listing.get("terminals") if isinstance(listing, dict) else None
    if getattr(completed, "returncode", 1) != 0 or not isinstance(terminals, list):
        raise ValueError("hc returned no valid terminal list")
    rows = [
        row for row in terminals
        if isinstance(row, dict) and isinstance(row.get("address"), str) and row.get("address")
    ]
    address_counts: dict[str, int] = {}
    for row in rows:
        address = str(row.get("address") or "")
        address_counts[address] = address_counts.get(address, 0) + 1
    candidates: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for row in rows:
        address = row["address"]
        if address_counts.get(address) != 1:
            continue
        detail = detail_reader(address)
        if terminal_detail_authorizes_binding(row, detail, team):
            candidates.append((row, detail))

    roles = [str((detail.get("labels") or {}).get("role") or "") for _row, detail in candidates]
    parents: dict[int, int] | None = None
    msys = None
    members: list[dict[str, Any]] = []
    for _row, detail in candidates:
        labels = detail.get("labels") if isinstance(detail.get("labels"), dict) else {}
        role = str(labels.get("role") or "")
        if roles.count(role) != 1:
            continue
        try:
            if parents is None:
                parents = host_module._process_parents()
                msys = host_module._MsysParents()
            session_id, session_reason = host_module._hc_binding(detail, parents, msys)
        except (OSError, ValueError, AttributeError, subprocess.SubprocessError):
            session_id, session_reason = None, "no verified binding"
        status = detail.get("status") if isinstance(detail.get("status"), dict) else {}
        provider = hc_provider(detail)
        members.append({
            "name": str(detail.get("name") or ""),
            "team": str(labels.get("team") or ""),
            "role": role,
            "kind": _PROVIDER_ALIASES.get(provider, provider),
            "status": str(status.get("state") or "unknown"),
            "cwd": str(detail.get("cwd") or ""),
            "address": str(detail.get("address") or ""),
            "session_id": session_id,
            "session_reason": session_reason,
            "focused": None,
            "turn": detail.get("turn") if isinstance(detail.get("turn"), int) and not isinstance(detail.get("turn"), bool) else None,
            "created_ms": detail.get("created_ms"),
            "pid": detail.get("pid"),
        })
    return members


def _validated_hc_own(adapter: Any, host_module: Any) -> dict[str, Any] | None:
    """Validate one fresh raw HC owner detail without binding-capable normalization."""
    terminal_id = getattr(adapter, "terminal_id", None)
    address_pattern = getattr(host_module, "HC_ADDRESS", None)
    if (not isinstance(terminal_id, str) or not terminal_id
            or address_pattern is None or address_pattern.fullmatch(terminal_id) is None):
        return None
    try:
        detail = adapter._detail(terminal_id)
    except (OSError, TypeError, ValueError, AttributeError, subprocess.SubprocessError):
        return None
    if not isinstance(detail, dict) or detail.get("state") == "finished":
        return None
    labels = detail.get("labels") if isinstance(detail.get("labels"), dict) else {}
    if labels.get("service"):
        return None
    if str(detail.get("address") or "") != terminal_id:
        return None
    view = terminal_identity_view(detail)
    if not valid_member_identity(view):
        return None
    pid = view.get("pid")
    try:
        parents = host_module._process_parents()
        msys = host_module._MsysParents()
        if not host_module._is_descendant_with_msys(os.getpid(), pid, parents, msys):
            return None
    except (OSError, TypeError, ValueError, AttributeError, subprocess.SubprocessError):
        return None
    status = detail.get("status") if isinstance(detail.get("status"), dict) else {}
    provider = hc_provider(detail)
    return {
        "name": str(detail.get("name") or ""),
        "team": str(view.get("team") or ""),
        "role": str(view.get("role") or ""),
        "kind": _PROVIDER_ALIASES.get(provider, provider),
        "status": str(status.get("state") or "unknown"),
        "cwd": str(detail.get("cwd") or ""),
        "address": terminal_id,
        "session_id": None,
        "session_reason": "owner identity verified before binding",
        "focused": None,
        "turn": detail.get("turn") if isinstance(detail.get("turn"), int) and not isinstance(detail.get("turn"), bool) else None,
        "created_ms": detail.get("created_ms"),
        "pid": detail.get("pid"),
    }


def _validated_own(adapter: Any, host_module: Any) -> dict[str, Any] | None:
    """One read-only owner validation shared by both busy-minute entry points."""
    if adapter is None:
        return None
    hc_type = getattr(host_module, "HcHost", None)
    if hc_type is not None and isinstance(adapter, hc_type):
        return _validated_hc_own(adapter, host_module)
    try:
        own = adapter.own()
    except (OSError, TypeError, RuntimeError, ValueError, AttributeError, subprocess.SubprocessError):
        return None
    return own if valid_logical_identity(own) else None


def verified_own_team() -> str | None:
    """The positively verified team of this process's own seat, if any."""
    try:
        from hx import host
        own = _validated_own(host.detect(), host)
    except Exception:
        return None
    if own is None:
        return None
    return str(own.get("team") or "")


class TrustedRoster(dict):
    """Roster plus whether its live owner chain authorizes evidence reads."""

    def __init__(self, rows: dict[str, dict[str, Any]], *, evidence_trusted: bool):
        super().__init__(rows)
        self.evidence_trusted = evidence_trusted


def _untrusted_roster() -> TrustedRoster:
    return TrustedRoster(roster_from_workers([]), evidence_trusted=False)


def load_roster() -> dict[str, dict[str, Any]]:
    """Read the current roster only after positively verifying our own team."""
    try:
        from hx import fly, host
        adapter = host.detect()
        if adapter is None:
            return _untrusted_roster()
        own = _validated_own(adapter, host)
        if own is None:
            return _untrusted_roster()
        team = str(own.get("team") or "")
        members = _trusted_hc_members(adapter, team, host)
        if members is None:
            members = adapter.all_members() or []
    except (OSError, RuntimeError, ValueError, AttributeError):
        return _untrusted_roster()
    local_opencode = [
        member for member in members
        if isinstance(member, dict) and member.get("team") == team and member.get("role") == "opencode"
    ]
    opencode = local_opencode[0] if len(local_opencode) == 1 else {}
    try:
        flying = fly.status(team, opencode)
    except (OSError, ValueError, ledger.LockTimeout):
        flying = {"unknown": True}
    return TrustedRoster(roster_from_workers(members, flying, team=team), evidence_trusted=True)


def load_evidence(
    *,
    roster: dict[str, dict[str, Any]],
    as_of: dt.datetime,
    roots: Iterable[Path] | None = None,
    timezone_name: str = "UTC",
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Read trusted real evidence paths. Missing evidence is unknown, never zero."""
    window_start, window_end, _full_end, _zone = _window(as_of.astimezone(dt.timezone.utc), timezone_name)
    intervals: list[dict[str, Any]] = []
    coverage: list[dict[str, str]] = []
    evidence_roots = reconcile.default_roots()
    for seat, spec in sorted((roster or {}).items()):
        kind = str(spec.get("kind") or ROLE_KINDS.get(seat) or "")
        session = str(spec.get("session_id") or "")
        if seat == "ocrun":
            continue
        if not session:
            coverage.append({"seat": seat, "state": "unknown", "reason": "missing session identity"})
            continue
        if kind == "devin-cloud":
            coverage.append({"seat": seat, "state": "unknown", "reason": SOURCE_SEMANTICS["devin-cloud"]})
            continue
        if not _valid_session_id(session):
            coverage.append({"seat": seat, "state": "incomplete", "reason": "malformed or unproven session identity"})
            continue
        try:
            if kind == "opencode":
                found, issues = opencode_intervals(evidence_roots["opencode"], session)
            elif kind == "codex":
                matches = [
                    path for path in _matching_evidence_files(evidence_roots["codex"], f"**/rollout-*{session}.jsonl")
                    if _codex_rollout_session(path) == session
                ]
                found, issues = [], []
                if not matches:
                    issues = [{"seat": seat, "reason": "missing bound codex session evidence"}]
                elif len(matches) > 1:
                    issues = [{"seat": seat, "reason": "ambiguous duplicate codex session evidence"}]
                else:
                    found, issues = codex_intervals(matches[0], session)
            elif kind == "claude":
                matches = _matching_evidence_files(evidence_roots["claude"], f"*/{session}.jsonl")
                found, issues = [], []
                if not matches:
                    issues = [{"seat": seat, "reason": "claude session source missing"}]
                elif len(matches) > 1:
                    issues = [{"seat": seat, "reason": "ambiguous duplicate claude session evidence"}]
                else:
                    found, issues = claude_intervals(matches[0], session)
            elif kind == "devin":
                matches = _matching_evidence_files(
                    evidence_roots["devin"] / "transcripts", f"{session}.json")
                found, issues = [], []
                if not matches:
                    issues = [{"seat": seat, "reason": "missing bound devin session evidence"}]
                elif len(matches) > 1:
                    issues = [{"seat": seat, "reason": "ambiguous duplicate devin session evidence"}]
                else:
                    found, issues = devin_intervals(matches[0], session)
            else:
                found, issues = [], [{"seat": seat, "reason": f"no reader for provider kind {kind or 'unknown'}"}]
        except (OSError, ValueError, sqlite3.Error) as exc:
            found, issues = [], [{"seat": seat, "reason": f"source unreadable: {type(exc).__name__}"}]
        for row in found:
            row["seat"] = seat
        intervals.extend(found)
        if issues:
            coverage.extend({"seat": seat, "state": "incomplete", "reason": row["reason"]} for row in issues)
        else:
            coverage.append({"seat": seat, "state": "partial", "reason": f"{kind} active-session evidence readable; earlier replacement coverage unknown"})

    root_list = list(roots) if roots is not None else _trusted_cwds(roster or {})
    trusted_roots = _trusted_routing_roots(root_list, roster or {})
    if trusted_roots:
        run_rows, run_issues = ocrun_intervals(trusted_roots, _trusted_cwds(roster or {}))
        intervals.extend(run_rows)
        if run_issues:
            coverage.extend({"seat": "ocrun", "state": "incomplete", "reason": row["reason"]} for row in run_issues)
        elif (roster or {}).get("ocrun") or run_rows:
            coverage.append({"seat": "ocrun", "state": "partial", "reason": "ocrun outcome evidence readable; unattributable project coverage unknown"})
    elif (roster or {}).get("ocrun"):
        coverage.append({"seat": "ocrun", "state": "unknown", "reason": "no verified same-team routing root"})
    bounded = []
    for row in intervals:
        first = parse_instant(row.get("start"))
        last = parse_instant(row.get("end"))
        if first is not None and last is not None and first < window_end and last > window_start:
            bounded.append(row)
    return bounded, coverage


def render_line(result: dict[str, Any]) -> str:
    day = result["window"].get("date") or result["window"]["start"][:10]
    tiers = result["tiers"]
    prefix = f"hx split {day} {result['timezone']}:"
    if result["coverage"]["status"] != "complete":
        return (f"{prefix} incomplete coverage; observed-only minutes — "
                f"leads {tiers['leads']['minutes']}m, pod leads {tiers['pod_leads']['minutes']}m, "
                f"workers {tiers['workers']['minutes']}m; targets 20/20/60; "
                f"observed {result['observed_minutes']} seat-minutes; shares not comparable")
    if result["observed_minutes"] == 0:
        return f"{prefix} reliable zero observed minutes; targets 20/20/60; observed 0 seat-minutes"
    return (f"{prefix} leads {tiers['leads']['minutes']}m {tiers['leads']['percent_observed']}%/20%, "
            f"pod leads {tiers['pod_leads']['minutes']}m {tiers['pod_leads']['percent_observed']}%/20%, "
            f"workers {tiers['workers']['minutes']}m {tiers['workers']['percent_observed']}%/60%; "
            f"observed {result['observed_minutes']} seat-minutes")


def command(
    *,
    as_json: bool = False,
    as_of: dt.datetime | None = None,
    timezone_name: str = "UTC",
    roots: Iterable[Path] | None = None,
    roster: dict[str, dict[str, Any]] | None = None,
) -> int:
    current = (as_of or dt.datetime.now(dt.timezone.utc)).astimezone(dt.timezone.utc)
    seat_roster = roster if roster is not None else load_roster()
    if getattr(seat_roster, "evidence_trusted", True):
        intervals, coverage = load_evidence(
            roster=seat_roster, as_of=current, roots=roots or default_evidence_roots(seat_roster), timezone_name=timezone_name)
    else:
        intervals = []
        coverage = [
            {"seat": seat, "state": "unknown", "reason": "no verified owner team; evidence reads disabled"}
            for seat in seat_roster
        ]
    result = aggregate(intervals, seat_roster, as_of=current, timezone_name=timezone_name, coverage=coverage)
    print(json.dumps(result, indent=2) if as_json else render_line(result))
    return 0
