"""Q-2087 correction 1: accurate scoped daily family measurement.

Every fixture is synthetic. The five Sol/Astra reds plus the brief's
mandatory additional cases, all with real semantic assertions against the
uncorrected implementation.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pytest

from hx import family_usage as fam

UTC = timezone.utc
BERLIN = ZoneInfo("Europe/Berlin")


def ms(y, mo, d, h, mi=0, tz=UTC):
    return int(datetime(y, mo, d, h, mi, tzinfo=tz).timestamp() * 1000)


def iso(y, mo, d, h, mi=0, tz=UTC):
    return datetime(y, mo, d, h, mi, tzinfo=tz).isoformat().replace("+00:00", "Z")


def token_event(y, mo, d, h, mi=0, *, last_out=None, total_out=None, turn=None):
    info = {}
    if last_out is not None:
        info["last_token_usage"] = {"input_tokens": 50, "cached_input_tokens": 0,
                                    "output_tokens": last_out}
    if total_out is not None:
        info["total_token_usage"] = {"input_tokens": 50, "output_tokens": total_out}
    payload = {"type": "token_count", "info": info}
    if turn:
        payload["turn_id"] = turn
    return {"timestamp": iso(y, mo, d, h, mi), "type": "event_msg", "payload": payload}


def task_event(kind, turn, y, mo, d, h, mi=0):
    return {"timestamp": iso(y, mo, d, h, mi), "type": "event_msg",
            "payload": {"type": kind, "turn_id": turn}}


def session_meta(uuid):
    return {"timestamp": "2026-01-01T00:00:00Z", "type": "session_meta",
            "payload": {"id": uuid, "cwd": "/proj"}}


def write_rollout(root, uuid, events, *, day="2026-12-19T08-00-00", name=None):
    path = root / (name or f"rollout-{day}-{uuid}.jsonl")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")
    return path


def make_db(path, rows):
    conn = sqlite3.connect(str(path))
    conn.execute("CREATE TABLE message (session_id TEXT, time_created INTEGER, data TEXT)")
    for sid, ts, data in rows:
        conn.execute("INSERT INTO message VALUES (?, ?, ?)", (sid, ts, json.dumps(data)))
    conn.commit()
    conn.close()
    return path


def deepseek_row(parent, finish, out, *, model="deepseek-v4.1-flash"):
    data = {"role": "assistant", "modelID": model, "parentID": parent,
            "tokens": {"input": 5, "output": out, "cache": {"read": 0}}}
    if finish is not None:
        data["finish"] = finish
    return data


def measure_at(tmp_path, *, now=None, tz=UTC, sessions=("sess-a",), db_rows=(),
               rollout_events=None, uuid="sess-a", routing=None, members=None):
    now = now or datetime(2026, 12, 19, 20, tzinfo=UTC)
    roll_dir = tmp_path / "codex"
    roll_dir.mkdir(exist_ok=True)
    if rollout_events:
        write_rollout(roll_dir, uuid, rollout_events)
    db = make_db(tmp_path / "opencode.db", db_rows) if db_rows else tmp_path / "opencode.db"
    ids = set(sessions)
    kwargs = dict(now=now, tz=tz, scope={"codex": set(ids), "opencode": set(ids), "devin": set(ids)},
                  codex_sessions_dir=roll_dir, opencode_db_path=db)
    if routing is not None:
        kwargs["routing_paths"] = routing
    if members is not None:
        kwargs["members"] = members
        kwargs.pop("scope")
    return fam.measure(**kwargs)


def source(result, name):
    return next(s for s in result["sources"] if s["name"] == name)


# --- red 1: copied session files dedup to one completion -----------------

def test_copied_session_files_are_deduplicated(tmp_path):
    events = [session_meta("sess-a"), task_event("task_started", "t1", 2026, 12, 19, 9),
              token_event(2026, 12, 19, 9, 5, last_out=10, turn="t1"),
              task_event("task_complete", "t1", 2026, 12, 19, 9, 10)]
    roll_dir = tmp_path / "codex"
    roll_dir.mkdir()
    write_rollout(roll_dir, "sess-a", events)
    write_rollout(roll_dir, "sess-a", events, name="rollout-copy-2026-12-19T09-00-00-sess-a.jsonl")
    result = measure_at(tmp_path, rollout_events=None)
    src = source(result, "codex-rollouts")
    assert src["turns"] == 1, "two copies of one session are one completion, not two"
    assert src["output_tokens"] == 10


# --- red 2: one user turn enclosing two token_count events is one turn ----

def test_enclosed_token_counts_are_one_completed_turn(tmp_path):
    events = [session_meta("sess-a"), task_event("task_started", "t1", 2026, 12, 19, 9),
              token_event(2026, 12, 19, 9, 5, last_out=10, turn="t1"),
              token_event(2026, 12, 19, 9, 10, last_out=20, turn="t1"),
              task_event("task_complete", "t1", 2026, 12, 19, 9, 15)]
    result = measure_at(tmp_path, rollout_events=events)
    src = source(result, "codex-rollouts")
    assert src["turns"] == 1, "token samples inside one user turn are not separate turns"
    assert src["output_tokens"] == 30


# --- red 3: as-of excludes same-day future events -------------------------

def test_asof_excludes_same_day_future_events(tmp_path):
    now = datetime(2026, 12, 19, 12, 0, tzinfo=UTC)  # local noon
    events = [session_meta("sess-a"),
              task_event("task_started", "t1", 2026, 12, 19, 9),
              token_event(2026, 12, 19, 9, 5, last_out=10, turn="t1"),
              task_event("task_complete", "t1", 2026, 12, 19, 9, 10),
              task_event("task_started", "t2", 2026, 12, 19, 20),
              token_event(2026, 12, 19, 20, 5, last_out=20, turn="t2"),
              task_event("task_complete", "t2", 2026, 12, 19, 20, 10)]
    result = measure_at(tmp_path, now=now, rollout_events=events)
    src = source(result, "codex-rollouts")
    assert src["output_tokens"] == 10, "a same-day future 20:00 turn is not yet work done"
    assert src["turns"] == 1


# --- red 4: file cap reports truncated, never silent complete -------------

def test_file_cap_reports_truncated(tmp_path, monkeypatch):
    monkeypatch.setattr(fam, "MAX_ROLLOUT_FILES", 1)
    roll_dir = tmp_path / "codex"
    roll_dir.mkdir()
    events = [session_meta("sess-a"), task_event("task_started", "t1", 2026, 12, 19, 9),
              token_event(2026, 12, 19, 9, 5, last_out=10, turn="t1"),
              task_event("task_complete", "t1", 2026, 12, 19, 9, 10)]
    write_rollout(roll_dir, "sess-a", events)
    write_rollout(roll_dir, "sess-b", [session_meta("sess-b"),
                                       task_event("task_started", "t9", 2026, 12, 19, 10),
                                       token_event(2026, 12, 19, 10, 5, last_out=10, turn="t9"),
                                       task_event("task_complete", "t9", 2026, 12, 19, 10, 10)],
                  name="rollout-2026-12-19T10-00-00-sess-b.jsonl")
    result = measure_at(tmp_path, sessions=("sess-a", "sess-b"), rollout_events=None)
    src = source(result, "codex-rollouts")
    assert src["status"] == "truncated", "a reached cap is truncated partial, never silently complete"
    assert result["shares"]["completeness"] != "complete"


def test_cap_selects_most_recent_files_not_oldest(tmp_path, monkeypatch):
    monkeypatch.setattr(fam, "MAX_ROLLOUT_FILES", 1)
    roll_dir = tmp_path / "codex"
    roll_dir.mkdir()
    events_a = [session_meta("sess-a"), task_event("task_started", "t1", 2026, 12, 19, 9),
                token_event(2026, 12, 19, 9, 5, last_out=10, turn="t1"),
                task_event("task_complete", "t1", 2026, 12, 19, 9, 10)]
    events_b = [session_meta("sess-b"), task_event("task_started", "t9", 2026, 12, 19, 10),
                token_event(2026, 12, 19, 10, 5, last_out=70, turn="t9"),
                task_event("task_complete", "t9", 2026, 12, 19, 10, 10)]
    older = write_rollout(roll_dir, "sess-a", events_a, name="rollout-2026-12-19T08-00-00-sess-a.jsonl")
    newer = write_rollout(roll_dir, "sess-b", events_b, name="rollout-2026-12-19T10-00-00-sess-b.jsonl")
    import os
    os.utime(older, (1000, 1000))
    os.utime(newer, (2000, 2000))
    result = measure_at(tmp_path, sessions=("sess-a", "sess-b"), rollout_events=None)
    src = source(result, "codex-rollouts")
    assert (src["output_tokens"] == 70 or src.get("partial_output_tokens") == 70), "the cap keeps the most recent evidence, not the oldest"


# --- red 5: deepseek user-turn grouping ------------------------------------

def test_deepseek_user_turn_groups_to_one_turn(tmp_path):
    rows = [("sess-a", ms(2026, 12, 19, 10), deepseek_row("u1", "tool-calls", 10)),
            ("sess-a", ms(2026, 12, 19, 10, 5), deepseek_row("u1", "stop", 10))]
    result = measure_at(tmp_path, db_rows=rows)
    src = source(result, "opencode-deepseek")
    assert src["turns"] == 1, "tool steps of one user turn are not separate turns"
    assert src["output_tokens"] == 20


def test_deepseek_unfinished_row_is_no_completed_turn(tmp_path):
    rows = [("sess-a", ms(2026, 12, 19, 10), deepseek_row("u1", "tool-calls", 10)),
            ("sess-a", ms(2026, 12, 19, 10, 5), deepseek_row("u1", "stop", 10)),
            ("sess-a", ms(2026, 12, 19, 11), deepseek_row("u2", None, 5))]
    result = measure_at(tmp_path, db_rows=rows)
    src = source(result, "opencode-deepseek")
    assert src["turns"] == 1, "a running assistant row is not a completed turn"
    assert src["output_tokens"] == 25, "reported output still counts even when the turn is unfinished"


# --- mandatory: duplicated snapshots / unchanged cumulative ----------------

def test_duplicated_snapshots_and_unchanged_cumulative_never_double_count(tmp_path):
    dup = token_event(2026, 12, 19, 9, 5, last_out=10, total_out=10, turn="t1")
    events = [session_meta("sess-a"), task_event("task_started", "t1", 2026, 12, 19, 9),
              dup, dict(dup),  # byte-identical copy inside one stream
              token_event(2026, 12, 19, 9, 10, last_out=10, total_out=10, turn="t1"),  # unchanged counter
              task_event("task_complete", "t1", 2026, 12, 19, 9, 15)]
    result = measure_at(tmp_path, rollout_events=events)
    src = source(result, "codex-rollouts")
    assert src["output_tokens"] == 10, "unchanged cumulative counters add no output"


# --- mandatory: prior-day baseline ------------------------------------------

def test_prior_day_cumulative_baseline_not_counted_in_window(tmp_path):
    events = [session_meta("sess-a"),
              token_event(2026, 12, 18, 23, 0, total_out=500),
              token_event(2026, 12, 19, 9, 5, total_out=530, turn="t1"),
              task_event("task_complete", "t1", 2026, 12, 19, 9, 10)]
    result = measure_at(tmp_path, rollout_events=events)
    src = source(result, "codex-rollouts")
    assert src["output_tokens"] == 30, "only the in-window delta counts"


# --- mandatory: missing baseline in truncated export is unknown -------------

def test_missing_baseline_without_session_start_is_unknown(tmp_path):
    # truncated export: no session_meta anywhere, first cumulative reads 500
    events = [token_event(2026, 12, 19, 9, 5, total_out=500, turn="t1"),
              task_event("task_complete", "t1", 2026, 12, 19, 9, 10)]
    result = measure_at(tmp_path, rollout_events=events)
    src = source(result, "codex-rollouts")
    assert src["output_tokens"] is None, "never assume a zero baseline without session start evidence"
    assert src.get("output_coverage") in ("partial", "unknown")


# --- mandatory: team scope before reads -------------------------------------

def test_foreign_session_rollout_is_never_opened(tmp_path):
    roll_dir = tmp_path / "codex"
    roll_dir.mkdir()
    events = [session_meta("sess-a"), task_event("task_started", "t1", 2026, 12, 19, 9),
              token_event(2026, 12, 19, 9, 5, last_out=10, turn="t1"),
              task_event("task_complete", "t1", 2026, 12, 19, 9, 10)]
    write_rollout(roll_dir, "sess-a", events)
    foreign = write_rollout(roll_dir, "foreign-x", [session_meta("foreign-x")],
                            name="rollout-2026-12-19T08-00-00-foreign-x.jsonl")
    foreign.chmod(0o000)  # opening it must fail: the scan may never try
    try:
        result = measure_at(tmp_path, sessions=("sess-a",), rollout_events=None)
    finally:
        foreign.chmod(0o644)
    src = source(result, "codex-rollouts")
    assert src["status"] in ("ok", "empty"), "foreign files are excluded by filename scope before any open"
    assert src["turns"] == 1


def test_no_positive_scope_reads_nothing_and_reports_unknown(tmp_path):
    rows = [("sess-a", ms(2026, 12, 19, 10), deepseek_row("u1", "stop", 10))]
    result = measure_at(tmp_path, sessions=(), db_rows=rows,
                        rollout_events=[session_meta("sess-a"),
                                        token_event(2026, 12, 19, 9, 5, last_out=10, turn="t1"),
                                        task_event("task_complete", "t1", 2026, 12, 19, 9, 10)])
    for name in ("codex-rollouts", "opencode-deepseek"):
        src = source(result, name)
        assert src["status"] == "unknown", f"{name} without positive scope must not read account-wide"
        assert "scope" in (src.get("reason") or "")
    assert result["shares"]["completeness"] == "unknown"
    assert result["shares"]["turns"] is None


def test_members_derive_scope_for_production_entry(tmp_path):
    members = [{"name": "dev-codex", "team": "dev", "role": "codex", "kind": "codex",
                "session_id": "sess-a", "status": "idle"}]
    events = [session_meta("sess-a"), task_event("task_started", "t1", 2026, 12, 19, 9),
              token_event(2026, 12, 19, 9, 5, last_out=10, turn="t1"),
              task_event("task_complete", "t1", 2026, 12, 19, 9, 10)]
    result = measure_at(tmp_path, members=members, rollout_events=events)
    src = source(result, "codex-rollouts")
    assert src["turns"] == 1, "validated member session ids are the production scope"
    # a member without a session binding contributes no scope
    result2 = measure_at(tmp_path, members=[{**members[0], "session_id": None}],
                         rollout_events=events)
    assert source(result2, "codex-rollouts")["status"] == "unknown"


# --- mandatory: malformed/unknown-model coverage honesty --------------------

def test_malformed_events_missing_timestamps_and_unknown_models_are_honest(tmp_path):
    rows = [("sess-a", ms(2026, 12, 19, 10), deepseek_row("u1", "stop", 10)),
            ("sess-a", ms(2026, 12, 19, 10, 5), deepseek_row("u2", "stop", 99, model="gpt-x")),
            ("sess-a", ms(2026, 12, 19, 10, 6), {"role": "assistant", "modelID": "deepseek-v4-pro"}),
            ("sess-a", ms(2026, 12, 19, 10, 7), {"broken": True})]
    result = measure_at(tmp_path, db_rows=rows)
    src = source(result, "opencode-deepseek")
    assert src["turns"] in (1, None), "unknown models and malformed rows never count as deepseek turns"
    assert (src.get("observed_turns") or src["turns"]) == 1, "the attributable turn is preserved as observed"
    assert src["status"] in ("partial", "ok")


def test_sqlite_row_cap_is_truncated(tmp_path, monkeypatch):
    monkeypatch.setattr(fam, "MAX_ROWS", 2)
    rows = [("sess-a", ms(2026, 12, 19, 10, mi), deepseek_row(f"u{mi}", "stop", 10))
            for mi in range(5)]
    result = measure_at(tmp_path, db_rows=rows)
    src = source(result, "opencode-deepseek")
    assert src["status"] == "truncated", "a reached row cap is truncated, never silent"


# --- devin routing-log source ------------------------------------------------

def routing_file(tmp_path, rows):
    path = tmp_path / "proj" / ".hx" / "routing.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    return [path]


def outcome_row(decision, session, y, mo, d, h, out, *, worker="devin", ts_mi=0):
    return {"kind": "outcome", "decision_id": decision, "task_id": "Q-1", "session_id": session,
            "ts": iso(y, mo, d, h, ts_mi), "worker": worker, "mode": "headless", "ok": True,
            "tokens": {"input": 100, "output": out, "cache_read": 0}}


def test_devin_routing_runs_dedup_and_output(tmp_path):
    rows = [outcome_row("d1", "sess-devin", 2026, 12, 19, 9, 30),
            outcome_row("d1", "sess-devin", 2026, 12, 19, 9, 30),  # copied row
            outcome_row("d2", "sess-devin", 2026, 12, 19, 10, 40)]
    paths = routing_file(tmp_path, rows)
    result = measure_at(tmp_path, sessions=("sess-devin",), routing=paths)
    src = source(result, "devin-routing")
    assert src["runs"] == 2, "copied outcome rows dedupe by decision id"
    assert src["output_tokens"] == 70
    assert src["turns"] is None, "headless runs are not comparable provider turns"


def test_devin_routing_excludes_opencode_workers_and_foreign_sessions(tmp_path):
    rows = [outcome_row("d1", "sess-devin", 2026, 12, 19, 9, 30),
            outcome_row("d3", "sess-devin", 2026, 12, 19, 10, 50, worker="opencode"),
            outcome_row("d4", "foreign", 2026, 12, 19, 10, 60)]
    paths = routing_file(tmp_path, rows)
    result = measure_at(tmp_path, sessions=("sess-devin",), routing=paths)
    src = source(result, "devin-routing")
    assert src["runs"] == 1, "opencode headless outcomes are not devin runs; foreign sessions excluded"
    assert src["output_tokens"] == 30


# --- resilience: adapter failure is a well-formed unknown block --------------

def test_adapter_failure_still_returns_wellformed_split(tmp_path):
    bad = tmp_path / "not-a-dir"
    bad.write_text("x")
    result = fam.measure(now=datetime(2026, 12, 19, 20, tzinfo=UTC), tz=UTC,
                         scope={"codex": {"sess-a"}}, codex_sessions_dir=bad,
                         opencode_db_path=tmp_path / "missing.db")
    assert result["v"] == fam.VERSION
    assert isinstance(result["sources"], list) and len(result["sources"]) >= 4
    assert result["shares"]["completeness"] in ("unknown", "partial")
    text = fam.format_section(result)
    assert "daily split" in text


# --- timezone: non-UTC and DST-aware local windows ----------------------------

def test_non_utc_dst_window_counts_local_calendar_day(tmp_path):
    # Europe/Berlin DST start 2026-03-29: clocks jump 02:00 -> 03:00.
    events = [session_meta("sess-a"),
              # 23:30 UTC on 03-28 is 00:30 CET on 03-29 in Berlin: same local day
              task_event("task_started", "t1", 2026, 3, 28, 23),
              token_event(2026, 3, 28, 23, 20, last_out=10, turn="t1"),
              task_event("task_complete", "t1", 2026, 3, 28, 23, 25)]
    now = datetime(2026, 3, 29, 20, 0, tzinfo=BERLIN)
    result = measure_at(tmp_path, now=now, tz=BERLIN, rollout_events=events)
    src = source(result, "codex-rollouts")
    assert result["window"]["day"] == "2026-03-29"
    assert src["turns"] == 1, "the local-calendar day in a non-UTC DST zone governs"
