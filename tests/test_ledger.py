
from __future__ import annotations

import json

import os
import subprocess
import sys
from pathlib import Path

import pytest

from hx import ledger as ledger_mod


_PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _owned_paths(leases: dict, ledger: ledger_mod.Ledger) -> list[str]:
    partition = leases["files"].get(ledger._project_partition_key(), {})
    return list(partition)


@pytest.fixture
def ledger(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ledger_mod.Ledger:
    ledger_path = tmp_path / ".hx" / "ledger.json"
    leases_path = tmp_path / ".herdr-team" / "state" / "leases.json"
    lock_path = tmp_path / ".hx" / "ledger.lock"
    monkeypatch.setenv("HX_LEDGER_PATH", str(ledger_path))
    monkeypatch.setenv("HX_LEASES_PATH", str(leases_path))
    monkeypatch.setenv("HX_LOCK_PATH", str(lock_path))
    return ledger_mod.Ledger(
        ledger_path=ledger_path,
        leases_path=leases_path,
        lock_path=lock_path,
        repo_root=tmp_path,
    )


def test_add_and_get(ledger: ledger_mod.Ledger) -> None:
    task = ledger.add_task(
        "t1",
        title="First task",
        owner="hx-opencode",
        files=["src/foo.py", "src/bar.py"],
    )
    assert task["status"] == "open"
    assert task["rev"] == 1
    assert len(task["files"]) == 2

    loaded = ledger.get_task("t1")
    assert loaded["title"] == "First task"


def test_r1_persistent_devin_reserves_session(ledger):
    for task_id in ("r1-a", "r1-b"):
        ledger.add_task(task_id, task_id, "dev-devin", [], base_commit="base")
    ledger.assign_task("r1-a", "dev-devin", method="persistent-devin", agent="dev-devin")
    with pytest.raises(ledger_mod.SessionLeaseConflict):
        ledger.assign_task("r1-b", "dev-devin", method="persistent-devin", agent="dev-devin")


@pytest.mark.parametrize("state", ["compacting", "compact-unknown"])
def test_persistent_devin_refuses_compaction_lease(ledger, state):
    ledger.add_task("r1", "r1", "dev-devin", [], base_commit="base")
    ledger.mutate_leases(lambda leases: leases["sessions"].update({
        "sid": {"agent": "dev-devin", "task_id": "r1", "token": "token", "state": state}
    }))
    with pytest.raises(ledger_mod.SessionLeaseConflict):
        ledger.assign_task("r1", "dev-devin", method="persistent-devin", agent="dev-devin")


def test_persistent_devin_requires_agent_in_ledger_and_cli(ledger, monkeypatch):
    import argparse
    from hx import __main__ as cli

    ledger.add_task("r1", "r1", "dev-devin", [], base_commit="base")
    with pytest.raises(ValueError, match="requires --agent"):
        ledger.assign_task("r1", "dev-devin", method="persistent-devin")
    monkeypatch.setattr(ledger_mod, "default_ledger", lambda: ledger)
    with pytest.raises(ValueError, match="requires --agent"):
        cli._task_assign(argparse.Namespace(method="persistent-devin", agent=None))


def test_conflict(ledger: ledger_mod.Ledger) -> None:
    ledger.add_task(
        "t1",
        title="First",
        owner="hx-opencode",
        files=["src/foo.py"],
    )
    with pytest.raises(ledger_mod.OwnershipConflict):
        ledger.add_task(
            "t2",
            title="Second",
            owner="hx-codex",
            files=["src/foo.py"],
        )


def test_worktree_bypasses_conflict(ledger: ledger_mod.Ledger) -> None:
    ledger.add_task(
        "t1",
        title="First",
        owner="hx-opencode",
        files=["src/foo.py"],
    )
    task = ledger.add_task(
        "t2",
        title="Second",
        owner="hx-codex",
        files=["src/foo.py"],
        worktree="C:/wt2",
    )
    assert task["worktree"] == "C:/wt2"


def test_assign_with_worktree(ledger: ledger_mod.Ledger) -> None:
    ledger.add_task(
        "t1",
        title="First",
        owner="hx-opencode",
        files=["src/foo.py"],
    )
    task = ledger.assign_task("t1", owner="hx-codex", worktree="C:/wt1")
    assert task["owner"] == "hx-codex"
    assert task["worktree"] == "C:/wt1"


def test_status_done_removes_lease(ledger: ledger_mod.Ledger) -> None:
    ledger.add_task(
        "t1",
        title="First",
        owner="hx-opencode",
        files=["src/foo.py"],
    )
    leases = ledger_mod._load_json(ledger.leases_path)
    assert _owned_paths(leases, ledger)


    ledger.set_status("t1", "done")
    leases = ledger_mod._load_json(ledger.leases_path)
    assert not _owned_paths(leases, ledger)


def test_list_and_status(ledger: ledger_mod.Ledger) -> None:
    ledger.add_task("t1", title="A", owner="hx-opencode", files=["a.py"])
    ledger.add_task("t2", title="B", owner="hx-codex", files=["b.py"])
    ledger.set_status("t1", "in_progress")

    all_tasks = ledger.list_tasks()
    assert len(all_tasks) == 2

    open_tasks = ledger.list_tasks(status="open")
    assert len(open_tasks) == 1
    assert open_tasks[0]["id"] == "t2"


def test_concurrent_adds(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ledger_path = tmp_path / ".hx" / "ledger.json"
    leases_path = tmp_path / ".herdr-team" / "state" / "leases.json"
    lock_path = tmp_path / ".hx" / "ledger.lock"

    script = tmp_path / "worker.py"
    script.write_text(
        """
import sys
import os
sys.path.insert(0, os.path.abspath(os.path.dirname(__file__)))
from hx import ledger as ledger_mod

led = ledger_mod.Ledger(
    ledger_path=os.environ['HX_LEDGER_PATH'],
    leases_path=os.environ['HX_LEASES_PATH'],
    lock_path=os.environ['HX_LOCK_PATH'],
    repo_root=os.environ['HX_REPO_ROOT'],
)
led.add_task(sys.argv[1], title=sys.argv[1], owner='hx-opencode', files=[sys.argv[2]])
""",
        encoding="utf-8",
    )

    env = os.environ.copy()
    env["HX_LEDGER_PATH"] = str(ledger_path)
    env["HX_LEASES_PATH"] = str(leases_path)
    env["HX_LOCK_PATH"] = str(lock_path)
    env["HX_REPO_ROOT"] = str(tmp_path)
    env["PYTHONPATH"] = str(_PROJECT_ROOT)

    python = sys.executable
    procs = [
        subprocess.Popen(
            [python, str(script), "p1", "src/a.py"],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        ),
        subprocess.Popen(
            [python, str(script), "p2", "src/b.py"],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        ),
    ]
    for p in procs:
        out, err = p.communicate(timeout=30)
        assert p.returncode == 0, f"stdout={out}\nstderr={err}"

    led = ledger_mod.Ledger(
        ledger_path=ledger_path,
        leases_path=leases_path,
        lock_path=lock_path,
        repo_root=tmp_path,
    )
    tasks = led.list_tasks()
    assert {t["id"] for t in tasks} == {"p1", "p2"}


def test_case_folded_paths(ledger: ledger_mod.Ledger, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ledger_mod.os.path, "normcase", lambda value: value.lower())
    ledger.add_task("t1", title="First", owner="hx-opencode", files=["src/Foo.py"])
    with pytest.raises(ledger_mod.OwnershipConflict):
        ledger.add_task("t2", title="Second", owner="hx-codex", files=["src/foo.py"])


def test_sessions_preserved_across_task_mutation(ledger: ledger_mod.Ledger) -> None:
    assert ledger.acquire_session(
        "hx-opencode", "ses_1", holder="hx-claude", task_id=None
    ) is True
    assert ledger.get_session("hx-opencode")["session_id"] == "ses_1"

    ledger.add_task("t1", title="First", owner="hx-opencode", files=["src/foo.py"])
    ledger.set_status("t1", "in_progress")
    ledger.update_task("t1", title="Renamed")

    leases = ledger_mod._load_json(ledger.leases_path)
    assert leases["sessions"]["hx-opencode"] == {
        "agent": "hx-opencode",
        "session_id": "ses_1",
        "holder": "hx-claude",
        "state": "held",
        "acquired": leases["sessions"]["hx-opencode"]["acquired"],
        "task_id": None,
    }
    assert any("foo.py" in key for key in _owned_paths(leases, ledger))
    assert ledger.get_session("hx-codex") is None


def test_session_acquire_conflict(ledger: ledger_mod.Ledger) -> None:
    assert ledger.acquire_session("hx-opencode", "ses_1", holder="hx-claude") is True
    assert ledger.acquire_session("hx-opencode", "ses_9", holder="hx-codex") is False
    assert ledger.get_session("hx-opencode")["session_id"] == "ses_1"

    assert (
        ledger.acquire_session("hx-opencode", "ses_2", holder="hx-claude") is True
    )
    assert ledger.get_session("hx-opencode")["session_id"] == "ses_2"

    assert ledger.release_session("hx-opencode", holder="hx-codex") is False
    assert ledger.release_session("hx-opencode", holder="hx-claude") is True
    assert ledger.get_session("hx-opencode") is None
    assert (
        ledger.acquire_session("hx-opencode", "ses_3", holder="hx-codex") is True
    )


def test_session_state_validation(ledger: ledger_mod.Ledger) -> None:
    assert ledger.acquire_session("hx-opencode", "ses_1", holder="hx-opencode") is True
    assert ledger.set_session_state("hx-opencode", "compact-unknown") is True
    assert ledger.get_session("hx-opencode")["state"] == "compact-unknown"
    assert ledger.set_session_state("hx-opencode", "held") is True
    assert ledger.get_session("hx-opencode")["state"] == "held"
    with pytest.raises(ValueError):
        ledger.set_session_state("hx-opencode", "rebooted")
    assert ledger.set_session_state("hx-codex", "held") is False


def test_compact_unknown_blocks_persistent_assign(ledger: ledger_mod.Ledger) -> None:
    ledger.add_task("t1", title="Task 1", owner="hx-opencode", files=["src/a.py"])

    task = ledger.assign_task(
        "t1", owner="hx-opencode", method="persistent", agent="hx-opencode"
    )
    assert task["status"] == "assigned"

    assert ledger.acquire_session("hx-opencode", "ses_1", holder="hx-opencode") is True
    ledger.set_session_state("hx-opencode", "compact-unknown")
    with pytest.raises(ledger_mod.SessionLeaseConflict):
        ledger.assign_task(
            "t1", owner="hx-opencode", method="persistent", agent="hx-opencode"
        )

    ledger.set_session_state("hx-opencode", "held")
    task = ledger.assign_task(
        "t1", owner="hx-opencode", method="persistent", agent="hx-opencode"
    )
    assert task["status"] == "assigned"


def test_persistent_assign_refuses_lease_held_by_other(
    ledger: ledger_mod.Ledger,
) -> None:
    ledger.add_task("t1", title="Task 1", owner="hx-opencode", files=["src/a.py"])
    assert ledger.acquire_session("hx-opencode", "ses_1", holder="hx-claude") is True
    with pytest.raises(ledger_mod.SessionLeaseConflict):
        ledger.assign_task(
            "t1", owner="hx-opencode", method="persistent", agent="hx-opencode"
        )
    ledger.release_session("hx-opencode", holder="hx-claude")
    task = ledger.assign_task(
        "t1", owner="hx-opencode", method="persistent", agent="hx-opencode"
    )
    assert task["status"] == "assigned"


def test_cli_task_add_conflict(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from hx import __main__ as cli

    monkeypatch.setenv("HX_LEDGER_PATH", str(tmp_path / ".hx" / "ledger.json"))
    monkeypatch.setenv("HX_LEASES_PATH", str(tmp_path / ".herdr-team" / "state" / "leases.json"))
    monkeypatch.setenv("HX_LOCK_PATH", str(tmp_path / ".hx" / "ledger.lock"))

    code = cli.main(["task", "add", "t1", "--title", "First", "--owner", "hx-opencode", "--files", "src/foo.py"])
    assert code == 0

    code = cli.main(["task", "add", "t2", "--title", "Second", "--owner", "hx-codex", "--files", "src/foo.py"])
    assert code == 1



def test_context_lease_keyed_by_session_blocks_persistent_assign(ledger: ledger_mod.Ledger) -> None:
    ledger.add_task("t1", title="Task 1", owner="hx-opencode", files=["src/a.py"])
    leases = json.loads(ledger.leases_path.read_text())
    leases["sessions"]["ses_9"] = {"agent": "hx-opencode", "task_id": "t1", "token": "k", "state": "compacting"}
    ledger.leases_path.write_text(json.dumps(leases))
    with pytest.raises(ledger_mod.SessionLeaseConflict):
        ledger.assign_task("t1", owner="hx-opencode", method="persistent", agent="hx-opencode")




def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=str(cwd), check=True, capture_output=True)


def test_persistent_assign_requires_agent(ledger: ledger_mod.Ledger) -> None:
    ledger.add_task("t1", title="T", owner="hx-opencode", files=["src/a.py"])
    with pytest.raises(ValueError):
        ledger.assign_task("t1", owner="hx-opencode", method="persistent")


def test_persistent_assign_atomically_reserves_session(ledger: ledger_mod.Ledger) -> None:
    ledger.add_task("t1", title="T", owner="hx-opencode", files=["src/a.py"])
    task = ledger.assign_task("t1", owner="w", method="persistent", agent="hx-opencode")
    assert task["status"] == "assigned"
    lease = ledger.get_session("hx-opencode")
    assert lease is not None
    assert lease["holder"] == "w"
    assert lease["state"] == "held"
    assert lease["task_id"] == "t1"


def test_assign_persists_method(ledger: ledger_mod.Ledger) -> None:
    ledger.add_task("t1", title="T", owner="hx-opencode", files=["src/a.py"])
    task = ledger.assign_task("t1", owner="w", method="persistent", agent="hx-opencode")
    assert task["method"] == "persistent"
    assert ledger.get_task("t1")["method"] == "persistent"


def test_assign_without_method_keeps_stored_method(ledger: ledger_mod.Ledger) -> None:
    ledger.add_task("t1", title="T", owner="hx-opencode", files=["src/a.py"], method="ocrun")
    ledger.assign_task("t1", owner="w")
    assert ledger.get_task("t1")["method"] == "ocrun"


def test_lock_files_record_pid_and_are_stolen_when_dead(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    leases_lock = tmp_path / "leases.lock"
    monkeypatch.setenv("HX_LEDGER_PATH", str(tmp_path / "ledger.json"))
    monkeypatch.setenv("HX_LEASES_PATH", str(tmp_path / "leases.json"))
    monkeypatch.setenv("HX_LOCK_PATH", str(tmp_path / "l.lock"))
    led = ledger_mod.Ledger(repo_root=tmp_path)
    assert led.leases_lock_path == leases_lock

    with led._leases_lock():
        info = json.loads(leases_lock.read_text(encoding="utf-8"))
        assert info["pid"] == os.getpid()

    leases_lock.write_text(json.dumps({"pid": 99999999, "ts": "2026-01-01"}), encoding="utf-8")
    with led._leases_lock():
        assert json.loads(leases_lock.read_text(encoding="utf-8"))["pid"] == os.getpid()


def test_lock_is_not_stolen_while_pid_alive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lock_path = tmp_path / "l.lock"
    lock_path.write_text(
        json.dumps({"pid": os.getpid(), "ts": ledger_mod._utcnow().isoformat()}),
        encoding="utf-8",
    )
    with pytest.raises(ledger_mod.LockTimeout):
        ledger_mod._acquire_lock(lock_path, stale_seconds=1.0, retries=2, delay=0.05)


def test_mutations_take_shared_leases_lock_next_to_leases_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    leases_path = tmp_path / "leases.json"
    monkeypatch.setenv("HX_LEDGER_PATH", str(tmp_path / "ledger.json"))
    monkeypatch.setenv("HX_LEASES_PATH", str(leases_path))
    monkeypatch.setenv("HX_LOCK_PATH", str(tmp_path / "l.lock"))
    led = ledger_mod.Ledger(repo_root=tmp_path)

    observed: list[Path] = []
    original_acquire = ledger_mod._acquire_lock

    def recording_acquire(path: Path, stale_seconds: float = 60.0, retries: int = 100, delay: float = 0.05) -> None:
        observed.append(path)
        original_acquire(path, stale_seconds=stale_seconds, retries=retries, delay=delay)

    monkeypatch.setattr(ledger_mod, "_acquire_lock", recording_acquire)
    led.add_task("t1", title="T", owner="o", files=["a.py"])

    assert ledger_mod.Path(tmp_path / "l.lock") in observed
    assert ledger_mod.Path(tmp_path / "leases.lock") in observed
    assert observed.index(tmp_path / "l.lock") < observed.index(tmp_path / "leases.lock")


def test_file_leases_partitioned_per_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    leases = tmp_path / "leases.json"
    monkeypatch.setenv("HX_LEASES_PATH", str(leases))

    led_a = ledger_mod.Ledger(
        ledger_path=tmp_path / "projA" / ".hx" / "ledger.json",
        leases_path=leases,
        lock_path=tmp_path / "projA" / ".hx" / "l.lock",
        repo_root=tmp_path / "projA",
    )
    led_b = ledger_mod.Ledger(
        ledger_path=tmp_path / "projB" / ".hx" / "ledger.json",
        leases_path=leases,
        lock_path=tmp_path / "projB" / ".hx" / "l.lock",
        repo_root=tmp_path / "projB",
    )

    led_a.add_task("tA", title="A", owner="o", files=["a.py"])
    led_b.add_task("tB", title="B", owner="o", files=["a.py"])

    raw = json.loads(leases.read_text(encoding="utf-8"))
    partition_a = raw["files"][led_a._project_partition_key()]
    partition_b = raw["files"][led_b._project_partition_key()]
    assert any(e["task_id"] == "tA" for e in partition_a.values())
    assert any(e["task_id"] == "tB" for e in partition_b.values())

    subsession = raw["sessions"].get("x")
    assert subsession is None

    led_a.add_task("tA2", title="A2", owner="o", files=["b.py"])
    raw = json.loads(leases.read_text(encoding="utf-8"))
    partition_b = raw["files"][led_b._project_partition_key()]
    assert any(e["task_id"] == "tB" for e in partition_b.values())


def test_worktree_claims_verified_against_git_worktree_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    leases = tmp_path / "leases.json"
    monkeypatch.setenv("HX_LEASES_PATH", str(leases))
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "t")
    (repo / "owned1.py").write_text("x\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "seed")
    wt = tmp_path / "wt"
    _git(repo, "worktree", "add", str(wt), "-b", "wtbranch")

    led = ledger_mod.Ledger(
        ledger_path=tmp_path / "repo" / ".hx" / "ledger.json",
        leases_path=leases,
        lock_path=tmp_path / "repo" / ".hx" / "l.lock",
        repo_root=repo,
    )

    task = led.add_task("t1", title="T", owner="o", files=["owned1.py"], worktree=str(wt))
    assert task["worktree"] == str(wt)

    with pytest.raises(ValueError):
        led.add_task("t2", title="T2", owner="o", files=["owned2.py"], worktree=str(tmp_path / "bogus"))

    with pytest.raises(ledger_mod.OwnershipConflict):
        led.add_task("t3", title="T3", owner="o", files=["owned1.py"], worktree=str(wt))

    task = led.add_task("t4", title="T4", owner="o", files=["owned1.py"])
    assert task["worktree"] is None




def test_dual_lock_releases_acquired_locks_when_a_later_acquire_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = tmp_path / "first.lock"
    second = tmp_path / "second.lock"
    original = ledger_mod._acquire_lock

    def failing_second(path: Path, stale_seconds: float = 60.0, retries: int = 100, delay: float = 0.05) -> None:
        if path == second:
            raise ledger_mod.LockTimeout(f"forced failure on {path}")
        original(path, stale_seconds=stale_seconds, retries=retries, delay=delay)

    monkeypatch.setattr(ledger_mod, "_acquire_lock", failing_second)
    with pytest.raises(ledger_mod.LockTimeout):
        with ledger_mod.DualLock([first, second]):
            pass
    assert not first.exists()
    assert not second.exists()


def test_persistent_reservation_refuses_same_owner_other_task(
    ledger: ledger_mod.Ledger,
) -> None:
    ledger.add_task("t1", title="T1", owner="w", files=["src/a.py"])
    ledger.add_task("t2", title="T2", owner="w", files=["src/b.py"])
    ledger.assign_task("t1", owner="w", method="persistent", agent="hx-opencode")
    with pytest.raises(ledger_mod.SessionLeaseConflict):
        ledger.assign_task("t2", owner="w", method="persistent", agent="hx-opencode")


def test_primary_root_and_none_worktree_are_the_same_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    leases = tmp_path / "leases.json"
    monkeypatch.setenv("HX_LEASES_PATH", str(leases))
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "t")
    (repo / "owned1.py").write_text("x\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "seed")
    wt = tmp_path / "wt"
    _git(repo, "worktree", "add", str(wt), "-b", "wtbranch")

    led = ledger_mod.Ledger(
        ledger_path=tmp_path / "repo" / ".hx" / "ledger.json",
        leases_path=leases,
        lock_path=tmp_path / "repo" / ".hx" / "l.lock",
        repo_root=repo,
    )

    led.add_task("t_none", title="T", owner="o", files=["owned1.py"])
    from hx.ledger import OwnershipConflict

    with pytest.raises(OwnershipConflict):
        led.add_task(
            "t_root", title="T", owner="o", files=["owned1.py"], worktree=str(repo)
        )

    # The primary root as worktree is a valid git worktree of the repo.
    task = led.add_task(
        "t_root_otherfile", title="T", owner="o", files=["owned2foo.py"], worktree=str(repo)
    )
    assert task["worktree"] is not None


def test_worktree_verification_fails_closed_on_git_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    leases = tmp_path / "leases.json"
    monkeypatch.setenv("HX_LEASES_PATH", str(leases))
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init")
    monkeypatch.setattr(
        ledger_mod,
        "_run_git",
        lambda args, cwd: (1, "", "git exploded"),
    )
    led = ledger_mod.Ledger(
        ledger_path=tmp_path / "repo" / ".hx" / "ledger.json",
        leases_path=leases,
        lock_path=tmp_path / "repo" / ".hx" / "l.lock",
        repo_root=repo,
    )
    with pytest.raises(ValueError):
        led.add_task("t1", title="T", owner="o", files=["a.py"], worktree=str(tmp_path / "wt"))


def test_reservation_released_on_close_and_status(
    ledger: ledger_mod.Ledger,
) -> None:
    ledger.add_task("t1", title="T1", owner="w", files=["src/a.py"])
    ledger.assign_task("t1", owner="w", method="persistent", agent="hx-opencode")
    assert ledger.get_session("hx-opencode") is not None

    ledger.set_status("t1", "done")
    assert ledger.get_session("hx-opencode") is None

    ledger.add_task("t2", title="T2", owner="w", files=["src/b.py"])
    ledger.assign_task("t2", owner="w", method="persistent", agent="hx-opencode")
    assert ledger.get_session("hx-opencode") is not None

    ledger.set_status("t2", "failed")
    assert ledger.get_session("hx-opencode") is None

    ledger.add_task("t3", title="T3", owner="w", files=["src/c.py"])
    ledger.assign_task("t3", owner="w", method="persistent", agent="hx-opencode")

    def writer(task, rev):
        return ledger.leases_path.parent / "unused.md"

    ledger.complete_task("t3", "blocked", writer)
    assert ledger.get_session("hx-opencode") is None


def test_reservation_released_on_close_via_checkpoint_writer(
    ledger: ledger_mod.Ledger,
) -> None:
    from hx import checkpoint as checkpoint_mod

    ledger.add_task("t1", title="T1", owner="w", files=["src/a.py"])
    ledger.assign_task("t1", owner="w", method="persistent", agent="hx-opencode")
    checkpoint_mod.write_completion_checkpoint(
        "t1",
        ledger=ledger,
        status="done",
        objective="o",
        decisions="d",
        errors="none",
        next_action="n",
    )
    assert ledger.get_session("hx-opencode") is None


def test_task_release_cli(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from hx import __main__ as cli

    monkeypatch.setenv("HX_LEDGER_PATH", str(tmp_path / ".hx" / "ledger.json"))
    monkeypatch.setenv("HX_LEASES_PATH", str(tmp_path / ".herdr-team" / "state" / "leases.json"))
    monkeypatch.setenv("HX_LOCK_PATH", str(tmp_path / ".hx" / "ledger.lock"))
    led = ledger_mod.Ledger(repo_root=tmp_path)
    led.add_task("t1", title="T", owner="w", files=["a.py"])
    led.assign_task("t1", owner="w", method="persistent", agent="hx-opencode")
    assert led.get_session("hx-opencode") is not None

    import io, contextlib

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = cli.main(["task", "release", "t1"])
    assert code == 0
    payload = json.loads(buf.getvalue())
    assert payload["released"] == 2
    assert led.get_session("hx-opencode") is None


def test_task_release_frees_file_reservations(ledger: ledger_mod.Ledger) -> None:
    """The live defect: release returned but the task still owned its files."""
    ledger.add_task("stuck", title="S", owner="dev-opencode", files=["hx/host.py"])
    ledger.assign_task("stuck", owner="dev-opencode")
    with pytest.raises(ledger_mod.OwnershipConflict):
        ledger.add_task("review", title="R", owner="dev-devin", files=["hx/host.py"])

    assert ledger.release_task_reservations("stuck") == 1
    freed = ledger.add_task("review", title="R", owner="dev-devin", files=["hx/host.py"])
    assert freed["files"]
    assert ledger.get_task("stuck")["files"]
    assert ledger.get_task("stuck")["released"]


def test_task_release_on_a_closed_task_frees_nothing(ledger: ledger_mod.Ledger) -> None:
    ledger.add_task("t1", title="T", owner="w", files=["a.py"])
    ledger.set_status("t1", "done")
    assert ledger.release_task_reservations("t1") == 0


def test_task_release_unknown_task_fails_loudly(ledger: ledger_mod.Ledger) -> None:
    with pytest.raises(ledger_mod.TaskNotFound):
        ledger.release_task_reservations("ghost")


def test_assign_after_release_reclaims_the_files(ledger: ledger_mod.Ledger) -> None:
    ledger.add_task("t1", title="T", owner="w", files=["a.py"])
    ledger.release_task_reservations("t1")
    ledger.assign_task("t1", owner="w")
    with pytest.raises(ledger_mod.OwnershipConflict):
        ledger.add_task("t2", title="U", owner="w", files=["a.py"])


def test_release_twice_is_not_double_counted(ledger: ledger_mod.Ledger) -> None:
    ledger.add_task("t1", title="T", owner="w", files=["a.py"])
    assert ledger.release_task_reservations("t1") == 1
    assert ledger.release_task_reservations("t1") == 0


def test_mutate_leases_runs_under_shared_lock_and_saves(
    ledger: ledger_mod.Ledger, monkeypatch: pytest.MonkeyPatch
) -> None:
    lock_seen: list[Path] = []
    original = ledger_mod._acquire_lock

    def spy(path: Path, stale_seconds: float = 60.0, retries: int = 100, delay: float = 0.05) -> None:
        lock_seen.append(path)
        original(path, stale_seconds=stale_seconds, retries=retries, delay=delay)

    monkeypatch.setattr(ledger_mod, "_acquire_lock", spy)

    def add_entry(data: dict) -> str:
        data["sessions"]["hx-codex"] = {"agent": "hx-codex", "session_id": "s1", "state": "held"}
        return "done"

    result = ledger.mutate_leases(add_entry)
    assert result == "done"
    assert lock_seen == [ledger_mod.Path(ledger.leases_lock_path)]
    assert ledger.get_session("hx-codex")["session_id"] == "s1"

    def round_trip(ledger_data: dict, data: dict) -> tuple[int, bool]:
        return ledger_data["rev"], "files" in data

    rev, has_files = ledger.mutate_leases_with_repo(round_trip)
    assert rev >= 0
    assert has_files is True
    assert ledger.get_session("hx-codex") is not None


def test_k1_dead_owner_lock_recovery_preserves_mutual_exclusion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading
    from concurrent.futures import ThreadPoolExecutor

    lock_path = tmp_path / ".hx" / "ledger.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path.write_text('{"pid": 2147483647}', encoding="utf-8")
    monkeypatch.setattr(ledger_mod, "_pid_alive", lambda pid: pid != 2147483647)

    inspected = threading.Event()
    first_inside = threading.Event()
    real_stealable = ledger_mod._stealable
    local = threading.local()

    def inspect(*args):
        stale = real_stealable(*args)
        if stale and getattr(local, "paused", False):
            inspected.set()
            assert first_inside.wait(5), "main thread never entered first critical section"
        return stale

    monkeypatch.setattr(ledger_mod, "_stealable", inspect)

    def contender() -> bool:
        local.paused = True
        try:
            ledger_mod._acquire_lock(lock_path, retries=3, delay=0.01)
        except ledger_mod.LockTimeout:
            return False
        return True

    with ThreadPoolExecutor(max_workers=1) as pool:
        second = pool.submit(contender)
        assert inspected.wait(5), "contender never inspected dead owner lock"
        with ledger_mod.LeaseLock(lock_path):
            first_inside.set()
            overlap = second.result(timeout=5)
    assert not overlap, "two waiters entered one critical section"


def test_t1_file_admission_uses_authoritative_ledger_after_interrupted_lease_publish(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class InterruptedPublish(BaseException):
        pass

    def make_ledger() -> ledger_mod.Ledger:
        return ledger_mod.Ledger(
            ledger_path=tmp_path / ".hx" / "ledger.json",
            leases_path=tmp_path / "machine" / "leases.json",
            lock_path=tmp_path / ".hx" / "ledger.lock",
            repo_root=tmp_path,
        )

    db = make_ledger()
    real_write = ledger_mod._atomic_write_json
    with monkeypatch.context() as patch:
        def stop_at_leases(path: Path, data):
            if path == db.leases_path:
                raise InterruptedPublish()
            return real_write(path, data)

        patch.setattr(ledger_mod, "_atomic_write_json", stop_at_leases)
        with pytest.raises(InterruptedPublish):
            db.add_task("first", title="First", owner="w1", files=["shared.py"], base_commit="synthetic")

    restarted = make_ledger()
    assert restarted.get_task("first")["status"] == "open"
    with pytest.raises(ledger_mod.OwnershipConflict):
        restarted.add_task("second", title="Second", owner="w2", files=["shared.py"], base_commit="synthetic")

    owners = [
        t["id"]
        for t in restarted.list_tasks()
        if t["status"] in restarted.OPEN_STATUSES and not t.get("released") and t["files"]
    ]
    assert owners == ["first"]

    with monkeypatch.context() as patch:
        patch.setattr(ledger_mod, "_atomic_write_json", stop_at_leases)
        with pytest.raises(InterruptedPublish):
            restarted.set_status("first", "failed")

    restarted = make_ledger()
    assert restarted.get_task("first")["status"] == "failed"
    filename = "SHARED.py" if os.name == "nt" else "shared.py"
    restarted.add_task("second", title="Second", owner="w2", files=[filename], base_commit="synthetic")
    with pytest.raises(ledger_mod.OwnershipConflict):
        restarted.set_status("first", "open")

    assert {task["id"]: task["status"] for task in restarted.list_tasks()} == {
        "first": "failed", "second": "open",
    }
    partition = ledger_mod._load_json(restarted.leases_path)["files"][restarted._project_partition_key()]
    assert [claim["task_id"] for claim in partition.values()] == ["second"]


def test_s1_foreign_project_close_preserves_reserved_seat(tmp_path: Path) -> None:
    leases = tmp_path / "machine" / "leases.json"
    proj_a = ledger_mod.Ledger(
        ledger_path=tmp_path / "a" / ".hx" / "ledger.json",
        leases_path=leases,
        lock_path=tmp_path / "a" / ".hx" / "ledger.lock",
        repo_root=tmp_path / "a",
    )
    proj_b = ledger_mod.Ledger(
        ledger_path=tmp_path / "b" / ".hx" / "ledger.json",
        leases_path=leases,
        lock_path=tmp_path / "b" / ".hx" / "ledger.lock",
        repo_root=tmp_path / "b",
    )
    proj_a.add_task("build", title="A build", owner="fixture-worker", files=[], base_commit="synthetic")
    proj_b.add_task("build", title="B build", owner="fixture-worker", files=[], base_commit="synthetic")

    proj_a.assign_task("build", owner="fixture-worker", method="persistent", agent="fixture-worker")
    before = json.loads(leases.read_text(encoding="utf-8"))["sessions"]
    assert before["fixture-worker"]["task_id"] == "build"

    with pytest.raises(ledger_mod.SessionLeaseConflict):
        proj_b.assign_task("build", owner="fixture-worker", method="persistent", agent="fixture-worker")

    proj_b.set_status("build", "failed")
    assert json.loads(leases.read_text(encoding="utf-8"))["sessions"] == before

    assert proj_b.release_task_reservations("build") == 0
    assert json.loads(leases.read_text(encoding="utf-8"))["sessions"] == before

    proj_a.set_status("build", "failed")
    assert json.loads(leases.read_text(encoding="utf-8"))["sessions"] == {}


def test_recovery_respects_lock_deadline_across_processes(tmp_path: Path) -> None:
    path = tmp_path / "ledger.lock"
    path.write_text('{"pid": 2147483647}', encoding="utf-8")
    program = """
import sys
from pathlib import Path
from hx import ledger

ledger._pid_alive = lambda pid: pid != 2147483647
try:
    ledger._acquire_lock(Path(sys.argv[1]), retries=0, delay=0.01)
except ledger.LockTimeout:
    print("timed out")
else:
    raise AssertionError("entered while the recovery guard was held")
"""
    with ledger_mod._recovery_guard(path) as acquired:
        assert acquired
        result = subprocess.run(
            [sys.executable, "-c", program, str(path)], cwd=_PROJECT_ROOT,
            capture_output=True, text=True, timeout=4, check=True,
        )
    assert result.stdout.strip() == "timed out"


@pytest.mark.skipif(os.name != "nt", reason="Windows read handle blocks unlink")
def test_recovery_retries_windows_sharing_violation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "ledger.lock"
    path.write_text('{"pid": 2147483647}', encoding="utf-8")
    monkeypatch.setattr(ledger_mod, "_pid_alive", lambda pid: pid != 2147483647)
    with path.open():
        with pytest.raises(ledger_mod.LockTimeout):
            ledger_mod._acquire_lock(path, retries=0, delay=0.01)
    with ledger_mod.LeaseLock(path):
        assert json.loads(path.read_text(encoding="utf-8"))["pid"] == os.getpid()


@pytest.mark.parametrize("legacy", [False, True])
def test_foreign_session_operations_leave_task_reservation_intact(
    ledger: ledger_mod.Ledger, tmp_path: Path, legacy: bool,
) -> None:
    other = ledger_mod.Ledger(
        ledger_path=tmp_path / "other" / "ledger.json",
        leases_path=ledger.leases_path,
        lock_path=tmp_path / "other" / "ledger.lock",
        repo_root=tmp_path / "other",
    )
    agent = "fixture-worker"
    ledger.add_task("build", title="A build", owner=agent, files=[], base_commit="synthetic")
    other.add_task("build", title="B build", owner=agent, files=[], base_commit="synthetic")
    ledger.assign_task("build", owner=agent, method="persistent", agent=agent)
    if legacy:
        ledger.mutate_leases(lambda leases: leases["sessions"][agent].pop("project"))
    before = ledger.get_session(agent)
    assert before["task_id"] == "build"

    assert not other.acquire_session(agent, "foreign", holder=agent, task_id="build")
    assert not other.acquire_session(agent, "foreign", holder=agent)
    assert not other.release_session(agent, holder=agent)
    assert not other.set_session_state(agent, "compact-unknown")
    assert other.release_task_reservations("build") == 0
    assert ledger.get_session(agent) == before

    if legacy:
        with pytest.raises(ledger_mod.SessionLeaseConflict):
            ledger.assign_task("build", owner=agent, method="persistent", agent=agent)
        assert ledger.release_task_reservations("build") == 0
        assert ledger.get_session(agent) == before
    else:
        assert ledger.acquire_session(agent, "local", holder=agent)
        assert ledger.get_session(agent)["session_id"] == "local"
        assert ledger.get_session(agent)["task_id"] == "build"
        assert not ledger.acquire_session(agent, "different", holder=agent, task_id="different")
        assert ledger.release_session(agent, holder=agent)
        assert ledger.get_session(agent) is None

