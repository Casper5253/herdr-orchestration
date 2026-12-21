"""Run from the lead checkout. Each wake shows outstanding work, even after restart."""
import argparse
import datetime as dt
import hashlib
import json
from pathlib import Path
import re
import subprocess
import shutil

ROLES = ("dev-astra-deep", "dev-sol1", "dev-sol2")


def snapshot(roster, tasks, fingerprint):
    rows = []
    for name in ROLES:
        people = [seat for seat in roster if seat.get("name") == name]
        jobs = [job for job in tasks if job.get("owner") == name and job.get("status")
                in ("assigned", "working", "running", "in_progress")]
        if len(people) != 1 or len(jobs) > 1:
            rows.append([name, "check identity or assignments"])
            continue
        seat = people[0]
        state = seat.get("status")
        if state not in ("idle", "done", "working") or seat.get("state") != "live":
            rows.append([name, "unknown seat state"])
            continue
        if not jobs:
            rows.append([name, "unassigned" if state != "working" else "working without assignment"])
            continue
        task = jobs[0]["id"]
        if not re.fullmatch(r"Q-[0-9]+", task):
            raise ValueError("unexpected task identifier")
        report = fingerprint(task, "REPORT.md")
        progress = fingerprint(task, "PROGRESS.md")
        if report or state != "working":
            rows.append([name, task, state, seat.get("turn"), report, progress])
    return rows


def fingerprint(task, file):
    # Only metadata. Never follow a redirected artifact directory.
    path = Path(".artifacts") / task / file
    for part in (path.parent.parent, path.parent, path):
        try:
            st = part.lstat()
        except FileNotFoundError:
            return None
        if part.is_symlink() or getattr(st, "st_file_attributes", 0) & 1024:
            raise ValueError("redirected report path")
    return [st.st_mtime_ns, st.st_size]


def inspect(lead=None):
    roster = json.loads(subprocess.check_output([shutil.which("hc") or "hc", "ls"], timeout=20))["terminals"]
    if lead is not None and not any(
        t.get("name") == "dev-astra" and t.get("address") == lead and t.get("state") == "live"
        for t in roster
    ):
        raise SystemExit("lead changed, ending shift")
    tasks = json.loads(subprocess.check_output([shutil.which("hx") or "hx", "task", "list"], timeout=30))
    return snapshot(roster, tasks, fingerprint)


def wait(seen, read, watch):
    # No permanent dismissal. Recheck even unchanged outstanding work on timeout.
    rows = read()
    if not rows or token(rows) == seen:
        watch()
        rows = read()
    return {"token": token(rows), "review": rows}


def token(rows):
    return hashlib.sha256(json.dumps(rows).encode()).hexdigest()[:16]


def watch():
    result = subprocess.run([shutil.which("hx") or "hx", "team", "watch", "--timeout", "60"],
                            timeout=110, stdout=subprocess.PIPE)
    if result.returncode == 1:
        for line in result.stdout.splitlines():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if isinstance(event, dict) and (event.get("type") == "notice-held" or event.get("notice")):
                return "notice needs review"
    result.check_returncode()
    return None


def continuous(read, wake, emit):
    """Emit the starting snapshot, then re-arm on every event or timeout."""
    notice = None
    while True:
        rows = read()
        emit({"at": dt.datetime.now(dt.timezone.utc).isoformat(),
              "token": token(rows), "review": rows, "notice": notice})
        notice = wake()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seen")
    parser.add_argument("--now", action="store_true")
    parser.add_argument("--continuous", metavar="LEAD_ADDRESS")
    args = parser.parse_args()
    if args.continuous:
        if args.now or args.seen:
            parser.error("--continuous is a separate mode")
        continuous(lambda: inspect(args.continuous), watch,
                   lambda row: print(json.dumps(row), flush=True))
    print(json.dumps(wait(args.seen, inspect, (lambda: None) if args.now else watch)))
