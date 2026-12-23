"""Q-2462: a missing seat observation is not a seat change."""

from hx import host, say_receipts
from test_q2018_busy_codex import ENVELOPE, TEXT, record, scenario  # noqa: F401  imported fixture


def _accept_after_enter(hc):
    run = hc._run

    def accept(*args, **kwargs):
        result = run(*args, **kwargs)
        if args[0] == "keys" and "enter" in args:
            hc.draft = ""
            hc.echo()
        return result

    hc._run = accept


def _one_enter_delivery(hc, arm=None):
    def transport():
        hc.draft = ENVELOPE
        if arm:
            arm()

    hc.on_transport = transport
    _accept_after_enter(hc)


def _queued_delivery(hc, arm=None):
    queued = (f"• Queued follow-up inputs\n  ↳ {ENVELOPE}\n"
              "    shift+← edit last queued message\n\n")

    def transport():
        hc.queue = queued
        if arm:
            arm()

    hc.on_transport = transport
    _accept_after_enter(hc)


def _observe_info(hc):
    original = hc.info
    watch = {"armed": False, "seen": 0, "drops": set(), "drop_from": None,
             "change_at": set(), "change_on_drop": False, "missing_at": []}

    def info(name):
        if watch["armed"]:
            watch["seen"] += 1
            seen = watch["seen"]
            if seen in watch["change_at"]:
                hc.sol_orch.update(pid=999, created_ms=999, session_id="replacement")
            if seen in watch["drops"] or (watch["drop_from"] is not None and seen >= watch["drop_from"]):
                if watch["change_on_drop"]:
                    hc.sol_orch.update(pid=999, created_ms=999, session_id="replacement")
                watch["missing_at"].append(hc.now)
                raise ValueError("synthetic empty receiver observation")
        return original(name)

    hc.info = info
    return watch


class FlatCodex:

    def __init__(self, hc):
        self.hc = hc
        self.calls = 0
        self.drops = set()
        self.drop_from = None
        self.change_at = set()

    def info(self, name):
        self.calls += 1
        if self.calls in self.change_at:
            self.hc.sol_orch.update(pid=999, created_ms=999, session_id="replacement")
        if self.calls in self.drops or (self.drop_from is not None and self.calls >= self.drop_from):
            raise ValueError("synthetic empty receiver observation")
        return self.hc.sol_orch.copy()

    def read(self, name, lines=60):
        return self.hc.read(name, lines)

    def press(self, member, *keys):
        return self.hc.press(member, *keys)


def test_exact_echo_after_the_single_enter_is_the_steer_receipt(scenario):  # noqa: F811
    hc = scenario("one-enter")
    hc.sol_orch["session_reason"] = None  # Screen-only adapter. Bound variant in test_q2603.
    _one_enter_delivery(hc)

    code, path = hc.dispatch()

    row = record(path)
    assert (code, row["receipt"], row["delivered"]) == (0, "steered", True)
    assert (hc.keys, hc.submits) == (["enter"], 1)


def test_missing_observation_then_same_seat_still_receipts_after_one_enter(scenario):  # noqa: F811
    hc = scenario("missing-then-same")
    hc.sol_orch["session_reason"] = None  # Screen-only adapter. Bound variant in test_q2603.
    watch = _observe_info(hc)
    watch["drops"] = {2}
    _one_enter_delivery(hc, arm=lambda: watch.__setitem__("armed", True))

    code, path = hc.dispatch()

    row = record(path)
    assert (code, row["receipt"], row["delivered"]) == (0, "steered", True)
    assert (hc.keys, hc.submits) == (["enter"], 1)
    assert watch["seen"] >= 3


def test_missing_observation_after_queue_recovery_still_uses_only_one_enter(scenario):  # noqa: F811
    hc = scenario("queue-missing-then-same")
    hc.sol_orch["session_reason"] = None  # Screen-only adapter. Bound variant in test_q2603.
    watch = _observe_info(hc)
    watch["drops"] = {4}
    _queued_delivery(hc, arm=lambda: watch.__setitem__("armed", True))

    code, path = hc.dispatch()

    row = record(path)
    assert (code, row["receipt"], row["delivered"]) == (0, "steered", True)
    assert hc.keys == ["shift+left", "enter"]
    assert hc.submits == 1
    assert watch["seen"] >= 6


def test_persistent_missing_after_queue_recovery_never_presses_enter(scenario):  # noqa: F811
    hc = scenario("queue-persistent-missing")
    hc.sol_orch["session_reason"] = None  # Screen-only adapter. Bound variant in test_q2603.
    watch = _observe_info(hc)
    watch["drop_from"] = 4
    _queued_delivery(hc, arm=lambda: watch.__setitem__("armed", True))

    code, path = hc.dispatch()

    row = record(path)
    assert (code, row["receipt"], row["delivered"]) == (1, "uncertain", False)
    assert row["note"] == "receiver observation missing during steer"
    assert hc.keys == ["shift+left"]
    assert hc.submits == 0
    assert hc.now - watch["missing_at"][0] <= 10.5


def test_missing_observation_then_real_change_stops_at_the_positive_change(scenario):  # noqa: F811
    hc = scenario("missing-then-changed")
    hc.sol_orch["session_reason"] = None  # Screen-only adapter. Bound variant in test_q2603.
    watch = _observe_info(hc)
    watch["drops"] = {2}
    watch["change_on_drop"] = True
    _one_enter_delivery(hc, arm=lambda: watch.__setitem__("armed", True))

    code, path = hc.dispatch()

    row = record(path)
    assert (code, row["receipt"], row["delivered"]) == (1, "uncertain", False)
    assert row["note"] == "receiver changed during steer"
    assert watch["seen"] == 3
    assert (hc.keys, hc.submits) == (["enter"], 1)


def _primed_queue_steering(hc):
    before = str(hc.read("dev-sol-orch"))
    _queued_delivery(hc)
    hc.on_transport()
    return before


def _steer_primed_queue(hc, before):
    return say_receipts._steering_receipt(
        hc, hc.sol_orch.copy(), "dev-sol-orch", TEXT, before, hc.lead.copy())


def _post_pop_observer(hc, on_read=None, on_info=None):
    read = hc.read
    info = hc.info
    probe = {"reads": 0, "infos": 0, "events": []}

    def observed_read(name, lines=60):
        if "shift+left" in hc.keys:
            probe["reads"] += 1
            probe["events"].append(f"read{probe['reads']}")
            if on_read:
                on_read(probe["reads"], probe)
        return read(name, lines)

    def observed_info(name):
        if "shift+left" in hc.keys:
            probe["infos"] += 1
            probe["events"].append(f"info{probe['infos']}")
            if on_info:
                on_info(probe["infos"], probe)
        return info(name)

    hc.read = observed_read
    hc.info = observed_info
    return probe


def _assert_retry_re_read_before_info(probe):
    events = probe["events"]
    assert "read3" in events and "info3" in events
    assert events.index("read3") < events.index("info3")


def test_replacement_during_final_queue_recovered_draft_read_gets_no_enter(scenario):  # noqa: F811
    hc = scenario("queue-replacement-during-final-read")
    before = _primed_queue_steering(hc)

    def replace(reads, _probe):
        if reads == 2:
            hc.sol_orch.update(pid=999, created_ms=999, session_id="replacement")

    probe = _post_pop_observer(hc, on_read=replace)

    outcome = _steer_primed_queue(hc, before)

    assert outcome == ("uncertain", "receiver changed during steer")
    assert hc.keys == ["shift+left"]
    assert probe["reads"] >= 2


def test_missing_final_observation_then_same_re_reads_draft_and_enters_once(scenario):  # noqa: F811
    hc = scenario("queue-final-missing-then-same")
    before = _primed_queue_steering(hc)

    def missing_once(infos, _probe):
        if infos == 2:
            raise ValueError("synthetic empty receiver observation")

    probe = _post_pop_observer(hc, on_info=missing_once)

    outcome = _steer_primed_queue(hc, before)

    assert outcome == ("steered", None)
    assert hc.keys == ["shift+left", "enter"]
    assert hc.submits == 1
    _assert_retry_re_read_before_info(probe)


def test_missing_final_observation_then_change_refuses_without_enter(scenario):  # noqa: F811
    hc = scenario("queue-final-missing-then-change")
    before = _primed_queue_steering(hc)

    def missing_then_change(infos, _probe):
        if infos == 2:
            raise ValueError("synthetic empty receiver observation")
        if infos == 3:
            hc.sol_orch.update(pid=999, created_ms=999, session_id="replacement")

    probe = _post_pop_observer(hc, on_info=missing_then_change)

    outcome = _steer_primed_queue(hc, before)

    assert outcome == ("uncertain", "receiver changed during steer")
    assert hc.keys == ["shift+left"]
    assert hc.submits == 0
    assert probe["infos"] == 3


def test_persistent_missing_final_observation_re_reads_and_never_enters(scenario):  # noqa: F811
    hc = scenario("queue-final-persistent-missing")
    before = _primed_queue_steering(hc)

    def missing(infos, _probe):
        if infos >= 2:
            raise ValueError("synthetic empty receiver observation")

    probe = _post_pop_observer(hc, on_info=missing)

    outcome = _steer_primed_queue(hc, before)

    assert outcome == ("uncertain", "receiver observation missing during steer")
    assert hc.keys == ["shift+left"]
    assert hc.submits == 0
    assert hc.now <= 10.5
    _assert_retry_re_read_before_info(probe)


def test_changed_draft_during_missing_retry_gets_no_enter(scenario):  # noqa: F811
    hc = scenario("queue-final-changed-draft")
    before = _primed_queue_steering(hc)

    def missing_and_change(infos, _probe):
        if infos == 2:
            hc.draft = ENVELOPE.replace("two words", "twowords")
            raise ValueError("synthetic empty receiver observation")

    probe = _post_pop_observer(hc, on_info=missing_and_change)

    outcome = _steer_primed_queue(hc, before)

    assert outcome == ("uncertain", "no same-turn submission evidence")
    assert hc.keys == ["shift+left"]
    assert hc.submits == 0
    _assert_retry_re_read_before_info(probe)


def test_persistent_missing_observation_uses_the_existing_deadline(scenario):  # noqa: F811
    hc = scenario("persistent-missing")
    hc.sol_orch["session_reason"] = None  # Screen-only adapter. Bound variant in test_q2603.
    watch = _observe_info(hc)
    watch["drop_from"] = 2
    _one_enter_delivery(hc, arm=lambda: watch.__setitem__("armed", True))

    code, path = hc.dispatch()

    row = record(path)
    assert (code, row["receipt"], row["delivered"]) == (1, "uncertain", False)
    assert row["note"] == "receiver observation missing during steer"
    assert watch["seen"] > 2
    assert hc.now <= 12.0
    assert (hc.keys, hc.submits) == (["enter"], 1)


def test_positive_real_change_stops_without_a_retry(scenario):  # noqa: F811
    hc = scenario("positive-change")
    hc.sol_orch["session_reason"] = None  # Screen-only adapter. Bound variant in test_q2603.
    watch = _observe_info(hc)
    watch["change_at"] = {2}
    _one_enter_delivery(hc, arm=lambda: watch.__setitem__("armed", True))

    code, path = hc.dispatch()

    row = record(path)
    assert (code, row["receipt"], row["delivered"]) == (1, "uncertain", False)
    assert row["note"] == "receiver changed during steer"
    assert watch["seen"] == 2
    assert (hc.keys, hc.submits) == (["enter"], 1)


def _idle_codex_receipt(hc):
    hc.sol_orch["status"] = "idle"
    before = hc.sol_orch.copy()
    hc.draft = ENVELOPE
    read = hc.read

    def settled_read(name, lines=60):
        frame = str(read(name, lines)).replace("\n  tab to queue message", "")
        return host.ReadText(frame, complete=True, how="screen")

    hc.read = settled_read
    _accept_after_enter(hc)
    result = host.SendResult(started=False, status="idle", turn=before["turn"], ended=False, reason=None)
    return say_receipts._idle_codex_receipt(
        hc, "dev-sol-orch", before, hc.lead.copy(), TEXT, "", result, lambda: None)


def test_missing_observation_after_idle_enter_is_retried(scenario):  # noqa: F811
    hc = scenario("idle-missing-then-same")
    watch = _observe_info(hc)
    watch["armed"] = True
    watch["drops"] = {3}

    outcome, reason = _idle_codex_receipt(hc)

    assert (outcome, reason) == ("submitted", None)
    assert watch["seen"] >= 4
    assert hc.keys == ["enter"]


def test_persistent_missing_observation_after_idle_enter_is_not_a_change(scenario):  # noqa: F811
    hc = scenario("idle-persistent-missing")
    watch = _observe_info(hc)
    watch["armed"] = True
    watch["drop_from"] = 3

    outcome, reason = _idle_codex_receipt(hc)

    assert (outcome, reason) == ("uncertain", "receiver observation missing after idle draft Enter")
    assert watch["seen"] > 3
    assert hc.now <= 10.5
    assert hc.keys == ["enter"]


def test_missing_observation_then_same_seat_still_receipts_the_codex_transcript(scenario):  # noqa: F811
    hc = scenario("transcript-missing-then-same")
    watch = _observe_info(hc)
    watch["armed"] = True
    watch["drops"] = {1}
    hc.echo()
    evidence = {"samples": []}

    outcome, reason = say_receipts._codex_receipt(
        hc, "dev-sol-orch", hc.sol_orch.copy(), hc.lead.copy(), TEXT, "", evidence)

    assert (outcome, reason) == ("submitted", None)
    assert watch["seen"] >= 2
    assert evidence["samples"][0]["status"] == "missing"


def test_persistent_missing_observation_in_the_transcript_receipt_is_not_a_change(scenario):  # noqa: F811
    hc = scenario("transcript-persistent-missing")
    watch = _observe_info(hc)
    watch["armed"] = True
    watch["drop_from"] = 1
    hc.echo()
    evidence = {"samples": []}

    outcome, reason = say_receipts._codex_receipt(
        hc, "dev-sol-orch", hc.sol_orch.copy(), hc.lead.copy(), TEXT, "", evidence)

    assert (outcome, reason) == ("uncertain", "receiver observation missing during submission check")
    assert watch["seen"] > 1
    assert hc.now <= 10.5
    assert len(evidence["samples"]) > 1
    assert all(sample["status"] == "missing" for sample in evidence["samples"])


def _flat_submission(flat, receiver, sender):
    result = host.SendResult(started=True, status="idle", turn=7, ended=False, reason=None)
    evidence = {"samples": []}
    return (*say_receipts._submission_evidence(
        flat, "dev-sol-orch", result, TEXT, 0, "idle", evidence, "",
        sender=sender, receiver=receiver), evidence)


def test_missing_observation_then_same_seat_still_uses_turn_evidence(scenario):  # noqa: F811
    hc = scenario("flat-missing-then-same")
    flat = FlatCodex(hc)
    flat.drops = {2}
    receiver = hc.sol_orch.copy()
    hc.sol_orch["turn"] = 8

    outcome, reason, evidence = _flat_submission(flat, receiver, hc.lead.copy())

    assert (outcome, reason) == ("submitted", None)
    assert flat.calls >= 3
    assert evidence["samples"][0]["status"] == "missing"


def test_initial_missing_observation_is_retried_before_judging(scenario):  # noqa: F811
    hc = scenario("flat-initial-missing")
    flat = FlatCodex(hc)
    flat.drops = {1, 2}
    receiver = hc.sol_orch.copy()
    hc.sol_orch["turn"] = 8

    outcome, reason, evidence = _flat_submission(flat, receiver, hc.lead.copy())

    assert (outcome, reason) == ("submitted", None)
    assert flat.calls >= 3
    assert evidence["samples"][0]["status"] == "missing"


def test_persistent_missing_observation_with_turn_evidence_is_not_a_change(scenario):  # noqa: F811
    hc = scenario("flat-persistent-missing")
    flat = FlatCodex(hc)
    flat.drop_from = 2
    receiver = hc.sol_orch.copy()
    hc.sol_orch["turn"] = 8

    outcome, reason, evidence = _flat_submission(flat, receiver, hc.lead.copy())

    assert (outcome, reason) == ("uncertain", "receiver observation missing during submission check")
    assert flat.calls > 2
    assert hc.now <= 10.5
    assert len(evidence["samples"]) > 1
    assert all(sample["status"] == "missing" for sample in evidence["samples"])


def test_positive_real_change_stops_the_ordinary_check_without_a_retry(scenario):  # noqa: F811
    hc = scenario("flat-positive-change")
    flat = FlatCodex(hc)
    flat.change_at = {2}
    receiver = hc.sol_orch.copy()
    hc.sol_orch["turn"] = 8

    outcome, reason, _ = _flat_submission(flat, receiver, hc.lead.copy())

    assert (outcome, reason) == ("uncertain", "receiver changed during submission check")
    assert flat.calls == 2
