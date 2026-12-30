
from __future__ import annotations

import datetime as dt
import json
import math
from decimal import Decimal
from pathlib import Path
from typing import Any

from hx import devin, team_structure, usage

ALERTS_SENT = Path.home() / ".herdr-team" / "state" / "pool-alerts.json"

POOL_ORDER = ("claude", "codex", "opencode", "devin")
POOL_LABELS = {
    "claude": "Claude",
    "codex": "Codex",
    "opencode": "OpenCode Go",
    "devin": "Devin",
}
DEFAULT_UNDER = 0.10
DEFAULT_OVER = 0.10
DEFAULT_RESET_SOON = 0.50
FIVE_HOURS = 5 * 3600
SEVEN_DAYS = 7 * 24 * 3600
THIRTY_DAYS = 30 * 24 * 3600
DEEP_UNDER = 0.15
DEEP_RESET_SECONDS = 48 * 3600
DEEP_MIN_REMAINING = 0.20
WINDOW_SECONDS = {
    "claude": {"5h": FIVE_HOURS, "7d": SEVEN_DAYS},
    "codex": {"5h": FIVE_HOURS, "7d": SEVEN_DAYS},
    "opencode": {"5h": FIVE_HOURS, "7d": SEVEN_DAYS, "30d": THIRTY_DAYS},
}
CODEX_WINDOWS = (("primary", "5h", 300), ("secondary", "7d", usage.CODEX_WEEKLY_MINUTES))
CLAUDE_WINDOWS = (("five_hour", "5h"), ("seven_day", "7d"))
OPENCODE_WINDOWS = ("5h", "7d", "30d")
UNTRUSTED_TAGS = ("unknown", "stale", "partial")


def _utcnow() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _instant(value: Any) -> dt.datetime | None:
    if isinstance(value, dt.datetime):
        return value if value.tzinfo else value.replace(tzinfo=dt.timezone.utc)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            return dt.datetime.fromtimestamp(float(value), dt.timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=dt.timezone.utc)


def _share(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return max(0.0, min(1.0, float(value)))


def _percent(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) / 100.0


def _minutes_seconds(value: Any, fallback: int) -> float:
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
        return float(value) * 60.0
    return float(fallback) * 60.0


DEFAULT_HOLD_WINDOWS: tuple[str, ...] = ("5h",)


def knobs(policy: dict[str, Any] | None) -> dict[str, float]:
    conf = (policy or {}).get("pace") or {}
    result: dict[str, float] = {}
    for name, default in (
        ("under", DEFAULT_UNDER),
        ("over", DEFAULT_OVER),
        ("reset_soon", DEFAULT_RESET_SOON),
    ):
        value = conf.get(name, default)
        result[name] = (
            float(value)
            if isinstance(value, (int, float)) and not isinstance(value, bool)
            else default
        )
    return result


def _window(
    name: str,
    used: Any,
    reset_at: Any,
    length_seconds: float,
    now: dt.datetime,
    thresholds: dict[str, float],
    *,
    trusted: bool,
) -> dict[str, Any]:
    """The pace-skill level of one window: go, slow, hold or unknown.

    Short windows keep the skill's five-hour rules. Long windows receive one
    equal share per day started, with unused earlier shares carried forward.
    """
    used_share = _share(used)
    reset = _instant(reset_at)
    remaining: float | None = None
    elapsed: float | None = None
    pace_value: float | None = None
    ceiling: float | None = None
    room_points: float | None = None
    status = "unknown"
    if trusted and reset is not None and length_seconds > 0:
        seconds_to_reset = (reset - now).total_seconds()
        if 0 < seconds_to_reset <= length_seconds + 120:
            remaining = seconds_to_reset
            gone = max(0.0, length_seconds - seconds_to_reset)
            elapsed = gone / length_seconds
            if used_share is not None:
                used_percent = used_share * 100.0
                elapsed_percent = round(100.0 * gone / length_seconds, 1)
                if length_seconds < 24 * 3600:
                    if used_percent >= 92.0:
                        status = "hold"
                    elif used_percent >= 75.0 and used_percent > elapsed_percent + 5.0:
                        status = "slow"
                    else:
                        status = "go"
                    pace_value = used_share - elapsed
                else:
                    days = length_seconds / (24 * 3600)
                    ceiling = min(100.0, (math.floor(gone / (24 * 3600)) + 1) * 100.0 / days) - 1.3
                    room_points = ceiling - used_percent
                    if room_points <= 0:
                        status = "hold"
                    elif room_points <= 3.0:
                        status = "slow"
                    else:
                        status = "go"
                    pace_value = -room_points / 100.0
    reset_soon = (
        remaining is not None
        and length_seconds > 0
        and remaining <= length_seconds * thresholds["reset_soon"]
    )
    return {
        "name": name,
        "used": used_share,
        "elapsed": elapsed,
        "pace": pace_value,
        "ceiling": None if ceiling is None else ceiling / 100.0,
        "room_points": room_points,
        "reset_at": reset.isoformat() if reset is not None else None,
        "remaining_seconds": int(remaining) if remaining is not None else None,
        "reset_soon": bool(reset_soon),
        "status": status,
    }



def _windows(
    snapshot: dict[str, Any],
    pool: str,
    now: dt.datetime,
    thresholds: dict[str, float],
) -> list[dict[str, Any]]:
    sample = snapshot.get(pool) or {}
    trusted = sample.get("tag") not in UNTRUSTED_TAGS
    if pool == "codex":
        limits = sample.get("rate_limits") or {}
        weekly = usage.codex_weekly_window(limits)
        rows = []
        for key, name, minutes in CODEX_WINDOWS:
            win = limits.get(key)
            if not isinstance(win, dict):
                continue
            rows.append(
                _window(
                    "7d" if win is weekly else name,
                    _percent(win.get("used_percent")),
                    win.get("resets_at"),
                    _minutes_seconds(win.get("window_minutes"), minutes),
                    now,
                    thresholds,
                    trusted=trusted and win.get("tag") not in UNTRUSTED_TAGS,
                )
            )
        return rows
    if pool == "claude":
        limits = sample.get("rate_limits") or {}
        rows = []
        for key, name in CLAUDE_WINDOWS:
            win = limits.get(key)
            if not isinstance(win, dict):
                continue
            reset = win.get("resets_at") or win.get("reset_at")
            if reset is None:
                seconds = win.get("resets_in_seconds")
                if (
                    isinstance(seconds, (int, float))
                    and not isinstance(seconds, bool)
                    and seconds >= 0
                ):
                    reset = now + dt.timedelta(seconds=float(seconds))
            rows.append(
                _window(
                    name,
                    _percent(win.get("used_percentage")),
                    reset,
                    WINDOW_SECONDS["claude"][name],
                    now,
                    thresholds,
                    trusted=trusted and win.get("tag") not in UNTRUSTED_TAGS,
                )
            )
        return rows
    if pool == "opencode":
        shared_pool = sample.get("pool") or {}
        trusted = trusted and shared_pool.get("tag") not in UNTRUSTED_TAGS
        windows = shared_pool.get("windows") or {}
        rows = []
        for name in OPENCODE_WINDOWS:
            win = windows.get(name)
            if not isinstance(win, dict):
                continue
            rows.append(
                _window(
                    name,
                    win.get("utilisation"),
                    win.get("resets_at"),
                    WINDOW_SECONDS["opencode"][name],
                    now,
                    thresholds,
                    trusted=trusted and win.get("tag") not in UNTRUSTED_TAGS,
                )
            )
        return rows
    return []

def _reason(status: str, windows: list[dict[str, Any]]) -> str:
    if status == "hold":
        names = ", ".join(w["name"] for w in windows if w["status"] == "hold")
        return f"hold on {names}: wait for the next share or reset"
    if status == "slow":
        names = ", ".join(w["name"] for w in windows if w["status"] == "slow")
        return f"slow on {names}: finish running units, start nothing optional"
    if status == "go":
        return "go"
    return "usage unknown; not treated as exhausted"


def hold_windows(policy: dict[str, Any] | None) -> tuple[str, ...]:
    """Windows whose lead holds a pool; the default short window is 5h."""
    value = ((policy or {}).get("pace") or {}).get("hold_windows", DEFAULT_HOLD_WINDOWS)
    if isinstance(value, list) and all(isinstance(v, str) for v in value):
        return tuple(value)
    return DEFAULT_HOLD_WINDOWS


def _pool(
    name: str,
    windows: list[dict[str, Any]],
    source: Any,
    holds: tuple[str, ...] = None,
) -> dict[str, Any]:
    statuses = [window["status"] for window in windows]
    if "hold" in statuses:
        status = "hold"
    elif "slow" in statuses:
        status = "slow"
    elif "go" in statuses:
        status = "go"
    else:
        status = "unknown"
    return {
        "pool": name,
        "label": POOL_LABELS[name],
        "source": source,
        "status": status,
        "reason": _reason(status, windows),
        "windows": windows,
    }


def _devin(
    snapshot: dict[str, Any], policy: dict[str, Any], now: dt.datetime
) -> dict[str, Any]:
    block = snapshot.get("devin") or {}
    promo = block.get("promo") or {}
    if not block or block.get("tag") in UNTRUSTED_TAGS:
        return {
            "pool": "devin",
            "label": POOL_LABELS["devin"],
            "source": block.get("tag"),
            "status": "unknown",
            "reason": "usage unknown; not treated as exhausted",
            "windows": [],
        }
    if promo.get("active") and devin.devin_usable(policy, now)["usable"]:
        return {
            "pool": "devin",
            "label": POOL_LABELS["devin"],
            "source": block.get("tag"),
            "status": "free",
            "reason": "free SWE-2.1 promotion active",
            "windows": [],
        }
    return {
        "pool": "devin",
        "label": POOL_LABELS["devin"],
        "source": block.get("tag"),
        "status": "go",
        "reason": "no free promotion; outside the quota pools",
        "windows": [],
    }


def _deep_unknown(reason: str) -> dict[str, Any]:
    return {
        "pool": "codex",
        "status": "unknown",
        "eligible": False,
        "reason": reason,
        "used": None,
        "elapsed": None,
        "remaining_seconds": None,
    }


def deep_verdict(snapshot: dict[str, Any], now: dt.datetime) -> dict[str, Any]:
    sample = snapshot.get("codex")
    if not isinstance(sample, dict) or not sample or sample.get("tag") in UNTRUSTED_TAGS:
        return _deep_unknown("usage unknown; no deep session")
    limits = sample.get("rate_limits")
    weekly = usage.codex_weekly_window(limits) if isinstance(limits, dict) else None
    if not isinstance(weekly, dict):
        return _deep_unknown("no weekly Codex window; no deep session")
    if weekly.get("tag") in UNTRUSTED_TAGS:
        return _deep_unknown("weekly Codex usage untrusted; no deep session")
    used_pct = weekly.get("used_percent")
    if (
        isinstance(used_pct, bool)
        or not isinstance(used_pct, (int, float))
        or not 0 <= used_pct <= 100
    ):
        return _deep_unknown("weekly Codex usage missing; no deep session")
    reset = _instant(weekly.get("resets_at"))
    if reset is None:
        return _deep_unknown("weekly reset missing; no deep session")
    seconds = (reset - now).total_seconds()
    if seconds <= 0 or seconds > SEVEN_DAYS:
        return _deep_unknown("weekly reset expired or out of range; no deep session")
    used_exact = Decimal(str(used_pct)) / Decimal(100)
    elapsed_exact = Decimal(1) - Decimal(str(seconds)) / Decimal(SEVEN_DAYS)
    remaining_exact = Decimal(1) - used_exact
    under = elapsed_exact - used_exact >= Decimal(str(DEEP_UNDER))
    near_reset = (
        seconds < DEEP_RESET_SECONDS
        and remaining_exact > Decimal(str(DEEP_MIN_REMAINING))
    )
    eligible = under or near_reset
    used, elapsed, remaining = float(used_exact), float(elapsed_exact), float(remaining_exact)
    reasons = []
    if under:
        reasons.append(
            f"weekly used {_pct(used)} is at least 15 points under {_pct(elapsed)} elapsed"
        )
    if near_reset:
        hours = seconds / 3600.0
        reasons.append(
            f"weekly reset in {hours:.1f}h with {_pct(remaining)} left"
        )
    if not reasons:
        reasons.append(
            f"weekly used {_pct(used)} is not 15 points under {_pct(elapsed)} elapsed "
            f"and reset is in {seconds / 3600.0:.1f}h with {_pct(remaining)} left"
        )
    return {
        "pool": "codex",
        "status": "eligible" if eligible else "not_eligible",
        "eligible": eligible,
        "reason": "; ".join(reasons),
        "used": used,
        "elapsed": elapsed,
        "remaining_seconds": int(seconds),
    }


def format_deep_line(verdict: dict[str, Any]) -> str:
    status = str(verdict.get("status") or "unknown")
    if status == "eligible":
        label = "eligible"
    elif status == "not_eligible":
        label = "not eligible"
    else:
        label = status
    return f"codex deep session: {label} ({verdict.get('reason')})"


def _best_window(
    windows: list[dict[str, Any]], status: str
) -> dict[str, Any] | None:
    scored = [
        window
        for window in windows
        if window["status"] == status and window["pace"] is not None
    ]
    if not scored:
        return None
    if status in {"hold", "slow"}:
        with_room = [window for window in scored if window.get("room_points") is not None]
        if with_room:
            return min(with_room, key=lambda window: window["room_points"])
        return max(scored, key=lambda window: window["pace"])
    return max(scored, key=lambda window: abs(window["pace"]))


def _pct(value: Any) -> str:
    return f"{round(float(value) * 100)}%"


def format_line(report: dict[str, Any]) -> str:
    chunks = []
    pools = report.get("pools") or {}
    order = (*POOL_ORDER, "cloud") if "cloud" in pools else POOL_ORDER
    for name in order:
        pool = pools.get(name) or {}
        status = str(pool.get("status") or "unknown")
        if status == "free":
            chunks.append(f"{name} free")
            continue
        if status == "unknown":
            chunks.append(f"{name} unknown")
            continue
        best = _best_window(pool.get("windows") or [], status)
        if best is None:
            chunks.append(f"{name} {status}")
            continue
        chunks.append(
            f"{name} {status} ({best['name']} {_pct(best['used'])} used, "
            f"{_pct(best['elapsed'])} elapsed)"
        )
    return "pace: " + "; ".join(chunks)


def build(
    snapshot: dict[str, Any],
    policy: dict[str, Any] | None = None,
    now: dt.datetime | None = None,
) -> dict[str, Any]:
    snapshot = snapshot if isinstance(snapshot, dict) else {}
    now = now or _utcnow()
    thresholds = knobs(policy)
    holds = hold_windows(policy)
    pools = {}
    for name in ("claude", "codex", "opencode"):
        windows = _windows(snapshot, name, now, thresholds)
        source = (snapshot.get(name) or {}).get("tag")
        pool_holds = holds
        if name == "codex" and [w["name"] for w in windows] == ["7d"] and "5h" in holds:
            pool_holds = (*holds, "7d")
        pools[name] = _pool(name, windows, source, pool_holds)
    pools["devin"] = _devin(snapshot, policy or {}, now)
    agents = (snapshot.get("agents") or {}).get("agents") or []
    if team_structure.v1_seats(policy or {}, (agent.get("role") for agent in agents)):
        pools["cloud"] = {
            "pool": "cloud", "label": "Devin Cloud Free", "status": "free",
            "source": "provisioned slots", "reason": "Free slots only", "windows": [],
        }
    report = {
        "generated_at": now.isoformat(),
        "policy": thresholds,
        "pools": pools,
        "codex_deep": deep_verdict(snapshot, now),
    }
    report["line"] = format_line(report)
    report["deep_line"] = format_deep_line(report["codex_deep"])
    return report


def pool_for_worker(worker: Any, kind: str | None = None) -> str | None:
    name = str(worker or "")
    role = name.rsplit("-", 1)[-1].lower()
    if role in {"cloud1", "cloud2"}:
        return "cloud"
    if kind in POOL_ORDER:
        return kind
    if name.lower().endswith("-sol-orch") or name.lower().endswith("-astra-deep"):
        return "codex"
    if role.startswith("devin"):
        return "devin"
    if role in ("sol-orch", "luna", "sol1", "sol2"):
        return "codex"
    return role if role in ("claude", "codex", "opencode") else None


def status_for(report: dict[str, Any] | None, worker: Any, kind: str | None = None) -> str:
    pool = pool_for_worker(worker, kind)
    if pool == "cloud":
        return "free"
    if not report or not pool:
        return "go"
    entry = (report.get("pools") or {}).get(pool) or {}
    return str(entry.get("status") or "unknown")


def reason_for(report: dict[str, Any] | None, worker: Any) -> str:
    pool = pool_for_worker(worker)
    if not report or not pool:
        return ""
    entry = (report.get("pools") or {}).get(pool) or {}
    return str(entry.get("reason") or "")


def command(as_json: bool = False, alerts: bool = False) -> int:
    policy = usage.load_policy()
    report = build(usage.usage_snapshot(policy), policy)
    if alerts:
        deliver_pool_alerts(report, dt.datetime.now(dt.timezone.utc), ALERTS_SENT, print)
        return 0
    if as_json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        print(report["line"])
        print(report["deep_line"])
    return 0


def pool_alerts(report: dict[str, Any], now: dt.datetime) -> list[dict[str, Any]]:
    """Threshold alert candidates for quota pools, without sending or deduplicating them."""
    alerts: list[dict[str, Any]] = []
    for pool in (report.get("pools") or {}).values():
        if not isinstance(pool, dict):
            continue
        label = str(pool.get("label") or pool.get("pool") or "pool")
        pool_name = str(pool.get("pool") or "")
        for window in pool.get("windows") or []:
            if not isinstance(window, dict):
                continue
            used = window.get("used")
            if not isinstance(used, (int, float)) or isinstance(used, bool):
                continue
            percent = float(used) * 100.0
            if percent < 80.0:
                continue
            threshold = 90 if percent >= 90.0 else 80
            name = str(window.get("name") or "window")
            reset = _instant(window.get("reset_at"))
            elapsed = window.get("elapsed")
            remaining = window.get("remaining_seconds")
            timed = (
                reset is not None
                and isinstance(elapsed, (int, float)) and not isinstance(elapsed, bool)
                and isinstance(remaining, (int, float)) and not isinstance(remaining, bool)
                and 0 < float(elapsed) < 1
                and float(used) > 0
            )
            empty_at: dt.datetime | None = None
            if timed:
                length_seconds = float(remaining) / (1.0 - float(elapsed))
                elapsed_seconds = length_seconds * float(elapsed)
                if elapsed_seconds >= 30 * 60:
                    empty_in = elapsed_seconds / float(used) - elapsed_seconds
                    exact_empty = now + dt.timedelta(seconds=empty_in)
                    empty_at = exact_empty.replace(minute=0, second=0, microsecond=0)
                    if exact_empty.minute or exact_empty.second or exact_empty.microsecond:
                        empty_at += dt.timedelta(hours=1)
                    if exact_empty >= reset:
                        continue
                else:
                    timed = False
            base = f"{label} {name} pool is at {percent:.0f}%"
            if empty_at is not None and reset is not None:
                message = (
                    f"{base}; it runs out about {empty_at.strftime('%H:%M UTC')}"
                    f" and resets at {reset.strftime('%H:%M UTC')}."
                )
            else:
                message = f"{base}."
            alerts.append({
                "pool": pool_name,
                "window": name,
                "threshold": threshold,
                "reset_at": reset.isoformat() if reset is not None else "unknown",
                "percent": percent,
                "message": message,
            })
    return alerts


def _reset_key(reset_at: Any) -> str:
    """One name per reset: some pools report the same reset a few seconds apart."""
    reset = _instant(reset_at)
    return "unknown" if reset is None else str(round(reset.timestamp() / 600))


def _alert_state(path: Path) -> dict[str, list[int]]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    raw = data.get("sent") if isinstance(data, dict) else None
    state: dict[str, list[int]] = {}
    if isinstance(raw, dict):
        for key, values in raw.items():
            if isinstance(key, str) and isinstance(values, list):
                state[key] = [int(v) for v in values if v in (80, 90)]
    return state


def deliver_pool_alerts(
    report: dict[str, Any],
    now: dt.datetime,
    state_path: Path,
    send: Any,
) -> list[dict[str, Any]]:
    """Send due pool alerts through the caller-provided sender and remember them."""
    path = Path(state_path)
    state = _alert_state(path)
    delivered: list[dict[str, Any]] = []
    for alert in pool_alerts(report, now):
        key = "|".join((alert["pool"], alert["window"], _reset_key(alert["reset_at"])))
        sent_thresholds = set(state.get(key, []))
        if any(sent >= int(alert["threshold"]) for sent in sent_thresholds):
            continue
        send(alert["message"])
        delivered.append(alert)
        sent_thresholds.add(int(alert["threshold"]))
        state[key] = sorted(sent_thresholds)
    if delivered:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps({"sent": state}, indent=2, sort_keys=True), encoding="utf-8")
        tmp.replace(path)
    return delivered
