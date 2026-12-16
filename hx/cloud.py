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

_HEADER_RE = re.compile(r"^(repo|jotarium)\s*:\s*(.*)$", re.IGNORECASE)


def _utcnow() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def parse_job_file(path: Path) -> dict[str, str]:
    lines = path.read_text(encoding="utf-8-sig").splitlines()
    headers: dict[str, str] = {}
    for line in lines[:2]:
        match = _HEADER_RE.match(line)
        if match:
            headers[match[1].lower()] = match[2].strip()
    if not headers.get("repo") or not headers.get("jotarium"):
        raise ValueError(f"job {path.name} must start with 'repo:' and 'jotarium:' headers")
    prompt = "\n".join(lines[2:]).strip()
    if not prompt:
        raise ValueError(f"job {path.name} has an empty prompt")
    return {
        "name": path.stem,
        "filename": path.name,
        "repo": headers["repo"],
        "jotarium": headers["jotarium"],
        "prompt": prompt,
    }


def targets(policy: dict[str, Any]) -> tuple[int, int]:
    settings = devin.cloud_settings(policy)
    cap = settings.get("max_concurrent", 4)
    target = settings.get("target_running", 2)
    if type(cap) is not int or cap < 1:
        raise ValueError("policy.devin.cloud.max_concurrent must be a positive integer")
    if type(target) is not int or target < 0:
        raise ValueError("policy.devin.cloud.target_running must be a non-negative integer")
    return min(target, cap), cap


def run_job(filename: str, slot_name: str, reservation: str) -> int:
    from hx import ocrun, usage

    path = Path(filename)
    try:
        policy = usage.load_policy()
        job = parse_job_file(path)
        result = ocrun.run_devin_cloud(
            job["prompt"], devin.model_for_effort("medium", policy), job["repo"], Path.cwd(),
            title=job["name"], task_id=job["jotarium"], policy=policy,
            queued_job=(path, reservation),
        )
        print(json.dumps(result, indent=2))
        return 0 if result["ok"] else 1
    finally:
        devin.release_slot(devin.cloud_slots_dir() / slot_name, reservation)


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


def status(
    root: Path | None = None,
    policy: dict[str, Any] | None = None,
    now: datetime.datetime | None = None,
) -> dict[str, Any]:
    from hx.usage import load_policy

    root = root.resolve() if root is not None else paths.project_root()
    policy = policy if policy is not None else load_policy()
    now = now or _utcnow()
    model = devin.model_for_effort("medium", policy)
    try:
        target, cap = targets(policy)
        refusal = devin.cloud_refusal(policy, model, now) or devin.cloud_metering_refusal(policy)
        if not refusal and devin.devin_bin(policy) is None:
            refusal = "devin CLI not found (policy.devin.bin)"
    except ValueError as exc:
        target = cap = 0
        refusal = str(exc)

    running = devin.active_cloud_slots(now)
    reserved = {Path(slot["queued"]) for slot in running if slot.get("queued")}
    queue = []
    for path in sorted((root / ".hx" / "cloud-queue").glob("*.md"), key=lambda p: p.name):
        if path in reserved or not path.is_file():
            continue
        try:
            job = parse_job_file(path)
            if (path.parent / "started" / path.name).exists():
                raise ValueError("filename already started, use a new name")
            del job["prompt"]
            queue.append(job)
        except (OSError, ValueError) as exc:
            queue.append({"name": path.stem, "filename": path.name, "error": str(exc)})
    return dict(running=running, target=target, max_concurrent=cap, refusal=refusal, queue=queue)


def fill(
    root: Path | None = None,
    policy: dict[str, Any] | None = None,
    now: datetime.datetime | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    from hx.usage import load_policy

    root = root.resolve() if root is not None else paths.project_root()
    policy = policy if policy is not None else load_policy()
    model = devin.model_for_effort("medium", policy)
    state = status(root, policy, now)
    queue = state.pop("queue")
    running = len(state["running"])
    free = 0 if state["refusal"] else max(0, state["target"] - running)
    started, skipped = [], []
    for job in queue:
        if len(started) >= free:
            break
        if "error" in job:
            skipped.append(job)
            continue
        path = root / ".hx" / "cloud-queue" / job["filename"]
        log = root / ".hx" / "cloud-runs" / f"{path.stem}.log"
        pid = None
        if not dry_run:
            current = now or _utcnow()
            refusal = devin.cloud_refusal(policy, model, current) or devin.cloud_metering_refusal(policy)
            if refusal:
                state["refusal"] = refusal
                break
            info = devin.new_slot_info(root, path.stem, model)
            info["queued"] = str(path)
            slot = devin.acquire_cloud_slot(state["target"], 0, info, now=current)
            if slot is None:
                continue
            try:
                pid = launch_background([
                    bg._python_executable("python") if bg._is_store_python(sys.executable) else sys.executable,
                    "-I", "-B", "-c",
                    "import sys; sys.path.insert(0, sys.argv[1]); from hx.cloud import run_job; "
                    "raise SystemExit(run_job(*sys.argv[2:]))",
                    str(paths.package_root()), str(path), slot.name, info["id"],
                ], root, log)
            except (OSError, ValueError) as exc:
                devin.release_slot(slot, info["id"])
                state["refusal"] = f"could not start {path.name}: {exc}"
                break
        started.append(dict(job, model=model, log=str(log), pid=pid))

    return dict(state, ok=not state["refusal"], dry_run=dry_run, running=running,
                free=free, started=started, skipped=skipped, remaining=len(queue) - len(started))


def fill_command(dry_run: bool = False, as_json: bool = False) -> int:
    result = fill(dry_run=dry_run)
    if as_json:
        print(json.dumps(result, indent=2))
        return 0 if result["ok"] else 1
    action = "cloud fill (dry-run): would start" if dry_run else "cloud fill: started"
    print(f"{action} {len(result['started'])} job(s) "
          f"(running {result['running']}/{result['target']}, remaining {result['remaining']})")
    for item in result["started"]:
        pid = "" if dry_run else f" pid={item['pid']}"
        print(f"  {item['filename']} repo={item['repo']} jotarium={item['jotarium']}{pid} log={item['log']}")
    for item in result["skipped"]:
        print(f"  skipped {item['filename']}: {item['error']}")
    if result["refusal"]:
        print(f"cloud fill refused: {result['refusal']}")
        return 1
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
