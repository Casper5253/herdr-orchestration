from __future__ import annotations

import datetime as dt
import json
import os
import sqlite3
from pathlib import Path

import pytest

from hx import context, host, ocrun, opencode_db, reconcile, usage


SESSION = "ses_isolated0000000000000000"


def _evt(kind: str, part: dict) -> str:
    return json.dumps(
        {
            "type": kind,
            "timestamp": 1792114456705,
            "sessionID": SESSION,
            "part": {**part, "sessionID": SESSION, "type": kind},
        }
    )


SUCCESS_STREAM = "\n".join(
    [
        _evt("step_start", {"id": "prt_1", "messageID": "msg_1"}),
        _evt("text", {"text": "done", "messageID": "msg_1"}),
        _evt(
            "step_finish",
            {
                "reason": "stop",
                "messageID": "msg_1",
                "tokens": {"total": 20, "input": 5, "output": 15, "reasoning": 0, "cache": {"write": 0, "read": 0}},
                "cost": 0.001,
            },
        ),
    ]
)


def _fake_execute(stream: str, exit_code: int = 0, stderr: str = ""):
    def fake(cmd: list[str], cwd: Path, timeout: float, env: dict[str, str] | None = None):
        return exit_code, stream, stderr, False, True

    return fake


def _make_store_db(
    path: Path,
    session_id: str,
    *,
    cost: float = 1.0,
    model: str = "test-model",
    input_tokens: int = 100,
    cache_read: int = 0,
    created_ms: int = 1_792_114_456_000,
    user_text: str | None = None,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE session (id TEXT PRIMARY KEY, time_created INTEGER, time_updated INTEGER)")
        conn.execute("CREATE TABLE message (id TEXT, session_id TEXT, time_created INTEGER, time_updated INTEGER, data TEXT)")
        conn.execute("CREATE TABLE part (message_id TEXT, session_id TEXT, time_created INTEGER, data TEXT)")
        conn.execute("INSERT INTO session VALUES (?, ?, ?)", (session_id, created_ms, created_ms))
        assistant = {
            "role": "assistant",
            "modelID": model,
            "cost": cost,
            "tokens": {"input": input_tokens, "cache": {"read": cache_read}},
            "time": {"created": created_ms},
        }
        conn.execute(
            "INSERT INTO message VALUES (?, ?, ?, ?, ?)",
            (f"msg-assistant-{session_id}", session_id, created_ms, created_ms, json.dumps(assistant)),
        )
        if user_text is not None:
            conn.execute(
                "INSERT INTO message VALUES (?, ?, ?, ?, ?)",
                (f"msg-user-{session_id}", session_id, created_ms - 1, created_ms - 1, json.dumps({"role": "user"})),
            )
            conn.execute(
                "INSERT INTO part VALUES (?, ?, ?, ?)",
                (
                    f"msg-user-{session_id}",
                    session_id,
                    created_ms - 1,
                    json.dumps({"type": "text", "text": user_text}),
                ),
            )


def test_isolated_db_path_is_stable_per_run_and_scoped_by_worktree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    state = tmp_path / "state"
    monkeypatch.setenv("HX_STATE_DIR", str(state))
    first_root = tmp_path / "worktree-one"
    second_root = tmp_path / "worktree-two"
    first_root.mkdir()
    second_root.mkdir()

    first = opencode_db.db_path_for(first_root, "same-run")
    repeated = opencode_db.db_path_for(first_root, "same-run")
    second = opencode_db.db_path_for(second_root, "same-run")

    assert first == repeated
    assert first != second
    assert first.is_relative_to(state / "opencode-ocrun")
    assert first.name == "opencode.db"


def test_seat_paths_are_stable_and_distinct_while_the_flying_seat_stays_shared(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = tmp_path / "state"
    monkeypatch.setenv("HX_STATE_DIR", str(state))
    shared = tmp_path / "shared" / "opencode.db"
    cwd = tmp_path / "repo"
    cwd.mkdir()

    one = opencode_db.seat_db_path("opencode1", shared)
    two = opencode_db.seat_db_path("opencode2", shared)
    assert one == opencode_db.seat_db_path("opencode1", shared)
    assert one != two
    assert one.is_relative_to(state / "opencode-ocrun" / "seats")
    assert opencode_db.seat_db_path("opencode", shared) == shared
    assert opencode_db.begin_seat_store("opencode", cwd=cwd, shared_path=shared) is None
    off = {"ocrun": {"opencode_isolated_db": False}}
    assert opencode_db.seat_db_path("opencode1", shared, policy=off) == shared
    assert opencode_db.begin_seat_store("opencode1", cwd=cwd, shared_path=shared, policy=off) is None

    record = opencode_db.begin_seat_store("opencode1", cwd=cwd, shared_path=shared)
    assert record is not None
    _make_store_db(one, "ses_seat_one", cost=2.0, input_tokens=100)
    _make_store_db(shared, "ses_flying", cost=1.0, input_tokens=900)
    assert opencode_db.session_db_paths("ses_seat_one", shared) == [one]

    monkeypatch.setenv("HX_OPENCODE_DB", str(shared))
    monkeypatch.setattr(usage.opencode_go, "fetch_usage", lambda path: None)
    policy = {
        "active_plan": "go",
        "opencode_pool": {"go": {"5h": 12, "7d": 30, "30d": 100}},
        "ladders": {},
        "thresholds": {"pool_soft_limit": 0.85},
    }
    now = dt.datetime.fromtimestamp(1_792_114_456, dt.timezone.utc)
    assert usage.opencode_usage(policy, now=now)["pool"]["windows"]["5h"]["spend"] == pytest.approx(3.0)
    agent = host.member({"agent": "opencode", "agent_session": {"value": "ses_seat_one"}})
    agent["role"] = "opencode1"
    assert context.telemetry(agent, {"context_limits": {"test-model": 1000}})["utilisation"] == pytest.approx(0.1)
    assert context.telemetry(agent, off)["utilisation"] is None
    assert not opencode_db.isolated_enabled({"ocrun": {"opencode_isolated_db": False}})


def test_fresh_run_never_claims_an_existing_persistent_store(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    old_db = opencode_db.db_path_for(repo, "same-run")
    opencode_db.begin_store(old_db, cwd=repo, run_title="same-run", sender="old-run")
    _make_store_db(old_db, "ses_old")
    # The historic database remains after the transient run directory is absent.
    first = ocrun._claim_run_dir(repo, "same-run", isolated_db=True)
    second = ocrun._claim_run_dir(repo, "same-run", isolated_db=True)
    assert first.name == "same-run-2"
    assert second.name == "same-run-3"
    assert opencode_db.session_db_paths("ses_old", tmp_path / "shared.db") == [old_db]


def test_session_lookup_sees_committed_rows_in_active_seat_wal(tmp_path: Path) -> None:
    shared = tmp_path / "shared.db"
    record = opencode_db.begin_seat_store("opencode1", cwd=tmp_path, shared_path=shared)
    db = Path(record["db_path"])
    writer = sqlite3.connect(db)
    try:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("CREATE TABLE session (id TEXT PRIMARY KEY)")
        writer.commit()
        writer.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        writer.execute("INSERT INTO session VALUES ('ses_pending_checkpoint')")
        writer.commit()
        assert opencode_db.session_db_paths("ses_pending_checkpoint", shared) == [db]
    finally:
        writer.close()


def test_visible_lock_without_session_is_reported_as_database_lock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ocrun, "find_session_by_title", lambda *args, **kwargs: None)
    result = ocrun._finish_opencode_visible({}, tmp_path, tmp_path, 1, False, 1.0, "opencode", "locked", database_lock=True)
    assert result["failure"]["kind"] == "database-lock"


def test_store_metadata_is_durable_and_enumerated_without_a_registry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    state = tmp_path / "state"
    monkeypatch.setenv("HX_STATE_DIR", str(state))
    cwd = tmp_path / "repo"
    cwd.mkdir()
    db_path = opencode_db.db_path_for(cwd, "run-one")
    record = opencode_db.begin_store(db_path, cwd=cwd, run_title="run-one", sender="ocrun-opencode-run-one")
    _make_store_db(db_path, "ses_one")
    completed = opencode_db.complete_store(record, {"ok": True, "session_id": "ses_one", "failure": None, "exit_code": 0})

    again = opencode_db.begin_store(db_path, cwd=cwd, run_title="run-one", sender="ocrun-opencode-run-one")
    assert again["created_at"] == record["created_at"]

    records = opencode_db.isolated_store_records()
    assert [item["db_path"] for item in records] == [str(db_path)]
    assert records[0]["session_id"] == "ses_one"
    assert completed["bytes"]["db"] > 0
    assert completed["bytes"]["total"] >= completed["bytes"]["db"]
    assert db_path in opencode_db.isolated_db_paths()


def test_usage_merges_shared_and_isolated_dbs_but_explicit_db_stays_single(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = tmp_path / "state"
    monkeypatch.setenv("HX_STATE_DIR", str(state))
    shared = tmp_path / "shared" / "opencode.db"
    _make_store_db(shared, "ses_shared", cost=1.0, model="shared-model")
    cwd = tmp_path / "repo"
    cwd.mkdir()
    isolated = opencode_db.db_path_for(cwd, "run-usage")
    opencode_db.begin_store(isolated, cwd=cwd, run_title="run-usage", sender="ocrun-opencode-run-usage")
    _make_store_db(isolated, "ses_isolated_usage", cost=2.0, model="isolated-model")
    monkeypatch.setenv("HX_OPENCODE_DB", str(shared))
    monkeypatch.delenv("HX_OPENCODE_AUTH", raising=False)
    auth_paths: list[Path] = []
    monkeypatch.setattr(usage.opencode_go, "fetch_usage", lambda path: auth_paths.append(path) or None)
    policy = {
        "active_plan": "go",
        "opencode_pool": {"go": {"5h": 12, "7d": 30, "30d": 100}},
        "ladders": {},
        "thresholds": {"pool_soft_limit": 0.85},
    }
    now = dt.datetime.fromtimestamp(1_792_114_456, dt.timezone.utc)

    merged = usage.opencode_usage(policy, now=now)
    assert merged["pool"]["windows"]["5h"]["spend"] == pytest.approx(3.0)
    assert merged["models"]["shared-model"]["windows"]["5h"]["spend"] == pytest.approx(1.0)
    assert merged["models"]["isolated-model"]["windows"]["5h"]["spend"] == pytest.approx(2.0)
    assert Path(merged["db_path"]) == shared
    assert [Path(item) for item in merged["db_paths"]] == [shared, isolated]
    assert auth_paths == [shared.with_name("auth.json")]

    explicit = usage.opencode_usage(policy, db_path=shared, now=now)
    assert explicit["pool"]["windows"]["5h"]["spend"] == pytest.approx(1.0)
    assert "isolated-model" not in explicit["models"]


def test_context_telemetry_reads_the_isolated_db_bound_to_the_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = tmp_path / "state"
    monkeypatch.setenv("HX_STATE_DIR", str(state))
    shared = tmp_path / "shared" / "opencode.db"
    _make_store_db(shared, "ses_pane", input_tokens=900, cache_read=0)
    cwd = tmp_path / "repo"
    cwd.mkdir()
    isolated = opencode_db.db_path_for(cwd, "run-context")
    opencode_db.begin_store(isolated, cwd=cwd, run_title="run-context", sender="ocrun-opencode-run-context")
    _make_store_db(isolated, "ses_one_off", input_tokens=100, cache_read=200)
    monkeypatch.setenv("HX_OPENCODE_DB", str(shared))
    agent = host.member({"agent": "opencode", "agent_session": {"value": "ses_one_off"}})

    assert context.telemetry(agent, {"context_limits": {"test-model": 1000}})["utilisation"] == pytest.approx(0.3)


def test_reconcile_loads_shared_and_isolated_opencode_logs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    state = tmp_path / "state"
    monkeypatch.setenv("HX_STATE_DIR", str(state))
    shared = tmp_path / "shared" / "opencode.db"
    _make_store_db(shared, "ses_pane", user_text="pane brief")
    cwd = tmp_path / "repo"
    cwd.mkdir()
    isolated = opencode_db.db_path_for(cwd, "run-reconcile")
    opencode_db.begin_store(isolated, cwd=cwd, run_title="run-reconcile", sender="ocrun-opencode-run-reconcile")
    _make_store_db(isolated, "ses_reconcile", user_text="isolated brief")
    monkeypatch.setenv("HX_OPENCODE_DB", str(shared))

    logs = reconcile.load_logs(reconcile.default_roots())
    by_session = {log.session_id: log for log in logs if log.family == "opencode"}

    assert "ses_pane" in by_session
    assert "ses_reconcile" in by_session
    assert by_session["ses_reconcile"].entries[0].text == "isolated brief"
    assert str(isolated) in by_session["ses_reconcile"].path


def test_headless_opencode_run_uses_durable_isolated_db_env_and_metadata(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    captured: dict[str, str] = {}

    def fake_execute(cmd: list[str], cwd: Path, timeout: float, env: dict[str, str] | None = None):
        assert env is not None
        captured.update(env)
        db = Path(env["OPENCODE_DB"])
        _make_store_db(db, SESSION)
        return 0, SUCCESS_STREAM, "", False, True

    monkeypatch.setattr(ocrun, "execute", fake_execute)
    result = ocrun.run(
        "x",
        "glm-5.3-flash",
        cwd=repo,
        title="iso headless",
        routing_log=tmp_path / "routing.jsonl",
        policy={"ocrun": {"require_idle_pane_check": False}},
    )

    assert result["ok"] is True, result["failure"]
    db_path = Path(captured["OPENCODE_DB"])
    assert result["opencode_db"] == str(db_path)
    assert db_path == opencode_db.db_path_for(repo, Path(result["run_dir"]).name)
    assert db_path.is_relative_to(Path(os.environ["HX_STATE_DIR"]) / "opencode-ocrun")
    record_path = Path(result["opencode_db_record"])
    record = json.loads(record_path.read_text(encoding="utf-8"))
    assert record["db_path"] == str(db_path)
    assert record["session_id"] == SESSION
    assert record["run_title"] == Path(result["run_dir"]).name
    assert record["result"]["ok"] is True
    assert record["bytes"]["db"] > 0
    outcome = json.loads((tmp_path / "routing.jsonl").read_text(encoding="utf-8").strip().splitlines()[-1])
    assert outcome["opencode_db"] == str(db_path)


def test_policy_off_preserves_the_shared_db_environment_exactly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    captured: dict[str, str] = {}

    def fake_execute(cmd: list[str], cwd: Path, timeout: float, env: dict[str, str] | None = None):
        assert env is not None
        captured.update(env)
        return 0, SUCCESS_STREAM, "", False, True

    monkeypatch.setattr(ocrun, "execute", fake_execute)
    result = ocrun.run(
        "x",
        "glm-5.3-flash",
        cwd=repo,
        title="shared headless",
        routing_log=tmp_path / "routing.jsonl",
        policy={"ocrun": {"require_idle_pane_check": False, "opencode_isolated_db": False}},
    )

    assert result["ok"] is True, result["failure"]
    assert "OPENCODE_DB" not in captured
    assert "opencode_db" not in result
    assert opencode_db.isolated_store_records() == []


def test_database_lock_in_structured_error_is_named_not_exit_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    stream = json.dumps(
        {
            "type": "error",
            "sessionID": SESSION,
            "part": {"error": {"name": "SQLiteError", "data": {"message": "database is locked,updateMessage"}}},
        }
    )
    monkeypatch.setattr(ocrun, "execute", _fake_execute(stream, 1))
    result = ocrun.run(
        "x",
        "glm-5.3-flash",
        cwd=repo,
        routing_log=tmp_path / "routing.jsonl",
        policy={"ocrun": {"require_idle_pane_check": False, "opencode_isolated_db": False}},
    )

    assert result["ok"] is False
    assert result["failure"]["kind"] == "database-lock"
    assert "database is locked" in result["failure"]["reason"]


def test_database_lock_in_process_log_is_named_not_exit_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.setattr(
        ocrun,
        "execute",
        _fake_execute(SUCCESS_STREAM, 1, stderr="Error: database is locked,updatePart"),
    )
    result = ocrun.run(
        "x",
        "glm-5.3-flash",
        cwd=repo,
        routing_log=tmp_path / "routing.jsonl",
        policy={"ocrun": {"require_idle_pane_check": False, "opencode_isolated_db": False}},
    )

    assert result["ok"] is False
    assert result["failure"]["kind"] == "database-lock"
    assert "updatePart" in result["failure"]["reason"]


def test_visible_opencode_run_and_queries_use_the_same_isolated_db(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    launched: list[Path] = []
    calls: list[tuple[list[str], dict[str, str] | None]] = []
    monkeypatch.setattr(ocrun, "launch_visible", lambda script: launched.append(script) or True)

    def fake_wait(done: Path, timeout: float) -> bool:
        done.parent.joinpath(ocrun.VISIBLE_DONE_FILE).write_text('{"exit_code": 0}', encoding="utf-8")
        return True

    def fake_run(argv: list[str], **kwargs: object):
        calls.append((list(argv), kwargs.get("env")))

        class Result:
            returncode = 0

            def __init__(self) -> None:
                if argv[:2] == ["opencode", "session"]:
                    payload = json.dumps([{"id": SESSION, "title": "vis-isolated", "updated": 1}])
                else:
                    payload = json.dumps(
                        {
                            "info": {"id": SESSION},
                            "messages": [
                                {
                                    "info": {},
                                    "parts": [
                                        {"type": "text", "text": "done", "sessionID": SESSION},
                                        {
                                            "type": "step-finish",
                                            "sessionID": SESSION,
                                            "reason": "stop",
                                            "tokens": {"total": 2, "input": 1, "output": 1, "reasoning": 0, "cache": {"read": 0, "write": 0}},
                                            "cost": 0.000001,
                                        },
                                    ],
                                }
                            ],
                        }
                    )
                self.stdout = payload.encode("utf-8")

        return Result()

    monkeypatch.setattr(ocrun, "wait_for_done", fake_wait)
    monkeypatch.setattr(ocrun.spawn, "run", fake_run)
    result = ocrun.run(
        "x",
        "glm-5.3-flash",
        cwd=tmp_path,
        timeout=5.0,
        title="vis isolated",
        routing_log=tmp_path / "routing.jsonl",
        mode="visible",
        policy={"ocrun": {"require_idle_pane_check": False}},
    )

    assert result["ok"] is True, result["failure"]
    db_path = result["opencode_db"]
    script = launched[0].read_text(encoding="utf-8")
    assert "$env:OPENCODE_DB" in script
    assert db_path in script
    envs = [env for argv, env in calls if argv[:2] in (["opencode", "session"], ["opencode", "export"])]
    assert len(envs) == 2
    assert all(env is not None and env.get("OPENCODE_DB") == db_path for env in envs)


def test_a_builder_pane_gets_its_own_registered_database(tmp_path, monkeypatch, capsys):
    from hx import __main__ as cli

    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("HX_OPENCODE_DB", str(tmp_path / "shared.db"))
    monkeypatch.chdir(tmp_path)
    paths = {}
    for seat in ("opencode1", "opencode2", "opencode1"):
        assert cli.main(["opencode-db", seat]) == 0
        path = capsys.readouterr().out.strip()
        assert paths.setdefault(seat, path) == path
    assert len(set(paths.values())) == 2 and str(tmp_path / "shared.db") not in paths.values()
    assert {row["seat"] for row in opencode_db.isolated_store_records()} == {"opencode1", "opencode2"}


@pytest.mark.parametrize("seat", ["opencode", "devin1", "nobody"])
def test_only_opencode_builder_panes_get_one(seat, tmp_path, monkeypatch):
    from hx import __main__ as cli

    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path / "state"))
    assert cli.main(["opencode-db", seat]) != 0
    assert not (tmp_path / "state").exists()
