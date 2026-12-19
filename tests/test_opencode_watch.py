"""Regular watch with a flying seat, real telemetry decoding and fake terminals."""
import datetime as dt
import json
import sqlite3
import subprocess
from types import SimpleNamespace

import pytest

from hx import checkpoint, context, context_watch, host, ledger, usage


IDLE = "  ┃\n  ┃\n  ┃  Build · DeepSeek V4.1 Flash 1214 OpenCode Go\n  ╹" + "▀" * 72 + "\n  project"
NAME = "dev-opencode"


@pytest.fixture
def seat(tmp_path, monkeypatch):
    root = tmp_path / "pane"
    (root / ".hx").mkdir(parents=True)
    state = tmp_path / "state"
    bindings = state / "hc-bindings"
    bindings.mkdir(parents=True)
    monkeypatch.setenv("HX_STATE_DIR", str(state))
    monkeypatch.setenv("HX_PROJECT_ROOT", str(root))
    monkeypatch.setenv("HX_COMPACT_GUARD_PATH", str(state / "guard.json"))
    monkeypatch.setenv("HX_HERDR_PREFIX", "dev-")
    db = tmp_path / "local.db"
    monkeypatch.setenv("HX_OPENCODE_DB", str(db))
    s = SimpleNamespace(ready={"t8w": 33}, screen=IDLE, complete=True, events=[], keys=[], reads=[],
                        now=dt.datetime(2026, 12, 19, 13, tzinfo=dt.timezone.utc), state=state,
                        led=ledger.Ledger(repo_root=root, ledger_path=root / ".hx" / "ledger.json",
                                          leases_path=state / "leases.json", lock_path=root / ".hx" / "lock"),
                        policy=usage.load_policy(), hc=host.HcHost("t1"))
    s.policy["context"]["compact_wait_seconds"] = 0
    assert s.policy["context"]["boundary_thresholds"]["opencode"] == .4
    s.raw = dict(address="t8w", state="live", status=dict(app="opencode", state="idle"),
                 labels=dict(team="dev", role="opencode", flying="1", held_by="dev-sol2", task="Q-123"),
                 created_ms=100, pid=10, turn=33, cwd=str(root))
    s.binding = bindings / "t8w.json"
    s.binding.write_text(json.dumps(dict(v=2, terminal="t8w", terminal_created_ms=100,
                                         provider="opencode", provider_pid=11, session_id="test-session")))
    monkeypatch.setattr(host, "_process_parents", lambda: {11: 10, 10: 1})
    monkeypatch.setattr(context, "_now", lambda: s.now)
    monkeypatch.setattr(host, "detect", lambda: s.hc)
    monkeypatch.setattr(host, "SLASH_ENTER_SETTLE_SECONDS", 0)
    monkeypatch.setattr(s.hc, "own", lambda: dict(name="dev-lead", address="t1", role="lead",
                                                  team="dev", kind="claude", created_ms=10))

    def publish(fraction, *, age=1, session="test-session"):
        model = s.policy["persistent_opencode_model"]
        limit = s.policy["context_limits"][model]
        data = dict(role="assistant", modelID=model, finish="stop",
                    tokens=dict(input=1000, cache=dict(read=round(limit * fraction) - 1000)))
        with sqlite3.connect(db) as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS message (session_id, time_created, data)")
            conn.execute("INSERT INTO message VALUES (?, ?, ?)",
                         (session, int((s.now.timestamp() - age) * 1000), json.dumps(data)))

    def fake_run(action, *args, **kwargs):
        if action == "ls":
            response = {"terminals": [{"address": "t8w"}]}
        else:
            assert args[0] == "t8w"
            if action == "get":
                response = s.raw
            elif action == "read":
                s.reads.append(int(args[-1]))
                response = {"complete": s.complete, "text": s.screen}
            else:
                assert action == "keys"
                s.keys.append("".join(args[1:]))
                if s.keys[-1] == "enter":
                    s.raw["turn"] += 1
                    s.now += dt.timedelta(seconds=3)
                    publish(.12)
                response = {}
        return subprocess.CompletedProcess([], 0, stdout=json.dumps(response))

    monkeypatch.setattr(s.hc, "_run", fake_run)
    s.publish = publish
    s.run = lambda: context_watch.watch_pass(s.ready, s.events.append, led=s.led, policy=s.policy)
    return s


@pytest.mark.parametrize("fraction", [.51, .80, .84])
def test_flying_seat_with_no_registered_work_uses_a_watch_checkpoint(seat, fraction):
    seat.publish(fraction)
    seat.run()
    assert seat.keys == ["/compact", "enter"]
    assert seat.reads == [24, 24, 12]
    assert seat.events == [dict(type="compacted", seat=NAME, turn=33, before=fraction, after=.12)]
    path = seat.led.repo_root / ".hx" / "watch-checkpoints" / (NAME + ".md")
    assert "session_id: test-session" in path.read_text()


def previous_work(seat, monkeypatch, tmp_path, *, dirty=True):
    work = tmp_path / "previous"
    work.mkdir()
    root = seat.led.repo_root
    def git(args, cwd):
        if args[0] == "rev-parse":
            return 0, str(root), ""
        if dirty and args[0] == "status" and cwd == root:
            return 0, "?? private-untracked-file\0", ""
        return 0, "", ""
    monkeypatch.setattr(checkpoint, "_run_git", git)
    seat.led.add_task("previous", "Closed work", NAME, ["owned"], base_commit="base",
                      worktree=str(work), jotarium="Q-100")
    seat.led.set_status("previous", "done")


@pytest.mark.parametrize("fraction", [.51, .80, .84])
def test_previous_closed_task_and_dirty_pane_remain_held_with_reason(seat, monkeypatch, tmp_path, fraction):
    previous_work(seat, monkeypatch, tmp_path)
    seat.publish(fraction)
    decision = context.Controller(seat.led, seat.policy).decide(NAME)
    assert decision["task_id"] == "previous"
    assert decision["reason"] == "pane repository contains uncheckpointed edits"
    assert decision["telemetry"]["utilisation"] == fraction
    for _ in range(2):
        seat.run()
    assert not seat.keys and not seat.reads
    assert not (seat.led.repo_root / ".hx" / "watch-checkpoints").exists()
    assert seat.events == [dict(type="context-held", seat=NAME, turn=33, stage="decision",
                                reason="pane-uncheckpointed", utilisation=fraction)]
    seat.raw["turn"] = 34
    seat.run()  # a stale ready observation cannot authorise this new turn
    assert len(seat.events) == 1
    seat.ready["t8w"] = 34
    seat.run()
    assert [event["turn"] for event in seat.events] == [33, 34]
    assert not seat.keys


def test_unreadable_worktree_omits_git_error_and_private_paths(seat, monkeypatch, tmp_path):
    previous_work(seat, monkeypatch, tmp_path)
    monkeypatch.setattr(checkpoint, "_run_git", lambda *_: (1, "", "private path and contents"))
    seat.publish(.84)
    seat.run()
    assert not seat.keys and not seat.reads
    assert seat.events == [dict(type="context-held", seat=NAME, turn=33, stage="decision",
                                reason="worktree-unverified", utilisation=.84)]


def test_invalid_checkpoint_stays_held_and_omits_validation_details(seat, monkeypatch, tmp_path):
    previous_work(seat, monkeypatch, tmp_path, dirty=False)
    monkeypatch.setattr(checkpoint, "validate_checkpoint", lambda *a, **k: {
        "ok": False, "errors": ["private path and contents"]})
    seat.publish(.84)
    seat.run()
    assert not seat.keys
    assert seat.events == [dict(type="context-held", seat=NAME, turn=33, stage="compaction",
                                reason="checkpoint-invalid", utilisation=.84)]
    assert not json.loads(seat.led.leases_path.read_text())["sessions"]
    seat.run()
    assert not seat.keys and seat.events[-1]["reason"] == "loop-guard"


@pytest.mark.parametrize("case", ["missing-binding", "stale", "busy", "draft", "partial", "guard",
                                  "lease", "other-session", "delivery", "interval", "below", "reset"])
def test_opencode_negatives_never_type_or_log_private_details(seat, case):
    seat.publish(.39 if case == "below" else .84, age=3700 if case == "stale" else 1,
                 session="other" if case == "other-session" else "test-session")
    if case == "missing-binding":
        seat.binding.write_text("{}")
    if case == "busy":
        seat.raw["status"]["state"] = "working"
    if case == "draft":
        seat.screen = IDLE.replace("┃\n", "┃ private-draft\n", 1)
    if case == "partial":
        seat.complete = False
    if case == "guard":
        (seat.state / "guard.json").write_text(json.dumps({
            "test-session": {"tasks": {"watch": {"count": 2}}}}))
    if case == "lease":
        seat.led.leases_path.write_text(json.dumps({"sessions": {
            "test-session": {"agent": NAME, "state": "compact-unknown"}}}))
    if case == "interval":
        (seat.state / "guard.json").write_text(json.dumps({
            "test-session": {"last_at": seat.now.isoformat()}}))
    if case == "delivery":
        assert seat.led.admit_delivery(NAME, "busy", "test-session")[0]
    if case == "reset":
        controller = context.Controller(seat.led, seat.policy)
        context.write_reset(controller.resets_path, NAME, "test-session", now=seat.now)
    seat.run()
    assert not seat.keys
    if case in {"busy", "below"}:
        assert not seat.reads and not seat.events
    else:
        event, = seat.events
        assert event["type"] == "context-held"
        assert event["reason"] == {
            "missing-binding": "session-unverified", "stale": "telemetry-unavailable",
            "draft": "composer-unverified", "partial": "composer-unverified",
            "guard": "loop-guard", "lease": "session-leased",
            "other-session": "telemetry-unavailable", "delivery": "delivery-in-flight",
            "interval": "minimum-interval", "reset": "reset-pending",
        }[case]
        assert "test-session" not in repr(event) and "private" not in repr(event)
