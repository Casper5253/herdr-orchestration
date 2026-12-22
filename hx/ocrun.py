"""hx.ocrun: OpenCode worker wrapper with two launch modes.

``headless`` keeps the original background behaviour: it runs
``opencode run -m opencode-go/<model> --format json`` and aggregates the JSON
event stream. A headless run exits 0 even when the model silently failed
(docs/FINDINGS.md items 4, 6, 7), so ocrun never trusts the exit code.

``visible`` (opt in with ``--visible``; headless is the default) shows every run in its own
console window: it writes ``<repo>/.hx/runs/<title>/{prompt.md, run.ps1,
done.json}`` and opens the script via ``powershell -Command Start-Process
powershell -ArgumentList -NoExit,...,-File,<run.ps1>``. The window stays
open so the user can read it; ``done.json`` marks completion. Results come
from ``opencode export <sessionID>`` and are classified with the same
code path as headless runs.

Detected silent failures and their classification (shared by both modes):

- ``{"type":"error"}`` event in the stream -> ``quota`` when the text matches a
  rate limit / 429 / quota / "Global regions" marker, else ``capability``.
- auto-rejected permission ask -> ``tool`` failure.
- final step finish reason ``length`` with zero output tokens -> ``capability``
  (reasoning budget exhausted, no output).

``--worker devin`` runs ``devin -p`` on a pinned SWE-2.1 id instead (both
modes); its guards, export checks and failure kinds live in ``hx.devin``.

Every run appends one outcome line to ``<repo>/.hx/routing.jsonl``.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from dataclasses import dataclass
import datetime
from decimal import Decimal
import hashlib
import math
import inspect
import json
import os
import re
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from hx import briefs
from hx import capability
from hx import devin as devin_mod
from hx import opencode_db
from hx import paths
from hx import spawn

PROVIDER = "opencode-go"

VISIBLE_PROMPT_FILE = "prompt.md"
VISIBLE_RUN_SCRIPT = "run.ps1"
VISIBLE_DONE_FILE = "done.json"
VISIBLE_LAST_FILE = "last.txt"
VISIBLE_DONE_MARKER = "HX-DONE"
POLL_INTERVAL_S = 2.0
TITLE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
# Implementation panes only: Codex is reviews-only and idles by design.
WORKER_PANE_ROLES = re.compile(r"^(?:opencode|devin\d*)$")
IDLE_PANE_STATUSES = frozenset({"idle", "done"})

CODEX_WARNING_MARKERS = ("prefer_mxc", "hook timeout")
CODEX_MAX_ROLLOUT_FILES = 200

FINISH_ERROR_REASONS = {"error"}
TERMINAL_FINISH_REASONS = {"stop", "end_turn"}
PROCESS_TREE_DRAIN_TIMEOUT = 10.0
PROCESS_TREE_POLL_TIMEOUT = 2.0
HEAVY_RAM_FLOOR_BYTES = 1_288_490_189
GIB_BYTES = 1024 ** 3
PROGRESS_DEADLINE_S = 600.0
DEFAULT_IDLE_TIMEOUT_S = 900.0
DEFAULT_MAX_RUNTIME_S = 14400.0
ACTIVITY_SKIP_DIRS = frozenset(
    {".git", ".hx", "node_modules", ".venv", "venv", "__pycache__", "dist", "build", ".pytest_cache", ".mypy_cache"}
)
ACTIVITY_MAX_FILES = 5000
ACTIVITY_PATH_REFRESH_S = 20.0
_MISSING = object()

ONE_OFF_IDENTITY_ENV = ("HC_TERMINAL_ID", "HC_TERMINAL_SOCKET", "HC_SCOPE", "HERDR_PANE_ID", "HERDR_ENV")


def _sender(worker: str, title: str | None) -> str:
    slug = _sanitize_title(title or "") or _utcnow().strftime("%Y%m%d-%H%M%S-%f")
    return f"ocrun-{worker}-{slug}"


def _one_off_env(sender: str, base: dict[str, str] | None = None) -> dict[str, str]:
    env = dict(os.environ if base is None else base)
    for key in ONE_OFF_IDENTITY_ENV:
        env.pop(key, None)
    env["HX_OCRUN_SENDER"] = sender
    return env


def _prepare_isolated_opencode_store(
    worker: str,
    policy: dict[str, Any] | None,
    cwd: Path,
    run_title: str,
    sender: str,
    run_dir: Path,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    if worker != "opencode" or not opencode_db.isolated_enabled(policy):
        return None, None
    try:
        db_path = opencode_db.db_path_for(cwd, run_title)
        record = opencode_db.begin_store(
            db_path,
            cwd=cwd,
            run_title=run_title,
            sender=sender,
            run_dir=run_dir,
        )
    except (OSError, ValueError) as exc:
        return None, {
            "kind": "tool",
            "reason": f"cannot allocate isolated OpenCode database: {exc}",
        }
    return record, None


def _attach_isolated_store(result: dict[str, Any], record: dict[str, Any] | None) -> None:
    if record is None:
        return
    result["opencode_db"] = record["db_path"]
    if record.get("metadata_path"):
        result["opencode_db_record"] = record["metadata_path"]
    try:
        completed = opencode_db.complete_store(record, result)
    except OSError as exc:
        result["opencode_db_record_error"] = str(exc)
        return
    result["opencode_db_record"] = completed["metadata_path"]


def _identity_script(sender: str) -> list[str]:
    return [*(f"Remove-Item 'Env:{key}' -ErrorAction SilentlyContinue" for key in ONE_OFF_IDENTITY_ENV),
            f"$env:HX_OCRUN_SENDER = '{sender}'"]


BACKGROUND_RULE = ("Never start a background program with plain Start-Process, cmd start, start or a trailing &: on this machine that opens an empty terminal window on the creator's screen. Use Start-Process -WindowStyle Hidden, or start the server inside your own script and stop it there; stop everything you started before you finish.")


def _report_prompt(prompt: str, sender: str) -> str:
    prompt = briefs.normalize_report_metadata(prompt)
    return (f"You are {sender}, a one-off worker. You do not hold the lead seat. "
            f"Report through your final message with [team report from {sender}]. "
            "Do not run hx say or send messages through the live team. "
            "The caller receives your final message in the ocrun result.\n\n" + prompt)


def _report_text(text: str, sender: str) -> str:
    text = re.sub(r"^\s*\[team(?: report)? from [^\]\r\n]+\]\s*", "", text).strip()
    return f"[team report from {sender}]\n{text}" if text else ""


def _write_result_file(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, path)
    except BaseException:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise


def _save_report(result: dict[str, Any], text: str, sender: str, run_dir: Path) -> None:
    report = _report_text(text, sender)
    result["sender"] = sender
    result["final_message"] = report[:4000]
    path = run_dir / "final.md"
    path.write_text(report, encoding="utf-8")
    result["final_message_file"] = str(path)

QUOTA_MARKERS = (
    "rate limit",
    "rate_limit",
    "ratelimit",
    "429",
    "too many requests",
    "quota",
    "global regions",
)

DATABASE_LOCK_MARKERS = (
    "database is locked",
    "database table is locked",
    "sqlite_busy",
)


def _repo_root(cwd: Path | None = None) -> Path:
    if cwd is None:
        return paths.project_root()
    # paths.project_root() resolves against os.getcwd() and the HX_PROJECT_ROOT
    old = os.environ.get("HX_PROJECT_ROOT")
    try:
        os.environ["HX_PROJECT_ROOT"] = str(cwd)
        return paths.project_root()
    finally:
        if old is None:
            os.environ.pop("HX_PROJECT_ROOT", None)
        else:
            os.environ["HX_PROJECT_ROOT"] = old


def default_routing_log(cwd: Path | None = None) -> Path:
    env = os.environ.get("HX_ROUTING_LOG")
    if env:
        return Path(env)
    return _repo_root(cwd) / ".hx" / "routing.jsonl"


def _utcnow() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def _strings(value: Any) -> list[str]:
    found: list[str] = []
    if isinstance(value, str):
        found.append(value)
    elif isinstance(value, dict):
        for k, v in value.items():
            found.extend(_strings(k))
            found.extend(_strings(v))
    elif isinstance(value, (list, tuple)):
        for item in value:
            found.extend(_strings(item))
    return found


def database_lock_evidence(text: str | None) -> bool:
    lowered = (text or "").lower()
    return any(marker in lowered for marker in DATABASE_LOCK_MARKERS)


def classify_error_text(text: str) -> str:
    lowered = (text or "").lower()
    if database_lock_evidence(lowered):
        return "database-lock"
    for marker in QUOTA_MARKERS:
        if marker in lowered:
            return "quota"
    return "capability"


def _looks_like_permission_rejection(status: Any, error_text: str) -> bool:
    if status in {"denied", "rejected"}:
        return True
    blob = (error_text or "").lower()
    if "permission" in blob and any(word in blob for word in ("denied", "rejected", "refused")):
        return True
    return "external_directory" in blob


def parse_events(stream: str) -> dict[str, Any]:
    aggregated: dict[str, Any] = {
        "session_id": None,
        "cost": 0.0,
        "tokens": {
            "total": 0,
            "input": 0,
            "output": 0,
            "reasoning": 0,
            "cache_read": 0,
            "cache_write": 0,
        },
        "tool_calls": 0,
        "tool_errors": 0,
        "permission_rejected": None,
        "error_reasons": [],
        "finish_reason": None,
        "finish_tokens_output": None,
        "terminal_finish_reason": None,
        "has_unresolved_tool_error": False,
        "final_message": "",
    }

    def accumulate(part: dict[str, Any]) -> None:
        tokens = part.get("tokens") or {}
        cache = tokens.get("cache") or {}
        mapping = (
            ("input", "input"),
            ("output", "output"),
            ("reasoning", "reasoning"),
            ("total", "total"),
            ("read", "cache_read"),
            ("write", "cache_write"),
        )
        for src_key, dst_key in mapping:
            value = tokens.get(src_key)
            if not isinstance(value, (int, float)) and isinstance(cache, dict):
                value = cache.get(src_key)
            if isinstance(value, (int, float)):
                aggregated["tokens"][dst_key] += value

    last_tool_error_idx = -1
    last_success_step_idx = -1
    line_idx = 0

    def _step_finish_success(reason: Any) -> bool:
        return reason is not None and reason not in FINISH_ERROR_REASONS

    for raw in stream.splitlines():
        line = raw.strip()
        if not line:
            continue
        try:
            evt = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(evt, dict):
            continue
        kind = evt.get("type")
        part = evt.get("part")
        if not isinstance(part, dict):
            part = {}
        if kind == "text" and isinstance(part.get("text"), str):
            aggregated["final_message"] += part["text"]
        if kind == "step_start":
            aggregated["final_message"] = ""

        if evt.get("sessionID"):
            aggregated["session_id"] = evt["sessionID"]
        elif part.get("sessionID"):
            aggregated["session_id"] = part["sessionID"]

        if kind == "error":
            aggregated["error_reasons"].append("\n".join(_strings(evt)))

        if kind == "step_finish":
            accumulate(part)
            cost = part.get("cost")
            if isinstance(cost, (int, float)):
                aggregated["cost"] += float(cost)
            out = (part.get("tokens") or {}).get("output")
            reason = part.get("reason")
            aggregated["finish_reason"] = reason
            aggregated["finish_tokens_output"] = out if isinstance(out, (int, float)) else 0
            aggregated["terminal_finish_reason"] = reason
            if _step_finish_success(reason):
                last_success_step_idx = line_idx

        part_type = part.get("type")
        if kind in {"tool_use", "tool"} or part_type in {"tool", "tool_use"}:
            aggregated["tool_calls"] += 1
            state = part.get("state") or {}
            if not isinstance(state, dict):
                state = {}
            status = state.get("status")
            error_blob = "\n".join(_strings(state) + _strings(part)).lower()
            tool_error = bool(part.get("error") or state.get("error")) or (
                status not in (None, "completed", "running", "pending")
            )
            if tool_error:
                aggregated["tool_errors"] += 1
                last_tool_error_idx = line_idx
            # Only failed tool calls can be permission rejections, and only their error text counts:
            error_only = "\n".join(
                _strings(state.get("error")) + _strings(part.get("error"))
            ).lower()
            if (
                tool_error
                and aggregated["permission_rejected"] is None
                and _looks_like_permission_rejection(status, error_only)
            ):
                aggregated["permission_rejected"] = error_only[:300] or "auto-rejected permission"

        line_idx += 1

    aggregated["has_unresolved_tool_error"] = last_tool_error_idx > last_success_step_idx
    return aggregated


def declared_variants(model: str) -> list[str]:
    """Variants the model declares, from policy.opencode_variants.

    Measured with ``opencode models --verbose``; empty when it declares none
    (a --variant for an undeclared effort is silently ignored by these
    models, docs/FINDINGS.md / bench/RESULTS.md effort table).
    """
    from hx.usage import load_policy

    try:
        policy = load_policy()
    except Exception:
        return []
    model_name = model.split("/")[-1]
    return policy.get("opencode_variants", {}).get(model_name) or []


def codex_bin_dir() -> Path | None:
    """Pinned codex CLI directory from policy.codex_bin_dir, if it exists.

    The team panes run a pinned codex (Start-HerdrTeam.ps1); a visible run
    must use the same binary, not whichever codex is first on PATH.
    """
    from hx.usage import load_policy

    try:
        raw = load_policy().get("codex_bin_dir")
    except Exception:
        return None
    if not raw:
        return None
    path = Path(os.path.expandvars(os.path.expanduser(raw)))
    return path if (path / "codex.exe").exists() or (path / "codex").exists() else None


def _resolved_variant(model: str, variant: str | None) -> str | None:
    if not variant or variant not in declared_variants(model):
        return None
    return variant


def build_command(
    prompt: str,
    model: str,
    variant: str | None,
    cwd: Path,
    title: str | None,
) -> list[str]:
    model_id = model if "/" in model else f"{PROVIDER}/{model}"
    cmd = ["opencode", "run", "-m", model_id]
    variant = _resolved_variant(model, variant)
    if variant:
        cmd += ["--variant", variant]
    cmd += ["--format", "json", "--dir", str(cwd)]
    if title:
        cmd += ["--title", title]
    cmd.append(prompt)
    return cmd


def _kill_process_tree(proc: subprocess.Popen) -> bool:
    try:
        pgid = os.getpgid(proc.pid)
        os.killpg(pgid, signal.SIGTERM)
    except ProcessLookupError:
        return True
    except Exception:
        return False
    try:
        proc.wait(timeout=2.0)
        return True
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(pgid, signal.SIGKILL)
    except ProcessLookupError:
        return True
    except Exception:
        return False

    try:
        proc.wait(timeout=PROCESS_TREE_POLL_TIMEOUT)
    except subprocess.TimeoutExpired:
        return False
    return True


def _sanitize_title(title: str) -> str | None:
    if not title:
        return None
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", title.strip())
    slug = re.sub(r"-{2,}", "-", slug).strip(".-_")
    if not slug or not TITLE_RE.match(slug):
        return None
    return slug


def _prompt_arg(prompt_path: Path) -> str:
    """PowerShell expression that passes a prompt file as one native argument.

    Windows PowerShell 5.1 wraps an argument containing spaces in double
    quotes but does not escape quotes inside it, so a prompt with a double
    quote splits into several argv entries. Apply the MSVC argv rules
    ourselves: backslashes before a quote are doubled and the quote escaped,
    and trailing backslashes are doubled before the closing quote.
    """
    literal = "'" + str(prompt_path).replace("'", "''") + "'"
    return "((Get-Content -Raw %s) -replace '(\\\\*)\"', '$1$1\\\"' -replace '(\\\\+)$', '$1$1')" % literal


def write_run_script(
    run_dir: Path,
    prompt: str,
    model: str,
    variant: str | None,
    title: str,
    cwd: Path,
    env_vars: dict[str, str] | None = None,
) -> dict[str, Path]:
    run_dir.mkdir(parents=True, exist_ok=True)
    prompt_path = run_dir / VISIBLE_PROMPT_FILE
    prompt_path.write_text(prompt, encoding="utf-8")

    model_id = model if "/" in model else f"{PROVIDER}/{model}"
    # Single-quoted PowerShell literals double embedded single quotes,
    variant = _resolved_variant(model, variant)

    def _ps(text: str) -> str:
        return "'" + text.replace("'", "''") + "'"

    cmd_parts = ["opencode", "run", "-m", _ps(model_id)]
    if variant:
        cmd_parts += ["--variant", _ps(variant)]
    cmd_parts += ["--title", _ps(title), "--dir", _ps(str(cwd))]
    cmd_parts.append(_prompt_arg(prompt_path))
    script = "\n".join(
        [
            "$host.ui.RawUI.WindowTitle = %s" % _ps(title),
            "clear-host",
            *_identity_script(_sender("opencode", title)),
            *("$env:%s = %s" % (name, _ps(value)) for name, value in (env_vars or {}).items()),
            "$databaseLock = $false",
            ("& %s 2>&1 | ForEach-Object { " % " ".join(cmd_parts)
             + "if ($_ -is [System.Management.Automation.ErrorRecord] -and "
             + "[string]$_ -match 'database is locked|database table is locked|sqlite_busy') { $databaseLock = $true }; $_ }"),
            "$code = $LASTEXITCODE",
            "@{ exit_code = $code; database_lock = $databaseLock } | ConvertTo-Json | Set-Content -Encoding utf8 %s" % _ps(str(run_dir / VISIBLE_DONE_FILE)),
            "Write-Host %s" % VISIBLE_DONE_MARKER,
        ]
    )
    script_path = run_dir / VISIBLE_RUN_SCRIPT
    script_path.write_text(script, encoding="utf-8")
    return {"prompt": prompt_path, "script": script_path, "done": run_dir / VISIBLE_DONE_FILE}


def launch_visible(script_path: Path) -> bool:
    """Open the run script in a new visible PowerShell window.

    Uses a fixed argv (never a shell) so no quoting is hand-rolled. The
    arguments are passed as comma-separated single-quoted PowerShell literals:
    powershell.exe -Command re-parses the command line, where a bare
    comma list errors out ("missing argument in parameter list") and a
    space-joined list is rejected by Start-Process ("positional parameter
    cannot be found").
    """
    # Start-Process joins -ArgumentList with spaces and adds no quotes, so a
    parts = ["-NoExit", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", '"%s"' % script_path]
    arg_list = ",".join(
        "'" + part.replace("'", "''") + "'" for part in parts
    )
    try:
        proc = spawn.Popen(
            [
                "powershell",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-Command",
                "Start-Process powershell -ArgumentList " + arg_list,
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        proc.wait(timeout=30)
        return True
    except Exception:
        return False


def write_codex_run_script(
    run_dir: Path,
    prompt: str,
    model: str,
    effort: str | None,
    title: str,
    cwd: Path,
    sandbox: str = "workspace-write",
) -> dict[str, Path]:
    run_dir.mkdir(parents=True, exist_ok=True)
    prompt_path = run_dir / VISIBLE_PROMPT_FILE
    prompt_path.write_text(prompt, encoding="utf-8")

    def _ps(text: str) -> str:
        return "'" + text.replace("'", "''") + "'"

    cmd_parts = ["codex", "exec", "-p", "trusted-dev", "-m", _ps(model)]
    if effort:
        cmd_parts += ["-c", _ps(f"model_reasoning_effort={effort}")]
    cmd_parts += ["-s", sandbox, "--skip-git-repo-check"]
    cmd_parts += ["-C", _ps(str(cwd)), "-o", _ps(str(run_dir / VISIBLE_LAST_FILE))]
    cmd_parts.append(_prompt_arg(prompt_path))
    pinned = codex_bin_dir()
    script = "\n".join(
        [
            "$host.ui.RawUI.WindowTitle = %s" % _ps(title),
            "clear-host",
            *_identity_script(_sender("codex", title)),
            *(["$env:PATH = %s + ';' + $env:PATH" % _ps(str(pinned))] if pinned else []),
            "& %s" % " ".join(cmd_parts),
            "$code = $LASTEXITCODE",
            "@{ exit_code = $code } | ConvertTo-Json | Set-Content -Encoding utf8 %s" % _ps(str(run_dir / VISIBLE_DONE_FILE)),
            "Write-Host %s" % VISIBLE_DONE_MARKER,
        ]
    )
    script_path = run_dir / VISIBLE_RUN_SCRIPT
    script_path.write_text(script, encoding="utf-8")
    return {
        "prompt": prompt_path,
        "script": script_path,
        "done": run_dir / VISIBLE_DONE_FILE,
        "last": run_dir / VISIBLE_LAST_FILE,
    }


def find_session_by_title(
    title: str,
    cwd: Path | None = None,
    settle_seconds: float = 30.0,
    env: dict[str, str] | None = None,
) -> str | None:
    """Newest opencode session whose title matches exactly (argv, no shell).

    The listing is project-scoped (per git root), so it must be queried from
    the run's cwd. Results may lag the run's exit a moment, hence the settle
    retry loop.
    """
    deadline = time.monotonic() + settle_seconds
    while True:
        try:
            result = spawn.run(
                ["opencode", "session", "list", "--format", "json", "-n", "50"],
                capture_output=True,
                timeout=60,
                cwd=None if cwd is None else str(cwd),
                env=env,
            )
        except Exception:
            return None
        try:
            sessions = json.loads(result.stdout.decode("utf-8", errors="replace"))
        except json.JSONDecodeError:
            return None
        if isinstance(sessions, list):
            for item in sessions:
                if isinstance(item, dict) and item.get("title") == title and item.get("id"):
                    return item["id"]
        if time.monotonic() >= deadline:
            return None
        time.sleep(POLL_INTERVAL_S)


def export_session_text(session_id: str | None, env: dict[str, str] | None = None) -> tuple[str | None, str | None]:
    if not session_id:
        return None, None
    try:
        result = spawn.run(
            ["opencode", "export", session_id],
            capture_output=True,
            timeout=300,
            env=env,
        )
        return result.stdout.decode("utf-8", errors="replace"), None
    except Exception as exc:
        return None, str(exc)


def parse_export(payload: str) -> dict[str, Any]:
    return parse_events(_export_stream(payload))


def _export_stream(payload: str) -> str:
    try:
        document = json.loads(payload)
    except json.JSONDecodeError:
        return ""
    if not isinstance(document, dict):
        return ""
    lines: list[str] = []
    for message in document.get("messages") or []:
        if not isinstance(message, dict):
            continue
        for part in message.get("parts") or []:
            if (isinstance(part, dict) and part.get("type") == "text"
                    and isinstance(message.get("info"), dict) and message["info"].get("role") == "user"):
                continue
            if isinstance(part, dict):
                kind = part.get("type")
                if kind == "step-finish":
                    kind = "step_finish"
                evt: dict[str, Any] = {
                    "type": kind,
                    "sessionID": part.get("sessionID"),
                    "part": part,
                }
                lines.append(json.dumps(evt))
    return "\n".join(lines)


def wait_for_done(done_path: Path, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if done_path.exists():
            return True
        time.sleep(POLL_INTERVAL_S)
    return False


def codex_home() -> Path:
    env = os.environ.get("CODEX_HOME")
    if env:
        return Path(env)
    return Path(os.path.expanduser("~")) / ".codex"


def _normalise_path(text: str | None) -> str | None:
    if not text:
        return None
    return os.path.normcase(Path(text).resolve() if Path(text).exists() else Path(text))


def find_codex_rollout(
    cwd: Path,
    started_utc: datetime.datetime,
    home: Path | None = None,
) -> tuple[Path, dict[str, Any]] | tuple[None, None]:
    """Newest codex rollout in ``~/.codex/sessions`` matching the run cwd.

    A rollout counts when its ``session_meta.cwd`` equals the run cwd and its
    meta timestamp is not earlier than the launch time; the newest by meta
    timestamp wins. Session files are project-scoped, hence the cwd match.
    """
    root = (home or codex_home()) / "sessions"
    if not root.is_dir():
        return None, None
    candidates: list[Path] = list(root.rglob("rollout-*.jsonl"))
    candidates = sorted(candidates, key=lambda p: p.stat().st_mtime, reverse=True)[:CODEX_MAX_ROLLOUT_FILES]
    best: tuple[datetime.datetime, Path, dict[str, Any]] | None = None
    want_cwd = _normalise_path(str(cwd))
    for path in candidates:
        meta = _read_session_meta(path)
        if meta is None:
            continue
        meta_time = _meta_timestamp(meta.get("timestamp"))
        if meta_time is None or meta_time < started_utc:
            continue
        if _normalise_path(meta.get("cwd")) != want_cwd:
            continue
        if best is None or meta_time > best[0]:
            best = (meta_time, path, meta)
    if best is None:
        return None, None
    return best[1], best[2]


def _read_session_meta(path: Path) -> dict[str, Any] | None:
    try:
        with open(path, encoding="utf-8") as fh:
            line = fh.readline()
        meta = json.loads(line)
    except Exception:
        return None
    payload = meta.get("payload")
    return payload if isinstance(payload, dict) and meta.get("type") == "session_meta" else None


def _meta_timestamp(text: str | None) -> datetime.datetime | None:
    if not text:
        return None
    try:
        parsed = datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=datetime.timezone.utc)
    return parsed


def parse_codex_rollout(path: Path) -> dict[str, Any]:
    """Aggregate a codex rollout for tokens, warning-free error items, tools.

    tokens come from the last ``token_count`` event (info.total_token_usage,
    the session total including reasoning); json error items that merely
    warn (prefer_mxc preview notice, hook timeout clamp) are ignored.
    """
    tokens = {
        "total": 0,
        "input": 0,
        "output": 0,
        "reasoning": 0,
        "cache_read": 0,
        "cache_write": 0,
    }
    result: dict[str, Any] = {
        "session_id": None,
        "cost": 0.0,
        "tokens": tokens,
        "tool_calls": 0,
        "tool_errors": 0,
        "error_texts": [],
    }
    try:
        fh = open(path, encoding="utf-8")
    except OSError:
        return result
    with fh:
        for raw in fh:
            raw = raw.strip()
            if not raw:
                continue
            try:
                evt = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if not isinstance(evt, dict):
                continue
            payload = evt.get("payload")
            if not isinstance(payload, dict):
                continue
            if evt.get("type") == "session_meta":
                result["session_id"] = payload.get("session_id") or payload.get("id")
                continue
            if evt.get("type") == "event_msg" and payload.get("type") == "token_count":
                usage = (payload.get("info") or {}).get("total_token_usage") or {}
                tokens["total"] = _int_or_default(usage.get("total_tokens"), tokens["total"])
                tokens["input"] = _int_or_default(usage.get("input_tokens"), tokens["input"])
                tokens["output"] = _int_or_default(usage.get("output_tokens"), tokens["output"])
                tokens["reasoning"] = _int_or_default(
                    usage.get("reasoning_output_tokens"), tokens["reasoning"]
                )
                tokens["cache_read"] = _int_or_default(
                    usage.get("cached_input_tokens"), tokens["cache_read"]
                )
                tokens["cache_write"] = _int_or_default(
                    usage.get("cache_write_input_tokens"), tokens["cache_write"]
                )
                continue
            if evt.get("type") != "response_item":
                continue
            kind = payload.get("type")
            if kind in ("function_call", "custom_tool_call", "local_shell_call"):
                result["tool_calls"] += 1
                continue
            if kind == "error":
                text = _codex_error_text(payload)
                lowered = (text or "").lower()
                if any(marker in lowered for marker in CODEX_WARNING_MARKERS):
                    continue
                result["error_texts"].append(text)
    return result


def _int_or_default(value: Any, default: int) -> int:
    return int(value) if isinstance(value, (int, float)) else default


def _codex_error_text(payload: dict[str, Any]) -> str:
    for key in ("message", "text", "error"):
        value = payload.get(key)
        if isinstance(value, str) and value:
            return value
    return json.dumps(payload)[:300]


def _detect_codex_failure(
    exit_code: int | None,
    last_text: str,
    error_texts: list[str],
    timed_out: bool,
) -> dict[str, Any] | None:
    if timed_out:
        return {"kind": "tool", "reason": "termination-unconfirmed"}
    if error_texts:
        text = error_texts[0]
        return {"kind": classify_error_text(text), "reason": text[:300]}
    if exit_code not in (None, 0):
        return {"kind": "exit", "reason": f"codex exec exited {exit_code}"}
    if not (last_text or "").strip():
        return {"kind": "tool", "reason": "empty last message (no last.txt)"}
    return None


def _positive_seconds(value: Any, default: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return default
    return float(value) if value > 0 else default


def activity_limits(
    policy: dict[str, Any] | None, timeout: float | None = None
) -> tuple[float, float]:
    raw = policy.get("ocrun") if isinstance(policy, dict) else None
    conf = raw if isinstance(raw, dict) else {}
    idle = _positive_seconds(conf.get("idle_timeout_s"), DEFAULT_IDLE_TIMEOUT_S)
    ceiling = _positive_seconds(conf.get("max_runtime_s"), DEFAULT_MAX_RUNTIME_S)
    if timeout is not None and not isinstance(timeout, bool) and isinstance(timeout, (int, float)):
        ceiling = max(0.001, float(timeout))
    return idle, ceiling


@dataclass
class ActivityWatch:
    idle_timeout: float
    max_runtime: float
    prompt: str = ""
    on_tick: Callable[[], None] | None = None
    extra_files: tuple[Path, ...] = ()


def _fingerprint(path: Path) -> tuple[int, int] | None:
    try:
        stat_result = path.stat()
    except OSError:
        return None
    return (stat_result.st_mtime_ns, stat_result.st_size)


def _is_link_or_junction(path: Path) -> bool:
    try:
        st = os.lstat(path)
    except OSError:
        return True
    if stat.S_ISLNK(st.st_mode):
        return True
    attributes = getattr(st, "st_file_attributes", 0)
    reparse = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    return bool(attributes & reparse)


class _ActivityTracker:
    def __init__(
        self, cwd: Path, prompt: str = "", extra_files: tuple[Path, ...] | list[Path] = ()
    ) -> None:
        self.cwd = Path(cwd).resolve()
        self.declared = briefs.declared_progress_path(prompt) if prompt else None
        refs: list[str] = []
        if prompt:
            for match in re.finditer(r"\b[PFQ]-\d+\b", prompt):
                ref = match.group(0).upper()
                if ref not in refs:
                    refs.append(ref)
                if len(refs) >= 8:
                    break
        self.refs = refs
        self.extra_files = [Path(path) for path in extra_files]
        self._git_root = self._find_git_root()
        self._rel_cwd = (
            os.path.relpath(self.cwd, self._git_root).replace("\\", "/")
            if self._git_root is not None
            else "."
        )
        self._git = self._git_visible()
        self._refresh_s = ACTIVITY_PATH_REFRESH_S
        self._last_scan = time.monotonic()
        self._files: dict[str, tuple[int, int]] = {}
        self._progress: dict[Path, tuple[int, int]] = {}
        self._extra: dict[Path, tuple[int, int]] = {}
        self.baseline()

    def _find_git_root(self) -> Path | None:
        for parent in (self.cwd, *self.cwd.parents):
            try:
                if (parent / ".git").exists():
                    return parent
            except OSError:
                continue
        return None

    def _git_visible(self) -> bool:
        if self._git_root is None:
            return False
        if self._rel_cwd == ".":
            return True
        try:
            completed = spawn.run(
                [
                    "git",
                    "--no-optional-locks",
                    "-C",
                    str(self._git_root),
                    "check-ignore",
                    "-q",
                    "--",
                    self._rel_cwd,
                ],
                cwd=str(self._git_root),
                capture_output=True,
                timeout=5,
                check=False,
            )
            if completed.returncode == 0:
                return False
            return completed.returncode == 1
        except Exception:
            return True

    def _git_paths(self) -> set[str] | None:
        if self._git_root is None:
            return None
        try:
            completed = spawn.run(
                [
                    "git",
                    "--no-optional-locks",
                    "-C",
                    str(self._git_root),
                    "status",
                    "--porcelain=v1",
                    "-z",
                    "--untracked-files=all",
                    "--",
                    ".",
                    ":(exclude).hx",
                    ":(exclude,glob)**/.hx/**",
                ],
                cwd=str(self.cwd),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=10,
                check=False,
            )
        except Exception:
            return None
        if completed.returncode != 0:
            return None
        paths: set[str] = set()
        tokens = completed.stdout.split("\0")
        index = 0
        while index < len(tokens):
            entry = tokens[index]
            index += 1
            if len(entry) <= 3:
                continue
            status = entry[:2]
            rel = entry[3:]
            if "R" in status or "C" in status:
                index += 1
            rel = rel.replace("\\", "/")
            if not rel or rel.startswith(".hx/") or rel == ".hx":
                continue
            prefix = "" if self._rel_cwd == "." else self._rel_cwd.rstrip("/")
            if prefix:
                if not rel.startswith(prefix + "/"):
                    continue
                rel = rel[len(prefix) + 1:]
            if rel:
                paths.add(rel)
        return paths

    def _scan_paths(self) -> set[str]:
        paths: set[str] = set()
        count = 0
        try:
            for dirpath, dirnames, filenames in os.walk(self.cwd, followlinks=False):
                kept: list[str] = []
                for name in dirnames:
                    if name in ACTIVITY_SKIP_DIRS:
                        continue
                    if _is_link_or_junction(Path(dirpath) / name):
                        continue
                    kept.append(name)
                dirnames[:] = kept
                for name in filenames:
                    full = Path(dirpath) / name
                    if _is_link_or_junction(full):
                        continue
                    try:
                        rel = os.path.relpath(full, self.cwd)
                    except ValueError:
                        continue
                    paths.add(rel)
                    count += 1
                    if count >= ACTIVITY_MAX_FILES:
                        return paths
        except OSError:
            return paths
        return paths

    def _changed_paths(self) -> set[str]:
        if self._git:
            paths = self._git_paths()
            if paths is not None:
                return paths
        return self._scan_paths()

    def _progress_files(self) -> set[Path]:
        candidates: list[Path] = [self.cwd / "PROGRESS.md"]
        if self.declared:
            declared_path = Path(self.declared)
            candidates.append(declared_path if declared_path.is_absolute() else self.cwd / declared_path)
        artifacts = self.cwd / ".artifacts"
        for ref in self.refs:
            candidates.append(artifacts / ref / "PROGRESS.md")
        try:
            if artifacts.is_dir():
                with os.scandir(artifacts) as entries:
                    for entry in entries:
                        try:
                            if entry.is_dir():
                                candidates.append(Path(entry.path) / "PROGRESS.md")
                        except OSError:
                            continue
        except OSError:
            pass
        found: set[Path] = set()
        for candidate in candidates:
            try:
                if candidate.is_file():
                    found.add(candidate)
            except OSError:
                continue
        return found

    def baseline(self) -> None:
        self._last_scan = time.monotonic()
        self._files = {}
        for rel in self._changed_paths():
            fp = _fingerprint(self.cwd / rel)
            if fp is not None:
                self._files[rel] = fp
        self._progress = {}
        for path in self._progress_files():
            fp = _fingerprint(path)
            if fp is not None:
                self._progress[path] = fp
        self._extra = {}
        for path in self.extra_files:
            fp = _fingerprint(path)
            if fp is not None:
                self._extra[path] = fp

    def poll(self) -> bool:
        changed = False
        now = time.monotonic()
        if now - self._last_scan >= self._refresh_s:
            current_paths = self._changed_paths()
            self._last_scan = now
        else:
            current_paths = set(self._files)
        keys = set(self._files) | set(current_paths)
        new_files: dict[str, tuple[int, int]] = {}
        for rel in keys:
            fp = _fingerprint(self.cwd / rel)
            previous = self._files.get(rel, _MISSING)
            if previous is _MISSING:
                if fp is not None:
                    changed = True
            elif fp != previous:
                changed = True
            if fp is not None:
                new_files[rel] = fp
        self._files = new_files
        current_progress: dict[Path, tuple[int, int]] = {}
        for path in self._progress_files():
            fp = _fingerprint(path)
            if fp is not None:
                current_progress[path] = fp
        for path in set(self._progress) | set(current_progress):
            fp = current_progress.get(path)
            previous = self._progress.get(path, _MISSING)
            if previous is _MISSING:
                if fp is not None:
                    changed = True
            elif fp != previous:
                changed = True
        self._progress = current_progress
        current_extra: dict[Path, tuple[int, int]] = {}
        for path in self.extra_files:
            fp = _fingerprint(path)
            if fp is not None:
                current_extra[path] = fp
        for path in set(self._extra) | set(current_extra):
            fp = current_extra.get(path)
            previous = self._extra.get(path, _MISSING)
            if previous is _MISSING:
                if fp is not None:
                    changed = True
            elif fp != previous:
                changed = True
        self._extra = current_extra
        return changed


def _pump_stream(stream: Any, sink: list[str], last_output: list[float]) -> None:
    try:
        while True:
            line = stream.readline()
            if not line:
                break
            sink.append(line)
            last_output[0] = time.monotonic()
    except Exception:
        return


def _join_readers(threads: list[threading.Thread], timeout: float = 2.0) -> None:
    deadline = time.monotonic() + timeout
    for thread in threads:
        thread.join(timeout=max(0.0, deadline - time.monotonic()))


def _capture_watched(
    proc: subprocess.Popen[str],
    watch: ActivityWatch,
    close_job: Callable[[], None] | None,
    tracker: _ActivityTracker,
    stop_state: dict[str, Any] | None,
) -> tuple[int | None, str, str, bool, bool]:
    out_chunks: list[str] = []
    err_chunks: list[str] = []
    output_at = [0.0]
    threads: list[threading.Thread] = []
    for stream, sink in ((proc.stdout, out_chunks), (proc.stderr, err_chunks)):
        if stream is not None:
            thread = threading.Thread(
                target=_pump_stream, args=(stream, sink, output_at), daemon=True
            )
            thread.start()
            threads.append(thread)
    started = time.monotonic()
    last_activity = started
    seen_output = started
    poll = max(0.01, min(POLL_INTERVAL_S, watch.idle_timeout / 10.0))
    reason: str | None = None
    while True:
        code = proc.poll()
        if code is not None:
            _join_readers(threads)
            return proc.returncode, "".join(out_chunks), "".join(err_chunks), False, True
        now = time.monotonic()
        if output_at[0] > seen_output:
            seen_output = output_at[0]
            last_activity = max(last_activity, seen_output)
        if tracker.poll():
            last_activity = now
        if watch.on_tick is not None:
            try:
                watch.on_tick()
            except Exception:
                pass
        if now - started >= watch.max_runtime:
            reason = "max-runtime"
            break
        if now - last_activity >= watch.idle_timeout:
            reason = "idle-timeout"
            break
        time.sleep(min(poll, max(0.001, watch.max_runtime - (time.monotonic() - started))))
    if close_job is None:
        terminated = _kill_process_tree(proc)
    else:
        try:
            close_job()
            proc.wait(timeout=PROCESS_TREE_POLL_TIMEOUT)
            terminated = True
        except (OSError, subprocess.TimeoutExpired):
            terminated = False
    _join_readers(threads, 1.0)
    if any(thread.is_alive() for thread in threads):
        for stream in (proc.stdout, proc.stderr):
            if stream is not None:
                try:
                    stream.close()
                except Exception:
                    pass
    if stop_state is not None:
        stop_state["reason"] = reason
        stop_state["idle_timeout_s"] = watch.idle_timeout
        stop_state["max_runtime_s"] = watch.max_runtime
    return proc.returncode, "".join(out_chunks), "".join(err_chunks), True, terminated


def _execute_with_activity(
    cmd: list[str],
    cwd: Path,
    max_runtime: float,
    env: dict[str, str] | None,
    watch: ActivityWatch | None,
    stop_state: dict[str, Any] | None,
) -> tuple[int | None, str, str, bool, bool]:
    if watch is None:
        return execute(cmd, cwd, max_runtime, env=env)
    try:
        parameters = inspect.signature(execute).parameters
        accepts = "activity" in parameters or any(
            parameter.kind == inspect.Parameter.VAR_KEYWORD for parameter in parameters.values()
        )
    except (TypeError, ValueError):
        accepts = False
    if accepts:
        return execute(cmd, cwd, max_runtime, env=env, activity=watch, stop_state=stop_state)
    return execute(cmd, cwd, max_runtime, env=env)


def execute(
    cmd: list[str],
    cwd: Path,
    timeout: float,
    env: dict[str, str] | None = None,
    *,
    activity: ActivityWatch | None = None,
    stop_state: dict[str, Any] | None = None,
    close_stdin: bool = False,
) -> tuple[int | None, str, str, bool, bool]:
    popen_kwargs: dict[str, Any] = {
        "cwd": str(cwd),
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "env": env,
    }
    if close_stdin and sys.platform != "win32":
        popen_kwargs["stdin"] = subprocess.DEVNULL
    tracker = (
        _ActivityTracker(cwd, activity.prompt, activity.extra_files)
        if activity is not None
        else None
    )
    try:
        if sys.platform == "win32":
            from hx import windows_job

            with windows_job.launch(cmd, **popen_kwargs) as (proc, job):
                if activity is not None and tracker is not None:
                    return _capture_watched(proc, activity, job.close, tracker, stop_state)
                return _capture_worker(proc, timeout, job.close)
        proc = spawn.Popen(cmd, start_new_session=True, **popen_kwargs)
    except OSError as exc:
        return 1, "", str(exc), False, True
    if activity is not None and tracker is not None:
        return _capture_watched(proc, activity, None, tracker, stop_state)
    return _capture_worker(proc, timeout)


def _capture_worker(
    proc: subprocess.Popen[str],
    timeout: float,
    close_job: Callable[[], None] | None = None,
) -> tuple[int | None, str, str, bool, bool]:
    try:
        out, err = proc.communicate(timeout=timeout)
        return proc.returncode, out or "", err or "", False, True
    except subprocess.TimeoutExpired:
        if close_job is None:
            terminated = _kill_process_tree(proc)
        else:
            try:
                close_job()
                proc.wait(timeout=PROCESS_TREE_POLL_TIMEOUT)
                terminated = True
            except (OSError, subprocess.TimeoutExpired):
                terminated = False
        out, err = "", ""
        if proc.stdout is not None or proc.stderr is not None:
            try:
                out, err = proc.communicate(timeout=PROCESS_TREE_DRAIN_TIMEOUT)
            except subprocess.TimeoutExpired:
                if proc.stdout is not None:
                    try:
                        proc.stdout.close()
                    except Exception:
                        pass
                if proc.stderr is not None:
                    try:
                        proc.stderr.close()
                    except Exception:
                        pass
        return proc.returncode, out or "", err or "", True, terminated


def _detect_failure(
    parsed: dict[str, Any],
    exit_code: int | None,
    timed_out: bool,
    terminated: bool,
    stop_reason: str | None = None,
    stderr: str | None = None,
) -> dict[str, Any] | None:
    for reason in parsed["error_reasons"]:
        return {"kind": classify_error_text(reason), "reason": reason[:300]}
    if parsed["permission_rejected"] is not None:
        return {
            "kind": "tool",
            "reason": f"auto-rejected permission: {parsed['permission_rejected'][:280]}",
        }
    if timed_out:
        if terminated:
            return {"kind": "tool", "reason": stop_reason or "timeout"}
        return {"kind": "tool", "reason": "termination-unconfirmed"}
    if exit_code not in (None, 0):
        if database_lock_evidence(stderr):
            detail = " ".join((stderr or "").split())[:280]
            return {"kind": "database-lock", "reason": f"opencode database lock: {detail}"}
        return {"kind": "exit", "reason": f"opencode run exited {exit_code}"}
    if parsed["has_unresolved_tool_error"]:
        return {"kind": "tool", "reason": "unresolved tool error"}
    terminal = parsed["terminal_finish_reason"]
    if terminal in TERMINAL_FINISH_REASONS and parsed["session_id"] is not None:
        return None
    if terminal == "length":
        return {"kind": "capability", "reason": "incomplete event stream"}
    return {"kind": "tool", "reason": "incomplete event stream"}


def _progress_warning(prompt: str, cwd: Path, latency: float) -> str | None:
    """Warn when a long run finished without the PROGRESS.md its brief named."""
    if latency < PROGRESS_DEADLINE_S or not briefs.long_run(prompt):
        return None
    declared = briefs.declared_progress_path(prompt)
    if declared is None:
        return None
    candidate = Path(declared)
    path = candidate if candidate.is_absolute() else Path(cwd) / candidate
    if path.is_file():
        return None
    return f"long run of {latency:.0f}s named no PROGRESS.md at {declared}"


def append_outcome(routing_log: Path, entry: dict[str, Any]) -> None:
    try:
        routing_log.parent.mkdir(parents=True, exist_ok=True)
        with open(routing_log, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
    except Exception:
        pass


def _gib_bytes(value: float) -> Decimal:
    return Decimal(str(value)) * GIB_BYTES


def _heavy_memory_failure(policy: dict[str, Any], *, prune: bool = False) -> dict[str, Any] | None:
    """Fail closed unless one more heavy local worker leaves the exact RAM floor.

    The floor is compared in bytes because 1.2 GiB is not an integral byte
    count. Both existing Devin slots and local ocrun claims contribute.
    """
    from hx.usage import free_memory_gb

    try:
        free = free_memory_gb()
    except Exception:
        free = None
    if (not isinstance(free, (int, float)) or isinstance(free, bool)
            or not math.isfinite(free) or free <= 0):
        return {
            "kind": "memory",
            "reason": "free RAM is unavailable or invalid; close a heavy seat or restore the memory reading before launching ocrun",
        }
    try:
        stage_peak = devin_mod.local_stage_peak_gib(policy)
    except ValueError as exc:
        return {"kind": "memory", "reason": f"heavy ocrun memory budget is invalid: {exc}"}
    try:
        reserved = devin_mod.reserved_local_gib(prune=prune) * GIB_BYTES
    except Exception:
        return {"kind": "memory", "reason": "heavy-seat RAM reservations are unreadable; restore the reservation reader before launching ocrun"}
    required = Decimal(HEAVY_RAM_FLOOR_BYTES) + reserved + _gib_bytes(stage_peak)
    free_bytes = Decimal(str(float(free) * GIB_BYTES))
    if free_bytes < required:
        return {
            "kind": "memory",
            "reason": (
                f"{free:.3f} GiB free RAM cannot leave 1.2 GiB after "
                f"{stage_peak:.3f} GiB for this heavy ocrun launch and "
                f"{float(reserved / GIB_BYTES):.3f} GiB reserved by active heavy seats; "
                "close a heavy seat or free memory before retrying"
            ),
        }
    return None


def _outcome_result(
    failure: dict[str, Any] | None,
    session_id: str | None,
    parsed: dict[str, Any] | None,
    latency: float,
    exit_code: int | None,
    timed_out: bool,
    terminated: bool,
    mode: str,
    run_dir: Path | None,
) -> dict[str, Any]:
    parsed = parsed or {
        "session_id": None,
        "cost": 0.0,
        "tokens": {
            "total": 0,
            "input": 0,
            "output": 0,
            "reasoning": 0,
            "cache_read": 0,
            "cache_write": 0,
        },
        "tool_calls": 0,
        "tool_errors": 0,
    }
    result: dict[str, Any] = {
        "ok": failure is None,
        "failure": failure,
        "session_id": session_id,
        "cost": round(parsed["cost"], 6),
        "tokens": parsed["tokens"],
        "tool_calls": parsed["tool_calls"],
        "tool_errors": parsed["tool_errors"],
        "latency_s": round(latency, 3),
        "mode": mode,
    }
    if exit_code is not None:
        result["exit_code"] = exit_code
    if run_dir is not None:
        result["run_dir"] = str(run_dir)
    if timed_out and not terminated:
        result["retry_safe"] = False
    return result


def _unique_run_dir(cwd: Path, title: str | None, *, isolated_db: bool = False) -> Path:
    if cwd is None:
        cwd = _repo_root()
    else:
        cwd = Path(cwd).resolve()
    base = _repo_root(cwd)
    timestamp = _utcnow().strftime("%Y%m%d-%H%M%S")
    slug = _sanitize_title(title) if title is not None else f"hx-{timestamp}"
    if title is not None and _sanitize_title(title) is None:
        raise ValueError(f"invalid title: {title}")
    candidate = base / ".hx" / "runs" / slug
    index = 1
    while (candidate.exists() or (isolated_db and opencode_db.db_path_for(cwd, candidate.name).parent.exists())) and index < 100:
        index += 1
        candidate = base / ".hx" / "runs" / f"{slug}-{index}"
    return candidate



def _team_prefix(policy: dict[str, Any]) -> str:
    from hx import usage

    prefix = str(usage.team_prefix(policy) or "")
    return prefix if prefix.endswith("-") else prefix + "-"


def _read_team_members() -> tuple[list[dict[str, Any]] | None, str | None]:
    from hx import usage

    try:
        return usage.live_members(), None
    except Exception as exc:
        return None, str(exc) or type(exc).__name__


def _idle_worker_panes(members: list[dict[str, Any]], prefix: str) -> list[dict[str, Any]]:
    idle: list[dict[str, Any]] = []
    for member in members:
        name = str(member.get("name") or "")
        role = str(member.get("role") or "")
        if not name.startswith(prefix) or not WORKER_PANE_ROLES.fullmatch(role):
            continue
        if str(member.get("status") or "") in IDLE_PANE_STATUSES:
            idle.append(member)
    return idle


def _pane_check(
    policy: dict[str, Any], pane_unfit: str | None, brief_path: str | None
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    if pane_unfit is not None:
        reason = str(pane_unfit).strip()
        if not reason:
            raise ValueError("--pane-unfit requires a non-empty reason")
        return None, {"pane_check": "bypassed", "pane_unfit": reason}
    conf = policy.get("ocrun")
    if isinstance(conf, dict) and not bool(conf.get("require_idle_pane_check", True)):
        return None, {"pane_check": "disabled"}
    members, error = _read_team_members()
    if members is None:
        return None, {
            "pane_check": "skipped",
            "pane_check_reason": error or "pane list unavailable",
        }
    prefix = _team_prefix(policy)
    idle = _idle_worker_panes(members, prefix)
    if not idle:
        return None, {"pane_check": "passed"}
    names = ", ".join(str(member.get("name") or "?") for member in idle)
    role = str(idle[0].get("role") or idle[0].get("name") or "lead")
    path = brief_path or "<path>"
    brief = f'hx say {role} "New brief: read {path} and do exactly that."'
    reason = (
        f"idle worker pane(s) on {prefix.rstrip('-')}: {names}. "
        f"Brief one instead: {brief}"
    )
    return {"kind": "pane-idle", "reason": reason}, {"pane_check": "refused"}


def _run_reserved(
    args_kw: dict[str, Any], timeout: float, launch: Callable[[], dict[str, Any]],
) -> dict[str, Any]:
    """Reserve before creating run files, release only after a confirmed stop."""
    policy = args_kw.get("policy") or {}
    try:
        with devin_mod.local_admission_lock():
            failure = _heavy_memory_failure(policy, prune=True)
            if failure is None:
                slot, owner = devin_mod.publish_ocrun_ram(devin_mod.local_stage_peak_gib(policy), timeout)
    except (OSError, ValueError, OverflowError):
        failure = {"kind": "memory", "reason": "cannot reserve RAM for this local run; check shared state and retry"}
    if failure is not None:
        result = _outcome_result(failure, None, None, 0.0, None, False, True, args_kw["mode"], None)
        result["worker"] = args_kw.get("worker", "opencode")
        result["effort"] = args_kw.get("effort")
        result.update(args_kw.get("pane_meta") or {})
        _append_outcome_entry(
            result, args_kw.get("title"), args_kw["model"], args_kw.get("variant"), Path(args_kw["cwd"]),
            args_kw.get("task_id"), args_kw.get("decision_id"), args_kw.get("routing_log"),
        )
        return result
    result = {}
    try:
        result = launch()
        return result
    finally:
        if result.get("retry_safe") is not False:
            devin_mod.release_slot(slot, owner)


def run_visible(args_kw: dict[str, Any]) -> dict[str, Any]:
    override = args_kw.get("timeout")
    timeout = (max(0.001, float(override))
               if isinstance(override, (int, float)) and not isinstance(override, bool) else 1800.0)
    return _run_reserved({**args_kw, "mode": "visible"}, timeout, lambda: _run_visible(args_kw, timeout))


def _run_visible(args_kw: dict[str, Any], timeout: float) -> dict[str, Any]:
    worker = args_kw.get("worker", "opencode")
    effort = args_kw.get("effort")
    prompt = args_kw["prompt"]
    model = args_kw["model"]
    variant = args_kw.get("variant")
    cwd: Path = Path(args_kw["cwd"]).resolve()
    title = args_kw.get("title")
    task_id = args_kw.get("task_id")
    decision_id = args_kw.get("decision_id")
    pane_meta = args_kw.get("pane_meta")

    started = time.monotonic()
    policy = args_kw.get("policy")
    if worker == "opencode" and opencode_db.isolated_enabled(policy):
        run_dir = _claim_run_dir(cwd, title, isolated_db=True)
    else:
        run_dir = _unique_run_dir(cwd, title)
    run_title = run_dir.name
    sender = _sender(worker, run_title)
    store_record, store_failure = _prepare_isolated_opencode_store(
        worker, policy, cwd, run_title, sender, run_dir
    )
    if store_failure is not None:
        result = _outcome_result(
            store_failure, None, None, time.monotonic() - started, None, False, True, "visible", run_dir
        )
        result["worker"] = worker
        result["sender"] = sender
        result["effort"] = effort
        result.update(pane_meta or {})
        _append_outcome_entry(result, run_title, model, variant, cwd, task_id, decision_id, args_kw.get("routing_log"))
        return result
    prompt = _report_prompt(prompt, sender)
    profile_name = args_kw.get("profile")
    permission_config: dict[str, Any] | None = None
    if worker == "codex":
        started_utc = _utcnow()
        sandbox = "workspace-write"
        if profile_name is not None:
            from hx import profile as profile_mod

            named = profile_mod.get(profile_name, policy)
            if named is None:
                raise ValueError(f"unknown profile {profile_name}")
            if named.get("lead_only"):
                raise ValueError(f"profile {profile_name} is lead-only")
            sandbox = profile_mod.render("codex", named)["sandbox"]
        files = write_codex_run_script(run_dir, prompt, model, effort, run_title, cwd, sandbox=sandbox)
    else:
        started_utc = None
        rendered = _permission_config(worker, profile_name, cwd, policy)
        env_vars: dict[str, str] = {}
        if rendered is not None:
            config_path, permission_config = rendered
            env_vars["OPENCODE_CONFIG"] = str(config_path)
        if store_record is not None:
            env_vars["OPENCODE_DB"] = store_record["db_path"]
        files = write_run_script(
            run_dir, prompt, model, variant, run_title, cwd, env_vars=env_vars or None
        )

    if not launch_visible(files["script"]):
        result = _outcome_result(
            {"kind": "tool", "reason": "failed to launch visible window"},
            None,
            None,
            time.monotonic() - started,
            None,
            False,
            True,
            "visible",
            run_dir,
        )
        result["worker"] = worker
        result["sender"] = sender
        result["effort"] = effort
        result["permission_config"] = permission_config
        result.update(pane_meta or {})
        _attach_isolated_store(result, store_record)
        _append_outcome_entry(
            result,
            run_dir.name,
            model,
            variant,
            cwd,
            task_id,
            decision_id,
            args_kw.get("routing_log"),
        )
        return result

    finished = wait_for_done(files["done"], timeout)
    latency = time.monotonic() - started
    exit_code: int | None = None
    database_lock = False
    if finished:
        try:
            done = json.loads(files["done"].read_text(encoding="utf-8-sig"))
            exit_code = int(done["exit_code"])
            database_lock = done.get("database_lock") is True
        except Exception:
            exit_code = None

    timed_out = not finished
    if worker == "codex":
        result = _finish_codex_visible(
            files,
            run_dir,
            cwd,
            started_utc,
            exit_code,
            timed_out,
            latency,
            worker,
        )
    else:
        result = _finish_opencode_visible(
            files,
            run_dir,
            cwd,
            exit_code,
            timed_out,
            latency,
            worker,
            run_title,
            opencode_db_path=store_record["db_path"] if store_record is not None else None,
            database_lock=database_lock,
        )
    result["worker"] = worker
    result["sender"] = sender
    _attach_isolated_store(result, store_record)
    _save_report(result, result.get("final_message", ""), sender, run_dir)
    result["effort"] = effort
    result["permission_config"] = permission_config
    result.update(pane_meta or {})
    _append_outcome_entry(
        result,
        run_title,
        model,
        variant,
        cwd,
        task_id,
        decision_id,
        args_kw.get("routing_log"),
    )
    return result


def _finish_codex_visible(
    files: dict[str, Path],
    run_dir: Path,
    cwd: Path,
    started_utc: datetime.datetime,
    exit_code: int | None,
    timed_out: bool,
    latency: float,
    worker: str,
) -> dict[str, Any]:
    rollout_path, meta = find_codex_rollout(cwd, started_utc)
    parsed = parse_codex_rollout(rollout_path) if rollout_path else None
    error_texts = (parsed or {}).get("error_texts") or []
    last_text = ""
    if timed_out:
        failure = {"kind": "tool", "reason": "termination-unconfirmed"}
    else:
        last_file = files.get("last")
        if last_file and last_file.exists():
            last_text = last_file.read_text(encoding="utf-8", errors="replace")
        if parsed is None:
            failure = {"kind": "tool", "reason": "no codex rollout matching the run cwd"}
        else:
            failure = _detect_codex_failure(exit_code, last_text, error_texts, False)
    parsed = parsed or _blank_parsed()
    result = _outcome_result(
        failure,
        (parsed or {}).get("session_id"),
        parsed,
        latency,
        exit_code,
        timed_out,
        not timed_out,
        "visible",
        run_dir,
    )
    result["worker"] = worker
    result["final_message"] = last_text
    return result


def _finish_opencode_visible(
    files: dict[str, Path],
    run_dir: Path,
    cwd: Path,
    exit_code: int | None,
    timed_out: bool,
    latency: float,
    worker: str,
    run_title: str,
    opencode_db_path: str | None = None,
    database_lock: bool = False,
) -> dict[str, Any]:
    query_env = opencode_db.child_env(opencode_db_path) if opencode_db_path else None
    session_id = find_session_by_title(run_title, cwd=cwd, env=query_env)
    if session_id is None:
        parsed = None
        if timed_out:
            failure = {"kind": "tool", "reason": "termination-unconfirmed"}
        else:
            failure = {"kind": "tool", "reason": f"no session named {run_title}"}
    else:
        payload, export_error = export_session_text(session_id, env=query_env)
        if payload:
            parsed = parse_export(payload)
        failure = _detect_failure(parsed or _blank_parsed(), exit_code, timed_out, not timed_out)
        if payload is None:
            failure = failure or {"kind": "tool", "reason": f"export failed: {export_error}"}
    if exit_code not in (None, 0) and database_lock:
        failure = {"kind": "database-lock", "reason": "OpenCode database lock reported by the process"}
    result = _outcome_result(
        failure,
        session_id,
        parsed,
        latency,
        exit_code,
        timed_out,
        not timed_out,
        "visible",
        run_dir,
    )
    result["worker"] = worker
    result["final_message"] = (parsed or {}).get("final_message", "")
    return result


def _blank_parsed() -> dict[str, Any]:
    return parse_events("")


def _append_outcome_entry(
    result: dict[str, Any],
    title: str | None,
    model: str,
    variant: str | None,
    cwd: Path,
    task_id: str | None,
    decision_id: str | None,
    routing_log: Path | None = None,
) -> None:
    entry = {
        "kind": "outcome",
        "sender": result.get("sender"),
        "decision_id": decision_id,
        "task_id": task_id,
        "ts": _utcnow().isoformat(),
        "title": title,
        "model": model,
        "variant": variant,
        "cwd": str(cwd),
        "ok": result["ok"],
        "failure": result["failure"],
        "cost": result["cost"],
        "tokens": result["tokens"],
        "tool_calls": result["tool_calls"],
        "tool_errors": result["tool_errors"],
        "latency_s": result["latency_s"],
        "exit_code": result.get("exit_code"),
        "session_id": result["session_id"],
        "mode": result["mode"],
        "worker": result.get("worker", "opencode"),
        "effort": result.get("effort"),
    }
    for key in ("provider", "models_seen", "permission_config",
                "pane_check", "pane_unfit", "pane_check_reason",
                "route", "repo", "branch", "commit", "acus", "warning", "test_summary",
                "opencode_db", "opencode_db_record", "opencode_db_record_error"):
        if key in result:
            entry[key] = result[key]
    append_outcome(routing_log or default_routing_log(cwd), entry)


DEVIN_PREAMBLE = """You are a Devin worker started by hx for the Herdr team lead. Rules for this run:
- Work only inside {cwd}. Do not commit, push, switch branches or reset; the lead reviews and commits.
- Never hand off to Devin Cloud. Use Questlog only when this brief asks for it. Its Review screen is for things the creator must check or decide; never set an item done without the brief saying so, and then use the set_status review field (kind: check, decide or do) for the request -- never write review instructions into notes or comments.
- Run the tests the brief names (or the obvious focused ones) before you finish.
- {background_rule}
- End with a final message: files changed, tests run with their results, and anything left unfinished.

Brief:
"""


def write_devin_run_script(
    run_dir: Path,
    cmd: list[str],
    title: str,
    cwd: Path,
    banner: str,
    files: dict[str, Path],
) -> Path:
    """run.ps1 for a visible Devin window.

    Written with a BOM: Windows PowerShell 5.1 reads a BOM-less script as
    ANSI, which garbles non-ASCII paths. A missing cwd stops the script with
    an error in done.json instead of running Devin somewhere else.
    """

    def _ps(text: str) -> str:
        return "'" + text.replace("'", "''") + "'"

    done = _ps(str(run_dir / VISIBLE_DONE_FILE))
    script = "\n".join(
        [
            "$host.ui.RawUI.WindowTitle = %s" % _ps(title),
            "clear-host",
            *_identity_script(_sender("devin", title)),
            "$PID | Set-Content -Encoding ascii %s" % _ps(str(files["pid"])),
            "try { Set-Location -LiteralPath %s -ErrorAction Stop } catch {" % _ps(str(cwd)),
            "  @{ exit_code = -1; error = 'cannot enter the run directory' } | ConvertTo-Json | Set-Content -Encoding utf8 %s" % done,
            "  Write-Host %s; return" % VISIBLE_DONE_MARKER,
            "}",
            *("Remove-Item %s -ErrorAction SilentlyContinue" % _ps("Env:" + key) for key in devin_mod.scrubbed_env_names()),
            "Write-Host %s" % _ps(banner),
            "& %s" % " ".join(_ps(part) for part in cmd),
            "$code = $LASTEXITCODE",
            "@{ exit_code = $code } | ConvertTo-Json | Set-Content -Encoding utf8 %s" % done,
            "Write-Host %s" % VISIBLE_DONE_MARKER,
        ]
    )
    script_path = run_dir / VISIBLE_RUN_SCRIPT
    script_path.write_text(script, encoding="utf-8-sig")
    return script_path


DEVIN_START_TIMEOUT_S = 60.0


def _wait_devin_visible(
    done_path: Path,
    pid_path: Path,
    timeout: float,
    start_timeout: float = DEVIN_START_TIMEOUT_S,
    *,
    cwd: Path | None = None,
    prompt: str = "",
    idle_timeout: float | None = None,
    max_runtime: float | None = None,
    on_tick: Callable[[], None] | None = None,
    stop_state: dict[str, Any] | None = None,
) -> tuple[bool, bool, bool]:
    """Wait for done.json. Returns (finished, timed_out, terminated).

    Closing the window cancels the run: its PowerShell pid disappears before
    done.json is written. On timeout the window's process tree is killed. A
    window that never writes its pid within ``start_timeout`` did not start.
    With cwd, idle_timeout and max_runtime it watches cwd files, PROGRESS.md
    and calls on_tick while the run is alive.
    """
    started = time.monotonic()
    watched = cwd is not None and idle_timeout is not None and max_runtime is not None
    tracker = _ActivityTracker(cwd, prompt) if watched and cwd is not None else None
    deadline = started + (float(max_runtime) if watched and max_runtime is not None else timeout)
    last_activity = started
    poll = (
        max(0.01, min(POLL_INTERVAL_S, float(idle_timeout) / 10.0))
        if watched and idle_timeout is not None
        else POLL_INTERVAL_S
    )
    while True:
        if done_path.exists():
            return True, False, True
        pid = _read_pid(pid_path)
        if pid is None and time.monotonic() - started >= start_timeout:
            return False, False, True
        if pid is not None and not devin_mod.pid_alive(pid):
            return done_path.exists(), False, True
        now = time.monotonic()
        if tracker is not None and tracker.poll():
            last_activity = now
        if on_tick is not None:
            try:
                on_tick()
            except Exception:
                pass
        reason: str | None = None
        if now >= deadline:
            reason = "max-runtime" if watched else None
        elif watched and idle_timeout is not None and now - last_activity >= float(idle_timeout):
            reason = "idle-timeout"
        if reason is not None:
            if stop_state is not None:
                stop_state["reason"] = reason
            if pid is None:
                return False, True, False
            return False, True, devin_mod.kill_tree(pid)
        time.sleep(poll)


def _read_pid(pid_path: Path) -> int | None:
    try:
        return int(pid_path.read_text(encoding="utf-8-sig").strip())
    except (OSError, ValueError):
        return None


def _git_dirty_files(cwd: Path) -> set[str]:
    try:
        out = spawn.run(
            ["git", "status", "--porcelain", "--untracked-files=all"],
            cwd=str(cwd),
            capture_output=True,
            timeout=30,
            encoding="utf-8",
            errors="replace",
        ).stdout
    except Exception:
        return set()
    return {line[3:] for line in out.splitlines() if len(line) > 3 and not line[3:].startswith(".hx/")}


def _fingerprints(cwd: Path, rel_paths: set[str]) -> dict[str, tuple[int, int] | None]:
    fingerprints: dict[str, tuple[int, int] | None] = {}
    for rel in rel_paths:
        try:
            stat = (cwd / rel).stat()
            fingerprints[rel] = (stat.st_size, stat.st_mtime_ns)
        except OSError:
            fingerprints[rel] = None
    return fingerprints


def _claim_run_dir(cwd: Path, title: str | None, *, isolated_db: bool = False) -> Path:
    for _ in range(100):
        candidate = _unique_run_dir(cwd, title, isolated_db=isolated_db)
        if isolated_db and opencode_db.db_path_for(cwd, candidate.name).parent.exists():
            continue
        try:
            candidate.mkdir(parents=True)
            return candidate
        except FileExistsError:
            continue
    raise RuntimeError(f"no free run directory for {title}")


def run_devin(
    prompt: str,
    model: str,
    cwd: Path,
    timeout: float | None = None,
    title: str | None = None,
    routing_log: Path | None = None,
    task_id: str | None = None,
    decision_id: str | None = None,
    mode: str = "headless",
    policy: dict[str, Any] | None = None,
    models_lister=None,
    profile: str | None = None,
    pane_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    from hx.usage import load_policy

    policy = policy if policy is not None else load_policy()
    cwd = Path(cwd).resolve()
    started = time.monotonic()
    idle_timeout_s, max_runtime_s = activity_limits(policy, timeout)
    run_dir = _claim_run_dir(cwd, title)
    run_title = run_dir.name
    sender = _sender("devin", run_title)
    prompt = _report_prompt(prompt, sender)
    effort = model.rsplit("-", 1)[-1]

    def _finish(failure, parsed=None, exit_code=None, timed_out=False, terminated=True, extra=None):
        stats = {
            "cost": 0.0,
            "tokens": (parsed or {}).get("tokens") or _blank_parsed()["tokens"],
            "tool_calls": (parsed or {}).get("tool_calls", 0),
            "tool_errors": len((parsed or {}).get("rejected") or []),
        }
        result = _outcome_result(
            failure,
            (parsed or {}).get("session_id"),
            stats,
            time.monotonic() - started,
            exit_code,
            timed_out,
            terminated,
            mode,
            run_dir,
        )
        result.update(
            {
                "worker": "devin",
                "sender": sender,
                "provider": devin_mod.PROVIDER,
                "model": model,
                "effort": effort,
                "models_seen": (parsed or {}).get("models", []),
            }
        )
        result.update(extra or {})
        result.update(pane_meta or {})
        _append_outcome_entry(result, run_title, model, None, cwd, task_id, decision_id, routing_log)
        return result

    lister = models_lister or devin_mod.list_models
    failure = devin_mod.preflight(policy, model, models_lister=lister)
    if failure:
        return _finish(failure)

    conf = devin_mod.settings(policy)
    permission_mode = conf.get("permission_mode", "accept-edits")
    slot_info = devin_mod.new_slot_info(cwd, run_title, model)
    try:
        slot_info["stage_peak_gb"] = devin_mod.local_stage_peak_gib(policy)
    except ValueError as exc:
        return _finish({"kind": "policy", "reason": str(exc)})
    try:
        slot = devin_mod.acquire_slot(int(conf.get("max_concurrent", 1)), idle_timeout_s, slot_info)
    except devin_mod.LocalMemoryRefusal as exc:
        return _finish({"kind": "busy", "reason": str(exc)})
    if slot is None:
        busy = {"kind": "busy", "reason": f"all {conf.get('max_concurrent', 1)} devin run slots are in use"}
        return _finish(busy)

    dirty_before = _git_dirty_files(cwd)
    prints_before = _fingerprints(cwd, dirty_before)
    output = ""
    exit_code: int | None = None
    timed_out, terminated = False, True
    stop_state: dict[str, Any] = {}
    renew_interval = max(0.01, min(60.0, idle_timeout_s / 3.0))
    last_renew = [time.monotonic()]

    def renew_lease() -> None:
        now = time.monotonic()
        if now - last_renew[0] >= renew_interval:
            if devin_mod.renew_slot(slot, slot_info["id"], idle_timeout_s):
                last_renew[0] = now

    try:
        files = devin_mod.prepare_run(run_dir, DEVIN_PREAMBLE.format(cwd=cwd, background_rule=BACKGROUND_RULE) + prompt, policy, profile=profile)
        cmd = devin_mod.build_command(
            devin_mod.devin_bin(policy), model, files["prompt"], files["config"], files["export"], permission_mode
        )
        if mode == "visible":
            banner = f"hx devin worker | provider {devin_mod.PROVIDER} | model {model} | effort {effort}"
            script = write_devin_run_script(run_dir, cmd, run_title, cwd, banner, files)
            if not launch_visible(script):
                return _finish({"kind": "tool", "reason": "failed to launch visible window"})
            done_path = run_dir / VISIBLE_DONE_FILE
            finished, timed_out, terminated = _wait_devin_visible(
                done_path,
                files["pid"],
                max_runtime_s,
                cwd=cwd,
                prompt=prompt,
                idle_timeout=idle_timeout_s,
                max_runtime=max_runtime_s,
                on_tick=renew_lease,
                stop_state=stop_state,
            )
            if finished:
                try:
                    done = json.loads(done_path.read_text(encoding="utf-8-sig"))
                    exit_code = int(done["exit_code"])
                except Exception:
                    done = {}
                if done.get("error"):
                    return _finish({"kind": "tool", "reason": done["error"]}, exit_code=exit_code)
            elif not timed_out:
                reason = "worker window closed before the run finished" if _read_pid(files["pid"]) else (
                    "worker window did not start"
                )
                return _finish({"kind": "cancelled" if _read_pid(files["pid"]) else "tool", "reason": reason})
        else:
            watch = ActivityWatch(
                idle_timeout=idle_timeout_s,
                max_runtime=max_runtime_s,
                prompt=prompt,
                on_tick=renew_lease,
                extra_files=(files["export"],),
            )
            exit_code, out, err, timed_out, terminated = _execute_with_activity(
                cmd,
                cwd,
                max_runtime_s,
                env=_one_off_env(sender, devin_mod.run_env()),
                watch=watch,
                stop_state=stop_state,
            )
            output = (out or "") + "\n" + (err or "")
    except Exception as exc:
        return _finish({"kind": "tool", "reason": f"devin run failed: {exc}"})
    finally:
        # A run whose kill was not confirmed may still be working: keep its
        if terminated:
            devin_mod.release_slot(slot, slot_info["id"])

    parsed = devin_mod.parse_export(files["export"])
    failure = devin_mod.detect_failure(
        parsed,
        model,
        exit_code,
        timed_out,
        terminated,
        output_text=output,
        classify=classify_error_text,
        expected_mode=permission_mode,
        stop_reason=stop_state.get("reason"),
    )
    devin_mod.record_error(failure or {}, model)
    final_message = _report_text((parsed or {}).get("final_message") or "", sender)
    final_path = run_dir / "final.md"
    try:
        final_path.write_text(final_message, encoding="utf-8")
    except OSError:
        pass
    dirty_after = _git_dirty_files(cwd)
    extra = {
        "final_message": final_message[:4000],
        "final_message_file": str(final_path),
        "changed_files": sorted(
            (dirty_after - dirty_before)
            | {rel for rel, fp in _fingerprints(cwd, dirty_before & dirty_after).items() if fp != prints_before.get(rel)}
        ),
        "dirty_before": sorted(dirty_before),
        "export": str(files["export"]),
        "promo_ends_at": devin_mod.promo_status(policy)["ends_at"],
    }
    return _finish(failure, parsed, exit_code, timed_out, terminated, extra)


def run_devin_cloud(
    prompt: str,
    model: str,
    repo: str,
    cwd: Path,
    timeout: float | None = None,
    title: str | None = None,
    routing_log: Path | None = None,
    task_id: str | None = None,
    decision_id: str | None = None,
    policy: dict[str, Any] | None = None,
    pane_meta: dict[str, Any] | None = None,
    now: datetime.datetime | None = None,
    dry_run: bool = False,
    queued_job: tuple[Path, str] | None = None,
) -> dict[str, Any]:
    from hx import cloud as queue
    from hx.usage import load_policy

    policy = policy if policy is not None else load_policy()
    fixed_time = now
    now = now or _utcnow()
    cwd = Path(cwd).resolve()
    started = time.monotonic()
    digest = hashlib.sha256(prompt.encode("utf-8")).hexdigest()[:12]
    slug = _sanitize_title(task_id or "") or _sanitize_title(title or "") or f"brief-{digest}"
    bin_path = devin_mod.devin_bin(policy)
    metadata = {
        "worker": "devin", "provider": devin_mod.PROVIDER, "route": devin_mod.CLOUD_ROUTE,
        "repo": repo, "model": model, "effort": model.rsplit("-", 1)[-1], **(pane_meta or {}),
    }
    if dry_run and bin_path is not None:
        command = devin_mod.build_cloud_command(bin_path, model, prompt, repo, f"cloud/{slug}")
        return {
            **metadata, "ok": True, "failure": None, "mode": "cloud", "dry_run": True,
            "command": command, "command_line": subprocess.list2cmdline(command), "prompt": command[-1],
        }

    parsed = None
    run_dir = None
    exit_code = None
    timed_out, terminated = False, True
    details: dict[str, Any] = {}

    def finish(failure: dict[str, Any] | None) -> dict[str, Any]:
        outcome = _outcome_result(
            failure, (parsed or {}).get("session_id"), None, time.monotonic() - started,
            exit_code, timed_out, terminated, "cloud", run_dir,
        )
        outcome.update(metadata)
        outcome.update(parsed or {})
        outcome.update(details)
        if not dry_run:
            _append_outcome_entry(outcome, title, model, None, cwd, task_id, decision_id, routing_log)
        return outcome

    reason = devin_mod.cloud_refusal(policy, model, now)
    if reason:
        return finish({"kind": "policy", "reason": reason})
    if bin_path is None:
        return finish({"kind": "tool", "reason": "devin CLI not found (policy.devin.bin)"})
    cloud = devin_mod.cloud_settings(policy)
    cap = cloud.get("max_concurrent", 4)
    if type(cap) is not int or cap < 1:
        return finish({"kind": "policy", "reason": "policy.devin.cloud.max_concurrent must be a positive integer"})
    _, max_runtime = activity_limits(policy, timeout)
    run_dir = _claim_run_dir(cwd, title)
    sender = _sender("devin-cloud", run_dir.name)
    metadata["sender"] = sender
    slot_info = devin_mod.new_slot_info(cwd, run_dir.name, model)
    slot_id = slot_info["id"]
    reservation = None
    if queued_job:
        cap, _ = queue.targets(policy)
        path, reservation = queued_job
        slot_info["queued"] = str(path)
    try:
        slot = devin_mod.acquire_cloud_slot(cap, max_runtime, slot_info, now=now, reservation=reservation)
    except OSError as exc:
        return finish({"kind": "busy", "reason": f"cannot reserve cloud slot: {exc}"})
    if slot is None:
        return finish({"kind": "busy", "reason": f"all {cap} devin cloud run slots are in use"})

    should_refill = False
    release = True
    try:
        with devin_mod.cloud_metering(slot.parent, slot_id, cloud.get("allow_metered") is True) as record:
            command = devin_mod.build_cloud_command(bin_path, model, prompt, repo, f"cloud/{slug}")
            (run_dir / "prompt.md").write_text(command[-1], encoding="utf-8")
            if queued_job:
                archive = path.parent / "started" / path.name
                archive.parent.mkdir(parents=True, exist_ok=True)
                if archive.exists():
                    return finish({"kind": "policy", "reason": f"{path.name} already started"})
            reason = devin_mod.cloud_refusal(policy, model, fixed_time or _utcnow())
            if reason:
                return finish({"kind": "policy", "reason": reason})
            should_refill = True
            release = False
            exit_code, out, err, timed_out, terminated = execute(
                command, cwd, max_runtime, env=_one_off_env(sender, devin_mod.run_env()),
            )
            output = "\n".join(filter(None, (out, err)))
            parsed = devin_mod.parse_cloud_result(output)
            acus = (parsed or {}).get("acus")
            if acus is not None and acus > 0:
                record(acus)
                details["warning"] = (
                    f"Devin Cloud reported metered usage ({acus} ACUs). "
                    "New cloud runs require policy.devin.cloud.allow_metered."
                )
            diagnostics = output if exit_code != 0 or parsed is None else err or ""
            quota = re.search(r"\b(out_of_quota|billing_restricted)\b", diagnostics, re.IGNORECASE)
            if quota:
                should_refill = False
                devin_mod.record_cloud_quota(policy, quota[0].lower(), fixed_time or _utcnow())
                release = terminated and not timed_out
            else:
                if queued_job:
                    path.rename(archive)
                release = terminated and not timed_out and exit_code == 0 and parsed is not None
    except devin_mod.CloudMeteringBlocked as exc:
        return finish({"kind": "policy", "reason": str(exc)})
    except Exception as exc:
        if not release:
            details["retry_safe"] = False
        return finish({"kind": "tool", "reason": f"Devin Cloud run failed: {exc}"})
    finally:
        if release:
            devin_mod.release_slot(slot, slot_id)
        if should_refill:
            try:
                refill = queue.fill(root=cwd, now=fixed_time or _utcnow())
                if refill["refusal"]:
                    details["refill_refusal"] = refill["refusal"]
            except Exception as exc:
                details["refill_refusal"] = str(exc)

    if not release:
        details["retry_safe"] = False
    if timed_out:
        failure = {"kind": "tool", "reason": "timeout" if terminated else "termination-unconfirmed"}
    elif quota:
        failure = {"kind": "quota", "reason": quota[0].lower()}
    elif exit_code != 0:
        reason = output.strip()
        failure = ({"kind": "quota", "reason": reason[:300]} if classify_error_text(reason) == "quota"
                   else {"kind": "exit", "reason": f"devin exited {exit_code}"})
    elif parsed is None:
        failure = {"kind": "tool", "reason": "missing CLOUD-RESULT block in output"}
    else:
        failure = None

    final_message = _report_text((out or output).strip(), sender)
    final_path = run_dir / "final.md"
    try:
        final_path.write_text(final_message, encoding="utf-8")
    except OSError:
        pass
    details.update(final_message=final_message[:4000], final_message_file=str(final_path))
    return finish(failure)


def resolve_mode(visible: bool, worker: str = "opencode") -> str:
    """CLI-level mode choice: headless unless asked (creator, 21 Nov 2026: the
    visible windows were popping up "every once in a while"). Codex exec has no
    headless path here, so it stays visible."""
    return "visible" if visible or worker == "codex" else "headless"


def _permission_config(
    worker: str, profile: str | None, cwd: Path, policy: dict[str, Any] | None
) -> tuple[Path, dict[str, Any]] | None:
    """Render the OpenCode permission config for this run and describe it.

    Every OpenCode run gets one: without a profile the baseline keeps the
    shared skill and agent roots readable, which the default config asks
    about (F09/F10). A missing, malformed or lead-only profile raises: a
    named profile that cannot render a boundary is never a silent fallback.
    The provenance carries only the path, hash and profile name, never config
    content.
    """
    if worker != "opencode":
        return None
    from hx import profile as profile_mod

    if profile is None:
        block = profile_mod.render_opencode_baseline()
        name = "opencode-baseline.jsonc"
    else:
        named = profile_mod.get(profile, policy)
        if named is None:
            raise ValueError(f"unknown profile {profile}")
        if named.get("lead_only"):
            raise ValueError(f"profile {profile} is lead-only")
        error = profile_mod.validate(named)
        if error:
            raise ValueError(error)
        block = profile_mod.render("opencode", named)
        name = f"opencode-{profile}.jsonc"
    target = Path(cwd) / ".hx" / "profiles" / name
    target.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(block, indent=2) + "\n"
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_bytes(text.encode("utf-8"))
    os.replace(tmp, target)
    provenance = {
        "path": str(target),
        "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "profile": profile or "baseline",
    }
    return target, provenance


def _permission_env(
    worker: str, profile: str | None, cwd: Path, policy: dict[str, Any] | None
) -> tuple[dict[str, str] | None, dict[str, Any] | None]:
    rendered = _permission_config(worker, profile, cwd, policy)
    if rendered is None:
        return None, None
    config_path, provenance = rendered
    env = dict(os.environ)
    env["OPENCODE_CONFIG"] = str(config_path)
    return env, provenance


def run(
    prompt: str,
    model: str,
    variant: str | None = None,
    cwd: Path | None = None,
    timeout: float | None = None,
    title: str | None = None,
    routing_log: Path | None = None,
    task_id: str | None = None,
    decision_id: str | None = None,
    mode: str | None = None,
    worker: str = "opencode",
    effort: str | None = None,
    allow_preflight_risk: bool = False,
    policy: dict[str, Any] | None = None,
    profile: str | None = None,
    pane_unfit: str | None = None,
    brief_path: str | None = None,
    dry_run: bool = False,
    cloud: bool = False,
    repo: str | None = None,
) -> dict[str, Any]:
    if cloud:
        if worker != "devin":
            raise ValueError("--cloud requires worker='devin'")
        if not repo or not str(repo).strip():
            raise ValueError("--cloud requires repo")
    if cwd is None:
        cwd = _repo_root()
    if policy is None:
        from hx.usage import load_policy

        policy = load_policy()
    refusal, pane_meta = _pane_check(policy, pane_unfit, brief_path)
    if refusal is not None:
        result = _outcome_result(
            refusal, None, None, 0.0, None, False, True, "cloud" if cloud else (mode or "headless"), None)
        result.update(pane_meta)
        result["worker"] = worker
        result["effort"] = effort
        _append_outcome_entry(
            result, title, model, variant, Path(cwd), task_id, decision_id, routing_log)
        return result
    if dry_run and not cloud:
        result: dict[str, Any] = {
            "ok": True,
            "failure": None,
            "dry_run": True,
            "mode": mode or "headless",
            "worker": worker,
            "effort": effort,
        }
        result.update(pane_meta)
        return result
    findings: list[dict[str, Any]] = []
    if profile is not None:
        from hx import profile as profile_mod

        named = profile_mod.get(profile, policy)
        if named is None:
            findings.append({"kind": "profile", "command": profile, "rule": f"unknown profile {profile}", "line": 0})
        elif named.get("lead_only"):
            findings.append({"kind": "profile", "command": profile, "rule": f"profile {profile} is lead-only", "line": 0})
        elif (error := profile_mod.validate(named)) is not None:
            findings.append({"kind": "profile", "command": profile, "rule": error, "line": 0})
        elif cloud:
            findings.append({"kind": "profile", "command": profile,
                             "rule": "Devin Cloud cannot apply a local execution profile", "line": 0})
    if not cloud and not findings and not allow_preflight_risk:
        findings = capability.prompt_findings(worker, prompt, Path(cwd), policy, profile_name=profile, one_off=True)
    if findings:
        reason = capability.format_refusal(worker, findings)
        result = _outcome_result(
            {"kind": "admission", "reason": reason},
            None,
            None,
            0.0,
            None,
            False,
            True,
            mode or "headless",
            None,
        )
        result["worker"] = worker
        result["effort"] = effort
        result["failure"]["findings"] = findings
        _append_outcome_entry(
            result, title, model, variant, Path(cwd), task_id, decision_id, routing_log
        )
        return result
    if not cloud and worker == "devin":
        memory_failure = _heavy_memory_failure(policy)
        if memory_failure is not None:
            result = _outcome_result(
                memory_failure, None, None, 0.0, None, False, True, mode or "headless", None)
            result["worker"] = worker
            result["effort"] = effort
            result.update(pane_meta)
            _append_outcome_entry(
                result, title, model, variant, Path(cwd), task_id, decision_id, routing_log)
            return result
    if cloud:
        return run_devin_cloud(
            prompt,
            model,
            repo=str(repo).strip(),
            cwd=Path(cwd),
            timeout=timeout,
            title=title,
            routing_log=routing_log,
            task_id=task_id,
            decision_id=decision_id,
            policy=policy,
            pane_meta=pane_meta,
            dry_run=dry_run,
        )
    if worker == "devin":
        return run_devin(
            prompt,
            model,
            cwd=Path(cwd),
            timeout=timeout,
            title=title,
            routing_log=routing_log,
            task_id=task_id,
            decision_id=decision_id,
            mode=mode or "headless",
            policy=policy,
            profile=profile,
            pane_meta=pane_meta,
        )
    local = dict(
        prompt=prompt, model=model, variant=variant, cwd=cwd, timeout=timeout, title=title,
        routing_log=routing_log, task_id=task_id, decision_id=decision_id, worker=worker,
        effort=effort, profile=profile, policy=policy, pane_meta=pane_meta, mode=mode or "headless",
    )
    if mode == "visible":
        return run_visible(local)
    if worker != "opencode":
        raise ValueError(f"worker {worker} supports visible mode only")
    idle_timeout_s, max_runtime_s = activity_limits(policy, timeout)
    return _run_reserved(local, max_runtime_s, lambda: _run_headless(local, idle_timeout_s, max_runtime_s))


def _run_headless(
    args_kw: dict[str, Any], idle_timeout_s: float, max_runtime_s: float,
) -> dict[str, Any]:
    worker = args_kw["worker"]
    model, variant, title = args_kw["model"], args_kw["variant"], args_kw["title"]
    routing_log, task_id, decision_id = args_kw["routing_log"], args_kw["task_id"], args_kw["decision_id"]
    prompt, policy, profile = args_kw["prompt"], args_kw["policy"], args_kw["profile"]
    pane_meta = args_kw["pane_meta"]
    # OpenCode resolves --dir and OPENCODE_CONFIG after the child changes cwd.
    cwd = Path(args_kw["cwd"]).resolve()
    started = time.monotonic()
    run_dir = _claim_run_dir(Path(cwd), title, isolated_db=opencode_db.isolated_enabled(policy))
    run_title = run_dir.name
    sender = _sender(worker, run_title)
    store_record, store_failure = _prepare_isolated_opencode_store(
        worker, policy, cwd, run_title, sender, run_dir
    )
    if store_failure is not None:
        result = _outcome_result(
            store_failure, None, None, time.monotonic() - started, None, False, True, "headless", run_dir
        )
        result["worker"] = worker
        result["sender"] = sender
        result.update(pane_meta or {})
        _append_outcome_entry(result, title, model, variant, cwd, task_id, decision_id, routing_log)
        return result
    prompt = _report_prompt(prompt, sender)
    cmd = build_command(prompt, model, variant, cwd, title)
    env, permission_config = _permission_env(worker, profile, cwd, policy)
    if store_record is not None:
        env = opencode_db.child_env(store_record["db_path"], env)
    watch = ActivityWatch(
        idle_timeout=idle_timeout_s,
        max_runtime=max_runtime_s,
        prompt=prompt,
    )
    stop_state: dict[str, Any] = {}
    execute_result = _execute_with_activity(
        cmd,
        cwd,
        max_runtime_s,
        env=_one_off_env(sender, env),
        watch=watch,
        stop_state=stop_state,
    )
    if len(execute_result) == 4:
        exit_code, out, _err, timed_out = execute_result
        terminated = True
    else:
        exit_code, out, _err, timed_out, terminated = execute_result
    latency = time.monotonic() - started

    parsed = parse_events(out)
    failure = _detect_failure(
        parsed, exit_code, timed_out, terminated, stop_reason=stop_state.get("reason"), stderr=_err
    )

    result: dict[str, Any] = {
        "ok": failure is None,
        "failure": failure,
        "session_id": parsed["session_id"],
        "cost": round(parsed["cost"], 6),
        "tokens": parsed["tokens"],
        "tool_calls": parsed["tool_calls"],
        "tool_errors": parsed["tool_errors"],
        "latency_s": round(latency, 3),
        "mode": "headless",
        "worker": "opencode",
        "sender": sender,
        "permission_config": permission_config,
        "run_dir": str(run_dir),
    }
    result.update(pane_meta or {})
    _save_report(result, parsed.get("final_message", ""), sender, run_dir)

    progress_warning = _progress_warning(prompt, cwd, latency)
    if progress_warning is not None:
        result["progress_warning"] = progress_warning

    if timed_out and not terminated:
        result["retry_safe"] = False

    _attach_isolated_store(result, store_record)

    entry = {
        "kind": "outcome",
        "sender": sender,
        "decision_id": decision_id,
        "task_id": task_id,
        "ts": _utcnow().isoformat(),
        "title": title,
        "model": model,
        "variant": variant,
        "cwd": str(cwd),
        "ok": result["ok"],
        "failure": failure,
        "cost": result["cost"],
        "tokens": result["tokens"],
        "tool_calls": result["tool_calls"],
        "tool_errors": result["tool_errors"],
        "latency_s": result["latency_s"],
        "exit_code": exit_code,
        "session_id": result["session_id"],
        "permission_config": permission_config,
    }
    for key in ("pane_check", "pane_unfit", "pane_check_reason", "progress_warning",
                "opencode_db", "opencode_db_record", "opencode_db_record_error"):
        if key in result:
            entry[key] = result[key]
    append_outcome(routing_log or default_routing_log(cwd), entry)
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="hx ocrun",
        description="Headless OpenCode worker wrapper with silent-failure detection.",
    )
    parser.add_argument("prompt", nargs="?", default=None, help="task prompt for the worker")
    parser.add_argument(
        "--prompt-file",
        default=None,
        help="read the prompt from this file instead of the positional prompt",
    )
    parser.add_argument("--model", required=True, help="model name or provider/model id")
    parser.add_argument("--variant", default=None, help="opencode provider variant (reasoning effort)")
    parser.add_argument("--effort", default=None, help="codex reasoning effort (model_reasoning_effort override)")
    parser.add_argument(
        "--worker",
        default="opencode",
        choices=["opencode", "codex", "devin"],
        help="which worker runs the task (codex requires visible mode; devin runs SWE-2.1 only)",
    )
    parser.add_argument(
        "--cloud",
        action="store_true",
        help="run Devin in a Devin Cloud session (requires --worker devin and --repo)",
    )
    parser.add_argument(
        "--repo",
        default=None,
        help="GitHub repository name for --cloud (worked on under ~/repos/<repo>)",
    )
    parser.add_argument("--cwd", default=None, help="directory to run in")
    parser.add_argument(
        "--timeout",
        type=float,
        default=None,
        help="explicit override of the max_runtime ceiling in seconds (default policy ocrun.max_runtime_s)",
    )
    parser.add_argument("--title", default=None, help="title for the session")
    parser.add_argument("--task-id", default=None, help="correlation id for the task")
    parser.add_argument("--decision-id", default=None, help="correlation id from route.decide")
    parser.add_argument(
        "--visible",
        action="store_true",
        help="show the run in its own PowerShell window (headless is the default)",
    )
    parser.add_argument("--headless", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument(
        "--allow-preflight-risk",
        action="store_true",
        help="launch even when the admission preflight finds denied commands or out-of-scope write paths",
    )
    parser.add_argument(
        "--profile",
        help="named execution profile (policy.json profiles): renders the worker config and preflights against it",
    )
    parser.add_argument(
        "--result-file",
        default=None,
        help="write the final JSON result to this path atomically as UTF-8",
    )
    parser.add_argument(
        "--pane-unfit",
        default=None,
        help="bypass the idle-pane guard; the reason is recorded in the run record and routing log",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="evaluate the idle-pane guard and print the cloud command and prompt without launching",
    )
    args = parser.parse_args(argv)

    result_path = Path(args.result_file) if args.result_file else None
    if result_path is not None and result_path.exists():
        print(f"ocrun: result file already exists: {result_path}",
              file=sys.stderr)
        return 1

    if args.prompt_file:
        prompt = Path(args.prompt_file).read_text(encoding="utf-8")
    elif args.prompt:
        prompt = args.prompt
    else:
        parser.error("one of prompt or --prompt-file is required")

    if args.worker == "codex" and args.headless:
        parser.error("codex worker supports visible mode only (drop --headless)")
    if args.cloud and args.worker != "devin":
        parser.error("--cloud requires --worker devin")
    if args.cloud and (not args.repo or not args.repo.strip()):
        parser.error("--cloud requires --repo <github repo name>")
    if args.repo and not args.cloud:
        parser.error("--repo requires --cloud")
    if args.pane_unfit is not None and not args.pane_unfit.strip():
        parser.error("--pane-unfit requires a non-empty reason")
    mode = resolve_mode(args.visible, args.worker)

    from hx.usage import load_policy

    result = run(
        prompt,
        args.model,
        variant=args.variant,
        cwd=Path(args.cwd) if args.cwd else None,
        timeout=args.timeout,
        title=args.title,
        task_id=args.task_id,
        decision_id=args.decision_id,
        mode=mode,
        worker=args.worker,
        effort=args.effort,
        allow_preflight_risk=args.allow_preflight_risk,
        policy=load_policy(),
        profile=args.profile,
        pane_unfit=args.pane_unfit,
        brief_path=args.prompt_file,
        dry_run=args.dry_run,
        cloud=args.cloud,
        repo=args.repo,
    )
    payload = json.dumps(result, indent=2)
    print(payload)
    if result_path is not None:
        _write_result_file(result_path, payload + "\n")
    failure = result.get("failure") or {}
    if not result["ok"]:
        print(f"ocrun failed ({failure.get('kind', 'unknown')}): {failure.get('reason') or 'no failure reason recorded'}",
              file=sys.stderr)
    if failure.get("kind") == "admission":
        return 2
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
