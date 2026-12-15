"""hx board: the team board URL and terminal view.

`hx board` prints the URL and starts the local board server hidden through
`hx bg` if it is not already answering; it is safe to call repeatedly.
`hx board --tui` keeps a compact worker strip and task tree in the terminal,
redrawing every 15 seconds and keeping the last good snapshot on failure.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime
import io
import json
import os
import shutil
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable

from hx import bg

HOST = "127.0.0.1"
PORT = 4190
REFRESH_SECONDS = 15
CHECKOUT_SERVE = Path("Documents/Projects/herdr-orchestration/tools/teamboard/serve.py")

RESET = "\x1b[0m"
BOLD = "\x1b[1m"
DIM = "\x1b[2m"
GREEN = "\x1b[32m"
YELLOW = "\x1b[33m"
CYAN = "\x1b[36m"
RED = "\x1b[31m"
CLEAR_SCREEN = "\x1b[2J\x1b[H"


def board_url(port: int = PORT) -> str:
    return f"http://{HOST}:{port}/"


def serve_script() -> Path:
    env = os.environ.get("HX_BOARD_SERVE")
    if env:
        return Path(env)
    local = Path(__file__).resolve().parent.parent / "tools" / "teamboard" / "serve.py"
    if local.is_file():
        return local
    checkout = Path.home() / CHECKOUT_SERVE
    if checkout.is_file():
        return checkout
    return local


def server_running(url: str, timeout: float = 1.5) -> bool:
    try:
        with urllib.request.urlopen(url.rstrip("/") + "/health", timeout=timeout) as response:
            return response.status == 200
    except Exception:
        return False


def ensure_server(
    port: int = PORT,
    *,
    start: Callable[[list[str]], Any] | None = None,
    probe: Callable[[str], bool] = server_running,
    sleep: Callable[[float], None] = time.sleep,
    wait_seconds: float = 10.0,
) -> tuple[str, bool]:
    url = board_url(port)
    if probe(url):
        return url, False
    launcher = start or bg.command
    with contextlib.redirect_stdout(io.StringIO()):
        launcher(["python", "-I", "-B", str(serve_script()), "--port", str(port)])
    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline:
        if probe(url):
            return url, True
        sleep(0.2)
    raise RuntimeError(f"team board server did not start at {url}")


def fetch_board(url: str, timeout: float = 30.0) -> dict[str, Any]:
    request = urllib.request.Request(url.rstrip("/") + "/board.json", headers={"cache-control": "no-store"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            payload = json.loads(exc.read().decode("utf-8", errors="replace"))
            detail = str(payload.get("error") or payload.get("stale_reason") or "")
        except Exception:
            detail = ""
        raise RuntimeError(detail or f"board server returned HTTP {exc.code}") from exc
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise RuntimeError("board server returned invalid JSON")
    if data.get("ok") is False and data.get("workers") is None:
        raise RuntimeError(str(data.get("error") or "collector unavailable"))
    return data


def _age(minutes: Any) -> str:
    if not isinstance(minutes, (int, float)) or isinstance(minutes, bool):
        return ""
    value = max(0, round(float(minutes)))
    if value < 1:
        return "now"
    if value < 60:
        return f"{value}m"
    hours = value // 60
    if hours < 24:
        return f"{hours}h"
    return f"{hours // 24}d"


def _cut(text: str, width: int) -> str:
    if width <= 1:
        return ""
    if len(text) <= width:
        return text
    if width <= 3:
        return text[:width]
    return text[: width - 3] + "..."


def _bar(percent: Any, width: int = 10) -> str:
    value = 0
    if isinstance(percent, (int, float)) and not isinstance(percent, bool):
        value = max(0, min(100, int(percent)))
    filled = round(value * width / 100)
    return "[" + "#" * filled + "-" * (width - filled) + "]"


def _minutes_between(now_iso: Any, then_iso: Any) -> float | None:
    if not isinstance(now_iso, str) or not isinstance(then_iso, str):
        return None
    try:
        now = datetime.datetime.fromisoformat(now_iso.replace("Z", "+00:00"))
        then = datetime.datetime.fromisoformat(then_iso.replace("Z", "+00:00"))
    except ValueError:
        return None
    return max(0.0, (now - then).total_seconds() / 60.0)


def _items(board: dict[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    generated = board.get("generated_at")
    for worker in board.get("workers") or []:
        if not isinstance(worker, dict):
            continue
        task = worker.get("task") if isinstance(worker.get("task"), dict) else None
        last = worker.get("last_task") if isinstance(worker.get("last_task"), dict) else None
        if task is not None:
            rows.append(
                {
                    "who": str(worker.get("name") or "?"),
                    "status": str(worker.get("status") or "idle"),
                    "project": str(worker.get("project") or "unassigned"),
                    "task": task,
                    "progress": worker.get("progress") if isinstance(worker.get("progress"), dict) else {},
                    "age": (worker.get("last_signal") or {}).get("age_minutes"),
                }
            )
        elif last is not None:
            rows.append(
                {
                    "who": str(worker.get("name") or "?"),
                    "status": "finished",
                    "project": str(worker.get("project") or "unassigned"),
                    "task": last,
                    "progress": last.get("progress") if isinstance(last.get("progress"), dict) else {},
                    "age": _minutes_between(generated, last.get("ended_at")),
                }
            )
    for run in board.get("headless_runs") or []:
        if not isinstance(run, dict):
            continue
        task = run.get("task") if isinstance(run.get("task"), dict) else {}
        rows.append(
            {
                "who": f"{run.get('worker') or 'headless'} (headless)",
                "status": "working" if run.get("state") != "finished" else "finished",
                "project": str(run.get("project") or "unassigned"),
                "task": task,
                "progress": run.get("progress") if isinstance(run.get("progress"), dict) else {},
                "age": (run.get("last_signal") or {}).get("age_minutes"),
            }
        )
    return rows


def render_tui(
    board: dict[str, Any],
    *,
    stale: bool = False,
    last_good_at: str | None = None,
    message: str = "",
    width: int | None = None,
) -> str:
    if width is None:
        try:
            width = shutil.get_terminal_size((120, 40)).columns
        except Exception:
            width = 120
    width = max(60, min(160, int(width)))
    lines: list[str] = []
    generated = board.get("generated_at") if isinstance(board.get("generated_at"), str) else ""
    stamp = generated[11:16] if len(generated) >= 16 else ""
    if stale:
        head = f"{YELLOW}{BOLD}TEAM BOARD STALE{RESET}"
        if last_good_at:
            head += f" {DIM}last good {last_good_at[11:19]}{RESET}"
        if message:
            head += f" {DIM}{_cut(message, max(20, width - 45))}{RESET}"
    else:
        head = f"{GREEN}{BOLD}TEAM BOARD{RESET} {DIM}live {stamp}{RESET}"
    lines.append(head)
    items = _items(board)
    chips: list[str] = []
    for item in items:
        task = item["task"]
        ref = str(task.get("ref") or "-")
        pct = item["progress"].get("percent") if isinstance(item["progress"], dict) else None
        dot = f"{GREEN}*{RESET}" if item["status"] == "working" else f"{DIM}o{RESET}"
        chip = f"{dot} {BOLD}{item['who']}{RESET} {CYAN}{ref}{RESET}"
        if isinstance(pct, (int, float)):
            chip += f" {pct}%"
        chip += f" {item['status']} {_age(item['age'])}"
        chips.append(chip)
    lines.append(" | ".join(chips) if chips else f"{DIM}no live workers{RESET}")
    projects: dict[str, list[dict[str, Any]]] = {}
    for item in items:
        projects.setdefault(item["project"], []).append(item)
    if not projects:
        lines.append(f"{DIM}no active tasks or recent runs{RESET}")
    else:
        for project in sorted(projects):
            rows = sorted(projects[project], key=lambda r: (0 if r["status"] == "working" else 1, r["who"]))
            lines.append(f"{BOLD}{project}{RESET} {DIM}{len(rows)} row{'s' if len(rows) != 1 else ''}{RESET}")
            for row in rows:
                task = row["task"]
                ref = str(task.get("ref") or "")
                title = str(task.get("title") or task.get("summary") or "")
                pct = row["progress"].get("percent") if isinstance(row["progress"], dict) else None
                source = str(row["progress"].get("source") or "") if isinstance(row["progress"], dict) else ""
                colour = GREEN if row["status"] == "working" else (DIM if row["status"] == "idle" else CYAN)
                bar = _bar(pct) if isinstance(pct, (int, float)) else " " * 12
                pct_text = f"{int(pct):3d}%" if isinstance(pct, (int, float)) else "    "
                age_text = _age(row["age"])
                prefix = f"  {colour}{row['status']:<8}{RESET} {row['who']:<24} {CYAN}{ref:<8}{RESET} "
                suffix = f" {bar} {pct_text} {DIM}{source} {age_text}{RESET}"
                room = max(10, width - len(prefix.replace("\x1b[0m", "")) - len(suffix.replace("\x1b[0m", "")) + 4)
                lines.append(prefix + _cut(title, room) + suffix)
    return "\n".join(lines)


def run_tui(
    fetch: Callable[[], dict[str, Any]],
    *,
    interval: float = REFRESH_SECONDS,
    once: bool = False,
    max_frames: int | None = None,
    out: Any = None,
    sleep: Callable[[float], None] = time.sleep,
    clear: bool = True,
    width: int | None = None,
) -> int:
    stream = out or sys.stdout
    if hasattr(stream, "reconfigure"):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    last_board: dict[str, Any] | None = None
    last_good_at: str | None = None
    stale = False
    message = ""
    frames = 0
    while True:
        try:
            board = fetch()
            if not isinstance(board, dict):
                raise RuntimeError("board returned no data")
            last_board = board
            if board.get("stale") is True:
                stale = True
                message = str(board.get("stale_reason") or "")
                last_good_at = str(board.get("last_good_at") or last_good_at or "")
            else:
                stale = False
                message = ""
                last_good_at = str(board.get("generated_at") or last_good_at or "")
        except Exception as exc:
            stale = True
            message = str(exc) or "collector unavailable"
        frame = render_tui(
            last_board or {"workers": [], "headless_runs": []},
            stale=stale,
            last_good_at=last_good_at,
            message=message,
            width=width,
        )
        prefix = CLEAR_SCREEN if clear else ""
        stream.write(prefix + frame + "\n")
        stream.flush()
        frames += 1
        if once or (max_frames is not None and frames >= max_frames):
            return 0
        sleep(interval)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="hx board", description="Show the team board URL and terminal view.")
    parser.add_argument("--tui", action="store_true", help="compact terminal strip and task tree, redraw every 15s")
    parser.add_argument("--once", action="store_true", help="render one TUI frame and exit")
    parser.add_argument("--port", type=int, default=PORT)
    args = parser.parse_args(argv)
    if args.tui:
        url, _started = ensure_server(args.port)
        try:
            return run_tui(lambda: fetch_board(url), once=args.once)
        except KeyboardInterrupt:
            return 0
    url, _started = ensure_server(args.port)
    print(url)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
