"""One bound Codex paste, shared by the inline receipt and later watch ticks."""
from __future__ import annotations

import datetime as dt
import time

from hx import host, say_outbox, say_proof, say_receipts

# Leave time for recording the outcome and releasing both claims.
CLAIM_WORK_SECONDS = 10.0
KEY_RESERVE = 2.0
FOLLOW_SECONDS = 900


def _queued(screen):
    return say_receipts._queue_visible(screen, "codex") or bool(host._codex_queued_preview_blocks(screen))


def arm(proof, sender, destination, before):
    proof["turn"] = destination["turn"]
    proof["origin"] = {key: sender.get(key) for key in ("name", "address", "pid", "created_ms")}
    proof["can_enter"] = bool(
        destination["status"] in host.SETTLED and before and host._codex_composer_empty(before)
        and not _queued(before))
    proof["pasted_after"] = say_outbox._now()


def _eligible(record, live, sender):
    proof = record["proof"]
    now = dt.datetime.now(dt.timezone.utc)
    age = (now - say_proof._instant(proof["pasted_after"])).total_seconds()
    origin = proof["origin"]
    return (proof["can_enter"] is True and not record.get("enter_used")
            and live["kind"] == "codex" and live["status"] in host.SETTLED and not live.get("focused")
            and type(proof["turn"]) is int and live.get("turn") == proof["turn"]
            and say_proof.same_seat(proof["recipient"], live)
            and sender and origin["name"] == sender["name"] == proof["sender"]
            and origin["address"] == sender["address"] == proof["address"]
            and all(type(origin[k]) is int and origin[k] > 0 and sender.get(k) == origin[k]
                    for k in ("pid", "created_ms"))
            and 0 <= age < FOLLOW_SECONDS
            and (not record.get("expires_at") or say_proof._instant(record["expires_at"]) > now))


def _exact(screen, record, sender, live):
    text = record["text"]
    return (screen and (screen.complete or screen.how == "screen")
            and host._codex_holds_message(screen, text, sender, title=live.get("title"))
            and not host._CODEX_SCROLL_HINT.search(screen) and not _queued(screen))


def advance(detected, path, record, sender, live, deadline):
    """Caller owns the file and delivery claims. No transport or destructive keys here."""
    if say_outbox._record_state(record) != "awaiting-input" or record.get("id") != path.stem:
        return False
    try:
        observation = say_proof.observe(record, live, before_key=True)
        if observation != "absent":
            return observation == "submitted"
        if not _eligible(record, live, sender) or deadline - time.monotonic() <= KEY_RESERVE:
            return False
        address = live["address"]
        if not _exact(detected.read_address(address, 0), record, sender, live):
            return False
        time.sleep(0.25)
        current = detected._member_at(address)
        if not _eligible(record, current, sender):
            return False
        observation = say_proof.observe(record, current, before_key=True)
        if observation != "absent":
            return observation == "submitted"
        if not _exact(detected.read_address(address, 0), record, sender, current):
            return False
        if deadline - time.monotonic() <= KEY_RESERVE or say_outbox._read_record(path) != record:
            return False
        # A crash or lost key reply must never give the watcher a second Enter.
        say_outbox._write_state(path, "awaiting-input", enter_used=True)
        saved = say_outbox._read_record(path)
        if not saved or saved != dict(record, enter_used=True, updated_at=saved["updated_at"]):
            return False
        record.update(saved)
        detected.press(current, "enter")
        while time.monotonic() < deadline:
            if say_proof.observe(record, current) == "submitted":
                return True
            time.sleep(0.25)
    except (*say_proof._READ_ERRORS, KeyError, TypeError, AttributeError):
        return False
    return False


def watch(detected, path, record, roster):
    """Reacquire both claims without ever entering the resend path."""
    from hx import say

    live = roster.get(record["target"])
    sender = roster.get(record["sender"])
    if not live or not isinstance(detected, host.HcHost) or not record.get("proof"):
        return
    deadline = time.monotonic() + CLAIM_WORK_SECONDS
    claim = say_outbox._claim(path)
    if claim == "stale":
        claim = say_outbox._claim(path)
    if claim != "claimed":
        return
    admitted = False
    token = host.delivery_deadline.set(deadline)
    try:
        if say_outbox._read_record(path) != record:
            return
        if say_proof.observe(record, live) == "submitted":
            submitted = True
        elif record.get("enter_used") or not sender:
            return
        else:
            try:
                if not _eligible(record, live, sender):
                    return
            except (*say_proof._READ_ERRORS, KeyError, TypeError, AttributeError):
                return
            admitted, _ = say._admit_delivery(record["target"], path.stem, live, poll=True)
            submitted = admitted and advance(detected, path, record, sender, live, deadline)
        if submitted and say_outbox._read_record(path) == record:
            say_outbox._write_state(path, "delivered", receipt="submitted",
                                    note="exact user input in original session")
    finally:
        host.delivery_deadline.reset(token)
        if admitted:
            say._release_delivery(record["target"], path.stem)
        say_outbox._release_claim(path)
