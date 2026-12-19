"""Q-2011: stale outbox briefs/redirects must not replay after equivalent delivery or completion."""
from __future__ import annotations

import datetime
import json
import os
import time
import types
import uuid
from pathlib import Path

import pytest

from hx import host, say
from hx.__main__ import main


NOW = datetime.datetime(2026, 12, 19, 12, 0, 0, tzinfo=datetime.timezone.utc)
EMPTY_COMPOSER = {
    "codex": "\u276f \n\n  gpt-5.2-codex high \u00b7 91% context left",
    "devin": "\u2757 \n" + "\u2500" * 20 + "\nSWE-2 High \u00b7 accept edits",
    "opencode": "\u2503  \nBuild \u00b7 opencode",
}


def iso(seconds: float = 0) -> str:
    return (NOW + datetime.timedelta(seconds=seconds)).isoformat()


def _member(name: str, role: str | None = None, kind: str = "codex", status: str = "idle", address: str = "t1", session_id: str | None = None):
    team = name.rsplit("-", 1)[0]
    return host.Member(
        name=name, team=team, role=role or name.rsplit("-", 1)[-1], kind=kind,
        status=status, cwd="C:\\repo", address=address, session_id=session_id or f"ses-{name}",
        session_reason=None, focused=None, turn=4,
    )


class FakeHc:
    def __init__(self):
        self.members = {
            "dev-codex": _member("dev-codex", address="t9"),
            "dev-lead": _member("dev-lead", role="lead", kind="claude", address="t24"),
            "dev-opencode": _member("dev-opencode", kind="opencode", address="t13", status="idle", session_id="ses-opencode"),
            "dev-sol2": _member("dev-sol2", address="t80"),
        }
        self.own_member = self.members["dev-codex"]
        self.sent = []

    def own(self):
        return self.own_member

    def all_members(self):
        return list(self.members.values())

    def team(self, prefix):
        return {m["name"]: m for m in self.members.values() if m["name"].startswith(prefix)}

    def info(self, name):
        return self.members[name]

    def send(self, name, text):
        return 0

    def send_checked(self, name, text, **kwargs):
        self.sent.append((name, text))
        sent_turn = self.members[name]["turn"]
        self.members[name]["turn"] += 1
        return host.SendResult(started=True, status=self.members[name]["status"],
                               turn=sent_turn, ended=False, reason=None)

    def send_slash(self, member, command):
        return True

    def read(self, name, lines=200):
        return EMPTY_COMPOSER.get(self.members[name]["kind"], "some output\n>")

    def press(self, member, *keys):
        return True


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    clock = {"now": NOW}

    class Clock(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            current = clock["now"]
            return current.astimezone(tz) if tz else current.replace(tzinfo=None)

    monkeypatch.setattr(say.datetime, "datetime", Clock)
    hc = FakeHc()
    monkeypatch.setenv("HC_TERMINAL_ID", "t9")
    monkeypatch.setenv("HX_PROJECT_ROOT", str(tmp_path))
    monkeypatch.setenv("HX_LEDGER_PATH", str(tmp_path / ".hx" / "ledger.json"))
    monkeypatch.setenv("HX_LOCK_PATH", str(tmp_path / ".hx" / "ledger.lock"))
    monkeypatch.setattr(host, "detect", lambda: hc)
    monkeypatch.setattr(say, "_under_pressure", lambda name: False)
    monkeypatch.setattr(say, "_over_pace", lambda *args, **kwargs: False)
    monkeypatch.setattr(say, "_validate_brief_for_receiver", lambda *args, **kwargs: None)
    monkeypatch.setattr(say, "_validate_report_owner", lambda *args, **kwargs: None)
    policy = {"lead_role": "lead", "say": {"work_ttl_seconds": 86400, "pending_max_age_s": 1800,
                                            "resubmit_wait_seconds": 0.01}}
    monkeypatch.setattr(say, "_policy", lambda: policy)
    return types.SimpleNamespace(hc=hc, tmp=tmp_path, clock=clock, policy=policy)


def _write_record(root: Path, *, body: str, state: str = "pending",
                  sender: str = "dev-codex", target: str = "dev-opencode",
                  session_id: str | None = "ses-opencode", task_id: str | None = "Q-2004",
                  created_at: str | None = None, expires_at: str | None = None,
                  message_id: str | None = None, delivered: bool = False,
                  history: list | None = None, **extra) -> Path:
    message_id = message_id or uuid.uuid4().hex
    if created_at is None:
        created_at = iso(-300)
    sender_key = sender.replace("-", "__", 1)
    record = {
        "id": message_id, "sender": sender, "sender_key": sender_key, "target": target,
        "body": body, "text": f"[team from {sender}] {body}", "created_at": created_at,
        "updated_at": created_at, "state": state, "delivered": delivered,
        "delivered_at": created_at if delivered else None, "session_id": session_id,
        "task_id": task_id, "expires_at": expires_at,
        "history": history if history is not None else [{"state": "held", "at": created_at}],
    }
    record.update(extra)
    directory = root / ".hx" / "outbox" / sender_key
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{message_id}.json"
    path.write_text(json.dumps(record, indent=2), encoding="utf-8")
    return path


def _ledger(root: Path, **statuses: str) -> None:
    tasks = {task_id: {"id": task_id, "status": status, "owner": "dev-codex",
                        "files": [], "updated": iso(-1000)} for task_id, status in statuses.items()}
    path = root / ".hx" / "ledger.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"rev": 1, "tasks": tasks}), encoding="utf-8")


def _data(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _delivered_record(root: Path, *, body: str, created_at: str | None = None,
                      **kwargs) -> Path:
    return _write_record(
        root, body=body, state="delivered", delivered=True,
        created_at=created_at or iso(-100), delivered_at=created_at or iso(-100),
        receipt="submitted", receipt_evidence={"sent_turn": 5, "samples": []},
        task_id=kwargs.pop("task_id", "Q-2004"), **kwargs)


def test_q2004_held_pointer_never_replays_after_equivalent_brief_delivered(env, capsys):
    old_body = "New brief: read C:\\repo\\.hx\\briefs\\q2004-board-cleanup.md and do exactly that."
    new_body = "New brief: read C:/repo/.hx/briefs/q2004-board-cleanup.md and do exactly that."
    old = _write_record(
        env.tmp, body=old_body, state="pending", created_at=iso(-600),
        expires_at=iso(86400), task_id="Q-2004", session_id="ses-opencode", message_id="q2004old",
        history=[{"state": "held", "at": iso(-600)}])
    assert say.say("opencode", new_body, task="Q-2004") == 0
    assert len(env.hc.sent) == 1
    new = next(path for path in old.parent.glob("*.json") if path != old)
    assert _data(new)["state"] == "delivered"
    assert _data(old)["state"] == "pending"
    before = _data(old)
    capsys.readouterr()
    assert say.retry_pending() == 0
    assert len(env.hc.sent) == 1
    after = _data(old)
    assert after["state"] in {"expired", "cancelled"}
    assert "equivalent" in json.dumps(after).lower() or "delivered" in json.dumps(after).lower()
    assert after["created_at"] == before["created_at"]
    assert after["expires_at"] == before["expires_at"]
    assert any(entry.get("state") == "held" for entry in after["history"])
    assert any("equivalent" in str(entry.get("note", "")).lower() or "delivered" in str(entry.get("note", "")).lower()
               for entry in after["history"])


def test_old_uncertain_same_intent_is_terminal_when_newer_delivery_receipt_verified(env):
    body = "New brief: read .hx/briefs/q2004-board-cleanup.md and do exactly that."
    evidence = {"sent_turn": None, "samples": [{"probe": "old-uncertain"}]}
    old = _write_record(
        env.tmp, body=body, state="uncertain", created_at=iso(-7200), expires_at=iso(86400),
        session_id="ses-opencode",
        history=[{"state": "held", "at": iso(-7200)}, {"state": "uncertain", "at": iso(-7000), "note": "send raised"}],
        receipt_evidence=evidence, note="send raised")
    _delivered_record(env.tmp, body=body, created_at=iso(-3600), session_id="ses-opencode")
    assert say.retry_pending() == 0
    assert env.hc.sent == []
    after = _data(old)
    assert after["state"] in {"expired", "cancelled"}
    assert after["receipt_evidence"] == evidence
    assert "send raised" in json.dumps(after)
    assert after["created_at"] == iso(-7200) and after["expires_at"] == iso(86400)
    states = [entry.get("state") for entry in after["history"]]
    assert "held" in states and "uncertain" in states
    assert "equivalent" in json.dumps(after).lower() or "delivered" in json.dumps(after).lower()


@pytest.mark.parametrize("state", ["pending", "uncertain"])
def test_stale_redirect_after_explicit_verified_task_completion_never_sends(env, state):
    _ledger(env.tmp, **{"Q-2004": "done"})
    path = _write_record(
        env.tmp, body="Redirect: Q-2004 is finished; stop following the old route.", state=state,
        created_at=iso(-300), expires_at=iso(86400), task_id="Q-2004", session_id="ses-opencode")
    before = _data(path)
    assert say.retry_pending() == 0
    assert env.hc.sent == []
    after = _data(path)
    assert after["state"] in {"cancelled", "expired"}
    assert "Q-2004" in str(after.get("note")) or "closed" in str(after.get("note"))
    assert after["created_at"] == before["created_at"] and after["expires_at"] == before["expires_at"]
    assert after["history"]


def test_completion_is_not_inferred_from_idle_sleep_turn_change_or_text(env):
    _ledger(env.tmp, **{"Q-2005": "in_progress"})
    path = _write_record(
        env.tmp, body="Redirect: Q-2005 is done in text; still run the open task.", state="pending",
        created_at=iso(-300), expires_at=iso(86400), task_id="Q-2005", session_id="ses-opencode")
    env.clock["now"] = NOW + datetime.timedelta(seconds=600)
    env.hc.members["dev-opencode"]["status"] = "idle"
    env.hc.members["dev-opencode"]["turn"] += 7
    assert say.retry_pending() == 0
    assert len(env.hc.sent) == 1
    assert _data(path)["state"] == "delivered"


def test_sixty_five_old_uncertain_records_expire_visibly_without_replay_or_receipt_loss(env, capsys):
    paths = []
    evidence = {}
    for i in range(65):
        path = _write_record(
            env.tmp, body=f"old uncertain brief {i}", state="uncertain",
            created_at=iso(-3 * 86400), expires_at=iso(-2 * 86400),
            session_id="ses-opencode", message_id=f"old-uncertain-{i}",
            history=[{"state": "held", "at": iso(-3 * 86400)},
                     {"state": "uncertain", "at": iso(-2 * 86400), "note": "send raised"}],
            receipt="uncertain", receipt_evidence={"sent_turn": None, "probe": i}, note="send raised")
        paths.append(path)
        evidence[path] = _data(path)["receipt_evidence"]
    assert say.retry_pending() == 0
    assert env.hc.sent == []
    output = capsys.readouterr().out
    assert output.count("Expired ") == 65
    assert "older uncertain records kept" not in output
    for path in paths:
        record = _data(path)
        assert record["state"] in {"expired", "cancelled"}
        assert record["receipt"] == "uncertain"
        assert record["receipt_evidence"] == evidence[path]
        assert record["created_at"] == iso(-3 * 86400)
        assert record["expires_at"] == iso(-2 * 86400)
        assert [entry.get("state") for entry in record["history"]][:2] == ["held", "uncertain"]
        assert record["history"][-1].get("note")


def test_fresh_and_unexpired_uncertain_records_are_preserved_until_proof_or_expiry(env, capsys):
    fresh_uncertain = _write_record(
        env.tmp, body="fresh uncertain", state="uncertain", created_at=iso(-300),
        expires_at=iso(3600), session_id="ses-opencode", message_id="fresh-uncertain")
    old_unexpired = _write_record(
        env.tmp, body="old but original expiry still future", state="uncertain",
        created_at=iso(-3 * 86400), expires_at=iso(3600), session_id="ses-opencode",
        message_id="old-unexpired")
    fresh_pending = _write_record(
        env.tmp, body="fresh pending", state="pending", created_at=iso(-300),
        expires_at=iso(3600), session_id="ses-opencode", message_id="fresh-pending")
    fresh_pending.unlink()
    before = {path: path.read_bytes() for path in (fresh_uncertain, old_unexpired)}
    assert say.retry_pending() == 1
    assert env.hc.sent == []
    out = capsys.readouterr().out
    assert "2 older uncertain records kept" in out
    for path in (fresh_uncertain, old_unexpired):
        assert _data(path)["state"] == "uncertain"
        assert path.read_bytes() == before[path]
    fresh_pending = _write_record(
        env.tmp, body="fresh pending", state="pending", created_at=iso(-300),
        expires_at=iso(3600), session_id="ses-opencode", message_id="fresh-pending")
    all_before = {path: path.read_bytes() for path in (fresh_uncertain, old_unexpired, fresh_pending)}
    assert say.retry_pending(list_only=True) == 1
    assert env.hc.sent == []
    assert "Pending fresh-pending" in capsys.readouterr().out
    assert all(path.read_bytes() == all_before[path] for path in all_before)


@pytest.mark.parametrize("variant", [
    "unrelated-task", "report", "different-revision", "replacement-session",
    "missing-session", "different-target",
])
def test_non_equivalent_newer_delivered_record_does_not_cancel_old_pending(env, variant):
    old_body = "New brief: read .hx/briefs/q2004-r1.md and do exactly that."
    recent = old_body
    kwargs = {"task_id": "Q-2004", "session_id": "ses-opencode", "body": recent,
              "created_at": iso(-100)}
    if variant == "unrelated-task":
        kwargs.update(task_id="Q-2005", body="New brief: read .hx/briefs/q2005-r1.md and do exactly that.")
    elif variant == "report":
        kwargs.update(body="[team report from dev-codex] Q-2004 done")
    elif variant == "different-revision":
        kwargs.update(body="New brief: read .hx/briefs/q2004-r2.md and do exactly that.")
    elif variant == "replacement-session":
        kwargs.update(session_id="ses-replacement")
    elif variant == "missing-session":
        kwargs.update(session_id=None)
    elif variant == "different-target":
        kwargs.update(target="dev-sol2")
    old = _write_record(
        env.tmp, body=old_body, state="pending", created_at=iso(-600),
        expires_at=iso(3600), task_id="Q-2004", session_id="ses-opencode", message_id=f"old-{variant}")
    newer = _delivered_record(env.tmp, message_id=f"new-{variant}", **kwargs)
    assert say.retry_pending() == 0
    assert len(env.hc.sent) == 1
    assert _data(old)["state"] == "delivered"
    assert _data(newer)["state"] == "delivered"


@pytest.mark.parametrize("proof_state,delivered_flag", [
    ("pending", False), ("accepted", False), ("uncertain", False),
    ("failed", False), ("cancelled", False), ("delivered", False),
])
def test_ambiguous_proof_does_not_reconcile_old_pending_or_uncertain(env, proof_state, delivered_flag):
    body = "New brief: read .hx/briefs/q2004-board-cleanup.md and do exactly that."
    old_pending = _write_record(
        env.tmp, body=body, state="pending", created_at=iso(-600), expires_at=iso(3600),
        task_id="Q-2004", session_id="ses-opencode", message_id="old-p")
    old_uncertain = _write_record(
        env.tmp, body="plain old uncertain", state="uncertain", created_at=iso(-300),
        expires_at=iso(3600), task_id="Q-2004", session_id="ses-opencode", message_id="old-u")
    _write_record(
        env.tmp, body=body, state=proof_state, delivered=delivered_flag, created_at=iso(-100),
        task_id="Q-2004", session_id="ses-opencode", message_id="proof-" + proof_state)
    for path, state in ((old_pending, "pending"), (old_uncertain, "uncertain")):
        record = _data(path)
        action, detail = say._classify_sweep(path, record, state, policy=env.policy, now=NOW)
        assert action != "expire", (proof_state, state, action, detail)
    assert _data(old_pending)["state"] == "pending"
    assert _data(old_uncertain)["state"] == "uncertain"


def test_same_timestamp_or_missing_timestamp_is_not_newer_proof(env):
    body = "New brief: read .hx/briefs/q2004-board-cleanup.md and do exactly that."
    old = _write_record(env.tmp, body=body, state="uncertain", created_at=iso(-100),
                        expires_at=iso(3600), task_id="Q-2004", session_id="ses-opencode",
                        message_id="old-same")
    _delivered_record(env.tmp, body=body, created_at=iso(-100), task_id="Q-2004",
                      session_id="ses-opencode", message_id="new-same")
    action, detail = say._classify_sweep(old, _data(old), "uncertain", policy=env.policy, now=NOW)
    assert action != "expire", (action, detail)
    old_missing = _write_record(env.tmp, body=body, state="uncertain", created_at="",
                                expires_at=iso(3600), task_id="Q-2004", session_id="ses-opencode",
                                message_id="old-missing")
    _delivered_record(env.tmp, body=body, created_at=iso(-100), task_id="Q-2004",
                      session_id="ses-opencode", message_id="new-missing")
    action, detail = say._classify_sweep(old_missing, _data(old_missing), "uncertain",
                                         policy=env.policy, now=NOW)
    assert action != "expire", (action, detail)


def test_explicit_new_dispatch_after_delivered_equivalent_is_sent_once(env):
    body = "New brief: read .hx/briefs/q2004-board-cleanup.md and do exactly that."
    old = _delivered_record(env.tmp, body=body, created_at=iso(-600), task_id="Q-2004",
                            session_id="ses-opencode", message_id="old-delivered")
    new = _write_record(env.tmp, body=body, state="pending", created_at=iso(-60),
                        expires_at=iso(3600), task_id="Q-2004", session_id="ses-opencode",
                        message_id="new-dispatch")
    assert say.retry_pending() == 0
    assert len(env.hc.sent) == 1
    assert _data(new)["state"] == "delivered"
    assert _data(old)["state"] == "delivered"


def test_no_ttl_refresh_when_pending_retry_succeeds(env):
    path = _write_record(env.tmp, body="plain retry", state="pending", created_at=iso(-300),
                         expires_at=iso(3600), task_id="Q-2004", session_id="ses-opencode")
    before = _data(path)
    assert say.retry_pending() == 0
    after = _data(path)
    assert len(env.hc.sent) == 1
    assert after["state"] == "delivered"
    assert after["created_at"] == before["created_at"]
    assert after["expires_at"] == before["expires_at"]


def test_concurrent_active_and_stale_claims_never_duplicate_transport(env):
    body = "New brief: read .hx/briefs/q2004-board-cleanup.md and do exactly that."
    old = _write_record(env.tmp, body=body, state="pending", created_at=iso(-600),
                        expires_at=iso(3600), task_id="Q-2004", session_id="ses-opencode",
                        message_id="old-claim")
    _delivered_record(env.tmp, body=body, created_at=iso(-300), task_id="Q-2004",
                      session_id="ses-opencode", message_id="new-claim")
    assert say._claim(old) == "claimed"
    assert say.retry_pending() == 1
    assert env.hc.sent == []
    assert _data(old)["state"] == "pending"
    say._release_claim(old)
    assert say._claim(old) == "claimed"
    stamp = time.time() - say.CLAIM_STALE_SECONDS - 1
    os.utime(say._claim_path(old), (stamp, stamp))
    assert say.retry_pending() == 1
    assert env.hc.sent == []
    stale = _data(old)
    assert stale["state"] == "uncertain"
    assert "stale delivery claim" in stale["note"]
    assert say.retry_pending() == 0
    assert env.hc.sent == []
    assert _data(old)["state"] in {"expired", "cancelled"}

def test_different_directive_on_same_local_brief_path_is_not_equivalent(env):
    old_body = "New brief: read C:/repo/.hx/briefs/q2004.md and implement revision A only."
    new_body = "New brief: read C:/repo/.hx/briefs/q2004.md and implement revision B only."
    old = _write_record(
        env.tmp, body=old_body, state="pending", created_at=iso(-600), expires_at=iso(3600),
        task_id="Q-2004", session_id="ses-opencode", message_id="old-directive-a")
    new = _delivered_record(
        env.tmp, body=new_body, created_at=iso(-100), task_id="Q-2004",
        session_id="ses-opencode", message_id="new-directive-b")
    assert say._equivalent_delivered_intent(_data(old), _data(new)) is False
    action, detail = say._classify_sweep(
        old, _data(old), "pending", lead_target=False, policy=env.policy, now=NOW)
    assert action != "expire", (action, detail)
    assert say.retry_pending() == 0
    assert len(env.hc.sent) == 1
    assert old_body in env.hc.sent[0][1]
    assert _data(old)["state"] == "delivered"
    assert _data(new)["state"] == "delivered"


def test_same_normalized_brief_matches_only_when_directive_and_path_canonical_match(env):
    old_body = "New brief: read C:\\Repo\\.HX\\Briefs\\Q2004.MD and implement revision A only."
    new_body = "New brief: read c:/repo/.hx/briefs/q2004.md and implement revision A only."
    old = _write_record(
        env.tmp, body=old_body, state="pending", created_at=iso(-600), expires_at=iso(3600),
        task_id="Q-2004", session_id="ses-opencode", message_id="same-brief-old")
    new = _delivered_record(
        env.tmp, body=new_body, created_at=iso(-100), task_id="Q-2004",
        session_id="ses-opencode", message_id="same-brief-new")
    assert say._equivalent_delivered_intent(_data(old), _data(new)) is True
    action, detail = say._classify_sweep(
        old, _data(old), "queued-busy", lead_target=False, policy=env.policy, now=NOW)
    assert action == "expire", (action, detail)
    assert "equivalent" in detail.lower()
    assert say.retry_pending() == 0
    assert env.hc.sent == []
    assert _data(old)["state"] in {"expired", "cancelled"}


@pytest.mark.parametrize("revision_case", ["different", "missing"])
def test_unproven_or_different_revision_metadata_does_not_treat_new_bytes_as_old(env, revision_case):
    body = "New brief: read C:/repo/.hx/briefs/q2004.md and implement revision A only."
    old = _write_record(
        env.tmp, body=body, state="pending", created_at=iso(-600), expires_at=iso(3600),
        task_id="Q-2004", session_id="ses-opencode", message_id="old-revision-meta",
        reference="ref-1", **({"revision": "r1"} if revision_case == "missing" else {}))
    new_kwargs = {"reference": "ref-1"}
    if revision_case == "different":
        new_kwargs["revision"] = "r2"
    new = _delivered_record(
        env.tmp, body=body, created_at=iso(-100), task_id="Q-2004",
        session_id="ses-opencode", message_id="new-revision-meta", **new_kwargs)
    assert say._equivalent_delivered_intent(_data(old), _data(new)) is False
    assert say.retry_pending() == 0
    assert len(env.hc.sent) == 1
    assert _data(old)["state"] == "delivered"
    assert _data(new)["state"] == "delivered"


@pytest.mark.parametrize("variant", ["delivered-flag-false", "accepted-receipt", "other-role"])
def test_receipt_and_role_proof_cases_do_not_equate(env, variant):
    body = "New brief: read C:/repo/.hx/briefs/q2004.md and implement revision A only."
    old = _write_record(
        env.tmp, body=body, state="pending", created_at=iso(-600), expires_at=iso(3600),
        task_id="Q-2004", session_id="ses-opencode", message_id="old-proof")
    if variant == "delivered-flag-false":
        new = _write_record(
            env.tmp, body=body, state="delivered", delivered=False, created_at=iso(-100),
            task_id="Q-2004", session_id="ses-opencode", message_id="new-proof")
    elif variant == "accepted-receipt":
        new = _write_record(
            env.tmp, body=body, state="accepted", delivered=False, receipt="kept",
            created_at=iso(-100), task_id="Q-2004", session_id="ses-opencode", message_id="new-proof")
    else:
        new = _delivered_record(
            env.tmp, body=body, created_at=iso(-100), task_id="Q-2004",
            session_id="ses-opencode", target="dev-sol2", message_id="new-proof")
    assert say._equivalent_delivered_intent(_data(old), _data(new)) is False
    assert say.retry_pending() == 0
    assert len(env.hc.sent) == 1
    assert _data(old)["state"] == "delivered"


def test_lead_report_sweep_with_unresolved_role_is_not_expired_as_worker_record(env, capsys):
    _ledger(env.tmp, **{"Q-2004": "done"})
    path = _write_record(
        env.tmp, body="[team report from dev-codex] STATUS: done. WHY: fixture.", sender="dev-codex",
        target="dev-lead", state="uncertain", created_at=iso(-300), expires_at=iso(-60),
        task_id="Q-2004", session_id="ses-dev-lead", message_id="lead-report-unresolved",
        receipt_evidence={"sent_turn": None, "samples": []})
    before = path.read_bytes()
    assert say.retry_pending() == 1
    assert env.hc.sent == []
    assert _data(path)["state"] == "uncertain"
    assert path.read_bytes() == before
    output = capsys.readouterr().out
    assert "1 older uncertain records kept" in output
    assert "Expired " not in output

