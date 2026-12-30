"""Synthetic session proofs. No hc process, provider account or real outbox."""
import json
import os

import pytest

from hx import __main__, host, say, say_outbox, say_proof, say_replay
from test_q2018_busy_codex import BODY, ENVELOPE, SID, TEXT, record, scenario  # noqa: F401
from test_q2448_separate_enter import flat_send
from test_q2462_receipt_read import _observe_info, _one_enter_delivery, _queued_delivery


@pytest.mark.parametrize("stage,drop,missing,change", [
    (_one_enter_delivery, None, None, None),
    (_one_enter_delivery, 2, None, None),
    (_queued_delivery, 4, None, None),
    (_queued_delivery, None, 4, None),
    (_one_enter_delivery, 2, None, 3),
    (_one_enter_delivery, None, 2, None),
    (_one_enter_delivery, None, None, 2),
])
def test_bound_q2462_observations_never_edit_or_reenter(scenario, stage, drop, missing, change):
    hc = scenario("observation")
    watch = _observe_info(hc)
    watch.update(drops={drop}, drop_from=missing, change_at={change})
    stage(hc, arm=lambda: watch.update(armed=True))
    code, path = hc.dispatch()
    row = record(path)
    entered = stage is _one_enter_delivery and not missing and not change
    assert (code, row["delivered"]) == (1, False)
    assert hc.keys == (["enter"] if entered else [])
    assert hc.entered == ([ENVELOPE] if entered else []) and hc.submits == int(entered)
    assert hc.now <= 12.0 and hc.calls == [TEXT]
    if change:
        assert watch["seen"] == change
    elif stage is _queued_delivery:
        assert watch["seen"] == 2
    else:
        assert watch["seen"] > 9
    if change:
        assert row["note"] == "receiver changed during steer"
    elif missing and stage is not _queued_delivery:
        assert row["note"] == "receiver observation missing during steer"
    elif stage is _queued_delivery:
        assert row["receipt"] == "queued" and ENVELOPE in hc.queue
    else:
        assert row["receipt"] == "uncertain" and hc.draft == ""


@pytest.mark.parametrize("status", ["working", "idle"])
def test_bound_flat_q2448_echo_needs_provider_input(scenario, status):
    hc = scenario("echo")
    hc.sol_orch["status"] = status

    def took(text):
        hc.history = f'\u203a <hc from="t24 dev-lead">{text}</hc>\n\n'
        hc.sol_orch["status"] = "working"

    code, row = flat_send(hc, took, status)
    assert (hc.keys, code, row["receipt"], row["delivered"]) == ([], 1, "awaiting-input", False)
    hc.accept(f'<hc from="t24 dev-lead">{hc.calls[0]}</hc>')
    say.retry_pending(record_id=row["id"])
    assert record(next(hc.outbox.glob("*.json")))["delivered"] and len(hc.calls) == 1 and not hc.keys


def test_bound_q2448_echo_does_not_invoke_separate_enter(scenario, monkeypatch):
    hc = scenario("screen")
    monkeypatch.setattr(hc, "submit_staged", lambda *args: pytest.fail("separate Enter"))
    hc.on_transport = hc.echo
    code, path = hc.dispatch()
    assert hc.calls == [TEXT] and (hc.keys, code, record(path)["receipt"]) == ([], 1, "uncertain")


def test_late_queue_and_duplicate_intent(scenario):
    hc = scenario("queue")
    _queued_delivery(hc)
    code, original = hc.dispatch()
    assert code == 1 and record(original)["receipt"] == "queued"
    code, second = hc.dispatch()
    assert code == 1 and not record(second)["delivered"]
    hc.accept()
    say.retry_pending(record_id=original.stem)
    assert record(original)["delivered"] and not record(second)["delivered"]
    assert hc.calls == [TEXT] and hc.keys == []


def old(hc, key, body, target="dev-sol-orch"):
    path = say_outbox._write_outbox("dev__lead", "dev-lead", target, body, TEXT.replace(BODY, body),
                                    session_id=SID, message_id=key * 32)
    say_outbox._write_state(path, "uncertain", receipt="uncertain")
    return path


def test_watch_proof_binds_logical_sender_and_actual_carrier(scenario):
    hc = scenario("carry")
    hc.sol_orch["status"] = "idle"
    sender = dict(hc.lead, name="dev-sol1", role="sol1", address="t99", pid=43, session_id="original")
    hc.all_members = lambda: [hc.own(), hc.sol_orch.copy(), sender.copy()]
    text = "[team report from dev-sol1] Please check this."
    path = say_outbox._write_outbox(
        "dev__sol1", "dev-sol1", "dev-sol-orch", text, text, session_id=SID)
    say_outbox._write_state(path, "queued-busy")

    def send(name, wire, **kwargs):
        assert kwargs["expected_member"]["session_id"] == SID
        hc.calls.append(wire)
        hc.accept(f'<hc from="t24 dev-lead">{wire}</hc>')
        return host.SendResult(started=True, status="working", turn=8, ended=False, reason=None)

    hc.send_checked = send
    assert __main__.main(["say", "--drain-queued"]) == 0
    assert hc.calls == [text] and not hc.keys
    row = record(path)
    assert row["delivered"] and row["receipt"] == "submitted"
    assert row["sender"] == row["proof"]["sender"] == "dev-sol1"
    assert row["carried_by"] == row["proof"]["carried_by"] == "dev-lead"


def test_lead_plan_and_apply(scenario, capsys):
    hc = scenario("backlog")
    proven = old(hc, "a", "Proven")
    gone = old(hc, "b", "Gone", "dev-retired")
    lost = old(hc, "c", "Lost")
    hc.accept(ENVELOPE.replace(BODY, "Proven"), aliases=True)
    hc.accept(ENVELOPE.replace(BODY, "Lost").replace("t24 dev-lead", "t99 dev-sol1"))
    before = {p: p.read_bytes() for p in hc.root.rglob("*") if p.is_file()}
    assert __main__.main(["say", "--reconcile", "--dry-run"]) == 0
    output = capsys.readouterr().out
    assert {p: p.read_bytes() for p in hc.root.rglob("*") if p.is_file()} == before
    assert "submitted 1 expire 1 queued 0 keep 1" in output and f"keep {lost.stem}" in output
    print(output)
    assert __main__.main(["say", "--reconcile"]) == 0
    assert record(proven)["delivered"]
    assert record(gone)["state"] == "expired" and "seat no longer exists" in record(gone)["note"]
    assert lost.read_bytes() == before[lost]
    after = {p: p.read_bytes() for p in before}
    assert __main__.main(["say", "--reconcile"]) == 0
    assert {p: p.read_bytes() for p in before} == after and not hc.calls and not hc.keys


def test_incomplete_roster_and_wrong_caller_cannot_expire(scenario):
    hc = scenario("bad-roster")
    gone = old(hc, "d", "Gone", "dev-retired")
    hc.team = lambda _: {}
    with pytest.raises(ValueError):
        say_replay.reconcile(dry_run=False)
    hc.own = lambda: hc.sol_orch.copy()
    with pytest.raises(ValueError):
        say_replay.reconcile(dry_run=False)
    assert record(gone)["state"] == "uncertain"


def test_legacy_repeat_and_stale_input_need_a_person(scenario):
    hc = scenario("old")
    hc.accept()
    lines = hc.log.read_text(encoding="utf-8").splitlines()
    lines[-1] = json.dumps(dict(json.loads(lines[-1]), timestamp="2000-01-01T00:00:00+00:00"))
    hc.log.write_text("\n".join(lines) + "\n", encoding="utf-8")
    stale = old(hc, "e", BODY)
    hc.user_message()  # A delayed alias of the old event.
    first, second = old(hc, "1", "same"), old(hc, "2", "same")
    hc.accept(ENVELOPE.replace(BODY, "same"))
    say_replay.reconcile(dry_run=False)
    assert all(record(p)["state"] == "uncertain" for p in (stale, first, second))


def test_live_owner_retains_aged_claim_even_with_proof(scenario):
    hc = scenario("owner")
    _, path = hc.dispatch()
    hc.accept()
    assert say_outbox._claim(path) == "claimed"
    claim = say_outbox._claim_path(path)
    os.utime(claim, (1, 1))
    before = path.read_bytes()
    say.retry_pending(record_id=path.stem)
    assert claim.exists() and path.read_bytes() == before
    say_outbox._release_claim(path)
    say.retry_pending(record_id=path.stem)
    assert record(path)["delivered"] and hc.calls == [TEXT]
    assert hc.keys == ["enter"] and hc.entered == [ENVELOPE + "\n"]


def test_claude_queue_then_exact_input_on_same_id(scenario, monkeypatch):
    hc = scenario("claude")
    projects = hc.root / "projects"
    monkeypatch.setenv("HX_CLAUDE_PROJECTS_DIR", str(projects))
    log = projects / "repo" / f"{SID}.jsonl"
    log.parent.mkdir(parents=True)
    log.write_bytes(b"")
    hc.sol_orch["kind"] = "claude"
    path = old(hc, "3", BODY)
    proof = say_proof.capture(path, hc.sol_orch, hc.lead, TEXT)
    say_outbox._write_state(path, "uncertain", proof=proof)

    def append(**row):
        with log.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(row) + "\n")

    append(type="queue-operation", operation="enqueue", content=ENVELOPE, sessionId=SID)
    append(type="user", message={"role": "user", "content": ENVELOPE}, sessionId="other")
    assert say_proof.observe(record(path), hc.sol_orch) == "queued"
    append(type="user", message={"role": "user", "content": ENVELOPE}, sessionId=SID)
    assert say_proof.late(hc, path, record(path))
    assert record(path)["receipt"] == "submitted" and not hc.calls and not hc.keys


def test_muse_poll_confirms_same_entry_without_a_second_send(scenario):
    from hx import muse

    hc = scenario("muse")
    hc.lead.update(role="sol-orch", name="dev-sol-orch")
    hc.sol_orch.update(role="lead", name="dev-lead")
    entry = "4" * 32
    body = "[muse] Synthetic handoff"

    def send(name, text, **kwargs):
        assert name == "dev-lead" and kwargs["expected_member"] == hc.sol_orch
        hc.calls.append(text)
        return dict(started=True, status="working", turn=7, reason=None)

    hc.send_checked = send
    assert muse._say_lead(body, entry) == 1
    assert muse._say_lead(body, entry) == 1
    hc.accept(f'<hc from="t24">{hc.calls[0]}</hc>')
    assert muse._say_lead(body, entry) == muse._say_lead(body, entry) == 0
    assert len(hc.calls) == 1 and not hc.keys
    path, = hc.outbox.parent.glob("*/*.json")
    assert path.stem == entry and record(path)["delivered"]


def test_late_batch_accounts_for_each_original_message(scenario):
    hc = scenario("batch")
    paths = [old(hc, digit, body) for digit, body in (("5", "Continue this work."), ("6", "Second update."))]
    for path in paths:
        say_outbox._write_state(path, "pending")
    say.retry_pending()
    assert len(hc.calls) == 1 and all(record(p)["body"] in hc.calls[0] for p in paths)
    hc.accept(f'<hc from="t24">{hc.calls[0]}</hc>')
    say.retry_pending()
    assert all(record(p)["delivered"] for p in paths)
    assert len(hc.calls) == 1 and hc.keys == ["enter"]
    assert hc.entered == [f'<hc from="t24 dev-lead">{hc.calls[0]}</hc>\n']


def test_pasted_enter_needs_one_separate_key_and_exact_log_input(scenario):
    hc = scenario("pasted")
    press = hc.press

    def submit(member, key):
        assert key == "enter" and hc.draft == ENVELOPE + "\n"
        assert record(next(hc.outbox.glob("*.json")))["enter_used"] is True
        result = press(member, key)
        hc.accept()
        return result

    hc.press = submit
    code, path = hc.dispatch()
    assert hc.entered == [ENVELOPE + "\n"] and hc.keys == ["enter"]
    assert code == 0 and record(path)["delivered"] and hc.calls == [TEXT]


@pytest.mark.parametrize("scroll", [
    "",
    "  ↓ Back to bottom · esc\n  enter/esc latest",
    "  ↓ Back to bottom · esc\n\n› \n\n  GPT-6.1 Terra low · ~\\repo",
    "› \n\n  GPT-6.1 Terra low · ~\\repo\n  enter/esc latest",
])
def test_now_reads_only_live_idle_codex_and_never_keys_out_of_scrollback(scenario, capsys, scroll):
    hc = scenario("idle")
    hc.sol_orch["status"] = "idle"
    live = hc.read

    def read(name, lines):
        if scroll:
            # Even an old prompt that looks empty cannot authorize a send.
            return host.ReadText(scroll, how="screen")
        if lines:
            return host.ReadText("  ↓ Back to bottom · esc\n  enter/esc latest", how="screen")
        return live(name, lines)

    def send(name, text, **kwargs):
        hc.calls.append(text)
        hc.accept()
        return host.SendResult(started=True, status="working", turn=8, ended=False, reason=None)

    hc.read, hc.send_checked = read, send
    code = say.say("sol-orch", BODY, now=True)
    path, = hc.outbox.glob("*.json")
    assert not hc.keys
    if scroll:
        assert code == 1 and not hc.calls
        assert "scrolled" in capsys.readouterr().out
        assert record(path)["state"] == "failed" and record(path)["no_send"]
        assert say.retry_pending() == 0 and not hc.calls and not hc.keys
    else:
        assert code == 0 and record(path)["delivered"] and hc.calls == [TEXT]


@pytest.mark.parametrize("case", ["wrapped", "other title", "dialog", "slow history", "slow roster"])
def test_idle_codex_checks_the_bound_visible_composer(scenario, case):
    hc = scenario(case)
    hc.sol_orch.update(status="idle", title="Generate transport echo test | herdr-orchestration")
    path = say_outbox._write_outbox("dev__lead", "dev-lead", "dev-sol-orch", BODY, TEXT, session_id=SID)
    proof = say_proof.capture(path, hc.sol_orch, hc.lead, TEXT)
    say_outbox._write_state(path, "uncertain", proof=proof)
    hc.draft = ENVELOPE + "\n"
    # Q-2927, 80 columns. The separator that introduces the title can wrap
    # with the title itself; scrollback evidence is covered separately.
    footer = ("  GPT-6.1 Terra low · ~\\Documents\\Projects\\herdr-orchestration\\.artifacts\\Q-2927\n"
              "  · Generate transport echo test\n"
              "                                                    ⚠ 3 warnings · f2 to view")
    if case == "other title":
        hc.sol_orch["title"] = "Another title | herdr-orchestration"
    elif case == "dialog":
        footer += "\n  Allow this command?"
    elif case.startswith("slow"):
        footer = "  GPT-6.1 Terra low · ~\\repo"

    def lookup(name):
        if case == "slow roster" and hc.now < host.CODEX_ENTER_DEADLINE:
            hc.sleep(15)
        return hc.info(name)

    def read(address, lines):
        if lines and case == "slow history":
            hc.sleep(11)
        return host.ReadText(f"› {hc.draft}\n\n{footer}", complete=True, how="screen")

    def press(member, key):
        hc.press(member, key)
        hc.accept(hc.entered[-1].rstrip())

    detected = host.HcHost("t24")
    detected.info, detected._member_at = lookup, hc._member_at
    detected.read_address, detected.press = read, press
    result, _ = say._wait_bound_codex(detected, path, record(path), hc.lead, "› Ask Codex to do anything", False)
    if case in {"other title", "dialog"}:
        assert result == "uncertain" and not hc.keys
    else:
        assert (result, hc.keys) == ("submitted", ["enter"])
        assert hc.now < host.CODEX_ENTER_DEADLINE


def test_separate_enter_still_staged_is_named_and_never_retried(scenario, capsys):
    hc = scenario("staged")

    def stuck(member, key):
        hc.keys.append(key)
        hc.entered.append(hc.draft)
        return True

    hc.press = stuck
    code, path = hc.dispatch()
    output = capsys.readouterr().out
    assert code == 1 and record(path)["receipt"] == "staged"
    assert "staged" in output and "dev-sol-orch" in output and "uncertain" not in output
    say.retry_pending(record_id=path.stem, force=True)
    assert record(path)["history"][-1]["state"] == "staged"
    assert f"Staged {path.stem} -> dev-sol-orch" in capsys.readouterr().out
    assert not record(path)["delivered"] and hc.calls == [TEXT]
    assert hc.keys == ["enter"] and hc.entered == [ENVELOPE + "\n"]


@pytest.mark.parametrize("change", ["logged", "edited", "replaced", "partial"])
def test_enter_rechecks_after_marking_intent(scenario, monkeypatch, change):
    hc = scenario(change)
    write = say_outbox._write_state

    def race(*args, **kwargs):
        write(*args, **kwargs)
        if kwargs.get("enter_used"):
            if change == "logged":
                hc.accept()
            elif change == "edited":
                hc.draft += "someone else"
            elif change == "replaced":
                hc.sol_orch["created_ms"] += 1
            else:
                with hc.log.open("ab") as stream:
                    stream.write(b"{")

    monkeypatch.setattr(say_outbox, "_write_state", race)
    code, path = hc.dispatch()
    assert record(path)["enter_used"] and not hc.keys
    assert (code == 0) == record(path)["delivered"] == (change == "logged")


def test_crash_at_enter_cannot_replay_key_or_paste(scenario):
    hc = scenario("crash")

    def crash(member, key):
        assert record(next(hc.outbox.glob("*.json")))["enter_used"]
        hc.keys.append(key)
        raise KeyboardInterrupt

    hc.press = crash
    with pytest.raises(KeyboardInterrupt):
        hc.dispatch()
    path, = hc.outbox.glob("*.json")
    say.retry_pending(record_id=path.stem, force=True)
    assert record(path)["enter_used"] and not record(path)["delivered"]
    hc.accept()
    say.retry_pending(record_id=path.stem)
    assert record(path)["delivered"] and hc.keys == ["enter"] and hc.calls == [TEXT]


@pytest.mark.parametrize("before,after,sent", [
    ("done", "idle", True), ("idle", "done", True), ("idle", "idle", True),
    ("done", "working", False), ("idle", "working", False), ("working", "done", False), ("idle", "blocked", False)])
def test_a_look_at_a_finished_seat_does_not_refuse_the_send(monkeypatch, before, after, sent):
    # 23 Dec 11:54, live: every message to t10y and t112 was refused this way.
    seat = dict(name="dev-sol2", team="dev", role="sol2", kind="codex", address="t9", created_ms=5,
                session_id="s1", pid=7, turn=3, status=before)
    hc, calls = host.HcHost.__new__(host.HcHost), []
    monkeypatch.setattr(hc, "_member_named", lambda name: dict(seat, status=after), raising=False)
    def run(*args, **kwargs):
        calls.append(args)
        raise OSError("transport reached")
    monkeypatch.setattr(hc, "_run", run, raising=False)
    if sent:
        hc.send_checked("dev-sol2", "text", expected_member=seat)
    else:
        with pytest.raises(host.SendNotAttempted):
            hc.send_checked("dev-sol2", "text", expected_member=seat)
    assert bool(calls) is sent


@pytest.mark.parametrize("reason,refusals,looks,typed", [
    (host.RECEIVER_MOVED_ON, 1, 2, 1), (host.RECEIVER_MOVED_ON, 9, 3, 0),
    ("receiver changed before conditional send", 9, 1, 0)])
def test_a_seat_that_moves_on_gets_a_second_look_and_one_copy(scenario, reason, refusals, looks, typed):
    # 23 Dec 11:59 and 12:39, live: t10v finished its turn between look and send.
    hc = scenario("moved")
    real, seen = hc.send_checked, []

    def send(name, text, **kwargs):
        seen.append(name)
        if len(seen) <= refusals:
            raise host.SendNotAttempted(reason)
        return real(name, text, **kwargs)

    hc.send_checked = send
    _, path = hc.dispatch()
    assert len(seen) == looks and len(hc.calls) == typed and len(list(path.parent.glob("*.json"))) == 1
    assert (record(path)["state"] == "pending") is (typed == 0)


@pytest.mark.parametrize("change,reason", [
    ({"turn": 4}, host.RECEIVER_MOVED_ON), ({"status": "working"}, host.RECEIVER_MOVED_ON),
    ({"session_id": "s2"}, "receiver changed before conditional send"),
    ({"pid": 8, "turn": 4}, "receiver changed before conditional send")])
def test_another_session_is_never_called_the_same_seat(monkeypatch, change, reason):
    seat = dict(name="dev-sol2", team="dev", role="sol2", kind="codex", address="t9", created_ms=5,
                session_id="s1", pid=7, turn=3, status="idle")
    hc = host.HcHost.__new__(host.HcHost)
    monkeypatch.setattr(hc, "_member_named", lambda name: dict(seat, **change), raising=False)
    with pytest.raises(host.SendNotAttempted, match=reason):
        hc.send_checked("dev-sol2", "text", expected_member=seat)


@pytest.mark.parametrize("options", [{}, {"force": True}, {"control": True}, {"now": True}])
@pytest.mark.parametrize("moment", ["before the second look", "during the second send"])
@pytest.mark.parametrize("swap", [{"pid": 43}, {"session_id": "replacement"}, {"created_ms": 123457}])
@pytest.mark.parametrize("to_lead", [False, True])
def test_a_second_look_never_reaches_a_replacement(scenario, options, moment, swap, to_lead):
    # Astra, 23 Dec: the retry looked the name up again and took whoever had it.
    if to_lead and "now" in options:
        pytest.skip("only the lead may use --now")
    hc = scenario("swap")
    if to_lead:
        hc.lead.update(role="sol-orch", name="dev-sol-orch")
        hc.sol_orch.update(role="lead", name="dev-lead")
    real, looks = hc.send_checked, []

    def send(name, text, **kwargs):
        looks.append(name)
        if len(looks) == 1:
            hc.sol_orch["turn"] += 1
            try:
                return real(name, text, **kwargs)
            finally:
                if moment == "before the second look":
                    hc.sol_orch.update(swap)
        hc.sol_orch.update(swap)
        return real(name, text, **kwargs)

    hc.send_checked = send
    before = set(hc.outbox.parent.glob("*/*.json"))
    code = say.say("lead" if to_lead else "sol-orch", BODY, **options)
    path, = set(hc.outbox.parent.glob("*/*.json")) - before
    real_control = bool(options.get("control") or options.get("now"))
    expected_looks = 1 if moment == "before the second look" or real_control else 2
    assert len(looks) == expected_looks
    assert code == 1 and not hc.calls and not hc.keys and record(path)["state"] == "pending"


def test_the_same_seat_on_a_new_turn_gets_exactly_one_copy(scenario):
    hc = scenario("turn")
    hc.before_transport = lambda: hc.sol_orch.update(turn=8)
    _, path = hc.dispatch()
    assert hc.calls == [TEXT] and record(path)["state"] != "pending"
