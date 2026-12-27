"""A Codex paste can outlive the sender. Replay must never type it again."""
import subprocess

import pytest

from hx import say, say_outbox
from hx.__main__ import main
from test_q2018_busy_codex import BODY, ENVELOPE, TEXT, record, scenario


def idle(scenario):
    hc = scenario("late")
    hc.sol_orch["status"] = "done"
    original = hc._run

    def run(*args, **kw):
        if args[0] == "send":
            assert args[1] == "t8m"
            hc.calls.append(args[2])
            hc.draft = ENVELOPE + "\n"
            return subprocess.CompletedProcess(args, 0, '{"started":false,"status":"done","turn":7}')
        return original(*args, **kw)

    hc._run = run
    hc.before_transport = lambda: hc.sleep(11.25)
    return hc


def tick():
    assert main(["say", "--drain-queued"]) == 0


def test_draw_after_sender_budget(scenario):
    hc = idle(scenario)
    _, path = hc.dispatch()
    assert hc.now <= 12
    assert record(path)["state"] == "awaiting-input"
    assert not say_outbox._claim_path(path).exists()
    hc.draft = ENVELOPE[:25]
    tick()
    assert not hc.keys
    hc.draft = ENVELOPE + "\n"
    tick()
    assert record(path)["enter_used"]
    tick()
    assert hc.entered == [ENVELOPE + "\n"]
    hc.accept(aliases=True)
    tick()
    assert record(path)["state"] == "delivered"
    assert hc.calls == [TEXT]


@pytest.mark.parametrize("change", ["turn", "edit", "pid", "live", "proof", "claim", "sender", "log"])
def test_watcher_cannot_steal_composer(scenario, change):
    hc = idle(scenario)
    _, path = hc.dispatch()
    if change == "turn":
        hc.sol_orch["turn"] += 1
    elif change == "edit":
        hc.draft += "human notes"
    elif change == "pid":
        hc.sol_orch["pid"] += 1
    elif change == "live":
        hc.sol_orch["status"] = "working"
    elif change == "proof":
        hc.accept()
    elif change == "claim":
        assert say_outbox._claim(path) == "claimed"
    elif change == "sender":
        hc.lead["pid"] += 1
    else:
        hc.log.write_text("invalid\n")
    draft = hc.draft
    tick()
    assert hc.calls == [TEXT] and not hc.keys and hc.draft == draft
    assert record(path)["state"] == ("delivered" if change == "proof" else "awaiting-input")


def test_brief_survives_death_in_identity_lookup(scenario):
    hc = idle(scenario)
    body = f"New brief: read {hc.root.as_posix()}/.hx/briefs/Q-3085-sol-orch.md and do exactly that."

    def interrupted():
        raise SystemExit(73)

    hc.own = interrupted
    with pytest.raises(SystemExit):
        say.say("sol-orch", body)
    path, = (hc.outbox.parent / ".preparing").glob("*.request")
    assert record(path)["body"] == body and not hc.calls
