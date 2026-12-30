
from __future__ import annotations

import datetime
import json
import math
import os
import re
import sqlite3
import shutil
import signal
import subprocess
import sys
import threading
import time
from contextlib import closing
from pathlib import Path
from typing import Any

from hx import devin, host, opencode_db, opencode_go, paths
from hx.host import TEAM_AGENT

READY = frozenset({"idle", "done"})
_AGENTS_UNSET = object()
_CLAUDE_STATUS_SCAN_LIMIT = 2048
_CODEX_LOOKBACK_DAYS = 30
_CODEX_SCAN_LIMIT = 8192
_CODEX_TAIL_BYTES = 4 * 1024 * 1024
_CODEX_FIRST_TAIL_BYTES = 64 * 1024


def _repo_root() -> Path:
    return paths.package_root()


def _env_path(var: str, default: Path) -> Path:
    value = os.environ.get(var)
    return Path(value) if value else default


def default_policy_path() -> Path:
    return _env_path("HX_POLICY_PATH", _repo_root() / "policy.json")


def default_opencode_db_path() -> Path:
    return _env_path("HX_OPENCODE_DB", Path.home() / ".local" / "share" / "opencode" / "opencode.db")


def default_codex_sessions_dir() -> Path:
    return _env_path("HX_CODEX_SESSIONS_DIR", Path.home() / ".codex" / "sessions")


def _claude_state_dir() -> Path:
    env = os.environ.get("HX_STATE_DIR")
    if env:
        return Path(env)
    return Path.home() / ".herdr-team" / "state"


def _safe_session_id(session_id: Any) -> str:
    text = str(session_id or "").strip()
    if not text:
        return "unknown"
    return re.sub(r"[^A-Za-z0-9_.-]", "_", text)[-80:]


def _lead_session_id(prefix: str) -> str | None:
    try:
        from hx import ledger as ledger_mod

        leases_path = ledger_mod.default_leases_path()
        if not leases_path.exists():
            return None
        data = json.loads(leases_path.read_text(encoding="utf-8"))
        sessions = data.get("sessions", {})
        entry = sessions.get(f"{prefix}claude")
        if entry is None and isinstance(sessions, dict):
            for value in sessions.values():
                if isinstance(value, dict) and value.get("agent") == f"{prefix}claude":
                    entry = value
                    break
        if isinstance(entry, dict):
            session_id = entry.get("session_id")
            return str(session_id) if session_id else None
    except Exception:
        return None
    return None


def resolve_claude_status_path(policy: dict[str, Any]) -> Path:
    env = os.environ.get("HX_CLAUDE_STATUS")
    if env:
        return Path(env)

    state_dir = _claude_state_dir()
    prefix = team_prefix(policy)
    session_id = _lead_session_id(str(prefix))
    if session_id:
        candidate = state_dir / f"claude-status-{_safe_session_id(session_id)}.json"
        if candidate.exists():
            return candidate
    aggregate = state_dir / "claude-status.json"
    newest = aggregate
    newest_mtime = float("-inf")
    try:
        with os.scandir(state_dir) as entries:
            for count, entry in enumerate(entries):
                if count >= _CLAUDE_STATUS_SCAN_LIMIT:
                    return aggregate
                if entry.name.startswith("claude-status-") and entry.name.endswith(".json"):
                    try:
                        mtime = entry.stat().st_mtime
                    except OSError:
                        continue
                    if mtime > newest_mtime:
                        newest, newest_mtime = Path(entry.path), mtime
    except OSError:
        return aggregate
    return newest


def _utcnow() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def free_memory_gb() -> float | None:
    """Physical memory available right now, in GiB, or None when unreadable.

    Admission uses this only to decide whether a second heavy unit is safe;
    an unknown reading keeps the conservative single-heavy cap.
    """
    if sys.platform.startswith("win"):
        try:
            import ctypes

            class _MemoryStatusEx(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            status = _MemoryStatusEx()
            status.dwLength = ctypes.sizeof(_MemoryStatusEx)
            if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return None
            return float(status.ullAvailPhys) / (1024 ** 3)
        except Exception:
            return None
    if sys.platform.startswith("linux"):
        try:
            with open("/proc/meminfo", "r", encoding="utf-8") as fh:
                for line in fh:
                    if line.startswith("MemAvailable:"):
                        return int(line.split()[1]) / (1024 ** 2)
        except (OSError, ValueError):
            return None
    return None


def memory_summary() -> dict[str, Any]:
    free = free_memory_gb()
    return {
        "tag": "measured" if free is not None else "unknown",
        "free_gb": None if free is None else round(free, 2),
        "source": (
            "GlobalMemoryStatusEx"
            if sys.platform.startswith("win")
            else "MemAvailable"
            if sys.platform.startswith("linux")
            else "unavailable"
        ),
    }


def load_policy(path: Path | None = None) -> dict[str, Any]:
    if path is None:
        path = default_policy_path()
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def _window_deltas() -> dict[str, datetime.timedelta]:
    return {
        "5h": datetime.timedelta(hours=5),
        "7d": datetime.timedelta(days=7),
        "30d": datetime.timedelta(days=30),
    }


def _month_start(now: datetime.datetime) -> datetime.datetime:
    """The OpenCode Go monthly allowance resets at the start of the month."""
    return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def _window_start(name: str, now: datetime.datetime) -> datetime.datetime:
    """Start of a usage window: 5h and 7d roll; the monthly 30d window is calendar."""
    if name == "30d":
        return _month_start(now)
    return now - _window_deltas()[name]


# A dashboard percentage is a point-in-time snapshot of a rolling window. It
MAX_DASHBOARD_AGE = datetime.timedelta(hours=24)


def _dashboard_reading(
    policy: dict[str, Any], now: datetime.datetime, deltas: dict[str, datetime.timedelta]
) -> dict[str, Any] | None:
    """The user's last OpenCode dashboard reading, if it is still fresh enough.

    A reading of window W is only a calibration point. The local spend is a
    rolling sum, so a reading older than MAX_DASHBOARD_AGE is ignored rather
    than added on top of later spend; otherwise the old baseline would keep
    inflating a window after its spend had rolled out.
    """
    raw = policy.get("opencode_pool", {}).get("dashboard")
    if not isinstance(raw, dict) or not raw.get("at"):
        return None
    at = datetime.datetime.fromisoformat(str(raw["at"]).replace("Z", "+00:00"))
    if at.tzinfo is None:
        at = at.replace(tzinfo=datetime.timezone.utc)
    if at > now or now - at > MAX_DASHBOARD_AGE:
        return None
    used = {
        name: float(pct)
        for name, pct in (raw.get("used_percent") or {}).items()
        if name in deltas and at >= _window_start(name, now)
    }
    if not used:
        return None
    return {"at": at.isoformat(), "at_ms": int(at.timestamp() * 1000), "used_percent": used}


def _is_error_message(finish: str | None, error: Any) -> str | None:
    if finish == "error" or error:
        if isinstance(error, dict):
            text = error.get("message") or error.get("text") or json.dumps(error)
        elif isinstance(error, str):
            text = error
        else:
            text = "error"
        return text
    return None


def _ladder_models(policy: dict[str, Any]) -> list[str]:
    ladders = policy.get("ladders", {})
    order = ["economy", "default", "strong"]
    seen: set[str] = set()
    result: list[str] = []
    for tier in order:
        for m in ladders.get(tier, []):
            if m not in seen:
                seen.add(m)
                result.append(m)
    return result


def opencode_usage(
    policy: dict[str, Any],
    db_path: Path | None = None,
    now: datetime.datetime | None = None,
) -> dict[str, Any]:
    now = now or _utcnow()
    local = _local_opencode_usage(policy, db_path, now)
    auth_path = _env_path("HX_OPENCODE_AUTH", (db_path or default_opencode_db_path()).with_name("auth.json"))
    windows = opencode_go.fetch_usage(auth_path)
    if windows is None:
        return local
    result = {**local, "tag": "measured", "sample_age_seconds": 0,
              "sampled_at": now.isoformat(), "source": opencode_go.ENDPOINT,
              "pool": {"tag": "measured", "source": opencode_go.ENDPOINT, "windows": windows},
              "models_tag": local["tag"], "local_estimate": local["pool"],
              "available": all(w["utilisation"] < policy.get("thresholds", {}).get("pool_soft_limit", .85)
                               for w in windows.values())}
    result.pop("error", None)
    return result


def _local_opencode_usage(
    policy: dict[str, Any],
    db_path: Path | None = None,
    now: datetime.datetime | None = None,
) -> dict[str, Any]:
    if db_path is None:
        db_path = default_opencode_db_path()
        scan_paths = opencode_db.all_db_paths(db_path)
    else:
        scan_paths = [Path(db_path)]
    if now is None:
        now = _utcnow()

    plan_name = policy.get("active_plan", "go")
    caps = policy.get("opencode_pool", {}).get(plan_name, {})
    deltas = _window_deltas()
    windows = {name: {"spend": 0.0, "cap": caps.get(name),
                      "remaining": None, "utilisation": None} for name in deltas}

    model_state: dict[str, Any] = {
        m: {
            "windows": {name: {"spend": 0.0} for name in deltas},
            "last_error": None,
            "newest_ms": 0,
        }
        for m in _ladder_models(policy)
    }

    def unknown(error: str) -> dict[str, Any]:
        return {"tag": "unknown", "sample_age_seconds": None, "plan": plan_name,
                "db_path": str(db_path), "db_paths": [str(path) for path in scan_paths],
                "pool": {"tag": "unknown", "windows": windows},
                "models": model_state, "available": "unknown", "error": error}

    existing_paths = [path for path in scan_paths if path.exists()]
    if not existing_paths:
        return unknown("opencode.db not found")

    window_starts = {name: int(_window_start(name, now).timestamp() * 1000) for name in deltas}
    cutoff_ms = min(window_starts.values())
    now_ms = now.timestamp() * 1000
    error_cutoff_ms = now_ms - 24 * 3600 * 1000
    reading = _dashboard_reading(policy, now, deltas)
    spend_since_reading = {name: 0.0 for name in deltas}
    newest_overall_ms = 0

    rows: list[tuple[Any, ...]] = []
    read_errors: list[str] = []
    sequence = 0
    for scan_path in existing_paths:
        try:
            with closing(sqlite3.connect(scan_path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
                source = "message AS m"
                session_index = conn.execute(
                    "SELECT 1 FROM pragma_index_list('message') WHERE name = 'message_session_time_created_id_idx'"
                ).fetchone()
                if session_index:
                    # The index starts with session_id. Enumerate keys from the
                    # covering index, then seek directly to each session's window.
                    source = ("(SELECT DISTINCT session_id FROM message) AS s "
                              "CROSS JOIN message AS m ON m.session_id IS s.session_id")
                cursor = conn.execute(
                    f"""
                    SELECT m.time_created, json_extract(m.data, '$.modelID'), json_quote(json_extract(m.data, '$.cost')),
                           CASE WHEN m.time_created >= :error_cutoff THEN json_extract(m.data, '$.finish') END,
                           CASE WHEN m.time_created >= :error_cutoff THEN json_quote(json_extract(m.data, '$.error')) END
                    FROM {source}
                    WHERE m.time_created BETWEEN :cutoff AND :now
                      AND json_extract(m.data, '$.role') = 'assistant'
                    ORDER BY m.time_created, m.rowid
                    """,
                    {"error_cutoff": error_cutoff_ms, "cutoff": cutoff_ms, "now": int(now_ms)},
                )
                for row in cursor:
                    sequence += 1
                    rows.append((*row, sequence))
        except Exception as exc:
            read_errors.append(f"{scan_path}: {exc}")
    if read_errors:
        return unknown("database read failed: " + "; ".join(read_errors))

    rows.sort(key=lambda row: (row[0], row[-1]))
    for ts_ms, model_id, raw_cost, finish, raw_error, _sequence in rows:
        # Preserve Python's float rounding and ordered accumulation.
        try:
            cost = float((json.loads(raw_cost) if raw_cost is not None else None) or 0.0)
        except (TypeError, ValueError):
            return unknown("database read failed: invalid assistant message cost")
        if not math.isfinite(cost) or cost < 0:
            return unknown("database read failed: invalid assistant message cost")
        model_id = model_id or "unknown-model"
        state = model_state.setdefault(model_id, {
            "windows": {name: {"spend": 0.0} for name in deltas},
            "last_error": None, "newest_ms": 0})
        state["newest_ms"] = max(state["newest_ms"], ts_ms)
        newest_overall_ms = max(newest_overall_ms, ts_ms)
        error_text = _is_error_message(finish, json.loads(raw_error) if raw_error is not None else None)
        if error_text:
            state["last_error"] = {"text": error_text,
                "age_seconds": int((now_ms - ts_ms) / 1000)}
        for name, start in window_starts.items():
            if ts_ms >= start:
                windows[name]["spend"] += cost
                state["windows"][name]["spend"] += cost
        if reading and ts_ms >= reading["at_ms"]:
            for name in spend_since_reading:
                spend_since_reading[name] += cost

    for win in windows.values():
        cap = win["cap"]
        if not isinstance(cap, (float, int)) or not math.isfinite(cap) or cap <= 0:
            return unknown("missing or invalid shared pool caps for plan " + plan_name)
        name = next(k for k, v in windows.items() if v is win)
        if reading and name in reading["used_percent"]:
            # The dashboard is ground truth; local spend only adds what happened after the reading.
            win["spend"] = cap * reading["used_percent"][name] / 100.0 + spend_since_reading[name]
            win["calibrated_at"] = reading["at"]
        win["remaining"] = max(0.0, cap - win["spend"])
        win["utilisation"] = win["spend"] / cap

    soft_limit = policy.get("thresholds", {}).get("pool_soft_limit", 0.85)
    available = all(
        win["utilisation"] < soft_limit
        for win in windows.values()
    )

    return {
        "tag": "estimated",
        "sample_age_seconds": 0,
        "sampled_at": now.isoformat(),
        "newest_message_age_seconds": int((now_ms - newest_overall_ms) / 1000) if newest_overall_ms else None,
        "plan": plan_name,
        "db_path": str(db_path),
        "db_paths": [str(path) for path in existing_paths],
        "pool": {"tag": "estimated", "windows": windows},
        "models": model_state,
        "available": available,
    }


def _codex_rollouts_newest_first(sessions_dir: Path, today: datetime.date) -> list[Path] | None:
    recent_dirs = [sessions_dir]
    for days_ago in range(_CODEX_LOOKBACK_DAYS):
        day = today - datetime.timedelta(days=days_ago)
        recent_dirs.extend((sessions_dir / day.strftime("%Y/%m/%d"), sessions_dir / day.strftime("%Y%m%d")))

    found: list[tuple[float, Path]] = []
    remaining = _CODEX_SCAN_LIMIT
    for directory in recent_dirs:
        try:
            with os.scandir(directory) as entries:
                for entry in entries:
                    if remaining == 0:
                        return None
                    remaining -= 1
                    if not entry.name.endswith(".jsonl"):
                        continue
                    try:
                        mtime = entry.stat().st_mtime
                        if entry.is_file():
                            found.append((mtime, Path(entry.path)))
                    except OSError:
                        continue
        except OSError:
            continue
    found.sort(key=lambda item: item[0], reverse=True)
    return [path for _, path in found]


def _parse_iso_timestamp(ts: str) -> datetime.datetime | None:
    try:
        return datetime.datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return None


def _reset_instant(value: Any) -> datetime.datetime | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        try:
            return datetime.datetime.fromtimestamp(float(value), datetime.timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(value, str):
        parsed = _parse_iso_timestamp(value)
        if parsed is not None and parsed.tzinfo is not None and parsed.utcoffset() is not None:
            return parsed
    return None


def _codex_window_state(
    window: dict[str, Any],
    sample_ts: datetime.datetime | None,
    now: datetime.datetime,
) -> tuple[str, str | None]:
    if (sample_ts is None or sample_ts.tzinfo is None or sample_ts.utcoffset() is None
            or sample_ts > now):
        return "unknown", "missing or uncertain token_count timestamp"
    minutes = window.get("window_minutes")
    if isinstance(minutes, bool) or not isinstance(minutes, (int, float)) or minutes <= 0:
        return "unknown", "missing or uncertain window length"
    reset = _reset_instant(window.get("resets_at"))
    if reset is None:
        return "unknown", "missing or uncertain window reset timestamp"
    start = reset - datetime.timedelta(minutes=float(minutes))
    if not start <= sample_ts < reset or now < start:
        return "unknown", "window reset or sample timestamp is outside its window"
    if now >= reset:
        return "stale", "window reset has passed; reading is old"
    return "current", None


CODEX_WEEKLY_MINUTES = 7 * 24 * 60


def codex_weekly_window(limits: dict[str, Any]) -> dict[str, Any] | None:
    primary, secondary = limits.get("primary"), limits.get("secondary")
    if primary is None:
        window = secondary
    elif secondary is None:
        window = primary
    else:
        return None
    if isinstance(window, dict) and window.get("window_minutes") == CODEX_WEEKLY_MINUTES:
        return window
    return None


def _codex_token_count_sample(
    rollout: Path,
) -> tuple[dict[str, Any] | None, datetime.datetime | None, str | None]:
    # The last reading is nearly always close to the end; read the long tail only without one.
    result = _codex_tail_sample(rollout, min(_CODEX_FIRST_TAIL_BYTES, _CODEX_TAIL_BYTES))
    if result[2] is None and result[1] is None and _CODEX_FIRST_TAIL_BYTES < _CODEX_TAIL_BYTES:
        return _codex_tail_sample(rollout, _CODEX_TAIL_BYTES)
    return result


def _codex_tail_sample(
    rollout: Path,
    tail_bytes: int,
) -> tuple[dict[str, Any] | None, datetime.datetime | None, str | None]:
    last_token_count: dict[str, Any] | None = None
    last_sample_ts: datetime.datetime | None = None
    try:
        with open(rollout, "rb") as fh:
            start = max(0, fh.seek(0, os.SEEK_END) - tail_bytes)
            fh.seek(max(0, start - 1))
            tail = fh.read(tail_bytes + bool(start))
        if start:
            tail = tail.partition(b"\n")[2]
        for line in reversed(tail.splitlines()):
            try:
                event = json.loads(line)
            except (json.JSONDecodeError, UnicodeDecodeError):
                continue
            if not isinstance(event, dict) or event.get("type") != "event_msg":
                continue
            payload = event.get("payload")
            if not isinstance(payload, dict) or payload.get("type") != "token_count":
                continue
            if last_token_count is None:
                last_token_count = payload
            last_sample_ts = _parse_iso_timestamp(event.get("timestamp"))
            if last_sample_ts:
                break
    except Exception as exc:
        return None, None, f"Failed to read rollout: {exc}"
    return last_token_count, last_sample_ts, None


def _codex_usage_session_log(
    policy: dict[str, Any],
    sessions_dir: Path | None = None,
    now: datetime.datetime | None = None,
) -> dict[str, Any]:
    if sessions_dir is None:
        sessions_dir = default_codex_sessions_dir()
    if now is None:
        now = _utcnow()

    if not sessions_dir.exists():
        return {
            "tag": "unknown",
            "sample_age_seconds": None,
            "sessions_dir": str(sessions_dir),
            "rate_limits": None,
            "context": None,
            "available": "unknown",
            "error": "Codex sessions directory not found",
        }

    rollouts = _codex_rollouts_newest_first(sessions_dir, now.astimezone().date())
    if not rollouts:
        return {
            "tag": "unknown",
            "sample_age_seconds": None,
            "sessions_dir": str(sessions_dir),
            "rate_limits": None,
            "context": None,
            "available": "unknown",
            "error": "No Codex rollout JSONL found",
        }

    rollout: Path | None = None
    last_token_count: dict[str, Any] | None = None
    last_sample_ts: datetime.datetime | None = None
    read_error: tuple[Path, str] | None = None
    # Compare the readings, never the files: Windows leaves the modified time of a file
    # that a running session holds open hours behind its content.
    for candidate in rollouts:
        payload, sample_ts, error = _codex_token_count_sample(candidate)
        if error is not None:
            read_error = (candidate, error)
            continue
        if payload is None:
            continue
        if rollout is None or (sample_ts is not None
                               and (last_sample_ts is None or sample_ts > last_sample_ts)):
            rollout, last_token_count, last_sample_ts = candidate, payload, sample_ts

    if rollout is None or last_token_count is None:
        if read_error is not None:
            failed, error = read_error
            return {
                "tag": "unknown",
                "sample_age_seconds": None,
                "rollout": str(failed),
                "rate_limits": None,
                "context": None,
                "available": "unknown",
                "error": error,
            }
        return {
            "tag": "unknown",
            "sample_age_seconds": None,
            "rollout": str(rollouts[0]),
            "rate_limits": None,
            "context": None,
            "available": "unknown",
            "error": "No token_count event found",
        }

    valid_sample_ts = bool(
        last_sample_ts is not None and last_sample_ts.tzinfo is not None
        and last_sample_ts.utcoffset() is not None and last_sample_ts <= now
    )
    sample_age_seconds = (
        int((now - last_sample_ts).total_seconds()) if valid_sample_ts else None
    )
    sample_for_validation = last_sample_ts if valid_sample_ts else None

    info = last_token_count.get("info")
    if not isinstance(info, dict):
        info = {}
    last_usage = info.get("last_token_usage")
    if not isinstance(last_usage, dict):
        last_usage = {}
    raw_limits = last_token_count.get("rate_limits", {})
    if not isinstance(raw_limits, dict):
        raw_limits = {}
    rate_limits = dict(raw_limits)
    weekly = codex_weekly_window(rate_limits)
    for name in ("primary", "secondary"):
        if not isinstance(rate_limits.get(name), dict):
            rate_limits[name] = None
    context = {
        "input_tokens": last_usage.get("input_tokens"),
        "cached_input_tokens": last_usage.get("cached_input_tokens"),
        "output_tokens": last_usage.get("output_tokens"),
        "model_context_window": info.get("model_context_window"),
    }

    windows = (weekly,) if weekly is not None else (rate_limits["primary"], rate_limits["secondary"])
    percents = [(window or {}).get("used_percent") for window in windows]
    percent_valid = [
        isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value <= 100
        for value in percents
    ]
    states: dict[int, str] = {}
    problems: list[str] = []
    for index, window in enumerate(windows):
        if not isinstance(window, dict):
            continue
        state, problem = _codex_window_state(window, sample_for_validation, now)
        states[id(window)] = state
        if state != "current" and percent_valid[index]:
            window["tag"] = state
        if problem is not None and problem not in problems:
            problems.append(problem)

    window_current = [
        isinstance(window, dict) and states.get(id(window)) == "current"
        for window in windows
    ]
    complete = bool(windows) and all(percent_valid) and all(window_current)
    any_current = any(valid and current for valid, current in zip(percent_valid, window_current))
    any_stale = any(
        isinstance(window, dict) and states.get(id(window)) == "stale"
        for window in windows
    )
    soft_limit = policy.get("thresholds", {}).get("pool_soft_limit", 0.85)
    available = max(percents) < soft_limit * 100 if complete else "unknown"
    numeric = bool(windows) and all(percent_valid)
    tag = (
        "measured" if numeric and any_current
        else "stale" if numeric and any_stale
        else "unknown"
    )

    result = {
        "tag": tag,
        "sample_age_seconds": sample_age_seconds,
        "rollout": str(rollout),
        "rate_limits": rate_limits,
        "context": context,
        "available": available,
    }
    if problems:
        result["error"] = "; ".join(problems)
    return result



# The live Codex reading is local JSON-RPC against `codex app-server`; it spends no model tokens.
CODEX_LIVE_TIMEOUT_SECONDS = 8
CODEX_LIVE_CACHE_SECONDS = 300
CODEX_LIVE_FAILURE_SECONDS = 60
_CODEX_LIVE_CACHE = None
_CODEX_LIVE_FAILURE = None
_CODEX_LIVE_LOCK = threading.Lock()
_CODEX_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0


def clear_codex_live_cache():
    global _CODEX_LIVE_CACHE, _CODEX_LIVE_FAILURE
    with _CODEX_LIVE_LOCK:
        _CODEX_LIVE_CACHE = None
        _CODEX_LIVE_FAILURE = None


def _copy_json(value):
    return json.loads(json.dumps(value))


def _codex_live_paths():
    state = _claude_state_dir()
    return {
        "cache": state / "codex-live-usage.json",
        "failure": state / "codex-live-failure.json",
        "lock": state / "codex-live-usage.lock",
    }


def _write_live_json(path, payload):
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass


def _read_live_json(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _terminate_process_tree(proc):
    """End only the process tree rooted at the process this call started."""
    if proc.poll() is not None:
        return
    if sys.platform == "win32":
        try:
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=_CODEX_NO_WINDOW, timeout=5)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass


def _reap_process_tree(proc, seconds=2):
    try:
        proc.wait(seconds)
    except subprocess.TimeoutExpired:
        _terminate_process_tree(proc)
        try:
            proc.wait(2)
        except Exception:
            pass


def _codex_live_request(timeout=CODEX_LIVE_TIMEOUT_SECONDS):
    exe = shutil.which("codex.cmd") or shutil.which("codex.exe") or shutil.which("codex")
    if not exe:
        raise RuntimeError("codex is not installed")
    proc = subprocess.Popen(
        [exe, "app-server"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, text=True, encoding="utf-8", creationflags=_CODEX_NO_WINDOW,
        start_new_session=True)
    got, done = [], threading.Event()

    def send(obj):
        proc.stdin.write(json.dumps(obj) + "\n")
        proc.stdin.flush()

    def read():
        try:
            for line in proc.stdout:
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if obj.get("id") == 1:
                    send({"method": "initialized"})
                    send({"id": 2, "method": "account/rateLimits/read"})
                elif obj.get("id") == 2:
                    got.append(obj)
                    done.set()
                    return
        finally:
            done.set()

    threading.Thread(target=read, daemon=True).start()
    try:
        send({"id": 1, "method": "initialize", "params": {"clientInfo": {"name": "hx", "version": "1"}}})
        answered = done.wait(timeout)
        if not answered:
            raise RuntimeError("the Codex server did not answer")
    finally:
        try:
            proc.stdin.close()
        except Exception:
            pass
        _reap_process_tree(proc, 1 if done.is_set() else 0)
    limits = ((got[0].get("result") or {}).get("rateLimits") or {}) if got else {}
    if not isinstance(limits, dict) or not any(isinstance(limits.get(name), dict) for name in ("primary", "secondary")):
        raise RuntimeError("the Codex server gave no reading")
    return limits


def _live_window(raw):
    if not isinstance(raw, dict):
        return None
    used = raw.get("usedPercent", raw.get("used_percent"))
    minutes = raw.get("windowDurationMins", raw.get("window_minutes"))
    reset = raw.get("resetsAt", raw.get("resets_at"))
    if isinstance(used, bool) or not isinstance(used, (int, float)) or not 0 <= used <= 100:
        return None
    if isinstance(minutes, bool) or not isinstance(minutes, (int, float)) or minutes <= 0:
        return None
    return {"used_percent": float(used), "window_minutes": minutes, "resets_at": reset}


def _current_live_windows(windows, now):
    if not isinstance(windows, dict):
        return None
    checked = {}
    current = 0
    for name, win in windows.items():
        if not isinstance(win, dict):
            continue
        win = _copy_json(win)
        minutes = win.get("window_minutes")
        reset = _reset_instant(win.get("resets_at"))
        if isinstance(minutes, bool) or not isinstance(minutes, (int, float)) or minutes <= 0 or reset is None:
            state = "unknown"
        elif now >= reset:
            state = "stale"
        elif now < reset - datetime.timedelta(minutes=float(minutes)):
            state = "unknown"
        else:
            state = "current"
        if state == "current":
            current += 1
            win.pop("tag", None)
        else:
            win["tag"] = state
        checked[name] = win
    return checked if current else None


def _live_reading_from_payload(payload, now):
    if not isinstance(payload, dict):
        return None
    try:
        taken_at = float(payload.get("at"))
    except (TypeError, ValueError):
        return None
    age = now.timestamp() - taken_at
    if age < -5 or age >= CODEX_LIVE_CACHE_SECONDS:
        return None
    windows = _current_live_windows(payload.get("windows"), now)
    if windows is None:
        return None
    return {
        "windows": windows,
        "sampled_at": datetime.datetime.fromtimestamp(taken_at, datetime.timezone.utc).isoformat(),
        "sample_age_seconds": max(0, int(age)),
        "taken_at": taken_at,
    }


def _saved_live_reading(now):
    return _live_reading_from_payload(_read_live_json(_codex_live_paths()["cache"]), now)


def _failure_from_payload(payload, now):
    if not isinstance(payload, dict):
        return None
    try:
        taken_at = float(payload.get("at"))
    except (TypeError, ValueError):
        return None
    age = now.timestamp() - taken_at
    if age < -5 or age >= CODEX_LIVE_FAILURE_SECONDS:
        return None
    return str(payload.get("error") or "live reading failed")


def _remember_failure(error, stamp):
    global _CODEX_LIVE_FAILURE
    with _CODEX_LIVE_LOCK:
        _CODEX_LIVE_FAILURE = {"at": stamp, "error": error}
    _write_live_json(_codex_live_paths()["failure"], {"at": stamp, "error": error})


def _try_live_lock(path):
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        return False
    except OSError:
        return True
    try:
        os.write(fd, str(os.getpid()).encode("ascii"))
    finally:
        os.close(fd)
    return True


def _codex_live_reading(now=None, timeout=CODEX_LIVE_TIMEOUT_SECONDS):
    """One live Codex rate-limit reading, shared by every hx caller in this state directory."""
    global _CODEX_LIVE_CACHE
    now = now or _utcnow()
    stamp = now.timestamp()
    monotonic_start = time.monotonic()
    with _CODEX_LIVE_LOCK:
        if _CODEX_LIVE_CACHE:
            reading = _live_reading_from_payload(_CODEX_LIVE_CACHE, now)
            if reading is not None:
                return reading
        if _CODEX_LIVE_FAILURE:
            error = _failure_from_payload(_CODEX_LIVE_FAILURE, now)
            if error is not None:
                raise RuntimeError(error)

    paths = _codex_live_paths()
    reading = _saved_live_reading(now)
    if reading is not None:
        with _CODEX_LIVE_LOCK:
            _CODEX_LIVE_CACHE = {"at": reading["taken_at"], "windows": _copy_json(reading["windows"])}
        return reading
    error = _failure_from_payload(_read_live_json(paths["failure"]), now)
    if error is not None:
        raise RuntimeError(error)

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if paths["lock"].exists() and time.time() - paths["lock"].stat().st_mtime > 20:
                paths["lock"].unlink()
        except OSError:
            pass
        if _try_live_lock(paths["lock"]):
            try:
                reading = _saved_live_reading(now)
                if reading is not None:
                    return reading
                error = _failure_from_payload(_read_live_json(paths["failure"]), now)
                if error is not None:
                    raise RuntimeError(error)
                try:
                    raw = _codex_live_request(timeout=timeout)
                    normalized = {name: _live_window(raw.get(name)) for name in ("primary", "secondary")}
                    windows = {name: win for name, win in normalized.items() if win is not None}
                    if not windows:
                        raise RuntimeError("the Codex server gave no usable window")
                    elapsed = max(0.0, time.monotonic() - monotonic_start)
                    taken_stamp = stamp + elapsed
                    payload = {"at": taken_stamp, "windows": windows}
                    reading_now = now + datetime.timedelta(seconds=elapsed)
                    reading = _live_reading_from_payload(payload, reading_now)
                    if reading is None:
                        raise RuntimeError("the Codex server reading is outside its window")
                    with _CODEX_LIVE_LOCK:
                        _CODEX_LIVE_CACHE = _copy_json(payload)
                    _write_live_json(paths["cache"], payload)
                    return reading
                except Exception as exc:
                    error = str(exc) or "live reading failed"
                    failed_stamp = stamp + max(0.0, time.monotonic() - monotonic_start)
                    _remember_failure(error, failed_stamp)
                    raise RuntimeError(error) from None
            finally:
                try:
                    paths["lock"].unlink()
                except OSError:
                    pass
        time.sleep(0.05)
        reading = _saved_live_reading(now)
        if reading is not None:
            return reading
        error = _failure_from_payload(_read_live_json(paths["failure"]), now)
        if error is not None:
            raise RuntimeError(error)
    raise RuntimeError("another live Codex reading did not finish")


def _codex_live_rate_limits(now=None):
    return _codex_live_reading(now)["windows"]

def codex_usage(
    policy: dict[str, Any],
    sessions_dir: Path | None = None,
    now: datetime.datetime | None = None,
) -> dict[str, Any]:
    now = now or _utcnow()
    fallback = _codex_usage_session_log(policy, sessions_dir=sessions_dir, now=now)
    fallback["source"] = "codex session log"
    fallback["reading_age_seconds"] = fallback.get("sample_age_seconds")
    try:
        live = _codex_live_reading(now)
        live_windows = live["windows"]
    except Exception as exc:
        fallback["live_error"] = str(exc)
        return fallback
    rate_limits = dict(fallback.get("rate_limits") or {})
    rate_limits.update(live_windows)
    weekly = codex_weekly_window(rate_limits)
    percent_windows = (weekly,) if weekly is not None else tuple(rate_limits.get(k) for k in ("primary", "secondary"))
    percents = [(window or {}).get("used_percent") for window in percent_windows]
    numeric = [
        isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value <= 100
        for value in percents
    ]
    current = [
        isinstance(window, dict) and _codex_window_state(window, now, now)[0] == "current"
        for window in percent_windows
    ]
    complete = bool(percent_windows) and all(numeric) and all(current)
    soft_limit = policy.get("thresholds", {}).get("pool_soft_limit", 0.85)
    result = {
        "tag": "measured" if any(current) else "unknown",
        "sample_age_seconds": live["sample_age_seconds"],
        "sampled_at": live["sampled_at"],
        "source": "codex app-server",
        "rate_limits": rate_limits,
        "context": fallback.get("context"),
        "available": max(percents) < soft_limit * 100 if complete else "unknown",
        "fallback": fallback,
    }
    return result

def claude_usage(
    policy: dict[str, Any],
    status_path: Path | None = None,
    now: datetime.datetime | None = None,
) -> dict[str, Any]:
    if status_path is None:
        status_path = resolve_claude_status_path(policy)
    if now is None:
        now = _utcnow()

    if not status_path.exists():
        return {
            "tag": "unknown",
            "sample_age_seconds": None,
            "status_path": str(status_path),
            "context_window": None,
            "rate_limits": None,
            "available": "unknown",
            "error": "Claude status file not found",
        }

    try:
        mtime = datetime.datetime.fromtimestamp(
            status_path.stat().st_mtime, tz=datetime.timezone.utc
        )
        with open(status_path, "r", encoding="utf-8") as fh:
            status = json.load(fh)
    except Exception as exc:
        return {
            "tag": "unknown",
            "sample_age_seconds": None,
            "status_path": str(status_path),
            "context_window": None,
            "rate_limits": None,
            "available": "unknown",
            "error": f"Failed to read status file: {exc}",
        }

    sample_age_seconds = int((now - mtime).total_seconds())
    stale_seconds = int(policy.get("thresholds", {}).get("stale_seconds", 3600))
    if sample_age_seconds > stale_seconds:
        return {
            "tag": "unknown",
            "sample_age_seconds": sample_age_seconds,
            "status_path": str(status_path),
            "context_window": status.get("context_window"),
            "rate_limits": status.get("rate_limits"),
            "available": "unknown",
            "error": f"Claude status file is stale ({sample_age_seconds}s old; freshness limit {stale_seconds}s)",
        }

    context_window = status.get("context_window", {})
    rate_limits = status.get("rate_limits", {})

    soft_limit = policy.get("thresholds", {}).get("pool_soft_limit", 0.85)
    used_pct = context_window.get("used_percentage", 0)
    if used_pct is None:
        used_pct = 0
    available = used_pct < soft_limit * 100

    return {
        "tag": "measured",
        "sample_age_seconds": sample_age_seconds,
        "status_path": str(status_path),
        "context_window": context_window,
        "rate_limits": rate_limits,
        "available": available,
    }


def live_members() -> list[host.Member]:
    members = host.all_members()
    if members is None:
        raise RuntimeError("hx is not running on a team host")
    return [member for member in members if member["kind"] != "service"]


# A team agent is <team>-<role>, for example dev-claude or my-team-luna. Roles and models are not listed


def lead_name(policy: dict[str, Any], prefix: str) -> str:
    """The team's lead agent: the one role the policy names (lead_role, default lead).

    The lead is a seat, not a model family: whichever terminal carries role=lead
    leads, so workers always report with `hx say lead`.
    """
    return prefix + str(policy.get("lead_role", "lead"))


def team_agents(prefix: str) -> dict[str, host.Member]:
    detected = host.detect()
    if detected is None:
        return {}
    return detected.team(prefix)


def team_prefix(policy: dict[str, Any]) -> str:
    env = os.environ.get("HX_HERDR_PREFIX")
    if env:
        return env
    own = _own_agent_member()
    if own:
        team, role = host._split_name(own["name"], team=own["team"], role=own["role"])
        if not team or not role:
            raise host.IdentityError("own seat labels do not match its name")
        return team + "-"
    return str(policy.get("team_prefix", "hx-"))


def own_agent_name() -> str | None:
    """This pane's team agent name (e.g. dev-codex), or None outside a team pane.

    An IdentityError means a host is present but this pane is not a valid
    member (finished terminal, foreign pid, stale label): that must surface,
    never collapse into the policy-prefix fallback.
    """
    found = _own_agent_member()
    return found["name"] if found else None


def _own_agent_member() -> host.Member | None:
    detected = host.detect()
    if detected is None:
        return None
    try:
        found = detected.own()
    except host.IdentityError as exc:
        raise host.IdentityError(f"lead identity unavailable: {exc}") from exc
    except Exception:
        return None
    return found


def agents_usage(
    policy: dict[str, Any],
    prefix: str | None = None,
    now: datetime.datetime | None = None,
    agents: Any = _AGENTS_UNSET,
) -> dict[str, Any]:
    if now is None:
        now = _utcnow()
    if prefix is None:
        try:
            prefix = team_prefix(policy)
        except host.IdentityError as exc:
            return {
                "tag": "unknown",
                "sample_age_seconds": None,
                "prefix": None,
                "agents": [],
                "available": "unknown",
                "error": str(exc),
            }

    if agents is _AGENTS_UNSET:
        try:
            agents = live_members()
        except Exception as exc:
            return {
                "tag": "unknown",
                "sample_age_seconds": None,
                "prefix": prefix,
                "agents": [],
                "available": "unknown",
                "error": f"host agent list failed: {exc}",
            }

    if agents is None:
        return {"tag": "unknown", "sample_age_seconds": None, "prefix": prefix,
                "agents": [], "available": "unknown", "error": "Host agent list unavailable"}

    team = [a for a in agents if a["name"].startswith(prefix)]
    sample_age_seconds = 0

    available = all(a["status"] not in ("blocked", "error", "unknown") for a in team)

    return {
        "tag": "measured",
        "sample_age_seconds": sample_age_seconds,
        "prefix": prefix,
        "agents": [
            {
                "name": a["name"],
                "status": a["status"],
                "cwd": a["cwd"],
                "focused": a["focused"],
                "agent_session": a["session_id"],
                "address": a["address"],
                "role": a.get("role"),
                "kind": a.get("kind"),
                **({"unknown_reason": _unknown_reason(a)}
                   if a.get("kind") == "unknown" or a.get("status") == "unknown" else {}),
            }
            for a in team
        ],
        "available": available,
    }


def _unknown_reason(agent: host.Member) -> str:
    if agent.get("kind") == "unknown":
        return "provider kind unresolved: no status.app and argv gives no provider"
    return f"member status unknown: {agent.get('session_reason') or 'no status reported'}"


def usage_snapshot(
    policy: dict[str, Any] | None = None,
    now: datetime.datetime | None = None,
) -> dict[str, Any]:
    if policy is None:
        policy = load_policy()
    if now is None:
        now = _utcnow()

    try:
        agents = live_members()
    except Exception:
        agents = None

    devin_block = devin.usage(policy, now=now, agents=agents)
    if agents is not None:
        devin.mark_live_sessions(devin.live_sessions(agents) or [], now)
        # F21: when admission refuses because one member cannot be identified,
        if devin_block.get("live_sessions") is None:
            devin_block["unresolved_members"] = [
                {"name": a["name"], "address": a["address"],
                 "role": a.get("role"), "reason": _unknown_reason(a)}
                for a in agents
                if a.get("kind") == "unknown" or a.get("status") == "unknown"
            ]

    return {
        "timestamp": now.isoformat(),
        "opencode": opencode_usage(policy, now=now),
        "codex": codex_usage(policy, now=now),
        "claude": _usage_part(claude_usage, policy, now),
        "devin": devin_block,
        "agents": agents_usage(policy, now=now, agents=agents),
        "memory": memory_summary(),
    }


def _usage_part(reading, policy: dict[str, Any], now: datetime.datetime) -> dict[str, Any]:
    try:
        return reading(policy, now=now)
    except host.IdentityError as exc:
        return {"tag": "unknown", "sample_age_seconds": None,
                "available": "unknown", "error": str(exc)}


def print_usage() -> None:
    snapshot = usage_snapshot()
    print(json.dumps(snapshot, indent=2))
