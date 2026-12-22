"""Discovery and metadata for one-off OpenCode databases.

Each isolated run owns one directory under the shared team state directory.
The directory contains the run's ``opencode.db`` and a small ``store.json``
record. There is no central registry: concurrent writers never share a
mutable file, while readers enumerate the records and merge at scan time.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path
from typing import Any

from hx import team_structure

STORE_ROOT_NAME = "opencode-ocrun"
DB_NAME = "opencode.db"
RECORD_NAME = "store.json"
RECORD_KIND = "hx-opencode-ocrun-store"
RECORD_VERSION = 1


def _utcnow() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def isolated_enabled(policy: dict[str, Any] | None) -> bool:
    section = policy.get("ocrun", {}) if isinstance(policy, dict) else {}
    if not isinstance(section, dict):
        return True
    return bool(section.get("opencode_isolated_db", True))


def isolated_root(state_dir: Path | str | None = None) -> Path:
    root = Path(state_dir) if state_dir is not None else Path(team_structure.state_dir())
    return root.expanduser().resolve() / STORE_ROOT_NAME


def _canonical(path: Path) -> str:
    return os.path.normcase(os.path.normpath(str(path.expanduser().resolve())))


def _worktree_scope(cwd: Path | str) -> str:
    resolved = Path(cwd).expanduser().resolve()
    normalized = os.path.normcase(os.path.normpath(str(resolved)))
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]


def db_path_for_owner(
    owner_kind: str,
    name: str,
    *,
    cwd: Path | str | None = None,
    shared_path: Path | str | None = None,
    state_dir: Path | str | None = None,
) -> Path:
    if not name or name in {".", ".."} or Path(name).name != name:
        raise ValueError(f"invalid isolated OpenCode owner name: {name!r}")
    if owner_kind == "run":
        if cwd is None:
            raise ValueError("an isolated OpenCode run path requires cwd")
        return isolated_root(state_dir) / _worktree_scope(cwd) / name / DB_NAME
    if owner_kind == "seat":
        if name == "opencode":
            if shared_path is None:
                raise ValueError("the flying opencode seat requires its shared database path")
            return Path(shared_path).expanduser().resolve()
        return isolated_root(state_dir) / "seats" / name / DB_NAME
    raise ValueError(f"unknown isolated OpenCode owner kind: {owner_kind!r}")


def db_path_for(cwd: Path | str, run_title: str, state_dir: Path | str | None = None) -> Path:
    return db_path_for_owner("run", run_title, cwd=cwd, state_dir=state_dir)


def seat_db_path(seat: str, shared_path: Path | str, state_dir: Path | str | None = None,
                 *, policy: dict[str, Any] | None = None) -> Path:
    if not isolated_enabled(policy):
        return Path(shared_path).expanduser().resolve()
    return db_path_for_owner("seat", seat, shared_path=shared_path, state_dir=state_dir)


def record_path_for_db(db_path: Path | str) -> Path:
    return Path(db_path).expanduser().resolve().parent / RECORD_NAME


def _write_json_atomic(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(data, handle, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, path)
    except BaseException:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise


def _read_record(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("kind") != RECORD_KIND:
        return None
    if data.get("version") != RECORD_VERSION or not isinstance(data.get("db_path"), str):
        return None
    return data


def begin_store(
    db_path: Path | str,
    *,
    cwd: Path | str,
    run_title: str,
    sender: str,
    run_dir: Path | str | None = None,
    owner_kind: str = "run",
    seat: str | None = None,
) -> dict[str, Any]:
    """Create or refresh the durable record for one run without touching its DB."""
    db = Path(db_path).expanduser().resolve()
    record_path = record_path_for_db(db)
    existing = _read_record(record_path) or {}
    record: dict[str, Any] = {
        "kind": RECORD_KIND,
        "version": RECORD_VERSION,
        "created_at": existing.get("created_at") or _utcnow(),
        "updated_at": _utcnow(),
        "db_path": str(db),
        "metadata_path": str(record_path),
        "cwd": str(Path(cwd).expanduser().resolve()),
        "run_title": run_title,
        "sender": sender,
        "worker": "opencode",
        "owner_kind": owner_kind,
        "session_id": existing.get("session_id"),
    }
    if seat is not None:
        record["seat"] = seat
    if run_dir is not None:
        record["run_dir"] = str(Path(run_dir).expanduser().resolve())
    elif isinstance(existing.get("run_dir"), str):
        record["run_dir"] = existing["run_dir"]
    if isinstance(existing.get("result"), dict):
        record["result"] = existing["result"]
    if isinstance(existing.get("bytes"), dict):
        record["bytes"] = existing["bytes"]
    _write_json_atomic(record_path, record)
    return record


def begin_seat_store(
    seat: str,
    *,
    cwd: Path | str,
    shared_path: Path | str,
    state_dir: Path | str | None = None,
    policy: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    if seat == "opencode" or not isolated_enabled(policy):
        return None
    path = seat_db_path(seat, shared_path, state_dir=state_dir, policy=policy)
    return begin_store(
        path,
        cwd=cwd,
        run_title=seat,
        sender=seat,
        owner_kind="seat",
        seat=seat,
    )


def _store_bytes(db_path: Path) -> dict[str, int]:
    sizes: dict[str, int] = {}
    for key, path in (
        ("db", db_path),
        ("wal", db_path.with_name(db_path.name + "-wal")),
        ("shm", db_path.with_name(db_path.name + "-shm")),
    ):
        try:
            sizes[key] = path.stat().st_size if path.is_file() else 0
        except OSError:
            sizes[key] = 0
    sizes["total"] = sizes["db"] + sizes["wal"] + sizes["shm"]
    return sizes


def complete_store(record: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:
    """Persist terminal result metadata beside the run's database.

    The database itself is deliberately never removed or cleaned here.
    """
    updated = dict(record)
    db = Path(str(updated["db_path"])).expanduser().resolve()
    updated["updated_at"] = _utcnow()
    updated["session_id"] = result.get("session_id") or updated.get("session_id")
    updated["result"] = {
        "ok": result.get("ok"),
        "failure": result.get("failure"),
        "exit_code": result.get("exit_code"),
        "mode": result.get("mode"),
        "latency_s": result.get("latency_s"),
        "cost": result.get("cost"),
        "tokens": result.get("tokens"),
        "tool_calls": result.get("tool_calls"),
        "tool_errors": result.get("tool_errors"),
    }
    updated["bytes"] = _store_bytes(db)
    record_path = record_path_for_db(db)
    updated["metadata_path"] = str(record_path)
    _write_json_atomic(record_path, updated)
    return updated


def isolated_store_records(
    state_dir: Path | str | None = None,
    *,
    include_missing: bool = True,
) -> list[dict[str, Any]]:
    """Enumerate valid per-run records in stable path order.

    A record is accepted only when it points at the canonical ``opencode.db``
    in its own metadata directory, so a malformed or hostile record cannot
    redirect readers at the shared store or at unrelated paths.
    """
    root = isolated_root(state_dir)
    records: list[dict[str, Any]] = []
    try:
        candidates = sorted(root.glob(f"*/*/{RECORD_NAME}"))
    except OSError:
        return []
    for record_path in candidates:
        data = _read_record(record_path)
        if data is None:
            continue
        try:
            db = Path(data["db_path"]).expanduser().resolve()
            if db.name != DB_NAME or db.parent != record_path.parent.resolve():
                continue
        except (OSError, ValueError):
            continue
        if not include_missing and not db.is_file():
            continue
        item = dict(data)
        item["db_path"] = str(db)
        item["metadata_path"] = str(record_path.resolve())
        records.append(item)
    return records


def isolated_db_paths(
    state_dir: Path | str | None = None,
    *,
    existing_only: bool = True,
) -> list[Path]:
    paths: list[Path] = []
    seen: set[str] = set()
    for record in isolated_store_records(state_dir, include_missing=not existing_only):
        path = Path(record["db_path"])
        key = _canonical(path)
        if key not in seen:
            seen.add(key)
            paths.append(path)
    return paths


def all_db_paths(
    shared_path: Path | str,
    state_dir: Path | str | None = None,
    *,
    existing_only: bool = True,
) -> list[Path]:
    """Return the shared path first, then recorded isolated paths, deduplicated."""
    paths: list[Path] = []
    seen: set[str] = set()
    shared = Path(shared_path).expanduser().resolve()
    candidates = [shared] + isolated_db_paths(state_dir, existing_only=existing_only)
    for path in candidates:
        key = _canonical(path)
        if key in seen:
            continue
        if existing_only and not path.is_file():
            continue
        seen.add(key)
        paths.append(path)
    return paths


def session_db_paths(
    session_id: str,
    shared_path: Path | str,
    state_dir: Path | str | None = None,
) -> list[Path]:
    """Locate existing shared/isolated DBs that record ``session_id``.

    This is a read-only SQLite lookup of session ids only; auth files and
    credential material are outside this contract.
    """
    found: list[Path] = []
    for path in all_db_paths(shared_path, state_dir, existing_only=True):
        try:
            uri = path.resolve().as_uri() + "?mode=ro"
            with closing(sqlite3.connect(uri, uri=True)) as conn:
                row = conn.execute("SELECT 1 FROM session WHERE id = ? LIMIT 1", (session_id,)).fetchone()
            if row:
                found.append(path)
        except (OSError, sqlite3.Error):
            continue
    return found


def child_env(db_path: Path | str, base: dict[str, str] | None = None) -> dict[str, str]:
    env = dict(os.environ if base is None else base)
    env["OPENCODE_DB"] = str(Path(db_path).expanduser().resolve())
    return env


def main(argv: list[str] | None = None) -> int:
    """Register a builder pane's database and print its path; the pane's own shell calls this."""
    from hx import usage

    parser = argparse.ArgumentParser(prog="hx opencode-db", description=main.__doc__)
    parser.add_argument("seat")
    args = parser.parse_args(argv)
    policy = usage.load_policy()
    spec = team_structure.builder_seats(policy).get(args.seat)
    if not spec or spec.get("kind") != "opencode":
        parser.error(f"{args.seat} is not an OpenCode builder seat in policy.json team_v1")
    shared = usage.default_opencode_db_path()
    begin_seat_store(args.seat, cwd=Path.cwd(), shared_path=shared, policy=policy)
    print(seat_db_path(args.seat, shared, policy=policy))
    return 0
