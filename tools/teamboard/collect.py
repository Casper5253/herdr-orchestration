"""Team board collector: one read-only JSON snapshot of live team work.

Sources: hc terminals, outbox records across project and worktree .hx folders,
routing logs, checkpoints, PROGRESS.md files, and the optional Jotarium
adapter.  The collector never writes into any .hx folder; its only write is the
--out JSON file.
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

from jotarium_adapter import JotariumAdapter, JotariumAdapterError

DEFAULT_PROJECTS_ROOT = "C:/Users/caspe/Documents/Projects"
DEFAULT_WORKTREES_ROOT = "C:/Users/caspe/.worktrees"
WINDOW_HOURS = 24.0

BRIEF_POINTER = re.compile(r"([^\s`\"']*?\.hx[\\/]briefs[\\/]([A-Za-z0-9._-]+)\.md)")
REF_TEXT = re.compile(r"\b([PFQ])[-\s]?(\d+)\b", re.IGNORECASE)
JOTARIUM_LINE = re.compile(r"(?im)^\s*Jotarium\s*:\s*([^\r\n]+)")
PROGRESS_LINE = re.compile(r"(?m)^Progress:\s*(\d{1,3})\s*%\s*(.*?)\s*$")
H1_LINE = re.compile(r"(?m)^#\s+(.+?)\s*$")
GENERIC_HEADINGS = frozenset(
    {"goal", "do", "rules", "report", "done when", "invariants", "blast radius", "outside check"}
)
ACTIVE_STATES = frozenset({"delivered", "swept"})
REPORT_STATES = frozenset({"accepted", "delivered", "swept"})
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


def _safe_label(value: object) -> str:
    if not isinstance(value, str):
        return ""
    return value if re.fullmatch(r"[A-Za-z0-9._-]+", value) else ""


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


def read_hc_workers(exe: str | None = None) -> list[dict[str, Any]]:
    listing = _run_hc(["ls", "--json"], exe)
    if not isinstance(listing, dict):
        return []
    terminals = listing.get("terminals")
    if not isinstance(terminals, list):
        return []
    workers: list[dict[str, Any]] = []
    for row in terminals:
        if not isinstance(row, dict):
            continue
        address = row.get("address")
        if not isinstance(address, str) or not address:
            continue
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
        if not name and team and role:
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
                "cwd": str(data.get("cwd") or row.get("cwd") or ""),
                "status": state,
                "turn": turn,
                "title": str(data.get("title") or ""),
                "team": team,
                "role": role,
                "status_ms": status_ms,
            }
        )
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


def iter_outbox_records(roots: Sequence[Path]) -> Iterable[tuple[Path, Path, dict[str, Any]]]:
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


def collect(
    *,
    now: datetime | None = None,
    roots: Sequence[Path] | None = None,
    hc_workers: list[dict[str, Any]] | None = None,
    adapter: JotariumAdapter | None = None,
    window_hours: float = WINDOW_HOURS,
) -> dict[str, Any]:
    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    root_list = [Path(root) for root in (roots if roots is not None else find_roots())]
    workers_raw = list(hc_workers) if hc_workers is not None else read_hc_workers()
    jotarium = adapter or JotariumAdapter.off()
    window = timedelta(hours=window_hours)
    cutoff = current - window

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

    briefs: dict[str, list[BriefDelivery]] = {name: [] for name in names}
    reports: dict[str, list[ReportEvent]] = {name: [] for name in names}
    outbox_signals: dict[str, list[tuple[datetime, str]]] = {name: [] for name in names}
    brief_log: list[tuple[str, str, str | None, Path, datetime]] = []
    report_log: list[tuple[datetime, str, Path, str]] = []

    for root, path, record in iter_outbox_records(root_list):
        state = _record_state(record)
        body = str(record.get("body") or record.get("text") or "")
        sender = resolve_person(record.get("sender"), names, roles)
        target = resolve_person(record.get("target"), names, roles)
        raw_sender = str(record.get("sender") or "")
        raw_target = str(record.get("target") or "")
        activity = _activity_time(record)
        if activity is not None and state in ACTIVE_STATES | REPORT_STATES:
            if sender is not None:
                outbox_signals[sender].append((activity, "outbox"))
            if target is not None:
                outbox_signals[target].append((activity, "outbox"))
        if (target is not None or raw_target) and state in ACTIVE_STATES:
            found = _brief_from_record(root, body)
            delivered = _delivery_time(record)
            if found is not None and delivered is not None:
                ref, brief_path, title, declared = found
                brief_log.append((target or raw_target, ref, title, root, delivered))
                if target is not None:
                    briefs[target].append(
                        BriefDelivery(
                            ref=ref,
                            root=root,
                            brief_path=brief_path,
                            title=title,
                            delivered_at=delivered,
                            progress_declared=declared,
                            record_id=str(record.get("id") or path.stem),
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
            outcome = RoutingOutcome(
                at=at,
                ref=canonical_ref(row.get("task_id")) if row.get("task_id") else None,
                worker=str(row.get("worker") or ""),
                cwd=str(row.get("cwd") or ""),
                ok=raw_ok if isinstance(raw_ok, bool) else None,
                title=str(row.get("title")) if isinstance(row.get("title"), str) else None,
            )
            routing_outcomes.append((outcome, root))

    adapter_cache: dict[str, dict[str, Any] | None] = {}
    adapter_errors: list[str] = []
    artifact_cache: dict[str, dict[str, Path]] = {}

    def enrich_task(
        ref: str,
        title: str | None,
        brief_path: Path | None = None,
        brief_at: datetime | None = None,
    ) -> dict[str, Any]:
        meta: dict[str, Any] | None = None
        if jotarium.mode != "off":
            if ref in adapter_cache:
                meta = adapter_cache[ref]
            else:
                try:
                    meta = jotarium.lookup(ref)
                except JotariumAdapterError as exc:
                    adapter_errors.append(f"{ref}: {exc}")
                    meta = None
                adapter_cache[ref] = meta
        if meta and meta.get("title"):
            chosen_title = str(meta["title"])
            title_source = "jotarium"
        elif title:
            chosen_title = title
            title_source = "brief"
        else:
            chosen_title = None
            title_source = None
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
        workers_out.append(worker_out)

    headless_candidates: list[dict[str, Any]] = []
    for root, rows in routing_by_root:
        decisions: dict[str, dict[str, Any]] = {}
        outcome_ids: set[str] = set()
        outcomes_by_task: list[tuple[str, datetime, str]] = []
        for row in rows:
            if row.get("kind") == "decision":
                decision_id = row.get("decision_id")
                if isinstance(decision_id, str) and decision_id and decision_id not in decisions:
                    decisions[decision_id] = row
            elif row.get("kind") == "outcome":
                decision_id = row.get("decision_id")
                if isinstance(decision_id, str) and decision_id:
                    outcome_ids.add(decision_id)
                ts = parse_time(row.get("ts"))
                ref = canonical_ref(row.get("task_id")) if row.get("task_id") else None
                if ts is not None and ref:
                    outcomes_by_task.append((ref, ts, str(row.get("worker") or "")))
        for decision_id, row in decisions.items():
            if decision_id in outcome_ids:
                continue
            ref = canonical_ref(row.get("task_id")) if row.get("task_id") else None
            started = parse_time(row.get("ts"))
            if ref is None or started is None:
                continue
            if any(other_ref == ref and other_ts >= started for other_ref, other_ts, _ in outcomes_by_task):
                continue
            result = row.get("result") if isinstance(row.get("result"), dict) else {}
            worker = str(result.get("worker") or "")
            project_root = root.parent
            brief_path = root / "briefs" / f"{ref}.md"
            meta = read_brief(brief_path if brief_path.is_file() else None)
            progress_file = find_progress_file(
                project_root, ref, meta.get("progress_declared"), artifact_cache
            )
            reported = read_reported_progress(progress_file)
            if reported is not None:
                progress = reported
            else:
                progress = {
                    "percent": 50,
                    "source": "inferred",
                    "stage": "started",
                    "note": "headless run started (no Progress line)",
                }
            signals = [(started, "routing")]
            progress_at = _mtime(progress_file)
            if progress_at is not None:
                signals.append((progress_at, "progress"))
            last_signal = _signal_payload(signals, current)
            project_name, project_path = project_from_path(project_root)
            headless_candidates.append(
                {
                    "run": f"decision-{decision_id[:8]}",
                    "worker": worker,
                    "model": result.get("model"),
                    "method": result.get("method"),
                    "decision_id": decision_id,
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
                    "last_signal": last_signal,
                    "source": "routing",
                    "state": "running",
                }
            )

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
                progress = {
                    "percent": 100,
                    "source": "inferred",
                    "stage": "reported",
                    "note": "run finished",
                }
                signals.append((final_at, "outcome"))
                entry = {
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
                    "state": "finished",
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
    for entry in headless_candidates:
        root_key = None
        for root in root_list:
            if str(root) == str(Path(entry["project_path"]) / ".hx"):
                root_key = str(root)
                break
        if root_key is not None and (root_key, entry["task"]["ref"]) in run_task_keys:
            continue
        last = entry["last_signal"]
        if last.get("at") is None:
            continue
        age = int(last.get("age_seconds") or 0)
        if age > window_hours * 3600:
            continue
        headless_out.append(entry)
    for entry in run_entries:
        last = entry["last_signal"]
        if last.get("at") is None:
            continue
        age = int(last.get("age_seconds") or 0)
        if age > window_hours * 3600:
            continue
        headless_out.append(entry)

    headless_out.sort(key=lambda item: item["last_signal"].get("at") or "", reverse=True)

    history_cutoff = current - timedelta(days=7)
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
                "source": source,
                "ok": ok,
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
            summary = "checkpoint written"
            if objective_match and objective_match.group(1).strip():
                summary = f"finished: {objective_match.group(1).strip()[:90]}"
            add_history(
                when,
                worker=owner or "unknown",
                project=project_name,
                ref=ref,
                title=meta.get("title"),
                summary=summary,
                source="checkpoint",
            )

    for at, worker, root, body in report_log:
        project_name, _project_path = project_from_path(root.parent)
        ref_match = REF_TEXT.search(body)
        ref = f"{ref_match.group(1).upper()}-{int(ref_match.group(2))}" if ref_match else None
        title = None
        matched = None
        for target, brief_ref, brief_title, brief_root, delivered in brief_log:
            if target == worker and delivered <= at and (matched is None or delivered >= matched[0]):
                matched = (delivered, brief_ref, brief_title, brief_root)
        if matched is not None and (ref is None or ref == matched[1]):
            ref = ref or matched[1]
            title = matched[2]
            project_name, _ = project_from_path(matched[3].parent)
        status_match = re.search(r"(?i)\bSTATUS:\s*([A-Za-z]+)", body)
        status_word = status_match.group(1).lower() if status_match else "done"
        add_history(
            at,
            worker=worker,
            project=project_name,
            ref=ref,
            title=title,
            summary=f"reported {status_word}",
            source="report",
            ok=status_word not in {"blocked", "failed", "discarded"},
        )

    for outcome, root in routing_outcomes:
        brief_path = (root / "briefs" / f"{outcome.ref}.md") if outcome.ref else None
        meta = read_brief(brief_path if brief_path is not None and brief_path.is_file() else None)
        if outcome.cwd:
            project_name, _ = project_from_path(outcome.cwd)
        else:
            project_name, _ = project_from_path(root.parent)
        if outcome.ok is True:
            summary = "headless run finished"
        elif outcome.ok is False:
            summary = "headless run failed"
        else:
            summary = "headless run outcome"
        add_history(
            outcome.at,
            worker=outcome.worker or "headless",
            project=project_name,
            ref=outcome.ref,
            title=meta.get("title") or outcome.title,
            summary=summary,
            source="routing",
            ok=outcome.ok,
        )

    history.sort(key=lambda item: item.get("at") or "", reverse=True)
    return {
        "generated_at": iso(current),
        "window_hours": window_hours,
        "history_days": 7,
        "jotarium": {
            "mode": jotarium.mode,
            "ok": not adapter_errors,
            "errors": adapter_errors,
        },
        "workers": workers_out,
        "headless_runs": headless_out,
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
    board = collect(now=now, roots=roots, hc_workers=workers, adapter=adapter)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(board, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(str(out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
