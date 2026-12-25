import datetime as dt

import pytest

from hx import pace

NOW = dt.datetime(2026, 11, 26, 12, 0, tzinfo=dt.timezone.utc)
CUTOFF = dt.datetime(2026, 12, 10, 10, tzinfo=dt.timezone.utc)
POLICY = {
    "pace": {"under": 0.10, "over": 0.10, "reset_soon": 0.50},
    "devin": {"enabled": True, "promo": {"ends_at": CUTOFF.isoformat()}},
}


def snapshot(codex_primary=5.0, codex_secondary=34.0, devin_active=True):
    now = NOW
    return {
        "timestamp": now.isoformat(),
        "codex": {
            "tag": "measured",
            "rate_limits": {
                "primary": {
                    "used_percent": codex_primary,
                    "window_minutes": 300,
                    "resets_at": int((now + dt.timedelta(hours=1)).timestamp()),
                },
                "secondary": {
                    "used_percent": codex_secondary,
                    "window_minutes": 10080,
                    "resets_at": int((now + dt.timedelta(days=3)).timestamp()),
                },
            },
        },
        "claude": {
            "tag": "measured",
            "rate_limits": {
                "five_hour": {"used_percentage": 10.0},
                "seven_day": {"used_percentage": 20.0},
            },
        },
        "opencode": {
            "tag": "measured",
            "pool": {
                "windows": {
                    "5h": {
                        "utilisation": 0.05,
                        "resets_at": (now + dt.timedelta(hours=1)).isoformat(),
                    },
                    "7d": {
                        "utilisation": 0.08,
                        "resets_at": (now + dt.timedelta(days=3)).isoformat(),
                    },
                    "30d": {
                        "utilisation": 0.04,
                        "resets_at": (now + dt.timedelta(days=20)).isoformat(),
                    },
                }
            },
        },
        "devin": {
            "tag": "measured",
            "status": "available" if devin_active else "disabled",
            "promo": {"active": devin_active},
        },
    }


def test_underused_codex_when_far_under_with_a_near_reset():
    report = pace.build(snapshot(), POLICY, NOW)
    pool = report["pools"]["codex"]
    assert pool["status"] == "underused"
    window = pool["windows"][0]
    assert window["name"] == "5h"
    assert round(window["used"], 2) == 0.05
    assert round(window["elapsed"], 2) == 0.80
    assert round(window["pace"], 2) == -0.75
    assert "underused" in report["line"]


def test_pool_over_pace_is_ahead():
    report = pace.build(snapshot(codex_primary=95.0), POLICY, NOW)
    assert report["pools"]["codex"]["status"] == "ahead"
    assert "ahead" in report["line"]


def test_unknown_is_not_exhausted():
    snap = snapshot()
    snap["codex"] = {"tag": "unknown", "rate_limits": None}
    report = pace.build(snap, POLICY, NOW)
    pool = report["pools"]["codex"]
    assert pool["status"] == "unknown"
    assert "not treated as exhausted" in pool["reason"]


def test_devin_promotion_reads_as_free():
    report = pace.build(snapshot(), POLICY, NOW)
    assert report["pools"]["devin"]["status"] == "free"
    assert "devin free" in report["line"]


def test_claude_without_resets_stays_unknown():
    report = pace.build(snapshot(), POLICY, NOW)
    pool = report["pools"]["claude"]
    assert pool["status"] == "unknown"
    assert pool["windows"][0]["used"] == 0.10


def test_pool_for_worker_names_the_quota_pool():
    assert pace.pool_for_worker("dev-codex") == "codex"
    assert pace.pool_for_worker("dev-devin") == "devin"
    assert pace.pool_for_worker("dev-opencode") == "opencode"
    assert pace.pool_for_worker("dev-lead") is None


@pytest.mark.parametrize("tag", ["unknown", "stale", "partial"])
def test_q1086_untrusted_provider_sample_cannot_decide_pace(tag):
    snap = snapshot(codex_primary=95.0)
    snap["codex"]["tag"] = tag

    pool = pace.build(snap, POLICY, NOW)["pools"]["codex"]

    assert [window["status"] for window in pool["windows"]] == ["unknown", "unknown"]
    assert pool["status"] == "unknown"


def test_q1086_untrusted_window_does_not_override_a_trusted_window():
    snap = snapshot(codex_primary=95.0)
    snap["codex"]["rate_limits"]["primary"]["tag"] = "stale"

    pool = pace.build(snap, POLICY, NOW)["pools"]["codex"]

    assert [window["status"] for window in pool["windows"]] == ["unknown", "underused"]
    assert pool["status"] == "underused"


def test_q1086_untrusted_opencode_pool_cannot_decide_pace():
    snap = snapshot()
    snap["opencode"]["pool"]["tag"] = "partial"

    pool = pace.build(snap, POLICY, NOW)["pools"]["opencode"]

    assert all(window["status"] == "unknown" for window in pool["windows"])
    assert pool["status"] == "unknown"


@pytest.mark.parametrize("seconds", [-1, 5 * 3600 + 1])
def test_q1086_reset_outside_window_is_unknown(seconds):
    snap = snapshot(codex_primary=60.0)
    del snap["codex"]["rate_limits"]["secondary"]
    snap["codex"]["rate_limits"]["primary"]["resets_at"] = (NOW + dt.timedelta(seconds=seconds)).isoformat()

    pool = pace.build(snap, POLICY, NOW)["pools"]["codex"]

    assert pool["windows"][0]["status"] == "unknown"
    assert pool["windows"][0]["pace"] is None
    assert pool["status"] == "unknown"


def test_q1086_luna_uses_the_codex_pool():
    assert pace.pool_for_worker("dev-luna") == "codex"


def test_q1086_pace_rechecks_devin_cutoff_on_an_old_sample(monkeypatch, capsys):
    monkeypatch.setattr(pace.usage, "load_policy", lambda: POLICY)
    monkeypatch.setattr(pace.usage, "usage_snapshot", lambda policy: snapshot())
    monkeypatch.setattr(pace, "_utcnow", lambda: CUTOFF)

    assert pace.command() == 0
    assert "devin free" not in capsys.readouterr().out


def test_weekly_overrun_alone_does_not_hold_the_pool():
    report = pace.build(snapshot(codex_primary=5.0, codex_secondary=95.0), POLICY, NOW)
    codex = report["pools"]["codex"]
    assert codex["status"] != "ahead"
    weekly = [w for w in codex["windows"] if w["name"] == "7d"][0]
    assert weekly["status"] == "on_pace"


def test_policy_can_hold_on_the_weekly_window_again():
    policy = dict(POLICY, pace=dict(POLICY.get("pace") or {}, hold_windows=["5h", "7d"]))
    report = pace.build(snapshot(codex_primary=5.0, codex_secondary=95.0), policy, NOW)
    assert report["pools"]["codex"]["status"] == "ahead"


def test_v1_seats_use_the_correct_quota_pools():
    assert pace.pool_for_worker("dev-sol-orch") == "codex"
    assert pace.pool_for_worker("dev-sol1") == "codex"
    assert pace.pool_for_worker("dev-sol2") == "codex"
    assert pace.pool_for_worker("dev-cloud1", "devin") == "cloud"
    assert pace.pool_for_worker("dev-cloud2") == "cloud"
    assert pace.status_for({"pools": {"devin": {"status": "ahead"}, "cloud": {"status": "free"}}}, "dev-cloud2", "devin") == "free"


WEEKLY_SECONDS = 7 * 24 * 3600
RESET_47H = 47 * 3600


def _weekly_snapshot(used_percent, reset_in_seconds, *, tag="measured", window_tag=None,
                     include_reset=True):
    weekly = {
        "used_percent": used_percent,
        "window_minutes": 10080,
        "resets_at": int((NOW + dt.timedelta(seconds=reset_in_seconds)).timestamp()),
    }
    if not include_reset:
        del weekly["resets_at"]
    if window_tag:
        weekly["tag"] = window_tag
    snap = snapshot()
    snap["codex"] = {
        "tag": tag,
        "rate_limits": {
            "primary": None,
            "secondary": weekly,
        },
    }
    return snap


def test_deep_verdict_is_eligible_at_exactly_15_points_under_elapsed():
    # 4.9 days left of 7 = 30% elapsed; 15% used is exactly 15 points under.
    elapsed_boundary = int(WEEKLY_SECONDS * 0.7)
    report = pace.build(_weekly_snapshot(15.0, elapsed_boundary), POLICY, NOW)
    deep = report["codex_deep"]
    assert deep["status"] == "eligible"
    assert deep["eligible"] is True
    assert "at least 15 points under" in deep["reason"]
    assert "codex deep session: eligible" in report["deep_line"]


def test_deep_verdict_is_not_eligible_just_under_15_points_under_elapsed():
    elapsed_boundary = int(WEEKLY_SECONDS * 0.7)
    report = pace.build(_weekly_snapshot(15.01, elapsed_boundary), POLICY, NOW)
    deep = report["codex_deep"]
    assert deep["status"] == "not_eligible"
    assert deep["eligible"] is False
    assert "codex deep session: not eligible" in report["deep_line"]


def test_deep_verdict_is_eligible_at_exactly_15_points_at_realistic_ratios():
    # 60% elapsed is 241920 seconds to reset; 45% used is exactly 15 points under.
    report = pace.build(_weekly_snapshot(45.0, 241920), POLICY, NOW)
    deep = report["codex_deep"]
    assert deep["status"] == "eligible"
    assert deep["eligible"] is True
    assert "at least 15 points under" in deep["reason"]
    assert deep["used"] == 0.45
    assert deep["elapsed"] == 0.6


def test_deep_verdict_is_not_eligible_just_below_15_points_at_realistic_ratios():
    report = pace.build(_weekly_snapshot(45.01, 241920), POLICY, NOW)
    deep = report["codex_deep"]
    assert deep["status"] == "not_eligible"
    assert deep["eligible"] is False


def test_deep_verdict_expires_at_the_reset_instant():
    report = pace.build(_weekly_snapshot(20.0, 0), POLICY, NOW)
    deep = report["codex_deep"]
    assert deep["status"] == "unknown"
    assert deep["eligible"] is False
    assert "expired" in deep["reason"]
    assert "80%" not in deep["reason"]


def test_deep_verdict_is_eligible_just_under_48_hours_with_more_than_20_percent_left():
    report = pace.build(_weekly_snapshot(79.9, RESET_47H), POLICY, NOW)
    deep = report["codex_deep"]
    assert deep["status"] == "eligible"
    assert deep["eligible"] is True
    assert "weekly reset in 47.0h" in deep["reason"]
    assert "left" in deep["reason"]


def test_deep_verdict_is_not_eligible_at_exactly_20_percent_left():
    report = pace.build(_weekly_snapshot(80.0, RESET_47H), POLICY, NOW)
    deep = report["codex_deep"]
    assert deep["status"] == "not_eligible"
    assert deep["eligible"] is False


def test_deep_verdict_is_not_eligible_at_exactly_48_hours():
    # 60% used on a 48h reset: not 15 points under elapsed (71.4%) and not under 48h.
    report = pace.build(_weekly_snapshot(60.0, 48 * 3600), POLICY, NOW)
    deep = report["codex_deep"]
    assert deep["status"] == "not_eligible"
    assert deep["eligible"] is False


def test_deep_verdict_is_eligible_just_under_48_hours_even_when_not_under_pace():
    report = pace.build(_weekly_snapshot(60.0, 48 * 3600 - 1), POLICY, NOW)
    deep = report["codex_deep"]
    assert deep["status"] == "eligible"
    assert deep["eligible"] is True
    assert "weekly reset in" in deep["reason"]


def test_deep_verdict_has_no_eligibility_on_a_normal_week():
    report = pace.build(_weekly_snapshot(55.0, 3 * 24 * 3600), POLICY, NOW)
    deep = report["codex_deep"]
    assert deep["status"] == "not_eligible"
    assert deep["eligible"] is False
    assert "is not 15 points under" in deep["reason"]


@pytest.mark.parametrize("snap,reason_part", [
    ({"codex": {"tag": "unknown", "rate_limits": None}}, "usage unknown"),
    ({"codex": {"tag": "stale", "rate_limits": {
        "secondary": {"used_percent": 0.0, "window_minutes": 10080,
                      "resets_at": int((NOW + dt.timedelta(hours=1)).timestamp())}}}}, "usage unknown"),
    ({"codex": {"tag": "measured", "rate_limits": {}}}, "no weekly Codex window"),
    ({"codex": {"tag": "measured", "rate_limits": {
        "primary": {"used_percent": 0.0, "window_minutes": 300,
                    "resets_at": int((NOW + dt.timedelta(hours=1)).timestamp())}}}}, "no weekly Codex window"),
    (_weekly_snapshot(0.0, 3600, include_reset=False), "weekly reset missing"),
    (_weekly_snapshot(0.0, -1), "expired"),
    (_weekly_snapshot(0.0, WEEKLY_SECONDS + 1), "out of range"),
    (_weekly_snapshot("bad", 3600), "usage missing"),
    (_weekly_snapshot(0.0, 3600, window_tag="stale"), "untrusted"),
    ({"codex": None}, "usage unknown"),
    ({}, "usage unknown"),
])
def test_deep_verdict_missing_or_expired_telemetry_is_unknown(snap, reason_part):
    report = pace.build(snap, POLICY, NOW)
    deep = report["codex_deep"]
    assert deep["status"] == "unknown"
    assert deep["eligible"] is False
    assert reason_part in deep["reason"]
    assert "codex deep session: unknown" in report["deep_line"]


def test_pace_command_prints_deep_verdict_and_never_launches(monkeypatch, capsys):
    import subprocess

    def boom(*args, **kwargs):
        raise AssertionError("pace must never launch a session")

    monkeypatch.setattr(pace.usage, "load_policy", lambda: POLICY)
    monkeypatch.setattr(pace.usage, "usage_snapshot",
                        lambda policy: _weekly_snapshot(15.0, int(WEEKLY_SECONDS * 0.7)))
    monkeypatch.setattr(subprocess, "run", boom)
    monkeypatch.setattr(subprocess, "Popen", boom)
    monkeypatch.setattr(pace, "_utcnow", lambda: NOW)
    monkeypatch.setattr("hx.usage._utcnow", lambda: NOW)

    assert pace.command() == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].startswith("pace: ")
    assert lines[1].startswith("codex deep session: eligible")
    assert pace.pool_for_worker("dev-astra-deep") == "codex"


def test_pace_json_report_includes_deep_verdict(monkeypatch, capsys):
    import json

    monkeypatch.setattr(pace.usage, "load_policy", lambda: POLICY)
    monkeypatch.setattr(pace.usage, "usage_snapshot",
                        lambda policy: _weekly_snapshot(55.0, 3 * 24 * 3600))
    monkeypatch.setattr(pace, "_utcnow", lambda: NOW)

    assert pace.command(as_json=True) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["codex_deep"]["status"] == "not_eligible"
    assert report["codex_deep"]["eligible"] is False
    assert report["deep_line"].startswith("codex deep session: not eligible")


def test_pace_displays_free_cloud_pool_only_for_v1_roster():
    policy = {"team_v1": {"cloud1": {"kind": "devin"}}}
    flat = pace.build({"agents": {"agents": [{"role": "devin"}]}}, policy)
    v1 = pace.build({"agents": {"agents": [{"role": "cloud1"}]}}, policy)
    assert "cloud" not in flat["pools"]
    assert v1["pools"]["cloud"]["status"] == "free"
    assert "cloud free" in v1["line"]


def _codex_report(percent, reset_hours=2.0):
    snap = snapshot(codex_primary=percent)
    snap["codex"]["rate_limits"]["primary"]["resets_at"] = int((NOW + dt.timedelta(hours=reset_hours)).timestamp())
    return pace.build(snap, POLICY, NOW)


def test_pool_alert_reset_first_suppresses_80_and_90():
    assert pace.pool_alerts(_codex_report(80.0, reset_hours=1.0), NOW) == []
    assert pace.pool_alerts(_codex_report(90.0, reset_hours=0.5), NOW) == []


def test_pool_alert_empty_first_is_one_line_with_empty_and_reset_hours():
    alerts = pace.pool_alerts(_codex_report(80.0, reset_hours=2.0), NOW)
    assert len(alerts) == 1
    assert alerts[0]["threshold"] == 80
    assert alerts[0]["message"] == "Codex 5h pool is at 80%; it runs out about 13:00 UTC and resets at 14:00 UTC."


def test_pool_alert_unknown_pace_or_under_30_minutes_shows_percentage_without_hour():
    snap = snapshot()
    snap["claude"]["rate_limits"]["five_hour"]["used_percentage"] = 80.0
    unknown = pace.build(snap, POLICY, NOW)
    early = _codex_report(80.0, reset_hours=4.75)
    for report in (unknown, early):
        alerts = pace.pool_alerts(report, NOW)
        assert alerts
        assert all("UTC" not in row["message"] for row in alerts)
        assert all("80%" in row["message"] for row in alerts)


def test_pool_alert_jump_past_both_thresholds_sends_only_90(tmp_path):
    sent = []
    state = tmp_path / "alerts.json"
    messages = pace.deliver_pool_alerts(_codex_report(91.0), NOW, state, sent.append)
    assert len(messages) == 1
    assert "91%" in messages[0]["message"]
    assert messages[0]["threshold"] == 90
    assert "80%" not in messages[0]["message"]
    assert pace.deliver_pool_alerts(_codex_report(91.0), NOW, state, sent.append) == []
    assert sent == [row["message"] for row in messages]


def test_pool_alert_dedupe_80_then_90_and_new_reset_starts_fresh(tmp_path):
    sent = []
    state = tmp_path / "alerts.json"
    first = pace.deliver_pool_alerts(_codex_report(80.0), NOW, state, sent.append)
    second = pace.deliver_pool_alerts(_codex_report(90.0), NOW, state, sent.append)
    assert [row["threshold"] for row in first + second] == [80, 90]
    assert pace.deliver_pool_alerts(_codex_report(90.0), NOW, state, sent.append) == []
    fresh = pace.deliver_pool_alerts(_codex_report(80.0, reset_hours=3.0), NOW, state, sent.append)
    assert len(fresh) == 1
    assert fresh[0]["threshold"] == 80
    assert len(sent) == 3


def test_pool_alert_same_reset_seconds_apart_warns_once(tmp_path):
    sent = []
    state = tmp_path / "alerts.json"
    pace.deliver_pool_alerts(_codex_report(85.0), NOW, state, sent.append)
    pace.deliver_pool_alerts(_codex_report(85.0, reset_hours=2.0 + 3 / 3600), NOW, state, sent.append)
    pace.deliver_pool_alerts(_codex_report(85.0, reset_hours=2.0 - 3 / 3600), NOW, state, sent.append)
    assert len(sent) == 1
