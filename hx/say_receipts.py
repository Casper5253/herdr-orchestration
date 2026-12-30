from __future__ import annotations

import re
import subprocess
import time
from collections.abc import Callable

from hx import host

_SAME_TURN_COMPOSERS = frozenset({"opencode", "devin"})
SUBMIT_POLL_SECONDS = 10.0  # a busy receiver's turn advances at its next provider turn
KEY_SETTLE_SECONDS = 0.75
POLL_INTERVAL_SECONDS = 0.25

def _bound_address(detected: host.Host, name: str, member: host.Member | None) -> str | None:
    # Custom hosts may supply their own info and read implementations.
    if (type(detected) is host.HcHost and member is not None
            and member["name"] == name and host._same_bound_member(member, member)):
        return member["address"]
    return None


def _host_member(detected: host.Host, name: str, *, bound: host.Member | None = None) -> host.Member | None:
    try:
        address = _bound_address(detected, name, bound)
        if address and isinstance(detected, host.HcHost):
            return detected._member_at(address)
        return detected.info(name)
    except Exception:
        return None


def _member_before_deadline(detected: host.Host, name: str, deadline: float) -> host.Member | None:
    while True:
        member = _host_member(detected, name)
        if member is not None or time.monotonic() >= deadline:
            return member
        time.sleep(POLL_INTERVAL_SECONDS)


def _host_status(detected: host.Host, name: str) -> str:
    member = _host_member(detected, name)
    return str(member["status"]) if member else "unknown"


def _turn_advanced(member: host.Member, sent_turn: int | None) -> bool:
    turn = member.get("turn")
    return (isinstance(sent_turn, int) and not isinstance(sent_turn, bool)
            and isinstance(turn, int) and not isinstance(turn, bool) and turn > sent_turn)


def _await_advance(detected: host.Host, name: str, sent_turn: int | None, seconds: float,
                   *, bound: host.Member | None = None) -> bool:
    """Only a turn advance proves submission. A busy pane may be doing unrelated work."""
    return _poll_turn(detected, name, sent_turn, seconds, stop_on_working=False, bound=bound) == "turn"


def _wait_started(detected: host.Host, name: str, sent_turn: int | None, seconds: float,
                  *, bound: host.Member | None = None) -> str:
    """A working pane must not take another submit key, even without a new turn."""
    return _poll_turn(detected, name, sent_turn, seconds, stop_on_working=True, bound=bound)


def _poll_turn(detected: host.Host, name: str, sent_turn: int | None, seconds: float,
               *, stop_on_working: bool, bound: host.Member | None = None) -> str:
    deadline = time.monotonic() + seconds
    while True:
        member = _host_member(detected, name, bound=bound)
        if member is None:
            return ""
        if bound is not None and not host._same_terminal(bound, member):
            return "changed"
        if bound is None and _bound_address(detected, name, member):
            bound = member.copy()
        if _turn_advanced(member, sent_turn):
            return "turn"
        if stop_on_working and member["status"] == "working":
            return "working"
        if member["status"] in ("blocked", "error"):
            return ""
        if time.monotonic() >= deadline:
            return ""
        time.sleep(POLL_INTERVAL_SECONDS)


def _queue_visible(screen: str, kind: str) -> bool:
    """A provider queue shows unsent messages; Enter would send those, not ours."""
    if kind == "devin":
        return bool((host._queued_text(screen, "devin") or "").strip())
    if kind == "opencode":
        return any(re.search(r"(?<!\w)QUEUED(?!\w)", block) and block.strip()
                   for block in re.split(r"\n\s*\n", screen or ""))
    return "Queued follow-up inputs" in (screen or "")


def _read_composer(detected: host.Host, name: str, kind: str, *, require_complete: bool = False,
                   bound: host.Member | None = None) -> tuple[str, str | None]:
    try:
        address = _bound_address(detected, name, bound)
        # A history request can scroll an idle Codex away from its composer.
        lines = 0 if kind == "codex" else 60
        if address and isinstance(detected, host.HcHost):
            screen = detected.read_address(address, lines)
        else:
            screen = detected.read(name, lines)
    except Exception:
        return "", None
    visible = host.ReadText(
        str(screen), complete=getattr(screen, "complete", None),
        why=getattr(screen, "why", None), how=getattr(screen, "how", None))
    if (getattr(screen, "complete", None) is False
            and (require_complete or getattr(screen, "how", None) not in ("screen", "history"))):
        return visible, None
    return visible, host._composer_text(str(screen), kind, allow_full_devin=True)


def _history_region(screen: str, kind: str) -> str:
    if kind == "opencode":
        lines = (screen or "").splitlines()
        status = next((index for index in range(len(lines) - 1, -1, -1)
                       if lines[index].strip().lstrip("\u2503").strip().startswith("Build")),
                      None)
        if status is None:
            return ""
        top = status - 1
        while top >= 0 and lines[top].lstrip().startswith("\u2503"):
            top -= 1
        region = "\n".join(lines[:top + 1])
        blocks = re.split(r"\n\s*\n", region)
        kept = [block for block in blocks
                if not re.search(r"(?<!\w)QUEUED(?!\w)", block)]
        return "\n\n".join(kept)
    if kind == "devin":
        lines = (screen or "").splitlines()
        if not lines:
            return ""
        rule = next((index for index in range(len(lines) - 1, -1, -1)
                     if host._DEVIN_FOOTER_RULE.fullmatch(lines[index].strip())), None)
        if rule is None:
            return screen or ""
        bottom = lines[rule].strip()
        top = None
        if len(bottom) >= 3 and len(set(bottom)) == 1:
            for index in range(rule - 1, -1, -1):
                line = lines[index].strip()
                if len(line) == len(bottom) and host._DEVIN_COMPOSER_TOP.fullmatch(line):
                    top = index
                    break
        if top is None:
            return ""
        region = lines[:top]
        for index in range(len(region) - 1, -1, -1):
            if host._DEVIN_QUEUE_BANNER.match(region[index].strip()):
                region = region[:index]
                break
        return "\n".join(region)
    return ""


def _history_message_count(region: str, sent: str) -> int:
    """Visible user-message occurrences of exactly this send in a history region.

    The comparison is deliberately structural. A bare block whose whole text is
    the send counts, and so does the host envelope around that same text. A
    longer assistant block that quotes the send does not count, nor does the
    body without its sender header. Wrapping whitespace is ignored because the
    terminal rewraps user rows.
    """
    target = re.sub(r"\s+", "", sent or "")
    if len(target) < 16:
        return 0
    count = 0
    for block in re.split(r"\n\s*\n", region or ""):
        compact = re.sub(r"\s+", "", block)
        if compact == target:
            count += 1
            continue
        envelope = re.fullmatch(r'<hcfrom="[^"]+">(.*)</hc>', compact)
        if envelope is not None and envelope.group(1) == target:
            count += 1
    return count


def _screen_history_shows_message(screen: str, kind: str, sent: str, before: str = "") -> bool:
    """A new user-message occurrence after this send, never pre-send history.

    Codex has no provider-specific history check here: without a record-specific
    timestamped source, a visible old prompt cannot prove this record arrived.
    """
    if kind not in ("opencode", "devin") or not before:
        return False
    after = _history_message_count(_history_region(screen, kind), sent)
    prior = _history_message_count(_history_region(before, kind), sent)
    return after > prior


def _flush_queued_send(
    detected: host.Host,
    member: host.Member,
    name: str,
    kind: str,
    text: str,
    screen: str,
) -> tuple[str, str | None]:
    """Our send sits in the provider's visible queue: press its submit key once.

    Devin holds sends in a `N queued` list while the agent works and Enter on
    the empty composer sends them. `submitted` needs the queue to let go of
    the text; anything less stays retryable, never receipted.
    """
    # A working receiver drains its own queue when the turn ends; pressing
    if member["status"] == "working":
        return "queued", None
    if member["status"] not in ("idle", "done"):
        return "pending", f"send queued; receiver {member['status']}"
    key, _ = host._submit_key(screen, kind)
    try:
        pressed = detected.press(member, key)
    except Exception:
        pressed = False
    if not pressed:
        return "pending", f"send queued; {key} press failed"
    time.sleep(KEY_SETTLE_SECONDS)
    screen, staged = _read_composer(detected, name, kind)
    if staged is None or getattr(screen, "complete", None) is not True:
        return "uncertain", f"send queued; no complete composer identified after {key}"
    if host._queue_holds(screen, kind, text):
        return "pending", f"send still queued after {key}"
    if not host._composer_empty(staged, kind):
        return "pending", f"send staged in composer after {key}"
    return "submitted", None


def _codex_input_key(text: str) -> str:
    compact = re.sub(r"\s+", "", text)
    envelope = re.fullmatch(r'<hcfrom="[^"]+">(.*)</hc>', compact)
    return envelope[1] if envelope else compact


def _codex_transcript_inputs(screen: str) -> list[str]:
    lines = screen.splitlines()
    status = next((i for i in reversed(range(len(lines))) if host._CODEX_STATUS_LINE.search(lines[i])), 0)
    blocks = re.split(r"\n\s*\n", "\n".join(lines[:status]))
    prompts = [block.strip()[1:] for block in blocks if block.strip().startswith("\u203a")]
    return [_codex_input_key(prompt) for prompt in prompts[:-1]]


def _codex_followups(screen: str) -> list[str]:
    queue = screen.rpartition("Queued follow-up inputs")[2].partition("edit last queued message")
    if not queue[1]:
        return []
    rows = re.split(r"(?m)^\s*\u21b3\s*", queue[0])[1:]
    if rows:
        rows[-1] = rows[-1].rsplit("\n", 1)[0]
    return [_codex_input_key(row) for row in rows]


def _codex_last_queued_is_ours(screen: str, text: str, sender: host.Member) -> bool:
    """Whether the last item of Codex's real follow-up queue is exactly our message.

    Only a step before taking it back, never a receipt: a queued message has not
    been read, and a screen can quote a queue.
    """
    lines = screen.splitlines()
    start = next((i for i in range(len(lines) - 1, -1, -1)
                  if lines[i].strip() == "\u2022 Queued follow-up inputs"), None)
    if start is None:
        return False
    items: list[list[str]] = []
    for line in lines[start + 1:]:
        if line.strip().endswith("edit last queued message"):
            return bool(items) and any(host._wraps_to(items[-1], envelope)
                                       for envelope in host._codex_envelopes(text, sender))
        if line.startswith("  \u21b3 "):
            items.append([line[4:]])
        elif items and line.startswith("    "):
            items[-1].append(line[4:])
        else:
            return False
    return False


def _codex_pop_followup_state(
    detected: host.Host,
    member: host.Member,
    name: str,
    screen: str,
    staged: str | None,
    text: str,
    sender: host.Member,
    *,
    deadline: float | None = None,
) -> tuple[str, host.Member | None]:
    key = _codex_input_key(text)
    queue = _codex_followups(screen)
    if (not queue or queue[-1] != key or queue.count(key) != 1 or staged is None
            or getattr(screen, "complete", None) is not True
            or not host._composer_empty(staged, "codex")
            or not _codex_last_queued_is_ours(screen, text, sender)):
        return "no", None
    live = _host_member(detected, name)
    if live is None:
        return "missing", None
    if not host._same_terminal(member, live):
        return "changed", live
    if live["status"] != "working":
        return "no", live
    if not detected.press(live, "shift+left"):
        return "no", live
    after, draft = _read_composer(detected, name, "codex")
    if not (draft is not None and host._codex_holds_message(after, text, sender)
            and _codex_followups(after) == queue[:-1]):
        return "no", live
    live = (_member_before_deadline(detected, name, deadline) if deadline is not None
            else _host_member(detected, name))
    if live is None:
        return "missing", None
    if not host._same_terminal(member, live):
        return "changed", live
    return "popped", live


def _codex_pop_followup(detected: host.Host, member: host.Member, name: str,
                        screen: str, staged: str | None, text: str, sender: host.Member,
                        *, deadline: float | None = None) -> bool:
    """Take our own last queued message back into the composer of the same seat."""
    state, _ = _codex_pop_followup_state(
        detected, member, name, screen, staged, text, sender, deadline=deadline)
    return state == "popped"


def _exact_draft_same_terminal(
    detected: host.Host,
    member: host.Member,
    name: str,
    text: str,
    sender: host.Member,
    deadline: float,
) -> tuple[str, host.Member | None]:
    while True:
        screen, _ = _read_composer(detected, name, "codex", bound=member)
        exact = host._codex_holds_message(screen, text, sender)
        live = _host_member(detected, name, bound=member)
        if live is not None and not host._same_terminal(member, live):
            return "changed", live
        if not exact:
            return "draft", live
        if live is not None:
            return "same", live
        if time.monotonic() >= deadline:
            return "missing", None
        time.sleep(POLL_INTERVAL_SECONDS)


def _steering_receipt(detected: host.Host, member: host.Member, name: str,
                      text: str, before: str, sender: host.Member) -> tuple[str, str | None]:
    """Watch for our own message; `member` is the receiver verified before the send.

    The separate Enter belongs to HcHost.submit_staged. This only takes back a
    message of ours that Codex put in its follow-up queue.
    """
    key = _codex_input_key(text)
    previous = host._codex_own_inputs(before, text, sender)
    already_queued = key in _codex_followups(before)
    deadline = time.monotonic() + SUBMIT_POLL_SECONDS
    entered = False
    while True:
        screen, staged = _read_composer(detected, name, "codex", bound=member)
        live = _host_member(detected, name, bound=member)
        if live is not None and not host._same_terminal(member, live):
            return "uncertain", "receiver changed during steer"
        if live is not None and host._codex_own_inputs(screen, text, sender) > previous:
            return "steered", None
        if live is not None and not entered and live["status"] == "working" and not already_queued:
            pop, _ = _codex_pop_followup_state(
                detected, member, name, screen, staged, text, sender, deadline=deadline)
            if pop == "changed":
                return "uncertain", "receiver changed during steer"
            if pop == "missing":
                live = None
            elif pop == "popped":
                final, observed = _exact_draft_same_terminal(
                    detected, member, name, text, sender, deadline)
                if final == "changed":
                    return "uncertain", "receiver changed during steer"
                if final == "missing":
                    live = None
                elif final == "same" and observed is not None:
                    live = observed
                    entered = True
                    if not detected.press(live, "enter"):
                        return "uncertain", "steer Enter press failed"
        if time.monotonic() >= deadline:
            if live is None:
                return "uncertain", "receiver observation missing during steer"
            return "uncertain", "no same-turn submission evidence"
        time.sleep(POLL_INTERVAL_SECONDS)


def _exact_codex_draft(screen: str, text: str, sender: host.Member) -> bool:
    """Match the full Herdr envelope on a complete screen, preserving row spaces."""
    if (getattr(screen, "complete", None) is not True or not text or "\n" in text
            or host._CODEX_SCROLL_HINT.search(str(screen))
            or "Queued follow-up inputs" in screen or host._below_codex_status(screen)):
        return False
    lines = screen.splitlines()
    status = next((i for i in reversed(range(len(lines))) if host._CODEX_STATUS_LINE.search(lines[i])), None)
    if status is None:
        return False
    rows = []
    for line in reversed(lines[:status]):
        if not line.strip() and not rows:
            continue
        if line.startswith("\u203a "):
            rows.append(line[2:])
            break
        if not line.startswith("  ") or not line[2:].strip():
            return False
        rows.append(line[2:])
    else:
        return False
    composed = " ".join(reversed(rows))
    address = str(sender["address"])
    return bool(address and composed in {
        f'<hc from="{address}">{text}</hc>',
        f'<hc from="{address} {sender["name"]}">{text}</hc>',
    })


def _same_codex_terminal(before: host.Member, after: host.Member | None) -> bool:
    return bool(after and after["kind"] == "codex" and host._same_terminal(before, after)
                and before.get("session_id") == after.get("session_id"))


def _idle_codex_receipt(
    detected: host.HcHost,
    name: str,
    before: host.Member | None,
    sender: host.Member,
    text: str,
    previous_screen: str,
    result: host.SendResult,
    claim_enter: Callable[[], None] | None,
) -> tuple[str, str | None]:
    if not before or before["status"] not in {"idle", "done"}:
        return "uncertain", "unverified idle receiver"
    screen, staged = _read_composer(detected, name, "codex")
    live = _host_member(detected, name)
    previous = host._codex_own_inputs(previous_screen, text, sender)
    # A new turn can be anyone's. Only our own message in the transcript is proof.
    if _same_codex_terminal(before, live) and host._codex_own_inputs(screen, text, sender) > previous:
        return "submitted", None
    if not claim_enter or not before.get("session_id") or staged is None or not _exact_codex_draft(screen, text, sender):
        return "uncertain", "no exact idle draft submission evidence"
    if (not _same_codex_terminal(before, live) or live["status"] != before["status"]
            or type(before.get("turn")) is not int or live.get("turn") != before["turn"]
            or result["turn"] != before["turn"]):
        return "uncertain", "idle receiver changed before Enter"
    # Keep the delivery and record claims through the single attempt. Store its
    # intent first so a crash or ambiguous transport response cannot replay it.
    claim_enter()
    screen, staged = _read_composer(detected, name, "codex")
    confirmed = _host_member(detected, name)
    if (staged is None or not _exact_codex_draft(screen, text, sender)
            or not host._same_bound_member(before, confirmed) or confirmed["status"] != before["status"]
            or confirmed.get("turn") != before["turn"]):
        return "uncertain", "idle draft changed before Enter"
    try:
        if not detected.press(confirmed, "enter"):
            return "uncertain", "idle draft Enter could not be confirmed"
    except (OSError, ValueError, subprocess.SubprocessError):
        return "uncertain", "idle draft Enter could not be confirmed"

    deadline = time.monotonic() + SUBMIT_POLL_SECONDS
    while True:
        screen, staged = _read_composer(detected, name, "codex", bound=before)
        observed = _host_member(detected, name, bound=before)
        if observed is not None and not _same_codex_terminal(before, observed):
            break
        if (observed is not None and staged is not None and getattr(screen, "complete", None) is True
                and host._composer_empty(staged, "codex")
                and not _queue_visible(screen, "codex") and not host._codex_queued_preview_blocks(screen)):
            return "submitted", None
        if time.monotonic() >= deadline:
            if observed is None:
                return "uncertain", "receiver observation missing after idle draft Enter"
            break
        time.sleep(POLL_INTERVAL_SECONDS)
    return "uncertain", "no submission evidence after idle draft Enter"


def _codex_receipt(detected: host.HcHost, name: str, receiver: host.Member, sender: host.Member,
                   text: str, before_screen: str, evidence: dict[str, object]) -> tuple[str, str | None]:
    """Watch, never type: did our own message reach the Codex we sent it to?

    HcHost.submit_staged already owned the one Enter. The only proof is our
    exact envelope, new in the transcript of the same terminal, process and
    session. A message in the follow-up queue has not been read yet.
    """
    previous = host._codex_own_inputs(before_screen, text, sender)
    deadline = time.monotonic() + SUBMIT_POLL_SECONDS
    while True:
        screen, staged = _read_composer(detected, name, "codex", bound=receiver)
        observed = _host_member(detected, name, bound=receiver)
        evidence["samples"].append({
            "at_ms": int(time.time() * 1000), "session_id": observed.get("session_id") if observed else None,
            "turn": observed.get("turn") if observed else None,
            "status": observed.get("status") if observed else "missing",
            "composer": "unknown" if staged is None else
            "empty" if host._composer_empty(staged, "codex") else "staged"})
        if observed is not None and not host._same_terminal(receiver, observed):
            return "uncertain", "receiver changed during submission check"
        if observed is not None and host._codex_own_inputs(screen, text, sender) > previous:
            return "submitted", None
        if time.monotonic() >= deadline:
            if observed is None:
                return "uncertain", "receiver observation missing during submission check"
            return "uncertain", "our message is not in the Codex transcript"
        time.sleep(POLL_INTERVAL_SECONDS)


def _submission_evidence(
    detected: host.Host,
    name: str,
    result: host.SendResult,
    text: str,
    sent_ms: int,
    status_before: str,
    evidence: dict[str, object],
    before_screen: str = "",
    steer: bool = False,
    observe_only: bool = False,
    sender: host.Member | None = None,
    receiver: host.Member | None = None,
) -> tuple[str, str | None]:
    member = _host_member(detected, name)
    evidence["sent_turn"] = result["turn"]
    evidence["samples"] = []
    if member is None:
        if receiver is None or receiver["kind"] != "codex":
            return "uncertain", "no composer identified"
        member = receiver
    # Judge the seat we sent to before looking at what runs there now.
    elif receiver is not None and not host._same_terminal(receiver, member):
        return "uncertain", "receiver changed during submission check"
    kind = str(member["kind"])
    if kind not in host._COMPOSER_KINDS:
        if not _await_advance(detected, name, result["turn"], SUBMIT_POLL_SECONDS, bound=member):
            return "uncertain", "no submission evidence"
        return ("queued" if result["status"] == "working" else "submitted"), None
    same_turn = kind in _SAME_TURN_COMPOSERS
    if steer:
        if sender is None or receiver is None:
            return "uncertain", "no verified sender and receiver for this steer"
        if receiver["kind"] == "codex":
            return _steering_receipt(detected, receiver, name, text, before_screen, sender)
        if receiver["kind"] != "devin":
            return "uncertain", "unsupported steering receiver"
        # Devin uses its visible client-side queue. The ordinary composer
        # evidence path proves the staged text, presses Enter at most once,
        # and never mistakes a draft or foreign queued text for submission.
    if kind == "codex" and isinstance(detected, host.HcHost) and sender is not None and receiver is not None:
        return _codex_receipt(detected, name, receiver, sender, text, before_screen, evidence)
    queued_before = (status_before if status_before != "unknown" else result["status"]) == "working"
    deadline = time.monotonic() + SUBMIT_POLL_SECONDS
    while True:
        screen, staged = _read_composer(detected, name, kind)
        paste_summary = False
        observed = _host_member(detected, name)
        sample = {"at_ms": int(time.time() * 1000), "session_id": observed.get("session_id") if observed else None,
                  "turn": observed.get("turn") if observed else None,
                  "status": observed.get("status") if observed else "missing",
                  "composer": "unknown" if staged is None else
                  "empty" if host._composer_empty(staged, kind) else "staged"}
        evidence["samples"].append(sample)
        # A replacement's turn says nothing about a message sent to the old seat.
        if (kind == "codex" and receiver is not None and observed is not None
                and not host._same_terminal(receiver, observed)):
            return "uncertain", "receiver changed during submission check"
        if kind == "codex" and receiver is not None and observed is None:
            if time.monotonic() >= deadline:
                return "uncertain", "receiver observation missing during submission check"
            time.sleep(POLL_INTERVAL_SECONDS)
            continue
        # A busy OpenCode pane keeps its turn; its plugin's message ack is the proof.
        if (kind == "opencode"
                and host.chat_ack_received(str(member["address"]), text, since_ms=sent_ms)):
            return "submitted", None
        if staged is None:
            return "uncertain", "no composer identified"
        if not host._composer_empty(staged, kind):
            # OpenCode shows a `[Pasted ~N lines]` chip instead of a long pasted
            paste_summary = kind == "opencode" and host._opencode_paste_summary(staged)
            if same_turn and not paste_summary:
                wrapped = re.fullmatch(r'<hc from="[^"]+">(.*)</hc>', staged)
                body = wrapped[1] if wrapped else staged
                if "".join(body.split()) != "".join(text.split()):
                    provider = {"devin": "Devin", "opencode": "OpenCode"}[kind]
                    return "uncertain", f"staged {provider} text differs from send"
            if not paste_summary:
                if _screen_history_shows_message(screen, kind, text, before_screen):
                    return "submitted", None
                break
        if observed is None or observed["address"] != member["address"]:
            return "uncertain", "receiver changed during submission check"
        if _turn_advanced(observed, result["turn"]):
            return ("queued" if queued_before else "submitted"), None
        if host._queue_holds(screen, kind, text):
            if observe_only:
                return "uncertain", "send still queued; no new turn"
            return _flush_queued_send(detected, observed, name, kind, text, screen)
        # A message folded into a running turn never advances the turn.
        if _screen_history_shows_message(screen, kind, text, before_screen):
            return "submitted", None
        # The host saw this send start, and the worker changed from settled to
        if ((same_turn or kind == "codex") and status_before in host.SETTLED
                and not paste_summary
                and result["started"] is True
                and observed["status"] not in ("blocked", "error")
                and (observed["status"] == "working" or host._composer_working(screen, kind))):
            return "submitted", None
        if time.monotonic() >= deadline:
            if paste_summary:
                return "pending", "paste still staged; busy is not submission evidence"
            return "uncertain", "empty composer without submission evidence"
        time.sleep(POLL_INTERVAL_SECONDS)
    if observe_only:
        return "uncertain", "no passive submission evidence"
    key, word = host._submit_key(screen, kind)
    observed = _host_member(detected, name)
    if kind == "codex" and sender is not None and receiver is not None:
        while observed is None and time.monotonic() < deadline:
            time.sleep(POLL_INTERVAL_SECONDS)
            screen, staged = _read_composer(detected, name, kind)
            observed = _host_member(detected, name)
        if observed is None:
            return "uncertain", "receiver observation missing during submission check"
        if not host._codex_holds_message(screen, text, sender, bare=True):
            return "uncertain", "composer holds something other than this message"
        if not host._same_terminal(receiver, observed):
            return "uncertain", "receiver changed before the submit key"
    if member["status"] not in ("idle", "done", "working"):
        if _screen_history_shows_message(screen, kind, text, before_screen):
            return "submitted", None
        return "pending", f"paste staged; receiver {member['status']}"
    try:
        pressed = detected.press(member, key)
    except Exception:
        pressed = False
    if not pressed:
        if _screen_history_shows_message(screen, kind, text, before_screen):
            return "submitted", None
        return "pending", f"paste staged; {key} press failed"
    time.sleep(KEY_SETTLE_SECONDS)
    screen, staged = _read_composer(detected, name, kind)
    observed = _host_member(detected, name)
    if staged is None or getattr(screen, "complete", None) is not True:
        return "uncertain", f"no complete composer identified after {key}"
    if not host._composer_empty(staged, kind):
        if _screen_history_shows_message(screen, kind, text, before_screen):
            return "submitted", None
        return "pending", f"paste still staged after {key}"
    if same_turn and (queued_before or host._queue_holds(screen, kind, text)):
        return "queued", None
    return word, None


def _resume_uncertain(
    detected: host.Host,
    address: str,
    name: str,
    sent_turn: int | None,
    seconds: float,
    evidence: dict[str, object],
) -> tuple[str, str | None, str] | None:
    member = _host_member(detected, name)
    if member is None or str(member["address"]) != address:
        return None
    kind = str(member["kind"])
    if kind not in host._COMPOSER_KINDS:
        return None
    started = _wait_started(detected, name, sent_turn, seconds, bound=member)
    if started == "turn":
        evidence["resume"] = {"started": "turn", "keys": 0}
        return "delivered", None, "submitted"
    if started:
        evidence["resume"] = {"started": started, "keys": 0}
        return None
    screen, staged = _read_composer(detected, name, kind)
    if staged is None or getattr(screen, "complete", None) is not True or not host._composer_empty(staged, kind):
        evidence["resume"] = {"started": "", "keys": 0, "held": staged is not None}
        return None
    if host._composer_working(screen, kind):
        evidence["resume"] = {"started": "screen", "keys": 0}
        return None
    if _queue_visible(screen, kind):
        evidence["resume"] = {"started": "", "keys": 0, "queued": True}
        return None
    live = _host_member(detected, name, bound=member)
    if live is None or not host._same_terminal(member, live) or live["status"] not in ("idle", "done"):
        return None
    key, _ = host._submit_key(screen, kind)
    try:
        pressed = detected.press(live, key)
    except Exception:
        pressed = False
    evidence["resume"] = {"started": "", "keys": int(bool(pressed)), "key": key}
    if not pressed:
        return None
    time.sleep(KEY_SETTLE_SECONDS)
    started = _wait_started(detected, name, sent_turn, seconds, bound=member)
    evidence["resume"]["started"] = started
    if started == "changed":
        return "uncertain", "receiver changed during submission check", "uncertain"
    if started:
        return "delivered", "resubmitted once", "submitted"
    return "uncertain", "lost-unstarted", "lost-unstarted"
