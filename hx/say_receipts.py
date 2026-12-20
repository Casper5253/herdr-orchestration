from __future__ import annotations

import json
import re
import subprocess
import time
from collections.abc import Callable

from hx import host, usage

_SAME_TURN_COMPOSERS = frozenset({"opencode", "devin"})
SUBMIT_POLL_SECONDS = 10.0  # a busy receiver's turn advances at its next provider turn
KEY_SETTLE_SECONDS = 0.75
POLL_INTERVAL_SECONDS = 0.25

def _host_member(detected: host.Host, name: str) -> host.Member | None:
    try:
        return detected.info(name)
    except Exception:
        return None


def _host_status(detected: host.Host, name: str) -> str:
    member = _host_member(detected, name)
    return str(member["status"]) if member else "unknown"


def _turn_advanced(member: host.Member, sent_turn: int | None) -> bool:
    turn = member.get("turn")
    return (isinstance(sent_turn, int) and not isinstance(sent_turn, bool)
            and isinstance(turn, int) and not isinstance(turn, bool) and turn > sent_turn)


def _await_advance(detected: host.Host, name: str, sent_turn: int | None, seconds: float) -> bool:
    """Only a turn advance proves submission. A busy pane may be doing unrelated work."""
    return _poll_turn(detected, name, sent_turn, seconds, stop_on_working=False) == "turn"


def _wait_started(detected: host.Host, name: str, sent_turn: int | None, seconds: float) -> str:
    """A working pane must not take another submit key, even without a new turn."""
    return _poll_turn(detected, name, sent_turn, seconds, stop_on_working=True)


def _poll_turn(detected: host.Host, name: str, sent_turn: int | None, seconds: float,
               *, stop_on_working: bool) -> str:
    deadline = time.monotonic() + seconds
    while True:
        member = _host_member(detected, name)
        if member is None:
            return ""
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


def _read_composer(detected: host.Host, name: str, kind: str, *, require_complete: bool = False) -> tuple[str, str | None]:
    try:
        screen = detected.read(name, 60)
    except Exception:
        return "", None
    # hc marks a live screen read incomplete (no full history), but the
    if (getattr(screen, "complete", None) is False
            and (require_complete or getattr(screen, "how", None) not in ("screen", "history"))):
        return str(screen), None
    return str(screen), host._composer_text(str(screen), kind, allow_full_devin=True)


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
    if staged is None:
        return "uncertain", f"send queued; no composer identified after {key}"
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


def _codex_echo_count(screen: str, text: str, sender: host.Member) -> int:
    """Fresh exact sender-bound echoes: single-row prompts byte-identical to
    the full Herdr envelope. Foreign senders, edited spacing and wrapped
    multi-row echoes never count — they are not proof of this send."""
    envelopes = _exact_envelopes(text, sender)
    if not envelopes:
        return 0
    lines = screen.splitlines()
    status = next((i for i in reversed(range(len(lines))) if host._CODEX_STATUS_LINE.search(lines[i])), 0)
    blocks = re.split(r"\n\s*\n", "\n".join(lines[:status]))
    prompts = [block.strip() for block in blocks if block.strip().startswith("\u203a")]
    count = 0
    for block in prompts[:-1]:
        rows = block.splitlines()
        if len(rows) == 1 and rows[0].startswith("\u203a ") and rows[0][2:] in envelopes:
            count += 1
    return count


def _codex_followup_rows(screen: str) -> list[str]:
    queue = screen.rpartition("Queued follow-up inputs")[2].partition("edit last queued message")
    if not queue[1]:
        return []
    rows = re.split(r"(?m)^[ \t]*\u21b3 ?", queue[0])[1:]
    if rows:
        rows[-1] = rows[-1].rsplit("\n", 1)[0]
    return rows


def _codex_followups(screen: str) -> list[str]:
    return [_codex_input_key(row) for row in _codex_followup_rows(screen)]


def _codex_pop_followup(detected: host.Host, member: host.Member, name: str,
                        screen: str, staged: str | None, key: str, text: str,
                        sender: host.Member | None = None) -> bool:
    queue = _codex_followups(screen)
    if (not queue or queue[-1] != key or queue.count(key) != 1 or staged is None
            or not host._composer_empty(staged, "codex")):
        return False
    live = _host_member(detected, name)
    if (not _same_codex_terminal(member, live) or live["status"] != "working"
            or live.get("turn") != member.get("turn")):
        return False
    if not detected.press(live, "shift+left"):
        return False
    after, draft = _read_composer(detected, name, "codex")
    return (draft is not None and sender is not None
            and draft in _exact_envelopes(text, sender)
            and _codex_followups(after) == queue[:-1])


def exact_rollout_delivery_proof(record: dict, sender_member: host.Member) -> bool:
    """One exact, independently bound provider proof for an uncertain delivery.

    A rollout file counts only when its own first ``session_meta`` binds it
    to the recipient session recorded at send time, and it carries a user
    input event byte-identical to the full sender-bound Herdr envelope:
    either an ``event_msg`` ``user_message`` or a ``response_item`` user
    message ``input_text``. No whitespace normalization, no substring or
    foreign-sender matching, no extra transport or keys. Anything weaker —
    an absent or mismatched session binding, edited spacing, a partial echo —
    leaves the record uncertain.
    """
    text = record.get("text")
    session_id = record.get("session_id")
    if (not isinstance(text, str) or not text
            or not isinstance(session_id, str) or not session_id):
        return False
    envelopes = _exact_envelopes(text, sender_member)
    if not envelopes:
        return False
    sessions = usage.default_codex_sessions_dir()
    try:
        candidates = sorted(sessions.rglob(f"*{session_id}*.jsonl"))
    except OSError:
        return False
    for path in candidates:
        try:
            bound = False
            with path.open(encoding="utf-8") as stream:
                for line in stream:
                    try:
                        event = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(event, dict):
                        continue
                    payload = event.get("payload")
                    if not isinstance(payload, dict):
                        continue
                    etype = event.get("type")
                    if etype == "session_meta":
                        # Only the file's own first meta binds it; a meta for
                        # another session means every line here is unbound.
                        if not bound and payload.get("id") != session_id:
                            break
                        if payload.get("id") == session_id:
                            bound = True
                        continue
                    if not bound:
                        continue
                    if (etype == "event_msg" and payload.get("type") == "user_message"
                            and payload.get("message") in envelopes):
                        return True
                    if (etype == "response_item" and payload.get("type") == "message"
                            and payload.get("role") == "user"):
                        content = payload.get("content")
                        if isinstance(content, list) and any(
                                isinstance(part, dict) and part.get("type") == "input_text"
                                and part.get("text") in envelopes
                                for part in content):
                            return True
        except OSError:
            continue
    return False


def _wrapped_rows_match(rows: list[str], expected: str) -> bool:
    """A wrap can hide one separating space or split a token without hiding anything."""
    offset = 0
    for index, row in enumerate(rows):
        # Every row contains a non-space, so the two alignments are disjoint.
        if not expected.startswith(row, offset):
            if not index or not expected.startswith(" " + row, offset):
                return False
            offset += 1
        offset += len(row)
    return offset == len(expected)


def _exact_envelopes(text: str, sender: host.Member) -> tuple[str, ...]:
    address = str(sender["address"] or "")
    if not address:
        return ()
    return tuple(f'<hc from="{origin}">{text}</hc>'
                 for origin in (address, f'{address} {sender["name"]}'))


def _codex_envelope_matches(rows: list[str], text: str, sender: host.Member) -> bool:
    """Exact visible ownership: one full row, byte-identical, no wrap boundary.

    Any multi-row draft is structurally ambiguous: every wrap boundary can
    hide one recipient-controlled ASCII space without changing a single
    visible byte, so rows can never prove the raw draft. Only a single-row
    exact envelope is ownership evidence in this screen model.
    """
    if not text or "\n" in text or "\r" in text or len(rows) != 1 or not rows[0].strip():
        return False
    return rows[0] in _exact_envelopes(text, sender)


def _only_codex_followup(screen: str, text: str, sender: host.Member) -> bool:
    messages = _codex_followup_rows(screen)
    if len(messages) != 1:
        return False
    rows = messages[0].splitlines()
    # The queue prefix is "  ↳ " and continuation rows align with its body.
    if not rows or any(not row.startswith("    ") for row in rows[1:]):
        return False
    return _codex_envelope_matches([rows[0], *(row[4:] for row in rows[1:])], text, sender)


def _codex_composer_status(screen: str, working: bool) -> int | None:
    """Keep the busy queue shortcut distinct from prompts which own Enter."""
    lines = screen.splitlines()
    status = next((i for i in reversed(range(len(lines))) if host._CODEX_STATUS_LINE.search(lines[i])), None)
    if status is None:
        return None
    for line in lines[status + 1:]:
        if line.strip() and not host._CODEX_FOOTER_HINT.search(line):
            if not working or line.strip() != "tab to queue message":
                return None
    return status


def _exact_codex_draft(screen: str, text: str, sender: host.Member, *, working: bool = False) -> bool:
    """Match the full Herdr envelope, preserving spaces within each visible row."""
    if _queue_visible(screen, "codex"):
        return False
    status = _codex_composer_status(screen, working)
    if status is None:
        return False
    rows = []
    for line in reversed(screen.splitlines()[:status]):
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
    rows.reverse()
    return _codex_envelope_matches(rows, text, sender)


def _same_codex_terminal(before: host.Member, after: host.Member | None) -> bool:
    """Positive-generation binding, not mere equality of absent fields.

    Absent, null, zero or boolean created_ms/pid and empty address/session
    never prove the same terminal, so they can never authorize a submit key
    or a delivery receipt.
    """
    return bool(after and after["kind"] == "codex" and host._same_bound_member(before, after))


def _codex_receipt(
    detected: host.HcHost,
    name: str,
    before: host.Member | None,
    sender: host.Member,
    text: str,
    previous_screen: str,
    result: host.SendResult,
    claim_enter: Callable[[], None] | None,
    *,
    steer: bool = False,
    advisory: bool = False,
) -> tuple[str, str | None]:
    """Recover only our staged envelope. After the one claimed key, observe only."""
    if not before or before["status"] not in {"idle", "done", "working"}:
        return "uncertain", "unverified Codex receiver"
    same_terminal = host._same_bound_member if advisory else _same_codex_terminal
    key = _codex_input_key(text)
    previous = _codex_echo_count(previous_screen, text, sender)
    already_queued = key in _codex_followups(previous_screen)
    missing = "no same-turn submission evidence" if steer else "no exact idle draft submission evidence"
    deadline = time.monotonic() + SUBMIT_POLL_SECONDS
    claimed_status = None
    pressed = False
    popped = False
    while True:
        screen, staged = _read_composer(detected, name, "codex", require_complete=advisory)
        live = _host_member(detected, name)
        if not same_terminal(before, live):
            return "uncertain", "receiver changed during Codex submission"
        working = live["status"] == "working"
        empty = staged is not None and host._composer_empty(staged, "codex")
        new_input = _codex_echo_count(screen, text, sender) > previous
        if (empty and _turn_advanced(live, before.get("turn")) and (not steer or claimed_status)
                and (not advisory or not host._below_codex_status(screen))):
            return "submitted", None
        if not advisory and new_input and (steer or (pressed and empty)):
            return ("steered" if steer else "submitted"), None
        if (before["status"] == "working" and not steer and not already_queued and empty
                and _only_codex_followup(screen, text, sender)):
            return "queued", None
        if pressed:
            if time.monotonic() >= deadline:
                return "uncertain", "no submission evidence after Codex draft key"
            time.sleep(POLL_INTERVAL_SECONDS)
            continue

        # A busy steer can settle on the same turn before the first read.
        if (not claim_enter or not before.get("session_id") or staged is None or new_input
                or type(before.get("turn")) is not int or type(result["turn"]) is not int
                or result["turn"] != before["turn"] or live.get("turn") != before["turn"]
                or (live["status"] != before["status"] and not (steer and live["status"] in {"idle", "done"}))):
            return "uncertain", missing
        if claimed_status and (empty or live["status"] != claimed_status):
            return "uncertain", "Codex draft changed before submission"
        if empty:
            # Wait out a delayed paste only on a clear composer. A queue entry
            # must become an exact, sender-bound draft before it can earn Enter.
            if _codex_composer_status(screen, working) is None:
                return "uncertain", missing
            if _queue_visible(screen, "codex"):
                if (not steer or not working or already_queued or popped
                        or not _only_codex_followup(screen, text, sender)
                        or not _codex_pop_followup(detected, live, name, screen, staged, key, text, sender)):
                    return "uncertain", missing
                popped = True
                continue
            if time.monotonic() >= deadline:
                return "uncertain", missing
            time.sleep(POLL_INTERVAL_SECONDS)
            continue
        if not _exact_codex_draft(screen, text, sender, working=working):
            return "uncertain", missing
        if claimed_status is None:
            # Claim durably, then read the draft, identity, status and turn again.
            # An automatic submission in between needs evidence only, never a key.
            claimed_status = live["status"]
            claim_enter()
            continue
        submit = host._submit_key(screen, "codex")[0] if working and not steer else "enter"
        try:
            pressed = detected.press(live, submit)
        except (OSError, ValueError, subprocess.SubprocessError):
            pressed = False
        if not pressed:
            return "uncertain", f"Codex draft {submit} could not be confirmed"
        deadline = time.monotonic() + SUBMIT_POLL_SECONDS


def _exact_staged_composer(staged: str, text: str, sender: host.Member | None) -> bool:
    """Exact raw visible comparison: byte-identical spacing, no stripping.

    An envelope-wrapped composer must match the full sender-bound envelope
    exactly; a bare composer must match the sent text byte for byte. Any
    recipient edit — even one ASCII space — fails closed.
    """
    envelopes = _exact_envelopes(text, sender) if sender is not None else ()
    if staged in envelopes:
        return True
    if staged.startswith("<hc "):
        return False
    return staged == text


def _submission_evidence(
    detected: host.Host,
    name: str,
    result: host.SendResult,
    text: str,
    sent_ms: int,
    status_before: str,
    evidence: dict[str, object],
    before_screen: str = "",
    observe_only: bool = False,
    sender: host.Member | None = None,
) -> tuple[str, str | None]:
    member = _host_member(detected, name)
    evidence["sent_turn"] = result["turn"]
    evidence["samples"] = []
    if member is None:
        return "uncertain", "no composer identified"
    kind = str(member["kind"])
    if kind not in host._COMPOSER_KINDS:
        if not _await_advance(detected, name, result["turn"], SUBMIT_POLL_SECONDS):
            return "uncertain", "no submission evidence"
        return ("queued" if result["status"] == "working" else "submitted"), None
    same_turn = kind in _SAME_TURN_COMPOSERS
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
                provider = {"devin": "Devin", "opencode": "OpenCode"}[kind]
                if not _exact_staged_composer(staged, text, sender):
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
    if staged is None:
        return "uncertain", f"no composer identified after {key}"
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
    started = _wait_started(detected, name, sent_turn, seconds)
    if started == "turn":
        evidence["resume"] = {"started": "turn", "keys": 0}
        return "delivered", None, "submitted"
    if started:
        evidence["resume"] = {"started": started, "keys": 0}
        return None
    screen, staged = _read_composer(detected, name, kind)
    if staged is None or not host._composer_empty(staged, kind):
        evidence["resume"] = {"started": "", "keys": 0, "held": staged is not None}
        return None
    if host._composer_working(screen, kind):
        evidence["resume"] = {"started": "screen", "keys": 0}
        return None
    if _queue_visible(screen, kind):
        evidence["resume"] = {"started": "", "keys": 0, "queued": True}
        return None
    member = _host_member(detected, name)
    if (member is None or str(member["address"]) != address
            or member["status"] not in ("idle", "done")):
        return None
    key, _ = host._submit_key(screen, kind)
    try:
        pressed = detected.press(member, key)
    except Exception:
        pressed = False
    evidence["resume"] = {"started": "", "keys": int(bool(pressed)), "key": key}
    if not pressed:
        return None
    time.sleep(KEY_SETTLE_SECONDS)
    started = _wait_started(detected, name, sent_turn, seconds)
    evidence["resume"]["started"] = started
    if started:
        return "delivered", "resubmitted once", "submitted"
    return "uncertain", "lost-unstarted", "lost-unstarted"
