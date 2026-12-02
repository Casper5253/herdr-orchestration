import json
from pathlib import Path

import pytest

from conftest import ProcessExit, register
from hx import checkpoint, context, runtime, task_index


def interrupt_first_checkpoint(db, monkeypatch):
    register(db)
    def interrupted(*args, **kwargs):
        raise ProcessExit()
    with monkeypatch.context() as patch:
        patch.setattr(checkpoint, "_write_checkpoint", interrupted)
        with pytest.raises(ProcessExit):
            checkpoint.write_checkpoint("build", ledger=db)


def test_p1_first_checkpoint_reference_survives_exit(lab, monkeypatch):
    interrupt_first_checkpoint(lab(), monkeypatch)
    task = lab().get_task("build")
    assert not task.get("checkpoint") or Path(task["checkpoint"]).is_file(), "committed reference has no bytes"


def test_p2_retry_repairs_first_checkpoint(lab, monkeypatch):
    interrupt_first_checkpoint(lab(), monkeypatch)
    db = lab()
    path = checkpoint.write_checkpoint("build", ledger=db, decisions="fixture", errors="none", next_action="continue")
    assert path == Path(db.get_task("build")["checkpoint"])
    assert checkpoint.validate_checkpoint("build", ledger=db)["ok"]


def test_h2_completion_preserves_step_in_both_serial_orders(lab):
    for order in ("append-first", "close-first"):
        db = lab(order)
        register(db)
        directory = db.repo_root / ".hx" / "checkpoints"
        checkpoint.write_checkpoint("build", ledger=db, decisions="fixture", errors="none", next_action="continue")
        if order == "close-first":
            db.set_status("build", "done")
        line = "- synthetic step evidence"
        path, added = checkpoint.append_steps("build", [line], checkpoints_dir=directory, ledger=db)
        assert added == 1
        if order == "append-first":
            db.set_status("build", "done")
        assert db.get_task("build")["status"] == "done"
        assert path.read_text(encoding="utf-8").count(line) == 1


def test_i1_i2_stale_index_filtered_then_repaired(lab, monkeypatch):
    db = lab()
    register(db)
    assert [e["id"] for e in task_index.open_entries()] == ["build"]
    def interrupted(**kwargs):
        raise ProcessExit()
    with monkeypatch.context() as patch:
        patch.setattr(task_index, "sync_repo", interrupted)
        with pytest.raises(ProcessExit):
            db.set_status("build", "blocked")
    assert [e["id"] for e in task_index.open_entries(verify=False)] == ["build"]
    assert task_index.open_entries() == []
    db = lab()
    task_index.sync_repo(repo_root=db.repo_root, ledger_path=db.ledger_path,
                         tasks=db.list_tasks(), open_statuses=db.OPEN_STATUSES)
    assert task_index.open_entries(verify=False) == []


def test_c3_current_policy_admits_a_second_compaction_then_stops(lab, monkeypatch):
    db = lab()
    register(db)
    controller = context.Controller(db, {})
    member = dict(name="fixture-worker", kind="opencode", status="idle", session_id="fixture-session")
    monkeypatch.setattr(controller, "_agent", lambda name: member)
    monkeypatch.setattr(controller, "_is_lead", lambda name: False)
    monkeypatch.setattr(controller, "_check_worktrees", lambda *args: None)
    monkeypatch.setattr(context, "session_telemetry", lambda *args: ("fixture-session", dict(
        session_id="fixture-session", utilisation=.9, sampled_at=context._now().isoformat())))
    monkeypatch.setattr(controller, "resets_path", db.repo_root / "resets.json")
    for count, action in ((1, "compact"), (2, "keep")):
        controller.guard_path.write_text(json.dumps(
            {"fixture-session":{"tasks":{"build":{"count":count}}}}), encoding="utf-8")
        decision = controller.decide("fixture-worker", task_id="build")
        assert decision["action"] == action, decision["reason"]
        if count == 2:
            assert decision["reason"] == "task compaction loop guard"


def test_r2_retry_keeps_first_rollback_target(lab, monkeypatch):
    root = lab().repo_root
    def fixture_export(source, commit, dest, runtime_root):
        assert source == root and runtime_root == root and commit in {"a"*40, "b"*40}
        (dest / "hx").mkdir()
        (dest / "hx" / "__main__.py").write_text("# " + commit, encoding="utf-8")
        (dest / "hx" / "__init__.py").write_text("STATE_FORMAT = 1\n", encoding="utf-8")
    a, b = root / "A", root / "B"
    for folder, commit in ((a,"a"*40), (b,"b"*40)):
        folder.mkdir()
        fixture_export(root, commit, folder, root)
        (folder / runtime.BUILD_FILE).write_text(json.dumps(
            dict(commit=commit, source_repo=str(root), lock_first=True)), encoding="utf-8")
    monkeypatch.setattr(runtime, "_caller_member", lambda: {"team":"fixture","role":"lead"})
    monkeypatch.setattr(runtime, "_fetch_release", lambda source: None)
    monkeypatch.setattr(runtime, "_is_ancestor", lambda source, commit, ref: commit in {"a"*40, "b"*40})
    monkeypatch.setattr(runtime, "_policy_from_commit", lambda source, commit: {"lead_role":"lead"})
    monkeypatch.setattr(runtime, "_export", fixture_export)
    runtime._switch_installs(root, a, b)
    switch = runtime._switch_installs
    def lost_reply(*args):
        switch(*args)
        raise ProcessExit()
    with monkeypatch.context() as patch:
        patch.setattr(runtime, "_switch_installs", lost_reply)
        with pytest.raises(ProcessExit):
            runtime.rollback(root)
    assert runtime.current_install(root) == b
    runtime.rollback(root)
    assert runtime.current_install(root) == b, "retry reactivated the build already rolled back"
