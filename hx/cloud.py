"""hx.cloud: queue-backed Devin Cloud session filler and status view."""

from __future__ import annotations

import datetime
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

from hx import bg, devin, paths, spawn

DEFAULT_TARGET_RUNNING = 2
DEFAULT_MAX_CONCURRENT = 4
_HEADER_RE = re.compile(r"^(repo|jotarium)\s*:\s*(.*)$", re.IGNORECASE)


def _utcnow() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def queue_dir(root: Path) -> Path:
    return root / ".hx" / "cloud-queue"


def started_dir(root: Path) -> Path:
    return queue_dir(root) / "started"


def runs_dir(root: Path) -> Path:
    return root / ".hx" / "cloud-runs"


def _queued_files(root: Path) -> list[Path]:
    qdir = queue_dir(root)
    if not qdir.exists():
        return []
    return sorted((p for p in qdir.glob("*.md") if p.is_file()), key=lambda p: p.name)


def parse_job_file(path: Path) -> dict[str, str]:
    lines = path.read_text(encoding="utf-8-sig").splitlines()
    headers: dict[str, str] = {}
    idx = 0
    while idx < len(lines):
        match = _HEADER_RE.match(lines[idx])
        if match:
            key = match.group(1).lower()
            if key not in headers:
                headers[key] = match.group(2).strip()
                idx += 1
                continue
        break
    if not headers.get("repo") or not headers.get("jotarium"):
        raise ValueError(f"job {path.name} must start with 'repo:' and 'jotarium:' headers")
    while idx < len(lines) and not lines[idx].strip():
        idx += 1
    prompt = "\n".join(lines[idx:]).strip()
    if not prompt:
        raise ValueError(f"job {path.name} has an empty prompt")
    return {
        "name": path.stem,
        "filename": path.name,
        "repo": headers["repo"],
        "jotarium": headers["jotarium"],
        "prompt": prompt,
    }


def target_settings(policy: dict[str, Any]) -> tuple[int | None, int | None, str | None]:
    cloud = devin.cloud_settings(policy)
    max_concurrent = cloud.get("max_concurrent", DEFAULT_MAX_CONCURRENT)
    if type(max_concurrent) is not int or max_concurrent < 1:
        return None, None, "policy.devin.cloud.max_concurrent must be a positive integer"
    target_running = cloud.get("target_running", DEFAULT_TARGET_RUNNING)
    if type(target_running) is not int or target_running < 0:
        return None, None, "policy.devin.cloud.target_running must be a non-negative integer"
    return min(target_running, max_concurrent), max_concurrent, None


def preflight_refusal(
    policy: dict[str, Any], model: str, now: datetime.datetime
) -> str | None:
    reason = devin.cloud_refusal(policy, model, now)
    if reason:
        return reason
    reason = devin.cloud_metering_refusal(policy)
    if reason:
        return reason
    if devin.devin_bin(policy) is None:
        return "devin CLI not found (policy.devin.bin)"
    _, _, reason = target_settings(policy)
    return reason


def _python_executable() -> str:
    if sys.platform == "win32":
        if sys.executable and not bg._is_store_python(sys.executable):
            return sys.executable
        return bg._python_executable("python")
    return sys.executable


def build_ocrun_command(
    job: dict[str, str], prompt_file: Path, model: str, root: Path
) -> list[str]:
    return [
        _python_executable(),
        "-m",
        "hx",
        "ocrun",
        "--worker",
        "devin",
        "--cloud",
        "--repo",
        job["repo"],
        "--model",
        model,
        "--cwd",
        str(root),
        "--task-id",
        job["jotarium"],
        "--title",
        job["name"],
        "--pane-unfit",
        "Devin Cloud queue fill",
        "--prompt-file",
        str(prompt_file),
    ]


def launch_background(command: list[str], cwd: Path, log_path: Path) -> int:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    options: dict[str, Any] = {}
    if sys.platform == "win32":
        from hx import windows_job

        job = os.environ.get(windows_job.RUN_JOB_ENV)
        if job:
            windows_job.join_current_process(job)
        options["creationflags"] = subprocess.CREATE_NO_WINDOW
    else:
        options["start_new_session"] = True
    with log_path.open("ab") as log_handle:
        process = spawn.Popen(
            command,
            cwd=str(cwd),
            stdin=subprocess.DEVNULL,
            stdout=log_handle,
            stderr=subprocess.STDOUT,
            close_fds=True,
            **options,
        )
    return process.pid


def _claim_job(src: Path, dest_dir: Path) -> Path | None:
    dest_dir.mkdir(parents=True, exist_ok=True)
    dst = dest_dir / src.name
    try:
        os.rename(src, dst)
    except (FileNotFoundError, FileExistsError):
        return None
    return dst


def fill(
    root: Path | None = None,
    policy: dict[str, Any] | None = None,
    now: datetime.datetime | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    from hx.usage import load_policy

    root = Path(root).resolve() if root is not None else paths.project_root()
    policy = policy if policy is not None else load_policy()
    now = now or _utcnow()
    model = devin.model_for_effort("medium", policy)
    target, max_concurrent, _ = target_settings(policy)
    running_slots = devin.active_cloud_slots(now=now)
    refusal = preflight_refusal(policy, model, now)
    if refusal:
        return {
            "ok": False,
            "refusal": refusal,
            "dry_run": dry_run,
            "target": target or 0,
            "max_concurrent": max_concurrent or 0,
            "running": len(running_slots),
            "free": 0,
            "started": [],
            "skipped": [],
            "remaining": len(_queued_files(root)),
        }

    assert target is not None and max_concurrent is not None
    free = max(0, target - len(running_slots))
    started: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    files = _queued_files(root)

    if free > 0 and files:
        rdir = runs_dir(root)
        sdir = started_dir(root)
        for path in files:
            if len(started) >= free:
                break
            try:
                job = parse_job_file(path)
            except FileNotFoundError:
                continue
            except (ValueError, OSError) as exc:
                skipped.append({"filename": path.name, "error": str(exc)})
                continue
            log_path = rdir / f"{job['name']}.log"
            prompt_path = rdir / f"{job['name']}.prompt.md"
            command = build_ocrun_command(job, prompt_path, model, root)
            if dry_run:
                started.append({
                    "name": job["name"],
                    "filename": job["filename"],
                    "repo": job["repo"],
                    "jotarium": job["jotarium"],
                    "model": model,
                    "log": str(log_path),
                    "pid": None,
                    "command": command,
                })
                continue
            claimed = _claim_job(path, sdir)
            if claimed is None:
                continue
            rdir.mkdir(parents=True, exist_ok=True)
            prompt_path.write_text(job["prompt"], encoding="utf-8")
            pid = launch_background(command, root, log_path)
            started.append({
                "name": job["name"],
                "filename": job["filename"],
                "repo": job["repo"],
                "jotarium": job["jotarium"],
                "model": model,
                "log": str(log_path),
                "started_file": str(claimed),
                "pid": pid,
                "command": command,
            })

    remaining = max(0, len(_queued_files(root)) - (len(started) if dry_run else 0))
    return {
        "ok": True,
        "refusal": None,
        "dry_run": dry_run,
        "target": target,
        "max_concurrent": max_concurrent,
        "running": len(running_slots),
        "free": free,
        "started": started,
        "skipped": skipped,
        "remaining": remaining,
    }


def status(
    root: Path | None = None,
    policy: dict[str, Any] | None = None,
    now: datetime.datetime | None = None,
) -> dict[str, Any]:
    from hx.usage import load_policy

    root = Path(root).resolve() if root is not None else paths.project_root()
    policy = policy if policy is not None else load_policy()
    now = now or _utcnow()
    model = devin.model_for_effort("medium", policy)
    target, max_concurrent, _ = target_settings(policy)
    running_slots = devin.active_cloud_slots(now=now)
    refusal = preflight_refusal(policy, model, now)
    queue: list[dict[str, str]] = []
    for path in _queued_files(root):
        try:
            job = parse_job_file(path)
            queue.append({
                "name": job["name"],
                "filename": job["filename"],
                "repo": job["repo"],
                "jotarium": job["jotarium"],
            })
        except (ValueError, OSError) as exc:
            queue.append({"name": path.stem, "filename": path.name, "error": str(exc)})
    return {
        "running": running_slots,
        "target": target or 0,
        "max_concurrent": max_concurrent or 0,
        "refusal": refusal,
        "queue": queue,
    }


def fill_command(dry_run: bool = False, as_json: bool = False) -> int:
    result = fill(dry_run=dry_run)
    if as_json:
        print(json.dumps(result, indent=2))
        return 0 if result["ok"] else 1
    if not result["ok"]:
        print(f"cloud fill refused: {result['refusal']}")
        return 1
    if dry_run:
        count = len(result["started"])
        print(
            f"cloud fill (dry-run): would start {count} job(s) "
            f"(running {result['running']}/{result['target']}, remaining {result['remaining']})"
        )
        for item in result["started"]:
            print(
                f"  {item['filename']} repo={item['repo']} "
                f"jotarium={item['jotarium']} log={item['log']}"
            )
    else:
        count = len(result["started"])
        print(
            f"cloud fill: started {count} job(s) "
            f"(running {result['running']}/{result['target']}, remaining {result['remaining']})"
        )
        for item in result["started"]:
            print(
                f"  {item['filename']} repo={item['repo']} "
                f"jotarium={item['jotarium']} pid={item['pid']} log={item['log']}"
            )
    for item in result["skipped"]:
        print(f"  skipped {item['filename']}: {item['error']}")
    return 0


def status_command(as_json: bool = False) -> int:
    info = status()
    if as_json:
        print(json.dumps(info, indent=2))
        return 0
    print(
        f"Devin Cloud: {len(info['running'])}/{info['target']} running "
        f"(max {info['max_concurrent']}), {len(info['queue'])} queued"
    )
    if info["refusal"]:
        print(f"Refusal: {info['refusal']}")
    print("Running:")
    if not info["running"]:
        print("  (none)")
    else:
        for slot in info["running"]:
            title = slot.get("title") or slot.get("id") or "unknown"
            model = slot.get("model") or "unknown"
            taken = slot.get("taken_at") or ""
            expires = slot.get("expires_at") or ""
            print(f"  {title} model={model} taken_at={taken} expires_at={expires}")
    print("Queue:")
    if not info["queue"]:
        print("  (empty)")
    else:
        for item in info["queue"]:
            if "error" in item:
                print(f"  {item['filename']} (invalid: {item['error']})")
            else:
                print(
                    f"  {item['filename']} repo={item['repo']} jotarium={item['jotarium']}"
                )
    return 0
