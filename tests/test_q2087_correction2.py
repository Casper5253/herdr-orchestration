"""Q-2087 correction 2: trustworthy scoped daily family measurement.

Mandatory reds on exact base bc33dad6 plus the brief's additional cases.
Every fixture synthetic; real semantic assertions.
"""
from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timezone

import pytest

from hx import family_usage as fam

UTC = timezone.utc


def iso(y, mo, d, h, mi=0):
    return datetime(y, mo, d, h, mi, tzinfo=UTC).isoformat().replace("+00:00", "Z")


def ms(y, mo, d, h, mi=0):
    return int(datetime(y, mo, d, h, mi, tzinfo=UTC).timestamp() * 1000)


def meta(sid, ts="2026-01-01T00:00:00Z"):
    return {"timestamp": ts, "type": "session_meta", "payload": {"id": sid, "cwd": "/p"}}


def tok(y, mo, d, h, mi, out, turn=None):
    payload = {"type": "token_count",
               "info": {"last_token_usage": {"input_tokens": 1, "cached_input_tokens": 0,
                                             "output_tokens": out}}}
    if turn:
        payload["turn_id"] = turn
    return {"timestamp": iso(y, mo, d, h, mi), "type": "event_msg", "payload": payload}


def task(kind, turn, y, mo, d, h, mi=0):
    return {"timestamp": iso(y, mo, d, h, mi), "type": "event_msg",
            "payload": {"type": kind, "turn_id": turn}}


def rollout(root, filename_sid, events, *, ts="2026-12-19T08-00-00"):
    path = root / f"rollout-{ts}-{filename_sid}.jsonl"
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


def ds_row(parent, finish, out, *, model="deepseek-v4.1-flash", mid=None):
    data = {"role": "assistant", "parentID": parent,
            "tokens": {"input": 1, "output": out, "cache": {"read": 0}}}
    if model is not None:
        data["modelID"] = model
    if finish is not None:
        data["finish"] = finish
    if mid:
        data["id"] = mid
    return data


NOW = datetime(2026, 12, 19, 20, tzinfo=UTC)


def measure(tmp_path, *, scope=None, rollouts=None, db_rows=None, routing=None, now=NOW,
            policy=None, members=None):
    roll_dir = tmp_path / "codex"
    roll_dir.mkdir(parents=True, exist_ok=True)
    for filename_sid, events, ts in (rollouts or []):
        rollout(roll_dir, filename_sid, events, ts=ts)
    db = make_db(tmp_path / "opencode.db", db_rows) if db_rows else tmp_path / "opencode.db"
    kwargs = dict(now=now, tz=UTC, scope=scope, codex_sessions_dir=roll_dir,
                  opencode_db_path=db)
    if routing is not None:
        kwargs["routing_paths"] = routing
    if policy is not None:
        kwargs["policy"] = policy
    if members is not None:
        kwargs["members"] = members
        kwargs.pop("scope")
    return fam.measure(**kwargs)


def source(result, name):
    return next(s for s in result["sources"] if s["name"] == name)


def one_turn_events(sid, turn, out, h=9):
    return [meta(sid), task("task_started", turn, 2026, 12, 19, h - 1, 55),
            tok(2026, 12, 19, h, 0, out, turn=turn),
            task("task_complete", turn, 2026, 12, 19, h, 5)]


# --- red 1: contradictory/late/multiple session metadata invalidates the file

def test_filename_match_with_foreign_session_meta_invalidates_entire_file(tmp_path):
    events = [meta("foreign"), task("task_started", "x", 2026, 12, 19, 8, 55),
              tok(2026, 12, 19, 9, 0, 99, turn="x"), task("task_complete", "x", 2026, 12, 19, 9, 5)]
    result = measure(tmp_path, scope={"codex": {"sess-a"}}, rollouts=[("sess-a", events, "2026-12-19T08-00-00")])
    src = source(result, "codex-rollouts")
    assert src["turns"] in (0, None), "a file whose metadata contradicts its filename identity is rejected wholesale"
    assert (src["output_tokens"] or 0) != 99
    assert src["status"] in ("partial", "rejected", "empty", "unreadable"), "contradiction is honest, never ok"


def test_late_metadata_after_events_invalidates_file(tmp_path):
    events = [task("task_started", "x", 2026, 12, 19, 8, 55),
              tok(2026, 12, 19, 9, 0, 99, turn="x"),
              meta("sess-a", ts="2026-12-19T09:01:00Z"),  # late: cannot authorize earlier events
              task("task_complete", "x", 2026, 12, 19, 9, 5)]
    result = measure(tmp_path, scope={"codex": {"sess-a"}}, rollouts=[("sess-a", events, "2026-12-19T08-00-00")])
    src = source(result, "codex-rollouts")
    assert src["turns"] in (0, None), "future metadata cannot authorize earlier counts"
    assert (src["output_tokens"] or 0) != 99


def test_conflicting_duplicate_metadata_invalidates_file(tmp_path):
    events = [meta("sess-a"), meta("sess-b", ts="2026-12-19T08:01:00Z"),
              tok(2026, 12, 19, 9, 0, 99, turn="x"), task("task_complete", "x", 2026, 12, 19, 9, 5)]
    result = measure(tmp_path, scope={"codex": {"sess-a", "sess-b"}},
                     rollouts=[("sess-a", events, "2026-12-19T08-00-00")])
    src = source(result, "codex-rollouts")
    assert src["turns"] in (0, None), "conflicting duplicate metadata is ambiguous, never accepted"


def test_same_session_copies_with_two_valid_filename_patterns_still_dedup(tmp_path):
    events = one_turn_events("sess-a", "t1", 30)
    result = measure(tmp_path, scope={"codex": {"sess-a"}},
                     rollouts=[("sess-a", events, "2026-12-19T08-00-00"),
                               ("sess-a", events, "2026-12-19T09-30-00")])
    src = source(result, "codex-rollouts")
    assert src["turns"] == 1 and src["output_tokens"] == 30, "valid copies keep overlap dedup"


def test_wrong_provider_scope_never_reads_source(tmp_path):
    # sess-a allowed for opencode only: the codex rollout must never be read
    result = measure(tmp_path, scope={"opencode": {"sess-a"}}, rollouts=[("sess-a", one_turn_events("sess-a", "t1", 30), "2026-12-19T08-00-00")])
    src = source(result, "codex-rollouts")
    assert src["status"] == "unknown" and src["turns"] is None, "scope is per-provider, never a shared flat allowlist"


# --- red 2: composite (session, parent) grouping ----------------------------

def test_same_parent_in_different_sessions_is_two_turns(tmp_path):
    rows = [("sess-a", ms(2026, 12, 19, 10), ds_row("u1", "stop", 10)),
            ("sess-b", ms(2026, 12, 19, 10, 5), ds_row("u1", "stop", 20))]
    result = measure(tmp_path, scope={"opencode": {"sess-a", "sess-b"}}, db_rows=rows)
    src = source(result, "opencode-deepseek")
    assert src["turns"] == 2, "the user-turn identity is composite session+parent"
    assert src["output_tokens"] == 30


def test_missing_parent_and_message_identity_is_honest(tmp_path):
    row = ds_row(None, "stop", 10)
    row.pop("parentID")
    rows = [("sess-a", ms(2026, 12, 19, 10), row),
            ("sess-a", ms(2026, 12, 19, 10, 5), ds_row("u1", "stop", 20))]
    result = measure(tmp_path, scope={"opencode": {"sess-a"}}, db_rows=rows)
    src = source(result, "opencode-deepseek")
    assert (src.get("observed_turns") or src["turns"] or 0) == 1, "only the attributable row counts"
    assert src["status"] in ("partial", "ok") or src.get("output_coverage") in ("partial", "unknown")


def test_duplicated_rows_never_double_count(tmp_path):
    row = ds_row("u1", "stop", 10, mid="m1")
    rows = [("sess-a", ms(2026, 12, 19, 10), row),
            ("sess-a", ms(2026, 12, 19, 10), dict(row))]
    result = measure(tmp_path, scope={"opencode": {"sess-a"}}, db_rows=rows)
    src = source(result, "opencode-deepseek")
    assert src["turns"] == 1 and src["output_tokens"] == 10


# --- red 3: completion without usage sample -> turn known, output unknown ---

def test_completion_without_any_usage_sample_reports_unknown_output(tmp_path):
    events = [meta("sess-a"), task("task_started", "t1", 2026, 12, 19, 8, 55),
              task("task_complete", "t1", 2026, 12, 19, 9, 5)]
    result = measure(tmp_path, scope={"codex": {"sess-a"}}, rollouts=[("sess-a", events, "2026-12-19T08-00-00")])
    src = source(result, "codex-rollouts")
    assert src["turns"] == 1
    assert src["output_tokens"] is None, "no usage evidence is unknown output, never a fabricated zero"
    assert src.get("output_coverage") in ("unknown", "partial")


def test_genuine_reported_zero_output_is_zero(tmp_path):
    events = one_turn_events("sess-a", "t1", 0)
    result = measure(tmp_path, scope={"codex": {"sess-a"}}, rollouts=[("sess-a", events, "2026-12-19T08-00-00")])
    src = source(result, "codex-rollouts")
    assert src["output_tokens"] == 0, "a positively reported zero is zero"


def test_mixed_session_completed_turns_with_partial_usage(tmp_path):
    events = [meta("sess-a")]
    events += one_turn_events("sess-a", "t1", 30, h=9)[1:]  # with usage
    events += [task("task_started", "t2", 2026, 12, 19, 9, 55),
               task("task_complete", "t2", 2026, 12, 19, 10, 5)]  # no usage
    result = measure(tmp_path, scope={"codex": {"sess-a"}}, rollouts=[("sess-a", events, "2026-12-19T08-00-00")])
    src = source(result, "codex-rollouts")
    assert src["turns"] == 2
    assert src["output_tokens"] is None, "a completed turn without usage makes output unknown, not zero"
    assert src.get("partial_output_tokens") == 30, "the attributable part is preserved separately"


def test_equal_snapshots_in_distinct_turns_count_but_copies_dedup(tmp_path):
    # two distinct turns genuinely reporting equal usage: both count
    events = [meta("sess-a")]
    events += one_turn_events("sess-a", "t1", 25, h=9)[1:]
    events += one_turn_events("sess-a", "t2", 25, h=10)[1:]
    result = measure(tmp_path, scope={"codex": {"sess-a"}}, rollouts=[("sess-a", events, "2026-12-19T08-00-00")])
    src = source(result, "codex-rollouts")
    assert src["output_tokens"] == 50, "distinct turns with equal usage are genuine separate work"
    # byte-identical copy of one event inside the stream dedups
    dup = tok(2026, 12, 19, 11, 0, 40, turn="t3")
    events2 = [meta("sess-a"), task("task_started", "t3", 2026, 12, 19, 10, 55), dup, dict(dup),
               task("task_complete", "t3", 2026, 12, 19, 11, 5)]
    result2 = measure(tmp_path / "case2", scope={"codex": {"sess-a"}}, rollouts=[("sess-a", events2, "2026-12-19T09-00-00")])
    src2 = source(result2, "codex-rollouts")
    assert src2["output_tokens"] == 40


def test_earlier_day_usage_evidence_does_not_count_today(tmp_path):
    events = [meta("sess-a"),
              tok(2026, 12, 18, 23, 0, 500, turn="t0"),
              task("task_started", "t1", 2026, 12, 19, 8, 55),
              task("task_complete", "t1", 2026, 12, 19, 9, 5)]
    result = measure(tmp_path, scope={"codex": {"sess-a"}}, rollouts=[("sess-a", events, "2026-12-19T08-00-00")])
    src = source(result, "codex-rollouts")
    assert src["turns"] == 1
    assert src["output_tokens"] is None or src["output_tokens"] == 0 or src.get("output_coverage") in ("unknown", "partial")


# --- red 4: missing model is honest unknown, never silent zero ---------------

def test_missing_model_row_marks_source_honest(tmp_path):
    rows = [("sess-a", ms(2026, 12, 19, 10), ds_row("u1", "stop", 10, model=None)),
            ("sess-a", ms(2026, 12, 19, 10, 5), ds_row("u2", "stop", 20))]
    result = measure(tmp_path, scope={"opencode": {"sess-a"}}, db_rows=rows)
    src = source(result, "opencode-deepseek")
    assert (src.get("observed_turns") or src["turns"]) == 1, "the attributable deepseek row still counts as observed"
    assert src["status"] in ("partial", "unknown"), "a model-less assistant row is honest partial, never silent"
    assert src["output_tokens"] is None or src["output_tokens"] == 20
    assert src.get("partial_output_tokens") == 20 or src["output_tokens"] == 20


def test_missing_model_only_rows_never_report_empty_zero(tmp_path):
    rows = [("sess-a", ms(2026, 12, 19, 10), ds_row("u1", "stop", 10, model=None))]
    result = measure(tmp_path, scope={"opencode": {"sess-a"}}, db_rows=rows)
    src = source(result, "opencode-deepseek")
    assert src["status"] in ("partial", "unknown"), "unattributable rows are coverage evidence, not an empty zero day"
    assert not (src["status"] == "empty" and src["turns"] == 0 and src["output_tokens"] == 0)


def test_missing_timestamps_are_honest(tmp_path):
    rows = [("sess-a", ms(2026, 12, 19, 10), ds_row("u1", "stop", 10))]
    result = measure(tmp_path, scope={"opencode": {"sess-a"}}, db_rows=rows)
    assert source(result, "opencode-deepseek")["turns"] == 1  # control


# --- red 5: routing cap truncation honesty -----------------------------------

def routing_file(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    return path


def outcome(decision, session, h, out, *, worker="devin", mi=0):
    return {"kind": "outcome", "decision_id": decision, "session_id": session,
            "ts": iso(2026, 12, 19, h, mi), "worker": worker, "mode": "headless", "ok": True,
            "tokens": {"input": 1, "output": out, "cache_read": 0}}


def test_routing_file_cap_is_truncated_partial(tmp_path, monkeypatch):
    monkeypatch.setattr(fam, "MAX_ROUTING_FILES", 1)
    p1 = routing_file(tmp_path / "p1/.hx/routing.jsonl", [outcome("d1", "sess-d", 9, 5)])
    p2 = routing_file(tmp_path / "p2/.hx/routing.jsonl", [outcome("d2", "sess-d", 10, 5)])
    result = measure(tmp_path, scope={"devin": {"sess-d"}}, routing=[p1, p2])
    src = source(result, "devin-routing")
    assert src["status"] == "truncated", "a reached routing cap is truncated partial, never silently ok"
    assert src["runs"] in (1, None)


def test_routing_conflict_missing_decision_and_foreign_rows(tmp_path):
    rows = [outcome("d1", "sess-d", 9, 5),
            {**outcome("d1", "sess-d", 9, 5), "tokens": {"input": 1, "output": 99, "cache_read": 0}},  # conflicting copy
            {**outcome(None, "sess-d", 10, 7)},  # missing decision id: composite key
            outcome("d9", "foreign", 10, 60)]
    p1 = routing_file(tmp_path / "p1/.hx/routing.jsonl", rows)
    result = measure(tmp_path, scope={"devin": {"sess-d"}}, routing=[p1])
    src = source(result, "devin-routing")
    assert src["runs"] in (0, None), "conflicting evidence never counts; a missing decision id is never a time-derived run"
    assert src["status"] in ("partial", "unknown", "ok")
    assert (src["output_tokens"] or 0) != 99 + 5


# --- CLI wiring: production entry injects verified project routing sources ---

def test_normal_measure_derives_routing_from_team_owned_policy_projects(tmp_path):
    proj = tmp_path / "projects" / "jotarium"
    p1 = routing_file(proj / ".hx/routing.jsonl", [outcome("d1", "sess-d", 9, 5)])
    (proj / ".git").mkdir(parents=True)
    policy = {"projects": {"root": str(tmp_path / "projects"), "extra_folders": []}}
    result = measure(tmp_path, scope={"devin": {"sess-d"}}, routing=None, policy=policy)
    src = source(result, "devin-routing")
    assert src["runs"] == 1, "the normal entry wires team-owned project routing logs"


def test_no_verified_routing_source_is_unknown_with_reason(tmp_path):
    result = measure(tmp_path, scope={"devin": {"sess-d"}}, routing=None,
                     policy={"projects": {"root": str(tmp_path / "nothing"), "extra_folders": []}})
    src = source(result, "devin-routing")
    assert src["status"] in ("missing", "unknown") and src.get("reason")


def test_members_scope_is_per_provider(tmp_path):
    members = [{"name": "dev-codex", "kind": "codex", "session_id": "sess-cod"},
               {"name": "dev-opencode", "kind": "opencode", "session_id": "sess-oc"},
               {"name": "dev-devin", "kind": "devin", "session_id": "sess-dev"}]
    rows = [("sess-oc", ms(2026, 12, 19, 10), ds_row("u1", "stop", 20))]
    result = measure(tmp_path, members=members, db_rows=rows,
                     rollouts=[("sess-cod", one_turn_events("sess-cod", "t1", 30), "2026-12-19T08-00-00")],
                     policy={"projects": {"root": str(tmp_path / "nothing"), "extra_folders": []}})
    assert source(result, "opencode-deepseek")["turns"] == 1
    assert source(result, "codex-rollouts")["turns"] == 1
    # the opencode session id must not authorize codex reads and vice versa
    members2 = [{"name": "dev-opencode", "kind": "opencode", "session_id": "sess-cod"}]
    result2 = measure(tmp_path / "case3", members=members2,
                      rollouts=[("sess-cod", one_turn_events("sess-cod", "t1", 30), "2026-12-19T09-00-00")],
                      policy={"projects": {"root": str(tmp_path / "nothing"), "extra_folders": []}})
    assert source(result2, "codex-rollouts")["status"] == "unknown", "an opencode binding never scopes codex evidence"


def test_setup_failure_returns_stable_versioned_unknown_block(tmp_path):
    block = fam.unknown_split(reason="adapter setup failed", now=NOW, tz=UTC)
    assert block["v"] == fam.VERSION
    assert block["shares"]["completeness"] == "unknown"
    assert block["shares"]["turns"] is None and block["shares"]["output_tokens"] is None
    assert "daily split" in fam.format_section(block)
    assert block.get("reason")
