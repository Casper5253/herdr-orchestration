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
import re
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


def verified_launch_team() -> str | None:
    """The team of the verified seat launching the board, or None."""
    from hx import busy_minutes
    return busy_minutes.verified_own_team()


def ensure_server(
    port: int = PORT,
    *,
    start: Callable[[list[str]], Any] | None = None,
    probe: Callable[[str], bool] = server_running,
    sleep: Callable[[float], None] = time.sleep,
    wait_seconds: float = 120.0,
    spar_root: str | os.PathLike[str] | None = None,
    opinions_root: str | os.PathLike[str] | None = None,
) -> tuple[str, bool]:
    url = board_url(port)
    if probe(url):
        return url, False
    launcher = start or bg.command
    command = ["python", "-I", "-B", str(serve_script().resolve()), "--port", str(port)]
    trusted_team = verified_launch_team()
    if trusted_team:
        command.extend(["--trusted-team", trusted_team])
    configured_spar = spar_root or os.environ.get("HX_SPAR_ROOT") or os.environ.get("HX_SPARS_ROOT")
    configured_opinions = opinions_root or os.environ.get("HX_OPINIONS_ROOT") or os.environ.get("HX_OPINION_STORE_ROOT")
    if configured_spar is None and configured_opinions is None:
        projects = (Path.home() / "Documents" / "Projects").resolve()
        default_spar = projects / ".spars" / "2026-12-19"
        if default_spar.is_dir():
            spar_root = default_spar
            opinions_root = projects / "herdr-orchestration" / ".hx" / "spar-opinions"
            command.append("--register-spars")
    if spar_root is not None:
        command.extend(["--spar-root", str(spar_root)])
    if opinions_root is not None:
        command.extend(["--opinions-root", str(opinions_root)])
    with contextlib.redirect_stdout(io.StringIO()):
        launcher(command)
    # The server builds its first complete snapshot before opening the port.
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
        return max(0.0, (now - then).total_seconds() / 60.0)
    except (ValueError, TypeError):
        return None


def _items(board: dict[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    generated = board.get("generated_at")
    for worker in board.get("workers") or []:
        if not isinstance(worker, dict):
            continue
        task = worker.get("task") if isinstance(worker.get("task"), dict) else None
        last = worker.get("last_task") if isinstance(worker.get("last_task"), dict) else None
        if task is not None or _status_key(worker.get("status")) == "working":
            rows.append(
                {
                    "who": str(worker.get("label") or worker.get("name") or "?"),
                    "status": str(worker.get("status") or "idle"),
                    "project": str(worker.get("project") or "unassigned"),
                    "task": task,
                    "task_unknown_reason": worker.get("task_unknown_reason"),
                    "progress": worker.get("progress") if isinstance(worker.get("progress"), dict) else {},
                    "age": (worker.get("last_signal") or {}).get("age_minutes"),
                }
            )
        elif last is not None:
            rows.append(
                {
                    "who": str(worker.get("label") or worker.get("name") or "?"),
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


def _status_key(value: object) -> str:
    if not isinstance(value, str):
        return "idle"
    v = value.strip().lower()
    if v in {"working", "busy", "running", "active"}:
        return "working"
    if v in {"offline", "finished", "closed", "exited", "missing"}:
        return "offline"
    return "idle"


def _status_word(key: str) -> str:
    if key == "working":
        return "Working"
    if key == "offline":
        return "Offline"
    return "Idle"


def _agent_rows(board: dict[str, Any]) -> list[dict[str, Any]]:
    agents = board.get("agents")
    if isinstance(agents, list) and agents:
        rows: list[dict[str, Any]] = []
        generated = board.get("generated_at")
        for agent in agents:
            if not isinstance(agent, dict):
                continue
            task = agent.get("task") if isinstance(agent.get("task"), dict) else None
            last = agent.get("last_task") if isinstance(agent.get("last_task"), dict) else None
            status = _status_key(agent.get("status"))
            shown = task or (last if status != "working" else None) or {}
            if agent.get("kind") == "cloud" and status == "offline":
                shown = {"title": agent.get("status_word")}
            progress = agent.get("progress") if isinstance(agent.get("progress"), dict) else (shown.get("progress") if isinstance(shown.get("progress"), dict) else {})
            age = _minutes_between(generated, agent.get("started_at")) if agent.get("status") == "working" else None
            if age is None and isinstance(agent.get("last_signal"), dict):
                age = agent["last_signal"].get("age_minutes")
            rows.append(
                {
                    "who": str(agent.get("label") or agent.get("name") or "?"),
                    "status": status,
                    "project": str(agent.get("project") or "unassigned"),
                    "task": shown,
                    "task_unknown_reason": agent.get("task_unknown_reason"),
                    "progress": progress,
                    "age": age,
                }
            )
        return rows
    rows = _items(board)
    for row in rows:
        row["status"] = _status_key(row.get("status"))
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
    captured = last_good_at if stale and last_good_at else generated
    stamp = captured[11:19] if len(captured) >= 19 else "time unknown"
    age = _minutes_between(datetime.datetime.now(datetime.timezone.utc).isoformat(), captured)
    if age is not None:
        elapsed = f"{int(age * 60)}s" if age < 1 else _age(int(age))
        stamp += f" ({elapsed} old)"
    if stale:
        head = f"{YELLOW}{BOLD}TEAM BOARD STALE{RESET}"
        if captured:
            head += f" {DIM}last good {stamp}{RESET}"
        if message:
            head += f" {DIM}{_cut(message, max(20, width - 45))}{RESET}"
    else:
        head = f"{GREEN}{BOLD}TEAM BOARD{RESET} {DIM}snapshot {stamp}{RESET}"
    lines.append(head)
    lines.append(
        f"{DIM}Status:{RESET} {GREEN}Working{RESET} doing a task now | "
        f"{CYAN}Idle{RESET} online, no task right now | {DIM}Offline{RESET} not connected or run ended"
    )
    layout = board.get("team_hierarchy")
    if isinstance(layout, dict):
        ram = layout.get("free_gb")
        memory = f"{ram:.2f} GB free RAM" if isinstance(ram, (int, float)) else "Free RAM unavailable"
        lines.append(memory)
        for space in layout.get("spaces", []):
            names = ", ".join(seat["role"] for seat in space["seats"])
            lines.append(f"  {space['name']}: {names}")
    items = _agent_rows(board)
    if not items:
        lines.append(f"{DIM}no live workers or runs{RESET}")
        return "\n".join(lines)
    for row in items:
        key = row["status"]
        word = _status_word(key)
        colour = GREEN if key == "working" else (CYAN if key == "idle" else DIM)
        task = row.get("task") if isinstance(row.get("task"), dict) else {}
        ref = str(task.get("ref") or "")
        title = str(task.get("title") or task.get("summary") or "")
        unknown = key == "working" and not (title or ref)
        if unknown:
            title = "Task unknown. " + (row.get("task_unknown_reason") or "No confirmed brief.")
        project = str(row.get("project") or "unassigned")
        progress = row.get("progress") if isinstance(row.get("progress"), dict) else {}
        if progress.get("source") == "inferred" or not task:
            progress = {}
        pct = progress.get("percent")
        source = str(progress.get("source") or "")
        bar = _bar(pct) if isinstance(pct, (int, float)) else " " * 12
        pct_text = f"{int(pct):3d}%" if isinstance(pct, (int, float)) else "    "
        age_text = _age(row.get("age"))
        prefix = f"{colour}{word:<8}{RESET} {BOLD}{row['who']:<24}{RESET} {project:<16} {CYAN}{ref:<8}{RESET} "
        suffix = f" {bar} {pct_text} {DIM}{source} {age_text}{RESET}"
        if unknown:
            suffix = f" {DIM}{age_text}{RESET}"
        visible_prefix = re.sub(r"\x1b\[[0-9;]*m", "", prefix)
        visible_suffix = re.sub(r"\x1b\[[0-9;]*m", "", suffix)
        room = max(10, width - len(visible_prefix) - len(visible_suffix))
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
        delay = interval
        try:
            board = fetch()
            if not isinstance(board, dict):
                raise RuntimeError("board returned no data")
            last_board = board
            if board.get("refreshing"):
                delay = min(interval, 1.0)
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
        sleep(delay)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="hx board", description="Show the team board URL and terminal view.")
    parser.add_argument("--tui", action="store_true", help="compact terminal strip and task tree, redraw every 15s")
    parser.add_argument("--once", action="store_true", help="render one TUI frame and exit")
    parser.add_argument("--port", type=int, default=PORT)
    parser.add_argument("--spar-root", "--spars-root", dest="spar_root", default=None)
    parser.add_argument("--opinions-root", "--opinion-store-root", dest="opinions_root", default=None)
    args = parser.parse_args(argv)
    if args.tui:
        url, _started = ensure_server(
            args.port,
            spar_root=args.spar_root,
            opinions_root=args.opinions_root,
        )
        try:
            return run_tui(lambda: fetch_board(url), once=args.once)
        except KeyboardInterrupt:
            return 0
    url, _started = ensure_server(
        args.port,
        spar_root=args.spar_root,
        opinions_root=args.opinions_root,
    )
    print(url)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
