
import copy
import datetime as dt
import io
import json
import sqlite3
import subprocess
import threading
import weakref
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from hx import __main__ as cli
from hx import checkpoint, context, host, ledger

# The controller fixture fakes context.telemetry; tests that measure the real
_REAL_TELEMETRY = context.telemetry


@pytest.fixture
def controller(tmp_path, monkeypatch):
    led = ledger.Ledger(repo_root=tmp_path, ledger_path=tmp_path / "ledger.json",
                        leases_path=tmp_path / "leases.json", lock_path=tmp_path / "lock")
    led.add_task("t", "Completed work", "hx-codex", ["owned.py"], base_commit="base")
    cp = tmp_path / "checkpoint.md"
    cp.write_text("## Decisions\nKeep the design.\n\n## Exact errors\nNone.\n\n## Next action\nRun acceptance.\n\n## References\nDocs.\n", encoding="utf-8")
    # Patch the checkpoint git work before closing the task: set_status('done')
    monkeypatch.setattr(checkpoint, "validate_checkpoint", lambda *a, **kw: {"ok": True, "checkpoint": str(cp)})
    monkeypatch.setattr(checkpoint, "_run_git", lambda *a: (0, "", ""))
    led.set_status("t", "done")
    c = context.Controller(led, {"context": {"verification_timeout_seconds": 0, "compact_wait_seconds": 0}})
    c.agent = host.member({"name": "hx-codex", "agent": "codex", "agent_status": "idle",
                           "agent_session": {"value": "sid"}, "cwd": str(tmp_path)})
    c.calls = []
    c.sample = {"session_id": "sid", "utilisation": .7,
                "sampled_at": context._now().isoformat()}
    monkeypatch.setattr(context, "agent_info", lambda name: copy.deepcopy(c.agent))
    monkeypatch.setattr(context, "telemetry", lambda *a: copy.copy(c.sample))

    def send_checked(name, text, **kwargs):
        c.calls.append((name, text, kwargs))
        return {"started": True, "status": "unknown", "turn": None, "ended": True, "reason": None}

    def send_slash(member, command):
        c.calls.append((member["name"], command, {}))
        if command == "/compact":
            lease = json.loads(led.leases_path.read_text())["sessions"]["sid"]
            assert lease["state"] == "compacting"
            _codex_drop(c)
        return True

    monkeypatch.setattr(context, "_send_checked", send_checked)
    monkeypatch.setattr(context, "_send_slash", send_slash)
    monkeypatch.setattr(context, "_herdr_read", lambda name, lines=60: (
        json.loads(led.leases_path.read_text())["sessions"]["sid"]["token"] + " Run acceptance."))
    return c


def _codex_drop(controller):
    marker = context._now()
    controller.sample = context._ObservedSample(controller.sample, utilisation=.2,
                                                 sampled_at=marker.isoformat())
    controller.sample.compacted_at = marker


@pytest.mark.parametrize("case", ["missing", "old", "after-sample", "working", "busy-before-recovery"])
def test_codex_drop_alone_never_starts_recovery(controller, monkeypatch, case):
    send = context._send_slash
    observe = context.telemetry

    def telemetry(*args):
        sample = observe(*args)
        if case == "busy-before-recovery" and controller.calls:
            controller.agent["status"] = "working"
        return sample

    def compact(member, command):
        send(member, command)
        if case == "working":
            controller.agent["status"] = "working"
        elif case == "missing":
            controller.sample.compacted_at = None
        elif case in {"old", "after-sample"}:
            offset = -60 if case == "old" else 60
            controller.sample.compacted_at += dt.timedelta(seconds=offset)
        return True

    monkeypatch.setattr(context, "telemetry", telemetry)
    monkeypatch.setattr(context, "_send_slash", compact)
    result = controller.compact("hx-codex")
    assert [call[1] for call in controller.calls] == ["/compact"]
    assert result["action"] == "compact-unknown"


def test_success_reserves_verifies_restores_and_releases(controller):
    result = controller.compact("hx-codex")
    assert result["action"] == "compacted"
    assert result["telemetry"]["utilisation"] == .2
    assert controller.calls[0][1] == "/compact"
    assert "checkpoint.md" in controller.calls[1][1]
    assert json.loads(controller.ledger.leases_path.read_text())["sessions"] == {}
    assert controller.decide("hx-codex")["action"] == "keep"


@pytest.mark.parametrize("change,reason", [
    ({"status": "working"}, "not idle"),
    ({"status": "blocked"}, "not idle"),
    ({"cwd": "elsewhere"}, "repository"),
])
def test_decision_rejects_unsafe_agent(controller, change, reason):
    controller.agent.update(change)
    assert reason in controller.decide("hx-codex")["reason"]
    assert controller.compact("hx-codex")["action"] == "keep"
    assert not controller.calls


@pytest.mark.parametrize("sample", [
    {"session_id": "another"}, {"utilisation": None},
    {"sampled_at": "2999-01-01T00:00:00+00:00"},
    {"utilisation": float("nan")}, {"sampled_at": "invalid"},
])
def test_unknown_or_stale_never_compacts(controller, sample):
    controller.sample.update(sample)
    assert controller.compact("hx-codex")["action"] == "keep"
    assert not controller.calls


def test_boundary_and_pressure_decisions(controller):
    assert controller.decide("hx-codex")["action"] == "compact"
    assert controller.decide("hx-codex", related=True)["action"] == "keep"
    controller.sample["utilisation"] = .39
    assert controller.decide("hx-codex")["action"] == "keep"
    controller.sample["utilisation"] = .75
    controller.ledger.set_status("t", "in_progress")
    decision = controller.decide("hx-codex", related=True)
    assert decision["action"] == "compact"
    assert decision["pressure"] is True
    assert decision["mid_task"] is True
    assert decision["reason"] == "idle under context pressure during active task"


def test_pressure_compaction_runs_for_registered_in_progress_task(controller):
    controller.ledger.set_status("t", "in_progress")
    controller.sample["utilisation"] = .75
    result = controller.compact("hx-codex")
    assert result["action"] == "compacted"
    assert result["task_id"] == "t"
    assert controller.ledger.get_task("t")["status"] == "in_progress"
    assert json.loads(controller.ledger.leases_path.read_text())["sessions"] == {}


def test_pressure_compaction_preserves_current_persistent_task_reservation(controller):
    controller.ledger.assign_task("t", owner="hx-codex", method="persistent", agent="hx-codex")
    controller.ledger.set_status("t", "in_progress")
    controller.sample["utilisation"] = .75

    decision = controller.decide("hx-codex")
    assert decision["action"] == "compact"

    result = controller.compact("hx-codex")

    assert result["action"] == "compacted"
    sessions = json.loads(controller.ledger.leases_path.read_text())["sessions"]
    assert sessions["hx-codex"]["state"] == "held"
    assert sessions["hx-codex"]["task_id"] == "t"
    assert "sid" not in sessions


def test_pressure_without_registered_task_requests_task_registration(controller, tmp_path):
    controller.ledger = ledger.Ledger(
        repo_root=tmp_path,
        ledger_path=tmp_path / "empty-ledger.json",
        leases_path=tmp_path / "empty-leases.json",
        lock_path=tmp_path / "empty-lock",
    )
    controller.sample["utilisation"] = .9
    result = controller.decide("hx-codex")
    assert result["action"] == "compact-needed"
    assert "no hx task is registered" in result["reason"]


def test_pressure_compaction_keeps_task_loop_guard(controller):
    controller.ledger.set_status("t", "in_progress")
    controller.sample["utilisation"] = .9
    ledger._atomic_write_json(controller.guard_path, {"sid": {"tasks": {"t": {"count": 2}}}})
    result = controller.decide("hx-codex")
    assert result["action"] == "keep"
    assert "loop guard" in result["reason"]


def test_below_boundary_never_consults_historical_task_state(controller):
    controller.ledger.set_status("t", "in_progress")
    controller.sample["utilisation"] = .39
    decision = controller.decide("hx-codex")
    assert decision["action"] == "keep"
    assert "below boundary threshold" in decision["reason"]


def test_registered_in_progress_task_does_not_make_room_below_pressure(controller):
    controller.ledger.set_status("t", "in_progress")
    controller.sample["utilisation"] = .7
    decision = controller.decide("hx-codex")
    assert decision["action"] == "keep"
    assert "unfinished task" in decision["reason"]


def test_open_task_in_a_different_explicit_worktree_is_not_present(controller):
    other = controller.ledger.repo_root / "other-worktree"
    other.mkdir()
    controller.ledger.update_task("t", worktree=str(other), files=[ledger._canonical_path(other / "owned.py")])
    controller.ledger.set_status("t", "assigned")
    controller.sample["utilisation"] = .8
    decision = controller.decide("hx-codex")
    assert decision["action"] == "keep"
    assert decision["disposition"] == "refused"
    assert "not the seat's present work" in decision["reason"]
    assert "remedy" in decision
    assert "Q" not in decision["remedy"] or "t" in decision["remedy"]


def test_finished_task_with_foreign_main_checkout_dirt_makes_room(cross_repo):
    controller, pane_root, statuses, calls = cross_repo
    statuses[controller.ledger.repo_root] = " M docs/programmes/REGISTER.md\0?? .tmp-beauty.js\0"
    decision = controller.decide("hx-codex")
    assert decision["action"] == "compact"


def test_isolated_task_worktree_unknown_dirt_still_blocks(cross_repo):
    controller, pane_root, statuses, calls = cross_repo
    task_root = controller.ledger.repo_root / "task-worktree"
    task_root.mkdir()
    controller.ledger.update_task("t", worktree=str(task_root),
                                  files=[ledger._canonical_path(task_root / "owned.py")])
    statuses[task_root] = "?? unrecorded.py\0"
    result = controller.compact("hx-codex")
    assert result["action"] == "keep"
    assert "ownership" in result["reason"]


def test_held_decision_names_one_remedy(controller):
    controller.agent["status"] = "working"
    decision = controller.decide("hx-codex")
    assert decision["action"] == "keep"
    assert decision["disposition"] == "defer"
    assert decision["remedy"] == "wait for the current turn to finish, then rerun hx context decide"


def test_idle_measurement_does_not_expire_by_wall_clock(controller):
    controller.sample["utilisation"] = .5
    controller.sample["sampled_at"] = (context._now() - dt.timedelta(hours=3)).isoformat()
    decision = controller.decide("hx-codex")
    assert decision["action"] == "compact"


def test_measurement_before_the_last_turn_is_stale(controller):
    controller.sample["utilisation"] = .5
    controller.sample["sampled_at"] = (context._now() - dt.timedelta(minutes=10)).isoformat()
    controller.sample["turn_started_at"] = (context._now() - dt.timedelta(minutes=2)).isoformat()
    decision = controller.decide("hx-codex")
    assert decision["disposition"] == "unknown"
    assert "session telemetry unknown or stale" in decision["reason"]
    assert decision["reason_code"] == "telemetry-stale"


def test_zero_turn_seat_is_empty_not_broken(controller):
    controller.agent["turn"] = 0
    controller.agent["kind"] = "opencode"
    del controller.agent["session_id"]
    controller.sample = {"session_id": "", "utilisation": None, "sampled_at": None}
    decision = controller.decide("hx-codex")
    assert decision["action"] == "keep"
    assert decision["reason"] == "empty, no turn yet"
    assert decision["disposition"] == "keep"
    assert decision["readiness"] == "ready"


def test_held_decision_carries_reason_code_with_its_remedy(controller):
    controller.agent["status"] = "working"
    decision = controller.decide("hx-codex")
    assert decision["reason_code"] == "agent-busy"
    assert decision["remedy"] == "wait for the current turn to finish, then rerun hx context decide"


def test_every_decision_refusal_reason_is_coded_at_its_raise_site():
    import ast

    tree = ast.parse((Path(__file__).parents[1] / "hx" / "context.py").read_text(encoding="utf-8"))
    checked = {"_decide", "_decide_lead", "_task", "_check_worktrees"}
    failures = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef) or node.name not in checked:
            continue
        for sub in ast.walk(node):
            if not isinstance(sub, ast.Raise) or not isinstance(sub.exc, ast.Call):
                continue
            call = sub.exc
            name = getattr(call.func, "id", "")
            if name == "_RetainContext":
                continue
            if name in {"ValueError", "_DeferredContext", "_UnknownContext"}:
                failures.append(f"{node.name}:{sub.lineno} bare {name}")
                continue
            if name == "_reasoned" and call.args:
                inner = call.args[0]
                inner_name = getattr(getattr(inner, "func", None), "id", "")
                if inner_name != "_RetainContext" and len(call.args) < 3:
                    failures.append(f"{node.name}:{sub.lineno} coded refusal without advice")
    assert failures == []


def test_checkpoint_failure_sends_nothing_and_allows_the_retry_it_asks_for(controller, monkeypatch):
    monkeypatch.setattr(checkpoint, "validate_checkpoint", lambda *a, **kw: {"ok": False, "errors": ["stale"]})
    assert "checkpoint validation failed" in controller.compact("hx-codex")["reason"]
    assert not controller.calls
    assert json.loads(controller.ledger.leases_path.read_text())["sessions"] == {}
    # 30 Dec: the refusal said "write a checkpoint and run it again", and the guard then refused that.
    assert controller.decide("hx-codex")["action"] == "compact"
    guard = json.loads(controller.guard_path.read_text(encoding="utf-8"))["sid"]
    assert guard["last_at"] is None and guard["tasks"]["t"] == {"count": 0}


def test_empty_authored_checkpoint_rejected(controller):
    (controller.ledger.repo_root / "checkpoint.md").write_text("## Decisions\n\n## Exact errors\nNone\n\n## Next action\nNext\n", encoding="utf-8")
    assert "section empty" in controller.compact("hx-codex")["reason"]
    assert not controller.calls


def test_shared_checkout_unowned_edits_do_not_reject_boundary_compaction(cross_repo):
    controller, pane_root, statuses, calls = cross_repo
    statuses[controller.ledger.repo_root] = " M other.py\0"
    assert controller.compact("hx-codex")["action"] == "compacted"


@pytest.fixture
def cross_repo(controller, monkeypatch):
    pane_root = controller.ledger.repo_root / "pane-repo"
    pane_root.mkdir()
    controller.agent["cwd"] = str(pane_root / "subdir")
    statuses = {}
    calls = []

    def git(args, cwd):
        cwd = cwd.resolve()
        calls.append((args, cwd))
        if args == ["rev-parse", "--show-toplevel"]:
            return 0, str(pane_root), ""
        return 0, statuses.get(cwd, ""), ""

    monkeypatch.setattr(checkpoint, "_run_git", git)
    return controller, pane_root, statuses, calls


@pytest.mark.parametrize("recorded_worktree", [False, True])
def test_clean_separate_pane_repository_is_compactable(cross_repo, recorded_worktree):
    controller, pane_root, statuses, calls = cross_repo
    task_root = controller.ledger.repo_root
    if recorded_worktree:
        task_root = task_root / "task-worktree"
        task_root.mkdir()
        controller.ledger.update_task("t", worktree=str(task_root),
                                      files=[ledger._canonical_path(task_root / "owned.py")])
    assert controller.decide("hx-codex")["action"] == "compact"
    assert controller.compact("hx-codex")["action"] == "compacted"
    checked_roots = {cwd for args, cwd in calls if args[0] == "status"}
    assert checked_roots == {task_root, pane_root}


def test_same_repository_pane_subdirectory_is_allowed(controller, monkeypatch):
    root = controller.ledger.repo_root
    controller.agent["cwd"] = str(root / "subdir")
    calls = []

    def git(args, cwd):
        calls.append((args, cwd))
        return (0, str(root), "") if args[0] == "rev-parse" else (0, "", "")

    monkeypatch.setattr(checkpoint, "_run_git", git)
    assert controller.decide("hx-codex")["action"] == "compact"
    assert [cwd for args, cwd in calls if args[0] == "status"] == [root]


def test_dirty_open_task_in_pane_repository_blocks_compaction(cross_repo):
    controller, pane_root, statuses, calls = cross_repo
    pane_ledger = ledger.Ledger(repo_root=pane_root,
                                ledger_path=pane_root / ".hx" / "ledger.json",
                                lock_path=pane_root / ".hx" / "ledger.lock",
                                leases_path=controller.ledger.leases_path)
    pane_ledger.add_task("unfinished", "Other work", "hx-codex", ["unfinished.py"], base_commit="base")
    pane_ledger.set_status("unfinished", "in_progress")
    statuses[pane_root] = " M unfinished.py\0"
    result = controller.compact("hx-codex")
    assert result["action"] == "keep"
    assert "owned by an open task in pane repository" in result["reason"]
    assert not controller.calls


def test_unknown_dirt_in_the_shared_checkout_does_not_block_compaction(cross_repo):
    controller, pane_root, statuses, calls = cross_repo
    statuses[controller.ledger.repo_root] = "?? unrecorded.py\0"
    result = controller.compact("hx-codex")
    assert result["action"] == "compacted"


def test_scratch_files_and_foreign_edits_do_not_block_compaction(cross_repo):
    """24 Dec 2026: Devin 1 stood still twice over 799 untracked files in .artifacts and
    other people's edits in the repository its pane was opened in (Q-2763)."""
    controller, pane_root, statuses, calls = cross_repo
    statuses[controller.ledger.repo_root] = "".join(
        f"?? .artifacts/Q-2756/shot-{n}.png\0" for n in range(799)) + "?? .hx/outbox/a.json\0"
    statuses[pane_root] = " M someone-elses.py\0?? cloud-briefs/Q-1.md\0"
    assert controller.decide("hx-codex")["action"] == "compact"
    assert controller.compact("hx-codex")["action"] == "compacted"


def test_owned_scratch_of_an_open_pane_task_still_blocks(cross_repo):
    """Codex review of Q-2763: ignored scratch must not hide a file the agent itself owns."""
    controller, pane_root, statuses, calls = cross_repo
    pane_ledger = ledger.Ledger(repo_root=pane_root, ledger_path=pane_root / ".hx" / "ledger.json",
                                lock_path=pane_root / ".hx" / "ledger.lock", leases_path=controller.ledger.leases_path)
    pane_ledger.add_task("probe", "Other work", "hx-codex", [".artifacts/probe.mjs"], base_commit="base")
    pane_ledger.set_status("probe", "in_progress")
    statuses[pane_root] = "?? .artifacts/probe.mjs\0"
    result = controller.compact("hx-codex")
    assert result["action"] == "keep"
    assert "owned by an open task in pane repository" in result["reason"]
    assert not controller.calls


@pytest.mark.parametrize("status", [" M .artifacts/kept.py\0", "?? src/.artifacts/new.py\0", "?? .hx/briefs/new.md\0"])
def test_shared_checkout_dirt_does_not_block_compaction(cross_repo, status):
    controller, pane_root, statuses, calls = cross_repo
    statuses[controller.ledger.repo_root] = status
    result = controller.compact("hx-codex")
    assert result["action"] == "compacted"


def test_cross_repo_dirt_is_rechecked_before_sending(cross_repo, monkeypatch):
    controller, pane_root, statuses, calls = cross_repo
    task_root = controller.ledger.repo_root / "task-worktree"
    task_root.mkdir()
    controller.ledger.update_task("t", worktree=str(task_root),
                                  files=[ledger._canonical_path(task_root / "owned.py")])
    assert controller.decide("hx-codex")["action"] == "compact"
    original_validate = checkpoint.validate_checkpoint

    def validate(*args, **kwargs):
        statuses[task_root] = " M newly-dirty.py\0"
        return original_validate(*args, **kwargs)

    monkeypatch.setattr(checkpoint, "validate_checkpoint", validate)
    result = controller.compact("hx-codex")
    assert result["action"] == "keep"
    assert "ownership" in result["reason"]
    assert not controller.calls


@pytest.mark.parametrize("failure", ["root", "status"])
def test_cross_repo_git_failure_is_not_treated_as_clean(cross_repo, monkeypatch, failure):
    controller, pane_root, statuses, calls = cross_repo
    original_git = checkpoint._run_git

    def git(args, cwd):
        if (failure == "root" and args[0] == "rev-parse") or (failure == "status" and cwd == pane_root):
            return 1, "", "git unavailable"
        return original_git(args, cwd)

    monkeypatch.setattr(checkpoint, "_run_git", git)
    result = controller.compact("hx-codex")
    assert result["action"] == "keep"
    assert "git unavailable" in result["reason"]
    assert not controller.calls


def test_busy_immediately_before_send_rejected(controller, monkeypatch):
    replies = iter([dict(controller.agent), dict(controller.agent, status="working")])
    monkeypatch.setattr(context, "agent_info", lambda name: next(replies))
    assert "became busy" in controller.compact("hx-codex")["reason"]
    assert not controller.calls


def test_timeout_holds_lease_until_safe_recovery(controller, monkeypatch):
    monkeypatch.setattr(context, "_send_slash", lambda member, command: False)
    monkeypatch.setattr(context, "_herdr_read", lambda name, lines=60: "")
    assert controller.compact("hx-codex")["action"] == "compact-unknown"
    assert "leased" in controller.decide("hx-codex")["reason"]
    assert controller.recover("hx-codex")["action"] == "keep"
    controller.sample["sampled_at"] = context._now().isoformat()
    controller.agent["status"] = "working"
    assert controller.recover("hx-codex")["action"] == "keep"
    controller.agent["status"] = "idle"
    controller.sample["utilisation"] = .2
    assert controller.recover("hx-codex")["action"] == "recovered"
    assert "below boundary threshold" in controller.decide("hx-codex")["reason"]
    controller.sample["utilisation"] = .7
    assert "loop guard" in controller.decide("hx-codex")["reason"]


@pytest.mark.parametrize("failure", ["session", "telemetry-session", "stale", "unchanged", "ack"])
def test_unverified_completion_is_unknown(controller, monkeypatch, failure):
    before = dict(controller.sample)

    def send_slash(member, command):
        if command == "/compact":
            if failure == "session":
                controller.agent["session_id"] = "new"
            elif failure == "telemetry-session":
                controller.sample["session_id"] = "other"
            elif failure == "stale":
                controller.sample["sampled_at"] = before["sampled_at"]
            elif failure == "unchanged":
                controller.sample["utilisation"] = .7
        return True
    monkeypatch.setattr(context, "_send_slash", send_slash)

    def read(name, lines=60):
        if failure == "ack":
            return "I forgot."
        token = json.loads(controller.ledger.leases_path.read_text())["sessions"]["sid"]["token"]
        return f"{token} Run acceptance."

    monkeypatch.setattr(context, "_herdr_read", read)
    assert controller.compact("hx-codex")["action"] == "compact-unknown"
    assert json.loads(controller.ledger.leases_path.read_text())["sessions"]["sid"]["state"] == "compact-unknown"


def test_existing_lease_prevents_send(controller):
    ledger._atomic_write_json(controller.ledger.leases_path, {"files": {}, "sessions": {"sid": {"state": "dispatch"}}})
    assert controller.compact("hx-codex")["action"] == "keep"
    assert not controller.calls


def test_previous_session_lease_also_blocks_agent(controller):
    ledger._atomic_write_json(controller.ledger.leases_path, {"files": {}, "sessions": {"old": {"agent": "hx-codex", "state": "compact-unknown"}}})
    assert controller.compact("hx-codex")["action"] == "keep"
    assert not controller.calls


def test_reservation_for_another_task_still_blocks_agent(controller):
    reservation = {"agent": "hx-codex", "task_id": "another-task", "state": "held"}
    ledger._atomic_write_json(controller.ledger.leases_path, {"files": {}, "sessions": {"hx-codex": reservation}})
    assert controller.compact("hx-codex")["action"] == "keep"
    assert not controller.calls


def test_other_team_never_contacted(controller, monkeypatch):
    def forbidden(name):
        pytest.fail("must not contact another team")
    monkeypatch.setattr(context, "agent_info", forbidden)
    assert "outside" in controller.decide("dev-codex")["reason"]


def test_multiline_acknowledgement_matches_parsed_text():
    assert context._has_acknowledgement({"result": {"text": "nonce First\nSecond"}}, "nonce First\nSecond")


@pytest.mark.parametrize("guard", [
    {"last_at": context._now().isoformat(), "tasks": {}},
    {"tasks": {"t": {"count": 2}}},
    {"tasks": {"t": {"count": 0, "failed": True}}},
])
def test_guard_rejects_recent_or_repeated_compaction(controller, guard):
    ledger._atomic_write_json(controller.guard_path, {"sid": guard})
    assert controller.compact("hx-codex")["action"] == "keep"
    assert not controller.calls


def test_stale_acknowledgement_without_current_nonce_rejected(controller, monkeypatch):
    monkeypatch.setattr(context, "_herdr_read", lambda name, lines=60: "Run acceptance.")
    assert controller.compact("hx-codex")["action"] == "compact-unknown"


def test_reservation_rechecks_task_after_decision(controller, monkeypatch):
    original = controller.decide
    def decide(*args):
        result = original(*args)
        controller.ledger.set_status("t", "in_progress")
        return result
    monkeypatch.setattr(controller, "decide", decide)
    assert controller.compact("hx-codex")["action"] == "keep"
    assert not controller.calls


def test_cli_routes_context_commands(controller, monkeypatch, capsys):
    monkeypatch.setattr(context, "Controller", lambda: controller)
    assert cli.main(["context", "decide", "hx-codex"]) == 0
    assert json.loads(capsys.readouterr().out)["action"] == "compact"
    assert cli.main(["compact", "hx-codex", "--task", "t"]) == 0
    assert json.loads(capsys.readouterr().out)["action"] == "compacted"
    assert cli.main(["context", "recover", "hx-codex"]) == 0
    assert json.loads(capsys.readouterr().out)["action"] == "keep"


def test_herdr_uses_argument_array_without_shell(monkeypatch):
    def run(args, **kwargs):
        assert args == ["herdr", "agent", "prompt", "hx-codex", "/compact"]
        assert kwargs["shell"] is False
        return subprocess.CompletedProcess(
            args, 0,
            '{"result":{"type":"agent_prompted","agent":{"agent_status":"working"}}}', "")
    monkeypatch.setattr(host.subprocess, "run", run)
    result = host.HerdrHost().send_checked("hx-codex", "/compact")
    assert result["started"] is True
    assert result["ended"] is False


def test_codex_telemetry_uses_exact_session_and_cwd(tmp_path, monkeypatch):
    monkeypatch.setenv("HX_CODEX_SESSIONS_DIR", str(tmp_path))
    now = context._now().isoformat()
    def rollout(sid, tokens, cwd):
        events = [{"type": "session_meta", "payload": {"id": sid, "cwd": str(cwd)}},
                  {"type": "event_msg", "timestamp": now, "payload": {"type": "token_count", "info": {"last_token_usage": {"input_tokens": tokens}, "model_context_window": 1000}}}]
        (tmp_path / f"rollout-{sid}.jsonl").write_text("\n".join(map(json.dumps, events)), encoding="utf-8")
    rollout("wanted", 600, tmp_path)
    rollout("other", 10, tmp_path)
    agent = host.member({"agent": "codex", "agent_session": {"value": "wanted"}, "cwd": str(tmp_path)})
    assert context.telemetry(agent, {})["utilisation"] == .6
    agent["cwd"] = str(tmp_path / "elsewhere")
    assert context.telemetry(agent, {})["utilisation"] is None


def _codex_rollout(directory, sid, events):
    path = directory / f"rollout-{sid}.jsonl"
    path.write_text("\n".join(map(json.dumps, events)) + "\n", encoding="utf-8")


@pytest.mark.parametrize("split_rollout", [False, True])
def test_codex_compaction_replaces_the_previous_window_sample(tmp_path, monkeypatch, split_rollout):
    monkeypatch.setenv("HX_CODEX_SESSIONS_DIR", str(tmp_path))
    agent = host.member({"agent": "codex", "agent_session": {"value": "sid"}, "cwd": str(tmp_path)})
    meta = {"type": "session_meta", "payload": {"id": "sid", "cwd": str(tmp_path)}}
    before, compacted, first, later = (
        "2026-12-16T11:54:15.854Z",
        "2026-12-16T11:55:30.662Z",
        "2026-12-16T11:55:30.943Z",
        "2026-12-16T11:56:07.104Z",
    )

    def count(timestamp, input_tokens, output_tokens, total_tokens):
        return {
            "type": "event_msg", "timestamp": timestamp,
            "payload": {"type": "token_count", "info": {
                "model_context_window": 1000,
                "last_token_usage": {
                    "input_tokens": input_tokens, "output_tokens": output_tokens,
                    "total_tokens": total_tokens,
                },
            }},
        }

    records = [meta, count(before, 861, 1, 862)]
    _codex_rollout(tmp_path, "sid", records)
    assert context.telemetry(agent, {})["utilisation"] == pytest.approx(.861)

    current = tmp_path
    if split_rollout:
        current = tmp_path / "z-resumed"
        current.mkdir()
        records = [meta]

    # The compacted row records the summarization call's usage, not the new
    # window. Astra's first following count had only a nonzero total.
    records.append({
        "type": "compacted", "timestamp": compacted,
        "payload": {"latest_token_usage_record": {"usage": {"input_tokens": 861}}},
    })
    _codex_rollout(current, "sid", records)
    assert context.telemetry(agent, {}) == {
        "session_id": "sid", "utilisation": None, "sampled_at": compacted,
    }

    records.append(count(first, 0, 0, 138))
    _codex_rollout(current, "sid", records)
    assert context.telemetry(agent, {}) == {
        "session_id": "sid", "utilisation": pytest.approx(.138), "sampled_at": first,
    }

    records.append(count(later, 800, 20, 820))
    _codex_rollout(current, "sid", records)
    assert context.telemetry(agent, {})["utilisation"] == pytest.approx(.8)


def _thread_settings(model, ts):
    return {"type": "event_msg", "timestamp": ts,
            "payload": {"type": "thread_settings_applied",
                        "thread_settings": {"model": model}}}


@pytest.mark.parametrize("events,selected,expected,observed", [
    # Q-911: config said sol, the last applied thread setting says luna.
    ([{"type": "session_meta", "payload": {"id": "sid", "cwd": ""}},
      _thread_settings("gpt-6.2-sol", "2026-11-22T02:44:42Z"),
      _thread_settings("gpt-6-luna", "2026-11-22T02:53:24Z")],
     "gpt-6.2-sol", "drift", "gpt-6-luna"),
    ([{"type": "session_meta", "payload": {"id": "sid", "cwd": ""}},
      _thread_settings("gpt-6.2-sol", "2026-11-22T02:44:42Z")],
     "gpt-6.2-sol", "ok", "gpt-6.2-sol"),
    ([{"type": "session_meta", "payload": {"id": "sid", "cwd": ""}}],
     "gpt-6.2-sol", "unknown", None),
    ([{"type": "session_meta", "payload": {"id": "sid", "cwd": ""}},
      {"type": "turn_context", "timestamp": "2026-11-22T02:45:07Z",
       "payload": {"model": "gpt-6-luna"}}],
     "gpt-6.2-sol", "drift", "gpt-6-luna"),
])
def test_decide_reports_the_codex_session_model(controller, tmp_path, monkeypatch,
                                              events, selected, expected, observed):
    monkeypatch.setenv("HX_CODEX_SESSIONS_DIR", str(tmp_path))
    _codex_rollout(tmp_path, "sid", events)
    controller.policy["codex"] = {"strong_model": selected}
    result = controller.decide("hx-codex")
    assert result["model"]["status"] == expected
    assert result["model"]["observed"] == observed
    assert result["model"]["selected"] == selected


def test_compact_steps_route_through_hx_compact_only(monkeypatch):
    """Q-919 finding 2: a printed `hc keys ... enter` recipe bypasses the screen
    guard — the steps name the guarded command, never the raw keys."""
    steps = context._compact_steps("hx-codex", "t")
    assert any("hx compact hx-codex --task t" in step for step in steps)


def test_decide_scans_the_bound_rollout_once(controller, tmp_path, monkeypatch):
    """Q-919 finding 3: telemetry and the applied-model check share one pass
    over the bound rollout; decide used to read the same file twice."""
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    monkeypatch.setenv("HX_CODEX_SESSIONS_DIR", str(sessions))
    _codex_rollout(sessions, "sid", [
        {"type": "session_meta", "payload": {"id": "sid", "cwd": str(tmp_path)}},
        {"type": "event_msg", "timestamp": context._now().isoformat(),
         "payload": {"type": "token_count", "info": {
             "last_token_usage": {"input_tokens": 700},
             "model_context_window": 1000}}},
        _thread_settings("gpt-6.2-sol", context._now().isoformat()),
    ])
    controller.policy["codex"] = {"strong_model": "gpt-6.2-sol"}
    monkeypatch.setattr(context, "telemetry", _REAL_TELEMETRY)
    reads = [0]
    real_read = Path.open

    def counting(self, *args, **kwargs):
        if str(self).endswith(".jsonl"):
            reads[0] += 1
        return real_read(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", counting)
    result = controller.decide("hx-codex")
    assert result["telemetry"]["utilisation"] == pytest.approx(.7)
    assert result["model"]["observed"] == "gpt-6.2-sol"
    assert reads[0] == 1


def test_codex_rollout_drops_unused_session_instructions_during_scan(tmp_path, monkeypatch):
    class Tracked(dict):
        pass

    _codex_rollout(tmp_path, "sid", [
        {"type": "session_meta", "payload": {"id": "sid", "cwd": "test", "base_instructions": {}}},
        {"type": "response_item", "payload": {}},
        {"type": "turn_context", "payload": {"model": "latest"}},
    ])
    loads = json.loads
    instructions = []

    def observe(line):
        event = loads(line, object_hook=Tracked)
        if event["type"] == "session_meta":
            instructions.append(weakref.ref(event["payload"]["base_instructions"]))
        if event["type"] == "turn_context":
            assert instructions[0]() is None
        return event

    monkeypatch.setattr(context.json, "loads", observe)
    entry, = context._codex_rollout_observation("sid", tmp_path)["files"]
    assert entry["cwd"] == "test"
    assert entry["fallback"]["model"] == "latest"


@pytest.mark.parametrize("interrupt", [False, True])
def test_codex_rollout_streams_and_discards_partial_reads(tmp_path, monkeypatch, interrupt):
    class Stream(io.StringIO):
        def read(self, size=-1):
            assert size >= 0, "unbounded rollout read"
            return super().read(size)

        def __next__(self):
            if interrupt and self.tell() == len(self.getvalue()):
                raise OSError("interrupted")
            return super().__next__()

    meta = json.dumps({"type": "session_meta", "payload": {"id": "sid", "cwd": "test"}})
    model = json.dumps(_thread_settings("test-model", "2026-01-01T00:00:00Z"))
    stream = Stream(meta + "\r\n" + model + "\u2028null\n")
    path = tmp_path / "sid.jsonl"
    monkeypatch.setattr(context, "_codex_rollout_paths", lambda *_: [path])
    real_open = Path.open
    monkeypatch.setattr(Path, "open", lambda p, *a, **kw: stream if p == path else real_open(p, *a, **kw))
    result = context._codex_rollout_observation("sid", tmp_path)
    assert stream.closed
    if interrupt:
        assert result["files"] == []
    else:
        assert result["files"][0]["applied"]["model"] == "test-model"


@pytest.mark.parametrize("meta", [
    [],
    [{"type": "session_meta", "payload": {"cwd": ""}}],
])
def test_decide_codex_model_ignores_an_unbound_rollout(controller, tmp_path,
                                                       monkeypatch, meta):
    """A rollout that names the session but carries no session_meta proving it
    is not the bound session — its applied records are no evidence."""
    monkeypatch.setenv("HX_CODEX_SESSIONS_DIR", str(tmp_path))
    _codex_rollout(tmp_path, "sid", [
        *meta, _thread_settings("gpt-6-luna", "2026-11-22T02:53:24Z")])
    controller.policy["codex"] = {"strong_model": "gpt-6.2-sol"}
    result = controller.decide("hx-codex")
    assert result["model"]["status"] == "unknown"
    assert result["model"]["observed"] is None


@pytest.mark.parametrize("bad_line", ["null", "[]", '"text"', "5"])
def test_decide_codex_model_survives_non_object_rollout_lines(
        controller, tmp_path, monkeypatch, bad_line):
    """A JSON line that is not an object — null included — carries no evidence;
    reading it must never crash the model check."""
    monkeypatch.setenv("HX_CODEX_SESSIONS_DIR", str(tmp_path))
    path = tmp_path / "rollout-sid.jsonl"
    path.write_text(
        bad_line + "\n"
        + json.dumps({"type": "session_meta", "payload": {"id": "sid", "cwd": ""}}) + "\n"
        + bad_line + "\n"
        + json.dumps(_thread_settings("gpt-6-luna", "2026-11-22T02:53:24Z")) + "\n",
        encoding="utf-8")
    controller.policy["codex"] = {"strong_model": "gpt-6.2-sol"}
    result = controller.decide("hx-codex")
    assert result["model"]["observed"] == "gpt-6-luna"
    assert result["model"]["status"] == "drift"


def test_claude_telemetry_requires_session_specific_snapshot(tmp_path, monkeypatch):
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path))
    path = tmp_path / "claude-status-sid.json"
    agent = host.member({"agent": "claude", "agent_session": {"value": "sid"}})
    path.write_text(json.dumps({"session_id": "sid", "context_window": {"used_percentage": 60}}))
    assert context.telemetry(agent, {})["utilisation"] == .6
    path.write_text(json.dumps({"session_id": "other", "context_window": {"used_percentage": 60}}))
    assert context.telemetry(agent, {})["utilisation"] is None


def test_opencode_telemetry_filters_session_and_requires_model_limit(tmp_path, monkeypatch):
    db = tmp_path / "opencode.db"
    monkeypatch.setenv("HX_OPENCODE_DB", str(db))
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE message (session_id TEXT, time_created INTEGER, data TEXT)")
        for sid, value in [("sid", 100), ("other", 800)]:
            conn.execute("INSERT INTO message VALUES (?, ?, ?)", (sid, 1000, json.dumps({"role": "assistant", "modelID": "model", "tokens": {"input": value, "cache": {"read": 200}}})))
    agent = host.member({"agent": "opencode", "agent_session": {"value": "sid"}})
    assert context.telemetry(agent, {"context_limits": {"model": 1000}})["utilisation"] == .3
    assert context.telemetry(agent, {})["utilisation"] is None


@pytest.mark.parametrize("outcome", ["success", "timeout"])
def test_lease_access_is_shared_locked_and_herdr_is_unlocked(controller, monkeypatch, outcome):
    led = controller.ledger
    original_load = led._load_leases
    original_send = context._send_checked
    reads = []

    def load_leases():
        assert led.leases_lock_path.exists(), "every controller lease access needs the shared lock"
        reads.append(True)
        return original_load()

    def send_checked(name, text, **kwargs):
        assert not led.leases_lock_path.exists(), "the host must run outside the shared lock"
        assert not led.lock_path.exists(), "the host must run outside the repo lock"
        if outcome == "timeout":
            return {"started": True, "status": "unknown", "turn": None, "ended": False, "reason": "timeout"}
        return original_send(name, text, **kwargs)

    def send_slash(member, command):
        assert not led.leases_lock_path.exists(), "the host must run outside the shared lock"
        assert not led.lock_path.exists(), "the host must run outside the repo lock"
        if outcome == "timeout":
            return False
        return original_send_slash(member, command)

    original_send_slash = context._send_slash
    monkeypatch.setattr(led, "_load_leases", load_leases)
    monkeypatch.setattr(context, "_send_checked", send_checked)
    monkeypatch.setattr(context, "_send_slash", send_slash)

    def read(name, lines=60):
        assert not led.leases_lock_path.exists(), "the host must run outside the shared lock"
        assert not led.lock_path.exists(), "the host must run outside the repo lock"
        return json.loads(led.leases_path.read_text())["sessions"]["sid"]["token"] + " Run acceptance."

    monkeypatch.setattr(context, "_herdr_read", read)
    result = controller.compact("hx-codex")
    if outcome == "success":
        assert result["action"] == "compacted"
    else:
        assert result["action"] == "compact-unknown"
        controller.sample["sampled_at"] = context._now().isoformat()
        controller.sample["utilisation"] = .2
        assert controller.recover("hx-codex")["action"] == "recovered"
    assert reads


@pytest.mark.parametrize("operation", ["finish", "recover"])
def test_context_update_serializes_with_another_projects_lease_writer(controller, monkeypatch, operation):
    led = controller.ledger
    other_root = led.repo_root / "other-project"
    other = ledger.Ledger(repo_root=other_root, ledger_path=other_root / "ledger.json",
                          lock_path=other_root / "repo.lock", leases_path=led.leases_path)
    assert other.lock_path != led.lock_path
    assert other.leases_lock_path == led.leases_lock_path
    lease = {"agent": "hx-codex", "task_id": "t", "token": "token",
             "state": "compact-unknown",
             "requested_at": (context._now() - dt.timedelta(seconds=1)).isoformat()}
    led.mutate_leases(lambda data: data["sessions"].update(sid=lease))
    ledger._atomic_write_json(controller.guard_path, {"sid": {"tasks": {"t": {"count": 1}}}})
    context_loaded = threading.Event()
    release_context = threading.Event()
    other_attempting = threading.Event()
    other_loaded = threading.Event()
    original_load = led._load_leases
    original_other_load = other._load_leases

    def context_load():
        data = original_load()
        context_loaded.set()
        assert release_context.wait(3), "test must release the context writer"
        return data

    def other_load():
        other_loaded.set()
        return original_other_load()

    def write_other_project():
        other_attempting.set()
        other.mutate_leases(lambda data: data["sessions"].update(
            other_session={"agent": "other-worker", "state": "held"}))

    monkeypatch.setattr(led, "_load_leases", context_load)
    monkeypatch.setattr(other, "_load_leases", other_load)
    with ThreadPoolExecutor(max_workers=2) as pool:
        if operation == "finish":
            context_update = pool.submit(controller._finish, "sid", "token", "compact-unknown", True)
        else:
            context_update = pool.submit(controller.recover, "hx-codex")
        try:
            assert context_loaded.wait(3)
            other_update = pool.submit(write_other_project)
            assert other_attempting.wait(3)
            blocked_by_shared_lock = not other_loaded.wait(.2)
        finally:
            release_context.set()
        result = context_update.result(timeout=3)
        other_update.result(timeout=3)
    assert blocked_by_shared_lock, "the other project must wait for the context transaction"
    saved = json.loads(led.leases_path.read_text())
    assert saved["sessions"]["other_session"]["state"] == "held"
    if operation == "recover":
        assert result["action"] == "recovered"
        assert "sid" not in saved["sessions"]
    else:
        assert saved["sessions"]["sid"]["state"] == "compact-unknown"


def test_acknowledgement_survives_tui_hard_wrapping():
    """Live run: OpenCode wrapped 'hx-claude re-' / 'review' across lines in the pane."""
    pane = "  fc8c9369 hx-claude re-\n     review of branch feature/due-dates\n"
    assert context._has_acknowledgement(pane, "fc8c9369 hx-claude re-review of branch feature/due-dates")
    assert not context._has_acknowledgement(pane, "deadbeef hx-claude re-review of branch feature/due-dates")


def test_herdr_read_window_includes_long_wrapped_acknowledgement(monkeypatch):
    token = "compact-token"
    next_action = (
        "Continue the assigned task by checking every affected module and rerunning the focused "
        "and full test suites before reporting the verified result. " * 2
    )
    expected = f"{token} {next_action}"
    wrapped = [expected[index:index + 32] for index in range(0, len(expected), 32)]
    pane_lines = ["earlier pane output"] * 55 + wrapped
    requested = []

    def run(args, **kwargs):
        lines = int(args[args.index("--lines") + 1])
        requested.append(lines)
        return subprocess.CompletedProcess(args, 0, "\n".join(pane_lines[-lines:]), "")

    monkeypatch.setattr(host.subprocess, "run", run)
    reply = host.HerdrHost().read("hx-codex")

    assert requested[0] > 60
    assert context._has_acknowledgement(reply, expected)


def test_compaction_waits_for_the_post_send_settle(controller, monkeypatch):
    """Finding: a worker busy 20s must compact under compact_wait_seconds, not
    die compact-unknown at the 10s verification cap."""
    t = [0.0]
    monkeypatch.setattr(context.time, "monotonic", lambda: t[0])
    monkeypatch.setattr(context.time, "sleep", lambda s: t.__setitem__(0, t[0] + s))
    controller.policy["context"]["compact_wait_seconds"] = 300
    controller.policy["context"]["verification_timeout_seconds"] = 10

    def send_slash(member, command):
        controller.calls.append((member["name"], command))
        controller.agent["status"] = "working"
        return True
    monkeypatch.setattr(context, "_send_slash", send_slash)

    def info(name):
        if t[0] >= 20:
            controller.agent["status"] = "idle"
            _codex_drop(controller)
        return copy.deepcopy(controller.agent)
    monkeypatch.setattr(context, "agent_info", info)

    result = controller.compact("hx-codex")
    assert result["action"] == "compacted"
    assert t[0] < 300


def test_a_named_open_task_in_a_worktree_is_accepted_as_present(controller):
    """30 Dec: seats stand in the main checkout, so every proper worktree job was refused."""
    other = controller.ledger.repo_root / "other-worktree"
    other.mkdir()
    controller.ledger.update_task("t", worktree=str(other), files=[ledger._canonical_path(other / "owned.py")])
    controller.ledger.set_status("t", "assigned")
    controller.sample["utilisation"] = .8
    assert "present work" not in (controller.decide("hx-codex", task_id="t").get("reason") or "")
    unnamed = controller.decide("hx-codex")
    assert "present work" in unnamed["reason"] and "--task t" in unnamed["remedy"]
