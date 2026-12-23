"""Offline replays of the Dec 23 upward handoffs and stuck Devin seats."""
import datetime as dt
from types import SimpleNamespace

import pytest

from hx import context, context_watch, host, ledger, usage
from test_q2013 import member, purpose


@pytest.mark.parametrize("target,body", [
    pytest.param("lead", "BLOCKED Devin 2 held", id="4f8360aa6c1e4d068c80733071e97f9d"),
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
