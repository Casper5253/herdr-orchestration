from __future__ import annotations

import datetime as dt
import json
import os
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools" / "teamboard"))
sys.path.insert(0, str(ROOT))

import collect as collect_mod
from hx import busy_minutes, host
from jotarium_adapter import JotariumAdapter

UTC = dt.timezone.utc
DAY = dt.datetime(2026, 12, 19, 12, 0, tzinfo=UTC)


def at(minute: int) -> dt.datetime:
    return dt.datetime.combine(DAY.date(), dt.time(), tzinfo=UTC) + dt.timedelta(minutes=minute)


def iso(value: dt.datetime) -> str:
    return value.astimezone(UTC).isoformat()


def member(team: str, role: str, session: str | None, *, kind: str = "codex", cwd: str = "") -> dict:
    return {
        "name": f"{team}-{role}" if team and role else "ambiguous",
        "team": team,
        "role": role,
        "kind": kind,
        "status": "idle",
        "cwd": cwd,
        "address": f"t-{team}-{role}",
        "session_id": session,
        "session_reason": "synthetic binding",
        "focused": False,
        "turn": 1,
        "created_ms": 1,
        "pid": 1,
    }


class FakeAdapter:
    def __init__(self, own: dict | None, members: list[dict]):
        self._own = own
        self._members = members

    def own(self):
        return self._own

    def all_members(self):
        return list(self._members)


def install_adapter(monkeypatch, adapter: FakeAdapter) -> None:
    monkeypatch.setattr(host, "detect", lambda: adapter)


def test_cli_roster_uses_positive_own_team_not_member_order(monkeypatch):
    own = member("dev", "sol2", "own")
    foreign = member("other", "sol2", "foreign")
    monkeypatch.setattr("hx.fly.status", lambda *args, **kwargs: {"holder": None, "unknown": False})
    for members in ([own, foreign], [foreign, own]):
        install_adapter(monkeypatch, FakeAdapter(own, members))
        roster = busy_minutes.load_roster()
        assert roster["sol2"]["session_id"] == "own"


def test_cli_roster_without_provable_owner_or_with_conflicts_binds_no_session(monkeypatch):
    foreign = member("other", "sol2", "foreign")
    install_adapter(monkeypatch, FakeAdapter(None, [foreign]))
    monkeypatch.setattr("hx.fly.status", lambda *args, **kwargs: {"holder": None, "unknown": False})
    assert busy_minutes.load_roster()["sol2"].get("session_id") is None

    own = member("dev", "sol2", "own")
    first = member("dev", "sol2", "first")
    second = member("dev", "sol2", "second")
    install_adapter(monkeypatch, FakeAdapter(own, [first, second]))
    assert busy_minutes.load_roster()["sol2"].get("session_id") is None


def test_cli_roster_rejects_duplicate_sessions_provider_mismatch_and_prefix_confusion(monkeypatch):
    own = member("dev-team", "astra-deep", "own-deep")
    foreign_prefix = member("dev", "astra-deep", "foreign-prefix")
    install_adapter(monkeypatch, FakeAdapter(own, [foreign_prefix, own]))
    monkeypatch.setattr("hx.fly.status", lambda *args, **kwargs: {"holder": None, "unknown": False})
    roster = busy_minutes.load_roster()
    assert roster["astra-deep"]["session_id"] == "own-deep"

    duplicate_a = member("dev-team", "sol1", "shared")
    duplicate_b = member("dev-team", "sol2", "shared")
    install_adapter(monkeypatch, FakeAdapter(own, [own, duplicate_a, duplicate_b]))
    roster = busy_minutes.load_roster()
    assert roster["sol1"].get("session_id") is None
    assert roster["sol2"].get("session_id") is None

    mismatched = member("dev-team", "sol2", "wrong-provider", kind="opencode")
    install_adapter(monkeypatch, FakeAdapter(own, [own, mismatched]))
    assert busy_minutes.load_roster()["sol2"].get("session_id") is None

    conflicting = member("dev-team", "sol2", "conflicting")
    conflicting["name"] = "dev-team-other-role"
    install_adapter(monkeypatch, FakeAdapter(own, [own, conflicting]))
    assert busy_minutes.load_roster()["sol2"].get("session_id") is None

    missing = member("dev-team", "sol2", None)
    install_adapter(monkeypatch, FakeAdapter(own, [own, missing]))
    assert busy_minutes.load_roster()["sol2"].get("session_id") is None


def test_flying_claim_is_bound_to_the_verified_team_not_a_foreign_seat(monkeypatch):
    own = member("dev", "sol2", "own")
    local_open = member("dev", "opencode", "own-open", kind="opencode")
    foreign_open = member("other", "opencode", "foreign-open", kind="opencode")
    install_adapter(monkeypatch, FakeAdapter(own, [foreign_open, own, local_open]))
    calls = []

    def status(team, opencode_member):
        calls.append((team, dict(opencode_member)))
        return {"holder": "sol2", "unknown": False}

    monkeypatch.setattr("hx.fly.status", status)
    roster = busy_minutes.load_roster()
    assert calls == [("dev", local_open)]
    assert roster["opencode"]["session_id"] == "own-open"


def write_rollout(path: Path, session: str, start: int, end: int) -> None:
    rows = [
        {"type": "session_meta", "timestamp": iso(at(start)), "payload": {"id": session}},
        {"type": "event_msg", "timestamp": iso(at(start)), "payload": {"type": "user_message", "message": "synthetic"}},
        {"type": "response_item", "timestamp": iso(at(end)), "payload": {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "done"}]}},
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")


def test_codex_discovery_never_opens_foreign_transcript_content(tmp_path, monkeypatch):
    root = tmp_path / "codex"
    own_file = root / "2026" / "12" / "rollout-2026-12-19T00-00-00-own.jsonl"
    foreign_file = root / "2026" / "12" / "rollout-2026-12-19T00-00-00-foreign.jsonl"
    suffix_file = root / "2026" / "12" / "rollout-2026-12-19T00-00-00-foreign-own.jsonl"
    write_rollout(own_file, "own", 0, 1)
    write_rollout(foreign_file, "foreign", 0, 9)
    write_rollout(suffix_file, "foreign-own", 0, 9)
    monkeypatch.setenv("HX_CODEX_SESSIONS_DIR", str(root))
    opened = []
    real_jsonl = busy_minutes._jsonl

    def spy(path):
        opened.append(Path(path))
        yield from real_jsonl(path)

    monkeypatch.setattr(busy_minutes, "_jsonl", spy)
    rows, coverage = busy_minutes.load_evidence(
        roster={"sol2": {"tier": "pod_leads", "kind": "codex", "session_id": "own"}},
        as_of=at(30), roots=[], timezone_name="UTC")
    assert len(rows) == 1
    assert rows[0]["end"] == iso(at(1))
    assert foreign_file not in opened
    assert suffix_file not in opened
    assert not any("foreign" in json.dumps(row) for row in coverage)


def test_malformed_or_wildcard_session_ids_never_touch_files_or_database(tmp_path, monkeypatch):
    root = tmp_path / "codex"
    write_rollout(root / "rollout-2026-12-19T00-00-00-own.jsonl", "own", 0, 1)
    monkeypatch.setenv("HX_CODEX_SESSIONS_DIR", str(root))
    monkeypatch.setenv("HX_OPENCODE_DB", str(tmp_path / "opencode.db"))
    opened = []
    real_jsonl = busy_minutes._jsonl

    def file_spy(path):
        opened.append(Path(path))
        yield from real_jsonl(path)

    connects = []
    real_connect = sqlite3.connect

    def connect_spy(*args, **kwargs):
        connects.append(args)
        return real_connect(*args, **kwargs)

    monkeypatch.setattr(busy_minutes, "_jsonl", file_spy)
    monkeypatch.setattr(busy_minutes.sqlite3, "connect", connect_spy)
    rows, coverage = busy_minutes.load_evidence(
        roster={
            "sol2": {"tier": "pod_leads", "kind": "codex", "session_id": "*"},
            "opencode": {"tier": "workers", "kind": "opencode", "session_id": "*"},
        },
        as_of=at(30), roots=[], timezone_name="UTC")
    assert rows == []
    assert opened == []
    assert connects == []
    assert any(row["seat"] == "sol2" and row["state"] != "complete" for row in coverage)
    assert any(row["seat"] == "opencode" and row["state"] != "complete" for row in coverage)


def test_codex_discovery_rejects_links_and_path_escapes(tmp_path, monkeypatch):
    root = tmp_path / "codex"
    outside = tmp_path / "outside-rollout-own.jsonl"
    write_rollout(outside, "own", 0, 1)
    root.mkdir()
    link = root / "rollout-2026-12-19T00-00-00-own.jsonl"
    try:
        link.symlink_to(outside)
    except OSError as exc:
        if getattr(exc, "winerror", None) != 1314:
            raise
        # Windows can refuse symlink creation without the required privilege.
        # Use a readable stand-in and simulate the link flag for this path only.
        # The real symlink remains exercised wherever creation is allowed.
        link.write_bytes(outside.read_bytes())
        original_is_symlink = Path.is_symlink

        def is_fixture_link(self):
            return self == link or original_is_symlink(self)

        monkeypatch.setattr(Path, "is_symlink", is_fixture_link)
    monkeypatch.setenv("HX_CODEX_SESSIONS_DIR", str(root))
    rows, coverage = busy_minutes.load_evidence(
        roster={"sol2": {"tier": "pod_leads", "kind": "codex", "session_id": "own"}},
        as_of=at(30), roots=[], timezone_name="UTC")
    assert rows == []
    assert any(row["seat"] == "sol2" and row["state"] != "complete" for row in coverage)


def test_late_contradictory_codex_session_metadata_rejects_whole_file(tmp_path):
    path = tmp_path / "rollout-2026-12-19T00-00-00-own.jsonl"
    write_rollout(path, "own", 0, 1)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({"type": "session_meta", "timestamp": iso(at(2)), "payload": {"id": "foreign"}}) + "\n")
    rows, issues = busy_minutes.codex_intervals(path, "own")
    assert rows == []
    assert any("contradict" in row["reason"] or "session" in row["reason"] for row in issues)


def test_ocrun_reads_only_same_team_attributable_project_roots(tmp_path):
    own_repo = tmp_path / "own-repo"
    foreign_repo = tmp_path / "foreign-repo"
    outcome = {
        "kind": "outcome", "decision_id": "d1", "ts": iso(at(10)), "latency_s": 600,
        "session_id": "run", "worker": "codex", "cwd": str(own_repo),
    }
    foreign_outcome = dict(outcome, decision_id="d2", cwd=str(foreign_repo))
    for repo, row in ((own_repo, outcome), (foreign_repo, foreign_outcome)):
        hxdir = repo / ".hx"
        hxdir.mkdir(parents=True)
        (hxdir / "routing.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8")
    rows, coverage = busy_minutes.load_evidence(
        roster={
            "sol2": {"tier": "pod_leads", "kind": "codex", "session_id": None, "cwd": str(own_repo)},
            "ocrun": {"tier": "workers", "kind": "ocrun"},
        },
        as_of=at(30), roots=[own_repo, foreign_repo], timezone_name="UTC")
    matching = [row for row in rows if row["seat"] == "ocrun"]
    assert len(matching) == 1
    assert matching[0]["identity"] == "d1"
    assert json.dumps(rows).find("d2") == -1


def test_utc_works_when_zoneinfo_database_is_unavailable(monkeypatch):
    def no_zone(name):
        raise busy_minutes.ZoneInfoNotFoundError(name)

    monkeypatch.setattr(busy_minutes, "ZoneInfo", no_zone)
    result = busy_minutes.aggregate(
        [], {"sol2": {"tier": "pod_leads", "kind": "codex"}}, as_of=at(30), timezone_name="UTC",
        coverage=[{"seat": "sol2", "state": "complete", "reason": "synthetic"}])
    assert result["window"]["start"] == "2026-12-19T00:00:00+00:00"
    assert result["coverage"]["zero_reliable"] is True


def test_board_collect_filters_busy_roster_to_trusted_team(monkeypatch):
    workers = [
        dict(member("dev", "sol2", "own"), agent="codex", terminal="t-own", title="", status_ms=0),
        dict(member("other", "sol2", "foreign"), agent="codex", terminal="t-foreign", title="", status_ms=0),
    ]
    seen = {}

    def evidence(**kwargs):
        seen.update(kwargs)
        return [], [{"seat": "sol2", "state": "unknown", "reason": "synthetic"}]

    monkeypatch.setattr(collect_mod.fly, "status", lambda *args, **kwargs: {"holder": None, "unknown": False})
    collect_mod.collect(
        now=at(30), roots=[], hc_workers=workers, adapter=JotariumAdapter.off(),
        busy_reader=evidence, trusted_team="dev")
    assert seen["roster"]["sol2"].get("session_id") == "own"


def test_board_collect_can_explicitly_disable_evidence_reads(monkeypatch):
    calls = []
    real_load = busy_minutes.load_evidence

    def spy(**kwargs):
        calls.append(kwargs)
        return real_load(**kwargs)

    monkeypatch.setattr(busy_minutes, "load_evidence", spy)
    board = collect_mod.collect(
        now=at(30), roots=[], hc_workers=[], adapter=JotariumAdapter.off(), busy_reader=False)
    assert calls == []
    assert board["busy_split"]["coverage"]["status"] == "incomplete"


def test_read_hc_workers_binds_only_trusted_team_sessions(tmp_path, monkeypatch):
    state = tmp_path / "state"
    bindings = state / "hc-bindings"
    bindings.mkdir(parents=True)
    monkeypatch.setenv("HX_STATE_DIR", str(state))
    for address, session in (("t-own", "own"), ("t-foreign", "foreign")):
        (bindings / f"{address}.json").write_text(json.dumps({
            "v": 2, "terminal": address, "terminal_created_ms": 10,
            "provider": "codex", "provider_pid": 123, "session_id": session,
        }), encoding="utf-8")

    def fake_run(args, exe=None):
        if args[:2] == ["ls", "--json"]:
            return {"terminals": [{"address": "t-own"}, {"address": "t-foreign"}]}
        address = args[1]
        team = "dev" if address == "t-own" else "other"
        return {
            "address": address, "name": f"{team}-sol2", "pid": 123, "created_ms": 10,
            "labels": {"team": team, "role": "sol2"},
            "status": {"app": "codex", "state": "idle"}, "cwd": "", "title": "",
        }

    monkeypatch.setattr(collect_mod, "_run_hc", fake_run)
    monkeypatch.setattr(host, "_process_parents", lambda: {123: 0})
    binding_reads = []
    real_binding = host._hc_binding

    def binding_spy(raw, parents, msys=None):
        binding_reads.append(str(raw.get("address") or ""))
        return real_binding(raw, parents, msys)

    monkeypatch.setattr(host, "_hc_binding", binding_spy)
    workers = collect_mod.read_hc_workers(trusted_team="dev")
    by_team = {row["team"]: row for row in workers}
    assert by_team["dev"].get("session_id") == "own"
    assert by_team["other"].get("session_id") is None
    assert binding_reads == ["t-own"]


def test_board_launch_carries_only_the_verified_owner_team(monkeypatch):
    own = member("dev", "sol2", "own")
    install_adapter(monkeypatch, FakeAdapter(own, [own]))
    starts = []
    probes = iter([False, True])
    from hx import board as board_mod
    url, started = board_mod.ensure_server(
        4190, start=starts.append, probe=lambda _url: next(probes), sleep=lambda _seconds: None)
    assert started is True
    assert url.endswith(":4190/")
    command = starts[0]
    assert "--trusted-team" in command
    assert command[command.index("--trusted-team") + 1] == "dev"

    install_adapter(monkeypatch, FakeAdapter(None, []))
    starts.clear()
    probes = iter([False, True])
    board_mod.ensure_server(4190, start=starts.append, probe=lambda _url: next(probes), sleep=lambda _seconds: None)
    assert "--trusted-team" not in starts[0]


def test_normal_board_adapter_end_to_end_uses_only_trusted_team_evidence(tmp_path, monkeypatch):
    state = tmp_path / "state"
    bindings = state / "hc-bindings"
    bindings.mkdir(parents=True)
    monkeypatch.setenv("HX_STATE_DIR", str(state))
    for address, session in (("t-own", "own"), ("t-foreign", "foreign")):
        (bindings / f"{address}.json").write_text(json.dumps({
            "v": 2, "terminal": address, "terminal_created_ms": 10,
            "provider": "codex", "provider_pid": 123, "session_id": session,
        }), encoding="utf-8")

    def fake_run(args, exe=None):
        if args[:2] == ["ls", "--json"]:
            return {"terminals": [{"address": "t-own"}, {"address": "t-foreign"}]}
        address = args[1]
        team = "dev" if address == "t-own" else "other"
        return {
            "address": address, "name": f"{team}-sol2", "pid": 123, "created_ms": 10,
            "labels": {"team": team, "role": "sol2"},
            "status": {"app": "codex", "state": "idle"}, "cwd": "", "title": "",
        }

    monkeypatch.setattr(collect_mod, "_run_hc", fake_run)
    monkeypatch.setattr(host, "_process_parents", lambda: {123: 0})
    monkeypatch.setattr(collect_mod.fly, "status", lambda *args, **kwargs: {"holder": None, "task": None, "unknown": False})
    codex_root = tmp_path / "codex"
    write_rollout(codex_root / "rollout-2026-12-19T00-00-00-own.jsonl", "own", 0, 1)
    write_rollout(codex_root / "rollout-2026-12-19T00-00-00-foreign.jsonl", "foreign", 0, 9)
    monkeypatch.setenv("HX_CODEX_SESSIONS_DIR", str(codex_root))
    board = collect_mod.collect(
        now=at(30), roots=[], adapter=JotariumAdapter.off(), trusted_team="dev")
    split = board["busy_split"]
    assert split["window"]["start"] == "2026-12-19T00:00:00+00:00"
    assert split["window"]["end"] == iso(at(30))
    assert split["seats"]["sol2"]["minutes"] == 1
    assert split["observed_minutes"] == 1
    assert split["coverage"]["status"] == "incomplete"
    rendered = json.dumps(split)
    assert "\"own\"" not in rendered
    assert "foreign" not in rendered


def test_normal_cli_function_reports_only_verified_team_minutes_in_either_order(tmp_path, monkeypatch):
    root = tmp_path / "codex"
    write_rollout(root / "rollout-2026-12-19T00-00-00-own.jsonl", "own", 0, 1)
    write_rollout(root / "rollout-2026-12-19T00-00-00-foreign.jsonl", "foreign", 0, 9)
    monkeypatch.setenv("HX_CODEX_SESSIONS_DIR", str(root))
    monkeypatch.setattr("hx.fly.status", lambda *args, **kwargs: {"holder": None, "unknown": False})
    own = member("dev", "sol2", "own")
    foreign = member("other", "sol2", "foreign")
    from hx import __main__ as cli
    import io
    from unittest import mock

    for members in ([own, foreign], [foreign, own]):
        install_adapter(monkeypatch, FakeAdapter(own, members))
        out = io.StringIO()
        with mock.patch("sys.stdout", out):
            assert cli.main(["split", "--json", "--as-of", iso(at(30)), "--timezone", "UTC"]) == 0
        payload = json.loads(out.getvalue())
        assert payload["seats"]["sol2"]["minutes"] == 1
        assert payload["observed_minutes"] == 1
        assert payload["coverage"]["status"] == "incomplete"
        assert "foreign" not in out.getvalue()
        assert "\"own\"" not in out.getvalue()
