"""Observe v1 hand-offs after their single delivery attempt.

Cloud observers survive the sending foreground command, tolerate a bounded
same-session reconnect, and wake the current owning Sol once when the cloud
pane is replaced, stays closed while Thinking, or misses its bounded deadline.
Uncertain wake delivery is durable: a restarted observer never replays it.
"""

from __future__ import annotations

import hashlib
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
CLOUD_RECONNECT_GRACE_SECONDS = 30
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


def _closed_thinking_screen(detected, child: str) -> str | None:
    from hx import cloud_worker, team_stalls

    try:
        screen = str(detected.read(child, 80))
    except Exception:
        return None
    if not cloud_worker.server_closed_while_thinking(screen, screen):
        return None
    return team_stalls.digest(screen)


def _verified_same_session_reattachment(check: dict, child) -> bool:
    from hx import cloud_worker

    slot = check.get("child_slot")
    fingerprint = check.get("child_resume_fingerprint")
    if not slot or not fingerprint or child is None:
        return False
    try:
        registry = cloud_worker.load_registry(missing_ok=False)
    except Exception:
        return False
    entry = next((row for row in registry.get("slots", [])
                  if row.get("slot") == slot), None)
    if not isinstance(entry, dict) or not cloud_worker._is_free(entry):
        return False
    if entry.get("status") != "attached" or entry.get("holder_name") != check["child"]:
        return False
    if entry.get("holder_terminal") != child.get("address"):
        return False
    session = entry.get("session_id")
    if not isinstance(session, str) or not session:
        return False
    if hashlib.sha256(session.encode("utf-8")).hexdigest() != fingerprint:
        return False
    return child.get("devin_resume_fingerprint") == fingerprint


def _write_cloud_failure_once(path: Path, check: dict, reason: str, now: float, notify) -> bool:
    from hx import ledger

    observation = path.parent / "handoff-checks" / path.name
    receipt = {**check, "outcome": "failed", "reason": reason,
               "observed_at": now, "id": path.stem}
    observation.parent.mkdir(parents=True, exist_ok=True)
    try:
        with observation.open("x", encoding="utf-8") as log:
            json.dump(receipt, log)
    except FileExistsError:
        return False

    message = (f"Cloud hand-off {path.stem} for {check['recipient']} stopped: {reason}. "
               "Inspect the existing verified Free slot and held report. No new session was "
               "started and the original prompt was not resent.")

    def claim_enter():
        if receipt.get("notification_enter_attempted"):
            raise ValueError("cloud handoff notification already attempted Enter")
        receipt["notification_enter_attempted"] = True
        ledger._atomic_write_json(observation, receipt)

    try:
        delivery = notify(check["recipient"], message, claim_enter)
        if delivery is not None:
            receipt["notification"], receipt["notification_reason"] = delivery
    except Exception as exc:
        receipt["notification"] = "uncertain"
        receipt["notification_reason"] = f"{exc}; delivery is not retried"
    ledger._atomic_write_json(observation, receipt)
    return True


def observe_cloud_finish(path: Path, check: dict, *, detected=None, clock=time.time, sleep=time.sleep,
                         notify=None) -> None:
    from hx import host, say

    detected = detected if detected is not None else host.detect()
    if detected is None:
        return
    if notify is None:
        def notify(target, message, claim_enter):
            return say.notify(target, message)
    check = dict(check)
    observation = path.parent / "handoff-checks" / path.name
    if observation.exists():
        return
    deadline = check["sent_at"] + CLOUD_WATCH_SECONDS
    previous_parent = check["parent_at_dispatch"]
    unreadable_since = None
    unchanged_disconnect = None
    expected_session = check.get("child_session_id")
    expected_resume = check.get("child_resume_fingerprint")
    while clock() < deadline:
        if observation.exists():
            return
        now = clock()
        child = say._host_member(detected, check["child"])
        parent = say._host_member(detected, check["recipient"])
        unreadable = child is None or child.get("status") == "unknown"
        if child is not None and expected_session and child.get("session_id") is None:
            unreadable = True
        if child is not None and expected_resume and child.get("devin_resume_fingerprint") is None:
            unreadable = True
        if unreadable:
            unreadable_since = now if unreadable_since is None else unreadable_since
            if now - unreadable_since >= CLOUD_RECONNECT_GRACE_SECONDS:
                _write_cloud_failure_once(
                    path, check, "the cloud pane or provider session was unreadable through the reconnect grace",
                    now, notify)
                return
            sleep(min(POLL_SECONDS, max(0.0, deadline - now)))
            continue
        unreadable_since = None
        if expected_session and child.get("session_id") != expected_session:
            _write_cloud_failure_once(path, check, "the cloud provider session changed", now, notify)
            return
        if expected_resume and child.get("devin_resume_fingerprint") != expected_resume:
            _write_cloud_failure_once(path, check, "the cloud provider session changed", now, notify)
            return
        if (str(child["address"]) != check["child_address"]
                or child.get("created_ms") != check["child_created_ms"]):
            if _verified_same_session_reattachment(check, child):
                check["child_address"] = str(child["address"])
                check["child_created_ms"] = child.get("created_ms")
                check["reattached"] = True
                unreadable_since = None
            elif expected_resume and child.get("devin_resume_fingerprint") == expected_resume:
                unreadable_since = now if unreadable_since is None else unreadable_since
                if now - unreadable_since >= CLOUD_RECONNECT_GRACE_SECONDS:
                    _write_cloud_failure_once(
                        path, check, "the same-session cloud reattachment could not be verified",
                        now, notify)
                    return
                sleep(min(POLL_SECONDS, max(0.0, deadline - now)))
                continue
            else:
                reason = ("the cloud pane address changed"
                          if str(child["address"]) != check["child_address"]
                          else "the cloud pane was replaced")
                _write_cloud_failure_once(path, check, reason, now, notify)
                return
        disconnected = _closed_thinking_screen(detected, check["child"])
        if disconnected and disconnected == unchanged_disconnect:
            _write_cloud_failure_once(
                path, check, "the unchanged pane shows Thinking after the connection closed by server",
                now, notify)
            return
        unchanged_disconnect = disconnected
        # A verified reattachment can restart the terminal-local turn counter;
        # its idle provider state is completion evidence for the resumed session.
        if (child["status"] in {"idle", "done"}
                and (say._turn_advanced(child, check["child_turn"]) or check.get("reattached"))):
            baseline = previous_parent or parent
            if baseline:
                observe(
                    path, {**check, "sent_at": now, "address": str(baseline["address"]),
                           "created_ms": baseline.get("created_ms"), "turn": baseline.get("turn"),
                           "flag_to": check["recipient"]},
                    detected=detected, clock=clock, sleep=sleep, notify=notify,
                )
            return
        previous_parent = parent or previous_parent
        sleep(min(POLL_SECONDS, max(0.0, deadline - now)))
    _write_cloud_failure_once(
        path, check, "the cloud turn did not finish before the bounded watch deadline",
        clock(), notify)
