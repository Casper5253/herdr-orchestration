"""Q-2018 red gate. Drive the v1 send and retry paths with synthetic seats and rollouts."""
from __future__ import annotations

import datetime as dt
import json
import os
from pathlib import Path
import subprocess
import time

import pytest

from hx import host, ledger, say, seat_memory


SID = "11111111-2222-4333-8444-555555555555"
BODY = "Preserve two words and continue."
TEXT = f"[team from dev-lead] {BODY}"
ENVELOPE = f'<hc from="t24 dev-lead">{TEXT}</hc>'
FOOTER = "  gpt-5.2-codex high · 91% context left\n  tab to queue message\n"


class DeliveryGap(AssertionError):
    """Only an observed contract mismatch is expected. Fixture errors must stay red."""


def expect(observed, required):
    if observed != required:
        raise DeliveryGap(f"observed {observed!r}, required {required!r}")


def seat(role, address, pid):
    return host.Member(
        name=f"dev-{role}", team="dev", role=role, kind="codex" if role == "sol-orch" else "claude",
        status="working", address=address, turn=7, pid=pid, created_ms=123456,
        session_id=SID if role == "sol-orch" else "synthetic-lead", session_reason="v2 binding",
        focused=False, cwd="synthetic",
    )


class BusySolOrch(host.HcHost):
    """Use real conditional send checks. Stop at the hc process boundary."""

    def __init__(self, root):
        super().__init__("t24")
        self.root = root
        self.lead = seat("lead", "t24", 41)
        self.sol_orch = seat("sol-orch", "t8m", 42)
        self.outbox = root / ".hx" / "outbox" / "dev__lead"
        self.log = root / "sessions" / f"rollout-2026-12-19T12-00-00-{SID}.jsonl"
        self.log.parent.mkdir(parents=True, exist_ok=True)
        if not self.log.exists():
            self.append("session_meta", {"id": SID, "cwd": "synthetic"})
        self.calls = []
        self.keys = []
        self.draft = self.history = self.queue = ""
        self.before_transport = self.on_transport = self.on_settle = None
        self.lost_reply = False
        self.now = 0.0
        self.submits = 0

    def append(self, kind, payload):
        row = dict(type=kind, payload=payload, timestamp=dt.datetime.now(dt.timezone.utc).isoformat())
        with self.log.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row) + "\n")

    def accept(self, text=ENVELOPE, *, aliases=False):
        self.append("event_msg", {"type": "user_message", "message": text})
        if aliases:
            self.user_message(text)

    def user_message(self, text=ENVELOPE):
        self.append("response_item", {"type": "message", "role": "user",
                                      "content": [{"type": "input_text", "text": text}]})

    def sleep(self, seconds):
        self.now += seconds
        if self.now > 120:
            pytest.fail("unbounded receipt wait")
        if self.on_settle and self.calls and self.now >= 1:
            callback, self.on_settle = self.on_settle, None
            callback()

    def own(self):
        return self.lead.copy()

    def all_members(self):
        return [self.own(), self.sol_orch.copy()]

    def team(self, prefix):
        return {m["name"]: m for m in self.all_members() if m["name"].startswith(prefix)}

    def info(self, name):
        return self._member_named(name)

    def read(self, name, lines=60):
        # A terminal newline and display padding produce the same frame.
        draft = self.draft.removesuffix("\n")
        frame = f"{self.history}{self.queue}› {draft}\n\n{FOOTER}"
        return host.ReadText(frame, complete=True, how="screen")

    def read_address(self, address, lines):
        assert address == "t8m"
        return self.read("dev-sol-orch", lines)

    def _member_at(self, address):
        assert address == "t8m"
        return self.sol_orch.copy()

    def send_checked(self, name, text, **kwargs):
        if self.before_transport:
            self.before_transport()
        return super().send_checked(name, text, **kwargs)

    def _run(self, *args, **kwargs):
        if args[0] == "keys":
            self.keys.extend(args[2:])
            for key in args[2:]:
                if key == "enter":
                    self.submits += 1
                    self.draft += "\n"
                elif key == "shift+left":
                    self.queue, self.draft = "", ENVELOPE
            return subprocess.CompletedProcess(args, 0, "")
        if args[0] != "send":
            pytest.fail(f"unexpected host operation {args[0]}")
        assert args[1] == "t8m"
        assert args[-2:] == ("--if", "working")
        self.calls.append(args[2])
        if self.on_transport:
            self.on_transport()
        if self.lost_reply:
            raise subprocess.TimeoutExpired("synthetic", 1)
        return subprocess.CompletedProcess(args, 0, '{"started":true,"status":"working","turn":7}')

    def echo(self):
        self.history = f"› {ENVELOPE}\n\n"

    def dispatch(self, body=BODY):
        before = set(self.outbox.glob("*.json"))
        code = say.say("sol-orch", body)
        path, = set(self.outbox.glob("*.json")) - before
        assert record(path)["id"] == path.stem
        return code, path


def record(path):
    return json.loads(path.read_text(encoding="utf-8"))


def no_resend_warning(text):
    return any(term in text.lower() for term in ("do not resend", "do not retry"))


@pytest.fixture
def scenario(monkeypatch, tmp_path):
    monkeypatch.setattr(seat_memory, "record", lambda *a, **k: {"free_gb": 4.0})
    monkeypatch.setenv("HX_POLICY_PATH", str(Path(__file__).parents[1] / "policy.json"))
    monkeypatch.setenv("HC_TERMINAL_ID", "t24")

    def new(name):
        root = tmp_path / name
        hc = BusySolOrch(root)
        for key, path in (("PROJECT_ROOT", root), ("STATE_DIR", root / "state"),
                          ("CODEX_SESSIONS_DIR", root / "sessions"), ("LEASES_PATH", root / "leases.json"),
                          ("LEASES_LOCK_PATH", root / "leases.lock")):
            monkeypatch.setenv("HX_" + key, str(path))
        monkeypatch.setattr(host, "detect", lambda: hc)
        monkeypatch.setattr(time, "monotonic", lambda: hc.now)
        monkeypatch.setattr(time, "sleep", hc.sleep)
        return hc

    return new


@pytest.mark.xfail(strict=True, raises=DeliveryGap,
                   reason="Q-2018: a stripped draft can trigger a second Enter after transport")
def test_busy_sol_orch_enter_becomes_newline_no_second_key(scenario, capsys):
    hc = scenario("newline")

    def early_enter():
        hc.submits += 1
        hc.draft = ENVELOPE + "\n"

    hc.on_transport = early_enter
    code, path = hc.dispatch()
    captured = capsys.readouterr()
    output = captured.out + captured.err
    assert hc.calls == [TEXT] and path.stem in output
    expect((hc.keys, hc.submits, hc.draft), ([], 1, ENVELOPE + "\n"))
    expect((code, record(path)["state"], no_resend_warning(output)), (1, "uncertain", True))


@pytest.mark.xfail(strict=True, raises=DeliveryGap,
                   reason="Q-2018: hx submits during the input owner's paste burst")
def test_busy_paste_burst_delays_the_only_submit(scenario):
    outcomes = {}
    for case in ("unchanged", "edited", "already-accepted"):
        hc = scenario(case)

        def paste():
            hc.draft = ENVELOPE

        def settle():
            # The input owner alone can compare the current revision and submit atomically.
            if case == "edited":
                hc.draft = hc.draft.replace("two words", "twowords")
            elif case == "already-accepted":
                hc.accept()
                hc.draft = ""
            if hc.draft == ENVELOPE:
                hc.submits += 1
                hc.draft = ""
                hc.accept()

        hc.on_transport, hc.on_settle = paste, settle
        code, path = hc.dispatch()
        hc.sleep(1)
        assert hc.calls == [TEXT]
        outcomes[case] = (code, record(path)["delivered"], hc.keys, hc.submits, hc.draft)
    expect(outcomes, {
        "unchanged": (0, True, [], 1, ""),
        "edited": (1, False, [], 0, ENVELOPE.replace("two words", "twowords")),
        "already-accepted": (0, True, [], 0, ""),
    })


@pytest.mark.xfail(strict=True, raises=DeliveryGap,
                   reason="Q-2018: delayed provider acceptance is missed behind a stale frame or lost reply")
def test_delayed_auto_submit_wins_while_draft_still_visible(scenario):
    outcomes = []
    for lost in (False, True):
        hc = scenario(f"lost-{lost}")
        hc.lost_reply = lost
        hc.on_transport = lambda: setattr(hc, "draft", ENVELOPE)
        hc.on_settle = hc.accept
        code, path = hc.dispatch()
        assert hc.calls == [TEXT] and hc.sol_orch["turn"] == 7
        outcomes.append((code, hc.on_settle is None, record(path).get("receipt"), hc.keys))
    expect(outcomes, [(0, True, "steered", [])] * 2)


@pytest.mark.xfail(strict=True, raises=DeliveryGap,
                   reason="Q-2018: an echo earns a receipt and native queue recovery edits the composer")
def test_screen_echo_turn_and_started_cannot_receipt_a_steer(scenario):
    outcomes = {}
    for case in ("echo", "turn", "empty", "queue"):
        hc = scenario(case)
        hc.accept()  # stale matching input before the send cursor
        queue = f"• Queued follow-up inputs\n  ↳ {ENVELOPE}\n    shift+← edit last queued message\n\n"

        def transport():
            if case == "echo":
                hc.echo()
            elif case == "turn":
                hc.sol_orch["turn"] += 1
            elif case == "queue":
                hc.queue = queue

        hc.on_transport = transport
        code, path = hc.dispatch()
        assert hc.calls == [TEXT]
        untouched = hc.queue == (queue if case == "queue" else "")
        outcomes[case] = (code, record(path)["delivered"], hc.keys, untouched)
    expect(outcomes, {case: (1, False, [], True) for case in outcomes})


@pytest.mark.xfail(strict=True, raises=DeliveryGap,
                   reason="Q-2018: busy steering omits the member fence and bypasses unavailable admission")
def test_busy_steer_fences_target_and_ledger_before_send(scenario, monkeypatch):
    outcomes = {}

    def check(hc, case):
        code, path = hc.dispatch()
        assert not hc.keys
        outcomes[case] = (len(hc.calls), code, record(path)["delivered"])

    # Change the live member after route selection, inside the conditional host call.
    for field, value in (("created_ms", 123457), ("pid", 43), ("session_id", "replacement"),
                         ("role", "sol"), ("team", "other"), ("kind", "claude"), ("turn", 8)):
        hc = scenario(field)
        hc.before_transport = lambda key=field, new=value: hc.sol_orch.update({key: new})
        check(hc, field)

    hc = scenario("legacy")
    hc.sol_orch["session_reason"] = "v1 binding accepted by the pid rule"
    check(hc, "legacy")

    admit = ledger.Ledger.admit_delivery

    def change_owner(*args, **kwargs):
        result = admit(*args, **kwargs)
        hc.lead["pid"] += 1
        hc.lead["created_ms"] += 1
        return result

    hc = scenario("owner")
    with monkeypatch.context() as patch:
        patch.setattr(ledger.Ledger, "admit_delivery", change_owner)
        check(hc, "owner")
    assert hc.lead["pid"] != 41

    def unavailable(*args, **kwargs):
        raise OSError("synthetic admission outage")

    hc = scenario("ledger")
    with monkeypatch.context() as patch:
        patch.setattr(ledger.Ledger, "admit_delivery", unavailable)
        check(hc, "ledger")

    def replace_after_send():
        hc.sol_orch["created_ms"] += 1
        hc.accept()
        hc.echo()

    hc = scenario("after")
    hc.on_transport = replace_after_send
    check(hc, "after")
    expect(outcomes, {case: (int(case == "after"), 1, False) for case in outcomes})


@pytest.mark.xfail(strict=True, raises=DeliveryGap,
                   reason="Q-2018: no bound cursor or one-use claim for exact provider inputs")
def test_one_fresh_bound_input_proves_one_intent(scenario):
    outcomes = {}
    for case in ("sender", "space", "newline", "quote", "partial", "rotation"):
        hc = scenario(case)

        def misleading_echo():
            hc.echo()
            if case == "sender":
                hc.accept(ENVELOPE.replace("dev-lead", "dev-sol"))
            elif case == "space":
                hc.accept(ENVELOPE.replace("two words", "two  words"))
            elif case == "newline":
                hc.accept(ENVELOPE.replace("</hc>", "\n</hc>"))
            elif case == "quote":
                hc.append("response_item", {"type": "message", "role": "assistant",
                                            "content": [{"type": "output_text", "text": ENVELOPE}]})
            elif case == "partial":
                with hc.log.open("a", encoding="utf-8") as f:
                    f.write(json.dumps({"type": "event_msg",
                                        "payload": {"type": "user_message", "message": ENVELOPE}}))
            elif case == "rotation":
                hc.log.replace(hc.log.with_suffix(".old"))
                hc.append("session_meta", {"id": SID, "cwd": "synthetic"})
                hc.accept()

        hc.on_transport = misleading_echo
        code, path = hc.dispatch()
        assert hc.calls == [TEXT] and not hc.keys
        outcomes[case] = (code, record(path)["delivered"])
    required = {case: (1, False) for case in outcomes}

    for case in ("one-event", "split-alias", "two-events"):
        hc = scenario(case)
        hc.on_transport = lambda: hc.accept(aliases=case != "split-alias")
        first, original = hc.dispatch()
        if case == "one-event":
            hc.on_transport = None
        elif case == "split-alias":
            # The second representation of the first input lands across the next cursor.
            hc.on_transport = hc.user_message
        second, other = hc.dispatch()
        assert original != other and hc.calls == [TEXT, TEXT] and not hc.keys
        outcomes[case] = (first, record(original)["delivered"], second, record(other)["delivered"])
    required["one-event"] = (0, True, 1, False)
    required["split-alias"] = (0, True, 1, False)
    required["two-events"] = (0, True, 0, True)

    hc = scenario("multiline")
    body = BODY + "\n  Line two."
    hc.on_transport = lambda: hc.user_message(ENVELOPE.replace(BODY, body))
    code, path = hc.dispatch(body)
    assert hc.calls == [TEXT.replace(BODY, body)] and not hc.keys
    outcomes["multiline"] = (code, record(path)["delivered"])
    required["multiline"] = (0, True)
    expect(outcomes, required)


def age_claim(path):
    claim = path.with_suffix(".json.claim")
    if claim.exists():
        os.utime(claim, (1, 1))
    return claim


@pytest.mark.xfail(strict=True, raises=DeliveryGap,
                   reason="Q-2018: intent remains pending at transport and TTL can displace a live owner")
def test_restart_or_competing_sender_never_reenters(scenario, monkeypatch):
    class Interrupted(BaseException):
        pass

    outcomes = {}
    replace = os.replace
    for case in ("before", "after", "receipt"):
        hc = scenario(case)
        interrupted = False

        def interrupt():
            nonlocal interrupted
            interrupted = True
            raise Interrupted

        def transport():
            if case == "after":
                interrupt()
            hc.accept(aliases=True)
            hc.echo()

        def crash_on_commit(src, dst, *args, **kwargs):
            if Path(dst).parent == hc.outbox and Path(dst).suffix == ".json":
                if interrupted:
                    # Model lost process state. Exception cleanup cannot repair disk.
                    raise OSError("no further outbox writes")
                if case == "receipt" and record(Path(src)).get("delivered"):
                    interrupt()
            return replace(src, dst, *args, **kwargs)

        if case == "before":
            hc.before_transport = interrupt
        hc.on_transport = transport
        with monkeypatch.context() as patch:
            patch.setattr(os, "replace", crash_on_commit)
            with pytest.raises(Interrupted):
                hc.dispatch()
        assert interrupted and hc.calls == ([] if case == "before" else [TEXT]) and not hc.keys
        path, = hc.outbox.glob("*.json")
        durable = record(path)["state"] not in ("pending", "queued-busy")
        restarted = scenario(case)  # fresh host with the same outbox and rollout
        age_claim(path)
        say.retry_pending(record_id=path.stem)
        say.retry_pending(record_id=path.stem, force=True)
        assert not restarted.calls and not restarted.keys
        outcomes[case] = (durable, record(path)["delivered"])

    hc = scenario("hung")

    def contend():
        hc.on_transport = None
        path, = hc.outbox.glob("*.json")
        claim = age_claim(path)
        before = path.read_bytes(), claim.exists()
        say.retry_pending(record_id=path.stem, force=True)
        outcomes["hung"] = before == (path.read_bytes(), claim.exists())

    hc.on_transport = contend
    hc.dispatch()
    assert hc.calls == [TEXT] and not hc.keys

    hc = scenario("revoked")

    def revoke():
        path, = hc.outbox.glob("*.json")
        newer = dict(record(path), state="cancelled", note="authority revoked")
        path.write_text(json.dumps(newer), encoding="utf-8")
        hc.accept()
        hc.echo()

    hc.on_transport = revoke
    code, path = hc.dispatch()
    assert hc.calls == [TEXT] and not hc.keys
    outcomes["revoked"] = (code, record(path)["state"])
    expect(outcomes, {"before": (True, False), "after": (True, False), "receipt": (True, True),
                      "hung": True, "revoked": (1, "cancelled")})


@pytest.mark.xfail(strict=True, raises=DeliveryGap,
                   reason="Q-2018: retry keeps an uncertain steer even after exact late proof")
def test_late_proof_closes_original_uncertain_once(scenario, capsys):
    outcomes = {}
    for case in ("match", "reroute", "expired", "gap"):
        hc = scenario(case)
        code, path = hc.dispatch()
        assert code == 1 and record(path)["state"] == "uncertain"
        capsys.readouterr()
        # The sender is the owner here. Repeated sweeps must not repeat a visible alert.
        for _ in range(2):
            say.retry_pending(record_id=path.stem)
        status = capsys.readouterr()
        lines = (status.out + status.err).splitlines()
        assert sum(path.stem in line and no_resend_warning(line) for line in lines) <= 1
        assert not record(path)["delivered"]
        if case == "reroute":
            hc.sol_orch["session_id"] = "replacement"
        elif case == "expired":
            expired = dict(record(path), expires_at="2000-01-01T00:00:00+00:00")
            path.write_text(json.dumps(expired), encoding="utf-8")
        elif case == "gap":
            hc.log.write_text("", encoding="utf-8")
        hc.accept(aliases=True)
        deadline = record(path)["expires_at"]

        def snapshot():
            return {p: p.read_bytes() for p in hc.root.rglob("*") if p.is_file()}

        before = snapshot()
        say.retry_pending(record_id=path.stem, list_only=True)
        assert snapshot() == before
        say.retry_pending(record_id=path.stem, dry_run=True)
        assert snapshot() == before

        say.retry_pending(record_id=path.stem)
        final = record(path)
        say.retry_pending(record_id=path.stem, force=True)
        assert record(path) == final
        assert final["id"] == path.stem and final["expires_at"] == deadline
        assert [p for p in hc.outbox.parent.glob("*/*.json") if record(p).get("sender")] == [path]
        assert hc.calls == [TEXT] and not hc.keys
        submitted = sum(row["state"] == "submitted" for row in final["history"])
        outcomes[case] = (final["delivered"], submitted)
    expect(outcomes, {"match": (True, 1), "reroute": (False, 0), "expired": (False, 0), "gap": (False, 0)})
