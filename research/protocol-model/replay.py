"""Read only fixed ledger filenames one directory below Projects. Emit structural evidence."""
import argparse
import json
import re
import stat
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from routing import advance


# Provider strings, authorization headers, PEM material, credential assignments and URLs.
# Usage metrics such as "tokens": 123 are ordinary counts.
SECRET = re.compile(
    r"(?i)(?:\b(?:sk-|gh[pousr]_|github_pat_|xox[baprs]-|AIza|AKIA)[\w-]{8,}|"
    r"-----BEGIN [^-]*PRIVATE KEY|\bBearer\s+\S+|://[^/\s:@]+:[^/\s@]+@|"
    r"(?:\b(?:[\w-]*(?:password|secret|api[_-]?key|access[_-]?token|refresh[_-]?token)|"
    r"authorization|token|credential)\b)[\"']?\s*[:=]\s*[^\s,}])"
)
OPEN = {"open", "assigned", "in_progress", "review"}


def ordinary(path):
    attrs = path.lstat()
    return not (stat.S_ISLNK(attrs.st_mode) or getattr(attrs, "st_file_attributes", 0)
                & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def timestamp(value):
    try:
        return datetime.fromisoformat(value).isoformat()
    except (TypeError, ValueError):
        return None


def read_routes(lines, project=None, decisions=None, gaps=None, events=None):
    counts, states, evidence = Counter(), {}, []
    linked = set()
    for number, line in enumerate(lines, 1):
        counts["lines"] += 1
        if SECRET.search(line):
            counts["redacted_lines"] += 1
            continue
        try:
            row = json.loads(line)
        except ValueError:
            counts["invalid_lines"] += 1
            continue
        kind = row.get("kind") if isinstance(row, dict) else None
        if kind not in ("decision", "outcome"):
            counts["outside_projection"] += 1
            continue
        key = row.get("decision_id")
        if not isinstance(key, str) or not key.strip():
            counts[f"unkeyed_{kind}"] += 1
            continue
        if events is not None:
            events.append((timestamp(row.get("ts")), project, number, key, kind))
        previous = states.get(key, "unseen")
        child = advance(previous, kind)
        if child is None:
            reason = "missing_predecessor" if previous == "unseen" else "forbidden"
            counts[reason] += 1
            evidence.append(dict(line=number, recorded_at=timestamp(row.get("ts")),
                                 previous=previous, event=kind, classification=reason))
            if gaps is not None and reason == "missing_predecessor":
                gaps.append((key, project, evidence[-1]))
            continue
        states[key] = child
        if decisions is not None and kind == "decision":
            decisions.setdefault(key, []).append((project, timestamp(row.get("ts"))))
        counts[kind] += 1
        if kind == "outcome":
            linked.add(key)
    return dict(counts=dict(counts), distinct_linked_decisions=len(linked), exceptions=evidence)


def read_snapshot(lines):
    # Discard an entire snapshot on a sensitive line. Erasing a field could manufacture a violation.
    parts = []
    for line in lines:
        if SECRET.search(line):
            return {"excluded": "sensitive line"}
        parts.append(line)
    try:
        tasks = json.loads("".join(parts))["tasks"]
    except (KeyError, ValueError, TypeError):
        return {"excluded": "invalid snapshot"}
    if not isinstance(tasks, dict):
        return {"excluded": "invalid task map"}
    counts, evidence, owners = Counter(), [], {}
    for index, task in enumerate(tasks.values(), 1):
        if not isinstance(task, dict):
            counts["invalid_task"] += 1
            continue
        counts["tasks"] += 1
        if task.get("status") == "done":
            counts["done"] += 1
            if not task.get("checkpoint"):
                counts["missing_reference"] += 1
                evidence.append(dict(property="T2", ordinal=index, updated=timestamp(task.get("updated"))))
        if task.get("status") in OPEN and not task.get("released"):
            # Ledger.add_task persists canonical absolute paths. Test exact stored equality.
            for file in set(task.get("files") or ()):
                if file in owners:
                    counts["overlap"] += 1
                    evidence.append(dict(property="T1", ordinal=index, earlier=owners[file],
                                         updated=timestamp(task.get("updated"))))
                else:
                    owners[file] = index
    return dict(counts=dict(counts), exceptions=evidence)


def joined_replay(events):
    counts, states, exceptions = Counter(), {}, []
    ordered = []
    for ts, project, number, key, kind in events:
        instant = datetime.fromisoformat(ts) if ts else None
        if instant is None or instant.utcoffset() is None:
            counts["unknown_time"] += 1
            continue
        ordered.append((instant, project, number, key, kind))
    for instant, project, number, key, kind in sorted(ordered):
        previous = states.get(key, "unseen")
        child = advance(previous, kind)
        if child is None:
            reason = "missing_predecessor" if previous == "unseen" else "forbidden"
            counts[reason] += 1
            exceptions.append(dict(project=project, line=number, recorded_at=instant.isoformat(), reason=reason))
        else:
            states[key] = child
            counts[kind] += 1
    return dict(counts=dict(counts), exceptions=exceptions)


def controls():
    events = [dict(kind=k, decision_id="fixture") for k in ("outcome","decision","outcome","outcome","decision")]
    rows = [json.dumps(event) for event in events] + ['{"api_key":"synthetic"}', "{"]
    result = read_routes(rows)
    assert result["counts"] == dict(lines=7, missing_predecessor=1, decision=1, outcome=2,
                                    forbidden=1, redacted_lines=1, invalid_lines=1)
    assert result["distinct_linked_decisions"] == 1
    snapshot = {"tasks": {"a":{"status":"done"}, "b":{"status":"open","files":["f"]},
                          "c":{"status":"review","files":["f"]}}}
    assert read_snapshot([json.dumps(snapshot)])["counts"] == dict(tasks=3,done=1,missing_reference=1,overlap=1)
    assert "excluded" in read_snapshot(['{"token":"synthetic"}'])
    trace = [("2026-11-01T00:00:00+00:00","A",1,"k","decision"),
             ("2026-11-01T00:00:01+00:00","B",1,"k","outcome")]
    assert joined_replay(reversed(trace))["counts"] == {"decision":1, "outcome":1}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--projects", type=Path, default=Path(__file__).resolve().parents[3])
    args = parser.parse_args()
    controls()
    report = dict(observed_at=datetime.now(timezone.utc).isoformat(), controls="passed", projects={})
    decisions, gaps, events = {}, [], []
    for project in sorted(args.projects.iterdir()):
        base = project / ".hx"
        if not ordinary(project) or not project.is_dir() or not base.is_dir() or not ordinary(base):
            continue
        item = {}
        for name, reader in (("routing.jsonl",read_routes), ("ledger.json",read_snapshot)):
            path = base / name
            if path.is_file() and ordinary(path):
                try:
                    with path.open(encoding="utf-8-sig") as stream:
                        item[name] = (read_routes(stream, project.name, decisions, gaps, events)
                                      if reader is read_routes else reader(stream))
                except (OSError, UnicodeError) as exc:
                    item[name] = {"excluded": type(exc).__name__}
        if item:
            report["projects"][project.name] = item
    for key, project, evidence in gaps:
        matches = decisions.get(key, [])
        evidence["decision_locations"] = [
            dict(project=name, recorded_at=ts) for name, ts in matches
        ]
    report["joined_replay"] = joined_replay(events)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
