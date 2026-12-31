
from __future__ import annotations

import contextvars
import functools
import hashlib
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, NotRequired, Protocol, TypedDict

from hx import spawn

TEAM_AGENT = re.compile(r"([a-z0-9][a-z0-9-]*-)[a-z0-9]+")

KINDS = frozenset({"claude", "codex", "opencode", "devin", "service"})
STATUSES = frozenset({"idle", "working", "done", "blocked", "error"})
SETTLED = frozenset({"idle", "done"})
delivery_deadline = contextvars.ContextVar("delivery_deadline", default=None)
# Same seat, new turn or status since the look: nothing was typed, look again.
RECEIVER_MOVED_ON = "receiver moved on to another turn before the send"
ERROR_TYPES = frozenset({"timeout", "agent_prompt_stalled", "agent_blocked", "error"})
WAIT_DEFAULT_MS = 300000
SLASH_ENTER_SETTLE_SECONDS = 0.75
# The composer sits at a fixed position per provider: Devin's `❭` input line
_DEVIN_FOOTER_RULE = re.compile(r"[─—\-=\s]*[─—\-=][─—\-=\s]*")
_DEVIN_COMPOSER_TOP = re.compile(r"─{3,}(?: \S.* ─+)?")
_DEVIN_STATUS_LINE = re.compile(r"\S.* · \S.*")
_CODEX_STATUS_LINE = re.compile(r"context left|^\s*gpt-", re.IGNORECASE)
_CODEX_SCROLL_HINT = re.compile(r"^[ \t]*(?:↓[ \t]*Back to bottom\b|(?:enter/)?esc latest\b)", re.I | re.M)


_COMPOSER_KINDS = frozenset({"codex", "devin", "opencode"})


def _composer_text(text: str, kind: str, *, allow_full_devin: bool = False) -> str | None:
    lines = (text or "").rstrip().splitlines()
    if kind == "devin":
        border_fragment = re.compile(r"[─—\-=]+")
        rule = next((index for index in range(len(lines) - 1, -1, -1)
                     if _DEVIN_FOOTER_RULE.fullmatch(lines[index].strip())
                     and not (index > 0 and border_fragment.fullmatch(lines[index - 1].strip()))
                     and not (index + 1 < len(lines) and border_fragment.fullmatch(lines[index + 1].strip()))), None)
        rule_start = rule
        bottom_text = lines[rule].strip() if rule is not None else ""
        if rule is None:
            # A narrow pane wraps the bottom border over several physical rows.
            # Rejoin only adjacent rows made solely of border glyphs; text rows
            # remain separate evidence and never become part of the rule.
            border_row = re.compile(r"[─—\-=]+")
            for index in range(len(lines) - 1, -1, -1):
                if not border_row.fullmatch(lines[index].strip()):
                    continue
                start = index
                while start - 1 >= 0 and border_row.fullmatch(lines[start - 1].strip()):
                    start -= 1
                if start == index:
                    continue
                joined = "".join(row.strip() for row in lines[start:index + 1])
                if _DEVIN_FOOTER_RULE.fullmatch(joined):
                    rule = index
                    rule_start = start
                    bottom_text = joined
                    break
        if rule is None:
            return None
        for index in range(rule - 1, -1, -1):
            line = lines[index]
            if line.lstrip().startswith("❭"):
                rows = [line.lstrip()[1:]]
                rows.extend(row for row in lines[index + 1:rule_start] if row.strip())
                return "".join(row.strip() for row in rows)
            if line.strip() and not line.startswith((" ", "\t")):
                break
        bottom = bottom_text
        if (allow_full_devin and len(bottom) >= 3 and bottom.strip("─") == ""
                and rule + 1 < len(lines)
                and _DEVIN_STATUS_LINE.fullmatch(lines[rule + 1].strip())):
            for top in range(rule - 1, -1, -1):
                line = lines[top].strip()
                if len(line) == len(bottom) and _DEVIN_COMPOSER_TOP.fullmatch(line):
                    return "".join(row.strip() for row in lines[top + 1:rule_start]) or None
        return None
    if kind == "opencode":
        border = next((match for line in reversed(lines)
                       if (match := re.match(r"\s*╹▀+", line))), None)
        if border is not None:
            lines = [line[:border.end()] for line in lines]
        status = next((index for index in range(len(lines) - 1, -1, -1)
                       if lines[index].strip().lstrip("┃").strip().startswith("Build")),
                      None)
        if status is None:
            return None
        rows = []
        box = status - 1
        while box >= 0 and lines[box].lstrip().startswith("┃"):
            rows.append(lines[box].strip().strip("┃").strip())
            box -= 1
        if not rows:
            return None
        return "".join(reversed(rows))
    if kind == "codex":
        if _CODEX_SCROLL_HINT.search(text or ""):
            return None
        status = next((index for index in range(len(lines) - 1, -1, -1)
                       if _CODEX_STATUS_LINE.search(lines[index])), None)
        if status is None:
            return None
        for index in range(status - 1, -1, -1):
            line = lines[index]
            if line.lstrip().startswith("›"):
                rows = [line.lstrip()[1:]]
                rows.extend(row for row in lines[index + 1:status] if row.strip())
                return "".join(row.strip() for row in rows)
            if line.strip() and not line.startswith((" ", "\t")):
                break
    return None


def _codex_placeholder_only(text: str) -> bool:
    """True when the Codex composer is one unindented placeholder row.

    The row must sit alone between a blank line and the status line, so a
    multiline draft that merely ends in placeholder-looking text never counts.
    Accepted ambiguity (Opus, 20 Dec, after three review rounds): a draft whose
    own blank line is followed by the exact placeholder text renders like chat
    history above an empty composer, and counts as empty. The cost is one short
    advisory beside such a draft; holding instead made every allocate fail.
    """
    lines = text.rstrip().splitlines()
    status = next((index for index in range(len(lines) - 1, -1, -1)
                   if _CODEX_STATUS_LINE.search(lines[index])), None)
    if status is None:
        return False
    rows = [index for index in range(status) if lines[index].strip()]
    if not rows:
        return False
    row = rows[-1]
    if lines[row].rstrip() not in {"› " + p for p in _COMPOSER_PLACEHOLDERS["codex"]}:
        return False
    return row == 0 or not lines[row - 1].strip()


# A row under the status line may hold key hints and nothing else.
_CODEX_HINT = (r"(?:tab to queue message|esc to interrupt|esc latest|← for agents|\? for shortcuts"
               r"|⚠ \d+ warnings?|f2 to view)")
_CODEX_HINT_ROW = re.compile(rf"\s*{_CODEX_HINT}(?:[\s·]+{_CODEX_HINT})*\s*")


def _wraps_to(rows: list[str], envelope: str) -> bool:
    """Whether these screen rows are exactly this text, wrapped by the pane.

    Spaces inside a row must match. Only at a row break may the screen have
    dropped white space, because that is all that wrapping can do.
    """
    at = 0
    for index, row in enumerate(rows):
        row = row.rstrip()
        if index:
            while at < len(envelope) and envelope[at].isspace() and not row.startswith(envelope[at]):
                at += 1
        if not envelope.startswith(row, at):
            return False
        at += len(row)
    return at == len(envelope)


def _codex_envelopes(text: str, sender: Member) -> tuple[str, ...]:
    address, name = str(sender.get("address") or ""), str(sender.get("name") or "")
    if not address or not text.strip():
        return ()
    return tuple(f'<hc from="{who}">{text}</hc>' for who in (address, f"{address} {name}"))


def _codex_prompt_blocks(lines: list[str]) -> list[list[str]]:
    """Every `› ` block on the screen as rows without their two column gutter."""
    blocks: list[list[str]] = []
    for line in lines:
        if line.startswith("› "):
            blocks.append([line[2:]])
        elif blocks and blocks[-1] and (line.startswith("  ") or not line.strip()):
            blocks[-1].append(line[2:])
        elif blocks:
            blocks.append([])
    trimmed = []
    for block in blocks:
        while block and not block[-1].strip():
            block = block[:-1]
        if block:
            trimmed.append(block)
    return trimmed


def _codex_title_name(title: str | None) -> str:
    name = (title or "").strip()
    spinner, sep, rest = name.partition(" ")
    if sep and len(spinner) == 1 and "\u2800" <= spinner <= "\u28ff":
        name = rest.strip()
    return name.rsplit(" | ", 1)[0].strip()


def _codex_title_continues(status_line: str, rows: list[str], title: str | None) -> bool:
    name = _codex_title_name(title)
    if not name or "\u2026" in name:
        return False
    indent = status_line[:len(status_line) - len(status_line.lstrip())]
    rest = [row[len(indent):] if indent and row.startswith(indent) else row for row in rows]
    # On a narrow screen Codex can wrap the separator with the entire title.
    if indent and rows[0].startswith(indent + "· ") and _wraps_to(rest, "· " + name):
        return True
    return _wraps_to([status_line.rsplit(" · ", 1)[-1].strip(), *rest], name)


def _codex_wrapped_path_rows(status_line: str, rows: list[str]) -> int:
    """Count path fragments wrapped below a Codex status line.

    A narrow footer can put the separator at the end of the model row, then wrap
    the working-folder path over several physical rows. Only a path-shaped first
    row and whitespace-free continuation fragments qualify; arbitrary text under
    the footer remains a dialog or other evidence and never authorizes Enter.
    """
    if not rows or not re.search(r"·\s*$", status_line.strip()):
        return 0
    first = rows[0].strip()
    if not re.match(r"^(?:~[\\/]|[A-Za-z]:[\\/]|[\\/])", first):
        return 0
    count = 1
    while count < len(rows) and rows[count - 1].strip().endswith(("-", "/", "\\")):
        text = rows[count].strip()
        if not text or _CODEX_HINT_ROW.fullmatch(rows[count]) or re.search(r"\s", text):
            break
        count += 1
    return count


def _codex_holds_message(screen: str, text: str, sender: Member, *,
                         bare: bool = False, title: str | None = None) -> bool:
    """True when a complete screen's whole Codex composer is exactly our own message.

    Everything from the prompt glyph to the status line must be the envelope hc
    typed, sender included, and only key hints may follow the status line. A
    draft around our text, another seat's message, a folded paste, a dialog or a
    screen without its status line is never ours. `bare` also takes the text
    alone, which is how hc types it with `notes = false`.
    """
    if not _complete_screen(screen) or _CODEX_SCROLL_HINT.search(str(screen)):
        return False
    lines = (screen or "").rstrip().splitlines()
    status = next((i for i in range(len(lines) - 1, -1, -1) if _CODEX_STATUS_LINE.search(lines[i])), None)
    if status is None:
        return False
    tail = lines[status + 1:]
    rows = 0
    while rows < len(tail) and tail[rows].strip() and not _CODEX_HINT_ROW.fullmatch(tail[rows]):
        rows += 1
    if any(line.strip() and not _CODEX_HINT_ROW.fullmatch(line) for line in tail[rows:]):
        return False
    continuation = tail[:rows]
    path_rows = _codex_wrapped_path_rows(lines[status], continuation)
    continuation = continuation[path_rows:]
    if continuation and not _codex_title_continues(lines[status], continuation, title):
        return False
    start = next((i for i in range(status - 1, -1, -1) if lines[i].startswith("› ")), None)
    if start is None or any(line.strip() and not line.startswith("  ") for line in lines[start + 1:status]):
        return False
    held = _codex_prompt_blocks(lines[start:status])
    ours = _codex_envelopes(text, sender) + ((text,) if bare else ())
    return len(held) == 1 and any(_wraps_to(held[0], form) for form in ours)


_CODEX_PREVIEW_HEADER = re.compile(
    r"^\s*[\u2022\u25cf\u25e6]\s*Messages to be submitted after next tool call\b")
_CODEX_PREVIEW_ITEM = re.compile(r"^\s{2}\u21b3 ?(.*)$")
_ELLIPSES = ("\u2026", "...")


def _codex_queued_preview_blocks(screen: str) -> list[list[str]]:
    lines = (screen or "").splitlines()
    blocks: list[list[str]] = []
    index = 0
    while index < len(lines):
        if not _CODEX_PREVIEW_HEADER.match(lines[index]):
            index += 1
            continue
        index += 1
        current: list[str] | None = None
        while index < len(lines):
            line = lines[index]
            if not line.strip():
                break
            item = _CODEX_PREVIEW_ITEM.match(line)
            if item is not None:
                if current is not None:
                    blocks.append(current)
                current = [item.group(1) or ""]
            elif current is not None and line.startswith("    "):
                current.append(line[4:])
            elif current is not None and line.startswith("  "):
                current.append(line[2:])
            else:
                break
            index += 1
        if current is not None:
            blocks.append(current)
    return blocks


def _codex_preview_matches(rows: list[str], envelope: str) -> bool:
    if not rows or not envelope:
        return False
    if _wraps_to(rows, envelope):
        return True
    visible = [row.rstrip() for row in rows]
    truncated = False
    if visible:
        last = visible[-1]
        for marker in _ELLIPSES:
            if last == marker:
                visible = visible[:-1]
                truncated = True
                break
            if last.endswith(marker):
                visible = visible[:-1] + [last[:-len(marker)]]
                truncated = True
                break
    if not truncated or not visible:
        return False
    at = 0
    for position, row in enumerate(visible):
        if position:
            while at < len(envelope) and envelope[at].isspace() and not row.startswith(envelope[at]):
                at += 1
        if not envelope.startswith(row, at):
            return False
        at += len(row)
    return at < len(envelope)


def _codex_queued_preview_count(screen: str, text: str, sender: Member, *,
                                message_id: str | None = None) -> int:
    blocks = _codex_queued_preview_blocks(screen)
    if not blocks:
        return 0
    envelopes = _codex_envelopes(text, sender)
    id_pattern = (
        re.compile(rf"(?<![0-9a-f]){re.escape(message_id)}(?![0-9a-f])")
        if isinstance(message_id, str) and re.fullmatch(r"[0-9a-f]{32}", message_id)
        else None
    )
    count = 0
    for rows in blocks:
        if any(_codex_preview_matches(rows, envelope) for envelope in envelopes):
            count += 1
        elif id_pattern is not None:
            joined = "".join("".join(rows).split())
            if id_pattern.search(joined):
                count += 1
    return count


def _codex_queued_preview_ends_before_id(screen: str, text: str, sender: Member, *,
                                          message_id: str | None = None) -> bool:
    blocks = _codex_queued_preview_blocks(screen)
    envelopes = _codex_envelopes(text, sender)
    if not blocks or not envelopes:
        return False
    id_pattern = (
        re.compile(rf"(?<![0-9a-f]){re.escape(message_id)}(?![0-9a-f])")
        if isinstance(message_id, str) and re.fullmatch(r"[0-9a-f]{32}", message_id)
        else None
    )
    for rows in blocks:
        if not any(_codex_preview_matches(rows, envelope) for envelope in envelopes):
            continue
        if any(_wraps_to(rows, envelope) for envelope in envelopes):
            continue
        joined = "".join("".join(rows).split())
        if id_pattern is None or not id_pattern.search(joined):
            return True
    return False


def _codex_own_inputs(screen: str, text: str, sender: Member) -> int:
    """How often our exact message, from our terminal, sits in the transcript."""
    lines = (screen or "").rstrip().splitlines()
    composer = next((i for i in range(len(lines) - 1, -1, -1) if lines[i].startswith("\u203a")), 0)
    envelopes = _codex_envelopes(text, sender)
    transcript = sum(any(_wraps_to(block, envelope) for envelope in envelopes)
                     for block in _codex_prompt_blocks(lines[:composer]))
    return transcript + _codex_queued_preview_count(screen, text, sender)


def _same_terminal(before: Member, live: Member | None) -> bool:
    """Whether this is still the terminal, process and session we sent to."""
    return bool(
        live
        and all(before.get(field) == live.get(field) for field in _TERMINAL_FIELDS)
        # A new Codex gets its session id only after its first message.
        and before.get("session_id") in (None, live.get("session_id")))


def _codex_composer_empty(screen: str) -> bool:
    last = next((line.strip() for line in reversed((screen or "").splitlines())
                 if line.lstrip().startswith("›")), "")
    return last.lstrip("›").strip() in {"", *_COMPOSER_PLACEHOLDERS["codex"]} if last else False


def _below_codex_status(text: str) -> str:
    """The first non-empty line under the Codex status line, or "".

    A settled Codex screen ends at its model status line; anything rendered
    below it is a prompt or popup the composer position cannot see — an offer
    there owns Enter while the typed command still shows staged above.
    """
    lines = text.rstrip().splitlines()
    status = next((index for index in range(len(lines) - 1, -1, -1)
                   if _CODEX_STATUS_LINE.search(lines[index])), None)
    if status is None:
        return ""
    rest = lines[status + 1:]
    skip = _codex_wrapped_path_rows(lines[status], rest)
    return next((line.strip() for line in rest[skip:]
                 if line.strip() and not _CODEX_FOOTER_HINT.search(line)), "")


# Codex's own key-hint row under the status line (live idle screen, 23 Nov:
_CODEX_FOOTER_HINT = re.compile(r"\? for shortcuts|f2 to view")


# Placeholder copy an empty composer prints on its input line, observed on
_COMPOSER_PLACEHOLDERS = {
    "codex": {"Ask Codex to do anything"},
    "devin": {"Ask Devin to build features, fix bugs, or work on your code",
              "Guide Devin while it works"},
}

# OpenCode rotates the quoted example in its placeholder per session (20 Nov:
_COMPOSER_PLACEHOLDER_PATTERNS = {
    "opencode": re.compile(r'Ask anything… "[^"]+"'),
}


def _complete_screen(screen) -> bool:
    """A positive complete-screen flag; missing, false and partial reads are unknown."""
    return getattr(screen, "complete", None) is True


def _codex_empty_box(screen) -> bool:
    """Positive visual proof that a complete live Codex composer is empty."""
    if not screen or not _complete_screen(screen):
        return False
    staged = _composer_text(str(screen), "codex", allow_full_devin=True)
    return staged is not None and _composer_empty(staged, "codex")


def _composer_empty(staged: str, kind: str) -> bool:
    if staged == "" or staged in _COMPOSER_PLACEHOLDERS.get(kind, ()):
        return True
    # A narrow pane cuts the placeholder off with an ellipsis (Cloud 1, 25 Dec).
    if len(staged) > 20 and staged.endswith("…") and any(
            p.startswith(staged[:-1].rstrip()) for p in _COMPOSER_PLACEHOLDERS.get(kind, ())):
        return True
    pattern = _COMPOSER_PLACEHOLDER_PATTERNS.get(kind)
    return bool(pattern and pattern.fullmatch(staged))


# OpenCode replaces a paste over 150 characters or three lines with this chip
_OPENCODE_PASTE_SUMMARY = re.compile(r"\[Pasted ~\d+ lines\]")


def _opencode_paste_summary(staged: str) -> bool:
    return _OPENCODE_PASTE_SUMMARY.fullmatch(staged.strip()) is not None


def _composer_working(screen: str, kind: str) -> bool:
    rows = screen.splitlines()
    if kind == "opencode":
        for index in range(len(rows) - 2, -1, -1):
            if re.match(r"\s*╹▀+", rows[index]):
                return re.search(r"\besc interrupt\b", rows[index + 1]) is not None
    if kind == "devin":
        for index in range(len(rows) - 2, 1, -1):
            if (_DEVIN_FOOTER_RULE.fullmatch(rows[index + 1].strip())
                    and rows[index].lstrip().startswith("❭")
                    and _DEVIN_COMPOSER_TOP.fullmatch(rows[index - 1].strip())):
                return re.match(r"\s*[\u2800-\u28ff]*[\u2801-\u28ff][\u2800-\u28ff]*\s+\S", rows[index - 2]) is not None
    return False


_OPENCODE_MAXLISTENERS_WARNING = re.compile(
    r"MaxListenersExceededWarning\b[\s\S]{0,300}?\bdrain listeners added to \[WriteStream\]",
    re.IGNORECASE,
)
_OPENCODE_BOX = "\u2503"
_OPENCODE_BOTTOM_BORDER = re.compile(r"\s*╹▀+")


def opencode_max_listeners_warning(screen: str) -> bool:
    """Whether the pane shows the captured Node MaxListenersExceededWarning."""
    normalized = re.sub(r"\s+", " ", screen or "")
    return bool(_OPENCODE_MAXLISTENERS_WARNING.search(normalized))


def opencode_warning_hides_composer(screen: str) -> bool:
    """Whether that warning sits in the gap immediately above the OpenCode composer border."""
    if not opencode_max_listeners_warning(screen):
        return False
    lines = (screen or "").splitlines()
    border = next((index for index in range(len(lines) - 1, -1, -1)
                   if _OPENCODE_BOTTOM_BORDER.match(lines[index])), None)
    if border is None:
        return False
    gap = []
    index = border - 1
    while index >= 0 and lines[index].strip() and lines[index].strip() != _OPENCODE_BOX:
        gap.append(lines[index])
        index -= 1
    if not gap or index < 0 or lines[index].strip() != _OPENCODE_BOX:
        return False
    return opencode_max_listeners_warning(" ".join(reversed(gap)))


def pane_state(screen: str, kind: str) -> str:
    if kind not in {"opencode", "devin"}:
        return "unknown"
    if _composer_working(screen, kind):
        return "busy"
    if kind == "opencode" and not any(re.match(r"\s*╹▀+", line) for line in screen.splitlines()):
        return "unknown"
    if _composer_text(screen, kind, allow_full_devin=True) is None:
        return "unknown"
    return "idle"


# The key a staged paste still needs, by (provider kind, screen evidence), and
_SUBMIT_KEYS = {
    ("codex", "tab to queue message"): ("tab", "queued"),
}
_SUBMIT_KEY_FALLBACK = ("enter", "submitted")

CODEX_ENTER_PAUSE = 1.2
CODEX_ENTER_LOOKS = 10
CODEX_ENTER_DEADLINE = 30.0


def _submit_key(screen: str, kind: str) -> tuple[str, str]:
    """The (key, receipt) a staged paste needs for this provider and screen state.

    Busy evidence counts only in the provider's footer, its status row and
    below. An idle screen that quotes `tab to queue message` in output earns
    the Enter fallback, never Tab.
    """
    lines = (screen or "").splitlines()
    low = ""
    if kind == "codex":
        status = next((index for index in range(len(lines) - 1, -1, -1)
                       if _CODEX_STATUS_LINE.search(lines[index])), None)
        if status is not None:
            low = "\n".join(lines[status:]).lower()
    for (row_kind, evidence), outcome in _SUBMIT_KEYS.items():
        if row_kind == kind and evidence in low:
            return outcome
    return _SUBMIT_KEY_FALLBACK


# Devin holds sends in a client-side queue while the agent works: a
_DEVIN_QUEUE_BANNER = re.compile(r"[─—\s]*\d+\s+queued\b")


def _queued_text(text: str, kind: str) -> str | None:
    if kind != "devin":
        return None
    lines = (text or "").splitlines()
    banner = next((index for index in range(len(lines) - 1, -1, -1)
                   if _DEVIN_QUEUE_BANNER.match(lines[index].strip())), None)
    if banner is None:
        return None
    rows = []
    for line in lines[banner + 1:]:
        if not line.strip() or line.lstrip().startswith(("─", "❭")):
            break
        rows.append(line)
    return "\n".join(rows)


def _queue_holds(screen: str, kind: str, sent: str) -> bool:
    """Whether `sent` visibly sits in the provider's unsent queue.

    Pane wraps drop whitespace a comparison would see, so both sides compare
    without any of it; a display that truncates the send never matches and
    never earns a key press.
    """
    if kind == "opencode" and sent:
        normalized = re.sub(r"\s+", "", sent)
        return any(
            re.search(r"(?<!\w)QUEUED(?!\w)", block)
            and normalized in re.sub(r"\s+", "", block)
            for block in re.split(r"\n\s*\n", screen or "")
        )
    region = _queued_text(screen, kind)
    if region is None or not sent:
        return False
    return re.sub(r"\s+", "", sent) in re.sub(r"\s+", "", region)


def _opencode_transcript(screen: str) -> str:
    lines = (screen or "").splitlines()
    status = next((index for index in range(len(lines) - 1, -1, -1)
                   if lines[index].strip().lstrip("┃").strip().startswith("Build")),
                  None)
    if status is None:
        return ""
    top = status
    while top >= 0 and lines[top].lstrip().startswith("┃"):
        top -= 1
    return "\n".join(lines[:top + 1])


def _transcript_shows_new_message(
    screen: str, kind: str, sent: str, before: str = "",
) -> bool:
    """Whether this send added its text to the transcript above the composer.

    A busy OpenCode folds an accepted message into its running turn: the turn
    does not advance and the composer stays empty, but the text is rendered as
    a transcript row. The same text already visible before the send proves
    nothing, so only a rise in visible occurrences counts. A send that never
    landed leaves the transcript unchanged and earns no receipt.
    """
    if kind != "opencode" or not sent:
        return False
    normalized = re.sub(r"\s+", "", sent)
    if len(normalized) < 16:
        return False
    after = re.sub(r"\s+", "", _opencode_transcript(screen))
    prior = re.sub(r"\s+", "", _opencode_transcript(before))
    return after.count(normalized) > prior.count(normalized)


# The 7501 `app` word, the only evidence of which provider runs in a terminal.
HC_APP_KINDS = {
    "claude-code": "claude",
    "codex": "codex",
    "opencode": "opencode",
    "devin": "devin",
}
# A launcher can wrap a provider in PowerShell so `status.app` never names it.
_HC_CLI_NAMES = {
    "claude": "claude",
    "claude.exe": "claude",
    "codex": "codex",
    "codex.exe": "codex",
    "opencode": "opencode",
    "opencode.exe": "opencode",
    "devin": "devin",
    "devin.exe": "devin",
}


def cpu_limit_inner_argv(argv: Any) -> list[str] | None:
    """Return the real command behind the shared CPU-limit wrapper, if wrapped."""
    if not isinstance(argv, list) or any(not isinstance(part, str) for part in argv):
        return None
    for index, part in enumerate(argv):
        if part != "--":
            continue
        before = argv[:index]
        helper = any(item.lower().endswith("cpu_limit.py") for item in before) and "start" in before
        if helper:
            inner = argv[index + 1:]
            return inner if inner else None
    return list(argv)


def _argv_executable(argv: Any) -> str:
    inner = cpu_limit_inner_argv(argv)
    if not inner:
        return ""
    return inner[0]


def _foreground_kind(foreground: Any) -> str:
    """The provider whose real CLI runs as a terminal's live foreground, else unknown.

    A helper process, a launcher shim, or a shell is not the provider: only an
    exact CLI executable name counts, never a name that merely contains it.
    """
    if not isinstance(foreground, dict):
        return "unknown"
    name = foreground.get("name")
    if isinstance(name, str) and name:
        base = re.split(r"[\\/]", name)[-1].strip().lower()
        direct = _HC_CLI_NAMES.get(base)
        if direct is not None:
            return direct
    argv_name = _argv_executable(foreground.get("argv"))
    base = re.split(r"[\\/]", argv_name)[-1].strip().lower()
    return _HC_CLI_NAMES.get(base, "unknown")


HC_LABEL = re.compile(r"[a-z0-9][a-z0-9-]*\Z")
HC_ADDRESS = re.compile(r"[A-Za-z0-9_-]+\Z")


class TerminalNotFound(ValueError):
    """hc explicitly proved the queried terminal does not exist."""


class IdentityError(ValueError):
    """HC_TERMINAL_ID could not be verified as this process's own terminal.

    Raised instead of returning another terminal's labels or letting a caller
    fall back to a guessed prefix: an unverifiable identity is a failure, not
    an empty answer.
    """

    def __init__(self, message: str, *, claimed: Member | None = None,
                 terminal_pid: int | None = None) -> None:
        super().__init__(message)
        self.claimed = claimed
        self.terminal_pid = terminal_pid


class SendNotAttempted(ValueError):
    """The send never ran: no hc call went out for this message.

    Distinct from transport failures, where the text may have left: a caller
    catching this can mark the message pending, never uncertain.
    """


class HostToolMissing(FileNotFoundError):
    """A required host executable was not found in PATH or the install dirs."""


class ReadText(str):

    complete: bool | None
    why: str | None
    how: str | None

    def __new__(cls, text: str, *, complete=None, why=None, how=None) -> ReadText:
        instance = super().__new__(cls, text)
        instance.complete = complete
        instance.why = why
        instance.how = how
        return instance


class Member(TypedDict):

    name: str
    team: str
    role: str
    kind: str
    status: str
    cwd: str
    address: str
    session_id: str | None
    session_reason: str | None
    focused: bool | None
    turn: int | None
    created_ms: int | float | None
    pid: NotRequired[int | None]
    launch_model: NotRequired[str | None]
    process_mode: NotRequired[str]
    permission_mode: NotRequired[str]
    devin_resume_fingerprint: NotRequired[str | None]
    title: NotRequired[str | None]


_TERMINAL_FIELDS = ("address", "created_ms", "pid", "kind", "team", "role")


def _same_bound_member(before: Member, after: Member | None) -> bool:
    """Require positive terminal generation and PID for a bound transport."""
    if after is None:
        return False
    fields = ("name", "team", "role", "kind", "address", "created_ms", "session_id", "pid")
    return bool(
        before.get("address") and before.get("session_id")
        and all(type(row.get(field)) is int and row[field] > 0
                for row in (before, after) for field in ("created_ms", "pid"))
        and all(before.get(field) == after.get(field) for field in fields)
    )


def _same_status(before: str | None, after: str | None) -> bool:
    """`done` turns into `idle` once anyone looks at the seat, hx included."""
    return before == after or {before, after} <= SETTLED


class SendResult(TypedDict):

    started: bool | None
    status: str
    turn: int | None
    ended: bool
    reason: str | None


class Host(Protocol):
    def own(self) -> Member | None: ...

    def all_members(self) -> list[Member] | None: ...

    def team(self, prefix: str) -> dict[str, Member]: ...

    def info(self, name: str) -> Member: ...

    def send(self, name: str, text: str) -> int: ...

    def send_checked(
        self,
        name: str,
        text: str,
        *,
        wait: bool = False,
        until: tuple[str, ...] = (),
        timeout_ms: int | None = None,
    ) -> SendResult: ...

    def read(self, name: str, lines: int) -> str: ...

    def send_slash(self, member: Member | str, command: str) -> bool: ...

    def press(self, member: Member | str, *keys: str) -> bool: ...


def _seat_policy() -> dict[str, Any]:
    from hx.usage import load_policy

    try:
        return load_policy()
    except (OSError, ValueError, TypeError):
        return {}


def _split_name(name: str, *, team: str | None = None, role: str | None = None,
                known_team: str | None = None, policy: dict[str, Any] | None = None) -> tuple[str, str]:
    """Resolve seat identity using verified labels, prefix, then registered roles.

    Legacy name-only identities have single-token roles and may have hyphens
    in the team. An ambiguous registered compound-role match is invalid.
    """
    if team is not None or role is not None:
        valid_team, valid_role = _label(team), _label(role)
        if valid_team and valid_role and name == f"{valid_team}-{valid_role}":
            return valid_team, valid_role
        return "", name
    if not _label(name) or name.endswith("-"):
        return "", name
    if known_team is not None:
        prefix = known_team + "-"
        suffix = name[len(prefix):] if name.startswith(prefix) else ""
        return (known_team, suffix) if _label(known_team) and _label(suffix) else ("", name)

    policy = _seat_policy() if policy is None else policy
    roles = policy.get("seat_name_compound_roles")
    seats = policy.get("team_v1")
    registered = {role for role in (roles if isinstance(roles, list) else []) if isinstance(role, str)}
    if isinstance(seats, dict):
        registered.update(seats)
    matches = []
    for compound in registered:
        if isinstance(compound, str) and "-" in compound and name.endswith("-" + compound):
            head = name[: -len(compound) - 1]
            if _label(head) and _label(compound):
                matches.append((head, compound))
    prefix = str(policy.get("team_prefix") or "").removesuffix("-")
    if prefix:
        preferred = [match for match in matches if match[0] == prefix]
        if len(preferred) == 1:
            return preferred[0]
    if matches:
        return matches[0] if len(matches) == 1 else ("", name)
    # Name-only legacy teams may themselves contain hyphens. Their role is
    # a single token unless a registered compound role gives better evidence.
    if "-" not in name:
        return "", name
    head, role = name.rsplit("-", 1)
    return (head, role) if _label(head) and _label(role) and not head.endswith("-") else ("", name)


def member(raw: dict[str, Any], *, policy: dict[str, Any] | None = None) -> Member:
    name = str(raw.get("name") or "")
    team, role = _split_name(name, policy=_seat_policy() if policy is None else policy)
    kind = str(raw.get("agent") or "unknown")
    status = str(raw.get("agent_status") or "unknown")
    session = (raw.get("agent_session") or {}).get("value")
    session = session if isinstance(session, str) and session else None
    focused = raw.get("focused")
    return Member(
        name=name,
        team=team,
        role=role,
        kind=kind if kind in KINDS else "unknown",
        status=status if status in STATUSES else "unknown",
        cwd=str(raw.get("cwd") or ""),
        address=str(raw.get("pane_id") or ""),
        session_id=session,
        session_reason="agent_session" if session else "no agent_session reported",
        focused=focused if isinstance(focused, bool) else None,
        turn=raw.get("turn") if isinstance(raw.get("turn"), int)
            and not isinstance(raw.get("turn"), bool) else None,
        created_ms=raw.get("created_ms") if isinstance(
            raw.get("created_ms"), (int, float))
            and not isinstance(raw.get("created_ms"), bool) else None,
    )


def _unknown_send(reason: str, *, started: bool | None = None, status: str = "unknown") -> SendResult:
    return SendResult(started=started, status=status, turn=None, ended=False, reason=reason)


def _error_send(error: Any, fallback: str) -> SendResult:
    if not isinstance(error, dict):
        return _unknown_send(fallback)
    code = str(error.get("type") or error.get("code") or "")
    explicit = error.get("started")
    started = explicit if isinstance(explicit, bool) else None
    if code == "timeout":
        return _unknown_send("timeout", started=started)
    if code == "agent_prompt_stalled":
        return _unknown_send("stalled", started=False)
    if code == "agent_blocked":
        return _unknown_send("blocked", started=False, status="blocked")
    return _unknown_send(code or fallback, started=started)


def _send_result(data: Any, wait: bool, fallback: str) -> SendResult:
    if not isinstance(data, dict):
        return _unknown_send(fallback)
    if data.get("error") is not None:
        return _error_send(data["error"], fallback)
    result = data.get("result")
    if not isinstance(result, dict):
        return _unknown_send(fallback)
    if result.get("type") in ERROR_TYPES:
        return _error_send(result, fallback)
    if result.get("type") != "agent_prompted":
        return _unknown_send(fallback)
    agent = result.get("agent")
    if not isinstance(agent, dict):
        return _unknown_send("malformed response")
    status = agent.get("agent_status")
    status = status if status in STATUSES else "unknown"
    turn = agent.get("turn")
    turn = turn if isinstance(turn, int) and not isinstance(turn, bool) else None
    if status == "blocked":
        return SendResult(started=True, status=status, turn=turn, ended=False, reason="blocked")
    ended = bool(wait and status in SETTLED)
    return SendResult(started=True, status=status, turn=turn, ended=ended, reason=None)


class HerdrHost:

    def __init__(self, pane_id: str | None = None) -> None:
        self.pane_id = pane_id if pane_id is not None else os.environ.get("HERDR_PANE_ID")

    def all_members(self) -> list[Member]:
        raw = spawn.check_output(
            ["herdr", "agent", "list"],
            stderr=subprocess.DEVNULL,
            timeout=30,
        )
        data = json.loads(raw.decode("utf-8"))
        agents = data.get("result", {}).get("agents")
        if not isinstance(agents, list) or any(not isinstance(agent, dict) for agent in agents):
            raise ValueError("Herdr returned no valid agent list")
        policy = _seat_policy()
        return [member(agent, policy=policy) for agent in agents]

    def own(self) -> Member | None:
        if not self.pane_id:
            return None
        try:
            agents = self.all_members()
        except Exception:
            return None
        for agent in agents:
            if agent["address"] == self.pane_id and TEAM_AGENT.fullmatch(agent["name"]):
                if not agent["team"] or not agent["role"]:
                    raise IdentityError("Herdr seat identity is ambiguous")
                return agent
        return None

    def team(self, prefix: str) -> dict[str, Member]:
        team = prefix.removesuffix("-")
        return {
            agent["name"]: agent
            for agent in self.all_members()
            if agent["team"] == team and agent["role"] and TEAM_AGENT.fullmatch(agent["name"])
        }

    def info(self, name: str) -> Member:
        return member(self._command("get", name)["result"]["agent"])

    def send(self, name: str, text: str) -> int:
        return spawn.run(["herdr", "agent", "prompt", name, text], timeout=60).returncode

    def send_slash(self, member: Member | str, command: str) -> bool:
        name = str(member["name"]) if isinstance(member, dict) else member
        return self.send(name, command) == 0

    def press(self, member: Member | str, *keys: str) -> bool:
        return False

    def send_checked(
        self,
        name: str,
        text: str,
        *,
        wait: bool = False,
        until: tuple[str, ...] = (),
        timeout_ms: int | None = None,
    ) -> SendResult:
        args = ["prompt", name, text]
        if wait:
            args.append("--wait")
            for state in until or ("idle", "done"):
                args.extend(("--until", state))
            timeout_ms = timeout_ms or WAIT_DEFAULT_MS
            args.extend(("--timeout", str(timeout_ms)))
        process_timeout = (timeout_ms or 60000) / 1000 + 10 if wait else 60
        try:
            completed = spawn.run(
                ["herdr", "agent", *args], capture_output=True, text=True,
                encoding="utf-8", errors="replace", check=False,
                timeout=process_timeout, shell=False,
            )
        except subprocess.TimeoutExpired:
            return _unknown_send("timeout")
        except (OSError, subprocess.SubprocessError):
            return _unknown_send("host command failed")
        try:
            data = json.loads(completed.stdout)
        except (TypeError, ValueError):
            data = None
        if completed.returncode != 0:
            if isinstance(data, dict) and data.get("error") is not None:
                return _send_result(data, wait, f"herdr exited {completed.returncode}")
            return _unknown_send(f"herdr exited {completed.returncode}")
        return _send_result(data, wait, "malformed response")

    def read(self, name: str, lines: int = 200) -> ReadText:
        result = spawn.run(
            ["herdr", "agent", "read", name, "--source", "recent-unwrapped", "--lines", str(lines)],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            check=True, timeout=30, shell=False,
        )
        return ReadText(result.stdout, how="recent-unwrapped")

    def _command(self, *args: str, timeout: float = 30) -> dict[str, Any]:
        result = spawn.run(
            ["herdr", "agent", *args], capture_output=True, text=True, encoding="utf-8",
            errors="replace", check=True, timeout=timeout, shell=False,
        )
        data = json.loads(result.stdout)
        if data.get("error") or (data.get("result") or {}).get("type") in ERROR_TYPES:
            raise RuntimeError("Herdr did not complete the request: " + result.stdout)
        return data


def _hc_state_dir() -> Path:
    env = os.environ.get("HX_STATE_DIR")
    return Path(env) if env else Path.home() / ".herdr-team" / "state"


_TOOL_INSTALL_DIRS = {
    "hc": "herdr-core",
    "herdr-app": "herdr-app",
}


def _tool_candidates(name: str) -> list[Path]:
    folder = _TOOL_INSTALL_DIRS.get(name)
    if not folder:
        return []
    programs = Path(os.environ.get("LOCALAPPDATA") or "") / "Programs"
    return [programs / folder / f"{name}.exe", programs / folder / name]


@functools.lru_cache(maxsize=None)
def tool_path(name: str) -> str:
    found = shutil.which(name)
    if found:
        return found
    for candidate in _tool_candidates(name):
        if candidate.is_file():
            return str(candidate)
    searched = [str(candidate) for candidate in _tool_candidates(name)] or ["<no known install dir>"]
    raise HostToolMissing(f"no {name} executable found; searched PATH and {'; '.join(searched)}")


def _windows_process_parents(images: dict[int, str] | None = None) -> dict[int, int]:
    import ctypes
    from ctypes import wintypes

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", wintypes.LONG),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    kernel32 = ctypes.windll.kernel32
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    snapshot = kernel32.CreateToolhelp32Snapshot(0x2, 0)
    if snapshot is None or snapshot == wintypes.HANDLE(-1).value:
        return {}
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(entry)
        parents: dict[int, int] = {}
        if kernel32.Process32FirstW(snapshot, ctypes.byref(entry)):
            while True:
                parents[entry.th32ProcessID] = entry.th32ParentProcessID
                if images is not None:
                    images[entry.th32ProcessID] = entry.szExeFile
                if not kernel32.Process32NextW(snapshot, ctypes.byref(entry)):
                    break
        return parents
    finally:
        kernel32.CloseHandle(snapshot)


def _procfs_process_parents(images: dict[int, str] | None = None) -> dict[int, int]:
    parents: dict[int, int] = {}
    try:
        entries = list(Path("/proc").iterdir())
    except OSError:
        return parents
    for entry in entries:
        if not entry.name.isdigit():
            continue
        try:
            stat = (entry / "stat").read_text()
            tail = stat.rpartition(")")[2].split()
            parents[int(entry.name)] = int(tail[1])
            if images is not None:
                images[int(entry.name)] = stat.partition("(")[2].rpartition(")")[0]
        except (OSError, ValueError, IndexError):
            continue
    return parents


def _process_parents() -> dict[int, int]:
    try:
        if os.name == "nt":
            return _windows_process_parents()
        return _procfs_process_parents()
    except Exception:
        return {}


# Git for Windows is the MSYS runtime whose process table can prove the logical
_MSYS_PS_CANDIDATES = (
    Path(r"C:\Program Files\Git\usr\bin\ps.exe"),
    Path(r"C:\Program Files (x86)\Git\usr\bin\ps.exe"),
)


def _parse_msys_ps_parents(text: str) -> dict[int, int]:
    """Windows pid -> logical Windows parent pid from `ps -l` rows.

    MSYS keeps its own pid space. Its `exec` of a native executable can leave
    the native creator chain pointing at a dead shim while the logical shell
    lives on under another Windows pid; the PPID column preserves that logical
    parent and WINPID translates it back into the native table.
    """
    rows: dict[int, tuple[int, int]] = {}
    for line in text.splitlines():
        columns = line.split()
        if len(columns) < 4:
            continue
        try:
            msys_pid = int(columns[0])
            msys_ppid = int(columns[1])
            winpid = int(columns[3])
        except ValueError:
            continue
        if msys_pid > 0 and winpid > 0:
            rows[msys_pid] = (msys_ppid, winpid)
    parents: dict[int, int] = {}
    for msys_ppid, winpid in rows.values():
        if msys_ppid <= 1:
            continue
        parent = rows.get(msys_ppid)
        if parent is not None and parent[1] > 0:
            parents[winpid] = parent[1]
    return parents


def _msys_process_parents() -> dict[int, int]:
    if os.name != "nt":
        return {}
    ps = next((path for path in _MSYS_PS_CANDIDATES if path.is_file()), None)
    if ps is None:
        return {}
    try:
        completed = spawn.run(
            [str(ps), "-l"], capture_output=True, text=True, encoding="utf-8",
            errors="replace", check=False, timeout=2,
        )
    except (OSError, subprocess.SubprocessError):
        return {}
    if completed.returncode != 0:
        return {}
    return _parse_msys_ps_parents(completed.stdout)


# MSYS shells whose fork emulation detaches the Windows parent chain.
MSYS_SHELLS = frozenset({"bash.exe", "sh.exe"})


def _detached_shell_hint(terminal_id: str) -> str:
    try:
        chain = process_chain()
    except Exception:
        return ""
    if any(str(entry.get("image_name") or "").lower() in MSYS_SHELLS
           for entry in chain):
        return (f" Git Bash/MSYS detached this process from the terminal; run "
                f"hx say from PowerShell in terminal {terminal_id}.")
    return ""


def _is_descendant(pid: int, ancestor: int, parents: dict[int, int]) -> bool:
    seen: set[int] = set()
    current = pid
    while current and current not in seen:
        if current == ancestor:
            return True
        seen.add(current)
        current = parents.get(current, 0)
    return False


class _MsysParents:

    def __init__(self) -> None:
        self._map: dict[int, int] | None = None

    def get(self) -> dict[int, int]:
        if self._map is None:
            self._map = _msys_process_parents()
        return self._map


def _is_descendant_with_msys(pid: int, ancestor: int, parents: dict[int, int],
                             msys: _MsysParents | None = None) -> bool:
    """Native ancestry, with Git MSYS logical parentage only as a fallback.

    The overlay is still a live-process proof: both ends must be in the same
    native inventory, and an outside MSYS tree contributes no edge to the
    terminal. Empty or unavailable inventories therefore stay refusals. A team
    listing passes one `_MsysParents` so ps.exe runs at most once, and only if
    a native walk fails.
    """
    if _is_descendant(pid, ancestor, parents):
        return True
    if not parents:
        return False
    logical_source = msys.get() if msys is not None else _msys_process_parents()
    logical = {
        child: parent for child, parent in logical_source.items()
        if child in parents and parent in parents
    }
    if not logical:
        return False
    merged = dict(parents)
    merged.update(logical)
    return _is_descendant(pid, ancestor, merged)


class ProcessEntry(TypedDict):
    pid: int
    parent_pid: int
    image_name: str


def process_chain() -> list[ProcessEntry]:
    images: dict[int, str] = {}
    parents = (_windows_process_parents(images) if os.name == "nt"
               else _procfs_process_parents(images))
    chain: list[ProcessEntry] = []
    seen: set[int] = set()
    current = os.getpid()
    while current in parents and current not in seen:
        seen.add(current)
        chain.append(ProcessEntry(pid=current, parent_pid=parents[current],
                                  image_name=images.get(current, "")))
        current = parents[current]
    return chain


def _label(value: Any) -> str:
    text = str(value or "")
    return text if HC_LABEL.fullmatch(text) else ""


def _pid(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _hc_binding(raw: dict[str, Any], parents: dict[int, int] | None,
                msys: _MsysParents | None = None) -> tuple[str | None, str]:
    """(session_id, reason) from this terminal's binding file, per hc-binding v2.

    A v2 binding must name this terminal, this terminal generation
    (`created_ms`), this provider kind, and a provider pid that is the
    terminal's own, its foreground process, or a live descendant — the last
    covers a provider launched through a PowerShell wrapper. v1 plugin files
    still count under the old rule (plugin pid equal to the terminal pid)
    and the reason says so.
    """
    address = str(raw.get("address") or "")
    if not address:
        return None, "terminal has no address"
    try:
        data = json.loads(
            (_hc_state_dir() / "hc-bindings" / f"{address}.json").read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        return None, "no readable binding file"
    if not isinstance(data, dict):
        return None, "binding file is not an object"
    terminal_pid = _pid(raw.get("pid"))
    version = data.get("v", 1)
    if type(version) is not int or version not in (1, 2):
        return None, "unsupported binding version"
    if version == 1:
        if (data.get("terminal") == address and terminal_pid is not None
                and data.get("pid") == terminal_pid):
            session = data.get("session_id")
            if isinstance(session, str) and session:
                return session, "v1 binding accepted by the pid rule"
            return None, "v1 binding has no session id"
        return None, "binding is not v2 and fails the v1 pid rule"
    if data.get("terminal") != address:
        return None, "binding names a different terminal"
    created_ms = raw.get("created_ms")
    if not isinstance(created_ms, (int, float)) or isinstance(created_ms, bool):
        return None, "terminal reports no generation"
    if data.get("terminal_created_ms") != created_ms:
        return None, "binding is for another terminal generation"
    status = raw.get("status")
    status = status if isinstance(status, dict) else {}
    kind = HC_APP_KINDS.get(str(status.get("app") or ""))
    if kind is None:
        kind = _foreground_kind(raw.get("foreground"))
    if data.get("provider") != kind:
        return None, f"binding provider {data.get('provider')!r} is not {kind!r}"
    provider_pid = _pid(data.get("provider_pid"))
    if provider_pid is None:
        return None, "binding has no provider pid"
    if parents is None:
        parents = _process_parents()
    if provider_pid not in parents:
        return None, "provider pid is not live"
    foreground = raw.get("foreground")
    foreground_pid = _pid(foreground.get("pid")) if isinstance(foreground, dict) else None
    if provider_pid != terminal_pid and provider_pid != foreground_pid:
        if terminal_pid is None:
            return None, "terminal has no live pid to compare"
        if not _is_descendant_with_msys(provider_pid, terminal_pid, parents, msys):
            return None, "provider pid is not this terminal's process or a live descendant"
    session = data.get("session_id")
    if not isinstance(session, str) or not session:
        return None, "binding has no session id"
    return session, "v2 binding"


def hc_binding_session_claims(addresses: list[str]) -> dict[str, str]:
    """Terminal binding session claims for the given live terminal addresses.

    Unlike the positive live binding proof in hc_member, this is discovery
    evidence: a stale or no longer live claim is still ambiguity a recovery
    decision must not ignore.
    """
    root = _hc_state_dir() / "hc-bindings"
    claims: dict[str, str] = {}
    for address in sorted(set(addresses)):
        if not HC_ADDRESS.fullmatch(address):
            raise ValueError("hc returned a malformed terminal address")
        path = root / f"{address}.json"
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            continue
        except (OSError, ValueError) as exc:
            raise ValueError(f"hc binding file {path.name} is unreadable") from exc
        if not isinstance(data, dict):
            raise ValueError(f"hc binding file {path.name} is not an object")
        session = data.get("session_id")
        if isinstance(session, str) and session:
            claims[address] = session
    return claims


def chat_ack_received(address: str, text: str, *, since_ms: int) -> bool:
    """Whether this terminal's binding acks `text` received at or after `since_ms`.

    The OpenCode hc-status plugin records a `chat_ack` in its hc-bindings file
    for every user message it accepts: the sha256 of the whitespace-free body
    (any `<hc from=...>` envelope stripped) and the receive time in epoch ms.
    A missing, older, or different ack proves nothing about this send.
    """
    if not HC_ADDRESS.fullmatch(str(address)):
        return False
    try:
        data = json.loads(
            (_hc_state_dir() / "hc-bindings" / f"{address}.json").read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        return False
    ack = data.get("chat_ack") if isinstance(data, dict) else None
    if not isinstance(ack, dict):
        return False
    received = ack.get("received_ms")
    if (not isinstance(received, (int, float)) or isinstance(received, bool)
            or received < since_ms):
        return False
    digest = hashlib.sha256(re.sub(r"\s+", "", text).encode("utf-8")).hexdigest()
    return ack.get("text_sha256") == digest


def argv_option(argv: list, *options: str) -> str | None:
    result = None
    for index, word in enumerate(argv):
        if not isinstance(word, str):
            continue
        flag, equals, value = word.partition("=")
        if flag in options:
            if not equals and index + 1 < len(argv):
                value = argv[index + 1]
            if isinstance(value, str) and value and not value.startswith("-"):
                result = value
    return result


def _devin_permission_mode(argv: list[str]) -> str:
    options = argv[1:argv.index("--")] if "--" in argv else argv[1:]
    mode = argv_option(options, "--permission-mode")
    if not isinstance(mode, str) or not mode:
        return "unknown"
    normalized = mode.strip().lower()
    if normalized in {"dangerous", "bypass", "bypasspermissions"}:
        return "bypass"
    return normalized


def _devin_process(raw: dict[str, Any]) -> tuple[str, str | None, str]:
    """Read the live Devin modes and fingerprint an explicit cloud resume ID."""
    foreground = raw.get("foreground")
    if not isinstance(foreground, dict) or _foreground_kind(foreground) != "devin":
        return "unknown", None, "unknown"
    argv = cpu_limit_inner_argv(foreground.get("argv"))
    if not argv:
        return "unknown", None, "unknown"
    permission_mode = _devin_permission_mode(argv)
    options = argv[1:argv.index("--")] if "--" in argv else argv[1:]
    if "--cloud" not in options:
        return "local", None, permission_mode
    resume = argv_option(options, "-r", "--resume")
    if resume is None:
        return "cloud", None, permission_mode
    return "cloud", hashlib.sha256(resume.encode("utf-8")).hexdigest(), permission_mode


def _hc_identity(raw: dict[str, Any]) -> tuple[str, str, str]:
    labels = raw.get("labels")
    labels = labels if isinstance(labels, dict) else {}
    team, role = _label(labels.get("team")), _label(labels.get("role"))
    if team and role:
        return f"{team}-{role}", team, role
    return str(raw.get("name") or ""), "", ""


def hc_member(raw: dict[str, Any], *, parents: dict[int, int] | None = None,
              msys: _MsysParents | None = None) -> Member:
    """One `hc get` Terminal -> Member.

    Team and role labels are the canonical logical identity. A raw terminal name
    never overrides them; when labels are absent or invalid the terminal is not
    a team member. A label that is not a safe path component is rejected here,
    at the host boundary. The provider kind comes from `status.app`, then from
    the live foreground process when a launcher wrapped the provider; both
    absent leaves it unknown.
    """
    labels = raw.get("labels")
    labels = labels if isinstance(labels, dict) else {}
    name, team, role = _hc_identity(raw)
    status_raw = raw.get("status")
    status_raw = status_raw if isinstance(status_raw, dict) else {}
    app = str(status_raw.get("app") or "")
    kind = HC_APP_KINDS.get(app) or _foreground_kind(raw.get("foreground"))
    if _label(labels.get("service")):
        kind = "service"
    state = str(status_raw.get("state") or "")
    session, session_reason = _hc_binding(raw, parents, msys)
    foreground = raw.get("foreground")
    argv = cpu_limit_inner_argv(foreground.get("argv")) if isinstance(foreground, dict) else None
    model = argv_option(argv, "-m", "--model") if isinstance(argv, list) and kind in {"codex", "opencode"} else None
    if kind == "opencode" and model:
        model = model.removeprefix("opencode-go/")
    process_mode, devin_resume_fingerprint, permission_mode = _devin_process(raw)
    return Member(
        pid=_pid(raw.get("pid")),
        launch_model=model,
        process_mode=process_mode,
        permission_mode=permission_mode,
        devin_resume_fingerprint=devin_resume_fingerprint,
        name=name,
        team=team,
        role=role,
        kind=kind,
        status=state if state in STATUSES else "unknown",
        cwd=str(raw.get("cwd") or ""),
        address=str(raw.get("address") or ""),
        session_id=session,
        session_reason=session_reason,
        focused=None,
        turn=raw.get("turn") if isinstance(raw.get("turn"), int)
            and not isinstance(raw.get("turn"), bool) else None,
        created_ms=raw.get("created_ms") if isinstance(
            raw.get("created_ms"), (int, float))
            and not isinstance(raw.get("created_ms"), bool) else None,
        title=raw.get("title") if isinstance(raw.get("title"), str) else None,
    )


def _hc_error_result(kind: str, message: Any = None) -> SendResult:
    """An hc `{error: {kind}}` envelope as a SendResult. A refused send never started."""
    kind = str(kind or "")
    if kind == "blocked":
        return SendResult(started=False, status="blocked", turn=None, ended=False, reason="blocked")
    if kind:
        return SendResult(started=False, status="unknown", turn=None, ended=False, reason=kind)
    return _unknown_send(str(message or "hc send failed"), started=False)


def _hc_send_result(data: Any, until: tuple[str, ...] = ()) -> SendResult:
    """An hc SendResult as the host-neutral one, with the waited outcome kept.

    A turn in the response proves the text went in; `started` is only the
    agent-work signal. A waited turn counts as ended only when its final status
    is one the caller asked for (idle/done by default). Blocked, error, exit and
    timeout are never completion.
    """
    if not isinstance(data, dict):
        return _unknown_send("malformed response")
    error = data.get("error")
    if isinstance(error, dict):
        return _hc_error_result(str(error.get("kind") or ""), error.get("message"))
    if not {"started", "status", "turn", "wait"} & set(data):
        return _unknown_send("malformed response")
    started = data.get("started")
    started = started if isinstance(started, bool) else None
    status = data.get("status")
    status = status if status in STATUSES else "unknown"
    turn = data.get("turn")
    turn = turn if isinstance(turn, int) and not isinstance(turn, bool) else None
    waited = data.get("wait")
    if not isinstance(waited, dict):
        return SendResult(started=started, status=status, turn=turn, ended=False, reason=None)
    waited_status = waited.get("status")
    if waited_status in STATUSES:
        status = waited_status
    waited_turn = waited.get("turn")
    if isinstance(waited_turn, int) and not isinstance(waited_turn, bool):
        turn = waited_turn
    conditions = until or ("idle", "done")
    waited_reason = str(waited.get("reason") or "")
    # An exit can keep the last idle/done status. A blocked or error status is
    ended = (
        waited.get("ended") is True
        and waited_reason != "exit"
        and status not in ("blocked", "error")
        and status in conditions
    )
    reason = None
    if not ended:
        if status in ("blocked", "error"):
            reason = status
        else:
            reason = waited_reason or "timeout"
    return SendResult(started=started, status=status, turn=turn, ended=ended, reason=reason)


class HcHost:

    def __init__(self, terminal_id: str | None = None) -> None:
        self.terminal_id = (
            terminal_id if terminal_id is not None else os.environ.get("HC_TERMINAL_ID")
        )

    def _run(self, *args: str, timeout: float = 30, stdin_text: str | None = None,
             env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
        deadline = delivery_deadline.get()
        if deadline is not None:
            timeout = min(timeout, deadline - time.monotonic())
            if timeout <= 0:
                if args and args[0] == "send":
                    raise SendNotAttempted("delivery budget exhausted before send")
                raise subprocess.TimeoutExpired("hc", 0)
        options: dict[str, Any] = {"env": env} if env is not None else {}
        if stdin_text is not None:
            options["input"] = stdin_text
        return spawn.run(
            [tool_path("hc"), *args], capture_output=True, text=True, encoding="utf-8",
            errors="replace", check=False, timeout=timeout, shell=False, **options,
        )

    @staticmethod
    def _json(completed: subprocess.CompletedProcess) -> Any:
        try:
            return json.loads(completed.stdout)
        except (TypeError, ValueError):
            return None

    def _detail(self, terminal: str) -> dict[str, Any]:
        completed = self._run("get", terminal, "--json")
        data = self._json(completed)
        error = data.get("error") if isinstance(data, dict) else None
        if (completed.returncode == 3 and isinstance(error, dict)
                and error.get("kind") == "not_found"):
            raise TerminalNotFound(f"hc terminal {terminal} does not exist")
        if completed.returncode != 0 or not isinstance(data, dict) or error is not None:
            raise ValueError(f"hc could not read terminal {terminal}")
        return data

    def own(self) -> Member | None:
        """This process's own team member, validated against the live terminal.

        A stale HC_TERMINAL_ID must never adopt another terminal's labels or
        silently yield a fallback prefix. A finished terminal, details for a
        different address, or a terminal pid that is not an ancestor of this
        process is an IdentityError. Only a live terminal that is verifiably
        ours but carries no team labels still answers None: it is genuinely
        not a team member.
        """
        if not self.terminal_id:
            return None
        try:
            detail = self._detail(self.terminal_id)
        except HostToolMissing:
            raise
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            raise IdentityError(
                f"hc could not verify terminal {self.terminal_id}: {exc}") from exc
        if detail.get("state") == "finished":
            raise IdentityError(
                f"HC_TERMINAL_ID {self.terminal_id} names a finished terminal")
        if str(detail.get("address") or "") != self.terminal_id:
            raise IdentityError(
                f"HC_TERMINAL_ID {self.terminal_id} returned details for "
                f"{detail.get('address') or 'another terminal'}")
        pid = _pid(detail.get("pid"))
        parents = _process_parents()
        msys = _MsysParents()
        if pid is None or not _is_descendant_with_msys(os.getpid(), pid, parents, msys):
            raise IdentityError(
                f"terminal {self.terminal_id} pid {pid} is not this process or an ancestor."
                + _detached_shell_hint(self.terminal_id),
                claimed=hc_member(detail, parents=parents, msys=msys), terminal_pid=pid)
        found = hc_member(detail, parents=parents, msys=msys)
        if not found["team"] or not found["role"]:
            return None
        return found

    def _live_rows(self, team: str | None = None) -> list[dict[str, Any]]:
        """One local read. The CLI's ls projection drops the labels and generation."""
        params = {"labels": {"team": team}} if team else {}
        request = {"jsonrpc": "2.0", "id": 1, "method": "terminal.list", "params": params}
        completed = self._run("connect", stdin_text=json.dumps(request) + "\n")
        reply = self._json(completed)
        if (completed.returncode or not isinstance(reply, dict) or reply.get("jsonrpc") != "2.0"
                or type(reply.get("id")) is not int or reply["id"] != 1 or "error" in reply
                or not isinstance(reply.get("result"), dict)):
            raise ValueError("hc returned no valid terminal list")
        rows = reply["result"].get("terminals")
        if not isinstance(rows, list):
            raise ValueError("hc returned no valid terminal list")
        seen = set()
        for row in rows:
            address = row.get("address") if isinstance(row, dict) else None
            if (not isinstance(address, str) or not address or address in seen
                    or row.get("state") != "live" or not isinstance(row.get("labels"), dict)
                    or (team and row["labels"].get("team") != team)):
                raise ValueError("hc returned an invalid live terminal")
            seen.add(address)
        return rows

    def _terminals(self, *options: str) -> list[dict[str, Any]]:
        completed = self._run("ls", *options, "--json")
        listing = self._json(completed)
        terminals = listing.get("terminals") if isinstance(listing, dict) else None
        if completed.returncode != 0 or not isinstance(terminals, list) or listing.get("error"):
            raise ValueError("hc returned no valid terminal list")
        if any(not isinstance(row, dict) for row in terminals):
            raise ValueError("hc returned no valid terminal list")
        return terminals

    def finished_window(self, address: str, created_ms: int | float, replacement: str) -> bool:
        """hc ls includes finished windows with --all, but only get gives their generation."""
        terminals = self._terminals("--all")
        old = [row for row in terminals if row.get("address") == address]
        live = [row for row in terminals if row.get("address") == replacement]
        if (len(old) != 1 or old[0].get("state") != "finished"
                or len(live) != 1 or live[0].get("state") != "live"):
            return False
        detail = self._detail(address)
        return (detail.get("address") == address and detail.get("state") == "finished"
                and old[0].get("created_ms", created_ms) == created_ms
                and detail.get("created_ms") == created_ms)

    def all_members(self) -> list[Member]:
        return self._members_for(self._terminals())

    def _members_for(self, terminals: list[dict[str, Any]]) -> list[Member]:
        parents = _process_parents()
        msys = _MsysParents()
        members = []
        for row in terminals:
            address = row.get("address")
            if not isinstance(address, str) or not address:
                raise ValueError("hc returned a terminal without an address")
            detail = self._detail(address)
            if detail.get("address") != address:
                raise ValueError(f"hc could not read terminal {address}")
            members.append(hc_member(detail, parents=parents, msys=msys))
        return members

    def team(self, prefix: str) -> dict[str, Member]:
        team = _label(prefix[:-1] if prefix.endswith("-") else prefix)
        members: dict[str, Member] = {}
        if not team:
            return members
        if type(self) is HcHost:
            rows = self._live_rows(team)
            parents = _process_parents()
            msys = _MsysParents()
            agents = [hc_member(row, parents=parents, msys=msys) for row in rows]
        else:
            agents = self.all_members()
        for agent in agents:
            if agent["team"] != team or agent["kind"] == "service":
                continue
            name = agent["name"]
            if name in members:
                raise ValueError(
                    f"duplicate role {name} on team {team}: "
                    f"{members[name]['address']} and {agent['address']}"
                )
            members[name] = agent
        return members

    def _member_named(self, name: str) -> Member:
        """The one live member whose logical identity is `name`, resolved from labels.

        A global `hc get <name>` is never used: an unnamed lead has no hc name,
        and another team's terminal can carry the same raw name.
        """
        if type(self) is HcHost:
            matches = [row for row in self._live_rows() if _hc_identity(row)[0] == name]
        else:
            matches = [member for member in self.all_members() if member["name"] == name]
        if len(matches) > 1:
            raise ValueError(f"logical identity {name} is ambiguous")
        if matches:
            if type(self) is not HcHost:
                return matches[0]
            current = self._member_at(matches[0]["address"])
            if (current["name"], current["team"], current["role"]) == _hc_identity(matches[0]):
                return current
        raise ValueError(f"no live terminal has the logical identity {name}")

    def info(self, name: str) -> Member:
        return self._member_named(name)

    def _send_address(self, name: str) -> str:
        """The validated terminal address for a send.

        Resolution runs before any hc call, so a failure here provably means
        the text never left: SendNotAttempted, distinct from a transport error.
        """
        try:
            terminal = self._member_named(name)["address"]
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            raise SendNotAttempted(str(exc)) from exc
        if not terminal:
            raise SendNotAttempted(f"terminal {name} has no address")
        return terminal

    def send(self, name: str, text: str) -> int:
        return self._run("send", self._send_address(name), text, timeout=60).returncode

    def press(self, member: Member | str, *keys: str) -> bool:
        if isinstance(member, dict):
            address = str(member.get("address") or "")
            if not address:
                raise SendNotAttempted("the member's terminal has no address")
        else:
            address = self._send_address(member)
        return self._run("keys", address, *keys, timeout=30).returncode == 0

    def send_slash(self, member: Member | str, command: str) -> bool:
        """Type a slash command into the member's terminal as keys, then Enter.

        `hc send` wraps text in `<hc from=...>`, so a slash command sent as a
        message never reaches the provider's native command handling. Typing
        the keys does. On a Codex pane every Enter first needs a complete,
        settled screen whose composer verifiably holds the command — the
        refusal is a SendNotAttempted. Other providers keep the proven
        ordering: type, Enter, then verify. The first Enter can land in the
        provider's slash-command menu instead of submitting: the screen is
        read, one more Enter goes out only while the command still sits in
        the composer, and True means the staged text is verifiably gone.
        """
        if not command.startswith("/"):
            raise ValueError("send_slash types slash commands like /compact or /clear")
        if isinstance(member, dict):
            resolved = member
        else:
            try:
                resolved = self._member_named(member)
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                raise SendNotAttempted(str(exc)) from exc
        address = str(resolved.get("address") or "")
        if not address:
            raise SendNotAttempted("the member's terminal has no address")
        kind = str(resolved.get("kind") or "")
        if self._run("keys", address, *command, timeout=30).returncode != 0:
            return False
        if kind == "codex":
            time.sleep(SLASH_ENTER_SETTLE_SECONDS)
            refusal = self._enter_refusal(address, command)
            if refusal is not None:
                raise SendNotAttempted(refusal)
        if self._run("keys", address, "enter", timeout=30).returncode != 0:
            return False
        time.sleep(SLASH_ENTER_SETTLE_SECONDS)
        staged = self._staged_command(address, command, kind)
        if staged is not True:
            return staged is False
        if kind == "codex":
            refusal = self._enter_refusal(address, command)
            if refusal is not None:
                raise SendNotAttempted(refusal)
        if self._run("keys", address, "enter", timeout=30).returncode != 0:
            return False
        time.sleep(SLASH_ENTER_SETTLE_SECONDS)
        return self._staged_command(address, command, kind) is False

    def _enter_refusal(self, address: str, command: str) -> str | None:
        """Why Enter must not be pressed on this Codex pane, or None when safe.

        Codex draws model-switch and rate-limit offers where a typed slash
        command lands — on 22 Nov a compact Enter accepted a model-switch
        offer. Enter is proven only by a complete, readable screen of a
        settled pane whose composer holds exactly the typed command and whose
        status line ends the screen. A failed or partial read, an unsettled
        pane, other staged text, no identifiable composer, or content under
        the status line is no evidence at all, so Enter must not be pressed.
        """
        try:
            detail = self._detail(address)
            completed = self._run("read", address, "--json", "--lines", "12")
        except (OSError, ValueError, subprocess.SubprocessError):
            return "the pane could not be read; what Enter would accept is unproven"
        state = detail.get("status") if isinstance(detail, dict) else None
        observed = state.get("state") if isinstance(state, dict) else None
        if observed not in SETTLED:
            return f"the pane is {observed or 'unknown'}; a pending prompt may hold it"
        data = self._json(completed)
        if completed.returncode != 0 or not isinstance(data, dict):
            return "the pane could not be read; what Enter would accept is unproven"
        text = data.get("text")
        if not isinstance(text, str):
            return "the pane could not be read; what Enter would accept is unproven"
        if data.get("complete") is not True:
            why = data.get("why")
            return ("the pane read is incomplete"
                    + (f" ({why})" if isinstance(why, str) else "")
                    + "; a pending prompt may be off-screen")
        staged = _composer_text(text, "codex")
        if staged == command:
            below = _below_codex_status(text)
            if below:
                return (f"content below the Codex status line may be a pending "
                        f"prompt: {below[:80]!r}")
            return None
        if staged is None:
            tail = next(
                (line.strip() for line in reversed(text.splitlines()) if line.strip()), "")
            return ("no Codex composer is on screen; a pending prompt may hold the pane"
                    + (f" (bottom line: {tail[:80]!r})" if tail else ""))
        return (f"the composer region holds {staged[:80]!r}, not the typed "
                f"{command!r}; a pending prompt is in the way")

    def _staged_command(self, address: str, command: str, kind: str) -> bool | None:
        """Whether the typed slash command still sits in the provider's composer.

        The pane must report idle/done and the composer — identified by its
        fixed position for this provider kind, never by a prompt glyph's
        shape — must hold exactly the typed command. A working pane, an
        unreadable screen, or a screen with no identifiable composer is no
        evidence at all: None, never a reason to press Enter again.
        """
        try:
            detail = self._detail(address)
            completed = self._run("read", address, "--json", "--lines", "12")
            data = self._json(completed)
        except (OSError, ValueError, subprocess.SubprocessError):
            return None
        state = detail.get("status") if isinstance(detail, dict) else None
        if not isinstance(state, dict) or state.get("state") not in SETTLED:
            return None
        text = data.get("text") if isinstance(data, dict) else None
        if not isinstance(text, str):
            return None
        staged = _composer_text(text, kind)
        if staged is None:
            return None
        return staged == command

    def _member_at(self, address: str) -> Member:
        detail = self._detail(address)
        if detail.get("address") != address or detail.get("state") == "finished":
            raise ValueError(f"hc could not read terminal {address}")
        return hc_member(detail)

    def submit_staged(self, before: Member, sender: Member, text: str, before_screen: str = "") -> str | None:
        """Submit a message Codex still holds: a pause, then one Enter on its own.

        `hc send` writes the text and Enter in one go. Codex reads that Enter as
        part of the paste, so it becomes a line break (22 Dec: 10 of 10 stayed in
        the composer). One Enter at most. The result is ``submitted`` only when
        the same idle terminal's composer is visibly empty after that Enter;
        ``entered`` means the key was attempted but its outcome stayed uncertain.
        """
        address = str(before["address"])
        error_before = before.get("status") == "error"
        if error_before and not _codex_empty_box(before_screen):
            return None
        deadline = time.monotonic() + CODEX_ENTER_DEADLINE
        seen = _codex_own_inputs(before_screen, text, sender)
        queued_before = _codex_queued_preview_count(before_screen, text, sender)
        time.sleep(CODEX_ENTER_PAUSE)
        for _ in range(CODEX_ENTER_LOOKS):
            try:
                screen = self.read_address(address, 0)
                live = self._member_at(address)
                if (time.monotonic() > deadline or live["status"] == "blocked"
                        or (live["status"] == "error" and not error_before)
                        or not live.get("pid") or not live.get("created_ms")
                        or not _same_terminal(before, live)):
                    return None
                if _codex_holds_message(screen, text, sender, title=live.get("title")):
                    try:
                        completed = self._run("keys", address, "enter", timeout=15)
                    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
                        return "entered"
                    if completed.returncode != 0:
                        return "entered"
                    if before.get("status") not in {"idle", "done", "error"}:
                        return "entered"
                    while time.monotonic() <= deadline:
                        try:
                            after = self.read_address(address, 0)
                            current = self._member_at(address)
                            if not _same_terminal(before, current):
                                return "entered"
                            if (_codex_empty_box(after)
                                    and _codex_queued_preview_count(str(after), text, sender) <= queued_before):
                                return "submitted"
                        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
                            return "entered"
                        time.sleep(0.25)
                    return "entered"
                if _codex_composer_empty(screen) and _codex_own_inputs(screen, text, sender) > seen:
                    return None
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
                return None
            time.sleep(1.0)
        return None

    def send_checked(
        self,
        name: str,
        text: str,
        *,
        wait: bool = False,
        until: tuple[str, ...] = (),
        timeout_ms: int | None = None,
        if_status: str | None = None,
        expected_member: Member | None = None,
        plain: bool = False,
    ) -> SendResult:
        if expected_member is None:
            terminal = self._send_address(name)
        else:
            try:
                current = self._member_named(name)
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                raise SendNotAttempted(str(exc)) from exc
            if not _same_bound_member(expected_member, current):
                raise SendNotAttempted("receiver changed before conditional send")
            if (current.get("turn") != expected_member.get("turn")
                    or not _same_status(expected_member.get("status"), current.get("status"))):
                raise SendNotAttempted(RECEIVER_MOVED_ON)
            terminal = str(current.get("address") or "")
            if not terminal:
                raise SendNotAttempted("receiver terminal is unknown")
        args = ["send", terminal, text, "--json"]
        if if_status is not None:
            args.extend(("--if", if_status))
        process_timeout = 60.0
        if wait:
            args.append("--wait")
            args.extend(("--timeout", f"{(timeout_ms or WAIT_DEFAULT_MS) / 1000:g}"))
            process_timeout = (timeout_ms or WAIT_DEFAULT_MS) / 1000 + 15
        env = None
        if plain:
            env = {key: value for key, value in os.environ.items()
                   if key.upper() != "HC_TERMINAL_ID"}
        try:
            completed = self._run(*args, timeout=process_timeout, env=env)
        except HostToolMissing as exc:
            raise SendNotAttempted(str(exc)) from exc
        except subprocess.TimeoutExpired:
            return _unknown_send("timeout")
        except (OSError, subprocess.SubprocessError):
            return _unknown_send("host command failed")
        data = self._json(completed)
        if data is None:
            try:
                data = json.loads(completed.stderr)
            except (TypeError, ValueError):
                data = None
        if completed.returncode != 0:
            if isinstance(data, dict) and isinstance(data.get("error"), dict):
                error = data["error"]
                return _hc_error_result(str(error.get("kind") or ""), error.get("message"))
            return _unknown_send(f"hc exited {completed.returncode}")
        return _hc_send_result(data, until)

    def read(self, name: str, lines: int = 200) -> ReadText:
        terminal = self._member_named(name)["address"]
        if not terminal:
            raise ValueError(f"terminal {name} has no address")
        return self.read_address(terminal, lines)

    def read_address(self, terminal: str, lines: int) -> ReadText:
        completed = self._run("read", terminal, "--json", "--lines", str(lines))
        data = self._json(completed)
        if (completed.returncode != 0 or not isinstance(data, dict)
                or not isinstance(data.get("text"), str)):
            raise RuntimeError(f"hc could not read terminal {terminal}")
        complete = data.get("complete")
        why = data.get("why")
        how = data.get("how")
        return ReadText(
            data["text"],
            complete=complete if isinstance(complete, bool) else None,
            why=why if isinstance(why, str) else None,
            how=how if isinstance(how, str) else None,
        )


def detect() -> Host | None:
    if os.environ.get("HC_TERMINAL_ID"):
        return HcHost()
    return HerdrHost()


def all_members() -> list[Member] | None:
    """Every live agent on the detected host, or None outside one.

    The full roster includes unnamed panes and other teams: Devin's concurrency
    cap is account-wide. An unknown roster is None, and admission refuses it.
    """
    detected = detect()
    if detected is None:
        return None
    return detected.all_members()
