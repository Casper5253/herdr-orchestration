"""hx.doctor: read-only configuration drift report (C8, first slice).

The measured fault: the launch adapters drift from policy.json and nothing
checks. For each worker hx reports the model policy selects against the model
observed where it can be read (live OpenCode session messages and pane configs),
whether context telemetry is known, whether the required skills are present
for that host, and whether the C4 denied-command profile agrees with the
live config. A second pass flags generated/overlay prose that contradicts
policy, from a small table of rules rather than ad hoc checks. The install
manifest drives byte comparisons between every copied file and its repo source.

Every value is ``ok``, ``drift`` (with both values) or ``unknown``. Doctor
never guesses: an unreadable source is unknown,
not assumed. Plain doctor performs no network work; ``--ready`` is the explicit
networked readiness path. ``main`` prints a human summary, or JSON with ``--json``, and
exits 1 when any drift is found so it can gate later steps.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import datetime as dt
import json
import os
import re
import sqlite3
import stat
import subprocess
import threading
import time
from contextlib import closing
from pathlib import Path
from typing import Any

from hx import capability, cloud_worker, context, host, opencode_db, paths, runtime, team_structure, usage, worktree
from hx import devin as devin_mod

REQUIRED_SKILLS = ("herdr-team", "hx-router", "poteto-mode")

PROSE_RULES: tuple[dict[str, Any], ...] = (
    {
        "id": "hx-router-per-model-allowance",
        "files": ["claude_skills/hx-router/SKILL.md", "codex_skills/hx-router/SKILL.md", "devin_skills/hx-router/SKILL.md"],
        "pattern": r"each OpenCode model has its own allowance|per-model allowance",
        "policy": "OpenCode quota is one shared pool (hx.usage pool windows)",
        "message": "hx-router copy describes a per-model allowance; live usage reads a shared pool",
    },
    {
        "id": "opencode-overlay-model-pin",
        "files": ["overlay"],
        "pattern": r'"model"\s*:\s*"([^"]+)"',
        "policy": "policy.persistent_opencode_model",
        "message": "launch overlay pins a model policy does not select",
    },
    {
        "id": "devin-preamble-review-in-notes",
        "files": ["hx_ocrun"],
        "pattern": r"How to review",
        "policy": "global typed-review rule (reviews are findings, not notes)",
        "message": "devin preamble still instructs review text in notes",
    },
)

_DATE_ISO_RE = re.compile(r"(?<!\d)(20\d{2}-\d{2}-\d{2})(?!\d)")
_DATE_TEXT_RE = re.compile(
    r"\b(\d{1,2})\s+(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+(20\d{2})\b",
    re.IGNORECASE,
)
_MODEL_ID_RE = re.compile(
    r"\b(?:deepseek|qwen|glm|mimo|kimi|minimax|gpt|swe)(?:-[a-z0-9]|\d)[a-z0-9.-]*\b",
    re.IGNORECASE,
)
_MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}


def _roots() -> dict[str, Path]:
    home = Path(os.path.expanduser("~"))
    appdata = Path(os.environ.get("APPDATA", home / "AppData" / "Roaming"))
    return {
        "claude_skills": home / ".claude" / "skills",
        "codex_skills": home / ".codex" / "skills",
        "devin_skills": appdata / "devin" / "skills",
        "home": home,
        "repo": paths.package_root(),
        "overlay": home / ".herdr-team" / "opencode-trusted-dev.jsonc",
        "opencode_db": usage.default_opencode_db_path(),
        "codex_profile": home / ".codex" / "trusted-dev.config.toml",
        "devin_pane": devin_mod.state_dir() / "dev-devin" / "config.json",
        "hx_ocrun": paths.package_root() / "hx" / "ocrun.py",
    }


def _installed_files(roots: dict[str, Path]) -> list[dict[str, Any]]:
    if "repo" not in roots or "home" not in roots:
        return []
    manifest = roots["repo"] / "team" / "install-files.json"
    try:
        entries = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return [{"status": "unknown", "source": str(manifest), "target": None}]
    checks = []
    for entry in entries:
        source = roots["repo"] / entry["source"]
        target = roots["home"] / entry["target"]
        try:
            status = "ok" if source.read_bytes() == target.read_bytes() else "drift"
        except FileNotFoundError:
            status = "drift" if source.is_file() and not target.exists() else "unknown"
        except OSError:
            status = "unknown"
        checks.append({"status": status, "source": str(source), "target": str(target)})
    return checks


def _opencode_model(roots: dict[str, Path], policy: dict[str, Any]) -> tuple[str | None, str | None]:
    db = roots.get("opencode_db")
    if db is None or not db.is_file():
        return None, str(db) if db else None
    source = str(db)
    try:
        prefix = usage.team_prefix(policy)
        roles = [role for role, spec in team_structure.builder_seats(policy).items()
                 if spec.get("kind") == "opencode"]
        candidates = [(role, opencode_db.seat_db_path(role, db, policy=policy))
                      for role in sorted(roles)]
        if not candidates:
            candidates = [("opencode", db)]
        for role, seat_db in candidates:
            agent = context.agent_info(prefix + role)
            sid = agent.get("session_id")
            if agent.get("kind") != "opencode" or not isinstance(sid, str) or not sid:
                continue
            if not seat_db.is_file():
                continue
            source += f" seat={role} session={sid}"
            with closing(sqlite3.connect(seat_db.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
                rows = conn.execute(
                    "SELECT data FROM message WHERE session_id = ? ORDER BY time_created DESC, rowid DESC", (sid,))
                for (raw,) in rows:
                    data = json.loads(raw)
                    if data.get("role") not in {"assistant", "user"}:
                        continue
                    model = data.get("modelID") or (data.get("model") or {}).get("modelID")
                    provider = data.get("providerID") or (data.get("model") or {}).get("providerID")
                    if not isinstance(model, str) or not model or not isinstance(provider, str) or not provider:
                        return None, source
                    return (model if provider == "opencode-go" else f"{provider}/{model}"), source
    except Exception:
        return None, source
    return None, source


def _load_jsonc(path: Path) -> dict[str, Any] | None:
    try:
        return json.loads(devin_mod._strip_json_comments(path.read_text(encoding="utf-8")))
    except Exception:
        return None


def _toml_value(path: Path, key: str) -> str | None:
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            match = re.match(rf"^\s*{re.escape(key)}\s*=\s*\"([^\"]+)\"", line)
            if match:
                return match.group(1)
    except OSError:
        pass
    return None


def _selected_models(policy: dict[str, Any]) -> dict[str, str | None]:
    return {
        "claude": (policy.get("claude") or {}).get("strong_model") or "sonnet",
        "codex": (policy.get("codex") or {}).get("strong_model"),
        "opencode": policy.get("persistent_opencode_model"),
        "devin": ((policy.get("devin") or {}).get("models") or {}).get("medium"),
    }


def _observed_model(worker: str, roots: dict[str, Path], policy: dict[str, Any]) -> tuple[str | None, str | None]:
    if worker == "codex":
        return _toml_value(roots["codex_profile"], "model"), str(roots["codex_profile"])
    if worker == "opencode":
        return _opencode_model(roots, policy)
    if worker == "devin":
        config = _load_jsonc(roots["devin_pane"]) or _load_jsonc(devin_mod.pane_config_template())
        return ((config or {}).get("agent") or {}).get("model"), str(roots["devin_pane"])
    return None, None


def _age_seconds(timestamp: str | None, now: dt.datetime) -> int | None:
    if not timestamp:
        return None
    try:
        parsed = dt.datetime.fromisoformat(str(timestamp).replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return max(0, int((now - parsed).total_seconds()))


def _model_unknown(reason: str, source: str | None = None) -> dict[str, Any]:
    return {"status": "unknown", "observed": None, "source": source,
            "age_seconds": None, "reason": reason}


def _member_model(member: dict[str, Any], roots: dict[str, Path],
                  policy: dict[str, Any], now: dt.datetime) -> dict[str, Any]:
    sid = member.get("session_id")
    if not sid and member.get("kind") == "devin":
        pane = str(member.get("address") or member.get("name") or "")
        sid = f"devin-pane:{pane}" if pane else None
    if not sid:
        return _model_unknown(
            f"no session binding: {member.get('session_reason') or 'provider reports none'}")
    kind = member.get("kind")
    if kind == "claude":
        return _claude_member_model(roots, str(sid), now)
    if kind == "codex":
        return _codex_member_model(str(sid), now)
    if kind == "opencode":
        return _opencode_member_model(roots, str(sid), now)
    if kind == "devin":
        return _devin_member_model(member, roots, now)
    return _model_unknown("provider kind unresolved; no model source")


def _devin_model_id(label: Any) -> str | None:
    return devin_mod.model_id(label)


def _devin_transcript_path(member: dict[str, Any], roots: dict[str, Path]) -> Path:
    name = str(member.get("name") or "")
    pane = roots.get("devin_pane")
    if pane is not None and Path(pane).parent.name == name:
        return Path(pane).parent / "transcript.json"
    return devin_mod.state_dir() / name / "transcript.json"


def _transcript_model(doc: Any, member: dict[str, Any], transcript: Path) -> str | None:
    """The export's model only when it belongs to the current terminal generation.

    The file must have been written after the terminal's ``created_ms`` — an
    older export is a previous generation's pane on the same state dir — and
    when the transcript carries a session_id it must match the member's bound
    session whenever the member has a real (non-pane) one to compare. Anything
    unexpected in the shape yields no model, never a crash.
    """
    if not isinstance(doc, dict):
        return None
    created_ms = member.get("created_ms")
    if not isinstance(created_ms, (int, float)) or isinstance(created_ms, bool):
        return None
    try:
        mtime_ms = transcript.stat().st_mtime * 1000
    except OSError:
        return None
    if mtime_ms <= float(created_ms):
        return None
    sid = str(member.get("session_id") or "")
    tsid = doc.get("session_id")
    if tsid is not None and not isinstance(tsid, str):
        return None
    if tsid and sid and not sid.startswith("devin-pane:") and tsid != sid:
        return None
    agent = doc.get("agent")
    label = agent.get("model_name") if isinstance(agent, dict) else None
    return _devin_model_id(label)


def _devin_member_model(member: dict[str, Any], roots: dict[str, Path],
                        now: dt.datetime) -> dict[str, Any]:
    name = str(member.get("name") or "")
    transcript = _devin_transcript_path(member, roots)
    doc = stamp = None
    try:
        doc = json.loads(transcript.read_text(encoding="utf-8"))
        stamp = dt.datetime.fromtimestamp(
            transcript.stat().st_mtime, dt.timezone.utc).isoformat()
    except (OSError, ValueError):
        pass
    model = _transcript_model(doc, member, transcript)
    if model:
        return {"status": "ok", "observed": model,
                "source": f"export transcript {transcript}",
                "age_seconds": _age_seconds(stamp, now), "reason": None}
    try:
        screen = str(context._herdr_read(name, lines=8))
    except Exception:
        screen = ""
    model = _devin_model_id(context._devin_footer_label(screen))
    if model:
        return {"status": "ok", "observed": model,
                "source": "pane footer model label",
                "age_seconds": 0, "reason": None}
    return _model_unknown(
        "devin pane model unreadable: no export transcript model or footer label",
        str(transcript))


def _claude_family(model: Any) -> str | None:
    if isinstance(model, dict):
        model = model.get("id") or model.get("name")
    if not isinstance(model, str) or not model:
        return None
    for name in ("sonnet", "opus", "haiku"):
        if re.search(rf"\b{name}\b", model):
            return name
    return model


def _claude_member_model(roots: dict[str, Path], sid: str, now: dt.datetime) -> dict[str, Any]:
    env = os.environ.get("HX_STATE_DIR")
    state_dir = Path(env) if env else (roots.get("home") or Path.home()) / ".herdr-team" / "state"
    path = state_dir / f"claude-status-{usage._safe_session_id(sid)}.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError:
        return _model_unknown(f"claude status file missing for the bound session", str(path))
    except ValueError:
        return _model_unknown("claude status file unreadable", str(path))
    if data.get("session_id") != sid:
        return _model_unknown("claude status file names a different session", str(path))
    model = _claude_family(data.get("model"))
    if not model:
        return _model_unknown("claude status carries no model field", str(path))
    timestamp = data.get("timestamp") or dt.datetime.fromtimestamp(
        path.stat().st_mtime, dt.timezone.utc).isoformat()
    return {"status": "ok", "observed": model, "source": str(path),
            "age_seconds": _age_seconds(timestamp, now), "reason": None}


def _codex_member_model(sid: str, now: dt.datetime) -> dict[str, Any]:
    sessions = usage.default_codex_sessions_dir()
    applied = context._codex_applied_model(sid, sessions)
    if applied is None:
        return _model_unknown(
            "codex rollout for the bound session carries no applied-model record "
            "(thread_settings_applied or turn_context)", str(sessions))
    return {"status": "ok", "observed": applied["model"], "source": applied["source"],
            "age_seconds": _age_seconds(applied["timestamp"], now), "reason": None}


def _opencode_member_model(roots: dict[str, Path], sid: str, now: dt.datetime) -> dict[str, Any]:
    db = roots.get("opencode_db")
    if db is None or not db.is_file():
        return _model_unknown(f"opencode database not found: {db}",
                              str(db) if db else None)
    try:
        with closing(sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
            rows = conn.execute(
                "SELECT time_created, data FROM message WHERE session_id = ? "
                "ORDER BY time_created DESC", (sid,))
            for created, raw in rows:
                data = json.loads(raw)
                model = data.get("modelID") or (data.get("model") or {}).get("modelID")
                provider = data.get("providerID") or (data.get("model") or {}).get("providerID")
                if not (isinstance(model, str) and model and isinstance(provider, str) and provider):
                    continue
                observed = model if provider == "opencode-go" else f"{provider}/{model}"
                stamp = dt.datetime.fromtimestamp(
                    created / 1000, dt.timezone.utc).isoformat()
                return {"status": "ok", "observed": observed,
                        "source": f"{db} session={sid}",
                        "age_seconds": _age_seconds(stamp, now), "reason": None}
    except Exception as exc:
        return _model_unknown(f"opencode database read failed: {exc}", str(db))
    return _model_unknown(f"bound opencode session {sid} has no model row", str(db))


_AUTO_COMPACT_KEY = "model_auto_compact_token_limit"
def _positive_limit(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and value > 0:
        return value
    if isinstance(value, str) and value.isdecimal() and int(value) > 0:
        return int(value)
    return None


def _auto_compact_from_argv(argv: list[str]) -> int | None:
    if host._foreground_kind({"argv": argv}) != "codex":
        return None
    value = None
    for index, word in enumerate(argv[1:], start=1):
        assignment = None
        if word in {"-c", "--config"} and index + 1 < len(argv):
            assignment = argv[index + 1]
        elif word.startswith("-c="):
            assignment = word[3:]
        elif word.startswith("--config="):
            assignment = word[len("--config="):]
        if assignment is None:
            continue
        key, separator, raw = assignment.strip("\"'").partition("=")
        if separator and key == _AUTO_COMPACT_KEY:
            value = _positive_limit(raw)
    return value


_SHELL_EXECUTABLES = {"powershell", "powershell.exe", "pwsh", "pwsh.exe"}


def _argv_executable(argv: list[str]) -> str:
    if not argv or not isinstance(argv[0], str):
        return ""
    return argv[0].replace("/", "\\").rsplit("\\", 1)[-1].lower()


def _shell_command_text(argv: list[str]) -> str | None:
    if _argv_executable(argv) not in _SHELL_EXECUTABLES:
        return None
    for index, word in enumerate(argv[1:], start=1):
        if word.lower() == "-command" and index + 1 < len(argv):
            return argv[index + 1]
    return None


def _shell_words(text: str) -> list[str]:
    words = []
    current = []
    quote = None
    for char in text:
        if quote is not None:
            if char == quote:
                quote = None
            else:
                current.append(char)
        elif char in {"'", '"'}:
            quote = char
        elif char.isspace() or char in ";|&":
            if current:
                words.append("".join(current))
                current = []
            if char in ";|&":
                words.append(char)
        else:
            current.append(char)
    if current:
        words.append("".join(current))
    return words


def _auto_compact_from_shell_argv(argv: list[str]) -> int | None:
    text = _shell_command_text(argv)
    if not text:
        return None
    start = re.search(r"(?:^|;)\s*codex(?:\s|$)", text, re.IGNORECASE)
    if start is None:
        return None
    words = _shell_words(text[start.end():])
    value = None
    for index, word in enumerate(words):
        if word in {";", "|", "&"}:
            break
        assignment = None
        if word in {"-c", "--config"} and index + 1 < len(words):
            assignment = words[index + 1]
        elif word.startswith("-c="):
            assignment = word[3:]
        elif word.startswith("--config="):
            assignment = word[len("--config="):]
        if assignment is None:
            continue
        key, separator, raw = assignment.strip("\"'").partition("=")
        if separator and key == _AUTO_COMPACT_KEY:
            value = _positive_limit(raw)
    return value


def _command_line_argv(command_line: Any) -> list[str]:
    if not isinstance(command_line, str) or not command_line or os.name != "nt":
        return []
    try:
        import ctypes
        from ctypes import wintypes
        shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        shell32.CommandLineToArgvW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_int)]
        shell32.CommandLineToArgvW.restype = ctypes.POINTER(ctypes.c_wchar_p)
        kernel32.LocalFree.argtypes = [wintypes.HANDLE]
        kernel32.LocalFree.restype = wintypes.HANDLE
        count = ctypes.c_int()
        words = shell32.CommandLineToArgvW(command_line, ctypes.byref(count))
        if not words:
            return []
        try:
            return [str(words[index]) for index in range(count.value)]
        finally:
            kernel32.LocalFree(ctypes.cast(words, wintypes.HANDLE))
    except Exception:
        return []


def _process_tree_rows(root_pid: Any) -> list[dict[str, Any]]:
    if os.name != "nt" or type(root_pid) is not int or root_pid <= 0:
        return []
    script = r"""
$root = %d
$rows = New-Object System.Collections.Generic.List[object]
$all = @(Get-CimInstance Win32_Process |
  Select-Object ProcessId,ParentProcessId,Name,CommandLine)
$seen = @{}
function Add-Tree($parent) {
  foreach ($row in $all) {
    if ($row.ParentProcessId -eq $parent -and -not $seen.ContainsKey([int]$row.ProcessId)) {
      $seen[[int]$row.ProcessId] = $true
      $rows.Add([pscustomobject]@{pid=[int]$row.ProcessId; parent_pid=[int]$row.ParentProcessId;
        name=[string]$row.Name; command_line=[string]$row.CommandLine}) | Out-Null
      Add-Tree ([int]$row.ProcessId)
    }
  }
}
Add-Tree $root
if ($rows.Count) { $rows | ConvertTo-Json -Compress -Depth 3 }
""" % root_pid
    try:
        completed = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=8)
    except (OSError, subprocess.TimeoutExpired):
        return []
    if completed.returncode != 0 or not completed.stdout.strip():
        return []
    try:
        rows = json.loads(completed.stdout)
    except ValueError:
        return []
    if isinstance(rows, dict):
        rows = [rows]
    return rows if isinstance(rows, list) else []


def _member_process_compact_limit(detected: Any, member: dict[str, Any]) -> dict[str, Any]:
    reader = getattr(detected, "_detail", None) or getattr(detected, "detail", None)
    if not callable(reader):
        return {"observed": None, "source": None, "reason": "host exposes no live process detail"}
    try:
        detail = reader(str(member.get("address") or ""))
    except Exception as exc:
        return {"observed": None, "source": None, "reason": f"live process detail unreadable: {exc}"}
    if not isinstance(detail, dict):
        return {"observed": None, "source": None, "reason": "live process detail unreadable"}
    foreground = detail.get("foreground")
    argv = foreground.get("argv") if isinstance(foreground, dict) else None
    if (not isinstance(argv, list) or not argv
            or any(not isinstance(word, str) or not word for word in argv)):
        return {"observed": None, "source": None, "reason": "live foreground process argv unreadable"}

    observed = _auto_compact_from_argv(argv)
    if observed is not None:
        return {"observed": observed, "source": "process argv", "reason": None}

    root_argv = detail.get("argv")
    root_observed = (_auto_compact_from_shell_argv(root_argv)
                     if isinstance(root_argv, list) else None)
    kind = host._foreground_kind({"argv": argv})
    if kind == "codex":
        if root_observed is not None:
            return {"observed": None, "source": "process argv",
                    "reason": "terminal shell carries an auto-compact limit but the live Codex process argv does not"}
        return {"observed": None, "source": "process argv",
                "reason": "no auto-compact limit in the live Codex process arguments"}

    root_pid = detail.get("pid")
    rows = _process_tree_rows(root_pid)
    found = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        child_argv = _command_line_argv(row.get("command_line"))
        if host._foreground_kind({"argv": child_argv}) != "codex":
            continue
        child_value = _auto_compact_from_argv(child_argv)
        if child_value is not None:
            found.append(child_value)
    unique = sorted(set(found))
    if len(unique) == 1:
        return {"observed": unique[0], "source": "live descendant process argv", "reason": None}
    if len(unique) > 1:
        return {"observed": None, "source": "live descendant process argv", "conflict": True,
                "reason": "conflicting live descendant Codex auto-compact limits"}

    if root_observed is not None:
        return {"observed": root_observed, "source": "terminal launch shell command", "reason": None}
    foreground_observed = _auto_compact_from_shell_argv(argv)
    if foreground_observed is not None:
        return {"observed": foreground_observed, "source": "foreground shell command", "reason": None}
    return {"observed": None, "source": "process argv",
            "reason": "no live Codex descendant or terminal shell command carries an auto-compact limit"}


def _settings_compact_limit(settings: Any) -> int | None:
    if not isinstance(settings, dict):
        return None
    for key in (_AUTO_COMPACT_KEY, "auto_compact_token_limit"):
        value = _positive_limit(settings.get(key))
        if value is not None:
            return value
    return None


def _codex_session_compact_limit(session_id: Any) -> dict[str, Any]:
    if not isinstance(session_id, str) or not session_id:
        return {"observed": None, "source": None, "reason": "no bound session"}
    sessions = usage.default_codex_sessions_dir()
    best = None
    order = 0
    for path in context._codex_rollout_paths(sessions, session_id):
        bound = False
        records = []
        try:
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
                    if event.get("type") == "session_meta":
                        bound = payload.get("id") == session_id
                        continue
                    settings = None
                    if (event.get("type") == "event_msg"
                            and payload.get("type") == "thread_settings_applied"):
                        settings = payload.get("thread_settings")
                    elif event.get("type") == "turn_context":
                        settings = payload
                    value = _settings_compact_limit(settings) if bound else None
                    if value is not None:
                        order += 1
                        records.append(((str(event.get("timestamp") or ""), order), {
                            "observed": value,
                            "source": f"{path} rollout",
                            "timestamp": str(event.get("timestamp") or "") or None,
                        }))
        except (OSError, UnicodeError):
            continue
        if bound and records:
            key, newest = max(records, key=lambda item: item[0])
            if best is None or key > best[0]:
                best = (key, newest)
    if best is None:
        return {"observed": None, "source": str(sessions),
                "reason": "bound session rollout carries no auto-compact limit"}
    return {**best[1], "reason": None}


def _provider_compact_limit(member: dict[str, Any]) -> dict[str, Any]:
    kind = str(member.get("kind") or "")
    return {
        "status": "info",
        "selected": None,
        "observed": "provider-managed",
        "source": None,
        "reason": f"{kind}: hx knows no per-start numeric compaction limit",
    }


def _member_compact_limit(member: dict[str, Any], policy: dict[str, Any], detected: Any) -> dict[str, Any]:
    table = (policy.get("codex") or {}).get("auto_compact_token_limit_by_role") or {}
    selected = _positive_limit(table.get(str(member.get("role") or ""))) if isinstance(table, dict) else None
    reading = _member_process_compact_limit(detected, member)
    if reading["observed"] is None and not reading.get("conflict"):
        reading = _codex_session_compact_limit(member.get("session_id"))
    observed = reading.get("observed")
    if selected is None:
        status = "unknown"
        reason = "no policy line for the role auto-compact limit"
    elif observed is None:
        status = "unknown"
        reason = reading.get("reason") or "no process or session auto-compact limit"
    else:
        status = "ok" if observed == selected else "drift"
        reason = None
    return {
        "status": status,
        "selected": selected,
        "observed": observed,
        "source": reading.get("source"),
        "reason": reason,
    }


def _v1_model(member: host.Member, spec: dict, selected: dict,
              roots: dict, policy: dict, now: dt.datetime) -> tuple[dict, str | None]:
    model = _member_model(member, roots, policy, now)
    if spec and model["observed"] is None and member.get("launch_model"):
        model = {"observed": member["launch_model"], "reason": None, "status": "ok",
                 "source": "live foreground model option", "age_seconds": 0}
    return model, spec.get("model") or selected.get(str(member.get("kind")))


def _check_members(policy: dict[str, Any], roots: dict[str, Path],
                   now: dt.datetime, detected: Any = None) -> dict[str, Any]:
    detected = detected if detected is not None else host.detect()
    if detected is None:
        return {"status": "unknown", "reason": "no team host detected", "members": {}}
    try:
        prefix = usage.team_prefix(policy)
    except Exception as exc:
        return {"status": "unknown", "reason": str(exc), "members": {}}
    try:
        roster = detected.team(prefix)
    except Exception as exc:
        return {"status": "unknown", "reason": f"team roster unavailable: {exc}", "members": {}}
    moment = now or dt.datetime.now(dt.timezone.utc)
    selected = _selected_models(policy)
    devin_active = devin_mod.devin_usable(policy, moment)["usable"]
    if not devin_active:
        selected.pop("devin", None)
    lead_role = str(policy.get("lead_role", "lead"))
    specs = team_structure.v1_seats(policy, (member.get("role") for member in roster.values()))
    out: dict[str, Any] = {}
    for name, member in roster.items():
        spec = specs.get(member.get("role"), {})
        if spec.get("slot"):
            problem = team_structure.cloud_pane_problem(detected, member, spec, roster)
            model = _model_unknown(problem) if problem else {
                "observed": "Cloud Free", "source": spec["slot"], "reason": None, "age_seconds": 0,
            }
            want = "Cloud Free"
        else:
            model, want = _v1_model(member, spec, selected, roots, policy, moment)
        if model["observed"] is None or want is None:
            model["status"] = "unknown"
        else:
            model["status"] = "ok" if model["observed"] == want else "drift"
        if member.get("role") == lead_role and model["observed"] is not None:
            # The lead seat is information only: its model is never a verdict.
            model["status"] = "info"
        model["selected"] = want
        out[name] = {
            "model": model,
            "status": member.get("status"),
            "kind": member.get("kind"),
            "address": member.get("address"),
        }
        if spec and member.get("kind") == "codex":
            out[name]["compact_limit"] = _member_compact_limit(member, policy, detected)
        elif member.get("kind") in {"claude", "devin", "opencode"}:
            out[name]["compact_limit"] = _provider_compact_limit(member)
    return {"status": "ok", "reason": None, "members": out}


def _cloud_worker_replacement_messages() -> list[str]:
    try:
        registry = cloud_worker.load_registry()
    except (OSError, ValueError):
        return []
    messages = []
    for entry in registry["slots"]:
        if entry.get("status") != "unavailable":
            continue
        slot = str(entry.get("slot") or "unknown")
        session_id = str(entry.get("session_id") or "unknown")
        reason = str(entry.get("unavailable_reason") or "unavailable without a recorded reason")
        messages.append(cloud_worker.replacement_request(slot, session_id, reason))
    return messages


def ready(policy: dict[str, Any] | None = None, roots: dict[str, Path] | None = None,
          detected: Any = None, now: dt.datetime | None = None) -> dict[str, Any]:
    if policy is None:
        try:
            policy = usage.load_policy()
        except Exception:
            policy = {}
    roots = roots or _roots()
    detected = detected if detected is not None else host.detect()
    worker_replacements = _cloud_worker_replacement_messages()
    missing: list[str] = []
    if detected is None:
        return {"ready": False, "missing": ["team host: no hc or herdr host detected", *worker_replacements]}
    if not isinstance(detected, host.HerdrHost):
        try:
            host.tool_path("hc")
        except Exception as exc:
            missing.append(f"hc executable: {exc}")
    try:
        own = detected.own()
    except Exception as exc:
        missing.append(f"lead identity unavailable: {exc}")
        own = None
    if own is None:
        missing.append("lead identity unavailable: this pane is not a validated team member")
    try:
        roster = detected.team(usage.team_prefix(policy))
    except Exception as exc:
        missing.append(f"team roster: {exc}")
        roster = {}
    if not roster and detected is not None:
        missing.append("team roster: empty; no live members on this team")
    moment = now or dt.datetime.now(dt.timezone.utc)
    selected = _selected_models(policy)
    devin_active = devin_mod.devin_usable(policy, moment)["usable"]
    if not devin_active:
        selected.pop("devin", None)
    lead_role = str(policy.get("lead_role", "lead"))
    # Required workers are the team's worker kinds, never the lead's family:
    lead_kind = next((m.get("kind") for m in roster.values()
                      if m.get("role") == lead_role), None)
    required = {lead_role} | {kind for kind, model in selected.items()
                              if model and kind != lead_kind}
    present_roles = {str(m.get("role") or "") for m in roster.values()}
    specs = team_structure.v1_seats(policy, present_roles)
    if specs:
        required = {lead_role, *specs}
    for role in sorted(required - present_roles):
        missing.append(f"worker role missing from roster: {role}")
    for name, member in sorted(roster.items()):
        role = member.get("role")
        spec = specs.get(role, {})
        if specs and role != lead_role and not spec:
            continue
        if not specs and member.get("kind") == "devin" and not devin_active:
            continue
        if not member.get("status") or member.get("status") == "unknown":
            missing.append(f"worker {name}: status unknown")
        if spec and member.get("kind") != spec["kind"]:
            missing.append(f"worker {name}: expected provider {spec['kind']}")
            continue
        if spec.get("slot"):
            problem = team_structure.cloud_pane_problem(detected, member, spec, roster)
            if problem:
                missing.append(f"worker {name}: {problem}")
            continue
        sid = member.get("session_id")
        if not sid and member.get("kind") == "devin" and member.get("address"):
            # hx binds Devin panes itself: devin-pane:<address>.
            sid = f"devin-pane:{member['address']}"
        if not sid and not (spec and member.get("launch_model")):
            missing.append(
                f"worker {name}: no session binding "
                f"({member.get('session_reason') or 'provider reports none'})")
            continue
        if member.get("role") == lead_role:
            continue
        model, want = _v1_model(member, spec, selected, roots, policy, moment)
        if model["observed"] is None:
            missing.append(f"worker {name}: live model unknown ({model['reason']})")
        elif want is None:
            missing.append(f"worker {name}: no model selected in policy for {member.get('kind')}")
        elif model["observed"] != want:
            missing.append(
                f"worker {name}: live model {model['observed']} does not match policy {want}")
    missing.extend(worker_replacements)
    return {"ready": not missing, "missing": missing}


class _PublicPushUnknown(Exception):
    pass


REQUIRED_PUBLIC_REPOSITORIES = (
    "herdr-orchestration",
    "agent-memory",
    "jotarium-website",
    "Casper5253.github.io",
)
PUBLIC_PUSH_DEADLINE_SECONDS = 10.0


def _capture_command(args: list[str], timeout: float = 20) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        args, capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=timeout,
    )


_capture_command._hx_public_capture = True


def _run_public_push_command(args: list[str], command_runner: Any) -> Any:
    try:
        return command_runner(args)
    except FileNotFoundError as exc:
        raise _PublicPushUnknown(f"missing client: {args[0]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise _PublicPushUnknown(f"timed out executing {args[0]}") from exc
    except OSError as exc:
        raise _PublicPushUnknown(f"could not execute {args[0]}") from exc


def _config_output(raw: str) -> str:
    value = raw[:-1] if raw.endswith("\n") else raw
    return value[:-1] if value.endswith("\r") else value


def _git_config_global(command_runner: Any, key: str) -> str | None:
    args = ["git", "config", "--global", "--get", key]
    completed = _run_public_push_command(args, command_runner)
    if completed.returncode == 0:
        return _config_output(completed.stdout)
    if completed.returncode == 1 and not completed.stderr:
        return None
    raise _PublicPushUnknown(f"git config query failed for {key}")


def _gh_json(command_runner: Any, endpoint: str) -> Any:
    completed = _run_public_push_command(["gh", "api", endpoint], command_runner)
    if completed.returncode != 0:
        raise _PublicPushUnknown(f"gh api query failed: {endpoint}")
    try:
        return json.loads(completed.stdout)
    except ValueError as exc:
        raise _PublicPushUnknown(f"gh api returned invalid JSON: {endpoint}") from exc


def _gh_paginated(command_runner: Any, endpoint: str) -> list[Any]:
    out: list[Any] = []
    separator = "&" if "?" in endpoint else "?"
    for page in range(1, 1001):
        value = _gh_json(command_runner, f"{endpoint}{separator}per_page=100&page={page}")
        if not isinstance(value, list):
            raise _PublicPushUnknown(f"incomplete inventory: non-list page from {endpoint}")
        out.extend(value)
        if len(value) < 100:
            return out
    raise _PublicPushUnknown(f"incomplete inventory: pagination did not terminate for {endpoint}")


def _exact_subset(observed: Any, expected: Any) -> bool:
    if isinstance(expected, dict):
        return isinstance(observed, dict) and all(
            key in observed and _exact_subset(observed[key], value)
            for key, value in expected.items()
        )
    return observed == expected


def _public_push_reference(roots: dict[str, Path]) -> tuple[dict[str, Any] | None, bytes | None, list[str], Path | None]:
    """Load the reviewed protection evidence; never supply a default baseline.

    The optional tracked JSON names the exact hook event/command, the tracked
    script copy, exactly ``["main"]`` as allowed public branches, the reviewed
    public repository names in ``repositories``, and canonical main-only ruleset
    subset. This checkout currently may omit it; in that case the protection
    check is deliberately unknown rather than guessed.
    """
    repo = roots.get("repo")
    if repo is None:
        return None, None, ["repo root for team/public-push-protection.json"], None
    path = roots.get("public_push_reference") or repo / "team" / "public-push-protection.json"
    try:
        reference = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None, None, ["team/public-push-protection.json"], path
    except (OSError, ValueError):
        return None, None, ["readable valid team/public-push-protection.json"], path
    missing: list[str] = []
    if not isinstance(reference, dict) or reference.get("version") != 1:
        missing.append("reference version 1")
    hook = reference.get("hook") if isinstance(reference, dict) else None
    if not isinstance(hook, dict) or not isinstance(hook.get("event"), str) or not hook.get("event"):
        missing.append("reference hook.event")
    if not isinstance(hook, dict) or not isinstance(hook.get("command"), str) or not hook.get("command"):
        missing.append("reference hook.command")
    source_value = reference.get("script_source") if isinstance(reference, dict) else None
    source_path = None
    if not isinstance(source_value, str) or not source_value:
        missing.append("reference script_source")
    else:
        relative = Path(source_value)
        if relative.is_absolute() or ".." in relative.parts:
            missing.append("safe reference script_source")
        else:
            source_path = repo / relative
    allowed = reference.get("allowed_branches") if isinstance(reference, dict) else None
    if allowed != ["main"]:
        missing.append("reference allowed_branches exactly [main]")
    repositories = reference.get("repositories") if isinstance(reference, dict) else None
    required = set(REQUIRED_PUBLIC_REPOSITORIES)
    if (not isinstance(repositories, list)
            or not all(isinstance(name, str) and name for name in repositories)
            or len(set(repositories)) != len(repositories)
            or not required.issubset(set(repositories))):
        missing.append(
            "reference repositories naming " + ", ".join(REQUIRED_PUBLIC_REPOSITORIES)
        )
    rule = reference.get("main_only_rule") if isinstance(reference, dict) else None
    if (not isinstance(rule, dict) or not rule
            or rule.get("target") != "branch" or rule.get("enforcement") != "active"):
        missing.append("reference active branch main_only_rule")
    script_bytes = None
    if source_path is not None:
        if source_path.is_symlink():
            missing.append(f"non-symlink tracked reviewed copy {source_value}")
            script_bytes = None
        else:
            try:
                script_bytes = source_path.read_bytes()
            except (OSError, ValueError):
                missing.append(f"tracked reviewed copy {source_value}")
    if missing:
        return None, None, missing, path
    return reference, script_bytes, [], path


def _public_push_local_check(roots: dict[str, Path], reference: dict[str, Any],
                             reviewed_bytes: bytes, command_runner: Any) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    problems: list[dict[str, Any]] = []
    unknowns: list[str] = []
    # ``{home}`` keeps a user folder out of the tracked reference.
    hook = {key: value.replace("{home}", (roots.get("home") or Path.home()).as_posix())
            for key, value in reference["hook"].items() if isinstance(value, str)}
    observed: dict[str, str | None] = {}
    missing_keys: list[str] = []
    changed_keys: list[dict[str, str]] = []
    for key, expected in (("hook.public-guard.event", hook["event"]),
                          ("hook.public-guard.command", hook["command"])):
        query_failed = False
        try:
            value = _git_config_global(command_runner, key)
        except _PublicPushUnknown as exc:
            unknowns.append(str(exc))
            value = None
            query_failed = True
        observed[key] = value
        if value is None and not query_failed:
            missing_keys.append(key)
        elif value is not None and value != expected:
            changed_keys.append({"key": key, "expected": expected, "observed": value})
    if missing_keys:
        problems.append({"kind": "missing-hook-config", "keys": missing_keys})
    if changed_keys:
        problems.append({"kind": "changed-hook-config", "keys": changed_keys})

    home = roots.get("home")
    target = (home / ".agents" / "hooks" / "public_push_guard.py") if home else None
    script: dict[str, Any] = {"path": str(target) if target else None}
    if target is None:
        unknowns.append("home root unavailable for ~/.agents/hooks/public_push_guard.py")
    else:
        try:
            actual = target.read_bytes()
        except FileNotFoundError:
            script["status"] = "missing"
            problems.append({"kind": "missing-hook-script", "path": str(target)})
        except OSError:
            script["status"] = "unknown"
            unknowns.append("could not read ~/.agents/hooks/public_push_guard.py")
        else:
            if actual == reviewed_bytes:
                script["status"] = "ok"
            else:
                script["status"] = "changed"
                problems.append({"kind": "changed-hook-script", "path": str(target)})
    status = "drift" if problems else ("unknown" if unknowns else "ok")
    return {"status": status, "hook": observed, "script": script, "unknown": unknowns}, problems


def _deadline_public_push_runner(command_runner: Any, deadline: float) -> Any:
    def run(args: list[str]) -> Any:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise _PublicPushUnknown("public push protection deadline expired")
        if getattr(command_runner, "_hx_public_capture", False):
            completed = command_runner(args, timeout=max(remaining, 0.001))
        else:
            box: dict[str, Any] = {}

            def call() -> None:
                try:
                    box["completed"] = command_runner(args)
                except BaseException as exc:
                    box["error"] = exc

            worker = threading.Thread(target=call, daemon=True)
            worker.start()
            worker.join(remaining)
            if worker.is_alive():
                raise _PublicPushUnknown("public push protection deadline expired")
            if "error" in box:
                raise box["error"]
            completed = box.get("completed")
        if time.monotonic() > deadline:
            raise _PublicPushUnknown("public push protection deadline expired")
        return completed
    return run


def _repo_protection_snapshot(full_name: str, command_runner: Any) -> dict[str, Any]:
    branches = _gh_paginated(command_runner, f"repos/{full_name}/branches")
    branch_names: list[str] = []
    for branch in branches:
        name = branch.get("name") if isinstance(branch, dict) else None
        if not isinstance(name, str) or not name:
            raise _PublicPushUnknown(f"incomplete inventory: malformed branch row for {full_name}")
        branch_names.append(name)

    summaries = _gh_paginated(command_runner, f"repos/{full_name}/rulesets")
    details = []
    for summary in summaries:
        ruleset_id = summary.get("id") if isinstance(summary, dict) else None
        if not isinstance(ruleset_id, int) or isinstance(ruleset_id, bool):
            raise _PublicPushUnknown(f"incomplete inventory: malformed ruleset row for {full_name}")
        details.append(_gh_json(command_runner, f"repos/{full_name}/rulesets/{ruleset_id}"))
    return {"branches": branch_names, "rulesets": details}


def _repo_protection_problems(full_name: str, snapshot: dict[str, Any], expected_rule: dict[str, Any],
                              default_branch: str = "main") -> list[dict[str, Any]]:
    problems: list[dict[str, Any]] = []
    branch_names = snapshot["branches"]
    main_count = branch_names.count(default_branch)
    if main_count == 0:
        problems.append({"kind": "missing-main-branch", "repo": full_name})
    elif main_count > 1:
        problems.append({"kind": "duplicate-main-branch", "repo": full_name})
    for branch in sorted({name for name in branch_names if name != default_branch}):
        problems.append({"kind": "extra-public-branch", "repo": full_name, "branch": branch})
    if not any(_exact_subset(detail, expected_rule) for detail in snapshot["rulesets"]):
        problems.append({"kind": "missing-main-only-rule", "repo": full_name})
    return problems


def _public_push_github_check(reference: dict[str, Any], command_runner: Any,
                              deadline_seconds: float = PUBLIC_PUSH_DEADLINE_SECONDS) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    problems: list[dict[str, Any]] = []
    deadline = time.monotonic() + deadline_seconds
    timed_runner = _deadline_public_push_runner(command_runner, deadline)
    try:
        user = _gh_json(timed_runner, "user")
        login = user.get("login") if isinstance(user, dict) else None
        if not isinstance(login, str) or not login:
            raise _PublicPushUnknown("incomplete inventory: gh api user has no login")
        raw_repos = _gh_paginated(timed_runner, f"users/{login}/repos")
        repos: list[str] = []
        default_branches: dict[str, str] = {}
        for item in raw_repos:
            if not isinstance(item, dict):
                raise _PublicPushUnknown("incomplete inventory: malformed repository row")
            name = item.get("name")
            full_name = item.get("full_name")
            owner = item.get("owner") if isinstance(item.get("owner"), dict) else {}
            if (not isinstance(name, str) or not name or full_name != f"{login}/{name}"
                    or owner.get("login") != login):
                raise _PublicPushUnknown("incomplete inventory: malformed or non-owned public repository row")
            repos.append(full_name)
            default_branches[full_name] = item.get("default_branch") or "main"
        if not repos:
            return {
                "status": "unknown",
                "repositories": [],
                "missing_repositories": sorted(reference["repositories"]),
                "additional_repositories": [],
                "reason": "empty public inventory cannot prove protection",
            }, problems

        expected_names = set(reference["repositories"])
        discovered_names = {full_name.split("/", 1)[1] for full_name in repos}
        missing_repositories = sorted(expected_names - discovered_names)
        additional_repositories = sorted(
            full_name for full_name in repos if full_name.split("/", 1)[1] not in expected_names
        )
        for repository in missing_repositories:
            problems.append({"kind": "missing-known-repository", "repository": repository})

        expected_rule = reference["main_only_rule"]
        checked: list[str] = []
        unknowns: list[str] = []

        def evaluate(full_name: str) -> tuple[str, list[dict[str, Any]]]:
            snapshot = _repo_protection_snapshot(full_name, timed_runner)
            return full_name, _repo_protection_problems(
                full_name, snapshot, expected_rule, default_branches[full_name])

        executor = concurrent.futures.ThreadPoolExecutor(max_workers=min(8, len(repos)))
        futures = {executor.submit(evaluate, full_name): full_name for full_name in repos}
        try:
            remaining = max(0.0, deadline - time.monotonic())
            done, pending = concurrent.futures.wait(set(futures), timeout=remaining)
            for future in done:
                full_name = futures[future]
                try:
                    checked_name, repo_problems = future.result()
                except _PublicPushUnknown as exc:
                    unknowns.append(f"{full_name}: {exc}")
                except Exception as exc:
                    unknowns.append(f"{full_name}: query failed ({exc})")
                else:
                    checked.append(checked_name)
                    problems.extend(repo_problems)
            if pending:
                for future in pending:
                    future.cancel()
                unknowns.append("public push protection deadline expired with unfinished repositories")
        finally:
            executor.shutdown(wait=False, cancel_futures=True)

        checked.sort()
        status = "unknown" if unknowns else "ok"
        reason = "; ".join(unknowns) if unknowns else None
        return {
            "status": status,
            "repositories": checked,
            "missing_repositories": missing_repositories,
            "additional_repositories": additional_repositories,
            "reason": reason,
        }, problems
    except _PublicPushUnknown as exc:
        return {
            "status": "unknown",
            "repositories": [],
            "missing_repositories": [],
            "additional_repositories": [],
            "reason": str(exc),
        }, problems


def _public_push_protection_check(roots: dict[str, Path], command_runner: Any = None,
                                  network: bool = False,
                                  deadline_seconds: float = PUBLIC_PUSH_DEADLINE_SECONDS) -> dict[str, Any]:
    command_runner = command_runner or _capture_command
    reference, reviewed_bytes, missing, reference_path = _public_push_reference(roots)
    if reference is None or reviewed_bytes is None:
        return {
            "status": "unknown",
            "reference": str(reference_path) if reference_path else None,
            "missing": missing,
            "local": {"status": "unknown"},
            "github": {"status": "unknown", "reason": "trusted reference unavailable"},
            "problems": [],
        }
    local, local_problems = _public_push_local_check(roots, reference, reviewed_bytes, command_runner)
    if network:
        github, github_problems = _public_push_github_check(
            reference, command_runner, deadline_seconds=deadline_seconds
        )
    else:
        github, github_problems = {
            "status": "unknown",
            "repositories": [],
            "missing_repositories": [],
            "additional_repositories": [],
            "reason": "network checks run only with hx doctor --ready",
        }, []
    problems = local_problems + github_problems
    unknown = bool(local.get("unknown")) or github.get("status") == "unknown"
    status = "drift" if problems else ("unknown" if unknown else "ok")
    return {
        "status": status,
        "reference": str(reference_path),
        "missing": [],
        "local": local,
        "github": github,
        "problems": problems,
    }


def _skills_check(target: Path | None) -> dict[str, Any]:
    if target is None or not target.is_dir():
        return {"status": "unknown", "target": str(target) if target else None, "missing": []}
    missing = [name for name in REQUIRED_SKILLS if not (target / name / "SKILL.md").exists()]
    return {
        "status": "drift" if missing else "ok",
        "target": str(target),
        "missing": missing,
    }


def _deny_check(worker: str, roots: dict[str, Path], policy: dict[str, Any]) -> dict[str, Any]:
    if worker != "devin":
        return {"status": "ok", "probes": "same source as profile"}
    live = _load_jsonc(roots["devin_pane"])
    if live is None:
        return {"status": "unknown", "reason": "live pane config unreadable"}
    profile = capability.worker_profile("devin", policy)
    live_seq = [cmd.split() for cmd in devin_mod.denied_prefixes(live)[0]]
    probes = [
        "hx say claude hi",
        "hx ocrun --worker devin",
        "hx usage --json",
        "git push",
        "python -m hx route",
        "gh api",
        "herdr-app check x",
    ]
    mismatches = []
    for command in probes:
        profile_verdict = capability.denied_exec(profile, command) is not None
        tokens = capability._tokens(command)
        live_verdict = any(
            capability._word_eq(w[0], tokens[0]) and capability._is_subsequence(w[1:], tokens[1:])
            for w in live_seq
            if tokens and len(w) <= len(tokens)
        )
        if profile_verdict != live_verdict:
            mismatches.append({"command": command, "profile": "denied" if profile_verdict else "allowed", "live": "denied" if live_verdict else "allowed"})
    return {"status": "drift" if mismatches else "ok", "mismatches": mismatches}


def _check_workers(policy: dict[str, Any], roots: dict[str, Path]) -> dict[str, Any]:
    selected = _selected_models(policy)
    limits = policy.get("context_limits") or {}
    skill_targets = {
        "claude": roots["claude_skills"],
        "codex": roots["codex_skills"],
        "devin": roots["devin_skills"],
        "opencode": roots["claude_skills"],
    }
    out: dict[str, Any] = {}
    for worker in ("claude", "codex", "opencode", "devin"):
        observed, source = _observed_model(worker, roots, policy)
        want = selected.get(worker)
        # These sources are installed configuration, never a live bound model:
        if observed is None:
            status = "unknown"
        elif want is None:
            status = "config"
        elif observed == want:
            status = "config" if worker in ("codex", "devin") else "ok"
        else:
            status = "drift"
        out[worker] = {
            "model": {"status": status, "selected": want, "observed": observed, "source": source},
            "context_telemetry": "known" if (want and want in limits) else "unknown",
            "skills": _skills_check(skill_targets.get(worker)),
            "deny_profile": _deny_check(worker, roots, policy),
        }
    return out


def _scan_prose(policy: dict[str, Any], roots: dict[str, Path]) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    for rule in PROSE_RULES:
        for ref in rule["files"]:
            path = roots.get(ref)
            if path is None:
                first, _, rest = ref.partition("/")
                path = roots[first] / rest if first in roots and rest else paths.package_root() / ref
            try:
                text = path.read_text(encoding="utf-8")
            except OSError:
                findings.append({"rule": rule["id"], "status": "unknown", "file": str(path), "line": None})
                continue
            for lineno, line in enumerate(text.splitlines(), 1):
                match = re.search(rule["pattern"], line)
                if not match:
                    continue
                finding = {
                    "rule": rule["id"],
                    "status": "drift",
                    "file": str(path),
                    "line": lineno,
                    "found": match.group(1) if match.groups() else match.group(0)[:80],
                    "policy": rule["policy"],
                    "message": rule["message"],
                }
                if rule["id"] == "opencode-overlay-model-pin":
                    observed = (finding["found"] or "").split("/", 1)[-1]
                    want = policy.get("persistent_opencode_model")
                    finding["policy_value"] = want
                    if want is None or observed == want:
                        finding["status"] = "ok" if want else "unknown"
                findings.append(finding)
    return findings


def _first_ladder_models(policy: dict[str, Any]) -> dict[str, list[str]]:
    ladders = policy.get("ladders")
    found: dict[str, list[str]] = {}
    for name, ladder in ladders.items() if isinstance(ladders, dict) else []:
        if isinstance(ladder, list) and ladder and isinstance(ladder[0], str) and ladder[0]:
            found.setdefault(ladder[0], []).append(str(name))
    return found


def _skill_eval_dirs(roots: dict[str, Path]) -> list[Path]:
    repo = roots.get("repo") or paths.package_root()
    dirs = [repo / "evals" / "skills"]
    build = runtime.read_build(repo)
    source = (build or {}).get("source_repo")
    if source:
        dirs.append(Path(str(source)) / "evals" / "skills")
    unique: list[Path] = []
    for path in dirs:
        if path not in unique:
            unique.append(path)
    return unique


def _skill_eval_models(roots: dict[str, Path]) -> tuple[set[str], int]:
    models: set[str] = set()
    artifacts = 0
    for directory in _skill_eval_dirs(roots):
        if not directory.is_dir():
            continue
        for path in directory.rglob("*.json"):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(data, dict) or data.get("harness") != "evals/skills/run.py":
                continue
            model = data.get("model")
            if isinstance(model, str) and model:
                artifacts += 1
                models.add(model)
    return models, artifacts


def _skill_eval_model_matches(recorded: str, wanted: str) -> bool:
    return recorded == wanted or ("/" not in wanted and recorded == f"opencode-go/{wanted}")


def _skill_eval_command(model: str) -> str:
    eval_model = model if "/" in model else f"opencode-go/{model}"
    safe = re.sub(r"[^A-Za-z0-9._-]+", "-", model).strip("-") or "model"
    return (
        "python evals/skills/run.py --skill all "
        "--before \"$HOME/.claude/skills\" --after \"$HOME/.claude/skills\" "
        f"--model {eval_model} --out evals/skills/{safe}-skill-eval.json"
    )


def _skill_eval_check(policy: dict[str, Any], roots: dict[str, Path]) -> dict[str, Any]:
    first_models = _first_ladder_models(policy)
    recorded, artifacts = _skill_eval_models(roots)
    missing = []
    for model, ladders in sorted(first_models.items()):
        if any(_skill_eval_model_matches(model_result, model) for model_result in recorded):
            continue
        missing.append({
            "model": model,
            "ladders": ladders,
            "command": _skill_eval_command(model),
        })
    return {
        "status": "warning" if missing else "ok",
        "missing": missing,
        "artifacts": artifacts,
        "directories": [str(path) for path in _skill_eval_dirs(roots)],
    }


def _creator_names_check(roots: dict[str, Path]) -> dict[str, Any]:
    home = roots.get("home") or Path.home()
    path = home / ".hx" / "creator_names.json"
    shape = 'JSON list of strings, for example ["Creator"]'
    if not path.exists():
        return {"status": "missing", "path": str(path), "format": shape}
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {"status": "invalid", "path": str(path), "format": shape, "reason": str(exc)}
    if not isinstance(value, list) or not all(
        isinstance(name, str) and name.strip() for name in value
    ):
        return {"status": "invalid", "path": str(path), "format": shape,
                "reason": "not a list of non-empty strings"}
    return {"status": "ok", "path": str(path), "names": len(value)}


def _skill_shadow_check(roots: dict[str, Path]) -> dict[str, Any]:
    repo = roots.get("repo")
    home = roots.get("home")
    if repo is None or home is None:
        return {"status": "unknown", "reason": "repo or home root unavailable", "skills": []}
    repo_skills = roots.get("repo_skills") or (repo / "skills")
    agents_skills = roots.get("agents_skills") or (home / ".agents" / "skills")
    if not repo_skills.is_dir() or not agents_skills.is_dir():
        return {"status": "unknown", "reason": "skills folder unavailable", "skills": []}
    rows: list[dict[str, Any]] = []
    for skill in sorted(path for path in repo_skills.iterdir() if path.is_dir()):
        other = agents_skills / skill.name
        if not other.is_dir():
            continue
        source = skill / "SKILL.md"
        target = other / "SKILL.md"
        if not source.is_file() or not target.is_file():
            rows.append({"name": skill.name, "status": "unknown",
                         "repo": str(source), "home": str(target)})
            continue
        try:
            same = source.read_bytes() == target.read_bytes()
        except OSError:
            rows.append({"name": skill.name, "status": "unknown",
                         "repo": str(source), "home": str(target)})
            continue
        rows.append({"name": skill.name, "status": "ok" if same else "drift",
                     "repo": str(source), "home": str(target)})
    if any(row["status"] == "drift" for row in rows):
        status = "drift"
    elif rows and all(row["status"] == "unknown" for row in rows):
        status = "unknown"
    else:
        status = "ok"
    return {"status": status, "skills": rows}


def _policy_reference_findings(path: Path, policy_text: str, policy_dates: set[str]) -> list[dict[str, Any]] | None:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    findings: list[dict[str, Any]] = []
    for lineno, line in enumerate(lines, 1):
        for match in _DATE_ISO_RE.finditer(line):
            value = match.group(1)
            if value not in policy_dates:
                findings.append({"file": str(path), "line": lineno, "kind": "date", "value": value})
        for match in _DATE_TEXT_RE.finditer(line):
            month = _MONTHS.get(match.group(2).lower()[:3])
            if month is None:
                continue
            value = f"{match.group(3)}-{month:02d}-{int(match.group(1)):02d}"
            if value not in policy_dates:
                findings.append({"file": str(path), "line": lineno, "kind": "date", "value": value})
        for match in _MODEL_ID_RE.finditer(line):
            value = match.group(0)
            if value.lower() not in policy_text:
                findings.append({"file": str(path), "line": lineno, "kind": "model", "value": value})
    return findings


def _policy_references_check(policy: dict[str, Any], roots: dict[str, Path]) -> dict[str, Any]:
    repo = roots.get("repo")
    home = roots.get("home")
    if repo is None or home is None:
        return {"status": "unknown", "reason": "repo or home root unavailable",
                "findings": [], "missing": []}
    repo_skills = roots.get("repo_skills") or (repo / "skills")
    team_md = roots.get("team_md") or (home / ".agents" / "pstack" / "TEAM.md")
    paths = [repo_skills / "hx-router" / "SKILL.md", team_md]
    policy_text = json.dumps(policy, sort_keys=True).lower()
    policy_dates = {match.group(1) for match in _DATE_ISO_RE.finditer(policy_text)}
    findings: list[dict[str, Any]] = []
    missing: list[str] = []
    scanned = 0
    for path in paths:
        if not path.is_file():
            missing.append(str(path))
            continue
        found = _policy_reference_findings(path, policy_text, policy_dates)
        if found is None:
            missing.append(str(path))
            continue
        scanned += 1
        findings.extend(found)
    if findings:
        status = "drift"
    elif scanned == 0:
        status = "unknown"
    else:
        status = "ok"
    return {"status": status, "findings": findings, "missing": missing}


def _same_path(left: Path, right: Path) -> bool:
    return os.path.normcase(os.path.abspath(str(left))) == os.path.normcase(os.path.abspath(str(right)))


def _stray_folder_advice(path: Path) -> str:
    # Never a delete command: on 30 Dec 2026 this line told every agent to wipe the creator's Briefs.
    return (f'look inside "{path}" and ask the creator; when it stays, add its name to '
            "policy.json projects.extra_folders")


def _is_project_folder(path: Path) -> bool:
    if not (path / ".git").is_dir():
        return False
    try:
        return _same_path(worktree.main_checkout(path), path)
    except Exception:
        return False


def _is_readable_worktree(path: Path) -> bool:
    if not (path / ".git").is_file():
        return False
    try:
        main = worktree.main_checkout(path)
        if _same_path(main, path):
            return False
        return any(_same_path(entry, path) for entry in worktree.registered_worktrees(main))
    except Exception:
        return False


_SKIP_REPO_DIRS = {
    "node_modules", ".venv", "venv", ".git", "dist", "build", "target",
    ".next", ".nuxt", ".cache", "vendor", "bin", "obj", "__pycache__",
}


def _is_real_dir(entry: os.DirEntry[str]) -> bool:
    try:
        info = entry.stat(follow_symlinks=False)
    except OSError:
        return False
    if stat.S_ISLNK(info.st_mode):
        return False
    if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        return False
    return stat.S_ISDIR(info.st_mode)


def _repo_folders(root: Path, max_depth: int = 2) -> list[Path]:
    found: list[Path] = []
    stack = [(root, 0)]
    while stack:
        directory, depth = stack.pop()
        if depth >= max_depth:
            continue
        try:
            entries = list(os.scandir(directory))
        except OSError:
            continue
        for entry in entries:
            if (entry.name.startswith(".") or entry.name.casefold() in _SKIP_REPO_DIRS
                    or not _is_real_dir(entry)):
                continue
            path = Path(entry.path)
            if (path / ".git").is_dir():
                found.append(path)
            stack.append((path, depth + 1))
    return sorted(set(found), key=lambda item: str(item).casefold())


def _projects_check(policy: dict[str, Any]) -> dict[str, Any]:
    projects = policy.get("projects")
    root_value = projects.get("root") if isinstance(projects, dict) else None
    if not isinstance(root_value, str) or not root_value.strip():
        return {"status": "unknown", "reason": "policy projects.root is not set",
                "root": None, "offenders": []}
    root = Path(os.path.expanduser(root_value)).resolve()
    if not root.is_dir():
        return {"status": "unknown", "reason": f"projects root is not a directory: {root}",
                "root": str(root), "offenders": []}
    config = projects if isinstance(projects, dict) else {}
    extra = {str(name).casefold() for name in (config.get("extra_folders") or [])
             if isinstance(name, str)}
    rows: dict[str, dict[str, Any]] = {}

    def add(path: Path, reasons: list[str]) -> None:
        key = os.path.normcase(os.path.abspath(str(path)))
        row = rows.get(key)
        if row is None:
            row = {"path": str(path), "reasons": [], "fix": ""}
            rows[key] = row
        for reason in reasons:
            if reason not in row["reasons"]:
                row["reasons"].append(reason)
        if ("registered worktree outside ~/.worktrees" in row["reasons"]
                or _is_readable_worktree(path)):
            row["fix"] = f'hx worktree remove "{path}"'
        elif not row["fix"]:
            row["fix"] = _stray_folder_advice(path)

    for child in sorted(root.iterdir(), key=lambda item: item.name.casefold()):
        if not child.is_dir() or child.name.startswith("."):
            continue
        project = _is_project_folder(child)
        reasons = []
        if "archive" in child.name.casefold():
            reasons.append("archive folder")
        if not project and child.name.casefold() not in extra:
            reasons.append("not a project folder")
        if reasons:
            add(child, reasons)
    for repo in _repo_folders(root):
        try:
            worktrees = worktree.registered_worktrees(repo)
        except Exception:
            continue
        for path in worktrees:
            if _same_path(path, repo) or worktree.is_managed(path):
                continue
            add(path, ["registered worktree outside ~/.worktrees"])
    archive_dir = root.parent / "Archive"
    if archive_dir.is_dir():
        add(archive_dir, ["archive folder"])
    result = list(rows.values())
    return {"status": "drift" if result else "ok", "root": str(root),
            "offenders": result}


def doctor(policy: dict[str, Any] | None = None, roots: dict[str, Path] | None = None,
           command_runner: Any = None) -> dict[str, Any]:
    if policy is None:
        from hx.usage import load_policy

        try:
            policy = load_policy()
        except Exception:
            policy = {}
    roots = roots or _roots()
    workers = _check_workers(policy, roots)
    members = _check_members(policy, roots, dt.datetime.now(dt.timezone.utc))
    prose = _scan_prose(policy, roots)
    installed = _installed_files(roots)
    runtime_check = runtime.status(roots.get("repo"))
    skill_evals = _skill_eval_check(policy, roots)
    skill_shadow = _skill_shadow_check(roots)
    policy_references = _policy_references_check(policy, roots)
    projects = _projects_check(policy)
    public_push = _public_push_protection_check(roots, command_runner=command_runner)
    # Runtime drift is informational: a newer main than the pinned build is
    drift = any(
        part.get("status") == "drift"
        for worker in workers.values()
        for part in (worker["model"], worker["skills"], worker["deny_profile"])
    ) or any(
        member["model"].get("status") == "drift"
        or member.get("compact_limit", {}).get("status") == "drift"
        for member in members.get("members", {}).values()
    ) or any(f.get("status") == "drift" for f in prose + installed) or (
        skill_shadow.get("status") == "drift" or policy_references.get("status") == "drift"
        or projects.get("status") == "drift" or public_push.get("status") == "drift"
    )
    return {"workers": workers, "members": members, "prose": prose,
            "installed_files": installed, "runtime": runtime_check,
            "skill_evals": skill_evals,
            "skill_shadow": skill_shadow,
            "policy_references": policy_references,
            "projects": projects,
            "public_push_protection": public_push,
            "creator_names": _creator_names_check(roots), "drift": drift}


def _summary(report: dict[str, Any]) -> str:
    lines: list[str] = []
    for worker, checks in report["workers"].items():
        model = checks["model"]
        lines.append(
            f"{worker:9s} model:{model['status']:7s} selected={model['selected']} observed={model['observed']}"
        )
        if worker == "opencode":
            lines.append(f"{'':9s} source:{model['source']}")
        if checks["context_telemetry"] != "known":
            lines.append(f"{'':9s} context:{checks['context_telemetry']}")
        skills = checks["skills"]
        if skills["status"] != "ok":
            lines.append(f"{'':9s} skills:{skills['status']} missing={skills.get('missing')}")
        deny = checks["deny_profile"]
        if deny["status"] != "ok":
            lines.append(f"{'':9s} deny_profile:{deny['status']} {deny.get('mismatches') or deny.get('reason')}")
    members = report.get("members", {})
    for name, member in members.get("members", {}).items():
        model = member["model"]
        observed = model["observed"]
        detail = f"observed={observed} age={model['age_seconds']}s" if observed else model["reason"]
        lines.append(f"{name} model:{model['status']:7s} {detail} source={model['source']}")
        compact = member.get("compact_limit")
        if compact is not None:
            if compact.get("observed") is not None:
                compact_detail = f"selected={compact.get('selected')} observed={compact.get('observed')}"
            else:
                compact_detail = str(compact.get("reason"))
            lines.append(
                f"{name} compact_limit:{compact['status']:7s} {compact_detail} source={compact.get('source')}")
    if members.get("status") == "unknown":
        lines.append(f"team members: unknown ({members['reason']})")
    for check in report.get("installed_files", []):
        lines.append(f"installed {check['status']} {check['target']} source={check['source']}")
    for finding in report["prose"]:
        if finding["status"] == "drift":
            lines.append(f"drift  {finding['file']}:{finding['line']} {finding['message']}")
        elif finding["status"] == "unknown":
            lines.append(f"unknown {finding['file']} (unreadable)")
    skill_evals = report.get("skill_evals") or {}
    for row in skill_evals.get("missing", []):
        ladders = ", ".join(row.get("ladders") or [])
        lines.append(
            f"warning skill eval missing for {row['model']} "
            f"(ladders: {ladders}); run: {row['command']}"
        )
    names = report.get("creator_names") or {}
    if names.get("status") not in (None, "ok"):
        lines.append(
            f"creator names: {names.get('status')} at {names.get('path')} "
            f"({names.get('format')})"
        )
    rt = report.get("runtime") or {}
    if rt:
        loaded = (rt.get("loaded_commit") or "unknown")[:12]
        lines.append(
            f"runtime mode:{rt.get('mode')} status:{rt.get('status')} "
            f"commit:{loaded} install={rt.get('install_path')}")
        if rt.get("status") == "drift":
            head = (rt.get("head_commit") or "unknown")[:12]
            lines.append(
                f"info   loaded commit {loaded} differs from "
                f"{rt.get('release_ref')} HEAD {head} (informational, not a failure)")
    shadow = report.get("skill_shadow") or {}
    for row in shadow.get("skills", []):
        if row.get("status") == "drift":
            lines.append(
                f"drift  skill {row['name']} differs between {row['repo']} and {row['home']}"
            )
    references = report.get("policy_references") or {}
    for finding in references.get("findings", []):
        lines.append(
            f"drift  {finding['file']}:{finding['line']} {finding['kind']} "
            f"{finding['value']} is not in policy.json"
        )
    public_push = report.get("public_push_protection") or {}
    if public_push.get("status") not in (None, "ok"):
        lines.append(f"public push protection: {public_push.get('status')}")
        for item in public_push.get("missing", []):
            lines.append(f"unknown public push protection reference missing {item}")
        for problem in public_push.get("problems", []):
            key_rows = problem.get("keys", [])
            key_text = ", ".join(
                row.get("key", "") if isinstance(row, dict) else str(row) for row in key_rows
            )
            detail = problem.get("repo") or problem.get("repository") or problem.get("path") or key_text
            lines.append(f"drift  public push protection {problem['kind']} {detail}")
        github = public_push.get("github") or {}
        for repo in github.get("additional_repositories", []):
            lines.append(f"info   public push protection additional public repository {repo}")
        if github.get("status") == "unknown":
            lines.append(f"unknown public push protection github ({github.get('reason')})")
    projects = report.get("projects") or {}
    for offender in projects.get("offenders", []):
        lines.append(
            f"drift  projects {', '.join(offender['reasons'])}: {offender['path']} "
            f"fix: {offender['fix']}"
        )
    if projects.get("status") == "unknown":
        lines.append(f"projects: unknown ({projects.get('reason')})")
    lines.append("drift found" if report["drift"] else "no drift")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="hx doctor", description="Read-only drift report.")
    parser.add_argument("--json", action="store_true", help="print JSON instead of the summary")
    parser.add_argument("--ready", action="store_true",
                        help="one kickoff-readiness verdict; exits 1 with the exact missing pieces")
    args = parser.parse_args(argv)
    if args.ready:
        verdict = ready()
        protection = _public_push_protection_check(_roots(), network=True)
        protection_ok = protection.get("status") != "drift"
        if args.json:
            payload = dict(verdict)
            payload["public_push_protection"] = protection
            print(json.dumps(payload, indent=2))
        elif verdict["ready"]:
            print("ready")
        else:
            print("not ready:")
            for piece in verdict["missing"]:
                print(f"  - {piece}")
        if not args.json and protection.get("status") != "ok":
            print(f"public push protection: {protection.get('status')}")
            for problem in protection.get("problems", []):
                detail = problem.get("repo") or problem.get("repository") or problem.get("path") or problem.get("kind")
                print(f"  - {problem.get('kind')} {detail}")
            github = protection.get("github") or {}
            if github.get("status") == "unknown":
                print(f"  - github unknown: {github.get('reason')}")
        return 0 if verdict["ready"] and protection_ok else 1
    report = doctor()
    print(json.dumps(report, indent=2) if args.json else _summary(report))
    return 1 if report["drift"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
