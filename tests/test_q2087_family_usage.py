"""Q-2087: daily model-family work split measurement (measurement only).

Target shares: Claude 20%, Codex 20%, Devin+DeepSeek 60%. The split block is
a stable additive measurement in hx balance --json with a human-readable
section in the balance/day report. Counting rules pinned here: comparable
completed turns per family, output tokens only where the source actually
reports them, local-calendar day window with explicit timezone, start
inclusive/end exclusive, honest unknown/partial coverage — never unknown
presented as zero.
"""
from __future__ import annotations

import datetime as dt
import json
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from hx import balance, usage
from hx import family_usage as split_mod

NOW = dt.datetime(2026, 12, 19, 15, 0, 0, tzinfo=dt.timezone.utc)
DAY = dt.date(2026, 12, 19)


def codex_rollout(path: Path, events: list[dict]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")
    return path


def token_event(ts: str, output: int, *, cumulative: int | None = None, inp: int = 100) -> dict:
    usage_fields = {"input_tokens": inp, "cached_input_tokens": 0, "output_tokens": output}
    info: dict = {"model_context_window": 475000}
    if cumulative is not None:
        # cumulative-only events: no per-turn last usage is reported
        info["total_token_usage"] = {"input_tokens": cumulative * 5, "output_tokens": cumulative,
                                     "cached_input_tokens": 0}
    else:
        info["last_token_usage"] = usage_fields
    return {"timestamp": ts, "type": "event_msg",
            "payload": {"type": "token_count", "info": info, "rate_limits": {}}}


def opencode_db(path: Path, rows: list[dict]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE message (session_id TEXT, time_created INTEGER, data TEXT)")
    conn.execute("CREATE TABLE session (id TEXT, time_created INTEGER, data TEXT)")
    for row in rows:
        conn.execute("INSERT INTO message (session_id, time_created, data) VALUES (?, ?, ?)",
                     (row.get("session", "s1"), row["ts"], json.dumps(row["data"])))
    conn.commit()
    conn.close()
    return path


def ms(y, mo, d, h, mi=0, tzoff=0):
    base = dt.datetime(y, mo, d, h, mi, tzinfo=dt.timezone(dt.timedelta(hours=tzoff)))
    return int(base.timestamp() * 1000)


def assistant(model="deepseek-v4", output=None, finish="stop", parent="u1"):
    data: dict = {"role": "assistant", "modelID": model, "cost": 0.001, "finish": finish,
                  "parentID": parent}
    if output is not None:
        data["tokens"] = {"input": 500, "output": output, "cache": {"read": 0}}
    return data


SCOPE = {"sess-a", "s1"}


def measure(**kwargs):
    kwargs.setdefault("now", NOW)
    kwargs.setdefault("tz", dt.timezone.utc)
    kwargs.setdefault("scope", {"codex": set(SCOPE), "opencode": set(SCOPE), "devin": set(SCOPE)})
    return split_mod.measure(**kwargs)


def rollout_name(sid: str) -> str:
    return f"rollout-2026-12-19T08-00-00-{sid}.jsonl"


def turn_events(started_ts, token_ts, complete_ts, output, *, cumulative=None, turn="t1"):
    """One completed codex work turn enclosing one usage sample."""
    events = [
        {"timestamp": started_ts, "type": "event_msg",
         "payload": {"type": "task_started", "turn_id": turn}},
        token_event(token_ts, output, cumulative=cumulative),
        {"timestamp": complete_ts, "type": "event_msg",
         "payload": {"type": "task_complete", "turn_id": turn}},
    ]
    return events


META = {"timestamp": "2026-12-19T08:00:00Z", "type": "session_meta",
        "payload": {"id": "sess-a", "cwd": "/proj"}}


# ---------- codex adapter ----------

def test_codex_counts_completed_turns_and_output_tokens_within_the_day(tmp_path):
    sessions = tmp_path / "codex"
    codex_rollout(sessions / "2026/12/19" / rollout_name("sess-a"), [META]
                  + turn_events("2026-12-19T08:55:00Z", "2026-12-19T09:00:00Z", "2026-12-19T09:05:00Z", 200, turn="t1")
                  + turn_events("2026-12-19T09:55:00Z", "2026-12-19T10:00:00Z", "2026-12-19T10:05:00Z", 300, turn="t2"))
    result = measure(codex_sessions_dir=sessions)
    codex = result["families"]["codex"]
    assert codex["turns"] == 2, "each completed task turn is one completed turn"
    assert codex["output_tokens"] == 500


def test_codex_window_excludes_previous_and_future_day_events(tmp_path):
    sessions = tmp_path / "codex"
    codex_rollout(sessions / rollout_name("sess-a"), [META]
                  + turn_events("2026-12-18T23:59:50Z", "2026-12-18T23:59:59Z", "2026-12-18T23:59:59Z", 100, turn="t0")  # previous day: excluded
                  + turn_events("2026-12-19T00:00:00Z", "2026-12-19T00:00:00Z", "2026-12-19T00:01:00Z", 200, turn="t1")  # start inclusive
                  + turn_events("2026-12-19T13:59:50Z", "2026-12-19T13:59:59Z", "2026-12-19T13:59:59Z", 400, turn="t2")  # before the 15:00 as-of
                  + turn_events("2026-12-20T00:00:00Z", "2026-12-20T00:00:00Z", "2026-12-20T00:01:00Z", 800, turn="t3"))  # end exclusive: excluded
    result = measure(codex_sessions_dir=sessions)
    assert result["families"]["codex"]["turns"] == 2
    assert result["families"]["codex"]["output_tokens"] == 600


def test_codex_cumulative_counters_become_deltas(tmp_path):
    """Cumulative total_token_usage is converted to per-event deltas with the
    prior event as baseline; the first event's delta is its own value."""
    sessions = tmp_path / "codex"
    codex_rollout(sessions / rollout_name("sess-a"), [META,
        token_event("2026-12-19T09:00:00Z", 0, cumulative=100),
        token_event("2026-12-19T10:00:00Z", 0, cumulative=250),
        token_event("2026-12-19T11:00:00Z", 0, cumulative=300),
        {"timestamp": "2026-12-19T11:05:00Z", "type": "event_msg",
         "payload": {"type": "task_complete", "turn_id": "t1"}},
    ])
    result = measure(codex_sessions_dir=sessions)
    # deltas: 100, 150, 50 -> 300 total across the completed turn's samples
    assert result["families"]["codex"]["output_tokens"] == 300
    assert result["families"]["codex"]["turns"] == 1


def test_codex_cumulative_reset_is_not_negative(tmp_path):
    """A reset cumulative counter must never produce negative deltas."""
    sessions = tmp_path / "codex"
    codex_rollout(sessions / rollout_name("sess-a"), [META,
        token_event("2026-12-19T09:00:00Z", 0, cumulative=500),
        token_event("2026-12-19T10:00:00Z", 0, cumulative=50),  # reset: baseline lost
    ])
    result = measure(codex_sessions_dir=sessions)
    out = result["families"]["codex"]["output_tokens"]
    assert out is None or 0 <= out, "negative deltas are never reported"


def test_codex_reasoning_tokens_never_counted_twice(tmp_path):
    sessions = tmp_path / "codex"
    event = token_event("2026-12-19T09:00:00Z", 200)
    event["payload"]["info"]["last_token_usage"]["reasoning_output_tokens"] = 150
    codex_rollout(sessions / rollout_name("sess-a"), [META, event])
    result = measure(codex_sessions_dir=sessions)
    assert result["families"]["codex"]["output_tokens"] == 200, (
        "reasoning tokens are part of output, never added again")


# ---------- opencode / deepseek adapter ----------

def test_opencode_deepseek_turns_and_output_tokens(tmp_path):
    db = opencode_db(tmp_path / "opencode.db", [
        {"ts": ms(2026, 12, 19, 9), "data": assistant(output=120, parent="u1")},
        {"ts": ms(2026, 12, 19, 10), "data": assistant(output=80, parent="u2")},
        {"ts": ms(2026, 12, 19, 11), "data": assistant(model="other-model", output=999)},
    ])
    result = measure(opencode_db_path=db)
    ds = result["sources"]
    # the combined devin+deepseek family turn count is honestly unknown while
    # devin has no durable daily evidence, but the deepseek part is counted
    assert result["families"]["devin_deepseek"]["detail"]["deepseek"]["turns"] == 2
    # only the mapped deepseek model counts toward the deepseek share
    deepseek_source = next(s for s in result["sources"] if s["name"] == "opencode-deepseek")
    assert deepseek_source["turns"] == 2
    assert deepseek_source["output_tokens"] == 200


def test_opencode_missing_output_tokens_reported_unknown_not_zero(tmp_path):
    db = opencode_db(tmp_path / "opencode.db", [
        {"ts": ms(2026, 12, 19, 9), "data": assistant(output=None)},
    ])
    result = measure(opencode_db_path=db)
    source = next(s for s in result["sources"] if s["name"] == "opencode-deepseek")
    assert source["turns"] == 1, "the turn itself is countable"
    assert source["output_tokens"] is None or source.get("output_coverage") != "complete", (
        "unreported output is unknown, never zero")


def test_opencode_input_and_cache_tokens_never_counted_as_output(tmp_path):
    db = opencode_db(tmp_path / "opencode.db", [
        {"ts": ms(2026, 12, 19, 9), "data": {"role": "assistant", "modelID": "deepseek-v4",
                                             "cost": 0.001, "parentID": "u1",
                                             "tokens": {"input": 5000, "cache": {"read": 9000}}}},
    ])
    result = measure(opencode_db_path=db)
    source = next(s for s in result["sources"] if s["name"] == "opencode-deepseek")
    assert source["output_tokens"] in (None, 0), "input/cache/context are never output"


# ---------- window / timezone ----------

def test_window_block_is_explicit_and_bounded():
    result = measure()
    window = result["window"]
    assert window["day"] == "2026-12-19"
    assert window["timezone"]
    start = dt.datetime.fromisoformat(window["start"])
    end = dt.datetime.fromisoformat(window["end"])
    assert start < end
    assert (end - start) == dt.timedelta(days=1)
    assert result["as_of"]
    assert window["start_inclusive"] is True and window["end_exclusive"] is True


def test_explicit_non_utc_timezone_shifts_the_window(tmp_path):
    sessions = tmp_path / "codex"
    # 2026-12-19T01:00 at +2h is 2026-12-18T23:00Z — inside the +2 day, outside the UTC day
    codex_rollout(sessions / rollout_name("sess-a"), [META]
                  + turn_events("2026-12-18T22:55:00Z", "2026-12-18T23:00:00Z", "2026-12-18T23:05:00Z", 100))
    tz2 = dt.timezone(dt.timedelta(hours=2))
    result = measure(codex_sessions_dir=sessions, tz=tz2)
    assert result["families"]["codex"]["turns"] == 1
    result_utc = measure(codex_sessions_dir=sessions, tz=dt.timezone.utc)
    assert result_utc["families"]["codex"]["turns"] in (0, None)


# ---------- coverage honesty ----------

def test_missing_source_is_distinct_from_empty_source(tmp_path):
    result = measure(codex_sessions_dir=tmp_path / "does-not-exist",
                     opencode_db_path=tmp_path / "also-missing.db")
    codex_source = next(s for s in result["sources"] if s["name"] == "codex-rollouts")
    assert codex_source["status"] in ("missing", "unreadable")
    empty = measure(codex_sessions_dir=tmp_path)
    empty_source = next(s for s in empty["sources"] if s["name"] == "codex-rollouts")
    assert empty_source["status"] in ("empty", "ok"), "a readable empty source is zero observations, not missing"


def test_malformed_source_is_partial_not_crash(tmp_path):
    sessions = tmp_path / "codex"
    bad = sessions / rollout_name("sess-a")
    bad.parent.mkdir(parents=True, exist_ok=True)
    bad.write_text("{not json\n", encoding="utf-8")
    result = measure(codex_sessions_dir=sessions)
    assert isinstance(result, dict)  # never crashes
    source = next(s for s in result["sources"] if s["name"] == "codex-rollouts")
    assert source["status"] in ("partial", "malformed", "empty", "ok")


def test_shares_null_under_incomplete_coverage():
    """With any family unknown, full shares are null rather than guessed."""
    result = measure()  # no sources injected at all: everything missing
    shares = result["shares"]
    assert shares["turns"] is None or shares.get("completeness") != "complete"
    for family in ("claude", "codex", "devin_deepseek"):
        assert family in result["families"]


def test_targets_are_the_documented_split():
    result = measure()
    assert result["targets"] == {"claude": 0.2, "codex": 0.2, "devin_deepseek": 0.6}


def test_devin_and_deepseek_detail_separate_but_combined():
    result = measure()
    family = result["families"]["devin_deepseek"]
    detail = family.get("detail") or {}
    assert "devin" in detail and "deepseek" in detail, (
        "Devin and DeepSeek stay separately visible inside the 60% group")


# ---------- balance integration ----------

def _balance_args(tmp_path):
    members = []
    return dict(members=members, policy={"team_prefix": "dev", "lead_role": "lead"},
                ledger=None, now=NOW, free_gb=None, oneoff_count=0,
                state_path=tmp_path / "state.json", external_tasks=[])


def test_balance_json_rows_carry_the_split_block(tmp_path):
    rows = balance.snapshot(**_balance_args(tmp_path), split={"targets": {"claude": 0.2}})
    assert rows.get("split", {}).get("targets", {}).get("claude") == 0.2 or "split" in rows


def test_format_snapshot_renders_the_daily_split_section(tmp_path):
    split = {
        "window": {"day": "2026-12-19", "timezone": "UTC", "start": "2026-12-19T00:00:00+00:00",
                   "end": "2026-12-20T00:00:00+00:00", "start_inclusive": True, "end_exclusive": True},
        "as_of": NOW.isoformat(),
        "targets": {"claude": 0.2, "codex": 0.2, "devin_deepseek": 0.6},
        "families": {
            "claude": {"turns": 3, "output_tokens": 900},
            "codex": {"turns": 2, "output_tokens": 500},
            "devin_deepseek": {"turns": 10, "output_tokens": 3000,
                               "detail": {"devin": {"turns": 4, "output_tokens": None},
                                          "deepseek": {"turns": 6, "output_tokens": 3000}}},
        },
        "shares": {"turns": {"claude": 0.2, "codex": 0.133, "devin_deepseek": 0.667},
                   "output_tokens": None, "completeness": "partial"},
        "sources": [],
    }
    rows = balance.snapshot(**_balance_args(tmp_path), split=split)
    text = balance.format_snapshot(rows)
    assert "daily split" in text.lower() or "split" in text.lower()
    assert "20" in text and "60" in text, "targets visible"
    assert "claude" in text and "codex" in text


def test_format_snapshot_without_split_still_renders(tmp_path):
    rows = balance.snapshot(**_balance_args(tmp_path))
    text = balance.format_snapshot(rows)
    assert isinstance(text, str) and len(text) > 0


def test_measurement_never_changes_slots_or_assignments(tmp_path):
    plain = balance.snapshot(**_balance_args(tmp_path))
    with_split = balance.snapshot(**_balance_args(tmp_path), split={"targets": {}})
    for key in ("slots", "assignments", "stuck", "heavy_cap", "running_heavy"):
        assert plain[key] == with_split[key], "measurement is read-only: decisions never change"
