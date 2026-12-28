"""Offline replays of the Dec 23 upward handoffs and stuck Devin seats."""
import datetime as dt
from types import SimpleNamespace

import pytest

from hx import context, context_watch, host, ledger, say, team_watch, usage
from test_opencode_watch import seat, unknown_at_1903
from test_q2013 import member, purpose, v1_host


@pytest.mark.parametrize("target,body", [
    pytest.param("sol-orch", "BLOCKED Devin 2 held", id="393413fdb1c94269946f164aaf51bfe1"),
    pytest.param("sol-orch", "RELEASE browser slot", id="1b0143e248aa43278b18ba2062a05e64"),
])
def test_sol2_incidents(target, body):
    assert purpose("sol2", target, f"[team from dev-sol2] {body}") is None


EMPTY = "Context compacted\n" + "\u2500"*20 + "\n\u276d \n" + "\u2500"*20 + "\nSWE-2 High \xb7 accept edits"


@pytest.fixture(params=["devin2", "devin1"])
def stuck(request, tmp_path, monkeypatch):
    monkeypatch.setenv("HX_HERDR_PREFIX", "dev-")
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path))
    (tmp_path / ".hx").mkdir()
    led = ledger.Ledger(repo_root=tmp_path, ledger_path=tmp_path/"ledger.json",
                        leases_path=tmp_path/"leases.json", lock_path=tmp_path/"lock")
    policy = usage.load_policy()
    policy["context"].update(verification_timeout_seconds=0, compact_wait_seconds=0,
                             watch_recheck_seconds=0)
    agent = member(request.param, session=None)
    agent.update(cwd=str(tmp_path))
    name = agent["name"]
    s = SimpleNamespace(agent=agent, name=name, led=led, policy=policy, keys=[], log=[],
                        now=dt.datetime(2026, 12, 23, 9, 53, tzinfo=dt.timezone.utc),
                        screen=host.ReadText("Context: 210k / 262k tokens (80%)\n", complete=True))
    monkeypatch.setattr(context, "_now", lambda: s.now)

    def send(target, command):
        s.keys.append(command)
        s.screen = host.ReadText(EMPTY, complete=True)
        return request.param == "devin2"

    s.hc = SimpleNamespace(own=lambda: member("lead"), team=lambda prefix: {name: dict(agent)},
                           info=lambda name: dict(agent), read=lambda name, lines=200: s.screen,
                           read_address=lambda address, lines=200: s.screen, send_slash=send)
    monkeypatch.setattr(host, "detect", lambda: s.hc)
    s.controller = context.Controller(led, policy)
    if request.param == "devin2":
        result = s.controller.compact_quick(name)
        assert result["action"] == "compact-unknown", result
        s.key = context._session(agent)
    else:
        s.screen = host.ReadText(EMPTY, complete=True)
        with pytest.raises(RuntimeError, match="host did not accept"):
            s.controller.reset(name)
        s.key = "reset:" + name
    s.sessions = lambda: led._load_leases()["sessions"]
    assert s.sessions()[s.key]["state"] in {"compact-unknown", "reset-unknown"}
    s.now += dt.timedelta(seconds=120)
    return s


def watch(s):
    context_watch.watch_pass({s.agent["address"]: 4}, s.log.append, detected=s.hc,
                             led=s.led, policy=s.policy)


def test_manual_recovery(stuck):
    result = stuck.controller.recover(stuck.name)
    assert result["action"] == "recovered", result
    assert stuck.key not in stuck.sessions()
    assert len(stuck.keys) == 1


def test_steady_idle_watcher(stuck):
    watch(stuck)
    assert stuck.key not in stuck.sessions(), stuck.log
    assert len(stuck.keys) == 1


def pod_reports(sol):
    return ("BLOCKED: waiting", "DEFECT failed", "RELEASE slot", "RELEASED slot",
            "REPORT Q-2594", f"[team report from dev-{sol}] STATUS: done. WHY: idle",
            f"[team report from dev-{sol}] Q-2594 done")


@pytest.mark.parametrize("sol", ["sol1", "sol2"])
def test_pod_reports_go_to_the_live_director_not_the_lead(sol):
    for body in pod_reports(sol):
        assert purpose(sol, "sol-orch", body) is None
        assert "`hx say sol-orch`" in purpose(sol, "lead", body)
        assert purpose("sol-orch", sol, body.replace(f"dev-{sol}", "dev-sol-orch")) is None


@pytest.mark.parametrize("sol", ["sol1", "sol2"])
def test_pod_reports_reach_the_lead_when_no_director_is_live(sol):
    policy = usage.load_policy()
    roster = {f"dev-{role}": member(role) for role in ("lead", "sol1", "sol2")}
    for body in pod_reports(sol):
        assert say._v1_route_refusal(
            roster[f"dev-{sol}"], roster["dev-lead"], body, policy, roster) is None


@pytest.mark.parametrize("sol", ["sol1", "sol2"])
@pytest.mark.parametrize("target", ["lead", "sol-orch"])
def test_scoped_reports(sol, target):
    for body in pod_reports(sol):
        for worker in ("devin1", "opencode1", "cloud1", "devin2", "opencode2", "cloud2"):
            assert purpose(worker, target, body)
    assert purpose(sol, target, "[team from dev-lead] BLOCKED spoofed")
    assert purpose(sol, target, "ordinary message")


@pytest.mark.parametrize("target,body", [
    ("lead", "MERGE repo abc123 receipt=/tmp/r jotarium=Q-2"),
    ("sol-orch", "RELEASE browser slot"),
])
def test_send_only_once(v1_host, target, body):
    v1_host.own_role = "sol2"
    say.say(target, body)
    say.retry_pending_for(v1_host, "dev-" + target)
    assert [name for name, _ in v1_host.sent] == ["dev-" + target]
    assert not v1_host.keys


@pytest.mark.parametrize("retry,expected", [(True, "delivered"), (False, "failed")])
def test_report_accepted_for_the_lead_survives_the_return_of_the_director(v1_host, retry, expected):
    sender, lead = v1_host.members["dev-sol1"], v1_host.members["dev-lead"]
    body = "[team report from dev-sol1] STATUS: done. WHY: idle"
    path = say._write_outbox(say._sender_key(sender), sender["name"], lead["name"],
                             body, body, session_id=lead["session_id"])
    say._write_state(path, "pending")
    outcome, note, _ = say._deliver(v1_host, sender, "lead", body, path, retry=retry,
                                    roster=v1_host.team("dev-"), ram={"free_gb": 4.0})
    assert outcome == expected, note
    assert [name for name, _ in v1_host.sent] == (["dev-lead"] if retry else [])


def test_owner_visible_during_hold(stuck):
    owner = "dev-sol" + stuck.name[-1]
    assert stuck.sessions()[stuck.key]["owner"] == owner
    assert owner in ledger.key_stream_reason(stuck.led._load_leases(), stuck.name)[1]


@pytest.mark.parametrize("case", [
    "working", "spinner", "guide", "scrollback", "partial", "draft", "queued", "unreadable",
    "new-generation", "new-turn", "busy-during-read", "new-token", "owner-changed",
    "delivery", "active", "too-soon",
])
def test_watch_stays_held(stuck, case):
    s = stuck
    s.now += dt.timedelta(minutes=5)
    if case == "working":
        s.agent.update(status="working")
    if case == "too-soon":
        s.now -= dt.timedelta(seconds=419)
    if case == "new-generation":
        s.agent["created_ms"] += 1
    if case == "delivery":
        assert s.led.admit_delivery(s.name, "other", control=True)[0]
    if case == "active":
        s.led.mutate_leases(lambda data: data["sessions"][s.key].update(
            state="resetting" if s.key.startswith("reset:") else "compacting"))

    def read(address, lines):
        assert address == s.agent["address"]
        if case == "new-turn":
            s.agent["turn"] += 1
        if case == "busy-during-read":
            s.agent["status"] = "working"
        if case == "owner-changed":
            s.hc.own = lambda: member("sol1")
        if case == "new-token":
            s.led.mutate_leases(lambda data: data["sessions"][s.key].update(token="replacement"))
        if case == "unreadable":
            raise OSError("read failed")
        return host.ReadText({
            "scrollback": EMPTY + "\nWorking on it",
            "draft": EMPTY.replace("\u276d ", "\u276d unsent"),
            "guide": EMPTY.replace("\u276d ", "\u276d Guide Devin while it works"),
            "spinner": EMPTY.replace("Context compacted", "\u280b Working"),
            "queued": "queued follow-up inputs\n" + EMPTY,
        }.get(case, EMPTY), complete=case != "partial")

    s.hc.read_address = read
    watch(s)
    assert s.key in s.sessions()
    assert len(s.keys) == 1
    if case == "new-token":
        assert s.sessions()[s.key]["token"] == "replacement"


def test_recover_respects_selectors_and_does_not_clear_guard(stuck):
    s = stuck
    guard = '{"' + s.key + '":{"tasks":{"watch":{"count":1,"failed":true}}}}'
    s.controller.guard_path.write_text(guard)
    assert s.controller.recover(s.name, token="wrong")["action"] == "keep"
    assert s.controller.recover(s.name, session_id="wrong")["action"] == "keep"
    assert s.controller.recover(s.name, token=s.sessions()[s.key]["token"])["action"] == "recovered"
    assert s.controller.guard_path.read_text() == guard
    assert s.controller.recover(s.name)["action"] == "keep"


def test_admission_without_manual_recovery(stuck, monkeypatch):
    s = stuck
    monkeypatch.setattr(ledger, "default_ledger", lambda: s.led)
    assert say._admit_delivery(s.name, "one", s.agent)[0]
    assert s.key not in s.sessions()
    assert len(s.keys) == 1


def test_unchanged_turn_in_team_watch(stuck, monkeypatch, tmp_path):
    s = stuck
    s.now -= dt.timedelta(seconds=120)
    start = s.now

    def advance(interval):
        s.now += dt.timedelta(seconds=interval)

    monkeypatch.setattr(team_watch, "_deliver_pending", lambda *args: None)
    monkeypatch.setattr(team_watch.team_stalls, "reconcile_incidents", lambda *a, **kw: None)
    monkeypatch.setattr(say, "_host_member", lambda *args: None)
    events = []
    assert team_watch.watch(
        "dev", detected=s.hc, controller=s.controller, clock=lambda: (s.now-start).total_seconds(),
        sleep=advance, timeout=120, interval=15, emit=events.append,
        incident_state_path=tmp_path/"incidents.json") == 0
    assert len([event for event in events if "context-recovered" in event]) == 1
    assert s.key not in s.sessions()
    assert len(s.keys) == 1


def test_pre_upgrade_reservation(stuck):
    s = stuck

    def downgrade(data):
        row = data["sessions"][s.key]
        del row["owner"]
        if s.key.startswith("reset:"):
            for field in context._seat_identity(s.agent):
                row.pop(field)

    s.led.mutate_leases(downgrade)
    watch(s)
    assert s.key not in s.sessions()
    assert len(s.keys) == 1


def test_opencode_watch_without_a_new_measurement(seat):
    unknown_at_1903(seat)
    guard = seat.state / "guard.json"
    before = guard.read_bytes()
    seat.now += dt.timedelta(seconds=86)
    seat.run()
    assert seat.events[-1]["reason"] == "idle-empty"
    assert not seat.keys
    assert not seat.led._load_leases()["sessions"]
    assert guard.read_bytes() == before


def test_default_wait_without_telemetry(stuck, monkeypatch):
    s = stuck
    watch(s)
    assert not s.sessions()
    s.keys.clear()
    if s.key.startswith("reset:"):
        s.screen = host.ReadText(EMPTY, complete=True)
    else:
        s.screen = host.ReadText("Context: 210k / 262k tokens (80%)\n", complete=True)
    s.policy["context"].update(compact_wait_seconds=300, watch_recheck_seconds=60)
    start = s.now

    def advance(interval):
        s.now += dt.timedelta(seconds=interval)

    monkeypatch.setattr(context, "time", SimpleNamespace(
        monotonic=lambda: (s.now - start).total_seconds(), sleep=advance))
    if s.key.startswith("reset:"):
        def accept(target, command):
            s.keys.append(command)
            return True

        s.hc.send_slash = accept
        with pytest.raises(RuntimeError, match="outcome unknown"):
            s.controller.reset(s.name)
        s.screen = host.ReadText(EMPTY, complete=True)
        advance(60)
    else:
        assert s.controller.compact_quick(s.name, source="watch")["action"] == "compact-unknown"
    watch(s)
    assert (s.now - start).total_seconds() <= 180
    assert not s.sessions()
    assert len(s.keys) == 1


RULE = "─" * 90
NOTICE = "Update v3000.18.2 available!"
TIP = "Use Shift+Tab to cycle permission modes, and /plan and /ask to switch profiles"


def devin_screen(prompt, status, *notices, before=" ● Session compacted"):
    # The bottom of the live Devin seats t121, t11r and t11w, 23 Dec 11:50.
    return host.ReadText("\n".join([before, RULE, f"❭ {prompt}", RULE, status, *notices]) + "\n", complete=True)


IDLE = "Ask Devin to build features, fix bugs, or work on your code"
LOCAL = "SWE-2.1 XHigh · bypass                                  ctrl+o details · alt+t thinking"
CLOUD = "Cloud · Free (powered by SWE-2.1)"


@pytest.mark.parametrize("stuck", ["devin2"], indirect=True)
@pytest.mark.parametrize("status,notices", [(LOCAL, (NOTICE,)), (CLOUD, (TIP, NOTICE)), (LOCAL, ()),
    # Astra, 23 Dec: a 64 column pane wraps the tip.
    (CLOUD, (TIP[:62], TIP[62:], NOTICE)), (CLOUD, (TIP[:62], TIP[62:])), (LOCAL, ("Update v3000.18.2", "available!"))])
def test_real_devin_footer_with_notices_releases(stuck, status, notices):
    stuck.screen = devin_screen(IDLE, status, *notices)
    watch(stuck)
    assert stuck.key not in stuck.sessions()


@pytest.mark.parametrize("stuck", ["devin2"], indirect=True)
@pytest.mark.parametrize("screen", [
    devin_screen("Guide Devin while it works", LOCAL, NOTICE,
                 before="⠒⠂ Running tools · 4m 16s (esc twice to interrupt) · (2160c)"),
    devin_screen("a half typed message", LOCAL, NOTICE),
    devin_screen(IDLE, LOCAL, "some other row", NOTICE),
    devin_screen(IDLE, LOCAL, NOTICE, "some other row"),
    devin_screen(IDLE, LOCAL, NOTICE, before="❭ /compact\n\n⣄⠀ Compacting…\n\n ● ~\\Documents\\Projects\\todo-rpg"),
])
def test_busy_draft_or_unknown_row_stays_held_with_notice(stuck, screen):
    stuck.screen = screen
    watch(stuck)
    assert stuck.key in stuck.sessions()
