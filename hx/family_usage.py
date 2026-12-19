"""Daily model-family work split measurement (read-only, measurement only).

Measures the creator's target daily split — Claude 20%, Codex 20%, Devin plus
DeepSeek 60% — from durable timestamped provider evidence, so the lead can
see whether Claude/Codex do all the work. This module never warns, enforces,
routes or changes any decision: it aggregates and reports, with honest
coverage — unknown is never presented as zero.

Scope is positive or nothing: measurement only ever opens evidence for
verified team session ids (validated member bindings or an explicit trusted
allowlist). Account-wide provider directories are never scanned without that
positive scope. Filename/session discovery decides scope before any file
content is read; OpenCode rows are filtered by session id in SQL before any
payload is selected.

Comparable turn definition (documented, per source granularity):
- Codex: one ``task_complete`` event (deduplicated per session and turn id)
  is one completed work turn. ``token_count`` events are usage samples inside
  or outside turns — they contribute output tokens, never turns. Output comes
  only from reported usage fields: deltas of the cumulative
  ``total_token_usage.output_tokens`` per session in event order when present
  (unchanged counters add nothing; a reset restarts the baseline, never
  negative; reasoning is part of output, never added again), else
  ``last_token_usage.output_tokens`` with byte-identical repeated snapshots
  counting once. A stream without session-start evidence has no trustworthy
  cumulative baseline: its output is unknown rather than assuming zero.
- DeepSeek (OpenCode): one user turn is the group of assistant rows sharing a
  session/parent id; it is completed when a row reports a terminal finish
  (``stop``/``end_turn``). Tool steps contribute their reported output but
  never separate turns; unfinished groups are no completed turn.
- Devin: durable per-project routing-log outcome rows are headless runs —
  reported as distinct runs (deduplicated by decision id), never equated with
  comparable provider turns, so the turn metric stays unknown; output tokens
  count when positively reported. OpenCode-worker outcome rows are not Devin
  runs and overlapping records never count twice.
- Claude: the tracked base has no durable timestamped per-turn daily evidence
  (the statusline percentage is a context window reading, not daily output),
  so both metrics report unknown with the reason — never a guess.

Devin and DeepSeek stay separately visible inside the combined 60% group.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

from hx import usage

VERSION = 1
MAX_ROLLOUT_FILES = 512
MAX_FILE_BYTES = 64 * 1024 * 1024
MAX_ROWS = 100000
MAX_ROUTING_FILES = 64

TARGETS = {"claude": 0.2, "codex": 0.2, "devin_deepseek": 0.6}

_ROLLOUT_NAME = re.compile(r"^rollout-\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2}-(.+)\.jsonl$")
_TERMINAL_FINISH = {"stop", "end_turn"}
_NO_SCOPE = "no positive team scope: account-wide provider sources are never read"


def _instant(value: Any) -> dt.datetime | None:
    if isinstance(value, dt.datetime):
        return value if value.tzinfo else value.replace(tzinfo=dt.timezone.utc)
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=dt.timezone.utc)


def local_tz():
    """The production OS-local timezone: full IANA rules when resolvable
    (correct across DST transitions), else the current fixed local offset."""
    try:
        from zoneinfo import ZoneInfo
        link = Path("/etc/localtime")
        if link.is_symlink():
            parts = link.resolve().parts
            if "zoneinfo" in parts:
                name = "/".join(parts[parts.index("zoneinfo") + 1:])
                if name:
                    return ZoneInfo(name)
    except Exception:
        pass
    return dt.datetime.now().astimezone().tzinfo or dt.timezone.utc


def day_window(now: dt.datetime, tz) -> tuple[dt.datetime, dt.datetime]:
    """The local-calendar day containing *now* in timezone *tz*: start
    inclusive, end exclusive."""
    local = now.astimezone(tz)
    start = dt.datetime(local.year, local.month, local.day, tzinfo=tz)
    return start, start + dt.timedelta(days=1)


def _output(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    if value < 0:
        return None
    return value


def _event_key(event: dict[str, Any]) -> str:
    try:
        return json.dumps(event, sort_keys=True, default=str)
    except (TypeError, ValueError):
        return repr(event)


def _finalize_metrics(source: dict[str, Any], *, turns_obs: int | None, output_obs: int,
                      turn_damage: list[str], output_damage: list[str],
                      output_evidence_zero: bool = False) -> dict[str, Any]:
    """Damage-aware metric finalization. Damaged evidence can hide real work,
    so totals become unknown (None) — never zero — while the positively
    attributable observed subtotal is preserved and explicitly labeled.
    Genuine zero with undamaged evidence stays zero."""
    if turn_damage:
        source["turns"] = None
        source["observed_turns"] = turns_obs or 0
        source["turn_coverage"] = "partial" if turns_obs else "unknown"
    else:
        source["turns"] = turns_obs or 0
    if output_damage:
        source["output_tokens"] = None
        source["partial_output_tokens"] = output_obs
        source["output_coverage"] = "partial" if output_obs else "unknown"
    else:
        source["output_tokens"] = output_obs
        source["output_coverage"] = "complete"
    reasons = sorted(set(turn_damage + output_damage))
    if reasons:
        existing = source.get("reason") or ""
        source["reason"] = (existing + " " + "; ".join(reasons)).strip()
    return source

def scan_codex_rollouts(sessions_dir: Path, start_ms: float, end_ms: float,
                        session_ids: set[str]) -> dict[str, Any]:
    """Completed turns and output tokens for verified in-scope sessions only.

    Files are scope-filtered by the session id encoded in the rollout
    filename before anything is opened; foreign or unidentifiable files are
    never read. File identity must then be proven consistent: exactly one
    session_meta as the first line whose id matches the filename — late,
    conflicting or foreign metadata invalidates the entire file before any
    of its contents count. A file without any metadata is accepted under
    uncontradicted filename identity but has no session-start evidence, so
    its cumulative baseline stays unknown. The cap keeps the most recently
    written files and a reached cap is truncated partial, never silently
    complete."""
    source: dict[str, Any] = {"name": "codex-rollouts", "family": "codex",
                              "turns": 0, "output_tokens": 0, "status": "ok",
                              "detail": "one deduplicated task_complete is one completed work turn"}
    try:
        if not sessions_dir.exists():
            return {**source, "status": "missing", "turns": None, "output_tokens": None,
                    "reason": "sessions directory not found"}
        if not sessions_dir.is_dir():
            return {**source, "status": "unreadable", "turns": None, "output_tokens": None,
                    "reason": "sessions path is not a directory"}
        candidates: list[tuple[Path, str]] = []
        unscoped = 0
        for path in sessions_dir.rglob("*.jsonl"):
            match = _ROLLOUT_NAME.match(path.name)
            if not match or match.group(1) not in session_ids:
                unscoped += 1
                continue
            candidates.append((path, match.group(1)))
    except OSError as exc:
        return {**source, "status": "unreadable", "turns": None, "output_tokens": None,
                "reason": f"enumeration failed: {type(exc).__name__}"}
    if unscoped:
        source["scope_note"] = f"{unscoped} files outside the verified session scope were never opened"
    if not candidates:
        return {**source, "status": "empty", "turns": 0, "output_tokens": 0,
                "reason": "readable verified scope with no in-scope rollout files"}

    def mtime(item: tuple[Path, str]) -> float:
        try:
            return item[0].stat().st_mtime
        except OSError:
            return 0.0
    candidates.sort(key=lambda item: (mtime(item), item[0].name), reverse=True)
    truncated = len(candidates) > MAX_ROLLOUT_FILES
    candidates = candidates[:MAX_ROLLOUT_FILES]

    sessions: dict[str, dict[str, Any]] = {}
    malformed = 0
    rejected = 0
    for path, filename_sid in candidates:
        try:
            if path.stat().st_size > MAX_FILE_BYTES:
                malformed += 1
                continue
            meta_id: str | None = None
            meta_ms: float | None = None
            meta_count = 0
            invalid = False
            file_events: list[tuple[float, dict]] = []
            with open(path, "r", encoding="utf-8", errors="replace") as stream:
                first = True
                for line in stream:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        event = json.loads(line)
                    except ValueError:
                        malformed += 1
                        first = False
                        continue
                    if not isinstance(event, dict):
                        malformed += 1
                        first = False
                        continue
                    if event.get("type") == "session_meta":
                        meta_count += 1
                        payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
                        this_id = payload.get("id")
                        if not first:
                            # late metadata can never authorize earlier events
                            invalid = True
                            break
                        if meta_count > 1 or not isinstance(this_id, str) or not this_id:
                            invalid = True
                            break
                        meta_id = this_id
                        if this_id != filename_sid or this_id not in session_ids:
                            # contradictory or foreign identity: reject wholesale
                            invalid = True
                            break
                        meta_stamp = _instant(event.get("timestamp"))
                        meta_ms = meta_stamp.timestamp() * 1000 if meta_stamp else None
                    elif first:
                        # metadata that is missing entirely is tolerated under
                        # uncontradicted filename identity, but nothing else may
                        # become the first line while a meta exists elsewhere
                        pass
                    first = False
                    if event.get("type") == "session_meta":
                        continue
                    payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
                    stamp = _instant(event.get("timestamp"))
                    if stamp is None:
                        if payload.get("type") in ("token_count", "task_complete", "task_started"):
                            malformed += 1
                        continue
                    file_events.append((stamp.timestamp() * 1000, event))
                    # any later session_meta conflicts with the proven identity
            if not invalid and meta_ms is not None and file_events:
                earliest = min(ms for ms, _ in file_events)
                if meta_ms > earliest:
                    # future-dated or ill-ordered metadata can never authorize
                    # a zero baseline for evidence that precedes it
                    invalid = True
            if invalid:
                rejected += 1
                continue
            sid = meta_id or filename_sid
            bucket = sessions.setdefault(sid, {"events": {}, "has_start": False})
            if meta_id:
                bucket["has_start"] = True
            for ms, event in file_events:
                bucket["events"].setdefault(_event_key(event), (ms, event))
        except OSError:
            malformed += 1

    turns = 0
    output_total = 0
    output_complete = True
    output_evidence = False
    missing_usage_turns = False
    saw_usage = False
    ambiguous_total = 0
    for sid, bucket in sessions.items():
        ordered = sorted(bucket["events"].values(), key=lambda item: item[0])
        completed_turns: set[str] = set()
        ambiguous_completions = 0
        turn_usage: set[str] = set()
        unattributed_usage = 0
        in_window_usage = 0
        prior_cumulative: int | None = None
        seen_snapshots: set[tuple] = set()
        for ms, event in ordered:
            payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
            ptype = payload.get("type")
            in_window = start_ms <= ms < end_ms
            if ptype == "task_complete":
                if in_window:
                    turn_id = payload.get("turn_id")
                    if isinstance(turn_id, str) and turn_id:
                        completed_turns.add(turn_id)
                    else:
                        # no stable turn identity: never a time-derived turn
                        ambiguous_completions += 1
                continue
            if ptype != "token_count":
                continue
            saw_usage = True
            turn_id = payload.get("turn_id")
            if in_window:
                in_window_usage += 1
                if isinstance(turn_id, str) and turn_id:
                    turn_usage.add(turn_id)
                else:
                    unattributed_usage += 1
            info = payload.get("info") if isinstance(payload.get("info"), dict) else {}
            last = info.get("last_token_usage") if isinstance(info, dict) else None
            total = info.get("total_token_usage") if isinstance(info, dict) else None
            delta: int | None = None
            if isinstance(total, dict) and _output(total.get("output_tokens")) is not None:
                cum_now = _output(total.get("output_tokens"))
                if prior_cumulative is None:
                    if bucket["has_start"]:
                        delta = cum_now  # session-start evidence: zero baseline
                elif cum_now < prior_cumulative:
                    delta = cum_now  # reset: restart the baseline, never negative
                else:
                    delta = cum_now - prior_cumulative
                prior_cumulative = cum_now
            elif isinstance(last, dict):
                snap_key = (turn_id if isinstance(turn_id, str) else None,
                            last.get("input_tokens"), last.get("cached_input_tokens"),
                            last.get("output_tokens"))
                if snap_key in seen_snapshots:
                    delta = 0  # repeated emission of one turn's snapshot: counted once
                else:
                    delta = _output(last.get("output_tokens"))
                    seen_snapshots.add(snap_key)
            if in_window:
                output_evidence = True
                if delta is None:
                    output_complete = False
                else:
                    output_total += delta
        turns += len(completed_turns)
        ambiguous_total += ambiguous_completions
        # a completed turn with positively no usage evidence is unknown output,
        # never a fabricated zero; unattributed usage can cover unlinked turns
        for turn_key in completed_turns:
            if turn_key not in turn_usage and unattributed_usage == 0:
                missing_usage_turns = True
        if completed_turns and in_window_usage == 0:
            missing_usage_turns = True

    turn_damage: list[str] = []
    output_damage: list[str] = []
    if truncated:
        source["status"] = "truncated"
        turn_damage.append(f"rollout file cap {MAX_ROLLOUT_FILES} reached; most recent files kept")
        output_damage.append("truncated evidence: totals unknown")
    if rejected:
        turn_damage.append(f"{rejected} files rejected: contradictory, foreign, late or ill-ordered session metadata")
        output_damage.append("rejected evidence: totals unknown")
        if source["status"] == "ok":
            source["status"] = "partial"
    if malformed:
        turn_damage.append(f"{malformed} malformed or unreadable entries skipped")
        output_damage.append("malformed evidence: totals unknown")
        if source["status"] == "ok":
            source["status"] = "partial"
    if ambiguous_total:
        turn_damage.append(f"{ambiguous_total} completions without stable turn identity")
    if missing_usage_turns:
        output_damage.append("completed turns without usage evidence: output unknown, never a fabricated zero")
    elif not output_complete:
        output_damage.append("missing cumulative baseline without session-start evidence or unreported output")
    _finalize_metrics(source, turns_obs=turns, output_obs=output_total,
                      turn_damage=turn_damage, output_damage=output_damage)
    if not saw_usage and turns == 0 and not turn_damage and not output_damage:
        source["status"] = "empty"
    return source

def scan_opencode_deepseek(db_path: Path, start_ms: float, end_ms: float,
                           session_ids: set[str]) -> dict[str, Any]:
    """Completed deepseek user turns and output for verified sessions only.

    The SQL filters by session id and window before any payload is selected,
    so foreign rows are never read. The user-turn identity is the composite
    (session, parent): rows sharing a parent in different sessions are
    different turns. A row without parent identity can never establish a
    completed user turn. Rows with a missing model cannot be attributed to
    any family: they are honest partial coverage, never a silent empty
    zero. Byte-identical duplicated rows count once."""
    source: dict[str, Any] = {"name": "opencode-deepseek", "family": "deepseek",
                              "turns": 0, "output_tokens": 0, "status": "ok",
                              "detail": "one composite (session, parent) user-turn group with a "
                                        "terminal finish is one completed turn; tool steps "
                                        "contribute output but never separate turns"}
    try:
        if not db_path.exists():
            return {**source, "status": "missing", "turns": None, "output_tokens": None,
                    "reason": "opencode.db not found"}
    except OSError:
        return {**source, "status": "unreadable", "turns": None, "output_tokens": None,
                "reason": "opencode.db stat failed"}
    malformed = 0
    truncated = False
    groups: dict[tuple[str, str], dict[str, Any]] = {}
    output_total = 0
    output_complete = True
    unattributable = 0
    seen_rows: set[str] = set()
    seen_ids: dict[tuple[str, str], str] = {}
    conflict_ids: set[tuple[str, str]] = set()
    invalid_ts = 0
    try:
        uri = db_path.resolve().as_uri() + "?mode=ro"
        placeholders = ",".join("?" for _ in session_ids)
        with closing(sqlite3.connect(uri, uri=True)) as conn:
            rows = conn.execute(
                f"SELECT m.session_id, m.time_created, m.data FROM message AS m "
                f"WHERE m.time_created >= ? AND m.time_created < ? "
                f"AND m.session_id IN ({placeholders}) "
                f"ORDER BY m.time_created, m.rowid LIMIT ?",
                (int(start_ms), int(end_ms), *sorted(session_ids), MAX_ROWS + 1)).fetchall()
            # scoped invalid-timestamp coverage: count only, never payloads,
            # and only for verified in-scope sessions. Valid out-of-window
            # rows are excluded by the window itself without coverage loss.
            invalid_ts = conn.execute(
                f"SELECT COUNT(*) FROM message AS m "
                f"WHERE m.session_id IN ({placeholders}) "
                f"AND (m.time_created IS NULL OR typeof(m.time_created) NOT IN ('integer', 'real'))",
                tuple(sorted(session_ids))).fetchone()[0]
    except Exception as exc:
        return {**source, "status": "unreadable", "turns": None, "output_tokens": None,
                "reason": f"database read failed: {type(exc).__name__}"}
    if len(rows) > MAX_ROWS:
        truncated = True
        rows = rows[:MAX_ROWS]
    # first pass: stable message-identity conflicts are detected before any
    # counting, so conflicting copies are excluded wholesale — never guessed
    parsed_rows: list[tuple[str, float, dict[str, Any] | None]] = []
    for row_session, ts_ms, raw in rows:
        try:
            data = json.loads(raw)
        except (ValueError, TypeError):
            malformed += 1
            parsed_rows.append((row_session, ts_ms, None))
            continue
        if not isinstance(data, dict):
            malformed += 1
            parsed_rows.append((row_session, ts_ms, None))
            continue
        parsed_rows.append((row_session, ts_ms, data))
    fingerprints: dict[tuple[str, str], str] = {}
    for row_session, ts_ms, data in parsed_rows:
        if not isinstance(data, dict) or data.get("role") != "assistant":
            continue
        payload_id = data.get("id")
        if not (isinstance(payload_id, str) and payload_id):
            continue
        id_key = (row_session, payload_id)
        fingerprint = json.dumps([data.get("parentID"), data.get("finish"),
                                  ((data.get("tokens") or {}).get("output")
                                   if isinstance(data.get("tokens"), dict) else None),
                                  data.get("modelID")], sort_keys=True, default=str)
        if id_key in fingerprints and fingerprints[id_key] != fingerprint:
            conflict_ids.add(id_key)
        fingerprints.setdefault(id_key, fingerprint)
    for row_session, ts_ms, data in parsed_rows:
        if data is None:
            continue
        row_key = f"{row_session}:{ts_ms}:{json.dumps(data, sort_keys=True, default=str)}"
        if row_key in seen_rows:
            continue  # byte-identical duplicated row: never counted twice
        seen_rows.add(row_key)
        if data.get("role") != "assistant":
            continue
        payload_id = data.get("id")
        if isinstance(payload_id, str) and payload_id:
            id_key = (row_session, payload_id)
            if id_key in conflict_ids:
                continue  # conflicting evidence for one durable identity: excluded
            if id_key in seen_ids:
                continue  # one durable message identity: counted once, never per timestamp
            seen_ids[id_key] = fingerprints.get(id_key, "")
        model = data.get("modelID")
        if model is None or (isinstance(model, str) and not model):
            # present in-scope assistant evidence that cannot be attributed
            # to any family: honest partial, never a silent empty zero
            unattributable += 1
            continue
        model = str(model)
        if not model.startswith("deepseek"):
            continue  # known other-family row: excluded, not coverage damage
        parent = data.get("parentID")
        if not isinstance(parent, str) or not parent:
            # no user-turn identity: can never establish a completed turn,
            # and unattributed output must not fabricate totals either
            unattributable += 1
            continue
        group = groups.setdefault((row_session, parent), {"terminal": False})
        finish = data.get("finish")
        if isinstance(finish, str) and finish in _TERMINAL_FINISH:
            group["terminal"] = True
        tokens = data.get("tokens")
        reported = _output(tokens.get("output")) if isinstance(tokens, dict) else None
        if reported is None:
            output_complete = False
        else:
            output_total += reported
    turn_damage: list[str] = []
    output_damage: list[str] = []
    if truncated:
        source["status"] = "truncated"
        turn_damage.append(f"row cap {MAX_ROWS} reached; evidence is truncated partial")
        output_damage.append("truncated evidence: totals unknown")
    if unattributable:
        turn_damage.append(f"{unattributable} rows missing model or user-turn identity: "
                           "unattributable, honest partial coverage")
        output_damage.append("unattributable rows: totals unknown")
        if source["status"] in ("ok", "empty"):
            source["status"] = "partial"
    if malformed:
        turn_damage.append(f"{malformed} malformed rows skipped")
        output_damage.append("malformed evidence: totals unknown")
        if source["status"] in ("ok", "empty"):
            source["status"] = "partial"
    if invalid_ts:
        turn_damage.append(f"{invalid_ts} in-scope rows with null or non-numeric timestamps: "
                           "cannot attribute to the local day")
        output_damage.append("invalid-timestamp evidence: totals unknown")
        if source["status"] in ("ok", "empty"):
            source["status"] = "partial"
    if conflict_ids:
        turn_damage.append(f"{len(conflict_ids)} message ids with conflicting copies excluded")
        output_damage.append("conflicting message evidence: totals unknown")
        if source["status"] in ("ok", "empty"):
            source["status"] = "partial"
    if not output_complete:
        output_damage.append("rows without positively reported output: totals unknown")
    _finalize_metrics(source, turns_obs=sum(1 for group in groups.values() if group["terminal"]),
                      output_obs=output_total, turn_damage=turn_damage, output_damage=output_damage)
    if not groups and not turn_damage and not output_damage:
        source["status"] = "empty"
    return source

def scan_devin_routing(paths: list[Path], start_ms: float, end_ms: float,
                       session_ids: set[str]) -> dict[str, Any]:
    """Durable headless Devin runs from per-project routing logs.

    Runs are deduplicated by decision id and reported as runs — never as
    comparable provider turns, so the turn metric stays unknown. Output
    tokens count only when positively reported. Only ``worker == "devin"``
    outcome rows are Devin runs; OpenCode headless outcomes are excluded so
    overlapping records never count twice. The file cap keeps the most
    recently written logs and a reached cap is truncated partial, never
    silently complete; conflicting evidence for one decision id disqualifies
    that id rather than guessing."""
    source: dict[str, Any] = {"name": "devin-routing", "family": "devin",
                              "turns": None, "output_tokens": 0, "runs": 0, "status": "ok",
                              "detail": "one deduplicated outcome row is one headless run; "
                                        "runs are not comparable provider turns",
                              "turn_reason": "headless runs are not comparable to completed provider turns"}
    if not paths:
        return {**source, "status": "missing", "output_tokens": None, "runs": None,
                "reason": "no verified in-scope routing log source"}

    def mtime(path: Path) -> float:
        try:
            return path.stat().st_mtime
        except OSError:
            return 0.0
    ordered = sorted(paths, key=lambda p: (mtime(p), str(p)), reverse=True)
    truncated = len(ordered) > MAX_ROUTING_FILES
    ordered = ordered[:MAX_ROUTING_FILES]

    seen: dict[str, str] = {}
    conflicts: set[str] = set()
    rows_out: list[dict[str, Any]] = []
    malformed = 0
    decisionless = 0
    read_any = False
    for path in ordered:
        try:
            if not path.exists() or path.stat().st_size > MAX_FILE_BYTES:
                continue
            read_any = True
            with open(path, "r", encoding="utf-8", errors="replace") as stream:
                for line in stream:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        row = json.loads(line)
                    except ValueError:
                        malformed += 1
                        continue
                    if not isinstance(row, dict) or row.get("kind") != "outcome":
                        continue
                    if row.get("worker") != "devin":
                        continue
                    session = row.get("session_id")
                    if not isinstance(session, str) or session not in session_ids:
                        continue
                    stamp = _instant(row.get("ts"))
                    if stamp is None:
                        malformed += 1
                        continue
                    ms = stamp.timestamp() * 1000
                    if not (start_ms <= ms < end_ms):
                        continue
                    decision = row.get("decision_id")
                    if not (isinstance(decision, str) and decision):
                        # no durable run identity in the tracked schema: never a
                        # timestamp-derived run, and output cannot be attributed either
                        decisionless += 1
                        continue
                    key = decision
                    fingerprint = _event_key(row)
                    if key in seen:
                        if seen[key] == fingerprint:
                            continue  # copied row: never counted twice
                        conflicts.add(key)  # conflicting evidence: never guessed
                        continue
                    seen[key] = fingerprint
                    rows_out.append({**row, "_key": key})
        except OSError:
            malformed += 1
    if not read_any and not truncated:
        return {**source, "status": "missing", "output_tokens": None, "runs": None,
                "reason": "no readable verified routing log"}
    runs = 0
    output_total = 0
    output_complete = True
    for row in rows_out:
        if row["_key"] in conflicts:
            continue
        runs += 1
        tokens = row.get("tokens")
        reported = _output(tokens.get("output")) if isinstance(tokens, dict) else None
        if reported is None:
            output_complete = False
        else:
            output_total += reported
    turn_damage: list[str] = []
    output_damage: list[str] = []
    if truncated:
        source["status"] = "truncated"
        turn_damage.append(f"routing file cap {MAX_ROUTING_FILES} reached; most recent logs kept")
        output_damage.append("truncated evidence: totals unknown")
    if conflicts:
        turn_damage.append(f"{len(conflicts)} decision ids with conflicting evidence excluded")
        output_damage.append("conflicting run evidence: totals unknown")
        if source["status"] in ("ok", "empty"):
            source["status"] = "partial"
    if decisionless:
        turn_damage.append(f"{decisionless} outcome rows without durable decision identity: "
                           "never timestamp-derived runs")
        output_damage.append("unattributable run evidence: totals unknown")
        if source["status"] in ("ok", "empty"):
            source["status"] = "partial"
    if malformed:
        turn_damage.append(f"{malformed} malformed rows skipped")
        output_damage.append("malformed evidence: totals unknown")
        if source["status"] in ("ok", "empty"):
            source["status"] = "partial"
    if not output_complete:
        output_damage.append("runs without positively reported output: totals unknown")
    _finalize_metrics(source, turns_obs=runs, output_obs=output_total,
                      turn_damage=turn_damage, output_damage=output_damage)
    source["runs"] = source["turns"] if not turn_damage else (None if turn_damage else runs)
    if turn_damage:
        source["runs"] = None
        source["observed_runs"] = runs
        source["runs_unknown"] = True
    else:
        source["runs"] = runs
    source["turns"] = None  # headless runs are never comparable provider turns
    if runs == 0 and not turn_damage and not output_damage:
        source["status"] = "empty"
    return source

def unknown_source(name: str, family: str, reason: str) -> dict[str, Any]:
    return {"name": name, "family": family, "turns": None, "output_tokens": None,
            "status": "unknown", "reason": reason}


def _resolve_scope(*, scope: dict[str, set[str]] | None,
                   members: list[dict[str, Any]] | None) -> dict[str, set[str]]:
    """Positive per-provider session scope. A session id verified for one
    provider never authorizes another provider's evidence — there is no
    shared flat allowlist."""
    providers: dict[str, set[str]] = {"codex": set(), "opencode": set(), "devin": set()}
    if scope is not None:
        for name in providers:
            ids = scope.get(name) or set()
            providers[name] = {str(s) for s in ids if isinstance(s, str) and s}
        return providers
    for member in members or []:
        if not isinstance(member, dict):
            continue
        kind = member.get("kind")
        sid = member.get("session_id")
        if kind in providers and isinstance(sid, str) and sid:
            providers[kind].add(sid)
    return providers


def team_routing_paths(policy: dict[str, Any], *, max_projects: int = 128) -> list[Path]:
    """Verified team-owned project routing logs: direct children of the
    durable policy projects root carrying their own .hx/routing.jsonl.
    Enumeration is bounded and reads no file contents; never arbitrary cwd
    or account-wide logs."""
    projects = (policy or {}).get("projects") or {}
    root = projects.get("root")
    if not isinstance(root, str) or not root:
        return []
    base = Path(root).expanduser()
    try:
        children = sorted(base.iterdir())[:max_projects]
    except OSError:
        return []
    named = {str(name).casefold() for name in (projects.get("extra_folders") or [])}
    paths: list[Path] = []
    for child in children:
        try:
            # positive team ownership evidence only: the child is its own git
            # repo's main checkout or is named in the policy — never merely
            # because a .hx/routing.jsonl happens to exist inside it
            if not ((child / ".git").exists() or child.name.casefold() in named):
                continue
            candidate = child / ".hx" / "routing.jsonl"
            if candidate.is_file():
                paths.append(candidate)
        except OSError:
            continue
    return paths


def unknown_split(*, reason: str, now: dt.datetime | None = None, tz=None) -> dict[str, Any]:
    """The stable versioned unknown block for adapter/setup failure: the
    split key is never absent and unknown is never presented as zero."""
    now = now or dt.datetime.now(dt.timezone.utc)
    if tz is None:
        tz = local_tz()
    start, end = day_window(now, tz)
    sources = [unknown_source("codex-rollouts", "codex", reason),
               unknown_source("opencode-deepseek", "deepseek", reason),
               unknown_source("devin-routing", "devin", reason),
               unknown_source("claude-sessions", "claude", reason)]
    families = {
        "claude": {"turns": None, "output_tokens": None},
        "codex": {"turns": None, "output_tokens": None},
        "devin_deepseek": {"turns": None, "output_tokens": None,
                           "detail": {"devin": {"turns": None, "output_tokens": None},
                                      "deepseek": {"turns": None, "output_tokens": None}}},
    }
    return {
        "v": VERSION,
        "reason": reason,
        "window": {"day": start.date().isoformat(), "timezone": str(tz),
                   "start": start.isoformat(), "end": end.isoformat(),
                   "as_of_bounded": True, "start_inclusive": True, "end_exclusive": True},
        "as_of": now.astimezone(dt.timezone.utc).isoformat(),
        "targets": dict(TARGETS),
        "families": families,
        "sources": sources,
        "scope": {"session_count": 0, "providers": {}, "trusted": False, "note": None},
        "shares": {"turns": None, "output_tokens": None, "completeness": "unknown"},
        "turn_definition": "completed provider work turns per the documented per-source "
                           "granularity; never assistant messages, tool steps or lifetime counts",
    }


def measure(*, now: dt.datetime | None = None, tz=None,
            codex_sessions_dir: Path | None = None,
            opencode_db_path: Path | None = None,
            routing_paths: list[Path] | None = None,
            members: list[dict[str, Any]] | None = None,
            scope: dict[str, set[str]] | None = None,
            policy: dict[str, Any] | None = None) -> dict[str, Any]:
    """The daily split measurement. Pure and read-only: every source is
    injectable, bounded, scoped to verified sessions, and fails closed per
    source. The window is the local-calendar day intersected with the as-of
    instant, so same-day future evidence never counts."""
    now = now or dt.datetime.now(dt.timezone.utc)
    if tz is None:
        tz = local_tz()
    start, end = day_window(now, tz)
    start_ms = start.timestamp() * 1000
    # never count same-day future work: the window ends at the as-of instant
    end_ms = min(end.timestamp() * 1000, now.timestamp() * 1000)
    if policy is None:
        try:
            policy = usage.load_policy()
        except Exception:
            policy = {}
    if codex_sessions_dir is None:
        codex_sessions_dir = usage.default_codex_sessions_dir()
    if opencode_db_path is None:
        opencode_db_path = usage.default_opencode_db_path()

    providers = _resolve_scope(scope=scope, members=members)
    scope_trusted = scope is not None

    sources: list[dict[str, Any]] = []
    scans = (
        ("codex-rollouts", "codex", "codex",
         lambda ids: scan_codex_rollouts(Path(codex_sessions_dir), start_ms, end_ms, ids)),
        ("opencode-deepseek", "deepseek", "opencode",
         lambda ids: scan_opencode_deepseek(Path(opencode_db_path), start_ms, end_ms, ids)),
        ("devin-routing", "devin", "devin",
         lambda ids: scan_devin_routing(
             [Path(p) for p in (routing_paths if routing_paths is not None else team_routing_paths(policy))],
             start_ms, end_ms, ids)),
    )
    for name, family, provider, scan in scans:
        ids = providers.get(provider) or set()
        if not ids:
            sources.append(unknown_source(name, family, _NO_SCOPE))
            continue
        try:
            sources.append(scan(ids))
        except Exception as exc:
            sources.append(unknown_source(name, family,
                                          f"adapter failed closed: {type(exc).__name__}"))
    sources.append(unknown_source(
        "claude-sessions", "claude",
        "no durable timestamped per-turn daily evidence in the tracked base; "
        "the statusline reading is a context window percentage, not daily output"))

    def aggregate(family_names: set[str]) -> dict[str, Any]:
        matched = [s for s in sources if s["family"] in family_names]
        turns_known = all(isinstance(s["turns"], int) for s in matched) and bool(matched)
        out_known = all(isinstance(s["output_tokens"], int) for s in matched) and bool(matched)
        return {
            "turns": sum(s["turns"] for s in matched) if turns_known else None,
            "output_tokens": sum(s["output_tokens"] for s in matched) if out_known else None,
        }

    codex_family = aggregate({"codex"})
    claude_family = aggregate({"claude"})
    devin_part = aggregate({"devin"})
    deepseek_part = aggregate({"deepseek"})
    devin_src = next((s for s in sources if s["family"] == "devin"), {})
    if isinstance(devin_src.get("runs"), int):
        devin_part["runs"] = devin_src["runs"]
    combined: dict[str, Any] = {
        "detail": {"devin": devin_part, "deepseek": deepseek_part},
    }
    dd_sources = [s for s in sources if s["family"] in {"devin", "deepseek"}]
    if dd_sources and all(isinstance(s["turns"], int) for s in dd_sources):
        combined["turns"] = sum(s["turns"] for s in dd_sources)
    else:
        combined["turns"] = None
    if dd_sources and all(isinstance(s["output_tokens"], int) for s in dd_sources):
        combined["output_tokens"] = sum(s["output_tokens"] for s in dd_sources)
    else:
        combined["output_tokens"] = None

    families = {"claude": claude_family, "codex": codex_family, "devin_deepseek": combined}

    def shares(metric: str) -> dict[str, float] | None:
        values = {name: fam.get(metric) for name, fam in families.items()}
        if any(v is None for v in values.values()):
            return None
        total = sum(values.values())
        if not total:
            return None
        return {name: round(v / total, 3) for name, v in values.items()}

    complete = all(
        fam.get("turns") is not None and fam.get("output_tokens") is not None
        for fam in families.values())
    partial = any(
        fam.get("turns") is not None or fam.get("output_tokens") is not None
        for fam in families.values())
    scope_note = None
    if any(providers.values()) and not scope_trusted:
        # member bindings prove only the currently bound sessions; same-day
        # history before a rebind cannot be established from the tracked base
        complete = False
        partial = True
        scope_note = ("scope covers currently bound member sessions only; earlier same-day "
                      "sessions are unknown — observed partial, never all-day completeness")
    truncated = any(s.get("status") == "truncated" for s in sources)
    if truncated:
        complete = False
    return {
        "v": VERSION,
        "window": {
            "day": start.date().isoformat(),
            "timezone": str(tz),
            "start": start.isoformat(),
            "end": end.isoformat(),
            "as_of_bounded": True,
            "start_inclusive": True,
            "end_exclusive": True,
        },
        "as_of": now.astimezone(dt.timezone.utc).isoformat(),
        "targets": dict(TARGETS),
        "families": families,
        "sources": sources,
        "scope": {
            "session_count": sum(len(ids) for ids in providers.values()),
            "providers": {name: sorted(ids) for name, ids in providers.items()},
            "trusted": bool(scope_trusted),
            "note": scope_note,
        },
        "shares": {
            "turns": shares("turns"),
            "output_tokens": shares("output_tokens"),
            "completeness": "complete" if complete else ("partial" if partial else "unknown"),
        },
        "turn_definition": "completed provider work turns per the documented per-source "
                           "granularity; never assistant messages, tool steps or lifetime counts",
    }


def format_section(split: dict[str, Any]) -> str:
    """The human-readable daily split section for the balance day report."""
    window = split.get("window") or {}
    targets = split.get("targets") or TARGETS
    families = split.get("families") or {}
    shares = (split.get("shares") or {})

    def pct(value: Any) -> str:
        return f"{round(value * 100)}%" if isinstance(value, (int, float)) and not isinstance(value, bool) else "unknown"

    def metric(value: Any) -> str:
        return str(value) if value is not None else "unknown"

    lines = [f"daily split {window.get('day', '?')} ({window.get('timezone', '?')}), "
             f"as of {str(split.get('as_of') or '?')[:19]}: target "
             f"claude {pct(targets.get('claude'))} / codex {pct(targets.get('codex'))} / "
             f"devin+deepseek {pct(targets.get('devin_deepseek'))}"]
    turn_shares = shares.get("turns")
    for name, label in (("claude", "claude"), ("codex", "codex"),
                        ("devin_deepseek", "devin+deepseek")):
        fam = families.get(name) or {}
        observed = ""
        if isinstance(turn_shares, dict) and name in turn_shares:
            observed = f" observed {pct(turn_shares[name])}"
        elif turn_shares is None:
            observed = " observed unknown (incomplete coverage)"
        lines.append(f"  {label}: turns {metric(fam.get('turns'))}, "
                     f"output tokens {metric(fam.get('output_tokens'))}{observed}")
        detail = fam.get("detail")
        if isinstance(detail, dict):
            for sub in ("devin", "deepseek"):
                part = detail.get(sub) or {}
                extra = f", runs {part['runs']}" if isinstance(part.get("runs"), int) else ""
                lines.append(f"    {sub}: turns {metric(part.get('turns'))}, "
                             f"output tokens {metric(part.get('output_tokens'))}{extra}")
    coverage = shares.get("completeness")
    if coverage and coverage != "complete":
        lines.append(f"  coverage {coverage}: unknown metrics are unknown, never zero")
    scope = split.get("scope") or {}
    if scope.get("note"):
        lines.append(f"  scope: {scope['note']}")
    for source in split.get("sources") or []:
        if source.get("status") not in (None, "ok", "empty"):
            lines.append(f"  source {source.get('name')}: {source.get('status')}"
                         + (f" — {source['reason']}" if source.get("reason") else ""))
    return "\n".join(lines)
