"""A Codex paste can outlive the sender. Replay must never type it again."""
import subprocess

import pytest

from hx import host, say, say_outbox
from hx.__main__ import main
from test_q2018_busy_codex import ENVELOPE, TEXT, record, scenario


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
    assert record(path)["state"] == "accepted"  # Older hx versions must also block replay.
    assert record(path)["receipt"] == "awaiting-input"
    assert say_outbox._record_state(record(path)) == "awaiting-input"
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


@pytest.mark.parametrize("change", ["turn", "edit", "pid", "live", "proof", "claim", "sender", "log",
                                    "session", "expired", "queue", "other-queue", "popup", "between", "focused"])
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
    elif change == "session":
        hc.sol_orch["session_id"] = "another"
    elif change == "expired":
        say_outbox._write_state(path, "awaiting-input", expires_at="2000-01-01T00:00:00+00:00")
    elif change == "queue":
        hc.queue = f"• Queued follow-up inputs\n  ↳ {ENVELOPE}\n    shift+← edit last queued message\n\n"
    elif change == "other-queue":
        hc.queue = "• Queued follow-up inputs\n  ↳ my notes\n    shift+← edit last queued message\n\n"
    elif change == "popup":
        read = hc.read_address
        hc.read_address = lambda *a: host.ReadText(read(*a) + "Confirm an action?\n", complete=True, how="screen")
    elif change == "between":
        read = hc.read_address

        def changed(*args):
            screen = read(*args)
            hc.draft = "notes"
            return screen

        hc.read_address = changed
    elif change == "focused":
        hc.sol_orch["focused"] = True
    else:
        hc.log.write_text("invalid\n")
    draft = hc.draft
    tick()
    assert hc.calls == [TEXT] and not hc.keys and hc.draft == ("notes" if change == "between" else draft)
    assert say_outbox._record_state(record(path)) == ("delivered" if change == "proof" else "awaiting-input")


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


def test_lost_key_reply_and_pending_do_not_repeat(scenario):
    hc = idle(scenario)
    _, path = hc.dispatch()

    def lost(*args):
        hc.keys.append("enter")
        raise subprocess.TimeoutExpired("keys", 1)

    hc.press = lost
    tick()
    assert record(path)["enter_used"]
    main(["say", "--pending", path.stem])
    tick()
    assert hc.calls == [TEXT] and hc.keys == ["enter"]
    assert host.delivery_deadline.get() is None


def test_active_turn_with_late_receipt_needs_no_key(scenario):
    hc = idle(scenario)
    _, path = hc.dispatch()
    hc.sol_orch.update(status="working", turn=8)
    hc.accept()
    tick()
    assert record(path)["state"] == "delivered" and not hc.keys


def test_one_key_after_a_clean_inline_paste(scenario):
    hc = idle(scenario)
    hc.before_transport = None
    press = hc.press

    def submit(*args):
        press(*args)
        hc.accept()
        return True

    hc.press = submit
    code, path = hc.dispatch()
    assert record(path)["state"] == "delivered" and code == 0
    assert hc.calls == [TEXT] and hc.keys == ["enter"] and hc.now <= 12


def test_spent_host_budget_never_starts_a_transport(scenario, monkeypatch):
    hc = idle(scenario)
    calls = []
    monkeypatch.setattr(host.spawn, "run", lambda *a, **k: calls.append(a))
    token = host.delivery_deadline.set(hc.now)
    try:
        with pytest.raises(host.SendNotAttempted):
            host.HcHost._run(hc, "send", "t8m", TEXT)
    finally:
        host.delivery_deadline.reset(token)
    assert not calls


def test_proof_does_not_authorize_an_identical_second_send(scenario):
    hc = idle(scenario)
    _, first = hc.dispatch()
    hc.draft = ""
    _, second = hc.dispatch()
    assert hc.calls == [TEXT]
    assert say_outbox._record_state(record(first)) == "awaiting-input"
    assert record(second)["state"] == "failed"
