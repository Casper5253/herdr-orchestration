"""Regular watch with a local OpenCode builder pane, telemetry decoding and fake terminals."""
import datetime as dt
import json
import sqlite3
import subprocess
from types import SimpleNamespace

import pytest

from hx import checkpoint, context, context_watch, host, ledger, opencode_db, usage


IDLE = "  ┃\n  ┃\n  ┃  Build · DeepSeek V4.1 Flash 1214 OpenCode Go\n  ╹" + "▀" * 72 + "\n  project"
NAME = "dev-opencode1"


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
    shared_db = tmp_path / "local.db"
    monkeypatch.setenv("HX_OPENCODE_DB", str(shared_db))
    s = SimpleNamespace(ready={"t8w": 33}, screen=IDLE, complete=True, events=[], keys=[], reads=[], post=.12,
                        now=dt.datetime(2026, 12, 19, 13, tzinfo=dt.timezone.utc), state=state,
                        led=ledger.Ledger(repo_root=root, ledger_path=root / ".hx" / "ledger.json",
                                          leases_path=state / "leases.json", lock_path=root / ".hx" / "lock"),
                        policy=usage.load_policy(), hc=host.HcHost("t1"))
    s.policy["context"]["compact_wait_seconds"] = 0
    db = opencode_db.seat_db_path("opencode1", shared_db, policy=s.policy)
    db.parent.mkdir(parents=True, exist_ok=True)
    assert s.policy["context"]["boundary_thresholds"]["opencode"] == .4
    s.raw = dict(address="t8w", state="live", status=dict(app="opencode", state="idle"),
                 labels=dict(team="dev", role="opencode1", task="Q-123"),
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
        elif action == "connect":
            request = json.loads(kwargs["stdin_text"])
            assert request["method"] == "terminal.list"
            labels = request["params"].get("labels", {})
            rows = [dict(s.raw)] if all(
                s.raw["labels"].get(key) == value for key, value in labels.items()) else []
            response = {"jsonrpc": "2.0", "id": request["id"], "result": {"terminals": rows}}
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
                    if s.post is not None:
                        publish(s.post)
                response = {}
        return subprocess.CompletedProcess([], 0, stdout=json.dumps(response))

    monkeypatch.setattr(s.hc, "_run", fake_run)
    s.publish = publish
    s.run = lambda: context_watch.watch_pass(s.ready, s.events.append, led=s.led, policy=s.policy)
    return s


@pytest.mark.parametrize("fraction", [.51, .80, .84])
def test_opencode_builder_with_no_registered_work_uses_a_watch_checkpoint(seat, fraction):
    seat.publish(fraction)
    seat.run()
    assert seat.keys == ["/compact", "enter"]
    assert seat.reads == [24, 24, 12]
    assert seat.events == [dict(type="compacted", seat=NAME, turn=33, before=fraction, after=.12)]
    path = seat.led.repo_root / ".hx" / "watch-checkpoints" / (NAME + ".md")
    assert "session_id: test-session" in path.read_text()


def unknown_at_1903(seat):
    seat.now = dt.datetime.fromisoformat("2026-12-19T19:03:37+01:00")
    seat.raw["turn"] = seat.ready["t8w"] = 40
    seat.post = None
    seat.publish(.43519)
    seat.run()
    assert seat.keys == ["/compact", "enter"]
    assert seat.events[-1]["type"] == "compact-unknown"
    assert seat.led.get_session(NAME)["state"] == "compact-unknown"
    seat.keys.clear()
    seat.now = dt.datetime.fromisoformat("2026-12-19T19:04:11+01:00")
    seat.raw["turn"] = seat.ready["t8w"] = 42


def test_late_idle_1904_releases_only_the_watch_request_once(seat):
    unknown_at_1903(seat)
    guard = seat.state / "guard.json"
    before = guard.read_bytes()
    assert json.loads(before)["test-session"]["tasks"]["watch"]["failed"] is True
    pending = seat.led.repo_root / ".hx" / "outbox" / "dev__sol1" / "pending.json"
    pending.parent.mkdir(parents=True)
    payload = b'{"id":"pending","target":"dev-opencode1","state":"pending","body":"Q-2148"}'
    pending.write_bytes(payload)
    other = {"state": "held", "agent": "dev-sol1"}
    seat.led.mutate_leases(lambda data: data["sessions"].update(unrelated=other))
    seat.publish(.057674)
    seat.run()
    assert seat.led._load_leases()["sessions"] == {"unrelated": other}
    seat.now = dt.datetime.fromisoformat("2026-12-19T19:05:32+01:00")
    seat.run()
    assert seat.events == [
        dict(type="compact-unknown", seat=NAME, turn=40, before=.43519,
             reason="completion-unverified", disposition="held"),
        dict(type="context-recovered", seat=NAME, turn=42, before=.43519, after=.057674,
             reason="late-lower-telemetry", disposition="released"),
    ]
    seat.now += dt.timedelta(minutes=21)
    seat.publish(.80)
    seat.run()
    assert seat.events[-1]["reason"] == "loop-guard"
    assert pending.read_bytes() == payload
    assert guard.read_bytes() == before
    assert not seat.keys


@pytest.mark.parametrize("case", [
    "same", "higher", "before-request", "at-request", "future", "other-session",
    "generation", "pid", "replacement", "unbound", "busy", "draft", "partial", "stale-turn",
    "new-token", "missing-token", "wrong-phase", "other-source", "other-agent", "no-before",
    "duplicate-token", "other-operation", "same-terminal", "reset", "delivery", "new-guard",
    "missing-guard", "missing-count",
])
def test_late_drop_requires_the_exact_idle_watch_operation(seat, case):
    unknown_at_1903(seat)
    if case == "stale":
        seat.now += dt.timedelta(hours=2)
    seat.publish({"same": .43519, "higher": .52}.get(case, .057674),
                 age={"before-request": 34.5, "at-request": 34, "stale": 3700, "future": -2}.get(case, 1),
                 session="other" if case == "other-session" else "test-session")
    if case == "generation":
        seat.raw["created_ms"] += 1
        binding = json.loads(seat.binding.read_text())
        seat.binding.write_text(json.dumps(dict(binding, terminal_created_ms=seat.raw["created_ms"])))
    if case == "pid":
        seat.raw["pid"] = 11
    if case == "replacement":
        binding = json.loads(seat.binding.read_text())
        seat.binding.write_text(json.dumps(dict(binding, session_id="replacement")))
        seat.publish(.05, session="replacement")
    if case == "unbound":
        seat.binding.write_text("{}")
    if case == "busy":
        seat.raw["status"]["state"] = "working"
    if case == "draft":
        seat.screen = IDLE.replace("┃\n", "┃ private-draft\n", 1)
    if case == "partial":
        seat.complete = False
    if case == "stale-turn":
        seat.raw["turn"] += 1
    if case == "delivery":
        assert seat.led.admit_delivery(NAME, "other", "test-session", control=True)[0]
    if case in ("new-guard", "missing-guard", "missing-count"):
        path = seat.state / "guard.json"
        guards = json.loads(path.read_text())
        if case == "missing-count":
            del guards["test-session"]["tasks"]["watch"]["count"]
        else:
            guards["test-session"]["last_at"] = seat.now.isoformat()
        path.write_text(json.dumps({} if case == "missing-guard" else guards))

    def change(data):
        sessions = data["sessions"]
        row = sessions["test-session"]
        row.update({
            "new-token": {"token": "private-new-token"}, "missing-token": {"token": ""},
            "wrong-phase": {"phase": "requested"}, "other-source": {"source": "quick"},
            "other-agent": {"agent": "dev-sol1"}, "no-before": {"before_utilisation": None},
        }.get(case, {}))
        if case == "duplicate-token":
            sessions["other"] = dict(row, agent="dev-sol1", address="t9")
        if case == "other-operation":
            sessions["other"] = dict(row, token="another", address="t9")
        if case == "same-terminal":
            sessions["other"] = dict(row, token="another", agent="dev-sol1")
        if case == "reset":
            sessions["reset:" + NAME] = {"agent": NAME, "state": "reset-unknown"}

    seat.led.mutate_leases(change)
    before = seat.led._load_leases()
    seat.run()
    assert before == seat.led._load_leases()
    assert not seat.keys
    assert all(e["type"] in ("compact-unknown", "context-held") for e in seat.events)
    assert "private" not in repr(seat.events) and "test-session" not in repr(seat.events)


def test_idle_old_measurement_still_proves_the_drop(seat):
    unknown_at_1903(seat)
    seat.now += dt.timedelta(hours=2)
    seat.publish(.057674, age=3700)
    seat.run()
    assert seat.led.get_session(NAME) is None


def test_watch_source_alone_does_not_prove_ownership(seat):
    seat.post = None
    seat.publish(.43519)
    result = context.Controller(seat.led, seat.policy).compact_watch(NAME)
    assert result["action"] == "compact-unknown"
    held = seat.led.get_session(NAME)
    assert held["source"] == "watch"
    seat.keys.clear()
    seat.ready["t8w"] = seat.raw["turn"]
    seat.publish(.057674)
    seat.run()
    assert seat.led.get_session(NAME) == held
    assert not seat.keys


def test_a_manual_drop_after_unconfirmed_keys_cannot_clear_a_watch_hold(seat, monkeypatch):
    def uncertain(member, command):
        seat.keys.extend([command, "enter"])
        return False

    monkeypatch.setattr(context, "_send_slash", uncertain)
    unknown_at_1903(seat)
    seat.publish(.057674)
    seat.run()
    assert seat.led.get_session(NAME)["state"] == "compact-unknown"
    assert seat.events[0]["reason"] == "command-unverified"
    assert not seat.keys


def test_unexpected_provider_error_is_redacted_and_remains_held(seat, monkeypatch):
    def fail(*args):
        raise RuntimeError("private path, token and provider output")

    monkeypatch.setattr(context, "_send_slash", fail)
    seat.publish(.43519)
    seat.run()
    assert seat.events == [dict(type="compact-unknown", seat=NAME, turn=33, before=.43519,
                                reason="other", disposition="held")]
    seat.now += dt.timedelta(seconds=10)
    seat.publish(.057674)
    seat.run()
    assert seat.led.get_session(NAME)["state"] == "compact-unknown"
    assert not seat.keys


@pytest.mark.parametrize("change", ["operation", "owner", "turn", "busy"])
def test_late_proof_rechecks_both_identities_and_operation_after_the_composer_read(
        seat, monkeypatch, change):
    unknown_at_1903(seat)
    seat.publish(.057674)
    read = seat.hc.read_address
    changed = False

    def race(*args, **kwargs):
        nonlocal changed
        frame = read(*args, **kwargs)
        changed = True
        if change == "operation":
            seat.led.mutate_leases(lambda data: data["sessions"]["test-session"].update(token="replacement"))
        elif change == "owner":
            monkeypatch.setattr(seat.hc, "own", lambda: None)
        elif change == "turn":
            seat.raw["turn"] += 1
        else:
            seat.raw["status"]["state"] = "working"
        return frame

    monkeypatch.setattr(seat.hc, "read_address", race)
    seat.run()
    assert changed
    assert seat.led.get_session(NAME)["state"] == "compact-unknown"
    assert not seat.keys


def previous_work(seat, monkeypatch, tmp_path, *, dirty=True):
    work = tmp_path / "previous"
    work.mkdir()
    root = seat.led.repo_root
    def git(args, cwd):
        if args[0] == "rev-parse":
            return 0, str(root), ""
        if dirty and args[0] == "status" and cwd == work:
            return 0, "?? private-untracked-file\0", ""
        return 0, "", ""
    monkeypatch.setattr(checkpoint, "_run_git", git)
    seat.led.add_task("previous", "Closed work", NAME, ["owned"], base_commit="base",
                      worktree=str(work), jotarium="Q-100")
    seat.led.set_status("previous", "done")


def test_watch_request_on_a_registered_task_keeps_the_task_guard(seat, monkeypatch, tmp_path):
    previous_work(seat, monkeypatch, tmp_path, dirty=False)
    path = tmp_path / "checkpoint.md"
    path.write_text("## Decisions\nProceed\n## Exact errors\nNone\n## Next action\nCheck results\n")
    monkeypatch.setattr(checkpoint, "validate_checkpoint", lambda *a, **k: {
        "ok": True, "checkpoint": str(path)})
    unknown_at_1903(seat)
    guard = seat.state / "guard.json"
    before = guard.read_bytes()
    assert json.loads(before)["test-session"]["tasks"]["previous"]["failed"] is True
    seat.publish(.057674)
    seat.run()
    assert seat.led.get_session(NAME) is None
    assert guard.read_bytes() == before
    assert not seat.keys


@pytest.mark.parametrize("fraction", [.51, .80, .84])
def test_previous_closed_task_with_unsaved_edits_remains_held_with_reason(seat, monkeypatch, tmp_path, fraction):
    previous_work(seat, monkeypatch, tmp_path)
    seat.publish(fraction)
    decision = context.Controller(seat.led, seat.policy).decide(NAME)
    assert decision["task_id"] == "previous"
    assert decision["reason"] == "worktree contains edits outside checkpoint task ownership"
    assert decision["telemetry"]["utilisation"] == fraction
    for _ in range(2):
        seat.run()
    assert not seat.keys and not seat.reads
    assert not (seat.led.repo_root / ".hx" / "watch-checkpoints").exists()
    assert seat.events == [dict(type="context-held", seat=NAME, turn=33, stage="decision",
                                reason="worktree-ownership", utilisation=fraction)]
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
    assert not seat.keys and seat.events[-1]["reason"] == "checkpoint-invalid"


@pytest.mark.parametrize("case", ["missing-binding", "busy", "draft", "partial", "guard",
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
