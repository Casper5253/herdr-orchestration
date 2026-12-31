"""Read-only, per-reader incremental view of another agent's window."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from hx import host, paths

LOOK_LINES = 0
HISTORY_LINES = 200
MAX_NEW_LINES = 40

_CLOCK = re.compile(r"\b\d{1,2}:\d{2}(?::\d{2})?\b")
_RULER = re.compile(r"^[\s─│┃╹▀═—–\-=]+$")
_TIP_OR_UPDATE = re.compile(r"\b(?:tip:|update(?:\s+\S+)?\s+available|new version|upgrade available)\b", re.I)
_CHROME = re.compile(
    r"type while the agent works|press enter on an empty input|shift\+tab to cycle permission modes|"
    r"ctrl\+o details|press alt\+m|ask anything…",
    re.I,
)
_SPINNER_LINE = re.compile(r"[\u2800-\u28ff]|(?:^|\s)[|/\-](?:\s|$)")
_ERROR = re.compile(
    r"\b(?:error|exception|traceback|failed|failure|denied|refused)\b|"
    r"\bexited with code [1-9]\d*\b|^\s*[✗✘]",
    re.I,
)
_PERMISSION = re.compile(
    r"(?:permission|allow once|allow always|deny|approve|proceed|continue)\b.*\?|"
    r"\?\s*(?:\[y/n\]|yes/no)|would you like to (?:run|execute|proceed|continue)|requires approval",
    re.I,
)
_REPORT = re.compile(r"\[team report from [^\]]+\]|\bSTATUS:\s*(?:done|blocked|discarded)\b|\bCLOUD-RESULT\b")


@dataclass
class _Scan:
    entries: list[tuple[str, str, bool]]
    waiting: list[str]

    @property
    def keys(self) -> list[str]:
        return [key for key, _, _ in self.entries]


def _canonical(line: str) -> str:
    text = re.sub(r"\s+", " ", line.strip())
    text = _CLOCK.sub("<clock>", text)
    text = re.sub(r"[⠀-⣿]", "<spinner>", text)
    return re.sub(r"(?<!\S)[|/\-](?!\S)", "<spinner>", text)


def _noise(line: str, kind: str) -> bool:
    text = line.strip()
    if not text:
        return True
    if _RULER.fullmatch(text):
        return True
    if _TIP_OR_UPDATE.search(text) or _CHROME.search(text):
        return True
    if _SPINNER_LINE.search(text) and len(text) < 160:
        return True
    plain = text.lstrip("┃").strip()
    if host._CODEX_STATUS_LINE.search(text):
        return True
    if host._DEVIN_STATUS_LINE.fullmatch(text):
        return True
    if plain.startswith("Build") and kind == "opencode":
        return True
    if text.startswith(("›", "❭")):
        typed = text[1:].strip()
        if not typed or typed in host._COMPOSER_PLACEHOLDERS.get(kind, ()):
            return True
    if len(re.findall(r"[─—━]", text)) >= 10:
        return True
    return False


def _critical_kind(line: str) -> str | None:
    if _PERMISSION.search(line):
        return "permission"
    if _ERROR.search(line):
        return "error"
    if _REPORT.search(line):
        return "report"
    return None


def _critical_spans(lines: list[str], kind: str, wanted: set[str]) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    for index, line in enumerate(lines):
        critical = _critical_kind(line)
        if critical not in wanted:
            continue
        end = index + 1
        if critical == "permission":
            while end < len(lines) and end - index < 30:
                following = lines[end]
                if (following.strip() and not following.startswith((" ", "\t"))
                        and not following.lstrip().startswith(("›", "❭"))):
                    break
                if following.strip() and _noise(following, kind) and not re.search(r"press enter to confirm|esc to cancel", following, re.I):
                    break
                end += 1
                if re.search(r"press enter to confirm|esc to cancel", following, re.I):
                    break
        else:
            while end < len(lines):
                following = lines[end]
                if not following.strip() or _noise(following, kind):
                    break
                end += 1
        spans.append((index, end))
    spans.sort()
    merged: list[tuple[int, int]] = []
    for start, end in spans:
        if merged and start < merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def _composer_rows(screen: str, kind: str, composer: str) -> tuple[list[str], set[int]]:
    """The proven composer text as visible rows, plus their screen indexes."""
    lines = (screen or "").splitlines()
    prompt = "❭" if kind == "devin" else "›" if kind == "codex" else "┃"
    best: list[str] | None = None
    best_indexes: set[int] = set()
    for index, line in enumerate(lines):
        if not line.lstrip().startswith(prompt):
            continue
        rows = [line.strip()]
        end = index + 1
        while end < len(lines) and (not lines[end].strip() or not _noise(lines[end], kind)):
            rows.append(lines[end].rstrip())
            end += 1
        joined = rows[0].strip().lstrip(prompt).strip() + "".join(row.strip() for row in rows[1:])
        if joined == composer:
            best = rows
            best_indexes = set(range(index, end))
    return best or [], best_indexes


def _composer_display(screen: str, kind: str, composer: str) -> str:
    rows, _ = _composer_rows(screen, kind, composer)
    if not rows:
        return "Input box: " + composer
    return "Input box: " + "\n".join(rows)


def _scan(screen: str, kind: str) -> _Scan:
    raw_lines = (screen or "").splitlines()
    composer = host._composer_text(screen, kind, allow_full_devin=True) if kind in host._COMPOSER_KINDS else None
    composer_indexes: set[int] = set()
    if composer is not None:
        _, composer_indexes = _composer_rows(screen, kind, composer)

    permission_spans = _critical_spans(raw_lines, kind, {"permission"})
    event_spans = _critical_spans(raw_lines, kind, {"error", "report"})
    permission_indexes = {index for start, end in permission_spans for index in range(start, end)}
    event_indexes = {index for start, end in event_spans for index in range(start, end)}

    waiting: list[str] = []
    for start, end in permission_spans:
        text = "\n".join(line.rstrip() for line in raw_lines[start:end] if line.strip())
        if text and text not in waiting:
            waiting.append(text)
    if composer and not host._composer_empty(composer, kind):
        item = _composer_display(screen, kind, composer)
        if item not in waiting:
            waiting.append(item)

    entries: list[tuple[str, str, bool]] = []
    for index, line in enumerate(raw_lines):
        if index in permission_indexes or index in composer_indexes:
            continue
        if index not in event_indexes and _noise(line, kind):
            continue
        key = _canonical(line)
        if key:
            entries.append((key, line.rstrip(), index in event_indexes))
    return _Scan(entries, waiting)


def _join_index(previous: list[str], current: list[str]) -> int | None:
    """End of the best contiguous overlap, or None when the screens do not join."""
    if not previous:
        return 0
    if not current:
        return 0
    limit = min(len(previous), len(current))
    for size in range(limit, 0, -1):
        pattern = previous[-size:]
        ends = [index + size for index in range(len(current) - size + 1)
                if current[index:index + size] == pattern]
        if ends:
            return min(ends)
    return None



def _identity(member: host.Member) -> dict[str, Any]:
    return {
        "address": member.get("address"),
        "created_ms": member.get("created_ms"),
        "session_id": member.get("session_id"),
        "pid": member.get("pid"),
        "turn": member.get("turn"),
    }


def _state_name(reader: str, seat: str) -> str:
    def clean(value: str) -> str:
        return re.sub(r"[^A-Za-z0-9_.-]+", "-", value).strip("-") or "unknown"
    digest = hashlib.sha256(f"{reader}\0{seat}".encode()).hexdigest()[:12]
    return f"{clean(reader)}--{clean(seat)}--{digest}.json"


def _read_state(path: Path, reader: str, seat: str) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(data, dict) or data.get("version") != 2:
        return None
    if data.get("reader") != reader or data.get("seat") != seat:
        return None
    if not isinstance(data.get("lines"), list) or not all(isinstance(x, str) for x in data["lines"]):
        return None
    if not isinstance(data.get("waiting_lines"), list) or not all(isinstance(x, str) for x in data["waiting_lines"]):
        return None
    return data


def _write_state(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + f".{os.getpid()}.tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def _is_reset(state: dict[str, Any] | None, member: host.Member) -> bool:
    if state is None:
        return True
    return state.get("identity") != _identity(member)


def _iso(now: dt.datetime) -> str:
    if now.tzinfo is None:
        now = now.replace(tzinfo=dt.timezone.utc)
    return now.astimezone(dt.timezone.utc).isoformat()


def _minutes(since: str | None, now: dt.datetime) -> int:
    if not since:
        return 0
    try:
        start = dt.datetime.fromisoformat(since)
    except ValueError:
        return 0
    if now.tzinfo is None:
        now = now.replace(tzinfo=dt.timezone.utc)
    return max(0, int((now.astimezone(dt.timezone.utc) - start).total_seconds() // 60))


def _needs_history(member: host.Member, screen: str, *, reader: str, state_dir: Path) -> bool:
    kind = str(member.get("kind") or "unknown")
    if kind not in {"claude", "codex", "opencode", "devin", "service"}:
        return False
    seat = str(member.get("name") or "unknown")
    state = _read_state(Path(state_dir) / _state_name(reader, seat), reader, seat)
    if _is_reset(state, member):
        return False
    current = _scan(screen, kind).keys
    return _join_index(list(state.get("lines") or []), current) is None


def render(
    member: host.Member,
    screen: str,
    *,
    reader: str,
    state_dir: Path,
    now: dt.datetime | None = None,
    lines_requested: int = LOOK_LINES,
    complete: bool | None = None,
    visible_screen: str | None = None,
    lines_may_be_missing: bool = False,
) -> str:
    """Render one incremental look and atomically replace that reader's state."""
    now = now or dt.datetime.now(dt.timezone.utc)
    seat = str(member.get("name") or "unknown")
    status = str(member.get("status") or "unknown")
    turn = member.get("turn")
    state_dir = Path(state_dir)
    state_path = state_dir / _state_name(reader, seat)
    old = _read_state(state_path, reader, seat)
    reset = _is_reset(old, member)

    kind = str(member.get("kind") or "unknown")
    unknown = kind not in {"claude", "codex", "opencode", "devin", "service"} or complete is False
    scan = _scan(screen, kind)
    visible_scan = scan if visible_screen is None else _scan(visible_screen, kind)
    waiting = [] if unknown else visible_scan.waiting

    previous_events = set(old.get("event_lines") or []) if old else set()
    if unknown:
        new_items = [(_canonical(line), line.rstrip(), False) for line in (screen or "").splitlines()]
        state_keys = [_canonical(line) for line in (screen or "").splitlines()]
        missing = False
    elif reset:
        new_items = list(visible_scan.entries)
        state_keys = scan.keys
        missing = False
    else:
        state_keys = scan.keys
        join = _join_index(list(old.get("lines") or []), state_keys)
        if join is None:
            new_items = [item for item in visible_scan.entries
                         if not (item[2] and item[0] in previous_events)]
            missing = True
        else:
            fresh = set(range(join, len(scan.entries)))
            unseen_events = {
                index for index, item in enumerate(scan.entries)
                if item[2] and item[0] not in previous_events
            }
            new_items = [scan.entries[index] for index in sorted(fresh | unseen_events)]
            missing = False
        missing = missing or lines_may_be_missing

    cut = 0
    if not unknown and len(new_items) > MAX_NEW_LINES:
        excess = len(new_items) - MAX_NEW_LINES
        kept: list[tuple[str, str, bool]] = []
        for item in new_items:
            if excess and not item[2]:
                excess -= 1
                cut += 1
                continue
            kept.append(item)
        new_items = kept

    waiting_keys = [_canonical(item) for item in waiting]
    fingerprint = state_keys + ["\x00waiting"] + waiting_keys
    old_fingerprint = []
    if old:
        old_fingerprint = list(old.get("lines") or []) + ["\x00waiting"] + list(old.get("waiting_lines") or [])
    changed = reset or not old or fingerprint != old_fingerprint or status != str(old.get("status") or "")
    now_text = _iso(now)
    if changed:
        last_change = now_text
    else:
        last_change = str(old.get("last_change_at") or now_text)
    age = _minutes(last_change, now)
    header = f"{seat} {status} turn {turn if turn is not None else '?'}, {age}m since last change"

    event_lines = set() if reset else set(previous_events)
    if not unknown:
        event_lines.update(key for key, _, is_event in new_items if is_event)
    new_state = {
        "version": 2,
        "reader": reader,
        "seat": seat,
        "identity": _identity(member),
        "status": status,
        "lines": state_keys,
        "waiting_lines": waiting_keys,
        "event_lines": sorted(event_lines),
        "content_sha256": hashlib.sha256("\n".join(fingerprint).encode()).hexdigest(),
        "last_change_at": last_change,
        "updated_at": now_text,
    }
    _write_state(state_path, new_state)

    output = [header]
    output.extend(text for _, text, _ in new_items)
    output.extend(waiting)
    if cut:
        whole = f"hc read {member.get('address')}"
        if lines_requested:
            whole += f" --lines {lines_requested}"
        output.append(f"... {cut} older new lines cut; whole screen: {whole}")
    if missing:
        output.append("screen history does not join; lines may be missing")
    return "\n".join(output)


def default_state_dir() -> Path:
    return paths.hx_dir() / "look"


def _reader_name(detected: host.Host | None) -> str:
    try:
        own = detected.own() if detected is not None else None
    except Exception:
        own = None
    if own and own.get("name"):
        return str(own["name"])
    return os.environ.get("HX_LOOK_READER") or "unknown-reader"


def command(seat: str, *, detected: host.Host | None = None, state_dir: Path | None = None) -> int:
    """Read one seat and print only what this reader has not seen."""
    detected = detected or host.detect()
    if detected is None:
        raise ValueError("hx look needs a live Herdr or hc host")
    try:
        member = detected.info(seat)
    except Exception:
        own = detected.own() if detected else None
        prefix = str(own.get("team") + "-") if own and own.get("team") else ""
        member = detected.info(prefix + seat if prefix and not seat.startswith(prefix) else seat)
    reader = _reader_name(detected)
    state = state_dir or default_state_dir()
    visible = detected.read(str(member["name"]), LOOK_LINES)
    screen = visible
    lines_requested = LOOK_LINES
    if _needs_history(member, str(visible), reader=reader, state_dir=state):
        screen = detected.read(str(member["name"]), HISTORY_LINES)
        lines_requested = HISTORY_LINES
    text = render(
        member,
        str(screen),
        reader=reader,
        state_dir=state,
        complete=getattr(screen, "complete", None),
        visible_screen=str(visible),
        lines_requested=lines_requested,
    )
    try:
        print(text)
    except UnicodeEncodeError:
        sys.stdout.buffer.write((text + "\n").encode("utf-8"))
    return 0
