"""Read-only fallback when a Codex lead cannot receive a terminal handoff."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import time


def snapshot(root, tasks, since):
    rows = {}
    for task in tasks:
        for name in ("REPORT.md", "PROGRESS.md"):
            path = root / ".artifacts" / task / name
            try:
                if path.resolve() != path or not path.is_file():
                    continue
                rows[path.relative_to(root).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
            except OSError:
                continue
    for role in ("sol1", "sol2", "astra-deep"):
        folder = root / ".hx" / "outbox" / ("dev__" + role)
        for path in folder.glob("*.json"):
            try:
                if path.stat().st_mtime < since or path.resolve() != path:
                    continue
                if not re.fullmatch(r"[a-f0-9]{32}", path.stem):
                    continue
                data = json.loads(path.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError):
                continue
            if not isinstance(data, dict) or data.get("sender") != "dev-" + role:
                continue
            if data.get("target") not in ("dev-lead", "dev-astra") or data.get("id") != path.stem:
                continue
            state = data.get("state")
            if state in ("pending", "uncertain", "failed", "queued-busy"):
                rows[path.relative_to(root).as_posix()] = state
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tasks", nargs="+")
    parser.add_argument("--watch", action="store_true")
    parser.add_argument("--hours", type=int, default=12)
    args = parser.parse_args()
    if args.hours < 1 or any(not re.fullmatch(r"Q-[0-9]+", t) for t in args.tasks):
        parser.error("Use Q-number task IDs and a positive lookback")
    root = Path.cwd().resolve()
    if not (root / ".hx").is_dir():
        parser.error("Run from the team checkout containing .hx")
    since = time.time() - 3600 * args.hours
    previous = {}
    while True:
        current = snapshot(root, args.tasks, since)
        for path, value in current.items():
            if previous.get(path) != value:
                print(value[:12], path, flush=True)
        if not args.watch:
            break
        previous = current
        time.sleep(10)


if __name__ == "__main__":
    main()
