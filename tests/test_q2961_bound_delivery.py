"""Q-2961/Q-3019 bound Codex delivery proof regressions."""

from hx import say
from test_q2018_busy_codex import ENVELOPE, record, scenario  # noqa: F401


def test_delayed_rollout_input_resolves_inside_the_sender_bound(scenario):
    hc = scenario("delayed-rollout-receipt")

    def transport():
        hc.draft = ""

    def settle():
        if hc.now >= 6:
            hc.accept()
        else:
            hc.on_settle = settle

    hc.on_transport = transport
    hc.on_settle = settle

    code, path = hc.dispatch()

    row = record(path)
    assert code == 0
    assert row["delivered"] and row["receipt"] in {"submitted", "steered"}
    assert hc.now < 12
    assert not hc.keys


def test_queued_input_releases_quickly_and_late_input_settles_pending(scenario):
    hc = scenario("queued-then-submitted")
    queued = ("• Queued follow-up inputs\n"
              f"  ↳ {ENVELOPE}\n"
              "    shift+← edit last queued message\n\n")

    def transport():
        hc.draft = ""
        hc.queue = queued

    hc.on_transport = transport

    code, path = hc.dispatch()

    row = record(path)
    assert code == 1
    assert row["state"] == "uncertain" and row["receipt"] == "queued"
    assert hc.now <= 1
    assert not hc.keys

    sends = list(hc.calls)
    hc.queue = ""
    hc.accept()
    assert say.retry_pending(record_id=path.stem) == 0
    row = record(path)
    assert row["delivered"] and row["receipt"] == "submitted"
    assert hc.calls == sends and not hc.keys


def test_sender_deadline_includes_transport_and_slow_polling(scenario):
    hc = scenario("deadline-includes-transport")

    def slow_transport_start():
        hc.sleep(11.9)

    original_read = hc.read_address

    def slow_read(address, lines):
        hc.sleep(0.25)
        return original_read(address, lines)

    hc.before_transport = slow_transport_start
    hc.on_transport = lambda: setattr(hc, "draft", "")
    hc.read_address = slow_read

    code, path = hc.dispatch()

    assert code == 1
    assert not record(path)["delivered"]
    assert hc.now <= 12


def test_fresh_queue_redraw_vetoes_enter(scenario):
    hc = scenario("fresh-queue-redraw")
    queued = ("• Queued follow-up inputs\n"
              f"  ↳ {ENVELOPE}\n"
              "    shift+← edit last queued message\n\n")

    def transport():
        hc.draft = ""
        hc.queue = queued

    def redraw():
        hc.queue = ""
        hc.draft = ENVELOPE + "\n"

    hc.on_transport = transport
    hc.on_settle = redraw

    code, path = hc.dispatch()

    assert code == 1
    assert not record(path)["delivered"]
    assert not hc.keys
