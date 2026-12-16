"""Measure delayed visibility of worker reports.

The live ``.hx/outbox`` is machine-local and is not committed. On the creator's
laptop the lead must run, from the repository root::

    python tools/report_delay.py .hx/outbox .hx/routing.jsonl --repo . --json

A report is a lead-targeted outbox JSON whose body starts with ``[team report``.
Lead actions are later brief-pointer messages or routing decisions for the same
worker, plus commits naming the report item. Commit records can come either from
``routing.jsonl`` (``kind: "commit"`` or a record with ``sha``/``commit``) or
from the optional ``--repo`` git log. The matching rules follow the committed
outbox/routing shapes and Q-ref/stem matching in ``research/durable-steps/baseline.py``.

With only outbox and routing evidence, "conflicting" cannot mean proof of a
wrong lead decision. This tool therefore records conservative candidates: work
sent to the same worker after the report and before the first later commit
naming the report item (or to the end of the log when no such commit exists).
A same-item send is marked ``same-item-resend``; other work is marked
``different-item-interleaving`` and must be reviewed by the lead. The first
later brief can itself be a candidate because it may have been sent before the
lead saw the report.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

REF_RE = re.compile(r"\b([PFQ])-(\d+)\b", re.IGNORECASE)
HX_FILE_RE = re.compile(r"\.hx[/\\](?:briefs|reports)[/\\]([^\s`'\")\]]+?)\.md", re.IGNORECASE)
STATUS_RE = re.compile(r"\b(done|blocked|failed|discarded|cancelled)\b", re.IGNORECASE)


@dataclass(frozen=True)
class Event:
    at: datetime
    kind: str
    event_id: str
    worker: str | None
    item: str | None
    summary: str


def parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def iso(at: datetime | None) -> str | None:
    if at is None:
        return None
    return at.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def canonical_ref(text: str) -> str | None:
    match = REF_RE.search(text)
    if not match:
        return None
    return f"{match.group(1).upper()}-{int(match.group(2))}"


def normalized_item(value: Any) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    ref = canonical_ref(text)
    if ref:
        return ref
    stem = Path(text).stem if "/" in text or text.lower().endswith(".md") else text
    stem = stem.strip().lower()
    match = re.match(r"^([pfq])[-_]?0*(\d+)(?:[-_].*)?$", stem, re.IGNORECASE)
    if match:
        return f"{match.group(1).upper()}-{int(match.group(2))}"
    return stem or None


def item_from_text(text: Any) -> str | None:
    if not isinstance(text, str):
        return None
    ref = canonical_ref(text)
    if ref:
        return ref
    file_match = HX_FILE_RE.search(text)
    if file_match:
        return normalized_item(file_match.group(1))
    return None


def items_match(left: str | None, right: str | None) -> bool:
    if not left or not right:
        return False
    return normalized_item(left) == normalized_item(right)


def lead_name(name: Any) -> bool:
    return isinstance(name, str) and (name == "lead" or name.endswith("-lead"))


def team_from_name(name: Any) -> str:
    if not isinstance(name, str) or "-" not in name:
        return ""
    if name.endswith("-lead"):
        return name[: -len("-lead")]
    return name.split("-", 1)[0]


def worker_part(name: Any, team: str = "") -> str:
    if not isinstance(name, str):
        return ""
    text = name.strip()
    if "__" in text:
        text = text.rsplit("__", 1)[1]
    elif team and text.startswith(team + "-"):
        text = text[len(team) + 1 :]
    elif "-" in text:
        text = text.split("-", 1)[1]
    return text.lower()


def load_json_records(outbox: Path) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    if not outbox.is_dir():
        return records
    for path in sorted(outbox.glob("*/*.json")):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(record, dict):
            record = dict(record)
            record["_path"] = str(path)
            records.append(record)
    return records


def body_of(record: dict[str, Any]) -> str:
    body = record.get("body", record.get("text"))
    return body if isinstance(body, str) else ""


def record_time(record: dict[str, Any]) -> datetime | None:
    return parse_time(record.get("created_at")) or parse_time(record.get("updated_at"))


def report_worker(record: dict[str, Any]) -> str:
    sender_key = str(record.get("sender_key") or "")
    if "__" in sender_key:
        return worker_part(sender_key)
    target = str(record.get("target") or "")
    team = target[: -len("-lead")] if target.endswith("-lead") else team_from_name(target)
    return worker_part(record.get("sender"), team)


def brief_worker(record: dict[str, Any]) -> str:
    sender_key = str(record.get("sender_key") or "")
    if "__" in sender_key:
        team = sender_key.split("__", 1)[0]
    else:
        team = team_from_name(record.get("sender"))
    return worker_part(record.get("target"), team)


def item_from_record(record: dict[str, Any], text: str) -> str | None:
    return (
        normalized_item(record.get("task_id"))
        or item_from_text(text)
        or normalized_item(record.get("item"))
        or normalized_item(record.get("ref"))
    )


def report_status(text: str) -> str | None:
    match = STATUS_RE.search(text)
    return match.group(1).lower() if match else None


def worker_reports(records: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    reports = []
    for record in records:
        body = body_of(record)
        at = record_time(record)
        if not lead_name(record.get("target")) or not body.lstrip().lower().startswith("[team report"):
            continue
        if at is None:
            continue
        reports.append(
            {
                "id": str(record.get("id") or Path(str(record.get("_path") or "report")).stem),
                "worker": report_worker(record),
                "written_at": at,
                "item": item_from_record(record, body),
                "status": report_status(body),
                "state": str(record.get("state") or "unknown"),
                "receipt": str(record.get("receipt") or "unknown"),
                "body": body,
            }
        )
    return sorted(reports, key=lambda item: item["written_at"])


def brief_events(records: Iterable[dict[str, Any]]) -> list[Event]:
    events = []
    for record in records:
        body = body_of(record)
        at = record_time(record)
        if at is None or not lead_name(record.get("sender")) or body.lstrip().lower().startswith("[team report"):
            continue
        if ".hx/briefs/" not in body and "brief" not in body.lower():
            continue
        event_id = str(record.get("id") or Path(str(record.get("_path") or "brief")).stem)
        events.append(
            Event(
                at=at,
                kind="brief",
                event_id=event_id,
                worker=brief_worker(record),
                item=item_from_record(record, body),
                summary=" ".join(body.split())[:140],
            )
        )
    return events


def load_routing(path: Path) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return records
    for line in lines:
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict):
            records.append(record)
    return records


def routing_item(record: dict[str, Any]) -> str | None:
    task = record.get("task") if isinstance(record.get("task"), dict) else {}
    result = record.get("result") if isinstance(record.get("result"), dict) else {}
    return (
        normalized_item(record.get("task_id"))
        or normalized_item(record.get("item"))
        or normalized_item(record.get("ref"))
        or normalized_item(task.get("task_id"))
        or normalized_item(result.get("task_id"))
        or item_from_text(str(record.get("subject") or record.get("message") or ""))
    )


def routing_events(records: Iterable[dict[str, Any]]) -> list[Event]:
    events: list[Event] = []
    for index, record in enumerate(records):
        at = parse_time(record.get("ts")) or parse_time(record.get("at"))
        if at is None:
            continue
        kind = str(record.get("kind") or "")
        result = record.get("result") if isinstance(record.get("result"), dict) else {}
        if kind == "decision":
            worker = result.get("worker") or record.get("worker")
            events.append(
                Event(
                    at=at,
                    kind="decision",
                    event_id=str(record.get("decision_id") or f"routing-{index}"),
                    worker=str(worker).lower() if worker else None,
                    item=routing_item(record),
                    summary=str(result.get("reason") or record.get("summary") or "")[:140],
                )
            )
            continue
        commitish = record.get("sha") or record.get("commit") or record.get("hash")
        if kind in {"commit", "lead-commit", "lead_action", "lead-action"} or commitish:
            text = " ".join(
                str(part)
                for part in (
                    record.get("task_id"),
                    record.get("item"),
                    record.get("subject"),
                    record.get("message"),
                    record.get("summary"),
                )
                if part
            )
            events.append(
                Event(
                    at=at,
                    kind="commit",
                    event_id=str(commitish or record.get("id") or f"routing-{index}"),
                    worker=str(record.get("worker")).lower() if record.get("worker") else None,
                    item=routing_item(record) or item_from_text(text),
                    summary=str(record.get("subject") or record.get("message") or record.get("summary") or "")[:140],
                )
            )
    return events


def git_events(repo: Path) -> list[Event]:
    if not (repo / ".git").exists():
        return []
    try:
        proc = subprocess.run(
            ["git", "log", "--format=%H%x09%aI%x09%s", "--all"],
            cwd=repo,
            check=False,
            capture_output=True,
            text=True,
            timeout=20,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    if proc.returncode != 0:
        return []
    events = []
    for line in proc.stdout.splitlines():
        sha, stamp, subject = (line.split("\t", 2) + ["", "", ""])[:3]
        at = parse_time(stamp)
        if at is None:
            continue
        events.append(
            Event(
                at=at,
                kind="commit",
                event_id=sha,
                worker=None,
                item=item_from_text(subject),
                summary=subject[:140],
            )
        )
    return events


def action_key(event: Event) -> tuple[datetime, str, str]:
    return event.at, event.kind, event.event_id


def event_dict(event: Event, conflict_kind: str | None = None) -> dict[str, Any]:
    data: dict[str, Any] = {
        "at": iso(event.at),
        "kind": event.kind,
        "id": event.event_id,
        "worker": event.worker,
        "item": event.item,
        "summary": event.summary,
    }
    if conflict_kind:
        data["conflict"] = conflict_kind
    return data


def dedupe_assignment_events(events: list[Event], window_seconds: int = 600) -> list[Event]:
    """Keep one copy of a routed assignment that appears as both decision and brief."""
    briefs = [event for event in events if event.kind == "brief"]
    kept = []
    for event in events:
        if event.kind == "decision" and any(
            brief.worker == event.worker
            and items_match(brief.item, event.item)
            and abs((brief.at - event.at).total_seconds()) <= window_seconds
            for brief in briefs
        ):
            continue
        kept.append(event)
    return kept


def analyze(outbox: Path, routing: Path, repo: Path | None = None) -> list[dict[str, Any]]:
    records = load_json_records(outbox)
    events = brief_events(records) + routing_events(load_routing(routing))
    if repo is not None:
        events.extend(git_events(repo))
    events = dedupe_assignment_events(events)
    events.sort(key=action_key)

    output = []
    for report in worker_reports(records):
        written = report["written_at"]
        worker = report["worker"]
        item = report["item"]
        later = [event for event in events if event.at > written]
        worker_events = [event for event in later if event.worker == worker and event.kind in {"brief", "decision"}]
        item_commits = [event for event in later if event.kind == "commit" and items_match(event.item, item)]

        next_candidates = worker_events + item_commits
        next_action = min(next_candidates, key=action_key) if next_candidates else None

        item_commit = min(item_commits, key=action_key) if item_commits else None
        scan_end = item_commit.at if item_commit else None

        intervening = [
            event
            for event in worker_events
            if scan_end is None or event.at < scan_end
        ]
        conflicts = []
        for event in intervening:
            conflict_kind = (
                "same-item-resend" if items_match(event.item, item) else "different-item-interleaving"
            )
            conflicts.append(event_dict(event, conflict_kind))

        delay = int((next_action.at - written).total_seconds()) if next_action else None
        output.append(
            {
                "report_id": report["id"],
                "worker": worker,
                "item": item,
                "status": report["status"],
                "report_state": report["state"],
                "receipt": report["receipt"],
                "written_at": iso(written),
                "lead_action_at": iso(next_action.at) if next_action else None,
                "lead_action_kind": next_action.kind if next_action else None,
                "lead_action_id": next_action.event_id if next_action else None,
                "lead_action_item": next_action.item if next_action else None,
                "delay_seconds": delay,
                "item_commit_at": iso(item_commit.at) if item_commit else None,
                "conflicting_work": conflicts,
                "flagged": bool(conflicts),
            }
        )
    return output


def render_markdown(rows: list[dict[str, Any]]) -> str:
    lines = [
        "# Report-delay measurement",
        "",
        "Conflict rows are candidates for lead review, not proof of a wrong decision.",
        "",
        "| report | worker | item | state | written | next lead action | delay s | flagged | conflicts |",
        "| --- | --- | --- | --- | --- | --- | ---: | --- | --- |",
    ]
    for row in rows:
        conflicts = ", ".join(
            f"{entry['id']} ({entry['conflict']})" for entry in row["conflicting_work"]
        )
        lines.append(
            "| {report_id} | {worker} | {item} | {state} | {written_at} | {action} | {delay} | {flagged} | {conflicts} |".format(
                report_id=row["report_id"],
                worker=row["worker"],
                item=row["item"] or "",
                state=row["report_state"],
                written_at=row["written_at"],
                action=(row["lead_action_at"] or ""),
                delay="" if row["delay_seconds"] is None else row["delay_seconds"],
                flagged="yes" if row["flagged"] else "no",
                conflicts=conflicts,
            )
        )
    return "\n".join(lines) + "\n"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("outbox", type=Path, help="outbox directory containing <sender>/<message>.json")
    parser.add_argument("routing", type=Path, help="routing.jsonl")
    parser.add_argument("--repo", type=Path, default=None, help="optional repository whose git log supplies commit actions")
    parser.add_argument("--json", action="store_true", help="write machine-readable JSON instead of markdown")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    rows = analyze(args.outbox, args.routing, args.repo)
    if args.json:
        json.dump(rows, sys.stdout, indent=2)
        sys.stdout.write("\n")
    else:
        sys.stdout.write(render_markdown(rows))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
