from __future__ import annotations

import argparse
import json
import queue
import re
import shlex
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from hx import paths

OUTPUT_LIMIT = 2048
HEARTBEAT_SECONDS = 30.0
MAX_OUTPUT_BYTES = 200 * 1024 * 1024
RETENTION_SECONDS = 7 * 24 * 60 * 60
LINE_CLIP_BYTES = 420
LINE_PIECE_BYTES = 64 * 1024
MASK_OVERLAP_BYTES = 16 * 1024

DIAGNOSTIC = re.compile(r"\b(\w*error|fatal|\w*exception|traceback|failed|failure)\b", re.IGNORECASE)
# The line that says what went wrong, against a line that only mentions an error (a listing, source code).
VERDICT = re.compile(
    r"^(?:E\s+)?(?:[A-Za-z_][\w.]*(?:Error|Exception|Exit|Interrupt)(?::|\s*$)|(?:Uncaught\s+)?\w*Error:"
    r"|fatal:|FAILED\s|ERROR\s|error(?:\[\w+\])?:|not ok\s+\d|npm (?:ERR!|error))"
)
SUMMARY_PATTERNS = [
    re.compile(r"^RESULT:\s*", re.IGNORECASE),
    re.compile(r"^=+.*\b(passed|failed|error|errors|skipped)\b.*=+\s*$", re.IGNORECASE),
    re.compile(r"\b\d+\s+(passed|failed|error|errors|skipped)\b", re.IGNORECASE),
    re.compile(r"^(FAILED|ERROR)\s+", re.IGNORECASE),
    re.compile(r"^(Test Suites|Tests):\s*", re.IGNORECASE),
    re.compile(r"^npm error\s+", re.IGNORECASE),
]

# Python's "KeyError: 'name'" is a verdict, not a key with its secret; every other pattern still applies to it.
_SECRET_ASSIGNMENT = re.compile(
    rb"(?i)\b(?!KeyError:)([A-Z0-9_.-]*(?:KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL|AUTH)[A-Z0-9_.-]*"
    rb"\s*[:=]\s*)([\"']?)([^\s\"']{4,})"
)
_BEARER = re.compile(rb"(?i)(\bBearer\s+)([A-Za-z0-9._~+/-]{8,})")
_NAMED_TOKEN = re.compile(
    rb"\b((?:gh[pousr]_|github_pat_|sk-|xox[baprs]-|AKIA)[A-Za-z0-9_/-]{8,})\b"
)
_JWT = re.compile(rb"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b")
_TOOL_LOG = re.compile(r"^quiet-\d{8}T\d{6}Z-[0-9a-f]{32}\.log$")


def mask_bytes(data: bytes) -> bytes:
    """Mask common token shapes without otherwise changing command bytes."""
    def assignment(match: re.Match[bytes]) -> bytes:
        return match.group(1) + match.group(2) + b"<masked>"

    def prefixed(match: re.Match[bytes]) -> bytes:
        return match.group(1) + b"<masked>"

    data = _BEARER.sub(prefixed, data)
    data = _SECRET_ASSIGNMENT.sub(assignment, data)
    data = _NAMED_TOKEN.sub(b"<masked>", data)
    data = _JWT.sub(b"<masked>", data)
    return data


def _secret_spans(data: bytes) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    for pattern in (_BEARER, _SECRET_ASSIGNMENT, _NAMED_TOKEN, _JWT):
        spans.extend((match.start(), match.end()) for match in pattern.finditer(data))
    return spans


def _safe_piece_cut(data: bytes, desired: int) -> int:
    """Move a hard long-line cut before a secret that overlaps it.

    The scan window overlaps both sides of the proposed piece boundary. A marker
    shorter than the overlap is therefore seen whole before either side is
    written, and its sensitive bytes are never split into the stored output.
    """
    start = max(0, desired - MASK_OVERLAP_BYTES)
    end = min(len(data), desired + MASK_OVERLAP_BYTES)
    overlapping = [span for span in _secret_spans(data[start:end])
                   if start + span[0] < desired < start + span[1]]
    if overlapping:
        return start + min(span[0] for span in overlapping)
    return desired


class MaskingWriter:
    """Mask complete lines before writing; use overlapping pieces for very long lines."""

    def __init__(self, path: Path):
        self._stream = path.open("xb")
        self._pending = b""
        self.bytes_written = 0
        self.tail = b""

    def write(self, chunk: bytes) -> None:
        if not chunk:
            return
        self._pending += chunk
        while True:
            newline = self._pending.find(b"\n")
            if newline < 0:
                break
            line, self._pending = self._pending[:newline + 1], self._pending[newline + 1:]
            self._write_ready(line)
        while len(self._pending) > LINE_PIECE_BYTES + MASK_OVERLAP_BYTES:
            desired = len(self._pending) - MASK_OVERLAP_BYTES
            cut = _safe_piece_cut(self._pending, desired)
            if cut <= 0:
                break
            piece, self._pending = self._pending[:cut], self._pending[cut:]
            self._write_ready(piece)

    def _write_ready(self, data: bytes) -> None:
        masked = mask_bytes(data)
        self._stream.write(masked)
        self.bytes_written += len(masked)
        self.tail = (self.tail + masked[-OUTPUT_LIMIT:])[-OUTPUT_LIMIT:]

    def close(self) -> None:
        if self._pending:
            self._write_ready(self._pending)
            self._pending = b""
        self._stream.close()


@dataclass(frozen=True)
class Capture:
    command: list[str]
    returncode: int
    seconds: float
    raw_bytes: int
    stored_bytes: int
    path: Path
    retained_tail: bytes | None = None


def _ascii_text(value: object) -> str:
    return str(value).encode("ascii", errors="backslashreplace").decode("ascii")


def _write_text_display(text: str) -> bool:
    """Write display bytes as UTF-8 independently of the console encoding."""
    if not text:
        return True
    try:
        buffer = sys.stdout.buffer
    except AttributeError:
        buffer = None
    if buffer is not None:
        try:
            data = text.encode("utf-8", errors="replace")
            buffer.write(data)
            buffer.flush()
            return True
        except (OSError, UnicodeError, ValueError):
            pass
    try:
        encoding = getattr(sys.stdout, "encoding", None) or "utf-8"
        safe = text.encode(encoding, errors="replace").decode(encoding, errors="replace")
        sys.stdout.write(safe)
        sys.stdout.flush()
        return True
    except (OSError, UnicodeError, ValueError):
        return False


def write_display(text: str, *, path: Path | None = None, exit_code: int | None = None) -> None:
    """Best-effort display; a display fault never changes the child exit status."""
    if _write_text_display(text):
        return
    lines = ["hx quiet: display failed"]
    if path is not None:
        lines.append(f"full output: {_ascii_text(path)}")
    if exit_code is not None:
        lines.append(f"exit: {exit_code}")
    fallback = '\n'.join(lines) + '\n'
    try:
        sys.stdout.buffer.write(fallback.encode("ascii"))
        sys.stdout.buffer.flush()
    except (AttributeError, OSError, UnicodeError, ValueError):
        try:
            sys.stdout.write(fallback)
            sys.stdout.flush()
        except (OSError, UnicodeError, ValueError):
            pass


def output_dir() -> Path:
    return paths.hx_dir() / "output"


def _new_output_path(directory: Path) -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    for _ in range(100):
        path = directory / f"quiet-{stamp}-{uuid.uuid4().hex}.log"
        if not path.exists():
            return path
    raise RuntimeError("could not allocate a unique quiet output file")


def _meta_path(log: Path) -> Path:
    return log.with_name(log.name + ".meta")


def _register_output(path: Path) -> None:
    meta = {
        "tool": "hx-quiet",
        "version": 1,
        "log": path.name,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    _meta_path(path).write_text(json.dumps(meta, sort_keys=True) + "\n", encoding="utf-8")


def _owned_output_files(directory: Path) -> list[tuple[Path, Path]]:
    owned: list[tuple[Path, Path]] = []
    if not directory.exists():
        return owned
    for meta in sorted(directory.glob("quiet-*.log.meta")):
        try:
            data = json.loads(meta.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        name = data.get("log")
        if data.get("tool") != "hx-quiet" or not isinstance(name, str) or not _TOOL_LOG.match(name):
            continue
        log = directory / name
        if meta.name != name + ".meta" or not log.is_file() or log.is_symlink():
            continue
        owned.append((log, meta))
    return owned


def _remove_owned(log: Path, meta: Path) -> None:
    try:
        log.unlink()
    except FileNotFoundError:
        pass
    try:
        meta.unlink()
    except FileNotFoundError:
        pass


def cleanup_output(directory: Path, *, now: float | None = None) -> None:
    """Apply retention only to output files proven to be hx-quiet owned."""
    instant = time.time() if now is None else now
    owned = _owned_output_files(directory)
    for log, meta in list(owned):
        try:
            age = instant - log.stat().st_mtime
        except OSError:
            continue
        if age > RETENTION_SECONDS:
            _remove_owned(log, meta)
    owned = _owned_output_files(directory)
    entries: list[tuple[float, int, Path, Path]] = []
    for log, meta in owned:
        try:
            stat = log.stat()
        except OSError:
            continue
        entries.append((stat.st_mtime, stat.st_size, log, meta))
    entries.sort()
    total = sum(size for _mtime, size, _log, _meta in entries)
    while entries and total > MAX_OUTPUT_BYTES:
        _mtime, size, log, meta = entries.pop(0)
        _remove_owned(log, meta)
        total -= size


def utf8_clip(text: str, limit: int = OUTPUT_LIMIT) -> str:
    data = text.encode("utf-8")
    if len(data) <= limit:
        return text
    suffix = "\n…[truncated]"
    suffix_bytes = suffix.encode("utf-8")
    budget = max(0, limit - len(suffix_bytes))
    return data[:budget].decode("utf-8", errors="ignore") + suffix


def _clip_line(text: str, *, focus: int | None = None, limit: int = LINE_CLIP_BYTES) -> str:
    data = text.encode("utf-8")
    if len(data) <= limit:
        return text
    marker = "…"
    marker_len = len(marker.encode())
    budget = max(1, limit - marker_len * 2)
    if focus is not None:
        focus_byte = len(text[:focus].encode("utf-8"))
        half = budget // 2
        start = max(0, focus_byte - half)
        end = min(len(data), start + budget)
        start = max(0, end - budget)
        prefix = marker if start else ""
        suffix = marker if end < len(data) else ""
        return prefix + data[start:end].decode("utf-8", errors="ignore") + suffix
    front = budget // 2
    back = budget - front
    return (
        data[:front].decode("utf-8", errors="ignore")
        + marker
        + data[-back:].decode("utf-8", errors="ignore")
    )


def _scan(lines: list[str]) -> tuple[list[tuple[int, int]], list[int]]:
    errors: list[tuple[int, int]] = []
    summaries: list[int] = []
    for index, line in enumerate(lines):
        match = DIAGNOSTIC.search(line)
        if match:
            errors.append((index, match.start()))
        if any(pattern.search(line) for pattern in SUMMARY_PATTERNS):
            summaries.append(index)
    return errors, summaries


def _materialize(
    lines: list[str], indexes: set[int], budget: int, focus: dict[int, int]
) -> str | None:
    if budget < 0 or not indexes:
        return "" if budget >= 0 else None
    parts: list[str] = []
    previous: int | None = None
    for index in sorted(indexes):
        if previous is not None and index != previous + 1:
            parts.append("…")
        parts.append(_clip_line(lines[index], focus=focus.get(index)))
        previous = index
    text = "\n".join(parts)
    if len(text.encode("utf-8")) > budget:
        return None
    return text


def _window_indexes(indexes: list[int], radius: int, count: int) -> set[int]:
    selected: set[int] = set()
    for index in indexes:
        for line in range(max(0, index - radius), min(count - 1, index + radius) + 1):
            selected.add(line)
    return selected


def _head_tail_indexes(count: int, lines_each_side: int) -> set[int]:
    if count == 0:
        return set()
    number = max(1, lines_each_side)
    return set(range(min(number, count))) | set(range(max(0, count - number), count))


def _select_body(data: bytes, budget: int, context_lines: int) -> tuple[str, int]:
    text = data.decode("utf-8", errors="replace")
    lines = text.splitlines()
    if not lines:
        return "output: empty", 0
    complete = "\n".join(lines)
    if len(complete.encode("utf-8")) <= budget:
        return complete, 0

    errors, summaries = _scan(lines)
    focus = {index: position for index, position in errors}
    radius = max(2, context_lines)

    if errors:
        chosen: list[int] = []
        omitted = 0
        chosen_indexes: set[int] = set()
        for error_index, _position in sorted(errors, key=lambda item: not VERDICT.search(lines[item[0]])):
            trial_indexes = _window_indexes(chosen + [error_index], radius, len(lines))
            trial = _materialize(lines, trial_indexes, budget, focus)
            if trial is not None:
                chosen.append(error_index)
                chosen_indexes = trial_indexes
            else:
                omitted += 1
        if not chosen:
            first = errors[0][0]
            line = _clip_line(lines[first], focus=focus[first], limit=max(80, min(LINE_CLIP_BYTES, budget)))
            return line, max(0, len(errors) - 1)

        extras = set(summaries) | _head_tail_indexes(len(lines), max(1, radius))
        with_extras = _materialize(lines, chosen_indexes | extras, budget, focus)
        if with_extras is not None:
            return with_extras, omitted
        body = _materialize(lines, chosen_indexes, budget, focus)
        if body is not None:
            return body, omitted
        chosen_only = _materialize(lines, set(chosen), budget, focus)
        if chosen_only is not None:
            return chosen_only, omitted
        first = chosen[0]
        return _clip_line(lines[first], focus=focus[first], limit=max(80, min(LINE_CLIP_BYTES, budget))), len(errors) - 1

    head_tail = _head_tail_indexes(len(lines), max(1, radius))
    for indexes in (set(summaries) | head_tail, set(summaries), head_tail):
        body = _materialize(lines, indexes, budget, focus)
        if body is not None and body:
            return body, 0
    return _clip_line(lines[-1], limit=max(80, min(LINE_CLIP_BYTES, budget))), 0


def _display_command(command: list[str]) -> str:
    joined = shlex.join(command)
    masked = mask_bytes(joined.encode("utf-8")).decode("utf-8", errors="replace")
    return _clip_line(masked, limit=240)


def render_capture(capture: Capture, *, full: bool = False, context_lines: int = 2) -> str:
    command = _display_command(capture.command)
    base_header = (
        f"command: {command}\n"
        f"exit: {capture.returncode}\n"
        f"seconds: {capture.seconds:.3f}\n"
        f"bytes: {capture.raw_bytes}\n"
    )
    if capture.retained_tail is not None:
        header = base_header + "Full log removed by retention. Last masked bytes:\n"
        budget = max(0, OUTPUT_LIMIT - len(header.encode("utf-8")) - 1)
        tail = capture.retained_tail.decode("utf-8", errors="replace").encode("utf-8")
        excerpt = tail[max(0, len(tail) - budget):].decode("utf-8", errors="ignore")
        return utf8_clip(header + excerpt)
    try:
        data = capture.path.read_bytes()
    except OSError as exc:
        return utf8_clip(base_header + f"file: {capture.path}\n\noutput unreadable: {exc}")
    line_count = 0 if not data else len(data.splitlines())
    header = base_header + f"lines: {line_count}\nfile: {capture.path}\n"
    text = data.decode("utf-8", errors="replace")

    def exact_with_exit(body: str) -> str:
        if capture.returncode == 0:
            return body
        separator = "" if not body or body.endswith("\n") else "\n"
        return body + separator + f"exit: {capture.returncode}\n"

    # Broken bytes grow when decoded, so the decoded text has to fit as well.
    if full or (capture.raw_bytes <= OUTPUT_LIMIT and len(text.encode("utf-8")) <= OUTPUT_LIMIT):
        return exact_with_exit(text)

    lines = text.splitlines()
    errors, _summaries = _scan(lines)
    no_actionable = capture.returncode != 0 and bool(lines) and not errors

    def notes_for(omitted_count: int) -> str:
        notes: list[str] = []
        if no_actionable:
            notes.append("no actionable diagnostic found")
        if omitted_count:
            notes.append(f"…[{omitted_count} error lines omitted; full output: {capture.path}]")
        return "\n".join(notes) + ("\n" if notes else "")

    omitted = 0
    note = ""
    body = ""
    for _attempt in range(3):
        note_text = notes_for(omitted)
        budget = OUTPUT_LIMIT - len((header + "\n" + note_text).encode("utf-8"))
        body, omitted = _select_body(data, max(0, budget), context_lines)
        new_note = notes_for(omitted)
        rendered = header + "\n" + new_note + body
        if len(rendered.encode("utf-8")) <= OUTPUT_LIMIT or new_note == note:
            return utf8_clip(rendered)
        note = new_note
    return utf8_clip(header + "\n" + note + body)


def run_command(
    command: list[str],
    *,
    cwd: str | Path | None = None,
    heartbeat_seconds: float | None = None,
    printer=print,
) -> Capture | None:
    if heartbeat_seconds is None:
        heartbeat_seconds = HEARTBEAT_SECONDS
    directory = output_dir()
    directory.mkdir(parents=True, exist_ok=True)
    path = _new_output_path(directory)
    chunks: queue.Queue[bytes | BaseException | None] = queue.Queue(maxsize=16)
    raw_size = 0

    try:
        writer = MaskingWriter(path)
    except OSError as exc:
        print(f"hx quiet: could not create output file {path}: {exc}", file=sys.stderr)
        return None

    try:
        process = subprocess.Popen(
            command,
            cwd=None if cwd is None else str(cwd),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            shell=False,
            bufsize=0,
        )
    except OSError as exc:
        writer.close()
        try:
            path.unlink()
        except OSError:
            pass
        print(f"hx quiet: failed to start {shlex.join(command)}: {exc}", file=sys.stderr)
        return None

    def read_output() -> None:
        try:
            assert process.stdout is not None
            while True:
                chunk = process.stdout.read(65536)
                if not chunk:
                    break
                chunks.put(chunk)
        except BaseException as exc:  # reader failure must not lose the process result
            chunks.put(exc)
        finally:
            chunks.put(None)

    reader = threading.Thread(target=read_output, daemon=True)
    reader.start()
    started = time.monotonic()
    last_heartbeat = started
    reader_failed: BaseException | None = None

    while True:
        try:
            item = chunks.get(timeout=0.05)
        except queue.Empty:
            item = b""
        if isinstance(item, BaseException):
            reader_failed = item
        elif isinstance(item, bytes) and item:
            raw_size += len(item)
            writer.write(item)
        elif item is None:
            break

        if process.poll() is None and heartbeat_seconds > 0:
            now = time.monotonic()
            if now - last_heartbeat >= heartbeat_seconds:
                printer(
                    f"hx quiet: still running after {int(now - started)}s; "
                    f"captured {raw_size} bytes"
                )
                last_heartbeat = now

        if process.poll() is not None and chunks.empty():
            # The reader owns the terminating None and may be just behind the process.
            reader.join(timeout=0.2)
            if not reader.is_alive() and chunks.empty():
                break

    reader.join()
    while not chunks.empty():
        item = chunks.get_nowait()
        if isinstance(item, BaseException):
            reader_failed = item
        elif isinstance(item, bytes) and item:
            raw_size += len(item)
            writer.write(item)
    returncode = process.wait()
    seconds = time.monotonic() - started
    writer.close()

    if reader_failed is not None:
        print(f"hx quiet: output capture failed: {reader_failed}", file=sys.stderr)
    _register_output(path)
    cleanup_output(directory)
    tail = None if path.is_file() else writer.tail
    return Capture(command, returncode, seconds, raw_size, writer.bytes_written, path, tail)


def _grep_indexes(lines: list[str], pattern: str) -> list[int]:
    try:
        compiled = re.compile(pattern)
    except re.error:
        compiled = re.compile(re.escape(pattern))
    return [index for index, line in enumerate(lines) if compiled.search(line)]


def show_file(path: Path, *, full: bool = False, grep: str | None = None, around: int = 2) -> int:
    if not path.is_file():
        print(f"hx quiet --show: no such file: {path}", file=sys.stderr)
        return 2
    try:
        data = mask_bytes(path.read_bytes())
    except OSError as exc:
        print(f"hx quiet --show: could not read {path}: {exc}", file=sys.stderr)
        return 2
    header = f"file: {path}\nbytes: {len(data)}\n"
    text = data.decode("utf-8", errors="replace")
    if full:
        ending = "" if text.endswith("\n") else "\n"
        write_display(header + "\n" + text + ending, path=path, exit_code=0)
        return 0
    lines = text.splitlines()
    if grep is not None:
        matches = _grep_indexes(lines, grep)
        if not matches:
            body = "(no matches)"
        else:
            radius = max(0, around)
            body = None
            while radius >= 0 and body is None:
                body = _materialize(lines, _window_indexes(matches, radius, len(lines)), OUTPUT_LIMIT - len(header) - 8, {})
                radius -= 1
            if body is None:
                body = "\n".join(_clip_line(lines[index], limit=160) for index in matches[:4])
    else:
        body, _omitted = _select_body(data, OUTPUT_LIMIT - len(header.encode()) - 8, max(0, around))
    write_display(utf8_clip(header + "\n" + body) + "\n", path=path, exit_code=0)
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="hx quiet",
        description="Run one command while keeping its complete output in a bounded local file.",
    )
    parser.add_argument("--full", action="store_true", help="print the complete masked output")
    parser.add_argument("--lines", type=int, default=2, help="context lines around errors and first/last output")
    parser.add_argument("--show", type=Path, help="read a saved output file instead of running a command")
    parser.add_argument("--grep", help="select lines matching this expression with --show")
    parser.add_argument("--around", type=int, default=2, help="context lines for --show selections")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    return parser


def main(argv: list[str] | None = None, *, cwd: str | Path | None = None) -> int:
    args = _parser().parse_args(list(sys.argv[1:] if argv is None else argv))
    command = list(args.command)
    if command and command[0] == "--":
        command = command[1:]
    if args.lines < 0 or args.around < 0:
        print("hx quiet: --lines and --around must be non-negative", file=sys.stderr)
        return 2
    if args.show is not None:
        if command:
            print("hx quiet: --show cannot be combined with a command", file=sys.stderr)
            return 2
        return show_file(args.show, full=args.full, grep=args.grep, around=args.around)
    if not command:
        print("hx quiet: use -- before the command to run", file=sys.stderr)
        return 2
    capture = run_command(command, cwd=cwd)
    if capture is None:
        return 127
    rendered = render_capture(capture, full=args.full, context_lines=args.lines)
    if not args.full and capture.raw_bytes > OUTPUT_LIMIT and rendered and not rendered.endswith("\n"):
        rendered += "\n"
    write_display(rendered, path=capture.path if capture.retained_tail is None else None,
                  exit_code=capture.returncode)
    return capture.returncode
