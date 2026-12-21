import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from tools import lead_inbox
from tools.lead_inbox import snapshot


def _watch_pass(*args):
    from tools.lead_inbox import _watch_pass as implementation
    return implementation(*args)


def preserve_dirfd_capability(monkeypatch, wrapper):
    supported = set(lead_inbox.os.supports_dir_fd)
    supported.add(wrapper)
    monkeypatch.setattr(lead_inbox.os, "supports_dir_fd", supported)


def write_report(root, task="Q-123", name="REPORT.md", data="first"):
    path = root / ".artifacts" / task / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data)
    return path


def receipt_json(key, sender="dev-sol1", target="dev-lead", state="pending", body="PRIVATE"):
    return json.dumps(dict(id=key, sender=sender, target=target, state=state, body=body))


def write_receipt(root, role="sol1", key="0" * 32, state="pending", *, sender=None,
                  target="dev-lead", mtime=None, raw=None):
    folder = root / ".hx" / "outbox" / ("dev__" + role)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / (key + ".json")
    if raw is None:
        raw = receipt_json(key, sender or "dev-" + role, target, state)
    if isinstance(raw, bytes):
        path.write_bytes(raw)
    else:
        path.write_text(raw)
    if mtime is not None:
        os.utime(path, (mtime, mtime))
    return path


def fingerprint(text):
    return hashlib.sha256(text.encode()).hexdigest()


def test_inbox_only_surfaces_own_team_lead_receipts_and_requested_files(tmp_path):
    root = tmp_path.resolve()
    box = root / ".hx/outbox/dev__sol1"
    box.mkdir(parents=True)
    report = write_report(root)
    for n, (sender, target, state) in enumerate([
        ("dev-sol1", "dev-lead", "uncertain"),
        ("dev-sol1", "dev-astra", "pending"),
        ("dev-sol1", "dev-cloud1", "pending"),
        ("other-sol1", "dev-lead", "failed"),
        ("dev-sol1", "dev-lead", "delivered"),
    ]):
        key = f"{n:032x}"
        (box / (key + ".json")).write_text(json.dumps(dict(
            id=key, sender=sender, target=target, state=state, body="PRIVATE")))
    (box / ("a" * 32 + ".json")).write_text("{")
    before = snapshot(root, ["Q-123"], 0)
    assert len(before) == 3
    assert "pending" in before.values() and "uncertain" in before.values()
    report.write_text("other")
    assert snapshot(root, ["Q-123"], 0) != before
    assert not snapshot(root, ["Q-124"], 10**12)
    cmd = [sys.executable, "-I", str(Path(__file__).resolve().parents[1] / "tools/lead_inbox.py")]
    result = subprocess.run(cmd + ["Q-123"], cwd=root, capture_output=True, check=True)
    assert b"REPORT.md" in result.stdout and b"PRIVATE" not in result.stdout
    assert subprocess.run(cmd + ["../Q-123"], cwd=root, capture_output=True).returncode == 2


@pytest.mark.parametrize("task", ["../Q-123", "Q-123/../x", "/tmp/Q-1", "q-1", "Q-", "Q-1x", ""])
def test_snapshot_rejects_non_q_number_task_ids_at_input_boundary(tmp_path, task):
    with pytest.raises(ValueError):
        snapshot(tmp_path, [task], 0)


@pytest.mark.parametrize("tasks", ["Q-123", [None], [123], [b"Q-123"]])
def test_snapshot_rejects_wrong_task_container_and_types(tmp_path, tasks):
    with pytest.raises((TypeError, ValueError)):
        snapshot(tmp_path, tasks, 0)


def test_all_allowed_roles_targets_reports_and_progress_are_included(tmp_path):
    root = tmp_path.resolve()
    write_report(root, "Q-123", "REPORT.md", "report")
    write_report(root, "Q-123", "PROGRESS.md", "progress")
    keys = []
    for index, role in enumerate(("sol1", "sol2", "astra-deep")):
        for target_index, target in enumerate(("dev-lead", "dev-astra")):
            key = f"{index * 2 + target_index:032x}"
            keys.append(key)
            write_receipt(root, role, key, "queued-busy", target=target)
    rows = snapshot(root, ["Q-123"], 0)
    assert rows[".artifacts/Q-123/REPORT.md"] == fingerprint("report")
    assert rows[".artifacts/Q-123/PROGRESS.md"] == fingerprint("progress")
    for key in keys:
        assert rows[f".hx/outbox/dev__{'sol1' if key == keys[0] or key == keys[1] else 'sol2' if key in keys[2:4] else 'astra-deep'}/{key}.json"] == "queued-busy"


@pytest.mark.parametrize("state", ["pending", "uncertain", "failed", "queued-busy"])
def test_approved_unresolved_states_are_included(tmp_path, state):
    root = tmp_path.resolve()
    key = "1" * 32
    write_receipt(root, key=key, state=state)
    assert snapshot(root, ["Q-123"], 0)[f".hx/outbox/dev__sol1/{key}.json"] == state


@pytest.mark.parametrize("state", ["delivered", "pending ", "unknown", "", None, True, []])
def test_unapproved_or_wrong_typed_states_are_excluded(tmp_path, state):
    root = tmp_path.resolve()
    key = "2" * 32
    write_receipt(root, key=key, state=state)
    assert snapshot(root, ["Q-123"], 0) == {}


@pytest.mark.parametrize("field,value", [
    ("sender", "dev-cloud1"), ("sender", None), ("target", "dev-cloud1"), ("target", None),
    ("id", "9" * 32), ("id", None),
])
def test_wrong_or_ambiguous_receipt_identity_is_excluded(tmp_path, field, value):
    root = tmp_path.resolve()
    key = "3" * 32
    data = dict(id=key, sender="dev-sol1", target="dev-lead", state="pending", body="PRIVATE")
    data[field] = value
    write_receipt(root, key=key, raw=json.dumps(data))
    assert snapshot(root, ["Q-123"], 0) == {}


@pytest.mark.parametrize("raw", [
    "{", b"\xff\xfe\x00", json.dumps([]), json.dumps("pending"),
])
def test_malformed_json_shape_and_encoding_are_skipped(tmp_path, raw):
    root = tmp_path.resolve()
    write_receipt(root, key="4" * 32, raw=raw)
    assert snapshot(root, ["Q-123"], 0) == {}


def test_duplicate_json_keys_at_any_level_are_skipped(tmp_path):
    root = tmp_path.resolve()
    raw = '{"id":"' + "5" * 32 + '","id":"' + "5" * 32 + '","sender":"dev-sol1","target":"dev-lead","state":"pending","meta":{"x":1,"x":2}}'
    write_receipt(root, key="5" * 32, raw=raw)
    assert snapshot(root, ["Q-123"], 0) == {}


def test_stale_and_unrelated_receipts_are_excluded_without_private_output(tmp_path):
    root = tmp_path.resolve()
    stale = write_receipt(root, key="6" * 32, state="failed", mtime=100)
    write_receipt(root, key="7" * 32, state="pending", target="dev-cloud1")
    rows = snapshot(root, ["Q-123"], 200)
    assert rows == {}
    cmd = [sys.executable, "-I", str(Path(__file__).resolve().parents[1] / "tools/lead_inbox.py")]
    result = subprocess.run(cmd + ["Q-123"], cwd=root, capture_output=True, check=True)
    assert b"PRIVATE" not in result.stdout
    assert str(stale).encode() not in result.stdout
    assert ("6" * 32).encode() not in result.stdout
    assert ("7" * 32).encode() not in result.stdout


@pytest.mark.parametrize("name", [
    "A" * 32 + ".json", "abc.json", "0" * 31 + ".json", "0" * 33 + ".json",
    "0" * 32 + ".JSON", "0" * 32 + ".json.extra", "g" * 32 + ".json",
])
def test_only_exact_lowercase_hex_receipt_filenames_are_considered(tmp_path, name):
    root = tmp_path.resolve()
    folder = root / ".hx/outbox/dev__sol1"
    folder.mkdir(parents=True)
    key = name[:-5] if name.endswith(".json") else "8" * 32
    (folder / name).write_text(receipt_json(key if len(key) == 32 else "8" * 32))
    assert snapshot(root, ["Q-123"], 0) == {}


def test_directory_named_like_receipt_is_rejected(tmp_path):
    root = tmp_path.resolve()
    folder = root / ".hx/outbox/dev__sol1"
    folder.mkdir(parents=True)
    (folder / ("9" * 32 + ".json")).mkdir()
    assert snapshot(root, ["Q-123"], 0) == {}


def test_special_file_named_like_receipt_is_not_read(tmp_path):
    root = tmp_path.resolve()
    folder = root / ".hx/outbox/dev__sol1"
    folder.mkdir(parents=True)
    fifo = folder / ("a" * 32 + ".json")
    if not hasattr(os, "mkfifo"):
        pytest.skip("fifo unavailable")
    os.mkfifo(fifo)
    code = (
        "import sys; sys.path.insert(0, " + repr(str(Path(__file__).resolve().parents[1])) + ");"
        "from tools.lead_inbox import snapshot; print(snapshot(" + repr(str(root)) + ", ['Q-123'], 0))"
    )
    try:
        result = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, timeout=2)
    except subprocess.TimeoutExpired:
        pytest.fail("special file scan blocked")
    assert result.returncode == 0
    assert result.stdout.strip() == b"{}"


def symlink_or_skip(source, target):
    try:
        source.symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable")


def test_report_symlink_and_symlinked_artifacts_directory_are_skipped(tmp_path):
    root = tmp_path.resolve()
    outside = tmp_path.parent / "outside-q2291"
    outside.mkdir(exist_ok=True)
    (outside / "REPORT.md").write_text("outside-private")
    link_dir = root / ".artifacts"
    link_dir.mkdir()
    symlink_or_skip(link_dir / "Q-123", outside)
    assert snapshot(root, ["Q-123"], 0) == {}

    artifact_root = tmp_path.parent / "outside-artifacts-q2291"
    (artifact_root / "Q-123").mkdir(parents=True, exist_ok=True)
    (artifact_root / "Q-123/REPORT.md").write_text("outside-private")
    root2 = tmp_path / "second"
    root2.mkdir()
    symlink_or_skip(root2 / ".artifacts", artifact_root)
    assert snapshot(root2, ["Q-123"], 0) == {}


def test_outbox_sender_folder_and_individual_receipt_symlinks_are_skipped(tmp_path):
    root = tmp_path.resolve()
    outside = tmp_path.parent / "outside-outbox-q2291"
    outside.mkdir(exist_ok=True)
    key = "b" * 32
    (outside / (key + ".json")).write_text(receipt_json(key))

    outside_hx = tmp_path.parent / "outside-hx-q2291"
    outside_folder = outside_hx / "outbox/dev__sol1"
    outside_folder.mkdir(parents=True, exist_ok=True)
    (outside_folder / (key + ".json")).write_text(receipt_json(key))
    symlink_or_skip(root / ".hx", outside_hx)
    assert snapshot(root, ["Q-123"], 0) == {}

    root2 = tmp_path / "second"
    folder = root2 / ".hx/outbox/dev__sol1"
    folder.mkdir(parents=True)
    symlink_or_skip(folder / (key + ".json"), outside / (key + ".json"))
    assert snapshot(root2, ["Q-123"], 0) == {}

    root3 = tmp_path / "third"
    (root3 / ".hx/outbox").mkdir(parents=True)
    symlink_or_skip(root3 / ".hx/outbox/dev__sol1", outside)
    assert snapshot(root3, ["Q-123"], 0) == {}


def test_broken_and_cyclic_links_are_skipped(tmp_path):
    root = tmp_path.resolve()
    folder = root / ".hx/outbox/dev__sol1"
    folder.mkdir(parents=True)
    symlink_or_skip(folder / ("c" * 32 + ".json"), folder / "missing-target")
    first = folder / ("a" * 32 + ".json")
    second = folder / ("b" * 32 + ".json")
    symlink_or_skip(first, second)
    symlink_or_skip(second, first)
    assert snapshot(root, ["Q-123"], 0) == {}


def test_permission_error_during_scan_is_skipped_without_crash(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    write_receipt(root, key="d" * 32, state="pending")
    real_open = lead_inbox.os.open

    def deny(path, flags, mode=0o777, *, dir_fd=None):
        if isinstance(path, str) and path.endswith("d" * 32 + ".json"):
            raise PermissionError("denied")
        return real_open(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr(lead_inbox.os, "open", deny)
    preserve_dirfd_capability(monkeypatch, deny)
    assert snapshot(root, ["Q-123"], 0) == {}


def initial_lines(root, tasks=("Q-123",), now=1_000_000.0):
    previous = {}
    return previous, _watch_pass(root, tasks, 1, now, previous)


def test_watch_outputs_initial_once_change_once_and_same_content_rewrite_quiet(tmp_path):
    root = tmp_path.resolve()
    report = write_report(root, data="one")
    previous, lines = initial_lines(root)
    assert lines == [fingerprint("one")[:12] + " .artifacts/Q-123/REPORT.md"]
    assert _watch_pass(root, ["Q-123"], 1, 1_000_010.0, previous) == []
    report.write_text("two")
    assert _watch_pass(root, ["Q-123"], 1, 1_000_020.0, previous) == [
        fingerprint("two")[:12] + " .artifacts/Q-123/REPORT.md"]
    replacement = report.parent / "REPORT.tmp"
    replacement.write_text("two")
    os.replace(replacement, report)
    assert _watch_pass(root, ["Q-123"], 1, 1_000_030.0, previous) == []
    replacement.write_text("three")
    os.replace(replacement, report)
    assert _watch_pass(root, ["Q-123"], 1, 1_000_040.0, previous) == [
        fingerprint("three")[:12] + " .artifacts/Q-123/REPORT.md"]


def test_watch_receipt_state_transition_once_and_malformed_recovery_not_repeated(tmp_path):
    root = tmp_path.resolve()
    key = "e" * 32
    receipt = write_receipt(root, key=key, state="pending")
    rel = f".hx/outbox/dev__sol1/{key}.json"
    previous, lines = initial_lines(root)
    assert lines == ["pending" + " " + rel]
    assert _watch_pass(root, ["Q-123"], 1, 1_000_010.0, previous) == []
    receipt.write_text("{")
    assert _watch_pass(root, ["Q-123"], 1, 1_000_020.0, previous) == []
    write_receipt(root, key=key, state="pending")
    assert _watch_pass(root, ["Q-123"], 1, 1_000_030.0, previous) == []
    write_receipt(root, key=key, state="failed")
    assert _watch_pass(root, ["Q-123"], 1, 1_000_040.0, previous) == ["failed " + rel]
    assert _watch_pass(root, ["Q-123"], 1, 1_000_050.0, previous) == []


def test_watch_unreadable_transient_does_not_renotify_but_disappearance_does(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    key = "f" * 32
    receipt = write_receipt(root, key=key, state="pending")
    rel = f".hx/outbox/dev__sol1/{key}.json"
    previous, lines = initial_lines(root)
    assert lines == ["pending " + rel]
    real_open = lead_inbox.os.open

    def deny(path, flags, mode=0o777, *, dir_fd=None):
        if isinstance(path, str) and path.endswith(key + ".json"):
            raise PermissionError("denied")
        return real_open(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr(lead_inbox.os, "open", deny)
    preserve_dirfd_capability(monkeypatch, deny)
    assert _watch_pass(root, ["Q-123"], 1, 1_000_010.0, previous) == []
    monkeypatch.setattr(lead_inbox.os, "open", real_open)
    assert _watch_pass(root, ["Q-123"], 1, 1_000_020.0, previous) == []

    receipt.unlink()
    assert _watch_pass(root, ["Q-123"], 1, 1_000_030.0, previous) == []
    assert previous == {}
    write_receipt(root, key=key, state="pending")
    assert _watch_pass(root, ["Q-123"], 1, 1_000_040.0, previous) == ["pending " + rel]


def test_watch_moving_lookback_expiry_drops_memory_and_new_valid_data_surfaces(tmp_path):
    root = tmp_path.resolve()
    key = "a" * 32
    start = 1_000_000.0
    write_receipt(root, key=key, state="pending", mtime=start)
    rel = f".hx/outbox/dev__sol1/{key}.json"
    previous = {}
    assert _watch_pass(root, ["Q-123"], 1, start + 1800, previous) == ["pending " + rel]
    assert _watch_pass(root, ["Q-123"], 1, start + 3700, previous) == []
    assert previous == {}
    write_receipt(root, key=key, state="pending", mtime=start + 3700)
    assert _watch_pass(root, ["Q-123"], 1, start + 3701, previous) == ["pending " + rel]


def test_watch_memory_does_not_accumulate_unrelated_or_expired_items(tmp_path):
    root = tmp_path.resolve()
    previous = {}
    for index in range(20):
        write_receipt(root, key=f"{index:032x}", state="delivered")
    assert _watch_pass(root, ["Q-123"], 1, 1_000_000.0, previous) == []
    assert previous == {}


def test_cli_rejects_bad_task_and_uses_single_pass_contract(tmp_path):
    root = tmp_path.resolve()
    (root / ".hx").mkdir()
    write_report(root, data="contract")
    cmd = [sys.executable, "-I", str(Path(__file__).resolve().parents[1] / "tools/lead_inbox.py")]
    result = subprocess.run(cmd + ["Q-123"], cwd=root, capture_output=True, check=True)
    assert result.stdout.decode().count("REPORT.md") == 1
    assert subprocess.run(cmd + ["Q-123", "../escape"], cwd=root, capture_output=True).returncode == 2
    assert subprocess.run(cmd + ["Q-123", "--hours", "0"], cwd=root, capture_output=True).returncode == 2


def test_watch_resolved_or_unrelated_receipt_drops_memory_and_reappearance_is_new(tmp_path):
    root = tmp_path.resolve()
    key = "0" * 32
    rel = f".hx/outbox/dev__sol1/{key}.json"
    write_receipt(root, key=key, state="pending")
    previous, lines = initial_lines(root)
    assert lines == ["pending " + rel]
    write_receipt(root, key=key, state="delivered")
    assert _watch_pass(root, ["Q-123"], 1, 1_000_010.0, previous) == []
    assert previous == {}
    write_receipt(root, key=key, state="pending")
    assert _watch_pass(root, ["Q-123"], 1, 1_000_020.0, previous) == ["pending " + rel]


def test_watch_root_scan_failure_is_transient_for_reports_and_receipts(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    write_report(root, data="steady")
    key = "1" * 32
    write_receipt(root, key=key, state="pending")
    previous, lines = initial_lines(root)
    assert len(lines) == 2
    real_open_root = lead_inbox._open_root_secure

    def deny_root(path):
        raise PermissionError("root unavailable")

    monkeypatch.setattr(lead_inbox, "_open_root_secure", deny_root)
    assert _watch_pass(root, ["Q-123"], 1, 1_000_010.0, previous) == []
    monkeypatch.setattr(lead_inbox, "_open_root_secure", real_open_root)
    assert _watch_pass(root, ["Q-123"], 1, 1_000_020.0, previous) == []


def test_deeply_nested_json_is_skipped_without_uncaught_recursion(tmp_path):
    root = tmp_path.resolve()
    depth = 2000
    raw = '{"id":"' + "2" * 32 + '","sender":"dev-sol1","target":"dev-lead","state":"pending","nested":' + "[" * depth + "0" + "]" * depth + "}"
    write_receipt(root, key="2" * 32, raw=raw)
    assert snapshot(root, ["Q-123"], 0) == {}


def test_outbox_directory_symlink_is_skipped(tmp_path):
    root = tmp_path.resolve()
    outside = tmp_path.parent / "outside-outbox-dir-q2291"
    folder = outside / "dev__sol1"
    folder.mkdir(parents=True)
    key = "3" * 32
    (folder / (key + ".json")).write_text(receipt_json(key))
    (root / ".hx").mkdir(parents=True)
    symlink_or_skip(root / ".hx/outbox", outside)
    assert snapshot(root, ["Q-123"], 0) == {}


def test_unreadable_report_is_transient_and_unchanged_recovery_is_quiet(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    write_report(root, data="steady")
    previous, lines = initial_lines(root)
    assert lines == [fingerprint("steady")[:12] + " .artifacts/Q-123/REPORT.md"]
    real_open = lead_inbox.os.open

    def deny_report(path, flags, mode=0o777, *, dir_fd=None):
        if path == "REPORT.md" and dir_fd is not None:
            raise PermissionError("denied")
        return real_open(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr(lead_inbox.os, "open", deny_report)
    preserve_dirfd_capability(monkeypatch, deny_report)
    assert _watch_pass(root, ["Q-123"], 1, 1_000_010.0, previous) == []
    monkeypatch.setattr(lead_inbox.os, "open", real_open)
    assert _watch_pass(root, ["Q-123"], 1, 1_000_020.0, previous) == []


def test_report_actual_disappearance_and_replacement_surfaces_again(tmp_path):
    root = tmp_path.resolve()
    report = write_report(root, data="same")
    line = fingerprint("same")[:12] + " .artifacts/Q-123/REPORT.md"
    previous, lines = initial_lines(root)
    assert lines == [line]
    report.unlink()
    assert _watch_pass(root, ["Q-123"], 1, 1_000_010.0, previous) == []
    assert previous == {}
    write_report(root, data="same")
    assert _watch_pass(root, ["Q-123"], 1, 1_000_020.0, previous) == [line]


def test_main_watch_uses_ten_second_sleep_and_fake_clock_without_real_wait(tmp_path, monkeypatch, capsys):
    root = tmp_path.resolve()
    (root / ".hx").mkdir()
    write_report(root, data="clock")
    monkeypatch.chdir(root)
    monkeypatch.setattr(sys, "argv", ["lead_inbox.py", "Q-123", "--watch"])
    times = iter([1_000_000.0, 1_000_010.0, 1_000_020.0])
    monkeypatch.setattr(lead_inbox.time, "time", lambda: next(times))
    sleeps = []

    def fake_sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) == 2:
            raise RuntimeError("finite scripted watch complete")

    monkeypatch.setattr(lead_inbox.time, "sleep", fake_sleep)
    with pytest.raises(RuntimeError, match="finite scripted"):
        lead_inbox.main()
    assert sleeps == [10, 10]
    out = capsys.readouterr().out
    assert out.count("REPORT.md") == 1


def test_canonical_root_symlink_resolves_and_scans_only_inside_target(tmp_path):
    root = tmp_path.resolve() / "actual"
    root.mkdir()
    (root / ".hx/outbox").mkdir(parents=True)
    write_report(root, data="canonical")
    link = tmp_path / "link-root"
    symlink_or_skip(link, root)
    rows = snapshot(link, ["Q-123"], 0)
    assert rows[".artifacts/Q-123/REPORT.md"] == fingerprint("canonical")


@pytest.mark.parametrize("since", [None, "0", True, float("nan"), float("inf")])
def test_snapshot_rejects_non_finite_or_wrong_typed_since(tmp_path, since):
    with pytest.raises(ValueError):
        snapshot(tmp_path, ["Q-123"], since)


def test_ineligible_receipt_replacement_drops_memory_and_valid_replacement_surfaces(tmp_path):
    root = tmp_path.resolve()
    key = "4" * 32
    receipt = write_receipt(root, key=key, state="pending")
    rel = f".hx/outbox/dev__sol1/{key}.json"
    previous, lines = initial_lines(root)
    assert lines == ["pending " + rel]
    receipt.unlink()
    replacement = receipt.with_suffix("")
    replacement.mkdir()
    os.replace(replacement, receipt)
    assert _watch_pass(root, ["Q-123"], 1, 1_000_010.0, previous) == []
    assert previous == {}
    receipt.rmdir()
    write_receipt(root, key=key, state="pending")
    assert _watch_pass(root, ["Q-123"], 1, 1_000_020.0, previous) == ["pending " + rel]


def test_symlink_receipt_replacement_drops_memory_and_valid_replacement_surfaces(tmp_path):
    root = tmp_path.resolve()
    key = "5" * 32
    receipt = write_receipt(root, key=key, state="pending")
    rel = f".hx/outbox/dev__sol1/{key}.json"
    previous, lines = initial_lines(root)
    assert lines == ["pending " + rel]
    outside = tmp_path.parent / "outside-linked-receipt-q2291"
    outside.write_text(receipt_json(key))
    receipt.unlink()
    symlink_or_skip(receipt, outside)
    assert _watch_pass(root, ["Q-123"], 1, 1_000_010.0, previous) == []
    assert previous == {}
    receipt.unlink()
    write_receipt(root, key=key, state="pending")
    assert _watch_pass(root, ["Q-123"], 1, 1_000_020.0, previous) == ["pending " + rel]


def test_transient_memory_is_pruned_after_positive_lookback(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    key = "6" * 32
    receipt = write_receipt(root, key=key, state="pending")
    rel = f".hx/outbox/dev__sol1/{key}.json"
    previous, lines = initial_lines(root)
    assert lines == ["pending " + rel]
    receipt.write_text("{")
    assert _watch_pass(root, ["Q-123"], 1, 1_000_010.0, previous) == []
    assert rel in previous
    assert _watch_pass(root, ["Q-123"], 1, 1_001_000.0 + 3601, previous) == []
    assert previous == {}


def test_nonstandard_json_constants_are_rejected_even_in_ignored_fields(tmp_path):
    root = tmp_path.resolve()
    key = "7" * 32
    data = json.loads(receipt_json(key))
    raw = json.dumps(data)[:-1] + ',"meta":NaN}'
    write_receipt(root, key=key, raw=raw)
    assert snapshot(root, ["Q-123"], 0) == {}


def test_watch_survives_disappearing_outbox_directory_without_busy_error(tmp_path):
    root = tmp_path.resolve()
    key = "8" * 32
    write_receipt(root, key=key, state="pending")
    rel = f".hx/outbox/dev__sol1/{key}.json"
    previous, lines = initial_lines(root)
    assert lines == ["pending " + rel]
    receipt = root / ".hx/outbox/dev__sol1" / (key + ".json")
    receipt.unlink()
    (root / ".hx/outbox/dev__sol1").rmdir()
    assert _watch_pass(root, ["Q-123"], 1, 1_000_010.0, previous) == []
    assert previous == {}


def test_watch_root_disappearance_is_actual_loss_not_crash(tmp_path):
    root = tmp_path.resolve() / "checkout"
    root.mkdir()
    (root / ".hx").mkdir()
    write_report(root, data="present")
    previous = {}
    assert _watch_pass(root, ["Q-123"], 1, 1_000_000.0, previous)
    moved = tmp_path / "checkout-moved"
    root.rename(moved)
    assert _watch_pass(root, ["Q-123"], 1, 1_000_010.0, previous) == []
    assert previous == {}
    moved.rename(root)
    assert _watch_pass(root, ["Q-123"], 1, 1_000_020.0, previous) == [
        fingerprint("present")[:12] + " .artifacts/Q-123/REPORT.md"]


@pytest.mark.parametrize("sender_key", ["dev__sol2", "wrong", None, 7])
def test_conflicting_sender_key_is_ambiguous_and_excluded(tmp_path, sender_key):
    root = tmp_path.resolve()
    key = "9" * 32
    data = dict(id=key, sender="dev-sol1", sender_key=sender_key, target="dev-lead", state="pending")
    write_receipt(root, key=key, raw=json.dumps(data))
    assert snapshot(root, ["Q-123"], 0) == {}


def test_missing_sender_key_remains_accepted_legacy_shape(tmp_path):
    root = tmp_path.resolve()
    key = "a" * 32
    data = dict(id=key, sender="dev-sol1", target="dev-lead", state="pending")
    write_receipt(root, key=key, raw=json.dumps(data))
    assert snapshot(root, ["Q-123"], 0)[f".hx/outbox/dev__sol1/{key}.json"] == "pending"


def install_windows_capability_shape(monkeypatch):
    """Make Linux look like the documented Windows Python capability surface."""
    monkeypatch.setattr(lead_inbox.os, "supports_dir_fd", set())
    monkeypatch.setattr(lead_inbox.os, "supports_fd", set())
    monkeypatch.delattr(lead_inbox.os, "O_DIRECTORY", raising=False)
    real_open = lead_inbox.os.open

    def windows_open(path, flags, mode=0o777, *, dir_fd=None):
        if dir_fd is not None:
            raise OSError(95, "dir_fd unsupported")
        return real_open(path, flags, mode)

    monkeypatch.setattr(lead_inbox.os, "open", windows_open)
    return real_open


def windows_fixture(root):
    (root / ".hx/outbox").mkdir(parents=True, exist_ok=True)
    write_report(root, data="fixture report")
    return write_receipt(root, key="0" * 32, state="pending", raw=json.dumps({
        "id": "0" * 32, "sender": "dev-sol1", "target": "dev-lead",
        "state": "pending", "body": "SYNTHETIC",
    }))


def test_windows_capability_shape_loses_no_valid_handoff(monkeypatch, tmp_path):
    install_windows_capability_shape(monkeypatch)
    root = tmp_path.resolve()
    key = "0" * 32
    windows_fixture(root)
    rows = snapshot(root, ["Q-123"], 0)
    assert rows[".artifacts/Q-123/REPORT.md"] == fingerprint("fixture report")
    assert rows[f".hx/outbox/dev__sol1/{key}.json"] == "pending"


def test_windows_capability_shape_cli_equivalent_watch_positive_controls(monkeypatch, tmp_path):
    install_windows_capability_shape(monkeypatch)
    root = tmp_path.resolve()
    key = "0" * 32
    report = root / ".artifacts/Q-123/REPORT.md"
    receipt = windows_fixture(root)
    write_report(root, name="PROGRESS.md", data="progress one")
    previous = {}
    lines = _watch_pass(root, ["Q-123"], 1, 1_000_000.0, previous)
    assert fingerprint("fixture report")[:12] + " .artifacts/Q-123/REPORT.md" in lines
    assert fingerprint("progress one")[:12] + " .artifacts/Q-123/PROGRESS.md" in lines
    assert "pending .hx/outbox/dev__sol1/00000000000000000000000000000000.json" in lines
    assert _watch_pass(root, ["Q-123"], 1, 1_000_010.0, previous) == []
    report.write_text("fixture report two")
    assert _watch_pass(root, ["Q-123"], 1, 1_000_020.0, previous) == [
        fingerprint("fixture report two")[:12] + " .artifacts/Q-123/REPORT.md"]
    replacement = report.parent / "REPORT.tmp"
    replacement.write_text("fixture report two")
    os.replace(replacement, report)
    assert _watch_pass(root, ["Q-123"], 1, 1_000_030.0, previous) == []
    write_receipt(root, key=key, state="failed")
    assert _watch_pass(root, ["Q-123"], 1, 1_000_040.0, previous) == [
        "failed .hx/outbox/dev__sol1/00000000000000000000000000000000.json"]
    receipt.unlink()
    assert _watch_pass(root, ["Q-123"], 1, 1_000_050.0, previous) == []
    assert ".hx/outbox/dev__sol1/00000000000000000000000000000000.json" not in previous


def test_windows_capability_shape_rejects_redirected_report_and_receipt(monkeypatch, tmp_path):
    install_windows_capability_shape(monkeypatch)
    root = tmp_path.resolve()
    windows_fixture(root)
    outside = tmp_path.parent / "q2297-windows-outside"
    outside.mkdir(exist_ok=True)
    key = "0" * 32
    (outside / (key + ".json")).write_text(receipt_json(key, body="OUTSIDE-PRIVATE"))
    (outside / "REPORT.md").write_text("OUTSIDE-PRIVATE")

    receipt = root / ".hx/outbox/dev__sol1" / (key + ".json")
    receipt.unlink()
    symlink_or_skip(receipt, outside / (key + ".json"))
    report = root / ".artifacts/Q-123/REPORT.md"
    report.unlink()
    symlink_or_skip(report, outside / "REPORT.md")
    rows = snapshot(root, ["Q-123"], 0)
    assert rows == {}


def test_windows_capability_shape_rejected_parent_symlink(monkeypatch, tmp_path):
    install_windows_capability_shape(monkeypatch)
    root = tmp_path.resolve()
    windows_fixture(root)
    outside = tmp_path.parent / "q2297-windows-parent-outside"
    (outside / "Q-123").mkdir(parents=True, exist_ok=True)
    (outside / "Q-123/REPORT.md").write_text("OUTSIDE-PRIVATE")
    (root / ".artifacts/Q-123").rename(root / ".artifacts/Q-123-real")
    symlink_or_skip(root / ".artifacts/Q-123", outside / "Q-123")
    rows = snapshot(root, ["Q-123"], 0)
    assert ".artifacts/Q-123/REPORT.md" not in rows
    assert rows[".hx/outbox/dev__sol1/00000000000000000000000000000000.json"] == "pending"


def test_windows_capability_shape_replacement_race_is_not_read(monkeypatch, tmp_path):
    install_windows_capability_shape(monkeypatch)
    root = tmp_path.resolve()
    report = root / ".artifacts/Q-123/REPORT.md"
    windows_fixture(root)
    real_open = lead_inbox.os.open

    def replacing_open(path, flags, mode=0o777, *, dir_fd=None):
        if str(path).endswith("REPORT.md") and dir_fd is None:
            replacement = report.parent / "replacement.tmp"
            replacement.write_text("RACE-PRIVATE")
            os.replace(replacement, report)
        return real_open(path, flags, mode)

    monkeypatch.setattr(lead_inbox.os, "open", replacing_open)
    rows = snapshot(root, ["Q-123"], 0)
    assert ".artifacts/Q-123/REPORT.md" not in rows


def test_windows_metadata_without_reparse_attributes_is_explicitly_unsupported(monkeypatch, tmp_path):
    install_windows_capability_shape(monkeypatch)
    monkeypatch.setattr(lead_inbox.sys, "platform", "win32")
    root = tmp_path.resolve()
    windows_fixture(root)
    real_lstat = lead_inbox.os.lstat

    class NoReparseMetadata:
        def __init__(self, wrapped):
            self.st_mode = wrapped.st_mode
            self.st_ino = wrapped.st_ino
            self.st_dev = wrapped.st_dev
            self.st_mtime = wrapped.st_mtime
            self.st_size = wrapped.st_size

    def fake_lstat(path):
        return NoReparseMetadata(real_lstat(path))

    monkeypatch.setattr(lead_inbox.os, "lstat", fake_lstat)
    error_type = getattr(lead_inbox, "UnsupportedLeadInboxPlatform", RuntimeError)
    with pytest.raises(error_type):
        snapshot(root, ["Q-123"], 0)


@pytest.mark.skipif(sys.platform != "win32", reason="requires actual Windows junction/reparse semantics")
def test_actual_windows_cli_positive_and_junction_controls(tmp_path):
    root = tmp_path.resolve()
    key = "0" * 32
    windows_fixture(root)
    cmd = [sys.executable, "-I", str(Path(__file__).resolve().parents[1] / "tools/lead_inbox.py")]
    result = subprocess.run(cmd + ["Q-123"], cwd=root, capture_output=True)
    assert result.returncode == 0
    stdout = result.stdout.decode()
    assert "REPORT.md" in stdout and "pending" in stdout and "SYNTHETIC" not in stdout

    outside = tmp_path.parent / "q2297-actual-windows-outside"
    (outside / "Q-123").mkdir(parents=True, exist_ok=True)
    (outside / "Q-123/REPORT.md").write_text("OUTSIDE-PRIVATE")
    junction = root / ".artifacts/Q-999"
    created = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(junction), str(outside / "Q-123")],
        capture_output=True)
    if created.returncode != 0:
        pytest.skip("Windows junction creation unavailable")
    rows = snapshot(root, ["Q-999"], 0)
    assert ".artifacts/Q-999/REPORT.md" not in rows


def test_descriptor_capability_selection_uses_actual_platform_features(monkeypatch):
    expected = (os.open in os.supports_dir_fd and os.listdir in os.supports_fd
                and hasattr(os, "O_DIRECTORY") and hasattr(os, "O_NOFOLLOW")
                and hasattr(os, "O_NONBLOCK"))
    assert lead_inbox._descriptor_scanner_supported() == expected
    install_windows_capability_shape(monkeypatch)
    assert lead_inbox._descriptor_scanner_supported() is False


@pytest.mark.parametrize("reparse_target", ["parent", "leaf"])
def test_windows_reparse_attribute_on_parent_or_leaf_is_rejected(monkeypatch, tmp_path, reparse_target):
    install_windows_capability_shape(monkeypatch)
    monkeypatch.setattr(lead_inbox.sys, "platform", "win32")
    root = tmp_path.resolve()
    key = "0" * 32
    windows_fixture(root)
    real_lstat = lead_inbox.os.lstat
    reparse_bit = getattr(lead_inbox.stat, "FILE_ATTRIBUTE_REPARSE_POINT", 1024)

    class WindowsMetadata:
        def __init__(self, wrapped, attributes):
            self.st_mode = wrapped.st_mode
            self.st_ino = wrapped.st_ino
            self.st_dev = wrapped.st_dev
            self.st_size = wrapped.st_size
            self.st_mtime = wrapped.st_mtime
            self.st_mtime_ns = getattr(wrapped, "st_mtime_ns", int(wrapped.st_mtime * 1_000_000_000))
            self.st_file_attributes = attributes

    def fake_lstat(path):
        wrapped = real_lstat(path)
        name = Path(path).name
        marked = name == "Q-123" if reparse_target == "parent" else name == "REPORT.md"
        return WindowsMetadata(wrapped, reparse_bit if marked else 0)

    monkeypatch.setattr(lead_inbox.os, "lstat", fake_lstat)
    rows = snapshot(root, ["Q-123"], 0)
    assert ".artifacts/Q-123/REPORT.md" not in rows
    assert rows[f".hx/outbox/dev__sol1/{key}.json"] == "pending"


def test_unsupported_windows_cli_error_is_nonzero_without_private_content(monkeypatch, tmp_path, capsys):
    install_windows_capability_shape(monkeypatch)
    monkeypatch.setattr(lead_inbox.sys, "platform", "win32")
    root = tmp_path.resolve()
    windows_fixture(root)
    monkeypatch.chdir(root)
    monkeypatch.setattr(sys, "argv", ["lead_inbox.py", "Q-123"])
    real_lstat = lead_inbox.os.lstat

    class NoReparseMetadata:
        def __init__(self, wrapped):
            self.st_mode = wrapped.st_mode

    monkeypatch.setattr(lead_inbox.os, "lstat", lambda path: NoReparseMetadata(real_lstat(path)))
    with pytest.raises(SystemExit) as exited:
        lead_inbox.main()
    assert exited.value.code == 2
    captured = capsys.readouterr()
    assert "SYNTHETIC" not in captured.out + captured.err
    assert "00000000000000000000000000000000" not in captured.out + captured.err


def test_windows_lstat_runtime_error_is_skipped_without_crash(monkeypatch, tmp_path):
    install_windows_capability_shape(monkeypatch)
    root = tmp_path.resolve()
    windows_fixture(root)
    real_lstat = lead_inbox.os.lstat

    def cyclic(path):
        if Path(path).name == "REPORT.md":
            raise RuntimeError("cyclic link")
        return real_lstat(path)

    monkeypatch.setattr(lead_inbox.os, "lstat", cyclic)
    rows = snapshot(root, ["Q-123"], 0)
    assert ".artifacts/Q-123/REPORT.md" not in rows
    assert rows[".hx/outbox/dev__sol1/00000000000000000000000000000000.json"] == "pending"


def test_windows_case_variant_report_filename_is_not_accepted(monkeypatch, tmp_path):
    install_windows_capability_shape(monkeypatch)
    root = tmp_path.resolve()
    windows_fixture(root)
    real_listdir = lead_inbox.os.listdir

    def case_variant_listdir(path):
        if Path(path).name == "Q-123":
            return ["report.md", "PROGRESS.md"]
        return real_listdir(path)

    monkeypatch.setattr(lead_inbox.os, "listdir", case_variant_listdir)
    rows = snapshot(root, ["Q-123"], 0)
    assert ".artifacts/Q-123/REPORT.md" not in rows
    assert rows[".hx/outbox/dev__sol1/00000000000000000000000000000000.json"] == "pending"


@pytest.mark.parametrize("redirected", [".artifacts", ".hx", ".hx/outbox"])
def test_windows_redirected_containment_root_is_rejected(monkeypatch, tmp_path, redirected):
    install_windows_capability_shape(monkeypatch)
    root = tmp_path.resolve()
    windows_fixture(root)
    outside = tmp_path.parent / ("q2297-outside-" + redirected.replace("/", "-").replace(".", ""))
    original = root / redirected
    moved = root / (redirected + "-real")
    original.rename(moved)
    if redirected == ".artifacts":
        (outside / "Q-123").mkdir(parents=True)
        (outside / "Q-123/REPORT.md").write_text("OUTSIDE-PRIVATE")
    else:
        (outside / "outbox/dev__sol1").mkdir(parents=True)
        nested = outside / "outbox"
        if redirected == ".hx/outbox":
            target = nested
        else:
            target = outside
        key = "0" * 32
        (nested / "dev__sol1" / (key + ".json")).write_text(receipt_json(key, body="OUTSIDE-PRIVATE"))
    if redirected == ".artifacts":
        target = outside
    symlink_or_skip(original, target)
    rows = snapshot(root, ["Q-123"], 0)
    if redirected == ".artifacts":
        assert ".artifacts/Q-123/REPORT.md" not in rows
        assert rows[".hx/outbox/dev__sol1/00000000000000000000000000000000.json"] == "pending"
    else:
        assert ".hx/outbox/dev__sol1/00000000000000000000000000000000.json" not in rows
        assert rows[".artifacts/Q-123/REPORT.md"] == fingerprint("fixture report")


def test_windows_broken_or_cyclic_link_is_not_followed(monkeypatch, tmp_path):
    install_windows_capability_shape(monkeypatch)
    root = tmp_path.resolve()
    windows_fixture(root)
    report = root / ".artifacts/Q-123/REPORT.md"
    report.unlink()
    symlink_or_skip(report, root / ".artifacts/Q-123/missing-target")
    rows = snapshot(root, ["Q-123"], 0)
    assert ".artifacts/Q-123/REPORT.md" not in rows
    assert rows[".hx/outbox/dev__sol1/00000000000000000000000000000000.json"] == "pending"
    report.unlink()
    link_a = root / ".artifacts/Q-123/link-a"
    symlink_or_skip(report, link_a)
    symlink_or_skip(link_a, report)
    rows = snapshot(root, ["Q-123"], 0)
    assert ".artifacts/Q-123/REPORT.md" not in rows
    assert rows[".hx/outbox/dev__sol1/00000000000000000000000000000000.json"] == "pending"


def test_windows_transient_unreadable_receipt_recovers_quietly(monkeypatch, tmp_path):
    install_windows_capability_shape(monkeypatch)
    root = tmp_path.resolve()
    key = "0" * 32
    windows_fixture(root)
    previous = {}
    first = _watch_pass(root, ["Q-123"], 1, 1_000_000.0, previous)
    assert f"pending .hx/outbox/dev__sol1/{key}.json" in first
    real_open = lead_inbox.os.open

    def deny_once(path, flags, mode=0o777, *, dir_fd=None):
        if str(path).endswith(key + ".json"):
            raise PermissionError("transient")
        return real_open(path, flags, mode)

    monkeypatch.setattr(lead_inbox.os, "open", deny_once)
    assert _watch_pass(root, ["Q-123"], 1, 1_000_010.0, previous) == []
    monkeypatch.setattr(lead_inbox.os, "open", real_open)
    assert _watch_pass(root, ["Q-123"], 1, 1_000_020.0, previous) == []


def test_windows_parent_replacement_before_leaf_check_is_not_read(monkeypatch, tmp_path):
    install_windows_capability_shape(monkeypatch)
    root = tmp_path.resolve()
    windows_fixture(root)
    report_dir = root / ".artifacts/Q-123"
    outside = tmp_path.parent / "q2297-parent-race-outside/Q-123"
    outside.mkdir(parents=True)
    (outside / "REPORT.md").write_text("PARENT-RACE-PRIVATE")
    real_lstat = lead_inbox.os.lstat
    armed = {"value": True}

    def replacing_parent_lstat(path):
        if armed["value"] and str(path).endswith("REPORT.md"):
            armed["value"] = False
            moved = root / ".artifacts/Q-123-original"
            report_dir.rename(moved)
            symlink_or_skip(report_dir, outside)
        return real_lstat(path)

    monkeypatch.setattr(lead_inbox.os, "lstat", replacing_parent_lstat)
    rows = snapshot(root, ["Q-123"], 0)
    assert ".artifacts/Q-123/REPORT.md" not in rows
    assert rows[".hx/outbox/dev__sol1/00000000000000000000000000000000.json"] == "pending"


def test_windows_zero_file_indices_are_explicitly_unsupported(monkeypatch, tmp_path):
    install_windows_capability_shape(monkeypatch)
    monkeypatch.setattr(lead_inbox.sys, "platform", "win32")
    root = tmp_path.resolve()
    windows_fixture(root)
    real_lstat = lead_inbox.os.lstat

    class ZeroInodeMetadata:
        def __init__(self, wrapped):
            self.st_mode = wrapped.st_mode
            self.st_ino = 0
            self.st_dev = wrapped.st_dev
            self.st_size = wrapped.st_size
            self.st_mtime = wrapped.st_mtime
            self.st_mtime_ns = getattr(wrapped, "st_mtime_ns", int(wrapped.st_mtime * 1_000_000_000))
            self.st_file_attributes = 0

    monkeypatch.setattr(lead_inbox.os, "lstat", lambda path: ZeroInodeMetadata(real_lstat(path)))
    with pytest.raises(lead_inbox.UnsupportedLeadInboxPlatform):
        snapshot(root, ["Q-123"], 0)
