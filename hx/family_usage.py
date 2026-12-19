"""Daily model-family work split measurement (read-only, measurement only).

Measures the creator's target daily split — Claude 20%, Codex 20%, Devin plus
DeepSeek 60% — from durable timestamped provider evidence, so the lead can
see whether Claude/Codex do all the work. This module never warns, enforces,
routes or changes any decision: it aggregates and reports, with honest
coverage — unknown is never presented as zero.

Comparable turn definition (documented, per source granularity):
- Codex: one ``token_count`` event in a rollout is one completed turn — the
  rollout's own per-turn accounting event, never an assistant-message or
  tool-step guess. Output tokens come only from reported usage fields:
  ``last_token_usage.output_tokens`` per event when present, else deltas of
  the cumulative ``total_token_usage.output_tokens`` with the prior event as
  baseline; a counter reset (negative delta) makes output unknown rather than
  negative. Reasoning tokens are part of output, never added again.
- DeepSeek (OpenCode): one assistant message row in the read-only SQLite
  database for a model whose id starts with ``deepseek`` is one completed
  provider turn — the finest durable granularity the schema records. Output
  tokens only when the row actually reports ``tokens.output``; input, cache
  and context are never output.
- Claude: the tracked base has no durable timestamped per-turn daily evidence
  (the statusline percentage is a context window reading, not daily output),
  so both metrics report unknown with the reason — never a guess.
- Devin: one-off result/run observations lack durable timestamped daily
  attribution in the tracked base, so both metrics report unknown.

Devin and DeepSeek stay separately visible inside the combined 60% group.
"""
from __future__ import annotations

import datetime as dt
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

from hx import usage

VERSION = 1
MAX_ROLLOUT_FILES = 512
MAX_FILE_BYTES = 64 * 1024 * 1024
MAX_ROWS = 100000

TARGETS = {"claude": 0.2, "codex": 0.2, "devin_deepseek": 0.6}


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


def day_window(now: dt.datetime, tz) -> tuple[dt.datetime, dt.datetime]:
    """The local-calendar day containing *now* in timezone *tz*: start
    inclusive, end exclusive."""
    local = now.astimezone(tz)
    start = dt.datetime(local.year, local.month, local.day, tzinfo=tz)
    return start, start + dt.timedelta(days=1)


def _output(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not isinstance(value, int):
        return None
    if value < 0:
        return None
    return value


def scan_codex_rollouts(sessions_dir: Path, start_ms: float, end_ms: float) -> dict[str, Any]:
    """Completed turns and output tokens from rollout token_count events."""
    source: dict[str, Any] = {"name": "codex-rollouts", "family": "codex",
                              "turns": 0, "output_tokens": 0, "status": "ok",
                              "detail": "one token_count event is one completed turn"}
    try:
        if not sessions_dir.exists():
            return {**source, "status": "missing", "turns": None, "output_tokens": None,
                    "reason": "sessions directory not found"}
        if not sessions_dir.is_dir():
            return {**source, "status": "unreadable", "turns": None, "output_tokens": None,
                    "reason": "sessions path is not a directory"}
        files = sorted(sessions_dir.rglob("*.jsonl"))[:MAX_ROLLOUT_FILES]
    except OSError as exc:
        return {**source, "status": "unreadable", "turns": None, "output_tokens": None,
                "reason": f"enumeration failed: {type(exc).__name__}"}
    if not files:
        return {**source, "status": "empty", "turns": 0, "output_tokens": 0,
                "reason": "readable scope with no rollout files"}
    # Parse every token_count event per file first: cumulative counters are
    # per-rollout sequences, so the prior-baseline conversion must see the
    # events before the window too. Only in-window events count as turns.
    per_file: list[list[tuple[float, dict]]] = []
    malformed = 0
    for path in files:
        try:
            if path.stat().st_size > MAX_FILE_BYTES:
                malformed += 1
                continue
            file_events: list[tuple[float, dict]] = []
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
                    payload = row.get("payload") if isinstance(row, dict) else None
                    if not isinstance(payload, dict) or payload.get("type") != "token_count":
                        continue
                    stamp = _instant(row.get("timestamp"))
                    if stamp is None:
                        continue
                    file_events.append((stamp.timestamp() * 1000, payload))
            file_events.sort(key=lambda item: item[0])
            if file_events:
                per_file.append(file_events)
        except OSError:
            malformed += 1
    events: list[tuple[float, dict]] = []
    output_total = 0
    output_known = True
    cumulative_mode = False
    for file_events in per_file:
        prior_cumulative: int | None = None
        for ms, payload in file_events:
            in_window = start_ms <= ms < end_ms
            info = payload.get("info") if isinstance(payload.get("info"), dict) else {}
            last = info.get("last_token_usage") if isinstance(info, dict) else None
            total = info.get("total_token_usage") if isinstance(info, dict) else None
            delta: int | None = None
            if isinstance(last, dict):
                delta = _output(last.get("output_tokens"))
                if isinstance(total, dict):
                    cum_now = _output(total.get("output_tokens"))
                    if cum_now is not None:
                        prior_cumulative = cum_now
            elif isinstance(total, dict):
                cumulative_mode = True
                cum_now = _output(total.get("output_tokens"))
                if cum_now is None:
                    delta = None
                elif prior_cumulative is None:
                    # first event of the rollout file: rollout files start at
                    # session start, so the counter baseline is zero and the
                    # first reading is its own delta (documented granularity)
                    delta = cum_now
                elif cum_now < prior_cumulative:
                    delta = cum_now  # counter reset: restart the baseline, never negative
                else:
                    delta = cum_now - prior_cumulative
                if cum_now is not None:
                    prior_cumulative = cum_now
            if in_window:
                events.append((ms, payload))
                if delta is None:
                    output_known = False
                else:
                    output_total += delta
    turns = len(events)
    result = dict(source)
    result["turns"] = turns
    result["output_tokens"] = output_total if (events and output_known) or not events else None
    if not events:
        result["output_tokens"] = 0
    elif not output_known:
        result["output_tokens"] = None
        result["output_coverage"] = "partial"
    if cumulative_mode:
        result["detail"] += "; cumulative counters converted to deltas in event order"
    if malformed:
        result["status"] = "partial"
        result["reason"] = f"{malformed} malformed or unreadable entries skipped"
    return result


def scan_opencode_deepseek(db_path: Path, start_ms: float, end_ms: float) -> dict[str, Any]:
    """Assistant turns for deepseek-mapped models only, read-only, bounded."""
    source: dict[str, Any] = {"name": "opencode-deepseek", "family": "deepseek",
                              "turns": 0, "output_tokens": 0, "status": "ok",
                              "detail": "one assistant message row for a deepseek-mapped model "
                                        "is one completed provider turn"}
    try:
        if not db_path.exists():
            return {**source, "status": "missing", "turns": None, "output_tokens": None,
                    "reason": "opencode.db not found"}
    except OSError:
        return {**source, "status": "unreadable", "turns": None, "output_tokens": None,
                "reason": "opencode.db stat failed"}
    turns = 0
    output_total = 0
    output_complete = True
    try:
        uri = db_path.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as conn:
            rows = conn.execute(
                "SELECT m.time_created, m.data FROM message AS m "
                "WHERE m.time_created >= :start AND m.time_created < :end "
                "ORDER BY m.time_created, m.rowid LIMIT :cap",
                {"start": int(start_ms), "end": int(end_ms), "cap": MAX_ROWS})
            for ts_ms, raw in rows:
                try:
                    data = json.loads(raw)
                except (ValueError, TypeError):
                    continue
                if not isinstance(data, dict) or data.get("role") != "assistant":
                    continue
                model = str(data.get("modelID") or "")
                if not model.startswith("deepseek"):
                    continue
                turns += 1
                tokens = data.get("tokens")
                reported = None
                if isinstance(tokens, dict):
                    reported = _output(tokens.get("output"))
                if reported is None:
                    output_complete = False
                else:
                    output_total += reported
    except Exception as exc:
        return {**source, "status": "unreadable", "turns": None, "output_tokens": None,
                "reason": f"database read failed: {type(exc).__name__}"}
    source["turns"] = turns
    if output_complete:
        source["output_tokens"] = output_total
        source["output_coverage"] = "complete"
    else:
        source["output_tokens"] = None
        source["output_coverage"] = "partial"
        source["partial_output_tokens"] = output_total
    if turns == 0:
        source["status"] = "empty"
        if output_complete:
            source["output_tokens"] = 0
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
            policy: dict[str, Any] | None = None) -> dict[str, Any]:
    """The daily split measurement. Pure and read-only: every source is
    injectable, bounded, and fails closed per source."""
    now = now or dt.datetime.now(dt.timezone.utc)
    if tz is None:
        tz = dt.timezone.utc
    start, end = day_window(now, tz)
    start_ms, end_ms = start.timestamp() * 1000, end.timestamp() * 1000
    if policy is None:
        try:
            policy = usage.load_policy()
        except Exception:
            policy = {}
    if codex_sessions_dir is None:
        codex_sessions_dir = usage.default_codex_sessions_dir()
    if opencode_db_path is None:
        opencode_db_path = usage.default_opencode_db_path()

    sources: list[dict[str, Any]] = []
    try:
        sources.append(scan_codex_rollouts(Path(codex_sessions_dir), start_ms, end_ms))
    except Exception as exc:
        sources.append(unknown_source("codex-rollouts", "codex",
                                      f"adapter failed closed: {type(exc).__name__}"))
    try:
        sources.append(scan_opencode_deepseek(Path(opencode_db_path), start_ms, end_ms))
    except Exception as exc:
        sources.append(unknown_source("opencode-deepseek", "deepseek",
                                      f"adapter failed closed: {type(exc).__name__}"))
    sources.append(unknown_source(
        "claude-sessions", "claude",
        "no durable timestamped per-turn daily evidence in the tracked base; "
        "the statusline reading is a context window percentage, not daily output"))
    sources.append(unknown_source(
        "devin-results", "devin",
        "no durable timestamped daily attribution of one-off results/turns in the tracked base"))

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
    combined: dict[str, Any] = {
        "detail": {"devin": devin_part, "deepseek": deepseek_part},
    }
    dd_sources = [s for s in sources if s["family"] in {"devin", "deepseek"}]
    if all(isinstance(s["turns"], int) for s in dd_sources):
        combined["turns"] = sum(s["turns"] for s in dd_sources)
    else:
        combined["turns"] = None
    if all(isinstance(s["output_tokens"], int) for s in dd_sources):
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
    return {
        "v": VERSION,
        "window": {
            "day": start.date().isoformat(),
            "timezone": str(tz),
            "start": start.isoformat(),
            "end": end.isoformat(),
            "start_inclusive": True,
            "end_exclusive": True,
        },
        "as_of": now.astimezone(dt.timezone.utc).isoformat(),
        "targets": dict(TARGETS),
        "families": families,
        "sources": sources,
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
                lines.append(f"    {sub}: turns {metric(part.get('turns'))}, "
                             f"output tokens {metric(part.get('output_tokens'))}")
    coverage = shares.get("completeness")
    if coverage and coverage != "complete":
        lines.append(f"  coverage {coverage}: unknown metrics are unknown, never zero")
    for source in split.get("sources") or []:
        if source.get("status") not in (None, "ok", "empty"):
            lines.append(f"  source {source.get('name')}: {source.get('status')}"
                         + (f" — {source['reason']}" if source.get("reason") else ""))
    return "\n".join(lines)
