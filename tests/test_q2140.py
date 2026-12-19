"""Q-2140: read-only pending sweeps reuse one sender scan without weakening sends."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import time
import types
import uuid
from pathlib import Path

import pytest

from hx import host, say, say_intent, say_outbox, say_routing
from hx.__main__ import main


NOW = dt.datetime(2026, 12, 19, 12, 0, tzinfo=dt.timezone.utc)
POLICY = {
    "lead_role": "lead",
    "say": {"work_ttl_seconds": 86400, "pending_max_age_s": 86400,
            "resubmit_wait_seconds": 0.001},
}


def iso(seconds: float = 0) -> str:
    return (NOW + dt.timedelta(seconds=seconds)).isoformat()


def member(name: str, *, role: str | None = None, kind: str = "codex",
           address: str = "t1", session_id: str | None = None) -> host.Member:
    team = name.rsplit("-", 1)[0]
    return host.Member(
        name=name, team=team, role=role or name.rsplit("-", 1)[-1], kind=kind,
        status="idle", cwd="/repo", address=address,
        session_id=session_id or f"ses-{name}", session_reason=None,
        focused=None, turn=4, created_ms=1,
    )


class FakeHost:
    def __init__(self):
        self.members = {
            "dev-codex": member("dev-codex", address="t9"),
            "dev-opencode": member("dev-opencode", kind="opencode", address="t13"),
            "dev-lead": member("dev-lead", role="lead", kind="claude", address="t24"),
        }
        self.sent: list[tuple[str, str]] = []
        self.keys: list[tuple[str, str]] = []

    def own(self):
        return self.members["dev-codex"]

    def all_members(self):
        return list(self.members.values())

    def team(self, prefix):
        return {row["name"]: row for row in self.all_members() if row["name"].startswith(prefix)}

    def info(self, name):
        return self.members[name]

    def read(self, name, lines=80):
        return "› \n\n  gpt-5.2-codex high · 91% context left" if self.members[name]["kind"] == "codex" else "┃  \nBuild · opencode"

    def send_checked(self, name, text, **kwargs):
        self.sent.append((name, text))
        turn = self.members[name]["turn"]
        self.members[name]["turn"] += 1
        return host.SendResult(started=True, status="idle", turn=turn, ended=False, reason=None)

    def send_slash(self, member, command):
        self.keys.append((member["name"], command))
        return True

    def press(self, member, *keys):
        return True


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    clock = {"now": NOW}

    class Clock(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            current = clock["now"]
            return current.astimezone(tz) if tz else current.replace(tzinfo=None)

    fake = FakeHost()
    monkeypatch.setattr(say.datetime, "datetime", Clock)
    monkeypatch.setattr(host, "detect", lambda: fake)
    monkeypatch.setenv("HX_PROJECT_ROOT", str(tmp_path))
    monkeypatch.setenv("HX_LEDGER_PATH", str(tmp_path / ".hx" / "ledger.json"))
    monkeypatch.setenv("HX_LOCK_PATH", str(tmp_path / ".hx" / "ledger.lock"))
    monkeypatch.setenv("HX_LEASES_PATH", str(tmp_path / "leases.json"))
    monkeypatch.setenv("HX_LEASES_LOCK_PATH", str(tmp_path / "leases.lock"))
    monkeypatch.setattr(say_routing, "_policy", lambda: dict(POLICY))
    monkeypatch.setattr(say_intent, "_jotarium_status", lambda ref: None)
    monkeypatch.setattr(say, "_under_pressure", lambda name: False)
    monkeypatch.setattr(say, "_over_pace", lambda *args, **kwargs: False)
    monkeypatch.setattr(say_routing, "_validate_brief_for_receiver", lambda *args, **kwargs: None)
    monkeypatch.setattr(say_routing, "_validate_report_owner", lambda *args, **kwargs: None)
    return types.SimpleNamespace(tmp=tmp_path, fake=fake, monkeypatch=monkeypatch)


def write_record(
    root: Path,
    *,
    sender: str = "dev-codex",
    sender_key: str | None = "dev__codex",
    legacy_dir: bool = False,
    target: str = "dev-opencode",
    body: str | None = None,
    state: str = "pending",
    created_at: str | None = None,
    message_id: str | None = None,
    task_id: str | None = "Q-2140",
    session_id: str = "ses-dev-opencode",
    delivered: bool = False,
    **fields,
) -> Path:
    message_id = message_id or uuid.uuid4().hex
    created_at = created_at or iso(-300)
    key = sender_key or sender.replace("-", "__", 1)
    team, _, role = key.partition("__")
    directory = root / ".hx" / "outbox" / (f"{team}-{role}" if legacy_dir else key)
    directory.mkdir(parents=True, exist_ok=True)
    record = {
        "id": message_id,
        "sender": sender,
        "sender_key": sender_key,
        "target": target,
        "body": body if body is not None else f"continue {message_id}",
        "text": f"[team from {sender}] {body if body is not None else 'continue'}",
        "created_at": created_at,
        "updated_at": created_at,
        "state": state,
        "delivered": delivered,
        "delivered_at": created_at if delivered else None,
        "session_id": session_id,
        "task_id": task_id,
        "expires_at": iso(3600),
        "history": [{"state": "held", "at": created_at}],
    }
    record.update(fields)
    path = directory / f"{message_id}.json"
    path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    return path


def delivered_equivalent(root: Path, source: dict, *, message_id: str, seconds: int = -100,
                         **fields) -> Path:
    return write_record(
        root,
        sender=str(source["sender"]), sender_key=str(source["sender_key"]), target=str(source["target"]),
        body=str(source["body"]), state="delivered", delivered=True,
        created_at=iso(seconds), message_id=message_id,
        task_id=source.get("task_id"), session_id=str(source.get("session_id")),
        brief_fingerprints=source.get("brief_fingerprints"), receipt="submitted",
        **fields,
    )


def seed_benchmark_outbox(root: Path) -> dict[str, int]:
    counts = {"sender_files": 0, "unresolved": 0}
    for index in range(40):
        write_record(root, body=f"unique worker unit {index}", message_id=f"bench-{index:02d}",
                     created_at=iso(-240 + index), task_id=f"Q-31{index:02d}")
        counts["sender_files"] += 1
        counts["unresolved"] += 1
    for index in range(2):
        write_record(root, body=f"legacy worker unit {index}", message_id=f"legacy-{index}",
                     legacy_dir=True, sender_key=None, created_at=iso(-200 + index),
                     task_id=f"Q-32{index}")
        counts["sender_files"] += 1
        counts["unresolved"] += 1
    write_record(root, body="uncertain worker unit", message_id="uncertain", state="uncertain",
                 created_at=iso(-180), task_id="Q-3299")
    write_record(root, body="[team report from dev-codex] protected report", target="dev-lead",
                 message_id="lead-report", created_at=iso(-170), task_id=None)
    counts["sender_files"] += 2
    counts["unresolved"] += 2

    old_body = "equivalent ordinary worker brief"
    old_path = write_record(root, body=old_body, message_id="equiv-old", created_at=iso(-500), task_id="Q-3300")
    old_record = json.loads(old_path.read_text(encoding="utf-8"))
    delivered_equivalent(root, old_record, message_id="equiv-new")
    counts["sender_files"] += 2
    counts["unresolved"] += 1

    for index, state in enumerate(("delivered", "cancelled", "expired")):
        write_record(root, body=f"terminal {state}", state=state, delivered=state == "delivered",
                     message_id=f"terminal-{state}", created_at=iso(-400 + index), task_id=f"Q-33{index}")
        write_record(root, body=f"legacy terminal {state}", state=state, delivered=state == "delivered",
                     message_id=f"legacy-terminal-{state}", legacy_dir=True, sender_key=None,
                     created_at=iso(-390 + index), task_id=f"Q-34{index}")
        counts["sender_files"] += 2
    for index in range(3):
        write_record(root, sender="dev-sol2", sender_key="dev__sol2", body=f"other sender {index}",
                     message_id=f"other-{index}", task_id=f"Q-35{index}")
    return counts


def test_sender_scan_is_bounded_and_benchmark_is_under_five_seconds(env, capsys) -> None:
    seeded = seed_benchmark_outbox(env.tmp)
    original_read = say_outbox._read_record
    reads = {"count": 0}

    def slow_read(path: Path):
        reads["count"] += 1
        time.sleep(0.0015)
        return original_read(path)

    env.monkeypatch.setattr(say_outbox, "_read_record", slow_read)

    def measure():
        before = reads["count"]
        started = time.perf_counter()
        exit_code = main(["say", "--pending", "--dry-run"])
        elapsed = time.perf_counter() - started
        capsys.readouterr()
        assert exit_code == 0
        return reads["count"] - before, elapsed

    cold_reads, cold_elapsed = measure()
    warm_reads, warm_elapsed = measure()
    print(
        "Q2140_BENCH "
        f"cold_reads={cold_reads} cold_elapsed={cold_elapsed:.3f} "
        f"warm_reads={warm_reads} warm_elapsed={warm_elapsed:.3f} files={seeded['sender_files']}")
    for label, count, elapsed in (
            ("cold", cold_reads, cold_elapsed), ("warm", warm_reads, warm_elapsed)):
        assert count <= seeded["sender_files"], (
            f"{label} sender scan repeated: {count} record reads for {seeded['sender_files']} files")
        assert elapsed < 5.0, f"{label} synthetic sweep took {elapsed:.3f}s"


def tree_digests(root: Path) -> dict[str, str]:
    base = root / ".hx" / "outbox"
    return {
        str(path.relative_to(base)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(base.glob("*/*.json"))
    }


def test_dry_run_fates_match_uncached_classification_and_write_nothing(env, capsys) -> None:
    seed_benchmark_outbox(env.tmp)
    before = tree_digests(env.tmp)
    expected = {"expire": 0, "keep": 0, "resend": 0}
    for path, record, state in say.records_for("dev__codex"):
        assert record is not None
        lead_target = say._record_targets_lead(record, team="dev", policy=POLICY)
        action, _detail = say._classify_sweep(path, record, state, lead_target=lead_target, policy=POLICY)
        if action == "expire":
            expected["expire"] += 1
        elif state in {"uncertain", "accepted"} or action == "keep":
            expected["keep"] += 1
        else:
            expected["resend"] += 1

    assert say.retry_pending(dry_run=True) in (0, 1)
    out = capsys.readouterr().out
    summary = f"Dry run: expire {expected['expire']} keep {expected['keep']} resend {expected['resend']}"
    assert summary in out
    assert tree_digests(env.tmp) == before
    assert env.fake.sent == []
    assert env.fake.keys == []


def test_a_separate_sweep_sees_a_new_equivalent_delivery(env, capsys) -> None:
    old_path = write_record(env.tmp, body="same ordinary intent", message_id="sweep-old", created_at=iso(-500))
    assert say.retry_pending(dry_run=True) == 0
    capsys.readouterr()
    delivered_equivalent(env.tmp, json.loads(old_path.read_text(encoding="utf-8")), message_id="sweep-new")

    assert say.retry_pending(dry_run=True) == 0
    out = capsys.readouterr().out
    assert "Would expire sweep-old" in out
    assert "equivalent delivered" in out
    assert env.fake.sent == []


def test_actual_retry_revalidates_equivalent_delivery_inside_the_claim(env) -> None:
    old_path = write_record(env.tmp, body="live revalidation ordinary intent", message_id="race-old", created_at=iso(-500))
    original_deliver = say._deliver
    injected = {"done": False}

    def injecting_deliver(*args, **kwargs):
        if not injected["done"]:
            injected["done"] = True
            delivered_equivalent(
                env.tmp, json.loads(old_path.read_text(encoding="utf-8")), message_id="race-new")
        return original_deliver(*args, **kwargs)

    env.monkeypatch.setattr(say, "_deliver", injecting_deliver)
    assert say.retry_pending() == 0
    assert injected["done"] is True
    assert env.fake.sent == []
    assert env.fake.keys == []


def test_explicit_alternate_outbox_root_is_isolated_from_the_default_project(env, capsys) -> None:
    body = "alternate root ordinary intent"
    default_old = write_record(env.tmp, body=body, message_id="default-old", created_at=iso(-500))
    delivered_equivalent(env.tmp, json.loads(default_old.read_text(encoding="utf-8")), message_id="default-new")

    alternate_project = env.tmp / "alternate-project"
    alternate_root = alternate_project / ".hx" / "outbox"
    write_record(alternate_project, body=body, message_id="alternate-old", created_at=iso(-500))

    counts = say.dry_run_outbox(alternate_root)
    out = capsys.readouterr().out
    assert counts["expire"] == 0
    assert counts["resend"] == 1
    assert "resend alternate-old" in out
    assert "equivalent delivered" not in out


def write_real_brief_record(root: Path, brief: Path, *, message_id: str, created_at: str,
                            state: str = "pending") -> Path:
    body = f"New brief: read {brief.as_posix()} and do exactly that."
    original_now = say_outbox._now
    say_outbox._now = lambda: created_at
    try:
        path = say_outbox._write_outbox(
            "dev__codex", "dev-codex", "dev-opencode", body,
            f"[team from dev-codex] {body}", task_id="Q-2140",
            session_id="ses-dev-opencode", expires_at=iso(3600), message_id=message_id)
    finally:
        say_outbox._now = original_now
    if state != "pending":
        say_outbox._write_state(path, state, receipt="submitted")
    return path


def test_actual_brief_fingerprints_changed_bytes_and_revision_boundaries_survive_scan(env, capsys) -> None:
    briefs_dir = env.tmp / ".hx" / "briefs"
    briefs_dir.mkdir(parents=True, exist_ok=True)
    brief = briefs_dir / "q2140.md"
    original = "Jotarium: Q-2140\nImplement the cached sweep\n"
    brief.write_text(original, encoding="utf-8")
    old = write_real_brief_record(env.tmp, brief, message_id="brief-old", created_at=iso(-500))
    new = write_real_brief_record(env.tmp, brief, message_id="brief-new", created_at=iso(-100), state="delivered")
    old_data = json.loads(old.read_text(encoding="utf-8"))
    new_data = json.loads(new.read_text(encoding="utf-8"))
    assert old_data["brief_fingerprints"] == new_data["brief_fingerprints"]
    assert len(old_data["brief_fingerprints"][0]) == 64

    brief.write_text(original + "changed bytes\n", encoding="utf-8")
    assert say.retry_pending(dry_run=True) == 0
    out = capsys.readouterr().out
    assert "Would keep brief-old" in out
    assert "brief content changed" in out
    assert "Would expire brief-old" not in out

    brief.write_text(original, encoding="utf-8")
    assert say.retry_pending(dry_run=True) == 0
    out = capsys.readouterr().out
    assert "Would expire brief-old" in out
    assert "equivalent delivered" in out

    older_revision = write_record(
        env.tmp, body="same body but another revision", message_id="rev-old", created_at=iso(-450),
        revision="rev-a")
    delivered_equivalent(
        env.tmp, json.loads(older_revision.read_text(encoding="utf-8")),
        message_id="rev-new", revision="rev-b")
    capsys.readouterr()
    assert say.retry_pending(dry_run=True) == 0
    out = capsys.readouterr().out
    assert "Would expire rev-old" not in out
    assert env.fake.sent == []
    assert env.fake.keys == []


def test_a_record_terminal_mutation_before_transport_is_reread_under_claim(env) -> None:
    path = write_record(env.tmp, body="record mutation probe", message_id="mutation-old", created_at=iso(-300))
    original_deliver = say._deliver
    mutated = {"done": False}

    def mutating_deliver(*args, **kwargs):
        if not mutated["done"]:
            mutated["done"] = True
            data = json.loads(path.read_text(encoding="utf-8"))
            data["state"] = "cancelled"
            data["updated_at"] = iso()
            path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        return original_deliver(*args, **kwargs)

    env.monkeypatch.setattr(say, "_deliver", mutating_deliver)
    assert say.retry_pending() == 0
    assert mutated["done"] is True
    assert env.fake.sent == []
    assert env.fake.keys == []


def test_dry_run_outbox_uses_one_sender_scan_per_root_and_writes_nothing(env) -> None:
    total = 0
    for sender, key in (("dev-codex", "dev__codex"), ("dev-sol2", "dev__sol2")):
        for index in range(6):
            write_record(env.tmp, sender=sender, sender_key=key, body=f"{sender} diagnostic {index}",
                         message_id=f"{key}-{index}", task_id=f"Q-4{index}")
            total += 1
    before = tree_digests(env.tmp)
    original_read = say_outbox._read_record
    reads = {"count": 0}

    def counting_read(path: Path):
        reads["count"] += 1
        return original_read(path)

    env.monkeypatch.setattr(say_outbox, "_read_record", counting_read)
    counts = say.dry_run_outbox(env.tmp / ".hx" / "outbox")
    assert counts["resend"] == total
    assert reads["count"] <= total * 2, (
        "one initial unresolved pass plus at most one cached scan for each of two sender keys")
    assert tree_digests(env.tmp) == before
    assert env.fake.sent == []
    assert env.fake.keys == []


def test_normal_pending_keeps_41_unchanged_uncertain_without_claim_or_rescan(env, capsys):
    for index in range(41):
        write_record(env.tmp, message_id=f"uncertain-{index:02d}", state="uncertain",
                     task_id=f"Q-{4000 + index}")
    before = tree_digests(env.tmp)
    original_read = say_outbox._read_record
    original_claim = say_outbox._claim
    counts = {"reads": 0, "claims": 0}

    def counted_read(path):
        counts["reads"] += 1
        return original_read(path)

    def counted_claim(path):
        counts["claims"] += 1
        return original_claim(path)

    env.monkeypatch.setattr(say_outbox, "_read_record", counted_read)
    env.monkeypatch.setattr(say_outbox, "_claim", counted_claim)
    assert main(["say", "--pending"]) == 1
    assert "41 older uncertain records kept" in capsys.readouterr().out
    assert counts == {"reads": 41, "claims": 0}
    assert tree_digests(env.tmp) == before
    assert env.fake.sent == [] and env.fake.keys == []


def test_uncertain_snapshot_expire_requires_fresh_claim_revalidation(env):
    path = write_record(env.tmp, message_id="uncertain-expired", state="uncertain", expires_at=iso(-1))
    original_claim = say_outbox._claim
    claims = []

    def claim_after_extension(target):
        claims.append(target)
        record = json.loads(path.read_text(encoding="utf-8"))
        record["expires_at"] = iso(3600)
        path.write_text(json.dumps(record), encoding="utf-8")
        return original_claim(target)

    env.monkeypatch.setattr(say_outbox, "_claim", claim_after_extension)
    assert say.retry_pending() == 1
    assert claims == [path]
    assert json.loads(path.read_text(encoding="utf-8"))["state"] == "uncertain"
    assert env.fake.sent == [] and env.fake.keys == []


def test_uncertain_snapshot_keep_defers_new_expiry_until_next_sweep(env):
    path = write_record(env.tmp, message_id="uncertain-race", state="uncertain")
    original_classify = say_intent._classify_sweep
    original_claim = say_outbox._claim
    claims = []
    changed = False

    def classify_then_expire(*args, **kwargs):
        nonlocal changed
        result = original_classify(*args, **kwargs)
        if not changed:
            changed = True
            record = json.loads(path.read_text(encoding="utf-8"))
            record["expires_at"] = iso(-1)
            path.write_text(json.dumps(record), encoding="utf-8")
        return result

    def counted_claim(target):
        claims.append(target)
        return original_claim(target)

    env.monkeypatch.setattr(say_intent, "_classify_sweep", classify_then_expire)
    env.monkeypatch.setattr(say_outbox, "_claim", counted_claim)
    assert say.retry_pending() == 1
    assert claims == []
    assert json.loads(path.read_text(encoding="utf-8"))["state"] == "uncertain"
    assert say.retry_pending() == 0
    assert claims == [path]
    assert json.loads(path.read_text(encoding="utf-8"))["state"] == "expired"
    assert env.fake.sent == [] and env.fake.keys == []
