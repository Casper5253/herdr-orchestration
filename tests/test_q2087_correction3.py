"""Q-2087 FINAL correction 3: the six independent gate probes.

Portable synthetic fixtures only; real semantic assertions.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone

import pytest

from hx import family_usage as fam

UTC = timezone.utc
NOW = datetime(2026, 12, 19, 20, tzinfo=UTC)


def iso(y, mo, d, h, mi=0):
    return datetime(y, mo, d, h, mi, tzinfo=UTC).isoformat().replace("+00:00", "Z")


def ms(y, mo, d, h, mi=0):
    return int(datetime(y, mo, d, h, mi, tzinfo=UTC).timestamp() * 1000)


def meta(sid, ts="2026-12-19T08:00:00Z"):
    return {"timestamp": ts, "type": "session_meta", "payload": {"id": sid, "cwd": "/p"}}


def tok_cum(y, mo, d, h, mi, cum):
    return {"timestamp": iso(y, mo, d, h, mi), "type": "event_msg",
            "payload": {"type": "token_count",
                        "info": {"total_token_usage": {"input_tokens": cum, "output_tokens": cum}}}}


def rollout(root, sid, events, *, ts="2026-12-19T08-00-00"):
    path = root / f"rollout-{ts}-{sid}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")
    return path


def make_db(path, rows):
    """rows: (session_id, time_created, data) with raw values passed through."""
    conn = sqlite3.connect(str(path))
    conn.execute("CREATE TABLE message (session_id TEXT, time_created INTEGER, data TEXT)")
    for sid, ts, data in rows:
        conn.execute("INSERT INTO message VALUES (?, ?, ?)",
                     (sid, ts, json.dumps(data) if not isinstance(data, str) else data))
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


def measure(tmp_path, *, scope=None, rollouts=None, db_rows=None, routing=None, now=NOW,
            policy=None, members=None):
    roll_dir = tmp_path / "codex"
    roll_dir.mkdir(parents=True, exist_ok=True)
    for sid, events, ts in (rollouts or []):
        rollout(roll_dir, sid, events, ts=ts)
    db = make_db(tmp_path / "opencode.db", db_rows) if db_rows is not None else tmp_path / "opencode.db"
    kwargs = dict(now=now, tz=UTC, scope=scope or {}, codex_sessions_dir=roll_dir,
                  opencode_db_path=db)
    if routing is not None:
        kwargs["routing_paths"] = routing
    if policy is not None:
        kwargs["policy"] = policy
    if members is not None:
        kwargs["members"] = members
    return fam.measure(**kwargs)


def source(result, name):
    return next(s for s in result["sources"] if s["name"] == name)


# --- red 1: unattributable-only evidence is unknown, never zero --------------

def test_modelless_row_makes_both_metrics_unknown_not_zero(tmp_path):
    rows = [("sess-a", ms(2026, 12, 19, 10), ds_row("u", "stop", 10, model=None))]
    result = measure(tmp_path, scope={"opencode": {"sess-a"}}, db_rows=rows)
    src = source(result, "opencode-deepseek")
    assert src["turns"] is None, "unattributable evidence is unknown, never a zero count"
    assert src["output_tokens"] is None
    assert src.get("output_coverage") in ("unknown", "partial")
    assert src["status"] in ("partial", "unknown")


def test_known_deepseek_control_and_genuine_zero(tmp_path):
    rows = [("sess-a", ms(2026, 12, 19, 10), ds_row("u", "stop", 10, mid="m1"))]
    result = measure(tmp_path, scope={"opencode": {"sess-a"}}, db_rows=rows)
    src = source(result, "opencode-deepseek")
    assert src["turns"] == 1 and src["output_tokens"] == 10
    rows0 = [("sess-a", ms(2026, 12, 19, 10), ds_row("u", "stop", 0, mid="m1"))]
    src0 = source(measure(tmp_path / "z", scope={"opencode": {"sess-a"}}, db_rows=rows0), "opencode-deepseek")
    assert src0["output_tokens"] == 0, "a positively reported zero stays zero"


def test_mixed_known_unknown_preserves_observed_subtotal_labeled(tmp_path):
    rows = [("sess-a", ms(2026, 12, 19, 10), ds_row("u1", "stop", 20, mid="m1")),
            ("sess-a", ms(2026, 12, 19, 10, 5), ds_row("u2", "stop", 10, model=None))]
    result = measure(tmp_path, scope={"opencode": {"sess-a"}}, db_rows=rows)
    src = source(result, "opencode-deepseek")
    assert src["output_tokens"] is None, "the total is unknown while evidence is damaged"
    assert src.get("partial_output_tokens") == 20 or src.get("observed_output_tokens") == 20, \
        "the attributable subtotal is preserved and labeled"
    fam_deep = result["families"]["devin_deepseek"]["detail"]["deepseek"]
    assert fam_deep["output_tokens"] is None, "source and family agree: unknown total"


def test_rejected_only_codex_evidence_never_reports_full_totals(tmp_path):
    foreign_meta = meta("foreign")
    events = [foreign_meta, tok_cum(2026, 12, 19, 10, 0, 999)]
    result = measure(tmp_path, scope={"codex": {"sess-a"}}, rollouts=[("sess-a", events, "2026-12-19T08-00-00")])
    src = source(result, "codex-rollouts")
    assert src["turns"] is None or src["turns"] == 0 and src.get("evidence_rejected"), \
        "only-rejected evidence is unknown, never an apparent full total"
    assert src["output_tokens"] is None


# --- red 2: invalid SQL timestamps are detected coverage damage ---------------

def test_null_timestamp_in_scope_is_detected_not_silent(tmp_path):
    rows = [("sess-a", None, ds_row("u", "stop", 10, mid="m1"))]
    result = measure(tmp_path, scope={"opencode": {"sess-a"}}, db_rows=rows)
    src = source(result, "opencode-deepseek")
    assert not (src["status"] == "empty" and src["turns"] == 0 and src["output_tokens"] == 0), \
        "a scoped NULL timestamp row is coverage damage, never a silent empty zero day"
    assert src["status"] in ("partial", "unknown")


def test_nonnumeric_timestamp_in_scope_is_detected(tmp_path):
    rows = [("sess-a", "not-a-number", ds_row("u", "stop", 10, mid="m1"))]
    result = measure(tmp_path, scope={"opencode": {"sess-a"}}, db_rows=rows)
    src = source(result, "opencode-deepseek")
    assert src["status"] in ("partial", "unknown")


def test_valid_out_of_window_rows_no_coverage_loss(tmp_path):
    rows = [("sess-a", ms(2026, 12, 18, 10), ds_row("u0", "stop", 99, mid="m0")),  # yesterday: excluded cleanly
            ("sess-a", ms(2026, 12, 19, 10), ds_row("u1", "stop", 10, mid="m1"))]
    result = measure(tmp_path, scope={"opencode": {"sess-a"}}, db_rows=rows)
    src = source(result, "opencode-deepseek")
    assert src["turns"] == 1 and src["output_tokens"] == 10
    assert src["status"] == "ok", "valid out-of-window rows are excluded without coverage damage"


# --- red 3: stable message identity dedup, never timestamp identity ----------

def test_same_message_id_different_timestamps_counts_once(tmp_path):
    row = ds_row("u", "stop", 10, mid="m1")
    rows = [("sess-a", ms(2026, 12, 19, 10), row),
            ("sess-a", ms(2026, 12, 19, 11), dict(row))]
    result = measure(tmp_path, scope={"opencode": {"sess-a"}}, db_rows=rows)
    src = source(result, "opencode-deepseek")
    assert src["output_tokens"] == 10, "one durable message identity is one output, never 20"
    assert src["turns"] == 1


def test_conflicting_same_message_id_is_unknown_not_double(tmp_path):
    rows = [("sess-a", ms(2026, 12, 19, 10), ds_row("u", "stop", 10, mid="m1")),
            ("sess-a", ms(2026, 12, 19, 11), ds_row("u", "stop", 99, mid="m1"))]
    result = measure(tmp_path, scope={"opencode": {"sess-a"}}, db_rows=rows)
    src = source(result, "opencode-deepseek")
    assert src["output_tokens"] not in (10 + 99, 109), "conflicting copies never double count"
    assert src["output_tokens"] is None or src["status"] in ("partial", "unknown")


def test_distinct_message_ids_equal_output_count_separately(tmp_path):
    rows = [("sess-a", ms(2026, 12, 19, 10), ds_row("u1", "stop", 10, mid="m1")),
            ("sess-a", ms(2026, 12, 19, 10, 5), ds_row("u2", "stop", 10, mid="m2"))]
    result = measure(tmp_path, scope={"opencode": {"sess-a"}}, db_rows=rows)
    src = source(result, "opencode-deepseek")
    assert src["output_tokens"] == 20 and src["turns"] == 2


def test_codex_completion_without_turn_id_is_no_completed_turn(tmp_path):
    events = [meta("sess-a"),
              {"timestamp": iso(2026, 12, 19, 9, 5), "type": "event_msg",
               "payload": {"type": "task_complete"}}]  # no turn_id: no stable identity
    result = measure(tmp_path, scope={"codex": {"sess-a"}}, rollouts=[("sess-a", events, "2026-12-19T08-00-00")])
    src = source(result, "codex-rollouts")
    assert src["turns"] in (0, None), "a completion without stable turn id is never a time-derived turn"


# --- red 4: devin runs need durable identity; project ownership verified -----

def outcome(decision, session, h, out, *, worker="devin", mi=0):
    return {"kind": "outcome", "decision_id": decision, "session_id": session,
            "ts": iso(2026, 12, 19, h, mi), "worker": worker, "mode": "headless", "ok": True,
            "tokens": {"input": 1, "output": out, "cache_read": 0}}


def routing_file(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    return path


def test_decisionless_outcome_is_unknown_run_not_time_derived(tmp_path):
    p1 = routing_file(tmp_path / "p1/.hx/routing.jsonl", [outcome(None, "sess-d", 10, 7)])
    result = measure(tmp_path, scope={"devin": {"sess-d"}}, routing=[p1])
    src = source(result, "devin-routing")
    assert src["runs"] is None or src.get("runs_unknown"), \
        "no timestamp-derived run identity: unknown rather than a fabricated count"
    assert src["status"] in ("partial", "unknown", "ok") and src["runs"] != 1


def test_decision_id_controls_dedup_conflict_and_distinct(tmp_path):
    rows = [outcome("d1", "sess-d", 9, 5), outcome("d1", "sess-d", 9, 5), outcome("d2", "sess-d", 10, 7)]
    p1 = routing_file(tmp_path / "p1/.hx/routing.jsonl", rows)
    src = source(measure(tmp_path, scope={"devin": {"sess-d"}}, routing=[p1]), "devin-routing")
    assert src["runs"] == 2 and src["output_tokens"] == 12
    rows2 = [outcome("d1", "sess-d", 9, 5), {**outcome("d1", "sess-d", 9, 5), "ok": False}]
    p2 = routing_file(tmp_path / "p2/.hx/routing.jsonl", rows2)
    src2 = source(measure(tmp_path / "c2", scope={"devin": {"sess-d"}}, routing=[p2]), "devin-routing")
    assert src2["runs"] in (0, None), "conflicting evidence for one decision id never counts"


def test_project_ownership_requires_positive_evidence(tmp_path):
    # a bare directory that merely contains .hx/routing.jsonl is not team-owned
    bare = routing_file(tmp_path / "projects/random/.hx/routing.jsonl", [outcome("d1", "sess-d", 9, 5)])
    policy = {"projects": {"root": str(tmp_path / "projects"), "extra_folders": []}}
    result = measure(tmp_path, scope={"devin": {"sess-d"}}, policy=policy)
    src = source(result, "devin-routing")
    assert src["runs"] in (0, None), "no arbitrary root child is team-owned merely because routing.jsonl exists"
    # a git-repo main checkout or a named extra folder is positive ownership
    owned = tmp_path / "projects/jotarium"
    routing_file(owned / ".hx/routing.jsonl", [outcome("d1", "sess-d", 9, 5)])
    (owned / ".git").mkdir()
    result2 = measure(tmp_path / "owned", scope={"devin": {"sess-d"}}, policy=policy)
    assert source(result2, "devin-routing")["runs"] == 1


# --- red 5: future-dated session metadata cannot authorize a baseline --------

def test_future_session_meta_does_not_authorize_zero_baseline(tmp_path):
    events = [meta("sess-a", ts="2026-12-19T23:00:00Z"),  # AFTER the events, future vs as-of 20:00
              tok_cum(2026, 12, 19, 10, 0, 999)]
    result = measure(tmp_path, scope={"codex": {"sess-a"}}, rollouts=[("sess-a", events, "2026-12-19T08-00-00")])
    src = source(result, "codex-rollouts")
    assert src["output_tokens"] != 999, "future metadata never authorizes an earlier zero baseline"
    assert src["output_tokens"] is None


def test_genuine_chronological_session_start_retains_deltas(tmp_path):
    events = [meta("sess-a", ts="2026-12-19T07:00:00Z"),
              tok_cum(2026, 12, 19, 10, 0, 100),
              tok_cum(2026, 12, 19, 11, 0, 160)]
    result = measure(tmp_path, scope={"codex": {"sess-a"}}, rollouts=[("sess-a", events, "2026-12-19T07-00-00")])
    src = source(result, "codex-rollouts")
    assert src["output_tokens"] == 160, "genuine chronological start keeps the zero baseline"


# --- red 6: no discovery without relevant provider scope ----------------------

def test_no_routing_discovery_without_devin_scope(tmp_path, monkeypatch):
    calls = []
    real = fam.team_routing_paths
    def spy(policy, **kw):
        calls.append(1)
        return real(policy, **kw)
    monkeypatch.setattr(fam, "team_routing_paths", spy)
    measure(tmp_path, scope={"codex": {"sess-a"}}, policy={"projects": {"root": str(tmp_path)}})
    assert not calls, "codex-only scope must never touch routing discovery"
    measure(tmp_path, scope={}, policy={"projects": {"root": str(tmp_path)}})
    assert not calls, "no provider scope at all must never touch routing discovery"
    measure(tmp_path, scope={"devin": {"sess-d"}}, policy={"projects": {"root": str(tmp_path)}})
    assert len(calls) == 1, "valid devin scope invokes verified routing discovery once"


def test_no_codex_or_opencode_discovery_without_scope(tmp_path):
    # missing dirs would error if scanned: without scope they must not even be statted
    result = measure(tmp_path, scope={"opencode": {"sess-a"}}, db_rows=[])
    assert source(result, "codex-rollouts")["status"] == "unknown"
    result2 = measure(tmp_path / "x", scope={"codex": {"sess-a"}})
    assert source(result2, "opencode-deepseek")["status"] == "unknown"


def test_balance_command_wiring_with_mocked_host_interfaces(tmp_path, monkeypatch, capsys):
    """The actual CLI entry: fake members/policy, synthetic routing evidence,
    stable unknown fallback — decisions unchanged either way."""
    from hx import balance
    proj = tmp_path / "projects/jotarium"
    routing_file(proj / ".hx/routing.jsonl", [outcome("d1", "sess-d", 9, 5)])
    (proj / ".git").mkdir()
    policy = {"team_prefix": "dev", "lead_role": "lead",
              "projects": {"root": str(tmp_path / "projects"), "extra_folders": []}}
    monkeypatch.setattr(balance.usage, "load_policy", lambda: policy)
    monkeypatch.setattr(balance.usage, "usage_snapshot", lambda p: {})
    monkeypatch.setattr(balance.pace, "build", lambda snap, pol: {})
    monkeypatch.setattr(balance.usage, "team_prefix", lambda pol: "dev")
    monkeypatch.setattr(balance.usage, "team_agents", lambda prefix: {
        "dev-devin": {"name": "dev-devin", "kind": "devin", "session_id": "sess-d",
                      "role": "devin", "status": "idle", "team": "dev"}})
    monkeypatch.setattr(balance.ledger_mod, "default_ledger", lambda: None)
    monkeypatch.setattr(balance.usage, "free_memory_gb", lambda: None)
    monkeypatch.setattr(balance, "count_oneoff_processes", lambda: 0)
    rc = balance.command(as_json=True)
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    split = out.get("split")
    assert isinstance(split, dict) and split.get("v") == fam.VERSION, "the additive block is present, never absent"
    devin_src = next(s for s in split["sources"] if s["name"] == "devin-routing")
    assert devin_src["runs"] == 1, "verified team-owned routing evidence reaches the normal CLI path"
    # failure fallback: measure raising still yields the stable unknown block
    monkeypatch.setattr(balance.usage, "team_agents", lambda prefix: {})
    import hx.family_usage as fu
    monkeypatch.setattr(fu, "measure", lambda **kw: (_ for _ in ()).throw(RuntimeError("boom")))
    rc2 = balance.command(as_json=True)
    out2 = json.loads(capsys.readouterr().out)
    assert rc2 == 0 and out2["split"]["shares"]["completeness"] == "unknown"
    assert out2["split"]["shares"]["turns"] is None and out2["split"]["shares"]["output_tokens"] is None
