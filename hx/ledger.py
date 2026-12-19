"""hx.ledger: atomic task ledger with file ownership and locking.

The ledger lives in ``<repo>/.hx/ledger.json``; cross-agent leases live in
``~/.herdr-team/state/leases.json`` with three maps: ``files`` partitioned per
project root (only this project's partition is rebuilt on mutation),
``sessions`` (per-agent session leases and compaction operations) and
``deliveries`` (per-target send reservations). Every mutation takes the repo lock (``.hx/ledger.lock``)
and, because leases.json is machine-wide, a shared lock next to leases.json
(``leases.lock``) in a stable order. Lock files record the owning pid; a lock
is only stolen when its pid is dead (never a live lock by age alone).

Closing a task goes through :meth:`Ledger.complete_task`: the revision of the
closing transition is computed inside the lock, the checkpoint is written with
it, and only then is the ledger committed at that revision.
"""

from __future__ import annotations

import contextlib
import datetime
import errno
import json
import os
import subprocess
import time
from pathlib import Path
from typing import Any, Callable, Iterator

from hx import paths
from hx import spawn


def is_persistent_method(method: str | None) -> bool:
    return method in {"persistent", "persistent-devin"}


class OwnershipConflict(Exception):
    """Raised when a file is already owned by another open task."""


class TaskNotFound(Exception):
    """Raised when a task id does not exist in the ledger."""


class SessionLeaseConflict(Exception):
    """Raised when a session lease blocks this agent from being dispatched to."""


class LockTimeout(Exception):
    """Raised when the O_EXCL lock cannot be acquired."""


def _repo_root() -> Path:
    return paths.project_root()


def _env_path(var: str, default: Path) -> Path:
    value = os.environ.get(var)
    return Path(value) if value else default


def default_ledger_path() -> Path:
    return _env_path("HX_LEDGER_PATH", _repo_root() / ".hx" / "ledger.json")


def default_leases_path() -> Path:
    return _env_path(
        "HX_LEASES_PATH",
        Path.home() / ".herdr-team" / "state" / "leases.json",
    )


def default_lock_path() -> Path:
    return _env_path("HX_LOCK_PATH", _repo_root() / ".hx" / "ledger.lock")


def _utcnow() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


COMPACTION_STATES = frozenset({"compacting", "compact-unknown"})
RESET_STATES = frozenset({"resetting", "reset-unknown"})
DELIVERY_STALE_SECONDS = 300.0


def _timestamp(value: Any) -> datetime.datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=datetime.timezone.utc)


def compaction_operations(
    sessions: dict[str, Any], agent: str, session_id: str | None = None
) -> list[tuple[str, dict[str, Any]]]:
    found: list[tuple[str, dict[str, Any]]] = []
    for key, entry in sessions.items():
        if not isinstance(entry, dict):
            continue
        if entry.get("agent") != agent or "token" not in entry:
            continue
        if entry.get("state") not in COMPACTION_STATES:
            continue
        held_sid = str(entry.get("session_id") or key)
        if session_id and held_sid and held_sid != session_id:
            continue
        found.append((key, entry))
    return found


def delivery_hold(
    leases: dict[str, Any], agent: str, now: datetime.datetime | None = None
) -> dict[str, Any] | None:
    """A live per-target send reservation, or None when absent or stale.

    ``acquired_at`` alone bounds the reservation: it is never renewed, so it
    covers the whole send plus evidence read. A stamp the reader cannot
    parse counts as abandoned — a reservation must expire, never block a
    pane forever. ``heartbeat_at`` is read only for entries older writers
    left behind.
    """
    entry = leases.get("deliveries", {}).get(agent)
    if not isinstance(entry, dict):
        return None
    stamp = _timestamp(entry.get("acquired_at") or entry.get("heartbeat_at"))
    if stamp is None:
        return None
    if ((now or _utcnow()) - stamp).total_seconds() > DELIVERY_STALE_SECONDS:
        return None
    return entry


def key_stream_reason(
    leases: dict[str, Any],
    agent: str,
    session_id: str | None = None,
    now: datetime.datetime | None = None,
    *,
    control: bool = False,
) -> tuple[str, str] | None:
    """Why a new key stream must not start on this pane, or None.

    The one admission rule every path that types into a pane checks inside
    the leases lock — a send reservation, a guarded or quick compaction, a
    reset — so two key streams can never reach one pane. ``("blocked",
    reason)`` means a durable operation owns the pane; ``("busy", reason)``
    means a short-lived stream may clear inside a caller's wait window.
    Control can bypass session-operation holds for recovery, but still owns
    a delivery reservation so new compaction/reset streams wait for it.
    """
    if not control:
        sessions = leases.get("sessions", {})
        operations = compaction_operations(sessions, agent, session_id)
        if operations:
            _key, operation = operations[0]
            return "blocked", f"compaction {operation.get('phase') or operation.get('state')}"
        for entry in sessions.values():
            if (isinstance(entry, dict) and entry.get("agent") == agent
                    and entry.get("state") in RESET_STATES):
                return "busy", f"reset {entry.get('state')}"
    if delivery_hold(leases, agent, now) is not None:
        return "busy", "delivery in flight"
    return None


def _canonical_path(path: str | Path) -> str:
    """Return a normalised, case-folded absolute path for ownership checks.

    On Windows ``os.path.normcase`` lowercases the path, which matches the
    case-insensitive filesystem. The result is always absolute so that
    relative paths entered from different working directories collide correctly.
    """
    return os.path.normcase(os.path.normpath(os.path.abspath(str(path))))


def _partition_files(files: dict[str, Any]) -> dict[str, dict[str, Any]]:
    partitioned: dict[str, dict[str, Any]] = {}
    for path, lease in dict(files or {}).items():
        if isinstance(lease, dict) and "task_id" in lease:
            parent = os.path.dirname(str(path)) or "."
            partitioned.setdefault(_canonical_path(parent), {})[path] = lease
        else:
            partitioned[path] = lease if isinstance(lease, dict) else {}
    return partitioned


def _git_head(repo_root: Path) -> str:
    try:
        out = spawn.check_output(
            ["git", "rev-parse", "HEAD"],
            cwd=str(repo_root),
            stderr=subprocess.DEVNULL,
            timeout=10,
        )
        return out.decode("utf-8").strip()
    except Exception:
        return ""


def _run_git(args: list[str], cwd: Path) -> tuple[int, str, str]:
    try:
        proc = spawn.run(
            ["git", *args],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=30,
        )
        return proc.returncode, proc.stdout, proc.stderr
    except Exception as exc:
        return 1, "", str(exc)


def _atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def _load_json(path: Path) -> Any:
    if not path.exists():
        return None
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


@contextlib.contextmanager
def _recovery_guard(lock_path: Path) -> Iterator[bool]:
    """Try the stable kernel lock without extending the caller's deadline."""
    guard_path = lock_path.with_name(lock_path.name + ".recover")
    fd = os.open(guard_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno not in {errno.EACCES, errno.EAGAIN}:
                raise
            yield False
        else:
            yield True
    finally:
        os.close(fd)


def _try_create_lock(lock_path: Path, payload: bytes) -> bool:
    try:
        fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        return False
    try:
        os.write(fd, payload)
        os.fsync(fd)
    finally:
        os.close(fd)
    return True


def _acquire_lock(lock_path: Path, stale_seconds: float = 60.0, retries: int = 100, delay: float = 0.05) -> None:
    """Acquire an O_EXCL lock file, stealing it only when the owner pid is dead.

    A live lock is never stolen by age alone: the waiting never takes the lock
    until the holder releases it or the waiting retries are exhausted. Lock
    files without a parsable pid (corrupt or very old format) fall back to the
    old age-based staleness rule. Dead-owner recovery is serialized under a
    kernel-owned lock on a stable sibling file so two waiters cannot both
    remove and re-enter on the same dead lock.
    """
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + (retries * delay) + 1.0
    payload = json.dumps({"pid": os.getpid(), "ts": _utcnow().isoformat()}).encode("utf-8")
    while time.monotonic() < deadline:
        if _try_create_lock(lock_path, payload):
            return
        if _stealable(lock_path, stale_seconds):
            with _recovery_guard(lock_path) as acquired:
                if acquired and _stealable(lock_path, stale_seconds):
                    try:
                        os.remove(lock_path)
                    except FileNotFoundError:
                        pass
                    except PermissionError as exc:
                        # A concurrent Windows reader can briefly deny deletion.
                        if getattr(exc, "winerror", None) != 32:
                            raise
                    else:
                        if _try_create_lock(lock_path, payload):
                            return
        time.sleep(delay)
    raise LockTimeout(f"Could not acquire lock {lock_path}")


def _stealable(lock_path: Path, stale_seconds: float) -> bool:
    try:
        info = json.loads(lock_path.read_text(encoding="utf-8"))
    except Exception:
        info = None
    pid = info.get("pid") if isinstance(info, dict) else None
    if isinstance(pid, int) and pid > 0:
        return not _pid_alive(pid)
    try:
        age = time.time() - lock_path.stat().st_mtime
    except FileNotFoundError:
        return False
    return age > stale_seconds


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        import ctypes

        k32 = ctypes.windll.kernel32
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        handle = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            # Access denied means the process exists but is not queryable.
            return bool(ctypes.GetLastError() == 5)
        try:
            exit_code = ctypes.c_ulong()
            if not k32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return True
            return exit_code.value == 259
        finally:
            k32.CloseHandle(handle)
    except AttributeError:
        try:
            os.kill(pid, 0)
            return True
        except (OSError, ProcessLookupError):
            return False
    except Exception:
        return True


def _release_lock(lock_path: Path, attempts: int = 50, delay: float = 0.02) -> None:
    # On Windows a waiter reading the lock's pid briefly holds the file open, and
    for attempt in range(attempts):
        try:
            os.remove(lock_path)
            return
        except FileNotFoundError:
            return
        except PermissionError:
            if attempt == attempts - 1:
                raise
            time.sleep(delay)


class LeaseLock:

    def __init__(self, lock_path: Path | None = None, stale_seconds: float = 60.0):
        self.lock_path = lock_path if lock_path is not None else default_lock_path()
        self.stale_seconds = stale_seconds

    def __enter__(self) -> "LeaseLock":
        _acquire_lock(self.lock_path, stale_seconds=self.stale_seconds)
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        _release_lock(self.lock_path)


class DualLock:
    """Hold several O_EXCL locks in a stable order; release in reverse.

    Every ledger mutation takes the repo lock first, then the shared
    machine-wide leases lock, so two projects sharing leases.json can never
    deadlock against each other.
    """

    def __init__(self, lock_paths: list[Path], stale_seconds: float = 60.0):
        paths: list[Path] = []
        for path in lock_paths:
            if path not in paths:
                paths.append(Path(path))
        self.lock_paths = paths
        self.stale_seconds = stale_seconds

    def __enter__(self) -> "DualLock":
        acquired: list[Path] = []
        try:
            for path in self.lock_paths:
                _acquire_lock(path, stale_seconds=self.stale_seconds)
                acquired.append(path)
        except BaseException:
            for path in reversed(acquired):
                _release_lock(path)
            raise
        self._acquired = acquired
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        for path in reversed(getattr(self, "_acquired", self.lock_paths)):
            _release_lock(path)


class Ledger:

    OPEN_STATUSES = {"open", "assigned", "in_progress", "review"}
    CLOSED_STATUSES = {"done", "failed", "blocked"}
    SESSION_LEASE_STATES = {"held", "compact-unknown"}

    def __init__(
        self,
        ledger_path: Path | str | None = None,
        leases_path: Path | str | None = None,
        lock_path: Path | str | None = None,
        repo_root: Path | str | None = None,
    ):
        self.ledger_path = (
            Path(ledger_path) if ledger_path is not None else default_ledger_path()
        )
        self.leases_path = (
            Path(leases_path) if leases_path is not None else default_leases_path()
        )
        self.lock_path = Path(lock_path) if lock_path is not None else default_lock_path()
        env_leases_lock = os.environ.get("HX_LEASES_LOCK_PATH")
        self.leases_lock_path = (
            Path(env_leases_lock)
            if env_leases_lock
            else self.leases_path.parent / "leases.lock"
        )
        self.repo_root = Path(repo_root) if repo_root is not None else _repo_root()

    def _dual_lock(self) -> DualLock:
        return DualLock([self.lock_path, self.leases_lock_path])

    def _leases_lock(self) -> LeaseLock:
        return LeaseLock(self.leases_lock_path)

    def mutate_leases(self, mutator: Callable[[dict[str, Any]], Any]) -> Any:
        """Apply ``mutator(leases_data)`` to leases.json under the shared lock.

        leases.json is machine-wide and read/written by hx.context outside the
        ledger flow, so any leases change must go through here, never through
        a repo-only lock. The shared lock is held for the whole call: never
        call herdr commands or model operations from inside ``mutator``.
        Other agents sleep while the caller computes.
        """
        with self._leases_lock():
            data = self._load_leases()
            result = mutator(data)
            self._save_leases(data)
            return result

    def admit_delivery(
        self,
        agent: str,
        holder: str,
        session_id: str | None = None,
        wait_seconds: float = 0.0,
        *,
        control: bool = False,
    ) -> tuple[bool, str]:
        """Reserve a target for one send, or report why it must wait.

        The compaction check and the delivery reservation share one short leases
        lock. Host I/O never runs here; the caller sends outside the lock and
        releases the reservation afterwards. Control bypasses session-operation
        holds but still serializes with every other delivery.
        """
        deadline = time.monotonic() + max(0.0, wait_seconds)
        while True:
            status, reason = self.mutate_leases(
                lambda leases: self._admit_delivery_locked(
                    leases, agent, holder, session_id, control=control)
            )
            if status != "busy":
                return status == "admitted", reason
            if time.monotonic() >= deadline:
                return False, reason
            time.sleep(.1)

    def _admit_delivery_locked(
        self, leases: dict[str, Any], agent: str, holder: str, session_id: str | None,
        *, control: bool = False,
    ) -> tuple[str, str]:
        now = _utcnow()
        verdict = key_stream_reason(leases, agent, session_id, now, control=control)
        if verdict is not None:
            return verdict
        leases.setdefault("deliveries", {})[agent] = {
            "agent": agent,
            "holder": holder,
            "session_id": session_id,
            "acquired_at": now.isoformat(),
        }
        return "admitted", ""

    def release_delivery(self, agent: str, holder: str) -> bool:
        def release(leases: dict[str, Any]) -> bool:
            entry = leases.get("deliveries", {}).get(agent)
            if not isinstance(entry, dict) or entry.get("holder") != holder:
                return False
            del leases["deliveries"][agent]
            return True

        return self.mutate_leases(release)

    def mutate_leases_with_repo(
        self,
        mutator: Callable[[dict[str, Any], dict[str, Any]], Any],
    ) -> Any:
        """Task-bound leases changes: ``mutator(ledger_data, leases_data)``.

        Acquires the repo lock first, then the shared leases lock (the same
        stable order as every ledger mutation), and commits both files at the
        end. Rules are the same as for :meth:`mutate_leases`: no herdr or
        model work while the locks are held.
        """
        with self._dual_lock():
            ledger_data = self._load_ledger()
            leases_data = self._load_leases()
            result = mutator(ledger_data, leases_data)
            self._save(ledger_data, leases_data)
            return result

    def _ensure_dirs(self) -> None:
        self.ledger_path.parent.mkdir(parents=True, exist_ok=True)
        self.leases_path.parent.mkdir(parents=True, exist_ok=True)

    def _load_ledger(self) -> dict[str, Any]:
        data = _load_json(self.ledger_path)
        if data is None:
            return {"rev": 0, "tasks": {}}
        if "tasks" not in data:
            data = {"rev": 0, "tasks": data}
        return data

    def _load_leases(self) -> dict[str, Any]:
        data = _load_json(self.leases_path)
        if data is None:
            data = {}
        if "files" not in data:
            data["files"] = {}
        if "sessions" not in data:
            data["sessions"] = {}
        if not isinstance(data.get("deliveries"), dict):
            data["deliveries"] = {}
        data["files"] = _partition_files(data["files"])
        return data

    def _project_partition_key(self) -> str:
        return _canonical_path(self.repo_root)

    def _ledger_identity(self) -> str:
        return _canonical_path(self.ledger_path)

    def _save(self, ledger: dict[str, Any], leases: dict[str, Any]) -> None:
        self._ensure_dirs()
        _atomic_write_json(self.ledger_path, ledger)
        _atomic_write_json(self.leases_path, leases)
        from hx import task_index

        task_index.sync_repo(
            repo_root=self.repo_root,
            ledger_path=self.ledger_path,
            tasks=list(ledger.get("tasks", {}).values()),
            open_statuses=self.OPEN_STATUSES,
        )

    def _save_leases(self, leases: dict[str, Any]) -> None:
        self.leases_path.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write_json(self.leases_path, leases)

    def _recompute_leases(
        self,
        ledger: dict[str, Any],
        existing: dict[str, Any],
    ) -> dict[str, Any]:
        key = self._project_partition_key()
        partitions = dict(existing.get("files", {}))
        mine: dict[str, Any] = {}
        for task_id, task in ledger.get("tasks", {}).items():
            if task.get("status") in self.CLOSED_STATUSES or task.get("released"):
                continue
            owner = task.get("owner", "")
            worktree = task.get("worktree")
            canonical_worktree = _canonical_path(worktree) if worktree else None
            for f in task.get("files", []):
                fkey = _canonical_path(f)
                mine[fkey] = {
                    "task_id": task_id,
                    "owner": owner,
                    "worktree": canonical_worktree,
                    "leased_at": task.get("updated", _utcnow().isoformat()),
                }
        partitions[key] = mine
        leases: dict[str, Any] = {
            "files": partitions,
            "sessions": existing.get("sessions", {}),
            "deliveries": existing.get("deliveries", {}),
        }
        return leases

    def _check_conflicts(
        self,
        files: list[str],
        ledger: dict[str, Any],
        exclude_task_id: str | None = None,
        new_worktree: str | None = None,
    ) -> None:
        # Derive active claims from the locked ledger rather than the cached
        # leases partition, which can lag after an interrupted publication.
        primary = _canonical_path(self.repo_root)
        new_wt = _canonical_path(new_worktree) if new_worktree else primary
        wanted = {_canonical_path(f): f for f in files}
        if not wanted:
            return
        for task_id, task in ledger.get("tasks", {}).items():
            if task_id == exclude_task_id:
                continue
            if task.get("status") in self.CLOSED_STATUSES or task.get("released"):
                continue
            task_wt_raw = task.get("worktree")
            task_wt = _canonical_path(task_wt_raw) if task_wt_raw else primary
            if task_wt != new_wt:
                # Different worktrees may clone the same files in parallel.
                continue
            for existing_file in task.get("files", []):
                key = _canonical_path(existing_file)
                if key in wanted:
                    raise OwnershipConflict(
                        f"{wanted[key]} is owned by task {task_id} ({task.get('owner', '')})"
                    )

    def _verify_worktree(self, worktree: str | None) -> None:
        if not worktree:
            return
        if not (self.repo_root / ".git").exists():
            return
        claimed = _canonical_path(worktree)
        rc, out, err = _run_git(["worktree", "list", "--porcelain"], self.repo_root)
        if rc != 0:
            # Fail closed: if git cannot enumerate worktrees we cannot verify
            raise ValueError(
                f"cannot verify git worktrees for {self.repo_root}: {err.strip() or 'git failed'}"
            )
        entries = {
            _canonical_path(line[len("worktree "):].strip())
            for line in out.splitlines()
            if line.startswith("worktree ")
        }
        if claimed not in entries:
            raise ValueError(f"{worktree} is not a git worktree of this repo")

    def _next_rev(self, ledger: dict[str, Any]) -> int:
        ledger["rev"] = ledger.get("rev", 0) + 1
        return ledger["rev"]

    def add_task(
        self,
        task_id: str,
        title: str,
        owner: str,
        files: list[str],
        depends: list[str] | None = None,
        base_commit: str | None = None,
        worktree: str | None = None,
        model: str | None = None,
        effort: str | None = None,
        method: str | None = None,
        review_required: bool = False,
        jotarium: str | None = None,
        weight: str | None = None,
    ) -> dict[str, Any]:
        with self._dual_lock():
            ledger = self._load_ledger()
            leases = self._load_leases()
            if task_id in ledger.get("tasks", {}):
                raise OwnershipConflict(f"Task {task_id} already exists")
            self._verify_worktree(worktree)
            file_base = Path(worktree) if worktree else self.repo_root
            canonical_files = [_canonical_path(Path(file_base) / f) for f in files]
            self._check_conflicts(canonical_files, ledger, new_worktree=worktree)
            now = _utcnow().isoformat()
            task: dict[str, Any] = {
                "id": task_id,
                "title": title,
                "owner": owner,
                "model": model,
                "effort": effort,
                "method": method,
                "files": canonical_files,
                "depends": list(depends) if depends else [],
                "status": "open",
                "review_required": bool(review_required),
                "attempts": 0,
                "created": now,
                "updated": now,
                "checkpoint": None,
                "base_commit": base_commit if base_commit is not None else _git_head(self.repo_root),
                "worktree": worktree,
                "rev": 1,
            }
            if weight is not None:
                weight = weight.strip().lower()
                if weight not in {"heavy", "light"}:
                    raise ValueError("weight must be heavy or light")
                task["weight"] = weight
            if jotarium is not None:
                value = jotarium.strip().upper()
                if (len(value) < 3 or value[0] not in "PFQ"
                        or value[1] != "-" or not value[2:].isdigit()):
                    raise ValueError("jotarium ref must look like Q-123, P-4 or F-401")
                task["jotarium"] = value
            ledger["tasks"][task_id] = task
            self._next_rev(ledger)
            leases = self._recompute_leases(ledger, leases)
            self._save(ledger, leases)
            return task

    def update_task_files(
        self,
        task_id: str,
        add: list[str] | None = None,
        remove: list[str] | None = None,
    ) -> dict[str, Any]:
        added_raw = list(add or [])
        removed_raw = list(remove or [])
        if not added_raw and not removed_raw:
            raise ValueError("nothing to change: pass paths to add or remove")
        with self._dual_lock():
            ledger = self._load_ledger()
            leases = self._load_leases()
            task = ledger.get("tasks", {}).get(task_id)
            if task is None:
                raise TaskNotFound(task_id)
            worktree = task.get("worktree")
            self._verify_worktree(worktree)
            file_base = Path(worktree) if worktree else self.repo_root
            added = [_canonical_path(Path(file_base) / f) for f in added_raw]
            removed = {_canonical_path(Path(file_base) / f) for f in removed_raw}
            self._check_conflicts(
                added,
                ledger,
                exclude_task_id=task_id,
                new_worktree=worktree,
            )
            previous = list(task.get("files", []))
            files = [f for f in previous if f not in removed]
            files.extend(f for f in added if f not in files)
            task["files"] = files
            # Ownership is cumulative for the whole task lifetime: a path once
            # owned stays ownership evidence even when removed before close.
            cumulative = list(task.get("files_cumulative") or [])
            for candidate in previous + added:
                if candidate not in cumulative:
                    cumulative.append(candidate)
            task["files_cumulative"] = cumulative
            task["updated"] = _utcnow().isoformat()
            task["rev"] = task.get("rev", 0) + 1
            self._next_rev(ledger)
            leases = self._recompute_leases(ledger, leases)
            self._save(ledger, leases)
            return task

    @staticmethod
    def _resolve_session(sessions: dict[str, Any], agent: str) -> tuple[str | None, dict[str, Any] | None]:
        if agent in sessions:
            return agent, sessions[agent]
        for key, entry in sessions.items():
            if isinstance(entry, dict) and entry.get("agent") == agent:
                return key, entry
        return None, None

    def assign_task(
        self,
        task_id: str,
        owner: str,
        worktree: str | None = None,
        method: str | None = None,
        agent: str | None = None,
        seat: dict[str, Any] | None = None,
        reseat=None,
    ) -> dict[str, Any]:
        # The pre-task evidence scan is bounded local disk work staged outside
        # the dual lock; the immutable acquisition binding is committed inside
        # authoritative ledger task state in the same transition as the
        # assignment itself, so no worker can ever observe the assignment
        # before its evidence is decided — and a persistence failure still
        # commits the durable ineligible binding.
        from hx import pretask

        evidence = None
        ineligible_reason = "acquisition-unverified"
        if seat is not None:
            try:
                evidence = pretask.prepare(self, task_id, owner, seat, reseat=reseat)
            except Exception:
                evidence = None
            if evidence is None:
                ineligible_reason = "capture-ineligible"
        with self._dual_lock():
            ledger = self._load_ledger()
            leases = self._load_leases()
            task = ledger.get("tasks", {}).get(task_id)
            if task is None:
                raise TaskNotFound(task_id)
            self._verify_worktree(worktree if worktree is not None else task.get("worktree"))
            sessions = leases["sessions"]
            if is_persistent_method(method):
                if not agent:
                    raise ValueError(f"{method} assignment requires --agent")
                # Reserve the seat even when the worker has no session yet.
                project = self._ledger_identity()
                key, entry = self._resolve_session(sessions, agent)
                if entry is not None:
                    if entry.get("state") in ("compacting", "compact-unknown"):
                        raise SessionLeaseConflict(
                            f"Agent {agent} session is {entry['state']}; refusing dispatch"
                        )
                    reserved_task = entry.get("task_id")
                    same_task = (
                        reserved_task == task_id
                        and entry.get("project") == project
                    )
                    if (
                        "token" not in entry
                        and reserved_task is not None
                        and not same_task
                    ):
                        raise SessionLeaseConflict(
                            f"Agent {agent} session is reserved for task {reserved_task} "
                            f"by {entry.get('holder')}; refusing dispatch for task {task_id}"
                        )
                    entry_holder = entry.get("holder")
                    if entry_holder and entry_holder != owner:
                        raise SessionLeaseConflict(
                            f"Agent {agent} session is held by {entry_holder}; "
                            f"refusing dispatch"
                        )
                    if "token" in entry:
                        # hx.context owns this compaction lease and verifies its
                        sessions[key] = {**entry, "state": "held"}
                    else:
                        if key != agent:
                            sessions.pop(key, None)
                        sessions[agent] = {
                            "agent": agent,
                            "session_id": entry.get("session_id"),
                            "holder": owner,
                            "state": "held",
                            "acquired": _utcnow().isoformat(),
                            "task_id": task_id,
                            "project": project,
                        }
                else:
                    sessions[agent] = {
                        "agent": agent,
                        "session_id": None,
                        "holder": owner,
                        "state": "held",
                        "acquired": _utcnow().isoformat(),
                        "task_id": task_id,
                        "project": project,
                    }
            if worktree is not None:
                task["worktree"] = worktree
            if method is not None:
                task["method"] = method
            canonical_files = task.get("files", [])
            self._check_conflicts(
                canonical_files,
                ledger,
                exclude_task_id=task_id,
                new_worktree=task.get("worktree"),
            )
            # Atomic with the assignment: exactly one immutable acquisition
            # binding in authoritative ledger state, inside the SAME save that
            # publishes the assignment — verified proof or a durable
            # ineligible marker. Capture applies only to a genuinely fresh
            # first acquisition: never a retry, re-claim or reopen of a task
            # already assigned, in flight or closed, never when a binding
            # already exists, and never when the task state changed while
            # evidence was being staged. Even a total persistence failure
            # leaves the durable ineligible binding inside this transition,
            # so no later reattempt can manufacture proof.
            fresh = (
                task.get("acquisition") is None
                and not task.get("assigned_once")
                and task.get("status") == "open"
            )
            if fresh:
                # evidence staged against a task state that has since changed
                # under the lock is stale: the acquisition still binds, but
                # durably ineligible rather than to unverifiable evidence
                usable = evidence
                if usable is not None and task.get("rev", 0) != usable.get("staged_rev"):
                    usable = None
                    ineligible_reason = "task-changed-while-staging"
                try:
                    pretask.commit(self, task_id, owner, usable, ineligible_reason,
                                   task=task)
                except Exception:
                    pass
                if task.get("acquisition") is None:
                    task["acquisition"] = pretask.acquisition_binding(
                        None, task_id, owner, "persistence-failed")
            task["assigned_once"] = True
            task["owner"] = owner
            task["status"] = "assigned"
            task.pop("released", None)
            task["updated"] = _utcnow().isoformat()
            task["rev"] = task.get("rev", 0) + 1
            self._next_rev(ledger)
            leases = self._recompute_leases(ledger, leases)
            self._save(ledger, leases)
            return task

    def set_status(self, task_id: str, status: str) -> dict[str, Any]:
        if status not in {*self.OPEN_STATUSES, *self.CLOSED_STATUSES}:
            raise ValueError(f"Invalid status: {status}")
        if status == "done":
            from hx import checkpoint as checkpoint_mod

            checkpoint_mod.write_completion_checkpoint(
                task_id,
                ledger=self,
                status="done",
                decisions="Closed through the generic status path (hx task status done).",
                errors="none recorded",
                next_action="none",
            )
            return self.get_task(task_id)
        with self._dual_lock():
            ledger = self._load_ledger()
            leases = self._load_leases()
            task = ledger.get("tasks", {}).get(task_id)
            if task is None:
                raise TaskNotFound(task_id)
            previous_status = task.get("status")
            if (
                previous_status in self.CLOSED_STATUSES
                and status in self.OPEN_STATUSES
                and not task.get("released")
            ):
                self._check_conflicts(
                    task.get("files", []),
                    ledger,
                    exclude_task_id=task_id,
                    new_worktree=task.get("worktree"),
                )
            task["status"] = status
            task["updated"] = _utcnow().isoformat()
            if status in self.CLOSED_STATUSES:
                if status == "failed" and previous_status != "failed":
                    task["attempts"] = task.get("attempts", 0) + 1
                self._release_task_reservations(leases, task_id)
            task["rev"] = task.get("rev", 0) + 1
            self._next_rev(ledger)
            leases = self._recompute_leases(ledger, leases)
            self._save(ledger, leases)
            return task

    def _release_task_reservations(self, leases: dict[str, Any], task_id: str) -> int:
        sessions = leases.get("sessions", {})
        project = self._ledger_identity()
        doomed = [
            key
            for key, entry in sessions.items()
            if isinstance(entry, dict)
            and "token" not in entry
            and entry.get("state") == "held"
            and entry.get("task_id") == task_id
            and entry.get("project") == project
        ]
        for key in doomed:
            del sessions[key]
        return len(doomed)

    def release_task_reservations(self, task_id: str) -> int:
        """Free a task's stranded reservations and return how many were freed.

        File leases are derived from each open task's ``files`` list, so
        dropping entries under ``leases.files`` would silently grow back at
        the next recompute. Instead the task gets a ``released`` tombstone:
        ``_recompute_leases`` stops counting its files (the list stays for
        history) and ``assign`` clears the tombstone on re-dispatch. Session
        holds are dropped outright; hx.context token leases are never touched.
        A missing task is a loud failure, not a quiet zero.
        """
        def release(ledger_data: dict[str, Any], leases: dict[str, Any]) -> int:
            task = ledger_data.get("tasks", {}).get(task_id)
            if task is None:
                raise TaskNotFound(task_id)
            freed = self._release_task_reservations(leases, task_id)
            if not task.get("released") and task.get("status") not in self.CLOSED_STATUSES:
                freed += len(task.get("files", []))
                task["released"] = _utcnow().isoformat()
                task["updated"] = task["released"]
                task["rev"] = task.get("rev", 0) + 1
                self._next_rev(ledger_data)
            kept = {
                "files": leases.get("files", {}),
                "sessions": leases.get("sessions", {}),
                "deliveries": leases.get("deliveries", {}),
            }
            leases.clear()
            leases.update(self._recompute_leases(ledger_data, kept))
            return freed

        return self.mutate_leases_with_repo(release)

    def mutate_task(
        self,
        task_id: str,
        mutator: Callable[[dict[str, Any]], Any],
    ) -> dict[str, Any]:
        """Apply ``mutator(task)`` under the dual lock and commit one revision.

        The mutator runs before anything is saved, so raising from it leaves
        the ledger untouched. On success the task's ``rev`` and ``updated``
        are bumped and the derived file leases are rebuilt.
        """
        with self._dual_lock():
            ledger = self._load_ledger()
            leases = self._load_leases()
            task = ledger.get("tasks", {}).get(task_id)
            if task is None:
                raise TaskNotFound(task_id)
            mutator(task)
            task["updated"] = _utcnow().isoformat()
            task["rev"] = task.get("rev", 0) + 1
            self._next_rev(ledger)
            leases = self._recompute_leases(ledger, leases)
            self._save(ledger, leases)
            return task

    def update_task(self, task_id: str, **fields: Any) -> dict[str, Any]:

        def update(task: dict[str, Any]) -> None:
            for key, value in fields.items():
                if key in {"id", "created", "rev"}:
                    continue
                if value is not None:
                    task[key] = value

        return self.mutate_task(task_id, update)

    def _foreign_task_reservation(self, entry: dict[str, Any]) -> bool:
        # A task-bound legacy reservation has no provable project owner.
        return (
            "token" not in entry
            and entry.get("task_id") is not None
            and entry.get("project") != self._ledger_identity()
        )

    def acquire_session(
        self,
        agent: str,
        session_id: str,
        holder: str,
        task_id: str | None = None,
    ) -> bool:
        with self._leases_lock():
            leases = self._load_leases()
            sessions = leases["sessions"]
            key, entry = self._resolve_session(sessions, agent)
            if entry is not None:
                if "token" in entry:
                    return False
                if entry.get("state") == "compact-unknown":
                    return False
                if self._foreign_task_reservation(entry):
                    return False
                reserved_task = entry.get("task_id")
                if reserved_task is not None:
                    if task_id is not None and task_id != reserved_task:
                        return False
                    # Binding the session ID also keeps an existing local task hold.
                    task_id = reserved_task
                entry_holder = entry.get("holder")
                if entry_holder and entry_holder != holder:
                    return False
                if key != agent:
                    sessions.pop(key, None)
            entry_data: dict[str, Any] = {
                "agent": agent,
                "session_id": session_id,
                "holder": holder,
                "state": "held",
                "acquired": _utcnow().isoformat(),
                "task_id": task_id,
            }
            if task_id is not None:
                entry_data["project"] = self._ledger_identity()
            sessions[agent] = entry_data
            self._save_leases(leases)
        return True

    def release_session(self, agent: str, holder: str) -> bool:
        with self._leases_lock():
            leases = self._load_leases()
            sessions = leases["sessions"]
            key, entry = self._resolve_session(sessions, agent)
            if entry is None or "token" in entry or self._foreign_task_reservation(entry):
                return False
            entry_holder = entry.get("holder")
            if entry_holder and entry_holder != holder:
                return False
            del sessions[key]
            self._save_leases(leases)
        return True

    def set_session_state(self, agent: str, state: str) -> bool:
        if state not in self.SESSION_LEASE_STATES:
            raise ValueError(f"Invalid session lease state: {state}")
        with self._leases_lock():
            leases = self._load_leases()
            sessions = leases["sessions"]
            key, entry = self._resolve_session(sessions, agent)
            if entry is None or self._foreign_task_reservation(entry):
                return False
            entry["state"] = state
            self._save_leases(leases)
        return True

    def get_session(self, agent: str) -> dict[str, Any] | None:
        with self._leases_lock():
            leases = self._load_leases()
            _key, entry = self._resolve_session(leases["sessions"], agent)
            return entry

    def complete_task(
        self,
        task_id: str,
        status: str,
        checkpoint_writer: Callable[[dict[str, Any], int], Path],
    ) -> dict[str, Any]:
        """Close a task as ``done``/``failed``/``blocked`` under one lock.

        The revision the closing transition produces is computed first, then
        ``checkpoint_writer(task, new_rev)`` records the checkpoint with it,
        and only afterwards is the ledger committed at that revision, so
        validation passes right after the close. A crash before the commit
        leaves the ledger intact at the old revision and the checkpoint
        validates as stale. The writer must not call back into the ledger:
        the lock is held and not re-entrant.
        """
        if status not in self.CLOSED_STATUSES:
            raise ValueError(f"Invalid status: {status}")
        with self._dual_lock():
            ledger = self._load_ledger()
            leases = self._load_leases()
            task = ledger.get("tasks", {}).get(task_id)
            if task is None:
                raise TaskNotFound(task_id)
            previous_status = task.get("status")
            task["status"] = status
            if status == "failed" and previous_status != "failed":
                task["attempts"] = task.get("attempts", 0) + 1
            task["updated"] = _utcnow().isoformat()
            task["rev"] = task.get("rev", 0) + 1
            ledger["rev"] = ledger.get("rev", 0) + 1
            path = checkpoint_writer(task, task["rev"])
            task["checkpoint"] = str(path)
            self._release_task_reservations(leases, task_id)
            leases = self._recompute_leases(ledger, leases)
            self._save(ledger, leases)
            return task

    def get_task(self, task_id: str) -> dict[str, Any]:
        with LeaseLock(self.lock_path):
            ledger = self._load_ledger()
            task = ledger.get("tasks", {}).get(task_id)
            if task is None:
                raise TaskNotFound(task_id)
            return task

    def list_tasks(self, status: str | None = None) -> list[dict[str, Any]]:
        with LeaseLock(self.lock_path):
            ledger = self._load_ledger()
            tasks = ledger.get("tasks", {}).values()
            if status:
                tasks = [t for t in tasks if t.get("status") == status]
            return list(tasks)

    def raw(self) -> dict[str, Any]:
        with LeaseLock(self.lock_path):
            return self._load_ledger()


def default_ledger() -> Ledger:
    return Ledger()
