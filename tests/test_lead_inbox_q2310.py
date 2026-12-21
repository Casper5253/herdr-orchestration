import hashlib
import json
import os
from pathlib import Path
import sys

import pytest

from tools import lead_inbox
from tools.lead_inbox import snapshot


def install_windows_capability_shape(monkeypatch):
    monkeypatch.setattr(lead_inbox.os, "supports_dir_fd", set())
    monkeypatch.setattr(lead_inbox.os, "supports_fd", set())
    monkeypatch.delattr(lead_inbox.os, "O_DIRECTORY", raising=False)
    real_open = lead_inbox.os.open

    def windows_open(path, flags, mode=0o777, *, dir_fd=None):
        if dir_fd is not None:
            raise OSError(95, "dir_fd unsupported")
        return real_open(path, flags, mode)

    monkeypatch.setattr(lead_inbox.os, "open", windows_open)


def write_report(root, name="REPORT.md", data="fixture report"):
    path = root / ".artifacts/Q-123" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data)
    return path


def receipt_json(key, state="pending", body="PRIVATE-BODY"):
    return json.dumps({
        "id": key, "sender": "dev-sol1", "target": "dev-lead",
        "state": state, "body": body,
    })


def write_receipt(root, key="0" * 32, state="pending"):
    path = root / ".hx/outbox/dev__sol1" / (key + ".json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(receipt_json(key, state))
    return path


def fixture(root):
    write_report(root)
    return write_receipt(root)


def fingerprint(text):
    return hashlib.sha256(text.encode()).hexdigest()


def spy_payload_reads(monkeypatch):
    real_fdopen = lead_inbox.os.fdopen
    reads = []

    class SpyStream:
        def __init__(self, inner):
            self.inner = inner

        def read(self, *args):
            data = self.inner.read(*args)
            reads.append(data)
            return data

        def __enter__(self):
            self.inner.__enter__()
            return self

        def __exit__(self, exc_type, exc, tb):
            return self.inner.__exit__(exc_type, exc, tb)

    def fdopen(*args, **kwargs):
        return SpyStream(real_fdopen(*args, **kwargs))

    monkeypatch.setattr(lead_inbox.os, "fdopen", fdopen)
    return reads


def install_exact_open_resolver(monkeypatch):
    real_open = lead_inbox.os.open
    paths = {}

    def recording_open(path, flags, mode=0o777, *, dir_fd=None):
        if dir_fd is None:
            fd = real_open(path, flags, mode)
        else:
            fd = real_open(path, flags, mode, dir_fd=dir_fd)
        paths[fd] = str(path)
        return fd

    monkeypatch.setattr(lead_inbox.os, "open", recording_open)
    monkeypatch.setattr(
        lead_inbox, "_resolve_open_file_path", lambda fd: paths.get(fd), raising=False)


def test_exact_open_handle_path_preserves_ordinary_windows_pickup(monkeypatch, tmp_path):
    install_windows_capability_shape(monkeypatch)
    install_exact_open_resolver(monkeypatch)
    root = tmp_path.resolve()
    key = "0" * 32
    fixture(root)
    write_report(root, "PROGRESS.md", "progress one")
    rows = snapshot(root, ["Q-123"], 0)
    assert rows[".artifacts/Q-123/REPORT.md"] == fingerprint("fixture report")
    assert rows[".artifacts/Q-123/PROGRESS.md"] == fingerprint("progress one")
    assert rows[f".hx/outbox/dev__sol1/{key}.json"] == "pending"


def redirected_parent_case(root, tmp_path, kind):
    key = "0" * 32
    if kind == "report":
        parent = root / ".artifacts/Q-123"
        leaf = "REPORT.md"
        outside_parent = tmp_path.parent / "q2310-race-outside/Q-123"
        outside_parent.mkdir(parents=True)
        outside_file = outside_parent / leaf
        outside_file.write_text("OUTSIDE-PRIVATE-REPORT")
    else:
        parent = root / ".hx/outbox/dev__sol1"
        leaf = key + ".json"
        outside_parent = tmp_path.parent / "q2310-race-outside/dev__sol1"
        outside_parent.mkdir(parents=True)
        outside_file = outside_parent / leaf
        outside_file.write_text(receipt_json(key, body="OUTSIDE-PRIVATE-RECEIPT"))
    return parent, leaf, outside_parent, outside_file


@pytest.mark.parametrize("kind", ["report", "receipt"])
def test_redirected_and_restored_parent_handle_is_never_read(monkeypatch, tmp_path, kind):
    install_windows_capability_shape(monkeypatch)
    root = tmp_path.resolve()
    fixture(root)
    parent, leaf, _outside_parent, outside_file = redirected_parent_case(root, tmp_path, kind)
    moved = parent.with_name(parent.name + "-original")
    real_lstat = lead_inbox.os.lstat
    leaf_lstats = {"count": 0}

    def racing_lstat(path):
        if str(path).endswith(leaf):
            leaf_lstats["count"] += 1
            count = leaf_lstats["count"]
            if count == 1:
                parent.rename(moved)
                parent.symlink_to(_outside_parent, target_is_directory=True)
            result = real_lstat(path)
            if count == 2:
                parent.unlink()
                moved.rename(parent)
            return result
        return real_lstat(path)

    monkeypatch.setattr(lead_inbox.os, "lstat", racing_lstat)
    real_open = lead_inbox.os.open
    opened_paths = {}

    def recording_open(path, flags, mode=0o777, *, dir_fd=None):
        fd = real_open(path, flags, mode)
        opened_paths[fd] = str(path)
        return fd

    def resolved_path(fd):
        opened = opened_paths.get(fd, "")
        return str(outside_file) if opened.endswith(leaf) else opened

    monkeypatch.setattr(lead_inbox.os, "open", recording_open)
    monkeypatch.setattr(lead_inbox, "_resolve_open_file_path", resolved_path, raising=False)
    reads = spy_payload_reads(monkeypatch)
    rows = snapshot(root, ["Q-123"], 0)
    if kind == "report":
        assert ".artifacts/Q-123/REPORT.md" not in rows
    else:
        assert ".hx/outbox/dev__sol1/00000000000000000000000000000000.json" not in rows
    forbidden = b"OUTSIDE-PRIVATE-REPORT" if kind == "report" else b"OUTSIDE-PRIVATE-RECEIPT"
    assert all(forbidden not in data for data in reads)


@pytest.mark.parametrize("actual", [
    "sibling-parent",
    "wrong-leaf",
    "prefix-lookalike",
])
def test_mismatched_handle_parent_or_leaf_is_not_read(monkeypatch, tmp_path, actual):
    install_windows_capability_shape(monkeypatch)
    root = tmp_path.resolve()
    fixture(root)
    report = root / ".artifacts/Q-123/REPORT.md"
    if actual == "sibling-parent":
        resolved = root / ".artifacts/Q-124/REPORT.md"
    elif actual == "wrong-leaf":
        resolved = report.parent / "PROGRESS.md"
    else:
        resolved = Path(str(report) + ".evil")
    monkeypatch.setattr(
        lead_inbox, "_resolve_open_file_path", lambda fd: str(resolved), raising=False)
    reads = spy_payload_reads(monkeypatch)
    rows = snapshot(root, ["Q-123"], 0)
    assert ".artifacts/Q-123/REPORT.md" not in rows
    assert reads == []


def test_prefix_lookalike_parent_is_not_accepted(monkeypatch, tmp_path):
    install_windows_capability_shape(monkeypatch)
    root = tmp_path.resolve()
    fixture(root)
    lookalike = root / ".artifacts/Q-123-evil/REPORT.md"
    monkeypatch.setattr(
        lead_inbox, "_resolve_open_file_path", lambda fd: str(lookalike), raising=False)
    reads = spy_payload_reads(monkeypatch)
    assert ".artifacts/Q-123/REPORT.md" not in snapshot(root, ["Q-123"], 0)
    assert reads == []


def test_handle_resolver_api_failure_is_controlled_and_never_reads(monkeypatch, tmp_path):
    install_windows_capability_shape(monkeypatch)
    root = tmp_path.resolve()
    fixture(root)

    def broken_resolver(fd):
        raise lead_inbox.UnsupportedLeadInboxPlatform("static unsupported diagnostic")

    monkeypatch.setattr(lead_inbox, "_resolve_open_file_path", broken_resolver, raising=False)
    reads = spy_payload_reads(monkeypatch)
    with pytest.raises(lead_inbox.UnsupportedLeadInboxPlatform):
        snapshot(root, ["Q-123"], 0)
    assert reads == []


@pytest.mark.parametrize("ambiguous", [
    "\\\\?\\Volume{11111111-2222-3333-4444-555555555555}\\artifacts\\Q-123\\REPORT.md",
    "\\\\.\\C\\artifacts\\Q-123\\REPORT.md",
    "relative\\artifacts\\Q-123\\REPORT.md",
])
def test_ambiguous_handle_namespace_is_not_read(monkeypatch, tmp_path, ambiguous):
    install_windows_capability_shape(monkeypatch)
    root = tmp_path.resolve()
    fixture(root)
    monkeypatch.setattr(
        lead_inbox, "_resolve_open_file_path", lambda fd: ambiguous, raising=False)
    reads = spy_payload_reads(monkeypatch)
    assert ".artifacts/Q-123/REPORT.md" not in snapshot(root, ["Q-123"], 0)
    assert reads == []


def test_exact_handle_watch_updates_once_and_transient_recovers(monkeypatch, tmp_path):
    install_windows_capability_shape(monkeypatch)
    install_exact_open_resolver(monkeypatch)
    root = tmp_path.resolve()
    key = "0" * 32
    report = root / ".artifacts/Q-123/REPORT.md"
    fixture(root)
    previous = {}
    first = lead_inbox._watch_pass(root, ["Q-123"], 1, 1_000_000.0, previous)
    assert f"pending .hx/outbox/dev__sol1/{key}.json" in first
    assert lead_inbox._watch_pass(root, ["Q-123"], 1, 1_000_010.0, previous) == []
    report.write_text("changed report")
    assert lead_inbox._watch_pass(root, ["Q-123"], 1, 1_000_020.0, previous) == [
        fingerprint("changed report")[:12] + " .artifacts/Q-123/REPORT.md"]
    replacement = report.parent / "replacement.tmp"
    replacement.write_text("changed report")
    os.replace(replacement, report)
    assert lead_inbox._watch_pass(root, ["Q-123"], 1, 1_000_030.0, previous) == []

    real_open = lead_inbox.os.open

    def deny_receipt(path, flags, mode=0o777, *, dir_fd=None):
        if str(path).endswith(key + ".json"):
            raise PermissionError("transient")
        return real_open(path, flags, mode)

    monkeypatch.setattr(lead_inbox.os, "open", deny_receipt)
    assert lead_inbox._watch_pass(root, ["Q-123"], 1, 1_000_040.0, previous) == []
    monkeypatch.setattr(lead_inbox.os, "open", real_open)
    assert lead_inbox._watch_pass(root, ["Q-123"], 1, 1_000_050.0, previous) == []


def test_static_symlink_escape_remains_refused_with_handle_validation(monkeypatch, tmp_path):
    install_windows_capability_shape(monkeypatch)
    install_exact_open_resolver(monkeypatch)
    root = tmp_path.resolve()
    fixture(root)
    report = root / ".artifacts/Q-123/REPORT.md"
    outside = tmp_path.parent / "q2310-static-outside-report"
    outside.write_text("OUTSIDE-PRIVATE")
    report.unlink()
    try:
        report.symlink_to(outside)
    except OSError as exc:
        pytest.skip(f"symlink creation unavailable: {exc}")
    rows = snapshot(root, ["Q-123"], 0)
    assert ".artifacts/Q-123/REPORT.md" not in rows
    assert rows[".hx/outbox/dev__sol1/00000000000000000000000000000000.json"] == "pending"


@pytest.mark.skipif(os.name != "nt", reason="requires actual Windows handle and junction semantics")
def test_actual_windows_handle_positive_and_static_junction_control(tmp_path):
    root = tmp_path.resolve()
    key = "0" * 32
    fixture(root)
    rows = snapshot(root, ["Q-123"], 0)
    assert rows[".artifacts/Q-123/REPORT.md"] == fingerprint("fixture report")
    assert rows[f".hx/outbox/dev__sol1/{key}.json"] == "pending"

    outside = tmp_path.parent / "q2310-actual-windows-outside/Q-123"
    outside.mkdir(parents=True)
    (outside / "REPORT.md").write_text("OUTSIDE-PRIVATE")
    junction = root / ".artifacts/Q-999"
    import subprocess
    created = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(junction), str(outside)], capture_output=True)
    if created.returncode != 0:
        pytest.skip("Windows junction creation unavailable")
    assert ".artifacts/Q-999/REPORT.md" not in snapshot(root, ["Q-999"], 0)


@pytest.mark.parametrize("extended,ordinary", [
    (r"\\?\C:\Checkout\.artifacts\Q-123\REPORT.md", r"C:\checkout\.artifacts\q-123\report.md"),
    (r"\\?\UNC\Server\Share\Checkout\file.txt", r"\\server\share\checkout\FILE.TXT"),
])
def test_extended_dos_and_unc_handle_forms_normalize_exactly(extended, ordinary):
    assert lead_inbox._normalized_handle_identity(extended) == lead_inbox._normalized_handle_identity(ordinary)


@pytest.mark.parametrize("uncertain", [
    r"C:\checkout\..\REPORT.md",
    r"C:\checkout\.\REPORT.md",
    r"\\?\Volume{11111111-2222-3333-4444-555555555555}\checkout\REPORT.md",
    r"\\.\C:\checkout\REPORT.md",
    r"checkout\REPORT.md",
])
def test_uncertain_handle_path_forms_are_rejected(uncertain):
    with pytest.raises(ValueError):
        lead_inbox._normalized_handle_identity(uncertain)


def test_handle_api_failure_cli_is_nonzero_and_nonprivate(monkeypatch, tmp_path, capsys):
    install_windows_capability_shape(monkeypatch)
    root = tmp_path.resolve()
    fixture(root)
    monkeypatch.chdir(root)
    monkeypatch.setattr(sys, "argv", ["lead_inbox.py", "Q-123"])

    def broken_resolver(fd):
        raise lead_inbox.UnsupportedLeadInboxPlatform("static unsupported diagnostic")

    monkeypatch.setattr(lead_inbox, "_resolve_open_file_path", broken_resolver, raising=False)
    with pytest.raises(SystemExit) as exited:
        lead_inbox.main()
    assert exited.value.code == 2
    output = capsys.readouterr().out + capsys.readouterr().err
    assert "PRIVATE-BODY" not in output
    assert str(root) not in output


@pytest.mark.skipif(os.name != "nt", reason="requires actual Windows junction handle semantics")
def test_actual_windows_redirected_restored_junction_handle_is_not_read(monkeypatch, tmp_path):
    import subprocess

    root = tmp_path.resolve()
    fixture(root)
    parent = root / ".artifacts/Q-123"
    leaf = "REPORT.md"
    outside_parent = tmp_path.parent / "q2310-actual-race-outside/Q-123"
    outside_parent.mkdir(parents=True)
    outside_file = outside_parent / leaf
    outside_file.write_text("OUTSIDE-PRIVATE-REPORT")
    moved = parent.with_name(parent.name + "-original")
    real_lstat = lead_inbox.os.lstat
    leaf_lstats = {"count": 0}

    def restore_original():
        if parent.exists() or parent.is_symlink():
            os.rmdir(parent)
        if moved.exists():
            moved.rename(parent)

    def racing_lstat(path):
        if str(path).endswith(leaf):
            leaf_lstats["count"] += 1
            count = leaf_lstats["count"]
            if count == 1:
                parent.rename(moved)
                created = subprocess.run(
                    ["cmd", "/c", "mklink", "/J", str(parent), str(outside_parent)],
                    capture_output=True)
                if created.returncode != 0:
                    if moved.exists():
                        moved.rename(parent)
                    pytest.skip("Windows junction creation unavailable")
            try:
                return real_lstat(path)
            finally:
                if count == 2:
                    restore_original()
        return real_lstat(path)

    monkeypatch.setattr(lead_inbox.os, "lstat", racing_lstat)
    reads = spy_payload_reads(monkeypatch)
    try:
        rows = snapshot(root, ["Q-123"], 0)
    finally:
        if moved.exists():
            restore_original()
    assert ".artifacts/Q-123/REPORT.md" not in rows
    assert all(b"OUTSIDE-PRIVATE-REPORT" not in data for data in reads)
