import datetime as dt
import json

import pytest

from hx import pace, say, usage

pytestmark = pytest.mark.pace_hold

BRIEF = r"New brief: read C:\repo\.hx\briefs\Q-1.md and do exactly that."
POSIX_BRIEF = "New brief: read /repo/.hx/briefs/Q-1.md and do exactly that."


def test_posix_pointer_is_a_brief_too(monkeypatch):
    _pools(monkeypatch, "ahead")
    assert say._over_pace("dev-codex", POSIX_BRIEF)


def _pools(monkeypatch, codex, opencode="underused", hold=True):
    monkeypatch.setattr(usage, "load_policy", lambda: {"pace": {"hold_briefs": hold}})
    monkeypatch.setattr(usage, "usage_snapshot", lambda policy: {})
    monkeypatch.setattr(pace, "build", lambda snapshot, policy: {"pools": {
        "codex": {"status": codex, "reason": "ahead on 5h: defer optional work"},
        "opencode": {"status": opencode}, "devin": {"status": "free"}, "claude": {"status": "on_pace"}}})


def test_brief_to_pool_ahead_of_pace_is_held_and_names_room(monkeypatch, capsys):
    _pools(monkeypatch, "ahead")
    assert say._over_pace("dev-codex", BRIEF)
    err = capsys.readouterr().err
    assert "ahead of pace" in err and "opencode" in err and "devin" in err


def test_brief_to_pool_on_pace_is_sent(monkeypatch):
    _pools(monkeypatch, "on_pace")
    assert not say._over_pace("dev-codex", BRIEF)


def test_plain_message_is_never_held(monkeypatch):
    _pools(monkeypatch, "ahead")
    assert not say._over_pace("dev-codex", "Change of order: pause now.")


def test_policy_can_turn_the_hold_off(monkeypatch):
    _pools(monkeypatch, "ahead", hold=False)
    assert not say._over_pace("dev-codex", BRIEF)


def test_unknown_usage_fails_open(monkeypatch):
    monkeypatch.setattr(usage, "load_policy", lambda: {})
    def boom(policy):
        raise OSError("usage unavailable")
    monkeypatch.setattr(usage, "usage_snapshot", boom)
    assert not say._over_pace("dev-codex", BRIEF)


def test_crossed_weekly_reset_is_old_and_never_holds_a_brief(tmp_path, monkeypatch, capsys):
    now = dt.datetime(2026, 12, 28, 10, tzinfo=dt.timezone.utc)
    sample_at = now - dt.timedelta(hours=9.6)
    reset = now - dt.timedelta(minutes=1)
    rollout = tmp_path / "rollout.jsonl"
    event = {
        "timestamp": sample_at.isoformat(),
        "type": "event_msg",
        "payload": {
            "type": "token_count",
            "rate_limits": {
                "primary": {
                    "used_percent": 89.0,
                    "window_minutes": 10080,
                    "resets_at": int(reset.timestamp()),
                },
                "secondary": None,
            },
        },
    }
    rollout.write_text(json.dumps(event), encoding="utf-8")
    monkeypatch.setattr(usage, "load_policy", lambda: {})
    monkeypatch.setattr(usage, "usage_snapshot", lambda policy: {
        "codex": usage.codex_usage(policy, sessions_dir=tmp_path, now=now),
    })
    monkeypatch.setattr(pace, "_utcnow", lambda: now)

    reading = usage.codex_usage({}, sessions_dir=tmp_path, now=now)
    assert reading["tag"] == "stale"
    assert reading["available"] == "unknown"
    assert reading["rate_limits"]["primary"]["used_percent"] == 89.0

    assert pace.command() == 0
    out = capsys.readouterr().out
    assert "codex unknown" in out
    assert "89%" not in out
    assert say._over_pace("dev-codex", BRIEF) is False


def test_stale_short_window_does_not_hide_a_valid_weekly_window(tmp_path, monkeypatch, capsys):
    now = dt.datetime(2026, 12, 28, 10, tzinfo=dt.timezone.utc)
    sample_at = now - dt.timedelta(minutes=30)
    event = {
        "timestamp": sample_at.isoformat(),
        "type": "event_msg",
        "payload": {
            "type": "token_count",
            "rate_limits": {
                "primary": {
                    "used_percent": 95.0,
                    "window_minutes": 300,
                    "resets_at": int((now - dt.timedelta(minutes=5)).timestamp()),
                },
                "secondary": {
                    "used_percent": 20.0,
                    "window_minutes": 10080,
                    "resets_at": int((now + dt.timedelta(days=3)).timestamp()),
                },
            },
        },
    }
    (tmp_path / "rollout.jsonl").write_text(json.dumps(event), encoding="utf-8")
    monkeypatch.setattr(usage, "load_policy", lambda: {})
    monkeypatch.setattr(usage, "usage_snapshot", lambda policy: {
        "codex": usage.codex_usage(policy, sessions_dir=tmp_path, now=now),
    })
    monkeypatch.setattr(pace, "_utcnow", lambda: now)

    assert pace.command() == 0
    out = capsys.readouterr().out
    assert "codex underused (7d 20% used" in out
    assert "95%" not in out
    assert say._over_pace("dev-codex", BRIEF) is False


@pytest.mark.parametrize("worker", ["dev-codex", "dev-sol-orch"])
@pytest.mark.parametrize("slot", ["primary", "secondary"])
def test_weekly_only_rollout_paces_briefs_on_weekly_reset(tmp_path, monkeypatch, capsys, slot, worker):
    now = dt.datetime(2026, 12, 16, 10, tzinfo=dt.timezone.utc)
    rollout = tmp_path / "rollout.jsonl"
    monkeypatch.setattr(usage, "load_policy", lambda: {})
    monkeypatch.setattr(usage, "usage_snapshot", lambda policy: {
        "codex": usage.codex_usage(policy, sessions_dir=tmp_path, now=now),
    })
    monkeypatch.setattr(pace, "_utcnow", lambda: now)

    for used_percent, held in [(0.0, False), (40.0, True)]:
        limits = dict.fromkeys(("primary", "secondary"))
        limits[slot] = {
            "used_percent": used_percent,
            "window_minutes": 10080,
            "resets_at": int((now + dt.timedelta(days=6)).timestamp()),
        }
        event = {
            "timestamp": now.isoformat(),
            "type": "event_msg",
            "payload": {"type": "token_count", "rate_limits": limits},
        }
        rollout.write_text(json.dumps(event), encoding="utf-8")

        assert pace.command() == 0
        assert f"codex {'ahead' if held else 'on_pace'} (7d" in capsys.readouterr().out
        assert say._over_pace(worker, BRIEF) is held
        stderr = capsys.readouterr().err
        assert ("ahead on 7d" in stderr) is held
        assert "5h" not in stderr
