"""Read-only daily busy-seat-minute aggregation.

The aggregator consumes only durable interval evidence. It never treats a
queued message, current status, assignment time or file timestamp as work.
Provider readers expose only timestamps and identities; message text stays in
the transcript.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import sqlite3
from pathlib import Path
from typing import Any, Iterable
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from hx import ledger, paths, reconcile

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


def _window(as_of: dt.datetime, timezone_name: str) -> tuple[dt.datetime, dt.datetime, dt.datetime, ZoneInfo]:
    try:
        zone = ZoneInfo(timezone_name)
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


def _coverage_entry(row: dict[str, Any]) -> dict[str, str]:
    return {
        "seat": str(row.get("seat") or ""),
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
        public_seat = seat if seat in ROLE_TIERS or seat.startswith("<") else "<unclassified>"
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
    try:
        conn = sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=ro", uri=True)
    except (OSError, sqlite3.Error) as exc:
        return [], [{"seat": "opencode", "reason": f"opencode source unreadable: {type(exc).__name__}"}]
    try:
        try:
            records = conn.execute(
                "SELECT id, time_created, data FROM message WHERE session_id=? ORDER BY time_created, id",
                (session_id,),
            ).fetchall()
        except sqlite3.Error as exc:
            return [], [{"seat": "opencode", "reason": f"opencode source unreadable: {type(exc).__name__}"}]
        if not records:
            try:
                bound = conn.execute("SELECT id FROM session WHERE id=?", (session_id,)).fetchone() is not None
            except sqlite3.Error:
                bound = False
            if not bound:
                return [], [{"seat": "opencode", "reason": "missing bound opencode session evidence"}]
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
    for _sequence, event in _jsonl(path):
        if event.get("type") != "session_meta":
            continue
        payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
        session = payload.get("id")
        return str(session) if session else None
    return None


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
    events: list[tuple[int, dt.datetime, str, str]] = []
    for sequence, event in _jsonl(path):
        if event.get("_malformed"):
            issues.append({"seat": "codex", "reason": "malformed codex transcript row"})
            continue
        stamp = parse_instant(event.get("timestamp"))
        payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
        if event.get("type") == "session_meta":
            if str(payload.get("id") or "") != session_id:
                return [], []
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
    if not bound:
        return [], []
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


def devin_intervals(path: Path, session_id: str) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return [], [{"seat": "devin", "reason": "devin transcript unreadable"}]
    if not isinstance(data, dict) or str(data.get("session_id") or "") != session_id:
        return [], []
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


def roster_from_workers(workers: Iterable[dict[str, Any]], flying: dict[str, Any] | None = None) -> dict[str, dict[str, Any]]:
    # The v1 seats exist even when currently offline. A missing live row cannot
    # prove that the seat did no work earlier in the reporting day.
    static_roles = ("lead", "astra", "astra-deep", "sol1", "sol2", "cloud1", "cloud2")
    roster: dict[str, dict[str, Any]] = {
        role: {"tier": ROLE_TIERS[role], "kind": ROLE_KINDS[role], "session_id": None}
        for role in static_roles
    }
    opencode_known_unclaimed = flying is not None and not flying.get("holder") and not flying.get("unknown")
    if not opencode_known_unclaimed:
        roster["opencode"] = {"tier": "workers", "kind": "opencode", "session_id": None}
    for worker in workers or []:
        if not isinstance(worker, dict):
            continue
        role = str(worker.get("role") or "")
        name = str(worker.get("name") or "")
        if not role and name.endswith("-astra-deep"):
            role = "astra-deep"
        if role not in ROLE_TIERS or role == "ocrun":
            continue
        if role == "opencode" and flying is not None and not flying.get("holder") and not flying.get("unknown"):
            continue
        roster[role] = {
            "tier": ROLE_TIERS[role],
            "kind": ROLE_KINDS[role],
            "session_id": worker.get("session_id"),
        }
    return roster


def _routing_logs(roots: Iterable[Path]) -> list[Path]:
    found = []
    for root in roots or []:
        root = Path(root)
        candidates = [root / ".hx" / "routing.jsonl"] if root.name != ".hx" else [root / "routing.jsonl"]
        found.extend(path for path in candidates if path.is_file())
    return found


def ocrun_intervals(roots: Iterable[Path]) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    rows: list[dict[str, Any]] = []
    issues: list[dict[str, str]] = []
    logs = _routing_logs(roots)
    if not logs:
        return [], [{"seat": "ocrun", "reason": "no readable routing log for ocrun evidence"}]
    readable = False
    seen: set[str] = set()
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


def default_evidence_roots() -> list[Path]:
    """Existing teamboard evidence roots, plus the current repo as a fallback."""
    projects = Path(os.environ.get("TEAMBOARD_PROJECTS_ROOT", "C:/Users/caspe/Documents/Projects"))
    worktrees = Path(os.environ.get("TEAMBOARD_WORKTREES_ROOT", "C:/Users/caspe/.worktrees"))
    found: list[Path] = []
    seen: set[str] = set()
    candidates: list[Path] = []
    if projects.is_dir():
        candidates.extend(sorted(projects.glob("*/.hx")))
    if worktrees.is_dir():
        candidates.extend(sorted(worktrees.glob("*/*/.hx")))
    for path in candidates:
        if not path.is_dir():
            continue
        key = os.path.normcase(str(path.resolve()))
        if key not in seen:
            seen.add(key)
            found.append(path)
    current = paths.project_root() / ".hx"
    key = os.path.normcase(str(current.resolve())) if current.exists() else os.path.normcase(str(current))
    if current.is_dir() and key not in seen:
        found.append(current)
    return found or [paths.project_root()]


def load_roster() -> dict[str, dict[str, Any]]:
    """Read the current live roster through the existing host adapter."""
    try:
        from hx import fly, host
        adapter = host.detect()
        members = adapter.all_members() or []
    except (OSError, RuntimeError, ValueError, AttributeError):
        return roster_from_workers([])
    team = next((str(member.get("team")) for member in members if member.get("team")), "")
    opencode = next((member for member in members if member.get("role") == "opencode"), {})
    try:
        flying = fly.status(team, opencode) if team else {"unknown": True}
    except (OSError, ValueError, ledger.LockTimeout):
        flying = {"unknown": True}
    return roster_from_workers(members, flying)


def load_evidence(
    *,
    roster: dict[str, dict[str, Any]],
    as_of: dt.datetime,
    roots: Iterable[Path] | None = None,
    timezone_name: str = "UTC",
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Read the real evidence paths. Missing evidence is unknown, never zero."""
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
        try:
            if kind == "opencode":
                found, issues = opencode_intervals(evidence_roots["opencode"], session)
            elif kind == "codex":
                found, issues = [], []
                matches = sorted(evidence_roots["codex"].glob("**/rollout-*.jsonl"))
                bound_matches = [path for path in matches if codex_file_session(path) == session]
                if not bound_matches:
                    issues = [{"seat": seat, "reason": "missing bound codex session evidence"}]
                for path in bound_matches:
                    part, part_issues = codex_intervals(path, session)
                    found.extend(part)
                    issues.extend(part_issues)
            elif kind == "claude":
                found, issues = [], []
                matches = sorted(evidence_roots["claude"].glob(f"*/{session}.jsonl"))
                if not matches:
                    issues = [{"seat": seat, "reason": "claude session source missing"}]
                for path in matches:
                    part, part_issues = claude_intervals(path, session)
                    found.extend(part)
                    issues.extend(part_issues)
            elif kind == "devin":
                found, issues = [], []
                matches = sorted((evidence_roots["devin"] / "transcripts").glob("*.json"))
                if not matches:
                    issues = [{"seat": seat, "reason": "devin session source missing"}]
                bound_matches = []
                for path in matches:
                    try:
                        data = json.loads(path.read_text(encoding="utf-8"))
                    except (OSError, ValueError):
                        continue
                    if isinstance(data, dict) and str(data.get("session_id") or "") == session:
                        bound_matches.append(path)
                if not bound_matches:
                    issues = [{"seat": seat, "reason": "missing bound devin session evidence"}]
                for path in bound_matches:
                    part, part_issues = devin_intervals(path, session)
                    found.extend(part)
                    issues.extend(part_issues)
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
            coverage.append({"seat": seat, "state": "complete", "reason": f"{kind} timestamped turn evidence readable"})
    run_rows, run_issues = ocrun_intervals(roots or [paths.project_root()])
    intervals.extend(run_rows)
    if run_issues:
        coverage.extend({"seat": "ocrun", "state": "incomplete", "reason": row["reason"]} for row in run_issues)
    elif (roster or {}).get("ocrun") or run_rows:
        coverage.append({"seat": "ocrun", "state": "complete", "reason": "ocrun outcome evidence readable"})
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
    intervals, coverage = load_evidence(
        roster=seat_roster, as_of=current, roots=roots or default_evidence_roots(), timezone_name=timezone_name)
    result = aggregate(intervals, seat_roster, as_of=current, timezone_name=timezone_name, coverage=coverage)
    print(json.dumps(result, indent=2) if as_json else render_line(result))
    return 0
