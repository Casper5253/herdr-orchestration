"""Observe a v1 idle report after its single delivery attempt."""

from __future__ import annotations

import json
from pathlib import Path
from queue import Empty, Queue
import subprocess
import sys
from threading import Thread
import time

from hx import spawn

DEADLINE_SECONDS = 60
POLL_SECONDS = 2
CLOUD_WATCH_SECONDS = 3600
CLOUD_POLL_SECONDS = 10  # each look launches several programs, and a cloud unit takes minutes
AUTH_TIMEOUT_SECONDS = 8


def launch(path: Path, check: dict) -> None:
    root = str(Path(__file__).resolve().parents[1])
    bootstrap = (
        "import json,sys; from pathlib import Path; sys.path.insert(0,sys.argv[1]); "
        "from hx.handoff_check import run; run(Path(sys.argv[2]),json.loads(sys.argv[3]))"
    )
    options = ({"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32"
               else {"start_new_session": True})
    process = spawn.Popen(
        [sys.executable, "-I", "-B", "-c", bootstrap, root, str(path.resolve()), json.dumps(check)],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        close_fds=True, **options,
    )
    # The observer must establish its own identity while this caller still has
    # the terminal's ancestry. After this handshake it never adopts a new one.
    reply = Queue(maxsize=1)
    Thread(target=lambda: reply.put(process.stdout.readline()), daemon=True).start()
    try:
        if reply.get(timeout=AUTH_TIMEOUT_SECONDS).strip() != b"ready":
            raise OSError("handoff observer could not verify its sender")
    except Empty as exc:
        process.kill()
        raise OSError("handoff observer did not verify its sender in time") from exc
    finally:
        process.stdout.close()


def observe(path: Path, check: dict, *, detected=None, clock=time.time, sleep=time.sleep, notify=None) -> None:
    from hx import host, ledger, say

    detected = detected if detected is not None else host.detect()
    if notify is None:
        def notify(target, message, claim_enter):
            return say.notify(target, message)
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
        receipt = {**check, "outcome": outcome, "observed_at": now, "id": path.stem}
        try:
            with observation.open("x", encoding="utf-8") as log:
                json.dump(receipt, log)
        except FileExistsError:
            return
        if outcome == "flagged":
            message = (f"Idle hand-off {path.stem} ({check['source']}) from {check['sender']} "
                       f"to {check['recipient']} still has no observed new turn after 60 seconds. "
                       "Inspect the existing hand-off. The original report was not resent.")
            def claim_enter():
                if receipt.get("notification_enter_attempted"):
                    raise ValueError("handoff notification already attempted Enter")
                receipt["notification_enter_attempted"] = True
                ledger._atomic_write_json(observation, receipt)

            try:
                delivery = notify(check["flag_to"], message, claim_enter)
                if delivery is not None:
                    receipt["notification"], receipt["notification_reason"] = delivery
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                receipt["notification"] = "failed"
                receipt["notification_reason"] = str(exc)
            ledger._atomic_write_json(observation, receipt)
        return


def run(path: Path, check: dict, *, detected=None, ready=None, clock=time.time, sleep=time.sleep) -> None:
    from hx import host, say

    detected = detected if detected is not None else host.detect()
    sender = detected.own() if isinstance(detected, host.HcHost) else None
    expected = check["recipient"] if "child" in check else check["sender"]
    if not sender or sender["name"] != expected:
        return
    fields = ("name", "team", "role", "address", "pid", "created_ms")
    identity = tuple(sender.get(field) for field in fields)
    if ready is None:
        print("ready", flush=True)
    else:
        ready()

    def notify(target, message, claim_enter):
        current = detected.info(sender["name"])
        if tuple(current.get(field) for field in fields) != identity:
            raise ValueError("handoff observer sender terminal changed")
        return say._notify_as(detected, current, target, message, claim_enter=claim_enter)

    observer = observe_cloud_finish if "child" in check else observe
    observer(path, check, detected=detected, clock=clock, sleep=sleep, notify=notify)


def observe_cloud_finish(path: Path, check: dict, *, detected=None, clock=time.time, sleep=time.sleep,
                         notify=None) -> None:
    from hx import host, say

    detected = detected if detected is not None else host.detect()
    if detected is None:
        return
    deadline = check["sent_at"] + CLOUD_WATCH_SECONDS
    previous_parent = check["parent_at_dispatch"]
    while clock() < deadline:
        child = say._host_member(detected, check["child"])
        parent = say._host_member(detected, check["recipient"])
        if not child or str(child["address"]) != check["child_address"]:
            return
        if child.get("created_ms") != check["child_created_ms"]:
            return
        if child["status"] in {"idle", "done"} and say._turn_advanced(child, check["child_turn"]):
            baseline = previous_parent
            if baseline and (baseline["status"] in {"idle", "done"}
                             or (parent and parent["status"] in {"idle", "done"})):
                observe(
                    path, {**check, "sent_at": clock(), "address": str(baseline["address"]),
                           "created_ms": baseline.get("created_ms"), "turn": baseline.get("turn")},
                    detected=detected, clock=clock, sleep=sleep, notify=notify,
                )
            return
        previous_parent = parent
        sleep(min(CLOUD_POLL_SECONDS, max(0.0, deadline - clock())))
