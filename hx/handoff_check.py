"""Observe a v1 idle report after its single delivery attempt."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import time

from hx import spawn

DEADLINE_SECONDS = 60
POLL_SECONDS = 2
CLOUD_WATCH_SECONDS = 3600


def launch(path: Path, check: dict) -> None:
    root = str(Path(__file__).resolve().parents[1])
    bootstrap = (
        "import json,sys; from pathlib import Path; sys.path.insert(0,sys.argv[1]); "
        "from hx.handoff_check import run; run(Path(sys.argv[2]),json.loads(sys.argv[3]))"
    )
    options = ({"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32"
               else {"start_new_session": True})
    spawn.Popen(
        [sys.executable, "-I", "-B", "-c", bootstrap, root, str(path.resolve()), json.dumps(check)],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        close_fds=True, **options,
    )


def observe(path: Path, check: dict, *, detected=None, clock=time.time, sleep=time.sleep, notify=None) -> None:
    from hx import host, say

    detected = detected if detected is not None else host.detect()
    notify = notify if notify is not None else say.notify
    observation = path.parent / "handoff-checks" / path.name
    deadline = check["sent_at"] + DEADLINE_SECONDS
    while not observation.exists():
        member = say._host_member(detected, check["recipient"]) if detected else None
        now = clock()
        if (member and str(member["address"]) == check["address"]
                and member.get("created_ms") == check["created_ms"]
                and say._turn_advanced(member, check["turn"])):
            outcome = "started"
        elif now >= deadline:
            outcome = "flagged"
        else:
            sleep(min(POLL_SECONDS, deadline - now))
            continue

        observation.parent.mkdir(parents=True, exist_ok=True)
        try:
            with observation.open("x", encoding="utf-8") as log:
                json.dump({**check, "outcome": outcome, "observed_at": now, "id": path.stem}, log)
        except FileExistsError:
            return
        if outcome == "flagged":
            message = (f"Idle hand-off {path.stem} ({check['source']}) from {check['sender']} "
                       f"to {check['recipient']} still has no observed new turn after 60 seconds. "
                       "Inspect the existing hand-off. The original report was not resent.")
            try:
                notify(check["flag_to"], message)
            except (OSError, ValueError):
                # The observation remains available even if the notification failed.
                pass
        return


def run(path: Path, check: dict) -> None:
    if "child" in check:
        observe_cloud_finish(path, check)
    else:
        observe(path, check)


def observe_cloud_finish(path: Path, check: dict, *, detected=None, clock=time.time, sleep=time.sleep,
                         notify=None) -> None:
    from hx import host, say

    detected = detected if detected is not None else host.detect()
    if detected is None:
        return
    deadline = check["sent_at"] + CLOUD_WATCH_SECONDS
    previous_parent = None
    while clock() < deadline:
        child = say._host_member(detected, check["child"])
        parent = say._host_member(detected, check["recipient"])
        if not child or str(child["address"]) != check["child_address"]:
            return
        if child.get("created_ms") != check["child_created_ms"]:
            return
        if child["status"] in {"idle", "done"} and say._turn_advanced(child, check["child_turn"]):
            baseline = previous_parent
            if baseline and baseline["status"] in {"idle", "done"}:
                observe(
                    path, {**check, "sent_at": clock(), "address": str(baseline["address"]),
                           "created_ms": baseline.get("created_ms"), "turn": baseline.get("turn")},
                    detected=detected, clock=clock, sleep=sleep, notify=notify,
                )
            return
        previous_parent = parent
        sleep(min(POLL_SECONDS, max(0.0, deadline - clock())))
