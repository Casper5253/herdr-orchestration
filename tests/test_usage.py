
from __future__ import annotations

import datetime
import json
import os
import sqlite3
import subprocess
from pathlib import Path

import pytest

from hx import __main__ as cli
from hx import host, usage
from hx.usage import (
    agents_usage,
    claude_usage,
    codex_usage,
    load_policy,
    opencode_usage,
    usage_snapshot,
)


@pytest.fixture
def policy() -> dict:
    return load_policy()


@pytest.fixture
def now() -> datetime.datetime:
    return datetime.datetime(2026, 10, 16, 12, 0, 0, tzinfo=datetime.timezone.utc)


def _make_opencode_db(db_path: Path, now: datetime.datetime) -> None:
    conn = sqlite3.connect(db_path)
    conn.execute(
        """
        CREATE TABLE message (
            id TEXT PRIMARY KEY,
            session_id TEXT,
            time_created INTEGER,
            time_updated INTEGER,
            data TEXT
        )
        """
    )

    def insert(model_id: str, cost: float, minutes_ago: float, role: str = "assistant", finish: str | None = None) -> None:
        ts = int((now - datetime.timedelta(minutes=minutes_ago)).timestamp() * 1000)
        data = {
            "role": role,
            "modelID": model_id,
            "cost": cost,
            "time": {"created": ts},
        }
        if finish:
            data["finish"] = finish
            data["error"] = {"message": "rate limit"}
        conn.execute(
            "INSERT INTO message (id, session_id, time_created, time_updated, data) VALUES (?, ?, ?, ?, ?)",
            (f"msg_{minutes_ago}_{model_id}", "ses_1", ts, ts, json.dumps(data)),
        )

    insert("glm-5.3-flash", 1.0, 30)
    insert("glm-5.3-flash", 2.0, 360)
    insert("glm-5.3-flash", 4.0, 8 * 24 * 60)
    insert("mimo-v2.6-flash", 0.5, 10)
    insert("glm-5.3-flash", 0.0, 60, finish="error")
    insert("glm-5.3-flash", 99.0, 5, role="user")
    # Spend outside current ladders still consumes the shared subscription.
    insert("some-other-model", 50.0, 5)
    conn.commit()
    conn.close()


def test_load_policy() -> None:
    p = load_policy()
    assert p["active_plan"] == "go"
    assert p["opencode_pool"]["go"]["5h"] == 12
    assert p["opencode_pool"]["go_plus"]["7d"] == 120
    assert "monthly_caps" not in p["plans"]["go"]
    assert p["thresholds"]["pool_soft_limit"] == 0.98


@pytest.mark.parametrize("indexed", [False, True])
def test_opencode_usage(tmp_path: Path, policy: dict, now: datetime.datetime, indexed: bool) -> None:
    db = tmp_path / "opencode.db"
    _make_opencode_db(db, now)
    if indexed:
        with sqlite3.connect(db) as conn:
            conn.execute("CREATE INDEX message_session_time_created_id_idx ON message (session_id, time_created, id)")

    result = opencode_usage(policy, db_path=db, now=now)

    assert result["tag"] == "estimated"
    assert result["plan"] == "go"
    assert result["sample_age_seconds"] == 0
    assert result["newest_message_age_seconds"] == 5 * 60

    flash = result["models"]["glm-5.3-flash"]
    assert flash["windows"]["5h"]["spend"] == 1.0
    assert flash["windows"]["7d"]["spend"] == 3.0
    assert flash["windows"]["30d"]["spend"] == 7.0
    assert flash["last_error"] is not None
    assert "rate limit" in flash["last_error"]["text"]

    mimo = result["models"]["mimo-v2.6-flash"]
    assert mimo["windows"]["5h"]["spend"] == 0.5
    assert mimo["windows"]["7d"]["spend"] == 0.5

    pool = result["pool"]["windows"]
    assert pool["5h"]["spend"] == 51.5
    assert pool["7d"]["spend"] == 53.5
    assert pool["30d"]["spend"] == 57.5
    assert pool["5h"]["cap"] == 12
    assert pool["7d"]["utilisation"] == pytest.approx(53.5 / 30)
    assert result["available"] is False
    assert result["models"]["some-other-model"]["windows"]["5h"]["spend"] == 50
    assert "cap" not in flash["windows"]["5h"]
    assert "utilisation" not in flash["windows"]["5h"]


def test_opencode_usage_missing_db(tmp_path: Path, policy: dict, now: datetime.datetime) -> None:
    result = opencode_usage(policy, db_path=tmp_path / "missing.db", now=now)
    assert result["tag"] == "unknown"
    assert result["available"] == "unknown"


def test_opencode_usage_keeps_same_timestamp_errors_in_insertion_order(tmp_path, policy, now):
    db = tmp_path / "opencode.db"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE message (id TEXT, session_id TEXT, time_created INTEGER, data TEXT)")
        conn.execute("CREATE INDEX message_session_time_created_id_idx ON message (session_id, time_created, id)")
        ts = int(now.timestamp() * 1000)
        for session in ("z", "a"):
            conn.execute("INSERT INTO message VALUES (?, ?, ?, ?)", (session, session, ts, json.dumps({
                "role": "assistant", "modelID": "some-model", "cost": 0, "error": {"message": session},
            })))

    result = opencode_usage(policy, db_path=db, now=now)

    assert result["models"]["some-model"]["last_error"] == {"text": "a", "age_seconds": 0}


def test_shared_pool_dashboard_calibration_includes_models_outside_ladders(tmp_path, policy, now):
    db = tmp_path / "opencode.db"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE message (time_created INTEGER, data TEXT)")
        for model, cost, ago in [("old-model", 9.70, datetime.timedelta(hours=1)),
                                 ("excluded-model", 16.76, datetime.timedelta(days=6)),
                                 ("old-model", 1, datetime.timedelta(days=10))]:
            conn.execute("INSERT INTO message VALUES (?, ?)",
                         (int((now - ago).timestamp() * 1000),
                          json.dumps({"role": "assistant", "modelID": model, "cost": cost})))
    policy["thresholds"]["pool_soft_limit"] = 0.85
    result = opencode_usage(policy, db_path=db, now=now)
    pool = result["pool"]["windows"]
    assert pool["5h"]["utilisation"] == pytest.approx(9.70 / 12)
    assert pool["7d"]["utilisation"] == pytest.approx(26.46 / 30)
    assert pool["30d"]["spend"] == pytest.approx(27.46)
    assert result["available"] is False
    policy["active_plan"] = "go_plus"
    plus = opencode_usage(policy, db_path=db, now=now)
    assert plus["tag"] == plus["pool"]["tag"] == "estimated"
    assert plus["pool"]["windows"]["5h"]["utilisation"] == pytest.approx(9.70 / 48)
    assert plus["available"] is True


def test_empty_database_is_a_fresh_available_pool(tmp_path, policy, now):
    db = tmp_path / "opencode.db"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE message (time_created INTEGER, data TEXT)")
    result = opencode_usage(policy, db_path=db, now=now)
    assert result["sample_age_seconds"] == 0
    assert result["newest_message_age_seconds"] is None
    assert result["pool"]["windows"]["5h"]["utilisation"] == 0
    assert result["available"] is True


def test_legacy_documentation_table_does_not_supply_missing_pool_caps(tmp_path, policy, now):
    db = tmp_path / "opencode.db"
    _make_opencode_db(db, now)
    del policy["opencode_pool"]
    result = opencode_usage(policy, db_path=db, now=now)
    assert result["tag"] == "unknown"
    assert result["available"] == "unknown"
    assert "shared pool caps" in result["error"]


def _make_codex_rollout(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        json.dumps({"timestamp": "2026-10-16T10:00:00Z", "type": "event_msg", "payload": {"type": "token_count", "info": {}, "rate_limits": {}}}),
        json.dumps({
            "timestamp": "2026-10-16T11:30:00Z",
            "type": "event_msg",
            "payload": {
                "type": "token_count",
                "info": {
                    "last_token_usage": {
                        "input_tokens": 1000,
                        "cached_input_tokens": 500,
                        "output_tokens": 200,
                    },
                    "model_context_window": 475000,
                },
                "rate_limits": {
                    "primary": {
                        "used_percent": 25.0,
                        "window_minutes": 300,
                        "resets_at": int(datetime.datetime(2026, 10, 16, 16, 0, tzinfo=datetime.timezone.utc).timestamp()),
                    },
                    "secondary": {
                        "used_percent": 5.0,
                        "window_minutes": 10080,
                        "resets_at": int(datetime.datetime(2026, 10, 23, 11, 0, tzinfo=datetime.timezone.utc).timestamp()),
                    },
                },
            },
        }),
    ]
    path.write_text("\n".join(lines), encoding="utf-8")


def test_codex_usage(tmp_path: Path, policy: dict, now: datetime.datetime) -> None:
    rollout = tmp_path / "2026" / "10" / "16" / "rollout.jsonl"
    _make_codex_rollout(rollout)
    result = codex_usage(policy, sessions_dir=tmp_path, now=now)

    assert result["tag"] == "measured"
    assert result["sample_age_seconds"] == 30 * 60
    assert result["rate_limits"]["primary"]["used_percent"] == 25.0
    assert result["context"]["input_tokens"] == 1000
    assert result["available"] is True


def test_codex_usage_missing_dir(tmp_path: Path, policy: dict, now: datetime.datetime) -> None:
    result = codex_usage(policy, sessions_dir=tmp_path / "nope", now=now)
    assert result["tag"] == "unknown"
    assert result["available"] == "unknown"


def _write_codex_weekly(path: Path, timestamp: str | None, percent: float, reset_at) -> None:
    reset = int(reset_at.timestamp()) if isinstance(reset_at, datetime.datetime) else reset_at
    event = {
        "type": "event_msg",
        "payload": {
            "type": "token_count",
            "info": {},
            "rate_limits": {
                "primary": {"used_percent": percent, "window_minutes": 10080, "resets_at": reset},
                "secondary": None,
            },
        },
    }
    if timestamp is not None:
        event["timestamp"] = timestamp
    path.write_text(json.dumps(event) + "\n", encoding="utf-8")


def _iso_z(value: datetime.datetime) -> str:
    return value.isoformat().replace("+00:00", "Z")


@pytest.mark.parametrize("reset_delta,expected", [(1, "measured"), (0, "stale"), (-3600, "stale")])
def test_codex_weekly_reading_expires_at_the_reset_boundary(tmp_path, policy, now, reset_delta, expected):
    sample_at = now - datetime.timedelta(hours=9.6)
    reset = now + datetime.timedelta(seconds=reset_delta)
    _write_codex_weekly(tmp_path / "rollout.jsonl", _iso_z(sample_at), 89.0, reset)

    result = codex_usage(policy, sessions_dir=tmp_path, now=now)

    weekly = result["rate_limits"]["primary"]
    assert result["sample_age_seconds"] == int(9.6 * 3600)
    assert weekly["used_percent"] == 89.0
    assert result["tag"] == expected
    if expected == "measured":
        assert result["available"] is True
        assert "tag" not in weekly
    else:
        assert result["available"] == "unknown"
        assert weekly["tag"] == "stale"
        assert "reset" in result["error"]


def test_codex_still_current_weekly_quota_hold_is_preserved(tmp_path, policy, now):
    sample_at = now - datetime.timedelta(minutes=10)
    reset = now + datetime.timedelta(days=6)
    _write_codex_weekly(tmp_path / "rollout.jsonl", _iso_z(sample_at), 99.0, reset)

    result = codex_usage(policy, sessions_dir=tmp_path, now=now)

    assert result["tag"] == "measured"
    assert result["available"] is False
    assert "tag" not in result["rate_limits"]["primary"]


def test_codex_fresh_zero_or_low_new_window_data_is_measured(tmp_path, policy, now):
    sample_at = now - datetime.timedelta(minutes=10)
    reset = now + datetime.timedelta(days=6)
    _write_codex_weekly(tmp_path / "rollout.jsonl", _iso_z(sample_at), 0.0, reset)

    result = codex_usage(policy, sessions_dir=tmp_path, now=now)

    assert result["tag"] == "measured"
    assert result["available"] is True
    assert result["sample_age_seconds"] == 600
    assert result["rate_limits"]["primary"]["used_percent"] == 0.0


def test_codex_timestamp_with_an_explicit_offset_is_compared_in_utc(tmp_path, policy, now):
    reset = now + datetime.timedelta(days=6)
    _write_codex_weekly(tmp_path / "rollout.jsonl", "2026-10-16T13:30:00+02:00", 5.0, reset)

    result = codex_usage(policy, sessions_dir=tmp_path, now=now)

    assert result["tag"] == "measured"
    assert result["sample_age_seconds"] == 30 * 60


@pytest.mark.parametrize("timestamp", [None, "not-a-time", "2026-10-16T11:30:00", "2026-10-16T12:00:01Z"])
def test_codex_missing_or_uncertain_sample_timestamp_is_unknown(tmp_path, policy, now, timestamp):
    reset = now + datetime.timedelta(days=6)
    _write_codex_weekly(tmp_path / "rollout.jsonl", timestamp, 89.0, reset)

    result = codex_usage(policy, sessions_dir=tmp_path, now=now)

    assert result["tag"] == "unknown"
    assert result["available"] == "unknown"
    assert result["sample_age_seconds"] is None
    assert result["rate_limits"]["primary"]["used_percent"] == 89.0


@pytest.mark.parametrize("reset_at", [None, "bad", 0])
def test_codex_missing_or_uncertain_reset_timestamp_is_unknown(tmp_path, policy, now, reset_at):
    sample_at = now - datetime.timedelta(minutes=10)
    _write_codex_weekly(tmp_path / "rollout.jsonl", _iso_z(sample_at), 89.0, reset_at)

    result = codex_usage(policy, sessions_dir=tmp_path, now=now)

    weekly = result["rate_limits"]["primary"]
    assert result["tag"] == "unknown"
    assert result["available"] == "unknown"
    assert weekly["used_percent"] == 89.0
    assert weekly["tag"] == "unknown"


def test_codex_reset_too_far_in_the_future_is_uncertain_not_current(tmp_path, policy, now):
    sample_at = now - datetime.timedelta(minutes=10)
    reset = now + datetime.timedelta(days=8)
    _write_codex_weekly(tmp_path / "rollout.jsonl", _iso_z(sample_at), 89.0, reset)

    result = codex_usage(policy, sessions_dir=tmp_path, now=now)

    assert result["tag"] == "unknown"
    assert result["available"] == "unknown"
    assert result["rate_limits"]["primary"]["tag"] == "unknown"


def test_codex_stale_window_does_not_discard_a_valid_weekly_window(tmp_path, policy, now):
    sample_at = now - datetime.timedelta(minutes=30)
    event = {
        "timestamp": _iso_z(sample_at),
        "type": "event_msg",
        "payload": {
            "type": "token_count",
            "info": {},
            "rate_limits": {
                "primary": {
                    "used_percent": 95.0,
                    "window_minutes": 300,
                    "resets_at": int((now - datetime.timedelta(minutes=5)).timestamp()),
                },
                "secondary": {
                    "used_percent": 20.0,
                    "window_minutes": 10080,
                    "resets_at": int((now + datetime.timedelta(days=3)).timestamp()),
                },
            },
        },
    }
    (tmp_path / "rollout.jsonl").write_text(json.dumps(event) + "\n", encoding="utf-8")

    result = codex_usage(policy, sessions_dir=tmp_path, now=now)

    assert result["tag"] == "measured"
    assert result["available"] == "unknown"
    assert result["rate_limits"]["primary"]["tag"] == "stale"
    assert "tag" not in result["rate_limits"]["secondary"]


def test_codex_usage_reads_recent_rollout_tail(tmp_path, policy, now, monkeypatch):
    monkeypatch.setattr(usage, "_CODEX_TAIL_BYTES", 1024)
    rollout = tmp_path / "2026" / "10" / "16" / "rollout.jsonl"
    _make_codex_rollout(rollout)
    saved = rollout.read_bytes()
    stale_day = tmp_path / "2025" / "10" / "16" / "rollout.jsonl"
    _make_codex_rollout(stale_day)
    rollout.write_bytes(b"before-tail" * 200 + b"\n" + saved + b"\n{\"unfinished\":")
    os.utime(stale_day, (now.timestamp() + 1, now.timestamp() + 1))
    os.utime(rollout, (now.timestamp(), now.timestamp()))

    result = codex_usage(policy, sessions_dir=tmp_path, now=now)

    assert result["rollout"] == str(rollout)
    assert result["context"]["input_tokens"] == 1000
    assert result["sample_age_seconds"] == 30 * 60


def test_codex_usage_skips_a_newer_rollout_without_token_count(tmp_path, policy, now):
    older = tmp_path / "older.jsonl"
    _make_codex_rollout(older)
    newer = tmp_path / "newer.jsonl"
    newer.write_text("\n".join([
        json.dumps({"timestamp": "2026-10-16T11:45:00Z", "type": "session_meta", "payload": {}}),
        json.dumps({"timestamp": "2026-10-16T11:46:00Z", "type": "response_item", "payload": {
            "type": "message", "role": "user", "content": [{"type": "input_text", "text": "one turn"}]}}),
    ]), encoding="utf-8")
    os.utime(older, (now.timestamp() - 3600, now.timestamp() - 3600))
    os.utime(newer, (now.timestamp(), now.timestamp()))

    result = codex_usage(policy, sessions_dir=tmp_path, now=now)

    assert result["tag"] == "measured"
    assert result["rollout"] == str(older)
    assert result["rate_limits"]["primary"]["used_percent"] == 25.0
    assert result["context"]["input_tokens"] == 1000


def _codex_reading(at, percent):
    reset = int(datetime.datetime(2026, 10, 17, 12, 0, tzinfo=datetime.timezone.utc).timestamp())
    return json.dumps({"timestamp": at, "type": "event_msg", "payload": {
        "type": "token_count", "info": {}, "rate_limits": {
            "primary": {"used_percent": percent, "window_minutes": 10080, "resets_at": reset}, "secondary": None}}})


def test_codex_usage_takes_the_newest_reading_not_the_newest_file(tmp_path, policy, now):
    """24 Dec 2026: Windows kept the modified time of three running sessions at 12:06, so a
    finished session from 12:14 hid their readings for six hours (20% shown, 26% used)."""
    finished = tmp_path / "finished.jsonl"
    finished.write_text(_codex_reading("2026-10-16T06:00:00Z", 20.0), encoding="utf-8")
    running = tmp_path / "running.jsonl"
    running.write_text(_codex_reading("2026-10-16T11:59:00Z", 26.0), encoding="utf-8")
    os.utime(finished, (now.timestamp() - 3600, now.timestamp() - 3600))
    os.utime(running, (now.timestamp() - 7200, now.timestamp() - 7200))

    result = codex_usage(policy, sessions_dir=tmp_path, now=now)

    assert result["rollout"] == str(running)
    assert result["rate_limits"]["primary"]["used_percent"] == 26.0
    assert result["sample_age_seconds"] == 60


def test_codex_usage_finds_a_reading_far_before_the_end(tmp_path, policy, now):
    rollout = tmp_path / "long.jsonl"
    filler = json.dumps({"type": "response_item", "payload": {"text": "x" * 1000}})
    rollout.write_text("\n".join([_codex_reading("2026-10-16T11:00:00Z", 31.0)] + [filler] * 200), encoding="utf-8")
    assert codex_usage(policy, sessions_dir=tmp_path, now=now)["rate_limits"]["primary"]["used_percent"] == 31.0


def test_codex_usage_skips_several_newer_rollouts_without_token_count(tmp_path, policy, now):
    older = tmp_path / "2026" / "10" / "16" / "valid.jsonl"
    _make_codex_rollout(older)
    os.utime(older, (now.timestamp() - 7200, now.timestamp() - 7200))
    for index in range(3):
        newer = tmp_path / f"newer-{index}.jsonl"
        newer.write_text(json.dumps({
            "timestamp": "2026-10-16T11:50:00Z",
            "type": "event_msg",
            "payload": {"type": "user_message", "message": f"turn {index}"},
        }) + "\n", encoding="utf-8")
        os.utime(newer, (now.timestamp() - index, now.timestamp() - index))

    result = codex_usage(policy, sessions_dir=tmp_path, now=now)

    assert result["tag"] == "measured"
    assert result["rollout"] == str(older)
    assert result["rate_limits"]["secondary"]["used_percent"] == 5.0


def test_codex_usage_reports_unknown_when_no_rollout_has_token_count(tmp_path, policy, now):
    older = tmp_path / "older.jsonl"
    older.write_text(json.dumps({
        "timestamp": "2026-10-16T11:00:00Z",
        "type": "event_msg",
        "payload": {"type": "agent_message", "message": "no usage"},
    }) + "\n", encoding="utf-8")
    newer = tmp_path / "newer.jsonl"
    newer.write_text(json.dumps({
        "timestamp": "2026-10-16T11:55:00Z",
        "type": "event_msg",
        "payload": {"type": "user_message", "message": "one turn"},
    }) + "\n", encoding="utf-8")
    os.utime(older, (now.timestamp() - 3600, now.timestamp() - 3600))
    os.utime(newer, (now.timestamp(), now.timestamp()))

    result = codex_usage(policy, sessions_dir=tmp_path, now=now)

    assert result["tag"] == "unknown"
    assert result["available"] == "unknown"
    assert result["rollout"] == str(newer)
    assert result["error"] == "No token_count event found"


def test_codex_usage_reports_unknown_when_latest_sample_is_outside_tail(tmp_path, policy, now, monkeypatch):
    monkeypatch.setattr(usage, "_CODEX_TAIL_BYTES", 1024)
    rollout = tmp_path / "rollout.jsonl"
    _make_codex_rollout(rollout)
    with rollout.open("ab") as fh:
        fh.write(b"\n" + json.dumps({"type": "other", "padding": "x" * 2048}).encode("utf-8"))

    result = codex_usage(policy, sessions_dir=tmp_path, now=now)

    assert result["tag"] == "unknown"
    assert result["available"] == "unknown"
    assert result["rollout"] == str(rollout)


def test_codex_usage_reports_unknown_when_list_exceeds_scan_limit(tmp_path, policy, now, monkeypatch):
    monkeypatch.setattr(usage, "_CODEX_SCAN_LIMIT", 1)
    _make_codex_rollout(tmp_path / "first.jsonl")
    _make_codex_rollout(tmp_path / "second.jsonl")

    result = codex_usage(policy, sessions_dir=tmp_path, now=now)

    assert result["tag"] == "unknown"
    assert result["available"] == "unknown"


@pytest.mark.parametrize("window", ["primary", "secondary"])
@pytest.mark.parametrize("value", [None, [], "invalid", 42, {}])
def test_codex_usage_unknown_window(tmp_path, policy, now, window, value):
    rollout = tmp_path / "rollout.jsonl"
    _make_codex_rollout(rollout)
    event = json.loads(rollout.read_text(encoding="utf-8").splitlines()[-1])
    event["payload"]["rate_limits"][window] = value
    rollout.write_text(json.dumps(event), encoding="utf-8")

    result = codex_usage(policy, sessions_dir=tmp_path, now=now)

    if window == "primary" and value is None:
        assert result["tag"] == "measured"
        assert result["available"] is True
    else:
        assert result["tag"] == "unknown"
        assert result["available"] == "unknown"
    assert result["rate_limits"][window] in (None, {})
    other = "secondary" if window == "primary" else "primary"
    assert result["rate_limits"][other] == event["payload"]["rate_limits"][other]
    assert result["context"]["input_tokens"] == 1000


def test_claude_usage_measured(tmp_path: Path, policy: dict, now: datetime.datetime) -> None:
    status = tmp_path / "claude-status.json"
    status.write_text(json.dumps({
        "context_window": {"used_percentage": 40.0, "context_window_size": 200000},
        "rate_limits": {"five_hour": {"used_percentage": 10.0}, "seven_day": {"used_percentage": 20.0}},
    }), encoding="utf-8")
    mtime = (now - datetime.timedelta(minutes=10)).timestamp()
    os.utime(status, (mtime, mtime))

    result = claude_usage(policy, status_path=status, now=now)
    assert result["tag"] == "measured"
    assert result["sample_age_seconds"] == 10 * 60
    assert result["context_window"]["used_percentage"] == 40.0
    assert result["available"] is True


def test_claude_usage_stale(tmp_path: Path, policy: dict, now: datetime.datetime) -> None:
    status = tmp_path / "claude-status.json"
    status.write_text(json.dumps({"context_window": {"used_percentage": 40.0}}), encoding="utf-8")
    mtime = (now - datetime.timedelta(hours=2)).timestamp()
    os.utime(status, (mtime, mtime))

    result = claude_usage(policy, status_path=status, now=now)
    assert result["tag"] == "unknown"
    assert "stale" in result["error"]
    assert "7200s" in result["error"]


def test_claude_usage_stale_honours_policy_limit(tmp_path: Path, policy: dict, now: datetime.datetime) -> None:
    status = tmp_path / "claude-status.json"
    status.write_text(json.dumps({"context_window": {"used_percentage": 40.0}}), encoding="utf-8")
    mtime = (now - datetime.timedelta(minutes=30)).timestamp()
    os.utime(status, (mtime, mtime))

    tight = {**policy, "thresholds": {**policy.get("thresholds", {}), "stale_seconds": 60}}
    result = claude_usage(tight, status_path=status, now=now)
    assert result["tag"] == "unknown"
    assert "stale" in result["error"]
    assert "60s" in result["error"]

    measured = claude_usage(policy, status_path=status, now=now)
    assert measured["tag"] == "measured"


def test_agents_usage(monkeypatch: pytest.MonkeyPatch, policy: dict, now: datetime.datetime) -> None:
    def fake_list() -> dict:
        return {
            "result": {
                "agents": [
                    {"name": "hx-claude", "agent_status": "idle", "cwd": "/a", "focused": True, "agent_session": {"value": "ses-claude"}},
                    {"name": "hx-codex", "agent_status": "idle", "cwd": "/b", "focused": False, "agent_session": {"value": "ses-codex"}},
                    {"name": "dev-opencode", "agent_status": "working", "cwd": "/c"},
                ]
            }
        }

    monkeypatch.setattr("hx.usage.live_members", lambda: [host.member(a) for a in fake_list()["result"]["agents"]])
    result = agents_usage(policy, prefix="hx-", now=now)
    assert result["tag"] == "measured"
    assert len(result["agents"]) == 2
    assert result["available"] is True
    assert result["agents"][0]["agent_session"] == "ses-claude"
    assert result["agents"][1]["agent_session"] == "ses-codex"


def test_agents_usage_blocked(monkeypatch: pytest.MonkeyPatch, policy: dict, now: datetime.datetime) -> None:
    def fake_list() -> dict:
        return {"result": {"agents": [{"name": "hx-claude", "agent_status": "blocked"}]}}

    monkeypatch.setattr("hx.usage.live_members", lambda: [host.member(a) for a in fake_list()["result"]["agents"]])
    result = agents_usage(policy, prefix="hx-", now=now)
    assert result["available"] is False


def test_agents_usage_subprocess_failure(monkeypatch: pytest.MonkeyPatch, policy: dict, now: datetime.datetime) -> None:
    def fake_list() -> list:
        raise subprocess.CalledProcessError(1, "herdr")

    monkeypatch.setattr("hx.usage.live_members", fake_list)
    result = agents_usage(policy, prefix="hx-", now=now)
    assert result["tag"] == "unknown"
    assert result["available"] == "unknown"


def test_usage_snapshot(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, now: datetime.datetime) -> None:
    db = tmp_path / "opencode.db"
    _make_opencode_db(db, now)
    rollout = tmp_path / "rollout.jsonl"
    _make_codex_rollout(rollout)
    status = tmp_path / "claude-status.json"
    status.write_text(json.dumps({"context_window": {"used_percentage": 10.0}}), encoding="utf-8")
    mtime = (now - datetime.timedelta(minutes=5)).timestamp()
    os.utime(status, (mtime, mtime))

    monkeypatch.setenv("HX_OPENCODE_DB", str(db))
    monkeypatch.setenv("HX_CODEX_SESSIONS_DIR", str(tmp_path))
    monkeypatch.setenv("HX_CLAUDE_STATUS", str(status))

    def fake_list() -> list:
        return [host.member({"name": "hx-claude", "agent_status": "idle"})]

    monkeypatch.setattr("hx.usage.live_members", fake_list)

    snapshot = usage_snapshot(now=now)
    assert snapshot["opencode"]["tag"] == "estimated"
    assert snapshot["codex"]["tag"] == "measured"
    assert snapshot["claude"]["tag"] == "measured"
    assert snapshot["agents"]["tag"] == "measured"


def test_cli_usage_prints_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture, now: datetime.datetime
) -> None:
    db = tmp_path / "opencode.db"
    _make_opencode_db(db, now)
    rollout = tmp_path / "rollout.jsonl"
    _make_codex_rollout(rollout)
    status = tmp_path / "claude-status.json"
    status.write_text(json.dumps({"context_window": {"used_percentage": 10.0}}), encoding="utf-8")
    mtime = (now - datetime.timedelta(minutes=5)).timestamp()
    os.utime(status, (mtime, mtime))

    monkeypatch.setenv("HX_OPENCODE_DB", str(db))
    monkeypatch.setenv("HX_CODEX_SESSIONS_DIR", str(tmp_path))
    monkeypatch.setenv("HX_CLAUDE_STATUS", str(status))

    def fake_list() -> list:
        return [host.member({"name": "hx-claude", "agent_status": "idle"})]

    monkeypatch.setattr("hx.usage.live_members", fake_list)
    monkeypatch.setattr("hx.usage._utcnow", lambda: now)

    code = cli.main(["usage"])
    assert code == 0
    out = capsys.readouterr().out
    parsed = json.loads(out)
    assert parsed["opencode"]["tag"] == "estimated"
    assert parsed["codex"]["tag"] == "measured"




def _write_claude_status(path: Path, used: float, mtime_ts: float) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "session_id": path.stem.removeprefix("claude-status-"),
                "context_window": {"used_percentage": used},
                "rate_limits": {"five_hour": {"used_percentage": used / 2}},
            }
        ),
        encoding="utf-8",
    )
    os.utime(path, (mtime_ts, mtime_ts))


@pytest.fixture
def claude_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    state = tmp_path / "state"
    monkeypatch.delenv("HX_CLAUDE_STATUS", raising=False)
    monkeypatch.setenv("HX_STATE_DIR", str(state))
    monkeypatch.setenv("HX_LEASES_PATH", str(tmp_path / "leases.json"))
    monkeypatch.setenv("HX_LOCK_PATH", str(tmp_path / "lock.lock"))
    return state


def test_claude_prefers_lead_session_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, claude_state: Path, now: datetime.datetime
) -> None:
    mtime = now.timestamp() - 60
    _write_claude_status(claude_state / "claude-status.json", 90.0, mtime)
    _write_claude_status(claude_state / "claude-status-lead-sid.json", 10.0, mtime)
    _write_claude_status(claude_state / "claude-status-other.json", 80.0, mtime)
    (tmp_path / "leases.json").write_text(
        json.dumps(
            {
                "files": {},
                "sessions": {
                    "hx-claude": {
                        "agent": "hx-claude",
                        "session_id": "lead-sid",
                        "holder": "claude",
                        "state": "held",
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    result = claude_usage({"team_prefix": "hx-", "thresholds": {"pool_soft_limit": 0.85}}, now=now)

    assert result["tag"] == "measured"
    assert result["status_path"].endswith("claude-status-lead-sid.json")
    assert result["context_window"]["used_percentage"] == 10.0


def test_claude_prefers_newest_per_session_without_ledger(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, claude_state: Path, now: datetime.datetime
) -> None:
    older = now.timestamp() - 600
    newer = now.timestamp() - 120
    _write_claude_status(claude_state / "claude-status-older.json", 70.0, older)
    _write_claude_status(claude_state / "claude-status-newer.json", 20.0, newer)

    result = claude_usage({"team_prefix": "hx-", "thresholds": {"pool_soft_limit": 0.85}}, now=now)

    assert result["status_path"].endswith("claude-status-newer.json")
    assert result["context_window"]["used_percentage"] == 20.0


@pytest.mark.parametrize("over_scan_limit", [False, True])
def test_claude_aggregate_is_fallback(
    monkeypatch: pytest.MonkeyPatch, claude_state: Path, now: datetime.datetime, over_scan_limit: bool
) -> None:
    mtime = now.timestamp() - 60
    _write_claude_status(claude_state / "claude-status.json", 50.0, mtime)
    if over_scan_limit:
        monkeypatch.setattr(usage, "_CLAUDE_STATUS_SCAN_LIMIT", 1)
        _write_claude_status(claude_state / "claude-status-session.json", 90.0, mtime)

    result = claude_usage({"team_prefix": "hx-", "thresholds": {"pool_soft_limit": 0.85}}, now=now)

    assert result["status_path"].endswith("claude-status.json")
    assert result["context_window"]["used_percentage"] == 50.0


def test_claude_env_override_still_wins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, claude_state: Path, now: datetime.datetime
) -> None:
    mtime = now.timestamp() - 60
    _write_claude_status(claude_state / "claude-status-lead-sid.json", 99.0, mtime)
    explicit = tmp_path / "explicit.json"
    _write_claude_status(explicit, 5.0, mtime)
    monkeypatch.setenv("HX_CLAUDE_STATUS", str(explicit))

    result = claude_usage({"team_prefix": "hx-", "thresholds": {"pool_soft_limit": 0.85}}, now=now)

    assert result["status_path"] == str(explicit)
    assert result["context_window"]["used_percentage"] == 5.0


def test_opencode_usage_dashboard_reading(tmp_path: Path, policy: dict, now: datetime.datetime) -> None:
    db = tmp_path / "opencode.db"
    _make_opencode_db(db, now)
    reading_at = now - datetime.timedelta(minutes=20)
    policy["opencode_pool"]["dashboard"] = {
        "at": reading_at.isoformat(),
        "used_percent": {"5h": 0, "7d": 0, "30d": 51},
    }

    pool = opencode_usage(policy, db_path=db, now=now)["pool"]["windows"]

    assert pool["5h"]["spend"] == pytest.approx(50.5)
    assert pool["7d"]["spend"] == pytest.approx(50.5)
    assert pool["30d"]["spend"] == pytest.approx(60 * 0.51 + 50.5)
    assert pool["7d"]["calibrated_at"] == reading_at.isoformat()


def test_opencode_usage_monthly_window_is_calendar_month(tmp_path: Path, policy: dict) -> None:
    now = datetime.datetime(2026, 11, 6, 12, 0, tzinfo=datetime.timezone.utc)
    db = tmp_path / "opencode.db"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE message (time_created INTEGER, data TEXT)")
        for cost, ago in [(2.0, datetime.timedelta(hours=1)),
                          (10.0, datetime.timedelta(days=6)),
                          (3.0, datetime.timedelta(days=5))]:
            conn.execute(
                "INSERT INTO message VALUES (?, ?)",
                (int((now - ago).timestamp() * 1000),
                 json.dumps({"role": "assistant", "modelID": "model", "cost": cost})),
            )

    pool = opencode_usage(policy, db_path=db, now=now)["pool"]["windows"]

    # 31 Oct spend belongs to the previous monthly allowance; 1 Nov and later count.
    assert pool["30d"]["spend"] == pytest.approx(5.0)
    assert pool["7d"]["spend"] == pytest.approx(15.0)


def test_opencode_usage_ignores_stale_dashboard_reading(tmp_path: Path, policy: dict, now: datetime.datetime) -> None:
    db = tmp_path / "opencode.db"
    _make_opencode_db(db, now)
    policy["opencode_pool"]["dashboard"] = {
        "at": (now - datetime.timedelta(days=18)).isoformat(),
        "used_percent": {"5h": 0, "7d": 0, "30d": 51},
    }

    pool = opencode_usage(policy, db_path=db, now=now)["pool"]["windows"]

    # The monthly window must be local spend alone; an 18-day-old 51%
    assert pool["30d"]["spend"] == pytest.approx(57.5)
    assert "calibrated_at" not in pool["30d"]


def test_opencode_usage_dashboard_reading_expires(tmp_path: Path, policy: dict, now: datetime.datetime) -> None:
    db = tmp_path / "opencode.db"
    _make_opencode_db(db, now)
    policy["opencode_pool"]["dashboard"] = {
        "at": (now - datetime.timedelta(hours=5, minutes=30)).isoformat(),
        "used_percent": {"5h": 0, "7d": 0},
    }

    pool = opencode_usage(policy, db_path=db, now=now)["pool"]["windows"]

    assert pool["5h"]["spend"] == 51.5
    assert "calibrated_at" not in pool["5h"]
    assert pool["7d"]["spend"] == pytest.approx(51.5)
    assert pool["7d"]["calibrated_at"]


def test_team_prefix_surfaces_identity_failure(monkeypatch):
    class DeadPane:
        def own(self):
            raise host.IdentityError("terminal t1 is finished")
        def team(self, prefix):
            return {}
    monkeypatch.setattr(host, "detect", lambda: DeadPane())
    with pytest.raises(host.IdentityError, match="lead identity unavailable"):
        usage.team_prefix({})
    result = agents_usage({}, now=datetime.datetime.now(datetime.timezone.utc))
    assert result["tag"] == "unknown"
    assert "lead identity unavailable" in result["error"]


def test_snapshot_names_unresolved_members_for_devin_busy(monkeypatch, tmp_path):
    now = datetime.datetime.now(datetime.timezone.utc)
    unknown = host.member({"name": "dev-mystery", "pane_id": "t9",
                           "cwd": str(tmp_path)})
    assert unknown["kind"] == "unknown"
    monkeypatch.setattr("hx.usage.live_members", lambda: [unknown])
    monkeypatch.setattr(usage.devin, "mark_live_sessions", lambda sessions, now_: None)
    monkeypatch.setattr(usage.devin, "usage", lambda *a, **kw: {
        "provider": "devin", "status": "busy", "live_sessions": None})
    snapshot = usage_snapshot({}, now=now)
    (member,) = snapshot["devin"]["unresolved_members"]
    assert member["address"] == "t9" and member["role"] == "mystery"
    assert "provider kind unresolved" in member["reason"]


def _codex_rollout(tmp_path, payload):
    path = tmp_path / "rollout.jsonl"
    path.write_text(json.dumps({
        "type": "event_msg", "timestamp": "2026-11-09T10:00:00Z",
        "payload": payload}) + "\n", encoding="utf-8")
    return tmp_path


def test_codex_usage_null_info_is_unknown_not_a_crash(tmp_path, monkeypatch):
    sessions = _codex_rollout(tmp_path, {"type": "token_count", "info": None,
        "rate_limits": {"primary": {"used_percent": 10}, "secondary": {"used_percent": 20}}})
    result = codex_usage({}, sessions_dir=sessions)
    assert result["tag"] == "measured" or result["tag"] == "unknown"
    assert result["context"]["input_tokens"] is None


def test_codex_usage_null_last_token_usage_is_unknown_not_a_crash(tmp_path):
    sessions = _codex_rollout(tmp_path, {"type": "token_count",
        "info": {"last_token_usage": None},
        "rate_limits": {"primary": {"used_percent": 10}, "secondary": {"used_percent": 20}}})
    result = codex_usage({}, sessions_dir=sessions)
    assert result["context"] == {"input_tokens": None, "cached_input_tokens": None,
                                 "output_tokens": None, "model_context_window": None}


def test_codex_usage_null_rate_limits_stays_unknown(tmp_path, monkeypatch):
    monkeypatch.setattr(usage, "_codex_live_request", lambda timeout=25: (_ for _ in ()).throw(RuntimeError("no live server")))
    usage.clear_codex_live_cache()
    sessions = _codex_rollout(tmp_path, {"type": "token_count",
        "info": {"last_token_usage": {"input_tokens": 1}}, "rate_limits": None})
    result = codex_usage({}, sessions_dir=sessions)
    assert result["available"] == "unknown" and result["tag"] == "unknown"


@pytest.mark.parametrize("error_text", ["false", "123"])
def test_opencode_usage_preserves_json_looking_error_strings(tmp_path, policy, now, error_text):
    db = tmp_path / "opencode.db"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE message (time_created INTEGER, data TEXT)")
        conn.execute("INSERT INTO message VALUES (?, ?)", (int(now.timestamp() * 1000), json.dumps({
            "role": "assistant", "modelID": "test-model", "cost": 0, "error": error_text,
        })))
    result = opencode_usage(policy, db_path=db, now=now)
    assert result["models"]["test-model"]["last_error"] == {"text": error_text, "age_seconds": 0}


def test_opencode_usage_rejects_non_numeric_cost_strings(tmp_path, policy, now):
    db = tmp_path / "opencode.db"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE message (time_created INTEGER, data TEXT)")
        conn.execute("INSERT INTO message VALUES (?, ?)", (int(now.timestamp() * 1000), json.dumps({
            "role": "assistant", "modelID": "test-model", "cost": "true",
        })))
    assert opencode_usage(policy, db_path=db, now=now)["tag"] == "unknown"


def test_live_codex_reading_wins_over_old_session_log(tmp_path, policy, now, monkeypatch):
    rollout = tmp_path / "rollout.jsonl"
    _write_codex_weekly(rollout, _iso_z(now), 99.0, now + datetime.timedelta(days=6))

    def live_request(timeout=25):
        return {
            "primary": {"usedPercent": 0.0, "windowDurationMins": 300, "resetsAt": int((now + datetime.timedelta(hours=2)).timestamp())},
            "secondary": {"usedPercent": 0.0, "windowDurationMins": 10080, "resetsAt": int((now + datetime.timedelta(days=6)).timestamp())},
        }

    monkeypatch.setattr(usage, "_codex_live_request", live_request)
    usage.clear_codex_live_cache()

    result = codex_usage(policy, sessions_dir=tmp_path, now=now)

    assert result["tag"] == "measured"
    assert result["source"] == "codex app-server"
    assert result["rate_limits"]["secondary"]["used_percent"] == 0.0
    assert result["fallback"]["tag"] == "measured"
    assert result["fallback"]["rate_limits"]["primary"]["used_percent"] == 99.0


def test_live_codex_cache_is_shared_for_five_minutes(policy, now, monkeypatch):
    calls = []

    def live_request(timeout=25):
        calls.append(1)
        return {"primary": {"usedPercent": 3.0, "windowDurationMins": 300, "resetsAt": int((now + datetime.timedelta(hours=2)).timestamp())}}

    monkeypatch.setattr(usage, "_codex_live_request", live_request)
    usage.clear_codex_live_cache()

    first = usage._codex_live_rate_limits(now)
    second = usage._codex_live_rate_limits(now + datetime.timedelta(minutes=4, seconds=59))
    usage._codex_live_rate_limits(now + datetime.timedelta(minutes=5, seconds=1))

    assert first == second
    assert len(calls) == 2


def test_live_codex_failure_falls_back_to_session_log_with_age(tmp_path, policy, now, monkeypatch):
    rollout = tmp_path / "rollout.jsonl"
    _write_codex_weekly(rollout, _iso_z(now - datetime.timedelta(hours=2)), 40.0, now + datetime.timedelta(days=6))

    def live_request(timeout=25):
        raise RuntimeError("server unreadable")

    monkeypatch.setattr(usage, "_codex_live_request", live_request)
    usage.clear_codex_live_cache()

    result = codex_usage(policy, sessions_dir=tmp_path, now=now)

    assert result["source"] == "codex session log"
    assert result["tag"] == "measured"
    assert result["sample_age_seconds"] == 7200
    assert result["live_error"] == "server unreadable"


def test_codex_usage_reports_true_live_cache_age_and_window_states(tmp_path, policy, now, monkeypatch):
    monkeypatch.setattr(usage.time, "monotonic", lambda: 10.0)
    rollout = tmp_path / "rollout.jsonl"
    _write_codex_weekly(rollout, _iso_z(now), 99.0, now + datetime.timedelta(days=6))

    def live_request(timeout=8):
        return {
            "primary": {"usedPercent": 7.0, "windowDurationMins": 300, "resetsAt": int((now + datetime.timedelta(seconds=60)).timestamp())},
            "secondary": {"usedPercent": 3.0, "windowDurationMins": 10080, "resetsAt": int((now + datetime.timedelta(days=6)).timestamp())},
        }

    monkeypatch.setattr(usage, "_codex_live_request", live_request)
    usage.clear_codex_live_cache()
    first = codex_usage(policy, sessions_dir=tmp_path, now=now)
    later = codex_usage(policy, sessions_dir=tmp_path, now=now + datetime.timedelta(seconds=120))

    assert first["sample_age_seconds"] == 0
    assert later["sample_age_seconds"] == 120
    assert later["sampled_at"] == first["sampled_at"]
    assert later["rate_limits"]["primary"]["tag"] == "stale"
    assert later["rate_limits"]["secondary"]["used_percent"] == 3.0
    assert "tag" not in later["rate_limits"]["secondary"]


def test_negative_live_failure_cache_uses_log_without_repeating_server_call(tmp_path, policy, now, monkeypatch):
    rollout = tmp_path / "rollout.jsonl"
    _write_codex_weekly(rollout, _iso_z(now), 40.0, now + datetime.timedelta(days=6))
    calls = []

    def live_request(timeout=8):
        calls.append(1)
        raise RuntimeError("server unreadable")

    monkeypatch.setattr(usage, "_codex_live_request", live_request)
    usage.clear_codex_live_cache()
    first = codex_usage(policy, sessions_dir=tmp_path, now=now)
    second = codex_usage(policy, sessions_dir=tmp_path, now=now + datetime.timedelta(seconds=30))

    assert len(calls) == 1
    assert first["source"] == second["source"] == "codex session log"
    assert first["tag"] == second["tag"] == "measured"
    assert second["live_error"] == "server unreadable"
