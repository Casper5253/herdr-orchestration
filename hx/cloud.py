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

from hx import bg, cloud_worker, devin, host, paths, spawn, team_structure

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
    return dict(running=running, target=target, max_concurrent=cap, refusal=refusal,
                queue=_queue(root, reserved))


def _queue(root: Path, reserved: set[Path]) -> list[dict[str, Any]]:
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
    return queue


def _fill_worker_slots(
    queue: list[dict[str, Any]], slots: list[dict[str, Any]], root: Path,
    registry: Path, dry_run: bool, refusal: str | None,
) -> dict[str, Any]:
    cloud_worker.expire_pending(slots)
    running = sum(entry["status"] == "busy" for entry in slots)
    free = sum(cloud_worker.can_claim(entry) for entry in slots) if not refusal else 0
    busy = cloud_worker.busy_tasks(slots)
    started, skipped = [], []
    assigned: set[str] = set()
    for job in queue:
        if "error" in job:
            skipped.append(job)
            continue
        task_id = job["jotarium"]
        if refusal or task_id.casefold() in busy:
            continue
        source = root / ".hx" / "cloud-queue" / job["filename"]
        log = root / ".hx" / "cloud-runs" / f"{source.stem}.log"
        if dry_run:
            entry = next((slot for slot in slots if slot["slot"] not in assigned
                          and cloud_worker.can_claim(slot, job["repo"])), None)
        else:
            try:
                entry = cloud_worker.claim_available_slot(task_id, job["repo"], source, registry)
            except (OSError, ValueError, RuntimeError) as exc:
                refusal = f"could not reserve {source.name}: {exc}"
                break
        if entry is None:
            continue
        branch = cloud_worker.worker_branch(task_id)
        pid = None
        if not dry_run:
            reservation = entry["reservation"]
            try:
                prepared_dir = root / ".hx" / "cloud-worker-runs"
                prepared_dir.mkdir(parents=True, exist_ok=True)
                prepared = prepared_dir / f"{source.stem}-{reservation}.md"
                current = parse_job_file(source)
                if (current["repo"], current["jotarium"]) != (job["repo"], task_id):
                    raise ValueError("queue headers changed during reservation")
                prepared.write_text(cloud_worker.worker_prompt(current["prompt"], job["repo"], branch), encoding="utf-8")
                command = cloud_worker.background_command(
                    entry["slot"], prepared, task_id, source, reservation, registry,
                )
                if bg._is_store_python(sys.executable):
                    command[0] = bg._python_executable("python")
                pid = launch_background(command, root, log)
            except (OSError, ValueError, RuntimeError) as exc:
                cloud_worker.release_busy_slot(entry["slot"], reservation, registry)
                refusal = f"could not start {source.name}: {exc}"
                break
        assigned.add(entry["slot"])
        busy.add(task_id.casefold())
        started.append(dict(job, worker_slot=entry["slot"], session_id=entry["session_id"],
                            branch=branch, log=str(log), pid=pid))

    return dict(
        ok=not refusal, dry_run=dry_run, running=running, target=len(slots),
        max_concurrent=len(slots), free=free, started=started, skipped=skipped,
        remaining=len(queue) - len(started), worker_slots=len(slots), refusal=refusal,
    )


def _read_fill_registry(registry: Path) -> dict[str, Any] | None:
    try:
        return cloud_worker.load_registry(registry, missing_ok=False)
    except FileNotFoundError:
        if os.environ.get(cloud_worker.REGISTRY_ENV):
            raise
        return None


def fill(
    root: Path | None = None,
    policy: dict[str, Any] | None = None,
    now: datetime.datetime | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    from hx.usage import load_policy

    root = root.resolve() if root is not None else paths.project_root()
    policy = policy if policy is not None else load_policy()
    registry = cloud_worker.registry_path().resolve()
    try:
        worker_registry = _read_fill_registry(registry)
    except (OSError, ValueError) as exc:
        return _fill_worker_slots(
            _queue(root, set()), [], root, registry, dry_run, f"cannot read Devin cloud worker registry: {exc}",
        )
    if worker_registry is None and policy.get("team_v1") and os.environ.get("HC_TERMINAL_ID"):
        detected = host.HcHost()
        try:
            own = detected.own()
            roster = detected.team(own["team"] + "-") if own else {}
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
            roster = {}
        if not roster or team_structure.v1_seats(policy, (m.get("role") for m in roster.values())):
            return _fill_worker_slots(
                _queue(root, set()), [], root, registry, dry_run,
                "v1 cloud fill requires the existing Free slot registry",
            )
    if worker_registry is not None:
        slots = worker_registry["slots"]
        refusal = None
        if not slots:
            refusal = "no reusable Devin cloud worker slots are registered"
        elif not cloud_worker.enabled(policy):
            refusal = "Devin cloud is disabled by policy"
        elif not dry_run and devin.devin_bin(policy) is None:
            refusal = "devin CLI not found (policy.devin.bin)"
        return _fill_worker_slots(_queue(root, set()), slots, root, registry, dry_run, refusal)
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
        slot = f" slot={item['worker_slot']}" if "worker_slot" in item else ""
        print(f"  {item['filename']} repo={item['repo']} jotarium={item['jotarium']}{slot}{pid} log={item['log']}")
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
