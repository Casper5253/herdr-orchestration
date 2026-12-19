"""Tests for hx.muse: the Muse Mail bridge (Q-1154).

Fakes stand in for IMAP and SMTP, so no test touches the network. The journal
lives in the test temp dir; no real mailbox or credential is read.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from email.message import EmailMessage
from pathlib import Path

import pytest

from hx import __main__ as cli
from hx import muse
from hx import say, say_routing

CREDS = ("agents@example.com", "app-pass-secret")
MUSE_ADDR = "muse@muse.ai"


def _cfg(**overrides) -> muse.Config:
    values = dict(address="agents@example.com", muse_address=MUSE_ADDR)
    values.update(overrides)
    return muse.Config(**values)


def _mail(**overrides) -> muse.Inbound:
    values = dict(
        message_id="<m1@muse.ai>",
        sender=f"Muse <{MUSE_ADDR}>",
        subject="[Q-1154] check the plan",
        body="team, please check the plan.",
        auth="mx.google.com; dkim=pass header.d=muse.ai",
        size=28,
    )
    values.update(overrides)
    return muse.Inbound(**values)


class FakeMailbox:
    def __init__(self, messages: list[muse.Inbound]) -> None:
        self.messages = list(messages)
        self.fetches = 0

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        pass

    def fetch(self, limit: int, skip_keys=None) -> tuple[list[muse.Inbound], int]:
        self.fetches += 1
        return self.messages[:limit], len(self.messages)

    def acknowledge(self, _mail):
        pass


class FakeSender:
    def __init__(self) -> None:
        self.messages: list = []

    def send(self, message) -> None:
        self.messages.append(message)


@pytest.fixture(autouse=True)
def _muse_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("HX_MUSE_CONFIG", str(tmp_path / "state" / "muse" / "config.json"))
    monkeypatch.delenv("HX_MUSE_MAIL_USER", raising=False)
    monkeypatch.delenv("HX_MUSE_MAIL_APP_PASSWORD", raising=False)

    def no_legacy_tasks(argv, **_kwargs):
        return subprocess.CompletedProcess(argv, 0, "[]", "")

    monkeypatch.setattr(muse.spawn, "run", no_legacy_tasks)


@pytest.fixture
def journal(tmp_path: Path) -> Path:
    return tmp_path / "journal.jsonl"


def _poll(journal: Path, messages: list[muse.Inbound], *, cfg=None, sent=None, limit=20):
    box = FakeMailbox(messages)
    delivered: list[str] = sent if sent is not None else []
    result = muse.poll(
        config=cfg or _cfg(),
        credentials_=CREDS,
        mailbox=box,
        deliver=delivered.append,
        journal=journal,
        limit=limit,
    )
    return result, delivered, box


def test_poll_delivers_allowed_authenticated_mail(journal: Path) -> None:
    result, sent, _ = _poll(journal, [_mail()])
    assert result["delivered"] == 1
    assert result["quarantined"] == 0
    assert sent and sent[0].startswith("[muse] Q-1154 (status) [Q-1154] check the plan:")
    assert str(journal) in sent[0] and "entry" in sent[0]
    records = muse.read_journal(journal)
    assert [r["status"] for r in records] == ["pending", "delivered"]
    assert records[0]["thread"] == "Q-1154"
    assert records[0]["recipient"] == "agents@example.com"
    assert records[0]["sender"] == "Muse <muse@muse.ai>"


@pytest.mark.parametrize("header", ["In-Reply-To", "References"])
@pytest.mark.parametrize("subject", ["Re: question", "Re: [Q-1238] question, also see Q-7"])
def test_plain_reply_resolves_thread_from_mail_headers(journal, monkeypatch, header, subject):
    root = muse.send("[Q-1238] question", "Any updates?", config=_cfg(), credentials_=CREDS,
                     sender=FakeSender(), journal=journal, kind="question")
    ancestry = root["message_id"]
    if header == "References":
        ancestry = f"<unknown@example.com>\r\n {ancestry}"
    wire = (
        f"Authentication-Results: mx.google.com; dmarc=pass\r\n"
        f"From: {MUSE_ADDR}\r\n"
        f"Message-ID: <plain@muse.ai>\r\n"
        f"Subject: {subject}\r\n"
        f"{header}: {ancestry}\r\n\r\n"
        "The update is ready.\r\n"
    ).encode()

    outcome, delivered = _imap_poll(journal, monkeypatch, FakeImap(wire))

    assert outcome["delivered"] == 1
    assert delivered[0].startswith(f"[muse] Q-1238 (answer) {subject}: The update is ready.")
    record = muse.read_journal(journal)[-1]
    assert record["thread"] == "Q-1238"
    assert record["message_kind"] == "answer"
    assert record["envelope"] is None


def test_plain_reply_can_reference_inbound_mail_in_the_same_poll(journal):
    root = _mail()
    reply = _mail(message_id="<reply@muse.ai>", subject="Follow-up", in_reply_to=root.message_id)
    outcome, delivered, _ = _poll(journal, [root, reply])

    assert outcome["delivered"] == 2
    assert delivered[1].startswith("[muse] Q-1154 (answer) Follow-up:")
    assert muse.read_journal(journal)[-1]["message_kind"] == "answer"


@pytest.mark.parametrize("subject, direct, references", [
    ("No item", "<missing@muse.ai>", ""),
    ("See Q-1154", "", ""),
    ("Two headers", "<first@muse.ai>", "<second@muse.ai>"),
    ("[Q-9999] Conflicting subject", "<first@muse.ai>", ""),
    ("[Q-1154] and [Q-9999]", "", ""),
])
def test_unknown_or_ambiguous_thread_is_forwarded_without_ref(journal, subject, direct, references):
    _poll(journal, [
        _mail(message_id="<first@muse.ai>"),
        _mail(message_id="<second@muse.ai>", subject="[Q-9999] another item"),
    ])
    outcome, delivered, _ = _poll(journal, [
        _mail(subject=subject, in_reply_to=direct, references=references),
    ])

    assert outcome["delivered"] == 1
    assert delivered[0].startswith(f"[muse] no ref (status) {subject}:")
    record = muse.read_journal(journal)[-1]
    assert record["thread"] is None
    assert record["message_kind"] == "status"


def test_poll_quarantines_unknown_sender(journal: Path) -> None:
    result, sent, _ = _poll(journal, [_mail(sender="Mallory <mallory@example.com>")])
    assert result["delivered"] == 0
    assert result["quarantined"] == 1
    assert sent == []
    records = muse.read_journal(journal)
    assert records[0]["status"] == "quarantined"
    assert records[0]["reason"] == "sender not allowed"


def test_poll_quarantines_missing_authentication(journal: Path) -> None:
    result, sent, _ = _poll(journal, [_mail(auth="mx.google.com; spf=fail")])
    assert result["quarantined"] == 1
    assert sent == []
    assert muse.read_journal(journal)[0]["reason"] == "no trusted DMARC or aligned DKIM pass"


@pytest.mark.parametrize(
    ("result", "accepted"),
    [
        ("dkim=pass header.d=other.example", False),
        ("spf=pass smtp.mailfrom=muse.ai", False),
        ("dmarc=pass header.from=muse.ai", True),
        ("dkim=pass header.d=muse.ai", True),
        ('dkim=pass (verified) header.d="relay.muse.ai"', True),
        ("dkim=pass header.d=notmuse.ai", False),
        ("dkim=fail header.d=muse.ai (internal dmarc=pass)", False),
    ],
)
def test_provider_authentication_policy(journal: Path, result: str, accepted: bool) -> None:
    outcome, delivered, _ = _poll(journal, [_mail(auth=f"mx.google.com; {result}")])
    assert outcome["delivered"] == int(accepted)
    assert bool(delivered) is accepted


def test_poll_quarantines_mail_without_message_id(journal: Path) -> None:
    result, sent, _ = _poll(journal, [_mail(message_id="")])
    assert result["quarantined"] == 1
    assert sent == []
    assert "Message-ID" in (muse.read_journal(journal)[0]["reason"] or "")


def test_poll_is_idempotent_by_message_id(journal: Path) -> None:
    first, sent, _ = _poll(journal, [_mail()])
    second, sent2, _ = _poll(journal, [_mail()], sent=sent)
    assert first["delivered"] == 1
    assert second["fetched"] == 1
    assert second["delivered"] == 0
    assert second["skipped"] == 1
    assert len(sent2) == 1
    assert len(muse.read_journal(journal)) == 2


def test_poll_strips_quoted_history(journal: Path) -> None:
    body = "Please run the suite.\nOn Fri, Nov 27, 2026 at 10:00 AM Muse <muse@muse.ai> wrote:\n> old line\n> old line two"
    _poll(journal, [_mail(body=body)])
    record = muse.read_journal(journal)[0]
    assert record["body"] == "Please run the suite."


def test_poll_caps_message_size(journal: Path) -> None:
    result, sent, _ = _poll(journal, [_mail(body="x" * 200, size=200)], cfg=_cfg(max_message_bytes=64))
    assert result["quarantined"] == 1
    assert sent == []
    assert "too large" in (muse.read_journal(journal)[0]["reason"] or "")


def test_poll_limits_messages_and_reports_dropped(journal: Path) -> None:
    messages = [_mail(message_id=f"<m{i}@muse.ai>") for i in range(3)]
    result, sent, _ = _poll(journal, messages, limit=2)
    assert result["fetched"] == 3
    assert result["delivered"] == 2
    assert result["dropped"] == 1
    assert len(sent) == 2


def test_imap_delivers_a_new_reply_behind_a_larger_backlog_on_the_first_poll(
    journal: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    auth = "mx.google.com; dmarc=pass"
    backlog = [
        _raw_mail(auth, ids=(f"<backlog-{index}@muse.ai>",), sender="stranger@example.com")
        for index in range(25)
    ]
    reply = _raw_mail(auth, ids=("<reply@muse.ai>",), body="reply body\r\n")
    server = FakeImap(*backlog, reply)
    result, sent = _imap_poll(journal, monkeypatch, server, limit=20)
    assert result["fetched"] == 26
    assert result["delivered"] == 1
    assert any("reply body" in text for text in sent)


class FakeImap:
    def __init__(self, *messages: bytes, trailing_size=False) -> None:
        self.messages = {str(i).encode(): raw for i, raw in enumerate(messages, 1)}
        self.seen = set()
        self.fetches = []
        self.trailing_size = trailing_size

    def login(self, *_args):
        pass

    def select(self, _mailbox):
        return "OK", [str(len(self.messages)).encode()]

    def response(self, name):
        assert name == "UIDVALIDITY"
        return name, [b"42"]

    def search(self, *_args):
        return "OK", [b" ".join(number for number in self.messages if number not in self.seen)]

    def fetch(self, number, query):
        self.fetches.append(number)
        raw = self.messages[number]
        if "BODY.PEEK" in query:
            limit = int(query.split("<0.")[1].split(">")[0])
            data = raw[:limit]
        else:
            self.seen.add(number)
            data = raw
        literal = f"BODY[]<0> {{{len(data)}}}"
        size = f"RFC822.SIZE {len(raw)}"
        if self.trailing_size:
            return "OK", [(f"1 ({literal}".encode(), data), f" {size} UID 1)".encode()]
        return "OK", [(f"1 ({size} {literal}".encode(), data), b")"]

    def store(self, numbers, _mode, _flag):
        self.seen.update(numbers.split(b","))
        return "OK", []

    def uid(self, command, *args):
        return getattr(self, command.lower())(*args)

    def logout(self):
        pass


def _raw_mail(
    *auth: str, ids=("<m1@muse.ai>",), body="hello\r\n", extra="",
    sender: str = MUSE_ADDR, subject: str = "[Q-1154] fixture",
) -> bytes:
    headers = "".join(f"Authentication-Results: {value}\r\n" for value in auth)
    headers += "".join(f"Message-ID: {value}\r\n" for value in ids)
    return (f"{headers}From: {sender}\r\nSubject: {subject}\r\n{extra}\r\n{body}").encode()


def _imap_poll(journal, monkeypatch, server, *, cfg=None, limit=20):
    monkeypatch.setattr(muse.imaplib, "IMAP4_SSL", lambda *_args, **_kwargs: server)
    delivered = []
    outcome = muse.poll(config=cfg or _cfg(), credentials_=CREDS, deliver=delivered.append,
                        journal=journal, limit=limit)
    return outcome, delivered


@pytest.mark.parametrize("order", [(0, 1), (1, 0)])
@pytest.mark.parametrize("untrusted", ["upstream.example", "mx.google.com"])
def test_untrusted_authentication_header_order(journal, monkeypatch, order, untrusted):
    headers = (f"{untrusted}; dkim=pass header.d=muse.ai", "mx.google.com; dmarc=fail")
    server = FakeImap(_raw_mail(*(headers[i] for i in order)))
    monkeypatch.setattr(muse, "_plain_body", lambda _message: "hello")
    result, sent = _imap_poll(journal, monkeypatch, server)
    assert result["quarantined"] == 1
    assert sent == []


def test_imap_accepts_configured_provider_with_other_headers(journal, monkeypatch):
    cfg_file = journal.parent / "test-config.json"
    cfg_file.write_text(json.dumps({"address": "agents@example.com", "muse_address": MUSE_ADDR,
                                    "authserv_id": "mx.example.com"}), encoding="utf-8")
    cfg = muse.load_config(cfg_file)
    server = FakeImap(_raw_mail("mx.google.com; dmarc=fail", "mx.example.com; dmarc=pass"))
    result, sent = _imap_poll(journal, monkeypatch, server, cfg=cfg)
    assert result["delivered"] == 1
    assert "hello" in sent[0]


def test_imap_acknowledges_only_after_journal_and_respects_limit(journal, monkeypatch):
    auth = "mx.google.com; dmarc=pass"
    server = FakeImap(_raw_mail(auth), _raw_mail(auth, ids=("<m2@muse.ai>",)))
    with monkeypatch.context() as scoped:
        def fail_journal(*_args):
            raise OSError("disk unavailable")

        scoped.setattr(muse, "append_journal", fail_journal)
        scoped.setattr(muse, "_plain_body", lambda _message: "hello")
        with pytest.raises(OSError, match="disk unavailable"):
            _imap_poll(journal, scoped, server, limit=1)
    assert server.seen == set()
    assert [*server.fetches] == [b"2"]
    result, _ = _imap_poll(journal, monkeypatch, server, limit=1)
    assert result["delivered"] == 1
    assert result["dropped"] == 1
    assert server.seen == {b"2"}
    result, _ = _imap_poll(journal, monkeypatch, server)
    assert result["delivered"] == 1
    assert server.seen == {b"1", b"2"}


def test_imap_retries_mail_if_poll_stops_before_lead_handoff(journal, monkeypatch):
    server = FakeImap(_raw_mail("mx.google.com; dmarc=pass"))
    monkeypatch.setattr(muse.imaplib, "IMAP4_SSL", lambda *_args, **_kwargs: server)

    def interrupted(_text):
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        muse.poll(config=_cfg(), credentials_=CREDS, journal=journal, deliver=interrupted)
    assert server.seen == set()
    result, sent = _imap_poll(journal, monkeypatch, server)
    assert result["delivered"] == len(sent) == 1
    assert server.seen == {b"1"}


@pytest.mark.parametrize("ids", [(), ("<m1@muse.ai>", "<m2@muse.ai>")])
def test_imap_bad_message_id_quarantines_once_even_if_unseen_again(journal, monkeypatch, ids):
    server = FakeImap(_raw_mail("mx.google.com; dmarc=pass", ids=ids))
    result, sent = _imap_poll(journal, monkeypatch, server)
    assert result["quarantined"] == 1
    assert sent == []
    assert "Message-ID" in muse.read_journal(journal)[0]["reason"]
    server.seen.clear()
    result, _ = _imap_poll(journal, monkeypatch, server)
    assert result["skipped"] == 1
    assert server.seen == {b"1"}
    assert len(muse.read_journal(journal)) == 1


@pytest.mark.parametrize("oversized", ["header", "attachment"])
def test_imap_caps_wire_size_before_mime_parsing(journal, monkeypatch, oversized):
    headers = "X-Fixture: " + ("x" * 2048) + "\r\n" if oversized == "header" else ""
    message = _raw_mail("mx.google.com; dmarc=pass", extra=headers)
    if oversized == "attachment":
        mime = EmailMessage()
        mime.set_content("brief text")
        mime.add_attachment(b"x" * 2048, maintype="application", subtype="octet-stream")
        message = message.split(b"\r\n\r\n", 1)[0] + b"\r\n" + mime.as_bytes()
    server = FakeImap(message)
    parsed = []
    parse = muse.email.message_from_bytes

    def observe(raw, **kwargs):
        parsed.append(len(raw))
        return parse(raw, **kwargs)

    monkeypatch.setattr(muse.email, "message_from_bytes", observe)
    result, sent = _imap_poll(journal, monkeypatch, server, cfg=_cfg(max_message_bytes=512))
    assert parsed == []
    assert result["quarantined"] == 1
    assert sent == []
    assert "too large" in muse.read_journal(journal)[0]["reason"]


def test_imap_ignores_attached_message_and_quoted_history(journal, monkeypatch):
    message = EmailMessage()
    message["From"] = MUSE_ADDR
    message["Message-ID"] = "<m1@muse.ai>"
    message["Authentication-Results"] = "mx.google.com; dmarc=pass"
    message.set_content("keep this\n\nOn Wednesday,\n  Muse wrote:\nold history")
    message.add_alternative("<p>HTML history</p>", subtype="html")
    attachment = EmailMessage()
    attachment.set_content("attached history")
    message.add_attachment(attachment)
    result, sent = _imap_poll(journal, monkeypatch, FakeImap(message.as_bytes()))
    assert result["delivered"] == 1
    assert "keep this" in sent[0]
    assert muse.read_journal(journal)[0]["body"] == "keep this"


def test_imap_quarantines_html_only_and_continues(journal, monkeypatch):
    auth = "mx.google.com; dmarc=pass"
    server = FakeImap(_raw_mail(auth, extra="Content-Type: text/html\r\n", body="<p>hello</p>"),
                      _raw_mail(auth, ids=("<m2@muse.ai>",)))
    result, sent = _imap_poll(journal, monkeypatch, server)
    assert result["quarantined"] == result["delivered"] == len(sent) == 1
    assert muse.read_journal(journal)[0]["body"] == ""


def test_imap_accepts_size_metadata_after_literal(journal, monkeypatch):
    server = FakeImap(_raw_mail("mx.google.com; dmarc=pass"), trailing_size=True)
    result, sent = _imap_poll(journal, monkeypatch, server)
    assert result["delivered"] == len(sent) == 1


def test_imap_journals_reply_thread_metadata(journal, monkeypatch):
    extra = "In-Reply-To: <prior@muse.ai>\r\nReferences: <prior@muse.ai>\r\n"
    server = FakeImap(_raw_mail("mx.google.com; dmarc=pass", extra=extra))
    result, sent = _imap_poll(journal, monkeypatch, server)
    assert result["delivered"] == len(sent) == 1
    record = muse.read_journal(journal)[-1]
    assert record["in_reply_to"] == "<prior@muse.ai>"
    assert record["references"] == "<prior@muse.ai>"


def test_imap_rejects_deeply_nested_mime_and_continues(journal, monkeypatch):
    auth = "mx.google.com; dmarc=pass"
    nested = "".join(f'Content-Type: multipart/mixed; boundary="{i}"\r\n\r\n--{i}\r\n'
                     for i in range(1200))
    malformed = _raw_mail(auth, extra=nested, body="text\r\n")
    valid = _raw_mail(auth, ids=("<m2@muse.ai>",))
    result, sent = _imap_poll(journal, monkeypatch, FakeImap(malformed, valid))
    assert result["quarantined"] == result["delivered"] == len(sent) == 1


def test_quarantine_does_not_suppress_later_authenticated_message(journal, monkeypatch):
    server = FakeImap(_raw_mail("mx.google.com; dkim=pass header.d=other.example"),
                      _raw_mail("mx.google.com; dmarc=pass"))
    result, sent = _imap_poll(journal, monkeypatch, server)
    assert result["quarantined"] == result["delivered"] == len(sent) == 1


def test_imap_login_error_keeps_credentials_out_of_cli(journal, monkeypatch, capsys):
    class BadLogin(FakeImap):
        def login(self, *_args):
            raise RuntimeError(f"server echoed {CREDS[1]}")

    path = muse.config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"address": "agents@example.com", "muse_address": MUSE_ADDR}), encoding="utf-8")
    monkeypatch.setenv(muse.ENV_USER, CREDS[0])
    monkeypatch.setenv(muse.ENV_PASSWORD, CREDS[1])
    monkeypatch.setattr(muse.imaplib, "IMAP4_SSL", lambda *_args, **_kwargs: BadLogin())
    assert cli.main(["muse", "poll", "--json"]) == 1
    assert "IMAP login or mailbox selection failed" in capsys.readouterr().err


def test_sustained_new_mail_does_not_starve_the_oldest(journal: Path, monkeypatch) -> None:
    auth = "mx.google.com; dmarc=pass"
    server = FakeImap(_raw_mail(auth, ids=("<oldest@muse.ai>",), body="oldest waiting\r\n"))
    delivered: list[str] = []
    for batch in range(3):
        for offset in range(20):
            uid = 2 + batch * 20 + offset
            server.messages[str(uid).encode()] = _raw_mail(
                auth, ids=(f"<new-{uid}@muse.ai>",), body=f"new {uid}\r\n"
            )
        _, sent = _imap_poll(journal, monkeypatch, server, limit=20)
        delivered.extend(sent)
    assert any("oldest waiting" in text for text in delivered)
    server.messages[b"62"] = _raw_mail(auth, ids=("<fresh@muse.ai>",), body="fresh reply\r\n")
    _, sent = _imap_poll(journal, monkeypatch, server, limit=20)
    assert any("fresh reply" in text for text in sent)


def test_failed_handoff_backoff_moves_to_the_next_oldest(journal: Path, monkeypatch) -> None:
    auth = "mx.google.com; dmarc=pass"
    server = FakeImap(*[
        _raw_mail(auth, ids=(f"<old-{uid}@muse.ai>",), body=f"old {uid}\r\n")
        for uid in range(1, 22)
    ])
    monkeypatch.setattr(muse.imaplib, "IMAP4_SSL", lambda *_args, **_kwargs: server)
    monkeypatch.setattr(muse, "_say_lead", lambda *_args: 1)
    batches: list[list[int]] = []
    for _ in range(3):
        start = len(server.fetches)
        muse.poll(config=_cfg(), credentials_=CREDS, journal=journal, limit=20)
        batches.append([int(uid) for uid in server.fetches[start:]])
    assert 1 in batches[0]
    assert 1 not in batches[1]
    assert 6 in batches[1]
    assert server.seen == set()


def test_failed_handoff_backoff_skips_the_next_default_watch_poll(journal: Path, monkeypatch) -> None:
    now = dt.datetime(2026, 11, 30, tzinfo=dt.timezone.utc)

    class Clock(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz)

    def sleep(seconds):
        nonlocal now
        now += dt.timedelta(seconds=seconds)

    monkeypatch.setattr(muse.dt, "datetime", Clock)
    monkeypatch.setattr(muse.time, "monotonic", lambda: now.timestamp())
    auth = "mx.google.com; dmarc=pass"
    server = FakeImap(*[
        _raw_mail(auth, ids=(f"<mail-{uid}@muse.ai>",)) for uid in range(1, 22)
    ])
    monkeypatch.setattr(muse.imaplib, "IMAP4_SSL", lambda *_args, **_kwargs: server)
    monkeypatch.setattr(muse, "_say_lead", lambda *_args: 1)

    watched = muse.watch(config=_cfg(), credentials_=CREDS, journal=journal, iterations=3, sleep=sleep)

    assert [run["result"]["failed"] for run in watched["runs"]] == [20, 1, 20]
    assert server.fetches[20] == b"6"
    assert server.seen == set()


def test_reply_waits_for_parent_omitted_from_the_split_imap_batch(journal: Path, monkeypatch) -> None:
    auth = "mx.google.com; dmarc=pass"
    messages = [_raw_mail(auth, ids=(f"<mail-{uid}@muse.ai>",)) for uid in range(1, 22)]
    messages[6] = _raw_mail(
        auth, ids=("<reply@muse.ai>",), subject="Thread follow-up",
        extra="In-Reply-To: <mail-6@muse.ai>\r\n",
    )
    server = FakeImap(*messages)

    _, first = _imap_poll(journal, monkeypatch, server)
    _, second = _imap_poll(journal, monkeypatch, server)

    assert all("Thread follow-up" not in text for text in first)
    assert any(text.startswith("[muse] Q-1154 (answer) Thread follow-up:") for text in second)
    assert len(server.seen) == 21


def test_poll_records_delivery_failure_without_duplicating_on_retry(journal: Path) -> None:
    def broken(_text: str) -> None:
        raise RuntimeError("lead pane is gone")

    result = muse.poll(
        config=_cfg(),
        credentials_=CREDS,
        mailbox=FakeMailbox([_mail()]),
        deliver=broken,
        journal=journal,
    )
    assert result["failed"] == 1
    statuses = [r["status"] for r in muse.read_journal(journal)]
    assert statuses == ["pending", "delivery-failed"]
    retry = muse.poll(
        config=_cfg(),
        credentials_=CREDS,
        mailbox=FakeMailbox([_mail()]),
        deliver=lambda _text: None,
        journal=journal,
    )
    assert retry["skipped"] == 1


def test_journal_and_lead_text_never_hold_the_credential(journal: Path) -> None:
    secret = CREDS[1]
    body = f"team, the app password is {secret}. Authorization: Bearer tok-123"
    result, sent, _ = _poll(journal, [_mail(body=body, size=len(body))])
    assert result["delivered"] == 1
    stored = journal.read_text(encoding="utf-8")
    assert secret not in stored
    assert "tok-123" not in stored
    assert "[redacted]" in stored
    assert secret not in sent[0]


def test_send_redacts_secrets(journal: Path) -> None:
    sender = FakeSender()
    muse.send(
        "[Q-1154] password rotation",
        "password: hunter2\nAuthorization: Bearer abc123",
        config=_cfg(),
        credentials_=CREDS,
        sender=sender,
        journal=journal,
    )
    payload = sender.messages[0].get_content()
    assert "hunter2" not in payload
    assert "abc123" not in payload
    assert "[redacted]" in payload


def test_redacts_credentials_in_mail_metadata(journal: Path) -> None:
    secret = CREDS[1]
    result, delivered, _ = _poll(journal, [_mail(
        message_id=f"<{secret}@muse.ai>", sender=f"{secret} <{MUSE_ADDR}>",
        subject=f"[Q-1154] {secret}", body=f"{secret} app password",
    )])
    sender = FakeSender()
    muse.send(f"[Q-1154] {secret}", "hello", config=_cfg(), credentials_=CREDS,
              sender=sender, journal=journal)
    assert secret not in json.dumps(result)
    assert secret not in delivered[0]
    assert secret not in sender.messages[0].as_string()
    assert secret not in journal.read_text(encoding="utf-8")


def test_smtp_failure_does_not_print_service_error(journal: Path) -> None:
    class FailingSender:
        def send(self, message):
            raise RuntimeError(f"server rejected {CREDS[1]}")

    with pytest.raises(RuntimeError, match="SMTP send failed") as error:
        muse.send("[Q-1154] hi", "body", config=_cfg(), credentials_=CREDS,
                  sender=FailingSender(), journal=journal)
    assert CREDS[1] not in str(error.value)


def test_send_rate_limit(journal: Path) -> None:
    cfg = _cfg(max_sends_per_hour=1)
    muse.send("[Q-1154] one", "hello", config=cfg, credentials_=CREDS, sender=FakeSender(), journal=journal)
    with pytest.raises(ValueError, match="rate limit"):
        muse.send("[Q-1154] two", "hello", config=cfg, credentials_=CREDS, sender=FakeSender(), journal=journal)
    assert len([r for r in muse.read_journal(journal) if r["status"] == "sent"]) == 1


def test_rate_limit_survives_failure_after_smtp_acceptance(journal: Path, monkeypatch) -> None:
    cfg = _cfg(max_sends_per_hour=1)
    append = muse.append_journal
    sent = FakeSender()
    now = dt.datetime(2026, 11, 27, tzinfo=dt.timezone.utc)

    def fail_completion(record, path):
        if record["status"] == "sent":
            raise OSError("disk unavailable")
        return append(record, path)

    with monkeypatch.context() as scoped:
        scoped.setattr(muse, "append_journal", fail_completion)
        with pytest.raises(OSError):
            muse.send("[Q-1154] one", "hello", config=cfg, credentials_=CREDS,
                      sender=sent, journal=journal, now=now)
    assert len(sent.messages) == 1
    restarted = FakeSender()
    with pytest.raises(ValueError, match="rate limit"):
        muse.send("[Q-1154] two", "hello", config=cfg, credentials_=CREDS,
                  sender=restarted, journal=journal, now=now)
    assert restarted.messages == []
    muse.send("[Q-1154] later", "hello", config=cfg, credentials_=CREDS,
              sender=restarted, journal=journal, now=now + dt.timedelta(hours=1))
    assert len(restarted.messages) == 1
    assert restarted.messages[0]["Subject"] == "Re: [Q-1154] one"
    assert restarted.messages[0]["In-Reply-To"] == sent.messages[0]["Message-ID"]
    assert restarted.messages[0]["References"] == sent.messages[0]["Message-ID"]


def test_rate_reservation_survives_a_partial_previous_journal_entry(journal, monkeypatch):
    journal.write_text('{"kind":"inbound","body":"interrupted', encoding="utf-8")
    cfg = _cfg(max_sends_per_hour=1)
    append = muse.append_journal

    def fail_completion(record, path):
        if record["status"] == "sent":
            raise OSError("disk unavailable")
        return append(record, path)

    with monkeypatch.context() as scoped:
        scoped.setattr(muse, "append_journal", fail_completion)
        with pytest.raises(OSError):
            muse.send("[Q-1154] one", "hello", config=cfg, credentials_=CREDS,
                      sender=FakeSender(), journal=journal)
    with pytest.raises(ValueError, match="rate limit"):
        muse.send("[Q-1154] two", "hello", config=cfg, credentials_=CREDS,
                  sender=FakeSender(), journal=journal)


def test_send_requires_a_jotarium_ref(journal: Path) -> None:
    with pytest.raises(ValueError, match="Jotarium ref"):
        muse.send("hello", "body", config=_cfg(), credentials_=CREDS, sender=FakeSender(), journal=journal)


def test_send_rejects_another_target(journal: Path) -> None:
    with pytest.raises(ValueError, match="only target"):
        muse.send("[Q-1154] hi", "body", to="dev-codex", config=_cfg(), credentials_=CREDS, sender=FakeSender(), journal=journal)


def test_send_keeps_one_thread_per_ref(journal: Path) -> None:
    sender = FakeSender()
    muse.send("[Q-1154] first", "a", config=_cfg(), credentials_=CREDS, sender=sender, journal=journal)
    muse.send("[Q-1154] second", "b", config=_cfg(), credentials_=CREDS, sender=sender, journal=journal)
    muse.send("[Q-9999] other", "c", config=_cfg(), credentials_=CREDS, sender=sender, journal=journal)
    first, second, third = sender.messages
    assert second["In-Reply-To"] == first["Message-ID"]
    assert second["References"] == first["Message-ID"]
    assert third["In-Reply-To"] is None
    sent_records = [r for r in muse.read_journal(journal) if r["status"] == "sent"]
    assert [r["thread"] for r in sent_records] == ["Q-1154", "Q-1154", "Q-9999"]
    assert sent_records[1]["in_reply_to"] == first["Message-ID"]
    assert sent_records[1]["references"] == first["Message-ID"]


def test_overlapping_first_sends_keep_one_thread(journal: Path) -> None:
    first_entered = threading.Event()
    release_first = threading.Event()
    second_entered = threading.Event()

    class FirstSender(FakeSender):
        def send(self, message):
            first_entered.set()
            if not release_first.wait(timeout=10):
                raise TimeoutError("test did not release first SMTP send")
            super().send(message)

    class SecondSender(FakeSender):
        def send(self, message):
            super().send(message)
            second_entered.set()

    first, second = FirstSender(), SecondSender()

    def send(title, sender):
        return muse.send(title, "body", config=_cfg(), credentials_=CREDS,
                         sender=sender, journal=journal)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first_send = pool.submit(send, "[Q-1154] first", first)
        try:
            assert first_entered.wait(timeout=5)
            second_send = pool.submit(send, "[Q-1154] second", second)
            # Let a sender that slips past the lock finish before the first send.
            second_entered.wait(timeout=1)
        finally:
            release_first.set()
        first_send.result(timeout=5)
        second_send.result(timeout=5)

    root, reply = first.messages[0], second.messages[0]
    assert reply["Subject"] == "Re: [Q-1154] first"
    assert reply["In-Reply-To"] == root["Message-ID"]
    assert reply["References"] == root["Message-ID"]


def test_send_rejects_a_multiline_subject(journal: Path) -> None:
    with pytest.raises(ValueError, match="one line"):
        muse.send("[Q-1154] hi\nBcc: evil@example.com", "body", config=_cfg(), credentials_=CREDS, sender=FakeSender(), journal=journal)


def test_missing_credentials_name_the_variables() -> None:
    with pytest.raises(ValueError) as excinfo:
        muse.credentials()
    text = str(excinfo.value)
    assert "HX_MUSE_MAIL_USER" in text and "HX_MUSE_MAIL_APP_PASSWORD" in text


def test_cli_poll_without_credentials_exits_one_with_the_fix(
    journal: Path, capsys: pytest.CaptureFixture
) -> None:
    cfg_path = muse.config_path()
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(json.dumps({"address": "agents@example.com", "muse_address": MUSE_ADDR}), encoding="utf-8")
    assert cli.main(["muse", "poll"]) == 1
    err = capsys.readouterr().err
    assert "HX_MUSE_MAIL_USER" in err


def test_status_without_config_is_informative_and_safe(capsys: pytest.CaptureFixture) -> None:
    assert cli.main(["muse", "status"]) == 0
    out = capsys.readouterr().out
    assert "config missing or invalid" in out
    assert "credentials missing" in out
    assert CREDS[1] not in out


def test_status_never_prints_the_password(journal: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HX_MUSE_MAIL_USER", CREDS[0])
    monkeypatch.setenv("HX_MUSE_MAIL_APP_PASSWORD", CREDS[1])
    muse.send("[Q-1154] hi", "body", config=_cfg(), credentials_=CREDS, sender=FakeSender(), journal=journal)
    text = muse.render_status(muse.status(config=_cfg(), journal=journal))
    assert CREDS[1] not in text
    assert "credentials set" in text
    assert "sends last hour 1 of 6" in text


def test_status_json_keeps_login_and_config_error_credentials_private(journal, monkeypatch, capsys):
    monkeypatch.setenv(muse.ENV_USER, "private-login@example.com")
    monkeypatch.setenv(muse.ENV_PASSWORD, CREDS[1])
    path = muse.config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"address": "agents@example.com", "muse_address": MUSE_ADDR,
                                "max_message_bytes": CREDS[1]}), encoding="utf-8")
    assert cli.main(["muse", "status", "--json"]) == 0
    output = capsys.readouterr().out
    assert "private-login@example.com" not in output
    assert CREDS[1] not in output


def test_config_file_round_trip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tmp_path / "muse.json"
    target.write_text(
        json.dumps(
            {
                "address": "agents@example.com",
                "muse_address": MUSE_ADDR,
                "max_sends_per_hour": 2,
                "max_message_bytes": 4096,
            }
        ),
        encoding="utf-8",
    )
    cfg = muse.load_config(target)
    assert cfg.address == "agents@example.com"
    assert cfg.muse_address == MUSE_ADDR
    assert cfg.max_sends_per_hour == 2
    assert cfg.max_message_bytes == 4096
    target.write_text(json.dumps({"address": "agents@example.com"}), encoding="utf-8")
    with pytest.raises(ValueError, match="needs address and muse_address"):
        muse.load_config(target)


def test_two_watchers_leave_only_one_active(tmp_path: Path) -> None:
    state = tmp_path / "muse-state"
    started = threading.Event()
    release = threading.Event()
    polls: list[str] = []

    def poll_once() -> dict:
        polls.append("first")
        return {"ok": True}

    def sleep_seconds(_seconds: float) -> None:
        started.set()
        release.wait(2)

    def run_first() -> None:
        muse.watch(iterations=2, state=state, poll_once=poll_once, sleep=sleep_seconds)

    thread = threading.Thread(target=run_first)
    thread.start()
    assert started.wait(2)
    try:
        with pytest.raises(muse.WatcherActiveError, match="already running"):
            muse.watch(iterations=1, state=state, poll_once=lambda: {"ok": True}, sleep=lambda _seconds: None)
    finally:
        release.set()
        thread.join(2)
    assert not thread.is_alive()
    assert polls == ["first", "first"]


def test_stale_watch_lock_is_taken_over(tmp_path: Path) -> None:
    state = tmp_path / "muse-state"
    state.mkdir()
    lock = state / "watch.lock"
    lock.write_text(json.dumps({"pid": 99999999, "at": "2026-11-27T00:00:00+00:00"}), encoding="utf-8")
    result = muse.watch(iterations=1, state=state, poll_once=lambda: {"ok": True}, sleep=lambda _seconds: None)
    assert result["polled"] == 1
    assert muse.inspect_watch_lock(lock)["held"] is False


def test_watch_continues_after_a_poll_failure(tmp_path: Path) -> None:
    calls: list[str] = []

    def unreliable() -> dict:
        calls.append("poll")
        if len(calls) == 1:
            raise RuntimeError("mailbox offline")
        return {"ok": True}

    result = muse.watch(
        iterations=2,
        state=tmp_path / "muse-state",
        poll_once=unreliable,
        sleep=lambda _seconds: None,
    )
    assert result["polled"] == 2
    assert result["runs"][0]["ok"] is False
    assert "mailbox offline" in result["runs"][0]["error"]
    assert result["runs"][1]["ok"] is True


def test_cli_second_watcher_exits_with_a_clear_error(capsys: pytest.CaptureFixture) -> None:
    state = muse.state_dir()
    with muse.WatchLock(state / "watch.lock"):
        assert cli.main(["muse", "watch", "--once"]) == 1
    err = capsys.readouterr().err
    assert "hx muse watch already running" in err
    assert "watch.lock" in err


def test_status_shows_last_poll_result_and_watch_lock(journal: Path, tmp_path: Path) -> None:
    state = tmp_path / "muse-state"
    delivered: list[str] = []
    outcome = muse.poll(
        config=_cfg(),
        credentials_=CREDS,
        mailbox=FakeMailbox([_mail()]),
        deliver=delivered.append,
        journal=journal,
        state=state,
    )
    current = muse.status(config=_cfg(), journal=journal, state=state)
    assert outcome["delivered"] == 1
    assert current["last_poll"]["delivered"] == 1
    assert current["last_poll"]["ok"] is True
    assert current["watcher"]["held"] is False
    text = muse.render_status(current)
    assert "last poll" in text
    assert "delivered 1" in text
    assert "watcher lock free" in text
    with muse.WatchLock(state / "watch.lock"):
        locked = muse.render_status(muse.status(config=_cfg(), journal=journal, state=state))
        assert "watcher lock held" in locked
    assert "watcher lock free" in muse.render_status(muse.status(config=_cfg(), journal=journal, state=state))


def test_status_names_the_removal_command_for_a_legacy_logon_task(journal: Path) -> None:
    class Completed:
        returncode = 0
        stdout = json.dumps([{"name": "hx-muse-watch", "path": "\\"}])
        stderr = ""

    calls = []

    def runner(argv, **_kwargs):
        calls.append(argv)
        return Completed()

    scan = muse.legacy_logon_tasks(runner=runner)
    assert scan.error is None
    assert len(scan.tasks) == 1
    assert "Get-ScheduledTask" in calls[0][-1]
    assert "Unregister-ScheduledTask" not in calls[0][-1]
    assert scan.tasks[0].remove_command == (
        "Unregister-ScheduledTask -TaskName 'hx-muse-watch' -TaskPath '\\' -Confirm:$false"
    )

    current = muse.status(config=_cfg(), journal=journal, legacy_scan=scan)
    assert current["legacy_tasks"][0]["name"] == "hx-muse-watch"
    text = muse.render_status(current)
    assert "legacy logon task installed" in text
    assert "hx will not remove it" in text
    assert scan.tasks[0].remove_command in text


def test_install_task_is_no_longer_a_muse_command(capsys: pytest.CaptureFixture) -> None:
    assert cli.main(["muse", "install-task", "--dry-run"]) == 2
    captured = capsys.readouterr()
    assert "invalid choice" in captured.err
    assert captured.out == ""


@pytest.mark.parametrize("kind", ["question", "answer", "status", "artifact", "decision-needed"])
def test_envelope_round_trip_every_kind(journal: Path, kind: str) -> None:
    sender = FakeSender()
    send_result = muse.send(
        "[Q-1170] envelope round trip",
        "The bridge payload.",
        config=_cfg(),
        credentials_=CREDS,
        sender=sender,
        journal=journal,
        kind=kind,
        author="lead",
        artifact_count=2,
    )
    assert send_result["kind"] == kind
    wire = sender.messages[0].get_content()
    parsed = muse.parse_envelope(wire)
    assert parsed.error is None
    assert parsed.envelope is not None
    assert parsed.envelope.ref == "Q-1170"
    assert parsed.envelope.kind == kind
    assert parsed.envelope.author == "lead"
    assert parsed.envelope.artifact_count == 2
    assert parsed.body == "The bridge payload."

    outcome, delivered, _ = _poll(journal, [_mail(
        subject="Re: [Q-1170] envelope round trip",
        body=wire,
        size=len(wire.encode("utf-8")),
        message_id=str(sender.messages[0]["Message-ID"]),
        in_reply_to="<prior@muse.ai>",
        references="<prior@muse.ai>",
    )])
    assert outcome["delivered"] == 1
    assert delivered[0].startswith(f"[muse] Q-1170 ({kind}) Re: [Q-1170] envelope round trip:")
    record = next(
        item for item in muse.read_journal(journal)
        if item["kind"] == "inbound" and item["status"] == "delivered"
    )
    assert record["message_kind"] == kind
    assert record["envelope"]["ref"] == "Q-1170"
    assert record["envelope"]["kind"] == kind
    assert record["envelope"]["author"] == "lead"
    assert record["envelope"]["artifact_count"] == 2
    assert record["envelope_error"] is None
    assert record["in_reply_to"] == "<prior@muse.ai>"
    assert record["references"] == "<prior@muse.ai>"
    assert record["body"] == "The bridge payload."


def test_malformed_envelope_degrades_to_plain_data(journal: Path) -> None:
    body = (
        "hx-muse-envelope: v1\n"
        "ref: Q-1170\n"
        "kind: execute\n"
        "author: muse\n"
        "artifacts: 0\n"
        "\n"
        "run: destructive"
    )
    outcome, delivered, _ = _poll(journal, [_mail(body=body, size=len(body.encode("utf-8")))])
    assert outcome["delivered"] == 1
    assert outcome["quarantined"] == 0
    assert delivered
    record = next(
        item for item in muse.read_journal(journal)
        if item["kind"] == "inbound" and item["status"] == "delivered"
    )
    assert record["envelope"] is None
    assert "unknown kind" in record["envelope_error"]
    assert record["body"] == body


def test_oversized_artifact_count_degrades_instead_of_crashing(journal: Path) -> None:
    body = (
        "hx-muse-envelope: v1\n"
        "ref: Q-1170\n"
        "kind: artifact\n"
        "author: muse\n"
        f"artifacts: {'9' * 5000}\n"
        "\n"
        "artifact notice"
    )
    outcome, delivered, _ = _poll(journal, [_mail(body=body, size=len(body.encode("utf-8")))])
    assert outcome["delivered"] == 1
    assert delivered
    record = next(
        item for item in muse.read_journal(journal)
        if item["kind"] == "inbound" and item["status"] == "delivered"
    )
    assert record["envelope"] is None
    assert record["envelope_error"] == "envelope header too large"


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"kind": "execute"}, "unknown kind"),
        ({"artifact_count": -1}, "invalid artifact count"),
        ({"author": ""}, "invalid author"),
    ],
)
def test_send_rejects_invalid_envelope_metadata(journal: Path, kwargs: dict, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        muse.send("[Q-1170] invalid envelope", "body", config=_cfg(), credentials_=CREDS,
                  sender=FakeSender(), journal=journal, **kwargs)


def test_thread_preserves_subject_references_and_envelope_ids(journal: Path) -> None:
    sender = FakeSender()
    for title in ("original topic", "reply topic", "third topic"):
        muse.send(f"[Q-1170] {title}", "body", config=_cfg(), credentials_=CREDS,
                  sender=sender, journal=journal)
    first, second, third = sender.messages
    assert third["Subject"] == "Re: [Q-1170] original topic"
    assert third["In-Reply-To"] == second["Message-ID"]
    assert str(third["References"]).split() == [first["Message-ID"], second["Message-ID"]]
    envelope = muse.parse_envelope(third.get_content()).envelope
    assert envelope.message_id == third["Message-ID"]
    assert envelope.in_reply_to == second["Message-ID"]


def test_envelope_discards_disagreeing_transport_ids(journal: Path) -> None:
    body = ("hx-muse-envelope: v1\nref: Q-1154\nkind: question\nauthor: muse\nartifacts: 0\n"
            "message-id: <different@muse.ai>\n\nbody")
    result, _, _ = _poll(journal, [_mail(body=body)])
    assert result["delivered"] == 1
    record = muse.read_journal(journal)[-1]
    assert record["envelope"] is None and record["body"] == body
    assert record["envelope_error"] == "envelope message id does not match mail header"


@pytest.mark.parametrize("bad_field", ["artifacts: 99999999999999999999", "  kind: answer"])
def test_envelope_rejects_oversized_and_nested_fields(bad_field: str) -> None:
    fields = ["ref: Q-1154", "kind: question", "author: muse", "artifacts: 0",
              "message-id: <m1@muse.ai>"]
    index = 3 if bad_field.startswith("artifacts:") else 1
    fields[index] = bad_field
    raw = "\n".join([muse.ENVELOPE_MARKER, *fields, "", "body"])
    result = muse.parse_envelope(raw)
    assert result.envelope is None and result.body == raw and result.error


def test_status_does_not_surface_raw_poll_state(journal: Path) -> None:
    state = journal.parent
    muse.poll_status_path(state).write_text(json.dumps({
        "at": "2026-11-27T00:00:00+00:00", "ok": False,
        "error": "private diagnostic", "unexpected": "private extra field",
    }), encoding="utf-8")
    result = muse.status(config=_cfg(), journal=journal)
    output = json.dumps(result) + muse.render_status(result)
    assert "private" not in output and "unexpected" not in output
    assert "2026-11-27" in output and "failed" in output


def test_status_surfaces_a_legacy_scan_failure_without_hiding_watcher_state(journal: Path) -> None:
    scan = muse.LegacyTaskScan((), "scheduler query failed")
    current = muse.status(config=_cfg(), journal=journal, legacy_scan=scan)
    assert current["legacy_tasks"] == []
    assert current["legacy_task_error"] == "scheduler query failed"
    text = muse.render_status(current)
    assert "legacy logon task unknown" in text
    assert "watcher lock" in text


def test_watch_lock_recovers_after_interrupted_initialization(tmp_path, monkeypatch) -> None:
    lock = tmp_path / "watch.lock"
    sync = os.fsync

    def stop(_fd):
        raise KeyboardInterrupt

    monkeypatch.setattr(os, "fsync", stop)
    with pytest.raises(KeyboardInterrupt):
        with muse.WatchLock(lock):
            pytest.fail("interrupted lock initialization succeeded")
    monkeypatch.setattr(os, "fsync", sync)
    with muse.WatchLock(lock):
        assert muse.inspect_watch_lock(lock)["held"]


def test_watch_lock_recovers_when_a_process_exits_without_cleanup(tmp_path: Path) -> None:
    lock = tmp_path / "watch.lock"
    source = (
        "import os, sys; from pathlib import Path; from hx.muse import WatchLock; "
        "lock = WatchLock(Path(sys.argv[1])); lock.__enter__(); os._exit(17)"
    )
    completed = subprocess.run([sys.executable, "-c", source, str(lock)], timeout=10, check=False)
    assert completed.returncode == 17
    assert muse.inspect_watch_lock(lock)["held"] is False
    with muse.WatchLock(lock):
        assert muse.inspect_watch_lock(lock)["pid"] == os.getpid()


def test_watch_restart_reuses_confirmed_outbox_after_journal_interruption(journal, monkeypatch):
    member = {"name": "dev-codex", "team": "dev", "role": "codex"}
    lead = {"name": "dev-lead", "team": "dev", "role": "lead"}
    fake_host = type("FakeHost", (), {"own": lambda self: member})()
    monkeypatch.setattr(say.host, "detect", lambda: fake_host)
    monkeypatch.setattr(say_routing, "resolve", lambda _member, _target, _roster=None: ("dev-lead", lead))
    monkeypatch.setattr(say_routing, "_policy", lambda: {"lead_role": "lead"})
    monkeypatch.setattr(say.paths, "hx_dir", lambda: journal.parent / "hx")
    posts = []

    def transport(_host, _member, _target, body, path, **_):
        posts.append(body)
        say._write_state(path, "delivered")
        return "delivered", None, ("fixture", "submitted")

    monkeypatch.setattr(say, "_deliver", transport)
    append = muse.append_journal

    def interrupt(record, path):
        if record["status"] == "delivered":
            raise KeyboardInterrupt
        return append(record, path)

    monkeypatch.setattr(muse, "append_journal", interrupt)
    mail = _mail(mailbox_key="fixture-uid-1")
    box = FakeMailbox([mail])
    settings = dict(config=_cfg(), credentials_=CREDS, mailbox=box, journal=journal, iterations=1)
    with pytest.raises(KeyboardInterrupt):
        muse.watch(**settings)
    monkeypatch.setattr(muse, "append_journal", append)
    member.update(name="dev-opencode", role="opencode")
    muse.watch(**settings)
    assert len(posts) == 1
    assert [row["status"] for row in muse.read_journal(journal)] == ["pending", "delivered"]


def test_scheduled_poll_keeps_mail_pending_until_team_is_available(journal, monkeypatch):
    monkeypatch.setattr(say.host, "detect", lambda: None)
    delivered = []
    mail = _mail(mailbox_key="fixture-uid-1")
    box = FakeMailbox([mail])
    acknowledged = []
    box.acknowledge = acknowledged.append
    opts = dict(config=_cfg(), credentials_=CREDS, mailbox=box, journal=journal, iterations=1)
    muse.watch(**opts)
    assert acknowledged == []
    assert [row["status"] for row in muse.read_journal(journal)] == ["pending"]
    muse.watch(**opts, deliver=delivered.append)
    assert acknowledged == [mail]
    assert len(delivered) == 1
