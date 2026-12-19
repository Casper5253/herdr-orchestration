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


def scan_codex_rollouts(sessions_dir: Path, start_ms: float, end_ms: float,
                        session_ids: set[str]) -> dict[str, Any]:
    """Completed turns and output tokens for verified in-scope sessions only.

    Files are scope-filtered by the session id encoded in the rollout
    filename before anything is opened; foreign or unidentifiable files are
    never read. The cap keeps the most recently written files and a reached
    cap is truncated partial, never silently complete."""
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
            if not match:
                unscoped += 1
                continue
            if match.group(1) in session_ids:
                candidates.append((path, match.group(1)))
            else:
                unscoped += 1
    except OSError as exc:
        return {**source, "status": "unreadable", "turns": None, "output_tokens": None,
                "reason": f"enumeration failed: {type(exc).__name__}"}
    if unscoped:
        source["scope_note"] = f"{unscoped} files outside the verified session scope were never opened"
    if not candidates:
        return {**source, "status": "empty", "turns": 0, "output_tokens": 0,
                "reason": "readable verified scope with no in-scope rollout files"}
    # Most recent first: the cap never keeps irrelevant old files over fresh ones.
    def mtime(item: tuple[Path, str]) -> float:
        try:
            return item[0].stat().st_mtime
        except OSError:
            return 0.0
    candidates.sort(key=lambda item: (mtime(item), item[0].name), reverse=True)
    truncated = len(candidates) > MAX_ROLLOUT_FILES
    candidates = candidates[:MAX_ROLLOUT_FILES]

    # Parse every in-scope file fully: cumulative counters are per-session
    # sequences, so the prior-baseline conversion must see events before the
    # window too. Copies of one session merge and deduplicate.
    sessions: dict[str, dict[str, Any]] = {}
    malformed = 0
    for path, filename_sid in candidates:
        try:
            if path.stat().st_size > MAX_FILE_BYTES:
                malformed += 1
                continue
            with open(path, "r", encoding="utf-8", errors="replace") as stream:
                for line in stream:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        event = json.loads(line)
                    except ValueError:
                        malformed += 1
                        continue
                    if not isinstance(event, dict):
                        malformed += 1
                        continue
                    payload = event.get("payload")
                    sid = filename_sid
                    if event.get("type") == "session_meta" and isinstance(payload, dict):
                        meta_id = payload.get("id")
                        if isinstance(meta_id, str) and meta_id:
                            sid = meta_id
                    bucket = sessions.setdefault(sid, {"events": {}, "has_start": False})
                    if event.get("type") == "session_meta":
                        bucket["has_start"] = True
                    stamp = _instant(event.get("timestamp"))
                    if stamp is None:
                        if isinstance(payload, dict) and payload.get("type") in (
                                "token_count", "task_complete", "task_started"):
                            malformed += 1
                        continue
                    bucket["events"].setdefault(_event_key(event),
                                                (stamp.timestamp() * 1000, event))
        except OSError:
            malformed += 1

    turns = 0
    output_total = 0
    output_complete = True
    saw_usage = False
    for sid, bucket in sessions.items():
        ordered = sorted(bucket["events"].values(), key=lambda item: item[0])
        completed_turns: set[str] = set()
        prior_cumulative: int | None = None
        prior_snapshot: tuple[Any, Any, Any] | None = None
        for ms, event in ordered:
            payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
            ptype = payload.get("type")
            in_window = start_ms <= ms < end_ms
            if ptype == "task_complete":
                if in_window:
                    turn_id = payload.get("turn_id")
                    key = turn_id if isinstance(turn_id, str) and turn_id else f"ts:{ms}"
                    if key not in completed_turns:
                        completed_turns.add(key)
                continue
            if ptype != "token_count":
                continue
            saw_usage = True
            info = payload.get("info") if isinstance(payload.get("info"), dict) else {}
            last = info.get("last_token_usage") if isinstance(info, dict) else None
            total = info.get("total_token_usage") if isinstance(info, dict) else None
            delta: int | None = None
            if isinstance(total, dict) and _output(total.get("output_tokens")) is not None:
                cum_now = _output(total.get("output_tokens"))
                if prior_cumulative is None:
                    if bucket["has_start"]:
                        # session start evidence: the counter baseline is zero
                        delta = cum_now
                    # else: truncated export — no trustworthy baseline, unknown
                elif cum_now < prior_cumulative:
                    delta = cum_now  # reset: restart the baseline, never negative
                else:
                    delta = cum_now - prior_cumulative
                prior_cumulative = cum_now
            elif isinstance(last, dict):
                snapshot = (last.get("input_tokens"), last.get("cached_input_tokens"),
                            last.get("output_tokens"))
                if snapshot == prior_snapshot:
                    delta = 0  # duplicated usage snapshot: never counted twice
                else:
                    delta = _output(last.get("output_tokens"))
                prior_snapshot = snapshot
            if in_window:
                if delta is None:
                    output_complete = False
                else:
                    output_total += delta
        turns += len(completed_turns)

    source["turns"] = turns
    if output_complete:
        source["output_tokens"] = output_total
    else:
        source["output_tokens"] = None
        source["output_coverage"] = "partial"
        source["partial_output_tokens"] = output_total
        source["reason"] = ("missing cumulative baseline without session-start evidence "
                            "or unreported output: never assumed zero")
    if truncated:
        source["status"] = "truncated"
        source["reason"] = (source.get("reason") or "") + (
            f" rollout file cap {MAX_ROLLOUT_FILES} reached; most recent files kept").strip()
    elif malformed:
        source["status"] = "partial"
        source["reason"] = (source.get("reason") or "") + (
            f" {malformed} malformed or unreadable entries skipped").strip()
    if not saw_usage and turns == 0 and not truncated and not malformed:
        source["status"] = "empty"
    return source


def scan_opencode_deepseek(db_path: Path, start_ms: float, end_ms: float,
                           session_ids: set[str]) -> dict[str, Any]:
    """Completed deepseek user turns and output for verified sessions only.

    The SQL filters by session id and window before any payload is selected,
    so foreign rows are never read. Assistant rows group by session/parent
    into user turns; only groups with a terminal finish count as turns."""
    source: dict[str, Any] = {"name": "opencode-deepseek", "family": "deepseek",
                              "turns": 0, "output_tokens": 0, "status": "ok",
                              "detail": "one user-turn group (session+parent) with a terminal "
                                        "finish is one completed turn; tool steps contribute "
                                        "output but never separate turns"}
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
    try:
        uri = db_path.resolve().as_uri() + "?mode=ro"
        placeholders = ",".join("?" for _ in session_ids)
        with closing(sqlite3.connect(uri, uri=True)) as conn:
            rows = conn.execute(
                f"SELECT m.time_created, m.data FROM message AS m "
                f"WHERE m.time_created >= ? AND m.time_created < ? "
                f"AND m.session_id IN ({placeholders}) "
                f"ORDER BY m.time_created, m.rowid LIMIT ?",
                (int(start_ms), int(end_ms), *sorted(session_ids), MAX_ROWS + 1)).fetchall()
    except Exception as exc:
        return {**source, "status": "unreadable", "turns": None, "output_tokens": None,
                "reason": f"database read failed: {type(exc).__name__}"}
    if len(rows) > MAX_ROWS:
        truncated = True
        rows = rows[:MAX_ROWS]
    for ts_ms, raw in rows:
        try:
            data = json.loads(raw)
        except (ValueError, TypeError):
            malformed += 1
            continue
        if not isinstance(data, dict):
            malformed += 1
            continue
        if data.get("role") != "assistant":
            continue
        model = str(data.get("modelID") or "")
        if not model.startswith("deepseek"):
            continue  # unknown or other-family model: never counted here
        parent = data.get("parentID")
        group_key = (parent if isinstance(parent, str) and parent else f"ungrouped:{ts_ms}:{len(groups)}")
        group = groups.setdefault(group_key, {"terminal": False})
        finish = data.get("finish")
        if isinstance(finish, str) and finish in _TERMINAL_FINISH:
            group["terminal"] = True
        tokens = data.get("tokens")
        reported = _output(tokens.get("output")) if isinstance(tokens, dict) else None
        if reported is None:
            output_complete = False
        else:
            output_total += reported
    source["turns"] = sum(1 for group in groups.values() if group["terminal"])
    if output_complete:
        source["output_tokens"] = output_total
        source["output_coverage"] = "complete"
    else:
        source["output_tokens"] = None
        source["output_coverage"] = "partial"
        source["partial_output_tokens"] = output_total
    if truncated:
        source["status"] = "truncated"
        source["reason"] = f"row cap {MAX_ROWS} reached; evidence is truncated partial"
    elif malformed:
        source["status"] = "partial"
        source["reason"] = f"{malformed} malformed rows skipped"
    if not groups and not truncated and not malformed:
        source["status"] = "empty"
        if output_complete:
            source["output_tokens"] = 0
    return source


def scan_devin_routing(paths: list[Path], start_ms: float, end_ms: float,
                       session_ids: set[str]) -> dict[str, Any]:
    """Durable headless Devin runs from per-project routing logs.

    Runs are deduplicated by decision id and reported as runs — never as
    comparable provider turns, so the turn metric stays unknown. Output
    tokens count only when positively reported. Only ``worker == "devin"``
    outcome rows are Devin runs; OpenCode headless outcomes are excluded so
    overlapping records never count twice."""
    source: dict[str, Any] = {"name": "devin-routing", "family": "devin",
                              "turns": None, "output_tokens": 0, "runs": 0, "status": "ok",
                              "detail": "one deduplicated outcome row is one headless run; "
                                        "runs are not comparable provider turns",
                              "turn_reason": "headless runs are not comparable to completed provider turns"}
    if not paths:
        return {**source, "status": "missing", "output_tokens": None, "runs": None,
                "reason": "no verified in-scope routing log source"}
    seen: set[str] = set()
    runs = 0
    output_total = 0
    output_complete = True
    malformed = 0
    read_any = False
    for path in list(paths)[:MAX_ROUTING_FILES]:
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
                    key = decision if isinstance(decision, str) and decision else f"{session}:{ms}"
                    if key in seen:
                        continue  # copied or overlapping record: never counted twice
                    seen.add(key)
                    runs += 1
                    tokens = row.get("tokens")
                    reported = _output(tokens.get("output")) if isinstance(tokens, dict) else None
                    if reported is None:
                        output_complete = False
                    else:
                        output_total += reported
        except OSError:
            malformed += 1
    if not read_any:
        return {**source, "status": "missing", "output_tokens": None, "runs": None,
                "reason": "no readable verified routing log"}
    source["runs"] = runs
    if output_complete:
        source["output_tokens"] = output_total
    else:
        source["output_tokens"] = None
        source["output_coverage"] = "partial"
        source["partial_output_tokens"] = output_total
    if runs == 0 and not malformed:
        source["status"] = "empty"
    elif malformed:
        source["status"] = "partial"
        source["reason"] = f"{malformed} malformed rows skipped"
    return source


def unknown_source(name: str, family: str, reason: str) -> dict[str, Any]:
    return {"name": name, "family": family, "turns": None, "output_tokens": None,
            "status": "unknown", "reason": reason}


def measure(*, now: dt.datetime | None = None, tz=None,
            codex_sessions_dir: Path | None = None,
            opencode_db_path: Path | None = None,
            routing_paths: list[Path] | None = None,
            members: list[dict[str, Any]] | None = None,
            session_ids: set[str] | None = None,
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

    if scope is not None and session_ids is None:
        session_ids = set().union(*scope.values()) if scope else set()
    scope_trusted = session_ids is not None
    if session_ids is None:
        session_ids = {str(m.get("session_id")) for m in (members or [])
                       if isinstance(m, dict) and isinstance(m.get("session_id"), str)
                       and m.get("session_id")}
    scoped = bool(session_ids)

    sources: list[dict[str, Any]] = []
    if not scoped:
        for name, family in (("codex-rollouts", "codex"), ("opencode-deepseek", "deepseek"),
                             ("devin-routing", "devin")):
            sources.append(unknown_source(name, family, _NO_SCOPE))
    else:
        try:
            sources.append(scan_codex_rollouts(Path(codex_sessions_dir), start_ms, end_ms, session_ids))
        except Exception as exc:
            sources.append(unknown_source("codex-rollouts", "codex",
                                          f"adapter failed closed: {type(exc).__name__}"))
        try:
            sources.append(scan_opencode_deepseek(Path(opencode_db_path), start_ms, end_ms, session_ids))
        except Exception as exc:
            sources.append(unknown_source("opencode-deepseek", "deepseek",
                                          f"adapter failed closed: {type(exc).__name__}"))
        try:
            sources.append(scan_devin_routing([Path(p) for p in (routing_paths or [])],
                                              start_ms, end_ms, session_ids))
        except Exception as exc:
            sources.append(unknown_source("devin-routing", "devin",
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
    if scoped and not scope_trusted:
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
            "session_count": len(session_ids),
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
