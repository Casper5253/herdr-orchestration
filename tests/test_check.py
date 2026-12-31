
from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from unittest.mock import Mock

import pytest

from hx import check


_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

_GIT_ENV = {
    **os.environ,
    "GIT_AUTHOR_NAME": "Test",
    "GIT_AUTHOR_EMAIL": "test@example.com",
    "GIT_COMMITTER_NAME": "Test",
    "GIT_COMMITTER_EMAIL": "test@example.com",
}


def git(root, *args):
    return subprocess.run(
        ["git", "-c", "core.excludesFile=", *args], cwd=root, check=True, text=True, capture_output=True, env=_GIT_ENV,
        creationflags=_NO_WINDOW)


@pytest.fixture(scope="module")
def repo(tmp_path_factory):
    # Each worker owns two possible seeds. Never give a test a mutable seed
    # or a linked worktree sharing an index, refs or object files.
    seeds = {}

    def copy_repo(tmp_path, *, ignore_hx=True):
        if ignore_hx not in seeds:
            parent = tmp_path_factory.mktemp("check-seed")
            seeds[ignore_hx] = _seed_repo(parent, ignore_hx=ignore_hx)
        # Windows receipts contain a revision, command slug and temporary suffix.
        # Keep the repository under the same run root without the long test name.
        destination = tmp_path_factory.mktemp("r") / "repo"
        return shutil.copytree(seeds[ignore_hx], destination)

    return copy_repo


def _seed_repo(tmp_path, *, ignore_hx):
    root = tmp_path / "repo"
    root.mkdir()
    # An empty template skips copying Git's sample hooks, and the commit identity
    git(root, "init", "-q", "--template=")
    (root / ".gitignore").write_text(".hx/\n" if ignore_hx else "", encoding="utf-8")
    (root / "a.txt").write_text("one\n", encoding="utf-8")
    git(root, "add", ".gitignore", "a.txt")
    git(root, "commit", "-q", "-m", "first")
    return root


def receipts(root):
    return sorted((root / ".hx" / "receipts").glob("*.json"))


def head(root):
    return git(root, "rev-parse", "HEAD").stdout.strip()


def tree(root):
    return git(root, "rev-parse", "HEAD^{tree}").stdout.strip()


def write_untracked_state(root):
    for name in (".hx/outbox/x.json", ".hx/receipts/y.json", ".hx/afk-test.tsv",
                 ".artifacts/scratch.txt"):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{}\n", encoding="utf-8")


def test_untracked_state_does_not_make_a_clean_checkout_dirty(tmp_path, repo):
    root = repo(tmp_path, ignore_hx=False)
    write_untracked_state(root)
    command = [sys.executable, "-c", "print('clean receipt')"]

    assert check.run(command, cwd=root) == 0

    path = check.receipt_path(root, head(root), command)
    assert path.is_file(), "untracked state caused a dirty receipt"
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["dirty"] is False
    assert data["tree"] == tree(root)


def test_dirty_tree_receipt_verifies_after_committing_code_only(tmp_path, repo):
    root = repo(tmp_path, ignore_hx=False)
    write_untracked_state(root)
    (root / "a.txt").write_text("changed\n", encoding="utf-8")
    (root / "new.txt").write_text("new\n", encoding="utf-8")
    command = [sys.executable, "-c", "print('code-only receipt')"]

    assert check.run(command, cwd=root) == 0

    git(root, "add", "a.txt", "new.txt")
    git(root, "commit", "-q", "-m", "code only")
    path = check.receipt_path(root, tree(root), command)
    assert check.verify("HEAD", " ".join(command), cwd=root) == 0
    assert json.loads(path.read_text(encoding="utf-8"))["dirty"] is True


def test_dirty_tree_receipt_includes_changed_tracked_brief(tmp_path, repo):
    root = repo(tmp_path, ignore_hx=False)
    brief = root / ".hx" / "briefs" / "a.md"
    brief.parent.mkdir(parents=True)
    brief.write_text("original\n", encoding="utf-8")
    git(root, "add", ".hx/briefs/a.md")
    git(root, "commit", "-q", "-m", "add brief")
    brief.write_text("changed\n", encoding="utf-8")
    write_untracked_state(root)
    command = [sys.executable, "-c", "print('tracked brief receipt')"]

    assert check.run(command, cwd=root) == 0

    git(root, "add", ".hx/briefs/a.md")
    git(root, "commit", "-q", "-m", "change brief")
    path = check.receipt_path(root, tree(root), command)
    assert check.verify("HEAD", " ".join(command), cwd=root) == 0
    assert json.loads(path.read_text(encoding="utf-8"))["dirty"] is True


def test_dirty_tree_receipt_verifies_after_committing_exact_files(tmp_path, repo):
    root = repo(tmp_path)
    original = head(root)
    command = [sys.executable, "-c", "print('dirty receipt')"]
    (root / "a.txt").write_text("changed\n", encoding="utf-8")
    (root / "new.txt").write_text("new\n", encoding="utf-8")

    assert check.run(command, cwd=root) == 0

    files = receipts(root)
    assert len(files) == 1
    data = json.loads(files[0].read_text(encoding="utf-8"))
    assert data["dirty"] is True
    assert data["commit"] == original
    assert data["base_commit"] == original
    assert data["tree"] != tree(root)
    assert files[0].name.startswith(data["tree"])

    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "dirty state")
    assert check.verify("HEAD", " ".join(command), cwd=root) == 0


def test_a_subset_commit_does_not_verify_and_says_the_trees_differ(tmp_path, repo, capsys):
    root = repo(tmp_path)
    command = [sys.executable, "-c", "print('dirty receipt')"]
    (root / "a.txt").write_text("changed\n", encoding="utf-8")
    (root / "new.txt").write_text("new\n", encoding="utf-8")
    assert check.run(command, cwd=root) == 0

    git(root, "add", "a.txt")
    git(root, "commit", "-q", "-m", "subset")
    capsys.readouterr()
    assert check.verify("HEAD", " ".join(command), cwd=root) == 1
    assert "trees differ" in capsys.readouterr().err


def test_an_untracked_file_is_part_of_the_dirty_tree(tmp_path, repo):
    root = repo(tmp_path)
    command = [sys.executable, "-c", "print('new file')"]
    (root / "new.txt").write_text("new\n", encoding="utf-8")

    assert check.run(command, cwd=root) == 0

    data = json.loads(receipts(root)[0].read_text(encoding="utf-8"))
    assert data["dirty"] is True
    assert data["tree"] != tree(root)
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "new file")
    assert check.verify("HEAD", " ".join(command), cwd=root) == 0


def test_a_dirty_run_leaves_the_real_index_unchanged(tmp_path, repo):
    root = repo(tmp_path)
    command = [sys.executable, "-c", "print('dirty receipt')"]
    (root / "a.txt").write_text("changed\n", encoding="utf-8")
    (root / "new.txt").write_text("new\n", encoding="utf-8")
    assert git(root, "diff", "--cached").stdout == ""

    assert check.run(command, cwd=root) == 0

    assert git(root, "diff", "--cached").stdout == ""
    assert "a.txt" in git(root, "status", "--porcelain").stdout
    assert "new.txt" in git(root, "status", "--porcelain").stdout


def test_receipt_fields_and_exit_code_passthrough(tmp_path, repo):
    root = repo(tmp_path)
    passing = [sys.executable, "-c", "print('hello receipt')"]
    assert check.run(passing, cwd=root) == 0

    files = receipts(root)
    assert len(files) == 1
    data = json.loads(files[0].read_text(encoding="utf-8"))
    assert data["repo"] == str(root.resolve())
    assert data["commit"] == head(root)
    assert data["base_commit"] == head(root)
    assert data["tree"] == tree(root)
    assert data["dirty"] is False
    assert data["command"] == passing
    assert data["command_text"] == " ".join(passing)
    assert data["started_at"]
    assert data["ended_at"]
    assert data["duration_seconds"] >= 0
    assert data["exit_code"] == 0
    assert data["passed"] is True
    assert "hello receipt" in data["output_tail"]

    failing = [sys.executable, "-c", "import sys; sys.exit(7)"]
    assert check.run(failing, cwd=root) == 7
    failed = next(
        json.loads(path.read_text(encoding="utf-8")) for path in receipts(root)
        if json.loads(path.read_text(encoding="utf-8"))["command"] == failing)
    assert failed["exit_code"] == 7
    assert failed["passed"] is False


def test_check_cli_writes_unicode_receipt_with_cp1252_stdout(tmp_path, repo):
    root = repo(tmp_path)
    policy = tmp_path / "policy-zero.json"
    policy.write_text('{"check_min_free_memory_gb": 0}', encoding="utf-8")
    line = "\u276f \u96ea caf\u00e9"
    payload = (line + "\n").encode("utf-8")
    child = f"import sys; sys.stdout.buffer.write({payload!r})"
    result = subprocess.run(
        [sys.executable, "-c", "import runpy; from hx import usage; usage.free_memory_gb = lambda: 8; "
         "runpy.run_module('hx', run_name='__main__', alter_sys=True)",
         "check", "--", sys.executable, "-c", child],
        cwd=root,
        env={**os.environ, "PYTHONPATH": str(Path(check.__file__).resolve().parents[1]),
             "PYTHONUTF8": "1", "PYTHONIOENCODING": "cp1252:strict",
             "HX_POLICY_PATH": str(policy),
             "HX_HEAVY_LOCK_PATH": str(tmp_path / "heavy.lock")},
        capture_output=True, encoding="cp1252",
        creationflags=_NO_WINDOW,
    )

    assert result.returncode == 0, result.stderr
    path, = receipts(root)
    assert result.stdout.splitlines() == ["? ? caf\u00e9", f"hx check: receipt {path}"]
    receipt = json.loads(path.read_text(encoding="utf-8"))
    assert receipt["exit_code"] == 0
    assert receipt["output_tail"] == [line]


def test_receipt_keeps_the_last_forty_output_lines(tmp_path, repo):
    root = repo(tmp_path)
    command = [sys.executable, "-c", "for i in range(50): print(i)"]
    assert check.run(command, cwd=root) == 0

    data = json.loads(receipts(root)[0].read_text(encoding="utf-8"))
    assert len(data["output_tail"]) == 40
    assert data["output_tail"][0] == "10"
    assert data["output_tail"][-1] == "49"


def test_verify_matches_commit_and_command(tmp_path, repo, capsys):
    root = repo(tmp_path)
    command = [sys.executable, "-c", "print('verified')"]
    check.run(command, cwd=root)
    capsys.readouterr()

    assert check.verify("HEAD", " ".join(command), cwd=root) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["commit"] == head(root)
    assert printed["command"] == command


def test_verify_without_a_command_accepts_any_passing_receipt(tmp_path, repo):
    root = repo(tmp_path)
    check.run([sys.executable, "-c", "print('ok')"], cwd=root)
    assert check.verify("HEAD", cwd=root) == 0


def test_verify_requires_the_exact_command(tmp_path, repo):
    root = repo(tmp_path)
    check.run([sys.executable, "-c", "print('ok')"], cwd=root)
    assert check.verify("HEAD", "a different command", cwd=root) == 1


def test_stale_commit_fails_verify(tmp_path, repo):
    root = repo(tmp_path)
    old = head(root)
    command = [sys.executable, "-c", "print('ok')"]
    check.run(command, cwd=root)
    (root / "a.txt").write_text("two\n", encoding="utf-8")
    git(root, "add", "a.txt")
    git(root, "commit", "-q", "-m", "second")

    assert check.verify("HEAD", " ".join(command), cwd=root) == 1
    assert check.verify(old, " ".join(command), cwd=root) == 0


def test_failed_run_fails_verify(tmp_path, repo, capsys):
    root = repo(tmp_path)
    command = [sys.executable, "-c", "import sys; sys.exit(3)"]
    assert check.run(command, cwd=root) == 3
    capsys.readouterr()

    assert check.verify("HEAD", " ".join(command), cwd=root) == 1
    printed = json.loads(capsys.readouterr().out)
    assert printed["exit_code"] == 3


def test_no_receipt_says_what_is_missing(tmp_path, repo, capsys):
    root = repo(tmp_path)

    assert check.verify("HEAD", "npm run check", cwd=root) == 1
    assert "no receipt" in capsys.readouterr().err


def test_a_rerun_replaces_the_receipt(tmp_path, repo):
    root = repo(tmp_path)
    command = [sys.executable, "-c", "print('ok')"]
    assert check.run(command, cwd=root) == 0
    assert check.run(command, cwd=root) == 0

    assert len(receipts(root)) == 1
    assert check.verify("HEAD", " ".join(command), cwd=root) == 0

def test_windows_command_shim_is_resolved(tmp_path, repo, monkeypatch):
    if os.name != "nt":
        return
    root = repo(tmp_path)
    shim = root / "tool.cmd"
    shim.write_text("@echo off\r\necho shim-ok\r\n", encoding="ascii")
    git(root, "add", "tool.cmd")
    git(root, "commit", "-q", "-m", "shim")
    monkeypatch.setenv("PATH", str(root) + os.pathsep + os.environ.get("PATH", ""))

    assert check.run(["tool"], cwd=root) == 0

    data = json.loads(receipts(root)[0].read_text(encoding="utf-8"))
    assert data["command"] == ["tool"]
    assert "shim-ok" in data["output_tail"]
    assert check.verify("HEAD", "tool", cwd=root) == 0


def test_untracked_brief_counts_so_committing_it_with_the_code_verifies(tmp_path, repo):
    root = repo(tmp_path, ignore_hx=False)
    write_untracked_state(root)
    brief = root / ".hx" / "briefs" / "Q-1.md"
    brief.parent.mkdir(parents=True, exist_ok=True)
    brief.write_text("brief\n", encoding="utf-8")
    (root / "a.txt").write_text("changed\n", encoding="utf-8")
    command = [sys.executable, "-c", "print('brief receipt')"]

    assert check.run(command, cwd=root) == 0
    git(root, "add", "a.txt", ".hx/briefs/Q-1.md")
    git(root, "commit", "-q", "-m", "code and brief")

    assert check.verify("HEAD", " ".join(command), cwd=root) == 0


def test_a_second_check_waits_while_the_first_holds_the_lock(tmp_path, repo, capsys, monkeypatch):
    root = repo(tmp_path)
    lock = tmp_path / "heavy.lock"
    first = check.acquire_heavy_lock(lock, command=["first", "check"], repo=root)
    finished = threading.Event()
    result = {}

    def second():
        result["rc"] = check.run_locked(
            [sys.executable, "-c", "print('second ran')"], cwd=root,
            stream=io.StringIO(), lock_path=lock, memory_reader=lambda: 8.0)
        finished.set()

    # The second check resolves its Git root before it even attempts the lock.
    waiting = threading.Event()
    announce = check._announce_holder

    def observe_wait(info, label):
        announce(info, label)
        waiting.set()

    monkeypatch.setattr(check, "_announce_holder", observe_wait)
    thread = threading.Thread(target=second)
    thread.start()
    try:
        assert waiting.wait(10), "the second check never reported contention"
        assert not finished.is_set(), "the second check did not wait for the lock"
        assert receipts(root) == [], "the second check ran while the lock was held"
    finally:
        first.release()
        thread.join(10)
    assert finished.is_set()
    assert result["rc"] == 0
    assert len(receipts(root)) == 1
    assert check.lock_holder(lock) is None
    assert "first check" in capsys.readouterr().err


def test_a_dead_holders_lock_is_taken_over(tmp_path):
    lock = tmp_path / "heavy.lock"
    dead = subprocess.Popen([sys.executable, "-c", "pass"], creationflags=_NO_WINDOW)
    dead.wait()
    lock.write_text(json.dumps({
        "pid": dead.pid, "command": "dead run", "repo": str(tmp_path),
        "started_at": "2026-12-07T00:00:00+00:00"}), encoding="utf-8")

    held = check.acquire_heavy_lock(lock, command=["new", "check"], repo=tmp_path,
                                    poll=0.02)
    try:
        info = json.loads(lock.read_text(encoding="utf-8"))
        assert info["pid"] == os.getpid()
        assert info["command"] == "new check"
    finally:
        held.release()
    assert check.lock_holder(lock) is None


@pytest.mark.parametrize("free", [.76, None])
def test_heavy_probe_refuses_unsafe_memory_after_600_seconds(tmp_path, monkeypatch, capsys, free):
    clock = [0.0]
    lock, run = Mock(), Mock(return_value=0)
    monkeypatch.setattr(check, "repo_root", lambda cwd: tmp_path)
    monkeypatch.setattr(check, "acquire_heavy_lock", lambda *a, **k: lock)
    monkeypatch.setattr(check, "_min_free_memory_gb", lambda: 4.0)
    monkeypatch.setattr(check, "run", run)

    def sleep(seconds):
        clock[0] += seconds

    rc = check.run_locked(["fake-only"], record=False, memory_reader=lambda: free,
                          now=lambda: clock[0], sleep=sleep)
    assert clock[0] == 600
    lock.release.assert_called_once_with()
    run.assert_not_called()
    assert rc != 0
    err = capsys.readouterr().err
    reason = err.splitlines()[-1]
    assert "refused" in reason and "10 minutes" in err
    assert ("unknown" if free is None else str(free)) in reason


@pytest.mark.parametrize("record", [False, True])
@pytest.mark.parametrize("final,allowed", [(2.0, True), (1.2, True), (1.19, False), (None, False)])
def test_timeout_at_two_gib_rechecks_floor_before_launch(
        tmp_path, monkeypatch, capsys, record, final, allowed):
    lock = tmp_path / "lock"
    clock = [0.0]
    available = [2.0]
    execute = Mock(return_value=(0, []))
    monkeypatch.setattr(check, "repo_root", lambda cwd: tmp_path)
    monkeypatch.setattr(check, "_git", lambda *a: "fake-commit")
    monkeypatch.setattr(check, "commit_tree", lambda *a: "fake-tree")
    monkeypatch.setattr(check, "worktree_status", lambda root: "")
    monkeypatch.setattr(check, "_execute", execute)

    def sleep(seconds):
        clock[0] += seconds

    def read():
        assert check.lock_holder(lock) is not None
        return available[0]

    def lookup(name):
        assert clock[0] == 600
        available[0] = final
        return name

    monkeypatch.setattr(check.shutil, "which", lookup)
    rc = check.run_locked(["fake-only"], cwd=tmp_path, lock_path=lock, record=record,
                          memory_threshold_gb=4.0, memory_reader=read,
                          now=lambda: clock[0], sleep=sleep)
    assert clock[0] == 600
    assert execute.call_count == int(allowed)
    assert (rc == 0) is allowed
    assert check.lock_holder(lock) is None
    err = capsys.readouterr().err
    if allowed:
        assert "warning" in err.lower() and "4.0 GiB" in err and "refused" not in err
        assert f"{final} GiB" in err and "admitted" in err
    else:
        assert "refused" in err and "admitted" not in err
    if allowed and record:
        path, = receipts(tmp_path)
        data = json.loads(path.read_text(encoding="utf-8"))
        assert data["memory_wait_timed_out"] is True and data["memory_wait_s"] == 600
        assert data["free_memory_gib"] == final and data["memory_disposition"] == "admitted"
    else:
        assert not receipts(tmp_path)


@pytest.mark.parametrize("free,busy,allowed", [
    (.76, False, False), (None, False, False), (1.19, False, False),
    (1.2, False, True), (1.38, False, True), (2.0, False, True), (2.0, True, False),
    (5, True, False), (4.0, False, True), (5, False, True),
])
@pytest.mark.parametrize("entry", [check.main, check.heavy_main])
def test_status_checks_memory_even_with_a_holder(monkeypatch, capsys, free, busy, allowed, entry):
    monkeypatch.setattr(check, "lock_holder", lambda path: {"command": "fake-busy"} if busy else None)
    read = Mock(return_value=free)
    monkeypatch.setattr(check.usage, "free_memory_gb", read)
    monkeypatch.setattr(check, "_min_free_memory_gb", lambda: 4.0)
    assert (entry(["--status"]) == 0) is allowed
    read.assert_called_once_with()
    out = capsys.readouterr().out
    assert ("unknown" if free is None else str(free)) in out
    assert ("fake-busy" in out) is busy
    if allowed:
        assert ("warning" in out.lower()) is (free < 4)
        if free < 4:
            assert "4.0 GiB" in out and "1.2 GiB" in out


def test_memory_recovery_at_deadline_cannot_replace_the_fresh_read(tmp_path, monkeypatch, capsys):
    clock = [0.]
    run = Mock(return_value=0)
    monkeypatch.setattr(check, "repo_root", lambda cwd: tmp_path)
    monkeypatch.setattr(check, "run", run)

    def oversleep(_):
        clock[0] += 601

    samples = iter([.76, 8, .76])
    rc = check.run_locked(["fake-only"], lock_path=tmp_path / "lock", record=False,
                          memory_threshold_gb=4, memory_reader=lambda: next(samples),
                          now=lambda: clock[0], sleep=oversleep)
    run.assert_not_called()
    assert rc != 0 and "refused" in capsys.readouterr().err


@pytest.mark.parametrize("record", [False, True])
@pytest.mark.parametrize("final", [.76, None, False, "8", float("nan"), float("inf"),
                                   OSError("private reader details")])
def test_last_read_under_lock_can_stop_a_baseline_or_rerun(tmp_path, monkeypatch, capsys, record, final):
    lock, run = Mock(), Mock(return_value=0)
    state = []
    monkeypatch.setattr(check, "repo_root", lambda cwd: tmp_path)
    monkeypatch.setattr(check, "run", run)

    def acquire(*args, **kwargs):
        state.append("locked")
        return lock

    monkeypatch.setattr(check, "acquire_heavy_lock", acquire)
    values = iter([.5, 6, final])

    def read():
        assert state[0] == "locked" and not lock.release.called
        state.append("read")
        value = next(values)
        if isinstance(value, Exception):
            raise value
        return value

    rc = check.run_locked(["fake-only"], record=record, memory_reader=read, memory_threshold_gb=4,
                          now=lambda: state.count("wait") * 15, sleep=lambda seconds: state.append("wait"))
    assert state == ["locked", "read", "wait", "read", "read"]
    run.assert_not_called()
    lock.release.assert_called_once_with()
    assert rc != 0
    err = capsys.readouterr().err
    assert "refused" in err and "private" not in err and "starting" not in err


@pytest.mark.parametrize("target,free,allowed", [
    (0, 1_288_490_188 / 2**30, False), (0, 1_288_490_189 / 2**30, True),
    (0, 2.0, True), (4, 3.9, False), (4, 4.0, True),
])
def test_hard_floor_and_stricter_target_at_launch(tmp_path, monkeypatch, capsys, target, free, allowed):
    monkeypatch.setattr(check, "repo_root", lambda cwd: tmp_path)
    execute = Mock(return_value=(0, []))
    monkeypatch.setattr(check, "_execute", execute)
    monkeypatch.setattr(check.shutil, "which", lambda name: name)
    readings = iter([8, free, free])
    lock = tmp_path / "lock"
    rc = check.run_locked(["fake-only"], lock_path=lock, record=False, memory_threshold_gb=target,
                          memory_reader=lambda: next(readings))
    assert execute.call_count == int(allowed)
    assert (rc == 0) is allowed
    assert check.lock_holder(lock) is None
    err = capsys.readouterr().err
    assert "GiB" in err and ("admitted" if allowed else "refused") in err


def test_heavy_rechecks_after_resolving_the_executable(tmp_path, monkeypatch, capsys):
    free = [8.0]
    lock = tmp_path / "lock"
    monkeypatch.setattr(check, "repo_root", lambda cwd: tmp_path)
    monkeypatch.setattr(check, "heavy_lock_path", lambda: lock)
    monkeypatch.setattr(check.usage, "free_memory_gb", lambda: free[0])
    execute = Mock(return_value=(0, []))
    monkeypatch.setattr(check, "_execute", execute)

    def lookup(name):
        assert check.lock_holder(lock) is not None
        free[0] = .76
        return name

    monkeypatch.setattr(check.shutil, "which", lookup)
    rc = check.heavy_main(["--", "fake-only"])
    execute.assert_not_called()
    assert rc != 0 and check.lock_holder(lock) is None
    err = capsys.readouterr().err
    assert "refused" in err and "0.76" in err and "admitted" not in err


def test_recorded_run_rechecks_after_building_tree_and_leaves_prior_receipt(tmp_path, monkeypatch):
    monkeypatch.setattr(check, "repo_root", lambda cwd: tmp_path)
    monkeypatch.setattr(check, "_git", lambda *a: "fake-commit")
    monkeypatch.setattr(check, "commit_tree", lambda *a: "fake-tree")
    monkeypatch.setattr(check, "worktree_status", lambda root: "changed")
    monkeypatch.setattr(check.shutil, "which", lambda name: name)
    free = [8.0]
    execute = Mock(return_value=(0, []))
    monkeypatch.setattr(check, "_execute", execute)
    command = ["fake-only"]
    lock = tmp_path / "heavy.lock"

    def launch(after_snapshot):
        free[0] = 8.0

        def snapshot(root):
            free[0] = after_snapshot
            return "dirty-tree"

        monkeypatch.setattr(check, "working_tree", snapshot)
        return check.run_locked(command, cwd=tmp_path, lock_path=lock, memory_reader=lambda: free[0],
                                memory_threshold_gb=4)

    assert launch(5.5) == 0
    path, = receipts(tmp_path)
    baseline = path.read_bytes()
    assert launch(.76) != 0
    assert launch(None) != 0
    execute.assert_called_once()
    assert path.read_bytes() == baseline
    assert json.loads(baseline)["free_memory_gib"] == 5.5
    assert json.loads(baseline)["memory_disposition"] == "admitted"
    assert check.lock_holder(lock) is None


def test_the_memory_wait_prints_why_and_starts_when_memory_recovers(capsys):
    readings = iter([1.0, 1.0, 5.0])
    clock = [0.0]

    def sleep(seconds):
        clock[0] += seconds

    assert check.wait_for_memory(
        threshold_gb=4.0, timeout=600, poll=15,
        reader=lambda: next(readings), now=lambda: clock[0], sleep=sleep) is True
    err = capsys.readouterr().err
    assert "below the 4.0 GiB" in err
    assert "5.0 GiB" in err and "starting" not in err


def test_the_memory_wait_times_out_after_ten_minutes_and_says_so(capsys):
    clock = [0.0]

    def sleep(seconds):
        clock[0] += seconds

    assert check.wait_for_memory(
        threshold_gb=4.0, timeout=600, poll=15, reader=lambda: 1.0,
        now=lambda: clock[0], sleep=sleep) is False
    err = capsys.readouterr().err
    assert "timed out" in err and "refused" not in err


def test_status_prints_free_or_the_live_holder(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(check.usage, "free_memory_gb", lambda: 8.0)
    lock = tmp_path / "heavy.lock"
    assert check.status(lock) == 0
    assert "free" in capsys.readouterr().out

    held = check.acquire_heavy_lock(lock, command=["npm", "run", "check"], repo=tmp_path)
    try:
        assert check.status(lock) != 0
        out = capsys.readouterr().out
        assert "npm run check" in out
        assert str(os.getpid()) in out
    finally:
        held.release()


def test_cli_status_reports_free_when_no_check_is_running(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(check.usage, "free_memory_gb", lambda: 8.0)
    monkeypatch.setattr(check, "heavy_lock_path", lambda: tmp_path / "heavy.lock")
    assert check.main(["--status"]) == 0
    assert "free" in capsys.readouterr().out


def test_run_locked_releases_the_lock_and_keeps_the_receipt(tmp_path, repo):
    root = repo(tmp_path)
    lock = tmp_path / "heavy.lock"
    command = [sys.executable, "-c", "print('locked receipt')"]
    assert check.run_locked(command, cwd=root, lock_path=lock,
                            memory_reader=lambda: 8.0) == 0
    assert check.lock_holder(lock) is None
    data = json.loads(receipts(root)[0].read_text(encoding="utf-8"))
    assert data["exit_code"] == 0
    assert "locked receipt" in data["output_tail"]


def test_run_locked_releases_the_lock_when_the_command_fails(tmp_path, repo):
    root = repo(tmp_path)
    lock = tmp_path / "heavy.lock"
    assert check.run_locked([sys.executable, "-c", "import sys; sys.exit(4)"],
                            cwd=root, lock_path=lock,
                            memory_reader=lambda: 8.0) == 4
    assert check.lock_holder(lock) is None


def test_heavy_lock_path_honours_the_override(tmp_path, monkeypatch):
    target = tmp_path / "heavy.lock"
    monkeypatch.setenv("HX_HEAVY_LOCK_PATH", str(target))
    assert check.heavy_lock_path() == target


def test_run_locked_records_wait_fields(tmp_path, repo):
    root = repo(tmp_path)
    lock = tmp_path / "heavy.lock"
    clock = [0.0]
    readings = iter([1.0, 1.0, 8.0, 7.0, 6.0])

    def sleep(seconds):
        clock[0] += seconds

    command = [sys.executable, "-c", "print('waits')"]
    assert check.run_locked(
        command, cwd=root, lock_path=lock, memory_threshold_gb=4.0,
        memory_reader=lambda: next(readings), now=lambda: clock[0],
        sleep=sleep) == 0

    data = json.loads(check.receipt_path(root, head(root), command).read_text(encoding="utf-8"))
    assert data["lock_wait_s"] == 0.0
    assert data["memory_wait_s"] == 30.0
    assert data["memory_wait_timed_out"] is False
    assert data["free_memory_gib"] == 6.0
    assert data["memory_disposition"] == "admitted"


def test_run_locked_refuses_a_memory_timeout_without_creating_a_receipt(tmp_path, repo, capsys):
    root = repo(tmp_path)
    lock = tmp_path / "heavy.lock"
    clock = [0.0]

    def sleep(seconds):
        clock[0] += seconds

    command = [sys.executable, "-c", "print('timeout')"]
    assert check.run_locked(
        command, cwd=root, lock_path=lock, memory_threshold_gb=4.0,
        memory_reader=lambda: 1.0, now=lambda: clock[0], sleep=sleep) != 0

    assert "refused" in capsys.readouterr().err
    assert clock[0] == 600
    assert receipts(root) == []
    assert check.lock_holder(lock) is None


def test_heavy_runs_without_a_receipt_and_passes_the_exit_code(tmp_path, repo, monkeypatch):
    root = repo(tmp_path)
    monkeypatch.chdir(root)
    monkeypatch.setattr(check, "heavy_lock_path", lambda: tmp_path / "heavy.lock")
    monkeypatch.setattr(check.usage, "free_memory_gb", lambda: 8.0)

    assert check.heavy_main(
        ["--", sys.executable, "-c", "import sys; sys.exit(5)"]) == 5
    assert receipts(root) == []


def test_heavy_status_matches_check_status(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(check.usage, "free_memory_gb", lambda: 8.0)
    monkeypatch.setattr(check, "heavy_lock_path", lambda: tmp_path / "heavy.lock")
    capsys.readouterr()

    assert check.main(["--status"]) == 0
    check_out = capsys.readouterr().out
    assert check.heavy_main(["--status"]) == 0
    heavy_out = capsys.readouterr().out

    assert check_out == heavy_out
    assert "free" in check_out


def _wait_for_marker(*paths):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        for path in paths:
            if path.exists():
                return path
        time.sleep(0.01)
    raise AssertionError(f"No marker from: {paths}")


def test_stale_lock_waiters_never_both_enter(tmp_path):
    lock = tmp_path / "heavy.lock"
    lock.write_text(json.dumps({"pid": 2147483647}), encoding="utf-8")
    script = """
import sys, time
from pathlib import Path
from hx import check

root, name = Path(sys.argv[1]), sys.argv[2]
unlink = Path.unlink
if name == 'b':
    def pause_stale_delete(path, *args, **kwargs):
        if path == root / 'heavy.lock':
            (root / 'b-before-delete').touch()
            for _ in range(500):
                if (root / 'a-owned').exists():
                    break
                time.sleep(.01)
        return unlink(path, *args, **kwargs)
    Path.unlink = pause_stale_delete

held = check.acquire_heavy_lock(root / 'heavy.lock', poll=.01,
    on_wait=lambda _: (root / (name + '-waiting')).touch())
try:
    (root / (name + '-owned')).touch()
    for _ in range(1000):
        if (root / 'release').exists():
            break
        time.sleep(.01)
finally:
    held.release()
"""
    workers = []
    try:
        workers.append(subprocess.Popen([sys.executable, "-c", script, str(tmp_path), "b"],
                                        creationflags=_NO_WINDOW))
        b_state = _wait_for_marker(tmp_path / "b-before-delete", tmp_path / "b-owned")
        workers.append(subprocess.Popen([sys.executable, "-c", script, str(tmp_path), "a"],
                                        creationflags=_NO_WINDOW))
        a_state = _wait_for_marker(tmp_path / "a-waiting", tmp_path / "a-owned")
        if b_state.name == "b-before-delete":
            b_state = _wait_for_marker(tmp_path / "b-waiting", tmp_path / "b-owned")
        assert (a_state.name, b_state.name) == ("a-waiting", "b-owned")
    finally:
        (tmp_path / "release").touch()
        for worker in workers:
            assert worker.wait(timeout=12) == 0
    assert (tmp_path / "a-owned").exists()


def test_output_failure_keeps_other_process_out_until_child_exits(tmp_path, repo):
    root = repo(tmp_path)
    workload = """
from pathlib import Path
import sys, time
root = Path(sys.argv[1])
print('started', flush=True)
for _ in range(1000):
    if (root / 'release').exists():
        break
    time.sleep(.01)
(root / 'child-exited').touch()
"""
    first_script = """
from pathlib import Path
import sys
from hx import check
root = Path(sys.argv[1])
class BrokenOutput:
    def write(self, text):
        (root / 'broken-output').touch()
        raise BrokenPipeError('closed output consumer')
try:
    check.run_locked([sys.executable, '-c', sys.argv[2], str(root)], cwd=root,
        stream=BrokenOutput(), lock_path=root / 'heavy.lock', memory_reader=lambda: 8)
except BrokenPipeError:
    (root / 'error-propagated').touch()
"""
    second_script = """
from pathlib import Path
import sys
from hx import check
root = Path(sys.argv[1])
held = check.acquire_heavy_lock(root / 'heavy.lock', poll=.01,
    on_wait=lambda _: (root / 'second-waiting').touch())
try:
    (root / ('second-after' if (root / 'child-exited').exists() else 'second-overlap')).touch()
finally:
    held.release()
"""
    workers = [subprocess.Popen([sys.executable, "-c", first_script, str(root), workload],
                                creationflags=_NO_WINDOW)]
    try:
        _wait_for_marker(root / "broken-output")
        workers.append(subprocess.Popen([sys.executable, "-c", second_script, str(root)],
                                        creationflags=_NO_WINDOW))
        state = _wait_for_marker(root / "second-waiting", root / "second-overlap")
        assert state.name == "second-waiting"
        assert not (root / "error-propagated").exists()
    finally:
        (root / "release").touch()
        for worker in workers:
            assert worker.wait(timeout=12) == 0
    assert (root / "second-after").exists()
    assert (root / "error-propagated").exists()


def test_lock_path_is_shared_with_different_shell_temp_directories(tmp_path, monkeypatch):
    monkeypatch.delenv("HX_HEAVY_LOCK_PATH", raising=False)
    script = "from hx.check import heavy_lock_path; print(heavy_lock_path())"
    paths = []
    for name in ("shell-a", "shell-b"):
        temp = tmp_path / name
        temp.mkdir()
        env = {**os.environ, "TMPDIR": str(temp), "TMP": str(temp), "TEMP": str(temp)}
        paths.append(subprocess.check_output([sys.executable, "-c", script],
                                             env=env, text=True,
                                             creationflags=_NO_WINDOW).strip())
    assert paths[0] == paths[1]


@pytest.mark.skipif(os.name != "nt", reason="Windows process creation time")
def test_status_rejects_holder_metadata_with_reused_pid(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(check.usage, "free_memory_gb", lambda: 8.0)
    lock = tmp_path / "heavy.lock"
    held = check.acquire_heavy_lock(lock, command=["current process"])
    try:
        assert check.lock_holder(lock)["command"] == "current process"
        payload = json.loads(lock.read_text(encoding="utf-8"))
        payload.update(started_at="2000-01-01T00:00:00+00:00", process_started=1)
        lock.write_text(json.dumps(payload), encoding="utf-8")
        assert check.lock_holder(lock) == {}
        assert check.status(lock) != 0
        assert "current process" not in capsys.readouterr().out
    finally:
        held.release()


def test_publish_failure_releases_lock_with_current_pid(tmp_path, monkeypatch):
    lock = tmp_path / "heavy.lock"
    for error in (KeyboardInterrupt, OSError):
        def fail(_fd):
            raise error("publication interrupted")

        with monkeypatch.context() as patch:
            patch.setattr(check.os, "fsync", fail)
            with pytest.raises(error, match="publication interrupted"):
                check.acquire_heavy_lock(lock)

        assert check.lock_holder(lock) is None
        new = check.acquire_heavy_lock(lock, poll=.01)
        new.release()


@pytest.mark.skipif(os.name != "nt", reason="Windows reader denies file deletion")
def test_open_reader_does_not_mask_child_exit_or_prevent_next_holder(tmp_path, repo, monkeypatch):
    lock = tmp_path / "heavy.lock"
    original_acquire = check.acquire_heavy_lock

    with contextlib.ExitStack() as readers:
        def acquire_with_reader(*args, **kwargs):
            held = original_acquire(*args, **kwargs)
            readers.enter_context(lock.open("rb"))
            return held

        with monkeypatch.context() as patch:
            patch.setattr(check, "acquire_heavy_lock", acquire_with_reader)
            assert check.run_locked(
                [sys.executable, "-c", "import sys; sys.exit(7)"],
                cwd=repo(tmp_path), lock_path=lock, memory_reader=lambda: 8,
            ) == 7
        assert check.lock_holder(lock) is None
        held = original_acquire(lock, poll=.01)
        held.release()


def test_unknown_memory_samples_wait_for_recovery_or_deadline():
    for readings, expected_wait, expected_success in (
        ([None, 8], 15, True),
        ([1, None, 8], 30, True),
        ([None] * 41, 600, False),
    ):
        samples = iter(readings)
        clock = [0.0]

        def sleep(seconds):
            clock[0] += seconds

        assert check.wait_for_memory(
            threshold_gb=4, reader=lambda: next(samples), now=lambda: clock[0],
            sleep=sleep, stream=io.StringIO(),
        ) is expected_success
        assert clock[0] == expected_wait
