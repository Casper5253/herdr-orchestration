from __future__ import annotations

import json

import pytest

from hx import host, muse, say_routing, usage
from test_muse import CREDS, FakeMailbox, _cfg, _mail
from test_q2018_busy_codex import SID, scenario  # noqa: F401


def _member(name: str, role: str, kind: str, address: str) -> host.Member:
    return host.Member(
        name=name, team="dev", role=role, kind=kind, status="idle", cwd="repo",
        address=address, session_id=None, session_reason=None, focused=None, turn=1,
    )


def test_muse_mail_to_lead_routes_from_the_lead_and_muse_service_only():
    policy = usage.load_policy()
    lead = _member("dev-lead", "lead", "claude", "t24")
    watcher = _member("dev-muse", "muse", "service", "t30")
    sol_orch = _member("dev-sol-orch", "sol-orch", "codex", "t10n")
    sol1 = _member("dev-sol1", "sol1", "codex", "t134")
    roster = {member["name"]: member for member in (lead, watcher, sol_orch, sol1)}
    mail = "[muse] Q-1154 (status) [Q-1154] check the plan: team, please check the plan."

    assert say_routing._v1_route_refusal(lead, lead, mail, policy, roster) is None
    assert say_routing._v1_route_refusal(watcher, lead, mail, policy, roster) is None
    assert "lead cannot message lead" in say_routing._v1_route_refusal(
        lead, lead, "ordinary self message", policy, roster)
    assert say_routing._v1_route_refusal(sol1, lead, mail, policy, roster) is not None
    assert say_routing._v1_route_refusal(lead, sol1, "Next task.", policy, roster) is None


def test_lead_poll_prints_muse_mail_and_repeat_poll_skips_it(scenario, tmp_path, capsys):
    hc = scenario("q2582-lead")
    journal = tmp_path / "journal.jsonl"

    result = muse.poll(config=_cfg(), credentials_=CREDS, mailbox=FakeMailbox([_mail()]), journal=journal)
    output = capsys.readouterr().out
    assert result["delivered"] == 1 and result["failed"] == 0
    assert "[muse] Q-1154 (status) [Q-1154] check the plan: team, please check the plan." in output
    assert hc.calls == [] and hc.keys == []

    rows = [row for row in muse.read_journal(journal) if row.get("kind") == "inbound"]
    assert [row["status"] for row in rows] == ["pending", "delivered"]
    outbox = hc.root / ".hx" / "outbox" / "dev__lead" / f"{rows[0]['entry']}.json"
    record = json.loads(outbox.read_text(encoding="utf-8"))
    assert record["state"] == "delivered" and record["target"] == "dev-lead"

    repeated = muse.poll(config=_cfg(), credentials_=CREDS, mailbox=FakeMailbox([_mail()]), journal=journal)
    assert repeated["delivered"] == 0 and repeated["skipped"] == 1
    assert "[muse]" not in capsys.readouterr().out
    assert hc.calls == []


def test_watcher_service_delivers_muse_mail_once_to_lead(scenario, tmp_path, capsys):
    hc = scenario("q2582-watch")
    hc.lead.update(name="dev-muse", team="dev", role="muse", kind="service",
                   address="t30", pid=43, session_id=None, session_reason=None)
    hc.sol_orch.update(name="dev-lead", team="dev", role="lead", kind="codex",
                       address="t8m", pid=42, status="working", turn=7,
                       session_id=SID, session_reason="v2 binding")

    def send_checked(name, text, **kwargs):
        assert name == "dev-lead"
        hc.calls.append(text)
        hc.accept(f'<hc from="t30 dev-muse">{text}</hc>')
        return host.SendResult(started=True, status="working", turn=7, ended=False, reason=None)

    hc.send_checked = send_checked
    journal = tmp_path / "journal-watch.jsonl"
    result = muse.poll(config=_cfg(), credentials_=CREDS, mailbox=FakeMailbox([_mail()]), journal=journal)
    assert result["delivered"] == 1 and result["failed"] == 0
    assert len(hc.calls) == 1 and hc.calls[0].startswith("[team from dev-muse] [muse] Q-1154")
    assert hc.keys == []
    rows = [row for row in muse.read_journal(journal) if row.get("kind") == "inbound"]
    assert [row["status"] for row in rows] == ["pending", "delivered"]
    outbox = hc.root / ".hx" / "outbox" / "dev__muse" / f"{rows[0]['entry']}.json"
    record = json.loads(outbox.read_text(encoding="utf-8"))
    assert record["state"] == "delivered" and record["target"] == "dev-lead"

    repeated = muse.poll(config=_cfg(), credentials_=CREDS, mailbox=FakeMailbox([_mail()]), journal=journal)
    assert repeated["delivered"] == 0 and repeated["skipped"] == 1
    assert len(hc.calls) == 1

def test_lead_poll_outbox_prevents_reprint_after_journal_interruption(
        scenario, tmp_path, capsys, monkeypatch):
    scenario("q2582-retry")
    journal = tmp_path / "journal-retry.jsonl"
    append = muse.append_journal

    def interrupt(record, path):
        if record.get("status") == "delivered":
            raise KeyboardInterrupt
        return append(record, path)

    monkeypatch.setattr(muse, "append_journal", interrupt)
    with pytest.raises(KeyboardInterrupt):
        muse.poll(config=_cfg(), credentials_=CREDS, mailbox=FakeMailbox([_mail()]), journal=journal)
    assert "[muse] Q-1154" in capsys.readouterr().out

    monkeypatch.setattr(muse, "append_journal", append)
    result = muse.poll(config=_cfg(), credentials_=CREDS, mailbox=FakeMailbox([_mail()]), journal=journal)
    assert result["delivered"] == 1 and result["failed"] == 0
    assert "[muse]" not in capsys.readouterr().out
    rows = [row for row in muse.read_journal(journal) if row.get("kind") == "inbound"]
    assert rows[-1]["status"] == "delivered"