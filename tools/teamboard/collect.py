"""Team board collector: one read-only JSON snapshot of live team work.

Sources: hc terminals, outbox records across project and worktree .hx folders,
routing logs, checkpoints, PROGRESS.md files, and the optional Jotarium
adapter. A live v1 refresh also records per-seat RAM in the team state directory.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Sequence

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from hx import busy_minutes, fly, host, ledger, seat_memory, team_structure, usage

from jotarium_adapter import JotariumAdapter, JotariumAdapterError

DEFAULT_PROJECTS_ROOT = "C:/Users/caspe/Documents/Projects"
DEFAULT_WORKTREES_ROOT = "C:/Users/caspe/.worktrees"
WINDOW_HOURS = 24.0
HISTORY_DAYS = 7
HEADLESS_ACTIVE_SECONDS = 900
WORKING_STATES = frozenset({"working", "busy", "running", "active"})
EXPECTED_ROLES = ("lead", "opencode", "devin", "codex")
REPORT_STATUS = re.compile(r"(?i)\bSTATUS\s*:\s*(done|blocked|discarded|failed|cancelled)\b")
REPORT_WHY = re.compile(
    r"(?is)\bWHY\s*:\s*(.*?)(?=\s+(?:CHANGED|TESTS|NOTES|STATUS|GOAL|PLAYBOOK|PRINCIPLES|NOTES|NEXT)\s*:|\r?\n\r?\n|$)"
)

BRIEF_POINTER = re.compile(r"([^\s`\"']*?\.hx[\\/]briefs[\\/]([A-Za-z0-9._-]+)\.md)")
REF_TEXT = re.compile(r"\b([PFQ])[-\s]?(\d+)\b", re.IGNORECASE)
JOTARIUM_LINE = re.compile(r"(?im)^\s*Jotarium\s*:\s*([^\r\n]+)")
_BRIEF_POINTER_MARK = re.compile(r"\.hx[\\/]briefs[\\/]", re.IGNORECASE)
PROGRESS_LINE = re.compile(r"(?m)^Progress:\s*(\d{1,3})\s*%\s*(.*?)\s*$")
H1_LINE = re.compile(r"(?m)^#\s+(.+?)\s*$")
GENERIC_HEADINGS = frozenset(
    {"goal", "do", "rules", "report", "done when", "invariants", "blast radius", "outside check"}
)
ACTIVE_STATES = frozenset({"delivered", "swept"})
REPORT_STATES = frozenset({"accepted", "delivered", "swept"})
POINTER_SKIP_STATES = frozenset({"pending", "queued-busy", "cancelled", "expired", "failed"})
LEDGER_OPEN_STATUSES = frozenset({"open", "assigned", "in_progress", "review"})
MAX_RUN_PROMPT_CHARS = 20000


@dataclass(frozen=True)
class BriefDelivery:
    ref: str
    root: Path
    brief_path: Path | None
    title: str | None
    delivered_at: datetime
    progress_declared: str | None
    record_id: str


@dataclass(frozen=True)
class ReportEvent:
    at: datetime
    sender: str
    body: str = ""


@dataclass(frozen=True)
class RoutingOutcome:
    at: datetime
    ref: str | None
    worker: str
    cwd: str
    ok: bool | None = None
    title: str | None = None
    decision_id: str | None = None
    failure: dict[str, str] | None = None


def parse_time(value: object) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat()


def canonical_ref(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    match = REF_TEXT.search(value)
    if match is None:
        return None
    return f"{match.group(1).upper()}-{int(match.group(2))}"


def one_line(value: object) -> str:
    if not isinstance(value, str):
        return ""
    return re.sub(r"\s+", " ", value).strip()


def extract_report_why(body: str) -> str:
    match = REPORT_WHY.search(body or "")
    return one_line(match.group(1)) if match else ""


def extract_report_status(body: str) -> str:
    match = REPORT_STATUS.search(body or "")
    return match.group(1).strip().lower() if match else "done"


def format_stamp(value: datetime) -> str:
    local = value.astimezone()
    return f"{local.day} {local.strftime('%b')} {local.strftime('%H:%M')}"


def sentence_with_stamp(core: str, tail: str, when: datetime) -> str:
    text = one_line(core).rstrip(". ")
    if not text:
        text = "Work update"
    return f"{text}. {tail}, {format_stamp(when)}"


def load_ledger_titles(roots: Sequence[Path]) -> dict[str, dict[str, Any]]:
    titles: dict[str, dict[str, Any]] = {}
    for root in roots:
        path = root / "ledger.json"
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
        except (OSError, ValueError):
            continue
        tasks = data.get("tasks") if isinstance(data, dict) else None
        if not isinstance(tasks, dict):
            continue
        for raw_id, task in tasks.items():
            if not isinstance(task, dict):
                continue
            raw = task.get("id") if isinstance(task.get("id"), str) else str(raw_id)
            ref = canonical_ref(raw) if REF_TEXT.search(raw) else None
            if ref is None:
                continue
            entry = {
                "title": one_line(task.get("title")),
                "owner": one_line(task.get("owner")),
                "status": one_line(task.get("status")).lower(),
                "updated": str(task.get("updated") or ""),
                "created": str(task.get("created") or ""),
                "root": str(root),
            }
            existing = titles.get(ref)
            if existing is None or (
                entry["status"] in LEDGER_OPEN_STATUSES
                and existing.get("status") not in LEDGER_OPEN_STATUSES
            ):
                titles[ref] = entry
    return titles


def agent_role(name: str, team: str) -> str:
    if team and name.startswith(team + "-"):
        return name[len(team) + 1 :]
    if name.startswith("dev-"):
        return name.split("-", 1)[1]
    return name


def agent_status_key(raw_status: object, *, present: bool = True) -> str:
    if not present:
        return "offline"
    value = str(raw_status or "").strip().lower()
    if value in WORKING_STATES:
        return "working"
    if value in {"", "offline", "closed", "exited", "missing", "unknown"}:
        return "offline"
    return "idle"


STATUS_WORD = {"working": "Working", "idle": "Idle", "offline": "Offline"}
DEVIN_CLOUD_WORKERS_ENV = "HX_DEVIN_CLOUD_WORKERS"
DEFAULT_DEVIN_CLOUD_WORKERS = Path.home() / ".herdr-team" / "devin-cloud-workers.json"


def _safe_label(value: object) -> str:
    if not isinstance(value, str):
        return ""
    return value if re.fullmatch(r"[A-Za-z0-9._-]+", value) else ""


def devin_cloud_workers_path() -> Path:
    override = os.environ.get(DEVIN_CLOUD_WORKERS_ENV)
    if override:
        return Path(override)
    return DEFAULT_DEVIN_CLOUD_WORKERS


def _devin_cloud_reason(slot: dict[str, Any]) -> str:
    for key in ("reason", "unavailable_reason", "status_reason", "message", "detail"):
        value = one_line(slot.get(key))
        if value:
            return value
    return ""


def read_devin_cloud_slots(path: Path) -> tuple[list[dict[str, Any]], str | None]:
    """Read the creator-owned Devin cloud slot registry. Never raises."""
    try:
        raw_text = path.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return [], f"Devin cloud registry missing: {path}"
    except OSError as exc:
        return [], f"Devin cloud registry unreadable: {path} ({exc})"
    try:
        data = json.loads(raw_text)
    except ValueError as exc:
        return [], f"Devin cloud registry unreadable: {path} ({one_line(str(exc))})"
    raw_slots = data.get("slots") if isinstance(data, dict) else None
    if not isinstance(raw_slots, list):
        return [], f"Devin cloud registry invalid: {path} (missing slots list)"
    slots: list[dict[str, Any]] = []
    for raw in raw_slots:
        if not isinstance(raw, dict):
            continue
        slot_name = one_line(raw.get("slot"))
        if not slot_name:
            continue
        raw_status = one_line(raw.get("status")).lower()
        reason = _devin_cloud_reason(raw)
        if raw_status == "attached":
            status_key, status_word = "idle", "Attached"
        elif raw_status == "attaching":
            status_key, status_word = "working", "Attaching"
        elif raw_status in {"busy", "working", "running"}:
            status_key, status_word = "working", "Working"
        elif raw_status in {"available", "idle"}:
            status_key, status_word = "idle", "Idle"
        elif raw_status == "unavailable":
            status_key = "offline"
            status_word = f"Unavailable: {reason}" if reason else "Unavailable"
        else:
            status_key = "offline"
            detail = reason or (f"unknown status: {raw_status}" if raw_status else "status missing")
            status_word = f"Unavailable: {detail}"
            reason = reason or detail
        billing_mode = one_line(raw.get("billing_mode"))
        session_raw = one_line(str(raw.get("session_id") or ""))
        current_task = one_line(raw.get("current_task")) or None
        pane_held = raw_status in {"attached", "attaching"} or (
            raw_status == "busy" and current_task in {"pane:dev-cloud1", "pane:dev-cloud2"}
        )
        session_id = None if pane_held else session_raw or None
        last_activity_raw = one_line(str(raw.get("last_activity") or ""))
        last_activity_at = parse_time(last_activity_raw)
        last_activity = iso(last_activity_at) if last_activity_at is not None else (last_activity_raw or None)
        repo = one_line(raw.get("repo")) or None
        slots.append(
            {
                "slot": slot_name,
                "status_key": status_key,
                "status_word": status_word,
                "billing_mode": billing_mode,
                "holder_name": _safe_label(raw.get("holder_name")) if raw_status == "attached" else "",
                "holder_terminal": _safe_label(raw.get("holder_terminal")) if raw_status == "attached" else "",
                "session_id": session_id,
                "current_task": current_task,
                "last_activity": last_activity,
                "last_activity_at": last_activity_at,
                "repo": repo,
                "unavailable_reason": reason or None,
            }
        )
    return slots, None


def _hc_exe() -> str | None:
    found = shutil.which("hc")
    if found:
        return found
    programs = Path(os.environ.get("LOCALAPPDATA") or "")
    for name in ("hc.exe", "hc"):
        candidate = programs / "Programs" / "herdr-core" / name
        if candidate.is_file():
            return str(candidate)
    return None


def _run_hc(args: Sequence[str], exe: str | None = None) -> Any:
    path = exe or _hc_exe()
    if not path:
        return None
    try:
        completed = subprocess.run(
            [path, *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0:
        return None
    try:
        return json.loads(completed.stdout)
    except ValueError:
        return None


def read_hc_workers(exe: str | None = None, *, trusted_team: str | None = None) -> list[dict[str, Any]]:
    if not busy_minutes.valid_team_label(trusted_team):
        trusted_team = None
    listing = _run_hc(["ls", "--json"], exe)
    if not isinstance(listing, dict):
        return []
    terminals = listing.get("terminals")
    if not isinstance(terminals, list):
        return []

    rows = [row for row in terminals if isinstance(row, dict) and isinstance(row.get("address"), str) and row.get("address")]
    address_counts: dict[str, int] = {}
    for row in rows:
        address = str(row.get("address") or "")
        address_counts[address] = address_counts.get(address, 0) + 1
    workers: list[dict[str, Any]] = []
    binding_candidates: list[tuple[int, dict[str, Any], dict[str, Any]]] = []
    for row in rows:
        address = row["address"]
        detail = _run_hc(["get", address, "--json"], exe)
        data = detail if isinstance(detail, dict) else row
        raw_labels = data.get("labels") if isinstance(data.get("labels"), dict) else {}
        if not raw_labels and isinstance(row.get("labels"), dict):
            raw_labels = row["labels"]
        if _safe_label(raw_labels.get("service")):
            continue
        team = _safe_label(raw_labels.get("team"))
        role = _safe_label(raw_labels.get("role"))
        name = data.get("name") if isinstance(data.get("name"), str) else row.get("name")
        if (not isinstance(name, str) or not name) and team and role:
            name = f"{team}-{role}"
        if not isinstance(name, str) or not name:
            continue
        status_raw = data.get("status") if isinstance(data.get("status"), dict) else {}
        state = str(status_raw.get("state") or row.get("status") or "unknown")
        app = str(status_raw.get("app") or row.get("agent") or "")
        raw_status_ms = data.get("status_ms")
        status_ms = (
            int(raw_status_ms)
            if isinstance(raw_status_ms, (int, float))
            and not isinstance(raw_status_ms, bool)
            else None
        )
        raw_turn = data.get("turn") if isinstance(data.get("turn"), int) else row.get("turn")
        turn = raw_turn if isinstance(raw_turn, int) and not isinstance(raw_turn, bool) else None
        workers.append(
            {
                "name": name,
                "agent": app,
                "terminal": address,
                "pid": data.get("pid") if isinstance(data.get("pid"), int) else None,
                "created_ms": data.get("created_ms"),
                "flying_holder": _safe_label(raw_labels.get("held_by")) or None,
                "flying_task": _safe_label(str(raw_labels.get("task") or "").lower()) or None,
                "cwd": str(data.get("cwd") or row.get("cwd") or ""),
                "status": state,
                "turn": turn,
                "title": str(data.get("title") or ""),
                "team": team,
                "role": role,
                "status_ms": status_ms,
                "session_id": None,
            }
        )
        if (
            trusted_team
            and address_counts.get(address) == 1
            and isinstance(detail, dict)
            and busy_minutes.terminal_detail_authorizes_binding(row, detail, trusted_team)
        ):
            binding_candidates.append((len(workers) - 1, row, detail))

    candidate_roles = [
        str((detail.get("labels") or {}).get("role") or "")
        for _index, _row, detail in binding_candidates
    ]
    binding_parents: dict[int, int] | None = None
    binding_msys: host._MsysParents | None = None
    for worker_index, _row, detail in binding_candidates:
        detail_role = str((detail.get("labels") or {}).get("role") or "")
        if candidate_roles.count(detail_role) != 1:
            continue
        try:
            if binding_parents is None:
                binding_parents = host._process_parents()
                binding_msys = host._MsysParents()
            session_id, _session_reason = host._hc_binding(detail, binding_parents, binding_msys)
        except (OSError, ValueError, AttributeError, subprocess.SubprocessError):
            session_id = None
        workers[worker_index]["session_id"] = session_id
    return workers


def find_roots(
    projects_root: Path | str | None = None,
    worktrees_root: Path | str | None = None,
) -> list[Path]:
    projects = Path(projects_root or DEFAULT_PROJECTS_ROOT)
    worktrees = Path(worktrees_root or DEFAULT_WORKTREES_ROOT)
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
        if key in seen:
            continue
        seen.add(key)
        found.append(path)
    return found


def _record_state(record: dict[str, Any]) -> str:
    state = record.get("state")
    if isinstance(state, str) and state:
        return state
    return "delivered" if record.get("delivered") else "pending"


def _delivery_time(record: dict[str, Any]) -> datetime | None:
    return (
        parse_time(record.get("delivered_at"))
        or parse_time(record.get("updated_at"))
        or parse_time(record.get("created_at"))
    )


def _report_time(record: dict[str, Any]) -> datetime | None:
    return (
        parse_time(record.get("created_at"))
        or parse_time(record.get("delivered_at"))
        or parse_time(record.get("updated_at"))
    )


def _activity_time(record: dict[str, Any]) -> datetime | None:
    times = [
        stamp
        for stamp in (
            parse_time(record.get("delivered_at")),
            parse_time(record.get("updated_at")),
            parse_time(record.get("created_at")),
        )
        if stamp is not None
    ]
    return max(times) if times else None


def iter_outbox_records(
    roots: Sequence[Path], *, not_before: datetime | None = None
) -> Iterable[tuple[Path, Path, dict[str, Any]]]:
    cutoff = not_before.timestamp() if not_before is not None else None
    for root in roots:
        outbox = root / "outbox"
        if not outbox.is_dir():
            continue
        try:
            sender_dirs = sorted(outbox.iterdir())
        except OSError:
            continue
        for sender_dir in sender_dirs:
            if not sender_dir.is_dir():
                continue
            try:
                files = sorted(sender_dir.glob("*.json"))
            except OSError:
                continue
            for path in files:
                if cutoff is not None:
                    try:
                        if path.stat().st_mtime < cutoff:
                            continue
                    except OSError:
                        continue
                try:
                    record = json.loads(path.read_bytes().decode("utf-8"))
                except (OSError, UnicodeDecodeError, ValueError):
                    continue
                if isinstance(record, dict):
                    yield root, path, record


def read_brief(path: Path | None) -> dict[str, Any]:
    if path is None:
        return {}
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {}
    title = None
    for match in H1_LINE.finditer(text):
        candidate = match.group(1).strip()
        if candidate.lower() in GENERIC_HEADINGS:
            continue
        title = candidate
        break
    ref = None
    jotarium = JOTARIUM_LINE.search(text)
    if jotarium is not None:
        ref = canonical_ref(jotarium.group(1))
    progress_declared = None
    for line in text.splitlines():
        match = re.match(r"(?i)^\s*Progress\s*:\s*(.+)$", line)
        if match is None:
            continue
        for raw in re.split(r"[\s`'\"]+", match.group(1)):
            token = raw.rstrip(".,;:)")
            if token.lower().endswith("progress.md"):
                progress_declared = token
                break
        if progress_declared:
            break
    return {"title": title, "ref": ref, "progress_declared": progress_declared}


def _brief_from_record(
    root: Path, body: str
) -> tuple[str, Path | None, str | None, str | None] | None:
    matches = list(BRIEF_POINTER.finditer(body))
    if not matches:
        return None
    match = matches[-1]
    raw_pointer = match.group(1).rstrip(".,;:)]}")
    filename = match.group(2)
    candidates: list[Path] = []
    pointer = Path(raw_pointer)
    if pointer.is_absolute():
        candidates.append(pointer)
    else:
        candidates.append(root.parent / raw_pointer)
        candidates.append(root / "briefs" / filename)
    brief_path: Path | None = None
    for candidate in candidates:
        try:
            if candidate.is_file():
                brief_path = candidate
                break
        except OSError:
            continue
    if brief_path is None:
        fallback = root / "briefs" / filename
        if fallback.is_file():
            brief_path = fallback
    meta = read_brief(brief_path)
    ref = meta.get("ref") or canonical_ref(filename)
    if not ref:
        return None
    return ref, brief_path, meta.get("title"), meta.get("progress_declared")


def resolve_person(raw: object, names: set[str], roles: dict[str, set[str]]) -> str | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    value = raw.strip()
    if value in names:
        return value
    candidates = roles.get(value)
    if candidates and len(candidates) == 1:
        return next(iter(candidates))
    matches = [name for name in names if name.endswith("-" + value)]
    if len(matches) == 1:
        return matches[0]
    return None


def checkpoint_time(root: Path, ref: str) -> datetime | None:
    path = root / "checkpoints" / f"{ref}.md"
    try:
        if path.is_file():
            return datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
    except OSError:
        return None
    return None


def find_progress_file(
    project_root: Path,
    ref: str,
    declared: str | None,
    artifact_cache: dict[str, dict[str, Path]] | None = None,
) -> Path | None:
    candidates: list[Path] = []
    if declared:
        declared_path = Path(declared)
        candidates.append(declared_path if declared_path.is_absolute() else project_root / declared)
    artifacts = project_root / ".artifacts"
    direct = artifacts / ref / "PROGRESS.md"
    candidates.append(direct)
    for candidate in candidates:
        try:
            if candidate.is_file():
                return candidate
        except OSError:
            continue
    key = str(artifacts)
    if artifact_cache is not None:
        mapping = artifact_cache.get(key)
        if mapping is None:
            mapping = {}
            try:
                with os.scandir(artifacts) as entries:
                    for entry in entries:
                        try:
                            if entry.is_dir():
                                mapping[entry.name.casefold()] = Path(entry.path)
                        except OSError:
                            continue
            except OSError:
                pass
            artifact_cache[key] = mapping
    else:
        mapping = {}
        try:
            with os.scandir(artifacts) as entries:
                for entry in entries:
                    try:
                        if entry.is_dir():
                            mapping[entry.name.casefold()] = Path(entry.path)
                    except OSError:
                        continue
        except OSError:
            pass
    matched = mapping.get(ref.casefold())
    if matched is not None:
        candidate = matched / "PROGRESS.md"
        try:
            if candidate.is_file():
                return candidate
        except OSError:
            pass
    return None


def read_reported_progress(path: Path | None) -> dict[str, Any] | None:
    if path is None:
        return None
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    matches = list(PROGRESS_LINE.finditer(text))
    for match in reversed(matches):
        percent = int(match.group(1))
        if 0 <= percent <= 100:
            return {
                "percent": percent,
                "source": "reported",
                "note": match.group(2).strip(),
            }
    return None


def project_from_path(value: str | Path) -> tuple[str, str]:
    if not value:
        return "", ""
    path = Path(value)
    parts = list(path.parts)
    lowered = [part.lower() for part in parts]
    if ".worktrees" in lowered:
        index = lowered.index(".worktrees")
        if index + 2 < len(parts):
            return f"{parts[index + 1]}/{parts[index + 2]}", str(path)
    if "projects" in lowered:
        index = lowered.index("projects")
        if index + 1 < len(parts):
            return parts[index + 1], str(path)
    try:
        if path.resolve() == Path.home().resolve():
            return "", str(path)
    except OSError:
        pass
    return (path.name or str(path)), str(path)


def _hc_time(worker: dict[str, Any]) -> datetime | None:
    value = worker.get("status_ms")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            return datetime.fromtimestamp(value / 1000.0, timezone.utc)
        except (OSError, OverflowError, ValueError):
            return None
    if isinstance(value, str):
        return parse_time(value)
    return None


def read_routing(root: Path) -> list[dict[str, Any]]:
    path = root / "routing.jsonl"
    if not path.is_file():
        return []
    rows: list[dict[str, Any]] = []
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    data = json.loads(line)
                except ValueError:
                    continue
                if isinstance(data, dict):
                    rows.append(data)
    except OSError:
        return rows
    return rows


def _run_started_at(run_dir: Path, fallback: datetime) -> datetime:
    match = re.match(r"hx-(\d{8})-(\d{6})", run_dir.name)
    if match:
        try:
            return datetime.strptime(match.group(1) + match.group(2), "%Y%m%d%H%M%S").replace(
                tzinfo=timezone.utc
            )
        except ValueError:
            pass
    return fallback


def _signal_payload(
    signals: Iterable[tuple[datetime, str]], now: datetime
) -> dict[str, Any]:
    ordered = [item for item in signals if item[0] is not None]
    if not ordered:
        return {"at": None, "source": None, "age_seconds": None, "age_minutes": None}
    at, source = max(ordered, key=lambda item: item[0])
    age_seconds = max(0, int((now - at).total_seconds()))
    return {
        "at": iso(at),
        "source": source,
        "age_seconds": age_seconds,
        "age_minutes": int(round(age_seconds / 60.0)),
    }


def _mtime(path: Path | None) -> datetime | None:
    if path is None:
        return None
    try:
        return datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
    except OSError:
        return None


def _v1_hierarchy(workers: list[dict], team: str) -> dict | None:
    team_workers = {worker["role"]: worker for worker in workers
                    if worker.get("team") == team and worker.get("role")}
    try:
        policy = usage.load_policy(Path(__file__).resolve().parents[2] / "policy.json")
    except (OSError, ValueError):
        return None
    specs = team_structure.v1_seats(policy, team_workers)
    if not specs:
        return None
    lead_role = str(policy.get("lead_role", "lead"))
    ram = seat_memory.record("board", team, list(team_workers.values()))
    spaces: dict[str, list[dict]] = {}
    for role, spec in {lead_role: {"space": "Leads"}, **specs}.items():
        worker = team_workers.get(role)
        name = worker["name"] if worker else f"{team}-{role}"
        spaces.setdefault(spec["space"], []).append({
            "name": name, "role": role, "slot": spec.get("slot"),
            "status": worker.get("status") if worker else "offline",
            "resident_bytes": ram["seat_bytes"].get(name),
        })
    try:
        flying = fly.status(team, team_workers.get("opencode", {}))
    except (OSError, ValueError, ledger.LockTimeout):
        flying = {"holder": None, "task": None, "unknown": True}
    return {"structure": "v1", "free_gb": ram["free_gb"], "flying": flying,
            "spaces": [{"name": name, "seats": seats} for name, seats in spaces.items()]}


def collect(
    *,
    now: datetime | None = None,
    roots: Sequence[Path] | None = None,
    hc_workers: list[dict[str, Any]] | None = None,
    adapter: JotariumAdapter | None = None,
    window_hours: float = WINDOW_HOURS,
    busy_reader: Any = None,
    busy_timezone: str = "UTC",
    trusted_team: str | None = None,
) -> dict[str, Any]:
    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    if not isinstance(trusted_team, str) or not busy_minutes.valid_team_label(trusted_team):
        trusted_team = None
    root_list = [Path(root) for root in (roots if roots is not None else find_roots())]
    workers_raw = list(hc_workers) if hc_workers is not None else read_hc_workers(trusted_team=trusted_team)
    jotarium = adapter or JotariumAdapter.off()
    window = timedelta(hours=window_hours)
    cutoff = current - window
    history_cutoff = current - timedelta(days=HISTORY_DAYS)
    ledger_titles = load_ledger_titles(root_list)

    names = {str(w.get("name")) for w in workers_raw if w.get("name")}
    roles: dict[str, set[str]] = {}
    for worker in workers_raw:
        name = str(worker.get("name") or "")
        if not name:
            continue
        role = worker.get("role")
        if not isinstance(role, str) or not role:
            role = name.split("-", 1)[1] if "-" in name else name
        roles.setdefault(role, set()).add(name)

    adapter_cache: dict[str, dict[str, Any] | None] = {}
    card_cache: dict[str, dict[str, Any] | None] = {}
    adapter_errors: list[str] = []
    artifact_cache: dict[str, dict[str, Path]] = {}

    def lookup_meta(ref: str) -> dict[str, Any] | None:
        if jotarium.mode == "off":
            return None
        if ref in adapter_cache:
            return adapter_cache[ref]
        try:
            meta = jotarium.lookup(ref)
        except JotariumAdapterError as exc:
            adapter_errors.append(f"{ref}: {exc}")
            meta = None
        adapter_cache[ref] = meta
        return meta

    def lookup_card(ref: str) -> dict[str, Any] | None:
        if jotarium.mode == "off":
            return None
        if ref in card_cache:
            return card_cache[ref]
        try:
            meta = jotarium.card(ref)
        except JotariumAdapterError as exc:
            adapter_errors.append(f"{ref}: {exc}")
            meta = None
        card_cache[ref] = meta
        return meta

    def ledger_touched_at(entry: dict[str, Any]) -> datetime | None:
        return parse_time(entry.get("updated")) or parse_time(entry.get("created"))

    def ledger_item_not_finished(ref: str) -> bool:
        meta = lookup_meta(ref)
        if isinstance(meta, dict):
            status = str(meta.get("status") or "").lower()
            if status in {"done", "cancelled", "canceled", "completed", "closed"}:
                return False
        return True

    def ledger_task_is_current(ref: str, entry: dict[str, Any]) -> bool:
        if entry.get("status") not in LEDGER_OPEN_STATUSES:
            return False
        touched = ledger_touched_at(entry)
        if touched is None or touched < current - timedelta(hours=24) or touched > current + timedelta(minutes=5):
            return False
        return ledger_item_not_finished(ref)

    def resolve_ledger_owner(ref: str) -> str | None:
        entry = ledger_titles.get(ref)
        if not isinstance(entry, dict) or not ledger_task_is_current(ref, entry):
            return None
        owner = entry.get("owner") or ""
        if not owner:
            return None
        resolved = resolve_person(owner, names, roles)
        if resolved:
            return resolved
        return resolve_person(owner.split("-", 1)[0], names, roles)

    def current_ledger_task(worker_name: str) -> tuple[str, dict[str, Any], datetime] | None:
        best: tuple[str, dict[str, Any], datetime] | None = None
        for ref, entry in ledger_titles.items():
            if not isinstance(entry, dict):
                continue
            owner = entry.get("owner") or ""
            if not owner:
                continue
            owner_name = resolve_person(owner, names, roles) or resolve_person(owner.split("-", 1)[0], names, roles)
            if owner_name != worker_name:
                continue
            if not ledger_task_is_current(ref, entry):
                continue
            touched = ledger_touched_at(entry)
            if touched is None:
                continue
            if best is None or touched > best[2]:
                best = (ref, entry, touched)
        return best

    briefs: dict[str, list[BriefDelivery]] = {name: [] for name in names}
    reports: dict[str, list[ReportEvent]] = {name: [] for name in names}
    outbox_signals: dict[str, list[tuple[datetime, str]]] = {name: [] for name in names}
    brief_log: list[tuple[str, str, str | None, Path, datetime]] = []
    report_log: list[tuple[datetime, str, Path, str]] = []
    seen_people: set[str] = set(names)

    for root, path, record in iter_outbox_records(root_list, not_before=history_cutoff):
        state = _record_state(record)
        body = str(record.get("body") or record.get("text") or "")
        sender = resolve_person(record.get("sender"), names, roles)
        target = resolve_person(record.get("target"), names, roles)
        raw_sender = str(record.get("sender") or "")
        raw_target = str(record.get("target") or "")
        for raw_person in (raw_sender, raw_target):
            if _safe_label(raw_person):
                seen_people.add(raw_person)
        activity = _activity_time(record)
        if activity is not None and state in ACTIVE_STATES | REPORT_STATES:
            if sender is not None:
                outbox_signals[sender].append((activity, "outbox"))
            if target is not None:
                outbox_signals[target].append((activity, "outbox"))
        is_report = body.lstrip().lower().startswith("[team report")
        found = _brief_from_record(root, body) if (not is_report and _BRIEF_POINTER_MARK.search(body)) else None
        if found is not None:
            ref, brief_path, title, declared = found
            recipient = resolve_ledger_owner(ref) or target
            delivered = _delivery_time(record)
            brief_record_id = str(record.get("id") or path.stem)
            if state in ACTIVE_STATES and delivered is not None and (
                recipient is not None or target is not None or raw_target
            ):
                brief_log.append((recipient or target or raw_target, ref, title, root, delivered))
                if recipient is not None:
                    briefs[recipient].append(
                        BriefDelivery(
                            ref=ref,
                            root=root,
                            brief_path=brief_path,
                            title=title,
                            delivered_at=delivered,
                            progress_declared=declared,
                            record_id=brief_record_id,
                        )
                    )
            elif state not in POINTER_SKIP_STATES and recipient is not None:
                sent_at = activity or delivered
                if sent_at is not None:
                    brief_log.append((recipient, ref, title, root, sent_at))
                    briefs[recipient].append(
                        BriefDelivery(
                            ref=ref,
                            root=root,
                            brief_path=brief_path,
                            title=title,
                            delivered_at=sent_at,
                            progress_declared=declared,
                            record_id=brief_record_id,
                        )
                    )
        if state in REPORT_STATES and body.lstrip().lower().startswith("[team report"):
            reported_at = _report_time(record)
            if reported_at is not None:
                if sender is not None:
                    reports[sender].append(ReportEvent(at=reported_at, sender=sender, body=body))
                if raw_sender or sender:
                    report_log.append((reported_at, sender or raw_sender, root, body))

    routing_by_root: list[tuple[Path, list[dict[str, Any]]]] = []
    routing_outcomes: list[tuple[RoutingOutcome, Path]] = []
    for root in root_list:
        rows = read_routing(root)
        routing_by_root.append((root, rows))
        for row in rows:
            if row.get("kind") != "outcome":
                continue
            at = parse_time(row.get("ts"))
            if at is None:
                continue
            raw_ok = row.get("ok")
            raw_failure = row.get("failure") if isinstance(row.get("failure"), dict) else None
            failure = None
            if raw_failure is not None:
                failure = {
                    "kind": str(raw_failure.get("kind") or "tool"),
                    "reason": str(raw_failure.get("reason") or "failed"),
                }
            outcome = RoutingOutcome(
                at=at,
                ref=canonical_ref(row.get("task_id")) if row.get("task_id") else None,
                worker=str(row.get("worker") or ""),
                cwd=str(row.get("cwd") or ""),
                ok=raw_ok if isinstance(raw_ok, bool) else None,
                title=str(row.get("title")) if isinstance(row.get("title"), str) else None,
                decision_id=str(row.get("decision_id") or "") or None,
                failure=failure,
            )
            routing_outcomes.append((outcome, root))

    def title_for(
        ref: str | None, fallback: str | None = None, *, card: bool = False
    ) -> tuple[str | None, str | None]:
        meta = (lookup_card(ref) if card else lookup_meta(ref)) if ref else None
        if meta and meta.get("title"):
            return str(meta["title"]), "jotarium"
        if fallback:
            return one_line(fallback), "brief"
        if ref and ref in ledger_titles and ledger_titles[ref].get("title"):
            return ledger_titles[ref]["title"], "ledger"
        return None, None

    def enrich_task(
        ref: str,
        title: str | None,
        brief_path: Path | None = None,
        brief_at: datetime | None = None,
    ) -> dict[str, Any]:
        meta = lookup_meta(ref)
        chosen_title, title_source = title_for(ref, title)
        task: dict[str, Any] = {
            "ref": ref,
            "title": chosen_title,
            "title_source": title_source,
            "parent_chain": list(meta.get("parent_chain") or []) if meta else [],
            "blockers_waiting_on_creator": list(meta.get("blockers_waiting_on_creator") or [])
            if meta
            else [],
        }
        if brief_path is not None:
            task["brief_path"] = str(brief_path)
        if brief_at is not None:
            task["brief_at"] = iso(brief_at)
        return task

    def infer_progress(
        brief: BriefDelivery,
        *,
        active: bool,
        ended_by: str | None,
        progress_file: Path | None,
        hc_at: datetime | None,
        extra_signals: Sequence[tuple[datetime, str]],
    ) -> dict[str, Any]:
        reported = read_reported_progress(progress_file)
        if not active and ended_by is not None:
            return {
                "percent": 100,
                "source": "inferred",
                "stage": "reported",
                "note": f"ended by {ended_by}",
            }
        if reported is not None:
            return reported
        if progress_file is not None:
            return {
                "percent": 50,
                "source": "inferred",
                "stage": "started",
                "note": "started (no Progress line)",
            }
        if hc_at is not None and hc_at > brief.delivered_at:
            return {
                "percent": 50,
                "source": "inferred",
                "stage": "started",
                "note": "started (no Progress line)",
            }
        if any(at > brief.delivered_at for at, source in extra_signals if source != "outbox"):
            return {
                "percent": 50,
                "source": "inferred",
                "stage": "started",
                "note": "started (no Progress line)",
            }
        return {
            "percent": 10,
            "source": "inferred",
            "stage": "briefed",
            "note": "brief delivered",
        }

    def outcomes_for(
        ref: str, project_path: str, worker_name: str, agent: str
    ) -> list[tuple[datetime, str]]:
        normalized_path = os.path.normcase(os.path.normpath(project_path)) if project_path else ""
        families = {
            value.lower()
            for value in (
                agent,
                "claude" if agent.lower() == "claude-code" else agent,
                worker_name.split("-", 1)[1] if worker_name.startswith("dev-") else worker_name,
            )
            if value
        }
        found: list[tuple[datetime, str]] = []
        for outcome, _root in routing_outcomes:
            cwd_match = bool(
                normalized_path
                and outcome.cwd
                and os.path.normcase(os.path.normpath(outcome.cwd)) == normalized_path
            )
            ref_match = outcome.ref == ref
            if not ref_match and not cwd_match:
                continue
            if outcome.worker and families and outcome.worker.lower() not in families:
                continue
            found.append((outcome.at, "routing"))
        return found

    workers_out: list[dict[str, Any]] = []
    for worker in workers_raw:
        name = str(worker.get("name") or "")
        if not name:
            continue
        agent = str(worker.get("agent") or "")
        hc_at = _hc_time(worker)
        worker_briefs = sorted(briefs.get(name, []), key=lambda item: item.delivered_at)
        active_brief: BriefDelivery | None = None
        last_task_payload: dict[str, Any] | None = None
        worker_out: dict[str, Any] = {
            "name": name,
            "agent": agent,
            "terminal": worker.get("terminal"),
            "cwd": worker.get("cwd"),
            "status": worker.get("status"),
            "turn": worker.get("turn"),
            "title": worker.get("title") or "",
            "project": None,
            "project_path": None,
            "project_source": None,
            "task": None,
            "progress": None,
            "last_signal": _signal_payload([], current),
            "last_task": None,
        }
        if worker_briefs:
            latest = worker_briefs[-1]
            end_events: list[tuple[datetime, str]] = []
            for report in reports.get(name, []):
                if report.at < latest.delivered_at:
                    continue
                named_refs = {
                    f"{match.group(1).upper()}-{int(match.group(2))}"
                    for match in REF_TEXT.finditer(report.body or "")
                }
                if named_refs and latest.ref not in named_refs:
                    continue
                end_events.append((report.at, "report"))
            checkpoint_at = checkpoint_time(latest.root, latest.ref)
            if checkpoint_at is not None and checkpoint_at >= latest.delivered_at:
                end_events.append((checkpoint_at, "checkpoint"))
            end_events.sort(key=lambda item: item[0])
            project_root = latest.root.parent
            project_name, project_path = project_from_path(project_root)
            progress_file = find_progress_file(
                project_root, latest.ref, latest.progress_declared, artifact_cache
            )
            progress_at = _mtime(progress_file)
            signals: list[tuple[datetime, str]] = [(latest.delivered_at, "outbox")]
            signals.extend(outbox_signals.get(name, []))
            if progress_at is not None:
                signals.append((progress_at, "progress"))
            if checkpoint_at is not None:
                signals.append((checkpoint_at, "checkpoint"))
            if hc_at is not None:
                signals.append((hc_at, "hc"))
            outcome_signals = outcomes_for(latest.ref, project_path, name, agent)
            signals.extend(outcome_signals)
            if end_events:
                ended_at, ended_by = end_events[0]
                last_progress = infer_progress(
                    latest,
                    active=False,
                    ended_by=ended_by,
                    progress_file=progress_file,
                    hc_at=hc_at,
                    extra_signals=signals,
                )
                task = enrich_task(latest.ref, latest.title, latest.brief_path, latest.delivered_at)
                task_signal_times = [latest.delivered_at, ended_at]
                if progress_at is not None:
                    task_signal_times.append(progress_at)
                if checkpoint_at is not None:
                    task_signal_times.append(checkpoint_at)
                task_signal_times.extend(item[0] for item in outcome_signals)
                newest = max(task_signal_times)
                if newest >= cutoff:
                    last_task_payload = {
                        **task,
                        "brief_at": iso(latest.delivered_at),
                        "ended_at": iso(ended_at),
                        "ended_by": ended_by,
                        "progress": last_progress,
                    }
            else:
                active_brief = latest
                progress = infer_progress(
                    latest,
                    active=True,
                    ended_by=None,
                    progress_file=progress_file,
                    hc_at=hc_at,
                    extra_signals=signals,
                )
                worker_out["project"] = project_name
                worker_out["project_path"] = project_path
                worker_out["project_source"] = "brief"
                worker_out["task"] = enrich_task(latest.ref, latest.title, latest.brief_path, latest.delivered_at)
                worker_out["progress"] = progress
                worker_out["last_signal"] = _signal_payload(signals, current)
                worker_out["last_task"] = None
        if active_brief is None and last_task_payload is None:
            project_name, project_path = project_from_path(str(worker.get("cwd") or ""))
            worker_out["project"] = project_name or None
            worker_out["project_path"] = project_path or None
            worker_out["project_source"] = "cwd" if project_name else None
            signals = list(outbox_signals.get(name, []))
            if hc_at is not None:
                signals.append((hc_at, "hc"))
            if project_path:
                for outcome, _root in routing_outcomes:
                    if outcome.cwd and os.path.normcase(os.path.normpath(outcome.cwd)) == os.path.normcase(os.path.normpath(project_path)):
                        if not outcome.worker or outcome.worker.lower() == agent.lower():
                            signals.append((outcome.at, "routing"))
            worker_out["last_signal"] = _signal_payload(signals, current)
        if active_brief is None and last_task_payload is not None:
            worker_out["last_task"] = last_task_payload
            worker_out["project"] = project_from_path(last_task_payload.get("brief_path") or "")[0] or None
            last_brief = worker_briefs[-1]
            project_name, project_path = project_from_path(last_brief.root.parent)
            worker_out["project"] = project_name
            worker_out["project_path"] = project_path
            worker_out["project_source"] = "brief"
            signals = list(outbox_signals.get(name, []))
            if hc_at is not None:
                signals.append((hc_at, "hc"))
            progress_file = find_progress_file(
                last_brief.root.parent, last_brief.ref, last_brief.progress_declared, artifact_cache
            )
            progress_at = _mtime(progress_file)
            if progress_at is not None:
                signals.append((progress_at, "progress"))
            checkpoint_at = checkpoint_time(last_brief.root, last_brief.ref)
            if checkpoint_at is not None:
                signals.append((checkpoint_at, "checkpoint"))
            signals.extend(outcomes_for(last_brief.ref, project_path, name, agent))
            worker_out["last_signal"] = _signal_payload(signals, current)
        if active_brief is None and worker_out.get("task") is None:
            ledger_task = current_ledger_task(name)
            if ledger_task is not None:
                ledger_ref, ledger_entry, ledger_touched = ledger_task
                ledger_root = Path(str(ledger_entry.get("root") or ""))
                project_name, project_path = project_from_path(ledger_root.parent if ledger_root.name == ".hx" else ledger_root)
                worker_out["project"] = project_name or None
                worker_out["project_path"] = project_path or None
                worker_out["project_source"] = "ledger"
                worker_out["task"] = enrich_task(ledger_ref, ledger_entry.get("title") or None, None, ledger_touched)
                worker_out["progress"] = None
                signals = list(outbox_signals.get(name, []))
                if hc_at is not None:
                    signals.append((hc_at, "hc"))
                signals.append((ledger_touched, "ledger"))
                worker_out["last_signal"] = _signal_payload(signals, current)
        workers_out.append(worker_out)

    run_task_keys: set[tuple[str, str]] = set()
    run_entries: list[dict[str, Any]] = []
    for root in root_list:
        runs_dir = root / "runs"
        if not runs_dir.is_dir():
            continue
        try:
            entries = sorted(runs_dir.iterdir())
        except OSError:
            continue
        for run_dir in entries:
            if not run_dir.is_dir():
                continue
            prompt = run_dir / "prompt.md"
            if not prompt.is_file():
                continue
            final = run_dir / "final.md"
            final_at = _mtime(final) if final.exists() else None
            if final_at is not None and final_at < cutoff:
                continue
            try:
                prompt_text = prompt.read_text(encoding="utf-8", errors="replace")[:MAX_RUN_PROMPT_CHARS]
            except OSError:
                continue
            prompt_at = _mtime(prompt)
            if prompt_at is None:
                continue
            sender_match = re.search(r"You are (ocrun-[A-Za-z0-9_-]+)", prompt_text)
            sender = sender_match.group(1) if sender_match else run_dir.name
            worker_match = re.match(r"ocrun-([A-Za-z0-9]+)-hx-", sender)
            if worker_match:
                worker = worker_match.group(1)
            elif (run_dir / "devin-config.json").exists():
                worker = "devin"
            else:
                worker = "headless"
            ref = None
            jotarium_match = re.search(r"Jotarium\s*:\s*([^\r\n]+)", prompt_text, re.IGNORECASE)
            if jotarium_match is not None:
                ref = canonical_ref(jotarium_match.group(1))
            if ref is None:
                pointer = BRIEF_POINTER.search(prompt_text)
                if pointer is not None:
                    ref = canonical_ref(pointer.group(2))
            if ref is None:
                continue
            project_root = root.parent
            brief_path = root / "briefs" / f"{ref}.md"
            meta = read_brief(brief_path if brief_path.is_file() else None)
            progress_file = find_progress_file(
                project_root, ref, meta.get("progress_declared"), artifact_cache
            )
            progress_at = _mtime(progress_file)
            signals = [(prompt_at, "outbox")]
            if progress_at is not None:
                signals.append((progress_at, "progress"))
            started = _run_started_at(run_dir, prompt_at)
            project_name, project_path = project_from_path(project_root)
            if final_at is not None:
                failed_outcome = None
                for outcome, outcome_root in routing_outcomes:
                    if outcome_root != root or outcome.ref != ref or outcome.ok is not False:
                        continue
                    if outcome.worker and worker and outcome.worker.lower() != worker.lower():
                        continue
                    if outcome.at < started - timedelta(minutes=10) or outcome.at > final_at + timedelta(minutes=10):
                        continue
                    if failed_outcome is None or outcome.at > failed_outcome.at:
                        failed_outcome = outcome
                failure = failed_outcome.failure if failed_outcome is not None else None
                if failed_outcome is not None:
                    reason = (failure or {}).get("reason", "failed")
                    progress = {
                        "percent": 100,
                        "source": "inferred",
                        "stage": "failed",
                        "note": f"failed: {reason}",
                    }
                    state = "failed"
                    ok = False
                else:
                    progress = {
                        "percent": 100,
                        "source": "inferred",
                        "stage": "reported",
                        "note": "run finished",
                    }
                    state = "finished"
                    ok = True
                signals.append((final_at, "outcome"))
                entry = {
                    "run": sender,
                    "worker": worker,
                    "model": None,
                    "method": None,
                    "decision_id": failed_outcome.decision_id if failed_outcome is not None else None,
                    "started_at": iso(started),
                    "project": project_name,
                    "project_path": project_path,
                    "task": enrich_task(
                        ref,
                        meta.get("title"),
                        brief_path if brief_path.is_file() else None,
                        started,
                    ),
                    "progress": progress,
                    "last_signal": _signal_payload(signals, current),
                    "source": "run-dir",
                    "state": state,
                    "ok": ok,
                    "failure": failure if failed_outcome is not None else None,
                    "ended_at": iso(final_at),
                }
                run_task_keys.add((str(root), ref))
                run_entries.append(entry)
                continue
            reported = read_reported_progress(progress_file)
            if reported is not None:
                progress = reported
            else:
                progress = {
                    "percent": 50,
                    "source": "inferred",
                    "stage": "started",
                    "note": "headless run active (no Progress line)",
                }
            run_task_keys.add((str(root), ref))
            run_entries.append(
                {
                    "run": sender,
                    "worker": worker,
                    "model": None,
                    "method": None,
                    "decision_id": None,
                    "started_at": iso(started),
                    "project": project_name,
                    "project_path": project_path,
                    "task": enrich_task(
                        ref,
                        meta.get("title"),
                        brief_path if brief_path.is_file() else None,
                        started,
                    ),
                    "progress": progress,
                    "last_signal": _signal_payload(signals, current),
                    "source": "run-dir",
                    "state": "running",
                }
            )

    headless_out: list[dict[str, Any]] = []
    for entry in run_entries:
        last = entry["last_signal"]
        if last.get("at") is None:
            continue
        age = int(last.get("age_seconds") or 0)
        if age > window_hours * 3600:
            continue
        headless_out.append(entry)

    headless_out.sort(key=lambda item: item["last_signal"].get("at") or "", reverse=True)

    history: list[dict[str, Any]] = []

    def add_history(
        at: datetime,
        *,
        worker: str,
        project: str,
        ref: str | None,
        title: str | None,
        summary: str,
        source: str,
        ok: bool | None = True,
        event: str | None = None,
        why: str | None = None,
        detail: str | None = None,
    ) -> None:
        if at < history_cutoff or at > current + timedelta(minutes=5):
            return
        history.append(
            {
                "at": iso(at),
                "worker": worker,
                "project": project or None,
                "ref": ref,
                "title": title,
                "summary": summary,
                "detail": detail or summary,
                "source": source,
                "ok": ok,
                "event": event or source,
                "why": why,
            }
        )

    for root in root_list:
        checkpoints = root / "checkpoints"
        if not checkpoints.is_dir():
            continue
        try:
            files = sorted(checkpoints.glob("*.md"))
        except OSError:
            continue
        for path in files:
            when = _mtime(path)
            if when is None or when < history_cutoff:
                continue
            ref = canonical_ref(path.stem)
            if not ref:
                continue
            try:
                text = path.read_bytes().decode("utf-8", errors="replace")
            except OSError:
                continue
            owner_match = re.search(r"(?im)^##\s+Owner\s*\r?\n+\s*(\S+)", text)
            objective_match = re.search(r"(?im)^##\s+Objective\s*\r?\n+\s*([^\r\n]+)", text)
            owner = owner_match.group(1).strip() if owner_match else ""
            brief_path = root / "briefs" / f"{ref}.md"
            meta = read_brief(brief_path if brief_path.is_file() else None)
            project_name, _project_path = project_from_path(root.parent)
            title, _title_source = title_for(ref, meta.get("title"), card=True)
            detail_text = one_line(objective_match.group(1)) if objective_match else ""
            if not detail_text:
                jmeta = lookup_meta(ref)
                closing = jmeta.get("closing_comment") if isinstance(jmeta, dict) else None
                if isinstance(closing, dict):
                    detail_text = one_line(closing.get("body"))
            core = f"{title}: {detail_text}" if title and detail_text else (title or detail_text or "Checkpoint saved")
            add_history(
                when,
                worker=owner or "unknown",
                project=project_name,
                ref=ref,
                title=title,
                summary=sentence_with_stamp(core, "Checkpoint", when),
                detail=sentence_with_stamp(detail_text or "Checkpoint saved", "Checkpoint", when),
                source="checkpoint",
                event="checkpoint",
            )

    for at, worker, root, body in report_log:
        candidates = [
            (delivered, brief_ref, brief_title, brief_root)
            for target, brief_ref, brief_title, brief_root, delivered in brief_log
            if target == worker and delivered <= at
        ]
        matched = max(candidates, key=lambda item: item[0]) if candidates else None
        body_ref = None
        for match in REF_TEXT.finditer(body or ""):
            body_ref = f"{match.group(1).upper()}-{int(match.group(2))}"
            break
        ref = matched[1] if matched is not None else body_ref
        fallback_title = matched[2] if matched is not None else None
        if matched is not None:
            project_name, _ = project_from_path(matched[3].parent)
        else:
            project_name, _ = project_from_path(root.parent)
        title, _title_source = title_for(ref, fallback_title, card=True)
        why = extract_report_why(body)
        detail_text = why
        if not detail_text and ref:
            jmeta = lookup_meta(ref)
            closing = jmeta.get("closing_comment") if isinstance(jmeta, dict) else None
            if isinstance(closing, dict):
                detail_text = one_line(closing.get("body"))
        status_word_raw = extract_report_status(body)
        status_word = {
            "done": "Done",
            "blocked": "Blocked",
            "discarded": "Discarded",
            "failed": "Failed",
            "cancelled": "Cancelled",
        }.get(status_word_raw, status_word_raw.capitalize())
        if title and detail_text:
            core = f"{title}: {detail_text}"
        elif title:
            core = title
        elif detail_text:
            core = detail_text
        else:
            core = f"Work on {ref}" if ref else "Work update"
        detail_core = detail_text or (f"Work on {ref}" if ref else "Work update")
        add_history(
            at,
            worker=worker,
            project=project_name,
            ref=ref,
            title=title,
            summary=sentence_with_stamp(core, status_word, at),
            detail=sentence_with_stamp(detail_core, status_word, at),
            source="report",
            ok=status_word_raw not in {"blocked", "failed", "discarded", "cancelled"},
            event=f"reported {status_word_raw}",
            why=why or None,
        )

    for outcome, root in routing_outcomes:
        brief_path = (root / "briefs" / f"{outcome.ref}.md") if outcome.ref else None
        meta = read_brief(brief_path if brief_path is not None and brief_path.is_file() else None)
        if outcome.cwd:
            project_name, _ = project_from_path(outcome.cwd)
        else:
            project_name, _ = project_from_path(root.parent)
        title, _title_source = title_for(outcome.ref, meta.get("title") or outcome.title, card=True)
        if outcome.ok is True:
            detail_text = "headless run finished"
            tail = "Done"
        elif outcome.ok is False:
            detail_text = "headless run failed"
            tail = "Failed"
        else:
            detail_text = "headless run outcome"
            tail = "Finished"
        core = f"{title}: {detail_text}" if title else detail_text
        add_history(
            outcome.at,
            worker=outcome.worker or "headless",
            project=project_name,
            ref=outcome.ref,
            title=title,
            summary=sentence_with_stamp(core, tail, outcome.at),
            detail=sentence_with_stamp(detail_text, tail, outcome.at),
            source="routing",
            ok=outcome.ok,
            event=detail_text,
        )

    history.sort(key=lambda item: item.get("at") or "", reverse=True)

    team_counts: dict[str, int] = {}
    for worker in workers_raw:
        team = worker.get("team")
        if isinstance(team, str) and team:
            team_counts[team] = team_counts.get(team, 0) + 1
    team_prefix = max(team_counts, key=team_counts.get) if team_counts else "dev"
    for worker in workers_out:
        name = str(worker.get("name") or "")
        if "-" in name:
            team_prefix = name.split("-", 1)[0]
            break

    def aliases_for(name: str) -> list[str]:
        role = agent_role(name, team_prefix)
        aliases = {name, role}
        if role == "lead":
            aliases.update({f"{team_prefix}-claude", "claude", "claude-code"})
        return sorted(aliases)

    live_by_name = {str(worker.get("name") or ""): worker for worker in workers_out}
    hierarchy = _v1_hierarchy(workers_raw, team_prefix)
    flying = (hierarchy or {}).get("flying") if isinstance(hierarchy, dict) else None
    busy_flying = {"holder": None, "task": None, "unknown": True}
    if isinstance(trusted_team, str) and trusted_team:
        if trusted_team == team_prefix and isinstance(flying, dict):
            busy_flying = flying
        else:
            trusted_opencode = [
                worker for worker in workers_raw
                if worker.get("team") == trusted_team and worker.get("role") == "opencode"
            ]
            try:
                busy_flying = fly.status(
                    trusted_team, trusted_opencode[0] if len(trusted_opencode) == 1 else {})
            except (OSError, ValueError, ledger.LockTimeout):
                busy_flying = {"holder": None, "task": None, "unknown": True}
    busy_roster = busy_minutes.roster_from_workers(workers_raw, busy_flying, team=trusted_team)
    if busy_reader is False or (busy_reader is None and not trusted_team):
        busy_rows = []
        busy_coverage = [
            {"seat": seat, "state": "unknown", "reason": "busy evidence reads disabled"}
            for seat in busy_roster
        ]
    else:
        reader = busy_reader or busy_minutes.load_evidence
        try:
            busy_rows, busy_coverage = reader(
                roster=busy_roster, as_of=current, roots=root_list, timezone_name=busy_timezone)
        except Exception as exc:
            busy_rows, busy_coverage = [], [
                {"seat": "<reader>", "state": "unreadable", "reason": f"busy evidence reader failed: {type(exc).__name__}"}
            ]
    busy_split = busy_minutes.aggregate(
        busy_rows, busy_roster, as_of=current, timezone_name=busy_timezone, coverage=busy_coverage)
    roster: list[str] = []
    expected_roles = ([seat["role"] for space in hierarchy["spaces"] for seat in space["seats"]]
                      if hierarchy else EXPECTED_ROLES)
    for role in expected_roles:
        candidate = f"{team_prefix}-{role}"
        if candidate not in roster:
            roster.append(candidate)
    for worker in workers_out:
        name = str(worker.get("name") or "")
        if name and name not in roster:
            roster.append(name)
    for entry in history:
        worker = str(entry.get("worker") or "")
        if worker.startswith(team_prefix + "-") and worker not in roster:
            roster.append(worker)

    def last_history_for(aliases: Sequence[str]) -> dict[str, Any] | None:
        wanted = set(aliases)
        for entry in history:
            if str(entry.get("worker") or "") in wanted:
                return entry
        return None

    def agent_row(
        *,
        key: str,
        name: str,
        label: str,
        role: str,
        kind: str,
        status_key: str,
        task: dict[str, Any] | None,
        last_task: dict[str, Any] | None,
        project: str | None,
        progress: dict[str, Any] | None,
        started_at: str | None,
        last_signal: dict[str, Any] | None,
        agent_type: str | None,
        aliases: Sequence[str],
        run_id: str | None = None,
    ) -> dict[str, Any]:
        return {
            "id": key,
            "name": name,
            "label": label,
            "role": role,
            "kind": kind,
            "agent_type": agent_type or "",
            "status": status_key,
            "status_word": STATUS_WORD[status_key],
            "task": task,
            "last_task": last_task,
            "project": project or None,
            "progress": progress,
            "started_at": started_at,
            "last_signal": last_signal or {"at": None, "source": None, "age_seconds": None, "age_minutes": None},
            "aliases": sorted(set(aliases)),
            "run_id": run_id,
        }

    cloud_slots, cloud_note = read_devin_cloud_slots(devin_cloud_workers_path())
    attached_slots = {
        (slot["holder_name"], slot["holder_terminal"]): slot
        for slot in cloud_slots
        if slot["holder_name"] and slot["holder_terminal"]
    }
    agents: list[dict[str, Any]] = []
    for name in roster:
        worker = live_by_name.get(name)
        role = agent_role(name, team_prefix)
        aliases = aliases_for(name)
        if worker is not None:
            task = worker.get("task") if isinstance(worker.get("task"), dict) else None
            last_task = worker.get("last_task") if isinstance(worker.get("last_task"), dict) else None
            status_key = agent_status_key(worker.get("status"))
            attached_slot = attached_slots.get((name, worker.get("terminal")))
            cloud_seat = re.fullmatch(r"cloud(\d+)", role) if attached_slot else None
            label = f"Cloud {cloud_seat[1]}" if cloud_seat else role
            progress = (
                worker.get("progress") if task is not None and isinstance(worker.get("progress"), dict) else None
            )
            started_at = (task.get("brief_at") or task.get("started_at")) if task is not None else None
            if status_key == "working" and task is None:
                hc_title = one_line(worker.get("title"))
                if hc_title:
                    task = {
                        "ref": None,
                        "title": hc_title,
                        "title_source": "terminal",
                        "parent_chain": [],
                        "blockers_waiting_on_creator": [],
                    }
                    progress = None
                    started_at = (worker.get("last_signal") or {}).get("at")
            agents.append(
                agent_row(
                    key=name,
                    name=name,
                    label=label,
                    role=role,
                    kind="agent",
                    status_key=status_key,
                    task=task if isinstance(task, dict) else None,
                    last_task=last_task,
                    project=worker.get("project") if isinstance(worker.get("project"), str) else None,
                    progress=progress,
                    started_at=started_at,
                    last_signal=worker.get("last_signal") if isinstance(worker.get("last_signal"), dict) else None,
                    agent_type=worker.get("agent") if isinstance(worker.get("agent"), str) else "",
                    aliases=aliases,
                )
            )
            agents[-1]["status_source"] = "pane"
        else:
            previous = last_history_for(aliases)
            last_task = None
            project = None
            last_signal = {"at": None, "source": None, "age_seconds": None, "age_minutes": None}
            if previous is not None:
                last_task = {
                    "ref": previous.get("ref"),
                    "title": previous.get("title"),
                    "brief_at": None,
                    "ended_at": previous.get("at"),
                    "progress": None,
                }
                project = previous.get("project")
                last_signal = {"at": previous.get("at"), "source": previous.get("source"), "age_seconds": None, "age_minutes": None}
            agents.append(
                agent_row(
                    key=name,
                    name=name,
                    label=role,
                    role=role,
                    kind="agent",
                    status_key="offline",
                    task=None,
                    last_task=last_task,
                    project=project,
                    progress=None,
                    started_at=None,
                    last_signal=last_signal,
                    agent_type="",
                    aliases=aliases,
                )
            )

    for run in headless_out:
        last = run.get("last_signal") if isinstance(run.get("last_signal"), dict) else {}
        age_seconds = last.get("age_seconds")
        active = run.get("state") == "running" and isinstance(age_seconds, (int, float)) and age_seconds <= HEADLESS_ACTIVE_SECONDS
        status_key = "working" if active else "offline"
        run_id = str(run.get("run") or "")
        worker = str(run.get("worker") or "headless")
        task = run.get("task") if isinstance(run.get("task"), dict) else {}
        key = f"headless:{run_id}"
        started_at = run.get("started_at") or task.get("brief_at")
        if active:
            current_task = task
            last_task = None
            progress = run.get("progress") if isinstance(run.get("progress"), dict) else None
        else:
            current_task = None
            last_task = {
                **task,
                "brief_at": started_at,
                "ended_at": run.get("ended_at") or last.get("at"),
                "progress": run.get("progress") if isinstance(run.get("progress"), dict) else None,
                "state": run.get("state"),
                "ok": run.get("ok"),
                "failure": run.get("failure"),
                "failed": run.get("state") == "failed" or run.get("ok") is False,
            }
            progress = None
        agents.append(
            agent_row(
                key=key,
                name=run_id,
                label=f"{worker} (headless)",
                role=worker,
                kind="headless",
                status_key=status_key,
                task=current_task,
                last_task=last_task,
                project=run.get("project") if isinstance(run.get("project"), str) else None,
                progress=progress,
                started_at=started_at if active else None,
                last_signal=last,
                agent_type=worker,
                aliases=[worker, run_id, key, f"{worker} (headless)"],
                run_id=run_id,
            )
        )

    for slot in cloud_slots:
        slot_name = slot["slot"]
        status_key = slot["status_key"]
        current_task = slot["current_task"]
        if status_key == "offline":
            display_title = slot["status_word"]
            if current_task:
                display_title = f"{display_title} · {current_task}"
        elif current_task:
            display_title = current_task
        elif status_key == "working":
            display_title = "No task named"
        else:
            display_title = "No task right now"
        task = {
            "ref": None,
            "title": display_title,
            "title_source": "registry",
            "parent_chain": [],
            "blockers_waiting_on_creator": [],
        }
        label_parts = [slot_name]
        if slot["billing_mode"]:
            label_parts.append(slot["billing_mode"])
        if slot["session_id"]:
            label_parts.append(f"session {slot['session_id']}")
        last_signal = _signal_payload(
            [(slot["last_activity_at"], "registry")] if slot["last_activity_at"] is not None else [],
            current,
        )
        cloud_row = agent_row(
            key=slot_name,
            name=slot_name,
            label=" · ".join(label_parts),
            role="devin-cloud",
            kind="cloud",
            status_key=status_key,
            task=task,
            last_task=None,
            project=slot["repo"],
            progress=None,
            started_at=slot["last_activity"] if slot["last_activity_at"] is not None else None,
            last_signal=last_signal,
            agent_type="devin-cloud",
            aliases=[slot_name, "devin-cloud"],
        )
        cloud_row["status_word"] = slot["status_word"]
        cloud_row.update(
            {
                "slot": slot_name,
                "billing_mode": slot["billing_mode"] or None,
                "session_id": slot["session_id"],
                "last_activity": slot["last_activity"],
                "current_task": current_task,
                "unavailable_reason": slot["unavailable_reason"],
            }
        )
        holder = live_by_name.get(slot["holder_name"])
        if holder and slot["holder_terminal"] == holder.get("terminal"):
            cloud_row["attached_to"] = slot["holder_name"]
        agents.append(cloud_row)

    if cloud_note:
        note_row = agent_row(
            key="notice:devin-cloud",
            name="devin-cloud",
            label=cloud_note,
            role="devin-cloud",
            kind="notice",
            status_key="offline",
            task=None,
            last_task=None,
            project=None,
            progress=None,
            started_at=None,
            last_signal=None,
            agent_type="devin-cloud",
            aliases=["devin-cloud"],
        )
        note_row["status_word"] = "Note"
        agents.append(note_row)

    return {
        "generated_at": iso(current),
        "window_hours": window_hours,
        "history_days": HISTORY_DAYS,
        "jotarium": {
            "mode": jotarium.mode,
            "ok": not adapter_errors,
            "errors": adapter_errors,
        },
        "workers": workers_out,
        "busy_split": busy_split,
        **({"team_hierarchy": hierarchy} if hierarchy else {}),
        "headless_runs": headless_out,
        "devin_cloud_note": cloud_note,
        "agents": agents,
        "history": history[:200],
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="collect.py", description="Collect the team board snapshot.")
    parser.add_argument("--out", required=True, help="Output board.json path")
    parser.add_argument(
        "--projects-root",
        default=os.environ.get("TEAMBOARD_PROJECTS_ROOT", DEFAULT_PROJECTS_ROOT),
    )
    parser.add_argument(
        "--worktrees-root",
        default=os.environ.get("TEAMBOARD_WORKTREES_ROOT", DEFAULT_WORKTREES_ROOT),
    )
    parser.add_argument("--hc-json", dest="hc_json", help=argparse.SUPPRESS)
    parser.add_argument("--jotarium", choices=("off", "live"), default="off")
    parser.add_argument("--now", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    out = Path(args.out)
    if ".hx" in [part.lower() for part in out.parts]:
        print("refusing to write board output inside .hx", file=sys.stderr)
        return 2
    roots = find_roots(args.projects_root, args.worktrees_root)
    if args.hc_json:
        data = json.loads(Path(args.hc_json).read_text(encoding="utf-8"))
        workers = data.get("workers") if isinstance(data, dict) else data
        if not isinstance(workers, list):
            print("hc json must be a worker list or an object with workers", file=sys.stderr)
            return 2
    else:
        workers = None
    try:
        adapter = JotariumAdapter.live() if args.jotarium == "live" else JotariumAdapter.off()
    except JotariumAdapterError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}), file=sys.stderr)
        return 1
    now = parse_time(args.now) if args.now else None
    board = collect(now=now, roots=roots, hc_workers=workers, adapter=adapter, trusted_team=busy_minutes.verified_own_team())
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(board, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(str(out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
