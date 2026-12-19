
from __future__ import annotations

import datetime as dt
import json
import math
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable

from hx import context, devin, host, jotarium, ledger as ledger_mod, next as next_mod, pace, paths, say, task_index, team_stalls, usage

ACTIVE_STATUSES = {"assigned", "in_progress", "review"}
WEIGHTS = {"heavy", "light"}
PACE_ORDER = {"underused": 0, "free": 1, "on_pace": 2, "unknown": 3, "ahead": 4}
DEFAULT_STUCK_MINUTES = 45


class NextUnitUnavailable(RuntimeError):
    """No distinct unit remains for this worker in this balance run."""

SCREEN_LINES = 240
STATE_VERSION = 1


def _utcnow() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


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


def _iso(value: dt.datetime) -> str:
    return value.astimezone(dt.timezone.utc).isoformat()


def _minutes(now: dt.datetime, then: dt.datetime | None) -> float:
    if then is None:
        return math.inf
    return max(0.0, (now - then.astimezone(dt.timezone.utc)).total_seconds() / 60.0)


def _int(value: Any, fallback: int) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else fallback


def _float(value: Any, fallback: float) -> float:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else fallback


def count_oneoff_processes(*, runner: Callable[..., subprocess.CompletedProcess] = subprocess.run) -> int:
    if os.name == "nt":
        pinned = r"python(\.exe)?\"?.*-I\s+-B\s+-c\s+.*\socrun(\s|$)"
        script = ("Get-CimInstance Win32_Process | Where-Object { $_.ProcessId -ne $PID -and "
                  "($_.CommandLine -match 'hx(\.exe)?\"? +ocrun' -or $_.CommandLine -match '-m hx ocrun' "
                  f"-or $_.CommandLine -match '{pinned}') }} "
                  "| Measure-Object | Select-Object -ExpandProperty Count")
        args = ["powershell", "-NoProfile", "-Command", script]
    else:
        script = ("ps -ww -eo pid=,args= | grep -E 'hx(\.exe)?\"? +ocrun|-m hx ocrun|"
                  "python(\.exe)?\"?.*-I[[:space:]]+-B[[:space:]]+-c[[:space:]]+.*[[:space:]]ocrun([[:space:]]|$)' "
                  "| grep -v grep | wc -l")
        args = ["sh", "-c", script]
    try:
        completed = runner(args, capture_output=True, text=True, timeout=15, check=False)
        return max(0, int(str(completed.stdout).strip() or 0))
    except (OSError, ValueError, subprocess.SubprocessError):
        return 0


def latest_report_time(worker: str, lead: str) -> dt.datetime | None:
    worker_role = worker.rsplit("-", 1)[-1]
    lead_role = lead.rsplit("-", 1)[-1]
    base = paths.hx_dir() / "outbox"
    if not base.is_dir():
        return None
    newest: dt.datetime | None = None
    for directory in base.iterdir():
        if not directory.is_dir():
            continue
        for path in directory.glob("*.json"):
            record = say._read_record(path)
            if record is None or say._record_state(record) != "delivered":
                continue
            if str(record.get("sender") or "") != worker:
                continue
            if str(record.get("target") or "") not in (lead, lead_role):
                continue
            stamp = context._timestamp(record.get("delivered_at") or record.get("updated_at"))
            if stamp is not None and (newest is None or stamp > newest):
                newest = stamp
    return newest


def _state_path() -> Path:
    return paths.hx_dir() / "balance-watchdog.json"


def _load_state(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"version": STATE_VERSION, "workers": {}}
    return data if isinstance(data, dict) and isinstance(data.get("workers"), dict) else {"version": STATE_VERSION, "workers": {}}


def _save_state(path: Path, state: dict[str, Any]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    except OSError:
        pass


def _active_tasks(tasks: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    active: dict[str, dict[str, Any]] = {}
    for task in tasks:
        if task.get("status") not in ACTIVE_STATUSES:
            continue
        owner = str(task.get("owner") or "")
        if not owner:
            continue
        current = active.get(owner)
        if current is None or str(task.get("updated") or "") >= str(current.get("updated") or ""):
            active[owner] = task
    return active


def _weight(task: dict[str, Any]) -> str:
    weight = str(task.get("weight") or "").lower()
    return weight if weight in WEIGHTS else "heavy"


def _pace_detail(pace_report: dict[str, Any] | None, worker: host.Member) -> dict[str, Any]:
    pool = pace.pool_for_worker(worker["name"], worker.get("kind"))
    entry = ((pace_report or {}).get("pools") or {}).get(pool) if pool else None
    return {
        "pool": pool,
        "status": pace.status_for(pace_report, worker["name"], worker.get("kind")),
        "reason": str((entry or {}).get("reason") or ""),
    }


def _stuck_minutes(policy: dict[str, Any]) -> float:
    value = (policy.get("next") or {}).get("stuck_minutes", DEFAULT_STUCK_MINUTES)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        return float(DEFAULT_STUCK_MINUTES)
    return float(value)


def _default_next_unit(policy: dict[str, Any], query=None, ledger_obj=None, live=None,
                       free_gb: float | None | object = next_mod._UNSET, now=None):
    if query is None:
        query = jotarium.JotariumClient().query
    if ledger_obj is None:
        ledger_obj = ledger_mod.default_ledger()
    sources = next_mod.Sources(query, ledger_obj, policy=policy, live=live or [], free_gb=free_gb, now=now)
    return sources.next_unit


def _search_next_unit(next_unit, *, eligible, weight, running_heavy, worker, exclude_refs):
    rejected = set(exclude_refs)
    while True:
        unit = next_unit(weight=weight, running_heavy=running_heavy, worker=worker, exclude_refs=rejected)
        ref = str(unit.get("ref") or "")
        if not ref or ref in rejected:
            raise NextUnitUnavailable("no distinct unit")
        if eligible(unit):
            return unit
        rejected.add(ref)


def _assignment_allowed(worker_role: str, unit: dict[str, Any], policy: dict[str, Any], pool: str | None) -> bool:
    rules = ((policy.get("next") or {}).get("worker_assignment_rules") or {})
    rule = rules.get(worker_role, rules.get(pool))
    if not isinstance(rule, dict):
        return True
    clauses = rule.get("allow_if_any")
    if not isinstance(clauses, list) or not clauses:
        return False
    title = str(unit.get("title") or "").lower()
    why = str(unit.get("why") or "").lower()
    source = str(unit.get("source") or "")
    for clause in clauses:
        if not isinstance(clause, dict):
            continue
        if clause.get("source") is not None and str(clause.get("source")) != source:
            continue
        needle = clause.get("why_contains")
        if needle is not None and str(needle).lower() not in why:
            continue
        words = clause.get("title_contains_any")
        if isinstance(words, list) and not any(str(word).lower() in title for word in words):
            continue
        kinds = clause.get("kind_in")
        if isinstance(kinds, list) and str(unit.get("kind") or "").lower() not in {str(kind).lower() for kind in kinds}:
            continue
        wanted_labels = clause.get("label_in")
        if isinstance(wanted_labels, list):
            labels = {str(label).lower() for label in (unit.get("labels") or [])}
            if not labels.intersection(str(label).lower() for label in wanted_labels):
                continue
        return True
    return False


def _combined_tasks(local_tasks: list[dict[str, Any]], external_tasks: list[dict[str, Any]], repo_root: Any) -> list[dict[str, Any]]:
    combined: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    local_root = ledger_mod._canonical_path(Path(str(repo_root or ".")))
    for task in local_tasks:
        row = dict(task)
        row.setdefault("repo_root", local_root)
        key = (str(row.get("repo_root") or local_root), str(row.get("id") or ""))
        seen.add(key)
        combined.append(row)
    for task in external_tasks:
        row = dict(task)
        key = (str(row.get("repo_root") or ""), str(row.get("id") or ""))
        if key in seen or not key[1]:
            continue
        seen.add(key)
        combined.append(row)
    return combined


def snapshot(*, ledger: Any, members: list[host.Member], policy: dict[str, Any],
             now: dt.datetime | None = None, free_gb: float | None = None,
             oneoff_count: int = 0, next_unit: Callable[..., dict[str, Any]] | None = None,
             read_screen: Callable[[str, int], str] | None = None,
             report_time: Callable[[str, str], dt.datetime | None] | None = None,
             state_path: Path | None = None,
             external_tasks: list[dict[str, Any]] | None = None,
             pace_report: dict[str, Any] | None = None,
             split: dict[str, Any] | None = None) -> dict[str, Any]:
    now = now or _utcnow()
    prefix = usage.team_prefix(policy)
    lead = usage.lead_name(policy, prefix)
    threshold = _stuck_minutes(policy)
    state_file = Path(state_path) if state_path is not None else _state_path()
    stored = _load_state(state_file)
    previous = stored.get("workers") or {}
    current_state: dict[str, Any] = {}
    warnings: list[str] = []
    local_tasks = list(ledger.list_tasks()) if ledger is not None else []
    if external_tasks is None:
        external_tasks = task_index.open_entries()
    tasks = _combined_tasks(local_tasks, external_tasks, getattr(ledger, "repo_root", "."))
    active = _active_tasks(tasks)
    running_heavy = sum(1 for task in active.values() if _weight(task) == "heavy") + max(0, int(oneoff_count))

    # hx next owns the memory rule; a missing memory reading leaves the base cap.
    sources = next_mod.Sources(lambda name, payload: {}, None, policy=policy, free_gb=free_gb)
    heavy_cap = max(1, sources.heavy_cap())
    if next_unit is None:
        choose_unit = _default_next_unit(policy, ledger_obj=ledger, live=members, free_gb=free_gb, now=now)
    else:
        def choose_unit(**kwargs):
            return _search_next_unit(next_unit, **kwargs)
    if report_time is None:
        report_time = latest_report_time

    slots: list[dict[str, Any]] = []
    idle_workers: list[host.Member] = []
    stuck: list[dict[str, Any]] = []
    for member in sorted(members, key=lambda row: str(row.get("name") or "")):
        name = str(member.get("name") or "")
        if not name or name == lead or str(member.get("role") or "") == str(policy.get("lead_role", "lead")):
            continue
        owned = active.get(name)
        live_status = str(member.get("status") or "unknown")
        if owned is None:
            if live_status in {"idle", "done", "unknown"}:
                state = "idle"
                idle_workers.append(member)
            else:
                # Untracked work is treated conservatively as heavy; it must not be hidden.
                state = "heavy"
                running_heavy += 1
            slots.append({"worker": name, "state": state, "task_id": None,
                          "since": _iso(now), "live_status": live_status})
            continue

        weight = _weight(owned)
        updated = _instant(owned.get("updated")) or now
        try:
            screen = str(read_screen(name, SCREEN_LINES)) if read_screen else ""
        except Exception as exc:
            screen = ""
            warnings.append(f"{name}: screen unreadable: {exc}")
        digest = team_stalls.digest(screen) if screen else None
        old = previous.get(name) if isinstance(previous.get(name), dict) else None
        restarted = bool(old) and (
            old.get("task_id") != owned.get("id")
            or old.get("session_id") != member.get("session_id")
            or old.get("created_ms") != member.get("created_ms"))
        if old is None or restarted or old.get("hash") != digest or old.get("task_status") != owned.get("status"):
            output_since = now
        else:
            output_since = dt.datetime.fromtimestamp(float(old.get("output_since_epoch", now.timestamp())), dt.timezone.utc)
        current_state[name] = {
            "hash": digest,
            "output_since_epoch": output_since.timestamp(),
            "task_id": owned.get("id"),
            "task_status": owned.get("status"),
            "session_id": member.get("session_id"),
            "created_ms": member.get("created_ms"),
        }
        try:
            reported = report_time(name, lead)
        except Exception as exc:
            reported = None
            warnings.append(f"{name}: report scan failed: {exc}")
        status_age = _minutes(now, updated)
        output_age = _minutes(now, output_since)
        report_age = _minutes(now, reported)
        is_stuck = min(status_age, output_age, report_age) >= threshold
        state = "stuck" if is_stuck else weight
        slot = {"worker": name, "state": state, "task_id": str(owned.get("id") or ""),
                "repo_root": str(owned.get("repo_root") or ""),
                "since": str(owned.get("updated") or _iso(updated)), "live_status": live_status,
                "minutes_stuck": round(min(status_age, output_age, report_age), 1) if is_stuck else 0.0}
        slots.append(slot)
        if is_stuck:
            stuck.append({"worker": name, "task_id": slot["task_id"],
                          "minutes": slot["minutes_stuck"],
                          "recovery": {"step": "read-screen",
                                       "ladder": ["read its screen", "nudge it", "restart it at a task boundary"],
                                       "automatic_kill": False}})

    assignments: list[dict[str, Any]] = []
    assigned_refs: set[str] = set()
    planned_heavy = running_heavy
    devin_active = bool(devin.settings(policy).get("enabled")) and devin.promo_status(policy, now)["active"]
    idle = []
    for member in idle_workers:
        detail = _pace_detail(pace_report, member)
        if detail["pool"] == "devin" and not devin_active:
            continue
        role = member.get("role") or member["name"].rsplit("-", 1)[-1]
        idle.append((member["name"], role, detail))
    idle.sort(key=lambda worker: (PACE_ORDER.get(worker[2]["status"], 2), worker[0]))

    for index, (name, role, detail) in enumerate(idle):
        alternatives = idle[index + 1:] if detail["status"] == "ahead" else []

        def eligible(unit):
            return _assignment_allowed(role, unit, policy, detail["pool"]) and not any(
                _assignment_allowed(other_role, unit, policy, other_detail["pool"])
                for _, other_role, other_detail in alternatives
            )

        weights = ("heavy", "light") if planned_heavy < heavy_cap else ("light",)
        for wanted in weights:
            try:
                chosen = choose_unit(weight=wanted, running_heavy=planned_heavy, worker=role,
                                     exclude_refs=assigned_refs, eligible=eligible)
            except (NextUnitUnavailable, next_mod.NextError, StopIteration):
                continue
            except Exception as exc:
                warnings.append(f"{name}: hx next failed: {exc}")
                break
            actual = str(chosen.get("weight") or wanted)
            assignments.append({"worker": name, "weight": actual, "unit": chosen,
                                "hint": "matched" if chosen.get("worker_hint") == role else "fallback",
                                "pace": detail})
            assigned_refs.add(str(chosen.get("ref") or ""))
            if actual == "heavy":
                planned_heavy += 1
            break

    _save_state(state_file, {"version": STATE_VERSION, "workers": current_state})
    rows = {"heavy_cap": heavy_cap, "running_heavy": running_heavy,
            "planned_heavy": planned_heavy, "oneoff_count": int(oneoff_count),
            "free_memory_gb": free_gb, "slots": slots, "assignments": assignments,
            "stuck": stuck, "warnings": warnings,
            "pace_line": (pace_report or {}).get("line")}
    if split is not None:
        # measurement only: the split block is additive reporting and never
        # feeds back into slots, assignments, pace or any decision
        rows["split"] = split
    return rows


def format_snapshot(rows: dict[str, Any]) -> str:
    lines: list[str] = []
    if rows.get("pace_line"):
        lines.append(str(rows["pace_line"]))
    lines.append(f"heavy: {rows['running_heavy']} running / cap {rows['heavy_cap']} "
                 f"({rows['oneoff_count']} one-off)")
    for slot in rows["slots"]:
        task = f" task {slot['task_id']}" if slot.get("task_id") else ""
        lines.append(f"{slot['worker']}: {slot['state']}{task} since {slot['since']}")
    for assignment in rows["assignments"]:
        unit = assignment["unit"]
        pace_info = assignment.get("pace") or {}
        suffix = (
            f"; pace {pace_info['status']}: {pace_info['reason']}"
            if pace_info.get("status") else ""
        )
        lines.append(f"start on {assignment['worker']}: [{assignment['weight']}] "
                     f"{unit.get('source')} {unit.get('ref')}: {unit.get('title')} "
                     f"(hint {unit.get('worker_hint')}, {assignment['hint']}{suffix})")
    for item in rows["stuck"]:
        lines.append(f"stuck {item['worker']} for {item['minutes']}m: "
                     + " -> ".join(item["recovery"]["ladder"]))
    if isinstance(rows.get("split"), dict):
        from hx import family_usage as split_mod

        lines.append(split_mod.format_section(rows["split"]))
    return "\n".join(lines)


def command(as_json: bool = False) -> int:
    policy = usage.load_policy()
    report = pace.build(usage.usage_snapshot(policy), policy)
    prefix = usage.team_prefix(policy)
    members = list(usage.team_agents(prefix).values())
    from hx import family_usage as split_mod

    try:
        split_block = split_mod.measure(policy=policy, members=members)
    except Exception as exc:
        split_block = split_mod.unknown_split(
            reason=f"measurement setup failed closed: {type(exc).__name__}")
    rows = snapshot(ledger=ledger_mod.default_ledger(), members=members, policy=policy,
                    free_gb=usage.free_memory_gb(), oneoff_count=count_oneoff_processes(),
                    pace_report=report, split=split_block)
    print(json.dumps(rows, indent=2) if as_json else format_snapshot(rows))
    return 0
