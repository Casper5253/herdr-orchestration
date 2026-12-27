"""Manual append-only backup for synthetic agent-history trees.

The script copies only caller-supplied Codex, OpenCode and Devin roots. It
previews by default and writes only when --execute is present.
"""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import os
import stat
import sys
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path


FORMAT_VERSION = 1
CHUNK_SIZE = 1024 * 1024
VENDOR_ORDER = ("codex", "opencode", "devin")

HISTORY_SHAPES = {
    "codex": (
        "sessions/**/*.jsonl",
        "memories/**/*.md",
    ),
    "opencode": (
        "opencode.db",
        "opencode.db-shm",
        "opencode.db-wal",
        "sessions/**/*.json",
    ),
    "devin": (
        "sessions/**/*.jsonl",
        "projects/**/*.jsonl",
        "logs/**/*.log",
        "logs/*.log.gz",
        "transcripts/*.json",
        "summaries/*.md",
        "sessions.db",
        "sessions.db-wal",
        "sessions.db-shm",
    ),
}

CREDENTIAL_NAMES = {
    ".aws",
    ".env",
    ".gnupg",
    ".ssh",
    "auth.json",
    "credentials.json",
    "credentials.toml",
    "id_dsa",
    "id_ecdsa",
    "id_ed25519",
    "id_rsa",
    "keyring",
    "keyring.json",
    "token.json",
    "tokens.json",
}
CREDENTIAL_SUFFIXES = (".key", ".pem", ".p12", ".pfx", ".kdbx")
CREDENTIAL_MARKERS = (
    "credential",
    "secret",
    "token",
    "cookie",
    "keychain",
    "private-key",
)


class BackupError(Exception):
    pass


@dataclass(frozen=True)
class Candidate:
    vendor: str
    relative_path: str
    path: Path
    size: int


@dataclass(frozen=True)
class ScanResult:
    candidates: tuple[Candidate, ...]
    credential_skips: int
    link_skips: int
    ignored_files: int


@dataclass(frozen=True)
class PlannedFile:
    candidate: Candidate
    sha256: str
    object_name: str


def is_link_stat(info: os.stat_result) -> bool:
    reparse_point = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & reparse_point
    )


def absolute_path(value: str) -> Path:
    return Path(os.path.abspath(os.fspath(value)))


def path_chain(path: Path) -> tuple[Path, ...]:
    return tuple(reversed(path.parents)) + (path,)


def reject_link_components(path: Path, label: str) -> None:
    for folder in path_chain(path):
        try:
            info = folder.lstat()
        except FileNotFoundError:
            break
        except OSError as exc:
            raise BackupError(f"cannot inspect {label} component {folder}: {exc}") from exc
        if is_link_stat(info):
            raise BackupError(f"{label} crosses a link or junction: {folder}")


def path_lexists(path: Path) -> bool:
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    return True


def existing_root(value: str, label: str) -> Path:
    path = absolute_path(value)
    reject_link_components(path, label)
    try:
        info = path.lstat()
    except FileNotFoundError as exc:
        raise BackupError(f"{label} does not exist: {path}") from exc
    if is_link_stat(info) or not stat.S_ISDIR(info.st_mode):
        raise BackupError(f"{label} must be an ordinary directory: {path}")
    return path.resolve(strict=True)


def destination_root(value: str) -> Path:
    path = absolute_path(value)
    reject_link_components(path, "destination")
    try:
        info = path.lstat()
    except FileNotFoundError:
        return path.resolve(strict=False)
    if is_link_stat(info) or not stat.S_ISDIR(info.st_mode):
        raise BackupError(f"destination must be an ordinary directory: {path}")
    return path.resolve(strict=True)


def ensure_directory_tree(path: Path, label: str) -> None:
    for folder in path_chain(path):
        try:
            info = folder.lstat()
        except FileNotFoundError:
            try:
                folder.mkdir()
            except FileExistsError:
                pass
            except OSError as exc:
                raise BackupError(f"cannot create {label} component {folder}: {exc}") from exc
            try:
                info = folder.lstat()
            except OSError as exc:
                raise BackupError(f"cannot inspect new {label} component {folder}: {exc}") from exc
        except OSError as exc:
            raise BackupError(f"cannot inspect {label} component {folder}: {exc}") from exc
        if is_link_stat(info):
            raise BackupError(f"{label} crosses a link or junction: {folder}")
        if not stat.S_ISDIR(info.st_mode):
            raise BackupError(f"{label} component is not a directory: {folder}")


def reject_links_in_tree(root: Path, label: str) -> None:
    def fail_scan(exc: OSError) -> None:
        raise BackupError(f"cannot inspect {label}: {exc}") from exc

    for current, directories, files in os.walk(root, onerror=fail_scan, followlinks=False):
        for name in tuple(directories) + tuple(files):
            path = Path(current) / name
            try:
                info = path.lstat()
            except OSError as exc:
                raise BackupError(f"cannot inspect {label} entry {path}: {exc}") from exc
            if is_link_stat(info):
                raise BackupError(f"link or junction inside {label} is not allowed: {path}")


def paths_overlap(first: Path, second: Path) -> bool:
    first_text = os.path.normcase(str(first))
    second_text = os.path.normcase(str(second))
    try:
        common = os.path.commonpath((first_text, second_text))
    except ValueError:
        return False
    return common in (first_text, second_text)


def validate_boundaries(args: argparse.Namespace) -> tuple[dict[str, Path], Path]:
    roots = {
        "codex": existing_root(args.codex_root, "codex root"),
        "opencode": existing_root(args.opencode_root, "opencode root"),
        "devin": existing_root(args.devin_root, "devin root"),
    }
    destination = destination_root(args.destination)

    vendors = list(roots.items())
    for index, (first_name, first_path) in enumerate(vendors):
        for second_name, second_path in vendors[index + 1:]:
            if paths_overlap(first_path, second_path):
                raise BackupError(
                    "nested or overlapping source roots are not allowed: "
                    f"{first_name} and {second_name}"
                )
        if paths_overlap(first_path, destination):
            raise BackupError(
                "nested or overlapping source and destination roots are not allowed: "
                f"{first_name} and destination"
            )
    return roots, destination


def match_parts(parts: tuple[str, ...], pattern_parts: tuple[str, ...]) -> bool:
    if not pattern_parts:
        return not parts
    head = pattern_parts[0]
    if head == "**":
        zero_parts = match_parts(parts, pattern_parts[1:])
        one_more_part = bool(parts) and match_parts(parts[1:], pattern_parts)
        return zero_parts or one_more_part
    return bool(parts) and fnmatch.fnmatchcase(parts[0], head) and match_parts(
        parts[1:], pattern_parts[1:]
    )


def matches_shape(relative_path: str, patterns: tuple[str, ...]) -> bool:
    parts = tuple(part for part in relative_path.split("/") if part)
    return any(
        match_parts(parts, tuple(pattern.split("/")))
        for pattern in patterns
    )


def credential_name(name: str) -> bool:
    lower = name.lower()
    return (
        lower in CREDENTIAL_NAMES
        or lower.startswith(".env.")
        or lower.endswith(CREDENTIAL_SUFFIXES)
        or any(marker in lower for marker in CREDENTIAL_MARKERS)
    )


def scan_root(vendor: str, root: Path) -> ScanResult:
    if any(credential_name(part) for part in root.parts):
        raise BackupError(f"credential-shaped {vendor} root is not allowed: {root}")
    candidates: list[Candidate] = []
    credential_skips = 0
    link_skips = 0
    ignored_files = 0

    def visit(directory: Path) -> None:
        nonlocal credential_skips, link_skips, ignored_files
        try:
            with os.scandir(directory) as entries:
                ordered = sorted(entries, key=lambda entry: entry.name)
        except OSError as exc:
            raise BackupError(f"cannot scan {directory}: {exc}") from exc
        for entry in ordered:
            if credential_name(entry.name):
                credential_skips += 1
                continue
            path = Path(entry.path)
            try:
                info = entry.stat(follow_symlinks=False)
            except OSError as exc:
                raise BackupError(f"cannot inspect {path}: {exc}") from exc
            if is_link_stat(info):
                link_skips += 1
                continue
            if stat.S_ISDIR(info.st_mode):
                visit(path)
                continue
            if not stat.S_ISREG(info.st_mode):
                ignored_files += 1
                continue
            relative_path = path.relative_to(root).as_posix()
            if not matches_shape(relative_path, HISTORY_SHAPES[vendor]):
                ignored_files += 1
                continue
            candidates.append(Candidate(vendor, relative_path, path, info.st_size))

    visit(root)
    return ScanResult(tuple(candidates), credential_skips, link_skips, ignored_files)


def scan_sources(roots: dict[str, Path]) -> ScanResult:
    candidates: list[Candidate] = []
    credential_skips = 0
    link_skips = 0
    ignored_files = 0
    for vendor in VENDOR_ORDER:
        result = scan_root(vendor, roots[vendor])
        candidates.extend(result.candidates)
        credential_skips += result.credential_skips
        link_skips += result.link_skips
        ignored_files += result.ignored_files
    return ScanResult(tuple(candidates), credential_skips, link_skips, ignored_files)


def stat_signature(info: os.stat_result) -> tuple[int, int]:
    return info.st_size, info.st_mtime_ns


def hash_stable_file(path: Path, description: str) -> tuple[str, int]:
    before = path.stat()
    before_signature = stat_signature(before)
    digest = hashlib.sha256()
    with path.open("rb") as file:
        while chunk := file.read(CHUNK_SIZE):
            digest.update(chunk)
    after = path.stat()
    if stat_signature(after) != before_signature:
        raise BackupError(f"{description} changed while reading: {path}")
    return digest.hexdigest(), before.st_size


def object_name(digest: str) -> str:
    return f"objects/sha256/{digest[:2]}/{digest}"


def plan_files(scan: ScanResult) -> tuple[PlannedFile, ...]:
    planned: list[PlannedFile] = []
    for candidate in scan.candidates:
        digest, size = hash_stable_file(candidate.path, "source file")
        if size != candidate.size:
            raise BackupError(f"source file changed between scan and copy: {candidate.path}")
        planned.append(PlannedFile(candidate, digest, object_name(digest)))
    return tuple(planned)


def print_plan(scan: ScanResult) -> None:
    total_files = 0
    total_bytes = 0
    for vendor in VENDOR_ORDER:
        entries = [candidate for candidate in scan.candidates if candidate.vendor == vendor]
        file_count = len(entries)
        byte_count = sum(candidate.size for candidate in entries)
        total_files += file_count
        total_bytes += byte_count
        print(f"{vendor}: {file_count} files, {byte_count} bytes")
    print(f"total: {total_files} files, {total_bytes} bytes")
    print(f"credential skips: {scan.credential_skips}")
    print(f"link skips: {scan.link_skips}")
    print(f"ignored files: {scan.ignored_files}")


def prepare_destination(destination: Path) -> None:
    if path_lexists(destination):
        reject_links_in_tree(destination, "backup destination")
    ensure_directory_tree(destination, "destination")
    for name in ("objects", "objects/sha256", "staging", "snapshots"):
        ensure_directory_tree(destination / name, f"destination {name}")


def validate_existing_object(path: Path, digest: str, size: int) -> bool:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if is_link_stat(info) or not stat.S_ISREG(info.st_mode):
        raise BackupError(f"existing backup object is corrupt or not a regular file: {path}")
    if info.st_size != size:
        raise BackupError(f"existing backup object has a size mismatch; refusing to modify it: {path}")
    actual, _ = hash_stable_file(path, "backup object")
    if actual != digest:
        raise BackupError(f"existing backup object has a hash mismatch; refusing to modify it: {path}")
    return True


def validate_object_destinations(planned: tuple[PlannedFile, ...], destination: Path) -> None:
    checked: set[str] = set()
    for entry in planned:
        if entry.object_name in checked:
            continue
        checked.add(entry.object_name)
        final = destination / entry.object_name
        ensure_directory_tree(final.parent, "backup object shard")
        reject_link_components(final, "backup object")
        validate_existing_object(final, entry.sha256, entry.candidate.size)


def publish_no_clobber(staged: Path, final: Path, description: str) -> bool:
    reject_link_components(final, description)
    try:
        os.link(staged, final)
    except FileExistsError:
        return False
    except OSError as exc:
        raise BackupError(f"cannot publish {description} without overwrite protection: {exc}") from exc
    return True


def copy_object(planned: PlannedFile, destination: Path) -> bool:
    final = destination / planned.object_name
    if validate_existing_object(final, planned.sha256, planned.candidate.size):
        return False

    staging = destination / "staging"
    temporary = staging / f"object-{uuid.uuid4().hex}.stage"
    reject_link_components(temporary, "object staging file")
    digest = hashlib.sha256()
    written = 0
    before = planned.candidate.path.stat()
    before_signature = stat_signature(before)
    with planned.candidate.path.open("rb") as source, temporary.open("xb") as output:
        while chunk := source.read(CHUNK_SIZE):
            output.write(chunk)
            digest.update(chunk)
            written += len(chunk)
        output.flush()
        os.fsync(output.fileno())
    after = planned.candidate.path.stat()
    if stat_signature(after) != before_signature:
        raise BackupError(f"source file changed while copying: {planned.candidate.path}")
    if digest.hexdigest() != planned.sha256 or written != planned.candidate.size:
        raise BackupError(f"source file copy did not match its planned hash: {planned.candidate.path}")

    ensure_directory_tree(final.parent, "backup object shard")
    published = publish_no_clobber(temporary, final, "backup object")
    if not validate_existing_object(final, planned.sha256, planned.candidate.size):
        raise BackupError(f"missing published object: {final}")
    return published


def snapshot_row_file(entry: PlannedFile) -> dict[str, object]:
    return {
        "type": "file",
        "vendor": entry.candidate.vendor,
        "path": entry.candidate.relative_path,
        "size": entry.candidate.size,
        "sha256": entry.sha256,
        "object": entry.object_name,
    }


def write_snapshot(destination: Path, planned: tuple[PlannedFile, ...], scan: ScanResult,
                   copied_objects: int, existing_objects: int) -> Path:
    created = datetime.now(timezone.utc)
    run_id = f"{created.strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4().hex}"
    rows: list[dict[str, object]] = [
        {
            "type": "run",
            "format": FORMAT_VERSION,
            "run_id": run_id,
            "created_at": created.isoformat(timespec="seconds").replace("+00:00", "Z"),
            "platform": "windows" if os.name == "nt" else "posix",
        },
        *(snapshot_row_file(entry) for entry in planned),
        {
            "type": "complete",
            "files": len(planned),
            "bytes": sum(entry.candidate.size for entry in planned),
            "credential_skips": scan.credential_skips,
            "link_skips": scan.link_skips,
            "ignored_files": scan.ignored_files,
            "copied_objects": copied_objects,
            "existing_objects": existing_objects,
        },
    ]

    staging = destination / "staging"
    temporary = staging / f"snapshot-{uuid.uuid4().hex}.stage"
    reject_link_components(temporary, "snapshot staging file")
    digest = hashlib.sha256()
    with temporary.open("xb") as output:
        for row in rows:
            encoded = (json.dumps(row, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")
            digest.update(encoded)
            output.write(encoded)
        output.flush()
        os.fsync(output.fileno())
    final = destination / "snapshots" / f"{run_id}.snapshot.jsonl"
    reject_link_components(final, "backup snapshot")
    if path_lexists(final):
        raise BackupError(f"backup snapshot collision; refusing to modify it: {final}")
    if not publish_no_clobber(temporary, final, "backup snapshot"):
        raise BackupError(f"backup snapshot collision; refusing to modify it: {final}")
    actual, _ = hash_stable_file(final, "backup snapshot")
    if actual != digest.hexdigest():
        raise BackupError(f"backup snapshot hash mismatch after publication: {final}")
    return final


def execute_backup(scan: ScanResult, destination: Path) -> int:
    planned = plan_files(scan)
    print("execute: plan before copying")
    print_plan(scan)
    prepare_destination(destination)
    validate_object_destinations(planned, destination)

    copied_objects = 0
    existing_objects = 0
    for entry in planned:
        if copy_object(entry, destination):
            copied_objects += 1
        else:
            existing_objects += 1
    snapshot = write_snapshot(destination, planned, scan, copied_objects, existing_objects)
    print(f"copied objects: {copied_objects}")
    print(f"existing objects: {existing_objects}")
    print(f"snapshot: {snapshot}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Preview or write an append-only backup of three explicit history roots."
    )
    parser.add_argument("--codex-root", required=True, help="explicit Codex history root")
    parser.add_argument("--opencode-root", required=True, help="explicit OpenCode history root")
    parser.add_argument("--devin-root", required=True, help="explicit Devin history root")
    parser.add_argument("--destination", required=True, help="append-only backup destination")
    parser.add_argument(
        "--execute",
        action="store_true",
        help="write new objects and one new snapshot; omitted means preview only",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        roots, destination = validate_boundaries(args)
        scan = scan_sources(roots)
        if not args.execute:
            print("preview: no files copied (use --execute to write the backup)")
            print_plan(scan)
            return 0
        return execute_backup(scan, destination)
    except (BackupError, OSError) as exc:
        print(f"history_backup: error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
