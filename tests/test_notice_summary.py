import datetime as dt
import json
from types import SimpleNamespace

import pytest

from hx import host, notice_summary, say_outbox, team_stalls, team_watch
from hx.__main__ import main

NOW = 1_800_000_000
POLICY = {"lead_role": "lead", "team_prefix": "dev-"}
SHAPES = ("pending", "queued-busy", "accepted", "awaiting-input", "uncertain", "expired")


def message(root, number, *, age=0, state="pending", urgent=False):
    key = "dev__lead"
    directory = root / key
    directory.mkdir(parents=True, exist_ok=True)
    mid = f"m{number:04d}"
    created = dt.datetime.fromtimestamp(NOW - age, dt.timezone.utc).isoformat()
    record = dict(id=mid, sender="dev-lead", sender_key=key, target=f"dev-r{number % 10}",
                  state=state, delivered=state == "delivered", created_at=created,
                  now=urgent, note="check\nreason\r\nnext", body="private\nmessage")
    (directory / f"{mid}.json").write_text(json.dumps(record), encoding="utf-8")
    return record


@pytest.fixture
def rig(tmp_path, monkeypatch):
    monkeypatch.setenv("HX_PROJECT_ROOT", str(tmp_path))
    monkeypatch.setattr(team_stalls.usage, "load_policy", lambda: POLICY)
    monkeypatch.setattr(team_stalls.time, "time", lambda: NOW)
    lead = host.Member(name="dev-lead", team="dev", role="lead", kind="codex", status="working")
    drafts = {f"dev-r{i}": "unsent draft" for i in range(10)}
    members = {name: host.Member(name=name, team="dev", role=name[4:], kind="codex",
                                status="blocked") for name in drafts}
    members[lead["name"]] = lead
    fake = SimpleNamespace(own=lambda: lead, team=lambda prefix: members,
                           read=lambda name, lines: drafts[name])
    inputs = []

    def sent(*args, **kwargs):
        inputs.append(args)
        raise AssertionError("unexpected input")

    fake.send_checked = sent

    class ScheduledHost:
        def __new__(cls):
            return fake

    monkeypatch.setattr(host, "HcHost", ScheduledHost)
    monkeypatch.setattr(host, "detect", lambda: fake)
    monkeypatch.setattr(team_watch.say, "notify", sent)
    monkeypatch.setattr(team_watch.say, "retry_pending_for", sent)
    return SimpleNamespace(fake=fake, inputs=inputs, drafts=drafts,
                           outbox=tmp_path / ".hx" / "outbox",
                           summary=tmp_path / ".hx" / "team-notices-dev.json")


def watch(rig, now=NOW):
    output = []
    ticks = [0]

    def sleep(interval):
        ticks[0] += interval

    team_watch.watch(detected=rig.fake, controller=SimpleNamespace(policy=POLICY),
                     emit=output.append, clock=lambda: ticks[0], sleep=sleep,
                     wall_clock=lambda: now, timeout=2)
    return ticks[0], [json.loads(line) for line in output]


def files(root):
    return {path: path.read_bytes() for path in root.rglob("*") if path.is_file()}


def test_scheduled_summary_and_both_readers(rig, capsys):
    records = [message(rig.outbox, i, age=(i // 20) * 60, state=SHAPES[i % len(SHAPES)])
               for i in range(505)]
    message(rig.outbox, 505, state="delivered", urgent=True)
    before = files(rig.outbox)
    drafts = rig.drafts.copy()
    assert team_stalls.run("dev") == 0
    capsys.readouterr()
    snapshot = json.loads(rig.summary.read_bytes())
    assert len(list(rig.summary.parent.glob("team-notices*.json"))) == 1
    assert b"private" not in rig.summary.read_bytes()
    assert len(rig.summary.read_bytes().splitlines()) == 12
    expected = {}
    for record in sorted(records, key=lambda r: r["created_at"], reverse=True):
        expected.setdefault(record["target"], []).append(record["id"])
    actual = {group["target"]: [entry["id"] for entry in group["entries"]]
              for group in snapshot["groups"]}
    assert list(actual.items()) == list(expected.items())
    assert sum(map(len, actual.values())) == 505
    original = {record["id"]: record for record in records}
    for group in snapshot["groups"]:
        for entry in group["entries"]:
            record = original[entry["id"]]
            assert (entry["state"], entry["reason"]) == (record["state"], record["note"])
    assert main(["say", "--list"]) == 1
    listed = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    elapsed, watched = watch(rig)
    assert elapsed == 2 and listed == watched and len(listed) == 10
    for line, (target, ids) in zip(listed, expected.items()):
        assert line["target"] == target
        assert [e["id"] for e in line["entries"]] == ids
        assert line["signals"] == []
    assert team_stalls.check(rig.fake, policy=POLICY, now=NOW + 1800, outbox_root=rig.outbox)
    assert watch(rig, NOW + 1800)[0] == 2
    assert files(rig.outbox) == before and rig.drafts == drafts and not rig.inputs


def test_only_fresh_corrections_signal_once(rig):
    for i, age in enumerate([0, 599, 600, -1]):
        message(rig.outbox, i, age=age, urgent=True)
    message(rig.outbox, 4)
    message(rig.outbox, 5, state="delivered", urgent=True)
    message(rig.outbox, 6, state="expired", urgent=True)
    before = files(rig.outbox)
    assert team_stalls.run("dev") == 0
    elapsed, rows = watch(rig)
    assert elapsed == 0
    assert [mid for row in rows for mid in row["signals"]] == ["m0000", "m0001"]
    assert {e["id"] for row in rows for e in row["entries"]} == {
        "m0000", "m0001", "m0002", "m0003", "m0004", "m0006"}
    assert team_stalls.run("dev") == 0
    elapsed, rows = watch(rig)
    assert elapsed == 2 and not any(row["signals"] for row in rows)
    elapsed, rows = watch(rig, NOW + 1800)
    assert elapsed == 2 and all(row["status"] == "stale" for row in rows)
    assert files(rig.outbox) == before and not rig.inputs


def test_missing_dry_run_empty_bad_record_and_interruption(rig, capsys, monkeypatch):
    assert main(["say", "--list"]) == 1
    assert "unknown" in capsys.readouterr().out
    message(rig.outbox, 1)
    before = files(rig.summary.parent)
    assert team_stalls.run("dev", dry_run=True) == 0
    assert files(rig.summary.parent) == before
    assert team_stalls.run("dev") == 0
    saved = rig.summary.read_bytes()
    bad = rig.outbox / "dev__lead" / "broken.json"
    bad.write_text("{", encoding="utf-8")
    assert team_stalls.run("dev") == 1
    assert "broken.json" in capsys.readouterr().out
    assert rig.summary.read_bytes() == saved
    bad.unlink()
    message(rig.outbox, 2)
    with monkeypatch.context() as patch:
        replace = say_outbox.os.replace

        def interrupted(src, dest):
            if dest == rig.summary:
                raise OSError("interrupted")
            replace(src, dest)

        patch.setattr(say_outbox.os, "replace", interrupted)
        assert team_stalls.run("dev") == 1
    assert rig.summary.read_bytes() == saved
    for path in rig.outbox.glob("*/*.json"):
        path.unlink()
    assert team_stalls.run("dev") == 0
    assert json.loads(rig.summary.read_bytes())["groups"] == []
    rig.summary.write_text("{}", encoding="utf-8")
    assert watch(rig)[1][0]["status"] == "unknown"
    assert not rig.inputs

def test_id_lookup_and_sender_scope(rig, capsys):
    message(rig.outbox, 1, state="expired")
    message(rig.outbox, 2)
    assert team_stalls.run("dev") == 0
    capsys.readouterr()
    assert main(["say", "--pending", "m0001", "--list"]) == 0
    output = capsys.readouterr().out
    assert "m0001 -> dev-r1: expired" in output and "m0002" not in output
    rig.fake.own = lambda: rig.fake.team("dev")["dev-r1"]
    assert main(["say", "--list"]) == 0
    assert "No outstanding messages" in capsys.readouterr().out
    assert watch(rig) == (2, [])
    assert not rig.inputs


def test_expiry_after_scan_and_ordinary_work_do_not_wake_watch(rig):
    record = message(rig.outbox, 1, urgent=True)
    record["expires_at"] = dt.datetime.fromtimestamp(NOW + 1, dt.timezone.utc).isoformat()
    (rig.outbox / "dev__lead" / "m0001.json").write_text(json.dumps(record), encoding="utf-8")
    assert team_stalls.run("dev") == 0
    elapsed, rows = watch(rig, NOW + 1)
    assert elapsed == 2 and not rows[0]["signals"]
    assert not rig.inputs


def test_signal_precedes_idle_retry_and_consumption_is_durable(rig):
    message(rig.outbox, 1, urgent=True)
    assert team_stalls.run("dev") == 0
    rig.fake.team("dev")["dev-r1"]["status"] = "idle"
    elapsed, rows = watch(rig)
    assert elapsed == 0 and rows[0]["signals"] == ["m0001"]
    assert not rig.inputs
    rig.fake.team("dev")["dev-r1"]["status"] = "blocked"
    assert watch(rig)[0] == 2
    assert not rig.inputs


def test_duplicate_ids_across_roots_and_conflicts(rig, tmp_path):
    other = tmp_path / "other"
    message(rig.outbox, 1)
    message(other, 1)
    result = notice_summary.scan(rig.summary.parent, "dev", [rig.outbox, other], NOW, dry_run=False)
    assert result["messages"] == 1
    saved = rig.summary.read_bytes()
    message(other, 1, state="uncertain")
    with pytest.raises(ValueError, match="conflicting notice ID"):
        notice_summary.scan(rig.summary.parent, "dev", [rig.outbox, other], NOW, dry_run=False)
    assert rig.summary.read_bytes() == saved
