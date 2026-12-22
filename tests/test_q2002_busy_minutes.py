from __future__ import annotations

import datetime as dt
import io
import json
import sqlite3
import sys
from pathlib import Path
from unittest import mock

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools" / "teamboard"))
sys.path.insert(0, str(ROOT))

import collect as collect_mod
import serve as serve_mod
from hx import __main__ as cli
from hx import busy_minutes
from jotarium_adapter import JotariumAdapter

UTC = dt.timezone.utc
DAY = dt.datetime(2026, 12, 19, 12, 0, tzinfo=UTC)


def at(minute: int, day: dt.datetime = DAY) -> dt.datetime:
    local = day.astimezone(UTC).date()
    return dt.datetime.combine(local, dt.time(), tzinfo=UTC) + dt.timedelta(minutes=minute)


def iso(value: dt.datetime) -> str:
    return value.astimezone(UTC).isoformat()


def interval(seat: str, start: int, end: int | None, **extra):
    row = {
        "seat": seat,
        "start": iso(at(start)),
        "end": iso(at(end)) if end is not None else None,
        "source": "synthetic",
    }
    row.update(extra)
    if end is None:
        row.setdefault("incomplete", "missing-end")
    return row


def roster(*roles: str) -> dict:
    tiers = {
        "lead": "leads", "astra": "leads", "astra-deep": "leads",
        "sol1": "pod_leads", "sol2": "pod_leads",
        "cloud1": "workers", "cloud2": "workers", "opencode": "workers", "ocrun": "workers",
    }
    kinds = {
        "lead": "claude", "astra": "codex", "astra-deep": "codex",
        "sol1": "codex", "sol2": "codex", "cloud1": "devin-cloud", "cloud2": "devin-cloud",
        "opencode": "opencode", "ocrun": "ocrun",
    }
    return {role: {"tier": tiers[role], "kind": kinds[role]} for role in roles}


def complete_coverage(*roles: str) -> list[dict]:
    return [{"seat": role, "state": "complete", "reason": "synthetic complete coverage"} for role in roles]


def canonical_rows():
    return [
        interval("astra", 0, 10),
        interval("sol2", 0, 10),
        interval("cloud2", 0, 20, identity="cloud-turn"),
        interval("opencode", 10, 20, identity="claimed-turn"),
    ]


def canonical_roster():
    return roster("astra", "sol2", "cloud2", "opencode")


def test_canonical_concurrent_seat_minutes_split():
    result = busy_minutes.aggregate(
        canonical_rows(), canonical_roster(), as_of=at(30), timezone_name="UTC",
        coverage=complete_coverage("astra", "sol2", "cloud2", "opencode"))
    assert result["observed_minutes"] == 50
    assert result["tiers"]["leads"]["minutes"] == 10
    assert result["tiers"]["pod_leads"]["minutes"] == 10
    assert result["tiers"]["workers"]["minutes"] == 30
    assert result["tiers"]["leads"]["percent_observed"] == 20
    assert result["tiers"]["pod_leads"]["percent_observed"] == 20
    assert result["tiers"]["workers"]["percent_observed"] == 60
    assert result["coverage"]["status"] == "complete"


def test_duplicate_cloud_interval_and_queued_send_do_not_change_the_split():
    rows = canonical_rows() + [
        dict(canonical_rows()[2]),
        {"kind": "outbox", "state": "queued-busy", "created_at": iso(at(5)), "seat": "cloud2"},
    ]
    first = busy_minutes.aggregate(
        rows, canonical_roster(), as_of=at(30), timezone_name="UTC",
        coverage=complete_coverage("astra", "sol2", "cloud2", "opencode"))
    assert first["observed_minutes"] == 50
    assert first["seats"]["cloud2"]["minutes"] == 20


def test_missing_end_and_disconnect_make_evidence_incomplete_not_zero():
    rows = canonical_rows()
    rows[2] = interval("cloud2", 0, None, incomplete="disconnect")
    result = busy_minutes.aggregate(
        rows, canonical_roster(), as_of=at(30), timezone_name="UTC",
        coverage=complete_coverage("astra", "sol2", "cloud2", "opencode"))
    assert result["seats"]["cloud2"]["minutes"] == 0
    assert result["coverage"]["status"] == "incomplete"
    assert any(item["seat"] == "cloud2" and "disconnect" in item["reason"]
               for item in result["coverage"]["incomplete"])
    assert result["tiers"]["workers"]["minutes"] == 10
    assert result["coverage"]["complete"] is False


def test_overlapping_intervals_for_one_seat_are_unionized():
    rows = [interval("cloud2", 0, 20), interval("cloud2", 10, 30)]
    result = busy_minutes.aggregate(
        rows, roster("cloud2"), as_of=at(40), timezone_name="UTC",
        coverage=complete_coverage("cloud2"))
    assert result["seats"]["cloud2"]["minutes"] == 30
    assert result["observed_minutes"] == 30


def test_distinct_concurrent_seats_are_additive():
    result = busy_minutes.aggregate(
        canonical_rows(), canonical_roster(), as_of=at(30), timezone_name="UTC",
        coverage=complete_coverage("astra", "sol2", "cloud2", "opencode"))
    assert result["observed_minutes"] == 50


def test_reused_role_with_replacement_session_does_not_join_old_endpoints():
    seat_roster = roster("sol2")
    seat_roster["sol2"]["session_id"] = "new-session"
    rows = [interval("sol2", 0, 10, session_id="old-session")]
    result = busy_minutes.aggregate(
        rows, seat_roster, as_of=at(30), timezone_name="UTC", coverage=complete_coverage("sol2"))
    assert result["seats"]["sol2"]["minutes"] == 0
    assert result["coverage"]["status"] == "incomplete"
    assert "replacement" in result["coverage"]["incomplete"][0]["reason"]


def test_deep_seat_is_separate_but_counts_in_leads():
    rows = canonical_rows() + [interval("astra-deep", 20, 30)]
    seat_roster = canonical_roster() | roster("astra-deep")
    coverage = complete_coverage("astra", "sol2", "cloud2", "opencode", "astra-deep")
    result = busy_minutes.aggregate(rows, seat_roster, as_of=at(40), timezone_name="UTC", coverage=coverage)
    assert result["seats"]["astra-deep"]["minutes"] == 10
    assert result["tiers"]["leads"]["minutes"] == 20


def test_mirrored_headless_run_is_counted_once():
    rows = [
        interval("ocrun", 0, 10, identity="decision-1"),
        interval("ocrun", 0, 10, identity="decision-1"),
    ]
    result = busy_minutes.aggregate(
        rows, roster("ocrun"), as_of=at(20), timezone_name="UTC", coverage=complete_coverage("ocrun"))
    assert result["seats"]["ocrun"]["minutes"] == 10
    assert result["observed_minutes"] == 10


def test_unreadable_source_is_incomplete_and_not_an_observed_zero():
    result = busy_minutes.aggregate(
        [], roster("sol1"), as_of=at(20), timezone_name="UTC",
        coverage=[{"seat": "sol1", "state": "unreadable", "reason": "source unreadable"}])
    assert result["seats"]["sol1"]["minutes"] == 0
    assert result["coverage"]["status"] == "incomplete"
    assert result["coverage"]["incomplete"][0]["reason"] == "source unreadable"


def test_unclassified_identity_is_reported_outside_the_split():
    result = busy_minutes.aggregate(
        canonical_rows() + [interval("unknown-seat", 0, 10)], canonical_roster(), as_of=at(30), timezone_name="UTC",
        coverage=complete_coverage("astra", "sol2", "cloud2", "opencode"))
    assert result["observed_minutes"] == 50
    assert result["unclassified_minutes"] == 10
    assert result["coverage"]["status"] == "incomplete"
    assert any("unclassified" in row["reason"] for row in result["coverage"]["incomplete"])


def test_flat_roster_keeps_ocrun_but_marks_interactive_coverage_unknown():
    result = busy_minutes.aggregate(
        [interval("ocrun", 0, 10, identity="decision-1")], {}, as_of=at(20), timezone_name="UTC", coverage=[])
    assert result["seats"]["ocrun"]["minutes"] == 10
    assert result["observed_minutes"] == 10
    assert result["coverage"]["status"] in {"incomplete", "empty"}


def test_empty_complete_coverage_is_reliable_zero_without_division_by_zero():
    result = busy_minutes.aggregate(
        [], roster("sol1"), as_of=at(20), timezone_name="UTC", coverage=complete_coverage("sol1"))
    assert result["observed_minutes"] == 0
    assert result["coverage"]["status"] == "complete"
    assert result["coverage"]["zero_reliable"] is True
    assert result["tiers"]["pod_leads"]["percent_observed"] is None


def test_cross_midnight_interval_is_clipped_to_reporting_day():
    rows = [{
        "seat": "sol2", "source": "synthetic",
        "start": "2026-12-18T23:30:00+00:00", "end": "2026-12-19T00:30:00+00:00",
    }]
    result = busy_minutes.aggregate(
        rows, roster("sol2"), as_of=at(60), timezone_name="UTC", coverage=complete_coverage("sol2"))
    assert result["seats"]["sol2"]["minutes"] == 30


def test_dst_aware_local_midnight_and_elapsed_time():
    rows = [{
        "seat": "sol2", "source": "synthetic",
        "start": "2026-03-08T04:30:00+00:00", "end": "2026-03-08T05:30:00+00:00",
    }]
    as_of = dt.datetime(2026, 3, 8, 17, 0, tzinfo=UTC)
    result = busy_minutes.aggregate(
        rows, roster("sol2"), as_of=as_of, timezone_name="America/New_York",
        coverage=complete_coverage("sol2"))
    assert result["window"]["start"] == "2026-03-08T05:00:00+00:00"
    assert result["seats"]["sol2"]["minutes"] == 30


def test_normal_cli_json_and_text_use_the_same_injected_aggregation(monkeypatch):
    def evidence(**kwargs):
        return canonical_rows(), complete_coverage("astra", "sol2", "cloud2", "opencode")

    monkeypatch.setattr(busy_minutes, "load_evidence", evidence)
    monkeypatch.setattr(busy_minutes, "load_roster", canonical_roster)
    out = io.StringIO()
    with mock.patch("sys.stdout", out):
        assert cli.main(["split", "--json", "--as-of", iso(at(30)), "--timezone", "UTC"]) == 0
    payload = json.loads(out.getvalue())
    assert payload["observed_minutes"] == 50
    assert payload["tiers"]["workers"]["percent_observed"] == 60
    assert payload["seats"]["cloud2"]["minutes"] == 20

    out_text = io.StringIO()
    with mock.patch("sys.stdout", out_text):
        assert cli.main(["split", "--as-of", iso(at(30)), "--timezone", "UTC"]) == 0
    line = out_text.getvalue().strip()
    assert line.startswith("hx split")
    assert "leads 10m 20%/20%" in line
    assert "pod leads 10m 20%/20%" in line
    assert "workers 30m 60%/60%" in line
    assert "observed 50 seat-minutes" in line


def test_board_payload_and_cli_share_the_same_aggregation_result(monkeypatch):
    rows = []
    workers = []
    all_roles = ("lead", "astra", "astra-deep", "sol1", "sol2", "cloud1", "cloud2", "opencode",
                     "devin1", "opencode1", "devin2", "opencode2")
    for role in all_roles:
        session = "synthetic-" + role
        provider = {"lead": "claude", "cloud1": "devin", "cloud2": "devin", "opencode": "opencode",
                        "devin1": "devin", "opencode1": "opencode", "devin2": "devin", "opencode2": "opencode"}.get(role, "codex")
        workers.append({
            "name": "dev-" + role, "agent": provider, "terminal": "t-" + role,
            "cwd": "/nonexistent", "status": "idle", "turn": 1, "title": "",
            "team": "dev", "role": role, "status_ms": 0, "session_id": session,
        })
    for row in canonical_rows():
        row = dict(row)
        row["session_id"] = "synthetic-" + row["seat"]
        rows.append(row)

    def evidence(**kwargs):
        return rows, complete_coverage(*all_roles)

    monkeypatch.setattr(collect_mod.fly, "status", lambda *args, **kwargs: {"holder": "sol2", "task": "Q-1", "unknown": False})
    board = collect_mod.collect(
        now=at(30), roots=[], hc_workers=workers, adapter=JotariumAdapter.off(), busy_reader=evidence, trusted_team="dev")
    payload = board["busy_split"]
    assert payload["coverage"]["status"] == "complete"
    assert payload["observed_minutes"] == 50
    assert payload["tiers"]["workers"]["percent_observed"] == 60
    assert payload["seats"]["cloud2"]["minutes"] == 20


def test_board_html_has_escaped_compact_daily_split_section_and_missing_split_guard():
    html = serve_mod.BOARD_HTML
    assert 'id="busy-split"' in html
    assert "function renderBusySplit" in html
    assert "if (!split)" in html
    assert "coverage incomplete" in html
    assert "esc(split.timezone)" in html
    assert "setHtml($('busy-split')" in html


def write_opencode_db(path: Path, *, completed: bool) -> None:
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE session (id TEXT, time_created INTEGER, time_updated INTEGER)")
    conn.execute("CREATE TABLE message (id TEXT, session_id TEXT, time_created INTEGER, data TEXT)")
    created = int(at(0).timestamp() * 1000)
    user = {"role": "user", "time": {"created": created}}
    assistant = {"role": "assistant", "time": {"created": created + 60_000}}
    if completed:
        assistant["time"]["completed"] = created + 10 * 60_000
    conn.execute("INSERT INTO session VALUES (?, ?, ?)", ("ses_busy", created, created))
    conn.execute("INSERT INTO message VALUES (?, ?, ?, ?)", ("u1", "ses_busy", created, json.dumps(user)))
    conn.execute("INSERT INTO message VALUES (?, ?, ?, ?)", ("a1", "ses_busy", created + 60_000, json.dumps(assistant)))
    conn.commit()
    conn.close()


def test_opencode_reader_uses_durable_created_and_completed_times(tmp_path):
    db = tmp_path / "opencode.db"
    write_opencode_db(db, completed=True)
    rows, issues = busy_minutes.opencode_intervals(db, "ses_busy")
    assert len(rows) == 1
    assert rows[0]["start"] == iso(at(0))
    assert rows[0]["end"] == iso(at(10))
    assert rows[0]["session_id"] == "ses_busy"
    assert issues == []


def test_opencode_reader_marks_missing_completion_unknown(tmp_path):
    db = tmp_path / "opencode.db"
    write_opencode_db(db, completed=False)
    rows, issues = busy_minutes.opencode_intervals(db, "ses_busy")
    assert rows == []
    assert issues and "completed" in issues[0]["reason"]


def write_codex_rollout(path: Path) -> None:
    rows = [
        {"type": "session_meta", "timestamp": iso(at(0)), "payload": {"id": "codex-session"}},
        {"type": "event_msg", "timestamp": iso(at(0)), "payload": {"type": "user_message", "message": "brief"}},
        {"type": "response_item", "timestamp": iso(at(0)), "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "brief"}]}},
        {"type": "response_item", "timestamp": iso(at(3)), "payload": {"type": "function_call", "name": "shell", "call_id": "c1", "arguments": "{}"}},
        {"type": "response_item", "timestamp": iso(at(10)), "payload": {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "done"}]}},
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(row) for row in rows), encoding="utf-8")


def test_codex_reader_pairs_user_input_to_final_assistant_once(tmp_path):
    path = tmp_path / "sessions" / "rollout-test.jsonl"
    write_codex_rollout(path)
    rows, issues = busy_minutes.codex_intervals(path, "codex-session")
    assert len(rows) == 1
    assert rows[0]["start"] == iso(at(0))
    assert rows[0]["end"] == iso(at(10))
    assert issues == []


def test_codex_reader_without_final_assistant_is_incomplete(tmp_path):
    path = tmp_path / "sessions" / "rollout-test.jsonl"
    write_codex_rollout(path)
    lines = path.read_text(encoding="utf-8").splitlines()[:-1]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    rows, issues = busy_minutes.codex_intervals(path, "codex-session")
    assert rows == []
    assert issues and "end" in issues[0]["reason"]


def test_load_evidence_missing_bound_codex_session_is_unknown_not_zero(tmp_path, monkeypatch):
    sessions = tmp_path / "codex-sessions"
    path = sessions / "rollout-other.jsonl"
    write_codex_rollout(path)
    monkeypatch.setenv("HX_CODEX_SESSIONS_DIR", str(sessions))
    seat_roster = {"sol2": {"tier": "pod_leads", "kind": "codex", "session_id": "missing-session"}}
    rows, coverage = busy_minutes.load_evidence(
        roster=seat_roster, as_of=at(30), roots=[], timezone_name="UTC")
    assert rows == []
    row = next(item for item in coverage if item["seat"] == "sol2")
    assert row["state"] != "complete"
    assert "missing" in row["reason"] or "no durable" in row["reason"]


def test_load_evidence_missing_bound_opencode_session_is_unknown_not_zero(tmp_path, monkeypatch):
    db = tmp_path / "opencode.db"
    write_opencode_db(db, completed=True)
    monkeypatch.setenv("HX_OPENCODE_DB", str(db))
    seat_roster = {"opencode": {"tier": "workers", "kind": "opencode", "session_id": "missing-session"}}
    rows, coverage = busy_minutes.load_evidence(
        roster=seat_roster, as_of=at(30), roots=[], timezone_name="UTC")
    assert rows == []
    row = next(item for item in coverage if item["seat"] == "opencode")
    assert row["state"] != "complete"
    assert "missing" in row["reason"] or "no durable" in row["reason"]


def test_load_evidence_reads_mirrored_ocrun_once_and_dedupes_decision(tmp_path):
    end = at(10)
    outcome = {
        "kind": "outcome", "decision_id": "decision-shared", "ts": iso(end),
        "latency_s": 600, "session_id": "run-session", "worker": "opencode",
        "cwd": str(tmp_path / "repo-a"),
    }
    roots = []
    for name in ("repo-a", "repo-b"):
        hxdir = tmp_path / name / ".hx"
        hxdir.mkdir(parents=True)
        (hxdir / "routing.jsonl").write_text(json.dumps(outcome) + "\n", encoding="utf-8")
        roots.append(tmp_path / name)
    seat_roster = {
        "sol1": {"tier": "pod_leads", "kind": "codex", "session_id": None, "cwd": str(tmp_path / "repo-a")},
        "sol2": {"tier": "pod_leads", "kind": "codex", "session_id": None, "cwd": str(tmp_path / "repo-b")},
        "ocrun": {"tier": "workers", "kind": "ocrun"},
    }
    rows, coverage = busy_minutes.load_evidence(roster=seat_roster, as_of=at(30), roots=roots, timezone_name="UTC")
    matching = [row for row in rows if row["seat"] == "ocrun"]
    assert len(matching) == 1
    assert matching[0]["start"] == iso(at(0))
    assert matching[0]["end"] == iso(at(10))
    ocrun_coverage = [row for row in coverage if row["seat"] == "ocrun"]
    assert ocrun_coverage
    assert all(row["state"] == "partial" for row in ocrun_coverage)


def test_load_evidence_malformed_ocrun_duration_is_incomplete(tmp_path):
    hxdir = tmp_path / "repo" / ".hx"
    hxdir.mkdir(parents=True)
    outcome = {"kind": "outcome", "decision_id": "bad", "ts": iso(at(10)), "session_id": "run-session"}
    (hxdir / "routing.jsonl").write_text(json.dumps(outcome) + "\n", encoding="utf-8")
    seat_roster = {
        "sol2": {"tier": "pod_leads", "kind": "codex", "session_id": None, "cwd": str(tmp_path / "repo")},
        "ocrun": {"tier": "workers", "kind": "ocrun"},
    }
    rows, coverage = busy_minutes.load_evidence(roster=seat_roster, as_of=at(30), roots=[tmp_path / "repo"], timezone_name="UTC")
    assert rows == []
    assert any(row["seat"] == "ocrun" and row["state"] != "complete" for row in coverage)


def test_aggregation_output_never_contains_message_session_or_path_text(tmp_path, monkeypatch):
    sessions = tmp_path / "codex-sessions"
    path = sessions / "rollout-2026-12-19T00-00-00-codex-session.jsonl"
    write_codex_rollout(path)
    monkeypatch.setenv("HX_CODEX_SESSIONS_DIR", str(sessions))
    seat_roster = {"sol2": {"tier": "pod_leads", "kind": "codex", "session_id": "codex-session"}}
    rows, coverage = busy_minutes.load_evidence(
        roster=seat_roster, as_of=at(30), roots=[], timezone_name="UTC")
    assert len(rows) == 1
    result = busy_minutes.aggregate(rows, seat_roster, as_of=at(30), timezone_name="UTC", coverage=coverage)
    rendered = json.dumps(result) + "\n" + busy_minutes.render_line(result)
    assert "brief" not in rendered
    assert "done" not in rendered
    assert "codex-session" not in rendered
    assert str(tmp_path) not in rendered


def test_codex_reader_uses_last_assistant_before_turn_end_not_intermediate_text(tmp_path):
    path = tmp_path / "sessions" / "rollout-test.jsonl"
    write_codex_rollout(path)
    rows = path.read_text(encoding="utf-8").splitlines()
    intermediate = json.dumps({
        "type": "response_item", "timestamp": iso(at(5)),
        "payload": {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "working"}]},
    })
    tool = json.dumps({
        "type": "response_item", "timestamp": iso(at(7)),
        "payload": {"type": "function_call", "name": "shell", "call_id": "c2", "arguments": "{}"},
    })
    # Insert an intermediate assistant message and continued tool work before the final answer.
    path.write_text("\n".join(rows[:-1] + [intermediate, tool, rows[-1]]) + "\n", encoding="utf-8")
    rows_read, issues = busy_minutes.codex_intervals(path, "codex-session")
    assert issues == []
    assert rows_read[0]["end"] == iso(at(10))


def test_codex_assistant_without_input_is_missing_start_not_hidden(tmp_path):
    path = tmp_path / "sessions" / "rollout-test.jsonl"
    write_codex_rollout(path)
    lines = path.read_text(encoding="utf-8").splitlines()
    # Keep the session binding and final assistant row, dropping both user-input aliases.
    path.write_text("\n".join([lines[0], lines[-1]]) + "\n", encoding="utf-8")
    rows, issues = busy_minutes.codex_intervals(path, "codex-session")
    assert rows == []
    assert any("start" in row["reason"] for row in issues)


def test_opencode_completion_without_input_is_missing_start_not_hidden(tmp_path):
    db = tmp_path / "opencode.db"
    write_opencode_db(db, completed=True)
    conn = sqlite3.connect(db)
    conn.execute("DELETE FROM message WHERE id='u1'")
    conn.commit()
    conn.close()
    rows, issues = busy_minutes.opencode_intervals(db, "ses_busy")
    assert rows == []
    assert any("start" in row["reason"] for row in issues)


def test_multiple_coverage_gaps_for_one_seat_are_all_preserved():
    result = busy_minutes.aggregate(
        [], roster("sol1"), as_of=at(20), timezone_name="UTC",
        coverage=[
            {"seat": "sol1", "state": "unreadable", "reason": "source unreadable"},
            {"seat": "sol1", "state": "incomplete", "reason": "disconnect"},
        ])
    reason = result["coverage"]["incomplete"][0]["reason"]
    assert "source unreadable" in reason
    assert "disconnect" in reason


def test_claude_unreadable_bound_transcript_is_incomplete_not_zero(tmp_path, monkeypatch):
    path = tmp_path / "claude-session.jsonl"
    path.write_text('{"type":"user","timestamp":"' + iso(at(0)) + '","message":{"content":"brief"}}\n', encoding="utf-8")
    original_open = Path.open

    def deny_transcript(self, *args, **kwargs):
        if self == path:
            raise PermissionError("synthetic unreadable transcript")
        return original_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", deny_transcript)
    rows, issues = busy_minutes.claude_intervals(path, "claude-session")
    assert rows == []
    assert any("unreadable" in row["reason"] for row in issues)


def test_claude_malformed_bound_transcript_is_incomplete(tmp_path):
    path = tmp_path / "claude-session.jsonl"
    path.write_text('{"type":"user"\n', encoding="utf-8")
    rows, issues = busy_minutes.claude_intervals(path, "claude-session")
    assert rows == []
    assert any("malformed" in row["reason"] for row in issues)


def test_normal_cli_uses_verified_team_roots_without_sweeping_projects(tmp_path, monkeypatch):
    foreign_projects = tmp_path / "Projects"
    (foreign_projects / "alpha" / ".hx").mkdir(parents=True)
    own_repo = tmp_path / "own-repo"
    (own_repo / ".hx").mkdir(parents=True)
    monkeypatch.setenv("TEAMBOARD_PROJECTS_ROOT", str(foreign_projects))
    monkeypatch.setenv("TEAMBOARD_WORKTREES_ROOT", str(tmp_path / "missing-worktrees"))

    def trusted_roster():
        return {"sol2": {"tier": "pod_leads", "kind": "codex", "session_id": None, "cwd": str(own_repo)}}

    monkeypatch.setattr(busy_minutes, "load_roster", trusted_roster)
    seen = {}

    def evidence(**kwargs):
        seen.update(kwargs)
        return [], []

    monkeypatch.setattr(busy_minutes, "load_evidence", evidence)
    out = io.StringIO()
    with mock.patch("sys.stdout", out):
        assert cli.main(["split", "--as-of", iso(at(30)), "--timezone", "UTC"]) == 0
    roots = [Path(row) for row in seen["roots"]]
    assert own_repo in roots
    assert foreign_projects / "alpha" / ".hx" not in roots
    assert foreign_projects / "alpha" not in roots


def test_v1_roster_marks_static_offline_seats_as_unknown_coverage_not_zero():
    seat_roster = busy_minutes.roster_from_workers([], {"holder": None, "task": None, "unknown": False})
    assert "lead" in seat_roster
    assert "astra" in seat_roster
    assert "astra-deep" in seat_roster
    assert "sol1" in seat_roster
    assert "sol2" in seat_roster
    assert "cloud1" in seat_roster
    assert "cloud2" in seat_roster
    result = busy_minutes.aggregate(
        [], seat_roster, as_of=at(20), timezone_name="UTC",
        coverage=[{"seat": seat, "state": "unknown", "reason": "missing session identity"}
                  for seat in seat_roster])
    assert result["coverage"]["status"] == "incomplete"
    assert result["observed_minutes"] == 0
    assert result["coverage"]["zero_reliable"] is False


def test_v1_roster_includes_policy_builder_seats_and_validates_live_identity():
    seat_roster = busy_minutes.roster_from_workers([], {"holder": None, "task": None, "unknown": False})
    for role, kind in (("devin1", "devin"), ("opencode1", "opencode"),
                       ("devin2", "devin"), ("opencode2", "opencode")):
        assert seat_roster[role]["tier"] == "workers"
        assert seat_roster[role]["kind"] == kind

    worker = {
        "team": "dev", "role": "devin1", "name": "dev-devin1", "kind": "devin",
        "address": "t-builder", "session_id": "builder-session", "cwd": "C:\repo",
    }
    live_roster = busy_minutes.roster_from_workers([worker], {"holder": None, "task": None, "unknown": False}, team="dev")
    assert live_roster["devin1"]["name"] == "dev-devin1"
    assert live_roster["devin1"]["session_id"] == "builder-session"
    assert busy_minutes.valid_logical_identity(worker)


def test_codex_trailing_tool_activity_after_intermediate_text_has_no_final_end(tmp_path):
    path = tmp_path / "sessions" / "rollout-test.jsonl"
    write_codex_rollout(path)
    lines = path.read_text(encoding="utf-8").splitlines()
    intermediate = json.dumps({
        "type": "response_item", "timestamp": iso(at(5)),
        "payload": {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "working"}]},
    })
    # Keep user, intermediate assistant text and a trailing tool call, but drop the final answer.
    path.write_text("\n".join(lines[:-1] + [intermediate, lines[-2]]) + "\n", encoding="utf-8")
    rows, issues = busy_minutes.codex_intervals(path, "codex-session")
    assert rows == []
    assert any("end" in row["reason"] for row in issues)


def test_claude_trailing_tool_use_after_text_has_no_final_end(tmp_path):
    path = tmp_path / "claude-session.jsonl"
    rows = [
        {"type": "user", "timestamp": iso(at(0)), "message": {"content": "brief"}},
        {"type": "assistant", "timestamp": iso(at(5)), "message": {"content": [{"type": "text", "text": "working"}]}},
        {"type": "assistant", "timestamp": iso(at(7)), "message": {"content": [{"type": "tool_use", "id": "tool", "name": "Bash", "input": {"command": "pytest"}}]}},
    ]
    path.write_text("\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")
    rows_read, issues = busy_minutes.claude_intervals(path, "claude-session")
    assert rows_read == []
    assert any("end" in row["reason"] for row in issues)


def test_devin_trailing_tool_step_after_text_has_no_final_end(tmp_path):
    path = tmp_path / "devin-transcript.json"
    path.write_text(json.dumps({
        "session_id": "devin-session",
        "steps": [
            {"timestamp": iso(at(0)), "source": "user"},
            {"timestamp": iso(at(5)), "source": "agent"},
            {"timestamp": iso(at(7)), "source": "agent", "tool_calls": [{"tool_call_id": "tool"}]},
        ],
    }), encoding="utf-8")
    rows, issues = busy_minutes.devin_intervals(path, "devin-session")
    assert rows == []
    assert any("end" in row["reason"] for row in issues)


def test_coverage_reasons_are_sanitized_before_output():
    private = "/tmp/private/secret-root 123e4567-e89b-42d3-a456-426614174000"
    result = busy_minutes.aggregate(
        [], roster("sol1"), as_of=at(20), timezone_name="UTC",
        coverage=[{"seat": "sol1", "state": "unreadable", "reason": "source unreadable at " + private}])
    rendered = json.dumps(result) + busy_minutes.render_line(result)
    assert "/tmp/private" not in rendered
    assert "123e4567-e89b-42d3-a456-426614174000" not in rendered
