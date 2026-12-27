from __future__ import annotations

import hashlib
import json
import os
import runpy
import sqlite3
import subprocess
import sys
from contextlib import closing, redirect_stdout
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "history_backup.py"


def write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as output:
        output.write(data)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def object_path(destination: Path, digest: str) -> Path:
    return destination / "objects" / "sha256" / digest[:2] / digest


def run_backup(codex: Path, opencode: Path, devin: Path, destination: Path,
               *extra: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable, "-I", "-B", str(SCRIPT),
            "--codex-root", str(codex),
            "--opencode-root", str(opencode),
            "--devin-root", str(devin),
            "--destination", str(destination),
            *extra,
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def make_roots(tmp_path: Path) -> tuple[Path, Path, Path, Path]:
    base = tmp_path / "synthetic"
    codex = base / "codex"
    opencode = base / "opencode"
    devin = base / "devin"
    destination = base / "backup"
    for root in (codex, opencode, devin):
        root.mkdir(parents=True)
    return codex, opencode, devin, destination


def make_basic_history(
    tmp_path: Path, *, codex_bytes: bytes = b"codex one\n", include_devin: bool = True
) -> tuple[Path, Path, Path, Path]:
    codex, opencode, devin, destination = make_roots(tmp_path)
    write_bytes(codex / "sessions" / "one.jsonl", codex_bytes)
    write_bytes(codex / "memories" / "note.md", b"memory\n")
    write_bytes(opencode / "opencode.db", b"db bytes")
    if include_devin:
        write_bytes(devin / "sessions" / "one.jsonl", b"devin one\n")
    return codex, opencode, devin, destination


def snapshot_paths(destination: Path) -> list[Path]:
    snapshots = destination / "snapshots"
    if not snapshots.is_dir():
        return []
    return sorted(path for path in snapshots.iterdir() if path.is_file())


def reported_snapshot(result: subprocess.CompletedProcess[str], destination: Path) -> Path:
    paths = [
        Path(line.removeprefix("snapshot: "))
        for line in result.stdout.splitlines()
        if line.startswith("snapshot: ")
    ]
    assert len(paths) == 1 and paths[0] in snapshot_paths(destination)
    return paths[0]


def manifest_lines(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def file_entries(snapshot: Path) -> list[dict]:
    return [row for row in manifest_lines(snapshot) if row.get("type") == "file"]


def object_files(destination: Path) -> list[Path]:
    objects = destination / "objects"
    if not objects.is_dir():
        return []
    return sorted(path for path in objects.rglob("*") if path.is_file())


def tree_file_hashes(root: Path) -> dict[str, str]:
    return {
        path.relative_to(root).as_posix(): sha256_file(path)
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def test_preview_counts_bytes_and_copies_nothing(tmp_path: Path) -> None:
    codex, opencode, devin, destination = make_basic_history(tmp_path)
    write_bytes(opencode / "sessions" / "auth.json", b"credential decoy")
    write_bytes(codex / "sessions" / "notes.txt", b"not a history shape")
    before = {root.name: tree_file_hashes(root) for root in (codex, opencode, devin)}

    result = run_backup(codex, opencode, devin, destination)

    assert result.returncode == 0, result.stderr
    assert "preview: no files copied" in result.stdout
    assert "codex: 2 files, 17 bytes" in result.stdout
    assert "opencode: 1 files, 8 bytes" in result.stdout
    assert "devin: 1 files, 10 bytes" in result.stdout
    assert "total: 4 files, 35 bytes" in result.stdout
    assert "credential skips: 1" in result.stdout
    assert not destination.exists()
    after = {root.name: tree_file_hashes(root) for root in (codex, opencode, devin)}
    assert after == before


def test_preview_skips_names_before_stat_and_never_opens_files(tmp_path: Path) -> None:
    codex, opencode, devin, destination = make_basic_history(tmp_path)
    write_bytes(codex / ".sandbox-secrets" / "hidden.jsonl", b"hidden")
    write_bytes(opencode / "sessions" / "AUTH.json", b"hidden")
    outside = tmp_path / "outside"
    write_bytes(outside / "outside.log", b"outside")
    make_directory_link(devin / "logs", outside)
    main = runpy.run_path(str(SCRIPT))["main"]
    args = ["--codex-root", str(codex), "--opencode-root", str(opencode),
            "--devin-root", str(devin), "--destination", str(destination)]
    real_scan = os.scandir

    def checked_scan(directory):
        assert Path(directory).name not in {".sandbox-secrets", "logs"}
        with real_scan(directory) as entries:
            for entry in entries:
                if entry.name in {".sandbox-secrets", "AUTH.json"}:
                    yield SimpleNamespace(name=entry.name)
                else:
                    yield entry

    output = StringIO()
    with (patch("os.scandir", side_effect=lambda path: closing(checked_scan(path))),
          patch("builtins.open", side_effect=AssertionError),
          patch("io.open", side_effect=AssertionError),
          patch("os.open", side_effect=AssertionError),
          patch("os.mkdir", side_effect=AssertionError),
          redirect_stdout(output)):
        assert main(args) == 0
    assert "total: 4 files, 35 bytes" in output.getvalue()
    assert "credential skips: 2" in output.getvalue()
    assert "link skips: 1" in output.getvalue()
    assert not destination.exists()


def test_first_copy_and_duplicate_run_keep_objects_and_source_bytes(tmp_path: Path) -> None:
    codex, opencode, devin, destination = make_basic_history(tmp_path)
    before = {root.name: tree_file_hashes(root) for root in (codex, opencode, devin)}

    first = run_backup(codex, opencode, devin, destination, "--execute")
    assert first.returncode == 0, first.stderr
    first_objects = object_files(destination)
    assert len(first_objects) == 4
    assert len(snapshot_paths(destination)) == 1

    second = run_backup(codex, opencode, devin, destination, "--execute")
    assert second.returncode == 0, second.stderr
    assert object_files(destination) == first_objects
    assert len(snapshot_paths(destination)) == 2

    for snapshot in snapshot_paths(destination):
        for entry in file_entries(snapshot):
            backup_path = destination / entry["object"]
            assert backup_path.is_file()
            assert sha256_file(backup_path) == entry["sha256"]

    after = {root.name: tree_file_hashes(root) for root in (codex, opencode, devin)}
    assert after == before


def test_changed_file_preserves_both_versions(tmp_path: Path) -> None:
    codex, opencode, devin, destination = make_basic_history(tmp_path)
    target = codex / "sessions" / "one.jsonl"
    original = target.read_bytes()
    first = run_backup(codex, opencode, devin, destination, "--execute")
    assert first.returncode == 0, first.stderr

    changed = b"codex changed\n"
    newer = make_basic_history(tmp_path / "next", codex_bytes=changed)
    second = run_backup(*newer[:3], destination, "--execute")
    assert second.returncode == 0, second.stderr
    assert target.read_bytes() == original
    assert (newer[0] / "sessions" / "one.jsonl").read_bytes() == changed

    original_digest = sha256_bytes(original)
    changed_digest = sha256_bytes(changed)
    assert object_path(destination, original_digest).read_bytes() == original
    assert object_path(destination, changed_digest).read_bytes() == changed
    snapshots = [reported_snapshot(first, destination), reported_snapshot(second, destination)]
    assert len(set(snapshots)) == len(snapshot_paths(destination)) == 2
    first_paths = {entry["sha256"] for entry in file_entries(snapshots[0])}
    second_paths = {entry["sha256"] for entry in file_entries(snapshots[1])}
    assert original_digest in first_paths
    assert changed_digest in second_paths
    assert original_digest not in second_paths


def test_vanished_source_stays_in_backup(tmp_path: Path) -> None:
    codex, opencode, devin, destination = make_basic_history(tmp_path)
    vanished = devin / "sessions" / "one.jsonl"
    original = vanished.read_bytes()
    first = run_backup(codex, opencode, devin, destination, "--execute")
    assert first.returncode == 0, first.stderr

    newer = make_basic_history(tmp_path / "next", include_devin=False)
    second = run_backup(*newer[:3], destination, "--execute")
    assert second.returncode == 0, second.stderr
    assert vanished.read_bytes() == original
    assert not (newer[2] / "sessions" / "one.jsonl").exists()

    digest = sha256_bytes(original)
    assert object_path(destination, digest).read_bytes() == original
    snapshots = [reported_snapshot(first, destination), reported_snapshot(second, destination)]
    assert len(set(snapshots)) == len(snapshot_paths(destination)) == 2
    assert digest in {entry["sha256"] for entry in file_entries(snapshots[0])}
    assert digest not in {entry["sha256"] for entry in file_entries(snapshots[1])}


def test_sensitive_names_and_non_history_shapes_are_not_copied(tmp_path: Path) -> None:
    codex, opencode, devin, destination = make_basic_history(tmp_path)
    credential_bytes = {
        "sessions/auth.json": b"auth credential decoy",
        "sessions/secrets.json": b"secrets credential decoy",
        "sessions/token-cache.json": b"token credential decoy",
    }
    for relative, data in credential_bytes.items():
        write_bytes(opencode / relative, data)
    write_bytes(codex / "sessions" / "notes.txt", b"not a history shape")
    write_bytes(devin / "random.bin", b"not a history shape")

    result = run_backup(codex, opencode, devin, destination, "--execute")

    assert result.returncode == 0, result.stderr
    assert "credential skips: 3" in result.stdout
    entries = [entry for snapshot in snapshot_paths(destination) for entry in file_entries(snapshot)]
    backed_up_paths = {entry["path"] for entry in entries}
    assert all("auth" not in path and "secret" not in path and "token" not in path
               for path in backed_up_paths)
    assert all(not path.endswith(".txt") and not path.endswith(".bin") for path in backed_up_paths)
    object_digests = {path.name for path in object_files(destination)}
    assert not {sha256_bytes(data) for data in credential_bytes.values()} & object_digests


def test_nested_and_overlapping_roots_are_rejected(tmp_path: Path) -> None:
    base = tmp_path / "overlap"
    shared = base / "shared"
    nested = shared / "nested"
    separate = base / "separate"
    third = base / "third"
    destination = base / "backup"
    for root in (shared, nested, separate, third):
        root.mkdir(parents=True)

    nested_result = run_backup(shared, nested, separate, destination)
    assert nested_result.returncode != 0
    assert "overlap" in nested_result.stderr.lower() or "nested" in nested_result.stderr.lower()
    assert not destination.exists()

    inside_destination = shared / "backup"
    destination_result = run_backup(shared, separate, third, inside_destination)
    assert destination_result.returncode != 0
    assert "overlap" in destination_result.stderr.lower() or "nested" in destination_result.stderr.lower()
    assert not inside_destination.exists()


def make_directory_link(link: Path, target: Path) -> None:
    if os.name != "nt":
        os.symlink(target, link, target_is_directory=True)
        return
    try:
        os.symlink(target, link, target_is_directory=True)
    except OSError:
        created = subprocess.run(
            ["cmd.exe", "/d", "/c", "mklink", "/J", str(link), str(target)],
            capture_output=True,
            text=True,
            check=False,
        )
        if created.returncode != 0:
            raise


def test_internal_link_or_junction_is_skipped_but_root_is_refused(tmp_path: Path) -> None:
    codex, opencode, devin, destination = make_basic_history(tmp_path)
    outside = tmp_path / "outside"
    write_bytes(outside / "outside.jsonl", b"outside bytes")
    link = codex / "sessions" / "linked-outside"
    make_directory_link(link, outside)

    result = run_backup(codex, opencode, devin, destination, "--execute")

    assert result.returncode == 0, result.stderr
    assert "link skips: 1" in result.stdout
    snapshot = reported_snapshot(result, destination)
    assert manifest_lines(snapshot)[-1]["link_skips"] == 1
    assert len(file_entries(snapshot)) == 4
    assert not any("linked-outside" in entry["path"] for entry in file_entries(snapshot))
    assert (outside / "outside.jsonl").read_bytes() == b"outside bytes"
    refused = run_backup(link, opencode, devin, tmp_path / "other", "--execute")
    assert refused.returncode == 2
    assert "link or junction" in refused.stderr
    assert not (tmp_path / "other").exists()


def test_destination_links_refused_before_any_write(tmp_path: Path) -> None:
    shard = sha256_bytes(b"codex one\n")[:2]
    for location in ("objects", "objects/sha256", f"objects/sha256/{shard}", "staging", "snapshots"):
        case = tmp_path / location.replace("/", "-")
        codex, opencode, devin, destination = make_basic_history(case)
        outside = case / "outside"
        write_bytes(outside / "sentinel", b"outside bytes")
        link = destination / location
        link.parent.mkdir(parents=True)
        make_directory_link(link, outside)
        before = set(destination.rglob("*"))
        result = run_backup(codex, opencode, devin, destination, "--execute")
        assert result.returncode == 2, location
        assert "link or junction" in result.stderr, result.stderr
        assert set(destination.rglob("*")) == before, location
        assert tree_file_hashes(outside) == {"sentinel": sha256_bytes(b"outside bytes")}


def test_protected_directory_skipped_but_root_refused(tmp_path: Path) -> None:
    codex, opencode, devin, destination = make_basic_history(tmp_path)
    directory = codex / "sessions/.sandbox-secrets"
    write_bytes(directory / "decoy.jsonl", b"synthetic decoy")
    write_bytes(directory / "nested/other.jsonl", b"synthetic decoy")
    result = run_backup(codex, opencode, devin, destination, "--execute")
    assert result.returncode == 0, result.stderr
    assert "credential skips: 1" in result.stdout
    snapshot = reported_snapshot(result, destination)
    assert manifest_lines(snapshot)[-1]["credential_skips"] == 1
    assert len(file_entries(snapshot)) == 4
    assert not any("secrets" in entry["path"] for entry in file_entries(snapshot))
    refused = run_backup(directory, opencode, devin, tmp_path / "other", "--execute")
    assert refused.returncode == 2
    assert "credential-shaped" in refused.stderr
    assert not (tmp_path / "other").exists()


def test_devin_cli_history_is_limited_to_exact_paths(tmp_path: Path) -> None:
    codex, opencode, devin, destination = make_roots(tmp_path)
    selected = {
        "transcripts/one.json", "summaries/one.md", "logs/one.log.gz",
        "sessions.db", "sessions.db-wal", "sessions.db-shm",
        "logs/old/one.log", "projects/old/one.jsonl", "sessions/one.jsonl",
    }
    excluded = {
        "transcripts/nested/one.json", "summaries/nested/one.md", "logs/old/one.log.gz",
        "sessions.db-journal", "sessions.db.lock", "other/sessions.db",
        "plugins/one.json", "config.json", "bin/cli.exe", "logs/one.gz",
        "transcripts/token.json", "summaries/secret.md",
    }
    for relative in selected | excluded:
        write_bytes(devin / relative, relative.encode())

    preview = run_backup(codex, opencode, devin, destination)
    assert preview.returncode == 0, preview.stderr
    size = sum(len(name.encode()) for name in selected)
    assert f"devin: {len(selected)} files, {size} bytes" in preview.stdout
    assert "credential skips: 2" in preview.stdout
    assert "ignored files: 10" in preview.stdout
    assert not destination.exists()
    result = run_backup(codex, opencode, devin, destination, "--execute")
    assert result.returncode == 0, result.stderr
    snapshot = reported_snapshot(result, destination)
    assert {entry["path"] for entry in file_entries(snapshot)} == selected


def test_retained_staging_names_share_published_files(tmp_path: Path) -> None:
    codex, opencode, devin, destination = make_basic_history(tmp_path)
    result = run_backup(codex, opencode, devin, destination, "--execute")
    assert result.returncode == 0, result.stderr
    stages = list((destination / "staging").iterdir())
    published = object_files(destination) + snapshot_paths(destination)
    assert len(stages) == len(published) == 5
    for stage in stages:
        assert stage.suffix == ".stage"
        assert sum(stage.samefile(path) for path in published) == 1
    for path in published:
        assert sum(path.samefile(stage) for stage in stages) == 1


def test_stale_interrupted_write_is_ignored_and_copy_succeeds(tmp_path: Path) -> None:
    codex, opencode, devin, destination = make_basic_history(tmp_path)
    stale = destination / "staging" / "stale.partial"
    write_bytes(stale, b"partial write")
    partial = destination / "staging/object-incomplete.stage"
    write_bytes(partial, b"unfinished object")

    result = run_backup(codex, opencode, devin, destination, "--execute")

    assert result.returncode == 0, result.stderr
    assert stale.read_bytes() == b"partial write"
    assert partial.read_bytes() == b"unfinished object"
    assert object_files(destination)
    for path in object_files(destination):
        assert sha256_file(path) == path.name


def test_corrupt_existing_object_is_not_overwritten(tmp_path: Path) -> None:
    codex, opencode, devin, destination = make_basic_history(tmp_path)
    source = codex / "sessions" / "one.jsonl"
    digest = sha256_file(source)
    corrupt = object_path(destination, digest)
    write_bytes(corrupt, b"corrupt existing backup")

    result = run_backup(codex, opencode, devin, destination, "--execute")

    assert result.returncode != 0
    assert "corrupt" in result.stderr.lower() or "mismatch" in result.stderr.lower()
    assert corrupt.read_bytes() == b"corrupt existing backup"
    assert not snapshot_paths(destination)


def run_with_writer(roots: tuple[Path, Path, Path, Path], write) -> tuple[int, str]:
    """Run the backup while another program writes between planning and copying."""
    main = runpy.run_path(str(SCRIPT))["main"]
    prepare = main.__globals__["prepare_destination"]

    def prepare_then_write(destination: Path) -> None:
        prepare(destination)
        write()

    codex, opencode, devin, destination = roots
    output = StringIO()
    with patch.dict(main.__globals__, {"prepare_destination": prepare_then_write}):
        with redirect_stdout(output):
            code = main(["--codex-root", str(codex), "--opencode-root", str(opencode),
                         "--devin-root", str(devin), "--destination", str(destination),
                         "--execute"])
    return code, output.getvalue()


def append_bytes(path: Path, data: bytes) -> None:
    with path.open("ab") as output:
        output.write(data)


def test_conversation_that_grows_is_copied_up_to_the_planned_point(tmp_path: Path) -> None:
    roots = make_basic_history(tmp_path)
    codex, opencode, devin, destination = roots
    live = codex / "sessions" / "one.jsonl"

    code, output = run_with_writer(roots, lambda: append_bytes(live, b"codex two\n"))
    assert code == 0, output
    first = {entry["path"]: entry for entry in file_entries(snapshot_paths(destination)[0])
             if entry["vendor"] == "codex"}["sessions/one.jsonl"]
    assert first["size"] == len(b"codex one\n")
    assert (destination / first["object"]).read_bytes() == b"codex one\n"

    before = set(object_files(destination))
    again = run_backup(codex, opencode, devin, destination, "--execute")
    assert again.returncode == 0, again.stderr
    added = set(object_files(destination)) - before
    assert [path.read_bytes() for path in added] == [b"codex one\ncodex two\n"]


def test_rewritten_files_are_named_and_the_rest_is_kept(tmp_path: Path) -> None:
    roots = make_basic_history(tmp_path)
    codex, _, _, destination = roots

    def rewrite() -> None:
        (codex / "sessions" / "one.jsonl").write_bytes(b"other one\nand more\n")
        (codex / "memories" / "note.md").unlink()

    code, output = run_with_writer(roots, rewrite)
    assert code == 1
    rows = manifest_lines(snapshot_paths(destination)[0])
    left_out = {row["path"] for row in rows if row["type"] == "left_out"}
    assert left_out == {"sessions/one.jsonl", "memories/note.md"}
    assert rows[-1]["type"] == "complete" and rows[-1]["left_out"] == 2
    kept = {(row["vendor"], row["path"]) for row in rows if row["type"] == "file"}
    assert kept == {("opencode", "opencode.db"), ("devin", "sessions/one.jsonl")}
    assert "left out: 2" in output and "note.md" in output


def test_database_in_use_is_copied_as_one_moment(tmp_path: Path) -> None:
    roots = make_roots(tmp_path)
    _, opencode, _, destination = roots
    with closing(sqlite3.connect(opencode / "opencode.db")) as live:
        live.execute("PRAGMA journal_mode=WAL")
        live.execute("PRAGMA wal_autocheckpoint=0")
        live.execute("CREATE TABLE message(id INTEGER PRIMARY KEY, body TEXT)")
        live.execute("INSERT INTO message(body) VALUES('only in the log')")
        live.commit()

        def write() -> None:
            live.execute("INSERT INTO message(body) VALUES('while copying')")
            live.commit()
            live.execute("INSERT INTO message(body) VALUES('not committed')")

        code, output = run_with_writer(roots, write)
        live.rollback()
    assert code == 0, output
    entries = file_entries(snapshot_paths(destination)[0])
    assert [entry["path"] for entry in entries] == ["opencode.db"]
    stored = destination / entries[0]["object"]
    assert sha256_file(stored) == entries[0]["sha256"]
    copy = tmp_path / "restored.db"
    write_bytes(copy, stored.read_bytes())
    with closing(sqlite3.connect(copy)) as restored:
        bodies = [row[0] for row in restored.execute("SELECT body FROM message ORDER BY id")]
    assert bodies == ["only in the log", "while copying"]


def test_damaged_database_is_named(tmp_path: Path) -> None:
    codex, opencode, devin, destination = make_roots(tmp_path)
    write_bytes(codex / "sessions" / "one.jsonl", b"codex one\n")
    write_bytes(opencode / "opencode.db", b"SQLite format 3\x00" + b"broken" * 400)
    result = run_backup(codex, opencode, devin, destination, "--execute")
    assert result.returncode == 1, result.stderr
    assert "opencode.db: " in result.stdout
    assert [row["path"] for row in file_entries(snapshot_paths(destination)[0])] == [
        "sessions/one.jsonl"]
