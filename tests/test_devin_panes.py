
from __future__ import annotations

import datetime
import json
from pathlib import Path

import pytest

from hx import devin, host
from hx import route as route_pkg
from hx import usage as hx_usage
from hx.route import route

MODEL = "swe-2-1-xhigh"
ENDS_AT = "2026-12-10T10:00:00Z"
NOW = datetime.datetime(2026, 11, 1, tzinfo=datetime.timezone.utc)
REAL_LIVE_MEMBERS = hx_usage.live_members


@pytest.fixture(autouse=True)
def fixed_route_clock(monkeypatch):
    monkeypatch.setattr(route_pkg, "_now", lambda: NOW)


@pytest.fixture(autouse=True)
def synthetic_herdr_agents(monkeypatch):
    monkeypatch.setattr(hx_usage, "live_members", lambda: [])
    monkeypatch.setattr(devin, "pane_model", lambda name, reader=None: None)
    # Reuse gates on the live launch preflight, which shells out in production.
    monkeypatch.setattr(devin, "preflight", lambda policy, model, **kwargs: None)


def _policy(tmp_path: Path, **overrides) -> dict:
    bin_path = tmp_path / "devin.exe"
    bin_path.write_text("dummy", encoding="utf-8")
    config = tmp_path / "worker.config.json"
    config.write_text("{}", encoding="utf-8")
    conf = {
        "enabled": True,
        "bin": str(bin_path),
        "worker_config": str(config),
        "kinds": list(devin.DEFAULT_KINDS),
        "models": dict(devin.DEFAULT_MODELS),
        "allowed_models": ["swe-2-1-xhigh", "swe-2-1-max"],
        "permission_mode": "accept-edits",
        "max_concurrent": 2,
        "promo": {"ends_at": ENDS_AT},
    }
    conf.update(overrides)
    return {"devin": conf}


def _pane(name: str | None, status: str = "idle", agent: str = "devin") -> dict:
    return host.member({"agent": agent, "agent_status": status, "cwd": "C:\\work", "name": name or ""})




def test_live_sessions_lists_devin_agents_any_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path))
    agents = [
        _pane("dev-devin", status="working"),
        _pane(None),
        _pane("dev-claude", agent="claude"),
        _pane("dev-codex", agent="codex"),
    ]
    status = devin.usage(_policy(tmp_path), now=NOW, agents=agents)
    assert status["live_sessions"] == [
        {"name": "dev-devin", "status": "working", "cwd": "C:\\work", "model": None},
        {"name": None, "status": "idle", "cwd": "C:\\work", "model": None},
    ]
    assert status["active_runs"] == 0


def test_live_sessions_empty_when_agents_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path))
    status = devin.usage(_policy(tmp_path), now=NOW)
    assert status["live_sessions"] == []


def test_live_sessions_fill_the_cap_and_make_usage_busy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path))
    status = devin.usage(
        _policy(tmp_path), now=NOW, agents=[_pane("dev-devin"), _pane(None)]
    )
    assert status["status"] == "busy"
    assert status["active_runs"] == 0
    assert "2/2" in status["reason"]


def test_live_sessions_and_run_slots_share_the_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path))
    slot = devin.acquire_slot(2, 600.0, {"id": "run-a"}, now=NOW)
    assert slot is not None
    status = devin.usage(_policy(tmp_path), now=NOW, agents=[_pane("dev-devin")])
    assert status["status"] == "busy"
    assert status["active_runs"] == 1
    assert len(status["live_sessions"]) == 1


def test_acquire_slot_refuses_when_live_sessions_fill_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path))
    monkeypatch.setattr(hx_usage, "live_members", lambda: [_pane("dev-devin", "working"), _pane(None)])
    devin.mark_live_sessions(
        [{"name": "dev-devin", "status": "working", "cwd": None},
         {"name": None, "status": "idle", "cwd": None}],
        now=NOW,
    )
    info = devin.new_slot_info(tmp_path, "run-a", MODEL)
    assert devin.acquire_slot(2, 60.0, info, now=NOW) is None
    assert devin.acquire_slot(3, 60.0, info, now=NOW) is not None


def test_recorded_live_sessions_expire(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path))
    devin.mark_live_sessions(
        [{"name": "dev-devin", "status": "idle", "cwd": None}], now=NOW
    )
    later = NOW + datetime.timedelta(seconds=devin.LIVE_SESSIONS_TTL_S + 1)
    def unavailable():
        raise OSError("Herdr unavailable")
    monkeypatch.setattr(hx_usage, "live_members", unavailable)
    assert devin.acquire_slot(1, 60.0, {"id": "a"}, now=later) is None
    status = devin.usage(_policy(tmp_path), now=later)
    assert status["live_sessions"] is None
    assert status["status"] == "busy"




def test_usage_snapshot_shares_one_agent_list_and_marks_sessions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("HX_OPENCODE_DB", str(tmp_path / "no.db"))
    monkeypatch.setenv("HX_CODEX_SESSIONS_DIR", str(tmp_path / "no-sessions"))
    monkeypatch.setenv("HX_CLAUDE_STATUS", str(tmp_path / "no-status.json"))
    agents = [
        _pane("dev-devin", status="working"),
        _pane(None),
        _pane("dev-claude", agent="claude"),
    ]
    calls = []

    def fake_list() -> list:
        calls.append(1)
        return agents

    monkeypatch.setattr("hx.usage.live_members", fake_list)
    policy = _policy(tmp_path)
    policy["team_prefix"] = "dev-"
    snapshot = hx_usage.usage_snapshot(policy=policy, now=NOW)

    assert calls == [1]
    assert snapshot["devin"]["live_sessions"] == [
        {"name": "dev-devin", "status": "working", "cwd": "C:\\work", "model": None},
        {"name": None, "status": "idle", "cwd": "C:\\work", "model": None},
    ]
    assert [a["name"] for a in snapshot["agents"]["agents"]] == ["dev-devin", "dev-claude"]
    assert devin.usage(policy, now=NOW)["status"] == "busy"
    assert devin.acquire_slot(2, 60.0, {"id": "a"}, now=NOW) is None




@pytest.fixture
def route_policy() -> dict:
    return {
        "team_prefix": "dev-",
        "ladders": {
            "economy": ["deepseek-v4.1-flash", "mimo-v2.6-flash"],
            "default": ["minimax-m3", "qwen3.7-plus"],
            "strong": ["kimi-k2.7-code"],
        },
        "thresholds": {"pool_soft_limit": 0.85, "stale_seconds": 3600},
        "max_attempts": 3,
        "codex": {"economy_model": "gpt-6-luna", "strong_model": "gpt-6.1-sol"},
        "effort_by_kind": {"feature": "medium", "routine": "low", "debug": "medium"},
        "default_effort": "medium",
        "routing_order": ["devin", "opencode"],
        "devin": {
            "enabled": True,
            "kinds": ["routine", "investigate", "feature", "debug", "refactor", "test"],
            "models": {
                "low": "swe-2-1-xhigh",
                "medium": "swe-2-1-xhigh",
                "high": "swe-2-1-xhigh",
                "max": "swe-2-1-max",
            },
            "allowed_models": ["swe-2-1-xhigh", "swe-2-1-max"],
            "promo": {"ends_at": ENDS_AT},
        },
    }


def _route_usage(live_sessions: list | None = None, status: str = "available") -> dict:
    return {
        "opencode": {
            "tag": "estimated",
            "sample_age_seconds": 0,
            "pool": {"windows": {
                "5h": {"utilisation": 0.1},
                "7d": {"utilisation": 0.1},
                "30d": {"utilisation": 0.1},
            }},
            "models": {},
        },
        "codex": {"tag": "measured", "sample_age_seconds": 0, "rate_limits": {}},
        "claude": {"tag": "measured", "sample_age_seconds": 0, "rate_limits": {}},
        "devin": {
            "status": status,
            "promo": {"ends_at": ENDS_AT},
            "live_sessions": live_sessions or [],
        },
        "agents": {"prefix": "dev-"},
    }


def _task(**overrides) -> dict:
    task = {
        "kind": "feature",
        "risk": "low",
        "size": "small",
        "attempt": 1,
        "last_failure": "none",
        "parallel": False,
        "prev": None,
        "persistent": None,
        "iterative": None,
    }
    task.update(overrides)
    return task


IDLE_DEVIN = [{"name": "dev-devin", "status": "idle", "cwd": "C:\\work", "model": MODEL}]


def test_r1_admission_refreshes_expired_pane_cache(tmp_path, monkeypatch):
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path))
    monkeypatch.setattr(hx_usage, "live_members", lambda: [_pane("dev-devin", "working")])
    devin.mark_live_sessions(devin.live_sessions([_pane("dev-devin")]), now=NOW)
    later = NOW + datetime.timedelta(seconds=devin.LIVE_SESSIONS_TTL_S + 1)
    assert devin.acquire_slot(1, 60, {"id": "r1"}, now=later) is None


def test_r1_full_cap_reuses_existing_pane(tmp_path, monkeypatch, route_policy):
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path))
    monkeypatch.setattr(devin, "pane_model", lambda name, reader=None: MODEL)
    block = devin.usage(_policy(tmp_path, max_concurrent=1), now=NOW,
                        agents=[_pane("dev-devin")])
    snapshot = _route_usage()
    snapshot["devin"] = block
    decision = route(_task(iterative=True), snapshot, route_policy)
    assert decision["method"] == "persistent-devin"
    assert decision["agent"] == "dev-devin"


def test_r1_done_pane_is_reusable(route_policy):
    decision = route(_task(iterative=True), _route_usage([
        {"name": "dev-devin", "status": "done", "model": MODEL}]), route_policy)
    assert decision["method"] == "persistent-devin"
    assert decision["agent"] == "dev-devin"


@pytest.mark.parametrize("model", ["swe-2-high", "swe-2-1-xhigh-lightning"])
def test_idle_pane_on_a_non_allowed_model_is_not_reused(route_policy, model):
    sessions = [{"name": "dev-devin", "status": "idle", "model": model}]
    decision = route(_task(iterative=True), _route_usage(sessions), route_policy)
    assert decision["worker"] == "devin"
    assert decision["method"] == "ocrun-devin"
    assert "agent" not in decision
    assert decision["model"] == "swe-2-1-xhigh"


def test_idle_pane_with_unknown_model_is_not_reused(route_policy):
    """An unreadable footer model could be any id, so it is never reused."""
    sessions = [{"name": "dev-devin", "status": "idle", "model": None}]
    decision = route(_task(iterative=True), _route_usage(sessions), route_policy)
    assert decision["method"] == "ocrun-devin"
    assert "agent" not in decision


def test_idle_pane_reuse_asks_the_live_free_preflight(route_policy, monkeypatch):
    """Allowlisted is not enough: reuse runs the same launch preflight for the pane model."""
    asked = []

    def paid(policy, model, **kwargs):
        asked.append(model)
        return {"kind": "policy", "reason": f"{model} cost_tier is 'High cost', not 'Free'"}

    monkeypatch.setattr(devin, "preflight", paid)
    sessions = [{"name": "dev-devin", "status": "idle", "model": MODEL}]
    decision = route(_task(iterative=True), _route_usage(sessions), route_policy)
    assert asked == [MODEL]
    assert decision["worker"] == "devin"
    assert decision["method"] == "ocrun-devin"
    assert "agent" not in decision


def test_idle_pane_reuse_when_the_live_preflight_passes(route_policy, monkeypatch):
    asked = []
    monkeypatch.setattr(
        devin, "preflight", lambda policy, model, **kwargs: asked.append(model))
    sessions = [{"name": "dev-devin", "status": "idle", "model": MODEL}]
    decision = route(_task(iterative=True), _route_usage(sessions), route_policy)
    assert asked == [MODEL]
    assert decision["method"] == "persistent-devin"
    assert decision["agent"] == "dev-devin"


@pytest.mark.parametrize("pane_model,method", [
    (MODEL, "ocrun-devin"),
    ("swe-2-1-max", "persistent-devin"),
])
def test_max_input_retry_reuses_only_a_max_pane(route_policy, pane_model, method):
    previous = {"worker": "devin", "model": "swe-2-1-max", "effort": "high",
                "method": "ocrun-devin"}
    sessions = [{**IDLE_DEVIN[0], "model": pane_model}]
    task = _task(attempt=2, iterative=True, last_failure="missing-context", prev=previous)
    decision = route(task, _route_usage(sessions), route_policy)
    assert decision["model"] == "swe-2-1-max"
    assert decision["effort"] == "max"
    assert decision["method"] == method
    assert decision.get("agent") == ("dev-devin" if method == "persistent-devin" else None)


def test_r1_input_repair_keeps_persistent_pane(route_policy):
    previous = {"worker": "devin", "model": MODEL, "effort": "medium",
                "method": "persistent-devin", "agent": "dev-devin"}
    decision = route(_task(iterative=True, last_failure="missing-context", prev=previous),
                     _route_usage(IDLE_DEVIN), route_policy)
    assert decision["method"] == "persistent-devin"
    assert decision["agent"] == "dev-devin"


@pytest.mark.parametrize("document", [{}, {"result": {}}, {"result": {"agents": "unknown"}}])
def test_admission_refuses_malformed_agent_list(tmp_path, monkeypatch, document):
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path))
    monkeypatch.setattr(hx_usage, "live_members", REAL_LIVE_MEMBERS)
    payload = json.dumps(document).encode("utf-8")
    monkeypatch.setattr(host.subprocess, "check_output", lambda *args, **kwargs: payload)

    assert devin.acquire_slot(1, 60, {"id": "unknown"}, now=NOW) is None
    assert devin.usage(_policy(tmp_path), now=NOW)["status"] == "busy"


def test_unresolved_provider_kind_refuses_devin_admission(tmp_path, monkeypatch):
    """An unknown provider kind could be Devin, so the live count is unknown."""
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path))
    unresolved = host.member({"name": "dev-devin", "pane_id": "p", "agent_status": "idle"})
    assert unresolved["kind"] == "unknown"
    monkeypatch.setattr(hx_usage, "live_members", lambda: [unresolved])

    assert devin._read_live_sessions() is None
    status = devin.usage(_policy(tmp_path), now=NOW, agents=[unresolved])
    assert status["status"] == "busy"
    assert status["live_sessions"] is None

    def forbidden():
        raise RuntimeError("passed admission guard")

    monkeypatch.setattr(devin, "slots_dir", forbidden)
    assert devin.acquire_slot(1, 60, {"id": "probe"}, now=NOW) is None


def test_failed_snapshot_reads_herdr_once_and_refuses_admission(tmp_path, monkeypatch):
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path))
    calls = []

    def unavailable():
        calls.append(1)
        raise OSError("Herdr unavailable")

    monkeypatch.setattr(hx_usage, "live_members", unavailable)
    for provider in ("opencode_usage", "codex_usage", "claude_usage"):
        monkeypatch.setattr(hx_usage, provider, lambda *a, **kw: {})
    snapshot = hx_usage.usage_snapshot(_policy(tmp_path), now=NOW)
    assert calls == [1]
    assert snapshot["devin"]["status"] == "busy"
    assert snapshot["devin"]["reuse_available"] is False
    assert snapshot["agents"]["tag"] == "unknown"


@pytest.mark.parametrize("guard", ["disabled", "expired", "quota", "model"])
def test_pane_reuse_obeys_pool_guards(tmp_path, monkeypatch, route_policy, guard):
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path))
    policy = _policy(tmp_path, max_concurrent=1)
    if guard == "disabled":
        policy["devin"]["enabled"] = False
    elif guard == "expired":
        policy["devin"]["promo"] = {"ends_at": "2020-01-01T00:00:00Z"}
    elif guard == "model":
        policy["devin"]["allowed_models"] = ["swe-2-1-max"]
    else:
        devin.record_error({"kind": "quota", "reason": "429"}, MODEL, now=NOW)
    snapshot = _route_usage()
    snapshot["devin"] = devin.usage(policy, now=NOW, agents=[_pane("dev-devin")])
    assert snapshot["devin"]["reuse_available"] is False
    assert route(_task(iterative=True), snapshot, route_policy)["worker"] == "opencode"


def test_iterative_task_routes_persistent_devin(route_policy: dict) -> None:
    result = route(_task(iterative=True), _route_usage(IDLE_DEVIN), route_policy)
    assert result["worker"] == "devin"
    assert result["method"] == "persistent-devin"
    assert result["agent"] == "dev-devin"
    assert result["model"] == "swe-2-1-xhigh"
    assert result["effort"] == "medium"
    assert "pool:devin" in result["stages"]


def test_non_iterative_task_keeps_ocrun_devin(route_policy: dict) -> None:
    result = route(_task(), _route_usage(IDLE_DEVIN), route_policy)
    assert result["worker"] == "devin"
    assert result["method"] == "ocrun-devin"
    assert "agent" not in result


def test_persistent_block_describing_the_pane_routes_persistent(route_policy: dict) -> None:
    persistent = {"name": "dev-devin", "status": "idle"}
    result = route(_task(persistent=persistent), _route_usage(IDLE_DEVIN), route_policy)
    assert result["method"] == "persistent-devin"
    assert result["agent"] == "dev-devin"


def test_parallel_never_routes_persistent_devin(route_policy: dict) -> None:
    result = route(
        _task(iterative=True, parallel=True), _route_usage(IDLE_DEVIN), route_policy
    )
    assert result["method"] == "ocrun-devin"


def test_busy_pane_keeps_ocrun_devin(route_policy: dict) -> None:
    sessions = [{"name": "dev-devin", "status": "working", "cwd": None}]
    result = route(_task(iterative=True), _route_usage(sessions), route_policy)
    assert result["method"] == "ocrun-devin"


def test_unnamed_user_pane_does_not_route_persistent(route_policy: dict) -> None:
    sessions = [{"name": None, "status": "idle", "cwd": None},
                {"name": "devin", "status": "idle", "cwd": None}]
    result = route(_task(iterative=True), _route_usage(sessions), route_policy)
    assert result["method"] == "ocrun-devin"


def test_no_live_sessions_keeps_ocrun_devin(route_policy: dict) -> None:
    result = route(_task(iterative=True), _route_usage([]), route_policy)
    assert result["method"] == "ocrun-devin"


def test_live_sessions_filling_the_cap_routes_opencode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, route_policy: dict
) -> None:
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path))
    devin_block = devin.usage(
        _policy(tmp_path), now=NOW, agents=[_pane("dev-devin"), _pane(None)]
    )
    assert devin_block["status"] == "busy"
    usage = _route_usage()
    usage["devin"] = devin_block
    result = route(_task(iterative=False), usage, route_policy)
    assert result["worker"] == "opencode"
    assert result["method"] == "ocrun"
    assert "devin:busy" in result["stages"]




def _config(tmp_path: Path, deny: list[str]) -> Path:
    config = tmp_path / "deny-rules.config.json"
    config.write_text(
        "// comment lines and trailing comments are legal here\n"
        + json.dumps({"permissions": {"allow": ["exec", *devin.KNOWN_TOOLS], "deny": deny}}, indent=2)
        + "\n// trailing comment\n",
        encoding="utf-8",
    )
    return config


def test_prepare_run_prepends_generated_denied_section(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path))
    config = _config(tmp_path, ["Exec(git push)", "Exec(herdr)", "Exec(hx)", "Write(.env*)"])
    policy = _policy(tmp_path, worker_config=str(config))
    run_dir = tmp_path / "run"
    devin.prepare_run(run_dir, "PREAMBLE\ndo the brief", policy)
    prompt = (run_dir / "prompt.md").read_text(encoding="utf-8")
    assert prompt.startswith("Denied for this one-off run:")
    assert "`git push`" in prompt and "`herdr`" in prompt and "`hx`" in prompt
    assert "Write(.env*)" in prompt
    assert "PREAMBLE\ndo the brief" in prompt
    assert prompt.index("Denied for this one-off run:") < prompt.index("PREAMBLE")


def test_denied_section_comes_from_config_not_a_handcopy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path))
    config = _config(tmp_path, ["Exec(custom-tool --x)"])
    policy = _policy(tmp_path, worker_config=str(config))
    run_dir = tmp_path / "run"
    devin.prepare_run(run_dir, "do it", policy)
    prompt = (run_dir / "prompt.md").read_text(encoding="utf-8")
    assert "`custom-tool --x`" in prompt
    assert "git push" not in prompt


def test_denied_section_real_worker_config_lists_agent_clis(tmp_path: Path) -> None:
    """Against the real team/devin-worker.config.json the section names every
    denied agent CLI and herdr/hx, the commands that killed the first attempt."""
    policy = {"devin": {"worker_config": "team/devin-worker.config.json"}}
    section = devin.denied_section(policy)
    assert section
    for prefix in ("`git push`", "`git commit`", "`devin`", "`devin.exe`",
                   "`herdr`", "`hx`", "`opencode`", "`codex`", "`claude`",
                   "`python -m hx`", "`curl`", "`hc send`", "`hc run`",
                   "`hc kill`", "`hc keys`"):
        assert prefix in section
    assert "Read(~/.ssh/**)" in section


def test_prepare_run_without_deny_rules_leaves_prompt_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path))
    config = _config(tmp_path, [])
    policy = _policy(tmp_path, worker_config=str(config))
    run_dir = tmp_path / "run"
    devin.prepare_run(run_dir, "just the brief", policy)
    assert (run_dir / "prompt.md").read_text(encoding="utf-8") == "just the brief"


def test_review_uses_idle_max_devin_pane_persistently(route_policy):
    policy = dict(route_policy)
    policy["devin"] = dict(route_policy["devin"], kinds=list(route_policy["devin"]["kinds"]) + ["review"])
    sessions = [{"name": "dev-devin", "status": "idle", "model": "swe-2-1-max"}]
    decision = route(_task(kind="review"), _route_usage(sessions), policy)
    assert decision["worker"] == "devin"
    assert decision["model"] == "swe-2-1-max"
    assert decision["effort"] == "max"
    assert decision["method"] == "persistent-devin"
    assert decision["agent"] == "dev-devin"


def test_review_without_an_idle_max_pane_is_a_devin_oneoff(route_policy):
    policy = dict(route_policy)
    policy["devin"] = dict(route_policy["devin"], kinds=list(route_policy["devin"]["kinds"]) + ["review"])
    decision = route(_task(kind="review"), _route_usage([]), policy)
    assert decision["worker"] == "devin"
    assert decision["model"] == "swe-2-1-max"
    assert decision["effort"] == "max"
    assert decision["method"] == "ocrun-devin"


def test_review_capability_failure_after_devin_max_still_uses_codex(route_policy):
    policy = dict(route_policy)
    policy["devin"] = dict(route_policy["devin"], kinds=list(route_policy["devin"]["kinds"]) + ["review"])
    prev = {"worker": "devin", "model": "swe-2-1-max", "effort": "max", "method": "ocrun-devin"}
    decision = route(_task(kind="review", last_failure="capability", prev=prev), _route_usage([]), policy)
    assert decision["worker"] == "codex"
    assert decision["model"] == policy["codex"]["strong_model"]


def _cloud_pane(address: str, name: str, foreground: dict) -> host.Member:
    role = name.split("-", 1)[1] if "-" in name else name
    return host.hc_member({
        "address": address,
        "labels": {"team": "dev", "role": role},
        "status": {"app": "devin", "state": "idle"},
        "foreground": foreground,
    })


def _write_cloud_registry(tmp_path: Path, slots: list[dict]) -> Path:
    path = tmp_path / "devin-cloud-workers.json"
    path.write_text(json.dumps({"slots": slots}), encoding="utf-8")
    return path


def _attached_slot(slot: str, terminal: str, holder: str, session: str) -> dict:
    return {
        "slot": slot, "session_id": session, "billing_mode": "free",
        "status": "attached", "holder_terminal": terminal, "holder_name": holder,
    }


def test_two_attached_free_cloud_panes_leave_the_local_cap_free(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path))
    registry = _write_cloud_registry(tmp_path, [
        _attached_slot("DEVIN-CLOUD-01", "t-cloud2", "dev-cloud2", "session-secret-one"),
        _attached_slot("DEVIN-CLOUD-02", "t-cloud1", "dev-cloud1", "session-secret-two"),
    ])
    monkeypatch.setenv("HX_DEVIN_CLOUD_WORKERS", str(registry))
    cloud1 = _cloud_pane("t-cloud1", "dev-cloud1", {
        "name": "devin.exe", "argv": ["C:\\devin\\devin.exe", "--cloud", "-r", "session-secret-two"],
    })
    cloud2 = _cloud_pane("t-cloud2", "dev-cloud2", {
        "name": "devin.exe", "argv": ["C:\\devin\\devin.exe", "--cloud", "-r", "session-secret-one"],
    })
    monkeypatch.setattr(hx_usage, "live_members", lambda: [cloud1, cloud2])
    info = devin.new_slot_info(tmp_path, "local-run", MODEL)

    first = devin.acquire_slot(2, 60.0, info, now=NOW)
    assert first is not None
    status = devin.usage(_policy(tmp_path, max_concurrent=2), now=NOW, agents=[cloud1, cloud2])
    assert status["live_sessions"] == []
    assert status["status"] == "available"
    assert status["active_runs"] == 1
    assert "session-secret" not in json.dumps(status)

    second = devin.acquire_slot(2, 60.0, info, now=NOW)
    assert second is not None
    assert devin.acquire_slot(2, 60.0, info, now=NOW) is None
    assert devin._read_live_sessions() == []


def test_other_local_devin_panes_still_fill_the_cap_with_attached_cloud(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path))
    registry = _write_cloud_registry(tmp_path, [
        _attached_slot("DEVIN-CLOUD-02", "t-cloud1", "dev-cloud1", "session-secret-two"),
    ])
    monkeypatch.setenv("HX_DEVIN_CLOUD_WORKERS", str(registry))
    cloud = _cloud_pane("t-cloud1", "dev-cloud1", {
        "name": "devin.exe", "argv": ["devin.exe", "--cloud", "-r", "session-secret-two"],
    })
    local = _cloud_pane("t-local", "dev-devin1", {
        "name": "devin.exe", "argv": ["devin.exe", "--model", "swe-2-1-xhigh"],
    })
    monkeypatch.setattr(hx_usage, "live_members", lambda: [cloud, local])

    assert [s["name"] for s in devin.live_sessions([cloud, local])] == ["dev-devin1"]
    status = devin.usage(_policy(tmp_path, max_concurrent=1), now=NOW, agents=[cloud, local])
    assert status["status"] == "busy"
    assert [s["name"] for s in status["live_sessions"]] == ["dev-devin1"]
    info = devin.new_slot_info(tmp_path, "local-run", MODEL)
    assert devin.acquire_slot(1, 60.0, info, now=NOW) is None


@pytest.mark.parametrize("case", [
    "missing-registry", "malformed-registry", "available", "paid",
    "other-holder", "name-mismatch", "missing-holder-name", "local-mode",
    "unknown-mode", "cloud-without-resume", "resume-mismatch",
])
def test_unmatched_or_unverified_devin_panes_still_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    monkeypatch.setenv("HX_STATE_DIR", str(tmp_path))
    registry = tmp_path / "devin-cloud-workers.json"
    monkeypatch.setenv("HX_DEVIN_CLOUD_WORKERS", str(registry))
    slot = _attached_slot("DEVIN-CLOUD-01", "t-cloud1", "dev-cloud1", "session-secret-one")
    foreground = {"name": "devin.exe", "argv": ["devin.exe", "--cloud", "-r", "session-secret-one"]}
    if case == "malformed-registry":
        registry.write_text("not json", encoding="utf-8")
    elif case != "missing-registry":
        if case == "available":
            slot["status"] = "available"
        elif case == "paid":
            slot["billing_mode"] = "paid"
        elif case == "other-holder":
            slot["holder_terminal"] = "t-other"
        elif case == "name-mismatch":
            slot["holder_name"] = "dev-cloud2"
        elif case == "missing-holder-name":
            del slot["holder_name"]
        elif case == "local-mode":
            foreground = {"name": "devin.exe", "argv": ["devin.exe", "--model", "swe-2-1-xhigh"]}
        elif case == "unknown-mode":
            foreground = {"name": "powershell.exe",
                          "argv": ["powershell.exe", "-Command", "devin --cloud -r session-secret-one"]}
        elif case == "cloud-without-resume":
            foreground = {"name": "devin.exe", "argv": ["devin.exe", "--cloud"]}
        elif case == "resume-mismatch":
            slot["session_id"] = "session-secret-two"
        registry.write_text(json.dumps({"slots": [slot]}), encoding="utf-8")
    pane = _cloud_pane("t-cloud1", "dev-cloud1", foreground)
    monkeypatch.setattr(hx_usage, "live_members", lambda: [pane])

    sessions = devin.live_sessions([pane])
    assert sessions == [{"name": "dev-cloud1", "status": "idle", "cwd": ""}]
    assert "session-secret" not in json.dumps(sessions)
    status = devin.usage(_policy(tmp_path, max_concurrent=1), now=NOW, agents=[pane])
    assert status["status"] == "busy"
    assert [s["name"] for s in status["live_sessions"]] == ["dev-cloud1"]
    info = devin.new_slot_info(tmp_path, "local-run", MODEL)
    assert devin.acquire_slot(1, 60.0, info, now=NOW) is None