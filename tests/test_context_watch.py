"""A stall-watch pass from the two real roles, with synthetic seats and isolated leases."""
from __future__ import annotations

import json
import subprocess
from types import SimpleNamespace

import pytest

from hx import context, context_watch, host, ledger

_REAL_SLASH = context._send_slash
_REAL_TELEMETRY = context.telemetry


def member(role, address, kind="codex"):
    return dict(name="dev-" + role, team="dev", role=role, kind=kind,
                address=address, session_id=role + "-sid", turn=8, created_ms=100,
                status="done", cwd=".")


@pytest.fixture
def watch(tmp_path, monkeypatch):
    monkeypatch.setenv("HX_HERDR_PREFIX", "dev-")
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path))
    led = ledger.Ledger(repo_root=tmp_path, ledger_path=tmp_path / "ledger.json",
                        leases_path=tmp_path / "leases.json", lock_path=tmp_path / "lock")
    policy = {"lead_role": "lead", "context": {
        "lead_peer": "sol-orch", "boundary_thresholds": {"codex": .60, "claude": .60},
        "compact_wait_seconds": 0, "min_interval_min": 20}}
    seats = {m["name"]: m for m in [member("lead", "t1", "claude"), member("sol-orch", "t2"),
                                     member("sol2", "t3"), member("astra-deep", "t4")]}
    path = tmp_path / ".hx" / "checkpoints" / "lead.md"
    path.parent.mkdir(parents=True)
    path.write_text("Live: release\nSeats: assigned\nIn flight:\nValidate build", encoding="utf-8")
    s = SimpleNamespace(led=led, policy=policy, seats=seats, path=path, events=[], keys=[],
                        caller="dev-lead", post=.14, complete=True, on_read=lambda: None,
                        screens={"t1": "─────────\n❯ \n─────────\n   ready",
                                 "t2": "› Ask Codex to do anything\n gpt-6",
                                 "t3": "› \ngpt-6", "t4": "› \ngpt-6"},
                        levels={"lead-sid": .71, "sol-orch-sid": .65, "sol2-sid": .93, "astra-deep-sid": .2})

    def sample(sid):
        return {"session_id": sid, "utilisation": s.levels[sid],
                "sampled_at": context._now().isoformat()}

    def read(address, lines):
        s.on_read()
        return host.ReadText(s.screens[address], complete=s.complete)

    def send(target, command):
        assert target["status"] in context.READY
        assert command == "/compact"
        if target["role"] != "lead":
            text = (tmp_path / ".hx" / "watch-checkpoints" / (target["name"] + ".md")).read_text()
            assert target["session_id"] in text
        s.keys.append(target["address"])
        if s.post is not None:
            s.levels[target["session_id"]] = s.post
        return True

    monkeypatch.setattr(context, "_codex_model_status", lambda *args: {})
    monkeypatch.setattr(context, "_lead_telemetry", lambda sid, policy: sample(sid))
    monkeypatch.setattr(context, "telemetry", lambda agent, policy: sample(agent["session_id"]))
    monkeypatch.setattr(context, "_send_slash", send)
    s.hc = SimpleNamespace(own=lambda: dict(seats[s.caller]), team=lambda prefix: seats,
                           info=lambda name: dict(seats[name]), read_address=read)
    s.run = lambda peer=False: context_watch.watch_pass(
        {"t1": 8, "t2": 8, "t3": 8, "t4": 8}, s.events.append, peer_lead=peer,
        detected=s.hc, led=led, policy=policy)
    return s


def test_one_pass_covers_sol_orch_and_sol2_and_only_logs_confirmed_numbers(watch):
    watch.seats["dev-sol2"]["status"] = "idle"
    watch.run()
    assert watch.keys == ["t2", "t3"]
    assert watch.events == [
        dict(type="compacted", seat="dev-sol-orch", turn=8, before=.65, after=.14),
        dict(type="compacted", seat="dev-sol2", turn=8, before=.93, after=.14)]
    watch.levels.update({"sol-orch-sid": .9, "sol2-sid": .9})
    watch.run()
    assert watch.keys == ["t2", "t3"]


def test_only_sol_orch_compacts_the_idle_lead_and_reconciles_pending(watch):
    watch.caller = "dev-sol-orch"
    watch.run(peer=True)
    assert watch.keys == ["t1"]
    assert watch.events == [dict(type="compacted", seat="dev-lead", turn=8, before=.71, after=.14)]
    assert json.loads((watch.path.parents[2] / "lead-recovery.json").read_text()) == {}
    watch.levels["lead-sid"] = .9
    watch.run(peer=True)
    assert watch.keys == ["t1"]


@pytest.mark.parametrize("role,peer", [("lead", True), ("sol2", False), ("sol2", True),
                                        ("astra-deep", True), ("sol-orch", False)])
def test_wrong_owner_never_gets_keys(watch, role, peer):
    watch.caller = "dev-" + role
    watch.run(peer)
    assert not watch.keys


@pytest.mark.parametrize("field,value", [("status", "working"), ("turn", 9),
                                         ("address", "t99"), ("created_ms", 101),
                                         ("session_id", "sol2-sid"), ("team", "other")])
def test_recheck_at_dispatch_catches_changes(watch, field, value):
    watch.levels["sol2-sid"] = .1
    watch.on_read = lambda: watch.seats["dev-sol-orch"].update({field: value})
    watch.run()
    assert not watch.keys


@pytest.mark.parametrize("screen", ["› draft\ngpt-6", "› \ngpt-6\nprompt", "unknown",
                                    "Queued follow-up inputs\n› \ngpt-6", "esc to interrupt\n› \ngpt-6"])
def test_draft_popup_and_working_footer_are_held(watch, screen):
    watch.seats["dev-sol2"]["status"] = "working"
    watch.screens["t2"] = screen
    watch.run()
    assert not watch.keys and not watch.events


def test_incomplete_screen_does_not_spend_the_watch_budget(watch):
    watch.complete = False
    watch.run()
    assert not watch.keys
    watch.complete = True
    watch.run()
    assert watch.keys == ["t2", "t3"]


@pytest.mark.parametrize("problem", ["busy", "draft", "missing", "rewrite", "switched owner"])
def test_lead_peer_requires_unchanged_handoff_and_ready_composer(watch, problem):
    watch.caller = "dev-sol-orch"
    if problem == "busy":
        watch.seats["dev-lead"]["status"] = "working"
    elif problem == "draft":
        watch.screens["t1"] = "─────────\n❯ typed\n─────────"
    elif problem == "missing":
        watch.path.write_text("Live: only", encoding="utf-8")
    elif problem == "rewrite":
        watch.on_read = lambda: watch.path.write_text("Live: new\nSeats: changed\nIn flight: testing")
    else:
        watch.on_read = lambda: setattr(watch, "caller", "dev-sol2")
    watch.run(peer=True)
    assert not watch.keys


def test_unproven_completion_is_held_without_redispatch_or_sensitive_log(watch):
    watch.post = None
    watch.levels["sol2-sid"] = .1
    watch.run()
    watch.run()
    assert watch.keys == ["t2"]
    assert watch.events == [dict(type="compact-unknown", seat="dev-sol-orch", turn=8, before=.65)]
    assert json.loads(watch.led.leases_path.read_text())["sessions"]["sol-orch-sid"]["state"] == "compact-unknown"


@pytest.mark.parametrize("role,change", [("lead", "handoff"), ("lead", "pending"),
                                         ("sol-orch", "handoff"), ("sol-orch", "turn")])
def test_changes_after_reservation_cannot_dispatch(watch, role, change):
    watch.levels["sol2-sid"] = .1
    peer = role == "lead"
    if peer:
        watch.caller = "dev-sol-orch"
    root = watch.led.repo_root
    seat = "dev-" + role
    checkpoint = watch.path if peer else root / ".hx" / "watch-checkpoints" / (seat + ".md")

    def race():
        if not watch.led.leases_path.exists():
            return
        sessions = json.loads(watch.led.leases_path.read_text())["sessions"]
        if not sessions:
            return
        if change == "handoff":
            checkpoint.write_text("changed")
        elif change == "pending":
            (root / "lead-recovery.json").write_text("{}")
        else:
            watch.seats[seat]["turn"] += 1

    watch.on_read = race
    watch.run(peer=peer)
    assert not watch.keys
    assert json.loads(watch.led.leases_path.read_text())["sessions"] == {}


def test_only_a_complete_structured_lead_handoff_can_dispatch(watch):
    watch.caller = "dev-sol-orch"
    watch.path.write_text("## Objective\nPlace the release")
    watch.run(peer=True)
    assert not watch.keys
    context.write_lead_checkpoint(watch.led, owner="dev-lead", status="active",
                                  objective="Place the release", decisions="Ready",
                                  errors="None", tests="Passed", next_action="Verify", references="Plan")
    watch.run(peer=True)
    assert watch.keys == ["t1"]


def test_malformed_handoff_cannot_borrow_the_next_heading(watch):
    watch.caller = "dev-sol-orch"
    watch.path.write_text("Live: release\nSeats: assigned\nIn flight:\nCreator: do later")
    watch.run(peer=True)
    assert not watch.keys


def test_active_work_below_pressure_is_retained(watch):
    watch.levels["sol2-sid"] = .1
    watch.led.add_task("existing", "Ongoing", "dev-sol-orch", ["owned.py"], base_commit="base")
    watch.run()
    assert not watch.keys
    assert not (watch.led.repo_root / ".hx" / "watch-checkpoints").exists()


@pytest.mark.parametrize("peer", [False, True])
def test_native_keys_and_fresh_provider_evidence(watch, monkeypatch, peer):
    """Keep the real slash transport, replacing only the terminal process."""
    watch.levels["sol2-sid"] = .1
    addr, target = ("t1", "dev-lead") if peer else ("t2", "dev-sol-orch")
    if peer:
        watch.caller = "dev-sol-orch"
    transport = host.HcHost()
    keys = []

    def fake_run(action, terminal, *args, **kwargs):
        assert terminal == addr
        response = {}
        if action == "keys":
            keys.append("".join(args))
            if keys[-1] == "enter":
                watch.seats[target]["turn"] += 1
                watch.levels[watch.seats[target]["session_id"]] = .12
        elif action == "get":
            response = {"status": {"state": "done"}}
        elif action == "read":
            prompt = "/compact" if keys == ["/compact"] else ""
            response = {"complete": True, "text": "› " + prompt + "\ngpt-6"}
        else:
            pytest.fail("unexpected transport")
        return subprocess.CompletedProcess([], 0, stdout=json.dumps(response))

    monkeypatch.setattr(transport, "_run", fake_run)
    monkeypatch.setattr(context, "_detect", lambda: transport)
    monkeypatch.setattr(context, "_send_slash", _REAL_SLASH)
    monkeypatch.setattr(host, "SLASH_ENTER_SETTLE_SECONDS", 0)
    watch.run(peer=peer)
    assert keys == ["/compact", "enter"]
    assert watch.events[0]["after"] == .12


@pytest.fixture
def foreground(watch, monkeypatch):
    """Same foreground process across passes, including turns with no idle seats."""
    watch.caller = "dev-sol-orch"
    watch.current = True
    watch.ready = {"t1": 8}
    watch.sleeps = []
    watch.on_sleep = lambda: None
    watch.lock = watch.led.repo_root / "peer.lock"
    monkeypatch.setattr(host, "detect", lambda: watch.hc)
    monkeypatch.setattr(context_watch.usage, "load_policy", lambda: watch.policy)
    monkeypatch.setattr(ledger, "default_ledger", lambda: watch.led)

    def sleep(seconds):
        watch.sleeps.append(seconds)
        assert len(watch.sleeps) <= 3
        watch.on_sleep()

    monkeypatch.setattr(context_watch, "time", SimpleNamespace(
        sleep=sleep, monotonic=lambda: sum(watch.sleeps)), raising=False)
    watch.launch = lambda minutes=0, **options: context_watch.run_peer(
        lambda: watch.ready, watch.events.append, lock_path=watch.lock,
        runtime_current=lambda: watch.current, interval=20, heartbeat_min=minutes, **options)
    return watch


def test_foreground_verifies_before_and_after_startup_then_dispatches_once(foreground):
    w = foreground
    w.on_sleep = lambda: assert_no_input(w)
    assert w.launch() == 0
    assert w.sleeps == [5]
    assert w.keys == ["t1"]
    assert [e["type"] for e in w.events] == ["context-active", "compacted", "heartbeat"]


def assert_no_input(w):
    assert not w.keys and not w.led.leases_path.exists()


@pytest.mark.parametrize("stage", ["startup", "empty", "reservation"])
def test_parent_exit_disables_peer_without_keys_or_unknown_hold(foreground, stage):
    w = foreground

    def detach():
        raise host.IdentityError("private terminal information")

    def lose_parent():
        if stage == "startup" or stage == "empty" and len(w.sleeps) == 2:
            w.hc.own = detach

    w.on_sleep = lose_parent
    if stage == "empty":
        w.ready = {}
    if stage == "reservation":
        def detach_on_final_read():
            if w.led.leases_path.exists():
                w.hc.own = detach
        w.on_read = detach_on_final_read
    assert w.launch(minutes=1) != 0
    assert not w.keys
    assert w.events[-1]["type"] == "context-inactive"
    assert w.events[-1]["reason"] == "owner-unverified"
    assert "private" not in str(w.events)
    if w.led.leases_path.exists():
        assert not json.loads(w.led.leases_path.read_text())["sessions"]


@pytest.mark.parametrize("change", ["role", "generation", "runtime", "during-reservation"])
def test_identity_and_runtime_are_pinned_to_the_foreground_launch(foreground, change):
    w = foreground

    def change_binding():
        if change == "role":
            w.caller = "dev-astra-deep"
        elif change == "generation":
            w.seats[w.caller]["created_ms"] += 1
        elif change == "runtime":
            w.current = False

    w.on_sleep = change_binding
    if change == "during-reservation":
        def switch_runtime():
            if w.led.leases_path.exists():
                w.current = False
        w.on_read = switch_runtime
    assert w.launch() != 0
    assert not w.keys
    assert w.events[-1]["reason"] == ("owner-changed" if change in ("role", "generation")
                                      else "runtime-changed")
    if w.led.leases_path.exists():
        assert not json.loads(w.led.leases_path.read_text())["sessions"]


def test_duplicate_peer_refused_until_process_lock_released(foreground):
    w = foreground
    with ledger._recovery_guard(w.lock) as acquired:
        assert acquired
        assert w.launch() != 0
        assert w.events[-1]["reason"] == "peer-already-running"
        assert_no_input(w)
    assert w.launch() == 0
    assert w.keys == ["t1"]


def test_activation_restarts_under_one_guard_with_original_deadline(foreground):
    w = foreground
    w.ready = {}
    starts = []

    def activate():
        if len(w.sleeps) >= 2:
            w.current = False

    def restart():
        with ledger._recovery_guard(w.lock) as acquired:
            assert not acquired, "the lock must span the runtime handoff"
        starts.append(sum(w.sleeps))
        w.current = True
        w.ready = {"t1": 8}
        return context_watch._peer_session

    w.on_sleep = activate
    assert w.launch(minutes=.6, restart=restart) == 0
    assert starts == [25, 45]
    assert w.sleeps == [5, 20, 20]
    assert w.keys == ["t1"]
    assert w.events[-1]["type"] == "heartbeat"


def test_restart_cannot_repin_owner_or_retry_ancestry_failure(foreground):
    w = foreground
    w.on_sleep = lambda: setattr(w, "current", False)
    starts = []

    def restart():
        starts.append(True)
        w.current = True
        w.seats[w.caller]["created_ms"] += 1
        return context_watch._peer_session

    assert w.launch(restart=restart) != 0
    assert starts == [True] and not w.keys
    assert w.events[-1]["reason"] == "owner-changed"


def test_runtime_change_during_reservation_drops_stale_turn_before_restart(foreground):
    w = foreground

    def activate():
        if w.led.leases_path.exists():
            w.current = False

    def restart():
        assert not json.loads(w.led.leases_path.read_text())["sessions"]
        w.current = True
        w.ready = {}
        return context_watch._peer_session

    w.on_read = activate
    assert w.launch(restart=restart) == 0
    assert not w.keys and w.events[-1]["type"] == "heartbeat"


def test_parent_loss_takes_priority_over_pending_restart(foreground):
    w = foreground
    own = w.hc.own

    def detach():
        raise host.IdentityError("no parent")

    def activate():
        w.hc.own = detach
        w.current = False
        return own()

    w.on_read = lambda: setattr(w.hc, "own", activate)
    assert w.launch(restart=lambda: pytest.fail("lost identity cannot restart")) != 0
    assert not w.keys and w.events[-1]["reason"] == "owner-unverified"


def test_target_must_still_be_idle_after_final_owner_verification(foreground):
    w = foreground
    own = w.hc.own

    def race():
        if w.led.leases_path.exists():
            w.seats["dev-lead"]["status"] = "working"
        return own()

    w.hc.own = race
    assert w.launch() == 0
    assert not w.keys
    assert json.loads(w.led.leases_path.read_text())["sessions"] == {}


def test_one_missing_ancestry_read_invalidates_the_launch(foreground):
    w = foreground
    own = w.hc.own

    def stale():
        if w.led.leases_path.exists():
            w.hc.own = own
            raise host.IdentityError("interrupted check")
        return own()

    w.hc.own = stale
    assert w.launch() != 0
    assert w.events[-1]["reason"] == "owner-unverified"
    assert not w.keys


def test_default_late_read_budget_covers_one_minute_without_resending(watch, monkeypatch):
    watch.policy["context"].pop("compact_wait_seconds")
    watch.levels["sol2-sid"] = .1
    delays = []

    def uncertain(member, command):
        watch.keys.append(member["address"])
        return False

    def delay(seconds):
        delays.append(seconds)
        assert len(delays) <= 3
        if sum(delays) == 60:
            watch.seats["dev-sol-orch"]["turn"] += 1
            watch.levels["sol-orch-sid"] = .23

    monkeypatch.setattr(context, "_send_slash", uncertain)
    monkeypatch.setattr(context, "time", SimpleNamespace(monotonic=lambda: sum(delays), sleep=delay))
    watch.run()
    assert watch.keys == ["t2"] and delays == [5, 15, 40]
    assert watch.events[0]["after"] == .23 and watch.events[0]["proof"] == "delayed"


@pytest.mark.parametrize("peer", [False, True])
@pytest.mark.parametrize("receipt", [False, True])
def test_watch_logs_delayed_proof_under_original_reservation(watch, monkeypatch, peer, receipt):
    """The host can settle before it reports a turn or publishes the new count."""
    watch.policy["context"]["watch_recheck_seconds"] = 5
    watch.levels["sol2-sid"] = .1
    role, address, before = ("lead", "t1", .71) if peer else ("sol-orch", "t2", .65)
    if peer:
        watch.caller = "dev-sol-orch"
    sid = role + "-sid"

    def send(target, command):
        assert command == "/compact"
        watch.keys.append(target["address"])
        return receipt

    def delay(seconds):
        assert seconds == 5
        lease = json.loads(watch.led.leases_path.read_text())["sessions"][sid]
        assert lease["phase"] == "requested" and lease["state"] == "compacting"
        watch.seats["dev-" + role]["turn"] += 1
        watch.levels[sid] = .23

    monkeypatch.setattr(context, "_send_slash", send)
    monkeypatch.setattr(context, "time", SimpleNamespace(monotonic=lambda: 0, sleep=delay))
    watch.run(peer)
    assert watch.keys == [address]
    assert watch.events == [dict(type="compacted", seat="dev-" + role, turn=8,
                                 before=before, after=.23, proof="delayed")]
    assert json.loads(watch.led.leases_path.read_text())["sessions"] == {}


@pytest.mark.parametrize("issue", ["stale", "other-session", "busy", "no-drop", "no-start"])
def test_delayed_sample_never_overrides_an_unproven_outcome(watch, monkeypatch, issue):
    watch.policy["context"]["watch_recheck_seconds"] = 5
    watch.levels["sol2-sid"] = .1
    watch.post = None
    old = context._now().isoformat()
    delays = []
    if issue == "no-start":
        def uncertain(member, command):
            watch.keys.append(member["address"])
            return False
        monkeypatch.setattr(context, "_send_slash", uncertain)

    def delay(seconds):
        delays.append(seconds)
        assert len(delays) == 1
        watch.levels["sol-orch-sid"] = .65 if issue == "no-drop" else .23
        if issue == "other-session":
            watch.seats["dev-sol-orch"]["session_id"] = "sol2-sid"
        if issue == "busy":
            watch.seats["dev-sol-orch"]["status"] = "working"
        if issue == "stale":
            monkeypatch.setattr(context, "telemetry", lambda *args: dict(
                session_id="sol-orch-sid", utilisation=.23, sampled_at=old))

    monkeypatch.setattr(context, "time", SimpleNamespace(monotonic=lambda: 0, sleep=delay))
    watch.run()
    assert watch.keys == ["t2"] and delays == [5]
    assert watch.events == [dict(type="compact-unknown", seat="dev-sol-orch", turn=8, before=.65)]
    lease = json.loads(watch.led.leases_path.read_text())["sessions"]["sol-orch-sid"]
    assert lease["state"] == "compact-unknown"


@pytest.mark.parametrize("case", ["resumed", "same-turn", "old-marker", "wrong-directory",
                                  "changed-after-drop"])
def test_codex_provider_proof_is_distinct_from_permission_to_resume_dispatch(
        watch, monkeypatch, tmp_path, case):
    """A later Codex count can appear only after work resumes. Keep busy seats held."""
    watch.policy["context"]["watch_recheck_seconds"] = 5
    watch.seats["dev-sol2"]["status"] = "working"
    watch.seats["dev-sol-orch"]["cwd"] = str(tmp_path)
    monkeypatch.setenv("HX_CODEX_SESSIONS_DIR", str(tmp_path))
    monkeypatch.setattr(context, "telemetry", _REAL_TELEMETRY)
    before = context._now().isoformat()
    path = tmp_path / "rollout-sol-orch-sid.jsonl"

    def count(value):
        return dict(type="event_msg", timestamp=context._now().isoformat(), payload=dict(
            type="token_count", info=dict(model_context_window=1000,
                                          last_token_usage=dict(input_tokens=value))))

    meta = dict(type="session_meta", payload=dict(id="sol-orch-sid", cwd=str(tmp_path)))
    path.write_text("\n".join(map(json.dumps, [meta, count(665)])))

    def send(member, command):
        watch.keys.append(member["address"])
        if case == "changed-after-drop":
            publish()
            return True
        return False

    def publish():
        if case != "same-turn":
            watch.seats["dev-sol-orch"]["status"] = "working"
        stamp = before if case == "old-marker" else context._now().isoformat()
        if case == "wrong-directory":
            meta["payload"]["cwd"] = str(tmp_path / "other")
        records = [meta, dict(type="compacted", timestamp=stamp, payload={}), count(230)]
        path.write_text("\n".join(map(json.dumps, records)))

    def delay(seconds):
        if case == "changed-after-drop":
            watch.seats["dev-sol-orch"]["session_id"] = "other"
        else:
            publish()

    monkeypatch.setattr(context, "_send_slash", send)
    monkeypatch.setattr(context, "time", SimpleNamespace(monotonic=lambda: 0, sleep=delay))
    watch.run()
    assert watch.keys == ["t2"]
    held = json.loads(watch.led.leases_path.read_text())["sessions"].get("sol-orch-sid")
    if case == "same-turn":
        assert held is None
    else:
        assert held["state"] == "compact-unknown"
    event, = watch.events
    if case in ("resumed", "same-turn"):
        assert event["type"] == "compacted" and event["after"] == .23 and event["before"] == .665
        assert event.get("hold") == ("compact-unknown" if case == "resumed" else None)
    else:
        assert event["type"] == "compact-unknown" and "after" not in event
