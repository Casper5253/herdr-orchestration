from __future__ import annotations

import json
from pathlib import Path

import pytest

from hx import host, ocrun, usage

MODEL = "deepseek-v4.1-flash"
SUCCESS = json.dumps({
    "type": "step_finish",
    "sessionID": "ses_test",
    "part": {
        "reason": "stop",
        "tokens": {"total": 10, "input": 1, "output": 9, "reasoning": 0,
                   "cache": {"write": 0, "read": 0}},
        "cost": 0.0,
    },
})


def _member(name: str, status: str) -> dict:
    team, role = host._split_name(name)
    return {
        "name": name, "team": team, "role": role, "kind": "opencode",
        "status": status, "cwd": "", "address": "t1", "session_id": None,
        "session_reason": None, "focused": None, "turn": None, "created_ms": None,
    }


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    return repo


@pytest.fixture
def routing_log(tmp_path: Path) -> Path:
    return tmp_path / ".hx" / "routing.jsonl"


@pytest.fixture
def launch(monkeypatch: pytest.MonkeyPatch) -> list:
    calls: list = []

    def fake(cmd, cwd, timeout, env=None):
        calls.append(cmd)
        return 0, SUCCESS, "", False, True

    monkeypatch.setattr(ocrun, "execute", fake)
    return calls


def _last_entry(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8").strip().splitlines()[-1])


def _pane_list(monkeypatch: pytest.MonkeyPatch, members: list[dict]) -> None:
    monkeypatch.setenv("HX_HERDR_PREFIX", "dev")
    monkeypatch.setattr(usage, "live_members", lambda: members)


def test_an_idle_worker_pane_refuses_before_launch(
    monkeypatch: pytest.MonkeyPatch, repo: Path, routing_log: Path, launch: list,
) -> None:
    _pane_list(monkeypatch, [
        _member("dev-opencode", "idle"),
        _member("dev-codex", "working"),
        _member("dev-lead", "working"),
    ])

    result = ocrun.run("do the thing", MODEL, cwd=repo, routing_log=routing_log,
                       allow_preflight_risk=True)

    assert result["ok"] is False
    assert result["failure"]["kind"] == "pane-idle"
    reason = result["failure"]["reason"]
    assert "dev-opencode" in reason
    assert "hx say opencode" in reason
    assert "New brief: read" in reason
    assert result["pane_check"] == "refused"
    assert launch == []
    entry = _last_entry(routing_log)
    assert entry["failure"]["kind"] == "pane-idle"
    assert entry["pane_check"] == "refused"


def test_busy_worker_panes_allow_the_run(
    monkeypatch: pytest.MonkeyPatch, repo: Path, routing_log: Path, launch: list,
) -> None:
    _pane_list(monkeypatch, [
        _member("dev-opencode", "working"),
        _member("dev-codex", "blocked"),
        _member("dev-devin", "error"),
    ])

    result = ocrun.run("do the thing", MODEL, cwd=repo, routing_log=routing_log,
                       allow_preflight_risk=True)

    assert result["ok"] is True, result
    assert result["pane_check"] == "passed"
    assert len(launch) == 1
    assert _last_entry(routing_log)["pane_check"] == "passed"


def test_pane_unfit_with_a_reason_allows_and_records_it(
    monkeypatch: pytest.MonkeyPatch, repo: Path, routing_log: Path, launch: list,
) -> None:
    _pane_list(monkeypatch, [_member("dev-opencode", "idle")])

    result = ocrun.run("do the thing", MODEL, cwd=repo, routing_log=routing_log,
                       allow_preflight_risk=True,
                       pane_unfit="creator approved the headless run")

    assert result["ok"] is True, result
    assert result["pane_check"] == "bypassed"
    assert result["pane_unfit"] == "creator approved the headless run"
    entry = _last_entry(routing_log)
    assert entry["pane_check"] == "bypassed"
    assert entry["pane_unfit"] == "creator approved the headless run"


def test_an_empty_pane_unfit_reason_refuses(
    monkeypatch: pytest.MonkeyPatch, repo: Path, routing_log: Path, launch: list,
) -> None:
    _pane_list(monkeypatch, [_member("dev-opencode", "idle")])

    with pytest.raises(ValueError):
        ocrun.run("do the thing", MODEL, cwd=repo, routing_log=routing_log,
                  allow_preflight_risk=True, pane_unfit="   ")
    with pytest.raises(SystemExit):
        ocrun.main(["do the thing", "--model", MODEL, "--cwd", str(repo),
                    "--dry-run", "--pane-unfit", "   "])


def test_an_unreadable_pane_list_allows_and_logs_the_skip(
    monkeypatch: pytest.MonkeyPatch, repo: Path, routing_log: Path, launch: list,
) -> None:
    def unreadable():
        raise RuntimeError("hx is not running on a team host")

    monkeypatch.setattr(usage, "live_members", unreadable)

    result = ocrun.run("do the thing", MODEL, cwd=repo, routing_log=routing_log,
                       allow_preflight_risk=True)

    assert result["ok"] is True, result
    assert result["pane_check"] == "skipped"
    assert "team host" in result["pane_check_reason"]
    entry = _last_entry(routing_log)
    assert entry["pane_check"] == "skipped"
    assert "team host" in entry["pane_check_reason"]


def test_the_policy_switch_off_disables_the_check(
    monkeypatch: pytest.MonkeyPatch, repo: Path, routing_log: Path, launch: list,
) -> None:
    _pane_list(monkeypatch, [_member("dev-opencode", "idle")])
    policy = {**usage.load_policy(), "ocrun": {"require_idle_pane_check": False}}

    result = ocrun.run("do the thing", MODEL, cwd=repo, routing_log=routing_log,
                       allow_preflight_risk=True, policy=policy)

    assert result["ok"] is True, result
    assert result["pane_check"] == "disabled"


def test_a_dry_run_never_launches(
    monkeypatch: pytest.MonkeyPatch, repo: Path, routing_log: Path, launch: list,
) -> None:
    _pane_list(monkeypatch, [_member("dev-opencode", "idle")])

    refused = ocrun.run("do the thing", MODEL, cwd=repo, routing_log=routing_log,
                        allow_preflight_risk=True, dry_run=True)
    assert refused["failure"]["kind"] == "pane-idle"

    allowed = ocrun.run("do the thing", MODEL, cwd=repo, routing_log=routing_log,
                        allow_preflight_risk=True, dry_run=True,
                        pane_unfit="creator approved")
    assert allowed["ok"] is True
    assert allowed["dry_run"] is True
    assert allowed["pane_check"] == "bypassed"
    assert launch == []





def test_an_idle_review_pane_does_not_refuse_an_implementation_run(
    monkeypatch: pytest.MonkeyPatch, repo: Path, routing_log: Path, launch: list,
) -> None:
    _pane_list(monkeypatch, [
        _member("dev-opencode", "working"),
        _member("dev-codex", "idle"),
        _member("dev-devin", "working"),
    ])

    result = ocrun.run("do the thing", MODEL, cwd=repo, routing_log=routing_log,
                       allow_preflight_risk=True)

    assert (result.get("failure") or {}).get("kind") != "pane-idle"
    assert result["pane_check"] == "passed"
