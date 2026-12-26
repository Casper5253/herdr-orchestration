"""Q-3019: bound senders are released quickly and later proof settles passively."""

from test_q2018_busy_codex import ENVELOPE, record, scenario  # noqa: F401


def queued_text():
    return ("• Queued follow-up inputs\n"
            f"  ↳ {ENVELOPE}\n"
            "    shift+← edit last queued message\n\n")


def queue_for_45_seconds(hc):
    def transport():
        hc.draft = ""
        hc.queue = queued_text()

    def settle():
        if hc.now >= 45:
            hc.queue = ""
        else:
            hc.on_settle = settle

    hc.on_transport = transport
    hc.on_settle = settle


def test_queue_visible_for_45_seconds_releases_sender_as_queued(scenario):
    hc = scenario("queue-release")
    queue_for_45_seconds(hc)

    code, path = hc.dispatch()

    row = record(path)
    assert code == 1
    assert row["state"] == "uncertain"
    assert row["receipt"] == "queued"
    assert hc.now <= 1
    assert hc.calls and not hc.keys


def test_no_queue_or_submission_sign_releases_uncertain_by_12_seconds(scenario):
    hc = scenario("no-sign-release")
    hc.on_transport = lambda: setattr(hc, "draft", "")

    code, path = hc.dispatch()

    row = record(path)
    assert code == 1
    assert row["state"] == "uncertain"
    assert row["receipt"] == "uncertain"
    assert hc.now <= 12
    assert not hc.keys


def test_exact_late_input_settles_a_queued_record_without_another_send(scenario, capsys):
    hc = scenario("queued-late-proof")
    queue_for_45_seconds(hc)

    code, path = hc.dispatch()
    assert code == 1 and record(path)["receipt"] == "queued"
    sends = list(hc.calls)
    keys = list(hc.keys)
    hc.queue = ""
    hc.accept()

    retry_code = __import__("hx.say", fromlist=["say"]).retry_pending(record_id=path.stem)

    row = record(path)
    assert retry_code == 0
    assert row["state"] == "delivered"
    assert row["receipt"] == "submitted"
    assert hc.calls == sends
    assert hc.keys == keys
    assert "Confirmed" in capsys.readouterr().out


def test_exact_late_input_settles_an_uncertain_record_without_another_send(scenario, capsys):
    hc = scenario("uncertain-late-proof")
    hc.on_transport = lambda: setattr(hc, "draft", "")

    code, path = hc.dispatch()
    assert code == 1 and record(path)["receipt"] == "uncertain"
    sends = list(hc.calls)
    keys = list(hc.keys)
    hc.accept()

    retry_code = __import__("hx.say", fromlist=["say"]).retry_pending(record_id=path.stem)

    row = record(path)
    assert retry_code == 0
    assert row["state"] == "delivered"
    assert row["receipt"] == "submitted"
    assert hc.calls == sends
    assert hc.keys == keys
    assert "Confirmed" in capsys.readouterr().out


def test_one_transient_queue_reading_does_not_release_or_permit_enter(scenario):
    hc = scenario("transient-queue")
    hc.on_transport = lambda: (setattr(hc, "draft", ""), setattr(hc, "queue", queued_text()))
    original_read = hc.read_address
    reads = {"count": 0}

    def flicker(address, lines):
        reads["count"] += 1
        if reads["count"] > 1:
            hc.queue = ""
        return original_read(address, lines)

    hc.read_address = flicker

    code, path = hc.dispatch()

    row = record(path)
    assert code == 1
    assert row["state"] == "uncertain"
    assert row["receipt"] == "uncertain"
    assert hc.now == 12
    assert not hc.keys
