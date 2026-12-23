"""One record per sender, with the real outbox and seat reservation."""
import os
import time

import pytest

from hx import host, ledger, say
from hx.__main__ import main
from test_q2018_busy_codex import BODY, SID, TEXT, record, scenario  # noqa: F401


def pending():
    return say._write_outbox("dev__lead", "dev-lead", "dev-sol-orch", BODY, TEXT, session_id=SID)


def reserve():
    led = ledger.default_ledger()
    assert led.admit_delivery("dev-sol-orch", "first", SID)[0]
    return led


def send(path):
    if path:
        return main(["say", "--pending", path.stem])
    return main(["say", "sol-orch", BODY])


@pytest.mark.parametrize("replay", [False, True])
def test_waits_for_receipt_then_sends_once(scenario, monkeypatch, replay):
    hc = scenario("receipt")
    led = reserve()
    path = pending() if replay else None
    hc.on_transport = hc.accept

    def finish_first(seconds):
        hc.sleep(seconds)
        if hc.now >= 3:
            assert not list(hc.outbox.glob("*.claim"))
            led.release_delivery("dev-sol-orch", "first")

    monkeypatch.setattr(time, "sleep", finish_first)
    assert send(path) == 0
    saved, = hc.outbox.glob("*.json")
    assert not path or saved == path
    assert record(saved)["state"] == "delivered"
    assert hc.calls == [TEXT]


@pytest.mark.parametrize("replay", [False, True])
def test_unconfirmed_transport_after_wait_is_never_repeated(scenario, monkeypatch, replay):
    hc = scenario("uncertain")
    led = reserve()
    path = pending() if replay else None
    hc.on_transport = lambda: None

    def finish_first(seconds):
        hc.sleep(seconds)
        if hc.now >= 3:
            led.release_delivery("dev-sol-orch", "first")
            monkeypatch.setattr(time, "sleep", hc.sleep)

    monkeypatch.setattr(time, "sleep", finish_first)
    assert send(path) == 1
    saved, = hc.outbox.glob("*.json")
    assert record(saved)["state"] == "uncertain"
    assert send(saved) == 1
    assert hc.calls == [TEXT]


@pytest.mark.parametrize("replay", [False, True])
def test_deadline_includes_admission_and_prints_exact_command(scenario, capsys, replay):
    hc = scenario("timeout")
    reserve()
    path = pending() if replay else None
    assert send(path) == 1
    saved, = hc.outbox.glob("*.json")
    assert not hc.calls and record(saved)["state"] == "pending"
    assert 44.9 <= hc.now <= 45.01
    output = capsys.readouterr().out.splitlines()
    assert output[-2].endswith("pending (delivery in flight)")
    assert output[-1] == f"hx say --pending {saved.stem}"


@pytest.mark.parametrize("finish", ["delivered", "uncertain", "stale"])
def test_claim_owner_finishes_or_dies_during_wait(scenario, monkeypatch, finish):
    hc = scenario("claim")
    path = pending()
    assert say._claim(path) == "claimed"

    def finish_first(seconds):
        hc.sleep(seconds)
        if finish == "stale":
            old = time.time() - say.CLAIM_STALE_SECONDS - 1
            os.utime(say._claim_path(path), (old, old))
        else:
            say._write_state(path, finish)
            say._release_claim(path)

    monkeypatch.setattr(time, "sleep", finish_first)
    assert send(path) == (0 if finish == "delivered" else 1)
    assert hc.now == 3 and not hc.calls
    assert record(path)["state"] == ("uncertain" if finish == "stale" else finish)


def test_older_claim_releases_then_both_go_in_order(scenario, monkeypatch):
    hc = scenario("order")
    path = pending()
    assert say._claim(path) == "claimed"

    def release(seconds):
        hc.sleep(seconds)
        assert not ledger.delivery_hold(ledger.default_ledger()._load_leases(), "dev-sol-orch")
        say._release_claim(path)

    monkeypatch.setattr(time, "sleep", release)
    hc.on_transport = lambda: hc.accept(f'<hc from="t24 dev-lead">{hc.calls[-1]}</hc>')
    code, second = hc.dispatch("Second instruction.")
    assert code == 0 and hc.now == 3
    assert hc.calls == [f"{TEXT} [team from dev-lead] Second instruction."]
    assert record(path)["state"] == record(second)["state"] == "delivered"


@pytest.mark.parametrize("replacement", [False, True])
def test_pending_second_look_keeps_the_same_receiver(scenario, replacement):
    hc = scenario("turn")
    path = pending()
    hc.on_transport = hc.accept

    def move():
        hc.before_transport = None
        hc.sol_orch["turn"] += 1
        if replacement:
            hc.sol_orch["pid"] += 1
        raise host.SendNotAttempted(host.RECEIVER_MOVED_ON)

    hc.before_transport = move
    assert send(path) == int(replacement)
    assert hc.calls == ([] if replacement else [TEXT])
    assert record(path)["state"] == ("pending" if replacement else "delivered")
