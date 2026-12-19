"""Q-2144 round 2 step 2: freshness correctness of discovery reads and
bounded parallel read-only scanning.

The step-1 invocation memo served verified-unchanged content across separate
discovery phases, but inode/mtime_ns/size metadata cannot prove content
identity: a same-length rewrite in place with restored mtime keeps every
fingerprint field while changing bytes, and a transiently unreadable file was
memoized as permanently absent. Discovery must re-read freshly per phase
exactly as the original pre-step1 path did, and the sweep cost must instead
come down through bounded parallel READ-ONLY scanning of independent JSON
files. Workers never write, claim, print, expire, send, supersede or touch
live state; every mutation-adjacent decision keeps its fresh serialized
post-claim reread.
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from hx import host, say


def _write(path: Path, **fields) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    base = {
        "id": path.stem,
        "sender": "dev-opencode",
        "sender_key": "dev-opencode",
        "target": "dev-lead",
        "body": "x",
        "state": "delivered",
        "created_at": "2026-12-19T00:00:00+00:00",
    }
    base.update(fields)
    path.write_text(json.dumps(base), encoding="utf-8")
    return path


def _scan(key, root, discovery=None):
    if discovery is not None:
        return say._scan_sender_entries(key, root, discovery=discovery)
    return say._scan_sender_entries(key, root)


def test_same_length_rewrite_with_restored_metadata_is_freshly_seen(tmp_path):
    """The exact confirmed failure 1: rewrite in place to same-length bytes and
    restore the original mtime; inode, mtime_ns and size all stay equal, yet a
    later discovery phase must see the new content, as the original serial
    discovery path always did."""
    root = tmp_path / "outbox"
    path = _write(root / "dev__opencode" / "m1.json",
                  state="delivered", body="A" * 40)
    original = path.stat()
    key = "dev__opencode"
    # first discovery phase reads the delivered record (step1 threaded memo)
    discovery = getattr(say, "_DiscoveryCache", lambda: None)()
    first = dict(_scan(key, root, discovery))
    assert first[path] is not None and first[path]["state"] == "delivered"
    # adversarial same-length rewrite in place, original mtime restored
    payload = json.loads(path.read_text())
    payload["state"] = "cancelled"
    body_len = len(payload["body"])
    payload["body"] = "B" * body_len  # keep total length stable
    text = json.dumps(payload)
    original_text = path.read_text()
    # pad or trim to identical byte length
    delta = len(original_text) - len(text)
    payload["body"] = "B" * (body_len + delta)
    path.write_text(json.dumps(payload), encoding="utf-8")
    assert path.stat().st_size == original.st_size
    os.utime(path, ns=(original.st_atime_ns, original.st_mtime_ns))
    after = path.stat()
    assert (after.st_ino, after.st_mtime_ns, after.st_size) == (
        original.st_ino, original.st_mtime_ns, original.st_size)
    # a separate later discovery phase must observe the cancelled bytes
    second = dict(_scan(key, root, discovery))
    assert second[path] is not None, "rewritten file must still be read"
    assert second[path]["state"] == "cancelled", (
        "stale memoized content served across discovery phases; "
        "metadata alone cannot prove content identity")


def test_transient_unreadable_read_is_never_cached(tmp_path):
    """The exact confirmed failure 2: a file whose first read fails transiently
    (stat succeeds, bytes unreadable) must never be memoized as absent; once
    readable, a later discovery phase returns its record."""
    root = tmp_path / "outbox"
    path = _write(root / "dev__opencode" / "m1.json", state="accepted")
    key = "dev__opencode"
    discovery = getattr(say, "_DiscoveryCache", lambda: None)()
    path.chmod(0o000)
    try:
        first = dict(_scan(key, root, discovery))
        assert first[path] is None  # fail-closed, correct for this phase
    finally:
        path.chmod(0o644)
    # unchanged file now readable: the original path re-read it fresh
    second = dict(_scan(key, root, discovery))
    assert second[path] is not None, (
        "a transiently failed read was cached; failed reads must never be memoized")
    assert second[path]["state"] == "accepted"


# ---- bounded parallel read-only scanning ---------------------------------

def _big_sender(root: Path, key: str, count: int, *, corrupt_every: int = 0) -> list[Path]:
    written = []
    for i in range(count):
        path = root / key / f"m{i:04d}.json"
        if corrupt_every and i % corrupt_every == 0:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("{corrupt", encoding="utf-8")
        else:
            _write(path, state="delivered" if i % 2 else "pending")
        written.append(path)
    return written


def test_parallel_scan_matches_serial_read_results(tmp_path):
    root = tmp_path / "outbox"
    paths = _big_sender(root, "dev__opencode", 60, corrupt_every=7)
    scanned = dict(say._scan_sender_entries("dev__opencode", root))
    expected = {p: say._read_record(p) for p in paths}
    assert scanned == expected


def test_output_order_is_enumeration_order_even_when_reads_finish_out_of_order(tmp_path, monkeypatch):
    root = tmp_path / "outbox"
    _big_sender(root, "dev__opencode", 40)
    real = say._read_record
    def slow_inverse(path):
        # later files complete first: finished order is not enumeration order
        digits = int(path.stem[1:])
        time.sleep(0.001 * (40 - digits))
        return real(path)
    monkeypatch.setattr(say, "_read_record", slow_inverse)
    scanned = say._scan_sender_entries("dev__opencode", root)
    names = [p.name for p, _ in scanned]
    assert names == sorted(names), "scan output must stay in deterministic enumeration order"


def test_concurrent_reads_never_exceed_the_documented_bound(tmp_path, monkeypatch):
    root = tmp_path / "outbox"
    _big_sender(root, "dev__opencode", 48)
    real = say._read_record
    active = 0
    peak = 0
    lock = threading.Lock()
    def measuring(path):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        try:
            time.sleep(0.005)  # force overlap so the peak is meaningful
            return real(path)
        finally:
            with lock:
                active -= 1
    monkeypatch.setattr(say, "_read_record", measuring)
    say._scan_sender_entries("dev__opencode", root)
    bound = getattr(say, "_PARALLEL_SCAN_WORKERS", None)
    assert bound is not None, "the worker bound must be a documented module constant"
    assert 1 < bound <= 8, "bounded, conservative"
    assert peak <= bound, f"peak concurrency {peak} exceeded bound {bound}"


def test_small_batch_never_constructs_an_executor(tmp_path, monkeypatch):
    root = tmp_path / "outbox"
    _big_sender(root, "dev__opencode", 3)
    import concurrent.futures
    def boom(*a, **k):
        raise AssertionError("executor must not start for a small batch")
    monkeypatch.setattr(concurrent.futures, "ThreadPoolExecutor", boom)
    scanned = dict(say._scan_sender_entries("dev__opencode", root))
    assert sum(1 for r in scanned.values() if r is not None) == 3


def test_executor_startup_failure_falls_back_to_serial(tmp_path, monkeypatch):
    root = tmp_path / "outbox"
    _big_sender(root, "dev__opencode", 40)
    import concurrent.futures
    def boom(*a, **k):
        raise RuntimeError("no threads available")
    monkeypatch.setattr(concurrent.futures, "ThreadPoolExecutor", boom)
    scanned = dict(say._scan_sender_entries("dev__opencode", root))
    assert len(scanned) == 40
    assert sum(1 for r in scanned.values() if r is not None) == 40


def test_scan_workers_never_write(tmp_path, monkeypatch):
    """Discovery is read-only: a scan must not create, modify or delete any
    file in the outbox tree it scans."""
    root = tmp_path / "outbox"
    paths = _big_sender(root, "dev__opencode", 30)
    before = {str(p): p.read_bytes() for p in root.rglob("*.json")}
    before_stat = {str(p): (p.stat().st_mtime_ns, p.stat().st_size) for p in root.rglob("*.json")}
    say._scan_sender_entries("dev__opencode", root)
    after = {str(p): p.read_bytes() for p in root.rglob("*.json")}
    after_stat = {str(p): (p.stat().st_mtime_ns, p.stat().st_size) for p in root.rglob("*.json")}
    assert before == after and before_stat == after_stat
    assert len(after) == len(paths)


def test_new_file_added_between_phases_is_discovered(tmp_path):
    root = tmp_path / "outbox"
    _write(root / "dev__opencode" / "m1.json")
    first = dict(say._scan_sender_entries("dev__opencode", root))
    assert len(first) == 1
    late = _write(root / "dev__opencode" / "m2.json")
    second = dict(say._scan_sender_entries("dev__opencode", root))
    assert late in second and len(second) == 2


def test_removed_file_between_phases_is_not_served(tmp_path):
    root = tmp_path / "outbox"
    gone = _write(root / "dev__opencode" / "m1.json")
    _write(root / "dev__opencode" / "m2.json")
    first = dict(say._scan_sender_entries("dev__opencode", root))
    assert gone in first
    gone.unlink()
    second = dict(say._scan_sender_entries("dev__opencode", root))
    assert gone not in second and len(second) == 1
