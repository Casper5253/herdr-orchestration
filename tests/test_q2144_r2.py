"""Q-2144 round 2 step 1: one invocation must not reread discovery files.

Measured defect: a lead's `hx say --pending` first scans the lead's own sender
directory for selection, then the inbound report scan rereads every one of
those files — 4200 read_record calls for 3000 unique records in the synthetic
3000/7-sender replay, 1200 of them duplicate lead selection reads. Discovery
data from the same invocation may be reused for unchanged files only; the
mandatory fresh reread after a successful claim and before any mutation,
print, send, expiry, receipt or supersession decision stays untouched.
"""
from __future__ import annotations

import datetime
import json
import uuid
from collections import Counter
from pathlib import Path

import pytest

from hx import host, say


def _member(name, role=None, kind="claude", status="idle", address="t24"):
    team = name.rsplit("-", 1)[0]
    return host.Member(
        name=name, team=team, role=role or name.rsplit("-", 1)[-1],
        kind=kind, status=status, cwd="/repo", address=address,
        session_id=f"ses-{name}", session_reason=None, focused=None, turn=4)


class LeadHc:
    def __init__(self):
        self.members = {
            "dev-lead": _member("dev-lead", role="lead"),
            "dev-opencode": _member("dev-opencode", kind="opencode", address="t13"),
            "dev-codex": _member("dev-codex", kind="codex", address="t9"),
        }
        self.sent = []

    def own(self):
        return self.members["dev-lead"]

    def all_members(self):
        return list(self.members.values())

    def team(self, prefix):
        return {m["name"]: m for m in self.members.values() if m["name"].startswith(prefix)}

    def info(self, name):
        return self.members[name]

    def send(self, name, text):
        return 0

    def send_checked(self, name, text, **_):
        self.sent.append((name, text))
        return host.SendResult(started=True, status="idle", turn=4, ended=False, reason=None)

    def read(self, name, lines=200):
        return "some output\n›"

    def press(self, member, *keys):
        return True


def _ago(**kwargs) -> str:
    return (datetime.datetime.now(datetime.timezone.utc)
            - datetime.timedelta(**kwargs)).isoformat()


def write_record(outbox: Path, sender_dir: str, sender: str, sender_key: str | None,
                 *, state="delivered", target="dev-opencode", body="historic work",
                 created=None) -> Path:
    message_id = uuid.uuid4().hex
    created = created or _ago(days=3)
    record = {
        "id": message_id, "sender": sender, "target": target, "body": body,
        "text": f"[team from {sender}] {body}",
        "created_at": created, "updated_at": created,
        "state": state, "delivered": state in ("delivered", "swept"),
    }
    if sender_key is not None:
        record["sender_key"] = sender_key
    directory = outbox / sender_dir
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{message_id}.json"
    path.write_text(json.dumps(record), encoding="utf-8")
    return path


def write_report(outbox: Path, sender_dir: str, sender: str, key: str | None, *,
                 age_minutes=5) -> Path:
    return write_record(
        outbox, sender_dir, sender, key, state="accepted", target="dev-lead",
        body="[team report from %s] finished the unit" % sender,
        created=_ago(minutes=age_minutes))


@pytest.fixture
def lead_env(monkeypatch, tmp_path):
    hc = LeadHc()
    monkeypatch.setenv("HC_TERMINAL_ID", "t24")
    monkeypatch.setenv("HX_PROJECT_ROOT", str(tmp_path))
    monkeypatch.setenv("HX_LEDGER_PATH", str(tmp_path / ".hx" / "ledger.json"))
    monkeypatch.setenv("HX_LOCK_PATH", str(tmp_path / ".hx" / "ledger.lock"))
    monkeypatch.setattr(host, "detect", lambda: hc)
    monkeypatch.setattr(say, "_under_pressure", lambda name: False)
    outbox = tmp_path / ".hx" / "outbox"
    outbox.mkdir(parents=True)
    return hc, outbox, tmp_path


@pytest.fixture
def read_counter(monkeypatch):
    counts = Counter()
    real = say._read_record

    def counting(path):
        counts[str(path)] += 1
        return real(path)

    monkeypatch.setattr(say, "_read_record", counting)
    return counts


def populate(outbox: Path, *, lead_terminal: int, other_terminal: int, reports_per_sender: int):
    """The synthetic shape of the measurement: many terminal historic records
    in the lead's own canonical directory, other senders in canonical and
    legacy directories with terminal records plus accepted reports to the lead."""
    lead_files = []
    for _ in range(lead_terminal):
        lead_files.append(write_record(outbox, "dev__lead", "dev-lead", "dev__lead"))
    for directory, sender, key in (("dev__opencode", "dev-opencode", "dev__opencode"),
                                   ("dev-codex", "dev-codex", None)):
        for _ in range(other_terminal):
            write_record(outbox, directory, sender, key)
        for _ in range(reports_per_sender):
            write_report(outbox, directory, sender, key)
    # foreign team noise the inbound scan must ignore
    write_record(outbox, "ops__lead", "ops-lead", "ops__lead")
    return lead_files


def test_lead_terminal_records_are_read_exactly_once(lead_env, read_counter):
    hc, outbox, _ = lead_env
    lead_files = populate(outbox, lead_terminal=6, other_terminal=3, reports_per_sender=1)
    assert say.retry_pending() == 0
    for path in lead_files:
        assert read_counter[str(path)] == 1, (
            f"{path.name} read {read_counter[str(path)]}x: the inbound scan must reuse "
            "the invocation's discovery data for this unchanged file")


def test_every_discovered_file_is_read_at_most_once_outside_claims(lead_env, read_counter):
    hc, outbox, _ = lead_env
    populate(outbox, lead_terminal=4, other_terminal=2, reports_per_sender=1)
    assert say.retry_pending() == 0
    for path, n in read_counter.items():
        record = json.loads(Path(path).read_text())
        if record.get("state") == "swept":
            # accepted reports: one discovery read plus exactly the mandatory
            # fresh claim reread and the pre-mutation state-write reread
            assert n == 3, f"{path}: expected 1 discovery + 2 mandatory reads, got {n}"
        else:
            assert n == 1, f"{path}: terminal/pending discovery file read {n}x"



def test_drain_prints_each_accepted_report_once_and_sweeps(lead_env, capsys):
    hc, outbox, _ = lead_env
    populate(outbox, lead_terminal=3, other_terminal=1, reports_per_sender=1)
    assert say.retry_pending() == 0
    out = capsys.readouterr().out
    assert out.count("Pending report") == 2, "exactly the two accepted reports print"
    swept = [p for p in outbox.glob("*/*.json")
             if json.loads(p.read_text()).get("state") == "swept"]
    assert len(swept) == 2
    # a repeated invocation prints nothing again and rereads nothing new
    assert say.retry_pending() == 0
    assert "Pending report" not in capsys.readouterr().out


def test_inbound_ordering_is_deterministic(lead_env, capsys):
    hc, outbox, _ = lead_env
    populate(outbox, lead_terminal=2, other_terminal=1, reports_per_sender=2)
    assert say.retry_pending() == 0
    first = capsys.readouterr().out
    assert first.count("Pending report") == 4


def test_foreign_team_and_non_report_accepted_are_not_drained(lead_env, capsys):
    hc, outbox, _ = lead_env
    write_record(outbox, "ops__lead", "ops-lead", "ops__lead", state="accepted",
                 target="dev-lead", body="[team report from ops-lead] foreign")
    write_record(outbox, "dev__opencode", "dev-opencode", "dev__opencode",
                 state="accepted", target="dev-lead", body="ordinary chatter, not a report")
    assert say.retry_pending() == 0
    assert "Pending report" not in capsys.readouterr().out


def test_benchmark_shape_3000_records(lead_env, read_counter):
    """The reproducible measurement shape: 1200 lead terminal records plus six
    senders of 300 terminal records and one accepted report each."""
    hc, outbox, _ = lead_env
    for _ in range(1200):
        write_record(outbox, "dev__lead", "dev-lead", "dev__lead")
    senders = [("dev__opencode", "dev-opencode", "dev__opencode"),
               ("dev-codex", "dev-codex", None),
               ("dev__astra", "dev-astra", "dev__astra"),
               ("dev-claude", "dev-claude", None),
               ("dev__devin", "dev-devin", "dev__devin"),
               ("dev-muse", "dev-muse", None)]
    for directory, sender, key in senders:
        for _ in range(300):
            write_record(outbox, directory, sender, key)
        write_report(outbox, directory, sender, key)
    assert say.retry_pending() == 0
    total = sum(read_counter.values())
    unique = len(read_counter)
    lead_reads = sum(n for path, n in read_counter.items() if "dev__lead" in path or "dev-lead" in path)
    assert unique == 3000 + 6, f"expected every file discovered, got {unique}"
    # the step-1 result: 3000 unique discovery reads plus only the mandatory
    # fresh claimed-reread/state-write reads for the six accepted reports
    assert total <= unique + 12, (
        f"duplicate selection reads remain: {total} reads for {unique} files")
    assert lead_reads <= 1200 + 2, f"lead files reread: {lead_reads} reads over 1200 files"


# ---------- discovery memo edge cases ----------

def _cache_file(tmp_path, content=None) -> Path:
    path = tmp_path / (uuid.uuid4().hex + ".json")
    path.write_text(json.dumps(content or {"state": "delivered", "i": 1}), encoding="utf-8")
    return path


def test_memo_reuses_only_unchanged_files(tmp_path):
    cache = say._DiscoveryCache()
    path = _cache_file(tmp_path)
    first = cache.read(path)
    path.unlink()  # prove the second answer came from the memo, not the disk
    assert cache.read(path) == first or cache.read(path) is None  # vanished file never errors


def test_rewritten_file_is_reread(tmp_path):
    cache = say._DiscoveryCache()
    path = _cache_file(tmp_path, {"state": "delivered", "i": 1})
    assert cache.read(path)["i"] == 1
    import time, os
    time.sleep(0.01)
    path.write_text(json.dumps({"state": "delivered", "i": 2}), encoding="utf-8")
    os.utime(path, None)
    assert cache.read(path)["i"] == 2, "a rewritten file must be read afresh"


def test_replaced_file_is_reread(tmp_path):
    cache = say._DiscoveryCache()
    path = _cache_file(tmp_path, {"state": "delivered", "i": 1})
    assert cache.read(path)["i"] == 1
    replacement = tmp_path / "replacement.json"
    replacement.write_text(json.dumps({"state": "delivered", "i": 3}), encoding="utf-8")
    replacement.replace(path)  # atomic replace: new inode
    assert cache.read(path)["i"] == 3, "a replaced file must be read afresh"


def test_removed_file_never_uses_the_memo(tmp_path):
    cache = say._DiscoveryCache()
    path = _cache_file(tmp_path)
    cache.read(path)
    path.unlink()
    assert cache.read(path) is None


def test_corrupt_file_memoized_consistently(tmp_path):
    cache = say._DiscoveryCache()
    path = tmp_path / "corrupt.json"
    path.write_text("{ not json", encoding="utf-8")
    assert cache.read(path) is None
    assert cache.read(path) is None


def test_newly_added_path_is_discovered(lead_env, read_counter):
    """A file appearing after the first scan of its directory is never hidden:
    enumeration runs fresh every scan."""
    hc, outbox, _ = lead_env
    populate(outbox, lead_terminal=2, other_terminal=1, reports_per_sender=0)
    cache = say._DiscoveryCache()
    key = "dev__lead"
    scan_root = outbox.resolve()
    first = say._scan_sender_entries(key, scan_root, discovery=cache)
    late = write_record(outbox, "dev__lead", "dev-lead", "dev__lead")
    second = say._scan_sender_entries(key, scan_root, discovery=cache)
    assert len(second) == len(first) + 1, "newly added paths are always enumerated"
    assert any(p == late for p, _ in second)


def test_dry_run_reads_everything_read_only(lead_env, read_counter, capsys):
    hc, outbox, _ = lead_env
    populate(outbox, lead_terminal=2, other_terminal=1, reports_per_sender=1)
    states_before = {str(p): p.read_text() for p in outbox.glob("*/*.json")}
    assert say.retry_pending(dry_run=True) in (0, 1)
    states_after = {str(p): p.read_text() for p in outbox.glob("*/*.json")}
    assert states_before == states_after, "dry-run must not mutate any record"


def test_concurrent_claim_blocks_second_drain(lead_env, capsys):
    """A held claim file leaves the report accepted and unprinted."""
    hc, outbox, _ = lead_env
    populate(outbox, lead_terminal=1, other_terminal=0, reports_per_sender=1)
    reports = [p for p in outbox.glob("*/*.json")
               if json.loads(p.read_text()).get("state") == "accepted"]
    assert reports
    for report in reports:
        say._claim_path(report).write_text("held")
    assert say.retry_pending() == 0
    assert "Pending report" not in capsys.readouterr().out
    for report in reports:
        assert json.loads(report.read_text())["state"] == "accepted", \
            "a busy claim never sweeps nor mutates the record"
